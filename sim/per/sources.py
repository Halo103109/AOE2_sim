"""Read only named input files. Never extract an archive or execute script text."""
from __future__ import annotations

from hashlib import sha256 as digest
from pathlib import Path
import stat
from zipfile import ZipFile

from .language import ScriptError

LIMIT = 8 * 1024 * 1024


def _parts(name):
    parts = name.split("/")
    if any(not part or part in (".", "..") or part.endswith((" ", "."))
           or "\\" in part or ":" in part or any(ord(c) < 32 for c in part)
           for part in parts):
        raise ScriptError(f"unsafe package key {name!r}")
    return parts


def _check(path, directory=False):
    info = path.lstat()
    mode = stat.S_ISDIR if directory else stat.S_ISREG
    if not mode(info.st_mode) or getattr(info, "st_reparse_tag", 0):
        raise ScriptError("expected a regular package file or directory")
    return info.st_size


def _read(stream, name):
    data = stream.read(LIMIT + 1)
    if len(data) > LIMIT:
        raise ScriptError(f"file is too large: {name}")
    return data


class Directory:
    def __init__(self, root):
        self.root = Path(root).absolute()
        _check(self.root, True)

    def resolve(self, key):
        names = _parts(key)
        here = self.root
        for i, name in enumerate(names):
            matches = [p for p in here.iterdir() if p.name.casefold() == name.casefold()]
            if not matches:
                raise FileNotFoundError(key)
            if len(matches) != 1:
                raise ScriptError(f"ambiguous package key {key!r}")
            here = matches[0]
            _check(here, i < len(names) - 1)
        return here.relative_to(self.root).as_posix()

    def read(self, key):
        target = self.root / self.resolve(key)
        if self.root.resolve() not in target.resolve().parents:
            raise ScriptError("outside package root")
        with target.open("rb") as stream:
            return _read(stream, key)


class _Index:
    def __init__(self):
        self.keys = {}

    def register(self, key):
        _parts(key)
        folded = key.casefold()
        if folded in self.keys:
            raise ScriptError(f"duplicate package key {key!r}")
        self.keys[folded] = key

    def resolve(self, key):
        _parts(key)
        if key.casefold() not in self.keys:
            raise FileNotFoundError(key)
        return self.keys[key.casefold()]


class MappingSource(_Index):
    def __init__(self, files):
        super().__init__()
        self.files = dict(files)
        for key in self.files:
            self.register(key)

    def read(self, key):
        payload = self.files[self.resolve(key)]
        if not isinstance(payload, bytes) or len(payload) > LIMIT:
            raise ScriptError(f"invalid input {key!r}")
        return payload


class Archive(_Index):
    def __init__(self, path, *, sha256=None):
        p = Path(path)
        if _check(p) > 128 * 1024 * 1024:
            raise ScriptError("oversized archive")
        # Pin the entire input before inspecting member names and bytes.
        payload = p.read_bytes()
        if sha256 is not None and digest(payload).hexdigest() != sha256:
            raise ScriptError("archive digest mismatch")
        self._open(payload)

    @classmethod
    def of(cls, payload):
        """The same checks for an archive already in memory."""
        self = cls.__new__(cls)
        self._open(payload)
        return self

    def _open(self, payload):
        from io import BytesIO
        _Index.__init__(self)
        self.payload = payload
        with ZipFile(BytesIO(self.payload)) as archive:
            if len(archive.infolist()) > 8192:
                raise ScriptError("too many package entries")
            for info in archive.infolist():
                if info.orig_filename != info.filename:
                    raise ScriptError("invalid archive key")
                if info.is_dir():
                    _parts(info.filename[:-1])
                    continue
                self.register(info.filename)
                kind = stat.S_IFMT(info.external_attr >> 16)
                if info.flag_bits & 1 or kind not in (0, stat.S_IFREG):
                    raise ScriptError("unsupported archive entry")

    def read(self, key):
        from io import BytesIO
        with ZipFile(BytesIO(self.payload)) as archive:
            info = archive.getinfo(self.resolve(key))
            if info.file_size > LIMIT:
                raise ScriptError("oversized archive entry")
            with archive.open(info) as stream:
                return _read(stream, key)
