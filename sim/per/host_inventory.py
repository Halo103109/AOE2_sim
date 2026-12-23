"""Availability proof for local inventory queries on omitted unit types.

The optional reference table contains no Spec. It cannot enable placement,
production, upgrades or field reads. Unknown foreign facts stay unknown.
"""
from collections import defaultdict
from types import MappingProxyType

from .language import ScriptError


def reference_fields(index):
    """Optional observation metadata. No strategy or extra unit definitions."""
    resources = {}
    for key, row in index.get("inventory_resources", {}).items():
        if (not isinstance(key, str) or not key.isdecimal() or str(int(key)) != key
                or not isinstance(row, dict)):
            raise ScriptError("invalid resource reference")
        base = {"class_id", "category", "speed100"}
        weapon = {"reach100", "blast_radius100", "blast_level"}
        if (row.keys() != (base | weapon if row.get("category") == 70 else base)
                or any(type(v) is not int or not 0 <= v < 2**31 for v in row.values())
                or row["category"] not in (10, 30, 70) or row["class_id"] >= 70
                or row.get("blast_level", 0) > 255):
            raise ScriptError("invalid resource attributes")
        resources[int(key)] = dict(row)
    ages = {}
    for key, age in index.get("inventory_research", {}).items():
        item = index.get("research", {}).get(key)
        if (not isinstance(key, str) or not key.isdecimal() or str(int(key)) != key
                or type(age) is not int or age not in (2, 3, 4)
                or not item or item.get("key") or item.get("producer_id", -1) <= 0
                or item.get("seconds", 0) <= 0 or not item.get("required")
                or len(item["required"]) != item["required_count"]
                or (99+age) not in item["required"]):
            raise ScriptError("invalid age-gated research reference")
        ages[int(key)] = age
    return resources, ages


class QueryRoster:
    __slots__ = ("_gates", "_trees")

    def __init__(self, index, live):
        classes = index["inventory_classes"]
        raw = index.get("units", {})
        if not raw or not isinstance(classes, dict) or set(classes) != set(raw):
            raise ScriptError("inventory classes must cover every reference entry")
        groups = defaultdict(list)
        units = {}
        for key, row in raw.items():
            cls = classes[key]
            if (not isinstance(key, str) or not key.isdecimal() or str(int(key)) != key
                    or type(cls) is not int or cls not in range(70)
                    or type(row.get("age")) is not int or row["age"] not in range(1, 5)
                    or type(row.get("available_in_rules")) is not bool):
                raise ScriptError("invalid inventory reference")
            uid = int(key)
            if 900 <= uid < 1000:
                raise ScriptError("ambiguous unit or reserved PER category")
            groups[900+cls].append(uid)
            units[uid] = row
        trees = {}
        for civ, data in index["civilizations"].items():
            ids = data["visible_units"]
            if (not isinstance(civ, str) or not civ or not ids or any(type(i) is not int for i in ids)
                    or not set(ids) <= units.keys()
                    or set(ids) != {u["id"] for u in data["entries"]
                                    if u["kind"] in ("unit", "building", "ship")}):
                raise ScriptError("incomplete civilization inventory")
            trees[civ] = frozenset(ids)
        known = dict(groups)
        known.update({uid: (uid,) for uid in units})
        for token, entries in index["lines"].items():
            if (not isinstance(token, str) or not token.startswith("-") or not token[1:].isdecimal()
                    or str(int(token)) != token or int(token) >= -1):
                raise ScriptError("bad inventory line")
            known[int(token)] = tuple(r["id"] for r in entries)
        # Never mistakenly treat a supported alternate form as absent. A
        # partially bound class or line continues through the actual index.
        gates = {}
        for token, ids in known.items():
            if token in live or not ids or any(type(i) is not int or i not in units for i in ids):
                continue
            requirements = set()
            for uid in ids:
                row = units[uid]
                root = row.get("other_form_of")
                root = uid if root is None else root
                if type(root) is not int or root not in units:
                    raise ScriptError("unresolved inventory form")
                parent = units[root]
                if parent.get("other_form_of") is not None:
                    raise ScriptError("nested inventory form")
                if (row["available_in_rules"] or parent["available_in_rules"]
                        or row.get("key") or parent.get("key") or uid in live or root in live):
                    break
                requirements.add((min(row["age"], parent["age"]), root))
            else:
                gates[token] = tuple(sorted(requirements))
        # Some live actors only appear when one of several producible forms
        # changes state (e.g. dismounting). All possible origins must be
        # excluded. Never infer the converse, or create a trainable alias.
        for key, roots in index.get("inventory_children", {}).items():
            if (not isinstance(key, str) or not key.isdecimal() or str(int(key)) != key
                    or int(key) in known or int(key) in live or 900 <= int(key) < 1000
                    or not isinstance(roots, list) or not roots
                    or any(type(k) is not int or k not in units for k in roots)
                    or len(set(roots)) != len(roots)):
                raise ScriptError("invalid child inventory reference")
            gates[int(key)] = tuple(sorted((units[k]["age"], k) for k in roots))
        self._trees = MappingProxyType(trees)
        self._gates = MappingProxyType(gates)

    def __deepcopy__(self, memo):
        return self  # private mappings of immutable values

    def classify(self, code, view):
        gates = self._gates.get(code)
        if not gates:
            return None
        # Only own, ordinary single-civilization openings can exclude a
        # shared team unlock. Earlier ages are safe for all rosters.
        tree = self._trees.get(view.civ) if set(view.allies) == {view.owner} else None
        if tree is not None:
            gates = tuple(pair for pair in gates if pair[1] in tree)
            if not gates:
                return "off-tree"
        if all(view.age < age for age, _ in gates):
            return "before-age"
        return "unmodeled"
