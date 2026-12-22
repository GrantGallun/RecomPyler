"""Erase unobserved bindings in a standalone program with closed calls."""
import ast
import builtins

from ._instruction_stream import bind_arguments
from ._native_tree import CLOSED_BUILTINS, clone, literal_choice, outer_nodes, unary_callback, walk


# Only the bare builtin object constructor creates disposable identity here.
# Never erase a name lookup, conversion, arithmetic or container construction.
def _inert(value):
    match value:
        case ast.Constant():
            return True
        case ast.UnaryOp(op=ast.UAdd() | ast.USub(), operand=ast.Constant(value=n)):
            return type(n) in (int, float, complex)
        case ast.Call(func=ast.Name(id="object"), args=[], keywords=[]):
            return True
    return False


def _params(args):
    params = args.posonlyargs + args.args + args.kwonlyargs
    return params + [arg for arg in (args.vararg, args.kwarg) if arg]


def _defaults(args):
    positional = args.posonlyargs + args.args
    defaults = dict(zip((a.arg for a in positional[len(positional) - len(args.defaults):]), args.defaults))
    defaults.update((a.arg, value) for a, value in zip(args.kwonlyargs, args.kw_defaults) if value is not None)
    return defaults


_PATTERN_TYPES = ("int", "bool", "float", "set", "dict", "list", "tuple")


def _closed_pattern(pattern):
    # Neither a wildcard nor a zero-field builtin class test can bind
    # a new local or shadow an existing name in the enclosing scope.
    match pattern:
        case ast.MatchAs(pattern=None, name=None):
            return True
        case ast.MatchClass(cls=ast.Name(id=name), patterns=[], kwd_attrs=[]):
            return name in _PATTERN_TYPES
        case ast.MatchOr(patterns=items):
            return all(map(_closed_pattern, items))
    return False


def _passive(annotation):
    # Closed functions cannot expose their lazy annotations. Restrict the
    # vocabulary anyway, and never run user annotation code during planning.
    match annotation:
        case None | ast.Constant(value=None):
            return True
        case ast.Name(id=name):
            return name in ("int", "float", "str", "bool", "bytes", "list", "tuple", "set")
        case ast.Subscript(value=ast.Name(id="list" | "tuple" | "set"), slice=item):
            return _passive(item)
        case ast.BinOp(op=ast.BitOr(), left=a, right=b):
            return _passive(a) and _passive(b)
    return False


def _eligible(fn):
    params = _params(fn.args)
    return (not (fn.type_params or fn.decorator_list) and _passive(fn.returns)
            and all(_passive(arg.annotation) for arg in params)
            and len({arg.arg for arg in params}) == len(params)
            and all(map(_inert, _defaults(fn.args).values())))


def _bind(call, args, defaults, unused, erased):
    """Bind exactly as originally declared, preserving supplied value order."""
    if any(isinstance(arg, ast.Starred) for arg in call.args):
        return None
    positional = args.posonlyargs + args.args
    names = [p.arg for p in positional + args.kwonlyargs]
    bound = bind_arguments(names, len(positional), len(args.posonlyargs), defaults,
                           call.args, ((kw.arg, kw.value) for kw in call.keywords),
                           varargs=args.vararg, varkw=args.kwarg)
    if bound is None:
        return None
    values, rest, extra = bound
    erased.update(rest)
    erased.update(extra.values())
    for name, default in defaults.items():
        # Recreating a live object default would lose its shared identity.
        if name not in unused and values[name] is default and isinstance(default, ast.Call):
            return None
    for name in unused:
        if name in values:
            erased.add(values.pop(name))
    return values


def _rewrite(fn, calls, dead, erased):
    """Choose one positional signature, moving only unobservable literals."""
    sig = fn.args
    if any(arg and arg.arg not in dead for arg in (sig.vararg, sig.kwarg)):
        return False
    defaults = _defaults(sig)
    erased.update(defaults.values())
    order = None
    for call in calls:
        values = _bind(call, sig, defaults, dead, erased)
        if values is None:
            return False
        # Use the first caller's order even if its keywords are reversed.
        # Later callers must evaluate every potentially failing or effectful
        # expression in the same relative order as their original source.
        if order is None:
            order = list(values)
        elif ([k for k, v in values.items() if not _inert(v)]
              != [k for k in order if not _inert(values[k])]):
            return False
        call.args = [values[k] for k in order]
        call.keywords = []
    params = {p.arg: p for p in _params(sig)}
    fn.args = ast.arguments(posonlyargs=[], args=[params[name] for name in order],
                            kwonlyargs=[], kw_defaults=[], defaults=[])
    return True


def normalize(tree):
    """Return a candidate only if no removed value or signature can be observed.

    The ordinary planner must still compile the original tree and prove all
    retained calls. Imports from declaration-only libraries are already linked.
    """
    functions = [stmt for stmt in tree.body if isinstance(stmt, ast.FunctionDef)]
    protected = vars(builtins).keys() | {"sys"}
    names = {fn.name for fn in functions}
    if len(names) != len(functions) or names & protected:
        return None
    protected.update(names)
    unused = {}
    for fn in functions:
        if not _eligible(fn):
            return None
        params = {a.arg for a in _params(fn.args)}
        dead = params.copy()
        try:
            for node in outer_nodes(fn, protected):
                if isinstance(node, ast.Name) and node.id in params:
                    if not isinstance(node.ctx, ast.Load):
                        return None
                    dead.discard(node.id)
        except ValueError:
            return None
        if dead or fn.args.kwonlyargs or fn.args.defaults or literal_choice(fn):
            unused[fn.name] = dead
    if not unused:
        return None

    candidate = clone(tree)
    definitions = {s.name: s for s in candidate.body if isinstance(s, ast.FunctionDef)}
    callbacks = names - unused.keys()
    # Only remove annotations in the candidate. The original is still
    # compiled for syntax checks and diagnostics.
    for fn in definitions.values():
        fn.returns = None
        for param in _params(fn.args):
            param.annotation = None
    targets, calls, constructors = set(), {}, set()
    for node in walk(candidate):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                name = node.func.id
                targets.add(node.func)
                if name in definitions:
                    calls.setdefault(name, []).append(node)
                elif name == "object":
                    constructors.add(node)
                elif name == "isinstance" and len(node.args) == 2:
                    types = node.args[1]
                    items = types.elts if isinstance(types, ast.Tuple) else [types]
                    if not all(isinstance(i, ast.Name) and i.id in _PATTERN_TYPES for i in items):
                        return None
                    targets.update(items)
                elif name not in CLOSED_BUILTINS and name != "ValueError":
                    return None
                elif isinstance(arg := unary_callback(node), ast.Name) and arg.id in callbacks:
                    # Builtins cannot be shadowed here. Only an unchanged
                    # helper can also be consumed as a callback.
                    targets.add(arg)
            elif not isinstance(node.func, ast.Attribute):
                return None
        elif isinstance(node, ast.Match):
            if not all(_closed_pattern(case.pattern) for case in node.cases):
                return None
        elif isinstance(node, ast.MatchClass):
            targets.add(node.cls)
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") and node.id != "__name__":
                return None
            if isinstance(node.ctx, ast.Store) and node.id in protected:
                return None
            # The breadth-first walk visits a call before its arguments.
            if node.id in protected and node.id != "__name__" and node not in targets:
                return None
        elif isinstance(node, ast.Attribute):
            if not isinstance(node.ctx, ast.Load) or node.attr not in (
                    "argv", "append", "insert", "clear", "reverse", "pop", "get", "keys", "values",
                    "items", "add", "union", "intersection", "lower", "upper", "isalpha", "hex"):
                return None
            if node.attr == "argv" and isinstance(node.value, ast.Name) and node.value.id == "sys":
                targets.add(node.value)
        elif isinstance(node, ast.arg) and (node.arg in protected or node.arg.startswith("__")):
            return None
        elif isinstance(node, ast.Import):
            if (node not in candidate.body or len(node.names) != 1 or node.names[0].name != "sys"
                    or node.names[0].asname):
                return None
        elif isinstance(node, ast.FunctionDef):
            if definitions.get(node.name) is not node or node.name.startswith("__"):
                return None
        elif isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.ImportFrom,
                               ast.Global, ast.Nonlocal, ast.Delete, ast.NamedExpr, ast.AnnAssign,
                               ast.Try, ast.TryStar, ast.With, ast.TypeAlias, ast.Yield,
                               ast.YieldFrom, ast.Await)):
            return None

    if not unused.keys() <= calls.keys():
        return None

    erased = set()
    for name, dead in unused.items():
        fn = definitions[name]
        if not _rewrite(fn, calls[name], dead, erased):
            return None
        if literal_choice(fn):
            from ._native_choices import specialize
            removed = specialize(fn, calls[name])
            if removed and not _rewrite(fn, calls[name], removed, erased):
                return None
            if removed is not None:
                ast.fix_missing_locations(fn)
    if not constructors <= erased or not all(map(_inert, erased)):
        return None
    return candidate
