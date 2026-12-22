"""Turn explicit, fully handled builtin raises into native branches."""
import ast

from ._native_tree import clone, identifier, walk


# Constructors with inert payloads. In particular OSError(errno, ...) can
# select a subclass, so accept at most one literal argument.
_LEAVES = {e.__name__: e for e in (ValueError, TypeError, RuntimeError, KeyError,
           IndexError, LookupError, ArithmeticError, ZeroDivisionError, OSError,
           BlockingIOError, StopIteration, AssertionError, Exception)}
_TYPES = {**_LEAVES, "BaseException": BaseException, "ExceptionGroup": ExceptionGroup}


def _leaf(expr, tested, instance=False):
    if isinstance(expr, ast.Name) and not instance:
        return _LEAVES.get(expr.id)
    if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
            and not expr.keywords and len(expr.args) <= 1):
        if expr.args:
            arg = expr.args[0]
            if not (isinstance(arg, ast.Constant) or isinstance(arg, ast.Name) and arg.id == tested):
                return
        return _LEAVES.get(expr.func.id)


def _route(node, raised, tested):
    if raised.cause or not raised.exc:
        return
    star = isinstance(node, ast.TryStar)
    match raised.exc:
        case ast.Call(func=ast.Name(id="ExceptionGroup"),
                      args=[ast.Constant(value=str()), ast.List(elts=items) | ast.Tuple(elts=items)],
                      keywords=[]) if star and items:
            pending = [_leaf(item, tested, True) for item in items]
        case expr:
            pending = [_leaf(expr, tested)]
    if None in pending:
        return
    result = []
    for handler in node.handlers:
        kind = handler.type
        if kind is None and not star:
            caught = BaseException
        elif isinstance(kind, ast.Name) and kind.id in _TYPES and kind.id != "ExceptionGroup":
            caught = _TYPES[kind.id]
        else:
            return
        rest = [e for e in pending if not issubclass(e, caught)]
        if len(rest) != len(pending):
            result.extend(handler.body)
        pending = rest
    if not pending:
        return result


def _simple(body):
    # No calls, nonlocal exits, hidden bindings or exception inspection.
    return all(isinstance(n, (ast.Pass, ast.Assign, ast.AugAssign, ast.Name, ast.Constant,
                              ast.Subscript, ast.BinOp, ast.UnaryOp, ast.Compare,
                              ast.expr_context, ast.operator, ast.unaryop, ast.cmpop))
               for stmt in body for n in walk(stmt))


def _lower(node):
    if (not node.handlers or any(h.name or not _simple(h.body) for h in node.handlers)
            or not _simple(node.orelse + node.finalbody)):
        return
    body, cleanup = node.body, []
    if len(body) == 1 and isinstance(body[0], ast.Try) and not body[0].handlers:
        body, cleanup = body[0].body, body[0].finalbody
        if not _simple(cleanup):
            return
    # Each test guards a terminal raise. Build the remaining normal path as
    # the else branch, without duplicating side effects or evaluating tests
    # twice. An inner finally precedes dispatch, the outer one follows it.
    head = current = []
    seen = 0
    for index, stmt in enumerate(body):
        if _simple([stmt]):
            current.append(stmt)
            continue
        tested = None
        match stmt:
            case ast.If(test=test, body=[ast.Raise() as raised], orelse=[]):
                if not _simple([test]):
                    return
                if isinstance(test, ast.Compare) and isinstance(test.left, ast.Name):
                    tested = test.left.id
            case ast.Raise() as raised if index == len(body) - 1:
                test = None
            case _:
                return
        caught = _route(node, raised, tested)
        seen += 1
        if caught is None or seen > 16:
            return
        action = cleanup + caught
        if test is None:
            current.extend(action)
            break
        tail = []
        current.append(ast.copy_location(ast.If(test=test, body=action, orelse=tail), stmt))
        current = tail
    else:
        current.extend(cleanup + node.orelse)
    if seen:
        result = head + node.finalbody
        # Deleting an unused handler must not reclassify a local as global.
        stores = lambda seq: {n.id for s in seq for n in walk(s)
                              if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        if stores([node]) == stores(result):
            return result


def normalize(tree):
    replacements = {}
    for n in walk(tree):
        if isinstance(n, (ast.Global, ast.Nonlocal, ast.ClassDef, ast.Import, ast.ImportFrom,
                          ast.Match, ast.Lambda, ast.TypeAlias, ast.AsyncFunctionDef)):
            return
        if isinstance(n, ast.ExceptHandler) and n.name:
            return
        if identifier(n) in _TYPES and not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)):
            return
        if isinstance(n, (ast.Try, ast.TryStar)) and n.handlers:
            if not (body := _lower(n)):
                return
            replacements[n] = body
    if replacements:
        return ast.fix_missing_locations(clone(tree, replacements=replacements))
