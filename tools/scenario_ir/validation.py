"""Schema, bounds and reference checks independent of simulation rules."""
from ._structure import (DIGEST, IDENTIFIER, Reader, ScenarioValidationError, Stop,
                         canonical, plain)
from .limits import DEFAULT_LIMITS
from .schema import ScenarioSpec


def _check(reader, spec):
    add = reader.add

    def require(ok, path, message="invalid value", code="IR_VALUE_INVALID"):
        if not ok:
            add(path, message, code)

    def ident(name, path):
        require(IDENTIFIER.fullmatch(name), path, "invalid identifier")

    def digest(value, path):
        require(value is None or DIGEST.fullmatch(value), path, "invalid digest")

    def typ(t, kinds, path):
        if t is not None:
            require(t.namespace in kinds, path + "/namespace", "unexpected type namespace")
            if t.namespace.startswith("sim."):
                require(type(t.value) is str and IDENTIFIER.fullmatch(t.value), path + "/value")
            else:
                require(type(t.value) is int and t.value >= 0, path + "/value")

    def unique(index, key, obj, path, code="IR_ID_DUPLICATE"):
        if key in index:
            add(path, "duplicate key", code)
        else:
            index[key] = obj

    require(spec.schema == "sim.scenario_ir.v1", "/schema", "unsupported schema", "IR_SCHEMA_UNSUPPORTED")
    require(spec.seed >= 0, "/seed")
    require(spec.hz >= 1, "/hz")
    for f in ("family_id", "scenario_id", "variant_id"):
        ident(getattr(spec.identity, f), "/identity/" + f)
    digest(spec.identity.parent_digest, "/identity/parent_digest")
    seconds = spec.settings.source_limit_s
    require(seconds is None or seconds > 0, "/settings/source_limit_s")

    grid = spec.map
    w, h = grid.width, grid.height
    require(w > 0 and h > 0, "/map", "positive dimensions required", "IR_MAP_DIMENSIONS")
    for name in ("terrain", "heights"):
        rows = getattr(grid, name)
        p = "/map/" + name
        require(len(rows) == h and all(len(row) == w for row in rows),
                p, "matrix size mismatch", "IR_MAP_DIMENSIONS")
        symbols = name == "terrain" and grid.terrain_namespace == "sim.grid.v1"
        for y, row in enumerate(rows):
            for x, cell in enumerate(row):
                ok = cell in (".", "~", "=", "#") if symbols else type(cell) is int and cell >= 0
                if not ok:
                    add(f"{p}/{y}/{x}", "invalid map cell")

    def point(pos, path):
        require(0 <= pos[0] < w and 0 <= pos[1] < h,
                path, "outside map", "IR_POSITION_BOUNDS")

    players, objects, sources, areas, pairs, attached = {}, {}, {}, {}, {}, {}
    unit_types = ("sim.unit", "sim.building", "aoe2de.unit")
    tech_types = ("sim.tech", "aoe2de.tech")
    require(spec.players, "/players", "empty player list")
    for i, seat in enumerate(spec.players):
        p = f"/players/{i}"
        require(seat.id > 0, p + "/id")
        unique(players, seat.id, seat, p + "/id")
        require(seat.team is None or seat.team >= 0, p + "/team")
        require(seat.age > 0, p + "/age")
        require(seat.pop_cap > 0, p + "/pop_cap")
        require(seat.facing in (-1, 0, 1), p + "/facing")
        typ(seat.civ, ("sim.civ", "aoe2de.civ"), p + "/civ")
        for f in ("food", "wood", "gold", "stone"):
            require(getattr(seat.stock, f) >= 0, p + "/stock/" + f)
        for f in ("techs", "disabled_units", "disabled_techs"):
            values = getattr(seat, f)
            require(len(set(values)) == len(values), p + "/" + f, "repeated type")
            for j, value in enumerate(values):
                typ(value, unit_types if f == "disabled_units" else tech_types, f"{p}/{f}/{j}")
        require(set(seat.techs).isdisjoint(seat.disabled_techs), p + "/disabled_techs",
                "initial technology also disabled")

    for group in ("entities", "resources"):
        for i, obj in enumerate(getattr(spec, group)):
            p = f"/{group}/{i}"
            ident(obj.ref, p + "/ref")
            unique(objects, obj.ref, (group, obj), p + "/ref")
            sid = obj.source_object_id
            if sid is not None:
                require(sid >= 0, p + "/source_object_id")
                unique(sources, sid, obj, p + "/source_object_id", "IR_SOURCE_ID_DUPLICATE")
            point(obj.pos, p + "/pos")

    area_refs = {a.ref for a in spec.areas}

    def entity(ref, path, group="entities"):
        if ref is None:
            add(path, "required reference", "IR_FIELD_REQUIRED")
        elif ref not in objects and ref in area_refs:
            add(path, "expected object, got area", "IR_REF_KIND_MISMATCH")
        elif ref not in objects:
            add(path, "object not found", "IR_REF_NOT_FOUND")
        else:
            kind, obj = objects[ref]
            if kind == group or (kind == "entities" and obj.category == "unclassified"):
                return obj
            add(path, "unexpected reference type", "IR_REF_KIND_MISMATCH")

    links = {}
    for i, obj in enumerate(spec.entities):
        p = f"/entities/{i}"
        if obj.category == "gaia":
            valid_owner = obj.owner is None
        else:
            valid_owner = obj.owner in players or (obj.owner is None and obj.category == "unclassified")
        require(valid_owner, p + "/owner", "invalid owner", "IR_OWNER_INVALID")
        types = {"unit": ("sim.unit", "aoe2de.unit"), "building": ("sim.building", "aoe2de.unit"),
                 "gaia": unit_types, "unclassified": ("aoe2de.unit",)}
        typ(obj.type, types[obj.category], p + "/type")
        require(obj.hp is None or obj.hp > 0, p + "/hp")
        require(obj.facing is None or 0 <= obj.facing < 360, p + "/facing")
        require(obj.category != "unit" or obj.construction != "foundation", p + "/construction")
        if obj.garrisoned_in is not None:
            entity(obj.garrisoned_in, p + "/garrisoned_in")
            links[obj.ref] = (obj.garrisoned_in, p + "/garrisoned_in")

    # Iterative linear traversal also accepts long, acyclic forward chains.
    done = set()
    for start in links:
        ref, visited = start, set()
        while ref in links and ref not in done:
            if ref in visited:
                add(links[ref][1], "cyclic garrison", "IR_GARRISON_CYCLE")
                break
            visited.add(ref)
            ref = links[ref][0]
        done.update(visited)

    for i, res in enumerate(spec.resources):
        p = f"/resources/{i}"
        typ(res.source_type, ("sim.resource", "aoe2de.unit"), p + "/source_type")
        require(res.amount > 0, p + "/amount")
        creator = res.generated_by
        path = p + "/generated_by"
        if res.creation == "standalone" or creator is None:
            require(res.creation == "standalone" and creator is None,
                    path, "invalid resource origin", "IR_RESOURCE_ORIGIN_INVALID")
        else:
            obj = entity(creator, path)
            if obj:
                require(obj.category in ("building", "unclassified"), path,
                        "must reference a building", "IR_RESOURCE_ORIGIN_INVALID")
            unique(attached, creator, res, path, "IR_RESOURCE_ORIGIN_INVALID")

    for i, rel in enumerate(spec.relations):
        p = f"/relations/{i}"
        require(rel.source in players, p + "/source", "unknown player", "IR_REF_NOT_FOUND")
        require(rel.target in players, p + "/target", "unknown player", "IR_REF_NOT_FOUND")
        require(rel.source != rel.target, p, "self relation")
        unique(pairs, (rel.source, rel.target), rel, p, "IR_RELATION_DUPLICATE")
    for i, area in enumerate(spec.areas):
        p = f"/areas/{i}"
        ident(area.ref, p + "/ref")
        unique(areas, area.ref, area, p + "/ref")
        a, b, c, d = area.bounds
        require(0 <= a < c <= w and 0 <= b < d <= h, p + "/bounds",
                "invalid rectangle", "IR_AREA_BOUNDS")

    for i, order in enumerate(spec.initial_orders):
        p = f"/initial_orders/{i}"
        actor = entity(order.actor, p + "/actor")
        require(order.owner in players and (not actor or actor.owner == order.owner),
                p + "/owner", "invalid actor owner", "IR_OWNER_INVALID")
        require(order.item == "", p + "/item")
        require((order.verb == "move") == (order.point is not None), p + "/point")
        if order.point is not None:
            point(order.point, p + "/point")
        expected = {"attack": "entity", "gather": "resource"}.get(order.verb)
        target = order.target
        require((target.kind if target else None) == expected, p + "/target",
                "wrong target kind", "IR_REF_KIND_MISMATCH")
        if target and target.kind != "player":
            require(target.id is None, p + "/target/id")
            entity(target.ref, p + "/target/ref", "entities" if target.kind == "entity" else "resources")

    story = spec.story
    if story:
        require(bool(story.format_version.strip()), "/story/format_version")
        for key in ("trigger_count", "condition_count", "effect_count"):
            require(getattr(story, key) >= 0, "/story/" + key)
        digest(story.program_digest, "/story/program_digest")
        digest(story.dependency_digest, "/story/dependency_digest")
        require(story.program_state != "available" or story.program_digest is not None,
                "/story/program_digest", "missing program digest")


def inspect_record(cls, data, limits, check):
    reader = Reader(limits)
    spec = None
    try:
        spec = reader.read(cls, data, "", type(data) is cls, 0)
        if spec:
            check(reader, spec)
            if len(canonical(plain(spec))) > limits.max_bytes:
                reader.stop("", "canonical bytes")
    except Stop:
        pass
    except RecursionError:
        reader.truncated = True
        if not reader.issues:
            reader.add("", "nesting", "IR_LIMIT_EXCEEDED")
    return spec, reader.report()


def validate(data, *, limits=DEFAULT_LIMITS):
    return inspect_record(ScenarioSpec, data, limits, _check)[1]


def require_valid(data, *, limits=DEFAULT_LIMITS):
    spec, report = inspect_record(ScenarioSpec, data, limits, _check)
    if not report.ok:
        raise ScenarioValidationError(report)
    return spec
