"""Lower closed integer reductions that the ordinary generator path declined."""
import ast
import builtins
import math
import sys

from ._native_tree import (application_body, argv_input, assigned_name, clone, generator_input,
                           returned_generator, symbols, walk)


def _name(s):
    return ast.Name(s, ast.Load())


def _assign(s, value):
    return ast.Assign([ast.Name(s, ast.Store())], value)


def _int(node):
    return isinstance(node, ast.Constant) and type(node.value) is int


def _range(loop):
    match loop:
        case ast.comprehension(target=ast.Name(id=target), is_async=0,
                               iter=ast.Call(func=ast.Name(id="range"), args=args, keywords=[])):
            if 1 <= len(args) <= 3:
                return target


def _reduce(stmt, gen, fresh):
    # A generator's targets are private, even when they shadow a capture.
    # The first iterable runs outside that scope. Reject ambiguous reads
    # before a later target is bound, including in earlier filters.
    targets = {_range(loop) for loop in gen.generators}
    if None in targets or len(targets) != len(gen.generators):
        return
    if sum(isinstance(n, ast.GeneratorExp) for n in walk(stmt)) != 1:
        return
    bound, loops = {}, []
    for i, loop in enumerate(gen.generators):
        if i and any(isinstance(n, ast.Name) and n.id in targets - bound.keys() for n in walk(loop.iter)):
            return
        values = _rename(loop.iter, bound)
        name = next(fresh)
        bound[loop.target.id] = name
        if any(isinstance(n, ast.Name) and n.id in targets - bound.keys()
               for test in loop.ifs for n in walk(test)):
            return
        loops.append((name, values, [_rename(test, bound) for test in loop.ifs]))

    acc = next(fresh)
    term = _rename(gen.elt, bound)

    def add(value):
        return ast.AugAssign(ast.Name(acc, ast.Store()), ast.Add(), value)

    # Split a pure scalar choice before the stack join. Avoid hoisting
    # conditions across a call, a short circuit, or another choice.
    choices = [n for n in walk(term) if isinstance(n, ast.IfExp)]
    if isinstance(term, ast.IfExp):
        # The condition is already the first operation of the term. Keep
        # it inside every filter and evaluate only the selected operand.
        body = [ast.If(term.test, [add(term.body)], [add(term.orelse)])]
    elif len(choices) == 1 and all(isinstance(n, (ast.IfExp, ast.Name, ast.Constant, ast.Load,
                                               ast.Compare, ast.cmpop, ast.BinOp, ast.operator,
                                               ast.UnaryOp, ast.unaryop)) for n in walk(term)):
        choice, = choices
        body = [ast.If(choice.test, [add(clone(term, replacements={choice: choice.body}))],
                       [add(clone(term, replacements={choice: choice.orelse}))])]
    else:
        body = [add(term)]
    for name, values, filters in reversed(loops):
        for test in reversed(filters):
            body = [ast.If(test, body, [])]
        body = [ast.For(ast.Name(name, ast.Store()), values, body, [])]
    call = next(n for n in walk(stmt) if generator_input(n) is gen)
    return [_assign(acc, ast.Constant(0)), *body, clone(stmt, replacements={call: _name(acc)})], loops[0][0]


def _rename(expr, bound):
    return clone(expr, replacements={n: _name(bound[n.id]) for n in walk(expr)
                                     if isinstance(n, ast.Name) and n.id in bound})


def _seed(stmt):
    # [prefix...] + [fill] * count. Allocate once, retaining Python's
    # empty repetition for negative counts. Never duplicate user expressions.
    match stmt:
        case ast.Assign(targets=[ast.Name(id=name)], value=ast.BinOp(
                left=ast.List(elts=items), op=ast.Add(), right=ast.BinOp(
                    left=ast.List(elts=[fill]) as unit, op=ast.Mult(), right=count))):
            if not (1 <= len(items) <= 32 and all(map(_int, [*items, fill]))):
                return
            count = ast.BinOp(count, ast.BitOr(), ast.Constant(0))
            length = ast.BinOp(ast.Call(_name("max"), [count, ast.Constant(0)], []),
                               ast.Add(), ast.Constant(len(items)))
            init = _assign(name, ast.BinOp(unit, ast.Mult(), length))
            return [init, *(ast.Assign([ast.Subscript(_name(name), ast.Constant(i), ast.Store())], v)
                            for i, v in enumerate(items))]


def _gcd(name):
    # The bitwise operation requires integer arguments. Checked arithmetic
    # deoptimizes if either absolute value is outside the signed word.
    fn = ast.parse("""
def euclid(a, b):
    x = abs(a | 0)
    y = abs(b | 0)
    while y:
        x, y = y, x % y
    return x
""").body[0]
    fn.name = name
    return fn


def _table(stmt, factorial):
    match stmt:
        case ast.Assign(targets=[ast.Name(id=name)], value=ast.DictComp(
                key=ast.Call(func=ast.Name(id="str"), args=[ast.Name(id=d)], keywords=[]),
                value=value, generators=[ast.comprehension(
                    target=ast.Name(id=target), is_async=0, ifs=[],
                    iter=ast.Call(func=ast.Name(id="range"), args=[stop], keywords=[]))])):
            if d != target or d in ("str", factorial) or not _int(stop) or stop.value != 10:
                return
            match value:
                case ast.BinOp(left=ast.Name(id=k), op=ast.Pow(), right=p) if k == d and _int(p) and 0 <= p.value <= 18:
                    return name, [i ** p.value for i in range(10)]
                case ast.Call(func=ast.Name(id=f), args=[ast.Name(id=k)], keywords=[]) if f == factorial and k == d:
                    return name, [math.factorial(i) for i in range(10)]


def _digits(fn, table, fresh):
    # Integer addition is order independent. Process the least significant
    # digit first and include one iteration for zero.
    body = fn.body[int(ast.get_docstring(fn, clean=False) is not None):]
    match body:
        case [ast.Return(value=ast.Call(func=ast.Name(id="sum"), keywords=[], args=[
                ast.GeneratorExp(elt=term, generators=[ast.comprehension(
                    target=ast.Name(id=d), is_async=0, ifs=[], iter=ast.Call(
                        func=ast.Name(id="str"), args=[ast.Name(id=n)], keywords=[]))])]))] as suite:
            if ([a.arg for a in fn.args.posonlyargs + fn.args.args] != [n] or fn.args.defaults):
                return
        case _:
            return
    index = next(fresh)
    init, uses = [], set()
    match term:
        case ast.BinOp(left=ast.Call(func=ast.Name(id="int"), args=[ast.Name(id=k)], keywords=[]),
                       op=ast.Pow(), right=p) if k == d and _int(p) and 0 <= p.value <= 18:
            weight = ast.BinOp(_name(index), ast.Pow(), p)
            weights = [i ** p.value for i in range(10)]
        case ast.Subscript(value=ast.Name(id=t) as ref, slice=ast.Name(id=k)) if k == d and table and t == table[0]:
            uses.add(ref)
            local = next(fresh)
            init.append(_assign(local, ast.List([ast.Constant(x) for x in table[1]], ast.Load())))
            weight = ast.Subscript(_name(local), _name(index), ast.Load())
            weights = table[1]
        case _:
            return
    value, acc = next(fresh), next(fresh)
    loop = ast.While(ast.Constant(True), [
        _assign(index, ast.BinOp(_name(value), ast.Mod(), ast.Constant(10))),
        ast.AugAssign(ast.Name(acc, ast.Store()), ast.Add(), weight),
        ast.AugAssign(ast.Name(value, ast.Store()), ast.FloorDiv(), ast.Constant(10)),
        ast.If(ast.UnaryOp(ast.Not(), _name(value)), [ast.Break()], []),
    ], [])
    return suite[0], [*init, _assign(value, _name(n)), _assign(acc, ast.Constant(0)), loop,
                      ast.Return(_name(acc))], uses, weights


def _digit_blocks(tree, targets, helpers, fresh):
    """Reuse a decimal prefix until the low digit wraps in a unit-stride range."""
    edits = {}
    for loop in walk(tree):
        if not (isinstance(loop, ast.For) and isinstance(loop.target, ast.Name)
                and loop.target.id in targets):
            continue
        name = loop.target.id
        calls = [n for stmt in loop.body for n in walk(stmt)
                 if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in helpers
                 and len(n.args) == 1 and isinstance(n.args[0], ast.Name) and n.args[0].id == name]
        if not calls or any(c.func.id != calls[0].func.id for c in calls):
            continue
        # Only generated names enter the template. The binding proof verified
        # every helper use, and its weights are exact nonnegative integers.
        # A partial first block may start at any digit. No leading zero
        # contributes to the prefix, even if the weight of zero is nonzero.
        table, low, high, base, value = (next(fresh) for _ in range(5))
        weights = helpers[calls[0].func.id]
        prefix = ast.parse(f"""
{low} = 10
{base} = 0
if {low} == 10:
    {low} = {name} % 10
    {high} = {name} // 10
    {base} = 0
    while {high}:
        {base} += {table}[{high} % 10]
        {high} //= 10
{value} = {base} + {table}[{low}]
{low} += 1
""").body
        updated = clone(loop, replacements={c: _name(value) for c in calls})
        updated.body[:0] = prefix[2:]
        edits[loop] = [_assign(table, ast.List([ast.Constant(x) for x in weights], ast.Load())),
                       *prefix[:2], updated]
    if edits:
        return ast.fix_missing_locations(clone(tree, replacements=edits))

def _unsigned_calls(gen):
    # A range with a nonnegative literal start and unit stride can only
    # contribute nonnegative exact ints, independently of the stop value.
    if len(gen.generators) != 1:
        return set()
    loop, = gen.generators
    name = _range(loop)
    if not name:
        return set()
    args = loop.iter.args
    if len(args) == 3 and not (_int(args[2]) and args[2].value == 1):
        return set()
    if len(args) > 1 and not (_int(args[0]) and args[0].value >= 0):
        return set()
    calls = set()
    for expr in [gen.elt, *loop.ifs]:
        for node in walk(expr):
            if isinstance(node, ast.GeneratorExp):
                return set()
            match node:
                case ast.Call(func=ast.Name() as f, args=[ast.Name(id=k)], keywords=[]) if k == name:
                    calls.add(f)
    return calls


def _sum_body(fn, fresh):
    """Keep a private producer's argument binding and local execution order."""
    start = int(ast.get_docstring(fn, clean=False) is not None)
    if gen := returned_generator(fn.body[start:], fresh):
        # Use the same private-target and filter lowering as an inline sum.
        return clone(fn, replacements={fn.body[start]: ast.Return(ast.Call(_name("sum"), [gen], []))})
    yields, exits = [], []
    for node in walk(fn):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Yield):
            if node.value.value is None:
                return
            yields.append(node)
        elif isinstance(node, ast.Return):
            if node.value is not None:
                return
            exits.append(node)
        elif isinstance(node, (ast.YieldFrom, ast.GeneratorExp, ast.FunctionDef)) and node is not fn:
            return
    if not yields:
        return
    acc = next(fresh)
    changes = {stmt: ast.AugAssign(ast.Name(acc, ast.Store()), ast.Add(), stmt.value.value)
               for stmt in yields}
    changes.update({stmt: ast.Return(_name(acc)) for stmt in exits})
    result = clone(fn, replacements=changes)
    result.body.insert(start, _assign(acc, ast.Constant(0)))
    result.body.append(ast.Return(_name(acc)))
    return result


def _consume_sums(setup, driver, fresh):
    """Fuse every use before cloning or renaming a surrounding generator."""
    streams = set()
    for i, fn in enumerate(setup):
        if replacement := _sum_body(fn, fresh):
            setup[i] = replacement
            streams.add(fn.name)
    if not streams:
        return setup, driver, streams
    uses, sinks = set(), {}
    root = ast.Module(body=[*setup, driver], type_ignores=[])
    for node in walk(root):
        match node:
            case ast.Name(id=name) if name in streams:
                uses.add(node)
            case ast.Call(func=ast.Name(id="sum"), keywords=[],
                          args=[ast.Call(func=ast.Name(id=name)) as call]) if name in streams:
                sinks[node] = call
    if not sinks or uses != {call.func for call in sinks.values()}:
        return
    *functions, driver = clone(root, replacements=sinks).body
    return functions, driver, streams


def _stream_total(tree, streams):
    """Only widen a sole terminal call with a runtime integer input."""
    call = tree.body[-1].value.args[0]
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name)
            and call.func.id in streams and any(argv_input(arg) for arg in call.args)):
        return
    name = call.func.id
    if any(isinstance(n, ast.Name) and n.id == name and n is not call.func for n in walk(tree)):
        return
    fn = next(fn for fn in tree.body if isinstance(fn, ast.FunctionDef) and fn.name == name)
    from . import _native_wide as wide
    if changes := wide.total(fn, call, guarded=True):
        return ast.fix_missing_locations(clone(tree, replacements=changes))


def normalize(tree, *, alternatives=None):
    """Return the scalar lowering and optionally collect faster guarded variants."""
    if finish := prepare_reduction(tree, alternatives=alternatives):
        return finish()


def prepare_reduction(tree, *, alternatives=None):
    """Collect guarded variants and defer the scalar tree's location walk."""
    body = application_body(tree.body[int(ast.get_docstring(tree, clean=False) is not None):])
    match body:
        case [*setup, ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=[_], keywords=[]))]:
            pass
        case _:
            return
    prelude = []
    match setup:
        case [ast.Import(names=[ast.alias(name="sys", asname=None)]), *_]:
            prelude.append(setup.pop(0))
    imports = set()
    if setup and isinstance(setup[0], ast.ImportFrom):
        provider = setup.pop(0)
        if provider.level or provider.module != "math" or "math" not in sys.builtin_module_names:
            return
        for alias in provider.names:
            if alias.name not in ("gcd", "factorial") or alias.asname or alias.name in imports:
                return
            imports.add(alias.name)
    table = None
    if setup and isinstance(setup[0], ast.Assign):
        table = _table(setup.pop(0), "factorial" if "factorial" in imports else None)
        if not table:
            return
    if not setup or not all(isinstance(fn, ast.FunctionDef) for fn in setup):
        return
    names = [fn.name for fn in setup] + list(imports) + ([table[0]] if table else [])
    protected = set(names) | vars(builtins).keys()
    if prelude:
        if "sys" in names:
            return
        protected.add("sys")
    if len(set(names)) != len(names) or any(n in vars(builtins) or n.startswith("__") for n in names):
        return
    calls = set(names) | {"abs", "int", "len", "max", "min", "range", "str", "sum"}
    fresh = symbols(tree, "_fold")
    edits, consumed, unsigned, digit_helpers = {}, set(), set(), {}
    fused = _consume_sums(setup, body[-1], fresh)
    if fused is None:
        return
    setup, driver, streams = fused
    output = driver.value.args[0]
    targets = set()
    helpers = []
    if "gcd" in imports:
        helpers.append(_gcd(next(fresh)))
    # Keep arbitrary iterators, Python numeric dispatch, float summation,
    # binding tricks and PEP 479 exception paths in the ordinary interpreter.
    for fn in setup:
        if (fn.decorator_list or fn.type_params or fn.args.vararg or fn.args.kwarg or fn.args.kwonlyargs
                or not all(map(_int, fn.args.defaults))):
            return
        digits = _digits(fn, table, fresh)
        if digits:
            stmt, replacement, uses, weights = digits
            edits[stmt] = replacement
            consumed.update(uses)
            digit_helpers[fn.name] = weights
        for stmt in fn.body:
            if stmt in edits:
                continue
            if seeded := _seed(stmt):
                edits[stmt] = seeded
                continue
            if not (isinstance(stmt, ast.Return) or assigned_name(stmt)):
                continue
            value = stmt.value
            if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "str":
                if len(value.args) != 1 or value.keywords:
                    return
                value = value.args[0]
            if (gen := generator_input(value)) and value.func.id == "sum":
                if not (reduction := _reduce(stmt, gen, fresh)):
                    return
                expanded, target = reduction
                eligible = _unsigned_calls(gen)
                unsigned.update(eligible)
                if alternatives is not None and eligible:
                    targets.add(target)
                edits[stmt] = expanded

    for scope in [*setup, output]:
        for node in walk(scope):
            if isinstance(node, ast.FunctionDef):
                if node is not scope:
                    return
            elif isinstance(node, ast.arg):
                if node.arg in protected or node.arg.startswith("__"):
                    return
            elif isinstance(node, ast.Name):
                if node.id.startswith("__") or (not isinstance(node.ctx, ast.Load) and node.id in protected):
                    return
                if (node.id in imports or node.id in digit_helpers or table and node.id == table[0]
                        or prelude and node.id == "sys"):
                    if node not in consumed:
                        return
            elif isinstance(node, ast.Attribute) and node in consumed:
                continue
            elif isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in calls or node.keywords:
                    return
                name = node.func.id
                if prelude and scope is output and name == "int" and argv_input(node):
                    # Keep the read in the driver. The ordinary input decoder
                    # checks each invocation, including cache and worker hits.
                    attr = node.args[0].value
                    consumed.update((attr, attr.value))
                elif name in digit_helpers:
                    if node.func not in unsigned:
                        return
                    consumed.add(node.func)
                elif name in imports:
                    consumed.add(node.func)
                    if name == "gcd" and len(node.args) == 2:
                        continue
                    elif (name == "factorial" and len(node.args) == 1 and _int(node.args[0])
                          and 0 <= node.args[0].value <= 20):
                        continue
                    else:
                        return
            elif isinstance(node, ast.Constant):
                if type(node.value) not in (int, bool, str):
                    return
            elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Pow):
                return
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Pow):
                if not _int(node.right) or not 0 <= node.right.value <= 63:
                    return
            elif isinstance(node, (ast.Attribute, ast.Import, ast.ImportFrom, ast.Lambda, ast.NamedExpr,
                                   ast.ClassDef, ast.AsyncFunctionDef, ast.Global, ast.Nonlocal, ast.Match,
                                   ast.ExceptHandler, ast.Try, ast.TryStar, ast.TypeAlias, ast.Yield,
                                   ast.YieldFrom, ast.Raise, ast.Await, ast.With, ast.Delete, ast.AnnAssign,
                                   ast.ListComp, ast.SetComp, ast.DictComp, ast.Starred, ast.Is, ast.IsNot,
                                   ast.Div, ast.MatMult)):
                return
    if not edits and not imports and not streams:
        return
    candidate = clone(ast.Module(body=[*prelude, *helpers, *setup, driver], type_ignores=[]), replacements=edits)
    if imports:
        # Resolve after loop expansion so copied generator calls also bind
        # to the checked helper. All remaining uses were validated above.
        folds = {}
        for node in walk(candidate):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
                continue
            if node.func.id == "gcd" and "gcd" in imports:
                node.func.id = helpers[0].name
            elif node.func.id == "factorial" and "factorial" in imports:
                folds[node] = ast.Constant(math.factorial(node.args[0].value))
        if folds:
            candidate = clone(candidate, replacements=folds)
    if alternatives is not None and targets and digit_helpers:
        blocked = _digit_blocks(candidate, targets, digit_helpers, fresh)
        if blocked is not None:
            alternatives.append(blocked)
    if alternatives is not None and streams and prelude:
        if total := _stream_total(candidate, streams):
            alternatives.append(total)
    return lambda: ast.fix_missing_locations(candidate)
