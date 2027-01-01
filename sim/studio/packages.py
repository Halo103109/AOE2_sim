"""Trusted local package registry. HTTP clients can only select registered keys."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from ..match import openings
from ..per.host_catalog import Catalog
from ..per.host_controller import SHARES, for_match
from ..per.host_map import SIZES, TYPE_TAGS
from ..per.host_scenario import civ_name, load_for_match
from ..per.sources import Archive, Directory
from ..per.worker_options import WORKER_FLAGS, validate_worker_controller, validate_worker_options
from .scenes import fields

# Load-time symbols of the six lobby levels. The game's Standard level is named EASY in
# scripts, at load time and in (difficulty == easy). See the table in docs/studio.md.
DIFFICULTY_SYMBOLS = {
    "easiest": "difficulty-easiest", "standard": "difficulty-easy", "moderate": "difficulty-moderate",
    "hard": "difficulty-hard", "hardest": "difficulty-hardest", "extreme": "difficulty-extreme",
}


@dataclass(frozen=True)
class LocalAI:
    label: str
    source: object
    entry: str
    per_root: str = ""
    xs_root: str = ""
    defines: tuple = ("de-available", "random-map", "conquest")
    approximate: bool = False
    gather: bool = False
    catalog: object = None
    civ: str = ""
    playable: tuple = ()
    script_building_repair: bool = False
    script_local_deposit: bool = False

    def __post_init__(self):
        validate_worker_options(vars(self), allow_approximate=self.approximate, auto_gather=self.gather)

    @property
    def required(self):
        """Civilization fixed by the manifest, as a script name. Empty when the seat decides."""
        names = {civ_name(self.civ)} if self.civ else set()
        names.update(d.lower()[:-4] for d in self.defines if d.lower().endswith("-civ"))
        if len(names) > 1:
            raise ValueError(f"{self.label} 的清单指定了互相矛盾的文明：{'、'.join(sorted(names))}")
        return next(iter(names), "")

    def choices(self, rules):
        """Civilizations a seat may use with this package. Empty means no restriction."""
        need = self.required
        if not need:
            return tuple(self.playable)
        return tuple(c for c in self.playable or sorted(rules.civilizations)
                     if c in rules.civilizations and civ_name(c) == need)

    @property
    def labor(self):
        """Who sends idle workers to gather, as HostController's auto_gather.

        Gatherer percentages are orders of the script. Without the helper they are still
        carried out, by an approximate choice of worker and site. A strict package takes no
        approximation, so there they have no effect. sim.studio.diagnose reports that case.
        """
        return True if self.gather else SHARES if self.approximate else False

    def check_civ(self, civ):
        """The seat is the only source of the actual civilization. Never fill it in here."""
        need = self.required
        if need and (not civ or civ_name(civ) != need):
            raise ValueError(f"脚本「{self.label}」指定文明 {need}，当前席位为{civ or '通用'}。"
                             "请在席位中明确选择该文明，不会自动代选")
        if self.playable and civ not in self.playable:
            raise ValueError(f"脚本「{self.label}」需要明确文明，请选择已核验特色单位和科技编号的文明")

    def load(self, cfg, owner, difficulty):
        """Expand for one seat. No world and no controller."""
        civ = cfg.civs[owner-1] if cfg.civs else ""
        self.check_civ(civ)
        defines = [*self.defines, DIFFICULTY_SYMBOLS[difficulty]]
        # These are declared compatibility presets. The actual map is always sim.match's.
        if not TYPE_TAGS.keys() & set(defines):
            defines.append({"open": "arabia-map", "coast": "coastal-map", "islands": "islands-map"}[cfg.terrain])
        if not SIZES.keys() & set(defines):
            n = len(cfg.teams)
            defines.append("tiny-map" if n <= 2 else "small-map" if n <= 4 else
                           "medium-map" if n <= 6 else "normal-map" if n <= 8 else "large-map")
        if not any(d.endswith("-resources-start") for d in defines):
            defines.append("low-resources-start")
        return load_for_match(self.source, self.entry, cfg, owner, defines=defines,
                              per_root=self.per_root, xs_root=self.xs_root, civ=civ)

    def bind(self, cfg, owner, difficulty, rules, **settings):
        # Resolve a path once. Explicit values in the seat book (including
        # False for a legacy replay) take precedence over package defaults.
        source = settings.get("book")
        defaults = {}
        if self.approximate and self.gather and isinstance(source, dict):
            defaults["script_board_after_arrival"] = True
        defaults.update({flag: True for flag in WORKER_FLAGS if getattr(self, flag)})
        seat_book = {**defaults, **openings(source)}
        validate_worker_options(seat_book, allow_approximate=self.approximate, auto_gather=self.gather)
        settings["book"] = seat_book
        script = self.load(cfg, owner, difficulty)
        civ = cfg.civs[owner-1] if cfg.civs else ""
        ai = for_match(script, cfg, owner, catalog=self.catalog or Catalog(rules=rules),
                       allow_approximate=self.approximate, auto_gather=self.labor,
                       civ=civ, **settings)
        validate_worker_controller(ai)
        identity = dict(label=self.label, civ=civ, digest=script.digest, defines=sorted(script.defines),
                        rules=len(script.rules), approximate=self.approximate, gather=self.gather,
                        labor=self.labor)
        for flag in (*WORKER_FLAGS, "script_explored_counts", "script_focus_zero_status",
                     "script_enemy_population", "script_seen_unit_count"):
            if ai.support.book.get(flag, False):
                identity[flag] = True
        return ai, cfg.hz, identity


def package(data, folder, catalog, labels=(), *, source=None):
    """One manifest entry, with its root relative to folder. A given source replaces the root."""
    fields(data, "label root entry per_root xs_root defines approximate gather sha256 civ require_civ "
                 "script_building_repair script_local_deposit")
    if not all(isinstance(data.get(k), str) and data[k] for k in ("root", "label", "entry")):
        raise ValueError("a package requires root, label and entry")
    if any(type(data.get(k, False)) is not bool for k in ("approximate", "gather", "require_civ")):
        raise ValueError("invalid script options")
    if not all(isinstance(data.get(k, ""), str) for k in ("xs_root", "per_root", "civ")):
        raise ValueError("invalid local script root or civilization")
    spec = data.copy()
    if spec.pop("require_civ", False):
        if not labels:
            raise ValueError("该脚本需转换档的 civilizations.json，请补齐与当前转换档匹配的文明编号")
        spec["playable"] = tuple(labels)
    base = folder / spec.pop("root")
    sha = spec.pop("sha256", None)
    if source is not None:
        pass
    elif base.is_dir():
        if sha is not None:
            raise ValueError("only archives can be pinned by sha256")
        source = Directory(base)
    else:
        source = Archive(base, sha256=sha)
    if "defines" in spec:
        defs = spec["defines"]
        if (not isinstance(defs, list) or any(not isinstance(d, str) or
                d.lower().startswith("difficulty-") for d in defs)):
            raise ValueError("select difficulty in the lobby")
        spec["defines"] = tuple(defs)
    script = LocalAI(source=source, catalog=catalog, **spec)
    if script.required and not script.choices(catalog.rules):
        raise ValueError(f"脚本「{script.label}」指定的文明 {script.required} 不在当前转换档的可用文明内")
    return script


def registry(path, catalog=None, labels=()):
    if not path:
        return {}
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(doc, dict):
        raise ValueError("expected an object of local PER packages")
    if doc and not catalog:
        raise ValueError("本机脚本需要联合转换档的对象索引")
    scripts = {}
    for key, data in doc.items():
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", key) or key == "builtin":
            raise ValueError("invalid package key")
        scripts[key] = package(data, path.parent, catalog, labels)
    return scripts
