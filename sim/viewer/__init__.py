"""Collect view-specific, offline diagnostic frames without changing controller cadence."""
from __future__ import annotations

from base64 import b64encode
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ..converted import LIVE, TITLES
from ..rules import digest
from ..run import run

HERE = Path(__file__).resolve().parent
MAX_BYTES = 64 * 1024 * 1024
# Keys identify normalized rule content. Paths and user-supplied labels do not prove provenance.
WORK_RULES = '4da297de72422d480e791b3e7b696edd29ec0d380149ddc7995cdaa1b4d97ed4'
WORK_HARVEST = 'c590d0dcf8065ef53f319920172672d36c29784f69325f3007e50ddb970bf9ab'
PROFILES = {
    WORK_RULES: 'DAT 188329 · 工种转换档',
    'cbefa8024c398bab936547d7f554dfc9beec48431e8ffc9849f5164749387d9e': 'DAT 188329 · 战斗转换档',
    LIVE: TITLES[LIVE],
    'f78108ffa1e8861df764187050b287775558f6647a0fa1d6cd5e5069215e2fd4': '内置参考参数',
    '24ddde3f958eca968e93975b2f2f37be3dfd255d7c7562459f721c00cb6d9583': '内置扩展示例',
    '95514f8a1d7b4049c8109f4c6c197150ff1719f184c678ccf2ae66365916dadc': 'DAT 188329 · 常规转换档',
    '47cbba905d7c676a6d6e90516b40ed56424673c489fbe20910a7f5934be9a6fd': 'DAT 188329 · 城堡基础档',
    'ca2769c22bcd3995a75a60fc0bf3976955d19617fb7c5658d77db8172b15f052': 'DAT 188329 · 帝王基础档',
    'ac24adb4f4a17bec107b9f743b16ebd1273afc032b1236f99f1b33f9f87fc6d8': 'DAT 188329 · 竞技场转换档',
}
HARVEST_PROFILES = {
    '52755b17c2d786cf6a3a1c14b1291704ba7494044e2a57abb4ba8c6513e19946': '示例采集 · 无田地绑定',
    'ff4bc9faf2cf228dad6536eca373a5671f0b22910a98944e98fcd307de70561c': '示例采集',
}


def harvest_fingerprint(system):
    """Hash the public settings, including the field bindings excluded from the source hash."""
    if system is None:
        return None
    return digest(dict(config=system.fingerprint, bindings=dict(system.farm_sources)))


def _source_label(record):
    rules = record['rules']
    label = PROFILES.get(rules, '自定义规则 · 来源未核实')
    if 'harvest' not in record:
        # Older frozen campaigns must still reproduce their original HTML byte for byte.
        return label
    key = record['harvest']
    if key is None:
        return label + ' · 通用采集' if label.startswith('DAT ') else label
    if not isinstance(key, str) or len(key) != 64 or any(c not in '0123456789abcdef' for c in key):
        raise ValueError('invalid harvest fingerprint')
    if key == WORK_HARVEST and rules in (WORK_RULES, LIVE):
        return label + ' · 工种采集 · 待实机校准'
    return label + ' · ' + HARVEST_PROFILES.get(key, '采集来源未核实')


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
    types = world.players[view.owner].types

    def fighter(spec):
        return bool(not spec.footprint and spec.attack > 0 and not spec.gathers)

    roster = [types[u.kind] for u in view.own]
    mobile = [spec for spec in roster if fighter(spec)]
    lost = totals(world.losses)
    return dict(owner=str(view.owner), team=world.players[view.owner].slot.team,
                forces=len(mobile), fleet=sum(s.medium == 'water' for s in mobile),
                workers=sum(bool(s.gathers) and not s.footprint for s in roster),
                fallen=sum(n for name, n in lost.items() if name in types and fighter(types[name])),
                stock=view.stock, age=view.age, pop=view.pop, cap=view.limit,
                techs=view.techs, trained=totals(world.produced), lost=lost,
                pending=dict(Counter(item for u in view.own for item in u.queue)))


def _resources(items):
    # Internal resource IDs can encode creation order and farm owners. Use visible geometry only.
    result = []
    occurrences = Counter()
    for kind, pos, amount, *species in items:
        if amount <= 0:
            continue
        x, y = _point(pos)
        stem = f'n:{kind}:{x}:{y}'
        occurrences[stem] += 1
        result.append(dict(id=stem+':'+str(occurrences[stem]), kind=kind, pos=[x, y], amount=amount,
                           **(dict(species=species[0]) if species and species[0] else {})))
    return result


def _animals(rows):
    """Animal rows of ``sim.wildlife``: seat rows for a seat, all of them for the referee."""
    result = []
    for key, food, (_, species, behavior, act, pos, hp, full, keeper) in rows:
        item = dict(species=species, behavior=behavior, act=act, pos=_point(pos))
        if key:
            item['id'] = key
        if full:
            item.update(hp=hp, maxHp=full)
        if food:
            item['food'] = food
        if keeper:
            item['owner'] = str(keeper)
        result.append(item)
    return result


def _forest(cells):
    return [[x, y] for x, y in sorted(cells, key=lambda cell: (cell[1], cell[0]))]


def frame(world, seat=None, *, seats=True):
    """All views for a local referee, or a single projection with no referee payload.

    ``seats=False`` leaves the projections of the seats out of the referee's frame.
    """
    perspectives = {}
    if seat is None:
        beasts = getattr(getattr(world, 'systems', None), 'wildlife', None)
        referee = dict(units=[], stats=[], nodes=_resources(
            (n.kind, n.pos, n.amount, *((beasts.animals[n.id].species,)
             if beasts and n.id in beasts.animals else ())) for n in world.nodes.values()))
        if beasts:
            referee['wildlife'] = _animals(
                (f'a{-uid}' if uid else '', world.nodes[uid].amount if uid else 0, row)
                for uid, row in beasts.referee(world))
        perspectives['ref'] = referee
        modules = getattr(world, 'systems', None)
        if modules and getattr(modules, 'projectiles', None):
            from ..projectiles import Flight
            missiles = modules.projectiles
            referee['flights'] = [
                dict(id=s.key, pos=s.at(world.tick), aim=s.aim, owner=s.owner,
                     mode=missiles.weapon(s.kind).mode)
                for s in world.shots if isinstance(s, Flight)]
            # Copy the tick buffer even with trace=False. Never put its refereeing
            # information in a player's view or in a persistent combat checksum.
            referee['impacts'] = [dict(e) for e in missiles.impacts]
        if modules and getattr(modules, 'auras', None):
            referee['auras'] = modules.auras.coverage(world)
    elif seat not in world.players:
        raise ValueError('unknown observer')
    for owner in (sorted(world.players) if seat is None else (seat,)):
        view = world.observe(owner)
        mine = _owned(world, view)
        stats = _stats(world, view)
        if seat is None:
            referee['units'].extend(mine)
            referee['stats'].append(stats)
            if not seats:
                continue
        # Contact.id is a per-view handle. Never index world.units using a contact ID.
        contacts = [_piece(c, c.owner, f'c{c.id}', world.rules.types[c.kind]) for c in view.visible]
        # Only worlds with separate animals have these rows, and only for animals in sight.
        beasts = getattr(view, 'wildlife', None)
        species = {row[0]: row[1] for row in beasts or () if row[0]}
        nodes = _resources((kind, pos, count, species.get(key))
                           for key, kind, pos, count, _, tick in view.resources if tick == view.tick)
        entry = dict(units=mine+contacts, stats=[stats], nodes=nodes)
        if beasts is not None:
            food = {row[0]: row[3] for row in view.resources}
            entry['wildlife'] = _animals((f'a{-row[0]}' if row[0] else '', food.get(row[0], 0), row)
                                         for row in beasts)
        # The frozen campaign runner predates dynamic trees.
        if forest := getattr(world.routes[owner], 'forest', None):
            entry['forest'] = _forest(forest)
        perspectives[str(owner)] = entry
    if seat is None and getattr(world.grid, 'forest', None):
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
                  harvest=harvest_fingerprint(getattr(world, 'harvest', None)),
                  frames=frames, stop=(world.outcome or {}).get('status', 'sample') if seat is None else 'sample')
    if seat is None and world.outcome and world.outcome.get('winners'):
        record['winners'] = [str(k) for k in world.outcome['winners']]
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


def highlights(record):
    """Mark the first sample satisfying each condition, not an inferred event time."""
    frames = record['frames']
    if not frames or 'ref' not in frames[0]['views']:
        raise ValueError('highlights require a referee recording')
    if 'markers' in record:
        raise ValueError('keep existing event markers')
    seen, marks = set(), {}

    def mark(tick, label, note):
        if label not in seen:
            seen.add(label)
            marks.setdefault(tick, []).append((label, note))

    peak = None
    start = frames[0]['tick']
    mark(start, '开局', '关键点按采样帧标注，事件可能发生在上一次采样之后。')
    first = {p['owner']: p for p in frames[0]['views']['ref']['stats']}
    for f in frames:
        tick, view = f['tick'], f['views']['ref']
        if all('forces' in p for p in view['stats']):
            n = sum(p['forces'] for p in view['stats'])
            if peak is None or n > peak[0]:
                peak = n, tick
        if tick == start:
            continue
        for p in view['stats']:
            old = first[p['owner']]
            who = '席位 '+p['owner']
            if p['age'] > old['age']:
                age = {2: '封建时代', 3: '城堡时代', 4: '帝王时代'}.get(p['age'], '时代 '+str(p['age']))
                mark(tick, age, f'首次采样到{who}已进入{age}。')
            if p.get('fallen', 0) > old.get('fallen', 0):
                mark(tick, '出现战损', f'首次采样到{who}损失作战单位。')
            if p.get('fleet', 0) > old.get('fleet', 0):
                mark(tick, '战船增加', f'首次采样到{who}战船数量超过开局。')
        for u in view['units']:
            who = '席位 '+u['owner']
            if u.get('crew') and not u['size']:
                mark(tick, '载具运兵', f'采样时{who}的运输单位载有乘员。')
            if u['kind'] == 'dock' and u['finished']:
                mark(tick, '船坞就绪', f'采样时{who}已有完工的船坞。')
            if u['kind'] == 'ram':
                mark(tick, '冲车出场', f'采样时{who}已有冲车在场。')
    if peak and peak[0]:
        mark(peak[1], '兵力峰值', f'全部席位合计作战单位 {peak[0]}，为采样峰值。')
    mark(frames[-1]['tick'], '终局' if record['stop'] != 'sample' else '结束采样',
         {'timeout': '达到对局时限，无胜者。', 'draw': '平局。', 'win': '已决出胜者。'}.get(
             record['stop'], '已到最后一个采样时刻。'))
    return marked(record, [
        dict(tick=tick, label=' · '.join(k for k, _ in items)[:24].rstrip(),
             note=''.join(note for _, note in items)[:96].rstrip())
        for tick, items in sorted(marks.items())
    ])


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
    tagged = dict(record, profile=_source_label(record))
    payload = (_json(tagged).replace('&', r'\u0026').replace('<', r'\u003c').replace('>', r'\u003e')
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
