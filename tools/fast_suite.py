"""S76 warm-cache full fast tier; slow tier belongs to wave18 integration."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import time
from affected_tests import cache_environment

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('label')
    parser.add_argument('--workers',type=int,default=3)
    args=parser.parse_args()
    assert 1<=args.workers<=4
    root=Path(__file__).resolve().parents[1]
    shards=[[] for _ in range(args.workers)];loads=[0]*args.workers
    for path in sorted((root/'tests').glob('test_*.py'),key=lambda p:p.stat().st_size,reverse=True):
        index=loads.index(min(loads));shards[index].append(path.relative_to(root).as_posix());loads[index]+=path.stat().st_size
    env=cache_environment(root,force=True)
    env.update(PYTHONPATH=str(root/'src'),OMP_NUM_THREADS='1',OPENBLAS_NUM_THREADS='1',MKL_NUM_THREADS='1',NUMBA_NUM_THREADS='1')
    flags=0x4000|0x08000000 if os.name=='nt' else 0
    def run(pair):
        index,paths=pair
        temp=root/'.cache/pytest'/f'{args.label}-{index}'
        temp.parent.mkdir(parents=True,exist_ok=True)
        log=root/'inplace'/f'{args.label}-shard{index}.txt'
        command=[sys.executable,'-m','pytest','-q','-m','not slow','--basetemp='+str(temp),*sorted(paths)]
        start=time.monotonic()
        with log.open('w',encoding='utf-8') as stream:
            stream.write('Command: '+repr(command)+'\n');stream.flush()
            completed=subprocess.run(command,cwd=root,env=env,stdout=stream,stderr=subprocess.STDOUT,creationflags=flags)
        print(f'shard {index} exit {completed.returncode} seconds {time.monotonic()-start:.2f} log {log.name}',flush=True)
        return completed.returncode
    start=time.monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        codes=list(pool.map(run,enumerate(shards)))
    print(f'fast suite wall seconds {time.monotonic()-start:.2f}; workers {args.workers}; persistent .cache/rc + .cache/numba',flush=True)
    return max(codes)
if __name__=='__main__':
    raise SystemExit(main())

