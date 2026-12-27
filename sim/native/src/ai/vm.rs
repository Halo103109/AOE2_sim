//! One stretch of a PER scan on copies of the caller's registers.
//!
//! A rule either completes here or leaves no trace: every write is journaled
//! until the rule ends. The caller then runs an unfinished rule itself, so
//! services, approximations and every error keep their one Python meaning.

use std::collections::HashMap;

use super::program::{Bank, Code, Command, Fact, Gate, Math, Operand, Program, Test, Value, GOALS, STRATEGIC};
use super::twister::Twister;

/// Why a stretch ended.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Stop {
    /// The next rule is the end of the scan or outside of it.
    Done = 0,
    /// The rule needs a command that only the caller implements.
    Foreign = 1,
    /// The rule needs the generator of the PER state.
    NeedRoll = 2,
    /// The rule needs the XS state.
    NeedScript = 3,
    Budget = 4,
    /// Enough results to hand over. Call again to continue.
    Chunk = 5,
    /// The rule fails or needs an approximation.
    Refused = 6,
    /// A repeated loop that the caller may batch.
    Loop = 7,
    /// The rule needs the generator of the XS state.
    NeedScriptRoll = 8,
}

pub type Run<T> = Result<T, Stop>;
const CHUNK: usize = 2048;
const TIMERS: i64 = 65_535;
const MAX_CALLS: i64 = 1024;

pub fn wrap(value: i64) -> i32 {
    value as i32
}

pub fn compare<T: PartialOrd>(a: T, op: Test, b: T) -> bool {
    match op {
        Test::Eq => a == b, Test::Ne => a != b, Test::Lt => a < b,
        Test::Le => a <= b, Test::Gt => a > b, Test::Ge => a >= b,
    }
}

fn divide(a: i64, b: i64, nearest: bool) -> i64 {
    let (q, r) = (a.abs() / b.abs(), a.abs() % b.abs());
    let q = if nearest && r * 2 >= b.abs() { q + 1 } else { q };
    if (a < 0) != (b < 0) { -q } else { q }
}

/// Division by zero is filtered by the caller.
fn arithmetic(a: i64, op: Math, b: i64) -> i32 {
    wrap(match op {
        Math::Set => b,
        Math::Neg => -b,
        Math::Add => a + b,
        Math::Sub => a - b,
        Math::Mul => a * b,
        Math::Max => a.max(b),
        Math::Min => a.min(b),
        Math::Near => divide(a, b, true),
        Math::Trunc => divide(a, b, false),
        Math::Mod => a - b * divide(a, b, false),
        Math::Percent => divide(a * b, 100, false),
        Math::Ratio => divide(a * 100, b, false),
    })
}

/// Registers with the order in which this stretch first wrote them.
pub struct Registers { pub values: Vec<i32>, touched: Vec<bool>, pub order: Vec<u32> }

impl Registers {
    fn new(values: &[i32]) -> Self {
        Self { values: values.to_vec(), touched: vec![false; values.len()], order: Vec::new() }
    }
}

pub enum Undo {
    Register(Bank, usize, i32, bool),
    Timer(i64, Option<i64>),
    Global(usize, Value),
    Cell(usize, usize, i32),
    NewArray,
    Resize(usize, usize, Vec<i32>),
}

#[derive(Clone, Copy)]
struct Marks {
    events: usize, timers: usize, disabled: usize, log: usize, messages: usize,
    default_reads: i64, roll: i64, calls: i64, ran: u64,
}

/// XS state that outlives a call.
pub struct Script {
    pub globals: Vec<Value>,
    pub arrays: Vec<Vec<i32>>,
    pub log_before: usize,
    pub log: Vec<i32>,
    pub messages: Vec<Value>,
    pub default_reads: i64,
    pub global_touched: Vec<bool>,
    pub array_touched: Vec<bool>,
}

pub struct Start<'a> {
    pub ms: i64, pub seconds: i64, pub roll: i64, pub pc: i64, pub stop: i64, pub left: i64,
    pub fast: bool, pub calls: i64, pub players: u32,
    pub goals: &'a [i32], pub strategic: &'a [i32], pub timers: &'a [i64], pub disabled: &'a [u8],
    pub random: Option<Twister>, pub script: Option<Script>, pub script_random: Option<Twister>,
}

pub struct Machine<'a> {
    pub program: &'a Program,
    pub ms: i64,
    seconds: i64,
    pub roll: i64,
    pub calls: i64,
    pub left: i64,
    stop: i64,
    fast: bool,
    players: u32,
    pub goals: Registers,
    pub strategic: Registers,
    timers: HashMap<i64, i64>,
    pub timer_log: Vec<[i64; 3]>,
    disabled: Vec<u8>,
    pub newly_disabled: Vec<i64>,
    pub fired: Vec<i64>,
    counts: Vec<i64>,
    pub count_order: Vec<u32>,
    pending: Vec<u32>,
    pub events: Vec<[i64; 3]>,
    pub loops: Vec<(i64, i64)>,
    loop_index: HashMap<i64, usize>,
    pub undo: Vec<Undo>,
    pub random: Option<Twister>,
    pub script_random: Option<Twister>,
    saved: [Option<Twister>; 2],
    pub drew: [bool; 2],
    pub script: Option<Script>,
    pub ran: u64,
    pub cause: i64,
    /// Last command of the last rule that completed here, -1 before the first.
    pub op: i64,
    pub last: i64,
    pub visited: i64,
    next: i64,
    jumped: bool,
}

impl<'a> Machine<'a> {
    pub fn new(program: &'a Program, s: Start) -> Self {
        Self {
            program, ms: s.ms, seconds: s.seconds, roll: s.roll, calls: s.calls, left: s.left,
            stop: s.stop, fast: s.fast, players: s.players,
            goals: Registers::new(s.goals), strategic: Registers::new(s.strategic),
            timers: s.timers.chunks_exact(2).map(|t| (t[0], t[1])).collect(), timer_log: Vec::new(),
            disabled: s.disabled.to_vec(), newly_disabled: Vec::new(), fired: Vec::new(),
            counts: vec![0; program.operations], count_order: Vec::new(), pending: Vec::new(),
            events: Vec::new(), loops: Vec::new(), loop_index: HashMap::new(), undo: Vec::new(),
            random: s.random, script_random: s.script_random, saved: [None, None], drew: [false; 2],
            script: s.script, ran: 0, cause: -1, op: -1, last: -1, visited: 0, next: s.pc, jumped: false,
        }
    }

    pub fn counted(&self) -> impl Iterator<Item = (i64, i64)> + '_ {
        self.count_order.iter().map(|&op| (i64::from(op), self.counts[self.program.slots[op as usize]]))
    }

    fn marks(&self) -> Marks {
        let s = self.script.as_ref();
        Marks {
            events: self.events.len(), timers: self.timer_log.len(), disabled: self.newly_disabled.len(),
            log: s.map_or(0, |s| s.log.len()), messages: s.map_or(0, |s| s.messages.len()),
            default_reads: s.map_or(0, |s| s.default_reads), roll: self.roll, calls: self.calls, ran: self.ran,
        }
    }

    fn rollback(&mut self, m: Marks) {
        while let Some(entry) = self.undo.pop() {
            match entry {
                Undo::Register(bank, key, old, first) => {
                    let regs = if bank == Bank::Goal { &mut self.goals } else { &mut self.strategic };
                    regs.values[key] = old;
                    if first {
                        regs.touched[key] = false;
                        regs.order.pop();
                    }
                }
                Undo::Timer(key, Some(old)) => { self.timers.insert(key, old); }
                Undo::Timer(key, None) => { self.timers.remove(&key); }
                other => if let Some(s) = self.script.as_mut() {
                    match other {
                        Undo::Global(i, old) => s.globals[i] = old,
                        Undo::Cell(a, i, old) => s.arrays[a][i] = old,
                        Undo::NewArray => { s.arrays.pop(); s.array_touched.pop(); }
                        Undo::Resize(a, len, tail) => {
                            s.arrays[a].truncate(len);
                            s.arrays[a].extend(tail);
                        }
                        _ => {}
                    }
                },
            }
        }
        self.events.truncate(m.events);
        self.timer_log.truncate(m.timers);
        for pc in self.newly_disabled.drain(m.disabled..) {
            self.disabled[pc as usize] = 0;
        }
        if let Some(s) = self.script.as_mut() {
            s.log.truncate(m.log);
            s.messages.truncate(m.messages);
            s.default_reads = m.default_reads;
        }
        (self.roll, self.calls, self.ran) = (m.roll, m.calls, m.ran);
        for (which, live) in [&mut self.random, &mut self.script_random].into_iter().enumerate() {
            if let Some(old) = self.saved[which].take() {
                *live = Some(old);
            }
        }
        self.pending.clear();
        self.jumped = false;
    }

    /// Draw below n, keeping the generator as it was at the start of the rule.
    pub fn draw(&mut self, which: usize, n: u32) -> Run<i64> {
        let (live, need) = if which == 0 { (&mut self.random, Stop::NeedRoll) }
            else { (&mut self.script_random, Stop::NeedScriptRoll) };
        let rng = live.as_mut().ok_or(need)?;
        if self.saved[which].is_none() {
            self.saved[which] = Some(rng.clone());
        }
        Ok(i64::from(rng.below(n)))
    }

    pub fn write(&mut self, bank: Bank, key: usize, value: i32) {
        let regs = if bank == Bank::Goal { &mut self.goals } else { &mut self.strategic };
        let first = !regs.touched[key];
        self.undo.push(Undo::Register(bank, key, regs.values[key], first));
        if first {
            regs.touched[key] = true;
            regs.order.push(key as u32);
        }
        regs.values[key] = value;
    }

    fn value(&self, x: Operand) -> i64 {
        match x {
            Operand::Const(n) => n,
            Operand::Goal(k) => i64::from(self.goals.values[k]),
            Operand::Sn(k) => i64::from(self.strategic.values[k]),
        }
    }

    fn address(n: i64) -> Run<usize> {
        if (1..=GOALS).contains(&n) { Ok(n as usize) } else { Err(Stop::Refused) }
    }

    fn timer(n: i64) -> Run<i64> {
        if (0..=TIMERS).contains(&n) { Ok(n) } else { Err(Stop::Refused) }
    }

    fn status(&self, n: i64) -> Run<i64> {
        Ok(match self.timers.get(&Self::timer(n)?) {
            None => 0,
            Some(&at) if at > self.ms => 2,
            Some(_) => 1,
        })
    }

    fn jump(&mut self, to: i64) -> Run<bool> {
        if self.jumped {
            return Err(Stop::Refused);
        }
        (self.next, self.jumped) = (to, true);
        Ok(true)
    }

    /// `None` is an XS function without a result. It cannot be a condition.
    fn run(&mut self, c: &Command, pc: i64) -> Run<Option<bool>> {
        self.pending.push(c.op);
        let program = self.program;
        Ok(Some(match c.code {
            Code::Foreign => {
                self.cause = i64::from(c.op);
                return Err(Stop::Foreign);
            }
            Code::PlayerQuery(who, test) => {
                use super::program::PlayerCheck;
                // Resolve focus and target anew. Groups, absent register
                // sentinels and custom numbers retain the full owner walk.
                let n = match who {
                    -206 => i64::from(self.strategic.values[251]),
                    -207 => i64::from(self.strategic.values[249]),
                    _ => who,
                };
                if !(1..=8).contains(&n) {
                    self.cause = i64::from(c.op);
                    return Err(Stop::Foreign);
                }
                let bits = (self.players >> (4 * (n - 1))) & 15;
                bits & 1 != 0 && match test {
                    PlayerCheck::Valid => true,
                    PlayerCheck::Active => bits & 2 != 0,
                    PlayerCheck::Stance(s) => s == i64::from(bits >> 2),
                }
            }
            Code::Bool(b) => b,
            Code::Nothing => true,
            Code::DisableSelf => {
                if self.disabled[pc as usize] == 0 {
                    self.disabled[pc as usize] = 1;
                    self.newly_disabled.push(pc);
                }
                true
            }
            Code::Compare(bank, key, t, rhs) => {
                let regs = if bank == Bank::Goal { &self.goals } else { &self.strategic };
                compare(i64::from(regs.values[key]), t, self.value(rhs))
            }
            Code::CompareConst(left, t, rhs) => compare(left, t, self.value(rhs)),
            Code::CompareFlag(key, equal, rhs) => {
                let mask = self.value(rhs);
                (i64::from(self.goals.values[key]) & mask == mask) == equal
            }
            Code::Modify(bank, key, op, rhs) => {
                let rhs = self.value(rhs);
                let regs = if bank == Bank::Goal { &self.goals } else { &self.strategic };
                let old = i64::from(regs.values[key]);
                if rhs == 0 && matches!(op, Math::Near | Math::Trunc | Math::Ratio | Math::Mod) {
                    if bank != Bank::Goal || op != Math::Near {
                        return Err(Stop::Refused);
                    }
                    self.pending.push(program.skipped);
                    self.events.push([0, pc, key as i64]);
                } else {
                    self.write(bank, key, arithmetic(old, op, rhs));
                }
                true
            }
            Code::PointDistance(p, q, dest) => {
                let regs = &self.goals.values;
                let x = i64::from(regs[p]) - i64::from(regs[q]);
                let y = i64::from(regs[p + 1]) - i64::from(regs[q + 1]);
                // Keep the sum of squares exact. In this range the distance
                // to a half-integer is at least .25 / (2*sqrt(2)*2^20+1),
                // over 100 double ulps. Larger coordinates stay in Python.
                if x.abs() > 1 << 20 || y.abs() > 1 << 20 {
                    return Err(Stop::Refused);
                }
                let square = x * x + y * y;
                let result = ((square as f64).sqrt() + 0.5) as i32;
                self.write(Bank::Goal, dest, result);
                true
            }
            Code::AddPoint(dest, src, scale) => {
                // Read both coordinates and the factor before either write:
                // source and destination can overlap by one register.
                let regs = &self.goals.values;
                let k = self.value(scale);
                let x = i64::from(regs[dest]) + k * i64::from(regs[src]);
                let y = i64::from(regs[dest + 1]) + k * i64::from(regs[src + 1]);
                self.write(Bank::Goal, dest, wrap(x));
                self.write(Bank::Goal, dest + 1, wrap(y));
                true
            }
            Code::ModifyFlag(key, add, rhs) => {
                let (old, mask) = (i64::from(self.goals.values[key]), self.value(rhs));
                self.write(Bank::Goal, key, wrap(if add { old | mask } else { old & !mask }));
                true
            }
            Code::SetGoal(key, n) => { self.write(Bank::Goal, key, wrap(n)); true }
            Code::SetSn(key, n) => { self.write(Bank::Sn, key, wrap(n)); true }
            Code::GetIndirect(from, dest) => {
                let from = Self::address(self.value(from))?;
                self.write(Bank::Goal, dest, self.goals.values[from]);
                true
            }
            Code::SetIndirect(dest, rhs) => {
                let dest = Self::address(self.value(dest))?;
                self.write(Bank::Goal, dest, wrap(self.value(rhs)));
                true
            }
            Code::RuleId(dest) => { self.write(Bank::Goal, dest, wrap(pc)); true }
            Code::JumpBy(n) => self.jump(pc + 1 + n)?,
            Code::JumpTo(to) => self.jump(self.value(to))?,
            Code::Timer(key, period) => {
                let (key, period) = (Self::timer(self.value(key))?, self.value(period));
                if period == -1 {
                    if let Some(old) = self.timers.remove(&key) {
                        self.undo.push(Undo::Timer(key, Some(old)));
                        self.timer_log.push([key, 0, 0]);
                    }
                } else if period >= 0 {
                    let at = self.ms + period * 1000;
                    let old = self.timers.insert(key, at);
                    self.undo.push(Undo::Timer(key, old));
                    self.timer_log.push([key, 1, at]);
                } else {
                    return Err(Stop::Refused);
                }
                true
            }
            Code::Triggered(n) => self.status(n)? == 1,
            Code::Status(n, t, rhs) => compare(self.status(n)?, t, self.value(rhs)),
            Code::GetTimer(n, dest) => {
                let end = self.timers.get(&Self::timer(self.value(n))?).copied().unwrap_or(-1);
                self.write(Bank::Goal, dest, wrap(end));
                true
            }
            Code::Precise(origin, dest) => {
                let base = if origin == 0 { 0 } else { i64::from(self.goals.values[Self::address(origin)?]) };
                self.write(Bank::Goal, Self::address(dest)?, wrap(self.ms - base));
                true
            }
            Code::Roll(n) => {
                if n < 1 {
                    return Err(Stop::Refused);
                }
                self.roll = 1 + self.draw(0, n as u32)?;
                true
            }
            Code::GameTime(t, rhs) => compare(self.seconds, t, self.value(rhs)),
            Code::LastRoll(t, rhs) => compare(self.roll, t, self.value(rhs)),
            Code::Player(same) => same,
            Code::FactTime(dest) => { self.write(Bank::Goal, dest, wrap(self.seconds)); true }
            Code::FactRoll(dest) => { self.write(Bank::Goal, dest, wrap(self.roll)); true }
            Code::Script(index, name) => {
                if self.script.is_none() {
                    return Err(Stop::NeedScript);
                }
                self.calls += 1;
                if self.calls > MAX_CALLS {
                    return Err(Stop::Refused);
                }
                let result = super::xs::call(self, index)?;
                self.ran += 1;
                self.events.push([1, pc, i64::from(name)]);
                return match result {
                    Value::None => Ok(None),
                    v => Ok(Some(super::xs::truth(program, v))),
                };
            }
            Code::Log(rhs) => { let n = self.value(rhs); self.events.push([2, pc, n]); true }
            Code::Rename => { self.events.push([3, pc, 0]); true }
        }))
    }

    fn fact(&mut self, f: &Fact, pc: i64) -> Run<bool> {
        Ok(match f {
            Fact::Leaf(c) => self.run(c, pc)?.ok_or(Stop::Refused)?,
            Fact::Not(f) => !self.fact(f, pc)?,
            Fact::Join(gate, plain, pair) => {
                let left = self.fact(&pair.0, pc)?;
                let joined = match gate {
                    Gate::And => left && self.fact(&pair.1, pc)?,
                    Gate::Or => left || self.fact(&pair.1, pc)?,
                    Gate::Xor => left != self.fact(&pair.1, pc)?,
                };
                joined == *plain
            }
        })
    }

    fn rule(&mut self, pc: i64) -> Run<bool> {
        let program = self.program;
        let rule = &program.rules[pc as usize];
        for f in &rule.facts {
            if !self.fact(f, pc)? {
                return Ok(false);
            }
        }
        for c in &rule.actions {
            self.run(c, pc)?;
        }
        if self.jumped && !(0..program.rules.len() as i64).contains(&self.next) {
            return Err(Stop::Refused);
        }
        if self.fast && self.next < pc {
            // The caller batches short loops that probe object IDs. Such a loop
            // always contains a service, so leave its counter and jump alone.
            let (from, to) = (self.next as usize, pc as usize + 1);
            if to - from <= 16 && program.foreign[to] > program.foreign[from] {
                return Err(Stop::Loop);
            }
        }
        Ok(true)
    }

    fn commit(&mut self, pc: i64, fired: bool) {
        // "skipped-goal-division" is a counter beside its command, not a command.
        if let Some(&op) = self.pending.iter().rev().find(|&&op| op != self.program.skipped) {
            self.op = i64::from(op);
        }
        for op in self.pending.drain(..) {
            let slot = self.program.slots[op as usize];
            if self.counts[slot] == 0 {
                self.count_order.push(op);
            }
            self.counts[slot] += 1;
        }
        for which in 0..2 {
            self.drew[which] |= self.saved[which].take().is_some();
        }
        if let Some(s) = self.script.as_mut() {
            for entry in &self.undo {
                match entry {
                    Undo::Global(i, _) => s.global_touched[*i] = true,
                    Undo::Cell(a, ..) | Undo::Resize(a, ..) => s.array_touched[*a] = true,
                    _ => {}
                }
            }
        }
        self.undo.clear();
        self.jumped = false;
        if fired {
            self.fired.push(pc);
        }
        if self.fast && self.next < pc {
            let loops = &mut self.loops;
            let i = *self.loop_index.entry(pc).or_insert_with(|| { loops.push((pc, 0)); loops.len() - 1 });
            loops[i].1 += 1;
        }
    }

    pub fn scan(&mut self) -> Stop {
        loop {
            let pc = self.next;
            if pc == self.stop || !(0..self.stop).contains(&pc) {
                return Stop::Done;
            }
            if self.left == 0 {
                return Stop::Budget;
            }
            if self.fired.len().max(self.timer_log.len()).max(self.events.len()) >= CHUNK {
                return Stop::Chunk;
            }
            self.next = pc + 1;
            if self.disabled[pc as usize] == 0 {
                let marks = self.marks();
                match self.rule(pc) {
                    Ok(fired) => self.commit(pc, fired),
                    Err(stop) => {
                        self.rollback(marks);
                        self.next = pc;
                        return stop;
                    }
                }
            }
            self.left -= 1;
            self.last = pc;
            self.visited += 1;
        }
    }

    pub fn pc(&self) -> i64 {
        self.next
    }

    pub fn banks_fit(program: &Program, goals: usize, strategic: usize) -> bool {
        goals == GOALS as usize + 1 && strategic == STRATEGIC + program.named.len()
    }
}
