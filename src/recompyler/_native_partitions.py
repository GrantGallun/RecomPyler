"""Prove a private recursive partition is observed only in source order.

For a nonempty sequence of length n, k = n // d, d >= 2, splits the
sequence into strictly smaller left and right spans and one pivot. When
the iterator visits these in order the observation is the input itself.
Empty roots must decline: the builder returns None, not an empty iterator.
"""
import ast
import builtins

from ._native_tree import assigned_name, clone, fixed, identifier, walk


def _args(fn):
    return [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]


def _simple(fn):
    return (isinstance(fn, ast.FunctionDef) and not fn.type_params and not fn.decorator_list
            and fixed(fn.args))


def _field(node, owner):
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == owner:
        return node.attr


def _order(cls):
    """Map field reads to constructor positions, regardless of spelling."""
    if cls.bases or cls.keywords or cls.decorator_list or cls.type_params or len(cls.body) != 2:
        return
    if not all(_simple(f) for f in cls.body):
        return
    methods = {f.name: f for f in cls.body}
    if methods.keys() != {"__init__", "__iter__"}:
        return
    init, visit = methods["__init__"], methods["__iter__"]
    if len(_args(init)) != 4 or len(_args(visit)) != 1 or len(init.body) != 3:
        return
    obj, *params = _args(init)
    fields = {}
    for stmt in init.body:
        match stmt:
            case ast.Assign(targets=[target], value=ast.Name(id=key)) if key in params:
                field = _field(target, obj)
                if not field or field.startswith("__") or field in fields:
                    return
                fields[field] = params.index(key)
            case _:
                return
    receiver, = _args(visit)
    order = []
    for stmt in visit.body:
        match stmt:
            case ast.If(test=test, body=[ast.Expr(value=ast.YieldFrom(value=child))], orelse=[]):
                key = _field(child, receiver)
                if key != _field(test, receiver):
                    return
                kind = "span"
            case ast.Expr(value=ast.Yield(value=value)):
                key, kind = _field(value, receiver), "item"
            case _:
                return
        if key not in fields:
            return
        order.append((kind, fields[key]))
    if [k for k, _ in order] == ["span", "item", "span"] and len({i for _, i in order}) == 3:
        return [i for _, i in order]


def _partition(fn, cls, order):
    if len(_args(fn)) != 1:
        return False
    seq, = _args(fn)
    match fn.body:
        case [ast.Assign(targets=[ast.Name(id=n)], value=ast.Call(func=ast.Name(id="len"),
                  args=[ast.Name(id=source)], keywords=[])),
              ast.If(test=ast.Compare(left=ast.Name(id=check), ops=[ast.Eq()],
                  comparators=[ast.Constant(value=zero)]),
                  body=[ast.Return(value=ast.Constant(value=None))], orelse=[]),
              ast.Assign(targets=[ast.Name(id=mid)], value=ast.BinOp(left=ast.Name(id=size),
                  op=ast.FloorDiv(), right=ast.Constant(value=divisor))),
              ast.Return(value=ast.Call(func=ast.Name(id=ctor), args=parts, keywords=[]))]:
            if not (seq == source and n == check == size and ctor == cls.name and len(parts) == 3
                    and type(zero) is int and zero == 0 and type(divisor) is int and 2 <= divisor <= 4
                    and len({seq, mid, n, "len", fn.name, cls.name}) == 6):
                return False
        case _:
            return False
    # Require precisely [0,k), k, [k+1,n) in iteration order. Neither
    # child can inspect its parent's node before construction completes.
    left, value, right = [parts[i] for i in order]
    match left, value, right:
        case (ast.Call(func=ast.Name(id=f), keywords=[], args=[ast.Subscript(value=ast.Name(id=a),
                  slice=ast.Slice(lower=None, upper=ast.Name(id=i), step=None))]),
              ast.Subscript(value=ast.Name(id=b), slice=ast.Name(id=j)),
              ast.Call(func=ast.Name(id=g), keywords=[], args=[ast.Subscript(value=ast.Name(id=c),
                  slice=ast.Slice(lower=ast.BinOp(left=ast.Name(id=k), op=ast.Add(),
                      right=ast.Constant(value=one)), upper=None, step=None))])):
            return (f == g == fn.name and a == b == c == seq and i == j == k == mid
                    and type(one) is int and one == 1)
    return False


def _nonempty(source):
    match source:
        case ast.Call(func=ast.Name(id="range"), args=args, keywords=[]) if 1 <= len(args) <= 3:
            try:
                values = [ast.literal_eval(a) for a in args]
                return (all(type(n) is int and n.bit_length() < 63 for n in values)
                        and 0 < len(range(*values)) <= 2**31 - 1)
            except (ValueError, TypeError, OverflowError):
                pass
    return False


def normalize(tree, *, imports=False):
    body = tree.body[int(ast.get_docstring(tree, clean=False) is not None):]
    if imports:
        match body:
            case [ast.ImportFrom(module="__future__", level=0,
                                 names=[ast.alias(name="annotations", asname=None)]), *body]:
                pass
            case _:
                return
        match body:
            case [ast.ImportFrom(module="collections.abc", level=0,
                                 names=[ast.alias(name="Iterator", asname=None)]), *rest]:
                body = rest
    match body:
        case [*defs, ast.Assign(targets=[ast.Name(id=root)], value=ast.Call(
              func=ast.Name(id=builder), args=[source], keywords=[])) as assignment,
              ast.Expr(value=ast.Call(func=ast.Name(id="print"), keywords=[], args=[expr])) as output]:
            pass
        case _:
            return
    if not _nonempty(source):
        return
    definitions = {}
    for node in defs:
        if not (_simple(node) or isinstance(node, ast.ClassDef)) or node.name in definitions:
            return
        definitions[node.name] = node
    classes = [s for s in defs if isinstance(s, ast.ClassDef)]
    if (len(classes) != 1 or root in definitions or builder not in definitions
            or not _simple(definitions[builder]) or any(n in vars(builtins) or n.startswith("__")
            or n in ("annotations", "Iterator") for n in (*definitions, root))):
        return
    cls, = classes
    order = _order(cls)
    if not order or not _partition(definitions[builder], cls, order):
        return
    # Dropping definitions is safe only if the output uses none of them
    # and no attribute, identity test or truth conversion observes the root.
    accepted = set()
    for node in walk(expr):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in definitions or node.id == root and node not in accepted:
                return
        elif identifier(node) in (root, "list", "sum", "tuple", "min", "max", "any", "all"):
            return
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and (
                node.func.id in ("list", "tuple", "sum", "min", "max", "any", "all")
                and not node.keywords and len(node.args) == 1):
            use = node.args[0]
            if isinstance(use, ast.Name) and use.id == root:
                accepted.add(use)
    if accepted:
        return clone(ast.Module(body=[assignment, output], type_ignores=[]),
                     replacements={assignment.value: source})
