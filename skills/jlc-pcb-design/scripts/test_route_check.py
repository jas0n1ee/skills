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
    via = dict(Net='IO', X=40, Y=0, HoleDiameter=12, Diameter=18)

    def test_native_outline(self):
        doc = board(self.left)
        for key in ['Fill', 'Pour', 'Region', 'fills', 'pours', 'regions']:
            row = dict(layer=1, net='IO', complexPolygon={'polygon': [0,0,'L',10,0,10,5]})
            doc[key] = [row]
            self.assertEqual(issues(doc), ['boundary_slope'])
            row['complexPolygon']['polygon'].append(0)
            with self.assertRaises(ValueError):
                issues(doc)
            row['complexPolygon']['polygon'] = [0,0,'L',10,0,10,10,0,0]
            self.assertEqual(issues(doc), [])
            row['complexPolygon']['polygon'] = [10,0,'ARC',90,0,10]
            self.assertIn('complex_boundary', issues(doc, 'review'))
            del doc[key]

    def test_outline_aliases(self):
        bad = dict(layer=1,complexPolygon={'polygon':[0,0,'L',10,0,10,4]})
        for raw, key in [('Fill','fills'), ('Pour','pours'), ('Region','regions')]:
            with self.subTest(key=key):
                doc = dict(board(self.left), **{key:[bad]})
                plan = dict(board(self.left), **{raw:[bad]})
                for read, expected in [(doc,plan),(plan,doc)]:
                    report = c.audit(read, {'IO':[8]}, plan=expected)
                    self.assertEqual(report['boundaries'], {'checked':1})
                    self.assertEqual([(i['source'],i['kind'],i['issue']) for i in report['errors']],
                                     [(s,raw,'boundary_slope') for s in ('input','plan')])
                for invalid in [{raw:[],key:[bad]}, {raw:{}}, {key:None}]:
                    with self.assertRaises(ValueError):
                        issues(dict(board(self.left),**invalid))
                    with self.assertRaises(ValueError):
                        issues(board(self.left),plan=dict(board(self.left),**invalid))

    def test_width(self):
        for bad in (6.9, 7.1, 8.0005):
            with self.subTest(width=bad):
                self.assertEqual(issues(board(dict(self.left, LineWidth=bad))), ['width'])
        self.assertFalse(issues(board(dict(self.left, LineWidth=7.999999999))))
        self.assertEqual(issues(board(dict(self.left, Net='GND'))), ['unmapped'])
        for invalid in ({}, {'IO':[]}, {'*':[8]}, {'x':[True]}, {'IO':[7.1]}, {'IO':[5,8]},
                        {'IO':{'mil':[5.3], 'evidence':'stackup-A, L1'}}, {'IO': [float('nan')]}):
            with self.subTest(widths=invalid), self.assertRaises(ValueError):
                c.audit(board(self.left), invalid)

    def test_minimum_widths(self):
        for minimum, rule in [(6,[6,8]), (10,{'kind':'power', 'mil':[10,12]}),
                              (10,{'kind':'ground', 'mil':[10,11]})]:
            for layer in c.COPPER:
                with self.subTest(minimum=minimum, layer=layer):
                    short = segment((0,0), (1,0), minimum, layer)
                    narrow = dict(short, LineWidth=minimum-1)
                    self.assertFalse(issues(board(short), widths={'IO':rule}))
                    self.assertEqual(issues(board(narrow), widths={'IO':rule}), ['width'])
                    self.assertIn('width', issues(board(short), widths={'IO':rule}, plan=board(narrow)))
        by_layer = {'kind':'power', 'layers':{'1':[10], '15':[12]}}
        self.assertFalse(issues(board(dict(self.left, LineWidth=12, Layer=15)), widths={'IO':by_layer}))
        for bad in ({'kind':'power', 'mil':[9]}, {'kind':'power', 'mil':[10.5]},
                    {'kind':'ground', 'layers':{'1':[9]}}, {'kind':'ground', 'mil':[10.5]},
                    {'kind':'power', 'layers':{'15':[8]}}, {'layers':{'1':[5]}},
                    {'kind':'other', 'mil':[8]}):
            with self.subTest(rule=bad), self.assertRaises(ValueError):
                issues(board(self.left), widths={'IO':bad})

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

    def test_layer_rules(self):
        top = dict(self.left, LineWidth=5.3)
        bottom = dict(self.left, Layer=2)
        profile = {'mil':[5.3], 'evidence':'stackup-A, L1'}
        for kind in ('differential', 'impedance'):
            widths = {'IO': {'kind':kind, 'layers': {'1':profile, '2':[8]}}}
            self.assertFalse(issues(board(top,bottom), widths=widths))
            for wrong in (dict(top,Layer=2), self.left):
                self.assertEqual(issues(board(wrong), widths=widths), ['width'])
            self.assertEqual(issues(board(dict(top, Layer=15)), widths=widths), ['unmapped_layer'])
        self.assertFalse(issues(board(bottom), widths={'IO':{'layers':{'2':[8]}}}))
        for bad in ({}, {'3':[8]}, {'01':[8]}, {'1':[5]}, {'1':[5.3]}, {'2':{'mil':[5.3]}},
                    {'1':dict(profile,evidence='  ')}, {'1':dict(profile,mil=[0])}):
            with self.subTest(layers=bad), self.assertRaises(ValueError):
                issues(board(top), widths={'IO': {'kind':'impedance', 'layers':bad}})
        for bad in ({'layers':{'1':profile}}, {'kind':'signal', 'layers':{'1':profile}},
                    {'kind':'power', 'layers':{'1':profile}}, dict(profile,kind='power'),
                    dict(profile,kind='impedance'), {'kind':'differential', 'mil':[5.3]}):
            with self.subTest(rule=bad), self.assertRaises(ValueError):
                issues(board(top), widths={'IO':bad})

    def test_native(self):
        line = dict(net='IO', layer=1, startX=0, startY=0, endX=40, endY=0, lineWidth=8,
                    primitiveId='line1')
        via = dict(net='IO', x=40, y=0, diameter=18, holeDiameter=12, viaType=0)
        raw = dict(Line=[line], Via=[via], Pad=[], Polyline=[dict(layer=3)], Arc=[])
        plan = dict(board(self.left), vias=[self.via])
        r = c.audit(raw, {'IO':[8]}, 'mil', plan)
        self.assertEqual((r['errors'],r['review'],r['via_comparison']), ([],[],'compared'))
        raw = dict(raw, unit='mil')
        self.assertEqual(issues(plan, plan=raw), [])
        for bad in (dict(raw, lines=[]), dict(raw, vias=[]), dict(raw, Arc=[dict(layer=1)]),
                    dict(raw, Line=[dict(line, Net='IO')]), dict(raw, Polyline=[dict(layer=15)])):
            with self.assertRaises(ValueError):
                issues(bad)
        pad = dict(net='IO', x=40, y=0, layer=1, pad=['RECT',16,10], rotation=0)
        doc = dict(raw, Line=[line,self.up], Via=[], Pad=[pad])
        self.assertEqual(issues(doc, 'review'), ['contact_turn'])

    def test_via_compare(self):
        original = dict(board(self.left), vias=[self.via])
        other = dict(self.via, X=10)
        mm = dict(board(segment((0,0),(1.016,0),0.2032)), unit='mm',
                  vias=[dict(self.via,X=1.016,Diameter=0.4572,HoleDiameter=0.3048)])
        self.assertFalse(issues(mm, plan=original))
        for vias in ([], [self.via,other], [other], [dict(self.via, Y=12)],
                     [dict(self.via,Net='VCC')], [dict(self.via,HoleDiameter=10)],
                     [dict(self.via,Diameter=22)]):
            with self.subTest(vias=vias):
                self.assertIn('via_plan_delta', issues(dict(original,vias=vias), plan=original))
        for vias in ([self.via,self.via], [dict(self.via,ViaType=1)],
                     [dict(self.via,HoleDiameter=18)], [dict(self.via,Net='')]):
            with self.assertRaises(ValueError):
                issues(dict(original,vias=vias))

    def test_missing_via_context(self):
        original = dict(board(self.left), vias=[self.via])
        legacy = dict(unit='mil', lines=[self.left])
        r = c.audit(original, {'IO':[8]}, plan=legacy)
        self.assertEqual((r['errors'],r['via_comparison']), ([], 'no_plan_vias'))
        self.assertIn(dict(issue='missing_context',source='plan',field='vias'), r['review'])
        self.assertIn('missing_via_readback', issues(legacy, plan=original))
        self.assertIn('via_plan_delta', issues(original, plan=board(self.left)))
        partial = dict(original, vias=[dict(Net='IO',X=40,Y=0,Diameter=18)])
        r = c.audit(original, {'IO':[8]}, plan=partial)
        self.assertEqual((r['errors'], r['via_comparison']), ([], 'partial'))
        self.assertEqual(r['review'][0]['field'], 'holeDiameter')
        self.assertIn('via_plan_delta', issues(dict(original,vias=[dict(self.via,Diameter=20)]), plan=partial))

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

    def test_pad_entry_width(self):
        pad = dict(net='IO', x=0, y=0, layer=1, pad=['RECT',22,11.8], rotation=0)
        widths = {'IO':[12,14]}
        def review(pin, start=(0,0), end=(40,0), width=14):
            doc = dict(board(segment(start,end,width)), pads=[pin])
            report = c.audit(doc, widths)
            self.assertFalse(report['errors'])
            return report['review']
        self.assertFalse(review(pad, width=12))
        entry, = review(pad, (40,0), (0,0))
        self.assertEqual((entry['issue'],entry['pad_at'],entry['width'],entry['pad_span_mil']),
                         ('pad_entry_width',(0,0),14,11.8))
        for change in [dict(rotation=90),dict(net='OTHER'),dict(layer=2)]:
            self.assertFalse(review(dict(pad, **change)))
        self.assertFalse(review(pad, end=(4,0)))  # Entirely inside the pad.
        self.assertFalse(review(pad, (-40,0), (40,0)))  # No endpoint on this pad.
        self.assertFalse(review(pad, end=(0,40)))
        self.assertTrue(review(dict(pad,layer=12,rotation=90), end=(0,40)))
        self.assertTrue(review(dict(pad,rotation=45), end=(40,40)))
        self.assertFalse(review(dict(pad,rotation=45), end=(-40,40)))
        via = dict(self.via, Diameter=12, HoleDiameter=6)
        self.assertFalse(issues(dict(board(dict(self.left,LineWidth=14)),vias=[via]), 'review', widths))

    def test_pad_projections(self):
        for form, w, span in [('RECT',16,26/2**0.5), ('OVAL',16,10+6/2**0.5),
                              ('ELLIPSE',16,178**0.5), ('ELLIPSE',10,10)]:
            pin = dict(net='IO', x=0, y=0, layer=12, pad=[form,w*0.0254,0.254], rotation=45)
            line = segment((0,0), (1,0), 20*0.0254, layer=15)
            doc = dict(unit='mm', lines=[line], vias=[], parts=[dict(pins=[pin])])
            entry, = c.audit(doc, {'IO':[20]})['review']
            self.assertEqual(entry['issue'], 'pad_entry_width')
            self.assertAlmostEqual(entry['pad_span_mil'], span)

    def test_ic_supply_entry(self):
        pin = dict(net='IO', x=0, y=0, layer=2, pad=['RECT',22,11], rotation=0, finePitchIcPin=True)
        for kind in ('power', 'ground'):
            widths = {'IO': {'kind':kind, 'layers':{'2':[10,11,12,14]}}}
            for span, width, target in [(11,10,11), (11,11,None), (11.8,12,None), (11.8,14,12)]:
                part = dict(pins=[dict(pin,pad=['RECT',22,span])])
                doc = dict(board(segment((40,0),(0,0),width,2)), parts=[part])
                report = c.audit(doc, widths)
                self.assertFalse(report['errors'])
                self.assertEqual([(i['issue'],i['target_mil']) for i in report['review']],
                                 [('pad_entry_width',target)] if target else [])
        # 轴线随封装旋转，单位换算后半档向上取整。
        mm = dict(board(segment((0,0),(1,1),0.254,2)), unit='mm',
                  pads=[dict(pin,rotation=-45,pad=['OVAL',0.3683,0.6])])
        widths = {'IO':{'kind':'power','mil':[10,15]}}
        self.assertEqual(c.audit(mm,widths)['review'][0]['target_mil'],15)
        # 焊盘更窄时仍提示超宽，不建议低于电源下限的档位。
        mm['pads'][0]['pad'] = ['OVAL',0.21,0.6]
        entry, = c.audit(mm,widths)['review']
        self.assertEqual(entry['issue'],'pad_entry_width')
        self.assertNotIn('target_mil',entry)

    def test_ic_entry_scope(self):
        pin = dict(net='IO', x=0, y=0, layer=1, pad=['RECT',22,11], rotation=0, finePitchIcPin=True)
        doc = dict(board(segment((0,0),(40,0),10)), pads=[pin])
        widths = {'IO': {'kind':'power', 'mil':[10,11]}}
        for change in [dict(rotation=90),dict(y=1),dict(rotation=45),dict(layer=2),
                       dict(net='OTHER'),dict(pad=['RECT',18,18]),dict(finePitchIcPin=False)]:
            self.assertFalse(issues(dict(doc,pads=[dict(pin,**change)]),'review',widths))
        for a,b in [((0,0),(40,40)), ((-40,0),(40,0)), ((0,0),(4,0))]:
            self.assertFalse(issues(dict(doc,lines=[segment(a,b,10)]),'review',widths))
        for width, rule in [(6,[6]), (5.3,{'kind':'impedance','layers':{'1':{'mil':[5.3],'evidence':'L1'}}})]:
            report = c.audit(dict(doc,lines=[segment((0,0),(40,0),width)]),{'IO':rule})
            self.assertEqual((report['errors'],report['review']), ([],[]))
        # 直引经电容焊盘到孔，电容端可以沿用 IC 档，也能独立选档。
        cap = dict(net='IO', x=40, y=0, layer=1, pad=['RECT',18,22], rotation=0)
        for width in (10,11):
            branch = board(segment((0,0),(40,0),11),segment((40,0),(70,0),width))
            report = c.audit(dict(branch,pads=[pin,cap],vias=[dict(self.via,X=70)]),widths)
            self.assertEqual((report['errors'],report['review']), ([],[]))
        with self.assertRaises(ValueError):
            c.audit(dict(doc,pads=[dict(pin,finePitchIcPin='false')]),widths)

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

    def test_precision(self):
        plan = board(self.left)
        read = board(segment((0.0001,-0.0001),(40.000000123,-0.0001)))
        widths = {'IO':[8]}
        strict = c.audit(read,widths,plan=plan)
        self.assertEqual([e['issue'] for e in strict['errors']], ['plan_delta']*4)
        r = c.audit(read,widths,plan=plan,coord_tol_mil=0.0001)
        self.assertFalse(r['errors'])
        shifts = r['coord_shifts']['endpoint']
        self.assertEqual((shifts['count'],shifts['tolerance_count'],shifts['max_component_mil']),
                         (2,2,0.0001))
        self.assertEqual(shifts['matches'][0]['delta_mil'], (0.0001,-0.0001))
        self.assertEqual(shifts['matches'][1]['actual_at'][0], 40.000000123)
        read = board(dict(self.left,EndX=40.000100001))
        self.assertTrue(c.audit(read,widths,plan=plan,coord_tol_mil=0.0001)['errors'])
        noise = board(dict(self.left,EndX=40.00000000000001))
        r = c.audit(noise,widths,plan=plan)
        self.assertFalse(r['errors'])
        self.assertEqual(r['coord_shifts']['endpoint']['float_noise'],1)
        for bad in (-1,0.00101,float('inf'),float('nan'),True):
            with self.assertRaises(ValueError):
                c.audit(read,widths,plan=plan,coord_tol_mil=bad)
        with self.assertRaises(ValueError):
            c.audit(read,widths,coord_tol_mil=0.0001)

    def test_tolerance_is_local(self):
        plan = board(self.left)
        widths = {'IO':[8,9], 'OTHER':[8]}
        def audit(read):
            return c.audit(read,widths,plan=plan,coord_tol_mil=0.001)
        split = board(segment((20,0),(0.001,0)),segment((40.001,0),(20,0)))
        self.assertFalse(audit(split)['errors'])
        # An internal gap must never cancel inside the readback alone.
        split['lines'][1]['EndX'] = 20.0001
        self.assertTrue(audit(split)['errors'])
        for change in (dict(Net='OTHER'),dict(Layer=2),dict(LineWidth=9),dict(LineWidth=8.0005),
                       dict(EndX=0,EndY=40),dict(EndX=-40),dict(EndX=39.99899)):
            r = audit(board(dict(self.left, StartX=0.0001, **change)))
            self.assertIn('plan_delta', [e['issue'] for e in r['errors']])
        self.assertTrue(audit(board(self.left,self.left))['errors'])
        # No endpoint pair may be reused across two parallel lines.
        near = board(self.left,segment((0,0.0002),(40,0.0002)))
        for read, expected in ((plan,near),(near,plan)):
            r = c.audit(read,widths,plan=expected,coord_tol_mil=0.001)
            self.assertIn('ambiguous_coord',[e['issue'] for e in r['errors']])
        broken = dict(plan,Fill=[dict(layer=1,complexPolygon={'polygon':[0,0,'L',10,0,10,4]})])
        self.assertIn('boundary_slope',[e['issue'] for e in audit(broken)['errors']])

    def test_tolerant_vias(self):
        doc = lambda *vias: dict(board(self.left),vias=list(vias))
        plan = doc(self.via)
        widths = {'IO':[8]}
        move = dict(self.via,X=40.0001,Y=-0.0001)
        def audit(read, expected=plan):
            return c.audit(read,widths,plan=expected,coord_tol_mil=0.0001)
        r = audit(doc(move))
        self.assertFalse(r['errors'])
        self.assertEqual(r['coord_shifts']['via']['matches'][0]['delta_mil'],(0.0001,-0.0001))
        for read in (doc(),doc(dict(move,X=40.0001001)),doc(dict(move,Net='OTHER')),
                     doc(dict(move,Diameter=18.01)),doc(dict(move,HoleDiameter=12.01))):
            self.assertIn('via_plan_delta',[e['issue'] for e in audit(read)['errors']])
        both = doc(self.via,move)
        for read, expected in ((plan,both),(both,plan)):
            r = audit(read,expected)
            self.assertIn('ambiguous_coord',[e['issue'] for e in r['errors']])
            self.assertEqual(r['coord_shifts']['via']['count'],0)

    def test_cli_tolerance(self):
        with tempfile.TemporaryDirectory() as tmp:
            files = [Path(tmp)/name for name in ('rules.json','read.json','plan.json')]
            for path, obj in zip(files,({'IO':[8]},board(dict(self.left,EndX=40.0001)),board(self.left))):
                path.write_text(json.dumps(obj))
            for tol,code in (('0',1),('0.0001',0),('0.00101',2)):
                run = subprocess.run([sys.executable,'-B',c.__file__,*files[:2],'--plan',files[2],
                                      '--coord-tol-mil',tol], capture_output=True, text=True)
                self.assertEqual(run.returncode,code,run.stderr)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            limits, snapshot = Path(tmp)/'widths.json', Path(tmp)/'in.json'
            for expect, config, data in ((2,'{"IO":[7],"IO":[8]}',board(self.left)),
                                         (2,'{"IO":[5]}',board(dict(self.left,LineWidth=5))),
                                         (2,'{"IO":{"kind":"power","mil":[8]}}',board(self.left)),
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
