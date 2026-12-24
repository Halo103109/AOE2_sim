"""Identity of the simulator sources that this process started with.

sim/__init__ imports this module before any engine code. A digest taken later
could describe files that were updated after the running code was loaded.
Only the Python sources are covered, not the interpreter or a native library.
"""
from hashlib import sha256
from importlib.resources import files


def installed():
    """Digest the sources on disk now, or None if they cannot be identified.

    The result does not depend on the install path or on line endings.
    """
    result, count = sha256(), 0
    try:
        root = files(__package__)
        for folder in ("", "native", "per", "session"):
            base = root.joinpath(folder) if folder else root
            for item in sorted(base.iterdir(), key=lambda p: p.name) if base.is_dir() else ():
                if item.name.endswith(".py"):
                    raw = item.read_bytes().replace(b"\r\n", b"\n")
                    result.update(f"{folder}/{item.name}:{len(raw)}\n".encode()+raw)
                    count += 1
    except Exception:  # Importing sim must work without readable sources. Snapshots refuse None.
        return None
    return result.hexdigest() if count else None


ENGINE = installed()
