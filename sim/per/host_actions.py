"""Prepare immutable PER actions for later visits to the same rule.

Only use operands the ordinary interpreter already parsed as plain integers.
Never call Frame.num while preparing a row. Resolving a token can itself run a
service, fail, or record an approximation. No view, register value, decision,
bound method of a seat, or query result belongs in this table.
"""
from .language import ScriptError

_SLOW, _UPDATE_LITERAL, _UPDATE_REGISTER, _JUMP, _CALL, _READ, _TARGET, _SEARCH = range(8)


def _goal(n):
    return type(n) is int and 1 <= n <= 16000


def _operand(number, spec, value):
    """Return the literal or register number and whether to dereference it."""
    mode = spec.partition(":")[0] if ":" in spec else "c"
    n = number(value)
    if mode == "c" and type(n) is int:
        return n, False
    if mode == "g" and _goal(n):
        return n, True
    return None, False


def prepare(frame, commands, updates, core):
    """Called after a successful action list, only on the standard host path."""
    from .host_services import _DISPATCH, Objects, Search

    number = frame._literals.get

    def decode(row):
        op = row[0]
        slow = (_SLOW, op, row, None, None)
        if op in core:
            if op == "up-modify-goal" and len(row) == 4 and row[2] in updates:
                indirect, fn = updates[row[2]]
                dst, rhs = number(row[1]), number(row[3])
                if _goal(dst) and type(rhs) is int and (not indirect or _goal(rhs)):
                    return (_UPDATE_REGISTER if indirect else _UPDATE_LITERAL, op, dst, rhs, fn)
            elif op == "up-jump-direct" and len(row) == 3:
                ref, indirect = _operand(number, row[1], row[2])
                if ref is not None:
                    return _JUMP, op, ref, indirect, None
            elif op == "up-jump-rule" and len(row) == 2:
                offset = number(row[1])
                if type(offset) is int:
                    return _JUMP, op, frame.pc + 1 + offset, False, None
            return slow

        handler = _DISPATCH.get((False, op))
        if handler is None or handler[1] != len(row) - 1:
            return slow
        module, width = handler
        if module is Objects:
            if op == "up-get-object-data" and width == 2:
                field, dst = number(row[1]), number(row[2])
                if type(field) is int and _goal(dst):
                    return _READ, op, field, dst, None
            elif op == "up-set-target-by-id" and width == 2:
                ref, indirect = _operand(number, row[1], row[2])
                if ref is not None:
                    return _TARGET, op, ref, indirect, None
            elif op == "up-set-target-object" and width == 3:
                side = number(row[1])
                ref, indirect = _operand(number, row[2], row[3])
                if type(side) is int and side in (1, 2) and ref is not None:
                    return _TARGET, op, ref, indirect, side
        elif module is Search and op == "up-get-search-state" and width == 1:
            dst = number(row[1])
            if _goal(dst) and dst <= 15997:
                return _SEARCH, op, dst, None, None
        # The ordinary handler still resolves every operand on every visit.
        return _CALL, op, module, row[1:], None

    return tuple(decode(row) for row in commands)


def run(frame, actions):
    """Execute the whole list in order, including actions after a jump."""
    service = frame.service
    for kind, op, a, b, arg in actions:
        if kind == _SLOW:
            frame.dispatch(a, False)
            continue
        frame.op = op
        frame.state.counters[op] += 1
        if kind == _UPDATE_LITERAL:
            frame.put(a, arg(frame.goals.get(a, -1), b))
        elif kind == _UPDATE_REGISTER:
            frame.put(a, arg(frame.goals.get(a, -1), frame.goals.get(b, -1)))
        elif kind == _CALL:
            a.execute(service, frame, op, list(b))
        elif kind == _JUMP:
            if frame.jumped:
                raise ScriptError("multiple jumps in one action list")
            frame.next = frame.goals.get(a, -1) if b else a
            frame.jumped = True
        elif kind == _READ:
            frame.put(b, service.field(frame, a, service.selected, code=None))
        elif kind == _TARGET:
            ids = service.entries[arg] if arg is not None else None
            service.select_handle(frame.goals.get(a, -1) if b else a, ids)
        elif kind == _SEARCH:
            service.put_search_state(frame, a)
        else:
            raise AssertionError(kind)
