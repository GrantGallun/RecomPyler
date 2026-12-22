"""Private consumers of exact integer tuples in closed programs."""
import ast
import sys

from ._native_driver import ROW_COPIES, ROW_PERIOD, TUPLE_PUSH, TUPLE_FINISH, WIDE_INTEGER
from ._native_tree import assigned_name, clone, identifier, outer_nodes, plain, walk

SEED = 2870177450012600261  # CPython 3.14, pycore_tuple.h


def supported():
    return (sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14)
            and sys.hash_info.width == 64 and sys.hash_info.modulus == (1 << 61) - 1)


def _load(name):
    return ast.Name(id=name, ctx=ast.Load())


def _store(name, expr):
    return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=expr)


def _call(name, *args):
    return ast.Call(func=_load(name), args=list(args), keywords=[])


def _binary(left, op, right):
    return ast.BinOp(left=_load(left), op=op, right=ast.Constant(value=right))


def _stream(fn):
    """Replace a private append-only owner by the state of its final consumers."""
    if len(fn.body) < 3 or not isinstance(fn.body[-1], ast.Return):
        return
    match fn.body[0]:
        case ast.Assign(targets=[ast.Name(id=name) as target], value=ast.List(elts=[])):
            pass
        case _:
            return
    if name in {a.arg for a in (*fn.args.posonlyargs, *fn.args.args)}:
        return
    state, count = ".state", ".length"
    changes = {fn.body[0]: [_store(state, ast.Constant(value=SEED)), _store(count, ast.Constant(value=0))]}
    allowed = {target}
    for node in walk(fn):
        match node:
            case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name(id=obj) as use, attr="append"),
                                         args=[value], keywords=[])) if obj == name:
                if isinstance(value, ast.Starred):
                    return
                allowed.add(use)
                changes[node] = [_store(state, _call(TUPLE_PUSH, _load(state), value)),
                                 _store(count, _binary(count, ast.Add(), 1))]
    found = False
    for node in walk(fn.body[-1]):
        match node:
            case ast.Call(func=ast.Name(id="hash"), keywords=[], args=[ast.Call(
                    func=ast.Name(id="tuple"), keywords=[], args=[ast.Name(id=obj) as use])]) if obj == name:
                changes[node] = _call(TUPLE_FINISH, _load(state), _load(count))
                allowed.add(use)
                found = True
            case ast.Call(func=ast.Name(id="len"), keywords=[], args=[ast.Name(id=obj) as use]) if obj == name:
                changes[node] = _load(count)
                allowed.add(use)
    if found and all(not isinstance(n, ast.Name) or n.id != name or n in allowed for n in walk(fn)):
        return changes


def _stable_period(fn, call, contribution):
    """Prove each summand depends only on the current row and stable arguments."""
    loop = fn.body[1]
    params = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    if not isinstance(loop.iter, ast.Name) or not isinstance(loop.target, ast.Name):
        return
    rows = loop.iter.id
    if rows not in params or loop.target.id in params or len(call.args) != len(params):
        return
    source = call.args[params.index(rows)]
    if not isinstance(source, ast.BinOp) or not isinstance(source.op, ast.Mult):
        return

    # The typed inliner admits sequences and ranges, never a one-shot
    # iterator as an argument here. Do not allow mutations, arbitrary
    # calls, or any read of a previous iteration's temporary.
    available = set(params) | {loop.target.id}

    def stable(expr):
        allowed = set()
        try:
            for node in outer_nodes(expr, {"tuple", "len", "hash"}):
                if isinstance(node, ast.Name):
                    if node not in allowed and node.id not in available:
                        return False
                elif isinstance(node, ast.Call):
                    if (not isinstance(node.func, ast.Name) or node.func.id not in ("tuple", "len")
                            or node.keywords or len(node.args) != 1):
                        return False
                    allowed.add(node.func)
                    if node.func.id == "tuple" and isinstance(node.args[0], ast.GeneratorExp):
                        allowed.add(node.args[0])
                elif isinstance(node, ast.GeneratorExp):
                    if node not in allowed:
                        return False
                elif isinstance(node, ast.expr) and not isinstance(node, (
                        ast.Constant, ast.Tuple, ast.List, ast.ListComp, ast.Subscript, ast.Slice,
                        ast.BinOp, ast.UnaryOp)):
                    return False
        except ValueError:
            return False
        return True

    for stmt in loop.body[:-1]:
        key = assigned_name(stmt)
        if key is None or key in available or not stable(stmt.value):
            return
        available.add(key)
    if stable(contribution):
        return rows


def _total(fn, call):
    """Split an output-only integer recurrence into checked decimal limbs."""
    match fn.body:
        case [ast.Assign(), ast.For(body=[*_, ast.AugAssign(
                value=ast.Call(func=ast.Name(id="hash"), args=[_], keywords=[]) as term) as update],
                orelse=[]), ast.Return() as ret]:
            pass
        case _:
            return
    from . import _native_wide as wide
    changes = wide.total(fn, call, only=update)
    if not changes:
        return
    if rows := _stable_period(fn, call, term.args[0]):
        # The original multiplication still checks the full allocation
        # bound and captures both the period width and the clamped count.
        changes[fn.body[1].iter] = _call(ROW_PERIOD, _load(rows))
        scaled = wide.scale(_call(ROW_COPIES, _load(rows)))
        changes[ret] = [*scaled, changes[ret]]
    return changes


def normalize(tree):
    """Only rewrite a closed consumer called directly at the terminal print."""
    match tree.body[-1]:
        case ast.Expr(value=ast.Call(func=ast.Name(id="print"), keywords=[],
                      args=[ast.Call(func=ast.Name(id=name) as ref, keywords=[]) as call])):
            pass
        case _:
            return
    fn = next((f for f in tree.body if isinstance(f, ast.FunctionDef) and f.name == name), None)
    if not fn or not plain(fn) or fn.decorator_list or not supported():
        return
    protected = {"hash", "tuple", "len", "print", name}
    for n in walk(tree):
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            if n.id == name and n is not ref:
                return
        elif n is not fn and identifier(n) in protected:
            return
        if isinstance(n, (ast.Global, ast.Nonlocal, ast.NamedExpr, ast.Match, ast.ExceptHandler)):
            return
    if any(isinstance(n, (ast.FunctionDef, ast.ClassDef, ast.Lambda, ast.AsyncFunctionDef))
           and n is not fn for n in walk(fn)):
        return
    changes = _stream(fn) or _total(fn, call)
    if changes:
        return ast.fix_missing_locations(clone(tree, replacements=changes))


def lower(name, args, alloc, constant, emit, iterate):
    """Emit scalar helpers only for exact integer fields of immutable tuples."""
    from . import _stencil_compile as st
    if not supported():
        return

    def helper(op, first, second, dest=None):
        if first is None or second is None:
            return
        if dest is None:
            dest = alloc()
        if dest is not None:
            emit(st.ST_CALL_HELPER, sa=first, sb=second, sd=dest, imm=op)
        return dest

    def push(state, kind, value, dest=None):
        if kind in (st.T_I64, st.T_BOOL):
            return helper(st.ST_NATIVE_TUPLE_INT, state, value, dest)
        if kind == st.T_VTUP:
            nested = fixed(value)
            return helper(st.ST_NATIVE_TUPLE_NESTED, state, nested, dest)

    def fixed(fields):
        acc = constant(st.T_I64, SEED)
        for kind, value in fields:
            if kind not in (st.T_I64, st.T_BOOL):
                return
            acc = push(acc, kind, value)
            if acc is None:
                return
        return helper(st.ST_NATIVE_TUPLE_FINISH, acc, constant(st.T_I64, len(fields)))

    if name == TUPLE_PUSH and len(args) == 2 and args[0][0] == st.T_I64:
        result = push(args[0][1], *args[1])
    elif name == TUPLE_FINISH and len(args) == 2 and all(t == st.T_I64 for t, _ in args):
        result = helper(st.ST_NATIVE_TUPLE_FINISH, args[0][1], args[1][1])
    elif name == WIDE_INTEGER and len(args) in (1, 2) and args[0][0] == st.T_VTUP:
        fields = args[0][1]
        if len(fields) == 2 and all(t == st.T_I64 for t, _ in fields):
            parts = ((st.T_WIDE_INTEGER, fields[0][1], 0), (st.T_I64, fields[1][1], 0))
            if len(args) == 2:
                if args[1][0] != st.T_I64:
                    return
                parts = ((st.T_REPEAT_LIST, args[1][1], 0), *parts)
            return st.T_PRINT_PARTS, parts
        return
    elif name == "hash" and len(args) == 1:
        kind, value = args[0]
        if kind == st.T_VTUP:
            result = fixed(value)
        elif kind == st.T_PRODUCT and not value.mutable:
            result = fixed(value.fields)
        elif kind in (st.T_I64_ARR_RO, st.T_BOOL_ARR_RO):
            seed = constant(st.T_I64, SEED)
            state = alloc()
            if seed is None or state is None:
                return
            emit(st.ST_MOV, sa=seed, sd=state)
            if not iterate(args[0], lambda t, v: push(state, t, v, state) is not None):
                return
            # Scalar helper operands must be separate from owner descriptors.
            length = alloc()
            if length is None:
                return
            emit(st.ST_MOV, sa=value + 1, sd=length)
            result = helper(st.ST_NATIVE_TUPLE_FINISH, state, length)
        else:
            return
    else:
        return
    if result is not None:
        return st.T_I64, result
