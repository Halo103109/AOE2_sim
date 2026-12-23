"""Explicit DE object, class and technology bridges for the standard sim profile.

An unknown item is reported, never replaced with a look-alike. Token domains
are separate: e.g. technology 101 and building 101 are not interchangeable.
"""
import json
from copy import deepcopy
from hashlib import sha256
from pathlib import Path

from ..rules import Rules
from .bindings import BUILDINGS, TECHS as TECH_NAMES, UNITS
from .host_map import SIZE_NAMES, TYPES as MAP_TYPES
from .language import ScriptError


def _ids(names):
    return {int(keys.split()[0]): kind for kind, keys in names.items()}


OBJECTS = {**_ids(UNITS), **_ids(BUILDINGS), 45: "dock", 209: "university",
           280: "mangonel", 283: "cavalier", 128: "trade_cart", 17: "trade_ship",
           21: "war_galley", 532: "heavy_fire_ship"}
TECHS = {101: "feudal", 102: "castle_age", 103: "imperial", 22: "loom",
         14: "horse_collar", 213: "wheelbarrow", 249: "hand_cart",
         202: "double_bit_axe", 203: "bow_saw", 435: "bloodlines", 200: "bodkin_arrow",
         197: "pikes", 100: "crossbows", 98: "elite_skirm", 67: "forging", 199: "fletching",
         55: "gold_mining", 278: "stone_mining", 209: "cavalier_line", 50: "masonry"}
CLASSES = {**dict.fromkeys(_ids(BUILDINGS), 903), 209: 903, 79: 952, 83: 904,
           4: 900, 7: 900, 24: 900, 6: 900, 74: 906, 93: 906, 358: 906,
           38: 912, 283: 912, 448: 947, 35: 913, 280: 913, 125: 918, 117: 927,
           539: 922, 529: 922, 420: 922, 13: 921, 21: 922, 532: 922}
LINES = {-299: (4, 24), -297: (7, 6), -295: (93, 358), -287: (38, 283), -286: (448,),
         -296: (74,), -398: (79,), -291: (35,), -292: (539, 21), -290: (280,),
         -293: (529, 532)}
# Sets are predicates, not trainable objects. A local profile may contain
# barracks and Donjon variants, or only a subset of the ranks.
SETS = {991: (93, 358, 359, 1786, 1787, 1788)}
# Different DE ranks, not alternate names for one simulation actor.
RAM_RANKS = (1258, 35, 422, 548)
BASE = {u: ids[0] for ids in LINES.values() for u in ids}
ID = {v: k for k, v in OBJECTS.items()}
TECH_ID = {v: k for k, v in TECHS.items()}
RES = ("food", "wood", "stone", "gold")
# Simulator stock and costs are F/W/G/S, unlike native F/W/S/G resource ids.
STOCK = (0, 1, 3, 2)
LABOR = {117: "sn-food-gatherer-percentage", 118: "sn-gold-gatherer-percentage",
         119: "sn-stone-gatherer-percentage", 120: "sn-wood-gatherer-percentage",
         264: "sn-enable-training-queue", 306: "sn-enable-research-queue"}
NAMES = {s: ID[kind] for kind, names in (UNITS | BUILDINGS).items()
         for s in (kind, kind.replace("_", "-"), *names.split()[1:])
         if not s.lstrip("+-").isdecimal()}
# The smaller object binder accepts class 904 when looking up a villager.
# A class is not an alias for object 83 in the general PER operand space.
NAMES["villager-class"] = 904
RESEARCH = {s: TECH_ID[kind] for kind, names in TECH_NAMES.items() if kind in TECH_ID
            for s in (kind, kind.replace("_", "-"), *names.split())}
RESEARCH.update({"ri-feudal-age": 101, "ri-castle-age": 102, "ri-imperial-age": 103,
                 "ri-crossbowman": 100, "ri-wheelbarrow": 213, "ri-hand-cart": 249,
                 "ri-gold-mining": 55, "ri-stone-mining": 278, "ri-cavalier": 209,
                 "ri-masonry": 50})
NAMES.update({"town-center-foundation": 621, "archer-line": -299, "skirmisher-line": -297,
              "spearman-set": 991, "spearman-line": -295, "knight-line": -287, "scout-cavalry-line": -286,
              "militia-line": -296, "militiaman-line": -296, "watch-tower-line": -398,
              "battering-ram-line": -291, "feudal-battering-ram": 1258, "villager-food": 978, "villager-wood": 979,
              "villager-stone": 980, "villager-gold": 981})
CIVS = {name: i+1 for i, name in enumerate((
    "briton", "frankish", "gothic", "teutonic", "japanese", "chinese", "byzantine",
    "persian", "saracen", "turkish", "viking", "mongol", "celtic", "spanish", "aztec",
    "mayan", "hun", "korean", "italian", "hindustanis", "incan", "magyar", "slavic",
    "portuguese", "ethiopian", "malian", "berbers", "khmer", "malay", "burmese",
    "vietnamese", "bulgarians", "tatars", "cumans", "lithuanians", "burgundians",
    "sicilians", "poles", "bohemians", "dravidians", "bengalis", "gurjaras", "romans",
    "armenians", "georgians"))}
CONSTANTS = {
    **NAMES, **CIVS, "fish-trap": 199, "hunting": 4, "boar-hunting": 5,
    "turkey": 833, "sheep": 594, "forage-bush": 59, "gold-mine": 66, "stone-mine": 102,
    "stone-wall-line": -399, "mangonel-line": -290, "galley-line": -292,
    "fire-galley-line": -293, "camel-rider-line": -288, "cavalry-archer-line": -298,
    "random-map": 0, "death-match": 2, "standard": 0, "conquest": 1,
    "extreme": -1, "hardest": 0, "hard": 1, "moderate": 2, "standard-difficulty": 3,
    "easiest": 4, "low-resources": 0, "medium-resources": 1, "high-resources": 2,
    "ultra-high-resources": 3,
    "enemy": 3, "ally": 0, "neutral": 1, "gaia": 0, "this-player": -201,
    "group-type-land-explore": 101, "group-type-water-explore": 103,
    "actionid-explore": 605, "orderid-explore": 705,
    "scout-center": 0, "scout-opposite": 1, "scout-corner": 2,
    "scout-enemy": 3, "scout-border": 4, "scout-mirror": 5, "scout-flank": 6,
    "ability-to-maintain-distance": 0, "ability-to-dodge-missiles": 1,
    "sn-enable-patrol-attack": 247,
    "sn-target-player-number": 249, "sn-focus-player-number": 251,
    "find-attacker": 0, "find-random": 1, "find-closest": 2, "find-ordered": 3,
    **{f"player-{k}": k for k in range(1, 9)},
    **{prefix+name: sign*(i+101) for i, name in enumerate((
        "ally", "computer", "computer-ally", "computer-enemy", "computer-neutral",
        "enemy", "human", "human-ally", "human-enemy", "human-neutral", "neutral"))
       for prefix, sign in (("any-", -1), ("this-any-", 1))},
    **{"every-"+name: 201+i for i, name in enumerate((
        "ally", "computer", "enemy", "human", "neutral"))},
    "villager-shepherd": 973, "villager-forager": 974, "villager-farmer": 975,
    "villager-hunter": 976, "villager-fisherman": 977, "villager-builder": 982,
    "villager-repairer": 983, "villager-base": 984, "trade-cart": 128, "trade-cog": 17, "palisade-wall": 72, "longbowman": 8,
    "elite-longbowman": 530, "longbowman-line": -276, "class-wall": 927,
    "class-warship": 922, "class-fishing-boat": 921, "class-relic": 942,
    "camel-line": -288, "turtle-ship-line": -282, "demolition-raft-line": -294, "caravel-line": -257,
    "sn-gate-type-for-wall": 304,
    "gate": 487, "gate-ascending": 487, "gate-descending": 490, "palisade-gate": 792,
    "demolition-ship": 527, "fire-ship": 529, "galleon": 442,
    "grp-none": -2, "search-order-none": 0, "search-order-ascending": 1,
    "search-order-descending": 2, "action-guard": 3, "action-follow": 4,
    "action-attack-ground": 6, "action-delete": 8, "action-unload": 9,
    "action-set-gather-point": 11, "action-goto-work": 13, "action-ungarrison-unit": 14,
    "stance-aggressive": 0, "stance-defensive": 1, "stance-stand-ground": 2, "stance-no-attack": 3,
    "scorpion-line": -289, "bombard-tower": 236, "trebuchet-set": 971,
    "eagle-warrior-line": -266, "university": 209, "wonder": 276, "deer-hunting": 6,
    "ri-onager": 257, "longboat-line": -283, "ri-elite-eagle-warrior": 434,
    "bombard-cannon": 36, "live-boar": 7, "ri-heavy-scorpion": 239, "hand-cannoneer": 5,
    "woad-raider-line": -268, "ri-man-at-arms": 222, "trebuchet": 331, "ri-champion": 264,
    "ri-halberdier": 429, "ri-banking": 17, "ri-long-swordsman": 207,
    "ri-two-handed-swordsman": 217, "teutonic-knight-line": -272, "missionary": 775,
    "outpost": 598, "islands": 19, "ri-heavy-cavalry-archer": 218, "ri-siege-onager": 320,
    "ri-blast-furnace": 75, "ri-galleon": 35, "mameluke-line": -275, "ri-fast-fire-ship": 246,
    "cavalry-archer": 39, "ri-heavy-camel": 236, "ri-caravan": 48, "ri-war-galley": 34,
    "team-islands": 23, "jaguar-man-line": -267, "monk-set": 970, "ri-careening": 374,
    "ri-dry-dock": 375, "ri-hussar": 428, "petard": 440, "samurai-line": -273,
    "huskarl-line": -278, "rocket-cart-line": -206, "ri-light-cavalry": 254, "camel": 329,
    "ri-siege-engineers": 377, "ri-parthian-tactics": 436, "easy": 3, "throwing-axeman-line": -271,
    "war-elephant-line": -270, "huskarl-set": 972, "ri-architecture": 51, "fire-lancer-line": -207,
    "plumed-archer-line": -265, "ri-cartography": 19, "ri-cannon-galleon": 37,
    "ri-heresy": 439, "ri-redemption": 316, "ri-sanctity": 231, "ri-bombard-tower": 64,
    "ri-hoardings": 379,
    "ri-elite-longboat": 372, "ri-elite-turtle-ship": 448, "ri-block-printing": 230,
    "ri-siege-ram": 255, "ri-atonement": 319, "ri-theocracy": 438, "ri-capped-ram": 96,
    "ri-gambesons": 875, "ri-shipwright": 373, "ri-heavy-demolition-ship": 244,
    "ri-devotion": 46, "ri-faith": 45, "ri-illumination": 233, "ri-fervor": 252,
    "ri-guilds": 15, "ri-tracking": 90, "ri-keep": 63, "ri-aznauri-cavalry": 924,
    "ri-savar": 526, "eagle-warrior": 751, "militiaman": 74, "ri-arson": 602,
    "socotra": 87, "conquistador": 771, "cavalier": 283, "any": 2, "halberdier": 359,
    "janissary": 46, "paladin": 569, "arambai-line": -250, "coastal": 13,
    "four-lakes": 140, "oasis": 31, "man-at-arms": 75, "gbeto-line": -255,
    "tarkan-line": -264, "catapult-ship-line": -213, "tiger-cavalry-line": -210,
    "white-feather-guard-line": -209,
    "long-swordsman": 77, "two-handed-swordsman": 473, "dromon": 1795,
    "heavy-demolition-ship": 528, "elite-longboat": 533, "turtle-ship": 831,
    "elite-turtle-ship": 832, "samurai": 291,
    "champion": 567, "elite-teutonic-knight": 554, "elite-eagle-warrior": 752,
    "elite-cataphract": 553, "elite-tarkan": 757, "elite-war-elephant": 558,
    "elite-berserk": 694, "siege-onager": 588, "onager": 550, "heavy-scorpion": 542,
    "arbalest": 492, "heavy-cavalry-archer": 474, "teutonic-knight": 25,
    "war-galley": 21, "fast-fire-ship": 532, "chu-ko-nu": 73, "elite-chu-ko-nu": 559,
    "cataphract": 40, "longboat": 250, "jaguar-warrior": 725,
    "janissary-line": -277, "conquistador-line": -263, "mangudai-line": -274,
    "war-wagon-line": -269, "berserk-line": -281, "cataphract-line": -280,
    "chu-ko-nu-line": -279, "leitis-line": -244,
    "fortified-wall": 155, "keep": 235, "guard-tower": 234, "monastery": 104,
    "scorpion": 279, "mangonel": 280, "capped-ram": 422, "siege-ram": 548,
    "ri-scale-mail": 74, "ri-chain-mail": 76, "ri-plate-mail": 77,
    "ri-scale-barding": 81, "ri-chain-barding": 82, "ri-plate-barding": 80,
    "ri-padded-archer-armor": 211, "ri-leather-archer-armor": 212, "ri-ring-archer-armor": 219,
    "ri-padded-armor": 211, "ri-leather-armor": 212, "ri-ring-armor": 219,
    "ri-arbalester": 237, "ri-iron-casting": 68, "ri-chemistry": 47, "ri-ballistics": 93,
    "ri-murder-holes": 322, "ri-heated-shot": 380, "ri-squires": 215, "ri-thumb-ring": 437,
    "ri-town-watch": 8, "ri-town-patrol": 280, "ri-treadmill-crane": 54,
    "ri-guard-tower": 140, "ri-gold-shaft-mining": 182, "ri-stone-shaft-mining": 279,
    "ri-two-man-saw": 221, "ri-paladin": 265, "ri-fortified-wall": 194,
    "ri-heavy-plow": 13, "ri-crop-rotation": 12, "ri-coinage": 23, "ri-husbandry": 39,
    "ri-gillnets": 65, "ri-bracer": 201, "ri-arbalest": 237, "ri-conscription": 315,
    "with-escrow": 0, "without-escrow": 1, "place-normal": 0, "place-forward": 1,
    "place-control": 2, "place-point": 3, "formation-ignore": -1, "stance-ignore": -1,
    "class-all-units": -1, "class-berry-bush": 907, "class-livestock": 958,
    "sheep": 594, "deer": 65, "wild-boar": 48, "class-boar": 910, "class-farm": 949,
    "class-prey-animal": 909, "class-ocean-fish": 905, "class-fish": 933,
    **{k: v for k, v in RESEARCH.items() if k.startswith("ri-")},
    **{v: k for k, v in LABOR.items()}, "sn-maximum-town-size": 74,
    "search-local": 1, "search-remote": 2, "focus": -206, "target": -207,
    "focus-player": -206, "target-player": -207, "arabia": 9,
    "research-disabled": -1, "research-unavailable": 0, "research-available": 1,
    "research-pending": 2, "research-complete": 3, "research-queued": 4,
    "status-ignore": -1, "status-pending": 0, "status-ready": 2, "status-resource": 3,
    "status-down": 4, "status-gather": 5, "list-active": 0, "list-inactive": 1,
    "class-archery": 900, "class-building": 903, "class-villager": 904,
    "class-infantry": 906, "class-cavalry": 912, "class-siege-weapon": 913,
    "class-scout": 947, "class-tower": 952, "class-monk": 918,
    "class-tree": 915, "class-gold-mine": 932, "class-stone-mine": 908,
    "amount-food": 0, "amount-wood": 1, "amount-stone": 2, "amount-gold": 3,
    "amount-relics": 7, "amount-total-queued-count": 80, "explored-visible": 15, "explored-dark": 128,
    "sn-target-point-adjustment": 292, "sn-placement-zone-size": 268,
    "sn-placement-fail-delta": 269, "sn-placement-to-center": 270,
    "projectile-town-center": 0, "projectile-castle": 1, "projectile-watch-tower": 2,
    "projectile-bombard-tower": 3, "projectile-ship": 4, "projectile-siege": 5,
    "projectile-fortification": 6, "projectile-any": 7,
    "position-target": 10, "position-focus": 11, "position-point": 13,
    "object-data-attack-stance": 21, "object-data-formation-id": 24, "object-data-patrolling": 25,
    "object-data-ballistics": 70, "object-data-action": 5, "object-data-order": 6, "object-data-target": 7,
    "object-data-target-id": 23, "object-data-tasks-count": 32,
    "object-data-target-time": 63, "object-data-action-time": 22, "object-data-locked": 29,
    "object-data-blast-radius": 58, "object-data-blast-level": 59,
    "object-data-attack-count": 79, "object-data-frame-delay": 78, "object-data-attack-delay": 90,
    "object-data-hero-flags": 74, "object-data-hero": 75, "object-data-auto-heal": 76,
    "object-data-no-convert": 77,
    "object-data-heresy": 64, "object-data-faith": 65, "object-data-redemption": 66,
    "object-data-atonement": 67, "object-data-theocracy": 68, "object-data-spies": 69,
    "object-data-group-flag": 73, "object-data-idling": 49,
    "actionid-hunt": 613, "actionid-gather": 609, "orderid-hunt": 713, "orderid-gather": 709,
    "object-data-dropsite": 14, "object-data-resource": 15, "object-data-carry": 16,
    "object-data-gather-type": 71, "object-data-language-id": 72,
    **MAP_TYPES, **SIZE_NAMES,
    "explored-unexplored": 0, "position-object": 12, "action-attack-move": 19,
    "action-default": 0, "action-move": 1, "action-patrol": 2, "action-stop": 5,
    "object-data-garrison-id": 30, "action-gather": 11, "action-work": 13,
    "action-ungarrison": 14,
    "action-garrison": 7, "action-train": 10, "action-research": 21, "action-none": 18,
    **{"position-"+s: i for i, s in enumerate(("center", "opposite", "corner", "enemy",
       "border", "mirror", "flank", "zero", "map-size", "self", "target-player",
       "focus-player", "curr-object", "targeting-point"))},
}


class Catalog:
    """Optional, explicit object/tech bindings for a local sim.catalog.index.v1."""

    def __deepcopy__(self, memo):
        # Only these validated lookup tables have scalar or tuple-of-int values.
        # Keep editable tables separate even on a manual Match fork.
        other = object.__new__(type(self))
        memo[id(self)] = other
        for table in (self.objects, self.techs, self.lines, self.classes, self.ids,
                      self.frame_delays, self.hero_flags, self.constants, self.base, self._class_ids):
            memo[id(table)] = table.copy()
        other.__dict__ = deepcopy(self.__dict__, memo)
        return other

    def __init__(self, rules=None, index=None, *, civilizations=None, labels=()):
        self.rules = rules or Rules.load()
        self.objects, self.techs = dict(OBJECTS), dict(TECHS)
        self.lines, self.classes = dict(LINES), dict(CLASSES)
        self.ids = dict(ID)
        self.frame_delays, self.hero_flags, self.blast = {}, {}, {}
        self.constants = dict(CONSTANTS)
        self.civilizations = dict(CIVS)
        self.unique = {"briton": {"my-unique-unit": 8, "my-elite-unique-unit": 530,
                                  "my-unique-unit-line": -276, "my-unique-unit-upgrade": 360,
                                  "my-unique-research": 461, "my-unique-research-castle": 3,
                                  "my-second-unique-research": 3}}
        self.digest = None
        self.inventory = None
        self.resources, self.research_gates = {}, {}
        if civilizations is not None or labels:
            from .host_civs import bind
            values = bind(index, civilizations, labels, CIVS)
            for label, (number, names) in values.items():
                if label in self.constants and self.constants[label] != number:
                    raise ScriptError(f"civilization name collision for {label}")
                self.civilizations[label] = self.constants[label] = number
                self.unique[label] = names
        if index is not None:
            if index.get("schema") != "sim.catalog.index.v1":
                raise ScriptError("unknown simulation catalog")
            identity = index if civilizations is None else [index, values]
            self.digest = sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
            # Install ram identities independently of input order. If the
            # profile uses "ram" for 1258, the old 35 -> "ram" would count
            # or train the same actor twice. A real 35 can still bind below.
            types = index["types"]
            if (("ram" in types and types["ram"]["id"] != 35)
                    or any(name != "ram" and row["id"] == 35 for name, row in types.items())):
                del self.objects[35], self.ids["ram"], self.classes[35], self.lines[-291]
                self.constants.pop("ram", None)
            bound_ranks = set()
            for name, data in types.items():
                code = data["id"]
                if name not in self.rules.types or type(code) is not int:
                    raise ScriptError(f"unknown catalog object {name}")
                if code in RAM_RANKS:
                    if code in bound_ranks:
                        raise ScriptError(f"duplicate catalog object id {code}")
                    bound_ranks.add(code)
                    self.classes.setdefault(code, 913)
                if "class_id" in data:
                    raw = data["class_id"]
                    if type(raw) is not int or not 0 <= raw < 70:
                        raise ScriptError(f"invalid catalog class for {name}")
                    self.classes[data["id"]] = 900+raw
                for key, target in (("frame_delay", self.frame_delays), ("hero_flags", self.hero_flags)):
                    if key in data:
                        if type(data[key]) is not int or not 0 <= data[key] < 2**31:
                            raise ScriptError(f"invalid catalog {key} for {name}")
                        target[data["id"]] = data[key]
                if "blast_radius100" in data or "blast_level" in data:
                    radius, level = data.get("blast_radius100"), data.get("blast_level")
                    if (type(radius) is not int or not 0 <= radius < 2**31
                            or type(level) is not int or not 0 <= level <= 255):
                        raise ScriptError(f"invalid catalog blast for {name}")
                    self.blast[data["id"]] = (radius, level)
                self.objects[data["id"]] = name
                self.ids[name] = data["id"]
                self.constants.setdefault(name.replace("_", "-"), data["id"])
            for name, data in index["techs"].items():
                if name not in self.rules.techs or type(data["id"]) is not int:
                    raise ScriptError(f"unknown catalog research {name}")
                self.techs[data["id"]] = name
                self.constants.setdefault("ri-"+name.replace("_", "-"), data["id"])
            ranks = tuple(i for i in RAM_RANKS if self.objects.get(i) in self.rules.types)
            if ranks:
                self.lines[-291] = ranks
            for key, raw in index["lines"].items():
                ids = tuple(x["id"] for x in raw if x.get("key") in self.rules.types
                            and self.objects.get(x["id"]) == x["key"])
                if int(key) == -291:
                    # The supplied line has priority, even if no rank is bound.
                    self.lines.pop(-291, None)
                    ids = tuple(dict.fromkeys(ids))
                if ids:
                    self.lines[int(key)] = ids
        for code, name in ((72, "palisade"), (155, "fortified_wall"), (487, "gate"), (792, "palisade_gate")):
            if name in self.rules.types and name not in self.ids and code not in self.objects:
                self.ids[name], self.objects[code] = code, name
                self.classes[code] = 939 if code in (487, 792) else 927
        if "wall" in self.rules.types and self.ids.get("wall") == 117:
            self.lines.setdefault(-399, (117, 155) if self.ids.get("fortified_wall") == 155 else (117,))
        self.base = {u: ids[0] for ids in self.lines.values() for u in ids}
        for k, name in self.objects.items():
            if name not in self.rules.types:
                continue
            if self.base.get(k) in self.classes:
                self.classes.setdefault(k, self.classes[self.base[k]])
            if self.rules.types[name].footprint:
                self.classes.setdefault(k, 903)

        by_class = {}
        for code, group in self.classes.items():
            by_class.setdefault(group, []).append(code)
        self._class_ids = {g: tuple(ids) for g, ids in by_class.items()}

        if index is not None and "inventory_classes" in index:
            from .host_inventory import QueryRoster, reference_fields
            self.resources, self.research_gates = reference_fields(index)
            live = {i for i, name in self.objects.items() if name in self.rules.types}
            for groups in (self.lines, self._class_ids):
                live.update(k for k, ids in groups.items() if live.intersection(ids))
            self.inventory = QueryRoster(index, live)

    def is_ram(self, code):
        """Rank identity for combat/reporting, independent of the current upgrade."""
        return code in RAM_RANKS or code in self.lines.get(-291, ())

    def object_ids(self, token):
        if token in SETS:
            return tuple(k for k in SETS[token] if k in self.objects and self.objects[k] in self.rules.types)
        if token in self.objects:
            return (token,)
        return self.lines.get(token, self._class_ids.get(token, ()))

    @classmethod
    def load(cls, rules_path, index_path):
        raw = Path(rules_path).read_bytes()
        index = json.loads(Path(index_path).read_bytes())
        if sha256(raw).hexdigest() != index.get("rules_sha256"):
            raise ScriptError("rules and catalog digest mismatch")
        return cls(Rules.from_dict(json.loads(raw)), index)
