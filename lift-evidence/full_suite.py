"""Full correctness suite, four serial pytest shards at below-normal priority."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
import os
from pathlib import Path
import subprocess
import sys

ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)
label=sys.argv[1]
root=Path(__file__).resolve().parent.parent
files=sorted((root/'tests').glob('test_*.py'))
workers=int(os.environ.get('WAVE18_CORRECTNESS_WORKERS','4'))
assert 1<=workers<=4
shards=[[] for _ in range(workers)]
loads=[0]*workers
for f in sorted(files,key=lambda p:p.stat().st_size,reverse=True):
    i=loads.index(min(loads)); shards[i].append(str(f.relative_to(root))); loads[i]+=f.stat().st_size

def run(pair):
    i,paths=pair
    out=root/'lift-evidence'/(label+'-shard'+str(i)+'.log')
    temp=root/'lift-evidence'/'temp'/(label+'-'+str(i))
    env=dict(os.environ,PYTHONPATH=str(root/'src'),RECOMPYLER_CACHE=str(temp/'cache'))
    with out.open('w') as stream:
        cmd=[sys.executable,'-m','pytest','-q','--basetemp='+str(temp),*sorted(paths)]
        stream.write('Command: '+repr(cmd)+'\n');stream.flush()
        result=subprocess.run(cmd,cwd=root,env=env,stdout=stream,stderr=subprocess.STDOUT,creationflags=0x4000)
    print('shard',i,'exit',result.returncode,'files',len(paths),'log',out.name,flush=True)
    return result.returncode

with ThreadPoolExecutor(max_workers=workers) as pool:
    codes=list(pool.map(run,enumerate(shards)))
sys.exit(max(codes))
