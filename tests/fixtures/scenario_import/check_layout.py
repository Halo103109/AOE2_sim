"""Independent, optional format audit of the original fixture only.

Supply the pinned public 1.46 structure.json on stdin. No project modules,
scenario files or external Python packages are loaded. No schema code is run.
"""
from hashlib import sha256
from io import BytesIO
import json
from struct import unpack
import sys
import zlib

from de146 import sample


SCHEMA_SHA256 = "bc097554f1723718b8c1cd65cb2c899f4a4bb214631793099de13485cbb29d87"
BOUNDARIES = {
    "DataHeader": 0, "Messages": 4581, "Cinematics": 4638, "BackgroundImage": 4644,
    "PlayerDataTwo": 4660, "GlobalVictory": 5439, "Diplomacy": 5483, "Options": 18099,
    "Map": 18419, "Units": 18866, "Triggers": 20042, "Files": 21889,
}


def multiplicity(key, field, seen):
    dep = field.get("dependencies", {}).get("on_construct")
    if not dep:
        return field.get("repeat", 1)
    if dep["action"] == "REFRESH_SELF":
        dep = field["dependencies"]["on_refresh"]
    if key == "bitmap_info":
        return int(bool(seen["bitmap_width"] * seen["bitmap_height"]))
    if key == "terrain_data":
        return seen["map_width"] * seen["map_height"]
    value = seen[dep["target"].removeprefix("self:")]
    if "_ids_player_" in key:
        return value[int(key.split("_")[-1]) - 1]
    if dep["target"] == "self:victory_version":
        return (7 if key == "unknown_2" else 1) if value == 2 else 0
    return max(value, 0)


def record(stream, layout):
    def take(n):
        chunk = stream.read(n)
        if len(chunk) != n:
            raise ValueError("short field")
        return chunk

    def item(kind):
        if kind.startswith("struct:"):
            return record(stream, layout["structs"][kind[7:]])
        if kind.startswith("str"):
            return take(item("s" + kind[3:]))
        if kind.startswith("c") or kind.isdigit():
            return take(int(kind.lstrip("c")))
        raw = take(int(kind[1:]) // 8)
        if kind.startswith("f"):
            return unpack("<f" if kind == "f32" else "<d", raw)[0]
        return int.from_bytes(raw, "little", signed=kind.startswith("s"))

    seen = {}
    for key, field in layout["retrievers"].items():
        if key == "__END_OF_FILE_MARK__":
            break
        n = multiplicity(key, field, seen)
        values = [item(field["type"]) for _ in range(n)]
        seen[key] = values[0] if n == 1 else values
    return seen


def check():
    source = sys.stdin.buffer.read(104604)
    if sha256(source).hexdigest() != SCHEMA_SHA256:
        raise ValueError("expected the pinned public structure.json")
    schema = json.loads(source)
    file = BytesIO(sample())
    header = record(file, schema.pop("FileHeader"))
    if header["version"] != b"1.46" or file.tell() != 93:
        raise ValueError("header mismatch")
    body = BytesIO(zlib.decompress(file.read(), -15))
    records = {}
    for name, layout in schema.items():
        if body.tell() != BOUNDARIES[name]:
            raise ValueError(name)
        records[name] = record(body, layout)
    rider, fort = records["Units"]["players_units"][1]["units"]
    trigger = records["Triggers"]["trigger_data"]
    if (body.tell() != 21979 or body.read() or rider["garrisoned_in_id"] != fort["reference_id"]
            or fort["reference_id"] != 0 or trigger["condition_data"][0]["timer"] != 43
            or trigger["effect_data"][0]["selected_object_ids"] != 91):
        raise ValueError("fixture mismatch")
    print("DE 1.46 layout OK: header 93, expanded 21979, 12 sections, exact EOF")


if __name__ == "__main__":
    check()
