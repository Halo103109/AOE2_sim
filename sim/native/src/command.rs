//! Command execution: scheduling, legality, reservations and state transitions.
//!
//! Two pure passes over caller-owned arrays, with no state between calls:
//! - [`schedule`] resolves seat-local target handles, finds conflicting orders
//!   and fixes the settlement and receipt order of one simultaneous batch;
//! - [`execute`] settles a run of scheduled orders. It tracks stock, reserved
//!   population, queued items and field claims from one order to the next, and
//!   answers each order with a reason and the transition the host must apply.
//!
//! Prices, prerequisites, terrain, alliances and weapon rules belong to other
//! modules. The host asks them and passes the answers as `FACT_*` bits. This
//! module never derives them, and it never chooses an order for a player.
//!
//! The layouts are written out in `sim/native/command.md`.

use std::collections::{HashMap, HashSet};

use super::{guard, input, span_of, write_out, AOES_ERR};

/// Version returned by [`aoes_command_version`]. Independent of the crate ABI.
pub const COMMAND_VERSION: u32 = 1;

pub const REQUEST_STRIDE: usize = 5;
pub const SCHEDULE_SEAT_STRIDE: usize = 3;
pub const SCHEDULE_OUT_STRIDE: usize = 4;
pub const ORDER_STRIDE: usize = 13;
pub const UNIT_STRIDE: usize = 20;
pub const SEAT_STRIDE: usize = 10;
pub const RESULT_STRIDE: usize = 2;
pub const LEDGER_STRIDE: usize = 5;

/// Larger magnitudes are refused, so sums over a batch cannot overflow.
const LIMIT: i64 = 1 << 53;
const QUEUE_LIMIT: i64 = 5;

/// Verb codes are positions in this list. 0 stands for every other verb.
pub const VERBS: [&str; 20] = [
    "", "idle", "move", "assault", "guard", "attack", "train", "research", "cancel", "gather",
    "drop", "build", "renew", "finish", "board", "unload", "retire", "stance", "hold_inside",
    "rally",
];
const IDLE: i64 = 1;
const MOVE: i64 = 2;
const ASSAULT: i64 = 3;
const GUARD: i64 = 4;
const ATTACK: i64 = 5;
const TRAIN: i64 = 6;
const RESEARCH: i64 = 7;
const CANCEL: i64 = 8;
const GATHER: i64 = 9;
const DROP: i64 = 10;
const BUILD: i64 = 11;
const RENEW: i64 = 12;
const FINISH: i64 = 13;
const BOARD: i64 = 14;
const UNLOAD: i64 = 15;
const RETIRE: i64 = 16;
const STANCE: i64 = 17;
const HOLD_INSIDE: i64 = 18;
const RALLY: i64 = 19;

/// Reason codes are positions in this list. 0 accepts the order.
pub const REASONS: [&str; 30] = [
    "", "conflict", "unavailable", "unknown", "invalid_retire", "use_cancel_build",
    "invalid_destination", "no_visible_enemy", "incompatible_target", "queue_unavailable",
    "unknown_or_outdated_tech", "unknown_or_outdated_unit", "duplicate_tech", "locked",
    "population", "resources", "empty", "unseen_site", "bad_alignment", "occupied", "no_shore",
    "not_spent_site", "field_busy", "invalid_drop", "empty_load", "no_depot",
    "unknown_resource", "spent_site", "cannot_board", "not_building",
];
const OK: i64 = 0;
const CONFLICT: i64 = 1;
const UNAVAILABLE: i64 = 2;
const UNKNOWN: i64 = 3;
const INVALID_RETIRE: i64 = 4;
const USE_CANCEL_BUILD: i64 = 5;
const INVALID_DESTINATION: i64 = 6;
const NO_VISIBLE_ENEMY: i64 = 7;
const INCOMPATIBLE_TARGET: i64 = 8;
const QUEUE_UNAVAILABLE: i64 = 9;
const OUTDATED_TECH: i64 = 10;
const OUTDATED_UNIT: i64 = 11;
const DUPLICATE_TECH: i64 = 12;
const LOCKED: i64 = 13;
const POPULATION: i64 = 14;
const RESOURCES: i64 = 15;
const EMPTY: i64 = 16;
const UNSEEN_SITE: i64 = 17;
const BAD_ALIGNMENT: i64 = 18;
const OCCUPIED: i64 = 19;
const NO_SHORE: i64 = 20;
const NOT_SPENT_SITE: i64 = 21;
const FIELD_BUSY: i64 = 22;
const INVALID_DROP: i64 = 23;
const EMPTY_LOAD: i64 = 24;
const NO_DEPOT: i64 = 25;
const UNKNOWN_RESOURCE: i64 = 26;
const SPENT_SITE: i64 = 27;
const CANNOT_BOARD: i64 = 28;
const NOT_BUILDING: i64 = 29;

/// Transition codes are positions in this list.
pub const ACTIONS: [&str; 14] = [
    "none", "keep", "assign", "aim", "enqueue", "dequeue", "gather", "gather_reset", "return",
    "assign_return", "foundation", "renew", "board", "retire",
];
const NONE: i64 = 0;
const KEEP: i64 = 1;
const ASSIGN: i64 = 2;
const AIM: i64 = 3;
const ENQUEUE: i64 = 4;
const DEQUEUE: i64 = 5;
const TAKE: i64 = 6;
const TAKE_RESET: i64 = 7;
const RETURN: i64 = 8;
const ASSIGN_RETURN: i64 = 9;
const FOUNDATION: i64 = 10;
const RESEED: i64 = 11;
const ENTER: i64 = 12;
const LEAVE: i64 = 13;

/// Answers of the rule modules about one order.
const FACT_ITEM: i64 = 1;
const FACT_OWNED: i64 = 1 << 1;
const FACT_PRODUCES: i64 = 1 << 2;
const FACT_UNLOCKED: i64 = 1 << 3;
const FACT_CAN_BUILD: i64 = 1 << 4;
const FACT_HOSTILE: i64 = 1 << 5;
const FACT_TARGETABLE: i64 = 1 << 6;
const FACT_GATHERABLE: i64 = 1 << 7;
const FACT_FARM: i64 = 1 << 8;
const FACT_STOCKED: i64 = 1 << 9;
const FACT_DEPOT: i64 = 1 << 10;
const FACT_IN_SIGHT: i64 = 1 << 11;
const FACT_ALIGNED: i64 = 1 << 12;
const FACT_TERRAIN: i64 = 1 << 13;
const FACT_SHORE: i64 = 1 << 14;
const FACT_SPENT: i64 = 1 << 15;
const FACTS: i64 = (1 << 16) - 1;

const UNIT_MOBILE: i64 = 1;
const UNIT_FOOTPRINT: i64 = 1 << 1;
const UNIT_ARMED: i64 = 1 << 2;
const UNIT_GATHERS: i64 = 1 << 3;
const UNIT_TRANSPORT: i64 = 1 << 4;
const UNIT_WATER: i64 = 1 << 5;
const UNIT_CARGO: i64 = 1 << 6;
const UNIT_RETURNING: i64 = 1 << 7;
const UNIT_SUPPLY: i64 = 1 << 8;
const UNIT_FLAGS: i64 = (1 << 9) - 1;

/// Settings that do not conflict with an actor's primary order.
const SETTING_STANCE: u32 = 1;
const SETTING_HOLD: u32 = 1 << 1;
const SETTING_RALLY: u32 = 1 << 2;

fn bounded(values: &[i64]) -> bool {
    values.iter().all(|v| (-LIMIT..=LIMIT).contains(v))
}

fn index(value: i64, len: usize) -> Option<usize> {
    usize::try_from(value).ok().filter(|&i| i < len)
}

// ---------------------------------------------------------------------------
// Scheduling.
// ---------------------------------------------------------------------------

/// Fixes the order of one batch. Rows of `requests` are
/// `[seat, actor, verb, target, typed_transfer]`, rows of `seats` are
/// `[player, priority, known_resources]` and rows of `handles` are
/// `[seat, handle, unit]`. The result holds four columns of `n` values:
/// settlement order, resolved target, conflict flag, receipt order.
pub fn schedule(requests: &[i64], seats: &[i64], handles: &[i64], settings: u32) -> Option<Vec<i64>> {
    if requests.len() % REQUEST_STRIDE != 0
        || seats.len() % SCHEDULE_SEAT_STRIDE != 0
        || handles.len() % 3 != 0
        || settings >= 1 << 3
        || !(bounded(requests) && bounded(seats) && bounded(handles))
    {
        return None;
    }
    let n = requests.len() / REQUEST_STRIDE;
    let seats: Vec<&[i64]> = seats.chunks_exact(SCHEDULE_SEAT_STRIDE).collect();
    let mut players = HashSet::new();
    let mut priorities = HashSet::new();
    if !seats.iter().all(|s| players.insert(s[0]) && priorities.insert(s[1]) && s[2] >= 0) {
        return None;
    }
    let mut known = HashMap::new();
    for row in handles.chunks_exact(3) {
        let seat = index(row[0], seats.len())?;
        if known.insert((seat, row[1]), row[2]).is_some() {
            return None;
        }
    }

    let mut resolved = Vec::with_capacity(n);
    let mut channels = Vec::with_capacity(n);
    let mut owners = Vec::with_capacity(n);
    let mut counts: HashMap<(usize, i64, i64), usize> = HashMap::new();
    for row in requests.chunks_exact(REQUEST_STRIDE) {
        let (actor, verb, target) = (row[1], row[2], row[3]);
        let seat = index(row[0], seats.len())?;
        index(verb, VERBS.len())?;
        if !(0..=1).contains(&row[4]) {
            return None;
        }
        owners.push(seat);
        resolved.push(match verb {
            // An unknown handle stays as it is and later fails the sight check.
            ATTACK => known.get(&(seat, target)).copied().unwrap_or(target),
            // Resource handles count down from -1. The result is a position or -1.
            GATHER if target < 0 && -target <= seats[seat][2] => -target - 1,
            GATHER => -1,
            _ => target,
        });
        let setting = match verb {
            STANCE => settings & SETTING_STANCE != 0,
            HOLD_INSIDE => settings & SETTING_HOLD != 0,
            RALLY => settings & SETTING_RALLY != 0,
            _ => false,
        };
        // Typed transfers install no order, so they never conflict.
        let channel = (row[4] == 0).then_some((seat, actor, if setting { verb } else { 0 }));
        if let Some(key) = channel {
            *counts.entry(key).or_insert(0) += 1;
        }
        channels.push(channel);
    }

    let mut settle: Vec<usize> = (0..n).collect();
    settle.sort_by_key(|&i| seats[owners[i]][1]); // stable: keeps each seat's own order
    let mut receipts: Vec<usize> = (0..n).collect();
    receipts.sort_by_key(|&pos| seats[owners[settle[pos]]][0]);

    let mut out = Vec::with_capacity(n * SCHEDULE_OUT_STRIDE);
    out.extend(settle.iter().map(|&i| i as i64));
    out.extend(resolved);
    out.extend(channels.iter().map(|c| i64::from(c.is_some_and(|key| counts[&key] > 1))));
    out.extend(receipts.iter().map(|&i| i as i64));
    Some(out)
}

// ---------------------------------------------------------------------------
// Execution.
// ---------------------------------------------------------------------------

#[derive(Clone, Copy, PartialEq)]
struct Command {
    verb: i64,
    target: i64,
    point: Option<[f64; 2]>,
    item: i64,
}

struct Unit {
    seat: usize,
    inside: bool,
    unfinished: bool,
    used: i64,
    queued: i64,
    flags: i64,
    hold: i64,
    resource: i64,
    mine: i64,
    current: Command,
    head_pop: i64,
    head_item: i64,
    head_cost: [i64; 4],
    settled: bool,
}

impl Unit {
    fn has(&self, flag: i64) -> bool {
        self.flags & flag != 0
    }
}

struct Seat {
    defeated: bool,
    limit: i64,
    pop: i64,
    reserved: i64,
    stock: [i64; 4],
    visible: HashSet<i64>,
}

impl Seat {
    /// Takes the whole price or nothing.
    fn pay(&mut self, price: &[i64]) -> bool {
        if self.stock.iter().zip(price).any(|(have, need)| have < need) {
            return false;
        }
        for (have, need) in self.stock.iter_mut().zip(price) {
            *have -= need;
        }
        true
    }
}

/// Everything [`execute`] reads. See `sim/native/command.md` for the columns.
pub struct Tables<'a> {
    pub orders: &'a [i64],
    pub order_points: &'a [f64],
    pub units: &'a [i64],
    pub unit_points: &'a [f64],
    pub seats: &'a [i64],
    pub visible: &'a [i64],
    pub jobs: &'a [i64],
    pub claims: &'a [i64],
    pub sites: &'a [i64],
    pub blockers: &'a [i64],
    pub width: usize,
    pub height: usize,
}

pub struct Settled {
    /// `[reason, action]` per settled order.
    pub results: Vec<i64>,
    /// `[reserved, stock...]` per seat after the last settled order.
    pub ledger: Vec<i64>,
}

fn point(flag: i64, xy: &[f64]) -> Option<Option<[f64; 2]>> {
    match flag {
        0 => Some(None),
        1 if xy.iter().all(|v| v.is_finite()) => Some(Some([xy[0], xy[1]])),
        _ => None,
    }
}

struct State<'a> {
    units: HashMap<i64, Unit>,
    seats: Vec<Seat>,
    jobs: Vec<(usize, i64)>,
    claims: HashMap<i64, (usize, i64)>,
    sites: HashMap<usize, Vec<(i64, i64)>>,
    blockers: HashSet<(i64, i64)>,
    tables: &'a Tables<'a>,
}

impl<'a> State<'a> {
    fn new(t: &'a Tables<'a>) -> Option<Self> {
        let count = t.orders.len() / ORDER_STRIDE;
        if t.orders.len() % ORDER_STRIDE != 0
            || t.order_points.len() != count * 2
            || t.units.len() % UNIT_STRIDE != 0
            || t.unit_points.len() != t.units.len() / UNIT_STRIDE * 2
            || t.seats.len() % SEAT_STRIDE != 0
            || t.jobs.len() % 2 != 0
            || t.claims.len() % 3 != 0
            || t.sites.len() % 3 != 0
            || t.blockers.len() % 2 != 0
            || t.width == 0
            || t.height == 0
            || ![t.orders, t.units, t.seats, t.visible, t.jobs, t.claims, t.sites, t.blockers]
                .iter()
                .all(|table| bounded(table))
        {
            return None;
        }
        let mut seats = Vec::new();
        for row in t.seats.chunks_exact(SEAT_STRIDE) {
            let (start, end) = (usize::try_from(row[8]).ok()?, usize::try_from(row[9]).ok()?);
            if !(0..=1).contains(&row[0]) || row[4..8].iter().any(|&v| v < 0) {
                return None;
            }
            seats.push(Seat {
                defeated: row[0] == 1,
                limit: row[1],
                pop: row[2],
                reserved: row[3],
                stock: row[4..8].try_into().ok()?,
                visible: t.visible.get(start..end)?.iter().copied().collect(),
            });
        }
        let mut units = HashMap::new();
        for (row, xy) in t.units.chunks_exact(UNIT_STRIDE).zip(t.unit_points.chunks_exact(2)) {
            if !(0..=UNIT_FLAGS).contains(&row[6]) || row[5] < 0 || row[14..20].iter().any(|&v| v < -1) {
                return None;
            }
            let unit = Unit {
                seat: index(row[1], seats.len())?,
                inside: row[2] != 0,
                unfinished: row[3] != 0,
                used: row[4],
                queued: row[5],
                flags: row[6],
                hold: row[7],
                resource: row[8],
                mine: row[9],
                current: Command {
                    verb: row[10],
                    target: row[11],
                    point: point(row[12], xy)?,
                    item: row[13],
                },
                head_pop: row[14],
                head_item: row[15],
                head_cost: row[16..20].try_into().ok()?,
                settled: false,
            };
            if units.insert(row[0], unit).is_some() {
                return None;
            }
        }
        let mut jobs = Vec::new();
        for row in t.jobs.chunks_exact(2) {
            jobs.push((index(row[0], seats.len())?, row[1]));
        }
        let mut claims = HashMap::new();
        for row in t.claims.chunks_exact(3) {
            if claims.insert(row[1], (index(row[0], seats.len())?, row[2])).is_some() {
                return None;
            }
        }
        let mut sites: HashMap<usize, Vec<(i64, i64)>> = HashMap::new();
        for row in t.sites.chunks_exact(3) {
            sites.entry(index(row[0], count)?).or_default().push((row[1], row[2]));
        }
        let blockers = t.blockers.chunks_exact(2).map(|c| (c[0], c[1])).collect();
        Some(State { units, seats, jobs, claims, sites, blockers, tables: t })
    }

    fn contains(&self, at: Option<[f64; 2]>) -> bool {
        at.is_some_and(|p| super::inside(p, self.tables.width, self.tables.height))
    }

    fn claimed(&self, seat: usize, worker: i64, node: i64) -> bool {
        self.claims.iter().any(|(&id, &(owner, at))| id != worker && owner == seat && at == node)
    }

    /// Decides one order. Only an accepted order changes `self`.
    fn settle(&mut self, position: usize) -> Option<(i64, i64)> {
        let row = &self.tables.orders[position * ORDER_STRIDE..][..ORDER_STRIDE];
        let seat = index(row[0], self.seats.len())?;
        let (actor, facts, pop, price) = (row[1], row[7], row[8], &row[9..13]);
        let next = Command {
            verb: row[2],
            target: row[3],
            point: point(row[4], &self.tables.order_points[position * 2..][..2])?,
            item: row[5],
        };
        index(next.verb, VERBS.len())?;
        if !(0..=1).contains(&row[6])
            || !(0..=FACTS).contains(&facts)
            || pop < 0
            || price.iter().any(|&v| v < 0)
        {
            return None;
        }
        let fact = |bit: i64| facts & bit != 0;
        let reject = |reason: i64| Some((reason, NONE));
        if row[6] == 1 {
            return reject(CONFLICT);
        }
        let Some(unit) = self.units.get(&actor) else {
            return reject(UNAVAILABLE);
        };
        if unit.seat != seat || unit.inside || self.seats[seat].defeated {
            return reject(UNAVAILABLE);
        }
        let changed = unit.current != next;
        let bare = next.target == 0 && next.item == 0 && next.point.is_none();

        let action = match next.verb {
            IDLE | GUARD => if changed { ASSIGN } else { KEEP },
            MOVE | ASSAULT => {
                if !unit.has(UNIT_MOBILE) || !self.contains(next.point) {
                    return reject(INVALID_DESTINATION);
                }
                if changed { ASSIGN } else { KEEP }
            }
            ATTACK => {
                if !unit.has(UNIT_ARMED)
                    || !self.seats[seat].visible.contains(&next.target)
                    || !self.units.contains_key(&next.target)
                    || !fact(FACT_HOSTILE)
                {
                    return reject(NO_VISIBLE_ENEMY);
                }
                if !fact(FACT_TARGETABLE) {
                    return reject(INCOMPATIBLE_TARGET);
                }
                if changed { AIM } else { KEEP }
            }
            TRAIN | RESEARCH => {
                let research = next.verb == RESEARCH;
                if unit.unfinished || unit.queued >= QUEUE_LIMIT {
                    return reject(QUEUE_UNAVAILABLE);
                }
                if !fact(FACT_ITEM) {
                    return reject(if research { OUTDATED_TECH } else { OUTDATED_UNIT });
                }
                if research && (fact(FACT_OWNED) || self.jobs.contains(&(seat, next.item))) {
                    return reject(DUPLICATE_TECH);
                }
                if !fact(FACT_PRODUCES) || !fact(FACT_UNLOCKED) {
                    return reject(LOCKED);
                }
                let pop = if research { 0 } else { pop };
                let purse = &mut self.seats[seat];
                if pop > 0 && purse.pop + purse.reserved + pop > purse.limit {
                    return reject(POPULATION);
                }
                if !purse.pay(price) {
                    return reject(RESOURCES);
                }
                purse.reserved += pop;
                self.jobs.push((seat, next.item));
                ENQUEUE
            }
            CANCEL => {
                if unit.queued == 0 {
                    return reject(EMPTY);
                }
                let purse = &mut self.seats[seat];
                purse.reserved -= unit.head_pop;
                for (have, back) in purse.stock.iter_mut().zip(unit.head_cost) {
                    *have += back;
                }
                let head = (seat, unit.head_item);
                if let Some(at) = self.jobs.iter().position(|job| *job == head) {
                    self.jobs.swap_remove(at);
                }
                DEQUEUE
            }
            GATHER => {
                if !fact(FACT_GATHERABLE) {
                    return reject(UNKNOWN_RESOURCE);
                }
                if fact(FACT_FARM) {
                    if !fact(FACT_STOCKED) {
                        return reject(SPENT_SITE);
                    }
                    if self.claimed(seat, actor, next.target) {
                        return reject(FIELD_BUSY);
                    }
                }
                match (changed, unit.mine == next.target) {
                    (false, _) => KEEP,
                    (true, true) => TAKE,
                    (true, false) => TAKE_RESET,
                }
            }
            DROP => {
                if !bare {
                    return reject(INVALID_DROP);
                }
                if !unit.has(UNIT_CARGO) || !unit.has(UNIT_GATHERS) {
                    return reject(EMPTY_LOAD);
                }
                if !fact(FACT_DEPOT) {
                    return reject(NO_DEPOT);
                }
                // A trip already under way keeps its assignment and its path.
                match (unit.current.verb, unit.has(UNIT_RETURNING)) {
                    (GATHER | DROP, true) => KEEP,
                    (GATHER | DROP, false) => RETURN,
                    _ => ASSIGN_RETURN,
                }
            }
            BUILD => {
                if !fact(FACT_ITEM)
                    || !fact(FACT_UNLOCKED)
                    || !self.contains(next.point)
                    || !fact(FACT_CAN_BUILD)
                {
                    return reject(LOCKED);
                }
                if !fact(FACT_IN_SIGHT) {
                    return reject(UNSEEN_SITE);
                }
                if !fact(FACT_ALIGNED) {
                    return reject(BAD_ALIGNMENT);
                }
                // An accepted order needs its cells: none at all is a packing error.
                let cells = self.sites.get(&position)?;
                if !fact(FACT_TERRAIN) || cells.iter().any(|cell| self.blockers.contains(cell)) {
                    return reject(OCCUPIED);
                }
                if !fact(FACT_SHORE) {
                    return reject(NO_SHORE);
                }
                if !self.seats[seat].pay(price) {
                    return reject(RESOURCES);
                }
                FOUNDATION
            }
            RENEW => {
                let node = match self.units.get(&next.target) {
                    Some(field)
                        if field.seat == seat
                            && !field.unfinished
                            && field.resource != 0
                            && field.has(UNIT_SUPPLY)
                            && fact(FACT_SPENT) => field.resource,
                    _ => return reject(NOT_SPENT_SITE),
                };
                if self.claimed(seat, actor, node) {
                    return reject(FIELD_BUSY);
                }
                if !fact(FACT_UNLOCKED) {
                    return reject(LOCKED);
                }
                if !self.seats[seat].pay(price) {
                    return reject(RESOURCES);
                }
                RESEED
            }
            FINISH | BOARD => {
                let host = match self.units.get(&next.target) {
                    Some(host) if host.seat == seat && next.target != actor => host,
                    _ => return reject(UNAVAILABLE),
                };
                if next.verb == FINISH {
                    if !host.unfinished || !fact(FACT_CAN_BUILD) {
                        return reject(NOT_BUILDING);
                    }
                    ASSIGN
                } else {
                    let admits = if host.has(UNIT_TRANSPORT) {
                        !unit.has(UNIT_WATER)
                    } else {
                        host.hold > 0 && host.has(UNIT_WATER) == unit.has(UNIT_WATER)
                    };
                    if host.unfinished
                        || unit.has(UNIT_FOOTPRINT)
                        || !admits
                        || host.used >= host.hold
                    {
                        return reject(CANNOT_BOARD);
                    }
                    ENTER
                }
            }
            RETIRE => {
                if !bare {
                    return reject(INVALID_RETIRE);
                }
                if unit.unfinished {
                    return reject(USE_CANCEL_BUILD);
                }
                LEAVE
            }
            // The host settles these through their own module.
            UNLOAD => return None,
            _ => return reject(UNKNOWN),
        };

        if !matches!(action, KEEP | LEAVE) {
            let unit = self.units.get_mut(&actor)?;
            // One actor carries out one order per batch. Its row is stale afterwards.
            if std::mem::replace(&mut unit.settled, true) {
                return None;
            }
            match action {
                TAKE | TAKE_RESET => {
                    self.claims.insert(actor, (seat, next.target));
                }
                ASSIGN | AIM | ASSIGN_RETURN | ENTER => {
                    self.claims.remove(&actor);
                }
                _ => {}
            }
        }
        Some((OK, action))
    }
}

/// Settles orders from the first row on. Stops early after an accepted
/// foundation or renewal: the host then changes the map and packs the rest anew.
pub fn execute(tables: &Tables) -> Option<Settled> {
    let mut state = State::new(tables)?;
    let mut results = Vec::with_capacity(tables.orders.len() / ORDER_STRIDE * RESULT_STRIDE);
    for position in 0..tables.orders.len() / ORDER_STRIDE {
        let (reason, action) = state.settle(position)?;
        results.extend([reason, action]);
        if matches!(action, FOUNDATION | RESEED) {
            break;
        }
    }
    let ledger = state
        .seats
        .iter()
        .flat_map(|s| [s.reserved, s.stock[0], s.stock[1], s.stock[2], s.stock[3]])
        .collect();
    Some(Settled { results, ledger })
}

// ---------------------------------------------------------------------------
// C surface. Additive to ABI v1: `aoes_version` stays 1.
// ---------------------------------------------------------------------------

macro_rules! or_err {
    ($e:expr) => {
        match $e {
            Some(v) => v,
            None => return AOES_ERR,
        }
    };
}

/// Version of the command layouts, currently 1.
#[no_mangle]
pub extern "C" fn aoes_command_version() -> u32 {
    COMMAND_VERSION
}

/// Schedules one batch, see [`schedule`]. `no` must be `4 * nq / 5`. Returns 1,
/// or -1 on invalid input with `out` untouched.
///
/// # Safety
/// Every pointer must be valid for its element count for the whole call, and no
/// other thread may write to the inputs or touch `out`.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_command_schedule(
    requests: *const i64,
    nq: usize,
    seats: *const i64,
    ns: usize,
    handles: *const i64,
    nh: usize,
    settings: u32,
    out: *mut i64,
    no: usize,
) -> i32 {
    guard(|| {
        let os = or_err!(span_of::<i64>(out as usize, no));
        for (ptr, len) in [(requests, nq), (seats, ns), (handles, nh)] {
            if os.overlaps(or_err!(span_of::<i64>(ptr as usize, len))) {
                return AOES_ERR;
            }
        }
        // SAFETY: forwarded from this function's contract for each input buffer.
        let requests = or_err!(unsafe { input(requests, nq) });
        // SAFETY: as above.
        let seats = or_err!(unsafe { input(seats, ns) });
        // SAFETY: as above.
        let handles = or_err!(unsafe { input(handles, nh) });
        let buf = or_err!(schedule(requests, seats, handles, settings));
        if buf.len() != no {
            return AOES_ERR;
        }
        // SAFETY: `out` passed `span_of` for `no == buf.len()` elements, is
        // writable by contract, and is disjoint from every borrowed input.
        unsafe { write_out(out, &buf) };
        1
    })
}

/// Settles a run of scheduled orders, see [`execute`]. `no` must be
/// `2 * orders` and `nl` must be `5 * seats`. Returns how many orders were
/// settled and writes that many result rows plus the whole ledger, or returns
/// -1 on invalid input with both outputs untouched.
///
/// # Safety
/// Every pointer must be valid for its element count for the whole call, and no
/// other thread may write to the inputs or touch the outputs.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn aoes_command_execute(
    orders: *const i64,
    nr: usize,
    order_points: *const f64,
    nrp: usize,
    units: *const i64,
    nu: usize,
    unit_points: *const f64,
    nup: usize,
    seats: *const i64,
    ns: usize,
    visible: *const i64,
    nv: usize,
    jobs: *const i64,
    nj: usize,
    claims: *const i64,
    nc: usize,
    sites: *const i64,
    nt: usize,
    blockers: *const i64,
    nb: usize,
    width: usize,
    height: usize,
    out: *mut i64,
    no: usize,
    ledger: *mut i64,
    nl: usize,
) -> i32 {
    guard(|| {
        let os = or_err!(span_of::<i64>(out as usize, no));
        let ls = or_err!(span_of::<i64>(ledger as usize, nl));
        if os.overlaps(ls) {
            return AOES_ERR;
        }
        let whole = [
            span_of::<i64>(orders as usize, nr),
            span_of::<f64>(order_points as usize, nrp),
            span_of::<i64>(units as usize, nu),
            span_of::<f64>(unit_points as usize, nup),
            span_of::<i64>(seats as usize, ns),
            span_of::<i64>(visible as usize, nv),
            span_of::<i64>(jobs as usize, nj),
            span_of::<i64>(claims as usize, nc),
            span_of::<i64>(sites as usize, nt),
            span_of::<i64>(blockers as usize, nb),
        ];
        for span in whole {
            let span = or_err!(span);
            if os.overlaps(span) || ls.overlaps(span) {
                return AOES_ERR;
            }
        }
        // SAFETY: each pointer and length pair is forwarded from this function's
        // contract, and `input` checks null, alignment and size first.
        let tables = unsafe {
            Tables {
                orders: or_err!(input(orders, nr)),
                order_points: or_err!(input(order_points, nrp)),
                units: or_err!(input(units, nu)),
                unit_points: or_err!(input(unit_points, nup)),
                seats: or_err!(input(seats, ns)),
                visible: or_err!(input(visible, nv)),
                jobs: or_err!(input(jobs, nj)),
                claims: or_err!(input(claims, nc)),
                sites: or_err!(input(sites, nt)),
                blockers: or_err!(input(blockers, nb)),
                width,
                height,
            }
        };
        let count = nr / ORDER_STRIDE;
        if i32::try_from(count).is_err() || count.checked_mul(RESULT_STRIDE) != Some(no) {
            return AOES_ERR;
        }
        let done = or_err!(execute(&tables));
        if done.ledger.len() != nl {
            return AOES_ERR;
        }
        // SAFETY: both outputs passed `span_of`, hold at least as many elements
        // as are copied, are writable by contract, and are disjoint from each
        // other and from every borrowed input.
        unsafe {
            write_out(out, &done.results);
            write_out(ledger, &done.ledger);
        }
        (done.results.len() / RESULT_STRIDE) as i32
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::ptr::{null, null_mut};

    const TC: i64 = 100;
    const WORKER: i64 = 101;
    const SECOND: i64 = 102;
    const FOE: i64 = 200;

    /// Owned tables for two seats on an 8 x 8 map.
    #[derive(Clone)]
    struct Fixture {
        orders: Vec<i64>,
        points: Vec<f64>,
        units: Vec<i64>,
        seats: Vec<i64>,
        visible: Vec<i64>,
        jobs: Vec<i64>,
        claims: Vec<i64>,
        sites: Vec<i64>,
        blockers: Vec<i64>,
    }

    fn unit(id: i64, seat: i64, flags: i64) -> [i64; UNIT_STRIDE] {
        let mut row = [0; UNIT_STRIDE];
        (row[0], row[1], row[6], row[10], row[15]) = (id, seat, flags, IDLE, -1);
        row
    }

    impl Fixture {
        fn new() -> Self {
            let mut units = Vec::new();
            units.extend(unit(TC, 0, UNIT_FOOTPRINT));
            units.extend(unit(WORKER, 0, UNIT_MOBILE | UNIT_ARMED | UNIT_GATHERS));
            units.extend(unit(SECOND, 0, UNIT_MOBILE | UNIT_ARMED | UNIT_GATHERS));
            units.extend(unit(FOE, 1, UNIT_MOBILE));
            Fixture {
                orders: vec![],
                points: vec![],
                units,
                // defeated, limit, pop, reserved, stock, visible range
                seats: vec![0, 10, 8, 0, 100, 100, 0, 0, 0, 1, 0, 10, 1, 0, 50, 0, 0, 0, 1, 1],
                visible: vec![FOE],
                jobs: vec![],
                claims: vec![],
                sites: vec![],
                blockers: vec![],
            }
        }

        #[allow(clippy::too_many_arguments)]
        fn order(mut self, actor: i64, verb: i64, target: i64, at: Option<[f64; 2]>, item: i64, facts: i64, pop: i64, price: [i64; 4]) -> Self {
            self.orders.extend([0, actor, verb, target, i64::from(at.is_some()), item, 0, facts, pop]);
            self.orders.extend(price);
            self.points.extend(at.unwrap_or([0.0; 2]));
            self
        }

        fn plain(self, actor: i64, verb: i64, target: i64) -> Self {
            self.order(actor, verb, target, None, 0, 0, 0, [0; 4])
        }

        fn run(&self) -> Option<Settled> {
            let unit_points = vec![0.0; self.units.len() / UNIT_STRIDE * 2];
            execute(&Tables {
                orders: &self.orders,
                order_points: &self.points,
                units: &self.units,
                unit_points: &unit_points,
                seats: &self.seats,
                visible: &self.visible,
                jobs: &self.jobs,
                claims: &self.claims,
                sites: &self.sites,
                blockers: &self.blockers,
                width: 8,
                height: 8,
            })
        }

        fn results(&self) -> Vec<i64> {
            self.run().expect("valid tables").results
        }
    }

    const PRODUCE: i64 = FACT_ITEM | FACT_PRODUCES | FACT_UNLOCKED;
    const SITE: i64 = FACT_ITEM | FACT_UNLOCKED | FACT_CAN_BUILD | FACT_IN_SIGHT | FACT_ALIGNED
        | FACT_TERRAIN | FACT_SHORE;

    #[test]
    fn schedule_orders_seats_resolves_targets_and_flags_conflicts() {
        // Seat 0 is player 7 with the later priority, seat 1 is player 3.
        let seats = [7, 1, 2, 3, 0, 0];
        let requests = [
            0, 10, ATTACK, 1, 0, //
            0, 10, MOVE, 0, 0, // conflicts with the attack
            0, 11, GATHER, -2, 0, //
            1, 20, GATHER, -1, 0, // this seat knows no resource
            1, 21, STANCE, 1, 0, //
            1, 21, IDLE, 0, 0,
        ];
        let handles = [0, 1, 999];
        let out = schedule(&requests, &seats, &handles, SETTING_STANCE).unwrap();
        assert_eq!(out[0..6], [3, 4, 5, 0, 1, 2]);
        assert_eq!(out[6..12], [999, 0, 1, -1, 1, 0]);
        assert_eq!(out[12..18], [1, 1, 0, 0, 0, 0]);
        assert_eq!(out[18..24], [0, 1, 2, 3, 4, 5]); // player 3 answers first
        // Without the module a stance is an ordinary, conflicting order.
        let out = schedule(&requests, &seats, &handles, 0).unwrap();
        assert_eq!(out[12..18], [1, 1, 0, 0, 1, 1]);
        // Receipts sort by player even when a later player settled first.
        let out = schedule(&[0, 1, IDLE, 0, 0, 1, 1, IDLE, 0, 0], &[1, 5, 0, 2, 4, 0], &[], 0).unwrap();
        assert_eq!(out, [1, 0, 0, 0, 0, 0, 1, 0]);
    }

    #[test]
    fn schedule_rejects_malformed_input() {
        let seats = [1, 1, 0];
        assert!(schedule(&[0, 1, IDLE, 0], &seats, &[], 0).is_none());
        assert!(schedule(&[1, 1, IDLE, 0, 0], &seats, &[], 0).is_none());
        assert!(schedule(&[0, 1, VERBS.len() as i64, 0, 0], &seats, &[], 0).is_none());
        assert!(schedule(&[0, 1, IDLE, 0, 2], &seats, &[], 0).is_none());
        assert!(schedule(&[0, 1, IDLE, i64::MIN, 0], &seats, &[], 0).is_none());
        assert!(schedule(&[], &[1, 1, 0, 1, 2, 0], &[], 0).is_none());
        assert!(schedule(&[], &[1, 1, 0, 2, 1, 0], &[], 0).is_none());
        assert!(schedule(&[], &seats, &[0, 1, 5, 0, 1, 6], 0).is_none());
        assert!(schedule(&[], &seats, &[], 8).is_none());
    }

    #[test]
    fn reservations_carry_over_to_later_orders() {
        let price = [60, 0, 0, 0];
        let done = Fixture::new()
            .order(TC, TRAIN, 0, None, 1, PRODUCE, 1, price)
            .order(WORKER, TRAIN, 0, None, 1, PRODUCE, 1, price)
            .order(SECOND, TRAIN, 0, None, 1, PRODUCE, 2, [0; 4])
            .run()
            .unwrap();
        assert_eq!(done.results, [OK, ENQUEUE, RESOURCES, NONE, POPULATION, NONE]);
        assert_eq!(done.ledger, [1, 40, 100, 0, 0, 0, 50, 0, 0, 0]);
    }

    #[test]
    fn cancelling_refunds_and_frees_the_technology() {
        let mut f = Fixture::new();
        f.units[5] = 1; // the town center researches item 1
        f.units[15] = 1;
        f.units[16..20].copy_from_slice(&[50, 0, 0, 0]);
        f.jobs = vec![0, 1];
        let price = [150, 0, 0, 0];
        let research = |f: Fixture| f.order(WORKER, RESEARCH, 0, None, 1, PRODUCE, 0, price);
        assert_eq!(research(f.clone()).results(), [DUPLICATE_TECH, NONE]);
        let done = research(f.plain(TC, CANCEL, 0)).run().unwrap();
        assert_eq!(done.results, [OK, DEQUEUE, OK, ENQUEUE]);
        assert_eq!(done.ledger[..5], [0, 0, 100, 0, 0]);
    }

    #[test]
    fn a_field_has_one_worker_until_that_worker_leaves() {
        let mut f = Fixture::new();
        f.claims = vec![0, WORKER, 5];
        let farm = FACT_GATHERABLE | FACT_FARM | FACT_STOCKED;
        let take = |f: Fixture| f.order(SECOND, GATHER, 5, None, 0, farm, 0, [0; 4]);
        assert_eq!(take(f.clone()).results(), [FIELD_BUSY, NONE]);
        assert_eq!(take(f.clone().plain(WORKER, GUARD, 0)).results(), [OK, ASSIGN, OK, TAKE_RESET]);
        // Another seat's worker on the same key does not count.
        f.claims = vec![1, FOE, 5];
        assert_eq!(take(f).results(), [OK, TAKE_RESET]);
    }

    #[test]
    fn an_accepted_foundation_ends_the_run() {
        let at = Some([2.0, 2.0]);
        let mut f = Fixture::new()
            .order(WORKER, BUILD, 0, at, 1, SITE, 0, [0, 25, 0, 0])
            .plain(SECOND, GUARD, 0);
        f.sites = vec![0, 1, 1, 0, 2, 2];
        assert_eq!(f.results(), [OK, FOUNDATION]);
        f.blockers = vec![2, 2];
        assert_eq!(f.results(), [OCCUPIED, NONE, OK, ASSIGN]);
        f.sites.clear(); // facts promise cells, so none is a packing error
        assert!(f.run().is_none());
    }

    #[test]
    fn combat_and_movement_orders_check_sight_and_repeats() {
        let facts = FACT_HOSTILE | FACT_TARGETABLE;
        let attack = |f: Fixture, facts| f.order(WORKER, ATTACK, FOE, None, 0, facts, 0, [0; 4]);
        assert_eq!(attack(Fixture::new(), facts).results(), [OK, AIM]);
        assert_eq!(attack(Fixture::new(), FACT_HOSTILE).results(), [INCOMPATIBLE_TARGET, NONE]);
        assert_eq!(attack(Fixture::new(), FACT_TARGETABLE).results(), [NO_VISIBLE_ENEMY, NONE]);
        let mut hidden = attack(Fixture::new(), facts);
        hidden.seats[9] = 0;
        assert_eq!(hidden.results(), [NO_VISIBLE_ENEMY, NONE]);
        let step = |x| Fixture::new().order(WORKER, MOVE, 0, Some([x, 1.0]), 0, 0, 0, [0; 4]).results();
        assert_eq!(step(7.5), [OK, ASSIGN]);
        assert_eq!(step(8.0), [INVALID_DESTINATION, NONE]);
        assert_eq!(Fixture::new().plain(WORKER, IDLE, 0).results(), [OK, KEEP]);
        assert_eq!(Fixture::new().plain(FOE, IDLE, 0).results(), [UNAVAILABLE, NONE]);
        assert_eq!(Fixture::new().plain(WORKER, 0, 0).results(), [UNKNOWN, NONE]);
    }

    #[test]
    fn execute_rejects_what_it_cannot_settle_exactly() {
        assert!(Fixture::new().plain(WORKER, UNLOAD, 0).run().is_none());
        // Two live orders for one actor must have been flagged by the scheduler.
        assert!(Fixture::new().plain(WORKER, GUARD, 0).plain(WORKER, GUARD, 1).run().is_none());
        assert!(Fixture::new().order(WORKER, MOVE, 0, Some([f64::NAN, 1.0]), 0, 0, 0, [0; 4]).run().is_none());
        assert!(Fixture::new().order(TC, TRAIN, 0, None, 1, PRODUCE, 0, [-1, 0, 0, 0]).run().is_none());
        assert!(Fixture::new().order(TC, TRAIN, 0, None, 1, FACTS + 1, 0, [0; 4]).run().is_none());
        let mut f = Fixture::new().plain(WORKER, GUARD, 0);
        f.seats[9] = 2; // sight range past the end
        assert!(f.run().is_none());
        let mut f = Fixture::new().plain(WORKER, GUARD, 0);
        f.units[0] = WORKER; // duplicate id
        assert!(f.run().is_none());
        let mut f = Fixture::new().plain(WORKER, GUARD, 0);
        f.seats[4] = LIMIT + 1;
        assert!(f.run().is_none());
    }

    #[test]
    fn code_lists_have_no_duplicates() {
        for list in [&VERBS[..], &REASONS[..], &ACTIONS[..]] {
            assert_eq!(list.iter().collect::<HashSet<_>>().len(), list.len());
        }
        assert_eq!(VERBS[RALLY as usize], "rally");
        assert_eq!(REASONS[NOT_BUILDING as usize], "not_building");
        assert_eq!(ACTIONS[LEAVE as usize], "retire");
    }

    #[test]
    fn c_surface_checks_buffers_and_leaves_output_alone_on_error() {
        assert_eq!(aoes_command_version(), 1);
        let requests = [0, 1, IDLE, 0, 0];
        let seats = [1, 1, 0];
        let mut out = [77i64; 4];
        let call = |requests: *const i64, nq: usize, out: *mut i64, no: usize| {
            // SAFETY: pointers are null with length 0, live buffers of the stated
            // length, or misaligned addresses that are refused before any access.
            unsafe { aoes_command_schedule(requests, nq, seats.as_ptr(), 3, null(), 0, 0, out, no) }
        };
        let p = out.as_mut_ptr();
        assert_eq!(call(null(), 5, p, 4), AOES_ERR);
        assert_eq!(call(requests.as_ptr(), 5, p, 3), AOES_ERR);
        assert_eq!(call((p as *mut u8).wrapping_add(1) as *const i64, 1, null_mut(), 0), AOES_ERR);
        assert_eq!(call(p, 4, p, 4), AOES_ERR); // overlap
        assert_eq!(out, [77; 4]);
        assert_eq!(call(requests.as_ptr(), 5, out.as_mut_ptr(), 4), 1);
        assert_eq!(out, [0, 0, 0, 0]);
    }

    #[test]
    fn c_execute_reports_the_settled_prefix() {
        let mut f = Fixture::new()
            .order(WORKER, BUILD, 0, Some([2.0, 2.0]), 1, SITE, 0, [0, 25, 0, 0])
            .plain(SECOND, GUARD, 0);
        f.sites = vec![0, 1, 1];
        let unit_points = vec![0.0; 8];
        let run = |out: &mut [i64], ledger: &mut [i64]| {
            // SAFETY: every pointer comes from a live buffer of the stated length.
            unsafe {
                aoes_command_execute(
                    f.orders.as_ptr(), f.orders.len(), f.points.as_ptr(), f.points.len(),
                    f.units.as_ptr(), f.units.len(), unit_points.as_ptr(), unit_points.len(),
                    f.seats.as_ptr(), f.seats.len(), f.visible.as_ptr(), f.visible.len(),
                    null(), 0, null(), 0, f.sites.as_ptr(), f.sites.len(), null(), 0, 8, 8,
                    out.as_mut_ptr(), out.len(), ledger.as_mut_ptr(), ledger.len(),
                )
            }
        };
        let (mut out, mut ledger) = ([77; 4], [77; 10]);
        assert_eq!(run(&mut out[..3], &mut ledger), AOES_ERR);
        assert_eq!(run(&mut out, &mut ledger[..9]), AOES_ERR);
        assert_eq!((out, ledger), ([77; 4], [77; 10]));
        assert_eq!(run(&mut out, &mut ledger), 1);
        assert_eq!(out, [OK, FOUNDATION, 77, 77]);
        assert_eq!(ledger[..5], [0, 100, 75, 0, 0]);
    }
}
