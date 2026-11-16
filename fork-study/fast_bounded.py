"""Full warm fast gate in serial fresh-process batches to bound LLVM memory."""
import ctypes
import json
from pathlib import Path
import subprocess
import sys
import time
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'tools'))
from affected_tests import cache_environment
label=sys.argv[1]
if Path(label).name!=label:raise ValueError('local label required')
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
files=sorted((root/'tests').glob('test_*.py'))
batches=[];current=[];size=0
for path in files:
    if current and (len(current)>=12 or size+path.stat().st_size>100000):
        batches.append(current);current=[];size=0
    current.append(str(path.relative_to(root)));size+=path.stat().st_size
if current:batches.append(current)
env=cache_environment(root,force=True);env['PYTHONPATH']=str(root/'src')
env['PYTHON_JIT']='0';env['TEMP']=str(root.parent/'cpython-rp/rp/logs');env['TMP']=env['TEMP']
evidence=root/'lift-evidence';begin=time.monotonic()
manifest={'label':label,'workers':1,'files':[str(p.relative_to(root)) for p in files],'batches':[]}
manifest_path=evidence/(label+'-manifest.json')
for index,paths in enumerate(batches):
    log=evidence/(label+'-batch'+str(index)+'.log')
    temp=evidence/'temp'/(label+'-'+str(index));temp.parent.mkdir(parents=True,exist_ok=True)
    command=[sys.executable,'-m','pytest','-q','--tb=short','--basetemp='+str(temp),'-m','not slow',*paths]
    with log.open('w',encoding='utf-8') as stream:
        stream.write('Command: '+repr(command)+'\n');stream.flush()
        result=subprocess.run(command,cwd=root,env=env,stdout=stream,stderr=subprocess.STDOUT,creationflags=0x08004000)
    manifest['batches'].append({'index':index,'files':paths,'log':log.name,'exit':result.returncode})
    manifest['elapsed_seconds']=round(time.monotonic()-begin,3)
    manifest_path.write_text(json.dumps(manifest,indent=2),encoding='utf-8')
    print('batch',index+1,'/',len(batches),'exit',result.returncode,'log',log.name,flush=True)
    if result.returncode:raise SystemExit(result.returncode)
print('tier=fast workers=1 files='+str(len(files))+' batches='+str(len(batches))+' wall_seconds='+str(round(time.monotonic()-begin,3)),flush=True)
