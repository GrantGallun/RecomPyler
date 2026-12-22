"""Lift a closed Python driver into the shared stencil function compiler."""
import ast
import builtins

from ._native_tree import application_body, assigned_name, clone, positional_call, walk

# These names cannot occur as identifiers in parsed Python source.
CAPTURE_OUTPUT = ".capture_output"
SHA256_HEX = ".sha256_hex"
SORTED_COUNTS = (".int_counts", ".byte_counts", ".int_pair_counts", ".byte_pair_counts")
TUPLE_PUSH = ".tuple_push"
TUPLE_FINISH = ".tuple_finish"
WIDE_INTEGER = ".wide_integer"
TUPLE_INTRINSICS = (TUPLE_PUSH, TUPLE_FINISH, WIDE_INTEGER)
ROW_PERIOD = ".row_period"
ROW_COPIES = ".row_copies"
ROW_INTRINSICS = (ROW_PERIOD, ROW_COPIES)


class _Inputs(ast.NodeVisitor):
    """Bind argv reads to private parameters. Leave arithmetic in source order."""

    def __init__(self, has_sys, input_fn, definitions, names):
        self.has_sys = has_sys
        self.input_fn = input_fn
        self.functions = {fn.name: fn.args for fn in definitions if isinstance(fn, ast.FunctionDef)}
        self.names = names
        self.params = {}
        self.replacements = {}

    def generic_visit(self, node):
        if isinstance(node, ast.stmt) and not isinstance(node, (
                ast.Assign, ast.AugAssign, ast.Expr, ast.For, ast.While, ast.If,
                ast.Break, ast.Continue, ast.Pass)):
            raise ValueError("observable driver statement")
        if isinstance(node, (ast.NamedExpr, ast.Starred, ast.Yield, ast.YieldFrom, ast.Await)):
            raise ValueError("unsupported driver scope")
        if isinstance(node, ast.arg) and (node.arg in ("sys", "int", "float")
                                          or node.arg.startswith("__") or node.arg in self.names):
            raise ValueError("shadowed driver input")
        super().generic_visit(node)

    def _read(self, node):
        # Only sys.argv reads and checked numeric conversions of those reads
        # qualify. The launcher retries in Python before output on bad inputs,
        # even when a particular control-flow path would skip the conversion.
        key = self.input_fn(node, self.has_sys)
        name = self.params.setdefault(key, f"__rp_arg_{len(self.params)}")
        self.replacements[node] = ast.copy_location(ast.Name(id=name, ctx=ast.Load()), node)

    def visit_Delete(self, node):
        for target in node.targets:
            if (not isinstance(target, ast.Name) or target.id in self.names
                    or target.id in vars(builtins)):
                raise ValueError("observable deletion")
            self.visit(target)

    def visit_Subscript(self, node):
        if isinstance(node.value, ast.Attribute) and node.value.attr == "argv":
            if not isinstance(node.ctx, ast.Load):
                raise ValueError("argv mutation")
            return self._read(node)
        return self.generic_visit(node)

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name):
            name = node.func.id
            if name == "print":
                raise ValueError("intermediate output")
            if name in ("int", "float") and len(node.args) == 1 and not node.keywords:
                arg = node.args[0]
                if (isinstance(arg, ast.Subscript) and isinstance(arg.value, ast.Attribute)
                        and arg.value.attr == "argv"):
                    return self._read(node)
            if node.keywords and name in self.functions:
                call = ast.Call(func=node.func, args=node.args.copy(), keywords=node.keywords)
                if not positional_call(call, self.functions[name]):
                    raise ValueError("unproven keyword order")
                self.replacements[node] = ast.copy_location(call, node)
        return self.generic_visit(node)

    def visit_Name(self, node):
        if node.id == "sys" or node.id.startswith("__"):
            raise ValueError("unbound or observable module name")
        if isinstance(node.ctx, ast.Store) and (node.id in self.names or node.id in vars(builtins)):
            raise ValueError("shadowed module binding")


def _output_sequence(body, lifted):
    """Freeze each unconditional observation after evaluating its arguments."""
    captures, parts = [], []
    for index, stmt in enumerate(body):
        match stmt:
            case ast.Expr(value=ast.Call(func=ast.Name(id="print")) as call):
                pass
            case _:
                lifted.visit(stmt)
                captures.append(stmt)
                continue
        separator, end = " ", "\n"
        for option in call.keywords:
            value = option.value
            if not isinstance(value, ast.Constant) or type(value.value) is not str:
                raise ValueError("dynamic output options")
            if option.arg == "sep":
                separator = value.value
            elif option.arg == "end":
                end = value.value
            else:
                raise ValueError("observable output stream")
        if index == len(body) - 1 and end != "\n":
            raise ValueError("nonstandard terminal newline")
        if len(call.args) > 12:
            raise ValueError("unsupported print arity")
        for arg in call.args:
            lifted.visit(arg)
        # No bytes are published here. A later failed guard restarts the
        # original script with its output and exception order intact.
        name = f".output_{index}"
        capture = ast.Call(func=ast.Name(id=CAPTURE_OUTPUT, ctx=ast.Load()),
                           args=[ast.Constant(value=separator), *call.args], keywords=[])
        captures.append(ast.Assign(targets=[ast.Name(id=name, ctx=ast.Store())], value=capture))
        parts.append(ast.FormattedValue(value=ast.Name(id=name, ctx=ast.Load()), conversion=-1))
        if index < len(body) - 1 and end:
            parts.append(ast.Constant(value=end))
        if len(parts) > 24:
            raise ValueError("output sequence limit")
    return captures, ast.JoinedStr(values=parts)


def driver(body, names, has_sys, input_fn, *, definitions=()):
    """Return a synthetic entry without executing the application or mutating its AST."""
    body = application_body(body)
    # An isolated call can share the driver when each argument simply
    # forwards an initialized module binding into the same local name.
    entry = None
    match body:
        case [*setup, ast.Expr(value=ast.Call(func=ast.Name(id=name), args=args, keywords=[]))] if name in names:
            entry = next((f for f in definitions
                          if isinstance(f, ast.FunctionDef) and f.name == name), None)
            bound = {key for s in setup if (key := assigned_name(s))}
            if (entry is None or len(bound) != len(setup)
                    or any(isinstance(n, ast.Name) and n.id == name
                           for stmt in (*definitions, *setup) for n in walk(stmt))
                    or bound and any(isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                                     and n.id in bound for n in walk(entry))):
                raise ValueError("requires an isolated entry with disjoint locals")
            params = [p.arg for p in (*entry.args.posonlyargs, *entry.args.args)]
            if (len(params) != len(args) or any(not isinstance(a, ast.Name) or a.id != p or p not in bound
                                                for a, p in zip(args, params))):
                raise ValueError("unproven entry arguments")
            start = int(ast.get_docstring(entry, clean=False) is not None)
            body = [*setup, *entry.body[start:]]
    match body:
        case [ast.Import(names=[ast.alias(name="sys", asname=None)]), *rest]:
            body = rest
            has_sys = True
    match body:
        case [ast.Expr(value=ast.Call(func=ast.Name(id="print"), keywords=[], args=[
                ast.Call(func=ast.Name(id=name), args=args, keywords=[])]))] if entry is None and name in names:
            # Preserve the full call depth and avoid a wrapper when the
            # arguments already map one-to-one to wire inputs.
            try:
                return name, [input_fn(arg, has_sys) for arg in args], None
            except ValueError:
                pass
    lifted = _Inputs(has_sys, input_fn, definitions, names)
    match body:
        case [*prefix, ast.Expr(value=ast.Call(func=ast.Name(id="print")) as call)]:
            if call.keywords or len(call.args) != 1 or any(
                    isinstance(s, ast.Expr) and isinstance(s.value, ast.Call)
                    and isinstance(s.value.func, ast.Name) and s.value.func.id == "print" for s in prefix):
                prefix, result = _output_sequence(body, lifted)
            else:
                result = call.args[0]
                for stmt in (*prefix, result):
                    lifted.visit(stmt)
        case _:
            raise ValueError("requires terminal output")
    wrapper = ast.parse("def __rp_entry(): pass").body[0]
    if entry is not None:
        wrapper.name = entry.name
    wrapper.body = clone([*prefix, ast.Return(value=result)], replacements=lifted.replacements)
    wrapper.args.args = [ast.arg(arg=name) for name in lifted.params.values()]
    return wrapper.name, list(lifted.params), ast.fix_missing_locations(wrapper)
