"""Cold planner for the Windows launcher's opt-in interpreter-free path."""
import ast
import builtins
import math
from math import isfinite
import sys
from _sha2 import sha256
import os
from struct import pack
import warnings
from types import CodeType, FunctionType

from recompyler import _stencil_compile as st


def _input(node, has_sys):
    # Zero denotes an embedded constant. argv[0] is never a number here.
    match node:
        case ast.Constant(value=n) if type(n) in (int, float):
            value = n
        case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=n)) if type(n) in (int, float):
            value = -n
        case ast.Subscript(value=ast.Attribute(value=ast.Name(id='sys'), attr='argv'),
                           slice=ast.Constant(value=i)) if has_sys and type(i) is int and 1 <= i <= 16:
            return st.ST_ARG_I64_SEQ_RO, i, 0
        case ast.Call(func=ast.Name(id=convert), keywords=[], args=[
                ast.Subscript(value=ast.Attribute(value=ast.Name(id='sys'), attr='argv'),
                              slice=ast.Constant(value=i))]) if (
                    has_sys and convert in ('int', 'float') and type(i) is int and 1 <= i <= 16):
            return (st.ST_ARG_F64 if convert == 'float' else st.ST_ARG_I64), i, 0
        case _:
            raise ValueError('requires a Python argument')
    if type(value) is float:
        if not isfinite(value):
            raise ValueError('nonfinite constant')
        return st.ST_ARG_F64, 0, value
    if not -(1 << 63) <= value < 1 << 63:
        raise ValueError('wide constant')
    return st.ST_ARG_I64, 0, value


def _driver(body, names, has_sys):
    if len(body) == 1:
        match body[0]:
            case ast.If(test=ast.Compare(left=ast.Name(id='__name__'), ops=[ast.Eq()],
                                         comparators=[ast.Constant(value='__main__')]),
                        body=inner, orelse=[]):
                body = inner
    if not has_sys and isinstance(body[0], ast.Import):
        match body[0].names:
            case [ast.alias(name='sys', asname=None)]:
                has_sys = True
                body = body[1:]
    match body:
        case [ast.Expr(value=ast.Call(func=ast.Name(id='print'), keywords=[], args=[
                ast.Call(func=ast.Name(id=name), args=args, keywords=[])]))] if name in names:
            return name, [_input(a, has_sys) for a in args], None
        case [*prefix, ast.Expr(value=ast.Call(func=ast.Name(id='print'), keywords=[], args=[result]))]:
            return _module_loop(prefix, result, names, has_sys)
    raise ValueError('requires a Python driver')


def _module_loop(prefix, result, names, has_sys):
    """Give a closed module loop the same local slots as a function body."""
    if not any(isinstance(node, (ast.For, ast.While)) for node in prefix):
        raise ValueError('no module loop')
    for stmt in prefix:
        for node in ast.walk(stmt):
            if isinstance(node, ast.stmt) and not isinstance(node, (
                    ast.Assign, ast.AugAssign, ast.Expr, ast.For, ast.While, ast.If,
                    ast.Break, ast.Continue, ast.Pass)):
                raise ValueError('observable module statement')
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                if node.id in names or node.id in vars(builtins) or node.id.startswith('__') or node.id == 'sys':
                    raise ValueError('shadowed module binding')
    params, inputs = [], []
    for stmt in prefix:
        match stmt:
            case ast.Assign(targets=[ast.Name(id=name)],
                            value=(ast.Call(func=ast.Name(id='int' | 'float'))
                                   | ast.Subscript(value=ast.Attribute(value=ast.Name(id='sys'),
                                                                     attr='argv'))) as arg):
                params.append(ast.arg(arg=name))
                inputs.append(_input(arg, has_sys))
            case _:
                break
    wrapper = ast.parse("def __rp_entry(): pass").body[0]
    wrapper.args.args = params
    wrapper.body = prefix[len(params):] + [ast.Return(value=result)]
    return wrapper.name, inputs, ast.fix_missing_locations(wrapper)


def _fixed_function(node):
    a = node.args
    return not (node.decorator_list or node.type_params or a.vararg or a.kwarg
                or a.defaults or a.kwonlyargs)


def _record_layout(node):
    """Recognize data-only class definitions without running a class body."""
    if node.bases or node.keywords or node.decorator_list or node.type_params:
        return None
    methods = {}
    slots = None
    body = node.body[1:] if ast.get_docstring(node, clean=False) is not None else node.body
    for stmt in body:
        match stmt:
            case ast.Assign(targets=[ast.Name(id="__slots__")], value=ast.Tuple(elts=items)) if slots is None:
                if not all(isinstance(x, ast.Constant) and type(x.value) is str for x in items):
                    return None
                slots = [x.value for x in items]
            case ast.FunctionDef(name=name) if _fixed_function(stmt):
                if name in methods or (name.startswith("__") and name != "__init__"):
                    return None
                methods[name] = stmt
            case _:
                return None
    init = methods.get("__init__")
    if init is None:
        return None
    params = [arg.arg for arg in (*init.args.posonlyargs, *init.args.args)]
    if not params:
        return None
    # Each field has one unconditional initialization. Scalar expression
    # lowering, including checked arithmetic, stays in the normal compiler.
    fields = []
    statements = init.body[1:] if ast.get_docstring(init, clean=False) is not None else init.body
    for stmt in statements:
        match stmt:
            case ast.Assign(targets=[ast.Attribute(value=ast.Name(id=owner), attr=field)], value=value):
                if (owner != params[0] or field in fields or field in methods
                        or field.startswith("__") or field in object.__dict__):
                    return None
                for part in ast.walk(value):
                    if isinstance(part, ast.Name) and part.id not in params:
                        return None
                    if not isinstance(part, (ast.Name, ast.Load, ast.Constant, ast.Attribute,
                                             ast.BinOp, ast.UnaryOp, ast.operator, ast.unaryop)):
                        return None
                fields.append(field)
            case _:
                return None
    if not 1 <= len(fields) <= st.STENCIL_MAX_FIELDS:
        return None
    if slots is not None and sorted(slots) != sorted(fields):
        return None
    return tuple(fields), set(methods)


def _output(parts):
    """Literal lengths below 128, otherwise a numeric kind and a slot."""
    data = bytearray()
    fields = 0
    for part in parts:
        if isinstance(part, str):
            if not part.isascii() or not part.isprintable() or len(part) > 512:
                return None
            for start in range(0, len(part), 127):
                chunk = part[start:start + 127].encode("ascii")
                data.append(len(chunk))
                data.extend(chunk)
        else:
            kind, slot, precision = part
            tag = {st.T_I64: 128, st.T_BOOL: 129, st.T_F64: 130}[kind]
            data.extend((tag + precision, slot))
            fields += 1
    return data if 0 < fields <= 12 and len(data) <= 512 else None


def _private_rows(fn):
    """Find closed builders that publish one fresh row per loop iteration."""
    def empty(stmt):
        match stmt:
            case ast.Assign(targets=[ast.Name() as target], value=ast.List(elts=[])):
                return target
        return None

    if len(fn.body) < 3 or not isinstance(fn.body[-1], ast.Return):
        return {}
    loop = fn.body[-2]
    if not isinstance(loop, ast.For) or loop.orelse:
        return {}
    result = fn.body[-1].value
    outputs = result.elts if isinstance(result, ast.Tuple) else [result]
    if not outputs or not all(isinstance(n, ast.Name) for n in outputs):
        return {}
    # Each private column is initialized before the loop, receives only
    # append calls, and leaves the function through the final return.
    initial = {n.id: n for stmt in fn.body[:-2] if (n := empty(stmt))}
    created = {n.id: n for stmt in loop.body if (n := empty(stmt))}
    pairs = {}
    allowed = set(outputs)
    for output, stmt in zip(outputs, loop.body[-len(outputs):]):
        match stmt:
            case ast.Expr(value=ast.Call(func=ast.Attribute(value=ast.Name() as dst, attr="append"),
                                         args=[ast.Name() as src], keywords=[])):
                if dst.id != output.id or dst.id not in initial or src.id not in created:
                    return {}
                pairs[dst.id] = src.id
                allowed.update((initial[dst.id], created[src.id], dst, src))
            case _:
                return {}
    names = set(pairs) | set(pairs.values())
    if len(names) != 2 * len(outputs) or names.intersection(a.arg for a in (*fn.args.posonlyargs, *fn.args.args)):
        return {}
    for node in ast.walk(loop):
        if isinstance(node, (ast.Break, ast.Continue, ast.Return, ast.NamedExpr)):
            return {}
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append" and isinstance(node.func.value, ast.Name)):
            row = node.func.value
            if row.id in created and created[row.id].lineno < row.lineno:
                allowed.add(row)
    if any(isinstance(n, ast.Name) and n.id in names and n not in allowed for n in ast.walk(fn)):
        return {}
    return pairs


def _fresh_arrays(tree, direct):
    # The constructor normally copies its argument. Elide that copy only
    # for an anonymous, newly built list. The compiler checks element types.
    uses = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        if not direct and isinstance(callee, ast.Attribute) and callee.attr == "array":
            callee = callee.value
        elif not direct:
            continue
        if not isinstance(callee, ast.Name) or callee.id != "array":
            continue
        if len(node.args) != 2 or node.keywords:
            return False
        seed = node.args[1]
        if not (isinstance(seed, ast.ListComp)
                or (isinstance(seed, ast.BinOp) and isinstance(seed.op, ast.Mult)
                    and any(isinstance(side, ast.List) and len(side.elts) == 1
                            for side in (seed.left, seed.right)))):
            return False
        uses.add(callee)
    return all(node in uses for node in ast.walk(tree)
               if isinstance(node, ast.Name) and node.id == "array")


def plan(source):
    """Inspect definitions and the entire driver without executing module code."""
    tree = ast.parse(source)
    body = tree.body[1:] if ast.get_docstring(tree, clean=False) is not None else tree.body
    names = set()
    records = {}
    builders = {}
    attributes = set()
    has_sys = False
    bindings = {}
    for pos, node in enumerate(body):
        match node:
            case ast.Import(names=[ast.alias(name='sys', asname=None)]) if not has_sys:
                has_sys = True
            case (ast.Import(names=[ast.alias(name="array", asname=None)])
                  | ast.ImportFrom(module="array", level=0, names=[ast.alias(name="array", asname=None)])):
                direct = isinstance(node, ast.ImportFrom)
                if ("array" not in sys.builtin_module_names or "array" in names or "array" in bindings
                        or not _fresh_arrays(tree, direct)):
                    return None
                bindings["array"] = st.ARRAY_CTOR if direct else st.ARRAY_MODULE
            case ast.Import(names=[ast.alias(name="math", asname=None)]) if "math" in sys.builtin_module_names:
                if "math" in names:
                    return None
                bindings["math"] = math
                attributes.update(st.NATIVE_MATH)
            case ast.ImportFrom(module="math", level=0, names=items) if "math" in sys.builtin_module_names:
                for item in items:
                    if item.asname or item.name not in st.NATIVE_MATH or item.name in names:
                        return None
                    bindings[item.name] = getattr(math, item.name)
            case ast.Import() | ast.ImportFrom():
                return None
            case ast.FunctionDef(name=name) | ast.ClassDef(name=name):
                if name in names or name in bindings or name in vars(builtins) or name.startswith('__') or name == 'sys':
                    return None
                if isinstance(node, ast.ClassDef):
                    layout = _record_layout(node)
                    if layout is None:
                        return None
                    records[name] = layout
                    attributes.update(layout[0])
                    attributes.update(layout[1] - {"__init__"})
                elif not _fixed_function(node):
                    return None
                elif pairs := _private_rows(node):
                    builders[name] = pairs
                names.add(name)
            case _:
                break
    else:
        return None
    entry, inputs, wrapper = _driver(body[pos:], names, has_sys)
    if entry in records or len(inputs) > 16:
        return None
    # Use only the compiler's function code objects. No module imports,
    # annotation evaluation, defaults or decorators run during discovery.
    module = compile(tree, '<native-run>', 'exec', dont_inherit=True, optimize=0)
    if wrapper is not None:
        if any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
               and n.id in bindings for n in ast.walk(tree)):
            return None
        names.add(entry)
        module = compile(ast.Module(body=body[:pos] + [wrapper], type_ignores=[]),
                         '<native-run>', 'exec', dont_inherit=True, optimize=0)
    namespace = {'__builtins__': vars(builtins), **bindings}
    allowed = names | attributes | bindings.keys() | {
        'range', 'enumerate', 'len', 'abs', 'str', 'ord', 'list', 'append', 'pop', 'clear', 'reverse',
        'dict', 'set', 'get', 'keys', 'values', 'items', 'add'}

    def supported(code, *, driver=False):
        if code.co_exceptiontable:
            # Python 3.14 emits cleanup handlers for inlined comprehensions.
            # Only the entry body goes through the compiler's handler checks.
            if not driver or any(isinstance(n, (
                    ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.NamedExpr))
                    for n in ast.walk(tree)):
                return False
        return not (code.co_flags & 0x2AC or code.co_freevars or code.co_cellvars
                    or set(code.co_names) - allowed)

    for code in module.co_consts:
        if not isinstance(code, CodeType) or code.co_name not in names:
            continue
        if code.co_name in records:
            fields, expected = records[code.co_name]
            methods = {m.co_name: FunctionType(m, namespace) for m in code.co_consts
                       if isinstance(m, CodeType) and m.co_name in expected and supported(m)}
            if methods.keys() != expected:
                return None
            namespace[code.co_name] = st.ClosedRecord(fields, methods)
        elif supported(code, driver=code.co_name == entry):
            namespace[code.co_name] = FunctionType(code, namespace)
    if names - namespace.keys():
        return None
    kinds = tuple(kind for kind, _, _ in inputs)
    spec = st.compile_print_entry(namespace[entry], kinds, comprehensions=True, builders=builders)
    if spec is None:
        return None
    params, count, rows, arrays = spec
    # RET_NONE has no slot side effects. A common suffix can render
    # preserved slot values on this exit, or print the usual None.
    formats = {row[4] for row in rows if row[0] == st.ST_RET_NONE}
    if len(formats) > 1:
        return None
    parts = next(iter(formats), 0)
    output = _output(parts) if parts else b""
    if output is None:
        return None
    if [(p, k) for p, k, _ in params] != list(enumerate(kinds)):
        return None
    arrays += tuple(slot for _, kind, slot in params if kind == st.ST_ARG_I64_SEQ_RO)
    if len(arrays) > st.STENCIL_MAX_LOCAL_ARRS:
        return None
    data = bytearray(pack('<4I', count, len(inputs), len(arrays), len(rows)))
    for index, kind, slot in params:
        _, position, literal = inputs[index]
        wire_kind = 2 if kind == st.ST_ARG_I64_SEQ_RO else kind
        data.extend(pack('<3Id' if kind == st.ST_ARG_F64 else '<3Iq', slot, wire_kind, position, literal))
    for slot in arrays:
        data.extend(pack('<I', slot))
    for op, a, b, dst, imm, target in rows:
        if op == st.ST_RET_NONE:
            imm = len(output)
        data.extend(pack('<4IQI', op, a, b, dst, imm, target))
    data.extend(output)
    return bytes(data)


def prepare(adapter, script, abi):
    """Publish only protected, relocatable instructions. Missing plans are fine."""
    if adapter.run_cache_build() is None:
        return
    with open(script, 'rb') as stream:
        source = stream.read(262145)
    if not source or len(source) > 262144:
        return
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        try:
            payload = plan(source)
        except ValueError:
            # Unsupported driver or argument syntax. Runtime argument
            # values are checked separately by the executable.
            payload = None
    key = sha256(abi + source).digest()
    from _recompyler_run import _publish_recipe
    root = os.environ.get('RECOMPYLER_LIBRARY_CACHE') or os.path.join(
        os.environ.get('RECOMPYLER_CACHE') or os.environ['LOCALAPPDATA'], 'recompyler', 'typed-run')
    # One authenticated byte is distinct from any instruction header.
    # Never persist a runtime guard failure as a source-level decline.
    published = _publish_recipe(adapter, os.path.join(root, 'native-run', key.hex()),
                                key, b"\x00" if payload is None else payload)
    return published and payload is not None
