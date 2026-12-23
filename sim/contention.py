"""Reviewable priority for commands that different seats issue on one tick.

Pure functions. Nothing here reads a World, a View or a random stream. Only the
seed, the tick and the public start positions matter. Commands do not, so a seat
cannot improve its place by submitting more, fewer or different orders.
"""
from __future__ import annotations

from hashlib import sha256

from .rules import integer

SCHEME = "sim.contention.v1"


def origins(count, rotation=0):
    """Map seats 1..count to the index of the start that sim.match gives them."""
    integer(count, 1)
    integer(rotation)
    return {seat: (seat-1+rotation) % count for seat in range(1, count+1)}


def check(mapping, seats):
    """Return a private copy after requiring one distinct start per seat."""
    seats = tuple(seats)
    if (not isinstance(mapping, dict) or any(type(k) is not int for k in mapping) or set(mapping) != set(seats)
            or any(type(v) is not int for v in mapping.values())
            or sorted(mapping.values()) != list(range(len(seats)))):
        raise ValueError("order origins must assign each seat one start index from 0")
    return {seat: mapping[seat] for seat in seats}


def arrangement(count, seed, tick):
    """Start indices in priority order, one independent shuffle per seed and tick.

    A cyclic rotation would favour one start for good whenever the scan period
    shares a factor with the player count, so starts are ranked by a hash.
    """
    integer(count, 1)
    integer(seed)
    integer(tick)

    def key(origin):
        return sha256(f"{SCHEME}/{seed}/{tick}/{origin}".encode("ascii")).digest(), origin
    return tuple(sorted(range(count), key=key))


def ranks(mapping, seed, tick):
    """Priority per seat, 0 first. Always ranks everybody, whoever has submitted."""
    place = {origin: i for i, origin in enumerate(arrangement(len(mapping), seed, tick))}
    return {seat: place[origin] for seat, origin in mapping.items()}
