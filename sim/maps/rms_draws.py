"""Integer draws for map layout experiments. See docs/maps.md for evidence.

This stream is private to the script and its land pass. A map request never
reseeds the match, controllers, other imports or Python's shared generator.
"""

_MASK = 0xFFFFFFFF


def _mix(n):
    # Jenkins integer mix with explicit 32-bit operations.
    n = (4097*n + 0x7ed55d16) & _MASK
    n ^= 0xc761c23c ^ (n >> 19)
    n = (33*n + 0x165667b1) & _MASK
    n = ((n + 0xd3a2646c) ^ (n << 9)) & _MASK
    n = (9*n + 0xfd7046c5) & _MASK
    return n ^ (n >> 16) ^ 0xb55a4f09


class MapRandom:
    def __init__(self, seed, skip=0):
        self._seed(seed & _MASK)
        self._seed(self.raw())
        self.raw()
        self.draws = 0
        for _ in range(skip):
            self.raw()

    def _seed(self, seed):
        # Byte-swapped xorshift and a 32-bit integer mix evolve in parallel.
        s = int.from_bytes(seed.to_bytes(4, "little"), "big") ^ 0xaac29377
        self.words = []
        self.index = self.draws = 0
        for _ in range(16):
            s ^= (s << 17) & _MASK
            s ^= s >> 13
            s ^= (s << 5) & _MASK
            seed = _mix(seed)
            self.words.append(seed ^ s)

    def raw(self):
        # WELL512a, keeping the ring in place.
        i, state = self.index, self.words
        a, b, c = state[i], state[(i+13) & 15], state[(i+9) & 15]
        d = state[i-1]
        m = a ^ b ^ (a << 16) ^ (b << 15)
        n = c ^ (c >> 11)
        mixed = state[i] = (m ^ n) & _MASK
        self.index = j = (i-1) & 15
        state[j] = (d ^ (d << 2) ^ (n << 28) ^ (m << 18) ^ n ^
                    ((mixed << 5) & 0xda442d24)) & _MASK
        self.draws += 1
        return state[j]

    def bounded(self, size):
        # A zero-width interval in the seating pass still advances the stream.
        if not 0 <= size <= _MASK+1:
            raise ValueError("随机范围越界")
        return (size * self.raw()) >> 32

    def shuffle_slots(self):
        # The eight lobby slots use the low bits, with rejection for
        # non-powers of two. Filter unused seats only after this shuffle.
        order = list(range(1, 9))
        for i in range(1, len(order)):
            value = self.raw()
            scale = i+1
            if scale & i:
                top = _MASK - (_MASK % scale)
                while value >= top:
                    value = self.raw()
            j = value % scale
            order[i], order[j] = order[j], order[i]
        return order
