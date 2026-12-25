//! Deterministic single-tick soft-collision and sidestep motion kernel.
//!
//! This module is a standalone Rust 2021 implementation of `sim/combat.py`'s
//! `move` and `_sidestep` settlement pass. All mobile ungarrisoned units are
//! indexed by their truncated tile cell `(int(x), int(y))` using proposed
//! positions (or original positions when a unit has no proposal) before any
//! unit's final position is computed, so units never observe another unit's
//! already-settled position within the same tick.
//!
//! No `unsafe`, no external crates, no global mutable state, and no fixed map
//! dimensions or unit-count limits.

#![forbid(unsafe_code)]

use std::collections::{HashMap, HashSet};

const BODY_STRIDE: usize = 9;
const OUT_STRIDE: usize = 5;
const QUANT_SCALE: f64 = 268_435_456.0; // 2^28
const TWO_POW_52: f64 = 4_503_599_627_370_496.0; // 2^52
const MAX_SAFE_COORD: f64 = 9_000_000_000_000_000_000.0; // safely within i64 +/- 2
const COINCIDENT_EPS: f64 = 1e-6;
const REPULSION_FACTOR: f64 = 0.45;
const MIN_LENGTH_EPS: f64 = 1e-8;
const SIDESTEP_STALL_EPS: f64 = 1e-6;
const SIDESTEP_MIN_STEP: f64 = 1e-5;
const PAIR_MASK_32: u128 = 0xffff_ffff;
const ANGLE_MOD: u128 = 180;
const EMPTY_NEXT: usize = usize::MAX;
const HYPOT_SPLIT: f64 = 134_217_729.0; // 2^27 + 1 (Veltkamp f64 split)
const HYPOT_TINY_RATIO_BITS: u64 = (1023 - 27) << 52; // 2^-27
const HYPOT_SCALE_DOWN_AT_BITS: u64 = (1023 + 450) << 52; // 2^450
const HYPOT_SCALE_UP_AT_BITS: u64 = (1023 - 400) << 52; // 2^-400
const HYPOT_SCALE_DOWN_BITS: u64 = (1023 - 600) << 52; // 2^-600
const HYPOT_UNSCALE_DOWN_BITS: u64 = (1023 + 600) << 52; // 2^600
const HYPOT_SCALE_UP_BITS: u64 = (1023 + 700) << 52; // 2^700
const HYPOT_UNSCALE_UP_BITS: u64 = (1023 - 700) << 52; // 2^-700

struct Body {
    id: u64,
    orig_x: f64,
    orig_y: f64,
    prop_x: f64,
    prop_y: f64,
    occ_x: f64,
    occ_y: f64,
    cell_x: i64,
    cell_y: i64,
    radius: f64,
    speed: f64,
    facing: i8,
    has_proposal: bool,
    medium: usize,
}

/// Settle one tick of simultaneous soft contact, speed clamping, soft-block
/// sidestepping, and `2^28` ties-to-even quantization for all mobile units.
///
/// # Arguments
/// * `ids` - Unique unit IDs in `w.units` iteration order.
/// * `bodies` - Flat slice of length `ids.len() * 9`, with each body encoded as:
///   `[orig_x, orig_y, prop_x, prop_y, radius, speed, facing, has_proposal, medium]`
///   where `facing` is `-1.0 | 0.0 | 1.0`, `has_proposal` is `0.0 | 1.0`, and
///   `medium` is `0.0` (land) or `1.0` (water). Units with `has_proposal == 0.0`
///   occupy `(orig_x, orig_y)` for neighbor contact and keep their position.
/// * `hz` - Simulation tick rate in Hz (must be `>= 1`).
/// * `sidestep` - Whether to attempt perpendicular detouring when soft contact
///   cancels forward progress below `1e-6`.
/// * `out` - Flat output slice of length `ids.len() * 5`, written per unit as:
///   `[final_x, final_y, did_sidestep, sidestep_target_x, sidestep_target_y]`.
///   `did_sidestep` is `1.0` when a sidestep detour was accepted and `0.0`
///   otherwise; `sidestep_target_{x,y}` hold the pre-quantization detour
///   destination when `did_sidestep == 1.0` and `0.0` otherwise.
/// * `clear` - Line-of-motion clearance predicate `clear(medium, start, end)`.
///
/// # Returns
/// `true` if all inputs are valid and `out` has been populated; `false` if any
/// input is invalid (in which case `clear` is not called and `out` is left
/// untouched).
pub fn advance<F>(
    ids: &[u64],
    bodies: &[f64],
    hz: u32,
    sidestep: bool,
    out: &mut [f64],
    mut clear: F,
) -> bool
where
    F: FnMut(usize, [f64; 2], [f64; 2]) -> bool,
{
    if hz == 0 {
        return false;
    }
    let n = ids.len();
    if n.checked_mul(BODY_STRIDE) != Some(bodies.len()) {
        return false;
    }
    if n.checked_mul(OUT_STRIDE) != Some(out.len()) {
        return false;
    }
    if n == 0 {
        return true;
    }

    let mut seen_ids = HashSet::with_capacity(n);
    let mut parsed = Vec::with_capacity(n);
    let mut any_moving = false;

    for (idx, &id) in ids.iter().enumerate() {
        if !seen_ids.insert(id) {
            return false;
        }
        let base = idx * BODY_STRIDE;
        let orig_x = bodies[base];
        let orig_y = bodies[base + 1];
        let prop_x = bodies[base + 2];
        let prop_y = bodies[base + 3];
        let radius = bodies[base + 4];
        let speed = bodies[base + 5];
        let facing_raw = bodies[base + 6];
        let has_proposal_raw = bodies[base + 7];
        let medium_raw = bodies[base + 8];

        if !orig_x.is_finite()
            || !orig_y.is_finite()
            || !prop_x.is_finite()
            || !prop_y.is_finite()
            || !radius.is_finite()
            || !speed.is_finite()
        {
            return false;
        }
        if radius < 0.0 || speed < 0.0 || radius > MAX_SAFE_COORD || speed > MAX_SAFE_COORD {
            return false;
        }

        let facing: i8 = if facing_raw == -1.0 {
            -1
        } else if facing_raw == 0.0 {
            0
        } else if facing_raw == 1.0 {
            1
        } else {
            return false;
        };

        let has_proposal = if has_proposal_raw == 0.0 {
            false
        } else if has_proposal_raw == 1.0 {
            true
        } else {
            return false;
        };

        let medium: usize = if medium_raw == 0.0 {
            0
        } else if medium_raw == 1.0 {
            1
        } else {
            return false;
        };

        let (occ_x, occ_y) = if has_proposal {
            (prop_x, prop_y)
        } else {
            (orig_x, orig_y)
        };
        if orig_x.abs() > MAX_SAFE_COORD
            || orig_y.abs() > MAX_SAFE_COORD
            || occ_x.abs() > MAX_SAFE_COORD
            || occ_y.abs() > MAX_SAFE_COORD
        {
            return false;
        }

        // Matches Python int(x), which truncates toward zero.
        let cell_x = occ_x.trunc() as i64;
        let cell_y = occ_y.trunc() as i64;

        if has_proposal {
            any_moving = true;
        }

        parsed.push(Body {
            id,
            orig_x,
            orig_y,
            prop_x,
            prop_y,
            occ_x,
            occ_y,
            cell_x,
            cell_y,
            radius,
            speed,
            facing,
            has_proposal,
            medium,
        });
    }

    if !any_moving {
        for (idx, body) in parsed.iter().enumerate() {
            let out_base = idx * OUT_STRIDE;
            out[out_base] = body.orig_x;
            out[out_base + 1] = body.orig_y;
            out[out_base + 2] = 0.0;
            out[out_base + 3] = 0.0;
            out[out_base + 4] = 0.0;
        }
        return true;
    }

    // Spatial hash keyed by truncated tile cell. Each cell stores the (head, tail)
    // of an intrusive singly-linked list over `parsed` indices, preserving exact
    // `ids` (`w.units`) insertion order without per-cell Vec allocations.
    let mut cells: HashMap<(i64, i64), (usize, usize)> = HashMap::with_capacity(n);
    let mut next = vec![EMPTY_NEXT; n];
    for (idx, body) in parsed.iter().enumerate() {
        let key = (body.cell_x, body.cell_y);
        match cells.get_mut(&key) {
            Some((_, tail)) => {
                next[*tail] = idx;
                *tail = idx;
            }
            None => {
                cells.insert(key, (idx, idx));
            }
        }
    }

    let hz_f64 = hz as f64;

    for (idx, body) in parsed.iter().enumerate() {
        let out_base = idx * OUT_STRIDE;
        if !body.has_proposal {
            out[out_base] = body.orig_x;
            out[out_base + 1] = body.orig_y;
            out[out_base + 2] = 0.0;
            out[out_base + 3] = 0.0;
            out[out_base + 4] = 0.0;
            continue;
        }

        let origin = [body.orig_x, body.orig_y];
        let mut x = body.prop_x;
        let mut y = body.prop_y;
        let mut dx = 0.0_f64;
        let mut dy = 0.0_f64;
        // (distance, other_id, other_index)
        let mut nearest: Option<(f64, u64, usize)> = None;

        for ci in (body.cell_x - 1)..=(body.cell_x + 1) {
            for cj in (body.cell_y - 1)..=(body.cell_y + 1) {
                if let Some(&(mut cur, _)) = cells.get(&(ci, cj)) {
                    while cur != EMPTY_NEXT {
                        if cur != idx {
                            let other = &parsed[cur];
                            let dist = hypot2(x - other.occ_x, y - other.occ_y);
                            if dist < other.radius + body.radius {
                                let is_nearer = match nearest {
                                    None => true,
                                    Some((best_dist, best_id, _)) => {
                                        dist < best_dist
                                            || (dist == best_dist && other.id < best_id)
                                    }
                                };
                                if is_nearer {
                                    nearest = Some((dist, other.id, cur));
                                }

                                let (nx, ny) = if dist < COINCIDENT_EPS {
                                    let leader_facing = if body.id < other.id {
                                        body.facing
                                    } else {
                                        other.facing
                                    };
                                    let pair = (body.id as u128) + (other.id as u128);
                                    let angle_u128 = if leader_facing != 0 {
                                        (pair & PAIR_MASK_32) % ANGLE_MOD
                                    } else {
                                        pair % ANGLE_MOD
                                    };
                                    let angle = angle_u128 as f64;
                                    let flip = if body.id < other.id { 1.0 } else { -1.0 };
                                    let axis_or_one = if leader_facing != 0 {
                                        leader_facing as f64
                                    } else {
                                        1.0
                                    };
                                    ((flip * angle.cos()) * axis_or_one, flip * angle.sin())
                                } else {
                                    ((x - other.occ_x) / dist, (y - other.occ_y) / dist)
                                };

                                dx += nx * (other.radius + body.radius - dist) * REPULSION_FACTOR;
                                dy += ny * (other.radius + body.radius - dist) * REPULSION_FACTOR;
                            }
                        }
                        cur = next[cur];
                    }
                }
            }
        }

        let step_limit = body.speed / hz_f64;

        if dx != 0.0 || dy != 0.0 {
            let length = hypot2(x + dx - body.orig_x, y + dy - body.orig_y);
            let denom = length.max(MIN_LENGTH_EPS);
            let k = (step_limit / denom).min(1.0);
            let alt = [
                body.orig_x + k * (x + dx - body.orig_x),
                body.orig_y + k * (y + dy - body.orig_y),
            ];
            if clear(body.medium, origin, alt) {
                x = alt[0];
                y = alt[1];
            }
        }

        let mut did_sidestep = 0.0;
        let mut sidestep_x = 0.0;
        let mut sidestep_y = 0.0;

        if sidestep {
            if let Some((_, nearest_id, nearest_idx)) = nearest {
                if hypot2(x - body.orig_x, y - body.orig_y) < SIDESTEP_STALL_EPS {
                    let leader_facing = if body.id < nearest_id {
                        body.facing
                    } else {
                        parsed[nearest_idx].facing
                    };
                    let frame = if leader_facing != 0 {
                        leader_facing as f64
                    } else {
                        1.0
                    };
                    if let Some(detour) = sidestep_detour(
                        origin,
                        [body.prop_x, body.prop_y],
                        step_limit,
                        body.radius,
                        frame,
                        body.medium,
                        &mut clear,
                    ) {
                        x = detour[0];
                        y = detour[1];
                        did_sidestep = 1.0;
                        sidestep_x = detour[0];
                        sidestep_y = detour[1];
                    }
                }
            }
        }

        if body.facing != 0 {
            let mut zx = round_ties_even(x * QUANT_SCALE) / QUANT_SCALE;
            let zy = round_ties_even(y * QUANT_SCALE) / QUANT_SCALE;
            if zx == zx.trunc() {
                zx += (body.facing as f64) / QUANT_SCALE;
            }
            if clear(body.medium, origin, [zx, zy]) {
                x = zx;
                y = zy;
            }
        }

        out[out_base] = x;
        out[out_base + 1] = y;
        out[out_base + 2] = did_sidestep;
        out[out_base + 3] = sidestep_x;
        out[out_base + 4] = sidestep_y;
    }

    true
}

fn sidestep_detour<F>(
    origin: [f64; 2],
    proposal: [f64; 2],
    step_limit: f64,
    radius: f64,
    frame: f64,
    medium: usize,
    clear: &mut F,
) -> Option<[f64; 2]>
where
    F: FnMut(usize, [f64; 2], [f64; 2]) -> bool,
{
    let pdx = proposal[0] - origin[0];
    let pdy = proposal[1] - origin[1];
    let d = hypot2(pdx, pdy);
    if d < SIDESTEP_MIN_STEP {
        return None;
    }
    let scale = step_limit.min(radius).min(d) / d;
    for sign in [frame, -frame] {
        let dest = [
            origin[0] - sign * pdy * scale,
            origin[1] + sign * pdx * scale,
        ];
        if clear(medium, origin, dest) {
            return Some(dest);
        }
    }
    None
}

/// Exact IEEE 754 `x * x = hi + lo` via Veltkamp splitting and Dekker's
/// error-free squaring, using only standard `+`, `-`, `*` (no libm `fma`).
/// Caller ensures `x` is within the normal no-overflow/no-underflow band.
#[inline]
fn two_square(x: f64) -> (f64, f64) {
    let p = x * x;
    let c = HYPOT_SPLIT * x;
    let hi = c - (c - x);
    let lo = x - hi;
    let err = ((hi * hi - p) + 2.0 * hi * lo) + lo * lo;
    (p, err)
}

/// Exact IEEE 754 `u + v = s + e` assuming `|u| >= |v|`.
#[inline]
fn fast_two_sum(u: f64, v: f64) -> (f64, f64) {
    let s = u + v;
    let e = v - (s - u);
    (s, e)
}

/// Portable, platform-independent 2D Euclidean norm matching IEEE 754 / Python
/// `math.hypot` without delegating to platform libm `hypot` (whose rounding on
/// targets such as Windows GNU can differ by 1 ULP near midpoints).
///
/// Uses an exact double-double sum of squares (`a^2 + b^2`) followed by a
/// compensated square-root step (`r + ((s - r^2) / (2 * r))`) and exact
/// power-of-two scaling when `max(|x|, |y|)` lies outside `[2^-400, 2^450]`.
#[inline]
pub(crate) fn hypot2(x: f64, y: f64) -> f64 {
    let mut a = x.abs();
    let mut b = y.abs();
    if a.is_infinite() || b.is_infinite() {
        return f64::INFINITY;
    }
    if a.is_nan() || b.is_nan() {
        return f64::NAN;
    }
    if a < b {
        std::mem::swap(&mut a, &mut b);
    }
    // For `b <= a * 2^-27`, `sqrt(a^2 + b^2) - a < a * 2^-55 < 0.25 * ulp(a)`,
    // so the correctly rounded result is always `a` (also covers `b == 0.0`).
    if b <= a * f64::from_bits(HYPOT_TINY_RATIO_BITS) {
        return a;
    }

    // Because `b > a * 2^-27`, keeping `a` in `[2^-374, 2^450]` guarantees all
    // intermediate products in `two_square` stay strictly normal and finite.
    let inv_scale = if a > f64::from_bits(HYPOT_SCALE_DOWN_AT_BITS) {
        let s = f64::from_bits(HYPOT_SCALE_DOWN_BITS);
        a *= s;
        b *= s;
        f64::from_bits(HYPOT_UNSCALE_DOWN_BITS)
    } else if a < f64::from_bits(HYPOT_SCALE_UP_AT_BITS) {
        let s = f64::from_bits(HYPOT_SCALE_UP_BITS);
        a *= s;
        b *= s;
        f64::from_bits(HYPOT_UNSCALE_UP_BITS)
    } else {
        1.0
    };

    let (a2_hi, a2_lo) = two_square(a);
    let (b2_hi, b2_lo) = two_square(b);
    let (s_hi, s_err) = fast_two_sum(a2_hi, b2_hi);
    let s_lo = (s_err + a2_lo) + b2_lo;
    let (sum_hi, sum_lo) = fast_two_sum(s_hi, s_lo);

    let r = sum_hi.sqrt();
    let (r2_hi, r2_lo) = two_square(r);
    // `sum_hi - r2_hi` is exact by Sterbenz's lemma because `r = sqrt(sum_hi)`.
    let rem = (sum_hi - r2_hi) + (sum_lo - r2_lo);
    (r + rem / (2.0 * r)) * inv_scale
}

/// IEEE 754 round-half-to-even matching Python's `round(v)` for finite `f64`,
/// implemented directly in Rust 2021 std without requiring newer std methods.
fn round_ties_even(v: f64) -> f64 {
    let abs_v = v.abs();
    if abs_v >= TWO_POW_52 {
        return v;
    }
    let lo = abs_v.trunc();
    // Exact by Sterbenz's lemma for all `0.0 <= abs_v < 2^52`.
    let diff = abs_v - lo;
    // Round up above one half, and at exactly one half only from an odd `lo`.
    let rounded = if diff > 0.5 || (diff == 0.5 && ((lo as u64) & 1) != 0) {
        lo + 1.0
    } else {
        lo
    };
    if rounded == 0.0 {
        0.0
    } else {
        rounded.copysign(v)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn assert_close(actual: f64, expected: f64, tol: f64) {
        let diff = (actual - expected).abs();
        assert!(
            diff <= tol,
            "expected {:?}, got {:?} (diff {:e} > {:e})",
            expected,
            actual,
            diff,
            tol
        );
    }

    fn always_clear(_medium: usize, _start: [f64; 2], _end: [f64; 2]) -> bool {
        true
    }

    #[test]
    fn empty_and_no_proposal_keep_positions_and_zero_sidestep_cols() {
        let mut empty_out: [f64; 0] = [];
        let mut calls = 0usize;
        assert!(advance(&[], &[], 4, true, &mut empty_out, |_, _, _| {
            calls += 1;
            true
        }));
        assert_eq!(calls, 0);

        let ids = [10_u64, 25_u64];
        let bodies = [
            3.25, 4.75, 9.0, 9.0, 0.25, 0.8, 1.0, 0.0, 0.0, //
            6.5, 2.0, 0.0, 0.0, 0.45, 1.43, -1.0, 0.0, 1.0,
        ];
        // Pre-fill with sentinel values to verify all 5 output lanes are written.
        let mut out = [999.0_f64; 10];
        assert!(advance(&ids, &bodies, 4, true, &mut out, |_, _, _| {
            calls += 1;
            true
        }));
        assert_eq!(calls, 0);
        assert_eq!(out, [3.25, 4.75, 0.0, 0.0, 0.0, 6.5, 2.0, 0.0, 0.0, 0.0]);
    }

    #[test]
    fn python_numerics_near_coincident_and_mirror_symmetry() {
        // Reproduces sim/tests/test_numerics.py (t=618.5 near-collision at 2.56e-8).
        let ids = [4_294_967_297_u64, 4_294_967_298_u64, 4_294_967_299_u64];
        let fwd_bodies = [
            18.18231827393174,
            21.23105525970459,
            18.18231827393174,
            21.23105525970459,
            0.25,
            0.8,
            1.0,
            0.0,
            0.0,
            18.593239050358534,
            21.79278276860714,
            18.335171080697297,
            21.487167122680876,
            0.25,
            0.8,
            1.0,
            1.0,
            0.0,
            18.41772300377488,
            21.48185596987605,
            18.18231824997188,
            21.231055268605125,
            0.25,
            0.8,
            1.0,
            1.0,
            0.0,
        ];
        let rev_bodies = [
            102.0 - 18.18231827393174,
            21.23105525970459,
            102.0 - 18.18231827393174,
            21.23105525970459,
            0.25,
            0.8,
            -1.0,
            0.0,
            0.0,
            102.0 - 18.593239050358534,
            21.79278276860714,
            83.6648289193027,
            21.487167122680873,
            0.25,
            0.8,
            -1.0,
            1.0,
            0.0,
            102.0 - 18.41772300377488,
            21.48185596987605,
            83.81768175002811,
            21.231055268605125,
            0.25,
            0.8,
            -1.0,
            1.0,
            0.0,
        ];

        let mut fwd_out = [f64::NAN; 15];
        let mut rev_out = [f64::NAN; 15];
        assert!(advance(&ids, &fwd_bodies, 4, true, &mut fwd_out, always_clear));
        assert!(advance(&ids, &rev_bodies, 4, true, &mut rev_out, always_clear));

        // Exact reference outputs from sim/tests/test_numerics.py.
        assert_eq!(fwd_out[0], 18.18231827393174);
        assert_eq!(fwd_out[1], 21.23105525970459);
        assert_close(fwd_out[5], 18.445111986249685, 1e-12);
        assert_close(fwd_out[6], 21.65840132161975, 1e-12);
        assert_close(fwd_out[10], 18.288106322288513, 1e-12);
        assert_close(fwd_out[11], 21.329542096704245, 1e-12);

        // Exact mirror identity after undoing x reflection across width 102.
        for i in 0..3 {
            let b = i * 5;
            assert_eq!(fwd_out[b], 102.0 - rev_out[b]);
            assert_eq!(fwd_out[b + 1], rev_out[b + 1]);
            assert_eq!(fwd_out[b + 2], 0.0);
            assert_eq!(fwd_out[b + 3], 0.0);
            assert_eq!(fwd_out[b + 4], 0.0);
            assert_eq!(rev_out[b + 2], 0.0);
            assert_eq!(rev_out[b + 3], 0.0);
            assert_eq!(rev_out[b + 4], 0.0);
        }
    }

    #[test]
    fn python_traffic_headon_sidestep_mirror_and_disabled() {
        // Reproduces sim/tests/test_traffic.py head-on villager sidestep tick 22.
        let ids = [4_294_967_297_u64, 4_294_967_298_u64];
        let fwd_bodies = [
            9.772221501916647,
            6.5,
            9.972221501916646,
            6.5,
            0.25,
            0.8,
            1.0,
            1.0,
            0.0,
            10.227778498083353,
            6.5,
            10.027778498083354,
            6.5,
            0.25,
            0.8,
            1.0,
            1.0,
            0.0,
        ];
        let rev_bodies = [
            14.227778498083353,
            6.5,
            14.027778498083354,
            6.5,
            0.25,
            0.8,
            -1.0,
            1.0,
            0.0,
            13.772221501916647,
            6.5,
            13.972221501916646,
            6.5,
            0.25,
            0.8,
            -1.0,
            1.0,
            0.0,
        ];

        let mut fwd_out = [0.0; 10];
        let mut rev_out = [0.0; 10];
        assert!(advance(&ids, &fwd_bodies, 4, true, &mut fwd_out, always_clear));
        assert!(advance(&ids, &rev_bodies, 4, true, &mut rev_out, always_clear));

        // Final coordinates are quantized to 2^-28; sidestep event targets are pre-quantization.
        assert_eq!(fwd_out[0], 9.772221501916647);
        assert_eq!(fwd_out[1], 6.699999999254942);
        assert_eq!(fwd_out[2], 1.0);
        assert_eq!(fwd_out[3], 9.772221501916647);
        assert_close(fwd_out[4], 6.699999999999999, 1e-15);

        assert_eq!(fwd_out[5], 10.227778498083353);
        assert_eq!(fwd_out[6], 6.300000000745058);
        assert_eq!(fwd_out[7], 1.0);
        assert_eq!(fwd_out[8], 10.227778498083353);
        assert_close(fwd_out[9], 6.300000000000001, 1e-15);

        // Mirror reflection across width 24.
        for i in 0..2 {
            let b = i * 5;
            assert_eq!(fwd_out[b], 24.0 - rev_out[b]);
            assert_eq!(fwd_out[b + 1], rev_out[b + 1]);
            assert_eq!(fwd_out[b + 2], 1.0);
            assert_eq!(rev_out[b + 2], 1.0);
            assert_eq!(fwd_out[b + 3], 24.0 - rev_out[b + 3]);
            assert_close(fwd_out[b + 4], rev_out[b + 4], 1e-15);
        }

        // With sidestep=false, both units advance only by ~6.48e-7 (< 1e-6) without sidestepping.
        let mut no_ss = [999.0; 10];
        assert!(advance(&ids, &fwd_bodies, 4, false, &mut no_ss, always_clear));
        assert_eq!(no_ss[0], 9.772222150117159);
        assert_eq!(no_ss[1], 6.5);
        assert_eq!(no_ss[2..5], [0.0, 0.0, 0.0]);
        assert_eq!(no_ss[5], 10.227777849882841);
        assert_eq!(no_ss[6], 6.5);
        assert_eq!(no_ss[7..10], [0.0, 0.0, 0.0]);
    }

    #[test]
    fn python_traffic_opposing_water_galleys_and_stationary_blocker() {
        // Opposing galleys (medium=1, opposite facings): leader min(id) sets shared frame.
        let galley_ids = [4_294_967_297_u64, 8_589_934_593_u64];
        let galley_fwd = [
            9.589721992611885,
            6.5,
            9.947221992611885,
            6.5,
            0.45,
            1.43,
            1.0,
            1.0,
            1.0,
            10.410278007388115,
            6.5,
            10.052778007388115,
            6.5,
            0.45,
            1.43,
            -1.0,
            1.0,
            1.0,
        ];
        let galley_rev = [
            14.410278007388115,
            6.5,
            14.052778007388115,
            6.5,
            0.45,
            1.43,
            -1.0,
            1.0,
            1.0,
            13.589721992611885,
            6.5,
            13.947221992611885,
            6.5,
            0.45,
            1.43,
            1.0,
            1.0,
            1.0,
        ];

        let mut seen_medium = Vec::new();
        let mut g_fwd_out = [0.0; 10];
        assert!(advance(
            &galley_ids,
            &galley_fwd,
            4,
            true,
            &mut g_fwd_out,
            |m, _, _| {
                seen_medium.push(m);
                true
            },
        ));
        assert!(!seen_medium.is_empty());
        assert!(seen_medium.iter().all(|&m| m == 1));

        let mut g_rev_out = [0.0; 10];
        assert!(advance(
            &galley_ids,
            &galley_rev,
            4,
            true,
            &mut g_rev_out,
            always_clear,
        ));

        assert_eq!(g_fwd_out[0], 9.589721992611885);
        assert_eq!(g_fwd_out[1], 6.857500001788139);
        assert_eq!(g_fwd_out[2], 1.0);
        assert_eq!(g_fwd_out[3], 9.589721992611885);
        assert_close(g_fwd_out[4], 6.8575, 1e-15);

        assert_eq!(g_fwd_out[5], 10.410278007388115);
        assert_eq!(g_fwd_out[6], 6.142499998211861);
        assert_eq!(g_fwd_out[7], 1.0);
        assert_eq!(g_fwd_out[8], 10.410278007388115);
        assert_close(g_fwd_out[9], 6.1425, 1e-15);

        for i in 0..2 {
            let b = i * 5;
            assert_eq!(g_fwd_out[b], 24.0 - g_rev_out[b]);
            assert_eq!(g_fwd_out[b + 1], g_rev_out[b + 1]);
            assert_eq!(g_fwd_out[b + 2], 1.0);
            assert_eq!(g_rev_out[b + 2], 1.0);
        }

        // Stationary blocker tick 36 from sim/tests/test_traffic.py.
        let blocker_ids = [4_294_967_297_u64, 4_294_967_298_u64];
        let blocker_bodies = [
            9.744442876428366,
            6.5,
            9.944442876428365,
            6.5,
            0.25,
            0.8,
            1.0,
            1.0,
            0.0,
            10.0,
            6.5,
            10.0,
            6.5,
            0.25,
            0.8,
            1.0,
            0.0,
            0.0,
        ];
        let mut b_out = [99.0; 10];
        assert!(advance(
            &blocker_ids,
            &blocker_bodies,
            4,
            true,
            &mut b_out,
            always_clear,
        ));
        assert_eq!(b_out[0], 9.744442876428366);
        assert_eq!(b_out[1], 6.699999999254942);
        assert_eq!(b_out[2], 1.0);
        assert_eq!(b_out[3], 9.744442876428366);
        assert_close(b_out[4], 6.699999999999999, 1e-15);
        assert_eq!(b_out[5..10], [10.0, 6.5, 0.0, 0.0, 0.0]);
    }

    #[test]
    fn python_traffic_crosswalk_contact() {
        // Reproduces sim/tests/test_traffic.py crosswalk contact tick 16.
        let ids = [4_294_967_297_u64, 4_294_967_298_u64];
        let bodies = [
            9.499999988824129,
            6.5,
            9.699999988824128,
            6.5,
            0.25,
            0.8,
            1.0,
            1.0,
            0.0,
            10.00000000372529,
            5.999999988824129,
            10.00000000372529,
            6.199999988824129,
            0.25,
            0.8,
            1.0,
            1.0,
            0.0,
        ];
        let mut out = [0.0; 10];
        assert!(advance(&ids, &bodies, 4, true, &mut out, always_clear));
        assert_close(out[0], 9.675900969654322, 1e-12);
        assert_close(out[1], 6.524099018424749, 1e-12);
        assert_eq!(out[2..5], [0.0, 0.0, 0.0]);
        assert_close(out[5], 10.02409902215004, 1e-12);
        assert_close(out[6], 6.175900969654322, 1e-12);
        assert_eq!(out[7..10], [0.0, 0.0, 0.0]);
    }

    #[test]
    fn simultaneous_barrier_hides_already_settled_positions() {
        // Unit 1 settles from proposal 4.2 to 4.065; unit 2 must still see proposal 4.2
        // and settle to 4.535 (not 4.47425).
        let ids = [1_u64, 2_u64];
        let bodies = [
            4.0, 5.0, 4.2, 5.0, 0.25, 1.6, 0.0, 1.0, 0.0, //
            4.2, 5.0, 4.4, 5.0, 0.25, 1.6, 0.0, 1.0, 0.0,
        ];
        let mut out = [0.0; 10];
        assert!(advance(&ids, &bodies, 4, true, &mut out, always_clear));
        assert_close(out[0], 4.065, 1e-14);
        assert_eq!(out[1], 5.0);
        assert_close(out[5], 4.535, 1e-14);
        assert_eq!(out[6], 5.0);
    }

    #[test]
    fn exact_coincident_nonconsecutive_large_and_u64_max_ids() {
        // Out-of-order non-consecutive IDs with `pair >= 2^32`:
        // leader is min(ids) = 7 (index 1). When leader_facing != 0, pair is masked
        // with 0xffffffff before % 180; when leader_facing == 0, full pair % 180 is used.
        let ids = [(1_u64 << 32) + 50, 7_u64];

        let bodies_masked = [
            4.8, 5.0, 5.0, 5.0, 0.25, 0.8, -1.0, 1.0, 0.0, //
            5.2, 5.0, 5.0, 5.0, 0.25, 0.8, 1.0, 1.0, 0.0,
        ];
        let mut out_masked = [0.0; 10];
        assert!(advance(
            &ids,
            &bodies_masked,
            4,
            true,
            &mut out_masked,
            always_clear,
        ));
        assert_close(out_masked[0], 4.797529965639114, 1e-12);
        assert_close(out_masked[1], 4.901862930506468, 1e-12);
        assert_close(out_masked[5], 5.202470034360886, 1e-12);
        assert_close(out_masked[6], 5.098137069493532, 1e-12);

        let bodies_unmasked = [
            4.8, 5.0, 5.0, 5.0, 0.25, 0.8, 0.0, 1.0, 0.0, //
            5.2, 5.0, 5.0, 5.0, 0.25, 0.8, 0.0, 1.0, 0.0,
        ];
        let mut out_unmasked = [0.0; 10];
        assert!(advance(
            &ids,
            &bodies_unmasked,
            4,
            true,
            &mut out_unmasked,
            always_clear,
        ));
        assert_close(out_unmasked[0], 4.882592430011171, 1e-12);
        assert_close(out_unmasked[1], 4.81785036232578, 1e-12);
        assert_close(out_unmasked[5], 5.117407569988829, 1e-12);
        assert_close(out_unmasked[6], 5.18214963767422, 1e-12);

        // u64::MAX + (u64::MAX - 1) must not overflow when computing pair angle.
        let max_ids = [u64::MAX, u64::MAX - 1];
        let max_bodies_0 = [
            4.8, 5.0, 5.0, 5.0, 0.25, 0.8, 0.0, 1.0, 0.0, //
            5.2, 5.0, 5.0, 5.0, 0.25, 0.8, 0.0, 1.0, 0.0,
        ];
        let mut max_out_0 = [0.0; 10];
        assert!(advance(
            &max_ids,
            &max_bodies_0,
            4,
            true,
            &mut max_out_0,
            always_clear,
        ));
        assert_close(max_out_0[0], 4.9853475793428705, 1e-12);
        assert_close(max_out_0[1], 5.075141698355429, 1e-12);
        assert_close(max_out_0[5], 5.0146524206571295, 1e-12);
        assert_close(max_out_0[6], 4.924858301644571, 1e-12);

        let max_bodies_1 = [
            4.8, 5.0, 5.0, 5.0, 0.25, 0.8, 1.0, 1.0, 0.0, //
            5.2, 5.0, 5.0, 5.0, 0.25, 0.8, 1.0, 1.0, 0.0,
        ];
        let mut max_out_1 = [0.0; 10];
        assert!(advance(
            &max_ids,
            &max_bodies_1,
            4,
            true,
            &mut max_out_1,
            always_clear,
        ));
        assert_close(max_out_1[0], 4.984629314392805, 1e-12);
        assert_close(max_out_1[1], 5.076889641582966, 1e-12);
        assert_close(max_out_1[5], 5.015370685607195, 1e-12);
        assert_close(max_out_1[6], 4.923110358417034, 1e-12);
    }

    #[test]
    fn nearest_neighbor_tie_break_prefers_smaller_id() {
        // Two stationary blockers equidistant (0.05) from unit 100's proposal:
        // id=90 (facing=+1, listed first) and id=20 (facing=-1, listed second).
        // Tie-break must select id=20 -> frame = -1 -> sidestep toward -y (6.25).
        let ids = [100_u64, 90_u64, 20_u64];
        let bodies = [
            5.5, 6.5, 5.824, 6.5, 0.25, 1.6, 1.0, 1.0, 0.0, //
            5.864, 6.53, 5.864, 6.53, 0.25, 0.8, 1.0, 0.0, 0.0, //
            5.864, 6.47, 5.864, 6.47, 0.25, 0.8, -1.0, 0.0, 0.0,
        ];
        let mut out = [0.0; 15];
        assert!(advance(&ids, &bodies, 4, true, &mut out, always_clear));
        assert_eq!(out[0], 5.5);
        assert_eq!(out[1], 6.25);
        assert_eq!(out[2], 1.0);
        assert_eq!(out[3], 5.5);
        assert_eq!(out[4], 6.25);
    }

    #[test]
    fn sidestep_fallback_failure_tiny_step_and_clear_rejection() {
        // Exact blocker position so soft repulsion cancels the +0.2 proposal to 5.5.
        let blocker_x = 5.7 + (0.5 - 0.2 / 0.45);
        let ids = [10_u64, 20_u64];
        let bodies = [
            5.5, 6.96, 5.7, 6.96, 0.25, 0.8, 1.0, 1.0, 0.0, //
            blocker_x, 6.96, blocker_x, 6.96, 0.25, 0.8, 1.0, 0.0, 0.0,
        ];

        // 1) Primary +frame sidestep hits shore at y >= 7.0 -> falls back to -frame (y = 6.76).
        let mut out_fallback = [0.0; 10];
        assert!(advance(
            &ids,
            &bodies,
            4,
            true,
            &mut out_fallback,
            |_, _, end| end[1] < 7.0,
        ));
        assert_eq!(out_fallback[0], 5.5);
        assert_eq!(out_fallback[1], 6.760000001639128);
        assert_eq!(out_fallback[2], 1.0);
        assert_eq!(out_fallback[3], 5.5);
        assert_close(out_fallback[4], 6.76, 1e-15);

        // 2) Both sidestep directions blocked -> sidestep fails and last two cols are zeroed.
        let mut out_fail = [99.0; 10];
        assert!(advance(
            &ids,
            &bodies,
            4,
            true,
            &mut out_fail,
            |_, _, end| end[1] >= 6.9 && end[1] < 7.0,
        ));
        assert_eq!(out_fail[0], 5.5);
        assert_eq!(out_fail[1], 6.96000000089407);
        assert_eq!(out_fail[2..5], [0.0, 0.0, 0.0]);

        // 3) Contact `alt` rejected by `clear` -> retains proposal (with facing=0).
        let bodies_f0 = [
            5.5, 6.96, 5.7, 6.96, 0.25, 0.8, 0.0, 1.0, 0.0, //
            blocker_x, 6.96, blocker_x, 6.96, 0.25, 0.8, 0.0, 0.0, 0.0,
        ];
        let mut out_alt_rej = [0.0; 10];
        assert!(advance(
            &ids,
            &bodies_f0,
            4,
            true,
            &mut out_alt_rej,
            |_, _, _| false,
        ));
        assert_eq!(out_alt_rej[0], 5.7);
        assert_eq!(out_alt_rej[1], 6.96);
        assert_eq!(out_alt_rej[2..5], [0.0, 0.0, 0.0]);

        // 4) Sidestep succeeds, then quantized endpoint rejected -> keeps pre-quantized detour.
        let mut out_q_rej = [0.0; 10];
        assert!(advance(
            &ids,
            &bodies,
            4,
            true,
            &mut out_q_rej,
            |_, _, end| end[1] <= 6.96 && (end[1] - 6.760000001639128).abs() > 1e-12,
        ));
        assert_eq!(out_q_rej[0], 5.5);
        assert_close(out_q_rej[1], 6.76, 1e-15);
        assert_eq!(out_q_rej[2], 1.0);
        assert_eq!(out_q_rej[3], 5.5);
        assert_close(out_q_rej[4], 6.76, 1e-15);

        // 5) Proposal shorter than 1e-5 does not trigger sidestep.
        let tiny_bodies = [
            5.5, 6.5, 5.5 + 1e-6, 6.5, 0.25, 0.8, 0.0, 1.0, 0.0, //
            5.5 + 0.1, 6.5, 5.5 + 0.1, 6.5, 0.25, 0.8, 0.0, 0.0, 0.0,
        ];
        let mut out_tiny = [99.0; 10];
        assert!(advance(
            &ids,
            &tiny_bodies,
            4,
            true,
            &mut out_tiny,
            |_, _, _| false,
        ));
        assert_eq!(out_tiny[2..5], [0.0, 0.0, 0.0]);
    }

    #[test]
    fn quantization_ties_to_even_and_vertical_edge_ownership() {
        let q = QUANT_SCALE;

        // Positive halfway ties: 10.5 -> 10 (even), 11.5 -> 12 (even).
        let px_pos = 3.0 + 10.5 / q;
        let py_pos = 4.0 + 11.5 / q;
        let mut out = [0.0; 5];
        assert!(advance(
            &[1],
            &[px_pos - 0.1, py_pos, px_pos, py_pos, 0.25, 0.8, 1.0, 1.0, 0.0],
            4,
            true,
            &mut out,
            always_clear,
        ));
        assert_eq!(out[0], 3.0 + 10.0 / q);
        assert_eq!(out[1], 4.0 + 12.0 / q);

        // Negative halfway ties: -10.5 -> -10 (even), -11.5 -> -12 (even).
        let px_neg = -(3.0 + 10.5 / q);
        let py_neg = -(4.0 + 11.5 / q);
        assert!(advance(
            &[1],
            &[px_neg - 0.1, py_neg, px_neg, py_neg, 0.25, 0.8, -1.0, 1.0, 0.0],
            4,
            true,
            &mut out,
            always_clear,
        ));
        assert_eq!(out[0], -(3.0 + 10.0 / q));
        assert_eq!(out[1], -(4.0 + 12.0 / q));

        // Vertical integer boundary nudged by facing / 2^28.
        let edge_pos = 5.0 + 0.25 / q;
        assert!(advance(
            &[1],
            &[edge_pos - 0.1, 2.5, edge_pos, 2.5, 0.25, 0.8, 1.0, 1.0, 0.0],
            4,
            true,
            &mut out,
            always_clear,
        ));
        assert_eq!(out[0], 5.0 + 1.0 / q);
        assert_eq!(out[1], 2.5);

        let edge_neg = 5.0 - 0.25 / q;
        assert!(advance(
            &[1],
            &[edge_neg - 0.1, 2.5, edge_neg, 2.5, 0.25, 0.8, -1.0, 1.0, 0.0],
            4,
            true,
            &mut out,
            always_clear,
        ));
        assert_eq!(out[0], 5.0 - 1.0 / q);
        assert_eq!(out[1], 2.5);

        // facing == 0 performs no quantization or boundary nudge.
        let unquant_y = 2.5 + 0.1234567890123 / q;
        assert!(advance(
            &[1],
            &[
                edge_pos - 0.1,
                unquant_y,
                edge_pos,
                unquant_y,
                0.25,
                0.8,
                0.0,
                1.0,
                0.0,
            ],
            4,
            true,
            &mut out,
            always_clear,
        ));
        assert_eq!(out[0], edge_pos);
        assert_eq!(out[1], unquant_y);

        // Direct round_ties_even edge cases including +/-0.5 and 2^52 boundary.
        assert_eq!(round_ties_even(0.5), 0.0);
        assert_eq!(round_ties_even(-0.5), 0.0);
        assert_eq!(round_ties_even(1.5), 2.0);
        assert_eq!(round_ties_even(-1.5), -2.0);
        assert_eq!(round_ties_even(2.5), 2.0);
        assert_eq!(round_ties_even(-2.5), -2.0);
        assert_eq!(round_ties_even(TWO_POW_52 - 0.5), TWO_POW_52);
        assert_eq!(round_ties_even(TWO_POW_52), TWO_POW_52);
    }

    #[test]
    fn cell_neighborhood_truncation_speed_clamp_and_large_coords() {
        // 3x3 cell neighborhood excludes cell x=2 from cell x=0 even when radii overlap.
        let mut out_far = [0.0; 10];
        assert!(advance(
            &[1, 2],
            &[
                0.5, 0.5, 0.5, 0.5, 1.5, 0.8, 0.0, 1.0, 0.0, //
                2.1, 0.5, 2.1, 0.5, 1.5, 0.8, 0.0, 0.0, 0.0,
            ],
            4,
            true,
            &mut out_far,
            always_clear,
        ));
        assert_eq!(out_far[0], 0.5);

        // Cell x=1 is inside the 3x3 neighborhood of cell x=0.
        let mut out_adj = [0.0; 10];
        assert!(advance(
            &[1, 3],
            &[
                0.5, 0.5, 0.5, 0.5, 1.5, 0.8, 0.0, 1.0, 0.0, //
                1.9, 0.5, 1.9, 0.5, 1.5, 0.8, 0.0, 0.0, 0.0,
            ],
            4,
            true,
            &mut out_adj,
            always_clear,
        ));
        assert_close(out_adj[0], 0.3, 1e-14);

        // Negative coordinate uses truncation toward zero: trunc(-0.3) == 0, adjacent to 1.
        let mut out_neg = [0.0; 10];
        assert!(advance(
            &[1, 2],
            &[
                -0.3, 0.5, -0.3, 0.5, 1.0, 0.8, 0.0, 1.0, 0.0, //
                1.2, 0.5, 1.2, 0.5, 1.0, 0.8, 0.0, 0.0, 0.0,
            ],
            4,
            true,
            &mut out_neg,
            always_clear,
        ));
        assert_close(out_neg[0], -0.5, 1e-14);

        // Multi-neighbor repulsion is clamped to speed / hz (= 0.1).
        let mut out_clamp = [0.0; 20];
        assert!(advance(
            &[1, 2, 3, 4],
            &[
                5.0, 5.0, 5.05, 5.0, 0.25, 0.4, 0.0, 1.0, 0.0, //
                5.1, 5.0, 5.1, 5.0, 0.25, 0.4, 0.0, 0.0, 0.0, //
                5.12, 5.01, 5.12, 5.01, 0.25, 0.4, 0.0, 0.0, 0.0, //
                5.12, 4.99, 5.12, 4.99, 0.25, 0.4, 0.0, 0.0, 0.0,
            ],
            4,
            true,
            &mut out_clamp,
            always_clear,
        ));
        assert_close(out_clamp[0], 4.9, 1e-14);
        assert_close(out_clamp[1], 5.0, 1e-14);

        // Arbitrary large coordinates and many units without fixed map size or count.
        let count = 128usize;
        let ids: Vec<u64> = (0..count).map(|i| 10_000 + (i as u64) * 13).collect();
        let mut bodies = Vec::with_capacity(count * BODY_STRIDE);
        for i in 0..count {
            let x = 50_000.5 + (i as f64) * 3.0;
            let y = 25_000.25;
            bodies.extend_from_slice(&[x, y, x + 0.2, y, 0.25, 0.8, 1.0, 1.0, 0.0]);
        }
        let mut out_many = vec![0.0; count * OUT_STRIDE];
        assert!(advance(&ids, &bodies, 4, true, &mut out_many, always_clear));
        for i in 0..count {
            let expected_x = round_ties_even((50_000.7 + (i as f64) * 3.0) * QUANT_SCALE)
                / QUANT_SCALE;
            assert_eq!(out_many[i * OUT_STRIDE], expected_x);
            assert_eq!(out_many[i * OUT_STRIDE + 1], 25_000.25);
            assert_eq!(out_many[i * OUT_STRIDE + 2], 0.0);
        }
    }

    #[test]
    fn invalid_inputs_return_false_without_side_effects() {
        let valid_body = [1.0, 2.0, 1.2, 2.0, 0.25, 0.8, 1.0, 1.0, 0.0];

        let check_invalid = |ids: &[u64], bodies: &[f64], hz: u32, out_len: usize| {
            let mut out = vec![42.0; out_len];
            let mut called = false;
            let ok = advance(ids, bodies, hz, true, &mut out, |_, _, _| {
                called = true;
                true
            });
            assert!(!ok);
            assert!(!called);
            assert!(out.iter().all(|&v| v == 42.0));
        };

        // hz == 0
        check_invalid(&[1], &valid_body, 0, 5);
        // mismatched bodies / out lengths
        check_invalid(&[1], &valid_body[..8], 4, 5);
        check_invalid(&[1], &valid_body, 4, 4);
        check_invalid(&[1], &valid_body, 4, 6);
        // duplicate IDs
        let mut two = Vec::new();
        two.extend_from_slice(&valid_body);
        two.extend_from_slice(&valid_body);
        check_invalid(&[7, 7], &two, 4, 10);

        // non-finite values in each numeric slot
        for slot in 0..6 {
            for bad in [f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
                let mut b = valid_body;
                b[slot] = bad;
                check_invalid(&[1], &b, 4, 5);
            }
        }
        // out-of-range cell coordinates
        for slot in [0, 1, 2, 3] {
            let mut b = valid_body;
            b[slot] = 1e20;
            check_invalid(&[1], &b, 4, 5);
        }
        // negative radius or speed
        for slot in [4, 5] {
            let mut b = valid_body;
            b[slot] = -0.1;
            check_invalid(&[1], &b, 4, 5);
        }
        // invalid facing
        for bad in [-2.0, 0.5, 2.0, f64::NAN] {
            let mut b = valid_body;
            b[6] = bad;
            check_invalid(&[1], &b, 4, 5);
        }
        // invalid has_proposal
        for bad in [-1.0, 0.5, 2.0, f64::NAN] {
            let mut b = valid_body;
            b[7] = bad;
            check_invalid(&[1], &b, 4, 5);
        }
        // invalid medium
        for bad in [-1.0, 0.5, 2.0, f64::NAN] {
            let mut b = valid_body;
            b[8] = bad;
            check_invalid(&[1], &b, 4, 5);
        }
    }

    #[test]
    fn hypot2_matches_python_math_hypot_regression_vectors() {
        // Reference outputs generated with Python 3.11+ stdlib `math.hypot`,
        // covering the tick-2764 sidestep delta, near-midpoint cases where
        // naive `sqrt(x*x + y*y)` rounds 1 ULP low or high, coincident zero,
        // extreme ratios around 2^-27 / 2^-26, tiny/subnormal values, and
        // large/overflow-boundary inputs.
        let tiny_ratio = f64::from_bits(HYPOT_TINY_RATIO_BITS);
        let ratio_2m26 = f64::from_bits((1023_u64 - 26) << 52);
        let ratio_above_2m26 = f64::from_bits(((1023_u64 - 26) << 52) + 1);
        let pdx = 64.34556607860112 - 63.97014355286956;
        let pdy = 35.55678847464548 - 35.6948389261961;

        let vectors: &[(f64, f64, f64)] = &[
            (pdx, pdy, 0.399999999999997),
            (3.897138034877276, 2.323941205798332, 4.537442847121551),
            (4.894649853516386, 8.013770390567283, 9.390320178846984),
            (0.0, 0.0, 0.0),
            (-0.0, -0.0, 0.0),
            (-3.25, 0.0, 3.25),
            (0.0, -4.75, 4.75),
            (0.3, 0.4, 0.5),
            (1.25e-8, -2.5e-8, 2.795084971874737e-8),
            (1.0, tiny_ratio, 1.0),
            (1.0, ratio_2m26, 1.0),
            (1.0, ratio_above_2m26, 1.0000000000000002),
            (3e-200, -4e-200, 5e-200),
            (f64::MIN_POSITIVE, f64::MIN_POSITIVE, 3.1467296279827175e-308),
            (f64::from_bits(3), f64::from_bits(4), f64::from_bits(5)),
            (f64::from_bits(1), f64::from_bits(1), f64::from_bits(1)),
            (3e200, -4e200, 4.9999999999999995e200),
            (1.2e308, -1.2e308, 1.697056274847714e308),
            (f64::MAX, f64::MAX * tiny_ratio, f64::MAX),
            (f64::MAX, f64::MAX * ratio_2m26, f64::INFINITY),
            (1.5e308, 1.5e308, f64::INFINITY),
        ];

        for &(x, y, expected) in vectors {
            let expected_bits = expected.to_bits();
            for (a, b) in [
                (x, y),
                (y, x),
                (-x, y),
                (x, -y),
                (-x, -y),
                (-y, x),
                (y, -x),
                (-y, -x),
            ] {
                let got = hypot2(a, b);
                let got_bits = got.to_bits();
                assert_eq!(
                    got_bits,
                    expected_bits,
                    "hypot2({a:?}, {b:?}) = {got:?} (bits {got_bits:#018x}), expected {expected:?} (bits {expected_bits:#018x})",
                );
            }
        }

        // IEEE 754 / Python `math.hypot`: infinity dominates NaN.
        assert_eq!(hypot2(f64::INFINITY, f64::NAN), f64::INFINITY);
        assert_eq!(hypot2(f64::NAN, f64::NEG_INFINITY), f64::INFINITY);
        assert_eq!(hypot2(f64::NEG_INFINITY, 0.0), f64::INFINITY);
        assert!(hypot2(f64::NAN, 1.0).is_nan());
        assert!(hypot2(1.0, f64::NAN).is_nan());
    }

    #[test]
    fn sidestep_detour_tick_2764_exact_symmetry_and_advance() {
        let orig = [63.97014355286956, 35.6948389261961];
        let proposal = [64.34556607860112, 35.55678847464548];
        let step_limit = 0.8 / 2.0;
        let radius = 0.25;
        let mut clear = always_clear;

        // Exact tick-2764 case (seed 77, 3-seat team, reverse=True): must match
        // Python's pre-quantization y coordinate (35.46019984761387, not ...865).
        let dest = sidestep_detour(orig, proposal, step_limit, radius, -1.0, 0, &mut clear)
            .expect("sidestep detour must succeed when clear");
        assert_eq!(dest[0].to_bits(), 63.88386202065042_f64.to_bits());
        assert_eq!(dest[1].to_bits(), 35.46019984761387_f64.to_bits());

        // Flipped frame (+1.0).
        let flipped = sidestep_detour(orig, proposal, step_limit, radius, 1.0, 0, &mut clear)
            .expect("flipped frame detour must succeed");
        assert_eq!(flipped[0].to_bits(), 64.05642508508869_f64.to_bits());
        assert_eq!(flipped[1].to_bits(), 35.929478004778325_f64.to_bits());

        // Swapped axes (x <-> y) with opposite frame reproduces swapped target.
        let swapped = sidestep_detour(
            [orig[1], orig[0]],
            [proposal[1], proposal[0]],
            step_limit,
            radius,
            1.0,
            0,
            &mut clear,
        )
        .expect("swapped detour must succeed");
        assert_eq!(swapped[0].to_bits(), dest[1].to_bits());
        assert_eq!(swapped[1].to_bits(), dest[0].to_bits());

        // X-mirrored across map width 102.0 with flipped frame preserves exact symmetry.
        let mirrored = sidestep_detour(
            [102.0 - orig[0], orig[1]],
            [102.0 - proposal[0], proposal[1]],
            step_limit,
            radius,
            1.0,
            0,
            &mut clear,
        )
        .expect("mirrored detour must succeed");
        assert_eq!(mirrored[0].to_bits(), (102.0 - dest[0]).to_bits());
        assert_eq!(mirrored[1].to_bits(), dest[1].to_bits());

        // Overlapping origin and proposal (zero step) returns None.
        assert_eq!(
            sidestep_detour(orig, orig, step_limit, radius, -1.0, 0, &mut clear),
            None
        );

        // End-to-end `advance` with two stationary blockers canceling forward
        // progress so the tick-2764 sidestep target flows through `out[3..5]`.
        let blocker_x = 64.39770809606384;
        let blocker_y = 35.537614800819;
        let ids = [1_u64, 10_u64, 20_u64];
        let bodies = [
            orig[0],
            orig[1],
            proposal[0],
            proposal[1],
            radius,
            0.8,
            -1.0,
            1.0,
            0.0,
            blocker_x,
            blocker_y,
            blocker_x,
            blocker_y,
            radius,
            0.8,
            -1.0,
            0.0,
            0.0,
            blocker_x,
            blocker_y,
            blocker_x,
            blocker_y,
            radius,
            0.8,
            -1.0,
            0.0,
            0.0,
        ];
        let mut out = [0.0; 15];
        assert!(advance(&ids, &bodies, 2, true, &mut out, always_clear));
        assert_eq!(out[0].to_bits(), 63.883862022310495_f64.to_bits());
        assert_eq!(out[1].to_bits(), 35.46019984781742_f64.to_bits());
        assert_eq!(out[2], 1.0);
        assert_eq!(out[3].to_bits(), dest[0].to_bits());
        assert_eq!(out[4].to_bits(), dest[1].to_bits());
    }
}
