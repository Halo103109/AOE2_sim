"""Bounded little-endian reads. No external parsers or text decoding."""
from dataclasses import dataclass, fields
import os
from pathlib import Path
import stat
import struct
import zlib

import tools.scenario_ir as ir


class ScenarioImportError(ValueError):
    """Stable error code without file paths, string values or source excerpts."""

    def __init__(self, code: str, report: ir.ValidationReport | None = None):
        self.code = code
        self.report = report
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class ImportLimits:
    max_bytes: int = 8 << 20
    max_expanded: int = 32 << 20
    max_string: int = 1 << 20
    max_side: int = 512
    max_cells: int = 512 * 512
    max_objects: int = 16384
    max_triggers: int = 2048
    max_instructions: int = 16384
    max_selections: int = 65536
    max_disabled: int = 2048
    max_files: int = 64

    def __post_init__(self):
        # Host overrides can tighten each ceiling.
        for f in fields(self):
            n = getattr(self, f.name)
            if type(n) is not int or not 1 <= n <= f.default:
                raise ValueError(f.name)


def read_source(path: str | Path, limit: int) -> bytes:
    def readonly(name, flags):
        return os.open(name, flags | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))

    path = Path(path)
    if path.suffix.lower() != ".aoe2scenario":
        raise ScenarioImportError("FILE_TYPE")
    try:
        with open(path, "rb", opener=readonly, buffering=0) as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ScenarioImportError("FILE_TYPE")
            if info.st_size > limit:
                raise ScenarioImportError("SOURCE_LIMIT")
            data = stream.read(limit + 1)
    except OSError:
        raise ScenarioImportError("SOURCE_IO") from None
    if len(data) > limit:
        raise ScenarioImportError("SOURCE_LIMIT")
    if len(data) != info.st_size:
        raise ScenarioImportError("SOURCE_CHANGED")
    return data


class Reader:
    def __init__(self, data: bytes, limits: ImportLimits):
        self.data = data
        self.limits = limits
        self.pos = 0

    def take(self, size: int) -> bytes:
        start = self.pos
        if size < 0 or size > len(self.data) - start:
            raise ScenarioImportError("TRUNCATED")
        self.pos += size
        return self.data[start:self.pos]

    def unpack(self, fmt: str) -> tuple:
        fmt = "<" + fmt
        return struct.unpack(fmt, self.take(struct.calcsize(fmt)))

    def one(self, fmt: str = "I"):
        return self.unpack(fmt)[0]

    def expect(self, value, fmt: str = "I"):
        if self.one(fmt) != value:
            raise ScenarioImportError("LAYOUT")

    def string(self, fmt: str = "h") -> bytes:
        length = self.one(fmt)
        if not 0 <= length <= self.limits.max_string:
            raise ScenarioImportError("STRING_LENGTH")
        return self.take(length)

    def count(self, maximum: int, fmt: str = "I") -> int:
        n = self.one(fmt)
        if not 0 <= n <= maximum:
            raise ScenarioImportError("COUNT_LIMIT")
        return n


def envelope(data: bytes, limits: ImportLimits) -> tuple[Reader, int, int]:
    r = Reader(data, limits)
    if r.take(4) != b"1.46":
        raise ScenarioImportError("VERSION")
    length = r.one()
    r.expect(6, "i")
    r.take(4)  # last save
    r.string("i")
    players = r.count(8)
    r.expect(1000)
    r.expect(1)
    r.take(4 * r.count(64))
    r.string("i")
    triggers = r.count(limits.max_triggers)
    # Zero is used by public writers. Never seek to the claimed length.
    if length not in (0, r.pos - 8, r.pos):
        raise ScenarioImportError("HEADER_LENGTH")
    inflater = zlib.decompressobj(-zlib.MAX_WBITS)
    try:
        body = inflater.decompress(data[r.pos:], limits.max_expanded + 1)
    except zlib.error:
        raise ScenarioImportError("DEFLATE") from None
    if len(body) > limits.max_expanded or inflater.unconsumed_tail:
        raise ScenarioImportError("EXPANSION_LIMIT")
    if not inflater.eof:
        raise ScenarioImportError("TRUNCATED")
    if inflater.unused_data:
        raise ScenarioImportError("TRAILING_BYTES")
    return Reader(body, limits), players, triggers
