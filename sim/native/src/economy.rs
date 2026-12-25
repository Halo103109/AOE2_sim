//! Resource and production arithmetic of `sim/economy.py`, `sim/construction.py`
//! and `sim/exchange.py`, with its own C symbols (`aoes_economy_*`).
//!
//! The kernels own no state and make no decisions about command legality or
//! technology. Quantities are `i64`, intermediate products are checked `i128`,
//! and every exact fraction stays a reduced rational. A value that cannot be
//! represented exactly returns [`UNSUPPORTED`], so the caller can use its own
//! arbitrary-precision path instead of a rounded or wrapped result.
//!
//! The contract is written out in `sim/native/economy.md`.

use super::{guard, input, span_of, write_out, AOES_ERR};

/// Version of the `aoes_economy_*` symbols, independent of `aoes_version`.
pub const ECONOMY_VERSION: u32 = 1;
/// Valid input outside the exactly representable range. Nothing is written.
pub const UNSUPPORTED: i32 = -3;

/// Food, wood, gold, stone.
const GOODS: usize = 4;
/// Work is counted in millionths of a resource.
const MICRO: i128 = 1_000_000;
/// Integers up to this size convert to `f64` without loss.
const EXACT: i128 = 1 << 53;

pub const POST_IN: usize = 3 * GOODS;
pub const POST_OUT: usize = 2 * GOODS;
pub const GATHER_IN: usize = 7;
pub const GATHER_OUT: usize = 5;
pub const REFUND_IN: usize = GOODS + 4;
pub const REPAIR_IN: usize = 24;
pub const REPAIR_OUT: usize = 15;
pub const AUDIT_ROW: usize = 11;

/// Why a kernel produced no result.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fault {
    Invalid,
    Range,
}

type Res<T> = Result<T, Fault>;

fn need(ok: bool) -> Res<()> {
    if ok {
        Ok(())
    } else {
        Err(Fault::Invalid)
    }
}

fn fit(value: Option<i128>) -> Res<i64> {
    value.and_then(|v| i64::try_from(v).ok()).ok_or(Fault::Range)
}

/// Half-even rounding at six decimals, as Python's `round(x, 6)`. Both work from
/// the exact binary value, so formatting is the portable way to agree on ties.
fn round6(value: f64) -> f64 {
    format!("{value:.6}").parse().unwrap_or(value)
}

/// Exact non-negative rational in lowest terms, like `fractions.Fraction`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Ratio {
    n: i128,
    d: i128,
}

impl Ratio {
    fn new(n: i128, d: i128) -> Ratio {
        let (mut a, mut b) = (n, d);
        while b != 0 {
            (a, b) = (b, a % b);
        }
        Ratio { n: n / a, d: d / a }
    }

    fn read(pair: &[i64]) -> Res<Ratio> {
        need(pair[0] >= 0 && pair[1] > 0)?;
        Ok(Ratio::new(pair[0].into(), pair[1].into()))
    }

    fn cross(self, other: Ratio) -> Res<(i128, i128)> {
        let left = self.n.checked_mul(other.d).ok_or(Fault::Range)?;
        let right = other.n.checked_mul(self.d).ok_or(Fault::Range)?;
        Ok((left, right))
    }

    fn add(self, other: Ratio) -> Res<Ratio> {
        let (left, right) = self.cross(other)?;
        let n = left.checked_add(right).ok_or(Fault::Range)?;
        Ok(Ratio::new(n, self.d.checked_mul(other.d).ok_or(Fault::Range)?))
    }

    /// `self - other` for `self >= other`.
    fn sub(self, other: Ratio) -> Res<Ratio> {
        let (left, right) = self.cross(other)?;
        need(left >= right)?;
        Ok(Ratio::new(left - right, self.d.checked_mul(other.d).ok_or(Fault::Range)?))
    }

    fn mul(self, other: Ratio) -> Res<Ratio> {
        let n = self.n.checked_mul(other.n).ok_or(Fault::Range)?;
        Ok(Ratio::new(n, self.d.checked_mul(other.d).ok_or(Fault::Range)?))
    }

    fn div(self, other: Ratio) -> Res<Ratio> {
        need(other.n > 0)?;
        self.mul(Ratio { n: other.d, d: other.n })
    }

    fn ceil(self) -> i128 {
        self.n / self.d + i128::from(self.n % self.d != 0)
    }

    /// Correctly rounded only while both terms are exact doubles.
    fn float(self) -> Res<f64> {
        if self.n > EXACT || self.d > EXACT {
            return Err(Fault::Range);
        }
        Ok(self.n as f64 / self.d as f64)
    }

    fn write(self, out: &mut [i64]) -> Res<()> {
        out[0] = fit(Some(self.n))?;
        out[1] = fit(Some(self.d))?;
        Ok(())
    }
}

/// How [`post`] changes the stock. Every mode adds the amounts to the ledger line.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    /// Debit all four resources, or nothing when any one is short.
    Pay,
    Credit,
    /// Ledger line only.
    Record,
    /// Debit without a balance check. The caller has already made it.
    Debit,
}

/// `[stock; 4] [ledger line; 4] [amount; 4]` to `[stock; 4] [ledger line; 4]`.
/// `None` means the payment is not affordable.
pub fn post(mode: Mode, row: &[i64]) -> Res<Option<[i64; POST_OUT]>> {
    need(row.len() == POST_IN)?;
    let (stock, rest) = row.split_at(GOODS);
    let (line, amount) = rest.split_at(GOODS);
    need(amount.iter().all(|&v| v >= 0))?;
    if mode == Mode::Pay && stock.iter().zip(amount).any(|(have, price)| have < price) {
        return Ok(None);
    }
    let mut out = [0i64; POST_OUT];
    for i in 0..GOODS {
        out[i] = match mode {
            Mode::Pay | Mode::Debit => stock[i].checked_sub(amount[i]),
            Mode::Credit => stock[i].checked_add(amount[i]),
            Mode::Record => Some(stock[i]),
        }
        .ok_or(Fault::Range)?;
        out[GOODS + i] = line[i].checked_add(amount[i]).ok_or(Fault::Range)?;
    }
    Ok(Some(out))
}

/// Micro-units per second of one worker: `round(rate * multiplier * 1000000)`.
pub fn labor(rate: f64, multiplier: f64) -> Res<i64> {
    need(rate.is_finite() && multiplier.is_finite() && rate >= 0.0 && multiplier >= 0.0)?;
    let micro = (rate * multiplier * 1_000_000.0).round_ties_even();
    if micro <= EXACT as f64 {
        Ok(micro as i64)
    } else {
        Err(Fault::Range)
    }
}

/// One worker tick at a site.
///
/// `[added, work, hz, capacity, cargo, amount, collected]` to
/// `[units, work, cargo, amount, collected]`. Whole units leave the accumulated
/// work only when loaded: a full load or an empty site keeps the remainder.
pub fn gather(row: &[i64]) -> Res<[i64; GATHER_OUT]> {
    need(row.len() == GATHER_IN)?;
    let [added, work, hz, capacity, cargo, amount, collected] =
        <[i64; GATHER_IN]>::try_from(row).map_err(|_| Fault::Invalid)?;
    need(added >= 0 && work >= 0 && hz > 0 && cargo >= 0 && capacity >= cargo && amount >= 0)?;
    let work = i128::from(added) + i128::from(work);
    let unit = i128::from(hz) * MICRO;
    let units = (work / unit).min(i128::from(capacity - cargo)).min(i128::from(amount));
    Ok([
        fit(Some(units))?,
        fit(Some(work - units * unit))?,
        fit(Some(i128::from(cargo) + units))?,
        fit(Some(i128::from(amount) - units))?,
        fit(Some(i128::from(collected) + units))?,
    ])
}

/// Production countdown of every queue head. Zero stays zero while a finished job waits.
pub fn clocks(ticks: &[i64]) -> Res<Vec<i64>> {
    let mut out = super::scratch(ticks.len(), 0i64).ok_or(Fault::Invalid)?;
    for (slot, &left) in out.iter_mut().zip(ticks) {
        *slot = if left > 0 { left - 1 } else { left };
    }
    Ok(out)
}

/// Hit points after one tick of construction, and whether the maximum was reached.
pub fn raise(hp: f64, max: f64, ticks: i64) -> Res<(f64, bool)> {
    need(hp.is_finite() && max.is_finite() && ticks > 0)?;
    if i128::from(ticks) > EXACT {
        return Err(Fault::Range);
    }
    let next = hp + (max - 1.0) / ticks as f64;
    Ok(if next < max { (next, false) } else { (max, true) })
}

/// Adds an extra builder's share. Returns the kept remainder and the whole ticks (0 or 1).
pub fn assist(row: &[i64]) -> Res<([i64; 2], i32)> {
    need(row.len() == 4)?;
    let one = Ratio { n: 1, d: 1 };
    let mut sum = Ratio::read(&row[..2])?.add(Ratio::read(&row[2..])?)?;
    let whole = sum.n >= sum.d;
    if whole {
        sum = sum.sub(one)?;
    }
    let mut out = [0i64; 2];
    sum.write(&mut out)?;
    Ok((out, i32::from(whole)))
}

/// Refund of an unfinished site:
/// `[paid; 4] [remaining, total] [ratio numerator, denominator]` to `[refund; 4]`.
pub fn refund(row: &[i64]) -> Res<[i64; GOODS]> {
    need(row.len() == REFUND_IN)?;
    let (paid, rest) = row.split_at(GOODS);
    need(paid.iter().all(|&v| v >= 0))?;
    let share = Ratio::read(&rest[..2])?.mul(Ratio::read(&rest[2..])?)?;
    let mut out = [0i64; GOODS];
    for (slot, &spent) in out.iter_mut().zip(paid) {
        let back = Ratio { n: spent.into(), d: 1 }.mul(share)?;
        *slot = fit(Some((back.n / back.d).min(spent.into())))?;
    }
    Ok(out)
}

/// One worker tick of a repair, before payment.
///
/// Input: `hp, maximum, step, cost ratio` as four fractions, the four accrued costs
/// as fractions, `[paid; 4]`, `[full cost; 4]`. Output: `finished`, the new hp and the
/// four accrued costs as fractions, `[due; 4]`, plus the displayed hp.
pub fn repair(row: &[i64]) -> Res<([i64; REPAIR_OUT], f64)> {
    need(row.len() == REPAIR_IN)?;
    let hp = Ratio::read(&row[0..2])?;
    let max = Ratio::read(&row[2..4])?;
    let step = Ratio::read(&row[4..6])?;
    let ratio = Ratio::read(&row[6..8])?;
    let (paid, cost) = (&row[16..20], &row[20..24]);
    need(paid.iter().chain(cost).all(|&v| v >= 0))?;
    let missing = max.sub(hp)?;
    need(missing.n > 0 && step.n > 0)?;
    let (left, right) = step.cross(missing)?;
    let finished = left >= right;
    let (healed, next) = if finished { (missing, max) } else { (step, hp.add(step)?) };
    let mut out = [0i64; REPAIR_OUT];
    out[0] = i64::from(finished);
    next.write(&mut out[1..3])?;
    for i in 0..GOODS {
        let whole = Ratio { n: cost[i].into(), d: 1 };
        let part = whole.mul(ratio)?.mul(healed)?.div(max)?;
        let acc = Ratio::read(&row[8 + 2 * i..10 + 2 * i])?.add(part)?;
        acc.write(&mut out[3 + 2 * i..5 + 2 * i])?;
        out[11 + i] = fit(Some((acc.ceil() - i128::from(paid[i])).max(0)))?;
    }
    Ok((out, round6(next.float()?)))
}

/// One market deal: `[price, step, minimum, maximum, fee percent]` to `[gold, next price]`.
/// A sale is paid at the lowered price, less the fee.
pub fn market(sell: bool, row: &[i64]) -> Res<[i64; 2]> {
    need(row.len() == 5)?;
    let [price, step, low, high, fee] = <[i64; 5]>::try_from(row).map_err(|_| Fault::Invalid)?;
    need(step >= 0 && 0 < low && low <= price && price <= high && (0..=100).contains(&fee))?;
    if !sell {
        let next = i128::from(price) + i128::from(step);
        return Ok([price, fit(Some(next.min(high.into())))?]);
    }
    let next = (i128::from(price) - i128::from(step)).max(low.into());
    Ok([fit(Some(next * i128::from(100 - fee) / 100))?, fit(Some(next))?])
}

/// `[amount, stock, tax percent]` to `[delivered, tax]`. A fixed lot includes the tax.
/// A net request adds it on top and is capped by the stock.
pub fn tribute(net_request: bool, row: &[i64]) -> Res<[i64; 2]> {
    need(row.len() == 3)?;
    let [amount, stock, rate]: [i128; 3] = [row[0].into(), row[1].into(), row[2].into()];
    need(amount >= 0 && stock >= 0 && rate >= 0)?;
    let tax = |base: i128| (base * rate + 99) / 100;
    if net_request {
        let net = amount.min(stock * 100 / (100 + rate));
        return Ok([fit(Some(net))?, fit(Some(tax(net)))?]);
    }
    Ok([fit(Some(amount - tax(amount)))?, fit(Some(tax(amount)))?])
}

/// Gold for a round trip: `[distance, linear, quadratic, minimum distance]`, percent, cap.
pub fn route_value(terms: &[f64], percent: i64, cap: i64) -> Res<i64> {
    need(terms.len() == 4 && terms.iter().all(|v| v.is_finite() && *v >= 0.0))?;
    need(percent >= 0 && cap >= 0)?;
    let (distance, linear, quadratic, minimum) = (terms[0], terms[1], terms[2], terms[3]);
    if distance + 1e-9 < minimum {
        return Ok(0);
    }
    let raw = linear * distance + quadratic * distance * distance;
    let gold = (raw * percent as f64 / 100.0 + 1e-9).floor();
    if i128::from(percent) > EXACT || gold.is_nan() || gold > EXACT as f64 {
        return Err(Fault::Range);
    }
    Ok((gold as i64).min(cap))
}

/// Double-entry check of one seat. Each resource row is `[stock, start, collected,
/// delivered, held, lost, refund, spent, trade_in, trade_out, objective_in]`.
pub fn balanced(rows: &[i64]) -> Res<bool> {
    need(rows.len() == GOODS * AUDIT_ROW)?;
    Ok(rows.chunks_exact(AUDIT_ROW).all(|row| {
        let v = |i: usize| i128::from(row[i]);
        v(2) == v(3) + v(4) + v(5)
            && v(0) >= 0
            && v(0) == v(1) + v(3) + v(6) - v(7) + v(8) - v(9) + v(10)
            && v(8) >= 0
            && v(9) >= 0
    }))
}

// ---------------------------------------------------------------------------
// C symbols. Shared contract: pointers are valid for their explicit element
// count, inputs are initialized and not written during the call, and nobody else
// touches an output. Null, misaligned, wrongly sized and overlapping buffers are
// rejected with -1. Outputs are written only on the documented success codes.
// ---------------------------------------------------------------------------

fn code(fault: Fault) -> i32 {
    match fault {
        Fault::Invalid => AOES_ERR,
        Fault::Range => UNSUPPORTED,
    }
}

/// Validates both buffers, runs `body` on the input and copies its result out.
///
/// `no` must be `want`, the length this function documents. That is an argument error like
/// any other: it is found before `body` runs, whatever the answer would have been.
///
/// # Safety
/// `src` and `dst` must satisfy the shared contract above for `n` and `no` elements.
unsafe fn exchange<O: Copy, R: AsRef<[O]>>(
    src: *const i64,
    n: usize,
    dst: *mut O,
    (no, want): (usize, usize),
    body: impl FnOnce(&[i64]) -> Res<(Option<R>, i32)>,
) -> i32 {
    guard(|| {
        let (Some(from), Some(to)) = (span_of::<i64>(src as usize, n), span_of::<O>(dst as usize, no))
        else {
            return AOES_ERR;
        };
        if no != want || from.overlaps(to) {
            return AOES_ERR;
        }
        // SAFETY: forwarded from this function's contract for `src`.
        let Some(row) = (unsafe { input(src, n) }) else {
            return AOES_ERR;
        };
        match body(row) {
            Ok((Some(result), status)) if result.as_ref().len() == no => {
                // SAFETY: `dst` passed `span_of` for exactly this many elements, is
                // writable by contract and is disjoint from the borrowed input.
                unsafe { write_out(dst, result.as_ref()) };
                status
            }
            Ok((Some(_), _)) => AOES_ERR,
            Ok((None, status)) => status,
            Err(fault) => code(fault),
        }
    })
}

/// Version of this group of symbols.
#[no_mangle]
pub extern "C" fn aoes_economy_version() -> u32 {
    ECONOMY_VERSION
}

/// [`post`] with `mode` 0 pay, 1 credit, 2 record, 3 debit. 1 done, 0 not affordable.
///
/// # Safety
/// The shared contract of this module for `row` (`n == 12`) and `out` (`no == 8`).
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_post(
    mode: u32,
    row: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
) -> i32 {
    let mode = match mode {
        0 => Mode::Pay,
        1 => Mode::Credit,
        2 => Mode::Record,
        3 => Mode::Debit,
        _ => return AOES_ERR,
    };
    // SAFETY: forwarded from this function's contract.
    unsafe {
        exchange(row, n, out, (no, POST_OUT), |row| post(mode, row).map(|r| (r, i32::from(r.is_some()))))
    }
}

/// [`labor`]. Returns 1.
///
/// # Safety
/// `out` must be valid for writing `no == 1` value and not be used by anyone else.
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_labor(
    rate: f64,
    multiplier: f64,
    out: *mut i64,
    no: usize,
) -> i32 {
    // SAFETY: the input is empty; `out` is forwarded from this function's contract.
    unsafe {
        exchange(std::ptr::null(), 0, out, (no, 1), |_| Ok((Some([labor(rate, multiplier)?]), 1)))
    }
}

/// [`gather`]. Returns 1.
///
/// # Safety
/// The shared contract of this module for `row` (`n == 7`) and `out` (`no == 5`).
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_gather(
    row: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
) -> i32 {
    // SAFETY: forwarded from this function's contract.
    unsafe { exchange(row, n, out, (no, GATHER_OUT), |row| Ok((Some(gather(row)?), 1))) }
}

/// [`clocks`]. Returns 1. `no` must equal `n`.
///
/// # Safety
/// The shared contract of this module for `ticks` and `out`.
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_clocks(
    ticks: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
) -> i32 {
    // SAFETY: forwarded from this function's contract.
    unsafe { exchange(ticks, n, out, (no, n), |row| Ok((Some(clocks(row)?), 1))) }
}

/// [`raise`]. Returns 1, or 2 when the maximum was reached.
///
/// # Safety
/// `out` must be valid for writing `no == 1` value and not be used by anyone else.
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_raise(
    hp: f64,
    max: f64,
    ticks: i64,
    out: *mut f64,
    no: usize,
) -> i32 {
    // SAFETY: the input is empty; `out` is forwarded from this function's contract.
    unsafe {
        exchange(std::ptr::null(), 0, out, (no, 1), |_| {
            let (next, full) = raise(hp, max, ticks)?;
            Ok((Some([next]), 1 + i32::from(full)))
        })
    }
}

/// [`assist`]. Returns the whole ticks of work, 0 or 1.
///
/// # Safety
/// The shared contract of this module for `row` (`n == 4`) and `out` (`no == 2`).
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_assist(
    row: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
) -> i32 {
    // SAFETY: forwarded from this function's contract.
    unsafe { exchange(row, n, out, (no, 2), |row| assist(row).map(|(rest, whole)| (Some(rest), whole))) }
}

/// [`refund`]. Returns 1.
///
/// # Safety
/// The shared contract of this module for `row` (`n == 8`) and `out` (`no == 4`).
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_refund(
    row: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
) -> i32 {
    // SAFETY: forwarded from this function's contract.
    unsafe { exchange(row, n, out, (no, GOODS), |row| Ok((Some(refund(row)?), 1))) }
}

/// [`repair`]. Returns 1. The displayed hp goes to `shown` (`ns == 1`).
///
/// # Safety
/// The shared contract of this module for `row` (`n == 24`), `out` (`no == 15`) and `shown`.
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_repair(
    row: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
    shown: *mut f64,
    ns: usize,
) -> i32 {
    let spans = (
        span_of::<i64>(row as usize, n),
        span_of::<i64>(out as usize, no),
        span_of::<f64>(shown as usize, ns),
    );
    let (Some(from), Some(to), Some(extra)) = spans else {
        return AOES_ERR;
    };
    if ns != 1 || extra.overlaps(from) || extra.overlaps(to) {
        return AOES_ERR;
    }
    let mut hp = 0.0;
    // SAFETY: forwarded from this function's contract.
    let status = unsafe {
        exchange(row, n, out, (no, REPAIR_OUT), |row| {
            let (result, value) = repair(row)?;
            hp = value;
            Ok((Some(result), 1))
        })
    };
    if status == 1 {
        // SAFETY: `shown` passed `span_of` for one element, is writable by contract
        // and is disjoint from both other buffers.
        unsafe { write_out(shown, &[hp]) };
    }
    status
}

/// [`market`] with `sell` 0 or 1. Returns 1.
///
/// # Safety
/// The shared contract of this module for `row` (`n == 5`) and `out` (`no == 2`).
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_market(
    sell: u32,
    row: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
) -> i32 {
    if sell > 1 {
        return AOES_ERR;
    }
    // SAFETY: forwarded from this function's contract.
    unsafe { exchange(row, n, out, (no, 2), |row| Ok((Some(market(sell == 1, row)?), 1))) }
}

/// [`tribute`] with `net_request` 0 or 1. Returns 1.
///
/// # Safety
/// The shared contract of this module for `row` (`n == 3`) and `out` (`no == 2`).
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_tribute(
    net_request: u32,
    row: *const i64,
    n: usize,
    out: *mut i64,
    no: usize,
) -> i32 {
    if net_request > 1 {
        return AOES_ERR;
    }
    // SAFETY: forwarded from this function's contract.
    unsafe { exchange(row, n, out, (no, 2), |row| Ok((Some(tribute(net_request == 1, row)?), 1))) }
}

/// [`route_value`]. Returns 1.
///
/// # Safety
/// `out` must be valid for writing `no == 1` value and not be used by anyone else.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_economy_route_value(
    distance: f64,
    linear: f64,
    quadratic: f64,
    minimum: f64,
    percent: i64,
    cap: i64,
    out: *mut i64,
    no: usize,
) -> i32 {
    let terms = [distance, linear, quadratic, minimum];
    // SAFETY: the input is empty; `out` is forwarded from this function's contract.
    unsafe {
        exchange(std::ptr::null(), 0, out, (no, 1), |_| {
            Ok((Some([route_value(&terms, percent, cap)?]), 1))
        })
    }
}

/// [`balanced`]. 1 when every resource balances, otherwise 0.
///
/// # Safety
/// The shared contract of this module for `rows` (`n == 44`).
#[no_mangle]
pub unsafe extern "C" fn aoes_economy_balanced(rows: *const i64, n: usize) -> i32 {
    // SAFETY: the output is empty; `rows` is forwarded from this function's contract.
    unsafe {
        exchange(rows, n, std::ptr::null_mut::<i64>(), (0, 0), |rows| {
            Ok((None::<[i64; 0]>, i32::from(balanced(rows)?)))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOP: i64 = i64::MAX;

    #[test]
    fn payment_is_all_or_nothing() {
        let row = [100, 60, 0, 5, 1, 2, 3, 4, 100, 50, 0, 5];
        assert_eq!(post(Mode::Pay, &row), Ok(Some([0, 10, 0, 0, 101, 52, 3, 9])));
        assert_eq!(post(Mode::Credit, &row), Ok(Some([200, 110, 0, 10, 101, 52, 3, 9])));
        assert_eq!(post(Mode::Record, &row), Ok(Some([100, 60, 0, 5, 101, 52, 3, 9])));
        let mut short = row;
        short[11] = 6;
        assert_eq!(post(Mode::Pay, &short), Ok(None));
        assert_eq!(post(Mode::Debit, &short).unwrap().unwrap()[3], -1);
        short[8] = -1;
        assert_eq!(post(Mode::Credit, &short), Err(Fault::Invalid));
        let full = [TOP, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0];
        assert_eq!(post(Mode::Credit, &full), Err(Fault::Range));
    }

    #[test]
    fn labor_rounds_half_to_even() {
        assert_eq!(labor(0.35, 1.0), Ok(350_000));
        assert_eq!(labor(0.000_000_5, 1.0), Ok(0));
        assert_eq!(labor(2.5, 0.000_001), Ok(2));
        assert_eq!(labor(3.5, 0.000_001), Ok(4));
        assert_eq!(labor(f64::NAN, 1.0), Err(Fault::Invalid));
        assert_eq!(labor(1e300, 1e300), Err(Fault::Range));
    }

    #[test]
    fn gathering_keeps_the_fraction_and_never_overdraws() {
        assert_eq!(gather(&[350_000, 3_900_000, 4, 10, 2, 50, 7]), Ok([1, 250_000, 3, 49, 8]));
        // The site holds one unit, the bag has room for one, or there is nothing left.
        assert_eq!(gather(&[0, 12_000_000, 4, 10, 0, 1, 0]), Ok([1, 8_000_000, 1, 0, 1]));
        assert_eq!(gather(&[0, 12_000_000, 4, 10, 9, 50, 0]), Ok([1, 8_000_000, 10, 49, 1]));
        assert_eq!(gather(&[1, 12_000_000, 4, 10, 9, 0, 0]), Ok([0, 12_000_001, 9, 0, 0]));
        assert_eq!(gather(&[0, 0, 0, 10, 0, 1, 0]), Err(Fault::Invalid));
        assert_eq!(gather(&[0, 0, 4, 1, 2, 1, 0]), Err(Fault::Invalid));
        assert_eq!(gather(&[TOP, TOP, 1, 0, 0, 1, 0]), Err(Fault::Range));
    }

    #[test]
    fn clocks_stop_at_zero() {
        assert_eq!(clocks(&[3, 1, 0]), Ok(vec![2, 0, 0]));
        assert_eq!(clocks(&[]), Ok(vec![]));
    }

    #[test]
    fn construction_shares_and_refunds_are_exact() {
        assert_eq!(assist(&[1, 3, 1, 3]), Ok(([2, 3], 0)));
        assert_eq!(assist(&[2, 3, 1, 3]), Ok(([0, 1], 1)));
        assert_eq!(assist(&[1, TOP, 1, TOP - 1]), Err(Fault::Range));
        assert_eq!(refund(&[100, 33, 0, 1, 2, 3, 1, 1]), Ok([66, 22, 0, 0]));
        assert_eq!(refund(&[100, 33, 0, 1, 3, 3, 1, 1]), Ok([100, 33, 0, 1]));
        assert_eq!(refund(&[100, 0, 0, 0, 1, 0, 1, 1]), Err(Fault::Invalid));
        assert_eq!(raise(1.0, 480.0, 4), Ok((120.75, false)));
        assert_eq!(raise(400.0, 480.0, 4), Ok((480.0, true)));
    }

    #[test]
    fn repair_charges_the_ceiling_once() {
        // 10 of 100 hp, 25 per tick, half of 100 wood: 12.5 is due as 13, then 25 as 12.
        let mut row = [0i64; REPAIR_IN];
        row[..8].copy_from_slice(&[10, 1, 100, 1, 25, 1, 1, 2]);
        for i in 0..GOODS {
            row[9 + 2 * i] = 1;
        }
        row[21] = 100;
        let (first, hp) = repair(&row).unwrap();
        assert_eq!((first[0], hp, &first[5..7], first[12]), (0, 35.0, &[25i64, 2][..], 13));
        row[0] = 35;
        row[10..12].copy_from_slice(&[25, 2]);
        row[17] = 13;
        assert_eq!(repair(&row).unwrap().0[12], 12);
        row[0] = 90;
        let (last, hp) = repair(&row).unwrap();
        assert_eq!((last[0], last[1], last[2], hp), (1, 100, 1, 100.0));
        row[0] = 100;
        assert_eq!(repair(&row), Err(Fault::Invalid));
    }

    #[test]
    fn six_decimals_round_exact_ties_to_even() {
        assert_eq!(round6(1.0 / 128.0), 0.007_812);
        assert_eq!(round6(3.0 / 128.0), 0.023_438);
        assert_eq!(round6(2.675), 2.675);
    }

    #[test]
    fn trade_prices_taxes_and_routes() {
        assert_eq!(market(false, &[100, 3, 20, 9999, 30]), Ok([100, 103]));
        assert_eq!(market(true, &[100, 3, 20, 9999, 30]), Ok([67, 97]));
        assert_eq!(market(true, &[20, 3, 20, 9999, 30]), Ok([14, 20]));
        assert_eq!(market(false, &[9999, 3, 20, 9999, 30]), Ok([9999, 9999]));
        assert_eq!(tribute(false, &[100, 100, 30]), Ok([70, 30]));
        assert_eq!(tribute(true, &[100, 100, 30]), Ok([76, 23]));
        assert_eq!(tribute(true, &[100, 0, 30]), Ok([0, 0]));
        assert_eq!(route_value(&[20.0, 0.25, 0.01, 10.0], 100, 500), Ok(9));
        assert_eq!(route_value(&[9.9, 0.25, 0.01, 10.0], 100, 500), Ok(0));
        assert_eq!(route_value(&[1e4, 0.25, 0.01, 10.0], 100, 500), Ok(500));
        assert_eq!(route_value(&[1e300, 0.25, 0.01, 10.0], 100, 500), Err(Fault::Range));
    }

    #[test]
    fn audit_needs_both_entries() {
        let good = [90, 100, 30, 20, 7, 3, 5, 40, 10, 5, 0];
        let mut rows = [0i64; GOODS * AUDIT_ROW];
        rows[..AUDIT_ROW].copy_from_slice(&good);
        assert_eq!(balanced(&rows), Ok(true));
        for i in 0..AUDIT_ROW {
            let mut bad = rows;
            bad[i] += 1;
            assert_eq!(balanced(&bad), Ok(false), "column {i}");
        }
        assert_eq!(balanced(&rows[1..]), Err(Fault::Invalid));
    }

    #[test]
    fn the_c_surface_rejects_bad_buffers_and_leaves_output_alone() {
        let row = [5i64, 0, 0, 0, 0, 0, 0, 0, 6, 0, 0, 0];
        let mut out = [77i64; POST_OUT];
        let (src, dst) = (row.as_ptr(), out.as_mut_ptr());
        // SAFETY: every non-null pointer below covers at least the stated length;
        // the misaligned and overlapping ones are rejected before any access.
        unsafe {
            assert_eq!(aoes_economy_post(0, src, 12, dst, 8), 0);
            // A wrong output length is an error even when the answer is "not affordable".
            for no in [0, 7] {
                for mode in 0..4 {
                    assert_eq!(aoes_economy_post(mode, src, 12, dst, no), AOES_ERR, "{mode} {no}");
                }
            }
            let mut long = [77i64; 9];
            assert_eq!(aoes_economy_post(0, src, 12, long.as_mut_ptr(), 9), AOES_ERR);
            assert_eq!(aoes_economy_post(0, src, 12, std::ptr::null_mut(), 0), AOES_ERR);
            assert_eq!(long, [77; 9]);
            // Likewise before an unsupported range or an invalid row is noticed.
            assert_eq!(aoes_economy_labor(1e300, 1e300, dst, 2), AOES_ERR);
            assert_eq!(aoes_economy_post(4, src, 12, dst, 8), AOES_ERR);
            assert_eq!(aoes_economy_post(1, src, 11, dst, 8), AOES_ERR);
            assert_eq!(aoes_economy_post(1, src, 12, dst, 7), AOES_ERR);
            assert_eq!(aoes_economy_post(1, std::ptr::null(), 12, dst, 8), AOES_ERR);
            assert_eq!(aoes_economy_post(1, src, 12, std::ptr::null_mut(), 8), AOES_ERR);
            assert_eq!(aoes_economy_post(1, src.byte_add(1), 11, dst, 8), AOES_ERR);
            assert_eq!(aoes_economy_post(1, src, 12, src.cast_mut(), 8), AOES_ERR);
            assert_eq!(aoes_economy_labor(1e300, 1e300, dst, 1), UNSUPPORTED);
        }
        assert_eq!(out, [77; POST_OUT]);
        // SAFETY: both buffers are live, disjoint and correctly sized.
        assert_eq!(unsafe { aoes_economy_post(1, src, 12, out.as_mut_ptr(), 8) }, 1);
        assert_eq!(out, [11, 0, 0, 0, 6, 0, 0, 0]);
    }
}
