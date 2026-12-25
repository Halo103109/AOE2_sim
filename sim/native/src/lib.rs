//! `aoes_native`: deterministic simulator kernels behind a stable C ABI (v1).
//!
//! The three kernels are plain safe Rust modules:
//! - [`sight`]: multi-seat batch visibility,
//! - [`routing`]: supercover straight-line checks and deterministic A*,
//! - [`motion`]: one tick of soft collision and sidestep settlement.
//!
//! This file adds only the `extern "C"` surface. Every entry point:
//! - keeps no state between calls; the caller supplies every array,
//! - takes lengths as element counts and an explicit length for every buffer,
//! - accepts a null pointer only when its length is 0,
//! - rejects misaligned pointers, sizes over `isize::MAX` bytes, address
//!   wrap-around, overflowing size products, and any non-empty output buffer
//!   whose bytes overlap an input buffer,
//! - reads inputs through shared slices only after those checks, and never
//!   forms a reference to an output buffer: results are computed into owned
//!   scratch memory and copied out with one `copy_nonoverlapping` on success,
//!   so output memory may be uninitialized and is left untouched on any error,
//! - catches panics with `catch_unwind` so no unwind crosses the FFI boundary.
//!
//! The contract is written out in `sim/native/abi.md`.

#![deny(unsafe_op_in_unsafe_fn)]

pub mod ai;
pub mod combat;
pub mod command;
pub mod economy;
pub mod motion;
mod numeric;
pub mod research;
pub mod routing;
pub mod sight;

use std::ffi::{c_char, CString};
use std::mem::{align_of, size_of};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::ptr;
use std::slice;
use std::sync::OnceLock;

/// Version returned by [`aoes_version`]. Bumped only on incompatible changes.
pub const ABI_VERSION: u32 = 1;
/// Invalid argument or runtime failure.
pub const AOES_ERR: i32 = -1;
/// [`aoes_route`] found a path but the output buffer is too small for it.
pub const AOES_ERR_SPACE: i32 = -2;

const WATCH_STRIDE: usize = 4;
const POINT_STRIDE: usize = 2;
const BODY_STRIDE: usize = 9;
const OUT_STRIDE: usize = 5;

macro_rules! or_err {
    ($e:expr) => {
        match $e {
            Some(v) => v,
            None => return AOES_ERR,
        }
    };
}

// ---------------------------------------------------------------------------
// Build identity.
// ---------------------------------------------------------------------------

/// Every file that decides what the kernels compute, in the order `sim.native.source_id` uses.
const SOURCES: [&[u8]; 16] = [
    include_bytes!("../Cargo.toml"),
    include_bytes!("lib.rs"),
    include_bytes!("ai.rs"),
    include_bytes!("ai/govern.rs"),
    include_bytes!("ai/program.rs"),
    include_bytes!("ai/twister.rs"),
    include_bytes!("ai/vm.rs"),
    include_bytes!("ai/xs.rs"),
    include_bytes!("combat.rs"),
    include_bytes!("command.rs"),
    include_bytes!("economy.rs"),
    include_bytes!("motion.rs"),
    include_bytes!("numeric.rs"),
    include_bytes!("research.rs"),
    include_bytes!("routing.rs"),
    include_bytes!("sight.rs"),
];

/// 64-bit FNV-1a over [`SOURCES`]. Skips CR so a CRLF checkout has the same identity, and
/// ends each file with a byte that UTF-8 text cannot contain.
#[allow(long_running_const_eval)]
const SOURCE_ID: u64 = {
    const PRIME: u64 = 0x0000_0100_0000_01b3;
    let mut hash = 0xcbf2_9ce4_8422_2325_u64;
    let mut file = 0;
    while file < SOURCES.len() {
        let text = SOURCES[file];
        let mut i = 0;
        while i < text.len() {
            if text[i] != b'\r' {
                hash = (hash ^ text[i] as u64).wrapping_mul(PRIME);
            }
            i += 1;
        }
        hash = (hash ^ 0xff).wrapping_mul(PRIME);
        file += 1;
    }
    hash
};

// ---------------------------------------------------------------------------
// Buffer validation helpers. These are the only places that touch raw memory.
// ---------------------------------------------------------------------------

/// Half-open byte range `[start, end)` occupied by a caller buffer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Span {
    start: usize,
    end: usize,
}

impl Span {
    /// Empty spans never overlap anything.
    fn overlaps(self, other: Span) -> bool {
        self.start < self.end
            && other.start < other.end
            && self.start < other.end
            && other.start < self.end
    }
}

/// Checks that `len` elements of `T` at address `addr` describe a buffer Rust may
/// address: non-null and aligned when non-empty, at most `isize::MAX` bytes, and
/// not wrapping past the end of the address space. Pure arithmetic, no access.
fn span_of<T>(addr: usize, len: usize) -> Option<Span> {
    if len == 0 {
        return Some(Span { start: addr, end: addr });
    }
    if addr == 0 || addr % align_of::<T>() != 0 {
        return None;
    }
    let bytes = len.checked_mul(size_of::<T>())?;
    if bytes > isize::MAX as usize {
        return None;
    }
    let end = addr.checked_add(bytes)?;
    Some(Span { start: addr, end })
}

/// Borrows a caller input buffer as a slice after validating it with [`span_of`].
///
/// # Safety
/// When `len > 0`, `ptr` must point to `len` initialized values of `T` that stay
/// readable and are not written by anyone for the lifetime `'a`.
unsafe fn input<'a, T>(ptr: *const T, len: usize) -> Option<&'a [T]> {
    span_of::<T>(ptr as usize, len)?;
    if len == 0 {
        return Some(&[]);
    }
    // SAFETY: `span_of` proved `ptr` is non-null and aligned for `T`, and that
    // `len * size_of::<T>()` neither exceeds `isize::MAX` nor wraps the address
    // space. The caller guarantees the memory is initialized, readable and not
    // mutated while the returned slice lives.
    Some(unsafe { slice::from_raw_parts(ptr, len) })
}

/// Copies `src` into a caller output buffer without forming a reference to it.
///
/// # Safety
/// `dst` must have passed [`span_of`] for at least `src.len()` elements, must be
/// valid for writes of that many `T`, and must not overlap memory borrowed by any
/// live Rust reference (including `src`).
unsafe fn write_out<T: Copy>(dst: *mut T, src: &[T]) {
    if src.is_empty() {
        return;
    }
    // SAFETY: the caller guarantees `dst` is non-null, aligned, writable for
    // `src.len()` elements and disjoint from `src`; `src` is a valid slice.
    unsafe { ptr::copy_nonoverlapping(src.as_ptr(), dst, src.len()) };
}

/// Fallible zero-filled scratch allocation; refusing a huge size is an error, not an abort.
fn scratch<T: Copy>(len: usize, fill: T) -> Option<Vec<T>> {
    let mut buf = Vec::new();
    buf.try_reserve_exact(len).ok()?;
    buf.resize(len, fill);
    Some(buf)
}

/// Runs an entry point body, mapping any panic to [`AOES_ERR`].
fn guard<F: FnOnce() -> i32>(body: F) -> i32 {
    catch_unwind(AssertUnwindSafe(body)).unwrap_or(AOES_ERR)
}

/// A row-major passability mask: non-empty dimensions, exact length, cells 0 or 1.
fn mask_ok(mask: &[u8], width: usize, height: usize) -> bool {
    width > 0
        && height > 0
        && width.checked_mul(height) == Some(mask.len())
        && mask.iter().all(|&cell| cell <= 1)
}

fn finite(values: &[f64]) -> bool {
    values.iter().all(|v| v.is_finite())
}

fn inside(point: [f64; 2], width: usize, height: usize) -> bool {
    point[0] >= 0.0 && point[1] >= 0.0 && point[0] < width as f64 && point[1] < height as f64
}

// ---------------------------------------------------------------------------
// Safe cores: slices in, owned results out.
// ---------------------------------------------------------------------------

fn visible_core(watches: &[f64], points: &[f64], seats: usize, no: usize) -> Option<Vec<u8>> {
    if watches.len() % WATCH_STRIDE != 0 || points.len() % POINT_STRIDE != 0 {
        return None;
    }
    if seats.checked_mul(points.len() / POINT_STRIDE)? != no {
        return None;
    }
    let mut buf = scratch(no, 0u8)?;
    if sight::visible(watches, points, seats, &mut buf) {
        Some(buf)
    } else {
        None
    }
}

fn straight_core(mask: &[u8], width: usize, height: usize, a: [f64; 2], b: [f64; 2]) -> i32 {
    if !mask_ok(mask, width, height) || !finite(&[a[0], a[1], b[0], b[1]]) {
        return AOES_ERR;
    }
    i32::from(routing::straight(mask, width, height, a, b))
}

#[allow(clippy::too_many_arguments)]
fn route_core(
    mask: &[u8],
    width: usize,
    height: usize,
    a: [f64; 2],
    b: [f64; 2],
    radius: f64,
    facing: i32,
) -> Option<Vec<[f64; 2]>> {
    // A path holds at most width * height + 1 points; keep that count in i32.
    if !mask_ok(mask, width, height) || mask.len() >= i32::MAX as usize {
        return None;
    }
    if !finite(&[a[0], a[1], b[0], b[1], radius]) || radius < 0.0 {
        return None;
    }
    if facing != 1 && facing != -1 {
        return None;
    }
    if !inside(a, width, height) {
        return None;
    }
    Some(routing::route(mask, width, height, a, b, radius, facing))
}

#[allow(clippy::too_many_arguments)]
fn advance_core(
    ids: &[u64],
    bodies: &[f64],
    hz: u32,
    sidestep: u8,
    land: &[u8],
    water: &[u8],
    width: usize,
    height: usize,
    no: usize,
) -> Option<Vec<f64>> {
    if sidestep > 1 || hz == 0 {
        return None;
    }
    if !mask_ok(land, width, height) || !mask_ok(water, width, height) {
        return None;
    }
    let n = ids.len();
    if n.checked_mul(BODY_STRIDE)? != bodies.len() || n.checked_mul(OUT_STRIDE)? != no {
        return None;
    }
    let mut buf = scratch(no, 0.0f64)?;
    let clear = |medium: usize, start: [f64; 2], end: [f64; 2]| -> bool {
        let mask = match medium {
            0 => land,
            1 => water,
            _ => return false,
        };
        routing::straight(mask, width, height, start, end)
    };
    if motion::advance(ids, bodies, hz, sidestep == 1, &mut buf, clear) {
        Some(buf)
    } else {
        None
    }
}

// ---------------------------------------------------------------------------
// Stable C ABI v1.
// ---------------------------------------------------------------------------

/// Returns the C ABI version, currently 1.
#[no_mangle]
pub extern "C" fn aoes_version() -> u32 {
    ABI_VERSION
}

/// Describes this build as a NUL-terminated ASCII string of space-separated `key=value`
/// pairs: `crate`, `profile`, `target` and `source` (see [`SOURCE_ID`]).
///
/// The string lives as long as the library is loaded and must not be freed. Optional
/// addition to ABI v1: older libraries do not export it. Returns null on failure.
#[no_mangle]
pub extern "C" fn aoes_build() -> *const c_char {
    static TEXT: OnceLock<CString> = OnceLock::new();
    catch_unwind(|| {
        TEXT.get_or_init(|| {
            let profile = if cfg!(debug_assertions) { "debug" } else { "release" };
            let text = format!(
                "crate={} profile={profile} target={}-{} source={SOURCE_ID:016x}",
                env!("CARGO_PKG_VERSION"),
                std::env::consts::ARCH,
                std::env::consts::OS,
            );
            CString::new(text).unwrap_or_default()
        })
        .as_ptr()
    })
    .unwrap_or(ptr::null())
}

/// Batch multi-seat visibility.
///
/// `watches` holds `nw` doubles as `[seat_index, x, y, radius]` quadruples and
/// `points` holds `np` doubles as `[x, y]` pairs. On success `out[s * (np / 2) + p]`
/// is 1 when point `p` is visible to seat `s` and 0 otherwise, and the function
/// returns 1. `no` must equal `seats * (np / 2)` exactly. Returns -1 on any
/// invalid argument (see `abi.md`), leaving `out` untouched.
///
/// # Safety
/// For each buffer whose length is non-zero, the pointer must be valid for that
/// many elements (reads for inputs, writes for `out`) for the whole call, input
/// memory must be initialized and must not be written concurrently, and no other
/// thread may access `out` during the call. Null is accepted only with length 0.
/// Misalignment and overlap between `out` and an input are detected and rejected,
/// but dangling or undersized buffers cannot be detected.
#[no_mangle]
pub unsafe extern "C" fn aoes_visible(
    watches: *const f64,
    nw: usize,
    points: *const f64,
    np: usize,
    seats: usize,
    out: *mut u8,
    no: usize,
) -> i32 {
    guard(|| {
        let ws = or_err!(span_of::<f64>(watches as usize, nw));
        let ps = or_err!(span_of::<f64>(points as usize, np));
        let os = or_err!(span_of::<u8>(out as usize, no));
        if os.overlaps(ws) || os.overlaps(ps) {
            return AOES_ERR;
        }
        // SAFETY: forwarded from this function's contract for `watches`/`points`.
        let watches = or_err!(unsafe { input(watches, nw) });
        // SAFETY: as above.
        let points = or_err!(unsafe { input(points, np) });
        let buf = or_err!(visible_core(watches, points, seats, no));
        // SAFETY: `out` passed `span_of` for `no == buf.len()` bytes, is writable
        // by contract, and is disjoint from both borrowed inputs.
        unsafe { write_out(out, &buf) };
        1
    })
}

/// Supercover straight-line check from `(x, y)` to `(tx, ty)` on a row-major
/// `width * height` mask (`nc` bytes, 1 passable, 0 blocked).
///
/// Returns 1 when the segment is clear, 0 when it is blocked or either endpoint
/// lies outside the map, and -1 for an invalid mask, dimensions or a non-finite
/// coordinate.
///
/// # Safety
/// When `nc > 0`, `mask` must be valid for reads of `nc` initialized bytes that
/// are not written during the call. Null is accepted only with `nc == 0`.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_straight(
    mask: *const u8,
    nc: usize,
    width: usize,
    height: usize,
    x: f64,
    y: f64,
    tx: f64,
    ty: f64,
) -> i32 {
    guard(|| {
        // SAFETY: forwarded from this function's contract for `mask`.
        let mask = or_err!(unsafe { input(mask, nc) });
        straight_core(mask, width, height, [x, y], [tx, ty])
    })
}

/// Deterministic A* from `(x, y)` to within `r` of `(tx, ty)`.
///
/// Returns the number of waypoints written to `out` as interleaved `[x, y]`
/// doubles (at most `width * height + 1` points), 0 when no path exists, -2 when
/// a path exists but `no < 2 * points` (nothing is written), and -1 for invalid
/// arguments: bad mask or dimensions, a start outside the map, non-finite
/// numbers, negative `r`, or `facing` other than +1/-1. The target may lie
/// outside the map.
///
/// # Safety
/// When `nc > 0`, `mask` must be valid for reads of `nc` initialized bytes that
/// are not written during the call. When `no > 0`, `out` must be valid for
/// writes of `no` doubles and not accessed by anyone else during the call.
/// Null is accepted only with a zero length. Overlap between `out` and `mask`
/// is detected and rejected.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_route(
    mask: *const u8,
    nc: usize,
    width: usize,
    height: usize,
    x: f64,
    y: f64,
    tx: f64,
    ty: f64,
    r: f64,
    facing: i32,
    out: *mut f64,
    no: usize,
) -> i32 {
    guard(|| {
        let ms = or_err!(span_of::<u8>(mask as usize, nc));
        let os = or_err!(span_of::<f64>(out as usize, no));
        if os.overlaps(ms) {
            return AOES_ERR;
        }
        // SAFETY: forwarded from this function's contract for `mask`.
        let mask = or_err!(unsafe { input(mask, nc) });
        let path = or_err!(route_core(mask, width, height, [x, y], [tx, ty], r, facing));
        if path.is_empty() {
            return 0;
        }
        let count = or_err!(i32::try_from(path.len()).ok());
        let doubles = or_err!(path.len().checked_mul(POINT_STRIDE));
        if doubles > no {
            return AOES_ERR_SPACE;
        }
        let mut flat: Vec<f64> = Vec::new();
        if flat.try_reserve_exact(doubles).is_err() {
            return AOES_ERR;
        }
        for point in &path {
            flat.push(point[0]);
            flat.push(point[1]);
        }
        // SAFETY: `out` passed `span_of` for `no >= flat.len()` doubles, is
        // writable by contract, and is disjoint from the borrowed mask.
        unsafe { write_out(out, &flat) };
        count
    })
}

/// One tick of soft collision, speed clamping, sidestep and quantization.
///
/// `ids` holds `n` unit ids in `w.units` order (every ungarrisoned non-building).
/// `bodies` holds `nb == 9 * n` doubles per unit:
/// `[orig_x, orig_y, prop_x, prop_y, radius, speed, facing, proposed 0|1, medium 0 land|1 water]`.
/// `land` (`nl` bytes) and `water` (`nw` bytes) are row-major `width * height`
/// passability masks; line clearance uses `routing::straight` on the mask of the
/// unit's medium. `sidestep` must be 0 or 1 and `hz >= 1`. On success `out`
/// (`no == 5 * n` doubles) receives `[x, y, sidestepped 0|1, raw sidestep x, raw sidestep y]`
/// per unit and the function returns 1; otherwise -1 and `out` is untouched.
///
/// # Safety
/// For each buffer whose length is non-zero, the pointer must be valid for that
/// many elements (reads for inputs, writes for `out`) for the whole call, input
/// memory must be initialized and must not be written concurrently, and no other
/// thread may access `out` during the call. Null is accepted only with length 0.
/// Misalignment and overlap between `out` and an input are detected and rejected.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_advance(
    ids: *const u64,
    n: usize,
    bodies: *const f64,
    nb: usize,
    hz: u32,
    sidestep: u8,
    land: *const u8,
    nl: usize,
    water: *const u8,
    nw: usize,
    width: usize,
    height: usize,
    out: *mut f64,
    no: usize,
) -> i32 {
    guard(|| {
        let is = or_err!(span_of::<u64>(ids as usize, n));
        let bs = or_err!(span_of::<f64>(bodies as usize, nb));
        let ls = or_err!(span_of::<u8>(land as usize, nl));
        let ws = or_err!(span_of::<u8>(water as usize, nw));
        let os = or_err!(span_of::<f64>(out as usize, no));
        if os.overlaps(is) || os.overlaps(bs) || os.overlaps(ls) || os.overlaps(ws) {
            return AOES_ERR;
        }
        // SAFETY: forwarded from this function's contract for each input buffer.
        let ids = or_err!(unsafe { input(ids, n) });
        // SAFETY: as above.
        let bodies = or_err!(unsafe { input(bodies, nb) });
        // SAFETY: as above.
        let land = or_err!(unsafe { input(land, nl) });
        // SAFETY: as above.
        let water = or_err!(unsafe { input(water, nw) });
        let buf = or_err!(advance_core(ids, bodies, hz, sidestep, land, water, width, height, no));
        // SAFETY: `out` passed `span_of` for `no == buf.len()` doubles, is
        // writable by contract, and is disjoint from every borrowed input.
        unsafe { write_out(out, &buf) };
        1
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ptr::{null, null_mut};

    const SENTINEL: f64 = 777.0;

    // Thin wrappers: every slice is a live, initialized Rust buffer of the
    // stated length, which satisfies the C API contract.

    fn vis(watches: &[f64], points: &[f64], seats: usize, out: &mut [u8]) -> i32 {
        // SAFETY: all pointers come from live slices with matching lengths.
        unsafe {
            aoes_visible(
                watches.as_ptr(),
                watches.len(),
                points.as_ptr(),
                points.len(),
                seats,
                out.as_mut_ptr(),
                out.len(),
            )
        }
    }

    fn st(mask: &[u8], w: usize, h: usize, a: [f64; 2], b: [f64; 2]) -> i32 {
        // SAFETY: `mask` is a live slice of `mask.len()` bytes.
        unsafe { aoes_straight(mask.as_ptr(), mask.len(), w, h, a[0], a[1], b[0], b[1]) }
    }

    #[allow(clippy::too_many_arguments)]
    fn rt(mask: &[u8], w: usize, h: usize, a: [f64; 2], b: [f64; 2], r: f64, facing: i32, out: &mut [f64]) -> i32 {
        // SAFETY: both pointers come from live, disjoint slices.
        unsafe {
            aoes_route(
                mask.as_ptr(),
                mask.len(),
                w,
                h,
                a[0],
                a[1],
                b[0],
                b[1],
                r,
                facing,
                out.as_mut_ptr(),
                out.len(),
            )
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn adv(
        ids: &[u64],
        bodies: &[f64],
        hz: u32,
        sidestep: u8,
        land: &[u8],
        water: &[u8],
        w: usize,
        h: usize,
        out: &mut [f64],
    ) -> i32 {
        // SAFETY: all pointers come from live, disjoint slices.
        unsafe {
            aoes_advance(
                ids.as_ptr(),
                ids.len(),
                bodies.as_ptr(),
                bodies.len(),
                hz,
                sidestep,
                land.as_ptr(),
                land.len(),
                water.as_ptr(),
                water.len(),
                w,
                h,
                out.as_mut_ptr(),
                out.len(),
            )
        }
    }

    fn mask(rows: &[&str]) -> (Vec<u8>, usize, usize) {
        let h = rows.len();
        let w = rows[0].len();
        let cells = rows.iter().flat_map(|r| r.bytes()).map(|b| u8::from(b == b'.')).collect();
        (cells, w, h)
    }

    /// A pointer one byte past an 8-aligned address: never 8-aligned, never dereferenced.
    fn misaligned<T>(backing: &mut [u64]) -> *mut T {
        (backing.as_mut_ptr() as *mut u8).wrapping_add(1) as *mut T
    }

    #[test]
    fn build_text_is_stable_and_names_the_sources() {
        let first = aoes_build();
        assert!(!first.is_null());
        assert_eq!(first, aoes_build());
        // SAFETY: a non-null result is a NUL-terminated string that is never freed.
        let text = unsafe { std::ffi::CStr::from_ptr(first) }.to_str().unwrap();
        assert!(text.starts_with(concat!("crate=", env!("CARGO_PKG_VERSION"), " profile=")));
        assert!(text.ends_with(&format!(" source={SOURCE_ID:016x}")), "{text}");
    }

    #[test]
    fn version_is_one() {
        assert_eq!(aoes_version(), 1);
    }

    #[test]
    fn span_rejects_null_misaligned_oversized_and_wrapping() {
        assert_eq!(span_of::<f64>(0, 0), Some(Span { start: 0, end: 0 }));
        assert_eq!(span_of::<f64>(0, 1), None);
        assert_eq!(span_of::<f64>(12, 1), None);
        assert_eq!(span_of::<f64>(16, 2), Some(Span { start: 16, end: 32 }));
        assert_eq!(span_of::<f64>(8, usize::MAX / 4), None);
        assert_eq!(span_of::<f64>(8, (isize::MAX as usize) / 8 + 1), None);
        assert_eq!(span_of::<u8>(usize::MAX - 3, 8), None);
        let a = Span { start: 16, end: 32 };
        assert!(a.overlaps(Span { start: 31, end: 40 }));
        assert!(!a.overlaps(Span { start: 32, end: 40 }));
        assert!(!a.overlaps(Span { start: 20, end: 20 }));
    }

    #[test]
    fn guard_turns_panic_into_error() {
        assert_eq!(guard(|| 5), 5);
        assert_eq!(guard(|| panic!("intentional test panic")), AOES_ERR);
    }

    #[test]
    fn visible_is_seat_major_and_matches_kernel() {
        let watches = [0.0, 0.0, 0.0, 1.0, 1.0, 5.0, 5.0, 1.0];
        let points = [0.0, 0.0, 5.0, 5.0, 0.5, 0.5, 10.0, 10.0];
        let mut out = [7u8; 8];
        assert_eq!(vis(&watches, &points, 2, &mut out), 1);
        assert_eq!(out, [1, 0, 1, 0, 0, 1, 0, 0]);
        let mut expect = [9u8; 8];
        assert!(sight::visible(&watches, &points, 2, &mut expect));
        assert_eq!(out, expect);
        // A third seat with no observers sees nothing.
        let mut out3 = [7u8; 12];
        assert_eq!(vis(&watches, &points, 3, &mut out3), 1);
        assert_eq!(&out3[8..], &[0, 0, 0, 0]);
    }

    #[test]
    fn visible_accepts_empty_arrays_with_null_pointers() {
        // SAFETY: every length is zero, so no pointer is dereferenced.
        let r = unsafe { aoes_visible(null(), 0, null(), 0, 3, null_mut(), 0) };
        assert_eq!(r, 1);
        // Points but zero seats: output size is 0.
        let points = [1.0, 2.0];
        // SAFETY: `points` is live; other lengths are zero.
        let r = unsafe { aoes_visible(null(), 0, points.as_ptr(), 2, 0, null_mut(), 0) };
        assert_eq!(r, 1);
    }

    #[test]
    fn visible_rejects_bad_input_and_leaves_output_untouched() {
        let watches = [0.0, 0.0, 0.0, 1.0];
        let points = [0.0, 0.0];
        let mut out = [7u8; 1];
        // Length not a multiple of the stride.
        assert_eq!(vis(&watches[..3], &points, 1, &mut out), AOES_ERR);
        assert_eq!(vis(&watches, &points[..1], 1, &mut []), AOES_ERR);
        // Output length must be exact.
        assert_eq!(vis(&watches, &points, 1, &mut [7u8; 2]), AOES_ERR);
        assert_eq!(vis(&watches, &points, 2, &mut out), AOES_ERR);
        // Seat index out of range, fractional, NaN coordinate, negative radius.
        assert_eq!(vis(&[1.0, 0.0, 0.0, 1.0], &points, 1, &mut out), AOES_ERR);
        assert_eq!(vis(&[0.5, 0.0, 0.0, 1.0], &points, 1, &mut out), AOES_ERR);
        assert_eq!(vis(&watches, &[f64::NAN, 0.0], 1, &mut out), AOES_ERR);
        assert_eq!(vis(&[0.0, 0.0, 0.0, -1.0], &points, 1, &mut out), AOES_ERR);
        assert_eq!(out, [7]);
        // seats * points overflows.
        let four = [0.0, 0.0, 1.0, 1.0];
        // SAFETY: `four` is a live 4-element slice; `out` is null with length 0.
        let r = unsafe { aoes_visible(null(), 0, four.as_ptr(), 4, usize::MAX, null_mut(), 0) };
        assert_eq!(r, AOES_ERR);
        // Null with a non-zero length.
        // SAFETY: the null pointer is rejected before any access.
        let r = unsafe { aoes_visible(null(), 4, points.as_ptr(), 2, 1, out.as_mut_ptr(), 1) };
        assert_eq!(r, AOES_ERR);
        // SAFETY: as above, for the output pointer.
        let r = unsafe { aoes_visible(watches.as_ptr(), 4, points.as_ptr(), 2, 1, null_mut(), 1) };
        assert_eq!(r, AOES_ERR);
    }

    #[test]
    fn visible_rejects_misaligned_and_overlapping_buffers() {
        let watches = [0.0, 0.0, 0.0, 1.0];
        let points = [0.0, 0.0];
        let mut out = [7u8; 1];
        let mut backing = [0u64; 4];
        let bad: *mut f64 = misaligned(&mut backing);
        // SAFETY: the misaligned pointer is rejected before any access.
        let r = unsafe { aoes_visible(bad, 4, points.as_ptr(), 2, 1, out.as_mut_ptr(), 1) };
        assert_eq!(r, AOES_ERR);
        // SAFETY: as above.
        let r = unsafe { aoes_visible(watches.as_ptr(), 4, bad, 2, 1, out.as_mut_ptr(), 1) };
        assert_eq!(r, AOES_ERR);
        // Output aliasing the watch buffer.
        let mut shared = [0.0, 0.0, 0.0, 1.0];
        let p = shared.as_mut_ptr();
        // SAFETY: overlap is rejected before any access through either pointer.
        let r = unsafe { aoes_visible(p, 4, points.as_ptr(), 2, 1, p as *mut u8, 1) };
        assert_eq!(r, AOES_ERR);
        assert_eq!(shared, [0.0, 0.0, 0.0, 1.0]);
        assert_eq!(out, [7]);
    }

    #[test]
    fn straight_results_and_bounds() {
        let (open, w, h) = mask(&["...", "...", "..."]);
        assert_eq!(st(&open, w, h, [0.5, 0.5], [2.5, 2.5]), 1);
        assert_eq!(st(&open, w, h, [0.2, 0.3], [0.8, 0.7]), 1);
        let (wall, w, h) = mask(&["...", ".#.", "..."]);
        assert_eq!(st(&wall, w, h, [0.5, 0.5], [2.5, 2.5]), 0);
        assert_eq!(st(&wall, w, h, [0.5, 0.5], [2.5, 0.5]), 1);
        // No corner cutting.
        let (maze, w, h) = mask(&[".#..", "#...", "...~"]);
        assert_eq!(st(&maze, w, h, [0.5, 0.5], [1.5, 1.5]), 0);
        // Endpoints outside the map are blocked, not errors.
        assert_eq!(st(&open, 3, 3, [0.5, 0.5], [3.5, 0.5]), 0);
        assert_eq!(st(&open, 3, 3, [-0.5, 0.5], [1.5, 0.5]), 0);
        assert_eq!(st(&open, 3, 3, [0.5, 0.5], [0.5, 3.0]), 0);
        // Agrees with the kernel.
        assert_eq!(
            st(&wall, 3, 3, [0.1, 2.9], [2.9, 0.1]),
            i32::from(routing::straight(&wall, 3, 3, [0.1, 2.9], [2.9, 0.1]))
        );
    }

    #[test]
    fn straight_rejects_bad_arguments() {
        let (open, w, h) = mask(&["...", "...", "..."]);
        assert_eq!(st(&open[..8], w, h, [0.5, 0.5], [1.5, 0.5]), AOES_ERR);
        assert_eq!(st(&[], 0, 0, [0.5, 0.5], [1.5, 0.5]), AOES_ERR);
        assert_eq!(st(&open, 9, 1, [0.5, 0.5], [1.5, 0.5]), 1);
        assert_eq!(st(&open, usize::MAX, 2, [0.5, 0.5], [1.5, 0.5]), AOES_ERR);
        assert_eq!(st(&open, w, h, [f64::NAN, 0.5], [1.5, 0.5]), AOES_ERR);
        assert_eq!(st(&open, w, h, [0.5, 0.5], [f64::INFINITY, 0.5]), AOES_ERR);
        let mut two = open.clone();
        two[4] = 2;
        assert_eq!(st(&two, w, h, [0.5, 0.5], [1.5, 0.5]), AOES_ERR);
        // SAFETY: the null pointer with a non-zero length is rejected before access.
        let r = unsafe { aoes_straight(null(), 9, 3, 3, 0.5, 0.5, 1.5, 0.5) };
        assert_eq!(r, AOES_ERR);
        // SAFETY: zero length; the empty map is then rejected.
        let r = unsafe { aoes_straight(null(), 0, 0, 0, 0.5, 0.5, 1.5, 0.5) };
        assert_eq!(r, AOES_ERR);
    }

    #[test]
    fn route_writes_interleaved_points() {
        let (one_side, w, h) = mask(&[".#", ".."]);
        let mut out = [SENTINEL; 8];
        assert_eq!(rt(&one_side, w, h, [0.5, 0.5], [1.5, 1.5], 0.0, 1, &mut out), 3);
        assert_eq!(&out[..6], &[0.5, 1.5, 1.5, 1.5, 1.5, 1.5]);
        assert_eq!(&out[6..], &[SENTINEL, SENTINEL]);
        // Exact capacity works; one double short is -2 and writes nothing.
        let mut exact = [SENTINEL; 6];
        assert_eq!(rt(&one_side, w, h, [0.5, 0.5], [1.5, 1.5], 0.0, 1, &mut exact), 3);
        let mut short = [SENTINEL; 5];
        assert_eq!(rt(&one_side, w, h, [0.5, 0.5], [1.5, 1.5], 0.0, 1, &mut short), AOES_ERR_SPACE);
        assert_eq!(short, [SENTINEL; 5]);
        // SAFETY: zero-length output with a null pointer.
        let r = unsafe { aoes_route(one_side.as_ptr(), 4, 2, 2, 0.5, 0.5, 1.5, 1.5, 0.0, 1, null_mut(), 0) };
        assert_eq!(r, AOES_ERR_SPACE);
    }

    #[test]
    fn route_matches_kernel_on_larger_maps_and_both_facings() {
        let rows = [
            "..........",
            "..####....",
            ".....#....",
            ".###.#.##.",
            "...#......",
            ".#.####.#.",
            ".#........",
        ];
        let (cells, w, h) = mask(&rows);
        let cases = [
            ([0.5, 0.5], [9.5, 6.5], 0.0),
            ([9.2, 0.7], [0.3, 6.1], 0.0),
            ([4.5, 4.5], [4.5, 2.5], 0.6),
            ([0.5, 6.5], [12.0, 3.0], 3.5),
        ];
        for &(a, b, r) in &cases {
            for &facing in &[1, -1] {
                let expect = routing::route(&cells, w, h, a, b, r, facing);
                let mut out = vec![SENTINEL; 2 * (w * h + 1)];
                let n = rt(&cells, w, h, a, b, r, facing, &mut out);
                assert_eq!(n as usize, expect.len(), "{a:?} -> {b:?} r={r} facing={facing}");
                for (i, p) in expect.iter().enumerate() {
                    assert_eq!(out[2 * i], p[0]);
                    assert_eq!(out[2 * i + 1], p[1]);
                }
                assert!(out[2 * expect.len()..].iter().all(|&v| v == SENTINEL));
            }
        }
    }

    #[test]
    fn route_no_path_and_off_map_target() {
        let (maze, w, h) = mask(&[".#..", "#...", "...~"]);
        let mut out = [SENTINEL; 32];
        assert_eq!(rt(&maze, w, h, [0.5, 0.5], [1.5, 1.5], 0.0, 1, &mut out), 0);
        assert_eq!(out, [SENTINEL; 32]);
        // SAFETY: zero-length output with a null pointer; no path means nothing to write.
        let r = unsafe { aoes_route(maze.as_ptr(), 12, 4, 3, 0.5, 0.5, 1.5, 1.5, 0.0, 1, null_mut(), 0) };
        assert_eq!(r, 0);
        let (open, w, h) = mask(&["...", "...", "..."]);
        assert_eq!(rt(&open, w, h, [0.5, 0.5], [5.0, 0.5], 0.0, 1, &mut out), 0);
        let n = rt(&open, w, h, [0.5, 0.5], [5.0, 0.5], 3.0, 1, &mut out);
        let expect = routing::route(&open, w, h, [0.5, 0.5], [5.0, 0.5], 3.0, 1);
        assert!(n > 0);
        assert_eq!(n as usize, expect.len());
        assert_eq!(out[2 * (expect.len() - 1)], expect[expect.len() - 1][0]);
    }

    #[test]
    fn route_rejects_bad_arguments() {
        let (open, w, h) = mask(&["...", "...", "..."]);
        let mut out = [SENTINEL; 20];
        let a = [0.5, 0.5];
        let b = [2.5, 2.5];
        assert_eq!(rt(&open, w, h, a, b, 0.0, 0, &mut out), AOES_ERR);
        assert_eq!(rt(&open, w, h, a, b, 0.0, 2, &mut out), AOES_ERR);
        assert_eq!(rt(&open, w, h, a, b, -0.1, 1, &mut out), AOES_ERR);
        assert_eq!(rt(&open, w, h, a, b, f64::NAN, 1, &mut out), AOES_ERR);
        assert_eq!(rt(&open, w, h, a, [f64::INFINITY, 0.5], 1.0, 1, &mut out), AOES_ERR);
        assert_eq!(rt(&open, w, h, [3.0, 0.5], b, 0.0, 1, &mut out), AOES_ERR);
        assert_eq!(rt(&open, w, h, [-0.1, 0.5], b, 0.0, 1, &mut out), AOES_ERR);
        assert_eq!(rt(&open[..8], w, h, a, b, 0.0, 1, &mut out), AOES_ERR);
        assert_eq!(rt(&open, 0, 0, a, b, 0.0, 1, &mut out), AOES_ERR);
        let mut bad = open.clone();
        bad[0] = 255;
        assert_eq!(rt(&bad, w, h, a, b, 0.0, 1, &mut out), AOES_ERR);
        assert_eq!(out, [SENTINEL; 20]);
        // Null output with a non-zero length, misaligned output, overlap with the mask.
        // SAFETY: each bad pointer is rejected before any access.
        let r = unsafe { aoes_route(open.as_ptr(), 9, 3, 3, 0.5, 0.5, 2.5, 2.5, 0.0, 1, null_mut(), 4) };
        assert_eq!(r, AOES_ERR);
        let mut backing = [0u64; 4];
        let mis: *mut f64 = misaligned(&mut backing);
        // SAFETY: as above.
        let r = unsafe { aoes_route(open.as_ptr(), 9, 3, 3, 0.5, 0.5, 2.5, 2.5, 0.0, 1, mis, 2) };
        assert_eq!(r, AOES_ERR);
        let mut shared = [1u64; 4];
        let base = shared.as_mut_ptr();
        // SAFETY: as above; the mask and output share bytes.
        let r = unsafe {
            aoes_route(base as *const u8, 9, 3, 3, 0.5, 0.5, 2.5, 2.5, 0.0, 1, base as *mut f64, 4)
        };
        assert_eq!(r, AOES_ERR);
        assert_eq!(shared, [1u64; 4]);
    }

    #[allow(clippy::too_many_arguments)]
    fn reference_advance(ids: &[u64], bodies: &[f64], hz: u32, sidestep: bool, land: &[u8], water: &[u8], w: usize, h: usize) -> Vec<f64> {
        let mut out = vec![0.0; ids.len() * 5];
        let ok = motion::advance(ids, bodies, hz, sidestep, &mut out, |m, a, b| {
            routing::straight(if m == 0 { land } else { water }, w, h, a, b)
        });
        assert!(ok);
        out
    }

    #[test]
    fn advance_matches_kernel_with_rust_clearance() {
        let (land, w, h) = mask(&["........", "........", "........", "........"]);
        let water = vec![0u8; w * h];
        let ids = [3u64, 8, 11];
        let bodies = [
            2.5, 1.5, 3.0, 1.5, 0.4, 1.0, 1.0, 1.0, 0.0, //
            3.4, 1.5, 2.9, 1.5, 0.4, 1.0, -1.0, 1.0, 0.0, //
            6.0, 2.0, 6.0, 2.0, 0.3, 1.0, 0.0, 0.0, 0.0,
        ];
        for &side in &[0u8, 1] {
            let mut out = [SENTINEL; 15];
            assert_eq!(adv(&ids, &bodies, 4, side, &land, &water, w, h, &mut out), 1);
            let expect = reference_advance(&ids, &bodies, 4, side == 1, &land, &water, w, h);
            assert_eq!(out.to_vec(), expect);
            // Stationary unit keeps its position and zero sidestep columns.
            assert_eq!(&out[10..], &[6.0, 2.0, 0.0, 0.0, 0.0]);
            // Deterministic across calls.
            let mut again = [0.0; 15];
            assert_eq!(adv(&ids, &bodies, 4, side, &land, &water, w, h, &mut again), 1);
            assert_eq!(out, again);
        }
    }

    #[test]
    fn advance_uses_the_mask_of_each_units_medium() {
        // Column 3 is blocked on land but open on water.
        let (land, w, h) = mask(&["...#....", "...#....", "...#...."]);
        let water = vec![1u8; w * h];
        let land_unit = [2.5, 1.5, 3.1, 1.5, 0.2, 1.0, 1.0, 1.0, 0.0];
        let water_unit = [2.5, 1.5, 3.1, 1.5, 0.2, 1.0, 1.0, 1.0, 1.0];
        let mut out = [SENTINEL; 5];
        assert_eq!(adv(&[1], &land_unit, 1, 1, &land, &water, w, h, &mut out), 1);
        // Quantization needs a clear line; on blocked land the raw proposal stays.
        assert_eq!(out[0], 3.1);
        assert_eq!(out.to_vec(), reference_advance(&[1], &land_unit, 1, true, &land, &water, w, h));
        assert_eq!(adv(&[1], &water_unit, 1, 1, &land, &water, w, h, &mut out), 1);
        assert_ne!(out[0], 3.1);
        assert!((out[0] - 3.1).abs() < 1e-8);
        assert_eq!(out.to_vec(), reference_advance(&[1], &water_unit, 1, true, &land, &water, w, h));
    }

    #[test]
    fn advance_accepts_no_units() {
        let land = [1u8];
        let water = [0u8];
        // SAFETY: masks are live 1-byte slices; every other length is zero.
        let r = unsafe {
            aoes_advance(null(), 0, null(), 0, 4, 1, land.as_ptr(), 1, water.as_ptr(), 1, 1, 1, null_mut(), 0)
        };
        assert_eq!(r, 1);
    }

    #[test]
    fn advance_rejects_bad_input_and_leaves_output_untouched() {
        let (land, w, h) = mask(&["....", "...."]);
        let water = vec![0u8; w * h];
        let ids = [1u64, 2];
        let bodies = [
            0.5, 0.5, 1.0, 0.5, 0.3, 1.0, 1.0, 1.0, 0.0, //
            2.5, 1.5, 2.5, 1.5, 0.3, 1.0, 0.0, 0.0, 0.0,
        ];
        let mut out = [SENTINEL; 10];
        assert_eq!(adv(&ids, &bodies, 4, 2, &land, &water, w, h, &mut out), AOES_ERR);
        assert_eq!(adv(&ids, &bodies, 0, 1, &land, &water, w, h, &mut out), AOES_ERR);
        assert_eq!(adv(&ids, &bodies[..17], 4, 1, &land, &water, w, h, &mut out), AOES_ERR);
        assert_eq!(adv(&ids, &bodies, 4, 1, &land, &water, w, h, &mut out[..9]), AOES_ERR);
        assert_eq!(adv(&ids, &bodies, 4, 1, &land, &water[..7], w, h, &mut out), AOES_ERR);
        assert_eq!(adv(&ids, &bodies, 4, 1, &land, &water, w, 0, &mut out), AOES_ERR);
        assert_eq!(adv(&ids, &bodies, 4, 1, &land, &water, usize::MAX, 2, &mut out), AOES_ERR);
        let mut bad_land = land.clone();
        bad_land[1] = 3;
        assert_eq!(adv(&ids, &bodies, 4, 1, &bad_land, &water, w, h, &mut out), AOES_ERR);
        assert_eq!(adv(&[1, 1], &bodies, 4, 1, &land, &water, w, h, &mut out), AOES_ERR);
        let mut bad = bodies;
        bad[8] = 2.0; // medium
        assert_eq!(adv(&ids, &bad, 4, 1, &land, &water, w, h, &mut out), AOES_ERR);
        let mut bad = bodies;
        bad[0] = f64::NAN;
        assert_eq!(adv(&ids, &bad, 4, 1, &land, &water, w, h, &mut out), AOES_ERR);
        let mut bad = bodies;
        bad[6] = 0.5; // facing
        assert_eq!(adv(&ids, &bad, 4, 1, &land, &water, w, h, &mut out), AOES_ERR);
        assert_eq!(out, [SENTINEL; 10]);
    }

    #[test]
    fn advance_rejects_null_misaligned_and_overlapping_buffers() {
        let land = [1u8; 4];
        let water = [0u8; 4];
        let ids = [1u64];
        let mut body = [0.5, 0.5, 1.0, 0.5, 0.3, 1.0, 1.0, 1.0, 0.0, 0.0];
        let mut out = [SENTINEL; 5];
        let o = out.as_mut_ptr();
        // SAFETY: every call below passes one bad pointer that is rejected before
        // any access; the other pointers come from live slices.
        unsafe {
            assert_eq!(
                aoes_advance(null(), 1, body.as_ptr(), 9, 4, 1, land.as_ptr(), 4, water.as_ptr(), 4, 2, 2, o, 5),
                AOES_ERR
            );
            assert_eq!(
                aoes_advance(ids.as_ptr(), 1, null(), 9, 4, 1, land.as_ptr(), 4, water.as_ptr(), 4, 2, 2, o, 5),
                AOES_ERR
            );
            assert_eq!(
                aoes_advance(ids.as_ptr(), 1, body.as_ptr(), 9, 4, 1, null(), 4, water.as_ptr(), 4, 2, 2, o, 5),
                AOES_ERR
            );
            assert_eq!(
                aoes_advance(ids.as_ptr(), 1, body.as_ptr(), 9, 4, 1, land.as_ptr(), 4, water.as_ptr(), 4, 2, 2, null_mut(), 5),
                AOES_ERR
            );
            let mut backing = [0u64; 4];
            let mis_ids: *mut u64 = misaligned(&mut backing);
            assert_eq!(
                aoes_advance(mis_ids, 1, body.as_ptr(), 9, 4, 1, land.as_ptr(), 4, water.as_ptr(), 4, 2, 2, o, 5),
                AOES_ERR
            );
            let mut backing2 = [0u64; 8];
            let mis_out: *mut f64 = misaligned(&mut backing2);
            assert_eq!(
                aoes_advance(ids.as_ptr(), 1, body.as_ptr(), 9, 4, 1, land.as_ptr(), 4, water.as_ptr(), 4, 2, 2, mis_out, 5),
                AOES_ERR
            );
        }
        assert_eq!(out, [SENTINEL; 5]);
        // Output overlapping the body table (shifted by one element).
        let base = body.as_mut_ptr();
        // SAFETY: the overlap is rejected before any access through either pointer.
        let r = unsafe {
            aoes_advance(
                ids.as_ptr(),
                1,
                base as *const f64,
                9,
                4,
                1,
                land.as_ptr(),
                4,
                water.as_ptr(),
                4,
                2,
                2,
                base.wrapping_add(5),
                5,
            )
        };
        assert_eq!(r, AOES_ERR);
        assert_eq!(body[..9], [0.5, 0.5, 1.0, 0.5, 0.3, 1.0, 1.0, 1.0, 0.0]);
        // Output overlapping the land mask.
        let mut mask_and_out = [0u64; 5];
        let m = mask_and_out.as_mut_ptr();
        // SAFETY: as above.
        let r = unsafe {
            aoes_advance(ids.as_ptr(), 1, body.as_ptr(), 9, 4, 1, m as *const u8, 4, water.as_ptr(), 4, 2, 2, m as *mut f64, 5)
        };
        assert_eq!(r, AOES_ERR);
    }
}
