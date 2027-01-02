"""Offline tests for referee-only 2D aura rendering in sim.viewer."""
from __future__ import annotations

import base64, hashlib, json, re, shutil, subprocess, unittest
from copy import deepcopy
from pathlib import Path

from sim import Grid, Slot, World, viewer

VIEWER_JS = Path(viewer.HERE) / 'viewer.js'

NODE_HARNESS = r"""
const fs=require('fs'), vm=require('vm'), ids=new Map(), reads=[];
function mk(tag, id) {
  const cls=new Set(), attrs={};
  const el={tag, id:id||'', attrs, children:[], parentNode:null, style:{}, dataset:{}, textContent:'', title:'',
    value:'', checked:true, disabled:false, hidden:false, scrollTop:0, scrollLeft:0, clientWidth:400, clientHeight:200, offsetWidth:80,
    classList:{add:c=>cls.add(c), remove:c=>cls.delete(c), contains:c=>cls.has(c),
      toggle:(c,f)=>(f===undefined?!cls.has(c):!!f)?(cls.add(c),true):(cls.delete(c),false)},
    setAttribute(k,v){attrs[k]=String(v); if(k==='id'){el.id=String(v); ids.set(el.id,el);}},
    getAttribute:k=>Object.hasOwn(attrs,k)?attrs[k]:null, removeAttribute:k=>{delete attrs[k];},
    append(...xs){for(const x of xs){if(x&&typeof x==='object'){x.parentNode=el; el.children.push(x);} else el.children.push(String(x));}},
    appendChild(x){el.append(x); return x;},
    insertBefore(x,ref){const i=el.children.indexOf(ref); x.parentNode=el; if(i<0) el.children.push(x); else el.children.splice(i,0,x); return x;},
    replaceChildren(...xs){el.children=[]; el.append(...xs); if(el.id==='metric'&&xs.length&&!xs.some(o=>o.value===el.value)) el.value=xs[0].value;},
    add(o){el.children.push(o); if(!el.value) el.value=o.value;},
    addEventListener(){}, remove(){}, querySelector:()=>null, getBoundingClientRect:()=>({left:0,right:100,width:100})};
  if (id) ids.set(id, el); return el;
}
const clip=mk('g'), mainEl=mk('main');
clip.append(mk('g','ground'),mk('g','forest'),mk('rect','squares'),mk('rect','veil'),mk('g','sensors'),mk('g','pieces'));
mk('script','record').textContent=fs.readFileSync(0,'utf8');
const OrigParse=JSON.parse;
const trackedParse=s=>{
  const obj=OrigParse(s);
  for (let i=0;i<(obj?.frames?.length||0);i++) for (const [k,v] of Object.entries(obj.frames[i].views||{})) {
    if (!Object.hasOwn(v,'auras')) continue;
    const val=v.auras;
    Object.defineProperty(v,'auras',{enumerable:true,configurable:true,get(){reads.push(i+':'+k); return val;}});
  }
  return obj;
};
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'), {
  document:{getElementById:id=>ids.has(id)?ids.get(id):(id==='impacts'||id==='flights'||id==='auras'?null:mk('div',id)),
    createElement:t=>mk(t), createElementNS:(_n,t)=>mk(t), querySelector:s=>s==='main'?mainEl:mk('div'), addEventListener(){}},
  Option:function(text,value){return {text,value:String(value)};}, ResizeObserver:class{observe(){}},
  location:{hash:''}, setTimeout:()=>0, clearTimeout(){}, BigInt, Math, Number, String, Array, Object, Set, Map, RegExp, Boolean,
  JSON:{...JSON, parse:trackedParse},
});
const textOf=e=>typeof e==='string'?e:(e.textContent||'')+e.children.map(textOf).join('');
const dump=e=>!e?null:e.children.map(c=>({tag:c.tag,attrs:c.attrs,children:c.children.map(n=>({tag:n.tag,attrs:n.attrs,text:n.textContent||''}))}));
const tips=()=>ids.get('legend').children.filter(c=>c&&c.title).map(c=>c.title);
const snap=()=>({layers:clip.children.map(c=>c.id), auras:dump(ids.get('auras')),
  auraLayerAttrs:ids.get('auras')?ids.get('auras').attrs:null, legend:textOf(ids.get('legend')), tips:tips()});
const take=()=>{const r=reads.slice(); reads.length=0; return r;};
const out={f0:snap(), reads_f0:take()};
ids.get('in').onclick(); out.zoomed=snap(); take(); ids.get('fit').onclick(); take();
if (ids.get('time').max>=1) {
  ids.get('time').oninput({target:{value:'1'}}); out.f1=snap(); out.reads_f1=take();
  ids.get('time').oninput({target:{value:'0'}}); out.f0_again=snap(); take();
}
if (ids.get('view').children.some(o=>o.value==='ref') && ids.get('view').children.some(o=>o.value==='2')) {
  ids.get('view').value='2'; ids.get('view').onchange(); out.seat2=snap(); out.reads_seat2=take();
  ids.get('view').value='ref'; ids.get('view').onchange(); out.ref_back=snap(); take();
}
ids.get('showTrends').onclick(); out.trends=snap(); out.reads_trends=take();
ids.get('showMap').onclick(); out.map_back=snap(); take();
process.stdout.write(JSON.stringify(out));
"""


def _base_record(seat=None):
    world = World(Grid.plain(24, 14), [Slot(1), Slot(2), Slot(11)], seed=19, hz=4, limit_s=2, trace=False)
    for owner, kind, pos in ((1, 'archer', (4.5, 6.5)), (2, 'skirmisher', (18.5, 6.5)), (11, 'knight', (11.5, 10.5))):
        world.spawn(owner, kind, pos)
    return viewer.capture(world, interval=1, seat=seat)


def _run_node(record: dict) -> dict:
    proc = subprocess.run(['node', '-e', NODE_HARNESS, str(VIEWER_JS)], input=json.dumps(record, ensure_ascii=False),
                          capture_output=True, text=True, encoding='utf-8', check=True, timeout=15)
    return json.loads(proc.stdout)


class AuraLayerTests(unittest.TestCase):
    def test_legacy_security_export_and_impact_legend_wording(self):
        legacy, private = _base_record(), _base_record(seat=2)
        for rec in (legacy, private):
            for f in rec['frames']:
                self.assertNotIn('auras', f)
                self.assertTrue(all('auras' not in v for v in f['views'].values()))
        page_a, page_b = viewer.render(legacy), viewer.render(legacy)
        self.assertEqual(page_a, page_b)
        self.assertEqual(viewer.render(private), viewer.render(private))
        script = re.search(r'<script>(.*?)</script>', page_a, re.S)[1]
        digest = base64.b64encode(hashlib.sha256(script.encode('utf8')).digest()).decode('ascii')
        self.assertIn("script-src 'sha256-" + digest + "'", page_a)
        self.assertIn("connect-src 'none'", page_a)
        for bad in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'eval('):
            self.assertNotIn(bad, script)
        self.assertNotRegex(page_a, r'<(?:img|script|link)\s+[^>]*(?:href|src)=')
        self.assertIn('误击或波及', script)
        self.assertNotIn('溅射', script)

    @unittest.skipUnless(shutil.which('node'), 'node required for offline JS verification')
    def test_js_syntax_legacy_and_single_seat_export(self):
        proc = subprocess.run(['node', '--check', str(VIEWER_JS)], capture_output=True, text=True, encoding='utf-8', timeout=10)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        spoof = deepcopy(_base_record(seat=2))
        spoof['frames'][0]['views']['2']['auras'] = [{'name': '泄露', 'owner': 2, 'pos': [18.5, 6.5], 'radius': 3.0, 'affected': [[18.5, 6.5]]}]
        for rec in (_base_record(), _base_record(seat=2), spoof):
            res = _run_node(rec)
            self.assertEqual(res['f0']['layers'], ['ground', 'forest', 'squares', 'veil', 'sensors', 'pieces'])
            self.assertIsNone(res['f0']['auras'])
            self.assertEqual(res['reads_f0'], [])
            self.assertNotIn('光环', res['f0']['legend'])

    @unittest.skipUnless(shutil.which('node'), 'node required for offline JS verification')
    def test_referee_auras_zoom_jump_seat_switch_and_strict_isolation(self):
        rec = deepcopy(_base_record())
        rec['frames'][0]['views']['ref']['auras'] = [
            {'name': '战旗加速', 'owner': 1, 'pos': [4.5, 6.5], 'radius': 3.5, 'affected': [[5.5, 6.5], [4.5, 8.0]]},
            {'name': '高地恢复', 'owner': 11, 'pos': [11.5, 10.5], 'radius': 2.0, 'affected': []},
        ]
        rec['frames'][0]['views']['ref']['impacts'] = [{'point': [8.0, 7.0], 'owner': 2, 'radius': 1.2, 'result': 'indirect'}]
        rec['frames'][0]['views']['2']['auras'] = [{'name': '泄露光环', 'owner': 2, 'pos': [18.5, 6.5], 'radius': 3.0, 'affected': [[18.5, 6.5]]}]
        res = _run_node(rec)
        f0 = res['f0']
        self.assertEqual(f0['layers'], ['ground', 'forest', 'squares', 'veil', 'auras', 'sensors', 'pieces', 'impacts', 'flights'])
        self.assertEqual(f0['auraLayerAttrs']['pointer-events'], 'none')
        self.assertEqual([a['attrs']['data-owner'] for a in f0['auras']], ['1', '11'])
        self.assertEqual([a['attrs']['data-affected'] for a in f0['auras']], ['2', '0'])
        rings = [c for c in f0['auras'][0]['children'] if c['attrs'].get('class') == 'aura-range']
        marks = [c for c in f0['auras'][0]['children'] if c['attrs'].get('class') == 'aura-target']
        self.assertEqual((len(rings), 'stroke-dasharray' in rings[0]['attrs']), (1, True))
        self.assertLess(float(rings[0]['attrs']['fill-opacity']), 0.2)
        self.assertEqual([(float(m['attrs']['cx']), float(m['attrs']['cy'])) for m in marks], [(5.5, 6.5), (4.5, 8.0)])
        self.assertEqual([c for c in f0['auras'][1]['children'] if c['attrs'].get('class') == 'aura-target'], [])
        self.assertIn('光环 2（受影响 2）', f0['legend'])
        self.assertTrue(any('战旗加速' in t and '高地恢复' in t for t in f0['tips']))
        self.assertTrue(any('误击或波及' in t and '溅射' not in t for t in f0['tips']))
        self.assertNotIn('NaN', json.dumps(f0))
        zring = [c for c in res['zoomed']['auras'][0]['children'] if c['attrs'].get('class') == 'aura-range'][0]
        self.assertEqual((float(rings[0]['attrs']['r']), float(zring['attrs']['r'])), (3.5, 3.5))
        self.assertLess(float(zring['attrs']['stroke-width']), float(rings[0]['attrs']['stroke-width']))
        self.assertEqual((res['f1']['auras'], '光环' in res['f1']['legend'], res['f0_again']), ([], False, f0))
        self.assertEqual((res['seat2']['auras'], '光环' in res['seat2']['legend'], res['reads_seat2'], res['ref_back']), ([], False, [], f0))
        self.assertEqual((res['trends']['auras'], res['reads_trends'], res['map_back']), ([], [], f0))
        stats_res = _run_node(dict(rec, startPage='stats'))
        self.assertEqual((stats_res['reads_f0'], stats_res['f0']['auras']), ([], None))

    @unittest.skipUnless(shutil.which('node'), 'node required for offline JS verification')
    def test_malformed_untrusted_and_boundary_degradation(self):
        rec, payload = deepcopy(_base_record()), '</script><svg onload=alert(1)>&\u2028'
        rec['frames'][0]['views']['ref']['auras'] = [
            None, 42, {'name': 'bad-pos', 'owner': 1, 'pos': [1], 'radius': 2.0, 'affected': []},
            {'name': 'neg-r', 'owner': 1, 'pos': [3, 4], 'radius': -1, 'affected': [[3, 4]]},
            {'name': 'bool-r', 'owner': 1, 'pos': [3, 4], 'radius': True, 'affected': []},
            {'name': 'zero-empty', 'owner': 1, 'pos': [3, 4], 'radius': 0, 'affected': []},
            {'name': 'zero-hit', 'owner': 2, 'pos': [6, 6], 'radius': 0, 'affected': [[6, 6]]},
            {'name': payload, 'owner': -1, 'pos': [3, 4], 'radius': 2.5, 'affected': [[4, 4], None, [1], ['x', 2]]},
            {'name': 'bad-aff', 'owner': 1, 'pos': [8, 8], 'radius': 1.5, 'affected': 'bad'},
        ]
        rec['frames'][1]['views']['ref']['auras'] = 'bad'
        self.assertNotIn(payload, viewer.render(rec))
        res = _run_node(rec)
        auras = res['f0']['auras']
        self.assertEqual(len(auras), 3)
        self.assertEqual([c['attrs'].get('class') for c in auras[0]['children'] if c['tag'] == 'circle'], ['aura-target'])
        self.assertNotIn('data-owner', auras[1]['attrs'])
        self.assertEqual((auras[1]['attrs']['data-affected'], auras[2]['attrs']['data-affected']), ('1', '0'))
        self.assertIn('</script><svg onload=alert(1)>', auras[1]['children'][0]['text'])
        self.assertEqual(res['f1']['auras'], [])


if __name__ == '__main__':
    unittest.main()
