"""Measured optimization with lazy, cached native delivery."""
import os as _os

__version__ = "0.2.0"
__all__ = ["__version__", "optimize", "enable", "disable"]
_startup = None


def _cache_root(directory=None):
    """Common location for foreground manifests and persistent compiler caches."""
    return _os.path.abspath(directory or _os.environ.get("RECOMPYLER_LIBRARY_CACHE") or _os.path.join(
        _os.environ.get("RECOMPYLER_CACHE") or _os.environ["LOCALAPPDATA"], "recompyler", "typed-run"))


def _plain_source(raw):
    # Encoding hooks can execute code. Leave coding declarations and
    # binary inputs to the interpreter on both script reuse paths.
    first = raw.find(b"\n")
    second = raw.find(b"\n", first + 1) if first >= 0 else -1
    return b"\0" not in raw and raw.find(b"coding", 0, second if second >= 0 else len(raw)) < 0


_CodeType = type(_plain_source.__code__)
_reverse_constants = reversed


def _sources(code, *, all_scopes=False, pruned=None):
    """Visit exact code constants in tree order, optionally saving excluded roots."""
    pending = [code]
    while pending:
        current = pending.pop()
        yield current
        # Discovery prunes these subtrees. A watch must check every scope
        # for duplicate keys, even after finding all requested generators.
        for value in _reverse_constants(current.co_consts):
            if type(value) is _CodeType:
                if all_scopes or not value.co_flags & 0x180:
                    pending.append(value)
                elif pruned is not None:
                    pruned.append(value)


_SCRIPT_CACHE_MIN_BYTES = 16 * 1024


def _script_code(filename, size, *, adapter=None, directory=None, raw=None, stats=False):
    # Avoid importing the bytecode cache or its storage layer for short
    # scripts. Reading a sealed record can cost more than parsing these.
    if size < _SCRIPT_CACHE_MIN_BYTES or not filename.endswith((".py", ".pyw")):
        return None
    try:
        if adapter is None:
            from _recompyler_adapter import adapter
        if not hasattr(adapter, "run_code"):
            return None
        from ._script_cache import prepare
        result = prepare(adapter, filename, directory, raw)
    except Exception:
        # Ordinary compilation owns syntax diagnostics and warnings.
        return None
    if result is None:
        return None
    code, reused = result
    if stats:
        import sys
        print("[recompyler] script_cache=" + ("hit" if reused else "miss"), file=sys.stderr)
    return code


class _StartupSession:
    """A native module prefilter defers Python policy until the first match."""

    def __init__(self, directory, modules, program_context, native):
        self.directory = directory
        self.modules = modules
        self.program_context = program_context
        self._session = None
        self.closed = False
        self.report = dict(eligible=0, prepared=0, installed=0, declined=[])
        self.counts = {}
        self.finder = native.module_filter(modules, self._find_spec) if modules else None
        if self.finder is not None:
            import sys
            from _frozen_importlib_external import PathFinder
            index = next((i for i, finder in enumerate(sys.meta_path) if finder is PathFinder), len(sys.meta_path))
            sys.meta_path.insert(index, self.finder)
            try:
                if any(name in sys.modules for name in modules):
                    self._load()
            except BaseException:
                self.close()
                raise

    def selected(self, name):
        return type(name) is str and name in self.modules

    def _load(self):
        if self._session is None and not self.closed:
            import sys
            from .libraries.cache import DecisionCache
            from .libraries.hook import LibrarySession
            context = self.program_context
            if context is None:
                from .libraries.admission import script_context
                try:
                    context = script_context(sys.argv[0], sys.argv[1:])
                except (OSError, ValueError):
                    context = None
            self._session = LibrarySession(self.modules, DecisionCache(self.directory), False,
                                           program_context=context)
            self.report = self._session.report
            for name in self.modules:
                module = sys.modules.get(name)
                if module is not None:
                    self._session.process_module(module)
        return self._session

    def _find_spec(self, fullname, path=None, target=None):
        session = self._load()
        return session.finder.find_spec(fullname, path, target) if session is not None else None

    def process_function(self, function):
        # Factory functions stay original objects; their handles are weakly owned.
        if not self.closed and type(function) is type(enable) and type(function.__module__) is str and function.__module__ in self.modules:
            return self._load().process_function(function)
        return function

    def process_module(self, module):
        import sys
        if not self.closed and self.modules and type(module) is type(sys) and type(vars(module).get('__name__')) is str and vars(module)['__name__'] in self.modules:
            self._load().process_module(module)

    def hotness(self, function):
        return 0

    def installation_snapshot(self):
        return self._session.installation_snapshot() if self._session is not None else (0, [])

    def close(self):
        if self.closed:
            return
        self.closed = True
        if self.finder is not None:
            import sys
            if self.finder in sys.meta_path:
                sys.meta_path.remove(self.finder)
        if self._session is not None:
            self._session.close()


def enable(*, packages=(), cache_dir=None, cache=None, profile=False, program_context=None):
    """Load approved cached entries; an empty index loads no Python policy."""
    global _startup
    if _startup is not None and not _startup.closed:
        return _startup
    import sys
    hook = sys.modules.get('recompyler.libraries.hook')
    if hook is not None and hook._active is not None and not hook._active.closed:
        _startup = hook._active
        return _startup
    if cache is not None or profile:
        from .libraries.hook import enable as delivery_enable
        _startup = delivery_enable(packages=packages, cache_dir=cache_dir, cache=cache,
                                   profile=profile, program_context=program_context)
        return _startup
    import os
    directory = os.fspath(cache_dir) if cache_dir is not None else (
        os.environ.get('RECOMPYLER_LIBRARY_CACHE') or
        os.path.join(os.environ.get('RECOMPYLER_CACHE', '.recompyler-cache'), 'libraries'))
    try:
        from . import _rploader
    except ImportError:
        _startup = _StartupSession(directory, (), program_context, None)
        return _startup
    modules = _rploader.approved_modules(os.path.join(directory, 'approved.rpi'))
    if isinstance(packages, str):
        packages = (packages,)
    if packages:
        modules = tuple(name for name in modules if any(name == p or name.startswith(p+'.') for p in packages))
    _startup = _StartupSession(directory, modules, program_context, _rploader)
    return _startup


def disable():
    """Release this session's entries and import filter."""
    global _startup
    if _startup is not None:
        _startup.close()
        _startup = None
    import sys
    hook = sys.modules.get('recompyler.libraries.hook')
    if hook is not None:
        hook.disable()


def __getattr__(name):
    if name == "optimize":
        from ._optimize import optimize
        return optimize
    raise AttributeError(f"module 'recompyler' has no attribute {name!r}")
