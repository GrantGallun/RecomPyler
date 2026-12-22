"""Cold planner for the Windows launcher's opt-in interpreter-free path."""
import ast
import builtins
import math
from math import isfinite
import sys
from _sha2 import sha256
import os
from _struct import pack

from recompyler._native_tree import (application_body, argv_input, class_method, fixed, has_local_import,
                                     import_facts, literal_choice, plain_declaration, record_field,
                                     record_loop, record_output, walk)

CodeType = type(walk.__code__)
FunctionType = type(walk)


def _literal_number(node):
    """Read a numeric literal without evaluating application expressions."""
    match node:
        case ast.Constant(value=n) if type(n) in (bool, int, float):
            return n
        case ast.UnaryOp(op=ast.USub(), operand=ast.Constant(value=n)) if type(n) in (int, float):
            return -n


def _input(node, has_sys):
    from recompyler import _stencil_ops as st

    # Zero denotes an embedded constant. argv[0] is never a number here.
    if has_sys and (read := argv_input(node)):
        convert, i = read
        if convert is None:
            return st.ST_ARG_I64_SEQ_RO, i, 0
        return (st.ST_ARG_F64 if convert == 'float' else st.ST_ARG_I64), i, 0
    value = _literal_number(node)
    if value is None or type(value) is bool:
        raise ValueError('requires a Python argument')
    if type(value) is float:
        if not isfinite(value):
            raise ValueError('nonfinite constant')
        return st.ST_ARG_F64, 0, value
    if not -(1 << 63) <= value < 1 << 63:
        raise ValueError('wide constant')
    return st.ST_ARG_I64, 0, value


def _fixed_function(node):
    return not (node.decorator_list or node.type_params) and fixed(node.args)


def _method_defaults(node):
    """Read immutable defaults without evaluating application expressions."""
    if node.decorator_list or node.type_params or node.args.kwonlyargs or node.args.vararg or node.args.kwarg:
        return None
    values = []
    for expr in node.args.defaults:
        value = _literal_number(expr)
        if value is None and not (isinstance(expr, ast.Constant) and expr.value is None):
            return None
        values.append(value)
    return tuple(values)


def _record_layout(node):
    """Recognize data-only class definitions without running a class body."""
    if node.keywords or node.decorator_list or node.type_params:
        return None
    # A name introducing an application class or local cannot shadow
    # the builtin object in a closed driver.
    match node.bases:
        case [] | [ast.Name(id="object")]:
            pass
        case _:
            return None
    methods = {}
    defaults = {}
    slots = None
    body = node.body[1:] if ast.get_docstring(node, clean=False) is not None else node.body
    for stmt in body:
        match stmt:
            case ast.Assign(targets=[ast.Name(id="__slots__")], value=ast.Constant(value=str() as field)) if slots is None:
                slots = [field]
            case ast.Assign(targets=[ast.Name(id="__slots__")],
                            value=ast.Tuple(elts=items) | ast.List(elts=items)) if slots is None:
                if not all(isinstance(x, ast.Constant) and type(x.value) is str for x in items):
                    return None
                slots = [x.value for x in items]
            case ast.FunctionDef(name=name) if (values := _method_defaults(stmt)) is not None:
                if name in methods or (name.startswith("__") and name != "__init__"):
                    return None
                methods[name] = stmt
                defaults[name] = values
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
                # Calls must resolve through the closed namespace. Never
                # let a partially constructed receiver escape into a helper.
                callees = set()
                receiver = False
                for part in walk(value):
                    if isinstance(part, ast.Call):
                        if (not isinstance(part.func, ast.Name) or part.func.id in params
                                or part.func.id in vars(builtins) or part.keywords):
                            return None
                        callees.add(part.func)
                        continue
                    if isinstance(part, ast.Name) and part.id not in params and part not in callees:
                        return None
                    if isinstance(part, ast.Name) and part.id == params[0]:
                        receiver = True
                    if not isinstance(part, (ast.Name, ast.Load, ast.Constant, ast.Attribute,
                                             ast.List, ast.BinOp, ast.UnaryOp, ast.operator, ast.unaryop)):
                        return None
                if receiver and callees:
                    return None
                fields.append(field)
            case _:
                return None
    from recompyler._stencil_ops import STENCIL_MAX_FIELDS
    if not 1 <= len(fields) <= STENCIL_MAX_FIELDS:
        return None
    if slots is not None and sorted(slots) != sorted(fields):
        return None
    return tuple(fields), defaults


def _output(parts, cycle=None, *, literal=False):
    """Encode checked scalar and owned sequence fields in print order."""
    from recompyler import _stencil_ops as st

    tags = {st.T_I64: 128, st.T_BOOL: 129, st.T_F64: 130, st.T_WIDE_INTEGER: 163,
            st.T_SHA256_HEX: 164, st.T_REPEAT_LIST: 165, st.T_SORTED_COUNTS: 166, st.T_DECIMAL: 167,
            st.T_I64_ARR_LOCAL: 150, st.T_F64_ARR_LOCAL: 151, 'f64_hex_sequence': 170,
            # 170 and 171 encode hex floats as a tuple and a list.
            'vector_integers': 172, 'digit_strings': 173,
            st.T_I64_ARR_RO: 152, st.T_F64_ARR_RO: 153,
            st.T_BOOL_ARR_LOCAL: 154, st.T_BOOL_ARR_RO: 155,
            st.T_ROWS: 156, st.T_SEQ_SLICE: 158, st.T_NUMBERS: 160, st.T_NUMBER: 161}
    data = bytearray()
    fields = 0
    for part in parts:
        if isinstance(part, str):
            if not part.isascii() or len(part) > 512 or len(data) > 512:
                return None
            for index, line in enumerate(part.split("\n")):
                if index:
                    data.append(0)  # logical line break, translated by the sink
                if not line.isprintable():
                    return None
                for start in range(0, len(line), 127):
                    chunk = line[start:start + 127].encode("ascii")
                    data.append(len(chunk))
                    data.extend(chunk)
        else:
            kind, slot, precision = part
            if isinstance(kind, tuple):
                # The row schema is part of a single owned data field.
                # The slot allocator still sees the full owner descriptor.
                if not 1 <= len(kind) <= 255 or precision:
                    return None
                data.extend((159, slot, len(kind)))
                data.extend(tags[t] for t in kind)
            else:
                data.extend((tags[kind] + precision, slot))
            fields += 1
    if cycle and cycle != (1, 0):
        copies, tail = cycle
        data.extend(pack('<BHB', 162, copies, tail))
    return data if (fields or literal and data) and fields <= st.NATIVE_OUTPUT_FIELDS and len(data) <= 512 else None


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
    for node in walk(loop):
        if isinstance(node, (ast.Break, ast.Continue, ast.Return, ast.NamedExpr)):
            return {}
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "append" and isinstance(node.func.value, ast.Name)):
            row = node.func.value
            if row.id in created and created[row.id].lineno < row.lineno:
                allowed.add(row)
    if any(isinstance(n, ast.Name) and n.id in names and n not in allowed for n in walk(fn)):
        return {}
    return pairs


def _math_alias(tree, name, module):
    # Require an actual native use and no local shadow, rebinding or
    # observation as a first-class object. Unused imports stay in Python.
    from recompyler._native_tree import identifier
    from recompyler._stencil_ops import NATIVE_MATH
    calls = set()
    for node in walk(tree):
        if isinstance(node, ast.Call):
            ref = node.func
            if module:
                if not isinstance(ref, ast.Attribute) or ref.attr not in NATIVE_MATH:
                    continue
                ref = ref.value
            if isinstance(ref, ast.Name) and ref.id == name:
                calls.add(ref)
    return bool(calls) and all(n in calls or isinstance(n, ast.alias)
                               for n in walk(tree) if identifier(n) == name)


def _fresh_arrays(tree, direct):
    # The constructor normally copies its argument. Elide that copy only
    # for an anonymous, newly built list. The compiler checks element types.
    def fresh_list(expr):
        return (isinstance(expr, ast.ListComp) or
                isinstance(expr, ast.List) and not any(isinstance(item, ast.Starred) for item in expr.elts))

    uses, refs = set(), set()
    for node in walk(tree):
        if isinstance(node, ast.Name) and node.id == "array":
            refs.add(node)
        if not isinstance(node, ast.Call):
            continue
        callee = node.func
        if not direct and isinstance(callee, ast.Attribute) and callee.attr == "array":
            callee = callee.value
        elif not direct:
            continue
        if not isinstance(callee, ast.Name) or callee.id != "array":
            continue
        if node.keywords or len(node.args) not in (1, 2) or isinstance(node.args[0], ast.Starred):
            return False
        if len(node.args) == 2:
            seed = node.args[1]
            # Repetition has its own owner regardless of the seed width.
            if isinstance(seed, ast.BinOp) and isinstance(seed.op, ast.Mult):
                if not (fresh_list(seed.left) or fresh_list(seed.right)):
                    return False
            elif not fresh_list(seed):
                return False
        uses.add(callee)
    return refs <= uses


def _unsupported_list(value):
    # Both operands of a binary operation must be evaluated. Do not
    # descend into conditional expressions, calls or nested scopes.
    if isinstance(value, ast.BinOp):
        return _unsupported_list(value.left) or _unsupported_list(value.right)
    # Neither numeric storage nor fixed products can retain these types.
    # Only inspect direct fields. A child expression can still consume
    # text, bytes or a mapping and produce a representable scalar.
    return isinstance(value, ast.List) and any(
        isinstance(item, (ast.Dict, ast.Set)) or
        isinstance(item, ast.Constant) and type(item.value) in (str, bytes, complex)
        for item in value.elts)


def _literal_failure(value):
    # Only literal operands have known built-in semantics. In particular,
    # a percent sign with a string on the left can be valid formatting.
    match value:
        case ast.BinOp(left=left, op=ast.Div() | ast.FloorDiv() | ast.Mod(), right=right):
            return _literal_number(right) == 0 and _literal_number(left) is not None
        case ast.Subscript(value=ast.List(elts=items) | ast.Tuple(elts=items), slice=index):
            i = _literal_number(index)
            return (type(i) is int and not -len(items) <= i < len(items)
                    and not any(isinstance(item, ast.Starred) for item in items))
    return False


class _PlanFacts:
    """Inspect one parser or rewrite result, including all nested scopes."""

    def __init__(self, tree):
        self.kinds = kinds = set()
        self.stores = stores = set()
        self.local_imports = self.bindings = self.unsupported_list = False
        self.unsupported_import = False
        self.library = None
        self.always_fails = False
        self.driver_generators_only = True
        self.empty_list = False
        self.list_constructor = self.list_removal = False
        self.record_declarations = True
        self.class_state = False
        self.nested_output = False
        self.keyword_only = False
        self.uses_hash = self.integer_math = self.uses_locals = self.uses_set = False
        for position, stmt in enumerate(tree.body):
            if isinstance(stmt, (ast.Import, ast.ImportFrom)):
                local, self.unsupported_import = import_facts(stmt)
                self.local_imports |= local
                kinds.add(type(stmt))
                if self.unsupported_import:
                    self.library = (stmt.module if isinstance(stmt, ast.ImportFrom)
                                    else stmt.names[0].name if len(stmt.names) == 1 else None)
                    # This module cannot be closed. Only the distinction
                    # between a local dependency and a permanent decline
                    # still matters for negative recipe publication.
                    if not self.local_imports:
                        self.local_imports = has_local_import(tree.body[position+1:])
                    break
                continue
            # Only direct assignment values and eager call arguments at
            # module scope. Never speculate about skipped paths or inputs.
            if isinstance(stmt, ast.Assign):
                self.unsupported_list |= _unsupported_list(stmt.value)
                self.always_fails |= _literal_failure(stmt.value)
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
                self.always_fails |= any(map(_literal_failure, stmt.value.args))
            # A fixed signature can change only if a parameter is unused.
            # Count every mention, as the binding pass does before it
            # considers any rewrite. Leave actual binding to that pass.
            unused = None
            # Only direct declarations are always processed by both record
            # compilers. Nested functions may be in an unused method.
            if isinstance(stmt, ast.ClassDef):
                self.record_declarations &= plain_declaration(stmt)
                for item in stmt.body:
                    if isinstance(item, ast.Assign):
                        self.record_declarations &= record_field(item)
                        self.class_state = True
                    elif isinstance(item, ast.FunctionDef) and not plain_declaration(item):
                        if class_method(item):
                            self.class_state = True
                        else:
                            self.record_declarations = False
            if isinstance(stmt, ast.FunctionDef):
                args = stmt.args
                if args.kwonlyargs:
                    self.keyword_only = self.bindings = True
                elif not self.bindings:
                    if fixed(args) and not literal_choice(stmt):
                        unused = {a.arg for a in (*args.posonlyargs, *args.args)}
                    else:
                        self.bindings = True
            for node in walk(stmt):
                kind = type(node)
                kinds.add(kind)
                if kind is ast.Name:
                    if node.id == "hash":
                        self.uses_hash = True
                    elif node.id == "list":
                        self.list_constructor = True
                    elif node.id in ("set", "frozenset"):
                        self.uses_set = True
                    elif node.id == "locals":
                        self.uses_locals = True
                    if unused:
                        unused.discard(node.id)
                    if isinstance(node.ctx, ast.Store):
                        stores.add(node.id)
                elif (kind is ast.Call and not self.nested_output
                      and isinstance(node.func, ast.Name) and node.func.id == "print"):
                    # The ordinary driver exposes a terminal main guard.
                    # Its final print can still be a simple scalar output.
                    output = (application_body(tree.body)[-1]
                              if stmt is tree.body[-1] and isinstance(stmt, ast.If) else stmt)
                    self.nested_output = not (isinstance(output, ast.Expr) and output.value is node)
                elif kind is ast.Attribute and node.attr in ("lcm", "comb"):
                    self.integer_math = True
                elif kind is ast.Attribute and node.attr in ("pop", "remove"):
                    self.list_removal = True
                elif kind is ast.List:
                    self.empty_list |= not node.elts
                elif kind is ast.GeneratorExp:
                    self.driver_generators_only &= isinstance(stmt, (ast.Assign, ast.Expr))
                # Even an unreachable import can invalidate a source-only
                # negative record when a dependency appears or changes.
                elif kind is ast.Import or kind is ast.ImportFrom:
                    self.local_imports |= import_facts(node)[0]
            if unused:
                self.bindings = True
        self.handlers = not kinds.isdisjoint((ast.Try, ast.TryStar, ast.With, ast.AsyncWith, ast.NamedExpr))


def _parse(source):
    """Expose grouped builtin imports to the same ordered binding checks."""
    tree = ast.parse(source)
    for i, node in enumerate(tree.body):
        if isinstance(node, ast.Import) and len(node.names) > 1:
            body = tree.body[:i]
            for stmt in tree.body[i:]:
                if (isinstance(stmt, ast.Import) and len(stmt.names) > 1
                        and all(a.name in ("sys", "math", "array", "hashlib", "collections") for a in stmt.names)):
                    body.extend(ast.copy_location(ast.Import(names=[a]), stmt) for a in stmt.names)
                else:
                    body.append(stmt)
            tree.body = body
            break
    return tree


def plan(source):
    """Inspect definitions and the entire driver without executing module code."""
    return _plan_program(_parse(source))


def _plan_program(tree, facts=None, *, validation=None):
    if facts is None:
        facts = _PlanFacts(tree)
    # Only check direct module statements. Function-local loops have
    # different rules, and other lowering paths still need the full tree.
    record_candidate = (facts.record_declarations and {ast.ClassDef, ast.Attribute} <= facts.kinds
                        and isinstance(tree.body[-1], ast.Expr) and record_output(tree.body[-1].value)
                        and all(record_loop(s) for s in tree.body if isinstance(s, ast.For)))
    if record_candidate:
        allow_records = ast.List in facts.kinds and facts.kinds.isdisjoint(
            (ast.Import, ast.ImportFrom, ast.AsyncFunctionDef))
        spec = None
        if (ast.ImportFrom not in facts.kinds and not facts.unsupported_import
                and (facts.class_state or facts.list_constructor or ast.List in facts.kinds and
                     (ast.Import in facts.kinds or facts.empty_list or facts.list_removal))):
            from recompyler._native_graphs import lower
            spec = lower(tree, allow_records=allow_records)
        elif allow_records:
            from recompyler._native_records import lower
            spec = lower(tree)
        if spec:
            _check_scope(tree, None)
            return _encode_spec(spec, (), (), None)
    if (record_candidate and not facts.kinds.isdisjoint((ast.DictComp, ast.ListComp, ast.GeneratorExp))
            and facts.kinds.isdisjoint((ast.Import, ast.ImportFrom, ast.AsyncFunctionDef))):
        from recompyler._native_comprehensions import lower
        if spec := lower(tree):
            _check_scope(tree, None)
            return _encode_spec(spec, (), (), None)
    # The set proof handles a closed module ending in a single print.
    # Disqualify impossible syntax using the walk we have already paid for.
    if ((facts.uses_set or ast.Set in facts.kinds) and not facts.unsupported_import
            and facts.kinds.isdisjoint((ast.Import, ast.ImportFrom, ast.ClassDef,
                                        ast.AsyncFunctionDef, ast.Try, ast.TryStar,
                                        ast.While, ast.With, ast.Lambda, ast.keyword))
            and isinstance(tree.body[-1], ast.Expr)):
        from recompyler._native_sets import normalize
        if reduced := normalize(tree, literal=_literal_number):
            _check_scope(tree, None)
            try:
                if result := _plan_tree(reduced):
                    return result
            except ValueError:
                pass  # Allow the original program's other representations.
        from recompyler._native_sequences import lower
        if spec := lower(tree):
            _check_scope(tree, None)
            return _encode_spec(spec, (), (), None)
    if (not facts.unsupported_import and not facts.local_imports and ast.ImportFrom in facts.kinds
            and any(isinstance(stmt, ast.ImportFrom) and stmt.module == 'array' for stmt in tree.body)):
        from recompyler._native_numeric import lower
        if spec := lower(tree):
            _check_scope(tree, None)
            return _encode_spec(spec, (), (), None)
    if facts.library == "itertools" and not facts.local_imports:
        from recompyler._native_wide_streams import lower
        spec = lower(tree, literal=_literal_number)
        if spec is not None:
            _check_scope(tree, None)
            return _encode_spec(spec, (), (), None)
    if (facts.unsupported_import or facts.local_imports or facts.always_fails
            or (not facts.keyword_only and facts.kinds.isdisjoint((
                ast.ClassDef, ast.TryStar, ast.Try, ast.YieldFrom, ast.Starred, ast.Dict,
                ast.Set, ast.SetComp, ast.Delete, ast.Match, ast.Global, ast.keyword)))):
        return _plan_reductions(tree, facts, validation=validation)
    # The scalar driver accepts direct output statements. A call under
    # control flow or inside a frame generally needs ordered capture. Give
    # the original code the first attempt, keeping all scalar rewrites on
    # a decline. A name alone never authorizes a binding or a print.
    if facts.nested_output and facts.kinds.isdisjoint((
            ast.Import, ast.ImportFrom, ast.AsyncFunctionDef, ast.Lambda, ast.NamedExpr)):
        return _closed_script(tree) or _plan_reductions(tree, facts, validation=validation)
    try:
        recipe = _plan_reductions(tree, facts, validation=validation)
    except ValueError:
        if recipe := _closed_script(tree):
            return recipe
        raise
    return recipe or _closed_script(tree)


def _closed_script(tree, *, future=False):
    from recompyler import _native_programs
    return _encode_frames(_native_programs.lower(tree, future=future), literal=True)


def _encode_frames(result, *, literal=False):
    """Closed frames already have instructions. Only the audit hook needs the compiler."""
    if result:
        spec, sites = result
        payload = _encode_spec(spec, (), (), None, literal=literal)
        # An audit installs the hook on the loaded compiler before planning.
        compiler = sys.modules.get("recompyler._stencil_compile")
        if payload and getattr(compiler, "_direct_site", None):
            for site in sites:
                compiler._direct_site(site)
        return payload


def _plan_reductions(tree, facts, *, validation):
    mapping = ast.DictComp in facts.kinds
    if (facts.unsupported_import or facts.local_imports or facts.always_fails
            or not mapping and (ast.FunctionDef not in facts.kinds or (
                facts.kinds.isdisjoint((ast.GeneratorExp, ast.Yield, ast.YieldFrom, ast.ImportFrom))
                and not {ast.List, ast.Add, ast.Mult} <= facts.kinds))):
        return _plan_tree(tree, facts, validation=validation)
    # Successful validation is local to this attempt. Rewrites and later
    # calls with the same (possibly edited) AST must earn their own proof.
    checked = set()
    try:
        recipe = _plan_tree(tree, facts, validation=validation, checked=checked)
    except ValueError:
        if recipe := _retry_reduction(tree, mapping=mapping, checked=checked):
            return recipe
        raise
    return recipe or _retry_reduction(tree, mapping=mapping, checked=checked)


def _check_scope(tree, checked):
    if checked is None or tree not in checked:
        compile(tree, '<native-run>', 'exec', dont_inherit=True, optimize=0)
        if checked is not None:
            checked.add(tree)


def _retry_reduction(tree, *, mapping=False, checked=None):
    from recompyler._native_reductions import prepare_reduction
    alternatives = []
    finish = prepare_reduction(tree, alternatives=alternatives)
    if finish is None and mapping:
        from recompyler._native_mapping_views import prepare_values
        finish = prepare_values(tree, alternatives=alternatives)
    if finish is not None:
        # Check original scope errors even if lowering erased a binding.
        _check_scope(tree, checked)
        for alternative in alternatives:
            try:
                if recipe := _plan_tree(alternative):
                    return recipe
            except ValueError:
                pass
        return _plan_tree(finish())


def _plan_tree(tree, facts=None, *, validation=None, collect=True, checked=None):
    original = tree
    if facts is None:
        facts = _PlanFacts(tree)
    # A top-level assignment is unconditional. All imports have still
    # been scanned to preserve the rules for source-only negative records.
    if (ast.FunctionDef in facts.kinds and (ast.Is in facts.kinds or ast.IsNot in facts.kinds)
            and (facts.unsupported_list or ast.List in facts.kinds and ast.Mult in facts.kinds
                 or ast.AugAssign in facts.kinds and not facts.kinds.isdisjoint((ast.List, ast.Tuple)))):
        from recompyler._native_references import normalize
        if references := normalize(tree, literal=_literal_number, record_layout=_record_layout):
            tree, facts = references, _PlanFacts(references)
    if facts.unsupported_list:
        return None
    if facts.unsupported_import or facts.always_fails:
        # Preserve scope and warning diagnostics without building an entry
        # or importing the backend for a script that cannot run natively.
        if validation is None:
            _check_scope(original, checked)
        else:
            validation()
        return None
    declarations = original
    # Use the existing scope and escape proofs, but give the stencil
    # compiler the original code BEFORE applying any source replacements.
    # The previous transformations remain a fallback for other layouts.
    analysis = None
    if not facts.kinds.isdisjoint((ast.YieldFrom, ast.AsyncFunctionDef)):
        from recompyler._native_immediate import analyze
        analysis = analyze(tree)
    elif ast.ClassDef in facts.kinds:
        if ast.With in facts.kinds or isinstance(tree.body[0], ast.ClassDef) and tree.body[0].bases:
            from recompyler._native_protocols import analyze
            analysis = analyze(tree)
        elif not any(isinstance(n, ast.ClassDef) for n in tree.body):
            from recompyler._native_class_scope import analyze
            analysis = analyze(tree)
    explicit = ast.Raise in facts.kinds and not facts.kinds.isdisjoint((ast.Try, ast.TryStar))
    if tree is original and (analysis or explicit and facts.kinds.isdisjoint(
            (ast.ClassDef, ast.YieldFrom, ast.AsyncFunctionDef, ast.With))):
        if direct := _direct_frames(original):
            return direct
    if tree is original and (facts.uses_locals or
            facts.bindings and ast.ClassDef in facts.kinds or not facts.kinds.isdisjoint((
            ast.Match, ast.TemplateStr, ast.TryStar, ast.Delete, ast.Global, ast.With,
            ast.AsyncFor, ast.YieldFrom, ast.Starred))):
        if direct := _direct_frames(original, closed=True):
            return direct
    if analysis:
        from recompyler._native_tree import clone
        tree = ast.fix_missing_locations(clone(tree, replacements=analysis))
        facts = _PlanFacts(tree)
    if facts.integer_math and ast.Import in facts.kinds:
        from recompyler._native_integer_math import normalize
        if folded := normalize(tree):
            tree, facts = folded, _PlanFacts(folded)
    if {ast.Lambda, ast.GeneratorExp, ast.Starred} <= facts.kinds:
        from recompyler._native_extrema import normalize
        if reduced := normalize(tree):
            tree, facts = reduced, _PlanFacts(reduced)
    if ast.Raise in facts.kinds and not facts.kinds.isdisjoint((ast.Try, ast.TryStar)):
        from recompyler._native_exceptions import normalize
        if handled := normalize(tree):
            tree, facts = handled, _PlanFacts(handled)
    if ast.ClassDef in facts.kinds and ast.For in facts.kinds and ast.Attribute in facts.kinds:
        from recompyler._native_private_state import normalize
        if state := normalize(tree):
            tree, facts = state, _PlanFacts(state)
    if ast.ClassDef in facts.kinds and any(
            isinstance(c, ast.ClassDef) and any(isinstance(f, ast.FunctionDef) and f.name == "__repr__"
                                               for f in c.body) for c in tree.body):
        from recompyler._native_record_fold import normalize
        if folded := normalize(tree):
            tree, facts = folded, _PlanFacts(folded)
    if ast.ClassDef in facts.kinds and ast.Subscript in facts.kinds and any(
            isinstance(c, ast.ClassDef) and c.bases for c in tree.body):
        from recompyler._native_sparse_operators import normalize
        if specialized := normalize(tree):
            tree, facts = specialized, _PlanFacts(specialized)
    if ast.YieldFrom in facts.kinds and ast.ClassDef in facts.kinds:
        from recompyler._native_partitions import normalize
        if partitions := normalize(tree):
            tree, facts = partitions, _PlanFacts(partitions)
    if ast.Yield in facts.kinds:
        from recompyler._native_sinks import normalize
        if fused := normalize(tree):
            tree, facts = fused, _PlanFacts(fused)
    if (ast.Yield in facts.kinds or ast.YieldFrom in facts.kinds
            or ast.GeneratorExp in facts.kinds and any(
                isinstance(fn, ast.FunctionDef) and isinstance(fn.body[-1], ast.Return)
                and isinstance(fn.body[-1].value, ast.GeneratorExp) for fn in tree.body)):
        from recompyler._native_named_streams import normalize
        if streams := normalize(tree):
            tree, facts = streams, _PlanFacts(streams)
    if (ast.ClassDef in facts.kinds and ast.GeneratorExp in facts.kinds
            and ast.Mult in facts.kinds and ast.List in facts.kinds):
        from recompyler._native_predicates import normalize
        tree = normalize(tree, record_layout=_record_layout, literal=_literal_number, input_fn=_input) or tree
    if ast.Try in facts.kinds:
        from recompyler._native_cleanup import normalize
        tree = normalize(tree) or tree
    if ast.GeneratorExp in facts.kinds:
        from recompyler._native_generators import normalize
        driver_only = tree is original and facts.driver_generators_only
        tree = normalize(tree, input_fn=_input) or tree
        if driver_only:
            declarations = tree
    if any(isinstance(n, ast.FunctionDef) for f in tree.body if isinstance(f, ast.FunctionDef)
           for n in f.body):
        from recompyler._native_closures import normalize
        tree = normalize(tree) or tree
    if any(isinstance(n, ast.ClassDef) for n in tree.body):
        from recompyler._native_methods import normalize
        tree = normalize(tree) or tree
    if any(isinstance(n, ast.FunctionDef) for n in tree.body):
        if tree is not original or facts.bindings:
            from recompyler._native_bindings import normalize
            tree = normalize(tree) or tree
    reuse = tree is declarations
    if (any(isinstance(n, (ast.FunctionDef, ast.ClassDef)) for n in tree.body)
            and (isinstance(tree.body[-1], ast.If)
                 or any(isinstance(s, (ast.Assign, ast.If, ast.For))
                        or isinstance(s, ast.Expr) and isinstance(s.value, ast.Call) for s in tree.body[:-1]))):
        from recompyler._native_order import reorder
        if ordered := reorder(tree, record_layout=_record_layout):
            tree, unchanged = ordered
            reuse = reuse and unchanged
    if facts.uses_hash:
        from recompyler._native_hashes import normalize
        if hashed := normalize(tree):
            tree, reuse = hashed, False
    if tree is not original:
        # Rebuild facts only if a later guard needs them on the new tree.
        facts = None
    tree_for_code = None
    try:
        body = tree.body[1:] if ast.get_docstring(tree, clean=False) is not None else tree.body
        names = set()
        records = {}
        builders = {}
        attributes = set()
        has_sys = False
        bindings = {}
        math_alias = False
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
                    from recompyler._stencil_ops import ARRAY_CTOR, ARRAY_MODULE
                    bindings["array"] = ARRAY_CTOR if direct else ARRAY_MODULE
                case ast.Import(names=[ast.alias(name="math", asname=alias)]) if "math" in sys.builtin_module_names:
                    key = alias or "math"
                    if (key in names or key in bindings or key == "sys" or key.startswith("__")
                            or key in vars(builtins) or alias and not _math_alias(tree, key, True)):
                        return None
                    math_alias |= alias is not None
                    bindings[key] = math
                    from recompyler._stencil_ops import NATIVE_MATH
                    attributes.update(NATIVE_MATH)
                case ast.ImportFrom(module="math", level=0, names=items) if "math" in sys.builtin_module_names:
                    from recompyler._stencil_ops import NATIVE_MATH
                    for item in items:
                        key = item.asname or item.name
                        if (item.name not in NATIVE_MATH or key in names or key in bindings
                                or key == "sys" or key.startswith("__") or key in vars(builtins)
                                or item.asname and not _math_alias(tree, key, False)):
                            return None
                        math_alias |= item.asname is not None
                        bindings[key] = getattr(math, item.name)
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
                        attributes.update(layout[1].keys() - {"__init__"})
                    elif not _fixed_function(node):
                        return None
                    elif pairs := _private_rows(node):
                        builders[name] = pairs
                    names.add(name)
                case _:
                    break
        else:
            return None
        from recompyler._native_driver import (CAPTURE_OUTPUT, ROW_INTRINSICS, SHA256_HEX,
                                               SORTED_COUNTS, TUPLE_INTRINSICS, driver)
        program, cycle = body[pos:], None
        collected = False
        # Keep ordinary loop drivers off the cycle module's import path.
        match program:
            case [*_, ast.For()]:
                candidate = True
            case [*_, ast.Assign(value=ast.List() | ast.Tuple()), ast.Assign(value=ast.List(elts=[])),
                  ast.For(body=[ast.Assign(value=ast.Subscript()), ast.Expr()]), ast.Expr()]:
                candidate = collect
            case _:
                candidate = False
        if candidate:
            from recompyler._native_cycles import lower
            periodic = lower(program, body[:pos], names, has_sys, _input, _literal_number)
            if periodic:
                program, cycle = periodic
                collected = cycle is None
        entry, inputs, wrapper = driver(program, names, has_sys, _input, definitions=body[:pos])
        if entry in records or len(inputs) > 16:
            return None
        # Driver-only rewrites can use the original declaration code. Validate
        # every original statement alongside the synthetic entry in that case.
        # Only changed definitions require separate code generation.
        if wrapper is not None:
            if bindings:
                facts = facts or _PlanFacts(tree)
                if not facts.stores.isdisjoint(bindings):
                    return None
            names.add(entry)
            statements = original.body if reuse else body[:pos]
            tree_for_code = ast.Module(body=[*statements, wrapper], type_ignores=[])
        else:
            tree_for_code = original if reuse else tree
    finally:
        # A rewritten driver can still decline before producing its entry.
        # Keep the original diagnostics even on those early exits.
        if tree is not original and (not reuse or tree_for_code is None):
            _check_scope(original, checked)
    module = compile(tree_for_code, '<native-run>', 'exec', dont_inherit=True, optimize=0)
    if checked is not None and reuse:
        # The reused module contains every original statement, with at
        # most the synthetic entry appended after the complete body.
        checked.add(original)
    # An isolated entry may replace an earlier definition with the same
    # name. The wrapper is always last. Select it before checking its body.
    codes = {code.co_name: code for code in module.co_consts
             if isinstance(code, CodeType) and code.co_name in names}
    if names != codes.keys() or len(inputs) != codes[entry].co_argcount:
        return None
    from recompyler import _stencil_ops as ops
    if ((facts is not None and ast.TemplateStr in facts.kinds)
            or (facts is None and any(isinstance(n, ast.TemplateStr) for n in walk(tree)))):
        attributes.update(("interpolations", "strings", "value", "expression"))
    allowed = names | attributes | bindings.keys() | {
        CAPTURE_OUTPUT, SHA256_HEX, "hash", *SORTED_COUNTS, *TUPLE_INTRINSICS, *ROW_INTRINSICS,
        *ops.ST_NATIVE_ITERATORS, 'bool', 'int', 'len', 'abs', 'str', 'ord', 'object', 'list', 'tuple', 'bytes', 'bytearray',
        *ops.ST_NATIVE_ROW_EDITS, 'reverse',
        'dict', 'set', 'get', 'keys', 'values', 'items', 'add', 'union', 'intersection', 'lower', 'upper', 'isalpha', 'isinstance', 'ValueError', 'hex', 'float', 'fromhex', 'copy',
        *ops._REDUCERS}

    private_names = None
    if facts and ast.Global in facts.kinds:
        # Only the sole entry can observe these bindings, and it is
        # executed exactly once. Never turn state shared by calls into
        # a per-call local.
        if (wrapper is not None or len(body) != 2 or not isinstance(body[0], ast.FunctionDef)
                or body[0].name != entry or any(isinstance(n, ast.Name) and n.id == entry
                                                for n in walk(body[0]))):
            return None
        private_names = {key for n in walk(body[0]) if isinstance(n, ast.Global) for key in n.names}
        if not private_names or any(key.startswith("__") or key in allowed or key in vars(builtins)
                                    for key in private_names):
            return None
        allowed.update(private_names)

    def supported(code, *, comprehensions=False):
        nonlocal facts
        if code.co_exceptiontable:
            # The entry compiler checks PEP 709 cleanup in the driver
            # and inlined functions. User handlers are never implicit.
            facts = facts or _PlanFacts(tree)
            if not comprehensions or facts.handlers:
                return False
        return not (code.co_flags & 0x2AC or code.co_freevars
                    or set(code.co_names) - allowed)

    # Deferring the backend import matters on a cold, one-shot decline.
    # Validate every body first, including methods of closed records.
    import_sites = ()
    if math_alias:
        from recompyler._stencil_frames import bind_imports
        compiled = bind_imports(module)
        if compiled and compiled[0].keys() == bindings.keys() and all(
                compiled[0][name] is obj for name, obj in bindings.items()):
            bindings, import_sites = compiled
    namespace = {'__builtins__': vars(builtins), **bindings}
    for name, code in codes.items():
        if name in records:
            fields, expected = records[name]
            methods = {m.co_name: FunctionType(m, namespace, argdefs=expected[m.co_name] or None)
                       for m in code.co_consts
                       if isinstance(m, CodeType) and m.co_name in expected and supported(m)}
            if methods.keys() != expected.keys():
                return None
            records[name] = fields, methods
        elif supported(code, comprehensions=True):
            namespace[name] = FunctionType(code, namespace)
        else:
            return None
    kinds = tuple(kind for kind, _, _ in inputs)
    entry_plan = None
    # Inputs and the complete namespace have been checked above. A numeric
    # leaf needs no environment, identity guards or container analysis.
    if (not codes[entry].co_names and not records and not import_sites and not private_names
            and not cycle and not (facts and ast.Delete in facts.kinds)):
        entry_plan = ops._StencilPlan(codes[entry])
        if spec := entry_plan.scalar_entry(codes[entry], kinds):
            return _encode_spec(spec, inputs, kinds, cycle)
    from recompyler import _stencil_compile as st
    if records:
        deleted = {n.attr for n in walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Del)}
        for name, (fields, methods) in records.items():
            namespace[name] = st.ClosedRecord(fields, methods, deleted.intersection(fields))
    if (wrapper and not inputs and not pos and facts and ast.Delete in facts.kinds
            and not has_sys and len(names) == 1):
        # Preserve the module's namespace bytecodes, including DELETE_NAME.
        # The synthetic output name cannot occur in source. The original
        # wrapper above has already validated all calls and bindings.
        result = ast.Assign(targets=[ast.Name(id=".result", ctx=ast.Store())],
                            value=wrapper.body[-1].value)
        script = ast.Module(body=[*wrapper.body[:-1], result], type_ignores=[])
        code = compile(ast.fix_missing_locations(script), '<native-run>', 'exec',
                       dont_inherit=True, optimize=0)
        if code.co_exceptiontable:
            return None
        private_names = {n.id for n in walk(script) if isinstance(n, ast.Name)
                         and isinstance(n.ctx, ast.Store)}
        namespace[entry] = FunctionType(code, namespace)
    spec = st.compile_print_entry(namespace[entry], kinds, comprehensions=True, builders=builders,
                                  private_names=private_names, plan=entry_plan)
    if spec is None:
        # A period with many distinct rows can exhaust slots in the
        # unrolled form even though the ordinary loop still fits.
        if collected:
            return _plan_tree(original, validation=validation, collect=False, checked=checked)
        return None
    if import_sites and st._direct_site:
        for site in import_sites:
            st._direct_site(site)
    return _encode_spec(spec, inputs, kinds, cycle)


def _direct_frames(tree, *, closed=False):
    # No host function execution or dynamic import. Only a terminal
    # scalar print with literal inputs can succeed in this path.
    from recompyler._native_tree import plain
    asynchronous = any(isinstance(f, ast.AsyncFunctionDef) for f in tree.body)
    if not asynchronous:
        match tree.body[-1]:
            case ast.Expr(value=ast.Call(func=ast.Name(id="print"), args=[_], keywords=[])):
                pass
            case _:
                return
    for node in tree.body[:-1]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if (not closed and not plain(node)) or node.decorator_list:
                return
        elif isinstance(node, ast.ImportFrom) and node.module == "__future__":
            continue  # prepare() checked this provider before entering
        elif not isinstance(node, ast.ClassDef):
            return
    if not closed and not asynchronous and any(isinstance(n, ast.ExceptHandler) and n.name for n in walk(tree)):
        return
    if closed:
        from recompyler._native_closed_frames import lower
        result = lower(tree)
    else:
        from recompyler._stencil_frames import compile_frames
        code = compile(tree, '<native-run>', 'exec', dont_inherit=True, optimize=0)
        result = compile_frames(code)
    return _encode_frames(result)


def _encode_spec(spec, inputs, kinds, cycle, *, literal=False):
    from recompyler import _stencil_ops as st
    params, count, rows, arrays = spec
    # RET_NONE has no slot side effects. A common suffix can render
    # preserved slot values on this exit, or print the usual None.
    formats = {row[4] for row in rows if row[0] == st.ST_RET_NONE}
    if len(formats) > 1:
        return None
    parts = next(iter(formats), 0)
    if cycle and not parts:
        return None
    # An empty tuple is a captured print with no fields. Integer zero
    # means a true None return. The sink adds the final newline in both cases.
    if parts == ():
        output = bytes([174])
    else:
        output = _output(parts, cycle, literal=literal) if parts else b""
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


def _linked_key(driver, files):
    # Mirrored by rc_graph_key in native_dependencies.h. Preserve every
    # dependency edge in the source hashes, including the package roots.
    names = sorted(files)
    if not 1 <= len(names) <= 16 or any(len(name) > 512 for name in names):
        raise ValueError("native dependency limit")
    manifest = b"RPL1" + b"".join(name.encode("ascii") + b"\0" for name in names)
    digest = sha256(driver + sha256(manifest).digest())
    for name in names:
        digest.update(sha256(files[name]).digest())
    return manifest, digest.digest()


def _parser_warnings():
    # The bundled CPython 3.14 parser checks the current context's _filters
    # before global filters. Its ContextVar token restores the prior state
    # on every exit, without importing the two Python warning modules.
    if (sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14)
            and "warnings" not in sys.modules and not sys.warnoptions
            and not getattr(sys.flags, "context_aware_warnings", True)):
        import _warnings
        from _contextvars import ContextVar
        context = getattr(_warnings, "_warnings_context", None)
        if type(context) is ContextVar and context.get(None) is None:
            class Strict:
                _filters = [("error", None, Warning, None, 0)]
            return context.set(Strict)
    import warnings
    return warnings.catch_warnings(action="error")


def prepare(adapter, script, abi, retain=None, *, fallback=None):
    """Publish only protected, relocatable instructions. Missing plans are fine."""
    if adapter.run_cache_build() is None:
        return
    with open(script, 'rb') as stream:
        source = stream.read(262145)
    if not source or len(source) > 262144:
        return
    files = None
    with _parser_warnings():
        tree = _parse(source)
        facts = _PlanFacts(tree)
        lowered = None
        library_spec = None
        future_frames = None
        closed_future = False
        if not facts.local_imports:
            if facts.library == "__future__":
                from recompyler._native_partitions import normalize
                lowered = normalize(tree, imports=True)
                if lowered is None:
                    from recompyler._native_class_scope import analyze
                    if analyze(tree, future=True):
                        future_frames = tree
                    else:
                        first = int(ast.get_docstring(tree, clean=False) is not None)
                        provider = tree.body[first]
                        if (len(tree.body) >= first + 3 and isinstance(tree.body[first + 1], ast.ClassDef)
                                and isinstance(provider, ast.ImportFrom) and len(provider.names) == 1
                                and provider.names[0].name == "annotations" and not provider.names[0].asname):
                            future_frames = tree
                            closed_future = True
            elif facts.library == "bisect":
                from recompyler._native_sequences import lower
                library_spec = lower(tree)
            elif facts.library == "decimal":
                from recompyler._native_decimal import lower
                library_spec = lower(tree, literal=_literal_number)
            elif facts.library in ('dataclasses', 'enum', 'typing'):
                from recompyler._native_comprehensions import lower
                library_spec = lower(tree)
                if library_spec is not None:
                    facts.library = 'declarations'
            elif facts.library == "hashlib":
                from recompyler._native_buffers import normalize
                lowered = normalize(tree)
            elif facts.library == "collections":
                from recompyler._native_counts import normalize
                lowered = normalize(tree, literal=_literal_number)
        # A structural decline goes through ordinary validation and can
        # be cached. A failed lookup may change on the very next launch.
        if lowered is not None or future_frames is not None or library_spec is not None or facts.local_imports:
            if (os.environ.get('PYTHONNOUSERSITE') != '1' or not sys.flags.no_user_site
                    or os.environ.get('PYTHONPLATLIBDIR')):
                return
        if lowered is not None or future_frames is not None or library_spec is not None:
            from recompyler._native_link import standard_library
            files = standard_library(script, facts.library)
            if not files:
                return
            compile(tree, '<native-run>', 'exec', dont_inherit=True, optimize=0)
            if lowered is not None:
                tree, facts = lowered, None
        elif facts.local_imports:
            if facts.unsupported_import:
                return
            from recompyler._native_link import link
            linked = link(source, script, parsed=tree)
            if linked is None:
                return
            tree, files = linked
            facts = None  # Linking replaced the application and added definitions.
        validation = None
        if (fallback is not None and facts is not None and (facts.unsupported_import or facts.always_fails)
                and script.endswith((".py", ".pyw")) and not sys.gettrace() and not sys.getprofile()):
            from recompyler import _plain_source, _SCRIPT_CACHE_MIN_BYTES
            columns = adapter.script_config()
            if columns is not None and len(source) < _SCRIPT_CACHE_MIN_BYTES and _plain_source(source):
                def validation():
                    # Compile only the original bytes under strict warnings.
                    # Never expose rewritten declarations or synthetic code.
                    code = compile(source, os.path.abspath(script), "exec", dont_inherit=True)
                    fallback.append((source, code, columns, sys.get_int_max_str_digits()))
        try:
            payload = _direct_frames(future_frames, closed=closed_future) if future_frames else None
            if library_spec is not None:
                payload = _encode_spec(library_spec, (), (), None)
            if payload is None and closed_future:
                payload = _closed_script(future_frames, future=True)
            if payload is None and not closed_future:
                if future_frames is not None:
                    from recompyler._native_class_scope import normalize
                    tree, facts = normalize(future_frames, future=True), None
                payload = _plan_program(tree, facts, validation=validation)
        except ValueError:
            # Unsupported driver or argument syntax. Runtime argument
            # values are checked separately by the executable.
            payload = None
    key = sha256(abi + source).digest()
    from recompyler._stencil_cache import _publish_recipe
    root = os.environ.get('RECOMPYLER_LIBRARY_CACHE') or os.path.join(
        os.environ.get('RECOMPYLER_CACHE') or os.environ['LOCALAPPDATA'], 'recompyler', 'typed-run')
    if files:
        if payload is None:
            return
        manifest, graph = _linked_key(key, files)
        # Publish the authenticated executable recipe first. A racing reader
        # of an older index must still validate every file in its own graph.
        if not _publish_recipe(adapter, os.path.join(root, 'native-run', graph.hex()), graph, payload,
                               retain=retain):
            return
        return _publish_recipe(adapter, os.path.join(root, 'native-run', key.hex()), key, manifest,
                               retain=retain)
    # One authenticated byte is distinct from any instruction header.
    # Never persist a runtime guard failure as a source-level decline.
    published = _publish_recipe(adapter, os.path.join(root, 'native-run', key.hex()),
                                key, b"\x00" if payload is None else payload,
                                retain=retain if payload is not None else None)
    return published and payload is not None
