"""Keep only the ordered values of a private, injective dictionary comprehension."""
import ast
import builtins

from ._native_tree import (CLOSED_BUILTINS, CaptureScope, application_body, assigned_name, clone,
                           generator_input, numeric_expression, numeric_filter, plain, positional_call, walk)


def _values(expr):
    # One exact integer per range iteration. Filtering preserves uniqueness
    # and order. Materialize eagerly even if the result is never traversed.
    match expr:
        case ast.DictComp(key=ast.Name(id=key), value=value, generators=[
                ast.comprehension(target=ast.Name(id=name), is_async=0, ifs=tests,
                                  iter=ast.Call(func=ast.Name(id="range"), args=args, keywords=[]))]):
            if (key == name and 1 <= len(args) <= 3 and numeric_expression(value)
                    and all(numeric_filter(test, None) for test in tests)):
                return ast.ListComp(elt=value, generators=expr.generators)


def _project(loop, edits, accepted):
    """Change the private target from a key to its corresponding value."""
    gen, = loop.generators
    if not isinstance(gen.target, ast.Name) or gen.is_async:
        return False
    key = gen.target.id
    allowed = set()
    for expression in [loop.elt, *gen.ifs]:
        for node in walk(expression):
            if isinstance(node, (ast.comprehension, ast.Lambda)):
                return False
            if (isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Load)
                    and isinstance(node.value, ast.Name) and node.value.id == gen.iter.id
                    and isinstance(node.slice, ast.Name) and node.slice.id == key):
                allowed.add(node.slice)
                accepted.add(node.value)
                edits[node] = node.slice
            if isinstance(node, ast.Name) and node.id == key and node not in allowed:
                return False
    accepted.add(gen.iter)
    return True


def _forward(scopes, roots, stores, bound):
    """Propagate ownership once per actual argument, requiring every caller."""
    edges, needed, accepted = {}, {}, set()
    for scope in scopes.values():
        args = scope.fn.args
        for i, param in enumerate((*args.posonlyargs, *args.args)):
            key = (scope, param.arg)
            if key in roots:
                return
            if not scope.callers or key in stores or param.arg in bound:
                continue
            needed[key] = len(scope.callers)
            for caller, _, call in scope.callers:
                arg = call.args[i]
                if isinstance(arg, ast.Name):
                    edges.setdefault(_owner(caller, arg), []).append((key, arg))
    pending = list(roots)
    while pending:
        for key, _ in edges.get(pending.pop(), ()):
            needed[key] -= 1
            if not needed[key]:
                roots.add(key)
                pending.append(key)
    for source in roots:
        accepted.update(arg for key, arg in edges.get(source, ()) if key in roots)
    return accepted


def _owner(scope, ref):
    return (scope.resolve(ref.id) if scope else None, ref.id)


def _total(tree, edits, nodes, reads):
    """Store one exact total when no consumer needs the materialized values."""
    sums, seen = {}, set()
    for _, node in nodes:
        match node:
            case ast.Call(func=ast.Name(id="sum"), args=[arg], keywords=[]):
                ref = edits.get(arg)
                if not isinstance(ref, ast.Name) or ref not in reads:
                    continue
                sums[node] = ref
                seen.add(ref)
                if isinstance(arg, ast.GeneratorExp):
                    seen.add(arg.elt.value)
    if not sums or seen != reads:
        return
    for original, values in edits.items():
        if not isinstance(original, ast.DictComp):
            continue
        loop, = values.generators
        # The range gives exact integers. No captured objects, floating
        # arithmetic, or callbacks may move into the earlier accumulation.
        available = {loop.target.id}
        if (not numeric_expression(values.elt, available)
                or not all(numeric_filter(test, available) for test in loop.ifs)
                or any(isinstance(n, ast.Div) or isinstance(n, ast.Constant) and type(n.value) is not int
                       for expr in (values.elt, *loop.ifs) for n in walk(expr))):
            return
        gen = ast.GeneratorExp(elt=values.elt, generators=values.generators)
        sums[original] = ast.Call(ast.Name("sum", ast.Load()), [gen], [])
    return ast.fix_missing_locations(clone(tree, replacements=sums))


def project_values(tree, *, alternatives=None):
    """Prove ownership across fixed-arity calls before changing any container."""
    if finish := prepare_values(tree, alternatives=alternatives):
        return finish()


def prepare_values(tree, *, alternatives=None):
    """Keep the original immutable and copy only if the values plan is tried."""
    body = application_body(tree.body)
    functions = [stmt for stmt in body if isinstance(stmt, ast.FunctionDef)]
    scopes = {fn.name: CaptureScope(fn) for fn in functions}
    if len(scopes) != len(functions) or any(not plain(fn) or fn.decorator_list for fn in functions):
        return
    protected = set(scopes) | vars(builtins).keys() | {"sys"}
    if any(fn.name in vars(builtins) or fn.name == "sys" or fn.name.startswith("__") for fn in functions):
        return
    roots, edits, nodes, stores, bound = set(), {}, [], {}, set()
    for site, stmt in enumerate(body):
        scope = scopes[stmt.name] if isinstance(stmt, ast.FunctionDef) else None
        for part in stmt.body if scope else [stmt]:
            if (name := assigned_name(part)) and (values := _values(part.value)):
                roots.add((scope, name))
                edits[part.value] = values
        for node in walk(stmt):
            if isinstance(node, ast.FunctionDef) and node is not stmt:
                return
            if isinstance(node, (ast.AsyncFunctionDef, ast.ClassDef, ast.ImportFrom, ast.NamedExpr,
                                 ast.Global, ast.Nonlocal, ast.Match, ast.Delete, ast.ExceptHandler,
                                 ast.Lambda, ast.Is, ast.IsNot, ast.With, ast.Starred, ast.TypeAlias)):
                return
            if isinstance(node, ast.Import) and (node is not stmt or len(node.names) != 1
                    or node.names[0].name != "sys" or node.names[0].asname):
                return
            if isinstance(node, ast.arg) and node.arg in protected:
                return
            if isinstance(node, ast.comprehension):
                if not isinstance(node.target, ast.Name):
                    return
                bound.add(node.target.id)
            if isinstance(node, ast.Name):
                if node.id.startswith("__"):
                    return
                if isinstance(node.ctx, ast.Store):
                    if node.id in protected:
                        return
                    stores[scope, node.id] = stores.get((scope, node.id), 0) + 1
                    if scope:
                        scope.bound[node.id] = -1
            if isinstance(node, ast.Attribute) and node.attr not in ("argv", "values"):
                return
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                name = node.func.id
                if name in scopes:
                    callee = scopes[name]
                    call = ast.Call(func=node.func, args=node.args.copy(), keywords=node.keywords)
                    if not positional_call(call, callee.fn.args):
                        return
                    callee.callers.append((scope, site, call))
                elif name not in CLOSED_BUILTINS and name != "print":
                    return
            nodes.append((scope, node))
    if not roots or any(stores[key] != 1 or key[1] in bound for key in roots):
        return

    def owned(scope, expr):
        return isinstance(expr, ast.Name) and _owner(scope, expr) in roots

    accepted = _forward(scopes, roots, stores, bound)
    if accepted is None:
        return
    forwarded = accepted.copy()
    direct = {call.func for scope in scopes.values() for _, _, call in scope.callers}
    reads = set()
    for scope, node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in scopes and node not in direct:
                return
            if owned(scope, node):
                reads.add(node)
        if isinstance(node, (ast.GeneratorExp, ast.ListComp)) and len(node.generators) == 1:
            gen, = node.generators
            if owned(scope, gen.iter) and not _project(node, edits, accepted):
                return
        match node:
            case ast.Call(func=ast.Name(id="len"), args=[arg], keywords=[]) if owned(scope, arg):
                accepted.add(arg)
            case ast.Call(func=ast.Name(id=name), args=[arg], keywords=[]) if name in (
                    "sum", "min", "max", "any", "all", "len"):
                match arg:
                    case ast.Call(func=ast.Attribute(value=ref, attr="values"), args=[], keywords=[]) if owned(scope, ref):
                        edits[arg] = ref
                        accepted.add(ref)
            case ast.comprehension(iter=ast.Call(func=ast.Attribute(value=ref, attr="values"),
                                                 args=[], keywords=[]) as view) if owned(scope, ref):
                edits[view] = ref
                accepted.add(ref)
    if not reads or reads != accepted:
        return
    # A generator that only yields the proved value is an identity operation.
    for _, node in nodes:
        if (gen := generator_input(node)) and node.func.id == "sum" and len(gen.generators) == 1:
            loop, = gen.generators
            if (not loop.ifs and loop.iter in accepted and isinstance(gen.elt, ast.Subscript)
                    and edits.get(gen.elt) is gen.elt.slice):
                edits[gen] = loop.iter
    if alternatives is not None:
        if total := _total(tree, edits, nodes, reads - forwarded):
            alternatives.append(total)
    return lambda: ast.fix_missing_locations(clone(tree, replacements=edits))
