"""Separate passive declarations from a closed application driver."""
import ast
import builtins

from ._native_tree import (CLOSED_BUILTINS, CaptureScope, application_body, assigned_name, clone,
                           forward_captures, generator_input, is_effect_call, local_deletion,
                           outer_nodes, pattern_binding, plain, positional_call, walk)


# Use the same (fields, methods) layout as records. The ordinary compiler
# still decides which operations and argument layouts can be lowered.
_LIST = (), ("append", "insert", "pop", "clear", "reverse")
_MAP = (), ("get", "keys", "items", "values")
_SET = (), ("add",)
_CONTAINERS = {"list": _LIST, "dict": _MAP, "set": _SET}


def _functions(stmt):
    """A record's methods become available together at its declaration."""
    if isinstance(stmt, ast.ClassDef):
        return [fn for fn in stmt.body if isinstance(fn, ast.FunctionDef)]
    return [stmt] if isinstance(stmt, ast.FunctionDef) else []


def _units(body, groups):
    """Inspect each executable scope separately, including method parameters."""
    for i, stmt in enumerate(body):
        if isinstance(stmt, (ast.ClassDef, ast.FunctionDef)):
            for scope in groups[stmt.name]:
                yield i, scope.fn, scope
        else:
            yield i, stmt, None


def _edit(stmt):
    match stmt:
        case ast.Assign(targets=[target]) | ast.AugAssign(target=target):
            if isinstance(target, (ast.Subscript, ast.Attribute)):
                return target


def _print(stmt):
    match stmt:
        case ast.Expr(value=ast.Call(func=ast.Name(id="print"), keywords=[])):
            return True
    return False


def _owner(value, groups, records, owners):
    """Follow simple factories without moving or evaluating any calls."""
    if isinstance(value, ast.Name):
        return owners.get(value.id)
    if (isinstance(value, ast.Call) and not value.args and not value.keywords
            and isinstance(value.func, ast.Attribute) and value.func.attr == "copy"
            and isinstance(value.func.value, ast.Name)):
        return owners.get(value.func.value.id)
    if (isinstance(value, ast.Subscript) and isinstance(value.slice, ast.Slice)
            and isinstance(value.value, ast.Name) and owners.get(value.value.id) is _LIST):
        return _LIST
    seen = set()
    while isinstance(value, ast.Call) and isinstance(value.func, ast.Name):
        name = value.func.id
        if name in _CONTAINERS:
            return _CONTAINERS[name]
        if name in records:
            return records[name]
        if name not in groups or name in seen:
            return None
        seen.add(name)
        # A generator call returns a suspended frame, not the return value.
        # The binding pass still checks shadowed callees and declaration order.
        match groups[name][0].fn.body:
            case [ast.Return(value=result)] if result is not None:
                if any(isinstance(n, (ast.Yield, ast.YieldFrom)) for n in walk(result)):
                    return None
                value = result
            case _:
                return None
    if isinstance(value, (ast.List, ast.ListComp)):
        return _LIST
    if isinstance(value, (ast.Dict, ast.DictComp)):
        return _MAP
    if isinstance(value, (ast.Set, ast.SetComp)):
        return _SET


def _update(stmt, owners, groups, records):
    """An update cannot introduce a binding, even inside a setup loop."""
    if edit := _edit(stmt):
        # A nested write is still rooted in the same private allocation.
        # The ordinary lowering checks the projected layout and each index.
        root = edit.value
        while isinstance(root, ast.Subscript):
            root = root.value
        if not isinstance(root, ast.Name):
            return False
        owner = owners.get(root.id)
        if root is not edit.value:
            return owner is _LIST and isinstance(edit, ast.Subscript)
        if isinstance(edit, ast.Attribute):
            return owner is not None and edit.attr in owner[0]
        return owner is _LIST or owner is _MAP
    if is_effect_call(stmt):
        match stmt.value.func:
            case ast.Name(id=name):
                return name in groups and name not in records
            case ast.Attribute(value=ast.Name(id=name), attr=method):
                return name in owners and method in owners[name][1]
    return False


def _closed(stmt, setup, reserved, has_sys, groups, records, attributes, owners):
    """Every outer read must already be bound or have a proven use here."""
    # The driver validates rendering. Only this top-level call is approved,
    # never nested output or argument unpacking.
    approved = {stmt.value, stmt.value.func} if _print(stmt) else set()
    for node in outer_nodes(stmt, reserved):
        if node in approved:
            continue
        match node:
            case ast.Name():
                if isinstance(node.ctx, ast.Load) and node.id not in setup:
                    return False
            case ast.Attribute(attr="argv", value=ast.Name(id="sys")) if has_sys:
                approved.add(node.value)
            case ast.Attribute(attr=attr) if attr in attributes:
                continue
            case ast.Call(func=ast.Attribute(attr="copy"), args=[], keywords=[]):
                approved.add(node.func)
            case ast.Call(func=ast.Attribute(value=ast.Name(id=name), attr=method), keywords=[]) if name in owners:
                if method not in owners[name][1]:
                    return False
                approved.add(node.func)
            case ast.Call(func=ast.Attribute(attr=attr), keywords=[]) if attr in attributes:
                continue
            case ast.Call(func=ast.Name(id=name)):
                if name in records:
                    if node.keywords:
                        return False
                elif name in groups:
                    if not positional_call(node, groups[name][0].fn.args):
                        return False
                elif name not in CLOSED_BUILTINS or name == "print" or node.keywords:
                    return False
                elif name in ("sum", "min", "max", "all", "any", "list", "tuple") and (gen := generator_input(node)):
                    approved.add(gen)
                approved.add(node.func)
            case ast.Dict(keys=keys):
                if None in keys:  # ** unpacking
                    return False
            case _ if not isinstance(node, (
                    ast.Expr, ast.Assign, ast.AugAssign, ast.Store, ast.Load, ast.Constant, ast.BinOp, ast.operator,
                    ast.UnaryOp, ast.unaryop, ast.Compare, ast.cmpop, ast.BoolOp, ast.boolop, ast.IfExp,
                    ast.Subscript, ast.Slice, ast.Tuple, ast.List, ast.ListComp, ast.Set, ast.SetComp, ast.DictComp)):
                return False
    return True


def independent_setup(statements, reserved, has_sys):
    """Check initialization that cannot observe a user declaration.

    Keep all expressions and updates in order. Empty declaration tables
    disallow calls through earlier helpers as well as forward references.
    """
    bound, owners = set(), {}
    for stmt in statements:
        name = assigned_name(stmt)
        if name:
            if name in reserved or name in bound or name.startswith("__"):
                return False
        elif not _update(stmt, owners, {}, {}):
            return False
        try:
            if not _closed(stmt, bound, reserved | bound, has_sys, {}, {}, set(), owners):
                return False
        except ValueError:
            return False
        if name:
            bound.add(name)
            if (owner := _owner(stmt.value, {}, {}, owners)) is not None:
                owners[name] = owner
    return True


def _setup_end(body):
    """Include trailing initializers only through the last helper read."""
    last = next((i for i in reversed(range(len(body))) if isinstance(body[i], (ast.FunctionDef, ast.ClassDef))), -1)
    if last < 0:
        return -1
    trailing = {}
    for i, stmt in enumerate(body[last + 1:], last + 1):
        if name := assigned_name(stmt):
            trailing[name] = i
        elif not (_edit(stmt) or is_effect_call(stmt) or _print(stmt) or isinstance(stmt, ast.For)):
            break
    if trailing:
        for stmt in body[:last + 1]:
            for fn in _functions(stmt):
                params = {arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)}
                for node in walk(fn):
                    if (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
                            and node.id in trailing and node.id not in params):
                        last = max(last, trailing[node.id])
    return last if any(isinstance(s, (ast.Assign, ast.For)) or is_effect_call(s) or _print(s)
                       for s in body[:last + 1]) else -1


def normalize(tree, *, record_layout=None):
    """Return a reordered module only when setup cannot observe any new binding.

    The caller validates the original code, and the ordinary entry compiler
    remains responsible for every operation in the rewritten candidate.
    """
    result = reorder(tree, record_layout=record_layout)
    return result[0] if result else None


def reorder(tree, *, record_layout=None):
    """Also report whether original top-level declaration code can be reused."""
    last = _setup_end(application_body(tree.body))
    if last < 0:
        return None

    candidate = clone(tree)
    body = application_body(candidate.body)
    declarations, groups, setup, constants = [], {}, {}, {}
    reserved = set(vars(builtins)) | {"sys"}
    initializers, owners, records, attributes = [], {}, {}, set()
    loop_targets = {}
    has_sys = False
    for i, stmt in enumerate(body[:last + 1]):
        if not i and ast.get_docstring(tree, clean=False) is not None:
            declarations.append(stmt)
        elif isinstance(stmt, ast.Import):
            if initializers or has_sys or len(stmt.names) != 1:
                return None
            alias = stmt.names[0]
            if alias.name != "sys" or alias.asname:
                return None
            has_sys = True
            declarations.append(stmt)
        elif isinstance(stmt, (ast.FunctionDef, ast.ClassDef)):
            if stmt.name in reserved or stmt.name.startswith("__"):
                return None
            if isinstance(stmt, ast.ClassDef):
                if record_layout is None or not (layout := record_layout(stmt)):
                    return None
                records[stmt.name] = layout
                attributes.update(*layout)
            elif stmt.decorator_list or not plain(stmt):
                return None
            groups[stmt.name] = [CaptureScope(fn, site=i) for fn in _functions(stmt)]
            reserved.add(stmt.name)
            declarations.append(stmt)
        else:
            # Updates keep the original owner, order and exception timing.
            # The ordinary driver still proves layout and bounds.
            name = assigned_name(stmt)
            parts, bound = [stmt], setup
            try:
                if isinstance(stmt, ast.For):
                    # An empty loop never binds its target. The iterable and
                    # all other statements must be independent of that name.
                    if stmt.orelse or not isinstance(stmt.target, ast.Name) or stmt.target.id in reserved:
                        return None
                    if not _closed(stmt.iter, setup, reserved, has_sys, groups, records, attributes, owners):
                        return None
                    loop_targets[stmt.target.id] = stmt
                    reserved.add(stmt.target.id)
                    parts, bound = stmt.body, setup.keys() | {stmt.target.id}
                for part in parts:
                    if not name and not _print(stmt) and not _update(part, owners, groups, records):
                        return None
                    if not _closed(part, bound, reserved, has_sys, groups, records, attributes, owners):
                        return None
            except ValueError:
                return None
            initializers.append(stmt)
            if not name:
                continue
            if name in reserved or name.startswith("__"):
                return None
            reserved.add(name)
            setup[name] = i
            value = stmt.value
            if isinstance(value, ast.Constant) and type(value.value) in (int, float):
                constants[name] = value.value
            elif (owner := _owner(value, groups, records, owners)) is not None:
                owners[name] = owner

    # After lifting, the driver stores its inputs as locals. Prove each
    # binding unique, including stores in nested comprehension scopes.
    targets = {body[i].targets[0] for i in setup.values()}
    targets.update(loop.target for loop in loop_targets.values())
    direct, escapes, literals = set(), set(), {}
    for i, stmt, caller in _units(body, groups):
        for node in walk(stmt):
            if isinstance(node, ast.Name):
                if node.id in loop_targets and loop_targets[node.id] is not stmt:
                    return None
                if node.id.startswith("__") or (node.id in vars(builtins) and node.id not in CLOSED_BUILTINS):
                    return None
                if isinstance(node.ctx, ast.Store) and node not in targets and node.id in reserved:
                    return None
                if node.id in groups and node not in direct:
                    if node.id in records:
                        return None
                    escapes.update(groups[node.id])
                    # A callback could observe any later binding.
                    if caller:
                        caller.required[None, None] = last
                elif caller and node.id in setup and node.id not in caller.bound:
                    if node.id in constants:
                        caller.required[None, None] = max(caller.required[None, None], setup[node.id])
                        literals[node] = constants[node.id]
                    else:
                        caller.required[None, node.id] = setup[node.id]
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in groups:
                # Any method may be called once the instance exists.
                # Their signatures must stay intact at construction.
                name = node.func.id
                for scope in groups[name]:
                    scope.callers.append((caller, i, None if name in records else node))
                direct.add(node.func)
            elif isinstance(node, ast.arg):
                if node.arg.startswith("__") or (node.arg in reserved and node.arg not in setup):
                    return None
            elif isinstance(node, ast.Delete):
                if caller is None or not local_deletion(node, reserved):
                    return None
            elif isinstance(node, ast.Match):
                # Only the enclosing function moves. A driver pattern could
                # introduce a binding outside the straight-line setup proof.
                if caller is None:
                    return None
            elif isinstance(node, ast.pattern):
                # Never substitute or forward a module value over a capture.
                name = pattern_binding(node)
                if name and (name.startswith("__") or name in reserved):
                    return None
            elif isinstance(node, ast.keyword) and node.arg and node.arg.startswith("__"):
                return None
            elif isinstance(node, (ast.FunctionDef, ast.Import)):
                if node is not stmt or i > last:
                    return None
            elif isinstance(node, ast.Attribute):
                if node.attr.startswith("_") or (not isinstance(node.ctx, ast.Load) and node.attr not in attributes):
                    return None
            elif isinstance(node, (ast.Is, ast.IsNot)) and constants:
                # Substituting a numeric literal could change object identity.
                return None
            elif isinstance(node, (
                    ast.Global, ast.Nonlocal, ast.NamedExpr, ast.AnnAssign,
                    ast.ImportFrom, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                    ast.ExceptHandler, ast.TypeAlias)):
                return None
    scopes = [s for group in groups.values() for s in group]
    if not forward_captures(scopes):
        return None
    if any(s.captures and (not s.callers or s in escapes) for s in scopes):
        return None
    if literals:
        class Substitute(ast.NodeTransformer):
            def visit_Name(self, node):
                return ast.copy_location(ast.Constant(value=literals[node]), node) if node in literals else node

        for scope in scopes:
            Substitute().visit(scope.fn)
    candidate.body = [*declarations, *initializers, *body[last + 1:]]
    # Only capture forwarding and constant substitution can rewrite a
    # declaration. Require the declarations to have been at module scope
    # already, not lifted out of a terminal main guard.
    unchanged = (not literals and not any(s.captures for s in scopes)
                 and len(groups) == sum(isinstance(s, (ast.FunctionDef, ast.ClassDef)) for s in tree.body))
    return ast.fix_missing_locations(candidate), unchanged
