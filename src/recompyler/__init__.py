"""Measured optimization with lazy, cached native delivery."""

__version__ = "0.2.0"
__all__ = ["__version__", "optimize", "enable", "disable"]
_startup = None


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
