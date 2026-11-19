"""Run a workload with optional typed-tier collection or cached execution.

Usage: python launch_typed_cache.py MODE SCRIPT [MODULES] [CACHE]
MODULES is a comma-separated list of importable target modules. Train records
what runs, then publishes a cache from live feedback. Warm installs trained
packs as the script imports those modules. Prepare creates offline packs for
explicit use with the legacy loader API.
"""
import sys
from time import perf_counter_ns

started = perf_counter_ns()

from _frozen_importlib_external import PathFinder, SourceFileLoader, SourcelessFileLoader
import importlib
import os
import runpy


class _WarmModuleLoader:
    def __init__(self, original, session):
        self.original = original
        self.session = session

    def __getattr__(self, name):
        return getattr(self.original, name)

    def create_module(self, spec):
        spec.loader = self.original
        try:
            return self.original.create_module(spec)
        finally:
            spec.loader = self

    def exec_module(self, module):
        module.__loader__ = module.__spec__.loader = self.original
        self.original.exec_module(module)
        self.session.register(module)


class _WarmImports:
    def __init__(self, names, directory):
        self.names = frozenset(names)
        self.directory = directory
        self.sessions = []
        self.loader_import_ns = self.setup_ns = 0

    def __enter__(self):
        start = perf_counter_ns()
        if self.names and PathFinder in sys.meta_path:
            sys.meta_path.insert(sys.meta_path.index(PathFinder), self)
        self.setup_ns += perf_counter_ns() - start
        try:
            for name in self.names:
                module = sys.modules.get(name)
                if type(module) is type(sys):
                    self.register(module)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        if self in sys.meta_path:
            sys.meta_path.remove(self)
        for session in reversed(self.sessions):
            session.close()

    def find_spec(self, fullname, path=None, target=None):
        if fullname in self.names:
            spec = PathFinder.find_spec(fullname, path, target)
            if spec is not None and type(spec.loader) in (SourceFileLoader, SourcelessFileLoader):
                spec.loader = _WarmModuleLoader(spec.loader, self)
                return spec
        return None

    def register(self, module):
        start = perf_counter_ns()
        from recompyler.ir.typed_loader import install_module
        after_import = perf_counter_ns()
        self.loader_import_ns += after_import - start
        self.sessions.append(install_module(module, self.directory, trained_only=True))
        self.setup_ns += perf_counter_ns() - after_import


def run_script(script):
    try:
        runpy.run_path(script, run_name='__main__')
    except SystemExit as error:
        # A script that exits successfully still completed its training run.
        code = error.code
        if code is not None and (type(code) not in (int, bool) or code != 0):
            raise


def main():
    mode, script = sys.argv[1:3]
    names = sys.argv[3].split(',') if len(sys.argv) > 3 and sys.argv[3] else []
    directory = os.path.abspath(sys.argv[4]) if len(sys.argv) > 4 else None
    if mode not in ('plain', 'typed', 'prepare', 'train', 'warm'):
        raise ValueError(f'unknown mode {mode!r}')
    if mode in ('prepare', 'train', 'warm') and directory is None:
        raise ValueError(f'{mode} requires a cache directory')
    sys.argv = [script]
    if os.path.isfile(script):
        sys.path[0] = os.path.dirname(os.path.abspath(script))

    loader_import_start = perf_counter_ns()
    if mode == 'train':
        from recompyler.ir.typed_cache import TrainingRun
    elif mode in ('typed', 'prepare'):
        from recompyler.ir import typed
        from recompyler.ir.typed_cache import publish_module
        from recompyler.ir.typed_loader import _functions
    loader_import_ns = perf_counter_ns() - loader_import_start
    targets = [importlib.import_module(name) for name in names] if mode in ('typed', 'prepare') else []
    imports_end = perf_counter_ns()
    account = dict(started_ns=started, loader_import_ns=loader_import_ns, imports_ns=imports_end - started)

    if mode in ('typed', 'prepare'):
        compiled = declined = published = 0
        for module in targets:
            for function in _functions(module):
                try:
                    typed.compile_typed(function, install=mode == 'typed', cache=directory)
                except typed.UnsupportedBytecode:
                    declined += 1
                else:
                    compiled += 1
            if mode == 'prepare':
                published += publish_module(module, directory)
        account.update(compiled=compiled, declined=declined, published=published)

    run_start = perf_counter_ns()
    deferred = 0
    setup_ns = run_start - imports_end
    if mode == 'train':
        with TrainingRun() as training:
            run_script(script)
        run_end = perf_counter_ns()
        account.update(training.publish(names, directory))
        account['publish_ns'] = perf_counter_ns() - run_end
    elif mode == 'warm':
        with _WarmImports(names, directory) as warm:
            run_script(script)
            run_end = perf_counter_ns()
        for field in ('registered', 'loaded', 'functions_loaded', 'rejected', 'load_ns'):
            account[field] = sum(session.stats[field] for session in warm.sessions)
        account['loader_import_ns'] += warm.loader_import_ns
        account['imports_ns'] += warm.loader_import_ns
        setup_ns += warm.setup_ns
        deferred = warm.loader_import_ns + warm.setup_ns
    else:
        if mode != 'prepare':
            run_script(script)
        run_end = perf_counter_ns()

    account.update(setup_ns=setup_ns, run_ns=run_end - run_start - deferred, run_end_ns=run_end)
    # The account has fixed ASCII keys and integer values. Keep the JSON
    # format without importing a general-purpose encoder in each process.
    fields = ', '.join(f'"{name}": {value}' for name, value in account.items())
    print('ACCOUNT {' + fields + '}', file=sys.stderr)


if __name__ == '__main__':
    main()
