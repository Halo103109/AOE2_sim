"""Read-only opening identities, independent of runtime entity IDs."""
from types import MappingProxyType

from .schema import ScenarioReferenceError
from .validation import require_valid


class ScenarioIndex:
    __slots__ = ("_players", "_entities", "_resources", "_areas", "_objects", "_sources")

    def __init__(self, spec):
        scene = require_valid(spec)
        entities = {o.ref: o for o in scene.entities}
        resources = {r.ref: r for r in scene.resources}
        objects = entities | resources
        for attr, table in (
            ("_players", {p.id: p for p in scene.players}),
            ("_entities", entities), ("_resources", resources), ("_objects", objects),
            ("_areas", {a.ref: a for a in scene.areas}),
            ("_sources", {o.source_object_id: o for o in objects.values() if o.source_object_id is not None}),
        ):
            object.__setattr__(self, attr, MappingProxyType(table))

    def __setattr__(self, attr, value):
        raise AttributeError("read-only scenario index")

    def __delattr__(self, attr):
        raise AttributeError("read-only scenario index")

    def _find(self, table, key, kind):
        if type(key) is kind and key in table:
            return table[key]
        if type(key) is not kind or (kind is str and (key in self._objects or key in self._areas)):
            raise ScenarioReferenceError("IR_REF_KIND_MISMATCH", key)
        raise ScenarioReferenceError("IR_REF_NOT_FOUND", key)

    def player(self, player_id):
        return self._find(self._players, player_id, int)

    def entity(self, ref):
        return self._find(self._entities, ref, str)

    def resource(self, ref):
        return self._find(self._resources, ref, str)

    def area(self, ref):
        return self._find(self._areas, ref, str)

    def object(self, ref):
        return self._find(self._objects, ref, str)

    def by_source_object_id(self, source_id):
        return self._find(self._sources, source_id, int)


def build_index(spec):
    return ScenarioIndex(spec)
