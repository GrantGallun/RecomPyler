"""Isolated IR self-host execution check; candidate installation is opt-in.

All bodies are prepared before any is installed. Functions keep their original
identity and descriptors. Compiler entry/bridge modules are explicitly excluded
from this first bootstrap check. A successful compile or install does not prove
that the suite exercised every body, and unavailable seeds remain visible.
"""
import argparse
from collections import Counter
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
from types import FunctionType, ModuleType

BOOTSTRAP = {'recompyler.ir.compiler', 'recompyler.ir.entry', 'recompyler.ir.symbols'}


def bootstrap_reason(module):
    return 'compiler entry/bridge bootstrap excluded explicitly' if module in BOOTSTRAP else None


def identity(function):
    return function.__module__ + ':' + function.__qualname__ + ':' + str(function.__code__.co_firstlineno)


def live_functions(modules):
    """Read actual module/class dictionaries and live closures, never descriptors."""
    found = []; seen = set()
    def visit(value):
        if id(value) in seen: return
        seen.add(id(value))
        if type(value) is FunctionType:
            if value.__module__ != 'recompyler' and not (value.__module__ or '').startswith('recompyler.'): return
            found.append(value)
            visit(vars(value).get('__wrapped__'))
            for cell in value.__closure__ or ():
                try: enclosed = cell.cell_contents
                except ValueError: continue
                if type(enclosed) is FunctionType: visit(enclosed)
        elif type(value) in (staticmethod, classmethod): visit(value.__func__)
        elif type(value) is property:
            for accessor in (value.fget, value.fset, value.fdel): visit(accessor)
        elif isinstance(value, type) and type(vars(value).get('__module__')) is str and vars(value)['__module__'].startswith('recompyler.'):
            for member in tuple(vars(value).values()): visit(member)
    for module in modules:
        for value in tuple(vars(module).values()): visit(value)
    return sorted(found, key=identity)



def install_candidate(function):
    """Use the canonical entry API, retaining its precise refusal exception."""
    from recompyler.ir import _entry_native
    from recompyler.ir.entry import install_frame_entry
    details = _entry_native.compilation_info(function)
    if details and details['installed']: return True
    state = _entry_native._compilation_owner(function)
    prepared = _entry_native._compilation_handle(function)
    if state is None or prepared is None: raise ValueError('prepared body invalidated')
    code, owner = state
    handle = install_frame_entry(function, owner.body_address, owner,
        seed_arguments=(None,)*code.co_argcount,
        seed_keywords={name:None for name in code.co_varnames[code.co_argcount:code.co_argcount+code.co_kwonlyargcount]} if code.co_kwonlyargcount else None,
        entry_offset=owner.entry_offset,
        expected_code=code, expected_prepared=prepared)
    return handle is prepared and handle.active


def prepare_and_install(functions, compile_function, install, info, publish=lambda report: None, *, defer_install=False):
    report = dict(status='preparing', ir_prepared=0, ir_installed=0,
                  execution_verified=False, prepared=[], installed=[], unavailable=[], excluded=[])
    prepared = []
    for function in functions:
        name = identity(function)
        reason = bootstrap_reason(function.__module__)
        if reason:
            report['excluded'].append(dict(function=name, reason=reason)); continue
        report['current'] = name; publish(report)
        try:
            compile_function(function)
            details = info(function)
            if not details or not details['compiled']: raise ValueError('no actual native body')
            prepared.append(function)
            report['prepared'].append(dict(function=name, native_prefix=bool(details.get('native_prefix'))))
            report['ir_prepared'] += 1
        except Exception as error:
            report['unavailable'].append(dict(function=name, phase='prepare', reason=type(error).__name__+': '+str(error)))
    if defer_install:
        report['status'] = 'prepared'; publish(report)
        return report
    return install_functions(prepared, report, install, info, publish)


def install_functions(prepared, report, install, info, publish):
    report['status'] = 'installing'; publish(report)
    for function in prepared:
        name = identity(function); report['current'] = name; publish(report)
        try:
            if not install(function): raise ValueError('canonical frame entry seed declined')
            report['installed'].append(name)
        except Exception as error:
            report['unavailable'].append(dict(function=name, phase='install', reason=type(error).__name__+': '+str(error)))
    # Seeding or invalidation may have retired an earlier entry. Count live entries.
    active = [identity(fn) for fn in prepared if info(fn) and info(fn)['installed']]
    report['ir_installed'] = len(active); report['active_before_tests'] = active
    report['status'] = 'prepared'; report.pop('current', None); publish(report)
    return report



class CountedBody:
    """Harness-only native entry counter; retains the exact compiled body."""
    def __init__(self, original):
        import ctypes
        from llvmlite import ir, binding
        self.original = original
        self.calls = ctypes.c_uint64()
        self.entry_offset = original.entry_offset
        pointer = ir.IntType(8).as_pointer(); word = ir.IntType(64)
        signature = ir.FunctionType(pointer, [pointer, word.as_pointer(), pointer])
        module = ir.Module()
        function = ir.Function(module, signature, 'self_host_counted_body')
        builder = ir.IRBuilder(function.append_basic_block('entry'))
        counter = ir.Constant(word, ctypes.addressof(self.calls)).inttoptr(word.as_pointer())
        builder.store(builder.add(builder.load(counter), ir.Constant(word, 1)), counter)
        target = builder.inttoptr(ir.Constant(word, original.body_address), signature.as_pointer())
        builder.ret(builder.call(target, list(function.args)))
        self.engine = binding.create_mcjit_compiler(binding.parse_assembly(str(module)),
                    binding.Target.from_default_triple().create_target_machine())
        self.engine.finalize_object()
        self.body_address = self.engine.get_function_address('self_host_counted_body')


def write_report(path, report):
    path.write_text(json.dumps(report, indent=2), encoding='utf-8')


class Results:
    def __init__(self, repo, activate=lambda: None, refresh=lambda: None):
        self.repo = repo
        self.activate = activate
        self.refresh = refresh
        self.counts = dict(passed=0, failed=0, skipped=0, errors=0, xfailed=0)
        self.failures = []; self.details = {}

    def pytest_collection_finish(self):
        self.activate()

    def pytest_runtest_call(self, item):
        self.refresh()

    def pytest_runtest_makereport(self, item, call):
        if call.excinfo is None: return
        frames = []
        for entry in call.excinfo.traceback:
            filename = str(entry.path)
            if 'src' + os.sep + 'recompyler' + os.sep in filename:
                frames.append(dict(function=entry.frame.code.name, path=filename, line=entry.lineno+1))
        self.details[(item.nodeid, call.when)] = dict(exception=call.excinfo.type.__name__, functions=frames)

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.counts['failed' if report.when == 'call' else 'errors'] += 1
            self.failures.append(dict(test=report.nodeid, phase=report.when,
                error=str(report.longrepr), **self.details.get((report.nodeid, report.when), {})))
        elif report.when == 'call':
            self.counts['xfailed' if hasattr(report, 'wasxfail') else 'passed' if report.passed else 'skipped'] += 1

    def pytest_collectreport(self, report):
        if report.failed:
            self.counts['errors'] += 1
            self.failures.append(dict(test=report.nodeid, phase='collection', error=str(report.longrepr)))

    def ranked(self):
        causes = Counter()
        for failure in self.failures:
            frames = failure.get('functions', [])
            function = frames[-1]['path']+':'+frames[-1]['function'] if frames else failure['test'].split('::')[0]
            causes[(failure.get('exception', 'collection'), function)] += 1
        return [dict(exception=exc, function=fn, failures=count) for (exc, fn), count in causes.most_common()]


def worker(args):
    import faulthandler
    faulthandler.enable()
    repo = args.repo.resolve(); sys.path.insert(0, str(repo/'src'))
    import pytest
    from recompyler.ir.compiler import compile_function
    from recompyler.ir._entry_native import compilation_info, forget_compilation, _compilation_owner, prepare_frame_entry
    if not sys._jit.is_enabled(): raise RuntimeError('requires child-only PYTHON_JIT=1')
    modules = []; errors = []
    for path in sorted((repo/'src'/'recompyler').rglob('*.py')):
        name = '.'.join(path.relative_to(repo/'src').with_suffix('').parts).removesuffix('.__init__')
        try:
            module = importlib.import_module(name)
            if Path(module.__file__).resolve() != path.resolve(): raise ValueError('provider outside requested checkout')
            modules.append(module)
        except Exception as error: errors.append(dict(module=name, reason=type(error).__name__+': '+str(error)))
    functions = [fn for fn in live_functions(modules) if Path(fn.__code__.co_filename).is_relative_to(repo/'src')]
    if args.match: functions = [fn for fn in functions if any(part in identity(fn) for part in args.match)]
    if args.limit: functions = functions[:args.limit]
    def publish(report):
        report.update(import_errors=errors, live_functions=len(functions), mode=args.mode,
                      bootstrap_exclusions=sorted(BOOTSTRAP), suite_seconds=None)
        write_report(args.report, report)
    counters = {}
    def prepare(function):
        compile_function(function, strict=True)
        code, owner = _compilation_owner(function)
        counted = CountedBody(owner)
        forget_compilation(function)
        prepare_frame_entry(function, counted.body_address, counted, code)
        counters[function] = counted
    if args.mode == 'baseline':
        report = dict(status='baseline', ir_installed=0, execution_verified=False)
    else:
        report = prepare_and_install(functions, prepare,
                                     install_candidate, compilation_info, publish, defer_install=True)
    publish(report)
    if args.prepare_only: return 0
    report['status'] = 'running-tests'; publish(report)
    def activate():
        if args.mode != 'baseline':
            install_functions(list(counters), report, install_candidate, compilation_info, publish)
            report['status'] = 'running-tests'; publish(report)
    failed_seeds = set()
    report['reinstallations'] = 0
    def refresh():
        if args.mode == 'baseline': return
        for function in counters:
            if function in failed_seeds: continue
            details = compilation_info(function)
            if details is None or details['installed']: continue
            try:
                if install_candidate(function): report['reinstallations'] += 1
                else: failed_seeds.add(function)
            except Exception:
                failed_seeds.add(function)
    results = Results(repo, activate=activate, refresh=refresh)
    arguments = ['-q', '--tb=short', '--basetemp='+str(repo/'lift-evidence/temp'/args.label)]
    if not args.include_slow: arguments += ['-m', 'not slow']
    if args.maxfail: arguments += ['--maxfail='+str(args.maxfail)]
    arguments += args.tests or ['tests']
    try:
        code = int(pytest.main(arguments, plugins=[results]))
        report.update(status='passed' if code == 0 else 'failed', tests=dict(exit_code=code, counts=results.counts,
                      failures=results.failures, ranked_causes=results.ranked(), command=arguments))
        report['native_entries'] = sum(owner.calls.value for owner in counters.values())
        report['ir_executed'] = sum(owner.calls.value > 0 for owner in counters.values())
        report['calls'] = [dict(function=identity(fn), native_entries=owner.calls.value) for fn, owner in counters.items()]
        report['active_after_tests'] = [identity(fn) for fn in functions if compilation_info(fn) and compilation_info(fn)['installed']]
        # Passing an incompletely installed population is explicitly partial.
        report['execution_verified'] = False
        report['suite_passed'] = code == 0
        publish(report)
    finally:
        for function in reversed(functions): forget_compilation(function)
    return code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--report', type=Path)
    parser.add_argument('--label', default='s82-ir-self-host')
    parser.add_argument('--mode', choices=['selfhost', 'baseline'], default='selfhost')
    parser.add_argument('--match', action='append')
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--maxfail', type=int, default=0)
    parser.add_argument('--timeout', type=float, default=3600)
    parser.add_argument('--include-slow', action='store_true')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('tests', nargs='*')
    args = parser.parse_args(argv)
    args.repo = args.repo.resolve()
    args.report = (args.report or args.repo/'lift-evidence'/(args.label+'.json')).resolve()
    if os.name == 'nt':
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
    if args.worker: return worker(args)
    from affected_tests import cache_environment
    env = cache_environment(args.repo, force=True)
    env.update(PYTHONPATH=str(args.repo/'src'), PYTHON_JIT='1')
    command = [sys.executable, str(Path(__file__).resolve()), '--worker', '--repo', str(args.repo),
               '--report', str(args.report), '--label', args.label, '--mode', args.mode,
               '--limit', str(args.limit), '--maxfail', str(args.maxfail)]
    for value in args.match or (): command += ['--match', value]
    if args.prepare_only: command += ['--prepare-only']
    if args.include_slow: command += ['--include-slow']
    command += args.tests
    with args.report.with_suffix('.log').open('w', encoding='utf-8') as output:
        child = subprocess.Popen(command, cwd=args.repo, env=env, stdout=output, stderr=subprocess.STDOUT,
                                 creationflags=0x08004000 if os.name == 'nt' else 0)
        try: code = child.wait(timeout=args.timeout)
        except subprocess.TimeoutExpired:
            child.kill(); child.wait(); code = 124
    report = json.loads(args.report.read_text(encoding='utf-8')) if args.report.exists() else {}
    if code and report.get('status') not in ('failed', 'worker-error'):
        report.update(status='timeout' if code == 124 else 'worker-error', process_exit=code)
        write_report(args.report, report)
    print('IR self-host exit', code, 'status', report.get('status'), 'ir_installed', report.get('ir_installed', 0),
          'report', str(args.report), flush=True)
    return code


if __name__ == '__main__': raise SystemExit(main())
