"""Export a standalone offline viewer for an arena, match or scripted scenario."""
import argparse
from pathlib import Path

from .. import output as cli_output
from .. import Rules, arena, match, scenario, system_options, wildlife as wildlife_mod
from . import capture, highlights, save


def names(raw):
    return tuple(s.strip() for s in raw.split(',') if s.strip())


def civs(raw):
    if raw is None:
        return ()
    values = []
    for part in raw.split(','):
        item = part.strip()
        if not item:
            raise ValueError('expected a civilization key or "-" for every seat')
        values.append('' if item == '-' else item)
    return tuple(values)


def ages(raw):
    if raw is None:
        return ()
    values = []
    for part in raw.split(','):
        item = part.strip()
        if not item:
            raise ValueError('expected a starting age for every seat')
        if not (item.isascii() and item.isdigit()):
            raise ValueError(f'expected a positive integer age, got {item!r}')
        age = int(item)
        if age < 1:
            raise ValueError(f'expected a positive integer age, got {item!r}')
        values.append(age)
    return tuple(values)


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    commands = cli.add_subparsers(dest='mode', required=True)
    game = commands.add_parser('match', help='economy, production and tactical orders')
    game.add_argument('--teams', default='-,-', help="team IDs, '-' for free-for-all")
    game.add_argument('--civs', help="civilization key per seat, '-' for none")
    game.add_argument('--ages', help='starting age per seat')
    game.add_argument('--strategies', default='')
    game.add_argument('--openings', type=Path)
    game.add_argument('--terrain', choices=match.TERRAINS, default='open')
    game.add_argument('--spacing', type=int, default=36)
    game.add_argument('--cap', type=int, default=100)
    game.add_argument('--stock', type=str)
    game.add_argument('--rotation', type=int, default=0)
    game.add_argument('--wildlife', nargs='?', const=wildlife_mod.DEMO_FLAG, metavar='PROFILE',
                      help="replace generic animal sites by separate animals ('demo'/'illustrative', "
                           "'converted', 'release_only', or a versioned release directory / sim.wildlife.v1 file)")
    duel = commands.add_parser('arena', help='choose both armies and tactics')
    for name in ('left', 'right'):
        duel.add_argument('--'+name, required=True)
        duel.add_argument('--'+name+'-ai', choices=arena.TACTICS, default='charge')
        duel.add_argument('--'+name+'-civ', default='', help='civilization key in profile')
        duel.add_argument('--'+name+'-age', type=int, default=4)
        duel.add_argument('--'+name+'-tech', default='')
    duel.add_argument('--distance', type=float, default=12)
    duel.add_argument('--terrain', choices=arena.TERRAINS, default='auto')
    duel.add_argument('--gap', type=int, default=3)
    duel.add_argument('--jitter', type=float, default=0)
    custom = commands.add_parser('scenario', help='play a custom sim.scenario.v1 file')
    custom.add_argument('file', type=Path)
    for cmd in (duel, game):
        cmd.add_argument('--systems', type=Path, help='JSON mapping of optional sim.systems modules')
    for cmd in (duel, game, custom):
        cli_output.options(cmd, viewer=True)
        cmd.add_argument('--rules', type=Path)
        cmd.add_argument('--stats', action='store_true', help='open at the final sample in the statistics panel')
        cmd.add_argument('--highlights', action='store_true', help='mark key samples in a referee export')
        cmd.add_argument('--seed', type=int)
        cmd.add_argument('--seat', type=int, help='export ONLY this seat, excluding all referee frames')
        cmd.add_argument('--seconds', type=int, help='duration, or a shorter window of a custom scenario')
        cmd.add_argument('--every', type=int, default=1, help='record every N controller observations')
        cmd.add_argument('--interval', type=float, default=3 if cmd is game else 1)
        if cmd is not custom:
            cmd.add_argument('--hz', type=int, default=2 if cmd is game else 4)
            cmd.add_argument('--reverse', action='store_true')
    return cli


def generate(args, *, pair=None):
    if args.highlights and args.seat is not None:
        raise ValueError('highlights require a referee recording')
    rules = Rules.load(args.rules)
    if args.seconds is not None and args.seconds < 1:
        raise ValueError('choose a positive duration')
    until = None
    if args.mode == 'scenario':
        world = scenario.reset(args.file, seed=args.seed, rules=rules, trace=False)
        controllers = {}
        if args.seconds is not None:
            until = min(args.seconds, world.limit/world.hz)
    elif args.mode == 'match':
        teams = tuple(None if x.strip() == '-' else int(x) for x in args.teams.split(','))
        stock = tuple(map(int, args.stock.split(','))) if args.stock else None
        config = match.Match(teams, names(args.strategies), terrain=args.terrain, spacing=args.spacing,
                             cap=args.cap, stock=stock, rotation=args.rotation, limit_s=args.seconds or 600,
                             hz=args.hz, interval=args.interval, civs=civs(args.civs), ages=ages(args.ages))
        book = system_options.merge_openings(
            args.openings, system_options.load(getattr(args, 'systems', None)))
        wspec = getattr(args, 'wildlife', None)
        if wspec is not None:
            if pair is not None:
                from .. import converted
                if wspec is wildlife_mod.DEMO_FLAG or (isinstance(wspec, str) and wspec in wildlife_mod.DEMO_NAMES):
                    book = converted.wildlife_opening(pair, mode='illustrative')
                elif wspec == 'converted':
                    book = converted.wildlife_opening(pair, mode='converted')
                elif wspec == 'release_only':
                    book = converted.wildlife_opening(pair, mode='release_only')
                else:
                    book = converted.wildlife_opening(pair, source=wspec, mode='converted')
            else:
                book = wildlife_mod.opening(match.openings(book), wspec, rules=rules)
        world, controllers = match.setup(config, seed=args.seed or 0, reverse=args.reverse,
                                         book=book, rules=rules, trace=False)
    else:
        def army(side):
            return arena.Army(getattr(args, side), getattr(args, side+'_ai'),
                              names(getattr(args, side+'_tech')),
                              civ=getattr(args, side+'_civ'), age=getattr(args, side+'_age'))

        config = arena.Arena(army('left'), army('right'), distance=args.distance, terrain=args.terrain,
                             limit_s=args.seconds or 120, hz=args.hz, interval=args.interval,
                             gap=args.gap, jitter=args.jitter,
                             systems=system_options.load(getattr(args, 'systems', None)))
        world, controllers = arena.setup(config, seed=args.seed or 0, reverse=args.reverse,
                                         rules=rules, trace=False)
    result = capture(world, controllers, interval=args.interval, until=until, every=args.every,
                     seat=args.seat, mode=args.mode)
    if args.stats:
        result['startPage'] = 'stats'
    return highlights(result) if args.highlights else result


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    try:
        path = cli_output.destination(args, "viewer", ".html")
        if path.exists():
            raise FileExistsError('output already exists, choose another name')
        if path.suffix.lower() != '.html':
            raise ValueError('output must end in .html')
        from ..converted import configured
        pair = configured(args.mode, args)
        record = generate(args, pair=pair if args.mode == 'match' else None)
        save(record, path)
        cli_output.saved(args, path)
        print(path.name, len(record['frames']), 'frames', record['stop'])
    except (ValueError, OSError, KeyError, TypeError) as exc:
        cli.error(str(exc))


if __name__ == '__main__':
    main()
