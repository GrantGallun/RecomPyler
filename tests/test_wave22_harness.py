"""The shared harness must never append to a peer's ledger or remove its lock."""
import importlib.util
from pathlib import Path
import pytest

spec=importlib.util.spec_from_file_location('wave22_harness',Path(__file__).parents[1]/'tools/wave22_harness.py')
harness=importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


def test_own_ledger_and_atomic_release(tmp_path,monkeypatch):
    monkeypatch.setattr(harness,'WORKSPACE',tmp_path)
    peer=tmp_path/'peer-ledger.md'
    with harness.timing_lock(tmp_path/'TIMING.lock',peer,purpose='protocol test'):
        assert 'wave22-proofs' in (tmp_path/'TIMING.lock/owner.txt').read_text()
    assert not (tmp_path/'TIMING.lock').exists()
    assert not peer.exists()
    ledger=(tmp_path/'WAVE22-PROOFS-PLAN.md').read_text()
    assert 'TIMING acquire:' in ledger and 'TIMING release:' in ledger


def test_foreign_lock_is_untouched(tmp_path,monkeypatch):
    monkeypatch.setattr(harness,'WORKSPACE',tmp_path)
    lock=tmp_path/'TIMING.lock';lock.mkdir()
    owner=lock/'owner.txt';owner.write_text('another run')
    with pytest.raises(SystemExit):
        with harness.timing_lock(lock,tmp_path/'peer'):pass
    assert owner.read_text()=='another run'
    assert not (tmp_path/'WAVE22-PROOFS-PLAN.md').exists()


def test_cleanup_after_body_error(tmp_path,monkeypatch):
    monkeypatch.setattr(harness,'WORKSPACE',tmp_path)
    with pytest.raises(RuntimeError,match='body failed'):
        with harness.timing_lock(tmp_path/'TIMING.lock',tmp_path/'peer'):
            raise RuntimeError('body failed')
    assert not (tmp_path/'TIMING.lock').exists()

