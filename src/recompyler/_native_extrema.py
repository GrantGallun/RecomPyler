"""Fuse a private Cartesian tuple stream and its single keyed min/max."""
import ast
import builtins
import sys

from ._native_integer_math import _integer
from ._native_tree import assigned_name, clone, fixed, symbols, walk


def _load(name):
    return ast.Name(id=name, ctx=ast.Load())


def _assign(name, value):
    return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=value)


def _ranges(stream, constants, fresh):
    # A statically nonempty product needs no speculative exception path.
    # Keep the individual iterators, including negative strides, in order.
    indices, loops = {}, []
    for loop in stream.generators:
        match loop:
            case ast.comprehension(target=ast.Name(id=name), is_async=0, ifs=[],
                                   iter=ast.Call(func=ast.Name(id="range"), args=args, keywords=[])):
                if name in indices or name in constants or name == "range":
                    return
                bounds = [_integer(arg, constants) for arg in args]
                if (not 1 <= len(bounds) <= 3 or None in bounds or len(bounds) == 3 and bounds[2] == 0
                        or not range(*bounds)):
                    return
                indices[name] = next(fresh)
                loops.append((indices[name], loop.iter))
            case _:
                return
    if not isinstance(stream.elt, ast.Tuple) or not 1 <= len(stream.elt.elts) <= 8:
        return
    fields = []
    for v in stream.elt.elts:
        if not isinstance(v, ast.Name) or v.id not in indices:
            return
        fields.append(_load(indices[v.id]))
    return loops, fields


def _reduce(fn, fresh, math_provider):
    body = fn.body[1:] if ast.get_docstring(fn, clean=False) is not None else fn.body
    if len(body) < 4 or not fixed(fn.args) or fn.decorator_list or fn.type_params:
        return
    gen, key, reduction, result = body[-4:]
    names = [assigned_name(stmt) for stmt in body[:-1]]
    if None in names or len(set(names)) != len(names) or set(names) & vars(builtins).keys():
        return
    if any(a.arg in vars(builtins) or a.arg in names for a in fn.args.posonlyargs + fn.args.args):
        return
    source, callback, winner = names[-3:]
    constants = {}
    for name, stmt in zip(names, body[:-4]):
        if (value := _integer(stmt.value, constants, roots=math_provider)) is None:
            return
        constants[name] = value
    if not isinstance(gen.value, ast.GeneratorExp) or not isinstance(result, ast.Return):
        return
    match key.value:
        case ast.Lambda(args=sig, body=score) if fixed(sig) and len(sig.args) == 1 and not sig.posonlyargs:
            param = sig.args[0].arg
        case _:
            return
    match reduction.value:
        case ast.Call(func=ast.Name(id="min" | "max" as op), args=[ast.Name(id=seq)],
                      keywords=[ast.keyword(arg="key", value=ast.Name(id=rank))]):
            if seq != source or rank != callback:
                return
        case _:
            return
    product = _ranges(gen.value, constants, fresh)
    if product is None:
        return
    loops, fields = product
    # Keep the packed CALL_FUNCTION_EX. The existing stencil checks the
    # callee's actual signature and expands the tuple into scalar slots.
    edits = {}
    for node in walk(score):
        if isinstance(node, ast.Starred) and isinstance(node.value, ast.Name) and node.value.id == param:
            edits[node.value] = ast.Tuple(elts=fields, ctx=ast.Load())
        elif isinstance(node, ast.Name):
            if (node.id == param and node not in edits) or (node.id != param and node.id in names[-3:]):
                return
        elif isinstance(node, (ast.Lambda, ast.comprehension, ast.NamedExpr, ast.Yield, ast.YieldFrom)):
            return
    if not edits:
        return

    seen, best, current = (next(fresh) for _ in range(3))
    saved = [next(fresh) for _ in fields]
    replace = {}
    for node in walk(result):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id == winner:
            index = _integer(node.slice, constants)
            if index is None or not -len(saved) <= index < len(saved):
                return
            replace[node] = _load(saved[index])
        elif isinstance(node, ast.Name) and node.id in (source, callback):
            return
        elif isinstance(node, (ast.Lambda, ast.comprehension, ast.NamedExpr, ast.Yield, ast.YieldFrom)):
            return
    answer = clone(result, replacements=replace)
    if not replace or any(isinstance(n, ast.Name) and n.id == winner for n in walk(answer)):
        return
    # Strict comparison preserves the first item on ties.
    better = ast.Compare(left=_load(current), ops=[ast.Lt() if op == "min" else ast.Gt()],
                         comparators=[_load(best)])
    take = [_assign(best, _load(current)), _assign(seen, ast.Constant(1))]
    take.extend(_assign(name, value) for name, value in zip(saved, fields))
    block = [_assign(current, clone(score, replacements=edits)),
             ast.If(test=ast.BoolOp(op=ast.Or(), values=[ast.UnaryOp(op=ast.Not(), operand=_load(seen)), better]),
                    body=take, orelse=[])]
    for index, iterable in reversed(loops):
        block = [ast.For(target=ast.Name(id=index, ctx=ast.Store()), iter=iterable, body=block, orelse=[])]
    init = [_assign(name, ast.Constant(0)) for name in (seen, best, *saved)]
    return {gen: init + block, key: [], reduction: [], result: answer}


def normalize(tree):
    code = tree.body[1:] if ast.get_docstring(tree, clean=False) is not None else tree.body
    math_provider = False
    match code:
        case [ast.Import(names=[ast.alias(name="math", asname=None)]), *_]:
            math_provider = "math" in sys.builtin_module_names
    for node in walk(tree):
        if isinstance(node, (ast.Global, ast.Nonlocal, ast.ClassDef, ast.AsyncFunctionDef, ast.ImportFrom)):
            return
        if isinstance(node, ast.FunctionDef) and (
                node not in tree.body or node.name in vars(builtins) or node.name == "math"):
            return
        if isinstance(node, ast.Import) and (node is not code[0] or not math_provider):
            return
        if isinstance(node, ast.arg) and node.arg == "math":
            return
        if isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            return
        if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                and (node.id in vars(builtins) or node.id == "math")):
            return
    fresh = symbols(tree, "_extreme_")
    edits = {}
    for fn in tree.body:
        if isinstance(fn, ast.FunctionDef):
            edits.update(_reduce(fn, fresh, math_provider) or {})
    if edits:
        return ast.fix_missing_locations(clone(tree, replacements=edits))
