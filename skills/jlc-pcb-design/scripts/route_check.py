#!/usr/bin/env python3
"""JLCEDA Pro 直线段离线筛查，Python 3.9+，只读 JSON。

python3 -B route_check.py widths.json plan.json --unit mil
python3 -B route_check.py widths.json read.json --unit mil --plan plan.json
widths.json 按实际网名预设，禁止从待查走线反推。单位固定 mil。
{"SCL":[8],"VCC":[12,24],"DP":{"mil":[5.3],"evidence":"阻抗计算单第 2 行"}}
plan/read 为同格式。unit 或 --unit 必填，所有长度统一用 mil 或 mm。
{"unit":"mil","lines":[{"Net":"SCL","Layer":1,"StartX":0,"StartY":0,
 "EndX":40,"EndY":0,"LineWidth":8}],"vias":[],"parts":[]}
可带原生 PrimitiveId、vias、parts[].pins 或 pads。焊盘取 Net Layer X Y
Pad Rotation，通孔 via 取 Net X Y Diameter。板内绝对坐标，角度用度。
仅支持 RECT、OVAL、ELLIPSE。盲埋孔及铜层弧线、折线另核。
线宽容差 0.0001 mil，斜率分量容差 0.001 mil，端点按 mil 保留 6 位合并。
--plan 比较同范围完整直线集，允许反向与共线拆并。阶段间计划不同则各自检查。
返回 2 输入错误，1 违规，0 无硬错误。review 仍须按实际铜形复查。
不查连接性、载流、填充、间距或 DRC。不得用本工具代替逐层实铜和钻孔检查。
"""
import argparse
from collections import Counter, defaultdict
import json
import math
from pathlib import Path
import sys

COPPER = {1, 2, *range(15, 47)}  # 原生层号，非物理层序号
EPS = 0.001  # 坐标分量和方向判定，mil
WIDTH_EPS = 0.0001


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), 'JSON 有重复字段或网名')
    return obj


def load(path):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8-sig'), object_pairs_hook=unique)
    except ValueError as exc:
        raise ValueError(f'{path} {exc}') from exc


def number(x):
    require(type(x) in (int, float) and math.isfinite(x), f'须用有限数值，收到 {x!r}')
    return x


def rules(data):
    require(isinstance(data, dict) and data, '缺线宽表')
    result = {}
    for net, spec in data.items():
        require(isinstance(net, str) and net.strip() and net != '*', '使用确切网名')
        special = isinstance(spec, dict)
        if special:
            require(set(spec) == {'mil', 'evidence'} and isinstance(spec['evidence'], str)
                    and spec['evidence'].strip(), f'{net} 例外须有 mil 数组及 evidence 来源')
            spec = spec['mil']
        require(isinstance(spec, list) and spec, f'{net} 线宽须为非空数组')
        for w in spec:
            require(number(w) > 0 and (special or w == int(w)), f'{net} 普通线宽须为正整数 mil，收到 {w}')
        result[net] = spec
    return result


def records(data, unit):
    require(isinstance(data, dict) and isinstance(data.get('lines'), list) and data['lines'],
            '缺非空 lines 数组')
    units = [data[k] for k in ('unit', 'units') if k in data] + ([unit] if unit else [])
    require(units and units[0] in ('mil', 'mm') and all(u == units[0] for u in units),
            '明确统一 unit 或 --unit，只能为 mil 或 mm')
    scale = 1 if units[0] == 'mil' else 1 / 0.0254
    for key in ('arcs', 'polylines', 'vias', 'pads', 'parts'):
        require(isinstance(data.get(key, []), list), f'{key} 须为数组')
    for key in ('arcs', 'polylines'):
        for item in data.get(key, []):
            require(type(item['Layer']) is int and item['Layer'] not in COPPER, f'有铜层 {key}，须另核并明确拆出直线检查范围')
    items = []
    for i, row in enumerate(data['lines']):
        try:
            net, layer = row['Net'], row['Layer']
            require(isinstance(net, str) and net.strip(), '空网名')
            require(type(layer) is int and layer in COPPER, f'核对铜层原生编号 {layer}')
            w = number(row['LineWidth']) * scale
            require(w > 0, '非正线宽')
            a, b = [tuple(round(number(row[k + d]) * scale, 6) for d in 'XY')
                    for k in ('Start', 'End')]
            items.append((net, layer, a, b, w, row.get('PrimitiveId') or f'lines[{i}]'))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'lines[{i}] {exc}') from exc
    return units[0], scale, items


def contacts(data, scale):
    shapes = defaultdict(list)
    for row in data.get('vias', []):
        r = number(row['Diameter']) * scale / 2
        require(r > 0 and row.get('ViaType', 0) == 0, '须提供通孔 via 外径，盲埋孔另核')
        shapes[row['Net']].append((12, number(row['X'])*scale, number(row['Y'])*scale,
                                   'OVAL', r, r, 1, 0, 'via'))
    pins = list(data.get('pads', []))
    for part in data.get('parts', []):
        pins.extend(part['pins'])
    for row in pins:
        if not row['Net']:
            continue
        layer = row['Layer']
        require(layer in COPPER or layer == 12, '焊盘层号错误')
        shape, w, h = row['Pad'][:3]
        require(shape in ('RECT', 'OVAL', 'ELLIPSE') and number(w) > 0 and number(h) > 0,
                f'须另核焊盘形状 {shape}')
        t = math.radians(number(row['Rotation']))
        shapes[row['Net']].append((layer, number(row['X'])*scale, number(row['Y'])*scale,
                                   shape, w*scale/2, h*scale/2, math.cos(t), math.sin(t), 'pad'))
    return shapes


def covered(p, layer, shapes):
    # 仅对转角中心分流复查。矩形按未切角包络，孔按外径，不能证明实铜覆盖。
    for lid, x, y, form, a, b, c, s, kind in shapes:
        if lid not in (layer, 12):
            continue
        dx, dy = p[0] - x, p[1] - y
        u, v = abs(dx*c + dy*s), abs(dy*c - dx*s)
        if u > a + EPS or v > b + EPS:
            continue
        if form == 'ELLIPSE' and (u/(a+EPS))**2 + (v/(b+EPS))**2 > 1:
            continue
        if form == 'OVAL':
            r = min(a, b)
            if math.hypot(max(0, u-a+r), max(0, v-b+r)) > r + EPS:
                continue
        return kind


def audit(data, widths, unit=None, plan=None):
    limits = rules(widths)
    src, scale, items = records(data, unit)
    shapes = contacts(data, scale)
    errors, review = [], []
    for key in ('vias', 'pads'):
        if key not in data and not (key == 'pads' and 'parts' in data):
            review.append(dict(issue='missing_context', field=key))
    groups = defaultdict(list)
    balance = Counter()
    counts = Counter()

    def add(rows, sign):
        for net, layer, a, b, width, ident in rows:
            loc = dict(net=net, layer=layer, at=a, end=b, id=ident, width=width)
            if sign < 0:
                loc['source'] = 'plan'
            allowed = limits.get(net, [])
            w = next((x for x in allowed if abs(x - width) <= WIDTH_EPS), None)
            if w is None:
                errors.append(dict(loc, issue='width' if allowed else 'unmapped', allowed=allowed))
                w = width
            if sign > 0:
                counts[w] += 1
            dx, dy = abs(a[0]-b[0]), abs(a[1]-b[1])
            if max(dx, dy) <= EPS:
                errors.append(dict(loc, issue='zero_or_tiny'))
                continue
            if min(dx, dy, abs(dx-dy)) > EPS:
                errors.append(dict(loc, issue='slope'))
            if sign > 0:
                groups[net, layer].append((a, b, w, ident))
            if plan is not None:
                # 按轴向或斜向统一起终点，抵消编辑器自动产生的共线拆点。
                start, stop = sorted((a, b), key=lambda p: p[1] if dx <= EPS else p[0])
                axis = 'V' if dx <= EPS else 'H' if dy <= EPS else '/' if start[1] < stop[1] else '\\'
                balance[net, layer, w, axis, start] += sign
                balance[net, layer, w, axis, stop] -= sign

    add(items, 1)
    if plan is not None:
        add(records(plan, unit)[2], -1)
        for (net, layer, w, axis, p), diff in balance.items():
            if diff:
                errors.append(dict(issue='plan_delta', net=net, layer=layer, at=p,
                                   width=w, axis=axis, signed_delta=diff))

    for (net, layer), lines in groups.items():
        graph = defaultdict(list)
        for a, b, w, ident in lines:
            graph[a].append((b, w, ident))
            graph[b].append((a, w, ident))
        bends, straight = set(), set()
        for p, adj in graph.items():
            loc = dict(net=net, layer=layer, at=p, ids=[e[2] for e in adj])
            # 同网 T 接的主干有时没有拆点。只将直线内部命中计作分支。
            through = [i for a, b, _, i in lines if min(a[0], b[0])-EPS <= p[0] <= max(a[0], b[0])+EPS
                       and min(a[1], b[1])-EPS <= p[1] <= max(a[1], b[1])+EPS and p not in (a, b)
                       and abs((p[0]-a[0])*(b[1]-a[1])-(p[1]-a[1])*(b[0]-a[0])) <= EPS*math.dist(a, b)]
            if len(adj) > 2 or through:
                review.append(dict(loc, issue='junction', through=through))
                continue
            if len(adj) != 2:
                continue
            a, b = adj[0][0], adj[1][0]
            angle = abs(math.degrees(math.atan2(a[1]-p[1], a[0]-p[0]) -
                                     math.atan2(b[1]-p[1], b[0]-p[0])))
            angle = min(angle, 360-angle)
            kind = covered(p, layer, shapes[net])
            if angle <= 90.01:
                if kind:
                    review.append(dict(loc, issue='contact_turn', contact=kind, interior_deg=angle))
                else:
                    errors.append(dict(loc, issue='sharp_turn', interior_deg=angle))
            if not kind:
                (straight if angle > 179.99 else bends).add(p)
        for p in sorted(bends):
            for q, w, ident in graph[p]:
                prev, ids = p, [ident]
                while q in straight:
                    dest, width, idx = next(e for e in graph[q] if e[0] != prev)
                    prev, q = q, dest
                    w = min(width, w)
                    ids.append(idx)
                if q in bends and p < q and math.dist(p, q) < w - EPS:
                    review.append(dict(issue='short_jog', net=net, layer=layer, at=p, end=q,
                                       length=math.dist(p, q), width=w, ids=ids))

    return dict(input_unit=src, report_unit='mil', lines=len(items), nets=len({x[0] for x in items}),
                width_counts=dict(sorted(counts.items())), plan_compared=plan is not None,
                errors=errors, review=review)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('widths')
    cli.add_argument('input')
    cli.add_argument('--unit', choices=['mil', 'mm'])
    cli.add_argument('--plan', help='同范围完整计划，与回读对比')
    args = cli.parse_args()
    try:
        result = audit(load(args.input), load(args.widths), args.unit,
                       load(args.plan) if args.plan else None)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return int(bool(result['errors']))
    except (ValueError, KeyError, TypeError, OSError, OverflowError, AttributeError) as exc:
        print(f'输入错误 {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
