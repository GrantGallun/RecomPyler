"""Bounded constant folding of integer math calls in closed functions."""
import ast
import math
import sys

from ._native_tree import clone, walk


def _integer(expr, values, *, roots=False):
    match expr:
        # A proven builtin isqrt may establish a loop bound without
        # removing the checked native instruction from the executable.
        case ast.Call(func=ast.Attribute(value=ast.Name(id="math"), attr="isqrt"),
                      args=[arg], keywords=[]) if roots:
            bound = _integer(arg, values, roots=True)
            if bound is None or bound < 0:
                return
            value = math.isqrt(bound)
        case ast.Constant(value=x) if type(x) is int:
            value = x
        case ast.UnaryOp(op=ast.USub() | ast.UAdd() as op, operand=operand):
            if (number := _integer(operand, values, roots=roots)) is None:
                return
            value = -number if isinstance(op, ast.USub) else number
        case ast.Name(id=name):
            return values.get(name)
        case ast.BinOp(left=a, op=ast.Add() | ast.Sub() | ast.Mult() as op, right=b):
            a, b = _integer(a, values, roots=roots), _integer(b, values, roots=roots)
            if a is None or b is None:
                return
            value = a + b if isinstance(op, ast.Add) else a - b if isinstance(op, ast.Sub) else a * b
        case _:
            return
    if -(1 << 63) <= value < (1 << 63):
        return value


def _fold(call, values):
    match call:
        case ast.Call(func=ast.Attribute(value=ast.Name(id="math"), attr=name), keywords=[]):
            pass
        case _:
            return
    args = [_integer(arg, values) for arg in call.args]
    if name == "comb" and len(args) == 2 and all(x is not None and 0 <= x <= 1024 for x in args):
        value = math.comb(*args)
    elif name == "lcm":
        match call.args:
            case [ast.Starred(value=ast.Call(func=ast.Name(id="range"), args=items, keywords=[]))]:
                bounds = [_integer(arg, values) for arg in items]
                if not 1 <= len(bounds) <= 3 or None in bounds or len(bounds) == 3 and not bounds[2]:
                    return
                args = range(*bounds)
                if abs(args.stop - args.start) > 128 * abs(args.step):
                    return
        if None in args or len(args) > 128:
            return
        value = math.lcm(*args)
    else:
        return
    if value < (1 << 63):
        return value


def normalize(tree):
    if "math" not in sys.builtin_module_names:
        return
    code = tree.body[1:] if ast.get_docstring(tree, clean=False) is not None else tree.body
    match code:
        case [ast.Import(names=[ast.alias(name="math", asname=None)]) as provider, *_]:
            pass
        case _:
            return
    protected = {"math", "range"}
    for node in walk(tree):
        if isinstance(node, ast.FunctionDef):
            if node not in code or node.name in protected or node.decorator_list or node.type_params:
                return
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load) and node.id in protected:
            return
        elif isinstance(node, ast.arg) and node.arg in protected:
            return
        elif isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            return
        elif node is not provider and isinstance(node, (
                ast.Import, ast.ImportFrom, ast.ClassDef, ast.AsyncFunctionDef, ast.NamedExpr,
                ast.Nonlocal, ast.Global, ast.Match, ast.ExceptHandler, ast.TypeAlias, ast.Is, ast.IsNot)):
            return

    edits = {}
    for fn in code:
        if not isinstance(fn, ast.FunctionDef):
            continue
        values = {}
        for stmt in fn.body:
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
                continue
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                dest = stmt.targets[0].id
            elif isinstance(stmt, ast.Return):
                dest = None
            else:
                break
            # Stay in the same lexical scope. Comprehension targets can
            # shadow an otherwise constant local even in the same statement.
            if any(isinstance(n, (ast.Lambda, ast.comprehension)) for n in walk(stmt)):
                break
            for n in walk(stmt):
                if isinstance(n, ast.Call) and (result := _fold(n, values)) is not None:
                    edits[n] = ast.copy_location(ast.Constant(result), n)
            if dest is None:
                break
            values[dest] = _integer(stmt.value, values)
    if edits:
        return clone(tree, replacements=edits)
