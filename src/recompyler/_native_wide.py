"""Output-only exact integer sums in two checked signed words."""
import ast

from ._native_driver import WIDE_INTEGER
from ._native_tree import clone, walk

BASE = 10 ** 9
HIGH, LOW = ".high", ".low"


def split(number):
    high, low = divmod(number, BASE)
    if not -(1 << 63) <= high < 1 << 63:
        raise ValueError("unrepresentable integer quotient")
    return high, low


def _load(name):
    return ast.Name(id=name, ctx=ast.Load())


def _store(name, expr):
    return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=expr)


def _binary(name, op, expr):
    return ast.BinOp(left=_load(name), op=op, right=expr)


def start(seed=0):
    return [_store(name, ast.Constant(value)) for name, value in zip((HIGH, LOW), split(seed))]


def add(high, low):
    return [_store(name, _binary(name, ast.Add(), value))
            for name, value in ((HIGH, high), (LOW, low))]


def add_scalar(term):
    # Evaluate the term once. Floor division keeps the remainder nonnegative.
    return [_store(".term", term),
            *add(_binary(".term", ast.FloorDiv(), ast.Constant(BASE)),
                 _binary(".term", ast.Mod(), ast.Constant(BASE)))]


def _guarded_add(term):
    # If both magnitudes are below 2**62 their sum fits one signed word.
    # Otherwise normalize both before adding. Overflow still exits to Python.
    def magnitude(name):
        return ast.Call(_load("abs"), [_load(name)], [])

    bits = ast.BinOp(magnitude(LOW), ast.BitOr(), magnitude(".term"))
    carry = ast.Compare(bits, [ast.GtE()], [ast.Constant(1 << 62)])

    def parts(op):
        return ast.BinOp(_binary(LOW, op(), ast.Constant(BASE)), ast.Add(),
                         _binary(".term", op(), ast.Constant(BASE)))

    slow = [_store(HIGH, _binary(HIGH, ast.Add(), parts(ast.FloorDiv))),
            _store(LOW, parts(ast.Mod))]
    fast = [_store(LOW, _binary(LOW, ast.Add(), _load(".term")))]
    return [_store(".term", term), ast.If(carry, slow, fast)]


def total(fn, call, *, guarded=False, only=None):
    """One private zero-seeded recurrence and no other exit or scalar use.

    Callers establish that only the terminal print can observe this function,
    and must prove the abs binding for guarded accumulation.
    """
    first = int(ast.get_docstring(fn, clean=False) is not None)
    match fn.body[first:]:
        case [ast.Assign(targets=[ast.Name(id=name) as seed], value=ast.Constant(value=zero)) as init,
              ast.For() as loop, ast.Return(value=ast.Name(id=result) as use) as ret] if name == result:
            pass
        case _:
            return
    if type(zero) is not int or zero != 0:
        return
    updates = [node for node in walk(loop) if isinstance(node, ast.AugAssign)
               and isinstance(node.op, ast.Add) and isinstance(node.target, ast.Name)
               and node.target.id == name]
    if not updates or (only is not None and updates != [only]):
        return
    allowed = {seed, use, *(node.target for node in updates)}
    for node in walk(fn):
        if isinstance(node, ast.Return) and node is not ret:
            return
        if isinstance(node, ast.Name) and node.id == name and node not in allowed:
            return
    accumulate = _guarded_add if guarded else add_scalar
    return {init: start(), ret: finish(), call: output(clone(call)),
            **{node: accumulate(node.value) for node in updates}}


def scale(copies):
    return [_store(word, _binary(word, ast.Mult(), copies)) for word in (HIGH, LOW)]


def finish():
    carry = _binary(LOW, ast.FloorDiv(), ast.Constant(BASE))
    return ast.Return(value=ast.Tuple(elts=[_binary(HIGH, ast.Add(), carry),
                                            _binary(LOW, ast.Mod(), ast.Constant(BASE))], ctx=ast.Load()))


def output(pair, copies=None):
    args = [pair] if copies is None else [pair, ast.Constant(copies)]
    return ast.Call(func=_load(WIDE_INTEGER), args=args, keywords=[])
