"""One atomic development timing acquisition for the prepared runtime matrix."""
import ctypes
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
ROOT=Path(__file__).resolve().parents[2]
label=sys.argv[1]
if Path(label).name!=label or not label.endswith('.json'):raise ValueError('local JSON receipt name required')
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
lock=ROOT/'TIMING.lock';os.mkdir(lock)
owner=lock/'owner.txt';token='wave20-cinder-'+uuid.uuid4().hex
now=lambda:datetime.now(timezone.utc).isoformat()
ledger=ROOT/'WAVE20-CINDER-PLAN.md'
try:
    owner.write_text(f'{token}\npurpose: S81 runtime experiments\nstart: {now()}\nexpected: 180seconds\nclass: development\n')
    with ledger.open('a') as f:f.write(f'- TIMING acquire {now()} {token} runtime development; foreign correctness workers visible.\n')
    output=subprocess.check_output([sys.executable,str(Path(__file__).with_name('bench_runtime.py')),'compare',*sys.argv[2:5]],text=True,creationflags=0x08004000)
    target=Path(__file__).with_name(label);target.write_text(output)
    receipt=json.loads(output)
    print(json.dumps({key:receipt[key] for key in ('median_ns_per_call','paired_ratios')},indent=2))
finally:
    if owner.exists() and token in owner.read_text():
        owner.unlink();lock.rmdir()
        with ledger.open('a') as f:f.write(f'- TIMING release {now()} {token} runtime development.\n')
