"""Reduce a periodic output loop to one period of ordinary captures."""
import ast
import builtins

from ._native_tree import assigned_name, numeric_expression, numeric_filter, plain, target_names, walk


def _read_only(fn, scalar_positions):
    """Only scalar values may flow out of the input columns."""
    if not plain(fn) or fn.decorator_list:
        return False
    signature = [a.arg for a in (*fn.args.posonlyargs, *fn.args.args)]
    params = set(signature)
    scalars = {signature[i] for i in scalar_positions}
    columns = params - scalars
    local = {n.id for n in walk(fn) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
    if params & local or (params | local) & vars(builtins).keys():
        return False
    reads, callees = set(), set()
    for node in walk(fn):
        if isinstance(node, ast.stmt) and node is not fn and not isinstance(node, (
                ast.For, ast.Assign, ast.AugAssign, ast.Return, ast.If, ast.Continue, ast.Break)):
            return False
        if isinstance(node, ast.For):
            reads.add(node.iter)
        elif isinstance(node, ast.Subscript):
            if (not isinstance(node.ctx, ast.Load) or not isinstance(node.value, ast.Name)
                    or node.value.id not in columns or not numeric_expression(node.slice, local | scalars)):
                return False
            reads.add(node.value)
        elif isinstance(node, ast.Call):
            if (node.keywords or not isinstance(node.func, ast.Name)
                    or node.func.id not in ("zip", "range", "sum", "len", "min", "max", "any", "all", "abs")):
                return False
            # No supplied parameter can become an accumulator or a mutable
            # alias. Only scalar elements and scalar reductions can escape.
            if node.func.id == "zip":
                if not all(isinstance(a, ast.Name) and a.id in columns for a in node.args):
                    return False
            elif node.func.id == "range":
                if not 1 <= len(node.args) <= 3:
                    return False
            elif len(node.args) != 1:
                return False
            callees.add(node.func)
            reads.update(node.args)
        elif isinstance(node, ast.Name):
            if (node.id not in local and node.id not in scalars and node not in callees
                    and not (node.id in columns and node in reads)):
                return False
        elif isinstance(node, (ast.Is, ast.IsNot)):
            return False
        elif isinstance(node, ast.Constant):
            if type(node.value) not in (int, float, bool):
                return False
        elif isinstance(node, ast.expr) and not isinstance(node, (
                ast.BinOp, ast.UnaryOp, ast.Compare, ast.BoolOp, ast.Tuple)):
            return False
    return True


def _generated(node, columns, number):
    """A comprehension over range or a flat column produces only scalars."""
    match node.generators:
        case [ast.comprehension(target=target, iter=source, ifs=tests, is_async=0)]:
            pass
        case _:
            return False
    match source:
        case ast.Call(func=ast.Name(id="range"), args=args, keywords=[]):
            if not isinstance(target, ast.Name) or not 1 <= len(args) <= 3 or not all(map(number, args)):
                return False
        case ast.Call(func=ast.Name(id="enumerate"), args=[ast.Name(id=seq)], keywords=[]):
            if (seq not in columns or not isinstance(target, (ast.Tuple, ast.List))
                    or len(target.elts) != 2 or not all(isinstance(t, ast.Name) for t in target.elts)):
                return False
        case ast.Name(id=seq) if seq in columns and isinstance(target, ast.Name):
            pass
        case _:
            return False
    bound = target_names(target)
    if not bound or not all(numeric_filter(test, bound) for test in tests):
        return False
    item = node.elt
    if isinstance(item, ast.IfExp):
        return (numeric_filter(item.test, bound) and numeric_expression(item.body, bound)
                and numeric_expression(item.orelse, bound))
    return numeric_expression(item, bound)


def _column_inputs(setup, number):
    columns = set()

    def column(node):
        if isinstance(node, ast.Name):
            return node.id in columns
        match node:
            case ast.Call(func=ast.Name(id="list"), keywords=[], args=[
                    ast.Call(func=ast.Name(id="map"), keywords=[], args=[
                        ast.Name(id="float" | "int"), ast.Name(id=source)])]):
                return source in columns
            case ast.BinOp(left=items, op=ast.Mult(), right=times) if number(times):
                node = items
        return isinstance(node, (ast.List, ast.Tuple)) and all(map(number, node.elts))

    for stmt in setup:
        # Keep all constructors and edits in place, including unused
        # columns. Each can still raise before the first observation.
        match stmt:
            case ast.Assign(targets=[ast.Subscript(value=ast.Name(id=name), slice=index)], value=value):
                if name not in columns or not number(index) or not number(value):
                    return
                continue
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                if name in columns:
                    return
            case _:
                return
        match value:
            case ast.ListComp() if _generated(value, columns, number):
                pass
            case ast.Call(func=ast.Attribute(value=ast.Name(id=source), attr="copy"),
                          args=[], keywords=[]) if source in columns:
                pass
            case _ if not column(value):
                return
        columns.add(name)
    return columns, column


def _collect(results, name, repeat, tail):
    """Materialize one typed period and reuse its prefix for a partial tail."""
    period = ast.Name(id=".samples", ctx=ast.Load())
    output = ast.Name(id=name, ctx=ast.Load())
    body = [
        ast.Assign(targets=[ast.Name(id=period.id, ctx=ast.Store())], value=ast.List(elts=results, ctx=ast.Load())),
        ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())],
                   value=ast.BinOp(left=period, op=ast.Mult(), right=ast.Constant(repeat))),
    ]
    for i in range(tail):
        append = ast.Attribute(value=output, attr="append", ctx=ast.Load())
        item = ast.Subscript(value=period, slice=ast.Constant(i), ctx=ast.Load())
        body.append(ast.Expr(value=ast.Call(func=append, args=[item], keywords=[])))
    body.append(ast.Expr(value=ast.Call(func=ast.Name(id="print", ctx=ast.Load()), args=[output], keywords=[])))
    return body


def lower(body, definitions, names, has_sys, input_fn, literal):
    """Prove a stable argument table and keep each distinct position in order."""
    match body:
        case [*setup, ast.Assign() as table, ast.For() as loop]:
            output = None
        case [*setup, ast.Assign() as table, ast.Assign(targets=[ast.Name(id=output)], value=ast.List(elts=[])),
              ast.For() as loop, ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=[ast.Name(id=final)],
                                                        keywords=[]))] if output == final:
            pass
        case _:
            return
    match loop:
        case ast.For(target=ast.Name(id=index), orelse=[],
                iter=ast.Call(func=ast.Name(id="range"), args=[ast.Constant(value=count)], keywords=[]),
                body=[ast.Assign(targets=[target], value=ast.Subscript(
                          value=ast.Name(id=owner), slice=ast.BinOp(left=ast.Name(id=cursor),
                          op=ast.Mod(), right=modulus))),
                      ast.Expr(value=ast.Call(func=sink, keywords=[], args=[
                          ast.Call(func=ast.Name(id=callee), args=args, keywords=[]) as call]))]):
            pass
        case _:
            return
    if output is None:
        if not isinstance(sink, ast.Name) or sink.id != "print":
            return
    elif not (isinstance(sink, ast.Attribute) and sink.attr == "append"
              and isinstance(sink.value, ast.Name) and sink.value.id == output):
        return
    if assigned_name(table) != owner or cursor != index or not isinstance(table.value, (ast.List, ast.Tuple)):
        return
    width = len(table.value.elts)
    match modulus:
        case ast.Call(func=ast.Name(id="len"), args=[ast.Name(id=seq)], keywords=[]) if seq == owner:
            pass
        case ast.Constant(value=n) if type(n) is int and n == width:
            pass
        case _:
            return
    if type(count) is not int or not 1 <= width <= 12 or not width <= count <= 65535:
        return
    fn = next((f for f in definitions if isinstance(f, ast.FunctionDef) and f.name == callee), None)
    if not fn or len(args) != len(fn.args.posonlyargs) + len(fn.args.args):
        return
    unpack = isinstance(target, (ast.Tuple, ast.List))
    targets = target.elts if unpack else [target]
    if not targets or not all(isinstance(n, ast.Name) for n in targets):
        return
    params = [n.id for n in targets]
    if all(isinstance(a, ast.Name) and a.id in params for a in args):
        fields = [params.index(a.id) for a in args]
    elif not unpack and all(isinstance(a, ast.Subscript) and isinstance(a.value, ast.Name)
                            and a.value.id == target.id and type(literal(a.slice)) is int for a in args):
        fields = [literal(a.slice) for a in args]
        unpack = True
    else:
        return

    def number(node):
        if literal(node) is not None:
            return True
        if isinstance(node, ast.Call):
            try:
                input_fn(node, has_sys)
            except ValueError:
                return False
            return True
        return False

    inputs = _column_inputs(setup, number)
    if not inputs:
        return
    columns, column = inputs
    bound = [*columns, owner, index, *params]
    if output is not None:
        bound.append(output)
    if (len(set(bound)) != len(bound) or any(not v or v in names or v == "sys"
            or v.startswith("__") or v in vars(builtins) for v in bound)):
        return

    # Evaluate every constructor at the table site, including unused columns.
    # The private names cannot be spelled in the original program.
    results = []
    scalar_positions = set(range(len(args)))
    for i, row in enumerate(table.value.elts):
        if unpack and not isinstance(row, (ast.List, ast.Tuple)):
            return
        values = row.elts if unpack else [row]
        if isinstance(target, (ast.Tuple, ast.List)) and len(values) != len(params):
            return
        if not all(-len(values) <= k < len(values) for k in fields):
            return
        # A parameter may be used as a scalar only if every row supplies
        # an exact number at that position, including reordered arguments.
        numeric = [number(value) for value in values]
        if not all(scalar or column(value) for scalar, value in zip(numeric, values)):
            return
        scalar_positions.intersection_update(j for j, k in enumerate(fields) if numeric[k])
        refs = []
        for j, value in enumerate(values):
            if not isinstance(value, ast.Name):
                name = f".column_{i}_{j}"
                setup.append(ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=value))
                value = ast.Name(id=name, ctx=ast.Load())
            refs.append(value)
        results.append(ast.Call(func=call.func, args=[refs[k] for k in fields], keywords=[]))

    if not _read_only(fn, scalar_positions):
        return
    repeat, tail = divmod(count, width)
    if output is not None:
        return [*setup, *_collect(results, output, repeat, tail)], None
    # Explicit newline also selects capture for a period of one.
    for result in results:
        setup.append(ast.Expr(value=ast.Call(func=ast.Name(id="print", ctx=ast.Load()), args=[result],
                     keywords=[ast.keyword(arg="end", value=ast.Constant(value="\n"))])))
    return setup, (repeat, tail)

