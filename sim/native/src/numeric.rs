//! Floating-point helpers shared by the kernels.
//!
//! Distances decide path ties, reach tests and contact order, so every kernel
//! must round them exactly like the Python reference. Do not call `f64::hypot`
//! in this crate: it delegates to the platform libm.

const HYPOT_SPLIT: f64 = 134_217_729.0; // 2^27 + 1 (Veltkamp f64 split)
const HYPOT_TINY_RATIO_BITS: u64 = (1023 - 27) << 52; // 2^-27
const HYPOT_SCALE_DOWN_AT_BITS: u64 = (1023 + 450) << 52; // 2^450
const HYPOT_SCALE_UP_AT_BITS: u64 = (1023 - 400) << 52; // 2^-400
const HYPOT_SCALE_DOWN_BITS: u64 = (1023 - 600) << 52; // 2^-600
const HYPOT_UNSCALE_DOWN_BITS: u64 = (1023 + 600) << 52; // 2^600
const HYPOT_SCALE_UP_BITS: u64 = (1023 + 700) << 52; // 2^700
const HYPOT_UNSCALE_UP_BITS: u64 = (1023 - 700) << 52; // 2^-700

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
/// `math.hypot` without delegating to platform libm `hypot`, whose rounding can
/// differ by 1 ULP (seen with glibc as well as Windows GNU).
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

#[cfg(test)]
mod tests {
    use super::*;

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
    fn hypot2_matches_python_on_route_reach_boundaries() {
        // (x, y, bits of Python `math.hypot(x, y)`). The first row is the reach
        // test that sent the two engines to different tiles: glibc's `hypot`
        // returns the next double up.
        let vectors: &[(f64, f64, u64)] = &[
            (1.7000010000000039, 0.3000009999999982, 0x3ffb9ecc0ad9c2e3),
            (-31.500000999999997, 57.600001, 0x405069a48a6a85e9),
            (55.7, -15.6, 0x404cebf200ed5f4d),
            (13.700001000000004, 37.600001, 0x40440251d3d77d79),
            (-28.2, 30.5, 0x4044c4fe890cf141),
            (23.300000999999995, -10.600000999999999, 0x4039990ce1818566),
            (11.4, -18.9, 0x40361269dd7332b2),
            (-45.200001, -49.400000999999996, 0x4050bd531ae0fddf),
            (-24.7, -23.5, 0x40410beaf4e6ee97),
            (-30.000000999999997, 28.100001000000002, 0x40448d6c4ab7b2ee),
            (7.0, -22.1, 0x40372e9e71bb1ec6),
            (1.8000009999999946, 2.9000009999999996, 0x400b4e4192f8805c),
        ];
        for &(x, y, bits) in vectors {
            assert_eq!(hypot2(x, y).to_bits(), bits, "hypot2({x:?}, {y:?})");
            assert_eq!(hypot2(-y, x).to_bits(), bits, "hypot2({:?}, {x:?})", -y);
        }
    }
}
