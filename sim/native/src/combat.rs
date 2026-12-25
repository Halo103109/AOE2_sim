//! Damage settlement: armour classes, elevation, scatter, missiles, splash and HP.
//!
//! A port of the arithmetic in `sim/combat.py` (`damage`, `resolve`),
//! `sim/battlefield.py` (`adjust_at`, `splash`), `sim/projectiles.py`
//! (`_contacts`, `_impact`), `sim/flight_math.py` (`first_hit`) and
//! `sim/deviation.py` (`miss_point`). Python stays the reference. This module
//! decides who is hit, for how much, and in which order. It keeps no state:
//! Python commits the returned rows to the world, its event log and its deaths.
//!
//! Python numbers carry a type that reaches event logs and digests (`6` and `6.0`
//! differ), so every damage and HP value travels as `(value, is_int)`.
//!
//! The C surface at the end of the file has its own version,
//! [`COMBAT_VERSION`], and leaves C ABI v1 untouched. See `sim/native/combat.md`.

use crate::numeric::hypot2;
use crate::{finite, guard, input, span_of, write_out, AOES_ERR, AOES_ERR_SPACE};
use std::hint::black_box;

/// Version of the `aoes_combat_*` functions, independent of the C ABI version.
pub const COMBAT_VERSION: u32 = 1;
/// `flags` bit: `sum()` compensates floats, as in Python 3.12 and later.
pub const COMPENSATED_SUM: u32 = 1;

pub const SPEC_STRIDE: usize = 19;
pub const TERM_STRIDE: usize = 3;
pub const BLAST_STRIDE: usize = 14;
pub const UNIT_STRIDE: usize = 9;
pub const SHOT_STRIDE: usize = 23;
pub const OUT_STRIDE: usize = 11;

const OP_KEEP: f64 = 0.0;
const OP_MISS: f64 = 1.0;
const OP_IMPACT: f64 = 2.0;
const OP_SPLASH: f64 = 3.0;
const OP_END: f64 = 4.0;
const OP_DAMAGE: f64 = 5.0;
const OP_FALLEN: f64 = 6.0;

const INT_MAX: f64 = 9_007_199_254_740_992.0; // 2^53
const TERM_INT_MAX: f64 = 1_099_511_627_776.0; // 2^40
const TERMS_MAX: usize = 4096; // so that a sum of integer terms stays exact
const TOUCH: f64 = 1e-9;
const EPS: f64 = 1e-9;

// ---------------------------------------------------------------------------
// Python number semantics.
// ---------------------------------------------------------------------------

/// A Python `int` or `float`. Integers are bounded so that `f64` holds them exactly.
#[derive(Clone, Copy, Debug, PartialEq)]
struct Num {
    v: f64,
    int: bool,
}

const ZERO: Num = Num { v: 0.0, int: true };
const ONE: Num = Num { v: 1.0, int: true };

impl Num {
    fn read(value: f64, int: f64, limit: f64) -> Option<Num> {
        let int = flag(int)?;
        if !value.is_finite() || (int && (value.fract() != 0.0 || value.abs() > limit)) {
            return None;
        }
        Some(Num { v: value, int })
    }

    fn float(v: f64) -> Num {
        Num { v, int: false }
    }

    fn sub(self, other: Num) -> Num {
        Num { v: self.v - other.v, int: self.int && other.int }
    }

    /// `max(self, other)`: the first argument wins ties, including its type.
    fn max(self, other: Num) -> Num {
        if other.v > self.v {
            other
        } else {
            self
        }
    }

    /// `min(self, other)`: the first argument wins ties, including its type.
    fn min(self, other: Num) -> Num {
        if other.v < self.v {
            other
        } else {
            self
        }
    }

    fn flag(self) -> f64 {
        f64::from(u8::from(self.int))
    }
}

/// `max(a, b)` and `min(a, b)` for floats. `f64::max` may pick the other zero.
fn pymax(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

fn pymin(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

/// The builtin `sum()`: exact over leading integers, then floating point.
/// Python 3.12 added Neumaier compensation for float items only.
struct Sum {
    total: Num,
    lost: f64,
    compensated: bool,
}

impl Sum {
    fn new(compensated: bool) -> Sum {
        Sum { total: ZERO, lost: 0.0, compensated }
    }

    fn add(&mut self, item: Num) {
        let (a, x) = (self.total.v, item.v);
        let t = a + x;
        if self.compensated && !self.total.int && !item.int {
            self.lost += if a.abs() >= x.abs() { (a - t) + x } else { (x - t) + a };
        }
        self.total = Num { v: t, int: self.total.int && item.int };
    }

    fn finish(self) -> Num {
        if self.lost != 0.0 && self.lost.is_finite() {
            Num::float(self.total.v + self.lost)
        } else {
            self.total
        }
    }
}

/// `round(x, 9)`: the decimal nearest to the exact binary value, ties to even.
fn round9(x: f64) -> f64 {
    const SCALE: u128 = 1_000_000_000;
    let a = x.abs();
    if !(a < 4_503_599_627_370_496.0) || a == 0.0 {
        return x; // from 2^52 on every double is an integer
    }
    let bits = a.to_bits();
    let exponent = (bits >> 52) as i32;
    let fraction = u128::from(bits & ((1 << 52) - 1));
    let (mantissa, shift) = if exponent == 0 {
        (fraction, 1074)
    } else {
        (fraction | (1 << 52), 1075 - exponent)
    };
    // 0 < shift because a < 2^52, and mantissa * 10^9 < 2^83.
    let scaled = mantissa * SCALE;
    let units = if shift > 100 {
        0
    } else {
        let whole = scaled >> shift;
        let rest = scaled - (whole << shift);
        let half = 1u128 << (shift - 1);
        whole + u128::from(rest > half || (rest == half && whole & 1 == 1))
    };
    let rounded = if units < (1 << 53) {
        units as f64 / 1e9 // both exact, so one correctly rounded division
    } else {
        // Digits only, so the parse cannot fail.
        format!("{}.{:09}", units / SCALE, units % SCALE).parse().unwrap_or(a)
    };
    rounded.copysign(x)
}

// ---------------------------------------------------------------------------
// Decoding. Every index and enumeration is checked before use.
// ---------------------------------------------------------------------------

fn flag(v: f64) -> Option<bool> {
    if v == 0.0 {
        Some(false)
    } else if v == 1.0 {
        Some(true)
    } else {
        None
    }
}

/// A non-negative integer stored in a double.
fn count(v: f64) -> Option<usize> {
    if v >= 0.0 && v <= INT_MAX && v.fract() == 0.0 {
        usize::try_from(v as u64).ok()
    } else {
        None
    }
}

fn index(v: f64, len: usize) -> Option<usize> {
    count(v).filter(|&i| i < len)
}

/// An index, or -1 for "gone" or "not configured".
fn maybe(v: f64, len: usize) -> Option<Option<usize>> {
    if v == -1.0 {
        Some(None)
    } else {
        index(v, len).map(Some)
    }
}

fn section(table: &[f64], start: f64, len: f64, stride: usize) -> Option<&[f64]> {
    let (start, len) = (count(start)?, count(len)?);
    let a = start.checked_mul(stride)?;
    let b = start.checked_add(len)?.checked_mul(stride)?;
    table.get(a..b)
}

fn rows(table: &[f64], stride: usize) -> Option<usize> {
    if table.len() % stride == 0 && finite(table) {
        Some(table.len() / stride)
    } else {
        None
    }
}

/// `(key, value)` pairs of attack classes, armour classes or group bonuses.
#[derive(Clone, Copy)]
struct Terms<'a>(&'a [f64]);

impl<'a> Terms<'a> {
    fn read(table: &'a [f64], start: f64, len: f64) -> Option<Terms<'a>> {
        let part = section(table, start, len, TERM_STRIDE)?;
        if part.len() / TERM_STRIDE > TERMS_MAX {
            return None;
        }
        for row in part.chunks_exact(TERM_STRIDE) {
            Num::read(row[1], row[2], TERM_INT_MAX)?;
        }
        Some(Terms(part))
    }

    fn iter(self) -> impl Iterator<Item = (f64, Num)> + 'a {
        self.0.chunks_exact(TERM_STRIDE).map(|r| (r[0], Num { v: r[1], int: r[2] == 1.0 }))
    }

    fn is_empty(self) -> bool {
        self.0.is_empty()
    }

    /// `dict(rows)[key]`: the last row of a repeated key counts.
    fn get(self, key: f64) -> Option<Num> {
        self.iter().filter(|(k, _)| *k == key).last().map(|(_, v)| v)
    }
}

/// The combat fields of one effective `Spec`, research and auras included.
#[derive(Clone, Copy)]
struct Profile<'a> {
    attack: Num,
    armor: Num,
    shield: Num,
    pierce: bool,
    water: bool,
    reach: f64,
    footprint: f64,
    radius: f64,
    group: f64,
    name: f64,
    attacks: Terms<'a>,
    armors: Terms<'a>,
    bonus: Terms<'a>,
}

impl<'a> Profile<'a> {
    fn read(r: &[f64], terms: &'a [f64]) -> Option<Profile<'a>> {
        if r[8] < 0.0 || r[9] < 0.0 || r[10] < 0.0 {
            return None;
        }
        Some(Profile {
            attack: Num::read(r[0], r[1], TERM_INT_MAX)?,
            armor: Num::read(r[2], r[3], TERM_INT_MAX)?,
            shield: Num::read(r[4], r[5], TERM_INT_MAX)?,
            pierce: flag(r[6])?,
            water: flag(r[7])?,
            reach: r[8],
            footprint: r[9],
            radius: r[10],
            group: r[11],
            name: r[12],
            attacks: Terms::read(terms, r[13], r[14])?,
            armors: Terms::read(terms, r[15], r[16])?,
            bonus: Terms::read(terms, r[17], r[18])?,
        })
    }

    fn all(specs: &[f64], terms: &'a [f64]) -> Option<Vec<Profile<'a>>> {
        rows(specs, SPEC_STRIDE)?;
        rows(terms, TERM_STRIDE)?;
        specs.chunks_exact(SPEC_STRIDE).map(|r| Profile::read(r, terms)).collect()
    }
}

/// `combat.damage`: paired classes when both sides have them, else group bonuses.
fn damage(a: &Profile, b: &Profile, compensated: bool) -> Num {
    let mut sum = Sum::new(compensated);
    if !a.attacks.is_empty() && !b.armors.is_empty() {
        for (class, attack) in a.attacks.iter() {
            if let Some(armor) = b.armors.get(class) {
                sum.add(ZERO.max(attack.sub(armor)));
            }
        }
        return ONE.max(sum.finish());
    }
    let base = ZERO.max(a.attack.sub(if a.pierce { b.shield } else { b.armor }));
    for (key, value) in a.bonus.iter() {
        if key == b.group || key == b.name {
            sum.add(value);
        }
    }
    let extra = sum.finish();
    ONE.max(Num { v: base.v + extra.v, int: base.int && extra.int })
}

fn can_target(a: &Profile, b: &Profile) -> bool {
    a.water == b.water || a.reach >= 1.0 || b.footprint != 0.0
}

// ---------------------------------------------------------------------------
// Elevation and scatter.
// ---------------------------------------------------------------------------

struct Terrain<'a> {
    heights: &'a [f64],
    width: usize,
    height: usize,
    high: f64,
    low: f64,
    threshold: f64,
    least: f64,
}

impl<'a> Terrain<'a> {
    /// `rule` is `[high, low, threshold, min_damage]`, or empty without a modifier.
    fn read(rule: &[f64], heights: &'a [f64], width: usize, height: usize) -> Option<Option<Self>> {
        if rule.is_empty() {
            return if heights.is_empty() { Some(None) } else { None };
        }
        if rule.len() != 4 || !finite(rule) || !finite(heights) {
            return None;
        }
        if width == 0 || height == 0 || width.checked_mul(height)? != heights.len() {
            return None;
        }
        Some(Some(Terrain {
            heights,
            width,
            height,
            high: rule[0],
            low: rule[1],
            threshold: rule[2],
            least: rule[3],
        }))
    }

    /// Mean of the cells that share an exact interior tile boundary.
    /// Heights are small integers, so plain addition is as exact as `fsum`.
    fn at(&self, p: [f64; 2]) -> Option<f64> {
        let inside = p[0] >= 0.0 && p[1] >= 0.0;
        if !inside || p[0] >= self.width as f64 || p[1] >= self.height as f64 {
            return None;
        }
        let (cx, cy) = (p[0] as usize, p[1] as usize);
        let x0 = if p[0] == cx as f64 && cx > 0 { cx - 1 } else { cx };
        let y0 = if p[1] == cy as f64 && cy > 0 { cy - 1 } else { cy };
        let (mut total, mut n) = (0.0, 0.0);
        for y in y0..=cy {
            for x in x0..=cx {
                total += self.heights[y * self.width + x];
                n += 1.0;
            }
        }
        Some(total / n)
    }

    /// `Battlefield.adjust_at`.
    fn adjust(&self, origin: [f64; 2], point: [f64; 2], amount: Num) -> Option<Num> {
        if amount.v <= 0.0 {
            return Some(amount);
        }
        let delta = self.at(origin)? - self.at(point)?;
        let factor = if delta > self.threshold {
            self.high
        } else if delta < -self.threshold {
            self.low
        } else {
            return Some(amount);
        };
        Some(Num::float(pymax(self.least, round9(amount.v * factor))))
    }
}

/// `deviation.miss_point`. The caller supplies both random draws.
fn miss_point(
    origin: [f64; 2],
    aim: [f64; 2],
    spread: f64,
    angle: f64,
    radial: f64,
    facing: f64,
) -> Option<[f64; 2]> {
    let unit = 0.0..1.0;
    if !finite(&[origin[0], origin[1], aim[0], aim[1], spread, angle, radial])
        || spread < 0.0
        || !unit.contains(&angle)
        || !unit.contains(&radial)
        || (facing != 1.0 && facing != -1.0)
    {
        return None;
    }
    let (dx, dy) = (aim[0] - origin[0], aim[1] - origin[1]);
    let length = hypot2(dx, dy);
    let radius = length * spread;
    if !length.is_finite() || !radius.is_finite() {
        return None;
    }
    let (ax, ay) = if length > 0.0 { (dx / length, dy / length) } else { (facing, 0.0) };
    let (nx, ny) = (-facing * ay, facing * ax);
    let r = radius * radial.sqrt();
    let theta = 2.0 * std::f64::consts::PI * angle;
    let (u, v) = (r * theta.cos(), r * theta.sin());
    let p = [aim[0] + (u * ax + v * nx), aim[1] + (u * ay + v * ny)];
    finite(&p).then_some(p)
}

// ---------------------------------------------------------------------------
// Missile geometry (sim/flight_math.py and the filter of sim/flight_index.py).
// ---------------------------------------------------------------------------

fn along(a: [f64; 2], b: [f64; 2], part: f64) -> [f64; 2] {
    if part >= 1.0 {
        b
    } else if part <= 0.0 {
        a
    } else {
        [a[0] + part * (b[0] - a[0]), a[1] + part * (b[1] - a[1])]
    }
}

fn circle(d: [f64; 2], v: [f64; 2], r: f64) -> Option<f64> {
    let a = v[0] * v[0] + v[1] * v[1];
    let b = d[0] * v[0] + d[1] * v[1];
    let c = d[0] * d[0] + d[1] * d[1] - r * r;
    let slack = TOUCH * (2.0 * r + TOUCH);
    if c <= slack {
        return Some(0.0);
    }
    if a == 0.0 || b >= 0.0 {
        return None;
    }
    let disc = b * b - a * c;
    if disc < -a * slack {
        return None;
    }
    let t = c / (-b + pymax(disc, 0.0).sqrt());
    (t <= 1.0).then_some(t)
}

fn slab(d: [f64; 2], v: [f64; 2], hx: f64, hy: f64) -> Option<f64> {
    let (mut lo, mut hi) = (0.0, 1.0);
    for (p, s, h) in [(d[0], v[0], hx), (d[1], v[1], hy)] {
        if s == 0.0 {
            if p.abs() > h + TOUCH {
                return None;
            }
            continue;
        }
        let (a, b) = ((-h - p) / s, (h - p) / s);
        let (enter, leave) = if b < a { (b, a) } else { (a, b) };
        lo = pymax(lo, enter);
        hi = pymin(hi, leave);
    }
    (lo <= hi).then_some(lo)
}

/// First contact of a point moving p0 -> p1 with a disc, or with a square grown by
/// `r`, whose centre moves c0 -> c1 in the same time.
fn first_hit(p0: [f64; 2], p1: [f64; 2], c0: [f64; 2], c1: [f64; 2], r: f64, h: f64) -> Option<f64> {
    let d = [p0[0] - c0[0], p0[1] - c0[1]];
    let v = [p1[0] - p0[0] - (c1[0] - c0[0]), p1[1] - p0[1] - (c1[1] - c0[1])];
    if h == 0.0 {
        return circle(d, v, r);
    }
    let (ex, ey) = (pymax(d[0].abs() - h, 0.0), pymax(d[1].abs() - h, 0.0));
    // Python's `** 2` is libm pow, which is not always x * x. The opaque exponent
    // keeps the compiler from turning the call into a multiplication.
    if ex * ex + ey * ey <= (r + TOUCH).powf(black_box(2.0)) {
        return Some(0.0);
    }
    let corner = |sx: f64, sy: f64| circle([d[0] - sx * h, d[1] - sy * h], v, r);
    [
        slab(d, v, h + r, h),
        slab(d, v, h, h + r),
        corner(-1.0, -1.0),
        corner(-1.0, 1.0),
        corner(1.0, -1.0),
        corner(1.0, 1.0),
    ]
    .into_iter()
    .flatten()
    .reduce(pymin)
}

fn aabb(a: [f64; 2], b: [f64; 2], pad: f64) -> [f64; 4] {
    let low = |i: usize| if a[i] < b[i] { a[i] } else { b[i] };
    let high = |i: usize| if a[i] > b[i] { a[i] } else { b[i] };
    [low(0) - pad, low(1) - pad, high(0) + pad, high(1) + pad]
}

// ---------------------------------------------------------------------------
// One tick of settlement.
// ---------------------------------------------------------------------------

/// Area damage settings of one weapon (`battlefield.SplashWeapon`).
struct Blast<'a> {
    radius: f64,
    inner: f64,
    falloff: u8,  // 0 flat, 1 linear, 2 quadratic
    friendly: u8, // 0 none, 1 own, 2 all
    scale: f64,
    edge: f64,
    friendly_scale: f64,
    itself: bool,
    on_miss: bool,
    miss_scale: f64,
    least: f64,
    center: bool,
    groups: &'a [f64],
}

impl<'a> Blast<'a> {
    fn read(r: &[f64], groups: &'a [f64]) -> Option<Blast<'a>> {
        let choice = |v: f64| index(v, 3).map(|i| i as u8);
        Some(Blast {
            radius: r[0],
            inner: r[1],
            falloff: choice(r[2])?,
            scale: r[3],
            edge: r[4],
            friendly: choice(r[5])?,
            friendly_scale: r[6],
            itself: flag(r[7])?,
            on_miss: flag(r[8])?,
            miss_scale: r[9],
            least: r[10],
            center: flag(r[11])?,
            groups: section(groups, r[12], r[13], 1)?,
        })
    }

    fn factor(&self, distance: f64) -> f64 {
        if distance > self.radius + EPS {
            return 0.0;
        }
        if self.falloff == 0 || distance <= self.inner + EPS {
            return self.scale;
        }
        let span = self.radius - self.inner;
        if span <= 0.0 {
            return self.scale;
        }
        let t = pymin(1.0, pymax(0.0, (distance - self.inner) / span));
        if self.falloff == 1 {
            return self.scale + (self.edge - self.scale) * t;
        }
        let inv = 1.0 - t;
        self.edge + (self.scale - self.edge) * inv * inv
    }

    /// `blast_filter.allows`. Reserved words are negative, names are positive.
    fn allows(&self, b: &Profile) -> bool {
        self.groups.is_empty()
            || self.groups.iter().any(|&g| {
                if g == -1.0 {
                    b.footprint > 0.0
                } else if g == -2.0 {
                    b.footprint == 0.0
                } else if g == -3.0 {
                    b.water
                } else if g == -4.0 {
                    !b.water
                } else {
                    g == b.group || g == b.name
                }
            })
    }

    fn distance(&self, aim: [f64; 2], at: [f64; 2], b: &Profile) -> f64 {
        let (dx, dy) = ((at[0] - aim[0]).abs(), (at[1] - aim[1]).abs());
        if self.center {
            hypot2(dx, dy)
        } else if b.footprint != 0.0 {
            let half = b.footprint / 2.0;
            hypot2(pymax(0.0, dx - half), pymax(0.0, dy - half))
        } else {
            pymax(0.0, hypot2(dx, dy) - b.radius)
        }
    }
}

struct Body {
    id: u64,
    pos: [f64; 2],
    before: [f64; 2],
    hp: Num,
    inside: bool,
    owner: usize,
    spec: usize,
}

#[derive(Clone, Copy, PartialEq)]
enum Mode {
    Line,
    Ground,
    Pierce,
}

struct Missile {
    mode: Mode,
    incidental: Num,
    elapsed: f64, // whole ticks since launch
    landed: bool, // the nominal arrival tick has been reached
    duration: f64,
    origin: [f64; 2],
    struck: usize, // all units struck in earlier ticks, dead ones included
    reached: bool, // the aimed target is one of them
}

struct Fired<'a> {
    target: Option<usize>,
    source: Option<usize>,
    owner: usize,
    damage: Num,
    aim: [f64; 2],
    radius: f64,
    attacker: Option<usize>,
    blast: Option<usize>,
    struck: &'a [f64],
    flight: Option<Missile>,
}

/// Proposed hit: shot, amount, splash.
type Hit = (usize, Num, bool);

struct Tick<'a> {
    compensated: bool,
    specs: Vec<Profile<'a>>,
    blasts: Vec<Blast<'a>>,
    units: Vec<Body>,
    allies: &'a [u8],
    seats: usize,
    shots: Vec<Fired<'a>>,
    terrain: Option<Terrain<'a>>,
    out: Vec<f64>,
    due: Vec<Vec<Hit>>,
    order: Vec<usize>, // struck units, first proposal first
}

impl Tick<'_> {
    fn emit(&mut self, row: &[f64]) {
        self.out.extend_from_slice(row);
        self.out.resize(self.out.len() + OUT_STRIDE - row.len(), 0.0);
    }

    fn propose(&mut self, unit: usize, hit: Hit) {
        if self.due[unit].is_empty() {
            self.order.push(unit);
        }
        self.due[unit].push(hit);
    }

    fn allied(&self, a: usize, b: usize) -> bool {
        self.allies[a * self.seats + b] == 1
    }

    /// `Battlefield.splash` around `aim`. `part` places moving units within the tick.
    fn splash(
        &self,
        shot: &Fired,
        amount: Num,
        struck: Option<usize>,
        aim: [f64; 2],
        part: Option<f64>,
    ) -> Vec<(usize, Num)> {
        let (Some(blast), Some(attacker)) = (shot.blast, shot.attacker) else {
            return Vec::new();
        };
        let (blast, attacker) = (&self.blasts[blast], &self.specs[attacker]);
        let miss = if amount.v > 0.0 {
            1.0
        } else if blast.on_miss {
            blast.miss_scale
        } else {
            return Vec::new();
        };
        let mut hits = Vec::new();
        for (i, body) in self.units.iter().enumerate() {
            if Some(i) == struck || body.inside || body.hp.v <= 0.0 {
                continue;
            }
            if Some(i) == shot.source && !blast.itself {
                continue;
            }
            let friendly = if self.allied(shot.owner, body.owner) {
                if blast.friendly == 0 || (blast.friendly == 1 && body.owner != shot.owner) {
                    continue;
                }
                blast.friendly_scale
            } else {
                1.0
            };
            let spec = &self.specs[body.spec];
            if !can_target(attacker, spec) || !blast.allows(spec) {
                continue;
            }
            let at = part.map_or(body.pos, |p| along(body.before, body.pos, p));
            let factor = blast.factor(blast.distance(aim, at, spec));
            if factor <= 0.0 {
                continue;
            }
            let raw = damage(attacker, spec, self.compensated);
            let mut dealt = round9(raw.v * factor * friendly * miss);
            if blast.least > 0.0 && dealt < blast.least {
                dealt = blast.least;
            }
            if dealt > 0.0 {
                hits.push((i, Num::float(dealt)));
            }
        }
        hits.sort_by_key(|&(i, _)| self.units[i].id);
        hits
    }

    /// An ordinary shot: the aimed target is still within the impact radius, or not.
    fn land(&mut self, s: usize, shot: &Fired) {
        let direct = shot.target.filter(|&t| {
            let body = &self.units[t];
            !body.inside
                && shot.damage.v != 0.0
                && !(shot.radius >= 0.0
                    && hypot2(body.pos[0] - shot.aim[0], body.pos[1] - shot.aim[1]) > shot.radius)
        });
        match direct {
            Some(t) => self.propose(t, (s, shot.damage, false)),
            None => self.emit(&[OP_MISS, s as f64]),
        }
        let struck = direct.filter(|_| shot.damage.v > 0.0);
        for (unit, dealt) in self.splash(shot, shot.damage, struck, shot.aim, None) {
            self.propose(unit, (s, dealt, true));
        }
    }

    /// `Projectiles._contacts`: (moment, not the aimed target, id, unit, hit fraction).
    fn contacts(
        &self,
        shot: &Fired,
        m: &Missile,
        a: [f64; 2],
        b: [f64; 2],
        part: f64,
    ) -> Vec<(f64, bool, u64, usize, f64)> {
        let ground = m.mode == Mode::Ground;
        let swept = aabb(a, b, shot.radius);
        let mut hits = Vec::new();
        for (i, body) in self.units.iter().enumerate() {
            if body.inside || body.hp.v <= 0.0 || Some(i) == shot.source {
                continue;
            }
            let aside = Some(i) != shot.target;
            if (aside && m.incidental.v == 0.0) || shot.struck.contains(&(i as f64)) {
                continue;
            }
            let spec = &self.specs[body.spec];
            let half = spec.footprint / 2.0;
            let extent = if spec.footprint != 0.0 { half } else { spec.radius };
            let own = aabb(body.before, body.pos, extent);
            if !(own[2] >= swept[0] - EPS
                && own[0] <= swept[2] + EPS
                && own[3] >= swept[1] - EPS
                && own[1] <= swept[3] + EPS)
            {
                continue;
            }
            if self.allied(shot.owner, body.owner) {
                continue;
            }
            if !shot.attacker.is_some_and(|k| can_target(&self.specs[k], spec)) {
                continue;
            }
            let end = along(body.before, body.pos, part);
            let start = if ground { end } else { body.before };
            let radius = shot.radius + if spec.footprint != 0.0 { 0.0 } else { spec.radius };
            if let Some(hit) = first_hit(a, b, start, end, radius, half) {
                let moment = if ground { part } else { hit * part };
                hits.push((moment, aside, body.id, i, hit));
            }
        }
        // Both zeros compare equal here, as in a Python tuple. No moment is NaN.
        hits.sort_by(|x, y| {
            let moment = x.0.partial_cmp(&y.0).unwrap_or(std::cmp::Ordering::Equal);
            moment.then_with(|| (x.1, x.2).cmp(&(y.1, y.2)))
        });
        hits
    }

    /// `Projectiles._impact`. `code` tells Python which stored point `point` is.
    #[allow(clippy::too_many_arguments)]
    fn impact(
        &mut self,
        s: usize,
        shot: &Fired,
        m: &Missile,
        unit: Option<usize>,
        point: [f64; 2],
        code: f64,
        part: f64,
    ) -> Option<()> {
        let mut amount = Num::float(0.0);
        if let Some(i) = unit {
            if unit == shot.target {
                amount = shot.damage;
            } else {
                let body = &self.units[i];
                let attacker = &self.specs[shot.attacker?];
                amount = damage(attacker, &self.specs[body.spec], self.compensated);
                if let Some(terrain) = &self.terrain {
                    amount = terrain.adjust(m.origin, along(body.before, body.pos, part), amount)?;
                }
                let v = amount.v * m.incidental.v;
                amount = if amount.int && m.incidental.int {
                    Num { v, int: true }
                } else {
                    Num::float(round9(v))
                };
            }
            self.propose(i, (s, amount, false));
        }
        let struck = unit.filter(|_| amount.v > 0.0);
        let extras = self.splash(shot, amount, struck, point, Some(part));
        let result = if unit.is_some() && unit == shot.target {
            0.0
        } else if unit.is_some() || !extras.is_empty() {
            1.0
        } else {
            2.0
        };
        let n = extras.len() as f64;
        let who = unit.map_or(-1.0, |i| i as f64);
        self.emit(&[
            OP_IMPACT, s as f64, who, amount.v, amount.flag(), code, point[0], point[1], part, n, result,
        ]);
        for (i, dealt) in extras {
            self.emit(&[OP_SPLASH, s as f64, i as f64, dealt.v, dealt.flag()]);
            self.propose(i, (s, dealt, true));
        }
        Some(())
    }

    /// `Projectiles.advance` for a missile launched in an earlier tick.
    fn fly(&mut self, s: usize, shot: &Fired, m: &Missile) -> Option<()> {
        let part = pymin(1.0, m.duration - (m.elapsed - 1.0));
        // 0: a computed point, 1: exactly the aim, 2: exactly the origin.
        let at = |ticks: f64| {
            let f = ticks / m.duration;
            let code = if f >= 1.0 { 1.0 } else if f <= 0.0 { 2.0 } else { 0.0 };
            (along(m.origin, shot.aim, f), code)
        };
        let (mut a, mut b) = (at(m.elapsed - 1.0), at(m.elapsed));
        let ground = m.mode == Mode::Ground;
        if ground {
            a = (shot.aim, 1.0);
            b = a;
        }
        let hits = if ground && !m.landed {
            Vec::new()
        } else {
            self.contacts(shot, m, a.0, b.0, part)
        };
        let (mut struck, mut reached, mut stopped) = (m.struck, m.reached, false);
        for (moment, aside, _, unit, hit) in hits {
            let code = if hit >= 1.0 { b.1 } else if hit <= 0.0 { a.1 } else { 0.0 };
            self.impact(s, shot, m, Some(unit), along(a.0, b.0, hit), code, moment)?;
            struck += 1;
            reached |= !aside;
            if m.mode != Mode::Pierce {
                stopped = true;
                break;
            }
        }
        if !stopped {
            if !m.landed {
                self.emit(&[OP_KEEP, s as f64]);
                return Some(());
            }
            if struck == 0 {
                self.impact(s, shot, m, None, shot.aim, 1.0, part)?;
            }
        }
        if m.mode == Mode::Pierce {
            self.emit(&[OP_END, s as f64, struck as f64]);
        }
        if !reached {
            self.emit(&[OP_MISS, s as f64]);
        }
        Some(())
    }

    /// All proposals come first, on the common positions and HP, then the wounds.
    fn run(mut self) -> Option<Vec<f64>> {
        let shots = std::mem::take(&mut self.shots);
        for (s, shot) in shots.iter().enumerate() {
            match &shot.flight {
                Some(m) => self.fly(s, shot, m)?,
                None => self.land(s, shot),
            }
        }
        let mut fallen = Vec::new();
        for unit in std::mem::take(&mut self.order) {
            let mut hp = self.units[unit].hp;
            for (s, dealt, splash) in std::mem::take(&mut self.due[unit]) {
                let actual = hp.min(dealt);
                hp = hp.sub(actual);
                let over = dealt.sub(actual);
                self.emit(&[
                    OP_DAMAGE, s as f64, unit as f64, actual.v, actual.flag(), over.v, over.flag(),
                    hp.v, hp.flag(), f64::from(u8::from(splash)),
                ]);
                if actual.v != 0.0 && hp.v == 0.0 {
                    fallen.push((s, unit));
                }
            }
        }
        for (s, unit) in fallen {
            self.emit(&[OP_FALLEN, s as f64, unit as f64]);
        }
        Some(self.out)
    }
}

struct Tables<'a> {
    specs: &'a [f64],
    terms: &'a [f64],
    blasts: &'a [f64],
    groups: &'a [f64],
    ids: &'a [u64],
    units: &'a [f64],
    allies: &'a [u8],
    shots: &'a [f64],
    struck: &'a [f64],
    rule: &'a [f64],
    heights: &'a [f64],
    width: usize,
    height: usize,
}

fn settle(flags: u32, t: &Tables) -> Option<Vec<f64>> {
    if flags & !COMPENSATED_SUM != 0 || !finite(t.groups) || !finite(t.struck) {
        return None;
    }
    let specs = Profile::all(t.specs, t.terms)?;
    rows(t.blasts, BLAST_STRIDE)?;
    let blasts: Vec<Blast> = t
        .blasts
        .chunks_exact(BLAST_STRIDE)
        .map(|r| Blast::read(r, t.groups))
        .collect::<Option<_>>()?;
    let seats = (0..=t.allies.len()).find(|n| n * n >= t.allies.len())?;
    if seats * seats != t.allies.len() || t.allies.iter().any(|&v| v > 1) {
        return None;
    }
    let n = rows(t.units, UNIT_STRIDE)?;
    if n != t.ids.len() {
        return None;
    }
    let units: Vec<Body> = t
        .units
        .chunks_exact(UNIT_STRIDE)
        .zip(t.ids)
        .map(|(r, &id)| {
            Some(Body {
                id,
                pos: [r[0], r[1]],
                before: [r[2], r[3]],
                hp: Num::read(r[4], r[5], INT_MAX)?,
                inside: flag(r[6])?,
                owner: index(r[7], seats)?,
                spec: index(r[8], specs.len())?,
            })
        })
        .collect::<Option<_>>()?;
    rows(t.shots, SHOT_STRIDE)?;
    let shots: Vec<Fired> = t
        .shots
        .chunks_exact(SHOT_STRIDE)
        .map(|r| {
            let flight = if flag(r[0])? {
                let mode = [Mode::Line, Mode::Ground, Mode::Pierce][index(r[11], 3)?];
                if r[14] < 1.0 || r[14].fract() != 0.0 || r[16] <= 0.0 || r[8] < 0.0 {
                    return None;
                }
                Some(Missile {
                    mode,
                    incidental: Num::read(r[12], r[13], 1.0)?,
                    elapsed: r[14],
                    landed: flag(r[15])?,
                    duration: r[16],
                    origin: [r[17], r[18]],
                    struck: count(r[21])?,
                    reached: flag(r[22])?,
                })
            } else {
                None
            };
            Some(Fired {
                target: maybe(r[1], n)?,
                source: maybe(r[2], n)?,
                owner: index(r[3], seats)?,
                damage: Num::read(r[4], r[5], INT_MAX)?,
                aim: [r[6], r[7]],
                radius: r[8],
                attacker: maybe(r[9], specs.len())?,
                blast: maybe(r[10], blasts.len())?,
                struck: section(t.struck, r[19], r[20], 1)?,
                flight,
            })
        })
        .collect::<Option<_>>()?;
    let terrain = Terrain::read(t.rule, t.heights, t.width, t.height)?;
    Tick {
        compensated: flags & COMPENSATED_SUM != 0,
        due: units.iter().map(|_| Vec::new()).collect(),
        specs,
        blasts,
        units,
        allies: t.allies,
        seats,
        shots,
        terrain,
        out: Vec::new(),
        order: Vec::new(),
    }
    .run()
}

// ---------------------------------------------------------------------------
// C surface. Same conventions as C ABI v1 (abi.md): lengths in elements, null only
// with length 0, output untouched on error, no unwinding, no retained state.
// ---------------------------------------------------------------------------

/// Checks output `(address, length)` against alignment, size and every input span.
macro_rules! disjoint {
    ($out:expr, $no:expr; $($p:expr, $n:expr, $t:ty);+ $(;)?) => {{
        let out = span_of::<f64>($out as usize, $no)?;
        $(if out.overlaps(span_of::<$t>($p as usize, $n)?) { return None; })+
    }};
}

/// Version of this group of functions, currently 1.
#[no_mangle]
pub extern "C" fn aoes_combat_version() -> u32 {
    COMBAT_VERSION
}

/// `combat.damage` for `np / 2` pairs of `[attacker, defender]` spec rows.
///
/// Writes `[value, is_int]` per pair, so `no` must equal `np`. Returns 1, or -1 on
/// any invalid argument with `out` untouched.
///
/// # Safety
/// Every pointer with a non-zero length must be valid for that many elements for the
/// whole call: initialized and unwritten inputs, a writable and unshared `out`.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_combat_damage(
    flags: u32,
    specs: *const f64,
    ns: usize,
    terms: *const f64,
    nt: usize,
    pairs: *const u64,
    np: usize,
    out: *mut f64,
    no: usize,
) -> i32 {
    guard(|| {
        let run = || {
            disjoint!(out, no; specs, ns, f64; terms, nt, f64; pairs, np, u64);
            // SAFETY: forwarded from this function's contract, spans checked above.
            let (specs, terms, pairs) =
                unsafe { (input(specs, ns)?, input(terms, nt)?, input(pairs, np)?) };
            if flags & !COMPENSATED_SUM != 0 || np % 2 != 0 || no != np {
                return None;
            }
            let specs = Profile::all(specs, terms)?;
            let mut buf = Vec::new();
            buf.try_reserve_exact(no).ok()?;
            for pair in pairs.chunks_exact(2) {
                let at = |i: u64| specs.get(usize::try_from(i).ok()?);
                let dealt = damage(at(pair[0])?, at(pair[1])?, flags & COMPENSATED_SUM != 0);
                buf.extend([dealt.v, dealt.flag()]);
            }
            // SAFETY: `out` holds `no == buf.len()` doubles, disjoint from all inputs.
            unsafe { write_out(out, &buf) };
            Some(1)
        };
        run().unwrap_or(AOES_ERR)
    })
}

/// `Battlefield.adjust_at`: writes `[value, is_int]` (`no == 2`). Returns 1 or -1.
///
/// `rule` is `[high, low, threshold, min_damage]`; `heights` is row-major.
///
/// # Safety
/// As for [`aoes_combat_damage`].
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_combat_elevate(
    value: f64,
    is_int: u8,
    rule: *const f64,
    nr: usize,
    heights: *const f64,
    nh: usize,
    width: usize,
    height: usize,
    ox: f64,
    oy: f64,
    px: f64,
    py: f64,
    out: *mut f64,
    no: usize,
) -> i32 {
    guard(|| {
        let run = || {
            disjoint!(out, no; rule, nr, f64; heights, nh, f64);
            // SAFETY: forwarded from this function's contract, spans checked above.
            let (rule, heights) = unsafe { (input(rule, nr)?, input(heights, nh)?) };
            if no != 2 || !finite(&[ox, oy, px, py]) {
                return None;
            }
            let amount = Num::read(value, f64::from(is_int), INT_MAX)?;
            let terrain = Terrain::read(rule, heights, width, height)??;
            let dealt = terrain.adjust([ox, oy], [px, py], amount)?;
            // SAFETY: `out` holds two doubles, disjoint from all inputs.
            unsafe { write_out(out, &[dealt.v, dealt.flag()]) };
            Some(1)
        };
        run().unwrap_or(AOES_ERR)
    })
}

/// `deviation.miss_point`: writes `[x, y]` (`no == 2`). Returns 1 or -1.
///
/// # Safety
/// `out` must be valid for writes of `no` doubles and unshared during the call.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_combat_scatter(
    ox: f64,
    oy: f64,
    ax: f64,
    ay: f64,
    spread: f64,
    angle: f64,
    radial: f64,
    facing: i32,
    out: *mut f64,
    no: usize,
) -> i32 {
    guard(|| {
        let run = || {
            span_of::<f64>(out as usize, no)?;
            if no != 2 {
                return None;
            }
            let p = miss_point([ox, oy], [ax, ay], spread, angle, radial, f64::from(facing))?;
            // SAFETY: `out` holds two aligned, writable doubles by contract.
            unsafe { write_out(out, &p) };
            Some(1)
        };
        run().unwrap_or(AOES_ERR)
    })
}

/// Settles every shot and missile that acts in this tick.
///
/// Returns the number of rows of 11 doubles written, -2 when `no` is too small
/// (nothing is written, retry with more), or -1 on any invalid argument.
///
/// # Safety
/// As for [`aoes_combat_damage`].
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_combat_settle(
    flags: u32,
    specs: *const f64,
    ns: usize,
    terms: *const f64,
    nt: usize,
    blasts: *const f64,
    nb: usize,
    groups: *const f64,
    ng: usize,
    ids: *const u64,
    ni: usize,
    units: *const f64,
    nu: usize,
    allies: *const u8,
    na: usize,
    shots: *const f64,
    nf: usize,
    struck: *const f64,
    nk: usize,
    rule: *const f64,
    nr: usize,
    heights: *const f64,
    nh: usize,
    width: usize,
    height: usize,
    out: *mut f64,
    no: usize,
) -> i32 {
    guard(|| {
        let run = || {
            disjoint!(out, no; specs, ns, f64; terms, nt, f64; blasts, nb, f64;
                groups, ng, f64; ids, ni, u64; units, nu, f64; allies, na, u8;
                shots, nf, f64; struck, nk, f64; rule, nr, f64; heights, nh, f64);
            // SAFETY: forwarded from this function's contract, spans checked above.
            let tables = unsafe {
                Tables {
                    specs: input(specs, ns)?,
                    terms: input(terms, nt)?,
                    blasts: input(blasts, nb)?,
                    groups: input(groups, ng)?,
                    ids: input(ids, ni)?,
                    units: input(units, nu)?,
                    allies: input(allies, na)?,
                    shots: input(shots, nf)?,
                    struck: input(struck, nk)?,
                    rule: input(rule, nr)?,
                    heights: input(heights, nh)?,
                    width,
                    height,
                }
            };
            let buf = settle(flags, &tables)?;
            let count = i32::try_from(buf.len() / OUT_STRIDE).ok()?;
            if buf.len() > no {
                return Some(AOES_ERR_SPACE);
            }
            // SAFETY: `out` holds `no >= buf.len()` doubles, disjoint from all inputs.
            unsafe { write_out(out, &buf) };
            Some(count)
        };
        run().unwrap_or(AOES_ERR)
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ptr;

    const HEAD: [f64; 13] = [4.0, 1.0, 0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.45, 0.0, 0.25, 1.0, 2.0];

    fn spec(change: &[(usize, f64)], lists: [f64; 6]) -> Vec<f64> {
        let mut row = [&HEAD[..], &lists[..]].concat();
        for &(i, v) in change {
            row[i] = v;
        }
        row
    }

    fn unit(x: f64, hp: f64, owner: f64) -> [f64; UNIT_STRIDE] {
        [x, 1.0, x, 1.0, hp, 1.0, 0.0, owner, 0.0]
    }

    fn shot(target: f64, source: f64, dealt: f64, x: f64) -> Vec<f64> {
        let mut row = vec![0.0, target, source, 0.0, dealt, 1.0, x, 1.0, -1.0, -1.0, -1.0];
        row.resize(SHOT_STRIDE, 0.0);
        row
    }

    fn pair(specs: &[f64], terms: &[f64], flags: u32) -> Option<(f64, f64)> {
        let mut out = [0.0; 2];
        let pairs = [0u64, 1];
        // SAFETY: every pointer comes from a live slice of the given length.
        let rc = unsafe {
            aoes_combat_damage(
                flags, specs.as_ptr(), specs.len(), terms.as_ptr(), terms.len(),
                pairs.as_ptr(), 2, out.as_mut_ptr(), 2,
            )
        };
        (rc == 1).then_some((out[0], out[1]))
    }

    /// Settles with one plain spec row, two seats that are not allied, no blast.
    fn run(ids: &[u64], units: &[f64], shots: &[f64], out: &mut [f64]) -> i32 {
        let (specs, allies) = (spec(&[], [0.0; 6]), [1u8, 0, 0, 1]);
        let none = ptr::null::<f64>();
        // SAFETY: every pointer comes from a live slice, or is null with length 0.
        unsafe {
            aoes_combat_settle(
                0, specs.as_ptr(), specs.len(), none, 0, none, 0, none, 0, ids.as_ptr(), ids.len(),
                units.as_ptr(), units.len(), allies.as_ptr(), 4, shots.as_ptr(), shots.len(),
                none, 0, none, 0, none, 0, 0, 0, out.as_mut_ptr(), out.len(),
            )
        }
    }

    #[test]
    fn round9_matches_python() {
        // Generated with CPython's round(x, 9). The first two are exact decimal ties.
        for (x, expected) in [
            (0.0009765625, 0.000976562),
            (0.0029296875, 0.002929688),
            (0.1234567885, 0.123456788),
            (2.5, 2.5),
            (12345678.123456789, 12345678.123456789),
            (98765432109.875, 98765432109.875),
            (1e-12, 0.0),
            (5e-10, 1e-9),
            (4.9999999999e-10, 0.0),
            (7.5249999999999995, 7.525),
            (1.0 / 3.0, 0.333333333),
        ] {
            assert_eq!(round9(x).to_bits(), f64::to_bits(expected), "round({x:?}, 9)");
        }
        assert_eq!(round9(-0.0).to_bits(), (-0.0f64).to_bits());
    }

    #[test]
    fn ram_deals_two_plus_one_hundred_and_twenty_five() {
        // Paired classes: 4 for melee, 11 for buildings. Keys here are arbitrary labels.
        let terms = [4.0, 2.0, 1.0, 11.0, 125.0, 1.0, 4.0, 0.0, 1.0, 11.0, 0.0, 1.0];
        let ram = spec(&[(0, 2.0)], [0.0, 2.0, 0.0, 0.0, 0.0, 0.0]);
        let house = spec(&[(9, 2.0)], [0.0, 0.0, 2.0, 2.0, 0.0, 0.0]);
        assert_eq!(pair(&[ram, house].concat(), &terms, 0), Some((127.0, 1.0)));
        // Group bonus: the defender's group is key 7.
        let ram = spec(&[(0, 2.0)], [0.0, 0.0, 0.0, 0.0, 0.0, 1.0]);
        let house = spec(&[(11, 7.0)], [0.0; 6]);
        assert_eq!(pair(&[ram, house].concat(), &[7.0, 125.0, 1.0], 0), Some((127.0, 1.0)));
    }

    #[test]
    fn minimum_damage_is_the_integer_one() {
        let a = spec(&[(0, 0.5), (1, 0.0)], [0.0; 6]);
        assert_eq!(pair(&[a, spec(&[], [0.0; 6])].concat(), &[], 0), Some((1.0, 1.0)));
        let a = spec(&[(0, 5.0), (1, 0.0)], [0.0; 6]);
        assert_eq!(pair(&[a, spec(&[], [0.0; 6])].concat(), &[], 0), Some((5.0, 0.0)));
    }

    #[test]
    fn sum_follows_the_python_version() {
        let total = |compensated, items: &[Num]| {
            let mut sum = Sum::new(compensated);
            items.iter().for_each(|&i| sum.add(i));
            sum.finish()
        };
        let tenths = [Num::float(0.1); 10];
        assert_eq!(total(true, &tenths), Num::float(1.0));
        assert_eq!(total(false, &tenths), Num::float(0.9999999999999999));
        // Integers join a float sum without compensation.
        let mixed = [Num::float(1e16), ONE, Num::float(-1e16)];
        assert_eq!(total(true, &mixed), Num::float(0.0));
        assert_eq!(total(true, &[ONE, ONE]), Num { v: 2.0, int: true });
    }

    #[test]
    fn same_tick_hits_keep_order_overkill_and_deaths() {
        let units = [unit(1.0, 5.0, 0.0), unit(2.0, 7.0, 1.0)].concat();
        let shots = [shot(1.0, 0.0, 4.0, 2.0), shot(0.0, 1.0, 9.0, 1.0), shot(1.0, 0.0, 4.0, 2.0),
                     shot(1.0, 0.0, 4.0, 2.0), shot(-1.0, 0.0, 4.0, 2.0)].concat();
        let mut out = [f64::NAN; 7 * OUT_STRIDE];
        assert_eq!(run(&[8, 9], &units, &shots, &mut out), 7);
        let row = |i: usize| &out[i * OUT_STRIDE..i * OUT_STRIDE + 10];
        assert_eq!(row(0), [OP_MISS, 4.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]);
        assert_eq!(row(1), [OP_DAMAGE, 0.0, 1.0, 4.0, 1.0, 0.0, 1.0, 3.0, 1.0, 0.0]);
        assert_eq!(row(2), [OP_DAMAGE, 2.0, 1.0, 3.0, 1.0, 1.0, 1.0, 0.0, 1.0, 0.0]);
        assert_eq!(row(3), [OP_DAMAGE, 3.0, 1.0, 0.0, 1.0, 4.0, 1.0, 0.0, 1.0, 0.0]);
        assert_eq!(row(4), [OP_DAMAGE, 1.0, 0.0, 5.0, 1.0, 4.0, 1.0, 0.0, 1.0, 0.0]);
        assert_eq!(row(5)[..3], [OP_FALLEN, 2.0, 1.0]);
        assert_eq!(row(6)[..3], [OP_FALLEN, 1.0, 0.0]);
    }

    #[test]
    fn short_output_is_reported_and_left_untouched() {
        let mut out = [42.0; 2 * OUT_STRIDE - 1];
        let units = unit(1.0, 5.0, 0.0);
        assert_eq!(run(&[8], &units, &shot(0.0, -1.0, 9.0, 1.0), &mut out), AOES_ERR_SPACE);
        assert!(out.iter().all(|&v| v == 42.0));
        let mut out = [42.0; 2 * OUT_STRIDE];
        assert_eq!(run(&[8], &units, &shot(0.0, -1.0, 9.0, 1.0), &mut out), 2);
        assert_eq!(run(&[], &[], &[], &mut []), 0);
    }

    #[test]
    fn invalid_rows_are_rejected() {
        let good = unit(1.0, 5.0, 0.0);
        let mut out = [42.0; 4 * OUT_STRIDE];
        // hp NaN, fractional integer hp, odd flag, unknown seat, unknown spec row.
        for (i, v) in [(4, f64::NAN), (4, 1.5), (6, 2.0), (7, 2.0), (8, 1.0), (8, -1.0)] {
            let mut bad = good;
            bad[i] = v;
            assert_eq!(run(&[8], &bad, &shot(0.0, -1.0, 9.0, 1.0), &mut out), AOES_ERR);
        }
        // Unknown target, unknown weapon, a missile without duration.
        for change in [&[(1, 1.0)][..], &[(10, 0.0)], &[(0, 1.0), (14, 1.0), (8, 0.0)]] {
            let mut bad = shot(0.0, -1.0, 9.0, 1.0);
            for &(i, v) in change {
                bad[i] = v;
            }
            assert_eq!(run(&[8], &good, &bad, &mut out), AOES_ERR);
        }
        assert_eq!(run(&[8, 9], &good, &shot(0.0, -1.0, 9.0, 1.0), &mut out), AOES_ERR);
        assert!(out.iter().all(|&v| v == 42.0));
        // A list that leaves the term table, and unknown flag bits.
        let bad = spec(&[], [0.0, 2.0, 0.0, 0.0, 0.0, 0.0]);
        assert_eq!(pair(&[bad.clone(), bad].concat(), &[1.0, 1.0, 1.0], 0), None);
        let plain = spec(&[], [0.0; 6]);
        assert_eq!(pair(&[plain.clone(), plain].concat(), &[], 2), None);
    }

    #[test]
    fn bad_buffers_are_rejected_before_use() {
        let specs = [spec(&[], [0.0; 6]), spec(&[], [0.0; 6])].concat();
        let mut buf = specs.clone();
        let pairs = [0u64, 1];
        let base = buf.as_mut_ptr();
        // SAFETY: rejected calls never touch memory; the pointers stay inside `buf`.
        unsafe {
            let call = |s: *const f64, n, out: *mut f64, no| {
                aoes_combat_damage(0, s, n, ptr::null(), 0, pairs.as_ptr(), 2, out, no)
            };
            assert_eq!(call(ptr::null(), specs.len(), base, 2), AOES_ERR);
            assert_eq!(call(specs.as_ptr(), specs.len(), ptr::null_mut(), 2), AOES_ERR);
            assert_eq!(call(base, specs.len(), base.add(3), 2), AOES_ERR);
            assert_eq!(call(specs.as_ptr(), specs.len(), base.cast::<u8>().add(1).cast(), 2), AOES_ERR);
            assert_eq!(call(specs.as_ptr(), specs.len(), base, 1), AOES_ERR);
            assert_eq!(call(specs.as_ptr(), usize::MAX, base, 2), AOES_ERR);
            assert_eq!(aoes_combat_scatter(0.0, 0.0, 1.0, 1.0, 0.5, 1.0, 0.5, 1, base, 2), AOES_ERR);
            assert_eq!(aoes_combat_scatter(0.0, 0.0, 1.0, 1.0, 0.5, 0.5, 0.5, 0, base, 2), AOES_ERR);
        }
        assert_eq!(buf, specs);
    }

    #[test]
    fn shared_tile_edges_average_their_cells() {
        let heights = [0.0, 1.0, 3.0, 2.0, 2.0, 5.0];
        let t = Terrain::read(&[1.25, 0.75, 0.0, 1.0], &heights, 3, 2).unwrap().unwrap();
        assert_eq!(t.at([0.5, 0.5]), Some(0.0));
        assert_eq!(t.at([1.0, 0.5]), Some(0.5));
        assert_eq!(t.at([1.0, 1.0]), Some(1.25));
        assert_eq!(t.at([0.0, 1.0]), Some(1.0));
        assert_eq!(t.at([3.0, 0.5]), None);
        let up = t.adjust([2.5, 1.5], [0.5, 0.5], Num { v: 6.0, int: true });
        assert_eq!(up, Some(Num::float(7.5)));
        let level = t.adjust([0.5, 1.5], [1.5, 1.5], Num { v: 6.0, int: true });
        assert_eq!(level, Some(Num { v: 6.0, int: true }));
    }

    #[test]
    fn missiles_touch_discs_and_squares_on_first_contact() {
        let still = [5.0, 0.0];
        assert_eq!(first_hit([0.0, 0.0], [10.0, 0.0], still, still, 1.0, 0.0), Some(0.4));
        assert_eq!(first_hit([0.0, 0.0], [10.0, 0.0], still, still, 0.0, 2.0), Some(0.3));
        assert_eq!(first_hit([0.0, 3.0], [10.0, 3.0], still, still, 1.0, 0.0), None);
        assert_eq!(first_hit([5.0, 0.5], [9.0, 0.5], still, still, 1.0, 0.0), Some(0.0));
        // The target walks into the line of flight.
        let crossing = first_hit([0.0, 0.0], [10.0, 0.0], [5.0, 2.0], [5.0, -2.0], 1.0, 0.0);
        assert_eq!(crossing, Some(0.4071523309114741));
        assert_eq!(first_hit([0.0, 0.0], [10.0, 0.0], [5.0, 4.0], [5.0, 0.0], 1.0, 0.0), None);
    }
}
