"""Run the shared S94 harness with wave22's owner record and ledger."""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import sys
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[1]
WORKSPACE=ROOT.parent


@contextmanager
def timing_lock(lock,_peer_ledger,*,purpose='S94 wave22 whole-program',expected=90):
    lock=Path(lock).resolve()
    if lock!=(WORKSPACE/'TIMING.lock').resolve():raise ValueError('unexpected shared timing lock')
    ledger=WORKSPACE/'WAVE22-PROOFS-PLAN.md'
    token='wave22-proofs-'+uuid4().hex
    try:lock.mkdir()
    except FileExistsError:raise SystemExit('timing deferred: shared lock is held') from None
    owner=lock/'owner.txt'
    contents=('run: wave22-proofs\ntoken: '+token+'\nclass: development\npurpose: '+purpose+
              '\nstart: '+datetime.now(timezone.utc).isoformat()+'\nexpected: '+str(expected)+' seconds\n')
    def record(action):
        with ledger.open('a',encoding='utf-8') as stream:
            stream.write('\nTIMING '+action+': '+purpose+' '+datetime.now(timezone.utc).isoformat()+'\n')
    try:
        owner.write_text(contents,encoding='utf-8')
        record('acquire')
        yield
    finally:
        if owner.exists():
            if owner.read_text(encoding='utf-8')!=contents:
                raise RuntimeError('shared timing lock ownership changed; retained')
            owner.unlink()
        lock.rmdir()
        record('release')


def main():
    if sys.platform=='win32':
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
    sys.path[:0]=[str(ROOT),str(ROOT/'src')]
    from bench.libs import shared_harness
    original=shared_harness.timing_lock
    shared_harness.timing_lock=timing_lock
    try:return shared_harness.main()
    finally:shared_harness.timing_lock=original


if __name__=='__main__':raise SystemExit(main())

