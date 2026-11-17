"""Explicit entry components; no receipts, default policy, or counted hot bodies.

The call loop and retained argument are identical for every engine. These are
component diagnostics, including compiler startup, never whole-program gains.
"""
from types import FunctionType
from .workloads import Workload


_NO_IDENTITY_RESULT = object()


class Component:
    def __init__(self, function, argument, calls=200000, *, expected=_NO_IDENTITY_RESULT, metadata=None):
        if type(function) is not FunctionType or type(calls) is not int or calls < 1:
            raise ValueError('Python function and positive call count required')
        self.function, self.argument, self.calls = function, argument, calls
        self.expected = expected
        self.metadata = dict(target=function.__module__+':'+function.__qualname__, **(metadata or {}))

    def __call__(self):
        function, argument = self.function, self.argument
        for _ in range(self.calls):
            result = function(argument)
        if self.expected is not _NO_IDENTITY_RESULT:
            if result is not self.expected:raise AssertionError('component root identity differs')
            return ('exact-root',self.metadata['parent_links'],self.calls)
        return result


def _identity(value): return value

def _attribute_chain(value): return value.child.value

def _tuple_index(value): return value[2]


class _Node:
    pass


def _identity_fixture(): return Component(_identity, 123)

def _attribute_fixture():
    root = _Node(); root.child = _Node(); root.child.value = 123
    return Component(_attribute_chain, root)

def _index_fixture(): return Component(_tuple_index, (17, 31, 123))


def workloads():
    result = {name: Workload(name, 'bench.libs.components', factory, 1)
            for name, factory in (('identity', _identity_fixture),
                ('attribute_chain', _attribute_fixture), ('tuple_index', _index_fixture))}
    for depth in (0,4):
        name='heap_find_'+str(depth)
        result[name]=Workload(name,'recompyler.heap',lambda depth=depth:_heap_find_fixture(depth),1)
    return result


def _heap_find_fixture(depth):
    from recompyler import heap
    root=heap._Cell();argument=root
    for _ in range(depth):
        item=heap._Cell();item.parent=argument;argument=item
    return Component(heap._find,argument,expected=root,metadata=dict(parent_links=depth))


def compiler(backend):
    if backend == 't1':
        from recompyler.copy_patch_tier import compile_function
        return compile_function  # counted=False: no diagnostic increments in hot body
    if backend == 'llvm':
        from recompyler.ir import compile_function
        return lambda function: compile_function(function, strict=True)
    raise ValueError('t1 or llvm component compiler required')


class Candidate:
    def __init__(self, function, code, backend, body, address, details):
        self.function, self.code, self.backend = function, code, backend
        self.body, self.address, self.details = body, address, details
        self.handle = None

    def install(self):
        if self.function.__code__ is not self.code:
            raise ValueError('component source changed before native install')
        if self.backend == 't1':
            self.handle = self.body.install(self.function)
            active = self.handle.active
        else:
            from recompyler.ir.compiler import _install_prepared
            active = _install_prepared(self.function, expected_address=self.address)
        if not active or not self.snapshot()['active_after_work']:
            raise ValueError('component native entry did not install')

    def snapshot(self):
        if self.backend == 't1':
            active = (self.function.__code__ is self.code and self.handle is not None
                      and self.handle.active and self.handle.function is self.function)
        else:
            from recompyler.ir import compilation_info
            info = compilation_info(self.function) or {}
            active = (self.function.__code__ is self.code and info.get('installed') is True
                      and info.get('body_address') == self.address)
        return dict(self.details, compiler=self.backend, body_address=self.address,
                    installed_candidate=int(active), active_after_work=active,
                    native_entries=None, scope='explicit component candidate; not default admission')

    def close(self):
        from recompyler.ir import _entry_native
        _entry_native.forget_compilation(self.function)
        if self.handle is not None: self.handle.close()


def prepare_candidate(function, backend):
    code = function.__code__
    body = compiler(backend)(function)
    if function.__code__ is not code:
        raise ValueError('component compiler replaced the source code')
    if backend == 't1':
        from recompyler.copy_patch_tier import Compilation
        if type(body) is not Compilation or body.plan.source() is not code:
            raise ValueError('real source-bound native T1 compilation required')
        image = body.executable.image
        address = body.body_address
        details = dict(tier='T1', abi=body.abi, bytecodes=body.plan.bytecodes, operations=image.operations,
            patches=image.patches, copied_bytes=image.copied_bytes, code_size=image.code_size)
    else:
        from recompyler.ir import compilation_info
        info = compilation_info(function) or {}
        if not info.get('compiled') or body is not function:
            raise ValueError('real source-bound prepared native LLVM body required')
        address = info.get('deployment_body_address')
        details = dict(tier='T2', abi=info.get('deployment_abi'), bytecodes=len(code.co_code)//2)
    if type(address) is not int or address <= 0:
        raise ValueError('positive native body address required')
    return Candidate(function, code, backend, body, address, details)


def comparisons(rows):
    """Accounted component ratios; no default headline or native share claim."""
    from .shared_harness import ENGINES, interval, validate_samples
    result = dict(scope='explicit components; whole includes compilation; work is the same Python call loop on all engines', rows={})
    for row in rows:
        samples = row['samples']
        if row['status'] != 'ok' or len(samples) < 3 or not validate_samples(samples):
            result['rows'][row['name']] = dict(status='incomplete')
            continue
        engines = (*ENGINES, 'pypy') if all(s.get('pypy',{}).get('status') == 'ok' for s in samples) else ENGINES
        values = {}
        for engine in engines:
            # Every ratio has both a whole-process and unassigned-work account.
            if not all(s[e].get('time_account') and s[e].get('work_account') for s in samples for e in (engine,'recompyler')):
                values[engine] = dict(status='incomplete', reason='component accounts missing')
                continue
            calls = [s[engine].get('component_calls') for s in samples]
            if any(type(n) is not int or n <= 0 for n in calls) or len(set(calls)) != 1 or any(s[engine]['component_calls'] != s['recompyler'].get('component_calls') for s in samples):
                raise ValueError('same positive component call count required')
            values[engine] = dict(status='ok', whole_seconds=interval([s[engine]['seconds'] for s in samples]),
                call_loop_seconds_per_call=interval([s[engine]['work_seconds']/n for s,n in zip(samples,calls)]),
                whole_over_candidate=interval([s[engine]['seconds']/s['recompyler']['seconds'] for s in samples]),
                work_over_candidate=interval([s[engine]['work_seconds']/s['recompyler']['work_seconds'] for s in samples]))
        result['rows'][row['name']] = values
    return result
