//! Tree interpreter for the XS subset, with the instruction charges of the Python one.
//!
//! Every failure is [`Stop::Refused`]: the rule is undone and the caller repeats
//! it to produce the real diagnosis.

use super::program::{Bank, Builtin, Calc, Callee, Declare, Expr, Kind, Program, Stmt, Test, Value};
use super::vm::{compare, Machine, Run, Stop, Undo};

const LIMIT: i64 = 100_000;
const MAX_DEPTH: usize = 20;
/// Far below Python's recursion limit, where its interpreter would give up.
const MAX_FRAMES: usize = 250;
const MAX_ARRAY: usize = 65_536;
const MAX_ARRAYS: usize = 256;
const MAX_LOG: usize = 4 * 1024 * 1024;
const BAD: Stop = Stop::Refused;

type Local = Option<(Kind, Value, bool)>;

struct Call { left: i64, depth: usize, frames: usize, open: bool, context: i64 }

enum Flow { Next, Return(Value) }

pub fn truth(program: &Program, v: Value) -> bool {
    match v {
        Value::None => false,
        Value::Bool(b) => b,
        Value::Int(n) => n != 0,
        Value::Float(x) => x != 0.0,
        Value::Str(s) => !program.strings[s as usize].is_empty(),
    }
}

fn single(x: f64) -> Run<Value> {
    let x = x as f32;
    if x.is_finite() { Ok(Value::Float(f64::from(x))) } else { Err(BAD) }
}

fn integer(n: i128) -> Run<Value> {
    i32::try_from(n).map(|n| Value::Int(i64::from(n))).map_err(|_| BAD)
}

/// Python numbers. Booleans count as integers.
#[derive(Clone, Copy)]
enum Number { Int(i64), Float(f64) }

impl Number {
    fn of(v: Value) -> Run<Self> {
        match v {
            Value::Bool(b) => Ok(Self::Int(i64::from(b))),
            Value::Int(n) => Ok(Self::Int(n)),
            Value::Float(x) => Ok(Self::Float(x)),
            _ => Err(BAD),
        }
    }
    /// Exact: the caller never sends integers beyond 2**53.
    fn float(self) -> f64 {
        match self { Self::Int(n) => n as f64, Self::Float(x) => x }
    }
}

pub fn convert(program: &Program, kind: Kind, v: Value) -> Run<Value> {
    if kind == Kind::Str {
        return if matches!(v, Value::Str(_)) { Ok(v) } else { Err(BAD) };
    }
    let n = Number::of(v)?;
    match (kind, n) {
        (Kind::Bool, _) => Ok(Value::Bool(truth(program, v))),
        (Kind::Int, Number::Int(n)) => integer(i128::from(n)),
        // A value outside i32 is refused, so the saturating cast is safe.
        (Kind::Int, Number::Float(x)) => integer(i128::from(x.trunc() as i64)),
        (Kind::Float, n) => single(n.float()),
        _ => Err(BAD),
    }
}

fn index(v: Value, low: i64, high: i64) -> Run<usize> {
    match v {
        Value::Int(n) if (low..=high).contains(&n) => Ok(n as usize),
        _ => Err(BAD),
    }
}

fn test(program: &Program, a: Value, t: Test, b: Value) -> Run<bool> {
    if let (Value::Str(a), Value::Str(b)) = (a, b) {
        return Ok(compare(&program.strings[a as usize], t, &program.strings[b as usize]));
    }
    if let (Ok(a), Ok(b)) = (Number::of(a), Number::of(b)) {
        return Ok(match (a, b) {
            (Number::Int(a), Number::Int(b)) => compare(a, t, b),
            (a, b) => compare(a.float(), t, b.float()),
        });
    }
    // Unlike types are never equal and have no order.
    let same = a == Value::None && b == Value::None;
    match t { Test::Eq => Ok(same), Test::Ne => Ok(!same), _ => Err(BAD) }
}

fn calculate(op: Calc, a: Value, b: Value) -> Run<Value> {
    if let (Number::Int(a), Number::Int(b)) = (Number::of(a)?, Number::of(b)?) {
        let (x, y) = (i128::from(a), i128::from(b));
        return match op {
            Calc::Add => integer(x + y),
            Calc::Sub => integer(x - y),
            Calc::Mul => integer(x * y),
            _ if b == 0 => Err(BAD),
            // True division first, then truncation, like the Python interpreter.
            Calc::Div => integer(i128::from((a as f64 / b as f64).trunc() as i64)),
            Calc::Rem => {
                let r = x % y;
                integer(if r != 0 && (r < 0) != (y < 0) { r + y } else { r })
            }
        };
    }
    let (x, y) = (Number::of(a)?.float(), Number::of(b)?.float());
    single(match op {
        Calc::Add => x + y,
        Calc::Sub => x - y,
        Calc::Mul => x * y,
        _ if y == 0.0 => return Err(BAD),
        Calc::Div => x / y,
        Calc::Rem => {
            let r = x % y;
            if r == 0.0 { 0f64.copysign(y) } else if (y < 0.0) != (r < 0.0) { r + y } else { r }
        }
    })
}

/// Entry from a PER rule: no arguments, and nothing may stay open.
pub fn call(m: &mut Machine, function: usize) -> Run<Value> {
    let mut c = Call { left: LIMIT, depth: 0, frames: 0, open: false, context: -1 };
    let value = c.function(m, function, Vec::new())?;
    if c.open || c.context != -1 { Err(BAD) } else { Ok(value) }
}

impl Call {
    fn charge(&mut self) -> Run<()> {
        self.left -= 1;
        if self.left < 0 { Err(BAD) } else { Ok(()) }
    }

    fn enter(&mut self) -> Run<()> {
        self.frames += 1;
        if self.frames > MAX_FRAMES { Err(BAD) } else { Ok(()) }
    }

    fn function(&mut self, m: &mut Machine, id: usize, args: Vec<Value>) -> Run<Value> {
        let program = m.program;
        let f = &program.functions[id];
        if self.depth >= MAX_DEPTH || args.len() > f.params.len() {
            return Err(BAD);
        }
        self.enter()?;
        self.depth += 1;
        let mut local: Vec<Local> = vec![None; f.slots];
        for (i, p) in f.params.iter().enumerate() {
            match args.get(i) {
                Some(&v) => local[p.slot] = Some((p.kind, convert(program, p.kind, v)?, false)),
                None if p.value.is_some() => {
                    self.charge()?;
                    self.declare(m, p, &mut local)?;
                }
                None => return Err(BAD),
            }
        }
        let value = match self.execute(m, &f.body, &mut local)? {
            Flow::Next => Value::None,
            Flow::Return(v) => v,
        };
        self.depth -= 1;
        self.frames -= 1;
        match (f.kind, value) {
            (Kind::Void, Value::None) => Ok(Value::None),
            (Kind::Void, _) => Err(BAD),
            (kind, v) => convert(program, kind, v),
        }
    }

    fn declare(&mut self, m: &mut Machine, d: &Declare, local: &mut [Local]) -> Run<()> {
        let v = match &d.value {
            Some(e) => convert(m.program, d.kind, self.expr(m, e, local)?)?,
            None => match d.kind {
                Kind::Bool => Value::Bool(false),
                Kind::Int => Value::Int(0),
                Kind::Float => Value::Float(0.0),
                // The empty string is not interned unless the script has one.
                _ => m.program.strings.iter().position(|s| s.is_empty())
                    .map(|i| Value::Str(i as u32)).ok_or(BAD)?,
            },
        };
        local[d.slot] = Some((d.kind, v, d.constant));
        Ok(())
    }

    fn execute(&mut self, m: &mut Machine, node: &Stmt, local: &mut [Local]) -> Run<Flow> {
        self.charge()?;
        self.enter()?;
        match node {
            Stmt::Block(rows) => for row in rows {
                if let Flow::Return(v) = self.execute(m, row, local)? {
                    self.frames -= 1;
                    return Ok(Flow::Return(v));
                }
            },
            Stmt::Return(e) => {
                let v = match e { Some(e) => self.expr(m, e, local)?, None => Value::None };
                self.frames -= 1;
                return Ok(Flow::Return(v));
            }
            Stmt::If(t, yes, no) => {
                let v = self.expr(m, t, local)?;
                let branch = if truth(m.program, v) { Some(yes) } else { no.as_ref() };
                if let Some(row) = branch {
                    let flow = self.execute(m, row, local)?;
                    self.frames -= 1;
                    return Ok(flow);
                }
            }
            Stmt::While(t, body) => loop {
                let v = self.expr(m, t, local)?;
                if !truth(m.program, v) {
                    break;
                }
                if let Flow::Return(v) = self.execute(m, body, local)? {
                    self.frames -= 1;
                    return Ok(Flow::Return(v));
                }
            },
            Stmt::Declare(d) => self.declare(m, d, local)?,
            Stmt::Set(slot, global, e) => {
                let own = slot.and_then(|i| local[i].map(|(kind, _, fixed)| (i, kind, fixed)));
                if let Some((i, kind, fixed)) = own {
                    if fixed {
                        return Err(BAD);
                    }
                    let v = convert(m.program, kind, self.expr(m, e, local)?)?;
                    local[i] = Some((kind, v, false));
                } else {
                    let i = global.ok_or(BAD)?;
                    let (kind, fixed) = m.program.globals[i];
                    if fixed {
                        return Err(BAD);
                    }
                    let v = convert(m.program, kind, self.expr(m, e, local)?)?;
                    let s = m.script.as_mut().ok_or(Stop::NeedScript)?;
                    m.undo.push(Undo::Global(i, s.globals[i]));
                    s.globals[i] = v;
                }
            }
            Stmt::Run(e) => { self.expr(m, e, local)?; }
        }
        self.frames -= 1;
        Ok(Flow::Next)
    }

    fn expr(&mut self, m: &mut Machine, node: &Expr, local: &mut [Local]) -> Run<Value> {
        self.charge()?;
        self.enter()?;
        let global = |m: &Machine, i: usize| m.script.as_ref().map(|s| s.globals[i]).ok_or(Stop::NeedScript);
        let v = match node {
            Expr::Value(v) => *v,
            Expr::Foreign => return Err(BAD),
            Expr::Local(slot, outer) => match (local[*slot], outer) {
                (Some((_, v, _)), _) => v,
                (None, Some(i)) => global(m, *i)?,
                (None, None) => return Err(BAD),
            },
            Expr::Global(i) => global(m, *i)?,
            Expr::Call(callee, args) => {
                let mut values = Vec::with_capacity(args.len());
                for a in args {
                    values.push(self.expr(m, a, local)?);
                }
                match callee {
                    Callee::User(f) => self.function(m, *f, values)?,
                    Callee::Builtin(b) if self.depth < MAX_DEPTH => self.builtin(m, *b, &values)?,
                    _ => return Err(BAD),
                }
            }
            Expr::Not(e) => { let v = self.expr(m, e, local)?; Value::Bool(!truth(m.program, v)) }
            Expr::Sign(minus, e) => match (Number::of(self.expr(m, e, local)?)?, minus) {
                (Number::Int(n), true) => Value::Int(-n),
                (Number::Int(n), false) => Value::Int(n),
                (Number::Float(x), true) => Value::Float(-x),
                (Number::Float(x), false) => Value::Float(x),
            },
            Expr::And(p) | Expr::Or(p) => {
                let left = self.expr(m, &p.0, local)?;
                let left = truth(m.program, left);
                Value::Bool(if left == matches!(node, Expr::And(_)) {
                    let right = self.expr(m, &p.1, local)?;
                    truth(m.program, right)
                } else {
                    left
                })
            }
            Expr::Test(t, p) => {
                let (a, b) = (self.expr(m, &p.0, local)?, self.expr(m, &p.1, local)?);
                Value::Bool(test(m.program, a, *t, b)?)
            }
            Expr::Calc(op, p) => {
                let (a, b) = (self.expr(m, &p.0, local)?, self.expr(m, &p.1, local)?);
                calculate(*op, a, b)?
            }
        };
        self.frames -= 1;
        Ok(v)
    }

    fn builtin(&mut self, m: &mut Machine, name: Builtin, a: &[Value]) -> Run<Value> {
        let program = m.program;
        let int = |v: Value| convert(program, Kind::Int, v).and_then(|v| match v {
            Value::Int(n) => Ok(n as i32),
            _ => Err(BAD),
        });
        Ok(match name {
            Builtin::Sin | Builtin::Cos | Builtin::Acos | Builtin::Sqrt | Builtin::Abs => {
                let x = Number::of(a[0])?.float();
                let y = match name {
                    Builtin::Sin => x.sin(),
                    Builtin::Cos => x.cos(),
                    Builtin::Acos => x.acos(),
                    Builtin::Sqrt => x.sqrt(),
                    _ => x.abs(),
                };
                single(y)? // A domain error is NaN here and refused as nonfinite.
            }
            Builtin::Cast(kind) => convert(program, kind, a[0])?,
            Builtin::GetGoal => Value::Int(i64::from(m.goals.values[index(a[0], 1, 16_000)?])),
            Builtin::GetSn => Value::Int(i64::from(m.strategic.values[index(a[0], 0, 511)?])),
            Builtin::SetGoal => { m.write(Bank::Goal, index(a[0], 1, 16_000)?, int(a[1])?); Value::None }
            Builtin::SetSn => { m.write(Bank::Sn, index(a[0], 0, 511)?, int(a[1])?); Value::None }
            Builtin::Random => {
                let n = index(a[0], 1, i64::from(i32::MAX))?;
                Value::Int(m.draw(1, n as u32)?)
            }
            Builtin::Context => {
                let who = Number::of(a[0])?.float();
                if who != program.seat as f64 && who != -1.0 {
                    return Err(BAD);
                }
                self.context = who as i64;
                Value::None
            }
            Builtin::CreateFile => {
                if self.context != program.seat || self.open || a[0] != Value::Bool(true) {
                    return Err(BAD);
                }
                self.open = true;
                Value::Bool(true)
            }
            Builtin::CloseFile => {
                if !self.open {
                    return Err(BAD);
                }
                self.open = false;
                Value::None
            }
            _ => return self.stateful(m, name, a, int),
        })
    }

    fn stateful(&mut self, m: &mut Machine, name: Builtin, a: &[Value],
                int: impl Fn(Value) -> Run<i32>) -> Run<Value> {
        let seat = m.program.seat;
        let Machine { script, undo, .. } = m;
        let s = script.as_mut().ok_or(Stop::NeedScript)?;
        let total = |s: &super::vm::Script| s.arrays.iter().map(Vec::len).sum::<usize>();
        let last = s.arrays.len() as i64 - 1;
        Ok(match name {
            Builtin::WriteInt => {
                if !self.open || self.context != seat || s.log_before + 4 * s.log.len() >= MAX_LOG {
                    return Err(BAD);
                }
                s.log.push(int(a[0])?);
                Value::None
            }
            Builtin::Chat => {
                if matches!(a[0], Value::Float(_)) {
                    return Err(BAD); // Python's float text is left to Python.
                }
                s.messages.push(a[0]);
                Value::None
            }
            Builtin::ArrayCreate => {
                let size = index(a[0], 0, MAX_ARRAY as i64)?;
                if s.arrays.len() >= MAX_ARRAYS || total(s) + size > MAX_ARRAY {
                    return Err(BAD);
                }
                s.arrays.push(vec![int(a[1])?; size]);
                s.array_touched.push(true);
                undo.push(Undo::NewArray);
                Value::Int(last + 1)
            }
            Builtin::ArrayGet => {
                let (Value::Int(x), Value::Int(y)) = (a[0], a[1]) else { return Err(BAD) };
                let cell = usize::try_from(x).ok().and_then(|x| s.arrays.get(x))
                    .and_then(|row| row.get(usize::try_from(y).ok()?));
                if cell.is_none() {
                    s.default_reads += 1;
                }
                Value::Int(cell.map_or(0, |&n| i64::from(n)))
            }
            Builtin::ArraySize => Value::Int(s.arrays[index(a[0], 0, last)?].len() as i64),
            Builtin::ArrayResize => {
                let (i, n) = (index(a[0], 0, last)?, index(a[1], 0, MAX_ARRAY as i64)?);
                let old = s.arrays[i].len();
                if total(s) - old + n > MAX_ARRAY {
                    return Err(BAD);
                }
                let tail = if n < old { s.arrays[i].split_off(n) } else { Vec::new() };
                s.arrays[i].resize(n, 0);
                undo.push(Undo::Resize(i, n.min(old), tail));
                Value::Bool(true)
            }
            Builtin::ArraySet => {
                let row = index(a[0], 0, last)?;
                let i = index(a[1], 0, s.arrays[row].len() as i64 - 1)?;
                let new = int(a[2])?;
                undo.push(Undo::Cell(row, i, s.arrays[row][i]));
                s.arrays[row][i] = new;
                Value::Bool(true)
            }
            _ => return Err(BAD),
        })
    }
}
