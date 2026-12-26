"""Research after a fork must preserve the entire snapshot, including sharing."""
from dataclasses import replace
from unittest import TestCase

from sim.economy import _complete_tech
from sim.per import host_snapshot
from sim.rules import Rules, Spec, Tech
from sim.session import ReplayError, graph
from sim.studio.battle import Battle
from sim.studio.branch import freeze, restore
from sim.studio.scenes import build
from sim.tests import studio_standin
from sim.tests.test_host_snapshot import make
from sim.tests.test_studio_branch import MATCH


def research(world):
    player = world.players[2]
    _complete_tech(world, player, player.definitions["fletching"])


class DefinitionTests(TestCase):
    def test_one_seat_researches_after_host_fork_and_restore(self):
        original = make()
        original.run(12)
        raw = host_snapshot.dumps(original)
        fork = original.fork()
        restored = host_snapshot.loads(make(), raw)
        for branch in (fork, restored):
            self.assertEqual(host_snapshot.dumps(branch), raw)
            player = branch._game._world.players[2]
            other = original._game._world.players[2]
            self.assertIsNot(player.types, other.types)
            self.assertIsNot(player.definitions, other.definitions)
            self.assertIsNot(player.techs, other.techs)
            research(branch._game._world)
            self.assertEqual(host_snapshot.dumps(original), raw)
        research(original._game._world)
        for branch in (fork, restored):
            self.assertEqual(host_snapshot.dumps(branch), host_snapshot.dumps(original))

    def test_research_rebuilds_one_studio_profile_after_a_point(self):
        self.enterContext(studio_standin.pinned())
        profile = studio_standin.profiles()["match"]
        original = Battle(build(MATCH, profile))
        original.advance(3)
        before = freeze(original)
        copy = restore(before, Battle(build(MATCH, profile)))
        research(original.world)
        self.assertEqual(freeze(copy), before)
        research(copy.world)
        self.assertEqual(original.world.checksum(), copy.world.checksum())
        self.assertEqual(freeze(copy), freeze(original))

    def test_effects_of_modified_techs_keep_their_input_identity(self):
        def rules(label):
            tech = Tech("rapid", "post", 1, 10, (0, 0, 0, 0),
                        effects=({"targets": ["post"], "add": {"attack": 1}},))
            return Rules(label, [Spec("post", 50)], [tech])

        def options(book):
            return dict(classes=host_snapshot.CLASSES, inputs=host_snapshot.rule_inputs(book))

        first = rules("A")
        fresh = rules("A")
        post = first.types["post"]
        changed = replace(first.techs["rapid"], seconds=3)
        table = graph.dump([first, post, replace(post), changed], **options(first))
        book, base, equal, variant = graph.load(table, **options(fresh))
        self.assertIs(book, fresh)
        self.assertIs(base, fresh.types["post"])
        self.assertEqual(base, equal)
        self.assertIsNot(base, equal)
        self.assertEqual(variant.seconds, 3)
        self.assertIs(variant.effects[0], fresh.techs["rapid"].effects[0])
        with self.assertRaisesRegex(ReplayError, "unknown trusted input"):
            graph.load(table, **options(rules("B")))
