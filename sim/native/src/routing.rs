//! Continuous-position supercover line-of-sight checks and deterministic A* routing.
//!
//! This standalone Rust 2021 module ports `Grid.straight` and `Grid.route` from
//! `sim/map.py` onto a pre-flattened passability mask (`1` = passable, `0` = blocked)
//! with all static terrain, shallow/water layers, and dynamic obstacles already folded
//! into `cells`.
//!
//! # Guarantees
//! - Pure safe Rust (`std` only, no `unsafe`, no external crates, no syscalls, no
//!   global mutable state).
//! - Preserves Python's priority-queue tie-break order `(f, g, x * facing, y)`,
//!   neighbor traversal order (`CARDINAL + DIAGONAL`), diagonal step cost constant
//!   (`1.41421356237`), short-reach interior clamping (`[x + 1e-6, x + 0.999999]`),
//!   `around` precheck (`radius + 0.708`), no-corner-cutting rule, `1e-12` straight
//!   corner tolerance, and same-cell start/end semantics.
//! - Rounds every distance like Python's `math.hypot` (`numeric::hypot2`), so reach
//!   tests and queue ties agree to the last bit.
//! - Uses flat `Vec` buffers instead of per-step hash maps, checks multiplications,
//!   finite numbers, and fallible allocations, and returns `false` / empty `Vec` on
//!   any invalid input without panicking.

use std::cmp::Ordering;
use std::collections::BinaryHeap;
use std::mem;

use crate::numeric::hypot2;

// Deliberately the truncated literal used by `sim/map.py` (`1.41421356237`),
// not `std::f64::consts::SQRT_2`: the exact cost decides A* ties, so changing
// it would change which of several equal-length paths is returned.
#[allow(clippy::approx_constant)]
const DIAG_COST: f64 = 1.41421356237;
const AROUND_MARGIN: f64 = 0.708;
const STRAIGHT_TOL: f64 = 1e-12;
const TILE_MIN: f64 = 0.000001;
const TILE_MAX: f64 = 0.999999;
const NO_PARENT: usize = usize::MAX;

/// Matches `CARDINAL + DIAGONAL` in `sim/map.py`.
const DIRECTIONS: [(i64, i64, f64); 8] = [
    (1, 0, 1.0),
    (0, 1, 1.0),
    (-1, 0, 1.0),
    (0, -1, 1.0),
    (1, 1, DIAG_COST),
    (-1, 1, DIAG_COST),
    (-1, -1, DIAG_COST),
    (1, -1, DIAG_COST),
];

#[derive(Clone, Copy, Debug)]
struct Node {
    f: f64,
    g: f64,
    oriented_x: i64,
    x: usize,
    y: usize,
}

impl PartialEq for Node {
    fn eq(&self, other: &Self) -> bool {
        self.cmp(other) == Ordering::Equal
    }
}

impl Eq for Node {}

impl Ord for Node {
    fn cmp(&self, other: &Self) -> Ordering {
        // Reverse ordering so `BinaryHeap` (max-heap) pops the smallest
        // `(f, g, x * facing, y)` tuple first, matching Python's `heapq`.
        other
            .f
            .total_cmp(&self.f)
            .then_with(|| other.g.total_cmp(&self.g))
            .then_with(|| other.oriented_x.cmp(&self.oriented_x))
            .then_with(|| other.y.cmp(&self.y))
    }
}

impl PartialOrd for Node {
    fn partial_cmp(&self, other: &Self) -> Option<Ordering> {
        Some(self.cmp(other))
    }
}

#[inline]
fn validate_grid(cells: &[u8], width: usize, height: usize) -> Option<usize> {
    if width == 0 || height == 0 {
        return None;
    }
    let len = width.checked_mul(height)?;
    if cells.len() != len {
        return None;
    }
    Some(len)
}

#[inline]
fn in_bounds(point: [f64; 2], width: usize, height: usize) -> Option<(usize, usize)> {
    if !point[0].is_finite() || !point[1].is_finite() {
        return None;
    }
    if point[0] < 0.0 || point[1] < 0.0 || point[0] >= width as f64 || point[1] >= height as f64 {
        return None;
    }
    let fx = point[0].floor();
    let fy = point[1].floor();
    if fx < 0.0 || fy < 0.0 {
        return None;
    }
    let ux = fx as usize;
    let uy = fy as usize;
    if ux < width && uy < height {
        Some((ux, uy))
    } else {
        None
    }
}

#[inline]
fn is_open(cells: &[u8], width: usize, height: usize, x: i64, y: i64) -> bool {
    if x < 0 || y < 0 {
        return false;
    }
    let ux = x as usize;
    let uy = y as usize;
    ux < width && uy < height && cells[uy * width + ux] == 1
}

/// Matches Python's `math.isclose(a, b, rel_tol=rel_tol, abs_tol=abs_tol)`.
#[inline]
fn is_close(a: f64, b: f64, rel_tol: f64, abs_tol: f64) -> bool {
    if a == b {
        return true;
    }
    if !a.is_finite() || !b.is_finite() {
        return false;
    }
    let diff = (a - b).abs();
    diff <= (rel_tol * a.abs()).max(rel_tol * b.abs()).max(abs_tol)
}

#[inline]
fn clamp_to_cell(x: usize, y: usize, target: [f64; 2]) -> [f64; 2] {
    let xf = x as f64;
    let yf = y as f64;
    let fx = target[0].max(xf + TILE_MIN).min(xf + TILE_MAX);
    let fy = target[1].max(yf + TILE_MIN).min(yf + TILE_MAX);
    [fx, fy]
}

fn clamp_axis_range(center: f64, radius: f64, limit: usize) -> (usize, usize) {
    let limit_f = limit as f64;
    let lo = (center - radius).floor();
    let hi = (center + radius).ceil();
    if lo.is_nan() || hi.is_nan() || hi <= 0.0 || lo >= limit_f {
        return (0, 0);
    }
    let start = if lo <= 0.0 {
        0
    } else {
        (lo as usize).min(limit)
    };
    let end = if hi >= limit_f {
        limit
    } else {
        (hi as usize).min(limit)
    };
    (start, end)
}

fn has_open_around(cells: &[u8], width: usize, height: usize, point: [f64; 2], radius: f64) -> bool {
    let (y_start, y_end) = clamp_axis_range(point[1], radius, height);
    let (x_start, x_end) = clamp_axis_range(point[0], radius, width);
    if y_start >= y_end || x_start >= x_end {
        return false;
    }
    for y in y_start..y_end {
        let row_offset = y * width;
        let dy = y as f64 + 0.5 - point[1];
        for x in x_start..x_end {
            if cells[row_offset + x] == 1 {
                let dx = x as f64 + 0.5 - point[0];
                if hypot2(dx, dy) <= radius {
                    return true;
                }
            }
        }
    }
    false
}

fn alloc_vec<T: Clone>(len: usize, value: T) -> Option<Vec<T>> {
    let byte_len = len.checked_mul(mem::size_of::<T>())?;
    if byte_len > isize::MAX as usize {
        return None;
    }
    let mut buf = Vec::new();
    buf.try_reserve_exact(len).ok()?;
    buf.resize(len, value);
    Some(buf)
}

/// Supercover straight-line passability check from continuous point `a` to `b`.
///
/// `cells` is a row-major `width * height` passability mask where `1` means passable
/// and `0` means blocked.
///
/// - Requires `a` to lie inside `[0, width) x [0, height)` with finite coordinates.
/// - Returns `false` for invalid dimensions, mismatched slice length, non-finite
///   coordinates, out-of-bounds `a` or `b`, any blocked entered cell, or any crossed
///   grid corner (within `1e-12` relative/absolute tolerance) whose adjacent side
///   cells are not both passable.
/// - Preserves Python's same-cell semantics: when `floor(a) == floor(b)` and `a` is
///   within the map, returns `true` without entering any new cell.
pub fn straight(cells: &[u8], width: usize, height: usize, a: [f64; 2], b: [f64; 2]) -> bool {
    if validate_grid(cells, width, height).is_none() {
        return false;
    }
    let (sx_u, sy_u) = match in_bounds(a, width, height) {
        Some(cell) => cell,
        None => return false,
    };
    let (ex_u, ey_u) = match in_bounds(b, width, height) {
        Some(cell) => cell,
        None => return false,
    };

    let mut x = sx_u as i64;
    let mut y = sy_u as i64;
    let ex = ex_u as i64;
    let ey = ey_u as i64;
    let dx = b[0] - a[0];
    let dy = b[1] - a[1];
    let sx: i64 = if dx >= 0.0 { 1 } else { -1 };
    let sy: i64 = if dy >= 0.0 { 1 } else { -1 };

    let step_x = ex_u.abs_diff(sx_u);
    let step_y = ey_u.abs_diff(sy_u);
    let max_steps = step_x.saturating_add(step_y);

    for _ in 0..max_steps {
        if x == ex && y == ey {
            break;
        }
        let vx = if x != ex {
            (((x + if sx > 0 { 1 } else { 0 }) as f64 - a[0]) * dy).abs()
        } else {
            f64::INFINITY
        };
        let vy = if y != ey {
            (((y + if sy > 0 { 1 } else { 0 }) as f64 - a[1]) * dx).abs()
        } else {
            f64::INFINITY
        };
        // Normalizing a diagonal by a fractional speed changes its final bits;
        // a route and an individual step must agree about corners.
        let corner = is_close(vx, vy, STRAIGHT_TOL, STRAIGHT_TOL);
        if corner
            && !(is_open(cells, width, height, x + sx, y)
                && is_open(cells, width, height, x, y + sy))
        {
            return false;
        }
        if corner || vx < vy {
            x += sx;
        }
        if corner || vy < vx {
            y += sy;
        }
        if !is_open(cells, width, height, x, y) {
            return false;
        }
    }

    x == ex && y == ey
}

/// Deterministic A* pathfinding from continuous point `a` to within `radius` of `b`.
///
/// `cells` is a row-major `width * height` passability mask (`1` = passable, `0` =
/// blocked). `a` must lie inside `[0, width) x [0, height)`. `b` may lie on a blocked
/// tile or outside the map as long as a passable cell can reach within `radius` of `b`.
/// `facing` must be `+1` or `-1` and mirrors x-axis tie-breaking for left/right
/// symmetry.
///
/// Returns a waypoint sequence matching `sim/map.py:Grid.route`, or an empty `Vec`
/// when no path exists or any input is invalid (non-finite numbers, negative `radius`,
/// invalid `facing`, out-of-bounds `a`, zero/overflowing dimensions, or slice mismatch).
pub fn route(
    cells: &[u8],
    width: usize,
    height: usize,
    a: [f64; 2],
    b: [f64; 2],
    radius: f64,
    facing: i32,
) -> Vec<[f64; 2]> {
    let len = match validate_grid(cells, width, height) {
        Some(n) => n,
        None => return Vec::new(),
    };
    if (facing != 1 && facing != -1) || !radius.is_finite() || radius < 0.0 {
        return Vec::new();
    }
    if !b[0].is_finite() || !b[1].is_finite() {
        return Vec::new();
    }
    let (sx, sy) = match in_bounds(a, width, height) {
        Some(cell) => cell,
        None => return Vec::new(),
    };

    let goal_cell = in_bounds(b, width, height);
    let end_open = match goal_cell {
        Some((ex, ey)) => cells[ey * width + ex] == 1,
        None => false,
    };
    if !end_open
        && (radius == 0.0 || !has_open_around(cells, width, height, b, radius + AROUND_MARGIN))
    {
        return Vec::new();
    }

    // Fast path equivalent to popping the initial node `(sx, sy)` from `frontier`,
    // avoiding grid-sized allocations when the start tile already satisfies the goal.
    let start_final = clamp_to_cell(sx, sy, b);
    let start_at_goal_cell = goal_cell == Some((sx, sy));
    if start_at_goal_cell || hypot2(b[0] - start_final[0], b[1] - start_final[1]) <= radius {
        if start_at_goal_cell {
            return vec![b];
        }
        if hypot2(b[0] - sx as f64 - 0.5, b[1] - sy as f64 - 0.5) > radius {
            return vec![start_final];
        }
        return vec![[sx as f64 + 0.5, sy as f64 + 0.5]];
    }

    let mut costs = match alloc_vec(len, f64::INFINITY) {
        Some(v) => v,
        None => return Vec::new(),
    };
    let mut via = match alloc_vec(len, NO_PARENT) {
        Some(v) => v,
        None => return Vec::new(),
    };

    let facing_i64 = i64::from(facing);
    let start_idx = sy * width + sx;
    costs[start_idx] = 0.0;

    let mut frontier = BinaryHeap::new();
    frontier.push(Node {
        f: 0.0,
        g: 0.0,
        oriented_x: (sx as i64) * facing_i64,
        x: sx,
        y: sy,
    });

    while let Some(node) = frontier.pop() {
        let x = node.x;
        let y = node.y;
        let score = node.g;
        let idx = y * width + x;
        if costs[idx] < score {
            continue;
        }

        // A short melee reach can extend into a free tile without touching its center.
        // Approach the nearest interior point on that tile.
        let final_pt = clamp_to_cell(x, y, b);
        let at_goal_cell = goal_cell == Some((x, y));
        if at_goal_cell || hypot2(b[0] - final_pt[0], b[1] - final_pt[1]) <= radius {
            let mut path = Vec::new();
            let mut cur = idx;
            while via[cur] != NO_PARENT {
                if path.len() >= len {
                    return Vec::new();
                }
                let cx = cur % width;
                let cy = cur / width;
                path.push([cx as f64 + 0.5, cy as f64 + 0.5]);
                cur = via[cur];
            }
            path.reverse();
            if at_goal_cell {
                path.push(b);
            } else if hypot2(b[0] - x as f64 - 0.5, b[1] - y as f64 - 0.5) > radius {
                path.push(final_pt);
            } else if path.is_empty() {
                // The center of our current tile is within reach, but the actor is
                // not necessarily there yet. An empty path would mean blocked.
                path.push([x as f64 + 0.5, y as f64 + 0.5]);
            }
            return path;
        }

        let xi = x as i64;
        let yi = y as i64;
        for &(dx, dy, step_cost) in &DIRECTIONS {
            let nx_i = xi + dx;
            let ny_i = yi + dy;
            if !is_open(cells, width, height, nx_i, ny_i) {
                continue;
            }
            if dx != 0
                && dy != 0
                && !(is_open(cells, width, height, xi + dx, yi)
                    && is_open(cells, width, height, xi, yi + dy))
            {
                continue;
            }
            let nx = nx_i as usize;
            let ny = ny_i as usize;
            let next_cost = score + step_cost;
            let n_idx = ny * width + nx;
            // `score` and `step_cost` are finite and non-negative, so this
            // matches the NaN-aware `!(next_cost > score)` it replaces.
            if next_cost <= score || next_cost >= costs[n_idx] {
                continue;
            }
            costs[n_idx] = next_cost;
            via[n_idx] = idx;
            let raw_h = hypot2(b[0] - nx as f64 - 0.5, b[1] - ny as f64 - 0.5) - radius;
            let h = if raw_h > 0.0 { raw_h } else { 0.0 };
            frontier.push(Node {
                f: next_cost + h,
                g: next_cost,
                oriented_x: nx_i * facing_i64,
                x: nx,
                y: ny,
            });
        }
    }

    Vec::new()
}

#[cfg(test)]
mod tests {
    use super::{route, straight, DIAG_COST};

    fn mask_from_rows(rows: &[&str], passable: u8) -> (Vec<u8>, usize, usize) {
        let height = rows.len();
        let width = rows[0].len();
        let mut cells = Vec::with_capacity(width * height);
        for row in rows {
            assert_eq!(row.len(), width);
            for b in row.bytes() {
                cells.push(u8::from(b == passable));
            }
        }
        (cells, width, height)
    }

    fn mirror_mask(cells: &[u8], width: usize, height: usize) -> Vec<u8> {
        let mut out = vec![0u8; width * height];
        for y in 0..height {
            for x in 0..width {
                out[y * width + (width - 1 - x)] = cells[y * width + x];
            }
        }
        out
    }

    fn assert_path_eq(actual: &[[f64; 2]], expected: &[[f64; 2]]) {
        assert_eq!(actual.len(), expected.len(), "path lengths differ: {actual:?} vs {expected:?}");
        for (i, (a, e)) in actual.iter().zip(expected.iter()).enumerate() {
            assert_eq!(a[0], e[0], "point {i} x differs: {actual:?} vs {expected:?}");
            assert_eq!(a[1], e[1], "point {i} y differs: {actual:?} vs {expected:?}");
        }
    }

    #[test]
    fn same_cell_semantics_for_straight_and_route() {
        let (open, w, h) = mask_from_rows(&["...", "...", "..."], b'.');
        assert!(straight(&open, w, h, [0.2, 0.3], [0.8, 0.7]));
        assert!(straight(&open, w, h, [0.5, 0.5], [0.5, 0.5]));
        assert_path_eq(&route(&open, w, h, [0.2, 0.3], [0.8, 0.7], 0.0, 1), &[[0.8, 0.7]]);
        assert_path_eq(&route(&open, w, h, [0.5, 0.5], [0.5, 0.5], 0.0, 1), &[[0.5, 0.5]]);
        assert_path_eq(&route(&open, w, h, [0.2, 0.3], [0.8, 0.7], 2.0, 1), &[[0.8, 0.7]]);

        // Blocked start/end cell: straight does not enter a new cell, route respects around precheck.
        let (blk_corner, w, h) = mask_from_rows(&["#..", "...", "..."], b'.');
        assert!(straight(&blk_corner, w, h, [0.2, 0.3], [0.8, 0.7]));
        assert!(route(&blk_corner, w, h, [0.2, 0.3], [0.8, 0.7], 0.0, 1).is_empty());
        assert_path_eq(
            &route(&blk_corner, w, h, [0.2, 0.3], [0.8, 0.7], 1.0, 1),
            &[[0.8, 0.7]],
        );
        // Stepping out of a blocked start tile into an open neighbor is allowed.
        assert!(straight(&blk_corner, w, h, [0.5, 0.5], [1.5, 0.5]));
        assert_path_eq(
            &route(&blk_corner, w, h, [0.5, 0.5], [1.5, 0.5], 0.0, 1),
            &[[1.5, 0.5], [1.5, 0.5]],
        );

        let (all_blocked, w, h) = mask_from_rows(&["###", "###", "###"], b'.');
        assert!(straight(&all_blocked, w, h, [0.2, 0.3], [0.8, 0.7]));
        assert!(route(&all_blocked, w, h, [0.2, 0.3], [0.8, 0.7], 1.0, 1).is_empty());
    }

    #[test]
    fn no_corner_cutting_and_straight_tolerance_regression() {
        // Exact case from sim/tests/test_economy.py:test_coast_and_no_corner_cutting.
        let (maze, w, h) = mask_from_rows(&[".#..", "#...", "...~"], b'.');
        assert!(!straight(&maze, w, h, [0.5, 0.5], [1.5, 1.5]));
        assert!(route(&maze, w, h, [0.5, 0.5], [1.5, 1.5], 0.0, 1).is_empty());

        // Single blocked side cell still forbids diagonal corner cut.
        let (one_side, w, h) = mask_from_rows(&[".#", ".."], b'.');
        assert!(!straight(&one_side, w, h, [0.5, 0.5], [1.5, 1.5]));
        assert_path_eq(
            &route(&one_side, w, h, [0.5, 0.5], [1.5, 1.5], 0.0, 1),
            &[[0.5, 1.5], [1.5, 1.5], [1.5, 1.5]],
        );

        // Regression from sim/tests/test_navigation.py:test_build_diagonal_past_town_center.
        let (w, h) = (64usize, 36usize);
        let mut cells = vec![1u8; w * h];
        for y in 13..17 {
            for x in 50..54 {
                cells[y * w + x] = 0;
            }
        }
        let a = [50.5, 17.5];
        let b = [49.41421356237309, 16.414213562373096];
        assert!(!straight(&cells, w, h, a, b));
        assert_path_eq(
            &route(&cells, w, h, a, b, 0.0, 1),
            &[[49.5, 17.5], [49.5, 16.5], b],
        );

        // Tolerance boundary around 1e-12 next to blocked (1, 1).
        let (g4, w, h) = mask_from_rows(&["....", ".#..", "....", "...."], b'.');
        assert!(!straight(&g4, w, h, [0.5, 1.5], [1.5, 0.5]));
        assert!(!straight(&g4, w, h, [1.5, 0.5], [0.5, 1.5]));
        assert!(!straight(&g4, w, h, [0.5, 1.5], [1.5, 0.5 - 1e-13]));
        assert!(straight(&g4, w, h, [0.5, 1.5], [1.5, 0.5 - 1e-9]));
        assert!(!straight(&g4, w, h, [0.5, 1.5], [1.5, 0.5 + 1e-9]));

        // Exact integer grid lines forward and reverse.
        assert!(straight(&g4, w, h, [0.0, 2.0], [3.0, 2.0]));
        assert!(straight(&g4, w, h, [3.0, 2.0], [0.0, 2.0]));
        assert!(!straight(&g4, w, h, [0.0, 1.0], [3.0, 1.0]));
        assert!(straight(&g4, w, h, [2.0, 0.0], [2.0, 3.0]));
        assert!(straight(&g4, w, h, [2.0, 3.0], [2.0, 0.0]));
        assert!(!straight(&g4, w, h, [1.0, 0.0], [1.0, 3.0]));
    }

    #[test]
    fn diagonal_cost_constant_and_priority_tie_breaks() {
        let (open3, w, h) = mask_from_rows(&["...", "...", "..."], b'.');

        // Sensitive to DIAG_COST = 1.41421356237 vs f64::consts::SQRT_2:
        // with DIAG_COST, (1, 1) has f = 2.41421356237 < (0, 1)'s f = 1 + sqrt(2).
        assert_path_eq(
            &route(&open3, w, h, [0.5, 0.5], [1.5, 2.5], 0.0, 1),
            &[[1.5, 1.5], [1.5, 2.5], [1.5, 2.5]],
        );

        // Exact f tie across (1, 0), (0, 1), and (1, 1):
        // g = 1.0 beats g = DIAG_COST (ascending g tie-break), then x * facing decides.
        let r_tie = 1.0 - (DIAG_COST - 1.0);
        assert_path_eq(
            &route(&open3, w, h, [0.5, 0.5], [1.5, 1.5], r_tie, 1),
            &[[0.5, 1.5], [0.999999, 1.5]],
        );
        assert_path_eq(
            &route(&open3, w, h, [0.5, 0.5], [1.5, 1.5], r_tie, -1),
            &[[1.5, 0.5], [1.5, 0.999999]],
        );

        // Ascending y tie-break around a vertically symmetric obstacle (prefers top y=0).
        let (vwall, w, h) = mask_from_rows(
            &[".......", "...#...", "...#...", "...#...", "......."],
            b'.',
        );
        assert_path_eq(
            &route(&vwall, w, h, [1.5, 2.5], [5.5, 2.5], 0.0, 1),
            &[
                [2.5, 1.5],
                [2.5, 0.5],
                [3.5, 0.5],
                [4.5, 0.5],
                [5.5, 1.5],
                [5.5, 2.5],
                [5.5, 2.5],
            ],
        );
        assert_path_eq(
            &route(&vwall, w, h, [5.5, 2.5], [1.5, 2.5], 0.0, -1),
            &[
                [4.5, 1.5],
                [4.5, 0.5],
                [3.5, 0.5],
                [2.5, 0.5],
                [1.5, 1.5],
                [1.5, 2.5],
                [1.5, 2.5],
            ],
        );
    }

    #[test]
    fn critical_reach_radius_matches_python_to_the_last_bit() {
        // Python's distance from (33.7, 32.3) to the near corner of tile (31, 31)
        // is exactly this radius. A libm `hypot` one ULP up skips that tile.
        let open = vec![1u8; 60 * 60];
        let critical = 1.7262688087322935_f64;
        let below = f64::from_bits(critical.to_bits() - 1);
        let above = f64::from_bits(critical.to_bits() + 1);
        for (radius, last) in [
            (below, [32.5, 31.5]),
            (critical, [31.999999, 31.999999]),
            (above, [31.999999, 31.999999]),
        ] {
            let path = route(&open, 60, 60, [0.5, 0.5], [33.7, 32.3], radius, 1);
            assert_eq!(path.len(), 32, "radius {radius:?}");
            assert_eq!(path[31], last, "radius {radius:?}");
        }
    }

    #[test]
    fn left_right_mirror_symmetry() {
        let (hwall, w, h) = mask_from_rows(
            &[".......", ".......", "..###..", ".......", "......."],
            b'.',
        );
        let left = route(&hwall, w, h, [3.5, 0.5], [3.5, 4.5], 0.0, 1);
        let right = route(&hwall, w, h, [3.5, 0.5], [3.5, 4.5], 0.0, -1);
        assert_path_eq(
            &left,
            &[
                [2.5, 1.5],
                [1.5, 1.5],
                [1.5, 2.5],
                [1.5, 3.5],
                [2.5, 4.5],
                [3.5, 4.5],
                [3.5, 4.5],
            ],
        );
        assert_path_eq(
            &right,
            &[
                [4.5, 1.5],
                [5.5, 1.5],
                [5.5, 2.5],
                [5.5, 3.5],
                [4.5, 4.5],
                [3.5, 4.5],
                [3.5, 4.5],
            ],
        );

        let (asym_l, w, h) = mask_from_rows(
            &["........", "..#.....", "..#.....", "..#.....", "........"],
            b'.',
        );
        let asym_r = mirror_mask(&asym_l, w, h);
        let pl = route(&asym_l, w, h, [0.5, 2.5], [6.2, 2.2], 0.0, 1);
        let pr = route(&asym_r, w, h, [7.5, 2.5], [1.8, 2.2], 0.0, -1);
        assert_path_eq(
            &pl,
            &[
                [1.5, 1.5],
                [1.5, 0.5],
                [2.5, 0.5],
                [3.5, 0.5],
                [4.5, 1.5],
                [5.5, 1.5],
                [6.5, 2.5],
                [6.2, 2.2],
            ],
        );
        assert_path_eq(
            &pr,
            &[
                [6.5, 1.5],
                [6.5, 0.5],
                [5.5, 0.5],
                [4.5, 0.5],
                [3.5, 1.5],
                [2.5, 1.5],
                [1.5, 2.5],
                [1.8, 2.2],
            ],
        );
        for (a, b) in pl.iter().zip(pr.iter()) {
            assert!(((a[0] + b[0]) - w as f64).abs() < 1e-12);
            assert_eq!(a[1], b[1]);
        }
    }

    #[test]
    fn blocked_targets_shore_shallow_clamping_and_out_of_bounds_goal() {
        let (shore, w, h) = mask_from_rows(&["...~", "...~", "...~"], b'.');
        assert!(!straight(&shore, w, h, [0.5, 1.5], [3.2, 1.5]));
        assert!(route(&shore, w, h, [0.5, 1.5], [3.2, 1.5], 0.0, 1).is_empty());
        assert_path_eq(
            &route(&shore, w, h, [0.5, 1.5], [3.2, 1.5], 0.3, 1),
            &[[1.5, 1.5], [2.5, 1.5], [2.0 + 0.999999, 1.5]],
        );
        assert_path_eq(
            &route(&shore, w, h, [0.5, 1.5], [3.2, 1.5], 0.8, 1),
            &[[1.5, 1.5], [2.5, 1.5]],
        );
        // Already on adjacent tile: clamp to edge when center is outside radius,
        // or return tile center when center is within radius (never empty).
        assert_path_eq(
            &route(&shore, w, h, [2.2, 1.5], [3.2, 1.5], 0.3, 1),
            &[[2.0 + 0.999999, 1.5]],
        );
        assert_path_eq(
            &route(&shore, w, h, [2.2, 1.5], [3.2, 1.5], 0.8, 1),
            &[[2.5, 1.5]],
        );
        // `around` precheck boundary: center dist 1.0 <= 0.3 + 0.708 passes precheck
        // but final dist 0.500001 > 0.3 fails reach; dist 1.3 > 1.008 fails precheck.
        assert!(route(&shore, w, h, [0.5, 1.5], [3.5, 1.5], 0.3, 1).is_empty());
        assert!(route(&shore, w, h, [0.5, 1.5], [3.8, 1.5], 0.3, 1).is_empty());

        // Diagonal corner clamp (both x and y clamped).
        let (pillar, w, h) = mask_from_rows(&["...", ".#.", "..."], b'.');
        assert_path_eq(
            &route(&pillar, w, h, [0.2, 0.2], [1.1, 1.1], 0.2, 1),
            &[[0.999999, 0.999999]],
        );
        assert_path_eq(
            &route(&pillar, w, h, [0.2, 2.5], [1.1, 1.1], 0.2, 1),
            &[[0.5, 1.5], [0.999999, 1.1]],
        );

        // Destination outside map bounds but within radius.
        let (open4x3, w, h) = mask_from_rows(&["....", "....", "...."], b'.');
        assert!(!straight(&open4x3, w, h, [1.5, 1.5], [4.2, 1.5]));
        assert_path_eq(
            &route(&open4x3, w, h, [1.5, 1.5], [4.2, 1.5], 0.4, 1),
            &[[2.5, 1.5], [3.5, 1.5], [3.0 + 0.999999, 1.5]],
        );
        assert_path_eq(
            &route(&open4x3, w, h, [1.5, 1.5], [-0.2, 1.5], 0.4, 1),
            &[[0.5, 1.5], [0.000001, 1.5]],
        );
        assert_path_eq(
            &route(&open4x3, w, h, [1.5, 1.5], [1.5, -0.2], 0.8, 1),
            &[[1.5, 0.5]],
        );
        assert!(route(&open4x3, w, h, [1.5, 1.5], [5.0, 1.5], 0.4, 1).is_empty());
        assert!(route(&open4x3, w, h, [1.5, 1.5], [4.0, 1.5], 0.0, 1).is_empty());

        // Water/shallow passability layer (`~` passable, `.` blocked).
        let (water, w, h) = mask_from_rows(&["~~.~~", "~~.~~", "~~~~~"], b'~');
        assert!(!straight(&water, w, h, [0.5, 0.5], [4.5, 0.5]));
        assert!(straight(&water, w, h, [0.5, 2.5], [4.5, 2.5]));
        assert_path_eq(
            &route(&water, w, h, [0.5, 0.5], [4.5, 0.5], 0.0, 1),
            &[
                [1.5, 1.5],
                [1.5, 2.5],
                [2.5, 2.5],
                [3.5, 2.5],
                [4.5, 1.5],
                [4.5, 0.5],
                [4.5, 0.5],
            ],
        );
    }

    #[test]
    fn dynamic_blocking_narrow_corridor_and_unreachable() {
        let (mut cells, w, h) = mask_from_rows(&[".....", "##.##", "....."], b'.');
        assert_path_eq(
            &route(&cells, w, h, [0.5, 0.5], [4.5, 2.5], 0.0, 1),
            &[
                [1.5, 0.5],
                [2.5, 0.5],
                [2.5, 1.5],
                [2.5, 2.5],
                [3.5, 2.5],
                [4.5, 2.5],
                [4.5, 2.5],
            ],
        );
        // Close the gate dynamically.
        cells[w + 2] = 0;
        assert!(route(&cells, w, h, [0.5, 0.5], [4.5, 2.5], 0.0, 1).is_empty());
        // Open an alternate gate on the far right.
        cells[w + 4] = 1;
        assert_path_eq(
            &route(&cells, w, h, [0.5, 0.5], [4.5, 2.5], 0.0, 1),
            &[
                [1.5, 0.5],
                [2.5, 0.5],
                [3.5, 0.5],
                [4.5, 0.5],
                [4.5, 1.5],
                [4.5, 2.5],
                [4.5, 2.5],
            ],
        );

        // 1-tile-wide winding corridor.
        let (maze, w, h) = mask_from_rows(&[".#...", ".#.#.", ".#.#.", "...#."], b'.');
        assert_path_eq(
            &route(&maze, w, h, [0.5, 0.5], [4.5, 3.5], 0.0, 1),
            &[
                [0.5, 1.5],
                [0.5, 2.5],
                [0.5, 3.5],
                [1.5, 3.5],
                [2.5, 3.5],
                [2.5, 2.5],
                [2.5, 1.5],
                [2.5, 0.5],
                [3.5, 0.5],
                [4.5, 0.5],
                [4.5, 1.5],
                [4.5, 2.5],
                [4.5, 3.5],
                [4.5, 3.5],
            ],
        );

        // Unreachable open goal.
        let (split, w, h) = mask_from_rows(&["..#..", "..#..", "..#.."], b'.');
        assert!(route(&split, w, h, [0.5, 1.5], [4.5, 1.5], 0.0, 1).is_empty());

        // Unreachable blocked goal whose `around` precheck succeeds on the other side.
        let (split_shore, w, h) = mask_from_rows(&["..#.~", "..#.~", "..#.~"], b'.');
        assert!(route(&split_shore, w, h, [0.5, 1.5], [4.2, 1.5], 0.4, 1).is_empty());
    }

    #[test]
    fn invalid_and_extreme_inputs_never_panic() {
        let cells = [1u8; 9];

        // Invalid dimensions, multiplication overflow, slice length mismatch.
        assert!(!straight(&[], 0, 0, [0.0, 0.0], [0.0, 0.0]));
        assert!(!straight(&cells, 0, 3, [0.5, 0.5], [0.5, 0.5]));
        assert!(!straight(&cells, 3, 0, [0.5, 0.5], [0.5, 0.5]));
        assert!(!straight(&cells, usize::MAX, 2, [0.5, 0.5], [0.5, 0.5]));
        assert!(!straight(&cells[..8], 3, 3, [0.5, 0.5], [1.5, 1.5]));
        assert!(route(&[], 0, 0, [0.0, 0.0], [0.0, 0.0], 0.0, 1).is_empty());
        assert!(route(&cells, usize::MAX, 2, [0.5, 0.5], [1.5, 1.5], 0.0, 1).is_empty());
        assert!(route(&cells[..8], 3, 3, [0.5, 0.5], [1.5, 1.5], 0.0, 1).is_empty());

        // Non-finite coordinates and radius.
        for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert!(!straight(&cells, 3, 3, [bad, 0.5], [1.5, 1.5]));
            assert!(!straight(&cells, 3, 3, [0.5, 0.5], [1.5, bad]));
            assert!(route(&cells, 3, 3, [bad, 0.5], [1.5, 1.5], 0.0, 1).is_empty());
            assert!(route(&cells, 3, 3, [0.5, 0.5], [1.5, bad], 0.0, 1).is_empty());
            assert!(route(&cells, 3, 3, [0.5, 0.5], [1.5, 1.5], bad, 1).is_empty());
        }

        // Negative radius and invalid facing.
        assert!(route(&cells, 3, 3, [0.5, 0.5], [1.5, 1.5], -0.01, 1).is_empty());
        for bad_facing in [0, 2, -2, i32::MIN, i32::MAX] {
            assert!(route(&cells, 3, 3, [0.5, 0.5], [1.5, 1.5], 0.0, bad_facing).is_empty());
        }

        // Out-of-bounds start.
        for bad_start in [[-0.001, 0.5], [3.0, 0.5], [0.5, -1.0], [0.5, 3.0]] {
            assert!(!straight(&cells, 3, 3, bad_start, [1.5, 1.5]));
            assert!(route(&cells, 3, 3, bad_start, [1.5, 1.5], 0.0, 1).is_empty());
        }

        // Extreme finite target coordinates must terminate immediately without overflow/loop.
        assert!(!straight(&cells, 3, 3, [0.5, 0.5], [1e308, 1e308]));
        assert!(!straight(&cells, 3, 3, [0.5, 0.5], [-1e308, -1e308]));
        assert!(route(&cells, 3, 3, [0.5, 0.5], [1e308, 1e308], 1.0, 1).is_empty());
        assert!(route(&cells, 3, 3, [0.5, 0.5], [1e308, 1e308], 1e308, 1).is_empty());
        assert!(route(&cells, 3, 3, [0.5, 0.5], [-1e308, -1e308], 1.0, 1).is_empty());
        assert_path_eq(
            &route(&cells, 3, 3, [0.5, 0.5], [1e308, 0.0], 1e308, 1),
            &[[0.5, 0.5]],
        );
    }
}
