//! Deterministic multi-seat line-of-sight batch visibility kernel.
//!
//! This standalone Rust 2021 module accelerates per-tick multi-seat sight queries
//! matching the squared-distance visibility rule of `sim/world.py::_refresh`:
//! a query point `(px, py)` is visible to seat `s` if and only if at least one
//! observer `(s, ox, oy, r)` belonging to seat `s` satisfies
//! `(px - ox) * (px - ox) + (py - oy) * (py - oy) <= r * r` in IEEE-754 `f64`
//! arithmetic.
//!
//! # Guarantees
//! - Pure safe Rust using only the standard library (no `unsafe`, no external
//!   crates, no global mutable state, no syscalls).
//! - Stateless across ticks: caller buffers are never retained.
//! - Memory usage is strictly `O(W)` where `W = watches.len() / 4`, independent
//!   of coordinate span, radius magnitude, or empty seats.
//! - Small workloads use a fast linear path with seat bounding-box rejection;
//!   larger workloads deduplicate coincident observers and build a compact,
//!   iterative, radius-aware BVH per active seat with exact `f64` distance
//!   pruning.

use std::cmp::Ordering;

/// Below or equal to this number of observers per seat, a direct linear scan
/// (with seat-level bounding-box rejection) avoids tree-construction overhead.
const SMALL_LINEAR_THRESHOLD: usize = 16;

/// Below or equal to this number of query points, a direct linear scan is
/// faster than constructing a spatial index.
const SMALL_POINT_THRESHOLD: usize = 8;

/// Maximum number of observers stored in a single BVH leaf.
const LEAF_SIZE: usize = 8;

/// Batch multi-seat visibility query.
///
/// # Inputs
/// - `watches`: flat slice of `[seat_index, x, y, radius]` quadruples.
///   - `watches.len()` must be a multiple of 4.
///   - Each `seat_index` must be a finite integer value in `0..seats`.
///   - Each `x`, `y`, and `radius` must be finite, with `radius >= 0.0`.
/// - `points`: flat slice of alternating `[x, y]` query coordinates.
///   - `points.len()` must be a multiple of 2.
///   - All coordinates must be finite.
/// - `seats`: number of logical seats (`0..seats`).
/// - `out`: caller-supplied output buffer of exact length `seats * (points.len() / 2)`.
///   Entry `out[seat_index * point_count + point_index]` is overwritten with
///   `1` if visible and `0` otherwise. The caller does not need to zero `out`
///   prior to calling this function.
///
/// # Return Value
/// Returns `true` when all inputs are valid and `out` has been populated.
/// Returns `false` on any dimension mismatch, integer overflow in
/// `seats * point_count`, out-of-range or non-integer `seat_index`, negative
/// radius, or non-finite (`NaN` / `±inf`) coordinate or radius; in that case
/// `out` is left unmodified.
pub fn visible(watches: &[f64], points: &[f64], seats: usize, out: &mut [u8]) -> bool {
    if watches.len() % 4 != 0 || points.len() % 2 != 0 {
        return false;
    }

    let point_count = points.len() / 2;
    let expected_out = match seats.checked_mul(point_count) {
        Some(len) => len,
        None => return false,
    };
    if out.len() != expected_out {
        return false;
    }

    for &coord in points {
        if !coord.is_finite() {
            return false;
        }
    }

    if point_count == 0 {
        for chunk in watches.chunks_exact(4) {
            if parse_seat(chunk[0], seats).is_none()
                || !chunk[1].is_finite()
                || !chunk[2].is_finite()
                || !chunk[3].is_finite()
                || chunk[3] < 0.0
            {
                return false;
            }
        }
        return true;
    }

    if watches.is_empty() {
        out.fill(0);
        return true;
    }

    let mut grouped = Vec::with_capacity(watches.len() / 4);
    for chunk in watches.chunks_exact(4) {
        let seat = match parse_seat(chunk[0], seats) {
            Some(idx) => idx,
            None => return false,
        };
        let raw_x = chunk[1];
        let raw_y = chunk[2];
        let raw_r = chunk[3];
        if !raw_x.is_finite() || !raw_y.is_finite() || !raw_r.is_finite() || raw_r < 0.0 {
            return false;
        }
        let x = if raw_x == 0.0 { 0.0 } else { raw_x };
        let y = if raw_y == 0.0 { 0.0 } else { raw_y };
        let r = if raw_r == 0.0 { 0.0 } else { raw_r };
        grouped.push(SeatWatch {
            seat,
            x,
            y,
            r2: r * r,
        });
    }

    out.fill(0);
    grouped.sort_unstable_by_key(|w| w.seat);

    let mut seat_watches: Vec<Watch> = Vec::new();
    let mut nodes: Vec<BvhNode> = Vec::new();
    let mut build_stack: Vec<BuildTask> = Vec::new();
    let mut query_stack: Vec<usize> = Vec::new();

    let mut cursor = 0usize;
    while cursor < grouped.len() {
        let seat = grouped[cursor].seat;
        let mut end = cursor + 1;
        while end < grouped.len() && grouped[end].seat == seat {
            end += 1;
        }

        let seat_start = seat * point_count;
        let seat_out = &mut out[seat_start..seat_start + point_count];

        let mut covers_all = false;
        seat_watches.clear();
        for item in &grouped[cursor..end] {
            if !item.r2.is_finite() {
                // In IEEE-754 f64, for finite coordinates `dx*dx + dy*dy` is
                // in `[0.0, +inf]` (never NaN), so `<= +inf` is always true.
                covers_all = true;
                break;
            }
            seat_watches.push(Watch {
                x: item.x,
                y: item.y,
                r2: item.r2,
            });
        }

        if covers_all {
            seat_out.fill(1);
        } else if seat_watches.len() <= SMALL_LINEAR_THRESHOLD
            || point_count <= SMALL_POINT_THRESHOLD
        {
            query_linear(&seat_watches, points, seat_out);
        } else {
            let dedup_len = dedup_watches(&mut seat_watches);
            seat_watches.truncate(dedup_len);
            if dedup_len <= SMALL_LINEAR_THRESHOLD {
                query_linear(&seat_watches, points, seat_out);
            } else {
                build_bvh(&mut seat_watches, &mut nodes, &mut build_stack);
                for (slot, pt) in seat_out.iter_mut().zip(points.chunks_exact(2)) {
                    if query_bvh(&nodes, &seat_watches, pt[0], pt[1], &mut query_stack) {
                        *slot = 1;
                    }
                }
            }
        }

        cursor = end;
    }

    true
}

#[derive(Clone, Copy)]
struct SeatWatch {
    seat: usize,
    x: f64,
    y: f64,
    r2: f64,
}

#[derive(Clone, Copy)]
struct Watch {
    x: f64,
    y: f64,
    r2: f64,
}

#[derive(Clone, Copy)]
struct Bounds {
    min_x: f64,
    max_x: f64,
    min_y: f64,
    max_y: f64,
    min_r2: f64,
    max_r2: f64,
    min_pos_r2: f64,
}

impl Bounds {
    #[inline]
    fn empty() -> Self {
        Self {
            min_x: f64::INFINITY,
            max_x: f64::NEG_INFINITY,
            min_y: f64::INFINITY,
            max_y: f64::NEG_INFINITY,
            min_r2: f64::INFINITY,
            max_r2: 0.0,
            min_pos_r2: f64::INFINITY,
        }
    }

    #[inline]
    fn include(&mut self, w: &Watch) {
        if w.x < self.min_x {
            self.min_x = w.x;
        }
        if w.x > self.max_x {
            self.max_x = w.x;
        }
        if w.y < self.min_y {
            self.min_y = w.y;
        }
        if w.y > self.max_y {
            self.max_y = w.y;
        }
        if w.r2 < self.min_r2 {
            self.min_r2 = w.r2;
        }
        if w.r2 > self.max_r2 {
            self.max_r2 = w.r2;
        }
        if w.r2 > 0.0 && w.r2 < self.min_pos_r2 {
            self.min_pos_r2 = w.r2;
        }
    }

    fn from_slice(watches: &[Watch]) -> Self {
        let mut bounds = Self::empty();
        for w in watches {
            bounds.include(w);
        }
        bounds
    }
}

#[derive(Clone, Copy)]
struct BvhNode {
    c_min_x: f64,
    c_max_x: f64,
    c_min_y: f64,
    c_max_y: f64,
    max_r2: f64,
    first: usize,
    count: usize,
}

impl BvhNode {
    #[inline]
    fn empty() -> Self {
        Self {
            c_min_x: 0.0,
            c_max_x: 0.0,
            c_min_y: 0.0,
            c_max_y: 0.0,
            max_r2: 0.0,
            first: 0,
            count: 0,
        }
    }
}

#[derive(Clone, Copy)]
struct BuildTask {
    node_idx: usize,
    start: usize,
    end: usize,
}

/// Validates and converts an `f64` seat index into `0..seats` without
/// lossy rounding or saturating casts.
#[inline]
fn parse_seat(raw: f64, seats: usize) -> Option<usize> {
    if !raw.is_finite() || raw < 0.0 || raw.fract() != 0.0 {
        return None;
    }
    // On 64-bit, `usize::MAX as f64 == 2^64`, and every finite integer f64
    // strictly below `2^64` fits exactly in `usize`. On 32-bit,
    // `usize::MAX as f64 == 2^32 - 1` is exact, and no valid index `< seats`
    // can equal `usize::MAX`.
    if raw >= usize::MAX as f64 {
        return None;
    }
    let idx = raw as usize;
    if idx < seats {
        Some(idx)
    } else {
        None
    }
}

/// Total ordering for finite `f64` values (with `-0.0` already normalized).
#[inline]
fn cmp_f64(a: f64, b: f64) -> Ordering {
    if a < b {
        Ordering::Less
    } else if a > b {
        Ordering::Greater
    } else {
        Ordering::Equal
    }
}

/// Overflow-safe half-span `(max_v - min_v) * 0.5` for finite coordinates.
#[inline]
fn safe_half_span(min_v: f64, max_v: f64) -> f64 {
    let diff = max_v - min_v;
    if diff.is_finite() {
        diff * 0.5
    } else {
        max_v * 0.5 - min_v * 0.5
    }
}

/// Collapses observers with identical `(x, y)` coordinates, keeping the largest
/// squared radius for each position. Preserves visibility bit-for-bit.
fn dedup_watches(watches: &mut [Watch]) -> usize {
    if watches.len() <= 1 {
        return watches.len();
    }
    watches.sort_unstable_by(|a, b| cmp_f64(a.x, b.x).then_with(|| cmp_f64(a.y, b.y)));
    let mut write = 0usize;
    for read in 1..watches.len() {
        if watches[read].x == watches[write].x && watches[read].y == watches[write].y {
            if watches[read].r2 > watches[write].r2 {
                watches[write].r2 = watches[read].r2;
            }
        } else {
            write += 1;
            watches[write] = watches[read];
        }
    }
    write + 1
}

/// Exact squared distance from `(px, py)` to the center AABB of a node.
///
/// By monotonicity of IEEE-754 arithmetic, for every observer `(ox, oy)` inside
/// `[c_min_x, c_max_x] x [c_min_y, c_max_y]`,
/// `node_min_dist2(node, px, py) <= (px - ox)*(px - ox) + (py - oy)*(py - oy)`,
/// including subnormal underflow and overflow to `+inf`.
#[inline]
fn node_min_dist2(node: &BvhNode, px: f64, py: f64) -> f64 {
    let dx = if px < node.c_min_x {
        node.c_min_x - px
    } else if px > node.c_max_x {
        px - node.c_max_x
    } else {
        0.0
    };
    let dy = if py < node.c_min_y {
        node.c_min_y - py
    } else if py > node.c_max_y {
        py - node.c_max_y
    } else {
        0.0
    };
    dx * dx + dy * dy
}

fn query_linear(watches: &[Watch], points: &[f64], seat_out: &mut [u8]) {
    let use_bbox = watches.len() > 2;
    let mut min_x = f64::INFINITY;
    let mut max_x = f64::NEG_INFINITY;
    let mut min_y = f64::INFINITY;
    let mut max_y = f64::NEG_INFINITY;
    let mut max_r2 = 0.0_f64;

    if use_bbox {
        for w in watches {
            if w.x < min_x {
                min_x = w.x;
            }
            if w.x > max_x {
                max_x = w.x;
            }
            if w.y < min_y {
                min_y = w.y;
            }
            if w.y > max_y {
                max_y = w.y;
            }
            if w.r2 > max_r2 {
                max_r2 = w.r2;
            }
        }
    }

    for (slot, pt) in seat_out.iter_mut().zip(points.chunks_exact(2)) {
        let px = pt[0];
        let py = pt[1];
        if use_bbox {
            let bdx = if px < min_x {
                min_x - px
            } else if px > max_x {
                px - max_x
            } else {
                0.0
            };
            let bdy = if py < min_y {
                min_y - py
            } else if py > max_y {
                py - max_y
            } else {
                0.0
            };
            if bdx * bdx + bdy * bdy > max_r2 {
                continue;
            }
        }
        for w in watches {
            let dx = px - w.x;
            let dy = py - w.y;
            if dx * dx + dy * dy <= w.r2 {
                *slot = 1;
                break;
            }
        }
    }
}

#[inline]
fn box_weight(b: &Bounds, p_scale: f64) -> f64 {
    let ex = safe_half_span(b.min_x, b.max_x) / p_scale;
    let ey = safe_half_span(b.min_y, b.max_y) / p_scale;
    let r = b.max_r2.sqrt() / p_scale;
    let wx = ex + r;
    let wy = ey + r;
    wx * wy + 1e-6 * (wx + wy)
}

fn partition_spatial_median(slice: &mut [Watch], mid: usize, split_x: bool) {
    if split_x {
        slice.select_nth_unstable_by(mid, |a, b| cmp_f64(a.x, b.x));
    } else {
        slice.select_nth_unstable_by(mid, |a, b| cmp_f64(a.y, b.y));
    }
}

fn partition_by_r2(slice: &mut [Watch], threshold: f64) -> usize {
    let mut i = 0usize;
    let mut j = slice.len();
    while i < j {
        if slice[i].r2 <= threshold {
            i += 1;
        } else {
            j -= 1;
            slice.swap(i, j);
        }
    }
    i
}

/// Partitions `slice` into two non-empty sub-slices, choosing between a
/// balanced spatial median split and a radius-stratifying split via a
/// scale-invariant surface-area heuristic when radii vary widely.
fn choose_split(slice: &mut [Watch], bounds: &Bounds) -> usize {
    let n = slice.len();
    let mid = n / 2;

    let diff_x = bounds.max_x - bounds.min_x;
    let diff_y = bounds.max_y - bounds.min_y;
    let split_x = if diff_x.is_finite() && diff_y.is_finite() {
        diff_x >= diff_y
    } else {
        (bounds.max_x * 0.5 - bounds.min_x * 0.5) >= (bounds.max_y * 0.5 - bounds.min_y * 0.5)
    };

    let has_pos_spread =
        bounds.min_pos_r2.is_finite() && bounds.max_r2 * 0.0625 > bounds.min_pos_r2;
    let has_zero_mix = bounds.min_r2 == 0.0 && bounds.max_r2 > 0.0;

    if !has_pos_spread && !has_zero_mix {
        partition_spatial_median(slice, mid, split_x);
        return mid;
    }

    let p_ex = safe_half_span(bounds.min_x, bounds.max_x);
    let p_ey = safe_half_span(bounds.min_y, bounds.max_y);
    let p_r = bounds.max_r2.sqrt();
    let p_scale = p_ex.max(p_ey).max(p_r);
    if p_scale == 0.0 {
        partition_spatial_median(slice, mid, split_x);
        return mid;
    }

    let r_threshold = if has_pos_spread {
        bounds.min_pos_r2.sqrt() * bounds.max_r2.sqrt()
    } else {
        0.0
    };

    let mut r_left_bounds = Bounds::empty();
    let mut r_right_bounds = Bounds::empty();
    let mut r_left_count = 0usize;
    let mut r_right_count = 0usize;
    for w in slice.iter() {
        if w.r2 <= r_threshold {
            r_left_bounds.include(w);
            r_left_count += 1;
        } else {
            r_right_bounds.include(w);
            r_right_count += 1;
        }
    }

    partition_spatial_median(slice, mid, split_x);

    if r_left_count == 0 || r_right_count == 0 {
        return mid;
    }

    let s_left_bounds = Bounds::from_slice(&slice[..mid]);
    let s_right_bounds = Bounds::from_slice(&slice[mid..]);
    let cost_spatial = (mid as f64) * box_weight(&s_left_bounds, p_scale)
        + ((n - mid) as f64) * box_weight(&s_right_bounds, p_scale);
    let cost_radius = (r_left_count as f64) * box_weight(&r_left_bounds, p_scale)
        + (r_right_count as f64) * box_weight(&r_right_bounds, p_scale);

    if cost_radius < cost_spatial * 0.9 {
        let split = partition_by_r2(slice, r_threshold);
        if split > 0 && split < n {
            return split;
        }
    }

    mid
}

fn build_bvh(watches: &mut [Watch], nodes: &mut Vec<BvhNode>, build_stack: &mut Vec<BuildTask>) {
    nodes.clear();
    build_stack.clear();
    if watches.is_empty() {
        return;
    }

    nodes.push(BvhNode::empty());
    build_stack.push(BuildTask {
        node_idx: 0,
        start: 0,
        end: watches.len(),
    });

    while let Some(task) = build_stack.pop() {
        let slice = &mut watches[task.start..task.end];
        let n = slice.len();
        let bounds = Bounds::from_slice(slice);

        if n <= LEAF_SIZE {
            nodes[task.node_idx] = BvhNode {
                c_min_x: bounds.min_x,
                c_max_x: bounds.max_x,
                c_min_y: bounds.min_y,
                c_max_y: bounds.max_y,
                max_r2: bounds.max_r2,
                first: task.start,
                count: n,
            };
            continue;
        }

        let split_offset = choose_split(slice, &bounds);
        let left_idx = nodes.len();
        nodes.push(BvhNode::empty());
        nodes.push(BvhNode::empty());

        nodes[task.node_idx] = BvhNode {
            c_min_x: bounds.min_x,
            c_max_x: bounds.max_x,
            c_min_y: bounds.min_y,
            c_max_y: bounds.max_y,
            max_r2: bounds.max_r2,
            first: left_idx,
            count: 0,
        };

        let mid_abs = task.start + split_offset;
        build_stack.push(BuildTask {
            node_idx: left_idx + 1,
            start: mid_abs,
            end: task.end,
        });
        build_stack.push(BuildTask {
            node_idx: left_idx,
            start: task.start,
            end: mid_abs,
        });
    }
}

fn query_bvh(
    nodes: &[BvhNode],
    watches: &[Watch],
    px: f64,
    py: f64,
    stack: &mut Vec<usize>,
) -> bool {
    if nodes.is_empty() {
        return false;
    }
    let root = &nodes[0];
    if node_min_dist2(root, px, py) > root.max_r2 {
        return false;
    }

    stack.clear();
    stack.push(0);
    while let Some(idx) = stack.pop() {
        let node = &nodes[idx];
        if node.count > 0 {
            let slice = &watches[node.first..node.first + node.count];
            for w in slice {
                let dx = px - w.x;
                let dy = py - w.y;
                if dx * dx + dy * dy <= w.r2 {
                    return true;
                }
            }
        } else {
            let left_idx = node.first;
            let right_idx = left_idx + 1;
            let left = &nodes[left_idx];
            let right = &nodes[right_idx];
            let d_left = node_min_dist2(left, px, py);
            let d_right = node_min_dist2(right, px, py);
            let hit_left = d_left <= left.max_r2;
            let hit_right = d_right <= right.max_r2;

            match (hit_left, hit_right) {
                (true, true) => {
                    let left_first = if d_left != d_right {
                        d_left < d_right
                    } else {
                        left.max_r2 >= right.max_r2
                    };
                    if left_first {
                        stack.push(right_idx);
                        stack.push(left_idx);
                    } else {
                        stack.push(left_idx);
                        stack.push(right_idx);
                    }
                }
                (true, false) => stack.push(left_idx),
                (false, true) => stack.push(right_idx),
                (false, false) => {}
            }
        }
    }

    false
}

#[cfg(test)]
mod tests {
    use super::visible;

    /// Deterministic PRNG (SplitMix64) for reproducible offline tests.
    struct Rng {
        state: u64,
    }

    impl Rng {
        fn new(seed: u64) -> Self {
            Self { state: seed }
        }

        fn next_u64(&mut self) -> u64 {
            self.state = self.state.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.state;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }

        /// Uniform in `[0.0, 1.0)`.
        fn next_f64(&mut self) -> f64 {
            ((self.next_u64() >> 11) as f64) * (1.0 / ((1u64 << 53) as f64))
        }

        fn range(&mut self, lo: f64, hi: f64) -> f64 {
            lo + (hi - lo) * self.next_f64()
        }

        fn usize(&mut self, bound: usize) -> usize {
            (self.next_u64() as usize) % bound
        }
    }

    /// Naive `O(W * P)` squared-distance reference oracle.
    fn naive_visible(watches: &[f64], points: &[f64], seats: usize) -> Vec<u8> {
        let point_count = points.len() / 2;
        let mut out = vec![0u8; seats * point_count];
        for w in watches.chunks_exact(4) {
            let seat = w[0] as usize;
            let ox = w[1];
            let oy = w[2];
            let r2 = w[3] * w[3];
            let base = seat * point_count;
            for (p_idx, pt) in points.chunks_exact(2).enumerate() {
                let dx = pt[0] - ox;
                let dy = pt[1] - oy;
                if dx * dx + dy * dy <= r2 {
                    out[base + p_idx] = 1;
                }
            }
        }
        out
    }

    fn assert_matches_naive(watches: &[f64], points: &[f64], seats: usize) {
        let point_count = points.len() / 2;
        let expected = naive_visible(watches, points, seats);
        // Pre-fill with non-zero garbage to verify `visible` never assumes zeroed memory.
        let mut out = vec![0xA5u8; seats * point_count];
        assert!(visible(watches, points, seats, &mut out));
        assert_eq!(out, expected);
    }

    #[test]
    fn empty_and_zero_cases() {
        let mut empty: Vec<u8> = Vec::new();
        assert!(visible(&[], &[], 0, &mut empty));
        assert!(visible(&[], &[], 4, &mut empty));
        assert!(visible(&[], &[1.0, 2.0, -3.0, 4.0], 0, &mut empty));
        // Huge seat count with zero query points must succeed in O(1) memory.
        assert!(visible(&[0.0, 1.0, 2.0, 3.0], &[], 1_000_000_000, &mut empty));
        assert!(visible(&[], &[], usize::MAX, &mut empty));

        // No watches, non-empty points: output must be cleared to all 0.
        let mut out = vec![7u8; 6];
        assert!(visible(&[], &[0.0, 0.0, 5.0, 5.0, -2.0, 3.0], 2, &mut out));
        assert_eq!(out, vec![0, 0, 0, 0, 0, 0]);
    }

    #[test]
    fn exact_boundary_and_zero_radius() {
        let watches = [
            0.0, 0.0, 0.0, 5.0, // 3-4-5 exact circle
            0.0, -10.0, -20.0, 0.0, // zero radius
            1.0, 0.0, 0.0, -0.0, // negative-zero radius
        ];
        let points = [
            3.0, 4.0, // dist2 == 25 == r2 -> visible to seat 0
            3.0, 4.000_000_000_001, // dist2 > 25 -> hidden
            5.0, 0.0, // on axis boundary -> visible to seat 0
            -10.0, -20.0, // exact zero-radius match -> visible to seat 0
            -10.0, -20.0 + 1e-12, // outside zero-radius -> hidden
            0.0, 0.0, // visible to both seat 0 and seat 1
            -0.0, -0.0, // negative-zero query point
        ];
        assert_matches_naive(&watches, &points, 2);
    }

    #[test]
    fn negative_coordinates_and_quadrants() {
        let mut rng = Rng::new(0x1234_5678_9abc_def0);
        let seats = 3;
        let mut watches = Vec::new();
        for _ in 0..120 {
            let s = rng.usize(seats) as f64;
            let x = rng.range(-500.0, -0.5);
            let y = rng.range(-500.0, 500.0);
            let r = rng.range(0.0, 35.0);
            watches.extend_from_slice(&[s, x, y, r]);
        }
        let mut points = Vec::new();
        for _ in 0..300 {
            points.push(rng.range(-550.0, 50.0));
            points.push(rng.range(-550.0, 550.0));
        }
        assert_matches_naive(&watches, &points, seats);
    }

    #[test]
    fn huge_radii_and_mixed_scales() {
        let mut rng = Rng::new(0xdead_beef_cafe_babe);
        let seats = 4;
        let mut watches = Vec::new();
        // Many small-radius watches mixed with a few huge-radius watches and zero-radius watches.
        for i in 0..200 {
            let seat = (i % 3) as f64; // seat 3 intentionally left empty
            let x = rng.range(-1000.0, 1000.0);
            let y = rng.range(-1000.0, 1000.0);
            let r = if i % 40 == 0 {
                1.0e9
            } else if i % 17 == 0 {
                0.0
            } else if i % 7 == 0 {
                150.0
            } else {
                rng.range(1.0, 12.0)
            };
            watches.extend_from_slice(&[seat, x, y, r]);
        }
        let mut points = Vec::new();
        for _ in 0..250 {
            points.push(rng.range(-1.5e9, 1.5e9));
            points.push(rng.range(-1.5e9, 1.5e9));
        }
        // Include near-origin points as well.
        for _ in 0..100 {
            points.push(rng.range(-1000.0, 1000.0));
            points.push(rng.range(-1000.0, 1000.0));
        }
        assert_matches_naive(&watches, &points, seats);
    }

    #[test]
    fn heavy_overlap_and_clusters() {
        let mut rng = Rng::new(0x5555_aaaa_1111_9999);
        let mut watches = Vec::new();
        // 150 coincident watches at the same coordinate with varied radii.
        for i in 0..150 {
            watches.extend_from_slice(&[0.0, 10.0, 10.0, (i % 9) as f64]);
        }
        // 150 tightly jittered watches in `[9.9, 10.1]^2` with radius 5.0.
        for _ in 0..150 {
            let x = rng.range(9.9, 10.1);
            let y = rng.range(9.9, 10.1);
            watches.extend_from_slice(&[1.0, x, y, 5.0]);
        }
        // Query points include AABB corners outside the circles (e.g. `(14.0, 14.0)`).
        let mut points = vec![
            10.0, 10.0, 14.0, 14.0, 18.0, 10.0, 18.0001, 10.0, 6.0, 6.0, 13.5, 13.5,
        ];
        for _ in 0..120 {
            points.push(rng.range(0.0, 20.0));
            points.push(rng.range(0.0, 20.0));
        }
        assert_matches_naive(&watches, &points, 2);
    }

    #[test]
    fn uneven_multi_seat_and_asymmetric() {
        let mut rng = Rng::new(0x0bad_f00d_0000_0001);
        let seats = 8;
        // Seat 0: 0 watches, seat 1: 1 watch, seat 2: 5 watches, seat 3: 300 watches,
        // seat 4: 0 watches, seat 5: 18 watches, seat 6: 60 watches, seat 7: 2 watches.
        let counts = [0usize, 1, 5, 300, 0, 18, 60, 2];
        let mut watches = Vec::new();
        for (seat, &count) in counts.iter().enumerate() {
            for _ in 0..count {
                watches.extend_from_slice(&[
                    seat as f64,
                    rng.range(-200.0, 200.0),
                    rng.range(-200.0, 200.0),
                    rng.range(2.0, 15.0),
                ]);
            }
        }
        let mut points = Vec::new();
        for _ in 0..400 {
            points.push(rng.range(-220.0, 220.0));
            points.push(rng.range(-220.0, 220.0));
        }
        assert_matches_naive(&watches, &points, seats);
    }

    #[test]
    fn ieee754_rounding_subnormal_and_overflow_edges() {
        // Case 1: `ox = -1.0, r = 2^53, px = 2^53`:
        // `fl(px - ox) == 2^53 <= r`, even though `fl(ox + r) == 2^53 - 1 < px`.
        // Include > 16 watches and > 8 points so the BVH path is exercised.
        let big_int = (1u64 << 53) as f64;
        let mut watches = vec![0.0, -1.0, 0.0, big_int];
        for i in 1..=25 {
            watches.extend_from_slice(&[0.0, (i as f64) * 100.0, 0.0, 10.0]);
        }
        let points = [
            big_int,
            0.0,
            big_int + 2.0,
            0.0,
            -big_int - 2.0,
            0.0,
            0.0,
            0.0,
            100.0,
            0.0,
            200.0,
            5.0,
            -50.0,
            50.0,
            big_int,
            big_int,
            -big_int,
            0.0,
            1.0e20,
            0.0,
        ];
        assert_matches_naive(&watches, &points, 1);

        // Case 2: Subnormal underflow where `dx*dx == 0.0 <= 0.0` despite `px != ox`.
        let mut sub_watches = vec![0.0, 0.0, 0.0, 1.0e-200];
        for i in 1..=25 {
            sub_watches.extend_from_slice(&[0.0, i as f64, 0.0, 0.0]);
        }
        let sub_points = [
            1.0e-170, 0.0, // squares to 0.0 -> visible
            1.0e-150, 0.0, // squares to 1e-300 > 0.0 -> hidden
            0.0, 0.0, 1.0, 0.0, 2.0, 1.0e-170, 3.0, 1.0e-150, -1.0e-170, -1.0e-170, 5.0, 0.0,
            10.0, 0.0, 25.0, 0.0,
        ];
        assert_matches_naive(&sub_watches, &sub_points, 1);

        // Case 3: Overflow in `r * r` (`1e200^2 == +inf`), `dx = px - ox`, and `dx*dx + dy*dy`.
        let mut ovf_watches = vec![
            0.0, 0.0, 0.0, 1.0e200, // r2 == +inf -> covers every finite point
            1.0, -1.0e308, 0.0, 10.0, // dx overflows to +inf for positive huge px
            2.0, 1.0e154, 1.0e154, 1.0e154, // dx^2 + dy^2 overflows to +inf > r^2 (1e308)
        ];
        // Add extra watches on seats 1 and 2 to exercise the BVH path under extreme coordinates.
        for i in 1..=20 {
            ovf_watches.extend_from_slice(&[1.0, -1.0e308, i as f64, 10.0]);
            ovf_watches.extend_from_slice(&[2.0, 1.0e154, 1.0e154 - (i as f64), 1.0e154]);
        }
        let ovf_points = [
            1.0e250, 0.0, // visible to seat 0 only
            1.0e308, 0.0, // visible to seat 0 only
            -1.0e308, 0.0, // visible to seat 0 and seat 1
            0.0, 0.0, // visible to seat 0 only (seat 2 sum overflows)
            1.0e154, 0.0, // dx=0, dy=-1e154 -> dy^2 == r^2 -> visible to seat 0 and seat 2
            -1.0e308, 10.0, // visible to seat 0 and seat 1
            1.0e154, 1.0e154, // visible to seat 0 and seat 2
            -1.0e154, -1.0e154, // visible to seat 0 only
            0.0, 1.0e308, // visible to seat 0 only
            0.0, -1.0e308, // visible to seat 0 only
        ];
        assert_matches_naive(&ovf_watches, &ovf_points, 3);
    }

    #[test]
    fn random_fuzz_small_medium_large() {
        let mut rng = Rng::new(0xfeed_face_0123_4567);
        for &(seats, watch_count, point_count) in &[
            (1, 1, 1),
            (2, 6, 4),
            (2, 16, 16),
            (3, 40, 60),
            (5, 180, 220),
            (8, 450, 500),
        ] {
            let mut watches = Vec::with_capacity(watch_count * 4);
            for _ in 0..watch_count {
                watches.extend_from_slice(&[
                    rng.usize(seats) as f64,
                    rng.range(-120.0, 120.0),
                    rng.range(-120.0, 120.0),
                    rng.range(0.0, 18.0),
                ]);
            }
            let mut points = Vec::with_capacity(point_count * 2);
            for _ in 0..point_count {
                points.push(rng.range(-140.0, 140.0));
                points.push(rng.range(-140.0, 140.0));
            }
            assert_matches_naive(&watches, &points, seats);
        }
    }

    #[test]
    fn buffer_reuse_across_ticks_is_stateless() {
        let mut out = vec![0xFFu8; 4];
        let p1 = [0.0, 0.0, 100.0, 100.0];
        let w1 = [0.0, 0.0, 0.0, 5.0, 1.0, 100.0, 100.0, 5.0];
        assert!(visible(&w1, &p1, 2, &mut out));
        assert_eq!(out, vec![1, 0, 0, 1]);

        // Next tick with flipped visibility reuses the exact same `out` buffer.
        let w2 = [0.0, 100.0, 100.0, 5.0];
        assert!(visible(&w2, &p1, 2, &mut out));
        assert_eq!(out, vec![0, 1, 0, 0]);
    }

    #[test]
    fn invalid_inputs_return_false_without_mutating_out() {
        let sentinel = vec![42u8; 4];

        // Bad watches length.
        let mut out = sentinel.clone();
        assert!(!visible(&[0.0, 1.0, 2.0], &[0.0, 0.0, 1.0, 1.0], 2, &mut out));
        assert_eq!(out, sentinel);

        // Bad points length.
        let mut out = sentinel.clone();
        assert!(!visible(&[], &[0.0, 0.0, 1.0], 2, &mut out));
        assert_eq!(out, sentinel);

        // Bad output length.
        let mut out = vec![42u8; 3];
        assert!(!visible(&[], &[0.0, 0.0, 1.0, 1.0], 2, &mut out));
        assert_eq!(out, vec![42u8; 3]);

        // Output length multiplication overflow (`seats * point_count`).
        let mut empty: Vec<u8> = Vec::new();
        assert!(!visible(&[], &[0.0, 0.0, 1.0, 1.0], usize::MAX, &mut empty));

        // Seat index out of range, negative, fractional, huge, or seats == 0.
        let bad_seats = [
            -1.0,
            0.5,
            2.0,
            f64::NAN,
            f64::INFINITY,
            f64::NEG_INFINITY,
            1.0e20,
            usize::MAX as f64,
        ];
        for &bad_seat in &bad_seats {
            let mut out = sentinel.clone();
            assert!(!visible(
                &[bad_seat, 0.0, 0.0, 5.0],
                &[0.0, 0.0, 1.0, 1.0],
                2,
                &mut out
            ));
            assert_eq!(out, sentinel);
        }
        assert!(!visible(&[0.0, 0.0, 0.0, 1.0], &[], 0, &mut empty));
        assert!(!visible(&[1.0e20, 0.0, 0.0, 1.0], &[], usize::MAX, &mut empty));

        // Negative radius and non-finite watch values.
        let bad_watches: [&[f64]; 7] = [
            &[0.0, 0.0, 0.0, -0.001],
            &[0.0, 0.0, 0.0, f64::NAN],
            &[0.0, 0.0, 0.0, f64::INFINITY],
            &[0.0, 0.0, 0.0, f64::NEG_INFINITY],
            &[0.0, f64::NAN, 0.0, 5.0],
            &[0.0, 0.0, f64::INFINITY, 5.0],
            &[0.0, f64::NEG_INFINITY, 0.0, 5.0],
        ];
        for &w in &bad_watches {
            let mut out = sentinel.clone();
            assert!(!visible(w, &[0.0, 0.0, 1.0, 1.0], 2, &mut out));
            assert_eq!(out, sentinel);
        }

        // Non-finite point coordinates (both with watches and without watches).
        let bad_points: [&[f64]; 4] = [
            &[f64::NAN, 0.0, 1.0, 1.0],
            &[0.0, f64::INFINITY, 1.0, 1.0],
            &[0.0, 0.0, f64::NEG_INFINITY, 1.0],
            &[0.0, 0.0, 1.0, f64::NAN],
        ];
        for &p in &bad_points {
            let mut out = sentinel.clone();
            assert!(!visible(&[0.0, 0.0, 0.0, 5.0], p, 2, &mut out));
            assert_eq!(out, sentinel);
            assert!(!visible(&[], p, 2, &mut out));
            assert_eq!(out, sentinel);
        }

        // Non-finite watch values must still be rejected when points is empty.
        assert!(!visible(&[0.0, f64::NAN, 0.0, 5.0], &[], 2, &mut empty));
        assert!(!visible(&[0.0, 0.0, 0.0, -1.0], &[], 2, &mut empty));
    }

    #[test]
    fn geometric_radius_progression_stays_bounded_and_exact() {
        let mut watches = Vec::new();
        let mut r = 1.0_f64;
        for i in 0..80 {
            watches.extend_from_slice(&[0.0, (i as f64) * 3.0, -(i as f64) * 2.0, r]);
            r *= 2.0;
        }
        let mut points = Vec::new();
        let mut coord = 1.0_f64;
        for _ in 0..80 {
            points.push(coord);
            points.push(-coord);
            coord *= 2.0;
        }
        assert_matches_naive(&watches, &points, 1);
    }
}
