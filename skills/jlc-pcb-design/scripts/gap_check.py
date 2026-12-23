#!/usr/bin/env python3
"""双焊盘 SMD 盘间候选筛查，纯 Python 3.9+。python3 -B gap_check.py read.json --unit mil
读原生 Component/Pad/Line/Via 数组。仅检查同面、边方向一致的矩形双盘（可斜放）、等宽直线和通孔环。
端点在同网本件焊盘内才归入接脚提示。穿过盘隙的同网过路线也要复核。
不判断短路、制造间距、覆铜或器件本体。退出 2 表示输入或检查范围不全，1 有候选，0 仍须核 review。
"""
import argparse
import json
import math
import sys
from pathlib import Path

EPS = 1e-7  # mil
COPPER = {1, 2, *range(15, 47)}


def need(ok, message):
    if not ok:
        raise ValueError(message)


def number(x):
    need(type(x) in (float, int) and math.isfinite(x), '坐标及尺寸须为有限数')
    return x


def bounds(p):
    shape, w, h, *extra = p['pad']
    need(shape == 'RECT' and (not extra or extra == [0]) and not p.get('specialPad'), '非标准矩形盘需另核')
    need(number(w) > 0 and number(h) > 0 and number(p['rotation']) % 90 == 0, '尺寸或角度不支持')
    if p['rotation'] % 180:
        w, h = h, w
    x, y = number(p['x']), number(p['y'])
    return x-w/2, y-h/2, x+w/2, y+h/2


def pair_frame(pair):
    """在两盘共有的边方向上算盘隙。正交件保留原坐标，斜件以第一盘为原点。"""
    p, q = pair
    angle = number(p['rotation']) % 90
    need(number(q['rotation']) % 90 == angle, '两盘边方向不一致')
    if not angle:
        return list(map(bounds, pair)), None, None
    x0, y0 = number(p['x']), number(p['y'])
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))

    def local(point):
        x, y = point[0]-x0, point[1]-y0
        return c*x+s*y, c*y-s*x

    def board(point):
        x, y = point
        return x0+c*x-s*y, y0+s*x+c*y

    boxes = []
    for pad in pair:
        x, y = local((number(pad['x']), number(pad['y'])))
        boxes.append(bounds(dict(pad, x=x, y=y, rotation=90*round((pad['rotation']-angle)/90))))
    return boxes, local, board


def corridor(a, b):
    """相向内缘之间，另一轴只取重合区。返回矩形与横越盘隙的方向。"""
    x, y, u, v = [f(i, j) for f, i, j in zip((max, max, min, min), a, b)]
    if x-u > EPS and v-y > EPS:
        return (u, y, x, v), 1
    if y-v > EPS and u-x > EPS:
        return (x, v, u, y), 0
    raise ValueError('盘重叠、相切或无相向内缘')


def distance(point, rect):
    x, y = point
    l, b, r, t = rect
    return math.hypot(max(l-x, 0, x-r), max(b-y, 0, y-t))


def sweep(a, b, rect):
    """直线段至矩形的最短距离和中心线在矩形内的截段，含端帽与角部最近点。"""
    x, y = a
    dx, dy = b[0]-x, b[1]-y
    lo, hi = 0., 1.
    for origin, delta, left, right in zip(a, (dx, dy), rect[:2], rect[2:]):
        if delta:
            s, t = sorted(((left-origin)/delta, (right-origin)/delta))
            lo, hi = max(lo, s), min(hi, t)
        elif not left <= origin <= right:
            hi = -1
    if lo <= hi:
        return 0., [(x+t*dx, y+t*dy) for t in (lo, hi)]
    d = min(distance(a, rect), distance(b, rect))
    for u in rect[::2]:
        for v in rect[1::2]:
            s = min(1, max(0, ((u-x)*dx+(v-y)*dy)/(dx*dx+dy*dy)))
            d = min(d, math.hypot(u-x-s*dx, v-y-s*dy))
    return d, []


def scan(data, unit=None):
    need(isinstance(data, dict), '须提供完整原生回读对象')
    labels = [data[k] for k in ('unit', 'units') if k in data] + ([unit] if unit else [])
    need(labels and all(u == 'mil' for u in labels), '明确统一使用 mil')
    for key in ('Component', 'Pad', 'Line', 'Via'):
        need(key.lower()+'s' not in data and isinstance(data.get(key), list), '缺少原生数组 '+key)
    pads = {p['primitiveId']: p for p in data['Pad']}
    need(data['Component'] and pads and len(pads) == len(data['Pad']), '缺少器件、焊盘或焊盘标识重复')
    out = dict(unit='mil', checked=0, candidates=[], review=[], manual=[])
    for typ in ('Arc', 'Polyline'):
        if any(t['layer'] in COPPER for t in data.get(typ, [])):
            out['manual'].append(dict(kind=typ, reason='铜层非直线未检查'))
    paths = []
    for typ in ('Line', 'Via'):
        for i, t in enumerate(data[typ]):
            info = dict(kind=typ, id=t.get('primitiveId') or f'{typ}[{i}]', net=t['net'])
            need(isinstance(t['net'], str) and t['net'].strip(), '缺少网络 '+info['id'])
            if typ == 'Line':
                a, b = [(number(t[k+'X']), number(t[k+'Y'])) for k in ('start', 'end')]
                lid, radius, drill = t['layer'], number(t['lineWidth'])/2, 0.
                need(type(lid) is int and lid in COPPER and a != b and radius > 0, '检查直线层号、端点与线宽 '+info['id'])
            else:
                a = b = number(t['x']), number(t['y'])
                lid, radius, drill = 12, number(t['diameter'])/2, number(t['holeDiameter'])/2
                need(type(t['viaType']) is int and t['viaType'] == 0 and 0 < drill < radius, '仅接受孔径明确的通孔 '+info['id'])
            paths.append((info, lid, a, b, radius, drill))
    claimed = set()
    for c in data['Component']:
        ref, pins = c['designator'], c['pads']
        need(ref and isinstance(pins, list) and pins, '器件缺少身份或焊盘上下文')
        pair = []
        for pin in pins:
            ident = c['primitiveId'] + pin['primitiveId']
            need(ident in pads and ident not in claimed, f'{ref} 焊盘归属异常 {ident}')
            claimed.add(ident)
            p = pads[ident]
            need(all(pin[k] == p[k] for k in ('padNumber', 'net')), f'{ref} 焊盘上下文不符')
            pair.append(p)
        if len(pair) != 2 or all(p['layer'] == 12 for p in pair):
            continue
        layer = c['layer']
        try:
            need(type(layer) is int and layer in (1, 2) and all(type(p['layer']) is int and p['layer'] == layer and not p['hole'] for p in pair), '异面或混合焊盘')
            need(all(isinstance(p['net'], str) and p['net'].strip() for p in pair), '焊盘网络未知')
            boxes, local, board = pair_frame(pair)
            rect, axis = corridor(*boxes)
        except ValueError as e:
            out['manual'].append(dict(ref=ref, reason=str(e)))
            continue
        out['checked'] += 1
        hits = []
        for info, lid, a, b, radius, drill in paths:
            if lid not in (layer, 12):
                continue
            endpoints = [a, b]
            if local:
                a, b = local(a), local(b)
            if drill:
                d, cut = distance(a, rect), []
                if max(math.dist(a, (x, y)) for x in rect[::2] for y in rect[1::2]) < drill-EPS:
                    continue
                kind = 'via_ring'
            else:
                d, cut = sweep(a, b, rect)
                kind = 'entry' if cut else 'width_only'
            if d > radius+EPS:
                continue
            same = [p['padNumber'] for p, box in zip(pair, boxes) if p['net'] == info['net']
                    and not drill and min(distance(a, box), distance(b, box)) <= EPS]
            hit = dict(info, ref=ref, layer=layer, event=kind, endpoints=endpoints,
                       cut=cut, outer=2*radius, pin_endpoints=same,
                       same_net=any(t['net'] == info['net'] for t in pair))
            if board:
                l, bottom, r, top = rect
                hit['corridor_polygon'] = [board(pt) for pt in ((l,bottom),(r,bottom),(r,top),(l,top))]
            else:
                hit['box'] = rect
            hits.append(hit)
        # Join clipped fragments that share a centerline endpoint inside this gap.
        while hits:
            group = [hits.pop()]
            for item in group:
                for row in hits[:]:
                    if row['net'] == item['net'] and any(math.dist(a, b) < EPS for a in row['cut'] for b in item['cut']):
                        group.append(row)
                        hits.remove(row)
            positions = [p[axis] for item in group for p in item['cut']]
            through = positions and max(positions)-min(positions) >= rect[axis+2]-rect[axis]-EPS
            for item in group:
                if through:
                    item['event'] = 'joined_cross' if len(group) > 1 else 'cross'
                if board:
                    item['cut'] = list(map(board, item['cut']))
                out['review' if item['pin_endpoints'] and not through else 'candidates'].append(item)
    need(all(k in claimed or p['layer'] == 12 and not p['net'] for k, p in pads.items()), '存在未归属的表面焊盘')
    if not out['checked']:
        out['manual'].append(dict(reason='没有可核对的双焊盘表贴件'))
    return out


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('file', type=Path)
    cli.add_argument('--unit', choices=['mil'])
    args = cli.parse_args()
    try:
        result = scan(json.loads(args.file.read_text(encoding='utf-8-sig')), args.unit)
    except (KeyError, ValueError, TypeError, OverflowError, OSError) as error:
        cli.error(str(error))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(2 if result['manual'] else int(bool(result['candidates'])))
