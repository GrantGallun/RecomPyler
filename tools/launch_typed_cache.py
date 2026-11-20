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

import importlib
import os
import runpy


def warm_adapter():
    """The adapter src/_recompyler_adapter.py would pick, without importing it
    when the console's built-in matches the checkout (that import costs ~0.6 ms)."""
    name = '_recompyler_fork'
    if name in sys.builtin_module_names and name not in sys.modules:
        import _imp
        from os.path import isdir, join

        root = next((entry or '.' for entry in sys.path
                     if type(entry) is str and isdir(join(entry or '.', 'recompyler'))), None)
        try:
            with open(join(root, name + _imp.extension_suffixes()[0] + '.stamp'), 'rb') as file:
                stamp = file.read().strip().decode('ascii')
        except (OSError, TypeError):
            stamp = None
        if stamp is not None:
            class Spec:
                origin = 'built-in'
            Spec.name = name
            builtin = _imp.create_builtin(Spec())
            digest = getattr(builtin, 'COMPILER_DIGEST', None)
            if digest is None:
                signature = builtin.cache_signature(root)
                digest = signature[3] if signature else None
            if stamp == f'{digest} {builtin.FRAME_CACHE_ABI}':
                sys.modules[name] = builtin
                return builtin
            del sys.modules[name]  # create_builtin registered it; let the adapter choose
    from _recompyler_adapter import adapter
    return adapter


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

    open_warm_cache = None
    loader_import_start = perf_counter_ns()
    if mode == 'warm' and names:
        try:
            open_warm_cache = warm_adapter().open_warm_cache
        except ImportError:
            pass
    elif mode == 'train':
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
        warm = open_warm_cache(names, directory) if open_warm_cache is not None else None
        try:
            run_script(script)
            run_end = perf_counter_ns()
        finally:
            if warm is not None:
                warm.close()
        if warm is not None:
            account.update(warm.stats)
            deferred = account.pop('delivery_ns')
            setup_ns += deferred
        else:
            account.update(registered=0, loaded=0, functions_loaded=0, rejected=0, load_ns=0)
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
