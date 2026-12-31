"""Import external PER+XS packages that the user picked in the local Studio page.

The browser sends file contents with relative names, never a path on this machine,
so the originals cannot be modified. Only script text is kept, in one ZIP named by
its digest that is never extracted. Loading, limits and dependency scoping are those
of a handwritten registry (packages.package). Nothing here imports the web server.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from secrets import token_hex
from threading import Lock, RLock
from time import monotonic, sleep
from uuid import uuid4
from zipfile import BadZipFile, ZIP_STORED, ZipFile, ZipInfo
import zlib

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

from .. import converted
from ..per.host import inspect
from ..per.host_loader import MAX_INPUT, _relative
from ..per.host_services import Services
from ..per.language import ScriptError
from ..per.sources import LIMIT, Archive, MappingSource, _check
from .battle import Battle
from .packages import package
from .scenes import DIFFICULTIES, build, fields

SCHEMA = "sim.studio.ai.v1"
FOLDER = "studio-ai"
ENTRIES = (".per", ".per2")
SCRIPTS = (*ENTRIES, ".xs")
MARKER = ".ai"  # The game lists NAME.ai and loads NAME.per beside it.
MAX_UPLOAD = 64 * 1024**2
MAX_HEAD = 1024**2
MAX_FILES = 2048
MAX_PACKAGES = 32
MAX_ROWS = 60
WAIT = 5  # Seconds to wait for another Studio that is writing.
LOCK_AT = 2**30  # Windows locks a byte range. Far behind the note kept in the lock file.
KEY = re.compile(r"pkg-[0-9a-f]{10}")
SHA = re.compile(r"[0-9a-f]{64}")
SCRATCH = re.compile(r"\.[0-9a-f]{32}\.tmp")
BUILTIN = "内置 AI"
_VERSION = re.compile(r"(?<![0-9A-Za-z])[vV]?(\d+(?:\.\d+)+[a-z]?)(?![0-9A-Za-z])")
# Comments and unrelated strings come first, so a reference inside them is skipped.
# Like the loader, a form may span lines and hold comments. Possessive, so never quadratic.
_GAP = r"(?:\s|;[^\r\n]*+)*+"
_REFERENCE = re.compile(rf';[^\r\n]*|\({_GAP}(load|include){_GAP}("[^"\r\n]*")|"[^"\r\n]*"', re.I)


class Conflict(ValueError):
    """The displayed name is taken. Only an imported package can be replaced."""

    def __init__(self, label, key=None):
        super().__init__(f"已有同名控制器「{label}」，请改名" + ("或明确选择替换" if key else ""))
        self.label, self.key = label, key


# ---- Intake: bytes to script texts ----

def _wanted(name):
    parts = name.split("/")
    return (name.lower().endswith((*SCRIPTS, MARKER)) and parts[0] != "__MACOSX"
            and not parts[-1].startswith("._"))


def _budget(count, size):
    if count > MAX_FILES:
        raise ValueError(f"脚本文件超过 {MAX_FILES} 个，请只选择 AI 所在的文件夹")
    if size > MAX_INPUT:
        raise ValueError(f"脚本内容超过 {MAX_INPUT // 1024**2} MB")


def _unzip(payload):
    try:
        names = [k for k in Archive.of(payload).keys.values() if _wanted(k)]
        files = {}
        with ZipFile(BytesIO(payload)) as archive:
            # Declared sizes first, then the real ones: a header may understate them.
            _budget(len(names), sum(archive.getinfo(k).file_size for k in names))
            left = MAX_INPUT
            for name in names:
                with archive.open(name) as stream:
                    data = stream.read(min(LIMIT, left) + 1)
                if len(data) > LIMIT:
                    raise ValueError(f"单个脚本超过 {LIMIT // 1024**2} MB：{name}")
                left -= len(data)
                if left < 0:
                    _budget(0, MAX_INPUT + 1)
                files[name] = data
        return files
    except ScriptError as exc:
        raise ValueError(f"压缩包含不安全、重名、加密或超限的条目，已拒绝（{exc}）") from exc
    except (BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, OSError) as exc:
        raise ValueError(f"压缩包损坏或使用了不支持的格式（{exc}）") from exc


def _pack(files):
    """One canonical archive, so equal scripts always have an equal digest."""
    stream = BytesIO()
    with ZipFile(stream, "w", ZIP_STORED) as archive:
        for name in sorted(files):
            info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system, info.external_attr = 3, 0o100644 << 16
            archive.writestr(info, files[name])
    return stream.getvalue()


@dataclass
class Stage:
    """One selection held in memory until it is registered, replaced or cancelled."""
    source: str
    kind: str
    files: dict
    markers: frozenset
    ignored: int
    origin: str | None
    payload: bytes
    token: str = field(default_factory=lambda: token_hex(8))
    report: dict | None = None
    spec: dict | None = None

    @property
    def digest(self):
        return sha256(self.payload).hexdigest()


def intake(body):
    """Decode a JSON line followed by the concatenated file contents."""
    end = body.find(b"\n", 0, MAX_HEAD)
    if end < 0:
        raise ValueError("导入请求格式错误")
    try:
        head = json.loads(body[:end])
    except (ValueError, RecursionError):
        raise ValueError("导入请求格式错误") from None
    fields(head, "kind name files ignored")
    kind, name, rows, ignored = (head.get(k) for k in ("kind", "name", "files", "ignored"))
    if (kind not in ("folder", "zip", "file") or not isinstance(name, str) or not 0 < len(name) <= 255
            or not isinstance(rows, list) or type(ignored) is not int or ignored < 0
            or any(not isinstance(r, list) or len(r) != 2 or not isinstance(r[0], str)
                   or type(r[1]) is not int or r[1] < 0 for r in rows)
            or sum(r[1] for r in rows) != len(body) - end - 1):
        raise ValueError("导入请求格式错误")
    if not rows or kind != "folder" and len(rows) != 1:
        raise ValueError("请选择一个包含 PER 脚本的文件夹、ZIP 或入口文件")
    origin, at, chosen = None, end + 1, []
    if kind != "zip":
        _budget(len(rows), len(body) - end - 1)
    for path, size in rows:
        chosen.append((path, bytes(body[at:at + size])))
        at += size
    if kind == "zip":
        origin = sha256(chosen[0][1]).hexdigest()
        total = _unzip(chosen[0][1])
    else:
        # A folder arrives as FOLDER/relative/name. Keys are relative to the folder.
        try:
            for path, _ in chosen:
                MappingSource({path: b""})  # Names are checked exactly as received.
            tops = {p.split("/", 1)[0] for p, _ in chosen}
            if kind == "folder" and len(tops) == 1 and all("/" in p for p, _ in chosen):
                chosen = [(p.split("/", 1)[1], data) for p, data in chosen]
            total = {}
            for path, data in chosen:
                if path in total:
                    raise ScriptError(f"duplicate package key {path!r}")
                total[path] = data
            MappingSource(total)
        except ScriptError as exc:
            raise ValueError(f"所选文件含不安全或重名的路径，已拒绝（{exc}）") from exc
        ignored += len(total)
        total = {k: v for k, v in total.items() if _wanted(k)}
        ignored -= len(total)
        large = next((k for k, v in total.items() if len(v) > LIMIT), None)
        if large:
            raise ValueError(f"单个脚本超过 {LIMIT // 1024**2} MB：{large}")
    files = {k: v for k, v in total.items() if k.lower().endswith(SCRIPTS)}
    if not any(k.lower().endswith(ENTRIES) for k in files):
        raise ValueError("没有找到 PER 脚本，请选择 AI 所在的文件夹、ZIP 或入口 .per 文件")
    markers = frozenset(k[:-len(MARKER)].casefold() for k in total if k.lower().endswith(MARKER))
    return Stage(Path(name.replace("\\", "/")).name or name, kind, files, markers, ignored, origin,
                 _pack(files))


# ---- Discovery: suggestions only, the loader decides ----

def references(text):
    """Every load and include, whatever its #load-if branch: (is_xs, key or None if unsafe)."""
    found = []
    for match in _REFERENCE.finditer(text):
        if match[1]:
            xs = match[1].lower() == "include"
            try:
                found.append((xs, _relative(match[2], ".xs" if xs else ".per", "")))
            except ScriptError:
                found.append((xs, None))
    return found


def _join(root, key):
    return f"{root}/{key}" if root else key


def _folders(path):
    """Folders above a key, nearest first, ending with the package root."""
    parts = path.split("/")[:-1]
    return ["/".join(parts[:n]) for n in range(len(parts), -1, -1)]


class Discovery:
    def __init__(self, files, markers=frozenset()):
        self.names = {k.casefold(): k for k in files}
        self.refs = {k: references(v.decode("utf-8", "replace")) for k, v in files.items()
                     if k.lower().endswith(ENTRIES)}
        loaded, detached = set(), {}
        for path, refs in self.refs.items():
            direct = {key.casefold() if key else None for xs, key in refs if not xs}
            local = False
            for key in direct - {None}:
                for folder in _folders(path):
                    target = self.names.get(_join(folder, key).casefold())
                    if target:
                        local = True
                        if target != path:
                            loaded.add(target)
                            break
            if direct and None not in direct and not local:
                detached[path] = direct

        # Some .per2 entries live outside their entire load tree. Offer only
        # package prefixes that cover every direct load as written. Never mix
        # prefixes, shadow a local resolution, or pick between competing trees.
        self.siblings = {}
        if detached:
            prefixes = self.fits(set().union(*detached.values()))
            for path, direct in detached.items():
                choices = [root for root, keys in prefixes.items() if direct <= keys]
                if choices:
                    self.siblings[path] = sorted(choices)
                if len(choices) == 1 and not self.walk(path, choices[0])[0]:
                    loaded.update(self.names[_join(choices[0], key).casefold()] for key in direct)
        marked = [k for k in self.refs if k.rsplit(".", 1)[0].casefold() in markers]
        likely = marked or [k for k in self.refs if k not in loaded]
        self.likely = sorted(likely)
        self.others = sorted(self.refs.keys() - set(likely))
        # One real possibility may be preselected. Anything else is the user's choice.
        self.entry = likely[0] if len(likely) == 1 else None

    def walk(self, entry, root):
        pending, seen, missing, includes = [entry], set(), {}, {}
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            for xs, key in self.refs.get(path, ()):
                if xs and key:
                    includes.setdefault(key.casefold(), key)
                    continue
                target = key and self.names.get(_join(root, key).casefold())
                if target:
                    pending.append(target)
                else:
                    missing[key or "不安全的依赖路径"] = path
        return missing, includes

    def per_roots(self, entry):
        return _folders(entry) + self.siblings.get(entry, [])

    def roots(self, entry, per_root=None):
        """Lookup roots for one entry, best guess first. The loader decides which one works.

        Only the loader knows the active branch, so every XS root that fits any include can
        be chosen. xs_root is the one to preselect, or None when the files point to several.
        """
        choices = self.per_roots(entry)
        walks = {root: self.walk(entry, root) for root in choices}
        if per_root is None:
            per_root = min(_folders(entry), key=lambda r: len(walks[r][0]))
            extra = self.siblings.get(entry, ())
            if len(extra) == 1 and not walks[extra[0]][0]:
                per_root = extra[0]
        missing, includes = walks[per_root]
        fits = self.fits({key for _, found in walks.values() for key in found})
        hits = {root: keys & includes.keys() for root, keys in fits.items()}
        beside = _join(per_root.rpartition("/")[0], "xs").casefold()
        options = sorted(hits, key=lambda r: (-len(hits[r]), r.casefold() != beside, r))
        best = [r for r in options if len(hits[r]) == len(hits[options[0]])]
        if not options:
            root = ""
        elif len(options) == 1 or best[0].casefold() == beside or (
                len(best) == 1 and hits[best[0]] == set().union(*hits.values())):
            root = best[0]
        else:
            root = None
        absent = {key for folded, key in includes.items() if folded not in hits.get(root, ())}
        return dict(per_root=per_root, per_roots=choices, xs_root=root, xs_roots=options,
                    missing=sorted([*missing, *(absent if root is not None else ())])[:MAX_ROWS])

    def fits(self, includes):
        """Match full relative load or include paths against files in the selected package."""
        if not includes:
            return {}
        roots = {}
        for name in sorted(self.names.values()):
            parts = name.split("/")
            for n in range(len(parts)):
                key = "/".join(parts[n:]).casefold()
                if key in includes:
                    root = "/".join(parts[:n])
                    roots.setdefault(root.casefold(), (root, set()))[1].add(key)
        return dict(roots.values())


def guess(source):
    """A name and version to edit, from a file name such as "Immortal v0.10f.zip"."""
    stem = re.sub(r"\.(zip|per2?)$", "", source, flags=re.I)
    found = _VERSION.search(stem)
    if found:
        stem = stem[:found.start()] + stem[found.end():]
    return " ".join(re.sub(r"[_\s]+", " ", stem).strip(" -_()[]").split())[:32], found[1] if found else ""


# ---- Preflight ----

def preflight(ai, profile, optional=()):
    """Load at every difficulty and run each opening scan. This is no proof of game parity.

    blocked: cannot be registered. limited: known gaps that the user must accept.
    """
    civ = ai.civ or (("britons" if "britons" in ai.playable else ai.playable[0]) if ai.playable else "")

    def form(level=None):
        seat = dict(ai="p", difficulty=level) if level else {}
        return dict(mode="match", limit_s=60, seats=[dict(seat, civ=civ), {}])

    config = build(form(), profile).configuration
    levels, gaps, seen, approximations = [], {}, set(), {}
    for level, (name, _) in DIFFICULTIES.items():
        row = dict(kind=level, label=name, status="ok", rules=0, message="")
        levels.append(row)
        try:
            script = ai.load(config, 1, level)
            row["rules"] = len(script.rules)
            same = (tuple(script.rules), tuple(sorted(script.symbols.items())), tuple(script.files.items()))
            if same not in seen:
                seen.add(same)
                for gap in inspect(script, service=Services)["gaps"]:
                    gaps.setdefault((gap["side"], gap["operation"], gap["reason"]), gap)
            battle = Battle(build(form(level), profile, scripts={"p": ai}))
            battle.advance(1)
            if battle.error:
                raise ValueError(battle.error)
            for reason, count in battle.s.controllers[1].approximation_counts.items():
                approximations[reason] = max(count, approximations.get(reason, 0))
        except (ValueError, ArithmeticError, RecursionError, OSError) as exc:
            text = str(exc)[:400] or type(exc).__name__
            row.update(status="empty" if "no active PER rules" in text else "error", message=text)
    broken = any(r["status"] == "error" for r in levels) or not any(r["status"] == "ok" for r in levels)
    partial = gaps or optional or any(r["status"] == "empty" for r in levels)
    rows = sorted(gaps.values(), key=lambda g: (-g["count"], g["operation"]))
    return dict(status="blocked" if broken else "limited" if partial else "ok", levels=levels, civ=civ,
                gaps=[{k: g[k] for k in ("operation", "reason", "count", "source")} for g in rows[:MAX_ROWS]],
                gap_count=len(rows), missing=list(optional), approximations=sorted(approximations)[:MAX_ROWS],
                rules=profile.rules.label, provenance=converted.TITLES[profile.rules.fingerprint])


# ---- Storage ----

def _flock(fd):
    """Try once. Either system drops the lock with the handle, so a crash cannot leave it held."""
    if fcntl:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    else:
        os.lseek(fd, LOCK_AT, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def _unlock(fd):
    if fcntl:
        fcntl.flock(fd, fcntl.LOCK_UN)
    else:
        os.lseek(fd, LOCK_AT, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@contextmanager
def _locked(path):
    """Exclude every other process and thread. The file itself stays: removing it would split the lock."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o666)
    try:
        _check(path)
        end = monotonic() + WAIT
        while True:
            try:
                _flock(fd)
                break
            except (BlockingIOError, PermissionError):  # Held elsewhere: Linux, Windows.
                if monotonic() >= end:
                    raise ValueError("另一个 Studio 正在修改导入清单，请稍后再试") from None
                sleep(0.05)
        try:
            yield fd
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def _replace(source, target):
    """Windows refuses while another program briefly has the target open, so try again."""
    for wait in (0.05, 0.1, 0.2, 0.4):
        try:
            return os.replace(source, target)
        except PermissionError:
            sleep(wait)
    os.replace(source, target)


def _sync(folder):
    """Make a rename durable before the next step relies on it. Windows has no such call."""
    if fcntl:
        try:
            fd = os.open(folder, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass  # Some filesystems refuse this. The file is complete either way.


def _publish(path, data):
    """Write beside the target, then swap. A failure leaves the previous file intact."""
    scratch = path.with_name(f".{uuid4().hex}.tmp")
    try:
        with scratch.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        _replace(scratch, path)
    except BaseException:
        scratch.unlink(missing_ok=True)
        raise
    _sync(path.parent)


def _text(value, limit, label, *, empty=False):
    if (not isinstance(value, str) or len(value.strip()) > limit or not empty and not value.strip()
            or any(ord(c) < 32 or ord(c) == 127 for c in value)):
        raise ValueError(f"{label}应为{'至多' if empty else ' 1 至'} {limit} 个字符")
    return " ".join(value.split())


def titled(label, version):
    return f"{label} {version}".strip()


@dataclass(frozen=True)
class Entry:
    data: dict
    ai: object = None
    error: str = ""

    @property
    def title(self):
        return titled(self.data["label"], self.data["version"])


class Library:
    """Imported packages plus the read-only handwritten ones. Handwritten keys and names win."""

    def __init__(self, base, pair, manual=None):
        self.root = Path(base) / FOLDER
        self.file = self.root / "registry.json"
        self.pair = pair
        self.manual = dict(manual or {})
        self.lock, self.checking = RLock(), Lock()
        self.stage = self._bridge = self._raw = None
        self.entries, self.error = {}, ""
        try:
            for _ in range(5):
                self._raw = self._bytes()
                self.entries = {k: self._entry(k, d) for k, d in self._parse(self._raw).items()}
                if self._bytes() == self._raw:
                    break  # Otherwise another Studio replaced a package while it was being read.
        except (OSError, ValueError, RecursionError) as exc:
            # Keep a damaged registry for the user. It is never overwritten from here.
            self.error = f"导入清单无法读取，原文件未改动：{self.file}（{exc}）"

    def _bytes(self):
        if not os.path.lexists(self.root):
            return None
        _check(self.root, True)
        if not os.path.lexists(self.file):
            return None
        if _check(self.file) > MAX_HEAD:
            raise ValueError("清单过大")
        return self.file.read_bytes()

    @staticmethod
    def _parse(raw):
        if raw is None:
            return {}
        doc = json.loads(raw)
        if (not isinstance(doc, dict) or doc.get("schema") != SCHEMA or set(doc) != {"schema", "packages"}
                or not isinstance(doc["packages"], dict) or len(doc["packages"]) > MAX_PACKAGES):
            raise ValueError("清单格式错误")
        for key, data in doc["packages"].items():
            texts = "label version source entry per_root xs_root civ sha256 imported status"
            if (not KEY.fullmatch(key) or not isinstance(data, dict)
                    or set(data) != {*texts.split(), "origin", "approximate", "gather", "require_civ"}
                    or not all(isinstance(data[k], str) for k in texts.split())
                    or not isinstance(data["origin"], (str, type(None))) or not SHA.fullmatch(data["sha256"])
                    or any(type(data[k]) is not bool for k in ("approximate", "gather", "require_civ"))):
                raise ValueError(f"清单条目 {key} 格式错误")
        return doc["packages"]

    def bridge(self):
        """Object and civilization numbers from the verified conversion. Never a substitute."""
        if self._bridge is None:
            self._bridge = converted.script_catalog(self.pair)
        return self._bridge

    def _path(self, digest):
        # Built from a checked digest only. No path in the registry is ever followed.
        return self.root / "packages" / f"{digest}.zip"

    def _load(self, data):
        spec = {k: data[k] for k in ("entry", "per_root", "xs_root", "civ", "approximate", "gather",
                                     "require_civ", "sha256")}
        _check(self.root / "packages", True)
        return package(dict(spec, label=titled(data["label"], data["version"]),
                            root=f"packages/{data['sha256']}.zip"), self.root, *self.bridge())

    def _entry(self, key, data):
        if key in self.manual:
            return Entry(data, error="代号与手写清单重复，已停用")
        try:
            return Entry(data, self._load(data))
        except FileNotFoundError:
            return Entry(data, error="脚本包文件缺失，请重新导入")
        except (OSError, ValueError, BadZipFile, NotImplementedError) as exc:
            return Entry(data, error=str(exc)[:300])

    def scripts(self):
        return {**self.manual, **{k: e.ai for k, e in self.entries.items() if e.ai}}

    def listing(self):
        with self.lock:
            rows = []
            for key, ai in self.manual.items():
                payload = getattr(ai.source, "payload", None)
                rows.append(dict(key=key, label=ai.label, version="", managed=False, source="手写清单",
                                 entry=ai.entry, digest=sha256(payload).hexdigest() if payload else None,
                                 origin=None, civ=ai.civ, require_civ=bool(ai.playable), status="",
                                 approximate=ai.approximate, gather=ai.gather, error=""))
            for key, item in self.entries.items():
                row = {k: v for k, v in item.data.items() if k not in ("sha256", "per_root", "xs_root")}
                rows.append(dict(row, key=key, managed=True, digest=item.data["sha256"], error=item.error))
            reason, labels = self.error, ()
            if not reason:
                try:
                    labels = self.bridge()[1]
                except (OSError, ValueError) as exc:
                    reason = f"正式数据缺失或不匹配，不能导入：{exc}"
            return dict(enabled=not reason, reason=reason, packages=rows, civ_numbers=bool(labels),
                        provenance=converted.TITLES[self.pair.rules.fingerprint])

    # Steps of one import

    def select(self, body):
        self._ready()
        stage = intake(body)
        found = Discovery(stage.files, stage.markers)
        label, version = guess(stage.source)
        with self.lock:
            self.stage = stage
        return dict(token=stage.token, kind=stage.kind, source=stage.source, digest=stage.digest,
                    origin=stage.origin, files=len(stage.files), size=sum(map(len, stage.files.values())),
                    ignored=stage.ignored, label=label, version=version, entry=found.entry,
                    likely=found.likely, others=found.others,
                    roots={k: found.roots(k) for k in (found.likely if len(found.likely) <= 64 else [])})

    def roots(self, token, entry):
        stage = self._staged(token)
        found = Discovery(stage.files, stage.markers)
        if entry not in found.refs:
            raise ValueError("请选择入口脚本")
        return found.roots(entry)

    def check(self, options):
        fields(options, "token entry per_root xs_root civ require_civ approximate gather")
        stage = self._staged(options.get("token"))
        found = Discovery(stage.files, stage.markers)
        entry, per_root, xs_root = (options.get(k) for k in ("entry", "per_root", "xs_root"))
        if not isinstance(entry, str) or entry not in found.refs:
            raise ValueError("请选择入口脚本")
        if per_root not in found.per_roots(entry):
            raise ValueError("请选择入口所在目录、其上级或包内匹配全部直接依赖的 PER 根目录")
        for name, label in (("approximate", "是否允许近似"), ("gather", "是否启用辅助派工"),
                            ("require_civ", "适用文明")):
            if type(options.get(name)) is not bool:
                raise ValueError(f"请明确选择{label}")
        if xs_root not in (found.roots(entry, per_root)["xs_roots"] or [""]):
            raise ValueError("请选择 XS 根目录")
        civ = options.get("civ")
        if not isinstance(civ, str) or civ and (options["require_civ"] or civ not in self.pair.rules.civilizations):
            raise ValueError("请明确选择适用文明")
        spec = dict(entry=entry, per_root=per_root, xs_root=xs_root, civ=civ, sha256=stage.digest,
                    **{k: options[k] for k in ("require_civ", "approximate", "gather")})
        if not self.checking.acquire(blocking=False):
            raise ValueError("正在检查另一项选择，请稍候")
        try:
            with self.lock:
                stage.report = stage.spec = None
            catalog, labels = self.bridge()
            source = Archive.of(stage.payload)
            ai = package(dict({k: v for k, v in spec.items() if k != "sha256"}, label="待导入脚本", root="."),
                         self.pair.rules_path.parent, catalog, labels, source=source)
            # Unresolved names in any branch. An active one already fails in the loader.
            absent, includes = found.walk(entry, per_root)
            absent = sorted([*absent, *(k for k in includes.values()
                                        if _join(xs_root, k).casefold() not in found.names)])[:MAX_ROWS]
            report = dict(preflight(ai, self.pair, absent), id=token_hex(8))
            with self.lock:
                if self.stage is not stage:
                    raise ValueError("本次导入已取消")
                stage.report, stage.spec = report, spec
            return report
        finally:
            self.checking.release()

    def commit(self, request):
        """Register exactly what was checked. Either everything is saved or nothing changes."""
        fields(request, "token check label version replace accept")
        with self.lock:
            stage = self._staged(request.get("token"))
            if not stage.report or request.get("check") != stage.report["id"]:
                raise ValueError("请先完成兼容性检查")
            if stage.report["status"] == "blocked":
                raise ValueError("兼容性检查未通过，不能登记")
            if stage.report["status"] == "limited" and request.get("accept") is not True:
                raise ValueError("请确认已了解检查中列出的缺口")
            label = _text(request.get("label"), 32, "名称")
            version = _text(request.get("version"), 16, "版本", empty=True)
            replace = request.get("replace")
            if replace is not None and (not isinstance(replace, str) or replace not in self.entries):
                raise ValueError("要替换的导入脚本不存在")
            title = titled(label, version)
            taken = [(BUILTIN, None), *((ai.label, None) for ai in self.manual.values()),
                     *((e.title, k) for k, e in self.entries.items() if k != replace)]
            for other, key in taken:
                if other.casefold() == title.casefold():
                    raise Conflict(other, key)
            if replace is None and len(self.entries) >= MAX_PACKAGES:
                raise ValueError(f"最多导入 {MAX_PACKAGES} 个脚本包，请先删除不用的")
            key = replace or "pkg-" + token_hex(5)
            data = dict(stage.spec, label=label, version=version, source=stage.source[:255],
                        origin=stage.origin, status=stage.report["status"],
                        imported=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            old = [self.entries[key].data["sha256"]] if replace else []
            with self._writing(stage.digest, *old):
                self._store(stage)
                # Read back the saved file through the path used after a restart.
                fresh = {**self.entries, key: Entry(data, self._load(data))}
                self._save(fresh)
                self.entries, self.stage = fresh, None
            return key

    def remove(self, key):
        with self.lock:
            if not isinstance(key, str) or key not in self.entries:
                raise ValueError("只能删除通过 Studio 导入的脚本")
            with self._writing(self.entries[key].data["sha256"]):
                fresh = {k: e for k, e in self.entries.items() if k != key}
                self._save(fresh)
                self.entries = fresh

    def cancel(self, token):
        with self.lock:
            if self.stage and self.stage.token == token:
                self.stage = None

    # Private helpers. Callers of the writing ones hold the lock.

    def _ready(self):
        if self.error:
            raise ValueError(self.error)
        self.bridge()

    def _staged(self, token):
        with self.lock:
            if not self.stage or self.stage.token != token:
                raise ValueError("本次选择已失效，请重新选择文件")
            return self.stage

    @contextmanager
    def _writing(self, *digests):
        """One change, alone among all Studios sharing this folder, from the check to the cleanup.

        The registry is the only truth: a package is stored before it and removed after it. The
        packages involved are noted in the lock file first, so the next change can finish the
        cleanup of a process that was killed halfway. Others are never touched.
        """
        self._ready()
        self.root.mkdir(parents=True, exist_ok=True)
        _check(self.root, True)
        with _locked(self.root / ".lock") as fd:
            self._unchanged()
            os.lseek(fd, 0, os.SEEK_SET)
            involved = {*SHA.findall(os.read(fd, MAX_HEAD).decode("ascii", "replace")), *digests}
            self._note(fd, involved)
            try:
                yield
            finally:
                self._clean(fd, involved)

    @staticmethod
    def _note(fd, digests):
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, "".join(d + "\n" for d in sorted(digests)).encode())

    def _unchanged(self):
        self._ready()
        if self._bytes() != self._raw:
            raise ValueError("导入清单已被其他程序修改，请重启 Studio 后再试")

    def _store(self, stage):
        folder, path = self.root / "packages", self._path(stage.digest)
        folder.mkdir(parents=True, exist_ok=True)
        _check(self.root, True)
        _check(folder, True)
        ignore = self.root / ".gitignore"
        if not os.path.lexists(ignore):
            _publish(ignore, b"*\n")  # Third-party scripts stay out of any repository.
        if os.path.lexists(path):
            _check(path)
            if path.read_bytes() == stage.payload:
                return
        _publish(path, stage.payload)

    def _save(self, entries):
        raw = json.dumps(dict(schema=SCHEMA, packages={k: e.data for k, e in entries.items()}),
                         ensure_ascii=False, indent=1).encode()
        self._parse(raw)
        _publish(self.file, raw)
        self._raw = raw

    def _clean(self, fd, digests):
        """Remove those packages the saved registry does not use, and unfinished writes.

        A leftover file is harmless, so failure is not fatal. The next change tries again.
        """
        try:
            kept = {d["sha256"] for d in self._parse(self._bytes()).values()}
            for folder in (self.root, self.root / "packages"):
                if os.path.lexists(folder):
                    _check(folder, True)
                    for path in folder.iterdir():
                        if SCRATCH.fullmatch(path.name):
                            path.unlink()
                    for digest in digests - kept if folder != self.root else ():
                        self._path(digest).unlink(missing_ok=True)
            self._note(fd, ())
        except (OSError, ValueError, RecursionError):
            pass
