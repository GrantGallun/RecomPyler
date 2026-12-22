"""Expose immediately materialized range generators to the standalone compiler."""
import ast

from ._native_tree import assigned_name, clone, generator_input, identifier, walk
from ._native_tree import numeric_expression as _numeric, numeric_filter as _filter


def _bound(expr, input_fn):
    if _numeric(expr):
        return True
    if input_fn is None:
        return False
    # Reuse the driver's input syntax. The actual binding and converted
    # type must still be proven by the driver and the range compiler.
    try:
        input_fn(expr, True)
    except ValueError:
        return False
    return True


def _capture_scopes(tree, input_fn):
    """Track earlier scalar bindings only in the same straight-line scope."""
    scopes = {}

    def scan(body, known):
        for stmt in body:
            if isinstance(stmt, ast.FunctionDef):
                # The standalone entry compiler validates actual argument
                # kinds. An unknown parameter cannot pass as a Python object.
                params = (*stmt.args.posonlyargs, *stmt.args.args)
                scan(stmt.body, {arg.arg for arg in params} if input_fn else set())
                known.discard(stmt.name)
                continue
            if isinstance(stmt, ast.If):
                scan(stmt.body, known.copy())
                scan(stmt.orelse, known.copy())
            if not isinstance(stmt, (ast.Assign, ast.Expr, ast.Return)) or stmt.value is None:
                known.clear()
                continue
            nested = (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp)
            if known and not any(isinstance(n, nested) for n in walk(stmt.value)):
                for node in walk(stmt.value):
                    if isinstance(node, ast.GeneratorExp):
                        # Keep the proof local to this site even with many
                        # assignments. Later bindings cannot justify captures.
                        scopes[node] = {use.id for use in walk(node)
                                        if isinstance(use, ast.Name) and use.id in known}
            if isinstance(stmt, ast.Assign):
                if not (name := assigned_name(stmt)):
                    known.clear()
                    continue
                if _numeric(stmt.value, known) or (isinstance(stmt.value, ast.Call)
                                                  and _bound(stmt.value, input_fn)):
                    known.add(name)
                else:
                    known.discard(name)

    scan(tree.body, set())
    return scopes


def _candidate(gen, input_fn, scopes):
    match gen.generators:
        case [ast.comprehension(target=ast.Name(id=target), is_async=0, ifs=tests,
                                iter=ast.Call(func=ast.Name(id="range"), args=args, keywords=[]))]:
            # Range arguments run in the enclosing scope in both forms. The
            # shared typed compiler still has to prove exact integer bounds.
            available = scopes.get(gen, set()) | {target}
            return (1 <= len(args) <= 3 and not target.startswith("__")
                    and all(_bound(arg, input_fn) for arg in args)
                    and all(_filter(test, available) for test in tests)
                    and _numeric(gen.elt, available))
    return False


def normalize(tree, *, input_fn=None):
    """Return a new candidate AST or None. The caller also validates the original."""
    consumers = {}
    shadowed = set()
    for node in walk(tree):
        if isinstance(node, ast.GeneratorExp):
            # The breadth-first walk has already visited the parent.
            if node not in consumers:
                return None
        elif (gen := generator_input(node)) and node.func.id in ("list", "tuple"):
            consumers[gen] = node
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.Match, ast.ExceptHandler, ast.TypeAlias,
                               ast.NamedExpr)):
            return None
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.AsyncFunctionDef)) and node.type_params:
            return None
        elif isinstance(node, ast.Name) and node.id == "__builtins__":
            return None
        elif isinstance(node, ast.alias) and node.name == "*":
            return None
        elif isinstance(node, ast.Attribute) and not isinstance(node.ctx, ast.Load):
            shadowed.add(node.attr)
        elif not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)):
            shadowed.add(identifier(node))

    if not consumers or "range" in shadowed:
        return None
    scopes = _capture_scopes(tree, input_fn)
    replacements = {}
    for gen, call in consumers.items():
        if call.func.id in shadowed or not _candidate(gen, input_fn, scopes):
            return None
        # Retain tuple construction around the materialized values.
        source = call if call.func.id == "list" else gen
        values = ast.ListComp(elt=gen.elt, generators=gen.generators)
        replacements[source] = ast.copy_location(values, source)
    return clone(tree, replacements=replacements)
