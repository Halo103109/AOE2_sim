"""Offline tests for per-seat civilization and age CLI options in sim.viewer."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unittest

from sim import Rules, viewer
from sim.match import openings
from sim.viewer.__main__ import generate, main, parser


def _synthetic_rules_doc():
    data = Rules.load().export()
    data['label'] = 'synthetic-viewer-seats-v1'
    data['techs']['feudal']['effects'] = [{'targets': ['archer'], 'add': {'hp': 12}}]
    data['techs']['castle_age']['effects'] = [{'targets': ['archer'], 'add': {'hp': 18}}]
    data['civilizations'] = {
        'alpha': {
            'housing': 10,
            'effects': [
                {'targets': ['knight'], 'add': {'hp': 40, 'attack': 6}},
                {'targets': ['villager'], 'add': {'hp': 15, 'sight': 3}},
            ],
        },
        'beta': {
            'free_housing': True,
            'disabled': ['fletching', 'crossbowman'],
            'effects': [
                {'targets': ['knight'], 'add': {'hp': 15}},
                {'targets': ['villager'], 'add': {'hp': 5}},
            ],
        },
        'gamma': {
            'housing': 20,
            'rates': {'food': 2.0, 'wood': 2.0},
            'effects': [
                {'targets': ['villager'], 'add': {'hp': 30}},
            ],
        },
        'secret_enemy': {
            'housing': 35,
            'effects': [
                {'targets': ['knight', 'villager'], 'add': {'hp': 50}},
            ],
        },
    }
    return data


def _two_age_openings_doc():
    book = openings()
    book['labor'] = book['labor'][:2]
    book['develop'] = book['develop'][:2]
    for cfg in book['plans'].values():
        for col in ('army', 'fleet', 'workers', 'force'):
            cfg[col] = cfg[col][:2]
    return book


def _decode_html(page: str) -> dict:
    found = re.search(r'<script type="application/json" id="record">(.*?)</script>', page, re.S)
    assert found is not None
    return json.loads(found[1])


def _own_units(frame_data: dict, seat: str, kind: str | None = None) -> list[dict]:
    units = [u for u in frame_data['views'][seat]['units'] if u['owner'] == seat]
    return [u for u in units if u['kind'] == kind] if kind else units


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = StringIO(), StringIO()
    code = 0
    with redirect_stdout(out), redirect_stderr(err):
        try:
            main(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


class ViewerSeatOptionsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.rules_path = self.root / 'synthetic_rules.json'
        self.rules_path.write_text(json.dumps(_synthetic_rules_doc()), encoding='utf8')
        self.two_age_path = self.root / 'two_age_openings.json'
        self.two_age_path.write_text(json.dumps(_two_age_openings_doc()), encoding='utf8')

    def _parse(self, *argv: str):
        return parser().parse_args([*argv, '--output', str(self.root / 'out.html')])

    def test_match_2v1_and_neutral_slot_effects(self):
        record = generate(self._parse(
            'match', '--teams', '1,1,2',
            '--civs', 'alpha,-,gamma',
            '--ages', '1,2,3',
            '--rules', str(self.rules_path),
            '--spacing', '28', '--seconds', '6', '--seed', '17',
        ))
        first = record['frames'][0]
        ref_stats = first['views']['ref']['stats']
        self.assertEqual([s['owner'] for s in ref_stats], ['1', '2', '3'])
        self.assertEqual([s['team'] for s in ref_stats], [1, 1, 2])
        self.assertEqual([s['age'] for s in ref_stats], [1, 2, 3])
        self.assertEqual([s['cap'] for s in ref_stats], [15, 5, 25])
        self.assertEqual([_own_units(first, seat, 'villager')[0]['maxHp'] for seat in ('1', '2', '3')],
                         [40, 25, 55])
        base_sight = Rules.load().types['villager'].sight
        self.assertEqual(_own_units(first, '1', 'villager')[0]['sight'], base_sight + 3)
        self.assertEqual(_own_units(first, '2', 'villager')[0]['sight'], base_sight)
        # Age-advancing techs with effects apply up to the requested age, without granting unrelated techs.
        self.assertEqual(ref_stats[0]['techs'], ())
        self.assertEqual(ref_stats[1]['techs'], ('feudal',))
        self.assertEqual(ref_stats[2]['techs'], ('feudal', 'castle_age'))
        for stats in ref_stats:
            self.assertNotIn('fletching', stats['techs'])

        # Leading '-' slot must be preserved when passed via --civs=-,...
        leading = generate(self._parse(
            'match', '--teams', '1,1,2',
            '--civs=-,alpha,beta',
            '--rules', str(self.rules_path),
            '--spacing', '28', '--seconds', '3', '--seed', '17',
        ))
        l0 = leading['frames'][0]
        self.assertEqual([s['cap'] for s in l0['views']['ref']['stats']], [5, 15, 100])
        self.assertEqual([_own_units(l0, seat, 'villager')[0]['maxHp'] for seat in ('1', '2', '3')],
                         [25, 40, 30])

    def test_match_multi_faction_and_runtime_effect(self):
        record = generate(self._parse(
            'match', '--teams=-,-,-,-',
            '--civs', 'alpha,beta,-,gamma',
            '--ages', '1,2,3,4',
            '--cap', '42',
            '--rules', str(self.rules_path),
            '--spacing', '28', '--seconds', '24', '--seed', '23',
        ))
        first = record['frames'][0]
        ref0 = first['views']['ref']['stats']
        self.assertEqual([s['team'] for s in ref0], [None, None, None, None])
        self.assertEqual([s['age'] for s in ref0], [1, 2, 3, 4])
        self.assertEqual([s['cap'] for s in ref0], [15, 42, 5, 25])
        self.assertEqual([_own_units(first, str(i), 'villager')[0]['maxHp'] for i in range(1, 5)],
                         [40, 30, 25, 55])

        # Verify civ housing + gather-rate multipliers visibly advance runtime economy vs neutral.
        gamma_only = generate(self._parse(
            'match', '--teams=-,-', '--civs', 'gamma,-',
            '--rules', str(self.rules_path),
            '--spacing', '28', '--seconds', '30', '--seed', '11',
        ))
        end_stats = gamma_only['frames'][-1]['views']['ref']['stats']
        villager_food = Rules.load().types['villager'].cost[0]
        food_total = lambda s: s['stock'][0] + villager_food * (
            s['trained'].get('villager', 0) + s['pending'].get('villager', 0)
        )
        self.assertGreater(food_total(end_stats[0]), food_total(end_stats[1]))
        self.assertNotEqual(end_stats[0]['stock'], end_stats[1]['stock'])

    def test_match_reverse_mirrors_map_without_swapping_civs_or_ages(self):
        common = (
            'match', '--teams', '1,2',
            '--civs', 'alpha,beta',
            '--ages', '2,3',
            '--cap', '40',
            '--rules', str(self.rules_path),
            '--spacing', '28', '--seconds', '6', '--seed', '31',
        )
        normal = generate(self._parse(*common))
        mirrored = generate(self._parse(*common, '--reverse'))
        width = len(normal['terrain'][0])
        n0, m0 = normal['frames'][0], mirrored['frames'][0]
        for rec0 in (n0, m0):
            stats = rec0['views']['ref']['stats']
            self.assertEqual([s['age'] for s in stats], [2, 3])
            self.assertEqual([s['cap'] for s in stats], [15, 40])
            self.assertEqual(_own_units(rec0, '1', 'villager')[0]['maxHp'], 40)
            self.assertEqual(_own_units(rec0, '2', 'villager')[0]['maxHp'], 30)
        for seat in ('1', '2'):
            tc_n = _own_units(n0, seat, 'town_center')[0]['pos']
            tc_m = _own_units(m0, seat, 'town_center')[0]['pos']
            self.assertAlmostEqual(tc_n[0] + tc_m[0], width, places=4)
            self.assertAlmostEqual(tc_n[1], tc_m[1], places=4)

    def test_match_custom_openings_and_default_compatibility(self):
        # Default call with no new options matches explicit default ages & neutral civs.
        baseline = generate(self._parse('match', '--teams', '1,2', '--seconds', '6', '--seed', '5'))
        explicit = generate(self._parse(
            'match', '--teams', '1,2', '--civs=-,-', '--ages', '1,1', '--seconds', '6', '--seed', '5',
        ))
        self.assertEqual(baseline, explicit)

        # Custom 2-age opening accepts ages 1..2 and rejects age 3.
        ok = generate(self._parse(
            'match', '--teams', '1,2', '--civs', 'alpha,-', '--ages', '1,2',
            '--openings', str(self.two_age_path), '--rules', str(self.rules_path),
            '--spacing', '28', '--seconds', '6', '--seed', '9',
        ))
        self.assertEqual([s['age'] for s in ok['frames'][0]['views']['ref']['stats']], [1, 2])
        with self.assertRaisesRegex(ValueError, 'age'):
            generate(self._parse(
                'match', '--teams', '1,2', '--ages', '1,3',
                '--openings', str(self.two_age_path), '--rules', str(self.rules_path),
                '--seconds', '6',
            ))

    def test_arena_civ_and_age_effects_and_mirror(self):
        # Civ effect visibly changes knight HP and decides the duel; --reverse does not swap civs/ages.
        common = (
            'arena', '--left', 'knight:2', '--right', 'knight:2',
            '--left-civ', 'alpha', '--right-civ', 'beta',
            '--left-age', '2', '--right-age', '3',
            '--rules', str(self.rules_path),
            '--distance', '8', '--seconds', '40', '--seed', '19',
        )
        normal = generate(self._parse(*common))
        mirrored = generate(self._parse(*common, '--reverse'))
        width = len(normal['terrain'][0])
        for rec in (normal, mirrored):
            f0 = rec['frames'][0]
            stats = f0['views']['ref']['stats']
            self.assertEqual([s['age'] for s in stats], [2, 3])
            self.assertEqual(stats[0]['techs'], ('feudal',))
            self.assertEqual(stats[1]['techs'], ('feudal', 'castle_age'))
            self.assertNotIn('fletching', stats[1]['techs'])
            self.assertEqual(_own_units(f0, '1', 'knight')[0]['maxHp'], 140)
            self.assertEqual(_own_units(f0, '2', 'knight')[0]['maxHp'], 115)
            self.assertEqual(rec['winners'], ['1'])
        for seat in ('1', '2'):
            xs_n = sorted(u['pos'][0] for u in _own_units(normal['frames'][0], seat, 'knight'))
            xs_m = sorted(width - u['pos'][0] for u in _own_units(mirrored['frames'][0], seat, 'knight'))
            for a, b in zip(xs_n, xs_m, strict=True):
                self.assertAlmostEqual(a, b, places=4)

        # Age difference alone takes effect through age-advancing tech bonuses in the loaded rules.
        age_duel = generate(self._parse(
            'arena', '--left', 'archer:3', '--right', 'archer:3',
            '--left-age', '3', '--right-age', '1',
            '--rules', str(self.rules_path),
            '--distance', '6', '--seconds', '40', '--seed', '13',
        ))
        a0 = age_duel['frames'][0]
        self.assertEqual(_own_units(a0, '1', 'archer')[0]['maxHp'], 60)
        self.assertEqual(_own_units(a0, '2', 'archer')[0]['maxHp'], 30)
        self.assertEqual(age_duel['winners'], ['1'])

        # Default arena call without new options matches explicit default age 4 and empty civ.
        base = generate(self._parse('arena', '--left', 'knight:1', '--right', 'pikeman:1',
                                    '--seconds', '3', '--seed', '7'))
        same = generate(self._parse('arena', '--left', 'knight:1', '--right', 'pikeman:1',
                                    '--left-age', '4', '--right-age', '4', '--seconds', '3', '--seed', '7'))
        self.assertEqual(base, same)
        self.assertEqual([s['age'] for s in base['frames'][0]['views']['ref']['stats']], [4, 4])

    def test_single_seat_isolation_for_match_and_arena(self):
        # Match --seat 1 must be completely invariant to unseen opponents' civs and ages.
        plain = generate(self._parse(
            'match', '--teams', '1,1,2',
            '--civs', 'alpha,-,-', '--ages', '2,1,1',
            '--rules', str(self.rules_path),
            '--spacing', '32', '--seconds', '9', '--seed', '41', '--seat', '1',
        ))
        varied = generate(self._parse(
            'match', '--teams', '1,1,2',
            '--civs', 'alpha,secret_enemy,gamma', '--ages', '2,3,4',
            '--rules', str(self.rules_path),
            '--spacing', '32', '--seconds', '9', '--seed', '41', '--seat', '1',
        ))
        self.assertEqual(plain, varied)
        plain_html = viewer.render(plain)
        varied_html = viewer.render(varied)
        self.assertEqual(plain_html, varied_html)
        self.assertEqual(set(varied['frames'][0]['views']), {'1'})
        self.assertFalse({'winners', 'markers', 'civ', 'civs', 'seats', 'player_count'} & varied.keys())
        seat_stats = varied['frames'][0]['views']['1']['stats']
        self.assertEqual(len(seat_stats), 1)
        self.assertEqual(seat_stats[0]['owner'], '1')
        self.assertEqual(seat_stats[0]['age'], 2)
        self.assertEqual(seat_stats[0]['cap'], 15)
        self.assertNotIn('civ', seat_stats[0])
        for forbidden in ('secret_enemy', 'gamma', '"2"', '"3"'):
            self.assertNotIn(forbidden, json.dumps(varied))
        self.assertNotIn('secret_enemy', varied_html)

        # Arena --seat 1 must be invariant to unseen opponent civ/age when out of sight.
        far_a = generate(self._parse(
            'arena', '--left', 'knight:1', '--right', 'knight:1',
            '--left-ai', 'guard', '--right-ai', 'guard',
            '--left-civ', 'alpha', '--left-age', '2',
            '--rules', str(self.rules_path),
            '--distance', '24', '--seconds', '2', '--seed', '5', '--seat', '1',
        ))
        far_b = generate(self._parse(
            'arena', '--left', 'knight:1', '--right', 'knight:1',
            '--left-ai', 'guard', '--right-ai', 'guard',
            '--left-civ', 'alpha', '--left-age', '2',
            '--right-civ', 'secret_enemy', '--right-age', '1',
            '--rules', str(self.rules_path),
            '--distance', '24', '--seconds', '2', '--seed', '5', '--seat', '1',
        ))
        self.assertEqual(far_a, far_b)
        self.assertEqual(viewer.render(far_a), viewer.render(far_b))
        self.assertNotIn('secret_enemy', viewer.render(far_b))

        # Even when an opponent unit IS visible in arena --seat 1, no enemy civ or private stats leak.
        near = generate(self._parse(
            'arena', '--left', 'knight:1', '--right', 'knight:1',
            '--left-ai', 'guard', '--right-ai', 'guard',
            '--left-civ', 'alpha', '--right-civ', 'secret_enemy', '--right-age', '1',
            '--rules', str(self.rules_path),
            '--distance', '5', '--seconds', '1', '--seed', '5', '--seat', '1',
        ))
        view1 = near['frames'][0]['views']['1']
        self.assertEqual(set(near['frames'][0]['views']), {'1'})
        self.assertEqual([s['owner'] for s in view1['stats']], ['1'])
        contact, = [u for u in view1['units'] if u['owner'] == '2']
        self.assertEqual(contact['id'], 'c1')
        self.assertFalse({'civ', 'maxHp', 'sight', 'order', 'queue', 'crew'} & contact.keys())
        self.assertNotIn('secret_enemy', viewer.render(near))

    def test_reject_invalid_civs_ages_and_profiles(self):
        rules_args = ('--rules', str(self.rules_path), '--seconds', '3')

        invalid_match_cases = [
            # Empty / missing slots in --civs
            ('--teams', '1,2', '--civs', ''),
            ('--teams', '1,2', '--civs', '   '),
            ('--teams', '1,2', '--civs', 'alpha,'),
            ('--teams', '1,2', '--civs', ',alpha'),
            ('--teams', '1,1,2', '--civs', 'alpha,,beta'),
            ('--teams', '1,1,2', '--civs', 'alpha, ,beta'),
            # Count mismatch in --civs
            ('--teams', '1,2', '--civs', '-'),
            ('--teams', '1,2', '--civs', 'alpha'),
            ('--teams', '1,2', '--civs', 'alpha,beta,gamma'),
            # Unknown / illegal civ name
            ('--teams', '1,2', '--civs', 'unknown_civ,-'),
            ('--teams', '1,2', '--civs', 'alpha,nonexistent'),
            # Empty / missing slots in --ages
            ('--teams', '1,2', '--ages', ''),
            ('--teams', '1,2', '--ages', '   '),
            ('--teams', '1,2', '--ages', '1,'),
            ('--teams', '1,2', '--ages', ',1'),
            ('--teams', '1,1,2', '--ages', '1,,2'),
            ('--teams', '1,1,2', '--ages', '1, ,2'),
            # Illegal non-integer values in --ages
            ('--teams', '1,2', '--ages', '1,-'),
            ('--teams', '1,2', '--ages', '1,feudal'),
            ('--teams', '1,2', '--ages', '1,2.5'),
            ('--teams', '1,2', '--ages', '1,1_0'),
            ('--teams', '1,2', '--ages', '1,+2'),
            # Out-of-bounds ages
            ('--teams', '1,2', '--ages', '0,1'),
            ('--teams', '1,2', '--ages=-1,1'),
            ('--teams', '1,2', '--ages', '1,5'),
            # Count mismatch in --ages
            ('--teams', '1,2', '--ages', '1'),
            ('--teams', '1,2', '--ages', '1,2,3'),
        ]
        for extra in invalid_match_cases:
            with self.subTest(match_extra=extra):
                with self.assertRaises(ValueError):
                    generate(self._parse('match', *extra, *rules_args))

        # Civ key unknown under default reference.json (which defines no civilizations).
        with self.assertRaisesRegex(ValueError, 'unknown civilization'):
            generate(self._parse('match', '--teams', '1,2', '--civs', 'alpha,-', '--seconds', '3'))
        with self.assertRaisesRegex(ValueError, 'unknown civilization'):
            generate(self._parse('arena', '--left', 'knight:1', '--right', 'knight:1',
                                 '--left-civ', 'alpha', '--seconds', '2'))

        # Invalid arena civs, disabled tech/unit even at age 4, and out-of-bounds arena ages.
        invalid_arena_cases = [
            ('--left', 'knight:1', '--right', 'knight:1', '--left-civ', 'unknown_civ'),
            ('--left', 'knight:1', '--right', 'knight:1', '--right-civ', '   '),
            ('--left', 'knight:1', '--right', 'knight:1', '--left-civ', '-'),
            ('--left', 'knight:1', '--right', 'knight:1', '--left-civ', 'beta',
             '--left-tech', 'fletching', '--left-age', '4'),
            ('--left', 'crossbowman:1', '--right', 'knight:1', '--left-civ', 'beta', '--left-age', '4'),
            ('--left', 'knight:1', '--right', 'knight:1', '--left-age', '0'),
            ('--left', 'knight:1', '--right', 'knight:1', '--right-age', '-2'),
        ]
        for extra in invalid_arena_cases:
            with self.subTest(arena_extra=extra):
                with self.assertRaises(ValueError):
                    generate(self._parse('arena', *extra, *rules_args))

        # Missing external rules / openings files raise OSError.
        with self.assertRaises(OSError):
            generate(self._parse('match', '--rules', str(self.root / 'missing_rules.json'), '--seconds', '3'))
        with self.assertRaises(OSError):
            generate(self._parse('match', '--openings', str(self.root / 'missing_openings.json'), '--seconds', '3'))

    def test_cli_main_roundtrip_and_early_errors(self):
        out_html = self.root / 'match_seats.html'
        code, stdout, stderr = _run_cli([
            'match', '--teams', '1,1,2',
            '--civs', 'alpha,-,beta',
            '--ages', '1,2,3',
            '--rules', str(self.rules_path),
            '--spacing', '28', '--seconds', '6', '--seed', '7',
            '--stats', '--highlights',
            '--output', str(out_html),
        ])
        self.assertEqual(code, 0, stderr)
        self.assertIn('match_seats.html', stdout)
        decoded = _decode_html(out_html.read_text(encoding='utf8'))
        self.assertEqual(decoded['startPage'], 'stats')
        self.assertIn('markers', decoded)
        self.assertEqual([s['age'] for s in decoded['frames'][0]['views']['ref']['stats']], [1, 2, 3])

        # Existing file must not be overwritten.
        original = out_html.read_text(encoding='utf8')
        code, _, stderr = _run_cli([
            'match', '--teams', '1,2', '--civs', 'alpha,-',
            '--rules', str(self.rules_path), '--seconds', '3', '--output', str(out_html),
        ])
        self.assertNotEqual(code, 0)
        self.assertIn('already exists', stderr)
        self.assertEqual(out_html.read_text(encoding='utf8'), original)

        # Bad suffix, non-integer arena age, missing option argument, and invalid --civs fail cleanly.
        for bad_argv, target in (
            (['arena', '--left', 'knight:1', '--right', 'knight:1', '--left-age', 'feudal',
              '--output', str(self.root / 'bad_age.html')], self.root / 'bad_age.html'),
            (['arena', '--left', 'knight:1', '--right', 'knight:1', '--output',
              str(self.root / 'missing_civ.html'), '--left-civ'], self.root / 'missing_civ.html'),
            (['match', '--teams', '1,2', '--civs', 'alpha,,beta',
              '--rules', str(self.rules_path), '--output', str(self.root / 'bad_civs.html')],
             self.root / 'bad_civs.html'),
            (['match', '--teams', '1,2', '--output', str(self.root / 'wrong.txt')],
             self.root / 'wrong.txt'),
            (['arena', '--left', 'knight:1', '--right', 'knight:1',
              '--highlights', '--seat', '1', '--output', str(self.root / 'bad_hl.html')],
             self.root / 'bad_hl.html'),
        ):
            with self.subTest(bad_argv=bad_argv):
                code, _, stderr = _run_cli(bad_argv)
                self.assertNotEqual(code, 0)
                self.assertTrue(stderr)
                self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
