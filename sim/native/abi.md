# aoes_native C ABI v1

`sim/native` builds the `aoes_native` crate (Rust 2021, standard library only, no build script) as both a `cdylib` and an `rlib`. The kernels live in `src/sight.rs`, `src/routing.rs` and `src/motion.rs`. `src/numeric.rs` holds the distance function they share. `src/lib.rs` only adds the C surface described here.

```sh
cargo test  --manifest-path sim/native/Cargo.toml
cargo build --manifest-path sim/native/Cargo.toml --release
```

The library is optional. The static mod and the Python simulator do not need it.

The same crate exports five optional groups. Each has its own version function and leaves ABI v1 below unchanged. A library without a group still loads for the others. [unified.md](unified.md) describes how to turn on several at once.

| Symbols | Version | Described in |
|---|---:|---|
| `aoes_command_*` | 1 | [command.md](command.md) |
| `aoes_combat_*` | 1 | [combat.md](combat.md) |
| `aoes_research_*` | 1 | [research.md](research.md) |
| `aoes_economy_*` | 1 | [economy.md](economy.md) |
| `aoes_ai_*` | 2 | [ai.md](ai.md) |

## Conventions

| Letter | C type | Rust type |
|---|---|---|
| Z | `size_t` | `usize` |
| D | `double` | `f64` |
| B | `uint8_t` | `u8` |
| U | `uint64_t` | `u64` |
| J | `int32_t` | `i32` |
| I | `uint32_t` | `u32` |

- Every length is an element count, not a byte count. Every buffer has its own length argument.
- Every pointer except the output buffer is `const`. Nothing is kept between calls: the caller supplies every array.
- A pointer may be null only when its length is 0.
- Return values: `-1` means an invalid argument or a runtime failure, `-2` means `aoes_route` ran out of output space.
- On any error the output buffer is not written. On success only the documented prefix is written.

### What the library checks

For every buffer it checks the following before reading or writing:

- non-null when non-empty,
- aligned for its element type,
- total byte size at most `isize::MAX`, with no address wrap-around.

It also checks:

- overflow in every size product (`seats * points`, `width * height`, `9 * n`, `5 * n`, `2 * points`),
- byte overlap between a non-empty output buffer and any input. Inputs may overlap one another.

Masks must be exactly `width * height` bytes, with both dimensions greater than 0. Every cell must be 0 or 1.

Results are computed into memory the library owns, then copied out once. The library never reads the output buffer, so it may be uninitialized. A panic inside the library is caught and returned as `-1`: the profiles keep `panic = "unwind"` for this reason.

### What the caller must guarantee

The library cannot check these:

- each pointer really refers to at least as many live elements as its length says,
- input memory is initialized and is not written during the call,
- no other thread touches the output buffer during the call.

## Header

```c
#include <stddef.h>
#include <stdint.h>

uint32_t aoes_version(void);  /* returns 1 */
const char *aoes_build(void); /* optional, since crate 0.1.1 */

int32_t aoes_visible(const double *watches, size_t nw,
                     const double *points, size_t np,
                     size_t seats, uint8_t *out, size_t no);

int32_t aoes_straight(const uint8_t *mask, size_t nc, size_t width, size_t height,
                      double x, double y, double tx, double ty);

int32_t aoes_route(const uint8_t *mask, size_t nc, size_t width, size_t height,
                   double x, double y, double tx, double ty,
                   double r, int32_t facing, double *out, size_t no);

int32_t aoes_advance(const uint64_t *ids, size_t n,
                     const double *bodies, size_t nb,
                     uint32_t hz, uint8_t sidestep,
                     const uint8_t *land, size_t nl,
                     const uint8_t *water, size_t nw,
                     size_t width, size_t height,
                     double *out, size_t no);
```

## Functions

### `aoes_build`

Returns a static NUL-terminated ASCII string such as `crate=0.1.1 profile=release target=x86_64-linux source=<16 hex digits>`. Do not free it. It is null only if the text could not be created.

`source` is a 64-bit FNV-1a hash of `Cargo.toml` and the files in `src`, taken at compile time without carriage returns. It tells an outdated library from a current one. It is not a signature.

This is an optional addition to ABI v1. Libraries built before crate 0.1.1 lack the symbol and still load.

### `aoes_visible`

- **Inputs:**
  - `watches`: `nw` doubles, a multiple of 4, as `[seat_index, x, y, radius]`. `seat_index` is an integer in `0..seats`, and `radius >= 0`.
  - `points`: `np` doubles, a multiple of 2, as `[x, y]`.
  - All values are finite.
- **Output:** `no` must equal `seats * (np / 2)` exactly. The layout is seat-major: `out[s * (np / 2) + p]` is 1 when point `p` lies within some observer of seat `s` (`dx*dx + dy*dy <= r*r`), otherwise 0.
- **Returns:** 1 on success, -1 on error. Empty arrays are valid. For example, `seats = 0` or `np = 0` gives `no = 0`.

### `aoes_straight`

This is the supercover line check from `Grid.straight`. `mask` is row-major, with 1 meaning passable and 0 blocked. Corners need both side cells open.

- **Returns:**
  - 1 when the line is clear,
  - 0 when it is blocked, or when either endpoint is outside `[0, width) x [0, height)`,
  - -1 for a bad mask, bad dimensions or a non-finite coordinate.

### `aoes_route`

This is the deterministic A* from `Grid.route`. The tie-break is `(f, g, x * facing, y)`.

- **Inputs:**
  - The start must lie inside the map. The target may lie outside it.
  - `facing` is +1 or -1, and `r >= 0`.
  - `width * height` must be less than `INT32_MAX`.
- **Distances:** reach tests and queue priorities round like Python's `math.hypot`, using only IEEE 754 basic operations and `sqrt`. The platform's `hypot` can be off by one unit in the last place, which is enough to end on another tile, so the crate never calls it.
- **Returns:** the number of points `k` written as interleaved `[x0, y0, x1, y1, ...]` in the first `2k` doubles. `k` is at most `width * height + 1`, so `no = 2 * (width * height + 1)` is always enough. Other return values:
  - 0 when there is no path,
  - -2 when a path exists but `no < 2k`. Nothing is written in this case.
  - -1 for invalid arguments, including a start outside the map.

### `aoes_advance`

This runs one tick of `combat.move` (soft contact, speed clamp, optional sidestep, 2^28 quantization).

- **Inputs:**
  - `ids`: `n` unique ids, one row per ungarrisoned non-building unit, in `w.units` order.
  - `bodies`: `nb = 9n` doubles. Each row is:

    | Column | Field | Values |
    |---|---|---|
    | 0 | original x | |
    | 1 | original y | |
    | 2 | proposed x | |
    | 3 | proposed y | |
    | 4 | radius | |
    | 5 | speed | |
    | 6 | facing | -1, 0 or 1 |
    | 7 | proposed | 0 or 1 |
    | 8 | medium | 0 land, 1 water |

  - `land` and `water`: masks of `nl` and `nw` bytes, both of size `width * height`. Line clearance calls `routing::straight` on the mask that matches the unit's medium. There is no callback into the caller.
  - `hz >= 1`. `sidestep` is 0 or 1.
- **Output:** `no` must equal `5n`. Each row is `[x, y, sidestepped 0|1, raw sidestep target x, raw sidestep target y]`.
- **Returns:** 1 on success, -1 on error. `n = 0` is valid with null `ids`, `bodies` and `out`, but the masks must still be valid.

## Not covered

- An allocation the operating system cannot satisfy may still abort the process. Up-front scratch buffers use `try_reserve_exact` and return -1 instead.
- A build with `panic = "abort"` turns a panic into a process abort rather than `-1`.
