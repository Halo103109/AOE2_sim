//! Research, civilization modifiers and upgrade effects.
//!
//! An optional extension of the C ABI v1 with its own version number and its own
//! `aoes_research_*` symbols. The kernels mirror these Python functions:
//! - [`profile`]: `Rules.profile` / `civilizations.derive`,
//! - [`admit`]: the checks of `economy._queue` for a research order,
//! - [`convert`]: the unit, queue and population part of `economy._complete_tech`,
//! - [`reach`]: the fixed point of `progression.reachable_items`.
//!
//! All inputs are flat `u64` word streams, read with bounds checks. Python keeps
//! `int` and `float` apart (they print and hash differently), so a number is two
//! words: tag 0 and an `i64`, or tag 1 and the bits of an `f64`. An integer must
//! stay within 2^53, where the conversion to `f64` is exact. Anything else is
//! reported as [`UNSUPPORTED`], never rounded. The layouts are in `research.md`.

use super::{guard, input, scratch, span_of, write_out, AOES_ERR};

/// Version of this extension, independent of the base ABI version.
pub const RESEARCH_VERSION: u32 = 1;
/// A value is outside the exact range of this kernel. The caller must use Python.
pub const UNSUPPORTED: i32 = -3;
/// The rules themselves refuse this input. Python raises the matching exception.
pub const INVALID: i32 = -4;

const EXACT: i64 = 1 << 53;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fail {
    Malformed,
    Unsupported,
    Invalid,
}

impl Fail {
    fn code(self) -> i32 {
        match self {
            Fail::Malformed => AOES_ERR,
            Fail::Unsupported => UNSUPPORTED,
            Fail::Invalid => INVALID,
        }
    }
}

type Res<T> = Result<T, Fail>;

// ---------------------------------------------------------------------------
// Python numbers
// ---------------------------------------------------------------------------

/// A Python number: exact small integer or finite double.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Num {
    Int(i64),
    Real(f64),
}

use Num::{Int, Real};

impl Num {
    fn f(self) -> f64 {
        match self {
            Int(v) => v as f64,
            Real(v) => v,
        }
    }

    fn int(v: i64) -> Res<Num> {
        if (-EXACT..=EXACT).contains(&v) {
            Ok(Int(v))
        } else {
            Err(Fail::Unsupported)
        }
    }

    fn real(v: f64) -> Res<Num> {
        if v.is_finite() {
            Ok(Real(v))
        } else {
            Err(Fail::Unsupported)
        }
    }

    fn add(self, other: Num) -> Res<Num> {
        match (self, other) {
            (Int(a), Int(b)) => Num::int(a.checked_add(b).ok_or(Fail::Unsupported)?),
            _ => Num::real(self.f() + other.f()),
        }
    }

    fn sub(self, other: Num) -> Res<Num> {
        match (self, other) {
            (Int(a), Int(b)) => Num::int(a.checked_sub(b).ok_or(Fail::Unsupported)?),
            _ => Num::real(self.f() - other.f()),
        }
    }

    fn mul(self, other: Num) -> Res<Num> {
        match (self, other) {
            (Int(a), Int(b)) => Num::int(a.checked_mul(b).ok_or(Fail::Unsupported)?),
            _ => Num::real(self.f() * other.f()),
        }
    }

    /// `floor(value + 0.5)`, always an integer.
    fn round(self) -> Res<Num> {
        let v = (self.f() + 0.5).floor();
        if v.abs() <= EXACT as f64 {
            Ok(Int(v as i64))
        } else {
            Err(Fail::Unsupported)
        }
    }

    fn is_int_from(self, minimum: i64) -> bool {
        matches!(self, Int(v) if v >= minimum)
    }

    fn push(self, out: &mut Vec<u64>) {
        match self {
            Int(v) => out.extend([0, v as u64]),
            Real(v) => out.extend([1, v.to_bits()]),
        }
    }
}

// ---------------------------------------------------------------------------
// Word stream
// ---------------------------------------------------------------------------

struct Reader<'a> {
    words: &'a [u64],
    at: usize,
}

impl<'a> Reader<'a> {
    fn new(words: &'a [u64]) -> Self {
        Reader { words, at: 0 }
    }

    fn word(&mut self) -> Res<u64> {
        let v = *self.words.get(self.at).ok_or(Fail::Malformed)?;
        self.at += 1;
        Ok(v)
    }

    /// A row count. Each row takes at least one word, so it is bounded by the
    /// words left and cannot drive a huge allocation.
    fn count(&mut self) -> Res<usize> {
        let v = usize::try_from(self.word()?).map_err(|_| Fail::Malformed)?;
        if v > self.words.len() - self.at {
            return Err(Fail::Malformed);
        }
        Ok(v)
    }

    fn index(&mut self, end: usize) -> Res<usize> {
        let v = usize::try_from(self.word()?).map_err(|_| Fail::Malformed)?;
        if v < end {
            Ok(v)
        } else {
            Err(Fail::Malformed)
        }
    }

    fn flag(&mut self) -> Res<bool> {
        Ok(self.index(2)? == 1)
    }

    fn signed(&mut self) -> Res<i64> {
        let v = self.word()? as i64;
        if (-EXACT..=EXACT).contains(&v) {
            Ok(v)
        } else {
            Err(Fail::Malformed)
        }
    }

    fn num(&mut self) -> Res<Num> {
        match self.word()? {
            0 => Ok(Int(self.signed()?)),
            1 => {
                let v = f64::from_bits(self.word()?);
                if v.is_finite() {
                    Ok(Real(v))
                } else {
                    Err(Fail::Malformed)
                }
            }
            _ => Err(Fail::Malformed),
        }
    }

    fn costs(&mut self) -> Res<[i64; 4]> {
        Ok([self.signed()?, self.signed()?, self.signed()?, self.signed()?])
    }

    fn list<T>(&mut self, mut row: impl FnMut(&mut Self) -> Res<T>) -> Res<Vec<T>> {
        let n = self.count()?;
        (0..n).map(|_| row(self)).collect()
    }

    fn end(&self) -> Res<()> {
        if self.at == self.words.len() {
            Ok(())
        } else {
            Err(Fail::Malformed)
        }
    }
}

// ---------------------------------------------------------------------------
// Rules
// ---------------------------------------------------------------------------

/// Attribute numbers, shared with `ATTRIBUTES` in `research.py`.
const HP: usize = 0;
const ATTACK: usize = 1;
const ARMOR: usize = 2;
const SHIELD: usize = 3;
const SPEED: usize = 5;
const REACH: usize = 6;
const SECONDS: usize = 7;
const RELOAD: usize = 9;
const ACCURACY: usize = 11;
const CAPACITY: usize = 12;
const GARRISON: usize = 13;
const HOUSING: usize = 15;
const SHOTS: usize = 16;
const WORK: usize = 17;
const STATS: usize = 18;

fn integral(attr: usize) -> bool {
    attr == HP || (CAPACITY..=SHOTS).contains(&attr)
}

#[derive(Clone)]
struct Spec {
    group: usize,
    footprint: bool,
    gathers: bool,
    pierce: bool,
    pop: bool,
    minimum: Num,
    stats: [Num; STATS],
    cost: [i64; 4],
    attacks: Vec<(u64, Num)>,
    armors: Vec<(u64, Num)>,
    touched: bool,
}

#[derive(Clone, Copy)]
enum Target {
    Type(usize),
    Tech(usize),
    Group(usize),
}

struct Effect {
    targets: Vec<Target>,
    add: Vec<(usize, Num)>,
    multiply: Vec<(usize, Num)>,
    cost: Vec<(usize, Num)>,
}

struct Tech {
    seconds: Num,
    cost: [i64; 4],
    touched: bool,
}

struct Change {
    groups: Vec<Target>,
    changes: Vec<(usize, Num)>,
    upgrades: Vec<(usize, usize)>,
    effects: Vec<Effect>,
    rates: Vec<(usize, Num)>,
    supplies: Vec<(usize, i64)>,
}

struct Rules {
    derived: bool,
    types: Vec<Spec>,
    techs: Vec<Tech>,
    changes: Vec<Change>,
    rates: [Num; 4],
    supplies: Vec<i64>,
}

struct Faction {
    disabled: Vec<bool>,
    lines: Vec<(usize, usize)>,
    effects: Vec<Effect>,
    rates: Vec<(usize, Num)>,
    supplies: Vec<(usize, i64)>,
    triggers: Vec<(usize, Vec<Effect>)>,
}

fn read_target(r: &mut Reader, types: usize, techs: usize, groups: usize) -> Res<Target> {
    match r.word()? {
        0 => Ok(Target::Type(r.index(types)?)),
        1 => Ok(Target::Tech(r.index(techs)?)),
        2 => Ok(Target::Group(r.index(groups)?)),
        _ => Err(Fail::Malformed),
    }
}

fn read_effect(r: &mut Reader, types: usize, techs: usize, groups: usize) -> Res<Effect> {
    let pair = |r: &mut Reader| Ok((r.index(STATS)?, r.num()?));
    Ok(Effect {
        targets: r.list(|r| read_target(r, types, techs, groups))?,
        add: r.list(pair)?,
        multiply: r.list(pair)?,
        cost: r.list(|r| Ok((r.index(4)?, r.num()?)))?,
    })
}

struct Sizes {
    types: usize,
    techs: usize,
    groups: usize,
    supplies: usize,
}

fn read_rules(words: &[u64]) -> Res<(Rules, Sizes)> {
    let mut r = Reader::new(words);
    let derived = r.flag()?;
    let (types, techs, groups, supplies) = (r.count()?, r.count()?, r.count()?, r.count()?);
    let class = |r: &mut Reader| Ok((r.word()?, r.num()?));
    let mut specs = Vec::with_capacity(types);
    for _ in 0..types {
        let group = r.index(groups)?;
        let (footprint, gathers, pierce, pop) = (r.flag()?, r.flag()?, r.flag()?, r.flag()?);
        let minimum = r.num()?;
        let mut stats = [Int(0); STATS];
        for v in &mut stats {
            *v = r.num()?;
        }
        specs.push(Spec {
            group,
            footprint,
            gathers,
            pierce,
            pop,
            minimum,
            stats,
            cost: r.costs()?,
            attacks: r.list(class)?,
            armors: r.list(class)?,
            touched: false,
        });
    }
    let (mut rows, mut changes) = (Vec::with_capacity(techs), Vec::with_capacity(techs));
    for _ in 0..techs {
        rows.push(Tech { seconds: r.num()?, cost: r.costs()?, touched: false });
        changes.push(Change {
            groups: r.list(|r| read_target(r, types, 0, groups))?,
            changes: r.list(|r| Ok((r.index(REACH + 1)?, r.num()?)))?,
            upgrades: r.list(|r| Ok((r.index(types)?, r.index(types)?)))?,
            effects: r.list(|r| read_effect(r, types, techs, groups))?,
            rates: r.list(|r| Ok((r.index(4)?, r.num()?)))?,
            supplies: r.list(|r| Ok((r.index(supplies)?, r.signed()?)))?,
        });
    }
    let rates = [r.num()?, r.num()?, r.num()?, r.num()?];
    let mut stocks = Vec::with_capacity(supplies);
    for _ in 0..supplies {
        stocks.push(r.signed()?);
    }
    r.end()?;
    let rules = Rules { derived, types: specs, techs: rows, changes, rates, supplies: stocks };
    Ok((rules, Sizes { types, techs, groups, supplies }))
}

fn read_faction(words: &[u64], n: &Sizes) -> Res<Faction> {
    let mut r = Reader::new(words);
    let mut disabled = vec![false; n.types + n.techs];
    for id in r.list(|r| r.index(n.types + n.techs))? {
        disabled[id] = true;
    }
    let effect = |r: &mut Reader| read_effect(r, n.types, n.techs, n.groups);
    let faction = Faction {
        disabled,
        lines: r.list(|r| Ok((r.index(n.types)?, r.index(n.types)?)))?,
        effects: r.list(effect)?,
        rates: r.list(|r| Ok((r.index(4)?, r.num()?)))?,
        supplies: r.list(|r| Ok((r.index(n.supplies)?, r.signed()?)))?,
        triggers: r.list(|r| Ok((r.index(n.techs)?, r.list(effect)?)))?,
    };
    r.end()?;
    Ok(faction)
}

// ---------------------------------------------------------------------------
// Modifiers
// ---------------------------------------------------------------------------

fn lookup(rows: &[(usize, Num)], key: usize) -> Option<Num> {
    rows.iter().find(|row| row.0 == key).map(|row| row.1)
}

impl Spec {
    /// `Spec.__post_init__` for the fields a modifier can reach.
    fn check(&self) -> Res<()> {
        let s = &self.stats;
        let whole = [HP, CAPACITY, SHOTS].iter().all(|&k| s[k].is_int_from(1))
            && (GARRISON..=HOUSING).all(|k| s[k].is_int_from(0));
        let floors = (0..WORK).all(|k| {
            integral(k) || s[k].f() >= if k == ARMOR || k == SHIELD { -10000.0 } else { 0.0 }
        });
        let weapon = s[RELOAD].f() > 0.0
            && s[ACCURACY].f() <= 1.0
            && self.minimum.f() <= s[REACH].f();
        let still = !self.footprint || (s[SPEED].f() == 0.0 && !self.pop);
        let classes = self.attacks.iter().chain(&self.armors).all(|row| row.1.f() >= -65536.0);
        let work = s[WORK].f();
        let worker = work > 0.0 && (work == 1.0 || (self.gathers && !self.footprint));
        if whole && floors && weapon && still && classes && worker && self.cost.iter().all(|&q| q >= 0) {
            Ok(())
        } else {
            Err(Fail::Invalid)
        }
    }

    /// `Rules.apply`: flat modifiers of a technology, without rounding.
    fn flat(&mut self, changes: &[(usize, Num)]) -> Res<()> {
        for &(attr, v) in changes {
            self.stats[attr] = self.stats[attr].add(v)?;
        }
        if let Some(delta) = lookup(changes, ATTACK) {
            let primary = if self.pierce { 3 } else { 4 };
            for row in self.attacks.iter_mut().filter(|row| row.0 == primary) {
                row.1 = row.1.add(delta)?;
            }
        }
        let gain = |attr| lookup(changes, attr).unwrap_or(Int(0));
        self.armour(gain(SHIELD), gain(ARMOR))?;
        self.touched = true;
        self.check()
    }

    /// Adds to every class, like Python: an unrelated class still gets `+ 0`.
    fn armour(&mut self, pierce: Num, melee: Num) -> Res<()> {
        for row in &mut self.armors {
            row.1 = row.1.add(match row.0 {
                3 => pierce,
                4 => melee,
                _ => Int(0),
            })?;
        }
        Ok(())
    }

    /// `Effect.changes` for a unit or building.
    fn modify(&mut self, e: &Effect) -> Res<()> {
        let old = self.stats;
        let mut changed = [false; STATS];
        for attr in 0..STATS {
            let (add, scale) = (lookup(&e.add, attr), lookup(&e.multiply, attr));
            if add.is_none() && scale.is_none() {
                continue;
            }
            if attr == WORK && (add.is_some() || self.footprint || !self.gathers) {
                return Err(Fail::Invalid);
            }
            let v = old[attr].mul(scale.unwrap_or(Int(1)))?.add(add.unwrap_or(Int(0)))?;
            self.stats[attr] = if integral(attr) {
                v.round()?
            } else if attr == WORK {
                Real(v.f())
            } else {
                v
            };
            changed[attr] = true;
        }
        discount(&mut self.cost, &e.cost)?;
        if changed[ATTACK] {
            let delta = self.stats[ATTACK].sub(old[ATTACK])?;
            let primary = if self.pierce { 3 } else { 4 };
            for row in self.attacks.iter_mut().filter(|row| row.0 == primary) {
                row.1 = row.1.add(delta)?;
            }
        }
        if changed[ARMOR] || changed[SHIELD] {
            let pierce = self.stats[SHIELD].sub(old[SHIELD])?;
            let melee = self.stats[ARMOR].sub(old[ARMOR])?;
            self.armour(pierce, melee)?;
        }
        self.touched = true;
        self.check()
    }
}

fn discount(cost: &mut [i64; 4], factors: &[(usize, Num)]) -> Res<()> {
    if factors.is_empty() {
        return Ok(());
    }
    for (i, q) in cost.iter_mut().enumerate() {
        if let Int(v) = Int(*q).mul(lookup(factors, i).unwrap_or(Int(1)))?.round()? {
            *q = v;
        }
    }
    Ok(())
}

impl Tech {
    fn modify(&mut self, e: &Effect) -> Res<()> {
        if e.add.iter().chain(&e.multiply).any(|row| row.0 != SECONDS) {
            return Err(Fail::Invalid);
        }
        let (add, scale) = (lookup(&e.add, SECONDS), lookup(&e.multiply, SECONDS));
        if add.is_some() || scale.is_some() {
            self.seconds = self.seconds.mul(scale.unwrap_or(Int(1)))?.add(add.unwrap_or(Int(0)))?;
        }
        discount(&mut self.cost, &e.cost)?;
        self.touched = true;
        if self.seconds.f() >= 0.001 && self.cost.iter().all(|&q| q >= 0) {
            Ok(())
        } else {
            Err(Fail::Invalid)
        }
    }
}

/// Each effect reaches an item once, even if several of its targets name it.
fn apply(effects: &[Effect], types: &mut [Spec], techs: &mut [Tech]) -> Res<()> {
    for e in effects {
        for (id, spec) in types.iter_mut().enumerate() {
            if hits(&e.targets, id, spec.group) {
                spec.modify(e)?;
            }
        }
        for (id, tech) in techs.iter_mut().enumerate() {
            if e.targets.iter().any(|t| matches!(t, Target::Tech(k) if *k == id)) {
                tech.modify(e)?;
            }
        }
    }
    Ok(())
}

fn hits(targets: &[Target], id: usize, group: usize) -> bool {
    targets.iter().any(|t| match *t {
        Target::Type(k) => k == id,
        Target::Group(k) => k == group,
        Target::Tech(_) => false,
    })
}

fn adjust(rates: &mut [Num; 4], factors: &[(usize, Num)]) -> Res<()> {
    for &(k, v) in factors {
        rates[k] = rates[k].mul(v)?;
    }
    Ok(())
}

/// Python `dict` assignment: a known key keeps its position.
fn assign(lines: &mut Vec<(usize, usize)>, from: usize, to: usize) {
    match lines.iter_mut().find(|row| row.0 == from) {
        Some(row) => row.1 = to,
        None => lines.push((from, to)),
    }
}

fn resolve(lines: &[(usize, usize)], mut id: usize) -> Res<usize> {
    for _ in 0..=lines.len() {
        match lines.iter().find(|row| row.0 == id) {
            Some(row) => id = row.1,
            None => return Ok(id),
        }
    }
    Err(Fail::Invalid) // cyclic
}

/// Definitions of one seat after `researched`, in that order.
///
/// Per type: `touched`, 18 numbers, 4 costs, then the attack and armour values.
/// Per technology: `touched`, seconds, 4 costs. Then 4 rates, the supply amounts
/// and the resolved lines as a count and `types` pairs, padded with zeros.
pub fn profile(rules: &[u64], faction: &[u64], researched: &[u64]) -> Res<Vec<u64>> {
    let (Rules { derived, mut types, mut techs, changes, mut rates, mut supplies }, n) =
        read_rules(rules)?;
    let faction = read_faction(faction, &n)?;
    let mut lines = faction.lines;
    apply(&faction.effects, &mut types, &mut techs)?;
    adjust(&mut rates, &faction.rates)?;
    for &(k, amount) in &faction.supplies {
        supplies[k] = amount;
    }
    let mut seen = vec![false; n.techs];
    for &id in researched {
        let id = usize::try_from(id).ok().filter(|&id| id < n.techs).ok_or(Fail::Malformed)?;
        if derived && (faction.disabled[n.types + id] || seen[id]) {
            return Err(Fail::Invalid);
        }
        seen[id] = true;
        let tech = &changes[id];
        for (k, spec) in types.iter_mut().enumerate() {
            if hits(&tech.groups, k, spec.group) {
                spec.flat(&tech.changes)?;
            }
        }
        apply(&tech.effects, &mut types, &mut techs)?;
        for (_, effects) in faction.triggers.iter().filter(|row| row.0 == id) {
            apply(effects, &mut types, &mut techs)?;
        }
        adjust(&mut rates, &tech.rates)?;
        for &(k, amount) in &tech.supplies {
            match Num::int(supplies[k] + amount)? {
                Int(v) => supplies[k] = v,
                Real(_) => return Err(Fail::Malformed),
            }
        }
        for &(from, to) in &tech.upgrades {
            if !derived {
                // The plain profile keeps its lines flat as it goes.
                for row in lines.iter_mut().filter(|row| row.1 == from) {
                    row.1 = to;
                }
                assign(&mut lines, from, to);
            } else if !faction.disabled[to] {
                assign(&mut lines, from, to);
            }
        }
    }
    let mut out = Vec::new();
    for s in &types {
        out.push(u64::from(s.touched));
        s.stats.iter().for_each(|v| v.push(&mut out));
        out.extend(s.cost.iter().map(|&q| q as u64));
        s.attacks.iter().chain(&s.armors).for_each(|row| row.1.push(&mut out));
    }
    for t in &techs {
        out.push(u64::from(t.touched));
        t.seconds.push(&mut out);
        out.extend(t.cost.iter().map(|&q| q as u64));
    }
    rates.iter().for_each(|v| v.push(&mut out));
    out.extend(supplies.iter().map(|&v| v as u64));
    let tail = out.len() + 1 + 2 * n.types;
    out.push(lines.len() as u64);
    for &(from, to) in &lines {
        let to = if derived { resolve(&lines, from)? } else { to };
        out.extend([from as u64, to as u64]);
    }
    out.resize(tail, 0);
    Ok(out)
}

// ---------------------------------------------------------------------------
// Prerequisites
// ---------------------------------------------------------------------------

/// Item flags of one seat.
const COMPLETE: u8 = 1;
const RESEARCHED: u8 = 2;
const QUEUED: u8 = 4;
const DISABLED: u8 = 8;

struct Item<'a> {
    age: i64,
    new_age: i64,
    footprint: bool,
    water: bool,
    producers: &'a [u64],
    requires: &'a [u64],
    options: &'a [u64],
    needed: usize,
    bypass: &'a [u64],
}

/// `[types, techs, offset per item, rows...]`, types first. Only the rows that are
/// used are decoded.
struct Graph<'a> {
    words: &'a [u64],
    types: usize,
    items: usize,
}

impl<'a> Graph<'a> {
    fn new(words: &'a [u64]) -> Res<Self> {
        let mut r = Reader::new(words);
        let (types, techs) = (r.count()?, r.count()?);
        let items = types.checked_add(techs).ok_or(Fail::Malformed)?;
        if items > words.len() - 2 {
            return Err(Fail::Malformed);
        }
        Ok(Graph { words, types, items })
    }

    fn item(&self, id: usize) -> Res<Item<'a>> {
        if id >= self.items {
            return Err(Fail::Malformed);
        }
        let mut r = Reader::new(self.words);
        r.at = 2 + id;
        r.at = r.index(self.words.len())?;
        let (age, new_age) = (r.signed()?, r.signed()?);
        let (footprint, water) = (r.flag()?, r.flag()?);
        let producers = self.ids(&mut r)?;
        let requires = self.ids(&mut r)?;
        let options = self.ids(&mut r)?;
        let needed = usize::try_from(r.word()?).map_err(|_| Fail::Malformed)?;
        let bypass = self.ids(&mut r)?;
        Ok(Item { age, new_age, footprint, water, producers, requires, options, needed, bypass })
    }

    fn ids(&self, r: &mut Reader<'a>) -> Res<&'a [u64]> {
        let n = r.count()?;
        let row = &r.words[r.at..r.at + n];
        r.at += n;
        if row.iter().all(|&id| id < self.items as u64) {
            Ok(row)
        } else {
            Err(Fail::Malformed)
        }
    }

    fn aliases(&self, aliases: &[u64]) -> Res<()> {
        if aliases.len() == self.items && aliases.iter().all(|&id| id < self.items as u64) {
            Ok(())
        } else {
            Err(Fail::Malformed)
        }
    }
}

impl Item<'_> {
    /// `rules.prerequisites`: names that share an alias count once.
    fn ready(&self, aliases: &[u64], complete: impl Fn(usize) -> bool) -> bool {
        let real = |id: &u64| aliases[*id as usize];
        let have = |id: &u64| complete(real(id) as usize);
        if !self.requires.iter().all(have) {
            return false;
        }
        if self.options.is_empty() || self.bypass.iter().any(have) {
            return true;
        }
        let mut found: Vec<u64> = self.options.iter().filter(|id| have(id)).map(real).collect();
        found.sort_unstable();
        found.dedup();
        found.len() >= self.needed
    }
}

/// Verdicts of [`admit`], in the order Python tests them.
pub const ADMITTED: i32 = 0;
pub const QUEUE_UNAVAILABLE: i32 = 1;
pub const UNKNOWN_OR_OUTDATED: i32 = 2;
pub const DUPLICATE: i32 = 3;
pub const LOCKED: i32 = 4;
pub const RESOURCES: i32 = 5;

/// Judges one research order. `state` is `[unfinished, queue length, item, host
/// type, seat age, 4 costs, 4 stocks]`; an unknown item is any id past the last.
/// Nothing is paid here.
pub fn admit(graph: &[u64], aliases: &[u64], flags: &[u8], state: &[u64]) -> Res<i32> {
    let g = Graph::new(graph)?;
    g.aliases(aliases)?;
    if flags.len() != g.items || flags.iter().any(|&f| f > 15) {
        return Err(Fail::Malformed);
    }
    let mut r = Reader::new(state);
    let (unfinished, queued, id) = (r.flag()?, r.word()?, r.word()?);
    let (host, age) = (r.index(g.types)? as u64, r.signed()?);
    let (price, stock) = (r.costs()?, r.costs()?);
    r.end()?;
    if unfinished || queued >= 5 {
        return Ok(QUEUE_UNAVAILABLE);
    }
    let id = match usize::try_from(id) {
        Ok(id) if id >= g.types && id < g.items => id,
        _ => return Ok(UNKNOWN_OR_OUTDATED),
    };
    let item = g.item(id)?;
    if item.new_age != 0 && item.age != age {
        return Ok(UNKNOWN_OR_OUTDATED);
    }
    if flags[id] & (RESEARCHED | QUEUED) != 0 {
        return Ok(DUPLICATE);
    }
    let made_here = item.producers.iter().any(|&p| aliases[p as usize] == host);
    if !made_here
        || item.age > age
        || flags[id] & DISABLED != 0
        || aliases[id] != id as u64
        || !item.ready(aliases, |k| flags[k] & (COMPLETE | RESEARCHED) != 0)
    {
        return Ok(LOCKED);
    }
    if stock.iter().zip(&price).any(|(have, need)| have < need) {
        return Ok(RESOURCES);
    }
    Ok(ADMITTED)
}

/// Every item a seat can ever make. `state` is `[water allowed, has an age cap,
/// cap, starting types...]`. Returns one byte per item.
pub fn reach(graph: &[u64], aliases: &[u64], flags: &[u8], state: &[u64]) -> Res<Vec<u8>> {
    let g = Graph::new(graph)?;
    g.aliases(aliases)?;
    if flags.len() != g.items || flags.iter().any(|&f| f > 15) {
        return Err(Fail::Malformed);
    }
    let mut r = Reader::new(state);
    let (water, capped, cap) = (r.flag()?, r.flag()?, r.signed()?);
    let mut known = scratch(g.items, 0u8).ok_or(Fail::Malformed)?;
    while r.at < state.len() {
        known[r.index(g.types)?] = 1;
    }
    let items = (0..g.items).map(|id| g.item(id)).collect::<Res<Vec<_>>>()?;
    let mut age = if capped { cap } else { 1 };
    let mut moved = true;
    while moved {
        moved = false;
        for (id, item) in items.iter().enumerate() {
            let is_type = id < g.types;
            if known[id] != 0
                || flags[id] & DISABLED != 0
                || aliases[id] != id as u64
                || item.age > age
                || (is_type && !water && item.water)
            {
                continue;
            }
            let made = (is_type && item.footprint)
                || item.producers.iter().any(|&p| {
                    let site = aliases[p as usize] as usize;
                    known[site] != 0 && flags[site] & DISABLED == 0
                });
            if !made || !item.ready(aliases, |k| known[k] != 0) {
                continue;
            }
            known[id] = 1;
            moved = true;
            if item.new_age > age && (!capped || item.new_age <= cap) {
                age = item.new_age;
            }
        }
    }
    Ok(known)
}

// ---------------------------------------------------------------------------
// Upgrades of living units
// ---------------------------------------------------------------------------

/// Maps the units and queues of one seat onto its new definitions.
///
/// `kinds` has 8 words per type: `[alias, changed, old hp, new hp, old pop, new
/// pop, old housing, new housing]`. `old` values describe the type itself, `new`
/// values describe its alias, `changed` says that the two definitions differ.
/// `units` holds `[type, hp, finished, jobs, (item, pop) per job]` per unit; an
/// item past the last type is a technology and stays as it is.
///
/// The result has `[type, hp, changed, (item, pop) per job]` per unit and then the
/// signed changes of population, housing and reserved population.
pub fn convert(kinds: &[u64], units: &[u64]) -> Res<Vec<u64>> {
    if kinds.len() % 8 != 0 {
        return Err(Fail::Malformed);
    }
    let n = kinds.len() / 8;
    let mut table = Vec::with_capacity(n);
    let mut r = Reader::new(kinds);
    for _ in 0..n {
        let (alias, changed) = (r.index(n)?, r.flag()?);
        let mut v = [0i64; 6];
        for x in &mut v {
            *x = r.signed()?;
        }
        if v[0] < 1 || v[1] < 1 {
            return Err(Fail::Malformed);
        }
        table.push((alias, changed, v));
    }
    let (mut pop, mut housing, mut reserved) = (0i64, 0i64, 0i64);
    let sum = |total: i64, new: i64, old: i64| match Num::int(total + new - old)? {
        Int(v) => Ok(v),
        Real(_) => Err(Fail::Malformed),
    };
    let mut out = Vec::new();
    let mut r = Reader::new(units);
    while r.at < units.len() {
        let (alias, changed, v) = table[r.index(n)?];
        let (hp, finished) = (r.num()?, r.flag()?);
        out.push(alias as u64);
        scale_hp(hp, v[0], v[1])?.push(&mut out);
        out.push(u64::from(changed));
        pop = sum(pop, v[3], v[2])?;
        if finished {
            housing = sum(housing, v[5], v[4])?;
        }
        for _ in 0..r.count()? {
            let (item, held) = (r.word()?, r.signed()?);
            match usize::try_from(item).ok().and_then(|k| table.get(k)) {
                Some((alias, _, v)) => {
                    out.extend([*alias as u64, v[3] as u64]);
                    reserved = sum(reserved, v[3], held)?;
                }
                None => out.extend([item, held as u64]),
            }
        }
    }
    out.extend([pop as u64, housing as u64, reserved as u64]);
    Ok(out)
}

/// `max(1, new * hp / old)` in Python order, or the same value if nothing changed.
fn scale_hp(hp: Num, old: i64, new: i64) -> Res<Num> {
    if old == new {
        return Ok(hp);
    }
    // An exact product below 2^53 divides like Python's correctly rounded int / int.
    let v = Num::real(Int(new).mul(hp)?.f() / old as f64)?;
    Ok(if v.f() > 1.0 { v } else { Int(1) })
}

// ---------------------------------------------------------------------------
// C surface
// ---------------------------------------------------------------------------

/// Returns [`RESEARCH_VERSION`].
#[no_mangle]
pub extern "C" fn aoes_research_version() -> u32 {
    RESEARCH_VERSION
}

/// Runs a kernel over checked buffers and copies its result out on success.
///
/// # Safety
/// The contract of every entry point below: a buffer with a non-zero length is
/// valid for that many elements, inputs are initialized and not written during the
/// call, and nothing else accesses `out`.
unsafe fn run<const N: usize, T: Copy>(
    inputs: [(*const u64, usize); N],
    flags: (*const u8, usize),
    out: (*mut T, usize),
    kernel: impl FnOnce([&[u64]; N], &[u8]) -> Res<Vec<T>>,
) -> i32 {
    guard(|| {
        let Some(target) = span_of::<T>(out.0 as usize, out.1) else { return AOES_ERR };
        let mut slices: [&[u64]; N] = [&[]; N];
        for (slot, (ptr, len)) in slices.iter_mut().zip(inputs) {
            match span_of::<u64>(ptr as usize, len) {
                Some(span) if !target.overlaps(span) => {}
                _ => return AOES_ERR,
            }
            // SAFETY: forwarded from this function's contract.
            match unsafe { input(ptr, len) } {
                Some(words) => *slot = words,
                None => return AOES_ERR,
            }
        }
        match span_of::<u8>(flags.0 as usize, flags.1) {
            Some(span) if !target.overlaps(span) => {}
            _ => return AOES_ERR,
        }
        // SAFETY: as above.
        let Some(flags) = (unsafe { input(flags.0, flags.1) }) else { return AOES_ERR };
        match kernel(slices, flags) {
            Ok(buf) if buf.len() == out.1 => {
                // SAFETY: `out` passed `span_of` for exactly `buf.len()` elements,
                // is writable by contract and disjoint from every input.
                unsafe { write_out(out.0, &buf) };
                1
            }
            Ok(_) => AOES_ERR,
            Err(fail) => fail.code(),
        }
    })
}

const NO_FLAGS: (*const u8, usize) = (std::ptr::null(), 0);

/// See [`profile`]. Returns 1, or -1, [`UNSUPPORTED`] or [`INVALID`] with `out`
/// untouched. `no` must be the exact result length.
///
/// # Safety
/// Each buffer with a non-zero length must be valid for that many elements for the
/// whole call. Inputs must be initialized and not written concurrently, and no
/// other thread may access `out`. Null is accepted only with length 0.
#[no_mangle]
pub unsafe extern "C" fn aoes_research_profile(
    rules: *const u64,
    nr: usize,
    faction: *const u64,
    nf: usize,
    researched: *const u64,
    nt: usize,
    out: *mut u64,
    no: usize,
) -> i32 {
    // SAFETY: forwarded from this function's contract.
    unsafe {
        run([(rules, nr), (faction, nf), (researched, nt)], NO_FLAGS, (out, no), |[r, f, t], _| {
            profile(r, f, t)
        })
    }
}

/// See [`admit`]. Returns the verdict (0 to 5) or a negative error.
///
/// # Safety
/// As for [`aoes_research_profile`].
#[no_mangle]
pub unsafe extern "C" fn aoes_research_admit(
    graph: *const u64,
    ng: usize,
    aliases: *const u64,
    na: usize,
    flags: *const u8,
    nf: usize,
    state: *const u64,
    ns: usize,
) -> i32 {
    let mut verdict = [AOES_ERR];
    // SAFETY: forwarded from this function's contract; `verdict` is a live local.
    let status = unsafe {
        run([(graph, ng), (aliases, na), (state, ns)], (flags, nf), (verdict.as_mut_ptr(), 1),
            |[g, a, s], f| admit(g, a, f, s).map(|v| vec![v]))
    };
    if status == 1 {
        verdict[0]
    } else {
        status
    }
}

/// See [`reach`]. `no` must equal the item count. Returns 1 or a negative error.
///
/// # Safety
/// As for [`aoes_research_profile`].
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_research_reach(
    graph: *const u64,
    ng: usize,
    aliases: *const u64,
    na: usize,
    flags: *const u8,
    nf: usize,
    state: *const u64,
    ns: usize,
    out: *mut u8,
    no: usize,
) -> i32 {
    // SAFETY: forwarded from this function's contract.
    unsafe {
        run([(graph, ng), (aliases, na), (state, ns)], (flags, nf), (out, no), |[g, a, s], f| {
            reach(g, a, f, s)
        })
    }
}

/// See [`convert`]. `no` must be the exact result length. Returns 1 or a negative error.
///
/// # Safety
/// As for [`aoes_research_profile`].
#[no_mangle]
pub unsafe extern "C" fn aoes_research_convert(
    kinds: *const u64,
    nk: usize,
    units: *const u64,
    nu: usize,
    out: *mut u64,
    no: usize,
) -> i32 {
    // SAFETY: forwarded from this function's contract.
    unsafe { run([(kinds, nk), (units, nu)], NO_FLAGS, (out, no), |[k, u], _| convert(k, u)) }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ptr::null;

    fn w(v: i64) -> u64 {
        v as u64
    }

    fn real(v: f64) -> [u64; 2] {
        [1, v.to_bits()]
    }

    /// Two techs (ids 2, 3) made by building 0; 3 needs 2. Type 1 is a unit of 0.
    fn graph() -> Vec<u64> {
        let rows: [&[u64]; 4] = [
            &[1, 0, 1, 0, 0, 0, 0, 1, 0],
            &[2, 0, 0, 0, 1, 0, 0, 0, 1, 0],
            &[1, 2, 0, 0, 1, 0, 0, 0, 1, 0],
            &[2, 0, 0, 0, 1, 0, 1, 2, 0, 1, 0],
        ];
        let mut out = vec![2, 2];
        let mut at = 6;
        for row in rows {
            out.push(at);
            at += row.len() as u64;
        }
        out.extend(rows.concat());
        out
    }

    const SELF: [u64; 4] = [0, 1, 2, 3];

    fn judge(item: u64, age: u64, queue: u64, flags: [u8; 4], food: u64) -> i32 {
        admit(&graph(), &SELF, &flags, &[0, queue, item, 0, age, 100, 0, 0, 0, food, 0, 0, 0]).unwrap()
    }

    #[test]
    fn numbers_follow_python_types_and_refuse_inexact_integers() {
        assert_eq!(Int(2).mul(Int(3)), Ok(Int(6)));
        assert_eq!(Int(2).mul(Real(1.5)), Ok(Real(3.0)));
        assert_eq!(Real(2.5).round(), Ok(Int(3)));
        assert_eq!(Int(-3).round(), Ok(Int(-3)));
        assert_eq!(Int(EXACT).add(Int(1)), Err(Fail::Unsupported));
        assert_eq!(Real(f64::MAX).mul(Int(2)), Err(Fail::Unsupported));
        assert_eq!(Real(1e300).round(), Err(Fail::Unsupported));
        assert!(matches!(Real(-0.0).add(Int(0)), Ok(Real(v)) if v.is_sign_positive()));
    }

    #[test]
    fn hp_keeps_its_share_with_a_floor_of_integer_one() {
        assert_eq!(scale_hp(Int(20), 40, 45), Ok(Real(22.5)));
        assert_eq!(scale_hp(Real(0.5), 40, 20), Ok(Int(1)));
        assert_eq!(scale_hp(Int(40), 40, 1), Ok(Int(1)));
        assert_eq!(scale_hp(Real(0.5), 40, 40), Ok(Real(0.5)));
        assert_eq!(scale_hp(Int(EXACT), 40, 41), Err(Fail::Unsupported));
    }

    #[test]
    fn admit_reports_the_first_refusal_in_python_order() {
        assert_eq!(judge(2, 1, 0, [1, 0, 0, 0], 100), ADMITTED);
        assert_eq!(judge(2, 1, 0, [1, 0, 0, 0], 99), RESOURCES);
        assert_eq!(judge(2, 1, 5, [1, 0, 0, 0], 100), QUEUE_UNAVAILABLE);
        assert_eq!(judge(1, 1, 0, [1, 0, 0, 0], 100), UNKNOWN_OR_OUTDATED);
        assert_eq!(judge(u64::MAX, 1, 0, [1, 0, 0, 0], 100), UNKNOWN_OR_OUTDATED);
        assert_eq!(judge(2, 2, 0, [1, 0, 2, 0], 100), UNKNOWN_OR_OUTDATED);
        assert_eq!(judge(3, 2, 0, [1, 0, 2, 4], 0), DUPLICATE);
        assert_eq!(judge(3, 2, 0, [1, 0, 0, 0], 100), LOCKED);
        assert_eq!(judge(3, 2, 0, [1, 0, 2, 8], 100), LOCKED);
        assert_eq!(judge(3, 2, 0, [1, 0, 2, 0], 100), ADMITTED);
    }

    #[test]
    fn reach_advances_ages_up_to_the_cap() {
        let run = |state: &[u64], flags: &[u8]| reach(&graph(), &SELF, flags, state).unwrap();
        assert_eq!(run(&[1, 0, 0, 0], &[0; 4]), [1, 1, 1, 1]);
        assert_eq!(run(&[1, 1, 1, 0], &[0; 4]), [1, 0, 1, 0]);
        assert_eq!(run(&[1, 0, 0, 0], &[0, 0, 8, 0]), [1, 0, 0, 0]);
    }

    #[test]
    fn convert_maps_units_queues_and_population() {
        // 0 becomes 1 (hp 40 -> 45, pop 1 -> 2), 1 stays.
        let kinds = [1, 1, 40, 45, 1, 2, 0, 0, 1, 0, 45, 45, 2, 2, 0, 0];
        let units = [0, 0, 20, 1, 2, 0, 1, 9, 0, 1, 0, 45, 1, 0];
        let hp = 22.5f64.to_bits();
        assert_eq!(convert(&kinds, &units).unwrap(),
                   [1, 1, hp, 1, 1, 2, 9, 0, 1, 0, 45, 0, 1, 0, 1]);
        assert_eq!(convert(&kinds, &[5]), Err(Fail::Malformed));
        assert_eq!(convert(&kinds[..9], &[]), Err(Fail::Malformed));
        assert_eq!(convert(&kinds, &[0, 0, 20, 1, u64::MAX]), Err(Fail::Malformed));
    }

    /// One archer type (hp 30, attack 4) and one tech that adds to hp and attack.
    fn small_rules(hp_gain: [u64; 2]) -> Vec<u64> {
        let mut v = vec![1, 1, 1, 1, 0]; // derived, 1 type, 1 tech, 1 group
        v.extend([0, 0, 0, 1, 1, 0, 0]); // archer: mobile, pierce, pop, minimum 0
        let ones = [HP, RELOAD, ACCURACY, CAPACITY, SHOTS];
        for attr in 0..STATS {
            match attr {
                HP => v.extend([0, 30]),
                ATTACK => v.extend([0, 4]),
                WORK => v.extend(real(1.0)),
                k => v.extend([0, u64::from(ones.contains(&k))]),
            }
        }
        v.extend([25, 0, 45, 0]);
        v.extend([2, 3, 0, 4, 21, 0, 2]); // pierce 4, class 21 +2
        v.extend([1, 4, 0, 0]);
        v.extend([0, 30, 100, 0, 50, 0]); // tech: 30 s, 100 food, 50 gold
        v.extend([0, 0, 0]); // no flat groups, changes or upgrades
        v.extend([1, 1, 2, 0]); // one effect on group 0
        v.extend([2, HP as u64, hp_gain[0], hp_gain[1], ATTACK as u64, 0, 1]);
        v.extend([0, 0]); // no multiply, no cost
        v.extend([0, 0]); // no rates, no supplies
        for _ in 0..4 {
            v.extend(real(0.35));
        }
        v
    }

    const NO_FACTION: [u64; 6] = [0; 6];

    #[test]
    fn profile_applies_effects_and_reports_rule_errors() {
        let out = profile(&small_rules([0, 5]), &NO_FACTION, &[0]).unwrap();
        assert_eq!(out[..5], [1, 0, 35, 0, 5]);
        let at = 1 + 2 * STATS + 4;
        assert_eq!(out[at..at + 6], [0, 5, 0, 2, 0, 0]); // pierce class only
        assert_eq!(profile(&small_rules([0, 5]), &NO_FACTION, &[]).unwrap()[0], 0);
        assert_eq!(profile(&small_rules([0, w(-40)]), &NO_FACTION, &[0]), Err(Fail::Invalid));
        assert_eq!(profile(&small_rules([0, 5]), &NO_FACTION, &[0, 0]), Err(Fail::Invalid));
        assert_eq!(profile(&small_rules([0, 5]), &NO_FACTION, &[1]), Err(Fail::Malformed));
        let huge = real(1e300);
        assert_eq!(profile(&small_rules(huge), &NO_FACTION, &[0]), Err(Fail::Unsupported));
        let blocked = [1, 1, 0, 0, 0, 0, 0]; // the technology is disabled
        assert_eq!(profile(&small_rules([0, 5]), &blocked, &[0]), Err(Fail::Invalid));
    }

    #[test]
    fn every_truncation_of_a_stream_is_refused() {
        let rules = small_rules([0, 5]);
        for end in 0..rules.len() {
            assert_eq!(profile(&rules[..end], &NO_FACTION, &[]), Err(Fail::Malformed), "{end}");
        }
        for end in 0..NO_FACTION.len() {
            assert_eq!(profile(&rules, &NO_FACTION[..end], &[]), Err(Fail::Malformed));
        }
        let g = graph();
        for end in 0..g.len() {
            assert!(reach(&g[..end], &SELF, &[0; 4], &[1, 0, 0, 0]).is_err(), "{end}");
        }
        let units = [0, 0, 20, 1, 1, 0, 1];
        let kinds = [0, 0, 40, 40, 1, 1, 0, 0];
        assert!(convert(&kinds, &units).is_ok());
        for end in 1..units.len() {
            assert_eq!(convert(&kinds, &units[..end]), Err(Fail::Malformed), "{end}");
        }
    }

    #[test]
    fn cyclic_lines_are_invalid() {
        assert_eq!(resolve(&[(0, 1), (1, 0)], 0), Err(Fail::Invalid));
        assert_eq!(resolve(&[(0, 1), (1, 2)], 0), Ok(2));
    }

    #[test]
    fn c_surface_checks_buffers_and_leaves_output_untouched() {
        let rules = small_rules([0, 5]);
        let want = profile(&rules, &NO_FACTION, &[0]).unwrap();
        let mut out = vec![777u64; want.len()];
        let call = |rules: *const u64, nr: usize, out: *mut u64, no: usize| {
            // SAFETY: every accepted pointer comes from a live buffer of its length;
            // null, misaligned and overlapping ones are refused before any access.
            unsafe { aoes_research_profile(rules, nr, NO_FACTION.as_ptr(), 6, [0u64].as_ptr(), 1, out, no) }
        };
        assert_eq!(call(null(), rules.len(), out.as_mut_ptr(), out.len()), AOES_ERR);
        assert_eq!(call(rules.as_ptr(), rules.len(), out.as_mut_ptr(), out.len() - 1), AOES_ERR);
        let shifted = (rules.as_ptr() as usize + 1) as *const u64;
        assert_eq!(call(shifted, rules.len() - 1, out.as_mut_ptr(), out.len()), AOES_ERR);
        assert_eq!(call(rules.as_ptr(), rules.len(), rules.as_ptr() as *mut u64, want.len()), AOES_ERR);
        assert!(out.iter().all(|&v| v == 777));
        assert_eq!(call(rules.as_ptr(), rules.len(), out.as_mut_ptr(), out.len()), 1);
        assert_eq!(out, want);
        assert_eq!(aoes_research_version(), 1);
    }
}
