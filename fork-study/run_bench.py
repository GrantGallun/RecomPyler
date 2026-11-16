"""Run one short development cohort with the shared atomic timing protocol."""
from datetime import datetime,timezone
import os
from pathlib import Path
import subprocess
import sys
import uuid

root=Path(__file__).resolve().parents[2]
label=sys.argv[4] if len(sys.argv)>4 else 's81-fork-ir-bench.json'
if Path(label).name!=label or not label.endswith('.json'):raise ValueError('local JSON receipt name required')
lock=root/'TIMING.lock'
token='wave20-cinder-'+uuid.uuid4().hex
os.mkdir(lock)
owner=lock/'owner.txt'
ledger=root/'WAVE20-CINDER-PLAN.md'
now=lambda:datetime.now(timezone.utc).isoformat()
try:
    owner.write_text(f'{token}\npurpose: S81 fork IR complete-call development\nstart: {now()}\nexpected: 60 seconds\nclass: development\n',encoding='utf-8')
    with ledger.open('a',encoding='utf-8') as log:log.write(f'- TIMING acquire {now()} {token} fork-IR development; foreign correctness workers visible.\n')
    result=subprocess.check_output([sys.executable,str(Path(__file__).with_name('bench_entry.py')),'compare',*sys.argv[1:4]],text=True,creationflags=0x08004000)
    (root/'cpython-rp/rp/logs'/label).write_text(result,encoding='utf-8')
    print(result)
finally:
    if owner.exists() and token in owner.read_text():
        owner.unlink();lock.rmdir()
        with ledger.open('a',encoding='utf-8') as log:log.write(f'- TIMING release {now()} {token} fork-IR development.\n')
