"""Timing ownership regressions; all paths are private test directories."""
import os
import subprocess
import sys
import pytest
from bench.libs.runner import timing_lock


@pytest.mark.skipif(os.name!='nt',reason='Windows open-handle deletion protection')
def test_live_owner_file_cannot_be_deleted_by_another_process(tmp_path):
    lock=tmp_path/'TIMING.lock';ledger=tmp_path/'ledger.md'
    with timing_lock(lock,ledger):
        code='from pathlib import Path; import sys\ntry: Path(sys.argv[1]).unlink()\nexcept PermissionError: print("blocked")\nelse: print("deleted")'
        child=subprocess.run([sys.executable,'-c',code,str(lock/'owner.txt')],capture_output=True,text=True,timeout=10,
            creationflags=0x08004000)
        assert child.stdout.strip()=='blocked'
    assert not lock.exists()


def test_replaced_owner_is_preserved_and_cohort_is_rejected(tmp_path):
    lock=tmp_path/'TIMING.lock';ledger=tmp_path/'ledger.md'
    with pytest.raises(RuntimeError,match='ownership'):
        with timing_lock(lock,ledger):
            (lock/'owner.txt').write_text('replacement-owner\n')
    assert lock.is_dir() and (lock/'owner.txt').read_text()=='replacement-owner\n'
    assert 'lost' in ledger.read_text()
