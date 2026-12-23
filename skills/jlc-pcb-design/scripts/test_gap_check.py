"""python3 -B -m unittest test_gap_check"""
import math
import unittest
from gap_check import scan

def sample(layer=1):
    pins = [dict(primitiveId=str(i), padNumber=str(i), net=n)
            for i, n in enumerate(('P', 'N'))]
    pads = [dict(p, primitiveId='part'+str(i), layer=layer, x=i*40, y=0,
                 rotation=0, pad=['RECT', 20, 30, 0], hole=[]) for i, p in enumerate(pins)]
    return dict(unit='mil', Component=[dict(primitiveId='part', designator='X',
                layer=layer, pads=pins)], Pad=pads, Line=[], Via=[])


def trace(x=20, y=-30, X=20, Y=30, layer=1, net='S'):
    return dict(layer=layer, net=net, startX=x, startY=y, endX=X, endY=Y, lineWidth=6)


class Screen(unittest.TestCase):
    def test_cross_and_other_layer(self):
        for side in (1, 2):
            d = sample(side)
            d['Line'] = [trace(layer=3-side), trace(layer=15)]
            self.assertFalse(scan(d)['candidates'])
            d['Line'].append(trace(layer=side))
            hit, = scan(d)['candidates']
            self.assertEqual((hit['layer'], hit['event'], hit['box']), (side, 'cross', (10,-15,30,15)))

    def test_split(self):
        d = sample()
        d['Line'] = [trace(Y=0), trace(y=0, X=25)]
        self.assertEqual([h['event'] for h in scan(d)['candidates']], ['joined_cross']*2)

    def test_pin_is_not_net(self):
        d = sample()
        d['Line'] = [trace(x=0, y=0, net='P'), trace(net='P')]
        r = scan(d)
        self.assertEqual(r['candidates'][0]['event'], 'cross')
        self.assertEqual(r['review'][0]['pin_endpoints'], ['0'])

    def test_rotated_offset(self):
        d = sample()
        for p in d['Pad']:
            p.update(x=0, y=p['x'], rotation=-90)
        d['Pad'][1]['x'] = 7
        d['Line'] = [trace(-25,20,25,20)]
        self.assertEqual(scan(d)['candidates'][0]['box'], (-8,10,15,30))

    def test_oblique_pair(self):
        for angle, side in ((45, 1), (135, 2), (-37, 1)):
            c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            def xy(x,y):
                return 431+c*x-s*y, 1371+s*x+c*y
            d = sample(side)
            for p in d['Pad']:
                p['x'], p['y'] = xy(p['x'], 0)
                p['rotation'] = angle
            d['Pad'][1]['rotation'] -= 180
            d['Line'] = [trace(*xy(20,-30), *xy(20,0), layer=side),
                         trace(*xy(20,0), *xy(20,30), layer=side),
                         trace(*xy(20,-30), *xy(20,30), layer=3-side),
                         trace(*xy(7,-30), *xy(7,30), layer=side),
                         trace(*xy(6,-30), *xy(6,30), layer=side)]
            x, y = xy(15, 4)
            d['Via'] = [dict(x=x, y=y, diameter=14, holeDiameter=8, viaType=0, net='P')]
            result = scan(d)
            self.assertEqual((result['checked'], result['manual']), (1, []))
            events = {h['id']: h for h in result['candidates']}
            self.assertEqual({k:h['event'] for k,h in events.items()},
                             {'Line[0]':'joined_cross', 'Line[1]':'joined_cross',
                              'Line[3]':'width_only', 'Via[0]':'via_ring'})
            h = events['Line[0]']
            self.assertNotIn('box', h)
            self.assertEqual(h['endpoints'][0], xy(20,-30))
            self.assertLess(math.dist(h['cut'][0], xy(20,-15)), 1e-7)
            self.assertLess(min(math.dist(pt, xy(10,-15)) for pt in h['corridor_polygon']), 1e-7)

    def test_oblique_touching_pads(self):
        d = sample()
        for p in d['Pad']:
            p['rotation'] = 45
        d['Pad'][1]['x'] = d['Pad'][1]['y'] = 20/math.sqrt(2)
        self.assertTrue(scan(d)['manual'])

    def test_radius_not_square(self):
        d = sample()
        d['Line'] = [trace(7.5,17.5,5,20),trace(7.5,16,5,20)]
        hit, = scan(d)['candidates']
        self.assertEqual(hit['event'], 'width_only')

    def test_annulus(self):
        d = sample(2)
        ring = dict(x=4, y=0, diameter=14, holeDiameter=8, viaType=0, net='P')
        d['Via'] = [ring, dict(ring,x=2), dict(ring,x=20,diameter=50,holeDiameter=40)]
        hit, = scan(d)['candidates']
        self.assertEqual(hit['event'], 'via_ring')

    def test_unresolved(self):
        d = sample()
        d['Pad'][0]['rotation'] = 15
        self.assertTrue(scan(d)['manual'])
        d = sample()
        d['Pad'][1]['x'] = 10
        self.assertTrue(scan(d)['manual'])
        d = sample()
        d['Arc'] = [dict(layer=1)]
        self.assertTrue(scan(d)['manual'])

    def test_missing_and_invalid(self):
        for k in ('Component','Pad','Line','Via','unit'):
            d = sample()
            del d[k]
            with self.assertRaises(ValueError):
                scan(d)
        for k, v in (('unit','mm'), ('Line',[trace(Y=float('nan'))]), ('Line',[trace(y=30)]),
                     ('Via',[dict(x=0,y=0,diameter=12,holeDiameter=12,viaType=0,net='P')])):
            d = sample()
            d[k] = v
            with self.assertRaises(ValueError):
                scan(d)
        d = sample()
        d['Pad'][0]['primitiveId'] = 'unknown'
        with self.assertRaises(ValueError):
            scan(d)
