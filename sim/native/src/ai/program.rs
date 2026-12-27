//! Decode expanded PER rules and the parsed XS library into an immutable program.
//!
//! The caller sends tokens, not decisions: operations, operand prefixes, literals,
//! registers and arities are interpreted here. Anything that is not understood
//! completely becomes [`Code::Foreign`], which hands the whole rule to the caller.

use std::collections::HashMap;

pub const GOALS: i64 = 16_000;
/// Numbered strategic registers. Script-named ones get the slots after these.
pub const STRATEGIC: usize = 512;
const MAX_NEST: usize = 64;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Test { Eq, Ne, Lt, Le, Gt, Ge }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Math { Set, Neg, Add, Sub, Mul, Max, Min, Near, Trunc, Mod, Percent, Ratio }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Bank { Goal, Sn }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Operand { Const(i64), Goal(usize), Sn(usize) }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum PlayerCheck { Valid, Active, Stance(i64) }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Code {
    /// World services, approximations and malformed commands. The caller runs the rule.
    Foreign,
    Bool(bool),
    Nothing,
    DisableSelf,
    Compare(Bank, usize, Test, Operand),
    CompareConst(i64, Test, Operand),
    CompareFlag(usize, bool, Operand),
    Modify(Bank, usize, Math, Operand),
    ModifyFlag(usize, bool, Operand),
    AddPoint(usize, usize, Operand),
    PointDistance(usize, usize, usize),
    PlayerQuery(i64, PlayerCheck),
    SetGoal(usize, i64),
    SetSn(usize, i64),
    GetIndirect(Operand, usize),
    SetIndirect(Operand, Operand),
    RuleId(usize),
    JumpBy(i64),
    JumpTo(Operand),
    /// Timer number and period, both already prefixed operands.
    Timer(Operand, Operand),
    Triggered(i64),
    Status(i64, Test, Operand),
    GetTimer(Operand, usize),
    Precise(i64, i64),
    Roll(i64),
    GameTime(Test, Operand),
    LastRoll(Test, Operand),
    Player(bool),
    FactTime(usize),
    FactRoll(usize),
    /// Function index and the string holding its name.
    Script(usize, u32),
    Log(Operand),
    Rename,
}

#[derive(Debug)]
pub struct Command { pub op: u32, pub code: Code }

#[derive(Clone, Copy, Debug)]
pub enum Gate { And, Or, Xor }

#[derive(Debug)]
pub enum Fact {
    Leaf(Command),
    Not(Box<Fact>),
    /// The flag is the value of the plain gate that makes the fact true.
    Join(Gate, bool, Box<(Fact, Fact)>),
}

#[derive(Debug)]
pub struct Rule { pub facts: Vec<Fact>, pub actions: Vec<Command>, pub native_start: bool }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Kind { Void, Bool, Int, Float, Str }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Value { None, Bool(bool), Int(i64), Float(f64), Str(u32) }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Calc { Add, Sub, Mul, Div, Rem }

#[derive(Debug)]
pub enum Expr {
    Value(Value),
    /// Known only to the caller, such as an integer beyond exact double range.
    Foreign,
    Local(usize, Option<usize>),
    Global(usize),
    Call(Callee, Vec<Expr>),
    Not(Box<Expr>),
    Sign(bool, Box<Expr>),
    Test(Test, Box<(Expr, Expr)>),
    Calc(Calc, Box<(Expr, Expr)>),
    And(Box<(Expr, Expr)>),
    Or(Box<(Expr, Expr)>),
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Callee { User(usize), Builtin(Builtin), Unknown }

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Builtin {
    Sin, Cos, Acos, Sqrt, Abs, Cast(Kind), GetGoal, SetGoal, GetSn, SetSn, Random,
    ArrayCreate, ArrayResize, ArraySize, ArrayGet, ArraySet, Context, CreateFile, WriteInt,
    CloseFile, Chat,
}

#[derive(Debug)]
pub struct Declare { pub kind: Kind, pub slot: usize, pub value: Option<Expr>, pub constant: bool }

#[derive(Debug)]
pub enum Stmt {
    Block(Vec<Stmt>),
    Return(Option<Expr>),
    If(Expr, Box<Stmt>, Option<Box<Stmt>>),
    While(Expr, Box<Stmt>),
    Declare(Declare),
    Set(Option<usize>, Option<usize>, Expr),
    Run(Expr),
}

#[derive(Debug)]
pub struct Function { pub kind: Kind, pub params: Vec<Declare>, pub body: Stmt, pub slots: usize }

#[derive(Debug)]
pub struct Program {
    pub seat: i64,
    pub rules: Vec<Rule>,
    pub strings: Vec<String>,
    pub skipped: u32,
    // The string table also holds literals and symbol names. A scan needs
    // counters for instruction names and the skipped-division marker only.
    pub slots: Vec<usize>,
    pub operations: usize,
    pub hosted: bool,
    /// Prefix sum of foreign commands that interrupt a candidate span.
    /// Actions behind a player guard can still cause a runtime handoff.
    pub foreign: Vec<u32>,
    /// Strings of the script-named strategic registers, in slot order.
    pub named: Vec<u32>,
    pub globals: Vec<(Kind, bool)>,
    pub functions: Vec<Function>,
}

struct Reader<'a> { words: &'a [i64], at: usize }

impl Reader<'_> {
    fn next(&mut self) -> Option<i64> {
        let word = *self.words.get(self.at)?;
        self.at += 1;
        Some(word)
    }
    /// A length can never exceed the words that are left to describe its items.
    fn count(&mut self) -> Option<usize> {
        let n = usize::try_from(self.next()?).ok()?;
        (n <= self.words.len() - self.at).then_some(n)
    }
    fn flag(&mut self) -> Option<bool> {
        match self.next()? { 0 => Some(false), 1 => Some(true), _ => None }
    }
}

enum Tree { Word(u32), List(Vec<Tree>) }

struct Decoder<'a> {
    read: Reader<'a>,
    strings: Vec<String>,
    resolved: HashMap<u32, u32>,
    constants: HashMap<u32, i64>,
    named: HashMap<u32, usize>,
    functions: HashMap<u32, usize>,
    globals: HashMap<u32, usize>,
    seat: i64,
    scripted: bool,
    hosted: bool,
    operations: Vec<bool>,
}

fn core(token: &str) -> Option<i64> {
    Some(match token {
        "no" | "false" | "timer-disabled" | "dark-age" | "food" => 0,
        "yes" | "true" | "timer-triggered" | "feudal-age" | "wood" => 1,
        "timer-running" | "castle-age" | "stone" => 2,
        "imperial-age" | "gold" => 3,
        "post-imperial-age" => 4,
        "sn-target-player" => 249,
        "sn-focus-player" | "sn-focus-player-number" => 251,
        _ => return None,
    })
}

fn literal(token: &str) -> Option<i64> {
    let digits = token.strip_prefix(['+', '-']).unwrap_or(token);
    if digits.is_empty() || digits.len() > 11 || !digits.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let value: i64 = token.parse().ok()?;
    i32::try_from(value).ok().map(i64::from)
}

fn test(sign: &str) -> Option<Test> {
    Some(match sign {
        "==" => Test::Eq, "!=" => Test::Ne, "<" => Test::Lt,
        "<=" => Test::Le, ">" => Test::Gt, ">=" => Test::Ge,
        _ => return None,
    })
}

fn math(sign: &str) -> Option<Math> {
    Some(match sign {
        "=" => Math::Set, "neg" => Math::Neg, "+" => Math::Add, "-" => Math::Sub,
        "*" => Math::Mul, "max" => Math::Max, "min" => Math::Min, "/" => Math::Near,
        "z/" => Math::Trunc, "mod" => Math::Mod, "%*" => Math::Percent, "%/" => Math::Ratio,
        _ => return None,
    })
}

/// Operand prefix and operator of tokens like `c:+`. The last part is the operator.
fn split(spec: &str) -> (&str, &str) {
    match spec.split_once(':') {
        Some((mode, _)) => (mode, spec.rsplit(':').next().unwrap_or("")),
        None => ("c", spec),
    }
}

fn builtin(name: &str, argc: usize) -> Option<Builtin> {
    use Builtin::*;
    let (found, arity) = match name {
        "sin" => (Sin, 1), "cos" => (Cos, 1), "acos" => (Acos, 1), "sqrt" => (Sqrt, 1),
        "abs" => (Abs, 1), "bool" => (Cast(Kind::Bool), 1), "int" => (Cast(Kind::Int), 1),
        "float" => (Cast(Kind::Float), 1), "string" => (Cast(Kind::Str), 1),
        "xsGetGoal" => (GetGoal, 1), "xsSetGoal" => (SetGoal, 2),
        "xsGetStrategicNumber" => (GetSn, 1), "xsSetStrategicNumber" => (SetSn, 2),
        "xsGetRandomNumberMax" => (Random, 1), "xsArrayCreateInt" => (ArrayCreate, 3),
        "xsArrayResizeInt" => (ArrayResize, 2), "xsArrayGetSize" => (ArraySize, 1),
        "xsArrayGetInt" => (ArrayGet, 2), "xsArraySetInt" => (ArraySet, 3),
        "xsSetContextPlayer" => (Context, 1), "xsCreateFile" => (CreateFile, 1),
        "xsWriteInt" => (WriteInt, 1), "xsCloseFile" => (CloseFile, 0), "xsChatData" => (Chat, 1),
        _ => return None,
    };
    (arity == argc).then_some(found)
}

impl Decoder<'_> {
    fn id(&mut self) -> Option<u32> {
        let id = u32::try_from(self.read.next()?).ok()?;
        ((id as usize) < self.strings.len()).then_some(id)
    }

    fn tree(&mut self, depth: usize) -> Option<Tree> {
        let word = self.read.next()?;
        if word < 0 {
            let id = u32::try_from(-1 - word).ok()?;
            return ((id as usize) < self.strings.len()).then_some(Tree::Word(id));
        }
        let n = usize::try_from(word).ok()?;
        if n == 0 || depth >= MAX_NEST || n > self.read.words.len() - self.read.at {
            return None;
        }
        (0..n).map(|_| self.tree(depth + 1)).collect::<Option<_>>().map(Tree::List)
    }

    fn resolve(&self, id: u32) -> u32 {
        self.resolved.get(&id).copied().unwrap_or(id)
    }

    fn num(&self, id: u32) -> Option<i64> {
        let id = self.resolve(id);
        let token = self.strings[id as usize].as_str();
        if token == "my-player-number" {
            return Some(self.seat);
        }
        core(token).or_else(|| self.constants.get(&id).copied()).or_else(|| literal(token))
    }

    fn goal(&self, id: u32) -> Option<usize> {
        self.num(id).filter(|n| (1..=GOALS).contains(n)).map(|n| n as usize)
    }

    fn sn(&mut self, id: u32) -> Option<usize> {
        let key = self.resolve(id);
        let token = self.strings[key as usize].as_str();
        if token == "focus-player" || token == "target-player" {
            return None;
        }
        if token.starts_with("sn-") && core(token).is_none() && !self.constants.contains_key(&key) {
            let slot = STRATEGIC + self.named.len();
            return Some(*self.named.entry(key).or_insert(slot));
        }
        self.num(key).filter(|n| (0..STRATEGIC as i64).contains(n)).map(|n| n as usize)
    }

    fn operand(&mut self, spec: u32, token: u32) -> Option<Operand> {
        let spec = self.strings[spec as usize].clone();
        match split(&spec).0 {
            "c" => self.num(token).map(Operand::Const),
            "g" => self.goal(token).map(Operand::Goal),
            "s" => self.sn(token).map(Operand::Sn),
            _ => None,
        }
    }

    fn sign(&self, spec: u32) -> &str {
        split(&self.strings[spec as usize]).1
    }

    fn compared(&mut self, spec: u32, token: u32) -> Option<(Test, Operand)> {
        let rhs = self.operand(spec, token)?;
        Some((test(self.sign(spec))?, rhs))
    }

    fn point_key(&self, id: u32) -> Option<usize> {
        // Zero is the host's current point, and both registers must be legal.
        self.goal(id).filter(|&slot| slot < GOALS as usize)
    }

    fn code(&mut self, row: &[u32], fact: bool) -> Option<Code> {
        let op = self.strings[row[0] as usize].clone();
        let a = &row[1..];
        let either = matches!(op.as_str(), "up-modify-goal" | "up-modify-sn" | "xs-script-call" | "up-get-fact");
        let condition = matches!(
            op.as_str(),
            "true" | "false" | "goal" | "strategic-number" | "up-compare-goal" | "up-compare-flag"
                | "up-compare-sn" | "up-compare-const" | "timer-triggered" | "up-timer-status"
                | "game-time" | "random-number" | "player-number"
        );
        if self.hosted && fact {
            use PlayerCheck::*;
            match (op.as_str(), a) {
                ("player-valid", [n]) => return Some(Code::PlayerQuery(self.num(*n)?, Valid)),
                ("player-in-game", [n]) => return Some(Code::PlayerQuery(self.num(*n)?, Active)),
                ("stance-toward" | "players-stance", [n, s]) =>
                    return Some(Code::PlayerQuery(self.num(*n)?, Stance(self.num(*s)?))),
                _ => {}
            }
        }
        if !either && condition != fact {
            return None;
        }
        Some(match (op.as_str(), a) {
            ("true", []) => Code::Bool(true),
            ("false", []) => Code::Bool(false),
            ("do-nothing", []) => Code::Nothing,
            ("disable-self", []) => Code::DisableSelf,
            ("up-change-name", [_]) => Code::Rename,
            ("goal", [k, v]) => {
                Code::Compare(Bank::Goal, self.goal(*k)?, Test::Eq, Operand::Const(self.num(*v)?))
            }
            ("up-compare-goal", [k, s, v]) => {
                let (t, rhs) = self.compared(*s, *v)?;
                Code::Compare(Bank::Goal, self.goal(*k)?, t, rhs)
            }
            ("up-compare-sn" | "strategic-number", [k, s, v]) => {
                let (t, rhs) = self.compared(*s, *v)?;
                Code::Compare(Bank::Sn, self.sn(*k)?, t, rhs)
            }
            ("up-compare-const", [k, s, v]) => {
                let (t, rhs) = self.compared(*s, *v)?;
                Code::CompareConst(self.num(*k)?, t, rhs)
            }
            ("up-compare-flag", [k, s, v]) => {
                let rhs = self.operand(*s, *v)?;
                let equal = match self.sign(*s) { "==" => true, "!=" => false, _ => return None };
                Code::CompareFlag(self.goal(*k)?, equal, rhs)
            }
            ("up-modify-goal", [k, s, v]) => {
                let rhs = self.operand(*s, *v)?;
                Code::Modify(Bank::Goal, self.goal(*k)?, math(self.sign(*s))?, rhs)
            }
            ("up-modify-sn", [k, s, v]) => {
                let rhs = self.operand(*s, *v)?;
                Code::Modify(Bank::Sn, self.sn(*k)?, math(self.sign(*s))?, rhs)
            }
            ("up-modify-flag", [k, s, v]) => {
                let rhs = self.operand(*s, *v)?;
                let add = match self.sign(*s) { "+" => true, "-" => false, _ => return None };
                Code::ModifyFlag(self.goal(*k)?, add, rhs)
            }
            ("up-get-point-distance", [p, q, dest]) if self.hosted => {
                Code::PointDistance(self.point_key(*p)?, self.point_key(*q)?, self.goal(*dest)?)
            }
            ("up-add-point", [to, from, s, v]) if self.hosted => {
                Code::AddPoint(self.point_key(*to)?, self.point_key(*from)?, self.operand(*s, *v)?)
            }
            ("set-goal", [k, v]) => Code::SetGoal(self.goal(*k)?, self.num(*v)?),
            ("set-strategic-number", [k, v]) => Code::SetSn(self.sn(*k)?, self.num(*v)?),
            ("up-get-indirect-goal", [s, r, d]) => Code::GetIndirect(self.operand(*s, *r)?, self.goal(*d)?),
            ("up-set-indirect-goal", [s, r, t, v]) => {
                Code::SetIndirect(self.operand(*s, *r)?, self.operand(*t, *v)?)
            }
            ("up-get-rule-id", [d]) => Code::RuleId(self.goal(*d)?),
            ("up-jump-rule", [n]) => Code::JumpBy(self.num(*n)?),
            ("up-jump-direct", [s, v]) => Code::JumpTo(self.operand(*s, *v)?),
            ("enable-timer", [t, n]) => {
                Code::Timer(Operand::Const(self.num(*t)?), Operand::Const(self.num(*n)?))
            }
            ("disable-timer", [t]) => Code::Timer(Operand::Const(self.num(*t)?), Operand::Const(-1)),
            ("up-set-timer", [s, t, q, n]) => Code::Timer(self.operand(*s, *t)?, self.operand(*q, *n)?),
            ("timer-triggered", [t]) => Code::Triggered(self.num(*t)?),
            ("up-timer-status", [t, s, v]) => {
                let (sign, rhs) = self.compared(*s, *v)?;
                Code::Status(self.num(*t)?, sign, rhs)
            }
            ("up-get-timer", [s, t, d]) => Code::GetTimer(self.operand(*s, *t)?, self.goal(*d)?),
            ("up-get-precise-time", [o, d]) => Code::Precise(self.num(*o)?, self.num(*d)?),
            ("generate-random-number", [n]) => Code::Roll(self.num(*n)?),
            ("game-time", [s, v]) => {
                let (t, rhs) = self.compared(*s, *v)?;
                Code::GameTime(t, rhs)
            }
            ("random-number", [s, v]) => {
                let (t, rhs) = self.compared(*s, *v)?;
                Code::LastRoll(t, rhs)
            }
            ("player-number", [n]) => Code::Player(self.num(*n)? == self.seat),
            ("up-get-fact", [key, _, d]) => match self.strings[*key as usize].as_str() {
                "game-time" | "0" => Code::FactTime(self.goal(*d)?),
                "random-number" => Code::FactRoll(self.goal(*d)?),
                _ => return None,
            },
            ("up-log-data", [_, _, s, v]) => Code::Log(self.operand(*s, *v)?),
            ("xs-script-call", [name]) if self.scripted => {
                // The library names functions without the quotes of the PER token.
                let raw = self.strings[self.resolve(*name) as usize].trim_matches('"').to_string();
                let id = self.strings.iter().position(|s| *s == raw)? as u32;
                if raw.chars().count() > 128 {
                    return None;
                }
                Code::Script(*self.functions.get(&id)?, id)
            }
            _ => return None,
        })
    }

    fn command(&mut self, row: &[Tree], fact: bool) -> Option<Command> {
        let flat: Option<Vec<u32>> =
            row.iter().map(|t| if let Tree::Word(id) = t { Some(*id) } else { None }).collect();
        let Tree::Word(op) = row.first()? else { return None };
        self.operations[*op as usize] = true;
        let code = flat.and_then(|r| self.code(&r, fact)).unwrap_or(Code::Foreign);
        Some(Command { op: *op, code })
    }

    fn fact(&mut self, tree: &Tree) -> Option<Fact> {
        let Tree::List(row) = tree else { return None };
        let Tree::Word(op) = row.first()? else { return None };
        let gate = match self.strings[*op as usize].as_str() {
            "not" if row.len() == 2 => return Some(Fact::Not(Box::new(self.fact(&row[1])?))),
            "and" => (Gate::And, true), "nand" => (Gate::And, false),
            "or" => (Gate::Or, true), "nor" => (Gate::Or, false),
            "xor" => (Gate::Xor, true), "xnor" => (Gate::Xor, false),
            _ => return Some(Fact::Leaf(self.command(row, true)?)),
        };
        if row.len() != 3 {
            return None;
        }
        Some(Fact::Join(gate.0, gate.1, Box::new((self.fact(&row[1])?, self.fact(&row[2])?))))
    }

    fn kind(&mut self) -> Option<Kind> {
        Some(match self.read.next()? {
            0 => Kind::Void, 1 => Kind::Bool, 2 => Kind::Int, 3 => Kind::Float, 4 => Kind::Str,
            _ => return None,
        })
    }

    fn pair(&mut self, locals: &mut HashMap<u32, usize>, depth: usize) -> Option<Box<(Expr, Expr)>> {
        Some(Box::new((self.expr(locals, depth)?, self.expr(locals, depth)?)))
    }

    fn expr(&mut self, locals: &mut HashMap<u32, usize>, depth: usize) -> Option<Expr> {
        // The Python parser bounds expressions at 64 and statements at 48 levels.
        if depth > 256 {
            return None;
        }
        let next = depth + 1;
        Some(match self.read.next()? {
            0 => {
                let n = self.read.next()?;
                if n.unsigned_abs() <= 1 << 53 { Expr::Value(Value::Int(n)) } else { Expr::Foreign }
            }
            1 => {
                // Python rounds a float literal to single precision on every read.
                let x = f64::from_bits(self.read.next()? as u64) as f32;
                if x.is_finite() { Expr::Value(Value::Float(f64::from(x))) } else { Expr::Foreign }
            }
            2 => Expr::Value(Value::Bool(self.read.flag()?)),
            3 => Expr::Value(Value::Str(self.id()?)),
            4 => Expr::Foreign,
            5 => {
                let name = self.id()?;
                let global = self.globals.get(&name).copied();
                match (locals.get(&name), global) {
                    (Some(&slot), _) => Expr::Local(slot, global),
                    (None, Some(index)) => Expr::Global(index),
                    (None, None) => Expr::Foreign,
                }
            }
            6 => {
                let name = self.id()?;
                let n = self.read.count()?;
                let args = (0..n).map(|_| self.expr(locals, next)).collect::<Option<Vec<_>>>()?;
                let callee = match self.functions.get(&name) {
                    Some(&f) => Callee::User(f),
                    None => builtin(&self.strings[name as usize], n).map_or(Callee::Unknown, Callee::Builtin),
                };
                Expr::Call(callee, args)
            }
            7 => match self.read.next()? {
                0 => Expr::Not(Box::new(self.expr(locals, next)?)),
                sign @ (1 | 2) => Expr::Sign(sign == 1, Box::new(self.expr(locals, next)?)),
                _ => return None,
            },
            8 => match self.read.next()? {
                0 => Expr::Or(self.pair(locals, next)?),
                1 => Expr::And(self.pair(locals, next)?),
                op @ 2..=7 => {
                    let t = [Test::Eq, Test::Ne, Test::Le, Test::Lt, Test::Ge, Test::Gt][op as usize - 2];
                    Expr::Test(t, self.pair(locals, next)?)
                }
                op @ 8..=12 => {
                    let c = [Calc::Add, Calc::Sub, Calc::Mul, Calc::Div, Calc::Rem][op as usize - 8];
                    Expr::Calc(c, self.pair(locals, next)?)
                }
                _ => return None,
            },
            _ => return None,
        })
    }

    fn declare(&mut self, locals: &mut HashMap<u32, usize>, depth: usize) -> Option<Declare> {
        let kind = self.kind()?;
        let name = self.id()?;
        // Names of a function are listed first, so a read before this line finds the slot too.
        let slot = *locals.get(&name)?;
        let value = if self.read.flag()? { Some(self.expr(locals, depth + 1)?) } else { None };
        let constant = self.read.flag()?;
        (kind != Kind::Void).then_some(Declare { kind, slot, value, constant })
    }

    fn stmt(&mut self, locals: &mut HashMap<u32, usize>, depth: usize) -> Option<Stmt> {
        if depth > 256 {
            return None;
        }
        let next = depth + 1;
        Some(match self.read.next()? {
            10 => {
                let n = self.read.count()?;
                Stmt::Block((0..n).map(|_| self.stmt(locals, next)).collect::<Option<_>>()?)
            }
            11 => Stmt::Return(if self.read.flag()? { Some(self.expr(locals, next)?) } else { None }),
            12 => {
                let test = self.expr(locals, next)?;
                let yes = Box::new(self.stmt(locals, next)?);
                let no = if self.read.flag()? { Some(Box::new(self.stmt(locals, next)?)) } else { None };
                Stmt::If(test, yes, no)
            }
            13 => Stmt::While(self.expr(locals, next)?, Box::new(self.stmt(locals, next)?)),
            14 => Stmt::Declare(self.declare(locals, next)?),
            15 => {
                let name = self.id()?;
                let value = self.expr(locals, next)?;
                Stmt::Set(locals.get(&name).copied(), self.globals.get(&name).copied(), value)
            }
            16 => Stmt::Run(self.expr(locals, next)?),
            _ => return None,
        })
    }

    fn function(&mut self) -> Option<Function> {
        let kind = self.kind()?;
        let n = self.read.count()?;
        let mut locals = HashMap::new();
        for _ in 0..n {
            let name = self.id()?;
            let slot = locals.len();
            locals.entry(name).or_insert(slot);
        }
        let n = self.read.count()?;
        let params = (0..n).map(|_| self.declare(&mut locals, 0)).collect::<Option<_>>()?;
        let body = self.stmt(&mut locals, 0)?;
        Some(Function { kind, params, body, slots: locals.len() })
    }
}

impl Command {
    fn foreign(&self) -> bool {
        self.code == Code::Foreign
    }
}

impl Fact {
    fn first(&self) -> &Command {
        match self {
            Fact::Leaf(c) => c,
            Fact::Not(f) => f.first(),
            Fact::Join(_, _, pair) => pair.0.first(),
        }
    }
    fn foreign(&self) -> u32 {
        match self {
            Fact::Leaf(c) => u32::from(c.foreign()),
            Fact::Not(f) => f.foreign(),
            Fact::Join(_, _, pair) => pair.0.foreign() + pair.1.foreign(),
        }
    }
}

impl Program {
    /// Zero means Python owns the first test. Minus one marks a mixed
    /// rule with a startable prefix. Otherwise estimate consecutive rules,
    /// including short-circuitable player queries. A closed backward
    /// edge can make a short arithmetic loop worth entering.
    pub fn spans(&self) -> Vec<i64> {
        let mut lengths = vec![0; self.rules.len()];
        let mut next = 0;
        for (pc, rule) in self.rules.iter().enumerate().rev() {
            if self.foreign[pc] != self.foreign[pc + 1] {
                lengths[pc] = if rule.native_start { -1 } else { 0 };
                next = 0;
                continue;
            }
            next += 1;
            for command in &rule.actions {
                let to = match command.code {
                    Code::JumpBy(n) => pc as i64 + 1 + n,
                    Code::JumpTo(Operand::Const(n)) => n,
                    _ => continue,
                };
                if (0..=pc as i64).contains(&to) {
                    if self.foreign[to as usize] == self.foreign[pc] {
                        next = i64::from(i32::MAX);
                    } else if pc - (to as usize) < 16 {
                        // The VM returns this back-edge to the host batcher.
                        // Do not charge the following block to the estimate.
                        next = 1;
                    }
                    break;
                }
            }
            lengths[pc] = next;
        }
        lengths
    }
}

/// See `sim/native/ai.md` for the word layout. `None` means a malformed stream.
pub fn decode(words: &[i64], blob: &[u8]) -> Option<Program> {
    let mut read = Reader { words, at: 0 };
    let hosted = match read.next()? { 1 => false, 2 => true, _ => return None };
    let seat = read.next().filter(|n| (1..=i64::from(i32::MAX)).contains(n))?;
    let n = read.count()?;
    let mut strings = Vec::with_capacity(n);
    let mut start = 0usize;
    for _ in 0..n {
        let end = start.checked_add(read.count_bytes()?)?;
        strings.push(std::str::from_utf8(blob.get(start..end)?).ok()?.to_string());
        start = end;
    }
    if start != blob.len() || n == 0 {
        return None;
    }
    let mut d = Decoder {
        operations: vec![false; n],
        read, strings, resolved: HashMap::new(), constants: HashMap::new(), named: HashMap::new(),
        functions: HashMap::new(), globals: HashMap::new(), seat, scripted: false, hosted,
    };
    for _ in 0..d.read.count()? {
        let (a, b) = (d.id()?, d.id()?);
        d.resolved.insert(a, b);
    }
    for _ in 0..d.read.count()? {
        let key = d.id()?;
        let value = i32::try_from(d.read.next()?).ok()?;
        d.constants.insert(key, i64::from(value));
    }
    // The XS library comes first: rules refer to its functions by name.
    d.scripted = d.read.flag()?;
    let mut globals = Vec::new();
    for i in 0..d.read.count()? {
        let name = d.id()?;
        let kind = d.kind()?;
        globals.push((kind, d.read.flag()?));
        d.globals.insert(name, i);
    }
    let count = d.read.count()?;
    for i in 0..count {
        let name = d.id()?;
        d.functions.insert(name, i);
    }
    if d.functions.len() != count || d.globals.len() != globals.len() {
        return None;
    }
    let functions = (0..count).map(|_| d.function()).collect::<Option<Vec<_>>>()?;
    let mut rules = Vec::new();
    let mut foreign = vec![0u32];
    for _ in 0..d.read.count()? {
        let n = d.read.count()?;
        let mut facts = Vec::with_capacity(n);
        for _ in 0..n {
            let tree = d.tree(0)?;
            facts.push(d.fact(&tree)?);
        }
        let n = d.read.count()?;
        let mut actions = Vec::with_capacity(n);
        for _ in 0..n {
            let Tree::List(row) = d.tree(0)? else { return None };
            actions.push(d.command(&row, false)?);
        }
        let more = facts.iter().map(Fact::foreign).sum::<u32>()
            + actions.iter().map(|c| u32::from(c.foreign())).sum::<u32>();
        // A player guard rejects out-of-lobby numbers before any action.
        // A failed guard may therefore keep looping here. A successful one
        // still hands off the entire rule before a foreign action is visible.
        let guarded = matches!(facts.first()?, Fact::Leaf(Command { code: Code::PlayerQuery(..), .. }))
            && facts.iter().all(|f| f.foreign() == 0);
        foreign.push(foreign.last()? + if guarded { 0 } else { more });
        let native_start = !facts.first()?.first().foreign();
        rules.push(Rule { facts, actions, native_start });
    }
    if d.read.at != words.len() {
        return None;
    }
    let skipped = d.strings.iter().position(|s| s == "skipped-goal-division")? as u32;
    let mut named: Vec<(usize, u32)> = d.named.iter().map(|(&id, &slot)| (slot, id)).collect();
    named.sort_unstable();
    let named = named.into_iter().map(|(_, id)| id).collect();
    d.operations[skipped as usize] = true;
    let mut operations = 0;
    let slots = d.operations.into_iter().map(|used| {
        let slot = operations;
        operations += usize::from(used);
        slot
    }).collect();
    Some(Program { seat, rules, skipped, slots, operations, hosted, foreign, named, globals, functions,
                   strings: d.strings })
}

impl Reader<'_> {
    /// Byte lengths are bounded by the blob, not by the remaining words.
    fn count_bytes(&mut self) -> Option<usize> {
        usize::try_from(self.next()?).ok()
    }
}
