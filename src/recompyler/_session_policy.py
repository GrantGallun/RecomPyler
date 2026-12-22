"""Conservative session routing for trusted scripts. No script code runs during analysis."""
import ast
from importlib.machinery import (FileFinder, SourceFileLoader, ExtensionFileLoader,
                                 SourcelessFileLoader, EXTENSION_SUFFIXES)
import os
import sys


_BUILTINS = set("abs all any bool bytes divmod enumerate float int len list max min print range "
                "reversed round sorted str sum tuple zip".split())
_MODULES = {
    "sys": {"stdout", "stderr"},
    "time": {"perf_counter", "perf_counter_ns", "monotonic", "monotonic_ns"},
    "math": set("ceil cos exp fabs floor fsum hypot isfinite log pi sin sqrt tanh trunc".split()),
    "numpy": set("abs absolute add arange array asarray ceil clip concatenate cos divide exp fabs "
                 "float32 float64 floor full int32 int64 linspace maximum mean minimum multiply "
                 "negative ones reciprocal reshape rint sin sqrt square subtract sum tanh true_divide "
                 "trunc where zeros".split()),
    # Importing atexit alone is inert. Accessing its functions requires a child.
    "atexit": set(),
}
_VALUE_ATTRS = set("shape size ndim dtype reshape tobytes hex sum mean min max copy astype".split())
_DYNAMIC = set("eval exec compile open vars dir getattr setattr delattr globals locals input "
               "breakpoint help memoryview type object super exit quit".split())
_SIMPLE = (ast.Expr, ast.Assign, ast.AugAssign, ast.For, ast.While, ast.If, ast.Return,
           ast.Pass, ast.Break, ast.Continue, ast.Assert, ast.BinOp, ast.UnaryOp, ast.BoolOp,
           ast.Compare, ast.IfExp, ast.Constant, ast.List, ast.Tuple, ast.Dict, ast.Slice,
           ast.JoinedStr, ast.FormattedValue, ast.ListComp, ast.keyword, ast.operator, ast.boolop,
           ast.unaryop, ast.cmpop, ast.expr_context)


def _guard(test, modules):
    """Specialize only direct comparisons of an unchanged argv entry to a literal."""
    if not (isinstance(test, ast.Compare) and len(test.ops) == 1
            and isinstance(test.ops[0], (ast.Eq, ast.NotEq))
            and isinstance(test.comparators[0], ast.Constant)
            and type(test.comparators[0].value) is str):
        return
    left = test.left
    if (isinstance(left, ast.Subscript) and isinstance(left.slice, ast.Constant)
            and type(left.slice.value) is int and left.slice.value > 0
            and isinstance(left.value, ast.Attribute) and left.value.attr == "argv"
            and isinstance(left.value.value, ast.Name)
            and modules.get(left.value.value.id) == "sys"):
        return left.slice.value - 1, test.comparators[0].value, isinstance(test.ops[0], ast.Eq)


class _Effects(ast.NodeVisitor):
    """Record reasons to isolate, together with any direct top-level argv guard."""

    def __init__(self, tree, directory, helper=False):
        self.modules = {}
        self.functions = set()
        self.helpers = {}
        self.conditional = {}
        self.directory = directory
        self.helper = helper
        self.risks = []
        self.guard = None
        for statement in tree.body:
            if isinstance(statement, ast.Import):
                for alias in statement.names:
                    self._import(alias)
            elif isinstance(statement, ast.ImportFrom) and not statement.level and statement.module in ("math", "time"):
                for alias in statement.names:
                    if (alias.name not in _MODULES[statement.module] or (alias.asname or alias.name) in self.modules
                            or (statement.module not in sys.builtin_module_names
                                and _nearby(self.directory, statement.module))):
                        self.risk("unknown-import")
                    self.functions.add(alias.asname or alias.name)
            elif isinstance(statement, ast.If) and not helper and (guard := _guard(statement.test, self.modules)):
                index, literal, equal = guard
                for body, flag in ((statement.body, equal), (statement.orelse, not equal)):
                    self.guard = index, literal, flag
                    for item in body:
                        if isinstance(item, ast.Import):
                            for alias in item.names:
                                self._import(alias)
                        else:
                            self.visit(item)
                self.guard = None
            else:
                self.visit(statement)

    def risk(self, reason):
        self.risks.append((self.guard, reason))

    def _import(self, alias):
        name = alias.name
        binding = alias.asname or name
        if binding in self.modules or "." in name:
            self.risk("complex-import")
            return
        self.modules[binding] = name
        if self.guard is not None:
            self.conditional[binding] = self.guard
        if name in _MODULES:
            if name not in sys.builtin_module_names and _nearby(self.directory, name):
                self.risk("shadowed-import")
            return
        if self.helper or name in sys.modules or name in sys.stdlib_module_names or sys.flags.safe_path:
            self.risk("unknown-import")
            return
        spec = _nearby(self.directory, name)
        if (spec is None or spec.submodule_search_locations is not None
                or type(spec.loader) is not SourceFileLoader or os.path.islink(spec.origin)):
            self.risk("unknown-import")
            return
        try:
            path = spec.origin
            stamp = _stamp(path)
            with open(path, "rb") as f:
                module = _Effects(ast.parse(f.read(), filename=path), self.directory, helper=True)
        except (OSError, SyntaxError, ValueError, RecursionError):
            self.risk("unreadable-helper")
            return
        if module.risks:
            self.risk("helper-" + module.risks[0][1])
        self.helpers[binding] = (name, path, stamp)

    def generic_visit(self, node):
        if isinstance(node, _SIMPLE):
            super().generic_visit(node)
        else:
            self.risk("unsupported-" + type(node).__name__)

    def visit_FunctionDef(self, node):
        if (node.decorator_list or node.returns or getattr(node, "type_params", ()) or node.name in self.modules
                or node.args.vararg or node.args.kwarg):
            self.risk("complex-function")
            return
        self.functions.add(node.name)
        for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
            if arg.annotation or arg.arg in self.modules:
                self.risk("complex-argument")
        for item in node.args.defaults + node.args.kw_defaults + node.body:
            if item is not None:
                self.visit(item)

    def visit_Name(self, node):
        if (node.id in self.modules or node.id in _DYNAMIC
                or node.id.startswith("__") and node.id not in ("__name__", "__file__")):
            self.risk("module-alias")

    def visit_comprehension(self, node):
        if node.is_async:
            self.risk("async-iteration")
        else:
            super().generic_visit(node)

    def visit_Subscript(self, node):
        if not isinstance(node.ctx, ast.Load):
            self.risk("item-write")
            return
        value = node.value
        if not (isinstance(value, ast.Attribute) and value.attr == "argv"
                and isinstance(value.value, ast.Name) and self.modules.get(value.value.id) == "sys"):
            self.visit(value)
        self.visit(node.slice)

    def visit_Attribute(self, node):
        base = node.value
        if isinstance(base, ast.Name) and base.id in self.modules:
            module = self.modules[base.id]
            if base.id in self.conditional and self.conditional[base.id] != self.guard:
                self.risk("conditional-binding")
                return
            if base.id in self.helpers and not node.attr.startswith("_"):
                return
            if isinstance(node.ctx, ast.Load) and node.attr in _MODULES.get(module, ()):
                return
            self.risk("module-attribute")
        elif isinstance(node.ctx, ast.Load) and node.attr in _VALUE_ATTRS | {"buffer", "write", "flush"}:
            self.visit(base)
        else:
            self.risk("unknown-attribute")

    def visit_Call(self, node):
        if isinstance(node.func, ast.Name):
            if node.func.id not in _BUILTINS and node.func.id not in self.functions:
                self.risk("unknown-call")
        elif isinstance(node.func, ast.Attribute):
            self.visit(node.func)
        else:
            self.risk("dynamic-call")
        for item in node.args + node.keywords:
            self.visit(item)


def _nearby(directory, name):
    return FileFinder(directory, (ExtensionFileLoader, EXTENSION_SUFFIXES),
                      (SourceFileLoader, [".py"]), (SourcelessFileLoader, [".pyc"])).find_spec(name)


def _stamp(path):
    stat = os.stat(path)
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def _marker(filename):
    """Use the cache root so a detached compiler can still be publishing."""
    try:
        from _recompyler_adapter import adapter
        from _recompyler_run import _run_directory
        directory = _run_directory(adapter, filename, None)
        if directory and os.path.isdir(directory):
            return os.path.join(directory, "session-choice-v2")
    except (ImportError, AttributeError, OSError, ValueError, KeyError):
        pass


def _key(source_digest, argv):
    from _recompyler_run import _tune_marker
    return _tune_marker("", (source_digest, *argv))


def _read_hint(path):
    try:
        with open(path, "rb") as stream:
            key, a, b = stream.read(256).decode("ascii").split()
        local, child = float(a), float(b)
        if 100 <= local < 3_600_000 and 0 < child < 0.85 * local:
            return key, local, child
    except (OSError, ValueError):
        pass


def _write_hint(path, record):
    from tempfile import NamedTemporaryFile
    tmp = None
    try:
        with NamedTemporaryFile(dir=os.path.dirname(path), delete=False) as f:
            tmp = f.name
            f.write(record.encode("ascii"))
        os.replace(tmp, path)
        tmp = None
    except OSError:
        pass
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


class SessionPolicy:
    """Safety decisions precede timing. Measurements can only increase isolation."""

    def __init__(self, source, filename, *, learn=True, persist=False, arrays=False):
        self.history = {}
        self.filename = filename
        self.stamp = _stamp(filename)
        tree = ast.parse(source, filename=filename)
        try:
            self.analysis = _Effects(tree, os.path.dirname(filename))
        except (RecursionError, OSError, ValueError):
            self.analysis = _Effects(ast.Module(body=[], type_ignores=[]), os.path.dirname(filename))
            self.analysis.risk("unsupported-analysis")
        # Only a loop inside a function can take the ordinary runner's
        # function-level native path. Never trial a child for a plain array loop.
        self.learn = learn and any(isinstance(f, ast.FunctionDef)
                                   and any(isinstance(n, (ast.For, ast.While)) for n in ast.walk(f))
                                   for f in tree.body)
        self.hint = self.restored = self.digest = None
        if (persist and self.learn and not self.analysis.risks and not self.analysis.helpers
                and os.environ.get("RECOMPYLER_JIT") not in ("0", "1")):
            from _sha2 import sha256
            self.digest = (sha256(source).hexdigest(), self.stamp, arrays, sys.flags.optimize,
                           os.environ.get("RECOMPYLER_ARRAY_SIMD"), os.environ.get("RECOMPYLER_IMPORT_PACK"))
            path = _marker(filename)
            if path:
                self.hint = _read_hint(path)

    def choose(self, argv):
        try:
            if _stamp(self.filename) != self.stamp:
                return "process", "changed-script"
        except OSError:
            return "process", "missing-script"
        for guard, reason in self.analysis.risks:
            if guard is not None:
                index, literal, equal = guard
                if index >= len(argv):
                    return "process", "missing-argument"
                if (argv[index] == literal) != equal:
                    continue
            return "process", reason
        local = False
        for binding, (name, path, stamp) in self.analysis.helpers.items():
            if binding in self.analysis.conditional:
                index, literal, equal = self.analysis.conditional[binding]
                if index >= len(argv):
                    return "process", "missing-argument"
                if (argv[index] == literal) != equal:
                    continue
            try:
                if name in sys.modules or _stamp(path) != stamp:
                    return "process", "changed-helper"
            except OSError:
                return "process", "missing-helper"
            local = True
        return self._timed_choice(argv, local)

    def _timed_choice(self, argv, reset):
        route, reason = ("local", "project-import") if reset else ("shared", "simple-script")
        samples = self.history.get(tuple(argv)) if self.learn else None
        if samples is None and self.hint and self.hint[0] == _key(self.digest, argv):
            _, a, b = self.hint
            self.restored = tuple(argv)
            self.hint = None
            self._reserve(self.restored)
            self.history[self.restored] = samples = ([a] * 3, [b] * 3)
        if samples is not None:
            local, child = samples
            if len(local) >= 3 and min(local[-2:]) >= 100:
                if len(child) < 3:
                    return "process", "timing-trial"
                if sorted(child[-3:])[1] < 0.85 * min(local[-2:]):
                    return "process", "cached-faster" if tuple(argv) == self.restored else "measured-faster"
        return route, reason

    def _reserve(self, key):
        if key not in self.history and len(self.history) >= 128:
            del self.history[next(iter(self.history))]

    def observe(self, argv, state, elapsed_ms):
        if not self.learn or len(argv) > 64 or sum(map(len, argv)) > 2048:
            return
        key = tuple(argv)
        self._reserve(key)
        bucket = self.history.setdefault(key, ([], []))[int(state == "process")]
        bucket.append(elapsed_ms)
        del bucket[:-3]

    def save(self):
        # One bounded entry per script cache. Never store plaintext arguments.
        if self.digest is None or not any(len(b) == 3 for _, b in self.history.values()):
            return
        path = _marker(self.filename)
        if not path:
            return
        for key, (local, child) in reversed(self.history.items()):
            if len(local) == len(child) == 3:
                a, b = min(local[-2:]), sorted(child)[1]
                if a >= 100 and 0 < b < 0.85 * a:
                    _write_hint(path, f"{_key(self.digest, key)} {a} {b}")
                    return
        if self.restored is not None:
            previous = _read_hint(path)
            if previous and previous[0] == _key(self.digest, self.restored):
                _write_hint(path, "")
