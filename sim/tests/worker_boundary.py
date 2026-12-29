"""Private, opt-in seed-10 test points and observations of restored repair plans.

No replay files or production persistence APIs are changed. The directory, when
set, belongs to a single trusted acceptance run, outside the repository.
"""
from hashlib import sha256
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from sim.combat import separation
from sim.construction import Construction
from sim.rules import digest
from sim.session.codec import require
from sim.studio.branch import MAX_PACKED, Point, bindings, freeze, restore, version


def at_prefix(game, arm, tick, expected):
    """Advance normally once per arm. Never rebind a point or retry a bad file."""
    def advance():
        game.advance(tick)
        require(not game.closed and game.world.tick == tick and not game.failed[2],
                f"arm {arm}: prefix stopped or rejected orders at tick {game.world.tick}")
        require(game.world.checksum() == expected, f"arm {arm}: world differs at tick {tick}")

    require(arm in ("A", "B", "C") and game.world.tick == 0, "need a fresh arm")
    folder = os.environ.get("AOE2_WORKER_POINTS")
    if not folder:
        advance()
        return
    root = Path(folder).resolve(strict=True)
    if not root.is_dir() or root.is_relative_to(Path(__file__).resolve().parents[2]):
        raise ValueError("use a private directory outside the checkout")
    if os.name == "posix" and (root.stat().st_uid != os.getuid() or root.stat().st_mode & 0o077):
        raise ValueError("the point directory must be private to the current user")
    path = root / f"seed10-{arm}-{tick}.point"
    key = digest(["worker-boundary-v1", version(), bindings(game), arm, tick, expected])
    require(not path.is_symlink(), "refusing a linked checkpoint")
    if path.exists():
        require(path.is_file() and path.stat().st_size <= MAX_PACKED + 192, "invalid worker checkpoint")
        with path.open("rb") as src:
            header = src.read(192)
            blob = src.read(MAX_PACKED + 1)
        require(len(header) == 192 and len(blob) <= MAX_PACKED, "invalid worker checkpoint size")
        require(header[64:] == (key + sha256(blob).hexdigest()).encode("ascii"),
                "worker checkpoint binding or contents changed")
        state = header[:64].decode("ascii")
        restore(Point(tick, state, blob), game)
        require(game.world.tick == tick and game.world.checksum() == expected and freeze(game).state == state,
                "worker checkpoint did not restore exactly")
        source = "restored"
    else:
        advance()
        point = freeze(game)
        state, blob = point.state, point.blob
        require(len(blob) <= MAX_PACKED, "worker checkpoint too large")
        # Fixed-width SHA-256 fields followed by the exact bytes returned by Studio.
        with path.open("xb") as dst:
            dst.write((state + key + sha256(blob).hexdigest()).encode("ascii"))
            dst.write(blob)
        source = "created"
    print(f"arm={arm} checkpoint={source} tick={tick} state={state}", flush=True)


def observe_plans(center, rows):
    """Record scalar data during replay. Run the assertions outside Battle._step."""
    original = Construction.plan

    def observe(module, w, u, moves):
        if u.order.verb != "repair" or u.order.target != center or center not in w.units:
            return original(module, w, u, moves)
        p, tc = w.players[u.owner], w.units[center]
        spec = w.spec(tc)
        pos, hp, stock = u.pos, tc.hp, tuple(p.stock)
        gap = separation(u, tc, w.spec(u), spec)
        spent, offset = tuple(p.totals.get("spent", (0,) * 4)), len(w.events)
        result = original(module, w, u, moves)
        charges = [(e["tick"], e["worker"], e["target"], tuple(e["cost"]))
                   for e in w.events[offset:] if e["event"] == "repair_paid"]
        rows.append(SimpleNamespace(tick=w.tick, worker=u.id, owner=u.owner, gap=gap,
                                    reach=module._repair_range, pos=pos, planned_at=u.pos,
                                    proposed=moves.get(u.id), hp=hp, after=tc.hp, maximum=spec.hp,
                                    price=spec.cost, stock=stock, balance=tuple(p.stock), spent=spent,
                                    total=tuple(p.totals.get("spent", (0,) * 4)), charges=charges))
        return result

    return patch.object(Construction, "plan", observe)
