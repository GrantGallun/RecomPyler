"""Run the supplied typed-tier workloads with a whole-process time account.

Usage: python launch_typed_cache.py MODE SCRIPT [MODULES] [CACHE]
MODULES is a comma-separated list. Modes are plain, typed, prepare and warm.
Prepare compiles the modules' functions and publishes their module caches.
"""
import sys
from time import perf_counter_ns

started = perf_counter_ns()

import importlib
import json
import runpy


def main():
    mode, script = sys.argv[1:3]
    names = sys.argv[3].split(',') if len(sys.argv) > 3 and sys.argv[3] else []
    directory = sys.argv[4] if len(sys.argv) > 4 else None
    if mode not in ('plain', 'typed', 'prepare', 'warm'):
        raise ValueError(f'unknown mode {mode!r}')
    if mode in ('prepare', 'warm') and directory is None:
        raise ValueError(f'{mode} requires a cache directory')
    sys.argv = [script]
    loader_import_start = perf_counter_ns()
    if mode == 'warm':
        from recompyler.ir.typed_loader import install_module
    elif mode in ('typed', 'prepare'):
        from recompyler.ir import typed
        from recompyler.ir.typed_cache import publish_module
        from recompyler.ir.typed_loader import _functions
    loader_import_end = perf_counter_ns()
    targets = [importlib.import_module(name) for name in names]
    imports_end = perf_counter_ns()

    sessions = []
    account = dict(started_ns=started, loader_import_ns=loader_import_end - loader_import_start,
                   imports_ns=imports_end - started)
    if mode == 'warm':
        sessions = [install_module(module, directory) for module in targets]
    elif mode in ('typed', 'prepare'):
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
    if mode != 'prepare':
        runpy.run_path(script, run_name='__main__')
    run_end = perf_counter_ns()
    if mode == 'warm':
        assert 'recompyler.ir.typed' not in sys.modules and 'llvmlite' not in sys.modules
        for field in ('registered', 'loaded', 'functions_loaded', 'rejected', 'load_ns'):
            account[field] = sum(session.stats[field] for session in sessions)
    for session in sessions:
        session.close()
    account.update(setup_ns=run_start - imports_end, run_ns=run_end - run_start, run_end_ns=run_end)
    print('ACCOUNT ' + json.dumps(account), file=sys.stderr)


if __name__ == '__main__':
    main()
