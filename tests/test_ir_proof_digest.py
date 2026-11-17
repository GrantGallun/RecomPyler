"""Graph certificates are independent of incidental metadata references."""
from dataclasses import replace
import gc
import types
import weakref

import pytest

from recompyler.ir.builder import build
from recompyler.ir.proof_checks import graph_digest, CheckCandidate, prove_checks


def fresh_function(source='def target():\n return 918273645546372819\n'):
    namespace = {}
    exec(source, namespace)
    return namespace['target']


@pytest.mark.parametrize('attribute', ['co_consts', 'co_names', 'co_code', 'co_linetable',
                                       'co_exceptiontable', 'co_filename'])
def test_digest_ignores_extra_code_metadata_reference(attribute):
    fn = fresh_function('def target(x):\n return x + 918273645546372819\n')
    graph = build(fn)
    original = graph_digest(graph)
    held = getattr(fn.__code__, attribute)
    assert graph_digest(graph) == original
    del held
    assert graph_digest(graph) == original


def test_digest_ignores_nested_constant_table_reference():
    fn = fresh_function('def target():\n def child():\n  return 918273645546372819\n return child\n')
    graph = build(fn)
    original = graph_digest(graph)
    child_code = next(c for c in fn.__code__.co_consts if type(c) is types.CodeType)
    held = child_code.co_consts
    assert graph_digest(graph) == original
    assert held


def test_constant_retention_does_not_invalidate_valid_nbody_index_certificate():
    from bench.libs.programs import _nbody
    graph = build(_nbody())
    operation = next(o for b in graph.blocks.values() for o in b.operations
                     if o.name == 'binary' and o.attributes.get('oparg') == 26)
    candidate = CheckCandidate(graph_digest(graph), operation.offset, 'nonnegative', 1)
    assert prove_checks(graph, [candidate])[0].action == 'remove'
    held = graph.code.co_consts
    assert prove_checks(graph, [candidate])[0].action == 'remove'
    assert held


def test_value_and_exception_metadata_changes_still_invalidate_certificates():
    fn = fresh_function()
    graph = build(fn)
    original = graph_digest(graph)
    constants = tuple(v + 1 if type(v) is int else v for v in fn.__code__.co_consts)
    changed = replace(graph, code=fn.__code__.replace(co_consts=constants))
    assert graph_digest(changed) != original
    changed = replace(graph, code=fn.__code__.replace(co_exceptiontable=b'\x80\x01\x00\x00'))
    assert graph_digest(changed) != original


def test_digest_retains_no_code_function_or_constant_after_call():
    fn = fresh_function('def target():\n def child():\n  return 918273645546372819\n return child\n')
    graph = build(fn)
    code_ref, fn_ref = weakref.ref(fn.__code__), weakref.ref(fn)
    digest = graph_digest(graph)
    del graph, fn
    gc.collect()
    assert code_ref() is None and fn_ref() is None
    assert len(digest) == 64


def test_metadata_pinning_visits_shared_constant_dag_once():
    from recompyler.ir.proof_checks import _pin_code_metadata
    fn = fresh_function()
    shared = ('unique-leaf-' + str(id(fn)),)
    for _ in range(64):
        shared = (shared, shared)
    pins = _pin_code_metadata(shared)
    assert len(pins) == len({id(value) for value in pins})
    assert len(pins) < 90
    # Constructing a code object interns nested tuples recursively in CPython;
    # exercise the new walk directly so the fixture does not expand the DAG.
    assert pins[0] is shared


@pytest.mark.parametrize('constant', [
    ('nested-table-' + str(918273645546372819),),
    frozenset(['nested-set-' + str(918273645546372819)]),
    [tuple(['mutable-list-' + str(918273645546372819)])],
    {'key': tuple(['mutable-dict-' + str(918273645546372819)])},
    {tuple(['mutable-set-' + str(918273645546372819)])},
    slice(tuple(['slice-' + str(918273645546372819)]), None, None),
])
def test_supported_constant_children_ignore_incidental_references(constant):
    fn = fresh_function()
    code = fn.__code__.replace(co_consts=(constant,))
    graph = build(types.FunctionType(code, {}))
    original = graph_digest(graph)
    if type(constant) is dict:
        held = next(iter(constant.values()))
    elif type(constant) is slice:
        held = constant.start
    else:
        held = next(iter(constant))
    assert graph_digest(graph) == original and held


def test_mutable_constant_content_change_invalidates_digest():
    constant = [918273645546372819]
    fn = fresh_function()
    graph = build(types.FunctionType(fn.__code__.replace(co_consts=(constant,)), {}))
    original = graph_digest(graph)
    constant.append(19)
    assert graph_digest(graph) != original
