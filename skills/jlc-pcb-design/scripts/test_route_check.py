"""Independent acceptance cases for route_check. No EDA access."""
import json
import subprocess
import sys
from pathlib import Path
import tempfile
import unittest

import route_check as c


def segment(a, b, width=8, layer=1, net='IO'):
    return dict(Net=net, Layer=layer, StartX=a[0], StartY=a[1],
                EndX=b[0], EndY=b[1], LineWidth=width)


def board(*lines):
    return dict(unit='mil', lines=list(lines), vias=[], pads=[])


def issues(doc, key='errors', widths=None, plan=None):
    report = c.audit(doc, widths or {'IO': [8]}, plan=plan)
    return [e['issue'] for e in report[key]]


class TestRouteCheck(unittest.TestCase):
    origin, joint = (0, 0), (40, 0)
    left = segment(origin, joint)
    up = segment(joint, (40, 20))

    def test_width(self):
        for bad in (6.9, 7.1, 8.0005):
            with self.subTest(width=bad):
                self.assertEqual(issues(board(dict(self.left, LineWidth=bad))), ['width'])
        self.assertFalse(issues(board(dict(self.left, LineWidth=7.999999999))))
        self.assertEqual(issues(board(dict(self.left, Net='GND'))), ['unmapped'])
        fractional = board(dict(self.left, LineWidth=5.3))
        self.assertFalse(issues(fractional, widths={'IO':{'mil':[5.3], 'evidence':'stackup-A, L1'}}))
        for invalid in ({}, {'IO':[]}, {'*':[8]}, {'x':[True]}, {'IO':[7.1]},
                        {'IO':{'mil':[5.3], 'evidence':'  '}}, {'IO': [float('nan')]}):
            with self.subTest(widths=invalid), self.assertRaises(ValueError):
                c.audit(board(self.left), invalid)

    def test_units(self):
        mm = dict(board(segment((0, 0), (1.016, 0), 0.2032)), unit='mm')
        self.assertFalse(issues(mm, plan=board(self.left)))
        mm['lines'][0]['LineWidth'] = 0.20
        self.assertEqual(issues(mm), ['width'])
        for bad in (dict(mm, units='mil'), dict(mm,unit='mm2'), {'lines':[self.up]}, board(),
                    board(dict(self.left, Layer=3)), board(dict(self.left, Layer='1')),
                    board(dict(self.left, LineWidth='8')), board(dict(self.left, Net='')),
                    dict(board(self.left),arcs=[{'Layer':1}])):
            with self.subTest(doc=bad), self.assertRaises(ValueError):
                issues(bad)

    def test_turns(self):
        for p in ((60, 20), (60, -20), (60, 0)):
            self.assertEqual(issues(board(self.left, segment(self.joint, p))), [])
        for p in ((40, 20), (20, -20), (0, 0)):
            self.assertIn('sharp_turn', issues(board(self.left, segment(p, self.joint))))
        self.assertEqual(issues(board(self.left, dict(self.up, Layer=2))), [])
        self.assertEqual(issues(board(segment(self.origin, (14, 13.998)))), ['slope'])
        self.assertEqual(issues(board(segment(self.origin, (14, 13.99999)))), [])
        self.assertEqual(issues(board(segment(self.origin, self.origin))), ['zero_or_tiny'])

    def test_branches(self):
        for tee in (board(self.left, self.up, segment(self.joint, (80,0))),
                    board(self.up, segment((0,0), (80,0))),
                    board(self.left, self.up, segment((30,-10), (50,10)))):
            self.assertNotIn('sharp_turn', issues(tee))
            self.assertIn('junction', issues(tee, 'review'))
        self.assertIn('sharp_turn', issues(board(self.left, self.up, segment((30,-10), (50,10), layer=2))))

    def test_contacts(self):
        t = board(self.left, self.up)
        via = dict(Net='IO', X=40, Y=0, Diameter=18)
        self.assertEqual(issues(dict(t, vias=[via])), [])
        for form in ['RECT','OVAL','ELLIPSE']:
            pad = dict(Net='IO', X=40, Y=6, Rotation=90, Pad=[form,20,6], Layer=1)
            t['pads'] = [pad]
            self.assertNotIn('sharp_turn', issues(t))
            self.assertIn('contact_turn', issues(t, 'review'))
            for change in [dict(Rotation=0), dict(Net='GND'), dict(Layer=2)]:
                self.assertIn('sharp_turn', issues(dict(t,pads=[dict(pad, **change)])))
            self.assertNotIn('sharp_turn', issues(dict(t,pads=[dict(pad, Layer=12)])))

    def test_jog(self):
        def bent(step):
            return board(self.left, segment(self.joint, (41,1)), segment((41,1), (40+step, step)),
                         segment((40+step, step),(80,step)))
        self.assertEqual(issues(bent(3), 'review'), ['short_jog'])
        self.assertEqual(issues(bent(9), 'review'), [])

    def test_compare(self):
        a = board(self.left)
        b = board(segment((5,0),self.origin),segment(self.joint,(5,0)))
        self.assertEqual(issues(a,plan=b), [])
        self.assertEqual(issues(b,plan=a), [])
        for row in (dict(self.left,Layer=2), dict(self.left,StartX=5), dict(self.left,LineWidth=10)):
            self.assertIn('plan_delta', issues(board(row), widths={'IO':[8,10]}, plan=a))

    def test_cli(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as tmp:
            limits, snapshot = Path(tmp)/'widths.json', Path(tmp)/'in.json'
            for expect, config, data in ((2,'{"IO":[7],"IO":[8]}',board(self.left)),
                                         (2,'{"IO":[8]}',board()),
                                         (1,'{"IO":[8]}',board(self.left,self.up)),
                                         (0,'{"IO":[8]}',board(self.left))):
                limits.write_text(config)
                snapshot.write_text(json.dumps(data))
                run = subprocess.run([sys.executable,'-B',c.__file__,limits,snapshot],
                                     capture_output=True, text=True)
                self.assertEqual(run.returncode, expect, run.stderr)
                if expect != 2:
                    self.assertEqual(bool(json.loads(run.stdout)['errors']), expect == 1)


if __name__ == '__main__':
    unittest.main()
