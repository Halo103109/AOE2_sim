"""Collect view-specific, offline diagnostic frames without changing controller cadence."""
from __future__ import annotations

from base64 import b64encode
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ..run import run

HERE = Path(__file__).resolve().parent
MAX_BYTES = 64 * 1024 * 1024


def _point(pos):
    return [round(x, 5) for x in pos]


def _piece(unit, owner, key, spec):
    return dict(id=key, owner=str(owner), kind=unit.kind, pos=_point(unit.pos),
                hp=unit.hp, size=spec.footprint, group=spec.group, finished=unit.finished)


def _owned(world, view):
    """Private details never go into a contact, even if that unit is visible."""
    result = []
    for u in view.own:
        if u.inside:
            continue
        spec = world.players[view.owner].types[u.kind]
        obj = _piece(u, view.owner, f'u{u.id}', spec)
        obj.update(maxHp=spec.hp, sight=spec.sight if u.finished else 2, order=u.order.verb,
                   queue=list(u.queue), carrying=u.cargo, cargo=u.cargo_kind, crew=u.capacity_used)
        result.append(obj)
    return result


def _stats(world, view):
    # Production and losses are cumulative, including changes between sampled frames.
    def totals(counts):
        return {name: int(n) for (owner, name), n in counts.items() if owner == view.owner and n}
    return dict(owner=str(view.owner), team=world.players[view.owner].slot.team,
                stock=view.stock, age=view.age, pop=view.pop, cap=view.limit,
                techs=view.techs, trained=totals(world.produced), lost=totals(world.losses),
                pending=dict(Counter(item for u in view.own for item in u.queue)))


def _resources(items):
    # Internal resource IDs can encode creation order and farm owners. Use visible geometry only.
    result = []
    occurrences = Counter()
    for kind, pos, amount in items:
        if amount <= 0:
            continue
        x, y = _point(pos)
        stem = f'n:{kind}:{x}:{y}'
        occurrences[stem] += 1
        result.append(dict(id=stem+':'+str(occurrences[stem]), kind=kind, pos=[x, y], amount=amount))
    return result


def _forest(cells):
    return [[x, y] for x, y in sorted(cells, key=lambda cell: (cell[1], cell[0]))]


def frame(world, seat=None):
    """All views for a local referee, or a single projection with no referee payload."""
    perspectives = {}
    if seat is None:
        referee = dict(units=[], stats=[], nodes=_resources(
            (n.kind, n.pos, n.amount) for n in world.nodes.values()))
        perspectives['ref'] = referee
    elif seat not in world.players:
        raise ValueError('unknown observer')
    for owner in (sorted(world.players) if seat is None else (seat,)):
        view = world.observe(owner)
        mine = _owned(world, view)
        stats = _stats(world, view)
        if seat is None:
            referee['units'].extend(mine)
            referee['stats'].append(stats)
        # Contact.id is a per-view handle. Never index world.units using a contact ID.
        contacts = [_piece(c, c.owner, f'c{c.id}', world.rules.types[c.kind]) for c in view.visible]
        nodes = _resources((kind, pos, count) for _, kind, pos, count, _, tick in view.resources
                           if tick == view.tick)
        entry = dict(units=mine+contacts, stats=[stats], nodes=nodes)
        if world.routes[owner].forest:
            entry['forest'] = _forest(world.routes[owner].forest)
        perspectives[str(owner)] = entry
    if seat is None and world.grid.forest:
        referee['forest'] = _forest(world.grid.forest)
    return dict(tick=world.tick, views=perspectives)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def capture(world, controllers=None, *, interval=1, until=None, every=1, seat=None, mode='scenario'):
    """Advance the supplied world. 'every' is a sampling stride, never a policy period."""
    if type(every) is not int or every < 1:
        raise ValueError('sampling stride must be positive')
    if seat is not None and (type(seat) is not int or seat not in world.players):
        raise ValueError('unknown observer')
    if mode not in ('scenario', 'arena', 'match'):
        raise ValueError('unknown viewer mode')
    frames = []
    size = count = 0
    stop = world.limit if until is None else world.ticks(until)

    def sample(w):
        nonlocal size, count
        count += 1
        if (count-1) % every and w.tick < stop and w.outcome is None:
            return
        row = frame(w, seat)
        size += len(_json(row).encode())
        if size > MAX_BYTES:
            raise ValueError('diagnostic recording exceeds 64 MiB, increase --every or reduce duration')
        frames.append(row)

    run(world, controllers, interval=interval, until=until, sample=sample)
    record = dict(schema='sim.viewer.v1', mode=mode, hz=world.hz, interval=interval, every=every,
                  terrain=list(world.grid.rows), rules=world.rules.fingerprint,
                  frames=frames, stop=(world.outcome or {}).get('status', 'sample') if seat is None else 'sample')
    if any(any(row) for row in world.grid.heights):
        record['heights'] = [list(row) for row in world.grid.heights]
    return record


def marked(record, markers):
    """Return a recording with exact, referee-only bookmarks. Never tag a single-seat file."""
    frames = record['frames']
    if not frames or 'ref' not in frames[0]['views']:
        raise ValueError('markers require a referee recording')
    if not isinstance(markers, (tuple, list)) or not 1 <= len(markers) <= 64:
        raise ValueError('expected 1 to 64 time markers')
    views = set(frames[0]['views'])
    previous, ticks, extra = -1, set(), set()
    for frame_data in frames:
        tick = frame_data['tick']
        if type(tick) is not int or not previous < tick <= 2**53-1:
            raise ValueError('frame times must increase')
        previous = tick
        ticks.add(tick)
        current = set(frame_data['views'])
        if current != views:
            if current != {'ref'}:
                raise ValueError('an extra frame must only contain the referee view')
            extra.add(tick)
    if previous in extra:
        raise ValueError('the final frame needs every recorded seat')
    clean, previous = [], -1
    for entry in markers:
        if (not isinstance(entry, dict) or not {'tick', 'label'} <= entry.keys()
                or entry.keys() - {'tick', 'label', 'note'}):
            raise ValueError('expected tick, label and an optional note')
        tick = entry['tick']
        if type(tick) is not int or tick not in ticks or tick <= previous:
            raise ValueError('use increasing, distinct ticks with an actual frame')
        for key, limit in (('label', 24), ('note', 96)):
            if key not in entry:
                continue
            value = entry[key]
            if (type(value) is not str or not 1 <= len(value) <= limit
                    or not value.isprintable() or value != value.strip()):
                raise ValueError('expected short printable marker text')
        clean.append(dict(entry))
        extra.discard(tick)
        previous = tick
    if extra:
        raise ValueError('every extra referee frame needs an event')
    return dict(record, markers=clean)


def _validate_landscape(record):
    has_heights = 'heights' in record
    frames = record.get('frames', ())
    has_forest = any(
        isinstance(frame_data, dict) and isinstance(frame_data.get('views'), dict)
        and any(isinstance(view, dict) and 'forest' in view
                for view in frame_data['views'].values())
        for frame_data in frames
    )
    if not has_heights and not has_forest:
        return
    terrain = record.get('terrain')
    if (not isinstance(terrain, (list, tuple)) or not terrain
            or not all(isinstance(row, str) and row and len(row) == len(terrain[0])
                       for row in terrain)):
        raise ValueError('terrain must be a non-empty rectangular grid')
    width, height = len(terrain[0]), len(terrain)
    if has_heights:
        heights = record['heights']
        if not isinstance(heights, (list, tuple)) or len(heights) != height:
            raise ValueError('heights must match map dimensions')
        for row in heights:
            if not isinstance(row, (list, tuple)) or len(row) != width:
                raise ValueError('heights must match map dimensions')
            for value in row:
                if type(value) is not int or not 0 <= value <= 2**53-1:
                    raise ValueError('heights must be non-negative integers')
    if has_forest:
        for frame_data in frames:
            if not isinstance(frame_data, dict) or not isinstance(frame_data.get('views'), dict):
                continue
            for view in frame_data['views'].values():
                if not isinstance(view, dict) or 'forest' not in view:
                    continue
                cells = view['forest']
                if not isinstance(cells, (list, tuple)):
                    raise ValueError('forest must be a sequence of [x, y] pairs')
                for cell in cells:
                    if not isinstance(cell, (list, tuple)) or len(cell) != 2:
                        raise ValueError('each forest cell must be an [x, y] integer pair')
                    x, y = cell
                    if (type(x) is not int or type(y) is not int
                            or not (0 <= x < width and 0 <= y < height)):
                        raise ValueError('forest cell outside map')


def render(record):
    """Self-contained HTML. Script hashes are for the bundled UI, never supplied data."""
    if 'markers' in record:
        record = marked(record, record['markers'])
    _validate_landscape(record)
    template = (HERE/'page.html').read_text(encoding='utf8')
    css = (HERE/'viewer.css').read_text(encoding='utf8')
    script = (HERE/'viewer.js').read_text(encoding='utf8')
    checksum = b64encode(sha256(script.encode()).digest()).decode('ascii')
    payload = (_json(record).replace('&', r'\u0026').replace('<', r'\u003c').replace('>', r'\u003e')
               .replace('\u2028', r'\u2028').replace('\u2029', r'\u2029'))
    return (template.replace('__STYLE__', css).replace('__HASH__', checksum)
            .replace('__SCRIPT__', script).replace('__DATA__', payload))


def save(record, output):
    path = Path(output)
    if path.suffix.lower() != '.html':
        raise ValueError('choose a new .html output path')
    text = render(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf8', newline='\n') as out:
        out.write(text)
    return path
