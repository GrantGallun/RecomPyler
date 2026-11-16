"""One scoped numeric timing cohort; never claim correctness from wall time."""
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid
root = Path(__file__).resolve().parents[2]
label = sys.argv[1]
if Path(label).name != label or not label.endswith('.json'):
    raise ValueError('local JSON receipt name required')
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
lock = root / 'TIMING.lock'
os.mkdir(lock)
owner = lock / 'owner.txt'
token = 'wave20-cinder-' + uuid.uuid4().hex
now = lambda: datetime.now(timezone.utc).isoformat()
ledger = root / 'WAVE20-CINDER-PLAN.md'
try:
    owner.write_text(f'{token}\npurpose: S92 complete numeric workloads\nstart: {now()}\nexpected: 60seconds\nclass: development\n')
    with ledger.open('a') as f:
        f.write(f'- TIMING acquire {now()} {token} numeric development; foreign correctness workers visible.\n')
    output = subprocess.check_output([sys.executable, str(Path(__file__).with_name('bench_numeric.py')),
                                      'compare', *sys.argv[2:5]], text=True, creationflags=0x08004000)
    Path(__file__).with_name(label).write_text(output)
    result = json.loads(output)
    print(json.dumps({key: result[key] for key in ('median_ns', 'tagged_ratios')}, indent=2))
finally:
    if owner.exists() and token in owner.read_text():
        owner.unlink()
        lock.rmdir()
        with ledger.open('a') as f:
            f.write(f'- TIMING release {now()} {token} numeric development.\n')
