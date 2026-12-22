"""Link local, declaration-only helpers without importing or executing them."""
import _imp
import ast
import builtins
from _frozen_importlib import BuiltinImporter, FrozenImporter
from _frozen_importlib_external import FileFinder, PathFinder
import os
import stat
import sys
from zipimport import zipimporter

from ._native_tree import (application_body, assigned_name, direct_import, fixed, outer_nodes, positional_call,
                           unary_callback, walk)


class _Decline(ValueError):
    pass


_PREFIX = "_rp_link_"


def _check(ok):
    if not ok:
        raise _Decline


def _identifier(name):
    _check(name.isascii() and name.isidentifier() and not name.startswith(("__", _PREFIX)))
    return name


def _ordinary(path, directory):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    _check(not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    _check((stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode))
    return True


def _source(directory, stem):
    """Accept an exact source winner only. The worker repeats these checks."""
    for suffix in _imp.extension_suffixes():
        _check(not _ordinary(os.path.join(directory, stem + suffix), False))
    cache = os.path.join(directory, "__pycache__")
    if _ordinary(cache, True):
        tag = sys.implementation.cache_tag
        _check(not _ordinary(os.path.join(cache, f"{stem}.{tag}.pyc"), False))
    name = stem + ".py"
    path = os.path.join(directory, name)
    _check(name in os.listdir(directory) and _ordinary(path, False))
    with open(path, "rb") as stream:
        data = stream.read(262145)
    _check(len(data) <= 262144)
    return data


def _body(source, *, application=False, private=None, parsed=None):
    # Do not trigger a codec lookup while inspecting a dependency. The
    # default UTF-8 decoder also accepts a source file with a UTF-8 BOM.
    source = source.decode("utf-8-sig")
    for line in source.splitlines()[:2]:
        if line.lstrip().startswith("#") and "coding" in line:
            raise _Decline
    tree = ast.parse(source) if parsed is None else parsed
    # Parsing alone does not catch duplicate arguments or invalid scope.
    compile(tree, "<native-link>", "exec", dont_inherit=True, optimize=0)
    if (application or private is not None) and any(isinstance(n, ast.Try) for n in walk(tree)):
        from ._native_cleanup import normalize
        tree = normalize(tree) or tree
    if (application or private is not None) and any(
            isinstance(n, ast.FunctionDef) for fn in tree.body
            if isinstance(fn, ast.FunctionDef) for n in fn.body):
        from ._native_closures import normalize
        # Only the entry point sees every call to a locally defined factory.
        # Lifted functions in helpers are internal, never module attributes.
        public = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        tree = normalize(tree, factories=application) or tree
        if private is not None:
            private.update(n.name for n in tree.body if isinstance(n, ast.FunctionDef)
                           and n.name not in public)
    if application and any(isinstance(n, ast.ClassDef) for n in tree.body):
        from ._native_methods import normalize
        tree = normalize(tree) or tree
    if ast.get_docstring(tree, clean=False) is not None:
        tree.body.pop(0)
    return tree.body


class _References(ast.NodeTransformer):
    """Resolve direct calls, closed callbacks and scalar reads."""

    def __init__(self, signatures):
        self.signatures = signatures
        self.names = set()
        self.paths = {}

    def bind(self, name):
        _identifier(name)
        _check(name not in self.names and name not in vars(builtins) and name != "sys")
        self.names.add(name)

    def target(self, node):
        path = []
        while isinstance(node, ast.Attribute):
            _check(isinstance(node.ctx, ast.Load))
            path.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name) and node.id in self.names:
            key = (node.id, *reversed(path))
            _check(key in self.paths)
            return self.paths[key]

    def visit_Call(self, node):
        target = self.target(node.func)
        if target is None:
            # The ordinary compiler still proves the callback signature,
            # body and single consumer. Don't expose a function to an
            # arbitrary call, including a local hiding either builtin.
            if (arg := unary_callback(node)) and node.func.id not in self.locals:
                callback = self.target(arg)
                if type(callback) is str:
                    node.args[0] = ast.copy_location(ast.Name(id=callback, ctx=ast.Load()), node.args[0])
            return self.generic_visit(node)
        _check(type(target) is str)
        if node.keywords and fixed(self.signatures[target]):
            _check(positional_call(node, self.signatures[target]))
        node.func = ast.copy_location(ast.Name(id=target, ctx=ast.Load()), node.func)
        node.args = [self.visit(a) for a in node.args]
        node.keywords = [self.visit(k) for k in node.keywords]
        return node

    def visit_Name(self, node):
        value = self.target(node)
        if value is None:
            return self.generic_visit(node)
        _check(isinstance(node.ctx, ast.Load) and type(value) in (int, float))
        return ast.copy_location(ast.Constant(value=value), node)

    visit_Attribute = visit_Name

    def rewrite(self, stmt, *, helper):
        # A module alias must never refer to a local, even in a nested scope.
        # Prevent an unbound helper global from finding a caller's definition.
        locals_ = self.locals = set()
        loads = set()
        protected = self.names | vars(builtins).keys() | {"sys"}
        for node in outer_nodes(stmt, protected, ("__", _PREFIX)):
            if isinstance(node, ast.Name):
                _check(not node.id.startswith(_PREFIX))
                if isinstance(node.ctx, ast.Load):
                    loads.add(node.id)
                else:
                    locals_.add(node.id)
            elif isinstance(node, ast.arg):
                locals_.add(node.arg)
            elif isinstance(node, ast.FunctionDef):
                _check(node is stmt and not (node.decorator_list or node.type_params))
                if not fixed(node.args):
                    # Defaults run at definition time. Check the original
                    # syntax before resolving module names to constants or
                    # functions that might not yet have been bound.
                    from ._native_bindings import _eligible
                    _check(_eligible(node))
            elif isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.Global,
                                   ast.Nonlocal, ast.Delete, ast.NamedExpr, ast.AsyncFunctionDef,
                                   ast.Try, ast.TryStar, ast.Match, ast.With)):
                raise _Decline
        _check(not locals_ & self.names and not any(k.startswith(_PREFIX) for k in locals_))
        if helper:
            _check(loads <= locals_ | self.names | vars(builtins).keys())
            _check(not any(name.startswith("__") for name in loads - locals_))
        elif not isinstance(stmt, ast.FunctionDef):
            _check(not (locals_ & (vars(builtins).keys() | {"sys", "__name__"})))
        return self.visit(stmt)


class _Linker:
    def __init__(self, root):
        self.root = root
        self.files = {}
        self.exports = {}
        self.packages = set()
        self.definitions = []
        self.signatures = {}
        self.next_symbol = 0

    def read(self, parent, stem):
        relative = "/".join((*parent, stem + ".py"))
        if relative not in self.files:
            _check(len(self.files) < 16 and len(relative) <= 512)
            self.files[relative] = _source(os.path.join(self.root, *parent), stem)
            _check(sum(map(len, self.files.values())) <= 1 << 20)
        return self.files[relative]

    def package(self, path):
        """Accept only explicit relative re-exports from direct children."""
        self.packages.add(path)
        fields = {}
        for node in _body(self.read(path, "__init__")):
            _check(isinstance(node, ast.ImportFrom) and node.level == 1 and node.module)
            source = self.module((*path, _identifier(node.module)))
            for alias in node.names:
                name = _identifier(alias.asname or alias.name)
                _check(name not in fields and _identifier(alias.name) in source)
                fields[name] = source[alias.name]
        # importlib sets a package attribute when a child is loaded. Reject
        # collisions independently of import order, including indirect loads.
        _check(not any((*path, name) in self.exports for name in fields))
        return fields

    def module(self, path):
        _check(0 < len(path) <= 16 and path[0] not in sys.stdlib_module_names and path[0] not in sys.modules)
        part = _identifier(path[-1])
        parent = path[:-1]
        if parent:
            # Initialize packages first. An initializer may itself load this
            # child, but its unfinished fields must never be read as exports.
            if parent not in self.packages:
                self.module(parent)
            _check(parent in self.packages and part not in (self.exports[parent] or {}))
        if path in self.exports:
            _check(self.exports[path] is not None)  # cycle
            return self.exports[path]
        fullname = ".".join(path)
        _check(fullname not in sys.modules and not _imp.is_frozen(fullname))
        directory = os.path.join(self.root, *parent)
        if directory in sys.path_importer_cache:
            _check(type(sys.path_importer_cache[directory]) is FileFinder)
        self.exports[path] = None
        if _ordinary(os.path.join(directory, part), True):
            _check(part in os.listdir(directory))
            self.exports[path] = self.package(path)
            return self.exports[path]
        private = set()
        body = _body(self.read(parent, part), private=private)
        scope = _References(self.signatures)
        functions = []
        for node in body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                self.include(scope, node, path[:-1])
            elif isinstance(node, ast.FunctionDef):
                scope.bind(node.name)
                target = f"{_PREFIX}{self.next_symbol}"
                self.next_symbol += 1
                self.signatures[target] = node.args
                scope.paths[node.name,] = target
                functions.append((node, target))
            elif name := assigned_name(node):
                scope.bind(name)
                value = ast.literal_eval(node.value)
                _check(type(value) in (int, float))
                scope.paths[name,] = value
            else:
                raise _Decline
        for fn, name in functions:
            fn.name = name
            self.definitions.append(scope.rewrite(fn, helper=True))
        result = {key[0]: value for key, value in scope.paths.items()
                  if len(key) == 1 and key[0] not in private}
        _check(result)
        self.exports[path] = result
        return result

    def include(self, scope, node, package):
        if isinstance(node, ast.Import):
            for alias in node.names:
                path = tuple(alias.name.split("."))
                name = alias.asname or path[0]
                scope.bind(name)
                prefix = (name,) if alias.asname else path
                for field, value in self.module(path).items():
                    scope.paths[(*prefix, field)] = value
            return
        _check(node.level <= len(package))
        path = package[:len(package) + 1 - node.level] if node.level else ()
        if node.module:
            path += tuple(node.module.split("."))
        fields = self.module(path)
        for alias in node.names:
            _identifier(alias.name)
            name = alias.asname or alias.name
            scope.bind(name)
            if alias.name in fields:
                scope.paths[name,] = fields[alias.name]
            else:  # from package import submodule
                _check(path in self.packages)
                for field, value in self.module((*path, alias.name)).items():
                    scope.paths[name, field] = value

    def application(self, source, parsed=None):
        scope = _References(self.signatures)
        remaining = []
        prefix = True
        reserved = set()
        nodes = application_body(_body(source, application=True, parsed=parsed))
        for node in nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                _check(prefix)
                if direct_import(node):
                    for item in node.names:
                        _check(not item.asname and item.name not in vars(builtins))
                        reserved.add(_identifier(item.name))
                else:
                    self.include(scope, node, ())
                    continue
            elif isinstance(node, ast.FunctionDef):
                _check(node.name not in vars(builtins) and node.name != "sys")
                reserved.add(_identifier(node.name))
            else:
                prefix = False
            remaining.append(node)
        _check(self.files and not scope.names & reserved)
        body = [node if isinstance(node, (ast.Import, ast.ImportFrom)) else scope.rewrite(node, helper=False)
                for node in remaining]
        tree = ast.Module(body=self.definitions + body, type_ignores=[])
        # A re-exported function may have callers under several module
        # aliases. Bind all of them together only after resolving every call.
        if any(isinstance(n, ast.FunctionDef) and not fixed(n.args) for n in tree.body):
            from ._native_bindings import normalize
            tree = normalize(tree)
            _check(tree is not None and not any(
                isinstance(n, ast.FunctionDef) and not fixed(n.args) for n in tree.body))
        return tree, self.files


def _import_root(script):
    _check(not sys.flags.safe_path and not sys.pycache_prefix and not sys.flags.optimize)
    _check(not os.environ.get("PYTHONCASEOK"))
    _check(len(sys.meta_path) >= 3 and sys.meta_path[0] is BuiltinImporter
           and sys.meta_path[1] is FrozenImporter and sys.meta_path[2] is PathFinder)
    _check(len(sys.path_hooks) >= 2 and sys.path_hooks[0] is zipimporter)
    hook = sys.path_hooks[1]
    _check(type(hook) is type(link) and hook.__code__.co_filename == "<frozen importlib._bootstrap_external>"
           and hook.__qualname__ == "FileFinder.path_hook.<locals>.path_hook_for_FileFinder")
    root = os.path.dirname(os.path.abspath(script))
    _check(_ordinary(root, True) and _ordinary(script, False))
    return root


def standard_library(script, library):
    """Guard all non-builtin imports reached by an isolated observation."""
    try:
        root = _import_root(script)
        if library in ("collections", "__future__", "decimal"):
            _check(_imp.is_frozen("_collections_abc"))
            required = ("itertools", "_collections", "_weakref", "_operator", "_thread")
            modules = ("collections", "keyword", "operator", "reprlib")
            if library == "decimal":
                _check(_imp.is_frozen("abc") and "collections.abc" not in sys.modules)
                modules += ("decimal", "_decimal", "numbers")
            if library == "__future__":
                # In 3.14 collections installs the frozen ABC module under
                # collections.abc. Guard the annotation import as well.
                _check("collections.abc" not in sys.modules)
                modules += ("__future__",)
        elif library == "bisect":
            required = ("_bisect",)
            modules = ("bisect",)
        elif library == "declarations":
            from ._native_declarations import PROVIDER_FILES
            required = ('_collections', '_functools', '_operator', 'itertools', '_sre',
                        '_typing', '_ast', '_opcode', '_types', '_tokenize', '_weakref')
            _check(all(_imp.is_frozen(name) for name in ('_collections_abc', 'io', 'abc',
                                                        'importlib.machinery')))
            modules = sorted({name.partition('/')[0] for name in PROVIDER_FILES})
            _check('collections.abc' not in sys.modules)
        elif library == "hashlib":
            required = ("_sha1", "_sha2", "_sha3", "_md5", "_blake2")
            modules = ("hashlib", "_hashlib")
        else:
            return None
        _check(all(name in sys.builtin_module_names for name in required))
        paths = sys.path[1:]  # The application will replace the first entry.
        for name in modules:
            _check(name not in sys.modules and name not in sys.builtin_module_names and not _imp.is_frozen(name))
            for suffix in ("", ".py", ".pyc", *_imp.extension_suffixes()):
                _check(not _ordinary(os.path.join(root, name + suffix), not suffix))
            spec = PathFinder.find_spec(name, paths)
            if name == "_hashlib":
                # Even a failing optional import could execute user code.
                if spec is None:
                    continue
                expected = os.path.join(sys.base_prefix, "DLLs", "_hashlib.pyd")
            elif name == "_decimal":
                expected = os.path.join(sys.base_prefix, "DLLs", "_decimal.pyd")
            elif name in ("collections", "re", "importlib"):
                expected = os.path.join(sys.base_prefix, "Lib", name, "__init__.py")
            else:
                expected = os.path.join(sys.base_prefix, "Lib", name + ".py")
            _check(spec is not None and spec.origin == expected and _ordinary(expected, False))
        if library in ('declarations', 'bisect'):
            return {'!+' + '.'.join(modules): b''}
        return {"!" + library: b""}
    except (OSError, ValueError, ImportError, TypeError):
        return None


def link(source, script, *, parsed=None):
    """Return a closed candidate AST and the exact files needed to validate it."""
    try:
        return _Linker(_import_root(script)).application(source, parsed)
    except (OSError, ValueError, SyntaxError, TypeError, RecursionError, Warning):
        return None
