"""Original, redistributable synthetic DE 1.46 records (CC0-1.0).

No game files, templates, parser, or IR imports. All text is inert test data.
The offsets are for fault injection in tests, never used by the importer.
"""
from math import pi
from struct import pack


def short(value=b""):
    return pack("<h", len(value)) + value


def long_string(value=b""):
    return pack("<i", len(value)) + value


def sections(*, story=True, xs=True, ai=True):
    triggers = int(story)
    header = (b"1.46" + pack("<IiI", 0, 6, 1) + long_string(b"fiction-only\0")
              + pack("<10I", 2, 1000, 1, 6, 2, 3, 4, 5, 6, 7)
              + long_string(b"public-test\0") + pack("<I", triggers))
    body = bytearray()
    offsets = {}

    def field(name, value):
        offsets[name] = len(body)
        body.extend(value)

    field("data", pack("<If", 93, 1.46) + bytes(16 * 256) + pack("<i", -2) * 16)
    for n in range(16):
        civ = (2, 7)[n] if n < 2 else 0
        field(f"player{n}", pack("<5I", n < 2, n == 0, civ, civ, 4))
    body += bytes(64) + b"\x01" + bytes(8)
    field("name", short(b"delta.aoe2scenario"))
    body += pack("<i", -2) * 6 + short(b"private-dialogue-test") + short() * 9
    field("image", pack("<IIih", 3, 0, 0, 1))
    body += short() * 32 + short() + short(b"blue-test" if ai else b"") + short() * 14
    for n in range(16):
        body += bytes(8) + long_string(b"ai-body-marker" if ai and n == 1 else b"")
    body += bytes([1, 0 if ai else 1] + [1] * 14)
    separator = pack("<i", -99)
    body += separator
    # Gold, wood, food, stone. Duplicate records later use a different order.
    stocks = [(17, 24, 360, 58), (123, 45, 60, 77)] + [(0,) * 4] * 14
    for n, values in enumerate(stocks):
        body += pack("<7i", *values, 0, 0, n)
    field("victory", separator + pack("<10I", 1, 0, 0, 0, 0, 0, 0, 3, 900, 125))
    for n in range(16):
        row = [3] * 16
        row[n] = 0
        if n == 0:
            row[1] = 1
        field(f"diplomacy{n}", pack("<16I", *row))
    body += bytes(11520) + separator
    field("allied", bytes(64))
    field("teams", bytes([0, 1, 0, 4]))
    field("tech", pack("<16I", 2, 0, *([0] * 14)) + pack("<II", 41, 0))
    body += pack("<16I", 0, 1, *([0] * 14)) + pack("<I", 8)
    body += pack("<16I", 0, 1, *([0] * 14)) + pack("<I", 109)
    field("options", pack("<19I", 0, 0, 0, 2, 4, *([2] * 14)))
    body += separator + bytes([255]) * 8 + pack("<I", 22) + bytes(16)
    field("trigger_count", pack("<I", triggers))

    for value in (b"", b"Empty", b"xs-name-marker" if xs else b""):
        body += b"\x60\x0a" + short(value)
    body += bytes(2 + 16 * 8 + 1 + 4)
    caps = [75, 110] + [200] * 14
    body += pack("<16I", *caps) + pack("<IIIB", 0, 0, 2, 1)
    field("dimensions", pack("<ii", 7, 4))
    for i in range(28):
        height = (3 * i + i // 7 + 1) % 7
        field(f"tile{i}", pack("<BB3sh", i % 6, height, b"\0\xff\xff", -1))

    body += pack("<I", 9)
    for n in range(8):
        gold, wood, food, stone = stocks[n]
        field(f"copy{n}", pack("<7f", food, wood, gold, stone, 0, 0, caps[n]))
    body += pack("<I", 9)
    for n in range(8):
        interaction, system = [3] * 9, [0] + [4] * 8
        interaction[n + 1], system[n + 1] = 0, 1
        if n == 0:
            interaction[2], system[2] = 1, 3
        body += short(b"fixture\0") + pack("<ffhh", 2, 1, 2, 1)
        field(f"allied_copy{n}", pack("<BH", 0, 9))
        field(f"interaction{n}", bytes(interaction))
        field(f"system{n}", pack("<9I", *system))
        body += pack("<IfH", n, 2, 0) + bytes(15) + pack("<i", -1)

    # Gaia, forward garrison ref to source ID 0, even and odd footprint centers.
    field("gaia", pack("<I", 1) + pack("<fff iHBfHi", 6.5, .5, 0, 8, 0, 2, 0, 0, -1))
    field("p1", pack("<I", 2))
    field("rider", pack("<fff iHBfHi", 1.25, 2.75, 1.5, 91, 64000, 3, pi / 2, 0, 0))
    field("fort", pack("<fff iHBfHi", 4., 2., 0, 0, 109, 2, -pi / 4, 0, -1))
    field("p2", pack("<I", 1) + pack("<fff iHBfHi", 5.5, 1.5, 0, 92, 12, 2, pi, 0, -1))
    field("empty_slots", bytes(6 * 4))
    field("triggers", pack("<dBi", 2.6, 0, triggers))
    if story:
        body += pack("<IBiBIBiB5xB", 1, 0, -1, 0, 0, 0, -1, 0, 0)
        body += long_string(b"text-marker\0") + long_string(b"gate\0") + long_string(b"\0")
        field("effects", pack("<i", 2 if xs else 1))
        task = [12, 52] + [-1] * 52
        task[6], task[9], task[16], task[17] = 1, 1, 5, 2
        field("task", pack("<54i", *task) + long_string() * 2 + pack("<i", 91))
        if xs:
            body += pack("<54i", 55, 52, *([-1] * 52))
            body += long_string(b"inert-call-marker") + long_string() + pack("<ii", 1, 0)
        else:
            body += pack("<i", 0)
        field("conditions", pack("<i", 2))
        timer = [10, 27] + [-1] * 27
        timer[9] = 43
        body += pack("<29i", *timer) + long_string()
        area = [5, 27] + [-1] * 27
        area[2], area[7], area[11:15] = 1, 2, [1, 0, 3, 1]
        field("area", pack("<29i", *area) + long_string())
        body += pack("<iii", 0, 1, 0)
    body += bytes(1028) + pack("<I", 0) + bytes(9)
    field("files", short(b"xs-name-marker.xs" if xs else b""))
    body += long_string(b"inert-xs-body-marker" if xs else b"")
    body += pack("<II", int(ai), 0)
    if ai:
        field("ai_files", pack("<I", 1) + long_string(b"blue-test.per") + long_string(b"ai-body-marker"))
    return header, bytes(body), offsets


def encode(header, body):
    # A single final stored block of raw DEFLATE, reproducible across zlib versions.
    return header + pack("<BHH", 1, len(body), 65535 - len(body)) + body


def sample(**options):
    header, body, _ = sections(**options)
    return encode(header, body)
