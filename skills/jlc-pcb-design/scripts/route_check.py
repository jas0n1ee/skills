#!/usr/bin/env python3
"""JLCEDA Pro 直线段及通孔离线筛查，Python 3.9+，只读 JSON。

python3 -B route_check.py widths.json plan.json --unit mil
python3 -B route_check.py widths.json read.json --unit mil --plan plan.json
widths.json 按实际网名预设，禁止从待查走线反推。单位固定 mil。
{"SCL":[8],"VCC":{"kind":"power","mil":[10,12,24]},
 "DP":{"kind":"differential","layers":{"1":{"mil":[5.3],"evidence":"计算单第 2 行"},"2":[6]}}}
普通信号至少 6 mil，电源和地标 power 或 ground，至少 10 mil，均为整数，含各层短出线。
layers 只放行列出的 API 铜层。仅 differential 或 impedance 可逐层给出 mil 和 evidence 例外。
直接写数组为全层普通信号，逐层数组仍按普通信号或电源检查。
plan/read 为同格式。unit 或 --unit 必填，所有长度统一用 mil 或 mm。
{"unit":"mil","lines":[{"Net":"SCL","Layer":1,"StartX":0,"StartY":0,
 "EndX":40,"EndY":0,"LineWidth":8}],"vias":[{"Net":"SCL","X":40,
 "Y":0,"Diameter":18,"HoleDiameter":12,"ViaType":0}],"pads":[]}
原生回读可直接用 Line/Via/Pad/Arc/Polyline 替代 lines/vias/pads/arcs/polylines，
字段首字母可小写。上例也可写作 {"Line":[{"net":"SCL","layer":1,"startX":0,
 "startY":0,"endX":40,"endY":0,"lineWidth":8}],"Via":[{"net":"SCL","x":40,
 "y":0,"diameter":18,"holeDiameter":12,"viaType":0}],"Pad":[]} 并指定 --unit mil。
可附 primitiveId。pads 或 parts[].pins 取 net layer x y pad rotation，板内绝对坐标，角度用度。
仅支持 RECT、OVAL、ELLIPSE。pad_entry_width 提示入线超过焊盘横向投影，允许就近取整。
仅给已核实的细间距 IC 电源或地脚加 finePitchIcPin:true，沿长轴中心直出时另查偏窄。
盲埋孔及铜层弧线、折线另核。
线宽容差 0.0001 mil，斜率分量容差 0.001 mil，仅转角图按 mil 保留 6 位合并。
--plan 比较同范围完整直线集，允许反向与共线拆并。计划含 vias 时按网、坐标、外径、孔径核孔。
[] 表示确认无孔。计划省略 vias 时跳过对孔，孔径缺失时仅核其余字段，均见 review。
先按默认 0 比对。仅在已确认 API 坐标量化边界时，按实际精度显式重查，例如
python3 -B route_check.py widths.json read.json --unit mil --plan plan.json --coord-tol-mil 0.0001
仅匹配同网、同层、同宽、同轴、同符号计数的端点或同网通孔。每轴须在限内，歧义报错。
coord_shifts 分 endpoint 和 via，matches 按最大分量降序，delta_mil 为回读减计划。
count 含 float_noise（每轴至多 4 ULP 且不超过 1e-10 mil），tolerance_count 单列启用容差的匹配。
不向其他检查传递坐标容差。坐标相符时仍须看 errors 和 review，特别是线宽、孔径及缺失字段。
返回 2 输入错误，1 违规，0 无硬错误。review 仍须按实际铜形复查。
附 Fill、Pour、Region 或 fills、pours、regions 可筛直线轮廓，含闭合边，复杂形状另审。
同一文件内每类图元只选一种数组名，重复时报输入错误。
不查连接性、载流、实铜、间距或 DRC。不得用本工具代替逐层实铜和钻孔检查。
"""
import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from decimal import Decimal
import json
import math
from pathlib import Path
import sys

COPPER = {1, 2, *range(15, 47)}  # 原生层号，非物理层序号
EPS = 0.001  # 坐标分量和方向判定，mil
WIDTH_EPS = 0.0001
POWER_KINDS = ('power', 'ground')
POWER_MIN = 10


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


def coordinate(x, scale):
    x = number(x)
    return x if scale == 1 else number(float(Decimal(str(x)) / Decimal('0.0254')))


def rules(data):
    def widths(net, kind, spec):
        special = isinstance(spec, dict)
        if special:
            require(kind in ('differential', 'impedance'), f'{net} 仅差分或阻抗线可逐层指定例外')
            require(set(spec) == {'mil', 'evidence'} and isinstance(spec['evidence'], str)
                    and spec['evidence'].strip(), f'{net} 例外须有 mil 数组及 evidence 来源')
            spec = spec['mil']
        require(isinstance(spec, list) and spec, f'{net} 线宽须为非空数组')
        minimum = POWER_MIN if kind in POWER_KINDS else 6
        for w in spec:
            require(number(w) > 0, f'{net} 线宽须为正数')
            require(special or (w == int(w) and w >= minimum),
                    f'{net} 线宽须为至少 {minimum} mil 的整数，收到 {w}')
        return spec

    require(isinstance(data, dict) and data, '缺线宽表')
    result = {}
    for net, spec in data.items():
        require(isinstance(net, str) and net.strip() and net != '*', '使用确切网名')
        if isinstance(spec, list):
            result[net] = widths(net, 'signal', spec)
            continue
        require(isinstance(spec, dict), f'{net} 线宽须为数组或规则对象')
        kind = spec.get('kind', 'signal')
        require(kind in ('signal', *POWER_KINDS, 'differential', 'impedance'), f'{net} 未知网络类别 {kind}')
        if 'layers' in spec:
            require(set(spec) <= {'kind', 'layers'}, f'{net} 逐层规则仅用 kind 和 layers')
            layers = spec['layers']
            require(isinstance(layers, dict) and layers and set(layers) <= set(map(str, COPPER)),
                    f'{net} 逐层线宽须按 API 铜层编号填写')
            result[net] = {int(k): widths(net, kind, v) for k, v in layers.items()}
        else:
            require(kind in ('signal', *POWER_KINDS) and set(spec) == {'kind', 'mil'},
                    f'{net} 全层规则仅用 signal、power 或 ground 及 mil 数组，例外须逐层填写')
            result[net] = widths(net, kind, spec['mil'])
    return result


def primitives(data, raw, key):
    require(raw not in data or key not in data, f'{raw} 和 {key} 重复')
    rows = data.get(raw, data.get(key, []))
    require(isinstance(rows, list), f'{raw if raw in data else key} 须为数组')
    return (fields(r) for r in rows)


def normalize(data):
    require(isinstance(data, dict), '输入应为对象')
    doc = dict(data)
    for raw, key in [('Line','lines'), ('Via','vias'), ('Pad','pads'),
                     ('Arc','arcs'), ('Polyline','polylines')]:
        if raw in data or key in data:
            doc[key] = list(primitives(data, raw, key))
            doc.pop(raw, None)
    return doc


def fields(row):
    require(isinstance(row, dict), '图元应为对象')
    return unique([(k[:1].upper()+k[1:], v) for k, v in row.items()])


def records(data, unit):
    require(isinstance(data, dict) and isinstance(data.get('lines'), list) and data['lines'],
            '缺非空 lines 数组')
    units = [data[k] for k in ('unit', 'units') if k in data] + ([unit] if unit else [])
    require(units and units[0] in ('mil', 'mm') and all(u == units[0] for u in units),
            '明确统一 unit 或 --unit，只能为 mil 或 mm')
    scale = 1 if units[0] == 'mil' else 1 / 0.0254
    require(isinstance(data.get('parts', []), list), 'parts 须为数组')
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
            a, b = [tuple(coordinate(row[k + d], scale) for d in 'XY')
                    for k in ('Start', 'End')]
            items.append((net, layer, a, b, w, row.get('PrimitiveId') or f'lines[{i}]'))
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'lines[{i}] {exc}') from exc
    return units[0], scale, items


def via_map(data, scale, source, review):
    result = {}
    for i, row in enumerate(data.get('vias', [])):
        net = row['Net']
        loc = dict(net=net, at=tuple(coordinate(row[k], scale) for k in 'XY'),
                   id=row.get('PrimitiveId') or f'vias[{i}]')
        require(isinstance(net, str) and net.strip(), f'{source} vias[{i}] 空网名')
        d, kind = number(row['Diameter'])*scale, row.get('ViaType', 0)
        require(d > 0 and type(kind) is int and kind == 0, f'{source} vias[{i}] 需通孔外径，盲埋孔另核')
        hole = None
        if 'HoleDiameter' in row:
            hole = number(row['HoleDiameter'])*scale
            require(0 < hole < d, f'{source} vias[{i}] 孔径错误')
        else:
            review.append(dict(loc, issue='missing_context', source=source, field='holeDiameter'))
        key = net, loc['at']
        require(key not in result, f'{source} vias[{i}] 同网同位重复通孔')
        result[key] = dict(id=loc['id'], diameter=d, hole=hole)
    return result


def contacts(data, scale, vias):
    shapes = defaultdict(list)
    for (net, (x, y)), via in vias.items():
        r = via['diameter']/2
        shapes[net].append((12, x, y, 'OVAL', r, r, 1, 0, False, 'via'))
    pins = list(data.get('pads', []))
    for part in data.get('parts', []):
        pins.extend(fields(r) for r in part['pins'])
    for row in pins:
        if not row['Net']:
            continue
        layer = row['Layer']
        require(layer in COPPER or layer == 12, '焊盘层号错误')
        shape, w, h = row['Pad'][:3]
        require(shape in ('RECT', 'OVAL', 'ELLIPSE') and number(w) > 0 and number(h) > 0,
                f'须另核焊盘形状 {shape}')
        ic_pin = row.get('FinePitchIcPin', False)
        require(type(ic_pin) is bool, 'finePitchIcPin 须为布尔值')
        t = math.radians(number(row['Rotation']))
        shapes[row['Net']].append((layer, number(row['X'])*scale, number(row['Y'])*scale,
                                   shape, coordinate(w, scale)/2, coordinate(h, scale)/2,
                                   math.cos(t), math.sin(t), ic_pin, 'pad'))
    return shapes


def inside(p, shape):
    # 矩形按未切角包络，孔按外径，不能证明实铜覆盖。
    _, x, y, form, a, b, c, s, _, _ = shape
    dx, dy = p[0] - x, p[1] - y
    u, v = abs(dx*c + dy*s), abs(dy*c - dx*s)
    if u > a + EPS or v > b + EPS:
        return False
    if form == 'ELLIPSE':
        return (u/(a+EPS))**2 + (v/(b+EPS))**2 <= 1
    if form == 'OVAL':
        r = min(a, b)
        return math.hypot(max(0, u-a+r), max(0, v-b+r)) <= r + EPS
    return True


def covered(p, layer, shapes):
    for shape in shapes:
        if shape[0] in (layer, 12) and inside(p, shape):
            return shape[-1]


def pad_entries(loc, shapes, review, power):
    p, q, width = loc['at'], loc['end'], loc['width']
    for shape in shapes:
        lid, x, y, form, a, b, c, s, ic_pin, kind = shape
        if kind != 'pad' or lid not in (loc['layer'], 12):
            continue
        match_pin = power and ic_pin and abs(a-b) > EPS
        if not match_pin and width <= 2*min(a, b) + WIDTH_EPS:
            continue
        if inside(p, shape) == inside(q, shape):
            continue
        # 仅显式标出的细间距 IC 供电、地脚，且两端都在焊盘长轴上。
        if match_pin:
            nx, ny = (-s, c) if a > b else (c, s)
            span = 2*min(a, b)
            target = math.floor(span + 0.5)
            if target >= POWER_MIN and all(abs((px-x)*nx + (py-y)*ny) <= EPS for px, py in (p, q)):
                if abs(width-target) > WIDTH_EPS:
                    review.append(dict(loc, issue='pad_entry_width', pad_at=(x, y),
                                       pad_span_mil=span, target_mil=target))
                continue
        # 沿线的法向投影整个焊盘，斜入时不拿短边或局部弦长作上限。
        dx, dy = q[0]-p[0], q[1]-p[1]
        length = math.hypot(dx, dy)
        u, v = abs(dy*c - dx*s)/length, abs(dx*c + dy*s)/length
        if form == 'ELLIPSE':
            span = 2*math.hypot(a*u, b*v)
        else:
            r = min(a, b) if form == 'OVAL' else 0
            span = 2*((a-r)*u + (b-r)*v + r)
        if width > max(span, math.floor(span + 0.5)) + WIDTH_EPS:
            review.append(dict(loc, issue='pad_entry_width', pad_at=(x, y), pad_span_mil=span))


def boundaries(data, scale, errors, review, source):
    """Check simple polygon outlines, never infer the effective copper from them."""
    counts = Counter()
    for kind, key in [('Fill','fills'), ('Pour','pours'), ('Region','regions')]:
        for i, row in enumerate(primitives(data, kind, key)):
            layer = row.get('Layer')
            if kind != 'Region' and type(layer) is int and layer not in COPPER:
                continue
            info = dict(source=source, kind=kind, layer=layer, net=row.get('Net'),
                        id=row.get('PrimitiveId') or f'{kind}[{i}]')
            shape = row.get('ComplexPolygon')
            poly = shape.get('polygon') if isinstance(shape, dict) else None
            # Only the native, straight x/y path form is unambiguous here.
            if not isinstance(poly, list) or any(type(n) not in (float, int) and n != 'L' for n in poly):
                review.append(dict(info, issue='complex_boundary'))
                counts['manual'] += 1
                continue
            xy = [number(n)*scale for n in poly if n != 'L']
            require(len(xy) >= 6 and len(xy) % 2 == 0, f'{kind}[{i}] 坐标不完整')
            pts = list(zip(xy[::2], xy[1::2]))
            counts['checked'] += 1
            for a, b in zip(pts, pts[1:] + pts[:1]):
                dx, dy = abs(a[0]-b[0]), abs(a[1]-b[1])
                if min(dx, dy, abs(dx-dy)) > EPS:
                    errors.append(dict(info, issue='boundary_slope', at=a, end=b))
    return dict(counts)


def pairs(expected, actual, tol, errors, shifts, **info):
    """Match only mutually unique candidates. Never snap a point or reuse it."""
    order = sorted(actual)
    xs = [p[0] for p in order]
    forward, reverse = defaultdict(list), defaultdict(list)
    offsets = {}
    for p in sorted(expected):
        # The window only shortlists candidates. Compare decimal components below.
        i = bisect_left(xs, p[0]-tol-1e-9)
        j = bisect_right(xs, p[0]+tol+1e-9)
        for q in order[i:j]:
            if abs(p[1]-q[1]) > tol+1e-9:
                continue
            d = tuple(float(Decimal(str(y))-Decimal(str(x))) for x, y in zip(p, q))
            noise = all(abs(z) <= min(1e-10, 4*max(math.ulp(x), math.ulp(y)))
                        for x, y, z in zip(p, q, d))
            if noise or max(map(abs, d)) <= tol:
                forward[p].append(q)
                reverse[q].append(p)
                offsets[p, q] = d, noise
    for source, table in [('plan', forward), ('input', reverse)]:
        for p, candidates in table.items():
            if len(candidates) > 1:
                errors.append(dict(info, issue='ambiguous_coord', source=source, at=p, candidates=candidates))
    used = set()
    for p in sorted(expected):
        if len(forward[p]) != 1 or len(reverse[forward[p][0]]) != 1:
            yield p, None
            continue
        q = forward[p][0]
        used.add(q)
        if p != q:
            d, noise = offsets[p, q]
            shifts.append(dict(info, plan_at=p, actual_at=q, delta_mil=d, float_noise=noise,
                               max_component_mil=max(map(abs, d))))
        yield p, q
    for q in sorted(set(actual)-used):
        yield None, q


def audit(data, widths, unit=None, plan=None, coord_tol_mil=0):
    require(0 <= number(coord_tol_mil) <= 0.001 and (plan is not None or coord_tol_mil == 0),
            '--coord-tol-mil 只用于 --plan 坐标对比，范围 0 至 0.001')
    limits = rules(widths)
    power_nets = {net for net, spec in widths.items()
                  if isinstance(spec, dict) and spec.get('kind') in POWER_KINDS}
    data = normalize(data)
    src, scale, items = records(data, unit)
    errors, review = [], []
    checked = boundaries(data, scale, errors, review, 'input')
    vias = via_map(data, scale, 'input', review)
    shapes = contacts(data, scale, vias)
    via_status = 'not_requested'
    for key in ('vias', 'pads'):
        if key not in data and not (key == 'pads' and 'parts' in data):
            review.append(dict(issue='missing_context', source='input', field=key))
    groups = defaultdict(list)
    ends = defaultdict(lambda: {-1: set(), 1: set()})
    shifts = []
    counts = Counter()

    def add(rows, sign):
        # Cancel only exact collinear split points within each source.
        balance = Counter()
        for net, layer, a, b, width, ident in rows:
            loc = dict(net=net, layer=layer, at=a, end=b, id=ident, width=width)
            if sign < 0:
                loc['source'] = 'plan'
            allowed = limits.get(net, [])
            if isinstance(allowed, dict):
                allowed = allowed.get(layer, [])
            w = next((x for x in allowed if abs(x - width) <= WIDTH_EPS), None)
            if w is None:
                issue = 'width' if allowed else 'unmapped_layer' if net in limits else 'unmapped'
                errors.append(dict(loc, issue=issue, allowed=allowed))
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
                pad_entries(loc, shapes[net], review, net in power_nets)
                u, v = (tuple(round(z, 6) for z in p) for p in (a, b))
                groups[net, layer].append((u, v, w, ident))
            if plan is not None:
                # 按轴向或斜向统一起终点，抵消编辑器自动产生的共线拆点。
                start, stop = sorted((a, b), key=lambda p: p[1] if dx <= EPS else p[0])
                axis = 'V' if dx <= EPS else 'H' if dy <= EPS else '/' if start[1] < stop[1] else '\\'
                balance[net, layer, w, axis, start] += 1
                balance[net, layer, w, axis, stop] -= 1
        for (net, layer, w, axis, p), n in balance.items():
            if n:
                ends[net, layer, w, axis, n][sign].add(p)

    add(items, 1)
    if plan is not None:
        plan = normalize(plan)
        _, factor, planned = records(plan, unit)
        boundaries(plan, factor, errors, review, 'plan')
        add(planned, -1)
        for (net, layer, w, axis, n), sides in ends.items():
            info = dict(kind='endpoint', net=net, layer=layer, width=w, axis=axis, signed_count=n)
            for p, q in pairs(sides[-1], sides[1], coord_tol_mil, errors, shifts, **info):
                if p is None or q is None:
                    errors.append(dict(info, issue='plan_delta', at=p or q, signed_delta=-n if p else n,
                                       source='plan' if p else 'input'))
        if 'vias' not in plan:
            via_status = 'no_plan_vias'
            review.append(dict(issue='missing_context', source='plan', field='vias'))
        elif 'vias' not in data:
            via_status = 'no_input_vias'
            errors.append(dict(issue='missing_via_readback'))
        else:
            expected = via_map(plan, factor, 'plan', review)
            by_net = defaultdict(lambda: ({}, {}))
            via_status = 'compared'
            for side, rows in enumerate((expected, vias)):
                for (net, point), via in rows.items():
                    by_net[net][side][point] = via
                    if via['hole'] is None:
                        via_status = 'partial'
            for net, (left, right) in by_net.items():
                for p, q in pairs(left, right, coord_tol_mil, errors, shifts, kind='via', net=net):
                    a, b = left.get(p), right.get(q)
                    if not a or not b or any(a[k] is not None and b[k] is not None and
                                             abs(a[k]-b[k]) > WIDTH_EPS for k in ('diameter', 'hole')):
                        errors.append(dict(issue='via_plan_delta', net=net, at=p or q, plan=a, actual=b,
                                           plan_at=p, actual_at=q))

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

    shifts.sort(key=lambda s: -s['max_component_mil'])

    def summary(kind):
        rows = [s for s in shifts if s['kind'] == kind]
        noise = sum(s['float_noise'] for s in rows)
        return dict(count=len(rows), float_noise=noise, tolerance_count=len(rows)-noise,
                    max_component_mil=rows[0]['max_component_mil'] if rows else 0, matches=rows)

    return dict(boundaries=checked, input_unit=src, report_unit='mil', lines=len(items), nets=len({x[0] for x in items}),
                coord_tol_mil=coord_tol_mil, coord_shifts={k:summary(k) for k in ('endpoint','via')},
                width_counts=dict(sorted(counts.items())), plan_compared=plan is not None,
                vias=len(vias), via_comparison=via_status, errors=errors, review=review)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('widths')
    cli.add_argument('input')
    cli.add_argument('--unit', choices=['mil', 'mm'])
    cli.add_argument('--plan', help='同范围完整计划，与回读对比')
    cli.add_argument('--coord-tol-mil', type=float, default=0,
                     help='仅对比计划端点和孔位的单轴偏差。默认 0，最大 0.001 mil')
    args = cli.parse_args()
    try:
        result = audit(load(args.input), load(args.widths), args.unit,
                       load(args.plan) if args.plan else None, args.coord_tol_mil)
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return int(bool(result['errors']))
    except (ValueError, KeyError, TypeError, OSError, OverflowError, AttributeError) as exc:
        print(f'输入错误 {exc}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
