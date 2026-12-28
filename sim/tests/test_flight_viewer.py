"""Offline tests for projectile flights and impact rendering in sim.viewer."""
from __future__ import annotations

import base64, hashlib, json, re, shutil, subprocess, unittest
from copy import deepcopy
from pathlib import Path

from sim import Grid, Slot, World, viewer

VIEWER_JS = Path(viewer.HERE) / 'viewer.js'

NODE_HARNESS = r"""
const fs=require('fs'), vm=require('vm'), ids=new Map();
function mk(tag, id) {
  const cls=new Set(), attrs={};
  const el={tag, id:id||'', attrs, children:[], parentNode:null, style:{}, dataset:{}, textContent:'',
    value:'', checked:true, disabled:false, hidden:false, scrollTop:0, scrollLeft:0, clientWidth:400, clientHeight:200, offsetWidth:80,
    classList:{add:c=>cls.add(c), remove:c=>cls.delete(c), contains:c=>cls.has(c),
      toggle:(c,f)=>(f===undefined?!cls.has(c):!!f)?(cls.add(c),true):(cls.delete(c),false)},
    setAttribute(k,v){attrs[k]=String(v); if(k==='id'){el.id=String(v); ids.set(el.id,el);}},
    getAttribute:k=>Object.hasOwn(attrs,k)?attrs[k]:null, removeAttribute:k=>{delete attrs[k];},
    append(...xs){for(const x of xs){if(x&&typeof x==='object'){x.parentNode=el; el.children.push(x);} else el.children.push(String(x));}},
    appendChild(x){el.append(x); return x;}, replaceChildren(...xs){el.children=[]; el.append(...xs);},
    add(o){el.children.push(o); if(!el.value) el.value=o.value;},
    addEventListener(){}, remove(){}, querySelector:()=>null, getBoundingClientRect:()=>({left:0,right:100,width:100})};
  if (id) ids.set(id, el); return el;
}
const clip=mk('g'), mainEl=mk('main');
clip.append(mk('g','ground'),mk('g','forest'),mk('rect','squares'),mk('rect','veil'),mk('g','sensors'),mk('g','pieces'));
mk('script','record').textContent=fs.readFileSync(0,'utf8');
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'), {
  document:{getElementById:id=>ids.has(id)?ids.get(id):(id==='impacts'||id==='flights'?null:mk('div',id)),
    createElement:t=>mk(t), createElementNS:(_n,t)=>mk(t), querySelector:s=>s==='main'?mainEl:mk('div'), addEventListener(){}},
  Option:function(text,value){return {text,value:String(value)};}, ResizeObserver:class{observe(){}},
  location:{hash:''}, setTimeout:()=>0, clearTimeout(){}, BigInt, Math, Number, String, Array, Object, Set, Map, JSON, RegExp, Boolean,
});
const textOf=e=>typeof e==='string'?e:(e.textContent||'')+e.children.map(textOf).join('');
const dump=e=>!e?null:e.children.map(c=>({tag:c.tag,attrs:c.attrs,children:c.children.map(n=>({tag:n.tag,attrs:n.attrs}))}));
const snap=()=>({layers:clip.children.map(c=>c.id), flights:dump(ids.get('flights')), impacts:dump(ids.get('impacts')), legend:textOf(ids.get('legend'))});
const out={f0:snap()};
ids.get('in').onclick(); out.zoomed=snap(); ids.get('fit').onclick();
ids.get('time').oninput({target:{value:'1'}}); out.f1=snap();
ids.get('time').oninput({target:{value:'0'}}); out.f0_again=snap();
if (ids.get('view').children.some(o=>o.value==='2')) {
  ids.get('view').value='2'; ids.get('view').onchange(); out.seat2=snap();
  ids.get('view').value='ref'; ids.get('view').onchange(); out.ref_back=snap();
}
process.stdout.write(JSON.stringify(out));
"""


def _base_record():
    world = World(Grid.plain(24, 14), [Slot(1), Slot(2), Slot(11)], seed=17, hz=4, limit_s=2, trace=False)
    for owner, kind, pos in ((1, 'archer', (4.5, 6.5)), (2, 'skirmisher', (18.5, 6.5)), (11, 'knight', (11.5, 10.5))):
        world.spawn(owner, kind, pos)
    return viewer.capture(world, interval=1)


def _run_node(record: dict) -> dict:
    proc = subprocess.run(['node', '-e', NODE_HARNESS, str(VIEWER_JS)], input=json.dumps(record, ensure_ascii=False),
                          capture_output=True, text=True, encoding='utf-8', check=True, timeout=15)
    return json.loads(proc.stdout)


class FlightViewerTests(unittest.TestCase):
    def test_legacy_render_security_and_determinism(self):
        legacy = _base_record()
        for f in legacy['frames']:
            self.assertFalse({'flights', 'impacts'} & f.keys())
            for v in f['views'].values():
                self.assertFalse({'flights', 'impacts'} & v.keys())
        page_a, page_b = viewer.render(legacy), viewer.render(legacy)
        self.assertEqual(page_a, page_b)
        script = re.search(r'<script>(.*?)</script>', page_a, re.S)[1]
        digest = base64.b64encode(hashlib.sha256(script.encode('utf8')).digest()).decode('ascii')
        self.assertIn("script-src 'sha256-" + digest + "'", page_a)
        self.assertIn("connect-src 'none'", page_a)
        for bad in ('innerHTML', 'outerHTML', 'eval('):
            self.assertNotIn(bad, script)
        self.assertNotRegex(page_a, r'<(?:img|script|link)\s+[^>]*(?:href|src)=')

    @unittest.skipUnless(shutil.which('node'), 'node required for offline JS verification')
    def test_js_syntax_and_legacy_no_op(self):
        proc = subprocess.run(['node', '--check', str(VIEWER_JS)], capture_output=True, text=True, encoding='utf-8', timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        f0 = _run_node(_base_record())['f0']
        self.assertEqual(f0['layers'], ['ground', 'forest', 'squares', 'veil', 'sensors', 'pieces'])
        self.assertEqual((f0['flights'], f0['impacts']), (None, None))
        self.assertNotIn('弹道', f0['legend'])

    @unittest.skipUnless(shutil.which('node'), 'node required for offline JS verification')
    def test_flights_impacts_zoom_timeline_and_fog_isolation(self):
        flights = [
            {'id': 'u1:1', 'pos': [5.0, 6.5], 'aim': [12.0, 6.5], 'owner': 1, 'mode': 'line'},
            {'id': 'u2:2', 'pos': [17.0, 6.5], 'aim': [8.0, 7.0], 'owner': 2, 'mode': 'ground'},
            {'id': 'u11:3', 'pos': [11.5, 10.5], 'aim': [16.5, 10.5], 'owner': 11, 'mode': 'pierce'},
            {'id': 'u11:4', 'pos': [9.0, 4.0], 'aim': [9.0, 4.0], 'owner': 11, 'mode': 'line'},
        ]
        impacts = [
            {'point': [12.0, 6.5], 'owner': 1, 'radius': 0.8, 'result': 'hit'},
            {'point': [8.0, 7.0], 'owner': 2, 'radius': 1.5, 'result': 'indirect'},
            {'point': [14.0, 4.0], 'owner': 11, 'radius': 0.6, 'result': 'miss'},
            {'point': [15.0, 4.0], 'owner': 11, 'radius': 0.0, 'result': 'miss'},
        ]
        for placement in ('view', 'frame'):
            with self.subTest(placement=placement):
                rec = deepcopy(_base_record())
                target = rec['frames'][0]['views']['ref'] if placement == 'view' else rec['frames'][0]
                target['flights'], target['impacts'] = flights, impacts
                res = _run_node(rec)
                f0 = res['f0']
                self.assertEqual(f0['layers'][-3:], ['pieces', 'impacts', 'flights'])
                self.assertEqual([n['attrs']['data-mode'] for n in f0['flights']], ['line', 'ground', 'pierce', 'line'])
                self.assertEqual([n['attrs']['data-owner'] for n in f0['flights']], ['1', '2', '11', '11'])
                self.assertEqual([n['attrs']['data-result'] for n in f0['impacts']], ['hit', 'indirect', 'miss', 'miss'])
                self.assertIn('弹道 4', f0['legend'])
                self.assertIn('落点 4', f0['legend'])
                self.assertNotIn('NaN', json.dumps(f0))
                r0, sw0 = float(f0['impacts'][1]['children'][0]['attrs']['r']), float(f0['impacts'][1]['children'][0]['attrs']['stroke-width'])
                r1, sw1 = float(res['zoomed']['impacts'][1]['children'][0]['attrs']['r']), float(res['zoomed']['impacts'][1]['children'][0]['attrs']['stroke-width'])
                self.assertEqual((r0, r1), (1.5, 1.5))
                self.assertLess(sw1, sw0)
                self.assertEqual(f0['impacts'][2]['children'][0]['attrs']['fill'], 'none')
                self.assertEqual([c['tag'] for c in f0['impacts'][3]['children']], ['path'])
                self.assertEqual((res['f1']['flights'], res['f1']['impacts']), ([], []))
                self.assertEqual(res['f0_again'], f0)
                self.assertEqual((res['seat2']['flights'], res['seat2']['impacts']), ([], []))
                self.assertEqual(res['ref_back'], f0)

    @unittest.skipUnless(shutil.which('node'), 'node required for offline JS verification')
    def test_malformed_and_boundary_degradation(self):
        rec = deepcopy(_base_record())
        ref0 = rec['frames'][0]['views']['ref']
        ref0['flights'] = [
            None, 42, {'pos': [1], 'aim': [2, 3], 'owner': 1, 'mode': 'line'},
            {'pos': ['x', 1], 'aim': [2, 3], 'owner': 1, 'mode': 'line'},
            {'id': '</script><svg>', 'pos': [2, 3], 'aim': [6, 3], 'owner': -1, 'mode': 'weird'},
        ]
        ref0['impacts'] = [
            'bad', {'point': [3, 4], 'owner': 1, 'radius': -1, 'result': 'hit'},
            {'point': [3, 4], 'owner': 1, 'radius': True, 'result': 'hit'},
            {'point': [3, 4], 'owner': 1, 'radius': 0.5, 'result': 'bogus'},
            {'point': [5, 5], 'owner': 'bad', 'result': 'miss'},
        ]
        rec['frames'][1]['views']['ref']['flights'], rec['frames'][1]['views']['ref']['impacts'] = 'bad', None
        self.assertNotIn('</script><svg>', viewer.render(rec))
        res = _run_node(rec)
        self.assertEqual(len(res['f0']['flights']), 1)
        self.assertEqual(res['f0']['flights'][0]['attrs']['data-mode'], 'line')
        self.assertNotIn('data-owner', res['f0']['flights'][0]['attrs'])
        self.assertEqual([n['attrs']['data-result'] for n in res['f0']['impacts']], ['miss'])
        self.assertEqual((res['f1']['flights'], res['f1']['impacts']), ([], []))


if __name__ == '__main__':
    unittest.main()
