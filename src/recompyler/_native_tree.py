"""Tree operations shared by the source-only native planning passes."""
import ast
import sys
from _collections import deque


# Candidate calls only. The driver and stencil compiler still prove their
# bindings, argument layouts and effects.
CLOSED_BUILTINS = frozenset({
    "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float", "hash", "int", "len", "list", "map",
    "max", "min", "object", "ord", "print", "range", "reversed", "set", "str", "sum", "tuple", "zip",
})


def plain_declaration(node):
    """Necessary syntax for a numeric class or function declaration."""
    return (not node.decorator_list and not node.type_params
            and (not isinstance(node, ast.ClassDef) or (not node.keywords and len(node.bases) <= 1)))


def record_field(stmt):
    """A class assignment must bind one simple value to a single name."""
    return (len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name)
            and (isinstance(stmt.value, (ast.Constant, ast.Name))
                 or isinstance(stmt.value, ast.UnaryOp) and isinstance(stmt.value.operand, ast.Constant)))


def record_loop(stmt):
    """At module scope the record graph only supports calls with discarded results."""
    return (isinstance(stmt.iter, ast.Call) and isinstance(stmt.target, ast.Name)
            and all(isinstance(item, ast.Expr) for item in stmt.body))


def record_output(node):
    """Direct record output is scalar. Collection consumers can still return scalars."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'print'
            and node.args and not node.keywords
            and not any(isinstance(arg, (ast.ListComp, ast.DictComp)) for arg in node.args))


def class_method(node):
    """Syntax only. The class builder must also verify builtin lookup."""
    return (not node.type_params and len(node.decorator_list) == 1
            and isinstance(node.decorator_list[0], ast.Name)
            and node.decorator_list[0].id == 'classmethod')


class Decline(Exception):
    """A speculative native proof failed. Keep the original path available."""


def require(condition):
    if not condition:
        raise Decline


def literal_range(node, literal, *, minimum, maximum):
    """Read a positional range without evaluation. The caller proves its binding."""
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "range"
            and not node.keywords and 1 <= len(node.args) <= 3):
        numbers = [literal(arg) for arg in node.args]
        if (all(type(n) is int and minimum <= n <= maximum for n in numbers)
                and (len(numbers) != 3 or numbers[2] != 0)):
            return range(*numbers)


def walk(node):
    """Walk breadth first, visiting children after any edit to their parent."""
    pending = deque([node])
    append = pending.append
    ast_type = ast.AST
    while pending:
        current = pending.popleft()
        yield current
        # Preserve iter_child_nodes field order, including missing optional
        # fields on synthesized nodes. Avoid two generators per visited node.
        for field in current._fields:
            value = getattr(current, field, None)
            if isinstance(value, ast_type):
                append(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, ast_type):
                        append(item)


def pattern_binding(node):
    """Names introduced by patterns are stored as strings, not Name(Store)."""
    if isinstance(node, (ast.MatchAs, ast.MatchStar)):
        return node.name
    if isinstance(node, ast.MatchMapping):
        return node.rest


def local_deletion(stmt, protected):
    """Function-only deletion. Callers exclude global and nonlocal bindings."""
    return all(isinstance(t, ast.Name) and t.id not in protected and not t.id.startswith("__")
               for t in stmt.targets)


def _local_helper(body, params, builtins):
    """Check closure and effects. The typed compiler still proves operand kinds."""
    bound = set(params)
    reads = set()
    callees = set()
    local = set()
    returned = False
    for stmt in body:
        for node in outer_nodes(stmt, builtins):
            if isinstance(node, ast.Name):
                if isinstance(node.ctx, ast.Store):
                    bound.add(node.id)
                elif node not in callees:
                    reads.add(node.id)
            elif isinstance(node, ast.Call):
                # No indirect calls, callbacks, next(), or user-defined
                # operations that could raise StopIteration in a generator.
                if (not isinstance(node.func, ast.Name) or node.func.id not in builtins
                        or node.keywords or any(isinstance(a, ast.Starred) for a in node.args)):
                    return None
                callees.add(node.func)
            elif isinstance(node, ast.Return):
                returned |= node.value is not None
            elif isinstance(node, ast.Delete):
                if not local_deletion(node, builtins):
                    return None
                local.add(node)
            elif isinstance(node, ast.Match):
                local.add(node)
            elif isinstance(node, ast.pattern):
                if isinstance(node, ast.MatchClass):
                    return None
                if name := pattern_binding(node):
                    if name.startswith("__"):
                        return None
                    bound.add(name)
            elif isinstance(node, ast.Subscript):
                if not isinstance(node.ctx, ast.Load):
                    return None
            elif isinstance(node, ast.Constant):
                if type(node.value) not in (int, float, bool, str, type(None)):
                    return None
            elif not isinstance(node, (
                    ast.Assign, ast.If, ast.For, ast.match_case, ast.Compare, ast.cmpop,
                    ast.BinOp, ast.operator, ast.UnaryOp, ast.unaryop, ast.BoolOp, ast.boolop,
                    ast.IfExp, ast.List, ast.Tuple, ast.Dict, ast.Set, ast.Slice, ast.Starred,
                    ast.ListComp, ast.DictComp, ast.SetComp, ast.Load, ast.Store, ast.Del)):
                return None
    if returned and not bound & builtins and reads <= bound:
        return local


def stream_helpers(functions, builtins):
    """Return fixed signatures and the match/delete sites in closed helpers."""
    helpers = {}
    local_ops = set()
    for fn in functions:
        if fn.decorator_list or not plain(fn) or fn.name in CLOSED_BUILTINS:
            continue
        body = fn.body[1:] if ast.get_docstring(fn, clean=False) is not None else fn.body
        params = {arg.arg for arg in (*fn.args.posonlyargs, *fn.args.args)}
        match body:
            case [ast.Return(value=ast.expr() as value)]:
                if numeric_expression(value, params):
                    helpers[fn.name] = fn.args
                    continue
        try:
            ops = _local_helper(body, params, builtins)
        except ValueError:  # Unproven comprehension binding.
            continue
        if ops is not None:
            helpers[fn.name] = fn.args
            local_ops.update(ops)
    return helpers, local_ops


def numeric_expression(expr, available=None, *, helpers=None):
    # Only range integers, literals and scalar bindings reach arithmetic.
    # Calls that might raise StopIteration have different semantics inside
    # a generator frame (PEP 479).
    callees = set() if helpers else None
    for node in walk(expr):
        if isinstance(node, ast.Name):
            if available is not None and node.id not in available:
                if not callees or node not in callees:
                    return False
        elif helpers and isinstance(node, ast.Call):
            # Keep the call and all its arguments at the original evaluation
            # site. Approve this callee only, never a reference to its value.
            if (not isinstance(node.func, ast.Name) or node.func.id not in helpers
                    or not matches_signature(node, helpers[node.func.id])):
                return False
            callees.add(node.func)
        elif helpers and isinstance(node, ast.keyword):
            continue  # Checked with its parent. The value is still visited.
        elif isinstance(node, ast.Constant):
            if type(node.value) not in (int, float):
                return False
        elif not isinstance(node, (ast.Load, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub,
                                   ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.UAdd,
                                   ast.USub, ast.Invert, ast.BitAnd, ast.BitOr, ast.BitXor)):
            return False
    return True


def numeric_filter(expr, available, *, helpers=None):
    if isinstance(expr, ast.Compare):
        return (len(expr.ops) == 1 and isinstance(expr.ops[0], (
                    ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.Eq, ast.NotEq))
                and numeric_expression(expr.left, available, helpers=helpers)
                and numeric_expression(expr.comparators[0], available, helpers=helpers))
    return numeric_expression(expr, available, helpers=helpers)


def clone(tree, *, replacements=None):
    """Copy parser-owned nodes and lists, preserving shared nodes and locations.

    Apply validated replacements by original node identity while copying.
    A statement can expand to a suite. Replacement nodes are copied too, so
    their children may refer directly to the original tree.
    """
    memo = {}

    def visit(value):
        if not isinstance(value, (ast.AST, list)):
            return value
        if replacements and isinstance(value, ast.AST):
            value = replacements.get(value, value)
        key = id(value)
        if key in memo:
            return memo[key]
        if isinstance(value, list):
            result = memo[key] = []
            for item in value:
                child = visit(item)
                if replacements and isinstance(child, list) and isinstance(item, ast.stmt):
                    result.extend(child)
                else:
                    result.append(child)
        else:
            cls = type(value)
            result = memo[key] = cls.__new__(cls)
            for name, field in vars(value).items():
                setattr(result, name, visit(field))
        return result

    return visit(tree)


def identifier(node):
    """Spelling introduced or referenced by a simple name-bearing node."""
    match node:
        case (ast.Name(id=name) | ast.arg(arg=name) | ast.FunctionDef(name=name)
              | ast.AsyncFunctionDef(name=name) | ast.ClassDef(name=name)):
            return name
        case ast.alias():
            return node.asname or node.name.partition(".")[0]


def symbols(tree, prefix):
    used = {identifier(node) for node in walk(tree)}
    index = 0
    while True:
        name = f"{prefix}{index}"
        index += 1
        if name not in used:
            yield name


def assigned_name(stmt):
    if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
        return stmt.targets[0].id


def is_effect_call(stmt):
    """A discarded direct call. Its binding and effects still need proof."""
    match stmt:
        case ast.Expr(value=ast.Call(func=func, args=args, keywords=keywords)):
            return ((isinstance(func, ast.Name) and func.id not in CLOSED_BUILTINS
                     or isinstance(func, ast.Attribute) and not func.attr.startswith("_"))
                    and not any(isinstance(arg, ast.Starred) for arg in args)
                    and all(kw.arg is not None for kw in keywords))
    return False


def unary_callback(call):
    """Identify a potential unary callback. Callers must exclude shadowing."""
    if (isinstance(call.func, ast.Name) and call.func.id in ("map", "filter")
            and len(call.args) == 2 and not call.keywords):
        return call.args[0]


def argv_input(node):
    """Return the optional conversion and wire position. Callers prove bindings."""
    convert = None
    match node:
        case ast.Call(func=ast.Name(id=name), keywords=[], args=[arg]) if name in ("int", "float"):
            convert, node = name, arg
    match node:
        case ast.Subscript(value=ast.Attribute(value=ast.Name(id="sys"), attr="argv"),
                           slice=ast.Constant(value=i), ctx=ast.Load()) if type(i) is int and 1 <= i <= 16:
            return convert, i


def generator_input(node):
    """Direct unary consumption candidate. Callers must prove the callee."""
    match node:
        case ast.Call(func=ast.Name(), args=[ast.GeneratorExp() as gen], keywords=[]):
            return gen


def returned_generator(body, fresh):
    """A returned or delegated stream. Callers prove range and consumer bindings."""
    match body:
        case [ast.Expr(value=ast.YieldFrom(value=ast.GeneratorExp() as gen))] | [
                ast.Return(value=ast.GeneratorExp() as gen)]:
            return gen
        case [ast.Expr(value=ast.YieldFrom(value=ast.Call(func=ast.Name(id="range")) as source))]:
            target = ast.copy_location(ast.Name(id=next(fresh), ctx=ast.Store()), source)
            value = ast.copy_location(ast.Name(id=target.id, ctx=ast.Load()), source)
            loop = ast.comprehension(target=target, iter=source, ifs=[], is_async=0)
            return ast.copy_location(ast.GeneratorExp(elt=value, generators=[loop]), source)


def direct_import(node):
    """Imports handled by the closed driver, subject to its binding guards."""
    if isinstance(node, ast.Import):
        return len(node.names) == 1 and node.names[0].name in ("sys", "math", "array")
    return not node.level and node.module in ("math", "array")


def import_facts(node):
    """Return possible local dependencies and unsupported standard imports."""
    if direct_import(node):
        return False, False
    if isinstance(node, ast.ImportFrom):
        if node.level:
            return True, False
        standard = node.module.partition(".")[0] in sys.stdlib_module_names
        return not standard, standard
    local = standard = False
    for alias in node.names:
        if alias.name.partition(".")[0] in sys.stdlib_module_names:
            standard = True
        else:
            local = True
    return local, standard


def has_local_import(statements):
    """Only statement suites can contain imports, even in skipped code."""
    pending = list(statements)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            if import_facts(node)[0]:
                return True
        else:
            # Include exception handlers and match cases as well as the
            # bodies of definitions. Never descend into an expression.
            for name in ("body", "orelse", "finalbody", "handlers", "cases"):
                pending.extend(getattr(node, name, ()))
    return False


def application_body(body):
    """Expose the terminal main guard in a script, never in a library."""
    match body:
        case [*setup, ast.If(test=ast.Compare(left=ast.Name(id="__name__"), ops=[ast.Eq()],
                                             comparators=[ast.Constant(value="__main__")]),
                              body=inner, orelse=[])]:
            return [*setup, *inner]
    return body


def target_names(target):
    """Return bound names for a plain comprehension target, else None."""
    names = set()
    for part in walk(target):
        if isinstance(part, ast.Name):
            names.add(part.id)
        elif not isinstance(part, (ast.Store, ast.Tuple, ast.List)):
            return None
    return names


def fixed(args):
    return not (args.defaults or args.kwonlyargs or args.vararg or args.kwarg)


def literal_choice(fn):
    match fn.body:
        case [ast.If(test=ast.Compare(ops=[ast.Eq()], comparators=[ast.Constant(value=str())]),
                     body=[ast.Return()], orelse=[]), *_, ast.Return()]:
            return True
    return False


def outer_nodes(stmt, protected, prefixes=("__",)):
    """Walk a statement, excluding names bound by nested expressions.

    The caller decides which names must remain unshadowed during rewriting.
    Reject unsupported binders before using the result for resolution.
    """
    def extend(bound, names):
        if names is None or names & protected or any(name.startswith(prefixes) for name in names):
            raise ValueError("unproven private binding")
        return bound | names

    pending = [(stmt, frozenset())]
    while pending:
        node, bound = pending.pop()
        if isinstance(node, ast.Name) and node.id in bound:
            continue
        yield node
        if isinstance(node, ast.Lambda):
            if not fixed(node.args):
                raise ValueError("observable callback defaults")
            names = {a.arg for a in (*node.args.posonlyargs, *node.args.args)}
            pending.append((node.body, extend(bound, names)))
        elif isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.DictComp, ast.SetComp)):
            for loop in node.generators:
                # Each iterable runs before binding its own target.
                pending.append((loop.iter, bound))
                if loop.is_async:
                    raise ValueError("asynchronous comprehension")
                bound = extend(bound, target_names(loop.target))
                pending.extend((test, bound) for test in loop.ifs)
            if isinstance(node, ast.DictComp):
                pending.extend(((node.key, bound), (node.value, bound)))
            else:
                pending.append((node.elt, bound))
        else:
            pending.extend((child, bound) for child in ast.iter_child_nodes(node))


def plain(fn):
    args = fn.args
    return (fixed(args) and not (fn.type_params or fn.returns)
            and all(a.annotation is None for a in (*args.posonlyargs, *args.args)))


def matches_signature(node, sig):
    """Check a fixed call in parameter order without changing its arguments."""
    skip = len(node.args) - len(sig.posonlyargs)
    return (fixed(sig) and 0 <= skip <= len(sig.args)
            and not any(isinstance(arg, ast.Starred) for arg in node.args)
            and [kw.arg for kw in node.keywords] == [a.arg for a in sig.args[skip:]])


def positional_call(node, sig):
    """Validate the original fixed signature before changing a private call."""
    if not matches_signature(node, sig):
        return False
    node.args.extend(kw.value for kw in node.keywords)
    node.keywords = []
    return True


class CaptureScope:
    """Closed function with incoming calls and the original owners of its reads."""

    def __init__(self, fn, parent=None, site=-1):
        self.fn = fn
        self.parent = parent
        self.children = {}
        self.callers = []
        # A nameless requirement checks declaration order without forwarding
        # an argument. A named one also needs the live value at the call.
        self.required = {(parent, None): site}
        self.bound = {arg.arg: -1 for arg in (*fn.args.posonlyargs, *fn.args.args)}

    def resolve(self, name):
        scope = self
        while scope:
            if name in scope.bound or name in scope.children:
                return scope
            scope = scope.parent
        return None  # Module scope.


def forward_captures(scopes):
    """Follow each binding to its owner, including through recursive calls."""
    pending = [(scope, key) for scope in scopes for key in scope.required]
    while pending:
        callee, key = pending.pop()
        owner, name = key
        required = callee.required[key]
        for caller, site, _ in callee.callers:
            if caller is owner:
                if required >= site:
                    return False
            elif name is not None and caller.resolve(name) is not owner:
                return False
            elif key not in caller.required or required > caller.required[key]:
                caller.required[key] = required
                pending.append((caller, key))

    # Validate the old signatures before appending hidden parameters.
    for scope in scopes:
        names = scope.captures = sorted(name for _, name in scope.required if name is not None)
        if scope.parent is None and not names:
            continue
        sig = scope.fn.args
        for _, _, call in scope.callers:
            # Implicit calls (e.g. a record method at construction) carry
            # order requirements but have no rewritable argument list.
            if call is None or not positional_call(call, sig):
                return False
            call.func.id = scope.fn.name
            call.args.extend(ast.Name(id=name, ctx=ast.Load()) for name in names)
        sig.args.extend(ast.arg(arg=name) for name in names)
    return True
