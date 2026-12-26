"""Trusted local package registry. HTTP clients can only select registered keys."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from ..per.host_catalog import Catalog
from ..per.host_controller import HostController, SHARES, for_match
from ..per.host_map import SIZES, TYPE_TAGS
from ..per.host_scenario import civ_name, load_for_match
from ..per.sources import Archive, Directory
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

    def load(self, cfg, owner, difficulty, *, map_tags=None, resource_tag=None):
        """Expand for one seat. No world and no controller."""
        civ = cfg.civs[owner-1] if cfg.civs else ""
        self.check_civ(civ)
        defines = [*self.defines, DIFFICULTY_SYMBOLS[difficulty]]
        if map_tags is not None:
            # Check fixed manifest constraints before expanding a program.
            for table, tag in zip((TYPE_TAGS, SIZES), map_tags):
                for name in set(d.lower() for d in defines) & table.keys():
                    if table[name] != table.get(tag):
                        raise ValueError(f"脚本预设 {name} 与导入地图不符")
                if tag:
                    defines.append(tag)
        elif not TYPE_TAGS.keys() & set(defines):
            defines.append({"open": "arabia-map", "coast": "coastal-map", "islands": "islands-map"}[cfg.terrain])
        if map_tags is None and not SIZES.keys() & set(defines):
            n = len(cfg.teams)
            defines.append("tiny-map" if n <= 2 else "small-map" if n <= 4 else
                           "medium-map" if n <= 6 else "normal-map" if n <= 8 else "large-map")
        resources = [d.lower() for d in defines if d.lower().endswith("-resources-start")]
        if resource_tag and any(d != resource_tag for d in resources):
            raise ValueError(f"脚本预设资源等级与导入地图 {resource_tag} 不符")
        if not resources:
            defines.append(resource_tag or "low-resources-start")
        return load_for_match(self.source, self.entry, cfg, owner, defines=defines,
                              per_root=self.per_root, xs_root=self.xs_root, civ=civ)

    def bind(self, cfg, owner, difficulty, rules, *, public=None, map_tags=None, resource_tag=None, **settings):
        script = self.load(cfg, owner, difficulty, map_tags=map_tags, resource_tag=resource_tag)
        civ = cfg.civs[owner-1] if cfg.civs else ""
        options = dict(catalog=self.catalog or Catalog(rules=rules),
                       allow_approximate=self.approximate, auto_gather=self.labor)
        if public is None:
            ai = for_match(script, cfg, owner, civ=civ, **settings, **options)
        else:
            if public.owner != owner or public.civ != civ:
                raise ValueError("脚本与固定地图席位不一致")
            ai = HostController(script, public, rules=rules, book=settings["book"],
                                seed=settings["seed"], **options)
            # Seat and its helper share only this controller's explored grid.
            ai.support.grid = public.grid
        identity = dict(label=self.label, civ=civ, digest=script.digest, defines=sorted(script.defines),
                        rules=len(script.rules), approximate=self.approximate, gather=self.gather,
                        labor=self.labor)
        return ai, cfg.hz, identity


def package(data, folder, catalog, labels=(), *, source=None):
    """One manifest entry, with its root relative to folder. A given source replaces the root."""
    fields(data, "label root entry per_root xs_root defines approximate gather sha256 civ require_civ")
    if not all(isinstance(data.get(k), str) and data[k] for k in ("root", "label", "entry")):
        raise ValueError("a package requires root, label and entry")
    if any(type(data.get(k, False)) is not bool for k in ("approximate", "gather", "require_civ")):
        raise ValueError("invalid script options")
    if not all(isinstance(data.get(k, ""), str) for k in ("xs_root", "per_root", "civ")):
        raise ValueError("invalid local script root or civilization")
    spec = data.copy()
    if spec.pop("require_civ", False):
        if not labels:
            raise ValueError("该脚本需转换档的 civilizations.json，请补齐文明编号或使用 --builtin-only")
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
