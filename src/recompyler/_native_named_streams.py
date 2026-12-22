"""Expose private, single-pass numeric streams to the existing native planner.

Replace only calls consumed by a known builtin or a single for-loop. The typed backend
still has to prove the bounds, arithmetic and consumer. No iterator escapes.
"""
import ast
import builtins

from ._native_tree import (application_body, assigned_name, clone, fixed, identifier,
                           numeric_expression, numeric_filter, pattern_binding, positional_call,
                           returned_generator, stream_helpers, symbols, walk)


_CONSUMERS = {"sum", "min", "max", "list", "tuple", "set", "any", "all"}


def _params(fn):
    return [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]


def _stream(fn, fresh, helpers):
    body = fn.body[1:] if ast.get_docstring(fn, clean=False) is not None else fn.body
    match body:
        case [ast.For(target=ast.Name() as target, iter=source, body=inner, orelse=[])]:
            tests = []
            while len(inner) == 1 and isinstance(inner[0], ast.If) and not inner[0].orelse:
                tests.append(inner[0].test)
                inner = inner[0].body
            match inner:
                case [ast.Expr(value=ast.Yield(value=ast.expr() as value))]:
                    pass
                case _:
                    return None
        case _:
            if not (gen := returned_generator(body, fresh)):
                return None
            match gen.generators:
                case [ast.comprehension(target=ast.Name() as target, iter=source,
                                        ifs=tests, is_async=0)]:
                    value = gen.elt
                case _:
                    return None
    params = set(_params(fn))
    if target.id in params or target.id.startswith("__"):
        return None
    match source:
        case ast.Name(id=name) if name in params:
            # The same single iterator is consumed by the same loop. The
            # backend validates the actual sequence and its lifetime.
            pass
        case ast.Call(func=ast.Name(id="range"), args=args, keywords=[]) if 1 <= len(args) <= 3:
            if not all(numeric_expression(a, params) for a in args):
                return None
        case _:
            return None
    available = params | {target.id}
    if (not numeric_expression(value, available, helpers=helpers)
            or not all(numeric_filter(t, available, helpers=helpers) for t in tests)):
        return None
    loop = ast.comprehension(target=target, iter=source, ifs=tests, is_async=0)
    return ast.copy_location(ast.GeneratorExp(elt=value, generators=[loop]), value)


def _expand(fn, stream, call, params, fresh):
    # Substitution may duplicate, delay or drop an argument lookup. Limit it to
    # literals and already-bound caller parameters that cannot be reassigned.
    site = clone(call)
    if not positional_call(site, fn.args):
        return None
    for arg in site.args:
        if not (isinstance(arg, ast.Name) and arg.id in params
                or isinstance(arg, ast.Constant) and type(arg.value) is int):
            return None
    values = dict(zip(_params(fn), site.args))
    local = stream.generators[0].target.id
    replacements = {}
    for node in walk(stream):
        if isinstance(node, ast.Name):
            if node.id == local:
                replacements[node] = ast.copy_location(ast.Name(id=fresh, ctx=node.ctx), node)
            elif node.id in values:
                replacements[node] = values[node.id]
    return ast.copy_location(clone(stream, replacements=replacements), call)


def _single_use(fn, streams):
    """A local stream must be consumed exactly once in the next statement."""
    for binding, following in zip(fn.body, fn.body[1:]):
        match binding:
            case ast.Assign(targets=[ast.Name(id=local)], value=ast.Call(func=ast.Name(id=name)) as call) if (
                    name in streams):
                pass
            case _:
                continue
        if local in _params(fn) or local.startswith("__"):
            return None
        # Count stores and nested references too. A syntactically single
        # read in a comprehension may execute once per iteration.
        if sum(isinstance(n, ast.Name) and n.id == local for n in walk(fn)) != 2:
            return None
        match following:
            case ast.For(iter=ast.Name(id=arg) as use) if arg == local:
                return binding, use, call
            case ast.Return(value=expr):
                # A returned generator expression creates its range at call
                # time. Do not move it past another operand or a branch.
                while (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name)
                       and len(expr.args) == 1 and not expr.keywords):
                    consumer = expr.func.id
                    expr = expr.args[0]
                    if consumer in _CONSUMERS and isinstance(expr, ast.Name) and expr.id == local:
                        return binding, expr, call
                    if consumer not in _CONSUMERS and consumer != "len":
                        break
    return None


def normalize(tree):
    """Prove lexical bindings before deleting any generator declaration."""
    functions = [s for s in tree.body if isinstance(s, ast.FunctionDef)]
    fresh = symbols(tree, "_rp_item")
    builtins_used = _CONSUMERS | {"range", "len"}
    helpers, local_ops = stream_helpers(functions, builtins_used)
    streams = {fn.name: (fn, stream) for fn in functions if (stream := _stream(fn, fresh, helpers))}
    if not streams:
        return None
    # No calls before declarations, imports with arbitrary effects, nested
    # scopes, or indirect observations of the function or generator object.
    body = application_body(tree.body)
    if ast.get_docstring(tree, clean=False) is not None:
        body = body[1:]
    if not body or not isinstance(body[-1], ast.Expr):
        return None
    names = {fn.name for fn in functions}
    if len(names) != len(functions) or names & (vars(builtins).keys() | {"sys"}):
        return None
    setup = []
    prefix = 0
    has_sys = False
    for stmt in body[:-1]:
        if (name := assigned_name(stmt)) and not name.startswith("__"):
            setup.append(stmt)
        elif isinstance(stmt, ast.FunctionDef):
            prefix = len(setup)
        elif (not setup and isinstance(stmt, ast.Import) and len(stmt.names) == 1
              and stmt.names[0].name == "sys" and stmt.names[0].asname is None):
            has_sys = True
        else:
            return None
    if prefix:
        # Removing a producer must never hide an early reference to it.
        from ._native_order import independent_setup
        if not independent_setup(setup[:prefix], names | vars(builtins).keys() | {"sys"}, has_sys):
            return None
    protected = names | builtins_used | {"__builtins__"}
    uses = set()
    for node in walk(tree):
        if isinstance(node, ast.FunctionDef):
            args = (*node.args.posonlyargs, *node.args.args)
            if (node not in functions or not fixed(node.args) or node.decorator_list
                    or node.type_params or node.returns or any(a.annotation for a in args)):
                return None
        elif isinstance(node, (ast.Match, ast.Delete)):
            if node not in local_ops:
                return None
        elif isinstance(node, ast.pattern):
            if pattern_binding(node) in protected:
                return None
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.ExceptHandler, ast.TypeAlias,
                               ast.NamedExpr, ast.Lambda, ast.ClassDef, ast.AsyncFunctionDef,
                               ast.ImportFrom)):
            return None
        elif isinstance(node, ast.Import) and node not in tree.body:
            return None
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            if node.id in names:
                uses.add(node)
            if node.id == "__builtins__":
                return None
        elif identifier(node) in protected:
            return None

    edits = {}
    # One layer of delegation to a proven producer. Do not recursively expand
    # cycles or aliases. The delegated object is never exposed to send/throw.
    producers = streams.copy()
    for fn in functions:
        match fn.body:
            case [ast.Expr(value=ast.YieldFrom(value=ast.Call(func=ast.Name(id=name)) as call))] if (
                    name in producers):
                callee, source = producers[name]
                stream = _expand(callee, source, call, set(_params(fn)), next(fresh))
                if stream is None:
                    return None
                streams[fn.name] = (fn, stream)
                edits[callee] = []
                edits[fn] = []
                uses.discard(call.func)
    inputs = set()
    for owner in [*functions, *setup, body[-1]]:
        if isinstance(owner, ast.FunctionDef) and owner.name in streams:
            continue
        if isinstance(owner, ast.FunctionDef):
            params = set(_params(owner))
            params.difference_update(node.id for node in walk(owner)
                                     if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store))
        else:
            # Only previous assignments can justify a driver argument.
            params = inputs
        sites = []
        if isinstance(owner, ast.FunctionDef) and (bound := _single_use(owner, streams)):
            binding, use, call = bound
            edits[binding] = []
            sites.append((use, call))
        for node in walk(owner):
            match node:
                case ast.Call(func=ast.Name(id=consumer), keywords=[],
                              args=[ast.Call(func=ast.Name(id=name)) as call]) if (
                                  consumer in _CONSUMERS and name in streams):
                    sites.append((call, call))
                case ast.For(iter=ast.Call(func=ast.Name(id=name)) as call) if name in streams:
                    sites.append((call, call))
        for use, call in sites:
            fn, stream = streams[call.func.id]
            replacement = _expand(fn, stream, call, params, next(fresh))
            if replacement is None:
                return None
            edits[use] = replacement
            edits[fn] = []
            uses.discard(call.func)
        if isinstance(owner, ast.Assign):
            inputs.add(assigned_name(owner))
    if any(node.id in streams for node in uses) or not edits:
        return None
    return clone(tree, replacements=edits)
