"""Offline tests for viewer elevation, shallows, cliffs and fog-safe dynamic forest."""
from __future__ import annotations

import base64
from copy import deepcopy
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

from sim import Grid, Order, Rules, Slot, World, viewer
from sim.landscape import layout
from sim.match import Match, openings


def _extract_json(page: str) -> str:
    match = re.search(r'<script type="application/json" id="record">(.*?)</script>', page, re.S)
    assert match is not None
    return match[1]


def _decode(page: str) -> dict:
    return json.loads(_extract_json(page))


def _digest(page: str) -> str:
    return hashlib.sha256(page.encode('utf8')).hexdigest()


def _landscape_grid() -> Grid:
    rows = [
        '..........~..........',
        '..........~..........',
        '....##....~..........',
        '....#.....=..........',
        '..........=..........',
        '..........~..........',
        '..........~..........',
        '..........~..........',
    ]
    heights = [
        [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        [0, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        [0, 1, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0],
        [0, 1, 2, 3, 1, 0, 0, 0, 0, 0, 0, 0, 0, 1, 2, 1, 0, 0, 0, 0, 0],
        [0, 0, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    ]
    return Grid(rows, heights=heights)


def _forest_world(*, grid_forest=(), seat2_forest=(), seat7_forest=(), with_landscape=False) -> World:
    grid = _landscape_grid() if with_landscape else Grid.plain(24, 12)
    world = World(grid, [Slot(2, stock=(10, 20, 30, 40)), Slot(7, stock=(50, 60, 70, 80))],
                  seed=101, hz=4, limit_s=4, trace=False)
    world.spawn(2, 'villager', (2.5, 5.5))
    world.spawn(7, 'villager', (18.5, 5.5))
    if grid_forest:
        world.grid.set_forest(grid_forest)
    if seat2_forest:
        world.routes[2].set_forest(seat2_forest)
    if seat7_forest:
        world.routes[7].set_forest(seat7_forest)
    return world


def _mutating_controller(world: World, schedule: dict[int, tuple]):
    """Apply scripted grid/route forest changes on controller ticks without touching unit actions."""
    def decide(_view):
        step = schedule.get(world.tick)
        if step is not None:
            ref_cells, seat2_cells, seat7_cells = step
            if ref_cells is not None:
                world.grid.set_forest(ref_cells)
            if seat2_cells is not None:
                world.routes[2].set_forest(seat2_cells)
            if seat7_cells is not None:
                world.routes[7].set_forest(seat7_cells)
        return []
    return decide


class ViewerLandscapeTests(unittest.TestCase):
    def test_flat_map_and_empty_forest_omit_optional_fields(self):
        ref_record = viewer.capture(_forest_world())
        seat_record = viewer.capture(_forest_world(), seat=2)
        self.assertNotIn('heights', ref_record)
        self.assertNotIn('heights', seat_record)
        for record in (ref_record, seat_record):
            for frame_data in record['frames']:
                for view in frame_data['views'].values():
                    self.assertNotIn('forest', view)
                    self.assertEqual(set(view), {'units', 'stats', 'nodes'})
        seat_json = _extract_json(viewer.render(seat_record))
        self.assertNotIn('"heights"', seat_json)
        self.assertNotIn('"forest"', seat_json)

    def test_public_heights_and_surface_tiles_export_identically_for_ref_and_seat(self):
        ref_record = viewer.capture(_forest_world(with_landscape=True))
        seat_record = viewer.capture(_forest_world(with_landscape=True), seat=2)
        self.assertEqual(ref_record['terrain'], seat_record['terrain'])
        self.assertEqual(ref_record['heights'], seat_record['heights'])
        self.assertTrue(any('=' in row for row in ref_record['terrain']))
        self.assertTrue(any('#' in row for row in ref_record['terrain']))
        self.assertEqual(max(max(row) for row in ref_record['heights']), 3)
        self.assertEqual(ref_record['heights'][3][3], 3)

        # Also verify integration with sim.landscape.layout output.
        book = dict(openings(), landscape={
            'enabled': True,
            'safe_radius': 5,
            'hills': {'count_per_seat': 1, 'max_height': 2, 'radius': 4, 'cliffs': 1},
            'river': {'enabled': True, 'width': 2, 'fords': 2, 'ford_width': 2, 'meander': 1.5},
            'forests': {'groves_per_seat': 1, 'min_size': 4, 'max_size': 6, 'wood_per_tree': 100},
            'minerals': {'gold_per_seat': 1, 'stone_per_seat': 1, 'cluster_size': 2},
        })
        cfg = Match(teams=(1, 2), terrain='open', spacing=26, limit_s=4, hz=2)
        grid, homes, nodes = layout(cfg, reverse=False, book=book, seed=7)
        slots = [Slot(i, team, stock=book['stock']) for i, team in enumerate(cfg.teams, 1)]
        world = World(grid, slots, seed=7, rules=Rules.load(), hz=2, limit_s=2, trace=False)
        for seat_id, pos in homes.items():
            world.spawn(seat_id, 'villager', (pos[0] + 0.5, pos[1] + 0.5))
        forest_cells = set()
        for kind, pos, amount, medium, blocks in nodes:
            world.resource(kind, pos, amount, medium=medium)
            if blocks:
                forest_cells.add((int(pos[0]), int(pos[1])))
        self.assertTrue(forest_cells)
        world.grid.set_forest(forest_cells)
        captured = viewer.capture(world)
        self.assertIn('heights', captured)
        self.assertEqual(captured['heights'], [list(r) for r in grid.heights])
        self.assertEqual(captured['frames'][0]['views']['ref']['forest'],
                         [[x, y] for x, y in sorted(forest_cells, key=lambda c: (c[1], c[0]))])
        for seat_key in ('1', '2'):
            self.assertNotIn('forest', captured['frames'][0]['views'][seat_key])

    def test_unseen_forest_changes_do_not_change_seat_digest_while_ref_updates(self):
        # Initial forest appears on tick 0; controller at tick 0/4/8 updates ticks 4/8/12.
        unseen_initial = {(14, 2), (15, 2), (16, 2)}
        unseen_schedule = {
            0: ({(15, 2), (16, 2)}, None, {(15, 2), (16, 2)}),
            4: ({(16, 2)}, None, set()),
            8: (set(), None, None),
        }

        # Case A: seat 2 has no known forest; unseen grid & seat 7 forest mutate repeatedly.
        world_hidden = _forest_world(grid_forest=unseen_initial, seat7_forest={(15, 2)}, with_landscape=True)
        world_clean = _forest_world(with_landscape=True)
        seat_hidden = viewer.capture(world_hidden, {2: _mutating_controller(world_hidden, unseen_schedule)},
                                     interval=1, seat=2)
        seat_clean = viewer.capture(world_clean, interval=1, seat=2)
        self.assertGreater(world_hidden.grid.revision, 0)
        self.assertEqual(world_clean.grid.revision, 0)
        self.assertEqual(seat_hidden, seat_clean)
        self.assertEqual(_digest(viewer.render(seat_hidden)), _digest(viewer.render(seat_clean)))
        self.assertNotIn('revision', json.dumps(seat_hidden))
        for frame_data in seat_hidden['frames']:
            self.assertNotIn('forest', frame_data['views']['2'])

        # Case B: seat 2 has its own known memory forest; unseen changes still leave digest invariant.
        known = {(2, 2), (3, 2)}
        world_known_a = _forest_world(grid_forest=known | {(15, 6), (16, 6)}, seat2_forest=known,
                                      seat7_forest={(15, 6)}, with_landscape=True)
        world_known_b = _forest_world(grid_forest=known, seat2_forest=known, with_landscape=True)
        unseen_plus_known = {
            0: (known | {(16, 6)}, None, {(16, 6)}),
            4: (known, None, set()),
        }
        seat_known_a = viewer.capture(
            world_known_a, {2: _mutating_controller(world_known_a, unseen_plus_known)}, interval=1, seat=2)
        seat_known_b = viewer.capture(world_known_b, interval=1, seat=2)
        self.assertEqual(seat_known_a, seat_known_b)
        self.assertEqual(_digest(viewer.render(seat_known_a)), _digest(viewer.render(seat_known_b)))
        self.assertEqual(seat_known_a['frames'][0]['views']['2']['forest'], [[2, 2], [3, 2]])

        # Referee recording observes every dynamic grid.forest transition and matches single-seat projection.
        world_ref = _forest_world(grid_forest=unseen_initial, seat7_forest={(15, 2)}, with_landscape=True)
        full = viewer.capture(world_ref, {2: _mutating_controller(world_ref, unseen_schedule)}, interval=1)
        ref_series = [f['views']['ref'].get('forest') for f in full['frames']]
        self.assertEqual(ref_series[0], [[14, 2], [15, 2], [16, 2]])
        self.assertEqual(ref_series[1], [[15, 2], [16, 2]])
        self.assertEqual(ref_series[2], [[16, 2]])
        self.assertIsNone(ref_series[3])
        self.assertNotIn('forest', full['frames'][3]['views']['ref'])
        for full_frame, single_frame in zip(full['frames'], seat_hidden['frames'], strict=True):
            self.assertEqual(full_frame['views']['2'], single_frame['views']['2'])

    def test_seat_known_forest_tracks_route_memory_only(self):
        # Even when world.grid.forest is cleared in fog, seat 2 keeps its remembered route forest
        # until world.routes[2] itself is updated; seat 7 remains strictly isolated.
        world = _forest_world(
            grid_forest={(3, 4), (4, 4), (17, 4)},
            seat2_forest={(3, 4), (4, 4)},
            seat7_forest={(17, 4)},
        )
        schedule = {
            0: (set(), {(4, 4)}, {(17, 4)}),
            4: ({(19, 4)}, set(), {(17, 4), (19, 4)}),
        }
        full = viewer.capture(world, {2: _mutating_controller(world, schedule)}, interval=1)
        f0, f1, f2 = full['frames'][0]['views'], full['frames'][1]['views'], full['frames'][2]['views']

        self.assertEqual(f0['ref']['forest'], [[3, 4], [4, 4], [17, 4]])
        self.assertEqual(f0['2']['forest'], [[3, 4], [4, 4]])
        self.assertEqual(f0['7']['forest'], [[17, 4]])

        # At tick 4, referee forest is empty (omitted), while seat 2 still remembers (4, 4).
        self.assertNotIn('forest', f1['ref'])
        self.assertEqual(f1['2']['forest'], [[4, 4]])
        self.assertEqual(f1['7']['forest'], [[17, 4]])

        # At tick 8, seat 2 cleared its memory (omitted), while referee & seat 7 have (19, 4).
        self.assertEqual(f2['ref']['forest'], [[19, 4]])
        self.assertNotIn('forest', f2['2'])
        self.assertEqual(f2['7']['forest'], [[17, 4], [19, 4]])

    def test_legacy_record_and_referee_markers_remain_compatible(self):
        legacy = viewer.capture(_forest_world())
        self.assertNotIn('heights', legacy)
        self.assertNotIn('forest', legacy['frames'][0]['views']['ref'])
        page = viewer.render(legacy)
        decoded = _decode(page)
        self.assertNotIn('heights', decoded)
        self.assertNotIn('forest', decoded['frames'][0]['views']['ref'])

        # Referee markers preserve heights and dynamic forest, and single-seat stays rejected.
        rich = viewer.capture(_forest_world(grid_forest={(3, 5)}, seat2_forest={(3, 5)}, with_landscape=True))
        tagged = viewer.marked(rich, [
            {'tick': 0, 'label': '初始地形', 'note': '高地、浅滩与动态林带'},
            {'tick': rich['frames'][-1]['tick'], 'label': '结束'},
        ])
        self.assertEqual(tagged['heights'], rich['heights'])
        self.assertEqual(tagged['frames'][0]['views']['ref']['forest'], [[3, 5]])
        self.assertEqual(_decode(viewer.render(tagged))['heights'], rich['heights'])

        private = viewer.capture(_forest_world(grid_forest={(3, 5)}, seat2_forest={(3, 5)}, with_landscape=True), seat=2)
        self.assertRaises(ValueError, viewer.marked, private, [{'tick': 0, 'label': '禁止'}])

    def test_reject_malformed_and_injected_landscape_fields(self):
        base = viewer.capture(_forest_world(grid_forest={(3, 5)}, with_landscape=True))
        w = len(base['terrain'][0])
        h = len(base['terrain'])

        bad_heights = [
            None,
            '0',
            base['heights'][:-1],
            [row[:-1] for row in base['heights']],
            [[-1] + row[1:] for row in base['heights']],
            [[True] + row[1:] for row in base['heights']],
            [[1.5] + row[1:] for row in base['heights']],
            [['</script><svg onload=alert(1)>'] + row[1:] for row in base['heights']],
        ]
        for invalid in bad_heights:
            tampered = deepcopy(base)
            tampered['heights'] = invalid
            with self.subTest(heights=invalid):
                self.assertRaises(ValueError, viewer.render, tampered)

        bad_forests = [
            None,
            '[[0,0]]',
            {'0': [0, 0]},
            [[1]],
            [[1, 2, 3]],
            [[True, 0]],
            [[0, 1.5]],
            [[-1, 0]],
            [[w, 0]],
            [[0, h]],
            [['0" onload="alert(1)', 0]],
            [['</script><script>alert(1)</script>', 0]],
        ]
        for invalid in bad_forests:
            tampered = deepcopy(base)
            tampered['frames'][0]['views']['ref']['forest'] = invalid
            with self.subTest(forest=invalid):
                self.assertRaises(ValueError, viewer.render, tampered)

        # Untrusted printable text in other fields still escapes cleanly alongside landscape data.
        payload = '</script><script>window.pwn=1</script>&\u2028\u2029'
        escaped = deepcopy(base)
        escaped['frames'][0]['views']['ref']['units'][0]['kind'] = payload
        page = viewer.render(escaped)
        self.assertNotIn(payload, page)
        self.assertEqual(_decode(page)['frames'][0]['views']['ref']['units'][0]['kind'], payload)

    def test_rendered_page_structure_security_and_chinese_legend_hooks(self):
        record = viewer.capture(_forest_world(grid_forest={(3, 5)}, seat2_forest={(3, 5)}, with_landscape=True))
        page = viewer.render(record)
        script = re.search(r'<script>(.*?)</script>', page, re.S)[1]
        expected_hash = base64.b64encode(hashlib.sha256(script.encode('utf8')).digest()).decode('ascii')
        self.assertIn("script-src 'sha256-" + expected_hash + "'", page)
        self.assertIn("connect-src 'none'", page)
        for forbidden in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'eval('):
            self.assertNotIn(forbidden, script)
        self.assertNotRegex(page, r'<(?:img|script|link)\s+[^>]*(?:href|src)=')

        # Layer order: ground -> forest -> squares -> veil -> sensors -> pieces
        ground_pos = page.index('<g id="ground"></g>')
        forest_pos = page.index('<g id="forest"></g>')
        veil_pos = page.index('<rect id="veil"')
        pieces_pos = page.index('<g id="pieces"></g>')
        self.assertLess(ground_pos, forest_pos)
        self.assertLess(forest_pos, veil_pos)
        self.assertLess(veil_pos, pieces_pos)

        for pattern_id in ('id="shallow"', 'id="ford"', 'id="rock"', 'id="canopy"'):
            self.assertIn(pattern_id, page)
        for label in ('地势', '浅滩', '悬崖', '树木阻挡'):
            self.assertIn(label, script)


LANDSCAPE_PROBE = """
(() => {
 const $ = id => document.getElementById(id);
 const check = (ok, name) => { if (!ok) throw Error(name); };
 const signal = text => {
   document.body.dataset.check = text;
   if (window !== parent) parent.postMessage(text, '*');
 };
 const change = (id, value, kind='change') => {
   $(id).value = value;
   $(id).dispatchEvent(new Event(kind));
 };
 try {
   check(document.documentElement.scrollWidth <= window.innerWidth, 'overflow');
   check(document.querySelectorAll('#ground [data-elevation]').length >= 3, 'elevation-layers');
   check(!!document.querySelector('#ground [data-terrain="shallow"]'), 'shallow-layer');
   check(!!document.querySelector('#ground [data-terrain="cliff"]'), 'cliff-layer');
   const legend0 = $('legend').textContent;
   check(legend0.includes('地势 0–3') && legend0.includes('浅滩') && legend0.includes('悬崖'), 'static-legend');
   check(legend0.includes('树木阻挡 2') && $('forest').children.length > 0, 'ref-forest-0');
   change('time', '1', 'input');
   check($('legend').textContent.includes('树木阻挡 1'), 'ref-forest-1');
   change('time', '2', 'input');
   check(!$('legend').textContent.includes('树木阻挡') && $('forest').children.length === 0, 'ref-forest-cleared');
   change('time', '0', 'input');
   change('view', '2');
   check(!$('legend').textContent.includes('树木阻挡') && $('forest').children.length === 0, 'seat2-no-leak');
   check($('legend').textContent.includes('地势 0–3') && $('legend').textContent.includes('浅滩'), 'seat2-public-terrain');
   change('view', '7');
   check($('legend').textContent.includes('树木阻挡 1') && $('forest').children.length > 0, 'seat7-memory');
   $('in').click();
   check($('map').classList.contains('zoomed'), 'zoom');
   $('fit').click();
   check(document.documentElement.scrollWidth <= window.innerWidth, 'overflow-end');
   signal('ok');
 } catch (error) { signal(error.message); }
})();
"""


@unittest.skipUnless(os.environ.get('SIM_VIEWER_CHROME'), 'optional headless browser integration')
class ViewerLandscapeBrowserTests(unittest.TestCase):
    def test_landscape_desktop_and_mobile(self):
        world = _forest_world(grid_forest={(14, 2), (15, 2)}, seat7_forest={(15, 2)}, with_landscape=True)
        schedule = {
            0: ({(15, 2)}, None, {(15, 2)}),
            4: (set(), None, set()),
        }
        record = viewer.capture(world, {2: _mutating_controller(world, schedule)}, interval=1)
        reader = Path.read_text

        def with_probe(path, **kw):
            return reader(path, **kw) + (LANDSCAPE_PROBE if path.name == 'viewer.js' else '')

        with patch.object(Path, 'read_text', with_probe):
            page = viewer.render(record)
        mobile = ('<!doctype html><body style="margin:0"><script>'
                  'addEventListener("message",e=>document.body.dataset.check=e.data)</script>'
                  '<iframe width="390" height="844" style="border:0" srcdoc="' + html.escape(page) + '"></iframe>')
        for contents in (page, mobile):
            with TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                folder = Path(tmp)
                site = folder / 'landscape.html'
                site.write_text(contents, encoding='utf8')
                result = subprocess.run([
                    os.environ['SIM_VIEWER_CHROME'], '--headless=new', '--disable-background-networking',
                    '--disable-sync', '--disable-default-apps', '--disable-extensions', '--disable-component-update',
                    '--no-default-browser-check', '--no-first-run', '--disable-gpu', '--window-size=1200,800',
                    '--user-data-dir=' + str(folder / 'profile'), '--virtual-time-budget=1400', '--dump-dom',
                    site.as_uri()], capture_output=True, timeout=30,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                self.assertEqual(result.returncode, 0)
                body = re.search(r'<body[^>]*>', result.stdout.decode('utf8'))
                self.assertIsNotNone(body)
                self.assertIn('data-check="ok"', body[0])
