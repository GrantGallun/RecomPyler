"""Remove closed list delegations and effect-free context wrappers."""
import ast
import builtins

from ._native_tree import clone, identifier, plain, walk


def _params(fn):
    return [p.arg for p in (*fn.args.posonlyargs, *fn.args.args)]


def _borrowed(tree, cls, methods):
    # The receiver cannot escape, __enter__ exposes the only argument and
    # __exit__ neither inspects exceptions nor alters their propagation.
    if cls.bases or methods.keys() != {"__init__", "__enter__", "__exit__"}:
        return
    init, enter, leave = (methods[name] for name in ("__init__", "__enter__", "__exit__"))
    if [len(_params(f)) for f in (init, enter, leave)] != [2, 1, 4]:
        return
    match init.body, enter.body, leave.body:
        case ([ast.Assign(targets=[ast.Attribute(value=ast.Name(id=owner), attr=field)],
                          value=ast.Name(id=arg))],
              [ast.Return(value=ast.Attribute(value=ast.Name(id=recv), attr=key))],
              [ast.Pass() | ast.Return(value=None) | ast.Return(value=ast.Constant(value=None | False))]):
            if (field != key or field.startswith("__") or [owner, arg] != _params(init)
                    or [recv] != _params(enter)):
                return
        case _:
            return
    edits, uses = {cls: []}, set()
    for node in walk(tree):
        match node:
            case ast.With(items=[ast.withitem(context_expr=ast.Call(
                    func=ast.Name(id=name) as ref, args=[value], keywords=[]), optional_vars=target)]) if (
                    name == cls.name and isinstance(target, ast.Name) and not isinstance(value, ast.Starred)):
                uses.add(ref)
                edits[node] = [ast.Assign(targets=[target], value=value), *node.body]
            case ast.With():
                return
    if uses and all(n in uses for n in walk(tree) if isinstance(n, ast.Name) and n.id == cls.name):
        return edits


def _delegates(tree, cls, methods):
    if len(cls.bases) != 1 or not isinstance(cls.bases[0], ast.Name) or cls.bases[0].id != "list":
        return
    direct = {"append", "pop", "reverse", "clear", "insert", "copy"}
    calls = {}
    for name, method in methods.items():
        match method.body:
            case [ast.Return(value=ast.Call(func=ast.Attribute(value=ast.Call(
                    func=ast.Name(id="super"), args=[], keywords=[]), attr=target),
                    args=args, keywords=[]))]:
                params = _params(method)
                if (not params or name.startswith("__") or name in vars(list)
                        or target not in direct | {"__len__"} or "super" in params
                        or any(not isinstance(a, ast.Name) for a in args)
                        or [a.id for a in args] != params[1:] or target == "__len__" and args):
                    return
                calls[name] = target, len(args)
            case _:
                return
    edits = {cls: []}
    refs = set()
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        match fn.body[0]:
            case ast.Assign(targets=[ast.Name(id=obj)] as targets, value=ast.Call(
                    func=ast.Name(id=ctor) as ref, args=[], keywords=[])) if ctor == cls.name:
                if obj in _params(fn) or obj in vars(builtins):
                    return
                refs.add(ref)
                edits[fn.body[0]] = ast.Assign(targets=targets, value=ast.List(elts=[], ctx=ast.Load()))
            case _:
                continue
        allowed = {targets[0]}
        for n in walk(fn):
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and (
                    isinstance(n.func.value, ast.Name) and n.func.value.id == obj):
                allowed.add(n.func.value)
                if n.func.attr in direct:
                    continue
                if n.func.attr not in calls or n.keywords or any(isinstance(a, ast.Starred) for a in n.args):
                    return
                target, count = calls[n.func.attr]
                if count != len(n.args):
                    return
                if target == "__len__":
                    edits[n] = ast.Call(func=ast.Name(id="len", ctx=ast.Load()), args=[n.func.value], keywords=[])
                else:
                    edits[n.func] = ast.Attribute(value=n.func.value, attr=target, ctx=ast.Load())
        if any(identifier(n) == obj and n not in allowed for n in walk(fn)):
            return
    if refs and all(n in refs for n in walk(tree) if isinstance(n, ast.Name) and n.id == cls.name):
        return edits


def analyze(tree):
    classes = [n for n in walk(tree) if isinstance(n, ast.ClassDef)]
    if len(classes) != 1:
        return
    cls, = classes
    if (tree.body[0] is not cls or cls.name in vars(builtins) or cls.name.startswith("__")
            or cls.decorator_list or cls.keywords or cls.type_params):
        return
    methods = {f.name: f for f in cls.body if isinstance(f, ast.FunctionDef)}
    if len(methods) != len(cls.body):
        return
    for n in walk(tree):
        if isinstance(n, ast.FunctionDef):
            if (n not in tree.body and n not in cls.body) or n.decorator_list or not plain(n):
                return
        if isinstance(n, (ast.Import, ast.ImportFrom, ast.Global, ast.Nonlocal, ast.Lambda, ast.NamedExpr,
                          ast.AsyncFunctionDef, ast.Match, ast.TypeAlias)) or isinstance(n, ast.ExceptHandler) and n.name:
            return
        if (n is not cls and identifier(n) in {cls.name, "super", "len", "list"}
                and not (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load))):
            return
    return (_delegates if cls.bases else _borrowed)(tree, cls, methods)


def normalize(tree):
    if edits := analyze(tree):
        return ast.fix_missing_locations(clone(tree, replacements=edits))
