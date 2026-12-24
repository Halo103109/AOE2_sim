"""Portable offline acceptance of the simulator. No game, training code or third-party packages."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from . import output as cli_output
from . import Order, Rules, accounting, arena, armies, batch, crossings, match
from .economy import audit
from .per import for_match, parse
from .perspectives import expand, timeline
from .rules import digest
from .run import run
from .session import Session

HERE = Path(__file__).resolve().parent


def check(condition, reason):
    if not condition:
        raise AssertionError(reason)


def inputs():
    return dict(rules=Rules.load(HERE / "standard.json"), book=match.openings(HERE / "combined.json"))


def seats(seed):
    """Two independent inputs and one PER controller. Save, replay, fork and change the ending."""
    cfg = match.Match(teams=(4, 4, 8), terrain="coast", limit_s=90)
    opts = dict(seed=seed, reverse=True, **inputs())
    program = parse("(defrule (can-train villager) => (train villager))")
    bot = for_match(program, cfg, 3, humans=(1, 2), auto_gather=False, **opts)
    game = Session.match(cfg, manual=(1, 2), policies={3: bot}, **opts)
    check(bot.seat.grid.rows == game.terrain, "script uses different public terrain")
    orders = {}
    for seat in game.required:
        base = next(u.id for u in game.observe(seat).own if u.kind == "town_center")
        orders[seat] = [Order(base, "train", item="villager")]
    game.step(orders)
    for k in game.seats:
        check(len(game.receipts(k)) == 1 and game.receipts(k)[0].accepted,
              f"seat {k} did not receive a production receipt")
    for _ in range(10):
        game.step({k: [] for k in game.required})
    made = {k: p["produced"].get("villager", 0)
            for k, p in game.referee_report()["players"].items()}
    check(all(n >= 1 for n in made.values()), "paid commands did not produce villagers")
    frames = {}
    with TemporaryDirectory() as temp:
        path = Path(temp) / "commands.json"
        original = game.save(path)
        clone = Session.load(path, expected=original)
        for seat in game.seats:
            replay = Session.replay(path, seat, expected=original)
            check(game.frame(seat) == replay[-1], "last visible frame changed")
            check(expand(timeline(replay, mode="delta")) == timeline(replay, mode="full"),
                  "seat observation changed in delta format")
            frames[str(seat)] = len(replay)
    # Saved commands include PER output. A fresh process cannot infer the
    # interpreter's private registers. Return that input to the caller.
    alternate = clone.fork()
    game.step({k: [] for k in game.required})
    clone.step({k: game.frame(k).orders for k in clone.required})
    check(game.dumps() == clone.dumps(), "replaying the same commands changed the match")
    actor = alternate.observe(3).own[0].id
    alternate.step({1: [], 2: [], 3: [Order(actor, "resign")]})
    check(alternate.turn.winners == (1, 2) and not clone.done, "team fork resolution")
    check(alternate.referee_report()["reason"] == "resign", "missing resignation reason")
    return dict(checkpoint=original, continued=clone.checksum, frames=frames, produced=made,
                controlled_fork=asdict(alternate.turn), fork_reason="resign")


def transport(world):
    """Do not confuse garrison exits with a successful crossing."""
    report = crossings.summarize(world)
    check(report["status"] == "ok", "cannot verify ship manifests")
    check(report["balanced"] and not report["unpaired"], "unbalanced ship manifest")
    totals = Counter(t["outcome"] for t in report["trips"])
    return dict(voyages=len(report["trips"]), outcomes=dict(totals),
                excluded=report["excluded"], manifest=digest(report))


def settle(world, policies, interval):
    """Run to an explicit engine outcome. Never infer a winner from metrics at timeout."""
    initial = world.checksum()
    result = run(world, policies, interval=interval)
    audit(world)
    check(world.outcome is not None and result["status"] != "running", "incomplete outcome")
    if result["status"] == "timeout":
        check(not result["winners"] and world.tick == world.limit, "invalid timeout")
    reconciliation = accounting.summarize(world)["reconciliation"]
    rejects = Counter((e["verb"], e["reason"]) for e in world.events if e["event"] == "rejected")
    fields = ("team", "age", "era_s", "stock", "peak_pop", "pop", "built", "produced", "lost",
              "techs", "totals")
    players = {k: {name: row[name] for name in fields} for k, row in result["players"].items()}
    return dict(rules=world.rules.fingerprint, initial=initial, final=world.checksum(),
                tick=world.tick, seconds=world.time,
                status=result["status"], winners=result["winners"], reason=result.get("reason"),
                players=players, transport=transport(world), counts=result["events"],
                reconciliation=reconciliation,
                rejections=[dict(verb=v, reason=r, count=n) for (v, r), n in sorted(rejects.items())],
                events=digest(world.events), result=digest(result))


def skirmishes(seconds):
    """Fixed coverage cases. The simulator itself accepts configurable numbers and sides."""
    for terrain, teams, plans in (
        ("open", (None, None), ()),
        ("coast", (1, 1, 2), ()),
        ("islands", (None, None), ()),
        ("open", (None, None, None), ("balanced", "rush", "boom")),
    ):
        yield match.Match(terrain=terrain, teams=teams, strategies=plans, limit_s=seconds)


def matches(seed, seconds, reverse, options):
    for game in skirmishes(seconds):
        world, controllers = match.setup(game, seed=seed, reverse=reverse, trace=True, **options)
        modules = world.observe(1).modules
        check(set(modules) == set(options["book"]["systems"]), "missing system")
        initial_trees = len(world.grid.forest)
        row = settle(world, controllers, game.interval)
        check(initial_trees - len(world.grid.forest) == world.counts["tree_cleared"],
              "trees remaining disagree with clear events")
        yield dict(mode="match", config=asdict(game), reverse=reverse, modules=modules,
                   starting_trees=initial_trees, remaining_trees=len(world.grid.forest), **row)


def battles(seed, reverse):
    for name, game in (
        ("land", arena.Arena(arena.Army("knight:4,archer:2"), arena.Army("pikeman:6"))),
        ("sea", arena.Arena(arena.Army("galley:5"), arena.Army("fire_ship:4"), terrain="water")),
    ):
        world, control = arena.setup(game, seed=seed, reverse=reverse, trace=True)
        row = settle(world, control, game.interval)
        check(world.counts["damage"] > 0, f"no combat in {name}")
        yield dict(mode="arena", name=name, config=asdict(game), reverse=reverse, **row)
    for name in ("armies_2v1", "armies_squad_ffa3"):
        cfg = json.loads((HERE / "examples" / (name + ".json")).read_text(encoding="utf-8"))
        world, control = armies.setup(cfg, seed=seed, reverse=reverse, trace=True)
        row = settle(world, control, cfg["interval"])
        check(world.counts["damage"] > 0, f"no combat in {name}")
        yield dict(mode="armies", name=name, config_digest=digest(cfg), reverse=reverse, **row)


def coverage(rows):
    """Keep smoke checks distinct from full-horizon evidence across the regular maps."""
    matches = [row for row in rows if row["mode"] == "match"]
    required = ("delivery", "constructed", "trained", "researched", "damage", "death")
    covered = {f"{terrain}.{event}":
               any(row["counts"].get(event, 0) for row in matches if row["config"]["terrain"] == terrain)
               for terrain in match.TERRAINS for event in required}
    covered["tree_harvested"] = any(row["counts"].get("tree_cleared", 0) for row in matches)
    covered["repeated_camps"] = any(
        p["built"].get("lumber_camp", 0) > 1 and p["built"].get("mining_camp", 0) > 1
        for row in matches for p in row["players"].values())
    covered["island_transport"] = any(
        row["config"]["terrain"] == "islands" and
        row["transport"]["outcomes"].get("cross_island", 0) > 0 for row in matches)
    return covered


def pairs(rows):
    """Judge like-for-like results only. Coordinates and physical event hashes are directional."""
    forward = [r for r in rows if not r["reverse"]]
    backward = [r for r in rows if r["reverse"]]
    for i, (a, b) in enumerate(zip(forward, backward, strict=True)):
        identity = ("mode", "name", "rules", "config", "config_digest")
        check(all(a.get(k) == b.get(k) for k in identity), "unpaired runs")
        changed = [key for key in ("status", "winners", "reason", "tick", "players", "counts")
                   if a[key] != b[key]]
        if a["transport"]["outcomes"] != b["transport"]["outcomes"]:
            changed.append("voyages")
        label = a["name"] if "name" in a else a["config"]["terrain"]+"-"+str(len(a["players"]))
        yield dict(case=label, index=i, equal=not changed, changed=changed,
                   ticks=[a["tick"], b["tick"]])


def compact(report):
    """Keep coverage, failures and identifiers without disclosing local profile contents."""
    keep = ("seed", "seconds", "mirror", "match_rules", "match_openings", "custom_matches",
            "seat_test_rules", "workers", "accounting_errors", "observed", "full", "ok")
    fields = ("mode", "rules", "reverse", "tick", "seconds", "status", "winners", "reason",
              "events", "result", "initial", "final", "transport")
    result = {key: report[key] for key in keep}
    result.update(schema="sim.acceptance.summary.v1", rows=[], pairs=report["pairs"],
                  strict_mirror=report["strict_mirror"], batch=report["batch"]["counts"],
                  external=report["external"]["checkpoint"])
    for r in report["rows"]:
        item = {k: r[k] for k in fields}
        item["case"] = r["name"] if "name" in r else r["config"]["terrain"]
        item["seats"] = len(r["players"])
        item["reconciled"] = r["reconciliation"]["ok"]
        result["rows"].append(item)
    return result


def validate(seed, seconds, mirror, workers, *, options=None, strict_mirror=False):
    if strict_mirror and not mirror:
        raise ValueError("strict comparison requires both orientations")
    custom = options is not None
    options = inputs() if options is None else options
    rows = []
    for reverse in ((False, True) if mirror else (False,)):
        for row in battles(seed, reverse):
            rows.append(row)
            print(row["name"], reverse, row["status"], row["tick"], file=sys.stderr, flush=True)
        for row in matches(seed, seconds, reverse, options):
            rows.append(row)
            print(row["config"]["terrain"], reverse, row["status"], row["tick"],
                  file=sys.stderr, flush=True)
    external = seats(seed)
    jobs = batch.benchmark_jobs()
    check(bool(jobs), "empty batch suite")
    comparison = batch.compare(batch.run_batch(jobs), batch.run_batch(jobs, workers=workers))
    check(len(comparison["rows"]) == len(jobs), "missing batch observations")
    errors = [i for i, row in enumerate(rows) if not row["reconciliation"]["ok"]]
    observed = coverage(rows)
    full = seconds >= 4200 and mirror
    comparison_pairs = list(pairs(rows)) if mirror else []
    required_equal = not strict_mirror or all(pair["equal"] for pair in comparison_pairs)
    return dict(schema="sim.acceptance.v1", seed=seed, seconds=seconds, mirror=mirror,
                match_rules=options["rules"].fingerprint, match_openings=digest(options["book"]),
                custom_matches=custom, seat_test_rules=inputs()["rules"].fingerprint,
                rows=rows, external=external, workers=workers, batch=comparison,
                accounting_errors=errors, observed=observed, full=full,
                pairs=comparison_pairs, strict_mirror=strict_mirror,
                ok=required_equal and not errors and comparison["all_match"] and (not full or all(observed.values())))


def writable(path):
    """Refuse an obviously unusable destination before any match. Creates nothing."""
    try:
        path.lstat()
    except FileNotFoundError:
        pass
    else:
        raise FileExistsError("choose a new output path")
    for parent in path.parents:
        if parent.exists():
            if not parent.is_dir():
                raise NotADirectoryError(f"output parent is not a directory: {parent}")
            if not os.access(parent, os.W_OK | os.X_OK):
                raise PermissionError(f"output directory is not writable: {parent}")
            return


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--seconds", type=int, default=90, help="per regular match, not arena")
    parser.add_argument("--mirror", action="store_true", help="also play each map in reverse")
    parser.add_argument("--strict-mirror", action="store_true", help="also require equal outcomes and tallies")
    parser.add_argument("--summary", action="store_true", help="emit only the public coverage and digests")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--rules", type=Path, help="regular matches only, use with --openings")
    parser.add_argument("--openings", type=Path, help="a compatible combined match book")
    cli_output.options(parser)
    args = parser.parse_args(argv)
    try:
        target = cli_output.destination(args, "acceptance")
        if target is not None:
            writable(target)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    if args.seed < 0 or args.seconds < 1 or args.workers < 2:
        parser.error("use a nonnegative seed, a positive duration and two or more workers")
    if bool(args.rules) != bool(args.openings):
        parser.error("--rules and --openings require each other")
    opts = None
    if args.rules:
        opts = dict(rules=Rules.load(args.rules), book=match.openings(args.openings))
    result = validate(args.seed, args.seconds, args.mirror or args.strict_mirror, args.workers,
                      options=opts, strict_mirror=args.strict_mirror)
    if args.summary:
        result = compact(result)
    data = json.dumps(result, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)
    try:
        cli_output.emit(args, "acceptance", data)
    except (ValueError, OSError) as exc:
        # The path can still fail after the matches. Do not lose their result.
        print(data, flush=True)
        parser.error(str(exc))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
