//! Decisions of scripted and built-in controllers. Contract: `sim/native/ai.md`.
//!
//! These entry points extend the library without changing ABI v1. A compiled
//! program is immutable and lives in a registry, so an unknown or released
//! handle is an error and never a wild pointer. Everything else is passed in and
//! copied out, exactly as for the other kernels.

mod govern;
mod program;
mod twister;
mod vm;
mod xs;

use std::collections::HashMap;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

use crate::{guard, input, span_of, write_out, Span, AOES_ERR, AOES_ERR_SPACE};
use program::{Program, Value};
use twister::Twister;
use vm::{Machine, Script, Start, Stop};

/// Version of the `aoes_ai_*` entry points, independent of the ABI version.
pub const AI_VERSION: u32 = 2;
const MAX_PROGRAMS: usize = 4096;
const EXACT: i64 = 1 << 53;

struct Registry { next: u64, programs: Option<HashMap<u64, Arc<Program>>> }

static REGISTRY: Mutex<Registry> = Mutex::new(Registry { next: 1, programs: None });

/// The map is only touched by complete inserts and removes, so poisoning is harmless.
fn registry() -> MutexGuard<'static, Registry> {
    REGISTRY.lock().unwrap_or_else(PoisonError::into_inner)
}

fn find(handle: u64) -> Option<Arc<Program>> {
    registry().programs.as_ref()?.get(&handle).cloned()
}

fn register(program: Program) -> Option<u64> {
    let mut r = registry();
    let handle = r.next;
    let programs = r.programs.get_or_insert_with(HashMap::new);
    if programs.len() >= MAX_PROGRAMS {
        return None;
    }
    programs.insert(handle, Arc::new(program));
    r.next += 1;
    Some(handle)
}

fn value(tag: i64, word: i64, program: &Program) -> Option<Value> {
    Some(match tag {
        1 if word == 0 || word == 1 => Value::Bool(word == 1),
        2 if i32::try_from(word).is_ok() => Value::Int(word),
        3 if f64::from_bits(word as u64).is_finite() => Value::Float(f64::from_bits(word as u64)),
        4 if usize::try_from(word).is_ok_and(|i| i < program.strings.len()) => Value::Str(word as u32),
        _ => return None,
    })
}

fn words(v: Value) -> [i64; 2] {
    match v {
        Value::None => [0, 0],
        Value::Bool(b) => [1, i64::from(b)],
        Value::Int(n) => [2, n],
        Value::Float(x) => [3, x.to_bits() as i64],
        Value::Str(s) => [4, i64::from(s)],
    }
}

/// `[log bytes, (tag, word) per global, number of arrays, (length, cells...) each]`
fn script(raw: &[i64], program: &Program) -> Option<Script> {
    let (&log, rest) = raw.split_first()?;
    let n = program.globals.len();
    if rest.len() < 2 * n + 1 {
        return None;
    }
    let (globals, rest) = rest.split_at(2 * n);
    let globals: Vec<Value> =
        globals.chunks_exact(2).map(|w| value(w[0], w[1], program)).collect::<Option<_>>()?;
    let (&count, mut rest) = rest.split_first()?;
    let mut arrays = Vec::new();
    for _ in 0..count {
        let (&len, tail) = rest.split_first()?;
        let len = usize::try_from(len).ok().filter(|&len| len <= tail.len())?;
        let (cells, tail) = tail.split_at(len);
        arrays.push(cells.iter().map(|&c| i32::try_from(c).ok()).collect::<Option<Vec<i32>>>()?);
        rest = tail;
    }
    if !rest.is_empty() || count < 0 {
        return None;
    }
    Some(Script {
        global_touched: vec![false; globals.len()], array_touched: vec![false; arrays.len()],
        globals, arrays, log_before: usize::try_from(log).ok()?, log: Vec::new(), messages: Vec::new(),
        default_reads: 0,
    })
}

const HEAD: usize = 8;

struct Buffers<'a> {
    head: &'a [i64], goals: &'a [i32], strategic: &'a [i32], timers: &'a [i64], disabled: &'a [u8],
    random: &'a [u32], script: &'a [i64], script_random: &'a [u32],
}

fn generator(raw: &[u32]) -> Option<Option<Twister>> {
    if raw.is_empty() { Some(None) } else { Twister::load(raw).map(Some) }
}

fn section(out: &mut Vec<i64>, tag: i64, rows: impl IntoIterator<Item = i64>) {
    let at = out.len();
    out.extend([tag, 0]);
    out.extend(rows);
    if out.len() == at + 2 {
        out.truncate(at);
    } else {
        out[at + 1] = (out.len() - at - 2) as i64;
    }
}

fn run_core(program: &Program, b: &Buffers) -> Option<Vec<i64>> {
    let (head, players) = if program.hosted {
        let (&word, head) = b.head.split_last()?;
        let bits = u32::try_from(word).ok()?;
        // One nibble per lobby number: present, active, two stance bits.
        for i in 0..8 {
            if !matches!((bits >> (4 * i)) & 15, 0 | 1 | 3 | 5 | 7 | 13 | 15) {
                return None;
            }
        }
        (head, bits)
    } else {
        (b.head, 0)
    };
    let &[ms, seconds, roll, pc, stop, left, fast, calls] = <&[i64; HEAD]>::try_from(head).ok()?;
    let rules = program.rules.len() as i64;
    let clock = (0..=EXACT).contains(&ms) && (0..=EXACT).contains(&seconds);
    if !clock || !(0..stop).contains(&pc) || stop > rules || !(0..=4_000_000).contains(&left)
        || !(0..=1).contains(&fast) || calls < 0 || i32::try_from(roll).is_err()
        || !Machine::banks_fit(program, b.goals.len(), b.strategic.len())
        || b.disabled.len() != program.rules.len() || b.disabled.iter().any(|&d| d > 1)
        || b.timers.len() % 2 != 0
    {
        return None;
    }
    let script = if b.script.is_empty() { None } else { Some(script(b.script, program)?) };
    let mut m = Machine::new(program, Start {
        ms, seconds, roll, pc, stop, left, fast: fast == 1, calls, players,
        goals: b.goals, strategic: b.strategic,
        timers: b.timers, disabled: b.disabled, random: generator(b.random)?, script,
        script_random: generator(b.script_random)?,
    });
    let reason: Stop = m.scan();
    // The command the caller has to run, or else the last one that ran here.
    let word = if reason == Stop::Foreign { m.cause } else { m.op };
    let mut out = vec![reason as i64, m.pc(), m.left, m.last, m.roll, m.calls, word, m.visited, m.ran as i64];
    for (tag, bank) in [(1, &m.goals), (2, &m.strategic)] {
        section(&mut out, tag, bank.order.iter().flat_map(|&k| [i64::from(k), i64::from(bank.values[k as usize])]));
    }
    section(&mut out, 3, m.timer_log.iter().flatten().copied());
    section(&mut out, 4, m.newly_disabled.iter().copied());
    section(&mut out, 5, m.fired.iter().copied());
    section(&mut out, 6, m.counted().flat_map(|(op, n)| [op, n]));
    section(&mut out, 7, m.events.iter().flatten().copied());
    section(&mut out, 8, m.loops.iter().flat_map(|&(pc, n)| [pc, n]));
    for (tag, drew, rng) in [(9, m.drew[0], &m.random), (10, m.drew[1], &m.script_random)] {
        if let (true, Some(rng)) = (drew, rng) {
            let mut state = Vec::new();
            rng.store(&mut state);
            section(&mut out, tag, state);
        }
    }
    if let Some(s) = &m.script {
        section(&mut out, 11, (0..s.globals.len()).filter(|&i| s.global_touched[i]).flat_map(|i| {
            let [tag, word] = words(s.globals[i]);
            [i as i64, tag, word]
        }));
        for (i, cells) in s.arrays.iter().enumerate().filter(|(i, _)| s.array_touched[*i]) {
            section(&mut out, 12, std::iter::once(i as i64).chain(cells.iter().map(|&c| i64::from(c))));
        }
        section(&mut out, 13, s.log.iter().map(|&n| i64::from(n)));
        section(&mut out, 14, s.messages.iter().flat_map(|&v| words(v)));
        section(&mut out, 15, (s.default_reads != 0).then_some(s.default_reads));
    }
    Some(out)
}

fn finite(values: &[f64], range: f64) -> bool {
    values.iter().all(|v| v.abs() <= range)
}

/// An output is valid memory apart from all inputs.
fn apart<T>(out: *const T, len: usize, inputs: &[Option<Span>]) -> bool {
    span_of::<T>(out as usize, len)
        .is_some_and(|o| inputs.iter().all(|i| i.is_some_and(|i| !i.overlaps(o))))
}

fn span<T>(items: &[T]) -> Option<Span> {
    span_of::<T>(items.as_ptr() as usize, items.len())
}

/// Copies a result out if it fits and returns its length.
///
/// # Safety
/// `out` must satisfy the contract of [`write_out`] for `len` elements.
unsafe fn deliver<T: Copy>(rows: &[T], out: *mut T, len: usize) -> i32 {
    if rows.len() > len {
        return AOES_ERR_SPACE;
    }
    let Ok(count) = i32::try_from(rows.len()) else { return AOES_ERR };
    // SAFETY: checked by the caller, and the length was checked above.
    unsafe { write_out(out, rows) };
    count
}

macro_rules! some {
    ($e:expr) => { match $e { Some(v) => v, None => return AOES_ERR } };
}

#[no_mangle]
pub extern "C" fn aoes_ai_version() -> u32 {
    AI_VERSION
}

/// Compiles one seat's program. Returns 1 and writes its handle, or -1.
///
/// # Safety
/// Each pointer must be valid for its length, and `out` for one `u64`.
#[no_mangle]
pub unsafe extern "C" fn aoes_ai_compile(
    src: *const i64, ns: usize, blob: *const u8, nb: usize, out: *mut u64, no: usize,
) -> i32 {
    guard(|| {
        // SAFETY: the caller guarantees both inputs for their lengths.
        let (src, blob) = unsafe { (some!(input(src, ns)), some!(input(blob, nb))) };
        if no != 1 || !apart(out, no, &[span(src), span(blob)]) {
            return AOES_ERR;
        }
        let handle = some!(program::decode(src, blob).and_then(register));
        // SAFETY: `out` was checked for one element, apart from the inputs.
        unsafe { write_out(out, &[handle]) };
        1
    })
}

/// Releases a handle. Returns 1, or -1 if it is unknown.
#[no_mangle]
pub extern "C" fn aoes_ai_release(handle: u64) -> i32 {
    guard(|| match registry().programs.as_mut().and_then(|p| p.remove(&handle)) {
        Some(_) => 1,
        None => AOES_ERR,
    })
}

/// Optional PER layout. The first words are stretch estimates
/// (see Program::spans), followed by the named register string IDs.
///
/// # Safety
/// `out` must be valid for `no` elements.
#[no_mangle]
pub unsafe extern "C" fn aoes_ai_spans(handle: u64, out: *mut i64, no: usize) -> i32 {
    guard(|| {
        if !apart(out, no, &[]) {
            return AOES_ERR;
        }
        let p = some!(find(handle));
        let mut rows = p.spans();
        rows.extend(p.named.iter().map(|&id| i64::from(id)));
        // SAFETY: `out` was checked for `no` elements.
        unsafe { deliver(&rows, out, no) }
    })
}

/// Writes one word per rule (1 if it can start natively), then the string of
/// each script-named strategic register. Returns the number of words.
///
/// # Safety
/// `out` must be valid for `no` elements.
#[no_mangle]
pub unsafe extern "C" fn aoes_ai_layout(handle: u64, out: *mut i64, no: usize) -> i32 {
    guard(|| {
        if !apart(out, no, &[]) {
            return AOES_ERR;
        }
        let p = some!(find(handle));
        let rows: Vec<i64> = p.rules.iter().map(|r| i64::from(r.native_start))
            .chain(p.named.iter().map(|&id| i64::from(id))).collect();
        // SAFETY: `out` was checked for `no` elements.
        unsafe { deliver(&rows, out, no) }
    })
}

/// Runs rules until one needs the caller. Returns the words written, -1 or -2.
///
/// # Safety
/// Each pointer must be valid for its length.
#[allow(clippy::too_many_arguments)]
#[no_mangle]
pub unsafe extern "C" fn aoes_ai_scan(
    handle: u64, head: *const i64, nh: usize, goals: *const i32, ng: usize,
    strategic: *const i32, ns: usize, timers: *const i64, nt: usize, disabled: *const u8, nd: usize,
    random: *const u32, nr: usize, script: *const i64, nx: usize, script_random: *const u32, nq: usize,
    out: *mut i64, no: usize,
) -> i32 {
    guard(|| {
        // SAFETY: the caller guarantees every input for its length.
        let b = unsafe {
            Buffers {
                head: some!(input(head, nh)), goals: some!(input(goals, ng)),
                strategic: some!(input(strategic, ns)), timers: some!(input(timers, nt)),
                disabled: some!(input(disabled, nd)), random: some!(input(random, nr)),
                script: some!(input(script, nx)), script_random: some!(input(script_random, nq)),
            }
        };
        let inputs = [span(b.head), span(b.goals), span(b.strategic), span(b.timers), span(b.disabled),
                      span(b.random), span(b.script), span(b.script_random)];
        if !apart(out, no, &inputs) {
            return AOES_ERR;
        }
        let program = some!(find(handle));
        let rows = some!(run_core(&program, &b));
        // SAFETY: `out` was checked for `no` elements, apart from the inputs.
        unsafe { deliver(&rows, out, no) }
    })
}

/// Shortlists building sites. Returns the words written (3 per point), -1 or -2.
///
/// # Safety
/// Each pointer must be valid for its length.
#[allow(clippy::too_many_arguments)]
#[no_mangle]
pub unsafe extern "C" fn aoes_ai_sites(
    head: *const i64, nh: usize, real: *const f64, nr: usize, buildable: *const u8, nb: usize,
    shore: *const u8, nl: usize, occupied: *const i32, nc: usize, margin: *const i32, nm: usize,
    enemies: *const f64, ne: usize, defenses: *const f64, nd: usize, out: *mut f64, no: usize,
) -> i32 {
    guard(|| {
        // SAFETY: the caller guarantees every input for its length.
        let (head, real, buildable, shore, occupied, margin, enemies, defenses) = unsafe {
            (some!(input(head, nh)), some!(input(real, nr)), some!(input(buildable, nb)),
             some!(input(shore, nl)), some!(input(occupied, nc)), some!(input(margin, nm)),
             some!(input(enemies, ne)), some!(input(defenses, nd)))
        };
        let inputs = [span(head), span(real), span(buildable), span(shore), span(occupied), span(margin),
                      span(enemies), span(defenses)];
        let &[width, height, facing, origin, row, radius, w, h] = some!(<&[i64; 8]>::try_from(head).ok());
        let &[cx, cy, danger, exposure] = some!(<&[f64; 4]>::try_from(real).ok());
        let limit = govern::RANGE;
        let side = 1..=limit as i64;
        let near = |n: i64| n.abs() <= limit as i64;
        let shapes = side.contains(&width) && side.contains(&height) && near(origin) && near(row)
            && (0..=256).contains(&radius) && (1..=64).contains(&w) && (1..=64).contains(&h)
            && (facing == 1 || facing == -1) && occupied.len() % 2 == 0 && margin.len() % 2 == 0
            && enemies.len() % 2 == 0 && defenses.len() % 4 == 0;
        if !shapes || !crate::mask_ok(buildable, width as usize, height as usize)
            || !(shore.is_empty() || crate::mask_ok(shore, width as usize, height as usize))
            || !finite(real, limit) || !finite(enemies, limit) || !finite(defenses, limit)
            || !apart(out, no, &inputs)
        {
            return AOES_ERR;
        }
        let rows = govern::Site {
            buildable, shore: (!shore.is_empty()).then_some(shore), width, height, occupied, margin, facing,
            origin, row, radius, size: [w, h], center: [cx, cy], danger, enemies, exposure, defenses,
        }.search().concat();
        // SAFETY: `out` was checked for `no` elements, apart from the inputs.
        unsafe { deliver(&rows, out, no) }
    })
}

/// Splits workers over four resources. `counts` is `[count, wood, capacity*4, held*4]`.
/// Writes four quotas and the first-chosen order. Returns the words written, -1 or -2.
///
/// # Safety
/// Each pointer must be valid for its length.
#[no_mangle]
pub unsafe extern "C" fn aoes_ai_quotas(
    weights: *const f64, nw: usize, counts: *const i64, nc: usize, out: *mut i64, no: usize,
) -> i32 {
    guard(|| {
        // SAFETY: the caller guarantees both inputs for their lengths.
        let (weights, counts) = unsafe { (some!(input(weights, nw)), some!(input(counts, nc))) };
        if weights.len() != 4 || counts.len() != 10 || !finite(weights, 1e15)
            || counts.iter().any(|n| !(0..=1_000_000).contains(n))
            || !apart(out, no, &[span(weights), span(counts)])
        {
            return AOES_ERR;
        }
        let (mut rows, order) = govern::quotas(weights, &counts[2..6], &counts[6..], counts[0], counts[1]);
        rows.extend(order);
        // SAFETY: `out` was checked for `no` elements, apart from the inputs.
        unsafe { deliver(&rows, out, no) }
    })
}

/// Chooses an attack target per unit. Returns the words written, -1 or -2.
///
/// # Safety
/// Each pointer must be valid for its length.
#[no_mangle]
pub unsafe extern "C" fn aoes_ai_targets(
    units: *const f64, nu: usize, rivals: *const f64, nr: usize, out: *mut i64, no: usize,
) -> i32 {
    guard(|| {
        // SAFETY: the caller guarantees both inputs for their lengths.
        let (units, rivals) = unsafe { (some!(input(units, nu)), some!(input(rivals, nr))) };
        if units.len() % govern::UNIT != 0 || rivals.len() % govern::RIVAL != 0
            || !finite(units, govern::RANGE) || !finite(rivals, govern::RANGE)
            || !apart(out, no, &[span(units), span(rivals)])
        {
            return AOES_ERR;
        }
        // SAFETY: `out` was checked for `no` elements, apart from the inputs.
        unsafe { deliver(&govern::targets(units, rivals), out, no) }
    })
}

#[cfg(test)]
mod tests;
