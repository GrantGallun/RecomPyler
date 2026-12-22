"""Carry a single immutable operator override through a private zipped reduction."""
import ast
import builtins

from ._native_tree import assigned_name, clone, identifier, plain, symbols, walk


_OPERATORS = {"__add__": ast.Add, "__sub__": ast.Sub, "__mul__": ast.Mult,
              "__floordiv__": ast.FloorDiv, "__mod__": ast.Mod,
              "__and__": ast.BitAnd, "__or__": ast.BitOr, "__xor__": ast.BitXor}


def _integer(expr):
    if isinstance(expr, ast.Constant) and type(expr.value) is int:
        return expr.value
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.USub) and (
            isinstance(expr.operand, ast.Constant) and type(expr.operand.value) is int):
        return -expr.operand.value


def _override(cls):
    match cls:
        case ast.ClassDef(bases=[ast.Name(id="int")], keywords=[], type_params=[], decorator_list=[],
                          body=[ast.FunctionDef(name=name, decorator_list=[],
                                body=[ast.Return(value=result)]) as method]) if (
                name in _OPERATORS and plain(method) and len(method.args.posonlyargs + method.args.args) == 2
                and _integer(result) is not None):
            return _OPERATORS[name], result


def _closed_use(tree, binding, patch, fn):
    """Trace sole ownership through fixed products and their projections.

    A singleton list has exactly one possible element on a successful read.
    Keep every actual lookup so an invalid index can still trigger fallback.
    """
    parents = {child: node for node in walk(tree) for child in ast.iter_child_nodes(node)}
    allowed = set()
    name, use = assigned_name(binding), None
    if not name:
        return False
    allowed.update((binding.targets[0], patch.targets[0].value))
    shape = []
    while True:
        if name.startswith("__") or name in vars(builtins) or name == fn.name:
            return False
        refs = [n for n in parents if identifier(n) == name and n not in allowed]
        if shape:
            refs = [n for n in refs if not (isinstance(parents[n], ast.Call)
                    and isinstance(parents[n].func, ast.Name) and parents[n].func.id == "len"
                    and parents[n].args == [n] and not parents[n].keywords)]
        if len(shape) == 1:
            # Other nonnegative tuple fields do not contain the tagged list.
            refs = [n for n in refs if not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)
                    and isinstance(parents[n], ast.Subscript) and parents[n].value is n
                    and isinstance(parents[n].ctx, ast.Load)
                    and (pos := _integer(parents[n].slice)) is not None and pos >= 0 and pos != shape[0])]
        if len(refs) != 1 or not isinstance(refs[0], ast.Name) or not isinstance(refs[0].ctx, ast.Load):
            return False
        use, = refs
        if use.lineno <= patch.lineno:
            return False
        node = parents[use]
        if not shape and isinstance(node, ast.Tuple) and isinstance(parents[node], ast.List):
            group = parents[node]
            if group.elts != [node] or any(isinstance(x, ast.Starred) for x in node.elts):
                return False
            shape = [node.elts.index(use), None]
            node = parents[group]
        else:
            while shape and isinstance(node, ast.Subscript) and node.value is use:
                index = shape.pop()
                if (not isinstance(node.ctx, ast.Load)
                        or isinstance(node.slice, ast.Slice)
                        or index is not None and _integer(node.slice) != index):
                    return False
                use, node = node, parents[node]
            if not shape:
                return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                        and node.func.id == fn.name and not node.keywords
                        and len(node.args) == 2 and node.args[0] is use)
        name = assigned_name(node)
        if not name or node.targets[0] in allowed:
            return False
        allowed.add(node.targets[0])


def normalize(tree):
    classes = [s for s in tree.body if isinstance(s, ast.ClassDef)]
    helpers = [s for s in tree.body if isinstance(s, ast.FunctionDef)]
    if len(classes) != 1 or len(helpers) != 1:
        return
    cls, fn = classes[0], helpers[0]
    rule = _override(cls)
    if (not rule or not plain(fn) or fn.decorator_list or fn.name == cls.name
            or fn.name.startswith("__") or cls.name.startswith("__")
            or fn.name in vars(builtins) or cls.name in vars(builtins)):
        return
    operation, value = rule
    # No reflected dispatch or calls on the subclass. The overridden
    # operator ignores both arguments and returns one exact integer.
    match fn.body:
        case [ast.Assign(targets=[ast.Name(id=acc)], value=ast.Constant(value=initial)),
              ast.For(target=ast.Tuple(elts=[ast.Name(id=x), ast.Name(id=y)]),
                  iter=ast.Call(func=ast.Name(id="zip"), args=[ast.Name(id=a), ast.Name(id=b)], keywords=[]),
                  body=[ast.AugAssign(target=ast.Name(id=target), value=ast.BinOp(
                      left=ast.Name(id=left), op=op, right=ast.Name(id=right))) as update],
                  orelse=[]) as loop, ast.Return(value=ast.Name(id=result))]:
            if (not isinstance(op, operation) or type(initial) not in (int, float)
                    or [p.arg for p in fn.args.posonlyargs + fn.args.args] != [a, b]
                    or (x, y) != (left, right) or acc != target or acc != result
                    or len({acc, a, b, x, y}) != 5):
                return
        case _:
            return
    protected = {"zip", "len", "int", cls.name, fn.name}
    for node in walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.NamedExpr,
                             ast.Lambda, ast.Try, ast.With, ast.Match, ast.Delete, ast.AsyncFunctionDef)):
            return
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node not in (fn, cls, cls.body[0]):
            return
        if isinstance(node, (ast.Name, ast.arg)) and identifier(node) in protected and not (
                isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
            return
    positions = [i for i, stmt in enumerate(tree.body) if isinstance(stmt, ast.Assign)
                 and isinstance(stmt.value, ast.Call) and isinstance(stmt.value.func, ast.Name)
                 and stmt.value.func.id == cls.name]
    if len(positions) != 1 or positions[0] <= tree.body.index(cls):
        return
    i, = positions
    binding, patch = tree.body[i-1:i+1]
    match binding, patch:
        case (ast.Assign(value=ast.Call(func=ast.Attribute(value=ast.Name(), attr="copy"),
                                       args=[], keywords=[])),
              ast.Assign(targets=[ast.Subscript(value=ast.Name(id=owner), slice=index)],
                         value=ast.Call(args=[payload], keywords=[]))):
            offset = _integer(index)
            if owner != assigned_name(binding) or offset is None or _integer(payload) is None:
                return
        case _:
            return
    if (any(sum(isinstance(n, ast.Name) and n.id == key for n in walk(tree)) != 1
            for key in (fn.name, cls.name)) or not _closed_use(tree, binding, patch, fn)):
        return
    fresh = symbols(tree, "_rp_position")
    cursor, slot = next(fresh), next(fresh)
    location = ast.Constant(value=offset)
    if offset < 0:
        length = ast.Call(func=ast.Name(id="len", ctx=ast.Load()),
                          args=[ast.Name(id=a, ctx=ast.Load())], keywords=[])
        location = ast.BinOp(left=length, op=ast.Add(), right=location)
    def store(name, expr):
        return ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=expr)

    test = ast.Compare(left=ast.Name(id=cursor, ctx=ast.Load()), ops=[ast.Eq()],
                       comparators=[ast.Name(id=slot, ctx=ast.Load())])
    step = ast.AugAssign(target=ast.Name(id=cursor, ctx=ast.Store()), op=ast.Add(), value=ast.Constant(value=1))
    changed = clone(loop)
    changed.body = [ast.If(test=test, body=[clone(update, replacements={update.value: value})],
                           orelse=[update]), step]
    edits = {cls: [], patch.value: payload, loop: [
        store(cursor, ast.Constant(value=0)), store(slot, location), changed]}
    return ast.fix_missing_locations(clone(tree, replacements=edits))
