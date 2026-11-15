"""Run the warm fast commit gate on below-normal workers; slow tier is integration-only."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import zlib
import psutil

ROOT=Path(__file__).resolve().parents[1]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workers',type=int,default=4)
    parser.add_argument('--worker',type=int)
    parser.add_argument('--label',default='fast')
    options=parser.parse_args()
    if options.workers<1 or options.workers>16:parser.error('workers must be1..16')
    if Path(options.label).name!=options.label:parser.error('label must be a filename component')
    psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
    os.chdir(ROOT)
    os.environ['PYTHONPATH']=str(ROOT/'src')
    os.environ['RECOMPYLER_CACHE']=str(ROOT/'.cache/rc')
    os.environ['NUMBA_CACHE_DIR']=str(ROOT/'.cache/numba')
    if options.worker is not None:
        import pytest
        temporary=ROOT/'.cache/test-temp'/str(options.worker)
        temporary.mkdir(parents=True,exist_ok=True)
        for key in ('TEMP','TMP','TMPDIR'):os.environ[key]=str(temporary)
        sys.path.insert(0,str(ROOT/'src'))
        class Partition:
            def pytest_collection_modifyitems(self,config,items):
                chosen=[];other=[]
                for item in items:
                    name=item.path.relative_to(ROOT).as_posix()
                    (chosen if zlib.crc32(name.encode())%options.workers==options.worker else other).append(item)
                config.hook.pytest_deselected(items=other);items[:]=chosen
        return pytest.main(['tests','-m','not slow','-q','--tb=short','-o',f'cache_dir=.cache/pytest/{options.worker}'],plugins=[Partition()])
    folder=ROOT/'.cache/test-logs';folder.mkdir(parents=True,exist_ok=True)
    children=[];started=time.perf_counter()
    for worker in range(options.workers):
        stream=(folder/f'{options.label}-{worker}.log').open('w',encoding='utf-8')
        process=subprocess.Popen([sys.executable,__file__,'--workers',str(options.workers),'--worker',str(worker),'--label',options.label],stdout=stream,stderr=subprocess.STDOUT,cwd=ROOT,creationflags=getattr(subprocess,'BELOW_NORMAL_PRIORITY_CLASS',0))
        children.append((worker,process,stream))
    codes=[]
    for worker,process,stream in children:
        status=process.wait();stream.close();codes.append(status)
        print(f'worker{worker}: exit{status}',flush=True)
    result={'workers':options.workers,'exit_codes':codes,'correctness_wall_seconds':round(time.perf_counter()-started,3),'cache':str(ROOT/'.cache'),'tier':'not slow'}
    (folder/f'{options.label}-result.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result),flush=True)
    return int(any(codes))

if __name__=='__main__':raise SystemExit(main())
