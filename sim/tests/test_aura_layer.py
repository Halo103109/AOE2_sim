"""Offline tests for the referee-only aura layer in sim.viewer (no GUI, node optional)."""
from __future__ import annotations

import json, shutil, subprocess, unittest
from copy import deepcopy
from pathlib import Path

from sim import Grid, Slot, World, viewer

VIEWER_JS = Path(viewer.HERE) / 'viewer.js'

HARNESS = r"""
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
    insertBefore(x,r){x.parentNode=el; const i=el.children.indexOf(r); el.children.splice(i<0?el.children.length:i,0,x); return x;},
    add(o){el.children.push(o); if(!el.value) el.value=o.value;},
    addEventListener(){}, remove(){}, querySelector:()=>null, getBoundingClientRect:()=>({left:0,right:100,width:100})};
  if (id) ids.set(id, el); return el;
}
const clip=mk('g'), mainEl=mk('main');
clip.append(mk('g','ground'),mk('g','forest'),mk('rect','squares'),mk('rect','veil'),mk('g','sensors'),mk('g','pieces'));
mk('script','record').textContent=fs.readFileSync(0,'utf8');
const lazy=new Set(['impacts','flights','auras']);
vm.runInNewContext(fs.readFileSync(process.argv[1],'utf8'), {
  document:{getElementById:id=>ids.has(id)?ids.get(id):(lazy.has(id)?null:mk('div',id)),
    createElement:t=>mk(t), createElementNS:(_n,t)=>mk(t), querySelector:s=>s==='main'?mainEl:mk('div'), addEventListener(){}},
  Option:function(text,value){return {text,value:String(value)};}, ResizeObserver:class{observe(){}},
  location:{hash:''}, setTimeout:()=>0, clearTimeout(){}, BigInt, Math, Number, String, Array, Object, Set, Map, JSON, RegExp, Boolean,
});
const textOf=e=>typeof e==='string'?e:(e.textContent||'')+e.children.map(textOf).join('');
const dump=e=>!e?null:e.children.map(g=>({attrs:g.attrs,kids:g.children.map(n=>({tag:n.tag,attrs:n.attrs,text:n.textContent}))}));
const snap=()=>({layers:clip.children.map(c=>c.id), auras:dump(ids.get('auras')), legend:textOf(ids.get('legend'))});
const view=v=>{ids.get('view').value=v; ids.get('view').onchange();};
const out={f0:snap()};
ids.get('in').onclick(); out.zoomed=snap(); ids.get('fit').onclick();
ids.get('time').oninput({target:{value:'1'}}); out.f1=snap();
ids.get('time').oninput({target:{value:'0'}}); out.f0_again=snap();
view('2'); out.seat2=snap(); view('ref'); out.ref_back=snap();
process.stdout.write(JSON.stringify(out));
"""

AURAS = [
    {'name': '号令<b>', 'owner': 1, 'pos': [5.0, 6.5], 'radius': 3.0, 'affected': [[4.5, 6.5], [6.0, 7.0]]},
    {'name': 'x', 'owner': 11, 'pos': [11.5, 10.5], 'radius': 0.0, 'affected': [[11.5, 10.5]]},
]


def _record():
    world = World(Grid.plain(24, 14), [Slot(1), Slot(2), Slot(11)], seed=17, hz=4, limit_s=2, trace=False)
    for owner, kind, pos in ((1, 'archer', (4.5, 6.5)), (2, 'skirmisher', (18.5, 6.5)), (11, 'knight', (11.5, 10.5))):
        world.spawn(owner, kind, pos)
    return viewer.capture(world, interval=1)


def _node(record):
    proc = subprocess.run(['node', '-e', HARNESS, str(VIEWER_JS)], input=json.dumps(record, ensure_ascii=False),
                          capture_output=True, text=True, check=True, timeout=15)
    return json.loads(proc.stdout)


def _kids(group, cls):
    return [k for k in group['kids'] if k['attrs'].get('class') == cls]


class AuraSourceTests(unittest.TestCase):
    def test_legend_wording_and_safe_render(self):
        script = VIEWER_JS.read_text(encoding='utf8')
        self.assertNotIn('溅射', script)
        self.assertIn('误击或波及', script)
        rec = _record()
        rec['frames'][0]['views']['ref']['auras'] = [{'name': '</script><svg onload=1>', 'owner': 1,
                                                     'pos': [1, 1], 'radius': 1, 'affected': []}]
        before = deepcopy(rec)
        page = viewer.render(rec)
        self.assertNotIn('</script><svg', page)
        self.assertEqual(page, viewer.render(rec))
        self.assertEqual(rec, before)


@unittest.skipUnless(shutil.which('node'), 'node required for offline JS verification')
class AuraLayerTests(unittest.TestCase):
    def test_legacy_record_has_no_aura_layer(self):
        f0 = _node(_record())['f0']
        self.assertIsNone(f0['auras'])
        self.assertNotIn('光环', f0['legend'])

    def test_referee_render_zoom_timeline_and_seat_clear(self):
        rec = _record()
        rec['frames'][0]['views']['ref']['auras'] = deepcopy(AURAS)
        res = _node(rec)
        f0 = res['f0']
        self.assertEqual(f0['layers'], ['ground', 'forest', 'squares', 'veil', 'sensors', 'auras', 'pieces'])
        self.assertEqual([g['attrs'].get('data-owner') for g in f0['auras']], ['1', '11'])
        big, flat = f0['auras']
        ring = _kids(big, 'aura-radius')[0]['attrs']
        self.assertEqual((ring['r'], ring['fill-opacity']), ('3', '0.04'))
        self.assertIn('stroke-dasharray', ring)
        self.assertEqual([(k['attrs']['cx'], k['attrs']['cy']) for k in _kids(big, 'aura-hit')], [('4.5', '6.5'), ('6', '7')])
        self.assertIn('号令<b>', big['kids'][0]['text'])
        self.assertEqual((_kids(flat, 'aura-radius'), len(_kids(flat, 'aura-hit'))), ([], 1))
        self.assertIn('光环 2 · 受益 3', f0['legend'])
        zring = _kids(res['zoomed']['auras'][0], 'aura-radius')[0]['attrs']
        self.assertEqual(zring['r'], '3')
        self.assertLess(float(zring['stroke-width']), float(ring['stroke-width']))
        self.assertEqual(res['f1']['auras'], [])
        self.assertNotIn('光环', res['f1']['legend'])
        self.assertEqual(res['f0_again'], f0)
        self.assertEqual(res['seat2']['auras'], [])
        self.assertNotIn('光环', res['seat2']['legend'])
        self.assertEqual(res['ref_back'], f0)
        self.assertEqual(_node(rec), res)

    def test_only_views_ref_is_read(self):
        rec = _record()
        rec['frames'][0]['auras'] = deepcopy(AURAS)
        for key, v in rec['frames'][0]['views'].items():
            if key != 'ref':
                v['auras'] = deepcopy(AURAS)
        res = _node(rec)
        for k in ('f0', 'seat2', 'ref_back'):
            self.assertIsNone(res[k]['auras'], k)
            self.assertNotIn('光环', res[k]['legend'])

    def test_malformed_entries_degrade(self):
        rec = _record()
        rec['frames'][0]['views']['ref']['auras'] = [
            None, 7, 'x', {'pos': [1], 'radius': 1}, {'pos': [1, 2], 'radius': -1}, {'pos': [1, 2], 'radius': True},
            {'pos': [1, 2]}, {'pos': ['a', 2], 'radius': 1},
            {'name': 'n' * 80 + ' ', 'owner': 'bad', 'pos': [2, 3], 'radius': 1.5,
             'affected': [[1, 1], [2], None, ['x', 1], [3, 3]]},
            {'name': 5, 'owner': 2, 'pos': [4, 4], 'radius': 2, 'affected': 'bad'},
        ]
        rec['frames'][1]['views']['ref']['auras'] = {'not': 'a list'}
        res = _node(rec)
        first, second = res['f0']['auras']
        self.assertNotIn('data-owner', first['attrs'])
        self.assertEqual(first['attrs']['data-affected'], '2')
        self.assertEqual(len(_kids(first, 'aura-hit')), 2)
        self.assertTrue(first['kids'][0]['text'].startswith('n' * 32 + ' · '))
        self.assertEqual((second['attrs']['data-affected'], second['kids'][0]['text'][:2]), ('0', '光环'))
        self.assertNotIn('NaN', json.dumps(res))
        self.assertEqual(res['f1']['auras'], [])


if __name__ == '__main__':
    unittest.main()
