"""Independent viewer invariants. Set SIM_VIEWER_CHROME for local headless UI checks."""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from sim import Grid, Order, Slot, World, arena, viewer
from sim.run import run
from sim.viewer.__main__ import generate, parser


def custom(hidden=False):
    world = World(Grid.plain(36, 18), [Slot(2, stock=(4, 5, 6, 7)), Slot(7, stock=(799, 3, 9, 2))],
                  seed=771, hz=4, limit_s=12, trace=False)
    knight = world.spawn(2, 'knight', (5, 9))
    if hidden:
        world.spawn(7, 'castle', (30, 10), garrison=7)
        world.resource('gold', (31, 4), 7777)
        world.losses[7, 'pikeman'] = 33
        world.produced[7, 'militia'] = 27
    world.spawn(7, 'villager', (8, 9))
    world.resource('wood', (4, 8), 55)
    world.issue({2: [Order(knight, 'move', point=(21, 9))]})
    return world


class ViewerTests(unittest.TestCase):
    def test_single_seat_payload_is_invariant_to_unseen_units_and_internal_ids(self):
        left = viewer.capture(custom(), seat=2)
        right = viewer.capture(custom(True), seat=2)
        self.assertEqual(left, right)
        self.assertEqual(viewer.render(left), viewer.render(right))
        view = right['frames'][0]['views']['2']
        self.assertEqual(set(right['frames'][0]['views']), {'2'})
        self.assertEqual([p['owner'] for p in view['stats']], ['2'])
        self.assertEqual(view['stats'][0]['stock'], (4, 5, 6, 7))
        self.assertEqual([r['kind'] for r in view['nodes']], ['wood'])
        self.assertNotIn('7777', json.dumps(view))
        contact, = [u for u in view['units'] if u['owner'] == '7']
        self.assertEqual(contact['id'], 'c1')
        self.assertFalse({'queue', 'sight', 'crew', 'order', 'maxHp'} & contact.keys())
        self.assertFalse({'castle', 'pikeman', 'militia'} & {u['kind'] for u in view['units']})

    def test_seen_then_lost_entities_do_not_appear_as_current_contacts(self):
        world = custom(True)
        report = viewer.capture(world, seat=2)
        end = report['frames'][-1]['views']['2']
        self.assertTrue(world.observe(2).memory)
        self.assertTrue(world.observe(2).resources)
        self.assertFalse(end['nodes'])
        self.assertEqual([u['kind'] for u in end['units']], ['knight'])

    def test_mixed_views_are_exact_single_seat_projections(self):
        complete = viewer.capture(custom(True))
        private = viewer.capture(custom(True), seat=7)
        for full, one in zip(complete['frames'], private['frames'], strict=True):
            self.assertEqual(full['tick'], one['tick'])
            self.assertEqual(full['views']['7'], one['views']['7'])
            self.assertEqual(len(full['views']['ref']['stats']), 2)
        ref = complete['frames'][0]['views']['ref']
        self.assertEqual(len(ref['nodes']), 2)
        self.assertIn('castle', {u['kind'] for u in ref['units']})
        self.assertEqual(ref['stats'][1]['lost']['pikeman'], 33)
        self.assertEqual(ref['stats'][1]['trained']['militia'], 27)

    def test_controller_clock_and_final_frame_are_preserved(self):
        cfg = arena.Arena(arena.Army('knight:2'), arena.Army('pikeman:3'), limit_s=40)
        baseline, bots = arena.setup(cfg, seed=103, trace=False)
        run(baseline, bots)
        world, bots = arena.setup(cfg, seed=103, trace=False)
        record = viewer.capture(world, bots, every=7, mode='arena')
        self.assertEqual(world.checksum(), baseline.checksum())
        self.assertEqual(record['frames'][0]['tick'], 0)
        self.assertEqual(record['frames'][-1]['tick'], world.tick)
        frames = record['frames']
        self.assertEqual(len(frames), len({f['tick'] for f in frames}))
        self.assertTrue(any(p['lost'] for p in frames[-1]['views']['ref']['stats']))
        window = viewer.capture(custom(), every=10, until=3)
        self.assertEqual([s['tick'] for s in window['frames']], [0, 12])
        self.assertEqual(window['stop'], 'sample')

    def test_commands_cover_arena_multi_seat_and_manual_map(self):
        def args(*argv):
            return parser().parse_args([*argv, '--output', 'example.html'])

        duel = generate(args('arena', '--left', 'galley:2', '--right', 'galley',
                             '--terrain', 'water', '--seconds', '2'))
        self.assertTrue(all(set(row) == {'~'} for row in duel['terrain']))
        group = generate(args('match', '--teams', '1,1,2', '--terrain', 'coast', '--seconds', '90'))
        self.assertEqual(set(group['frames'][0]['views']), {'ref', '1', '2', '3'})
        self.assertEqual([s['team'] for s in group['frames'][0]['views']['ref']['stats']], [1, 1, 2])
        stats = [f['views']['1']['stats'][0] for f in group['frames']]
        self.assertTrue(any(s['pending'] for s in stats))
        self.assertTrue(any(s['trained'] for s in stats))
        self.assertTrue(any('~' in row for row in group['terrain']))
        example = str(viewer.HERE.parent/'examples/shore.json')
        shore = generate(args('scenario', example, '--seat', '2', '--seconds', '3',
                              '--rules', str(viewer.HERE.parent/'reference.json')))
        self.assertEqual(set(shore['frames'][0]['views']), {'2'})
        self.assertEqual(shore['frames'][-1]['tick'], 3*shore['hz'])

    def test_invalid_controls_or_excess_size_are_rejected(self):
        for opts in (dict(seat=9), dict(every=0), dict(every=1.5), dict(mode='native')):
            self.assertRaises(ValueError, viewer.capture, custom(), **opts)
        with patch.object(viewer, 'MAX_BYTES', 10):
            self.assertRaisesRegex(ValueError, 'increase --every', viewer.capture, custom())

    def test_offline_html_hash_and_untrusted_text(self):
        report = viewer.capture(custom(), every=3)
        payload = '</script><script>window.unwanted=1</script>&\u2028'
        report['frames'][0]['views']['ref']['units'][0]['kind'] = payload
        page = viewer.render(report)
        self.assertNotIn(payload, page)
        record = re.search(r'<script type="application/json" id="record">(.*?)</script>', page, re.S)
        self.assertEqual(json.loads(record[1])['frames'][0]['views']['ref']['units'][0]['kind'], payload)
        script = re.search(r'<script>(.*?)</script>', page, re.S)[1]
        expected = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
        self.assertIn("script-src 'sha256-"+expected+"'", page)
        self.assertIn("connect-src 'none'", page)
        self.assertNotIn('innerHTML', script)
        self.assertNotRegex(page, r'<(?:img|script|link)\s+[^>]*(?:href|src)=')
        with TemporaryDirectory() as tmp:
            dest = Path(tmp)/'result.html'
            viewer.save(report, dest)
            self.assertEqual(dest.read_text(encoding='utf8'), page)
            self.assertRaises(FileExistsError, viewer.save, report, dest)
            self.assertRaises(ValueError, viewer.save, report, dest.with_suffix('.js'))


# This harness exercises only freshly generated, offline HTML in a temporary profile.
INTERACTION = """
(() => {
 const get = id => document.getElementById(id);
 const check = (condition,name) => { if (!condition) throw Error(name); };
 const signal = text => {
   document.body.dataset.check=text;
   if (window !== parent) parent.postMessage(text,'*');
 };
 const change = (id,value,kind='change') => {
   get(id).value=value;
   get(id).dispatchEvent(new Event(kind));
 };
 try {
   check(document.documentElement.scrollWidth<=window.innerWidth, 'page-overflow');
   check(get('view').value==='ref' && get('stats').children.length===2, 'referee');
   check(get('entity').textContent.includes('城堡'), 'referee-structure');
   change('view','2');
   check(!get('entity').textContent.includes('城堡') && get('stats').children.length===1, 'projection');
   check(get('veil').getAttribute('visibility')==='visible', 'fog');
   check(get('sensors').children.length===1, 'own-sight');
   get('sight').click();
   check(!get('sensors').children.length, 'toggle-sight');
   get('grid').click();
   check(get('squares').getAttribute('opacity')==='0', 'grid');
   change('entity',get('entity').options[get('entity').options.length-1].value);
   check(get('details').textContent.includes('55'), 'resource');
   get('in').click();
   check(get('map').classList.contains('zoomed'), 'zoom');
   get('fit').click();
   change('time',get('time').max,'input');
   check(get('entity').options.length===1 && !get('details').textContent.includes('55'), 'lost');
   get('prev').click();
   check(get('time').value==='11','previous');
   get('next').click();
   check(get('time').value==='12','next');
   change('view','ref');
   check(get('stats').children.length===2 && get('entity').textContent.includes('城堡'), 'switch-back');
   change('time',0,'input');
   change('speed','16');
   get('play').click();
   setTimeout(()=>{
     const advanced=Number(get('time').value)>0;
     if (get('play').getAttribute('aria-label')==='暂停') get('play').click();
     signal(advanced && get('play').getAttribute('aria-label')==='播放' ? 'ok' : 'playback');
   },300);
 } catch (error) { signal(error.message); }
})();
"""


@unittest.skipUnless(os.environ.get('SIM_VIEWER_CHROME'), 'optional headless browser integration')
class ViewerBrowserTests(unittest.TestCase):
    def test_desktop_and_mobile(self):
        reader = Path.read_text

        def with_probe(path, **kw):
            return reader(path, **kw)+(INTERACTION if path.name == 'viewer.js' else '')

        with patch.object(Path, 'read_text', with_probe):
            page = viewer.render(viewer.capture(custom(True)))
        mobile = ('<!doctype html><body style="margin:0"><script>'
                  'addEventListener("message",e=>document.body.dataset.check=e.data)</script>'
                  '<iframe width="390" height="844" style="border:0" srcdoc="'+html.escape(page)+'"></iframe>')
        for contents in (page, mobile):
            with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                folder = Path(tmp)
                site = folder/'diagnostic.html'
                site.write_text(contents, encoding='utf8')
                result = subprocess.run([
                    os.environ['SIM_VIEWER_CHROME'], '--headless=new', '--disable-background-networking',
                    '--disable-sync', '--disable-default-apps', '--disable-extensions', '--disable-component-update',
                    '--no-default-browser-check', '--no-first-run', '--disable-gpu', '--window-size=1200,800',
                    '--user-data-dir='+str(folder/'profile'), '--virtual-time-budget=1400', '--dump-dom',
                    site.as_uri()], capture_output=True, timeout=30,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.assertEqual(result.returncode, 0)
                body = re.search(r'<body[^>]*>', result.stdout.decode('utf8'))
                self.assertIsNotNone(body)
                self.assertIn('data-check="ok"', body[0])
