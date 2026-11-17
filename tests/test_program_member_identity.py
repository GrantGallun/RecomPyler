"""Program receipts survive compiler references, but reject changed source/code."""
import importlib.util
from pathlib import Path

import pytest

from recompyler.libraries.admission import member_identity
from recompyler.libraries.cache import DecisionCache


def loaded(tmp_path):
    source = tmp_path / 'member_fixture.py'
    source.write_text('def factory():\n def run(x):\n  return x + 123.125\n return run\n')
    spec = importlib.util.spec_from_file_location('member_fixture', source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.factory()


def test_member_key_survives_retained_constant_references(tmp_path):
    function = loaded(tmp_path)
    before = member_identity(function, 'test')
    retained = function.__code__.co_consts
    assert 123.125 in retained
    assert member_identity(function, 'test') == before


def test_program_eligibility_survives_compiler_references(tmp_path):
    from test_program_admission import artifact, observations, prediction
    function = loaded(tmp_path)
    members = [dict(member_identity(function, 'test'), entry='run')]
    cache = DecisionCache(tmp_path / 'cache', compiler_tag='test')
    cache.record_program('a' * 64, members=members, observations=observations(members),
                         native_entries={members[0]['identity']: 1},
                         artifact=artifact(tmp_path), prediction=prediction())
    retained = function.__code__.co_consts
    assert 123.125 in retained
    assert cache.eligible(function, program_context='a' * 64)


@pytest.mark.parametrize('field', ['co_consts', 'co_code', 'co_filename', 'co_firstlineno',
                                 'co_linetable', 'co_exceptiontable', 'co_flags'])
def test_member_key_rejects_code_and_observer_metadata_changes(tmp_path, field):
    function = loaded(tmp_path)
    before = member_identity(function, 'test')['key']
    code = function.__code__
    replacements = dict(co_consts=(124.125,), co_code=code.co_code[:-2] + b'\x09\x00',
                        co_filename=str(tmp_path / 'other.py'),
                        co_firstlineno=code.co_firstlineno + 1, co_linetable=b'',
                        co_exceptiontable=b'\x80\x01\x00\x00', co_flags=code.co_flags ^ 0x10)
    if field == 'co_filename':
        Path(replacements[field]).write_bytes(Path(code.co_filename).read_bytes())
    function.__code__ = code.replace(**{field: replacements[field]})
    assert member_identity(function, 'test')['key'] != before


def test_member_key_rejects_nested_code_source_and_stamp_changes(tmp_path):
    function = loaded(tmp_path)
    nested = function.__code__
    function.__code__ = nested.replace(co_consts=(None, nested))
    before = member_identity(function, 'test')['key']
    function.__code__ = function.__code__.replace(co_consts=(None, nested.replace(co_firstlineno=99)))
    assert member_identity(function, 'test')['key'] != before
    function.__code__ = nested
    before = member_identity(function, 'test')['key']
    assert member_identity(function, 'other')['key'] != before
    Path(nested.co_filename).write_text('# source edited\n')
    assert member_identity(function, 'test')['key'] != before


def test_legacy_artifact_key_keeps_existing_sharing_witness(tmp_path):
    from recompyler.libraries.cache import function_identity
    function = loaded(tmp_path)
    before = function_identity(function, 'test')
    retained = function.__code__.co_consts
    assert 123.125 in retained
    assert function_identity(function, 'test') != before


def test_program_eligibility_declines_candidate_without_source(tmp_path):
    from test_program_admission import artifact, observations, prediction
    function = loaded(tmp_path)
    members = [dict(member_identity(function, 'test'), entry='run')]
    cache = DecisionCache(tmp_path / 'cache', compiler_tag='test')
    cache.record_program('a' * 64, members=members, observations=observations(members),
                         native_entries={members[0]['identity']: 1},
                         artifact=artifact(tmp_path), prediction=prediction())
    function.__code__ = function.__code__.replace(co_filename=str(tmp_path / 'absent.py'))
    assert not cache.eligible(function, program_context='a' * 64)


def test_member_key_rejects_expanding_constant_dag_before_serializing(tmp_path, monkeypatch):
    from recompyler.libraries import admission
    function = loaded(tmp_path)
    node = (123.125,)
    for _ in range(17):
        node = (node, node)
    function.__code__ = function.__code__.replace(co_consts=(node,))
    # Prevent an unsafe implementation from expanding a shared constant DAG in this test.
    def serialize(*args, **kwargs):
        pytest.fail('unbounded constant expansion attempted')
    monkeypatch.setattr(admission.marshal, 'dumps', serialize)
    with pytest.raises(ValueError, match='fingerprint'):
        member_identity(function, 'test')
