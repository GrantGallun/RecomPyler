"""Reuse verified helper code at IMPORT_NAME, never an initialized module."""
from _thread import get_ident
import _frozen_importlib_external as external
from _frozen_importlib_external import FileFinder, PathFinder, SourceFileLoader
import sys
import warnings


# Match only CPython's ordinary first path entry. Custom loaders, path
# importers, reloads and any meta finders ahead of PathFinder keep control.
_LOADERS = [(suffix, loader) for loader, suffixes in external._get_supported_file_loaders()
            for suffix in suffixes]


def _stock_imports():
    # Tools can patch the standard classes without replacing their instances.
    # Check before each job, including patches installed before session startup.
    for method in (PathFinder.find_spec, FileFinder.find_spec, FileFinder._get_spec,
                   SourceFileLoader.get_code, SourceFileLoader.get_data,
                   SourceFileLoader.source_to_code, SourceFileLoader.exec_module):
        code = getattr(method, "__code__", None)
        if code is None or code.co_filename != "<frozen importlib._bootstrap_external>":
            return False
    return True


class SessionImports:
    def __init__(self, policy):
        self.imports = policy.analysis.imports
        self.sources = policy.analysis.sources
        self.config = policy.guard.reader.config
        self.thread = get_ident()
        self.codes = {}
        self.hits = self.compiled = 0

    def __enter__(self):
        self.hits = self.compiled = 0
        self.meta = None
        if (type(sys.meta_path) is list and self.imports.watch and _stock_imports()
                and not sys.gettrace() and not sys.getprofile() and self.config() is not None):
            for i, finder in enumerate(sys.meta_path):
                if finder is PathFinder:
                    self.meta = sys.meta_path
                    self.meta.insert(i, self)
                    break

    def __exit__(self, *exc):
        if self.meta is not None:
            for i, finder in enumerate(self.meta):
                if finder is self:
                    del self.meta[i]
                    break
            self.meta = None

    def find_spec(self, fullname, path=None, target=None):
        if path is not None or target is not None or fullname not in self.sources:
            return
        directory = self.imports.directory
        if (get_ident() != self.thread or type(sys.path) is not list or not sys.path
                or type(sys.path[0]) is not str or sys.path[0] != directory
                or type(sys.path_importer_cache) is not dict):
            return
        guard, raw = self.sources[fullname]
        watch = guard.watch
        names = self.imports.watch
        if not (watch and names and watch() and names()):
            return
        finder = PathFinder._path_importer_cache(directory)
        if (type(finder) is not FileFinder or type(finder.path) is not str or finder.path != directory
                or finder._loaders != _LOADERS or "find_spec" in vars(finder)
                or "_get_spec" in vars(finder)):
            return
        columns = self.config()
        if columns is None:
            return
        settings = columns, sys.get_int_max_str_digits()
        cached = self.codes.get(fullname)
        if cached is not None and settings != cached[0]:
            return

        loader = SourceFileLoader(fullname, guard.path)
        spec = external.spec_from_file_location(fullname, guard.path, loader=loader)

        def get_code(name):
            # Leave the ordinary loader intact during module execution and
            # on any later explicit get_code call.
            del loader.get_code
            if (name != fullname or not watch() or not names() or sys.gettrace()
                    or sys.getprofile() or (self.config(), sys.get_int_max_str_digits()) != settings):
                return loader.get_code(name)
            if cached is not None:
                self.hits += 1
                return cached[1]
            # Compile the exact analyzed bytes only if this import actually
            # ran. Let the stock loader own all diagnostics and failures.
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("error")
                    code = loader.source_to_code(raw, guard.path)
            except (SyntaxError, Warning):
                self.sources.pop(fullname, None)
                return loader.get_code(name)
            if watch() and names():
                self.codes[fullname] = settings, code
                self.sources[fullname] = guard, None
                self.compiled += 1
            return code

        loader.get_code = get_code
        return spec
