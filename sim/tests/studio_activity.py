"""A fixed, public, short scene for unit headings and activities. Stand-in data only.

``python -B -m sim.tests.studio_activity --profiles DIR ...`` runs the ordinary Studio
server, where a match with seed ``SEED`` opens this scene instead of a generated map.
Everything else, including the simulator, its rules and the control channel, is unchanged.
"""
from __future__ import annotations

from unittest.mock import patch

from sim import Grid, Order, Slot, World
from sim.studio.scenes import Scenario, build
from sim.tests import studio_standin as standin

SEED = 620062
LIMIT = 1200     # the end of a match changes the page layout, so keep it out of a slow test run
CONFIG = dict(mode="match", seed=SEED, limit_s=LIMIT, seats=[{}, {}])


def scene(profile, config=None):
    """Return the scenario and the unit ids by role. Orders are the only input."""
    form = build(dict(CONFIG, **(config or {})), profile, scripts={})
    w = World(Grid.plain(44, 26), [Slot(1, stock=(500, 500, 500, 500)), Slot(2, stock=(500,) * 4)],
              seed=SEED, rules=profile.rules, hz=2, victory="sandbox", limit_s=LIMIT,
              systems=profile.options["systems"])
    ids = {}

    def put(role, owner, kind, x, y, **options):
        ids[role] = w.spawn(owner, kind, (x, y), **options)

    put("base", 1, "town_center", 7, 7)
    ids["tree"] = w.resource("wood", (16.5, 16.5), 400)
    ids["gold"] = w.resource("gold", (4.5, 14.5), 400)
    put("cutter", 1, "villager", 11.5, 11.5)        # walks south-east, cuts, carries back north-west
    put("miner", 1, "villager", 5.5, 11.5)
    put("idler", 1, "villager", 13.5, 6.5)
    put("near", 1, "villager", 20.5, 6.2)           # the site is beside this one
    put("far", 1, "villager", 20.5, 13.5)           # and far from this one
    put("site", 1, "house", 20, 4, foundation=True)
    put("archer", 1, "archer", 30, 6)
    put("knight", 1, "knight", 26, 12)
    put("ram", 1, "ram", 29, 20)
    put("first", 2, "militia", 33, 6)
    put("second", 2, "militia", 30, 9.5)
    put("walker", 2, "militia", 35, 13)             # only ever walks: seen without an order
    put("woodman", 2, "villager", 34, 8.5)        # really works, but seat 1 cannot know that
    ids["grove"] = w.resource("wood", (35.5, 8.5), 400)
    put("depot", 2, "town_center", 40, 14)
    put("house", 2, "house", 34, 20)
    put("sentry", 1, "archer", 8, 20)               # aims south, then its order ends before the shot
    put("hut", 2, "house", 8, 24)
    put("tower", 1, "tower", 14, 20)                # really fires
    put("shed", 2, "house", 14, 24)

    def seat1(view):
        def contact(role):
            u = w.units.get(ids[role])
            return w.contact_id(1, u.id) if u and u.id in w.players[1].visible else None
        if view.tick == 0:
            handles = {pos: -i for i, (_, _, pos, *_) in enumerate(view.resources, 1)}
            for role, spot in (("cutter", (16.5, 16.5)), ("miner", (4.5, 14.5))):
                yield Order(ids[role], "gather", handles[spot])
            yield Order(ids["near"], "finish", ids["site"])
            yield Order(ids["far"], "finish", ids["site"])
            yield Order(ids["knight"], "move", point=(26, 17))
            for role, goal in (("ram", "house"), ("sentry", "hut"), ("tower", "shed")):
                if target := contact(goal):
                    yield Order(ids[role], "attack", target)
        if view.tick == 1:
            yield Order(ids["sentry"], "idle")
        busy = w.units[ids["archer"]].order.verb == "attack"
        target = contact("first") or contact("second")
        if not busy and target:
            yield Order(ids["archer"], "attack", target)

    def seat2(view):
        if view.tick == 0:
            handles = {pos: -i for i, (_, _, pos, *_) in enumerate(view.resources, 1)}
            yield Order(ids["woodman"], "gather", handles[35.5, 8.5])
            yield Order(ids["walker"], "move", point=(30.5, 15.5))

    form.world, form.controllers, form.periods = w, {1: seat1, 2: seat2}, {1: 1, 2: 1}
    return form, ids


def opened(config, profile, **options):
    return scene(profile, config)[0] if config.get("seed") == SEED else build(config, profile, **options)


if __name__ == "__main__":
    import sys

    print(standin.NOTICE, file=sys.stderr, flush=True)
    with standin.pinned(), patch("sim.studio.scenes.build", opened):
        # Import inside: these modules copy the digests and ``build`` when first imported.
        from sim.studio.__main__ import main
        main()
