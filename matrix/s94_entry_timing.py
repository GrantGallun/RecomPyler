"""Short three-pair diagnostic cohort; no default-installation evidence."""
import datetime,json,os,re,statistics,subprocess,sys
from pathlib import Path
import psutil
psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
clone=Path.cwd(); root=clone.parent; lock=root/'TIMING.lock'; ledger=root/'WAVE17-MATRIX-PLAN.md'
token='wave17-matrix-s94-certified-entry-'+str(os.getpid())
try:lock.mkdir()
except FileExistsError:
    print('BUSY '+(lock/'owner.txt').read_text());raise SystemExit(2)
owner='run: wave17-matrix\ntoken: '+token+'\npid: '+str(os.getpid())+'\nclass: development\npurpose: certified entry component\nstart_utc: '+datetime.datetime.now(datetime.timezone.utc).isoformat()+'\nexpected_seconds: 120\n'
(lock/'owner.txt').write_text(owner)
checkpoint=max(map(int,re.findall(r'CHECKPOINT (\d+)',ledger.read_text(encoding='utf-8'))))+1
rows=[]
def record(verb):
    ledger.open('a',encoding='utf-8').write('\nCHECKPOINT '+str(checkpoint)+' RESULT: Whole-program geomean CPoff/on/PyPy UNMEASURED; default installed0. TIMING-'+verb+' '+token+' '+datetime.datetime.now(datetime.timezone.utc).isoformat()+'; certified entry COMPONENT ONLY, countersOFF.\n')
    print('STEERING '+(root/'CLAUDE-STEERING.md').read_text(encoding='utf-8').splitlines()[-1],flush=True)
record('ACQUIRE')
try:
    modes=[('stock','0'),('native','0'),('stock','1'),('native','1')]
    for pair in range(3):
        for case in ('identity','walk8','attributes8'):
            for engine,jit in modes if pair%2==0 else modes[::-1]:
                env=dict(os.environ,PYTHONPATH=str(clone/'src'),PYTHON_JIT=jit)
                result=subprocess.run([sys.executable,'matrix/s94_entry_bench.py',engine,case],env=env,capture_output=True,text=True,timeout=30,creationflags=0x08004000)
                if result.returncode:raise RuntimeError(result.stdout+result.stderr)
                row=json.loads(result.stdout.splitlines()[-1]);row['pair']=pair;rows.append(row);print(json.dumps(row),flush=True)
    pypy=root/'pypy-compare/pypy-dist/pypy3.11-v8.0.1-win64/pypy.exe'
    for case in ('identity','walk8','attributes8'):
        result=subprocess.run([str(pypy),'matrix/s94_entry_bench.py','pypy',case],capture_output=True,text=True,timeout=30,creationflags=0x08004000)
        if result.returncode:raise RuntimeError(result.stderr)
        rows.append(json.loads(result.stdout.splitlines()[-1]))
    summary={case:{engine+'_'+jit:statistics.median(r['ns'] for r in rows if r['case']==case and r['engine']==engine and str(int(r['jit']))==jit)
        for engine,jit in modes} for case in ('identity','walk8','attributes8')}
    report=dict(component_only=True,installed_default=0,rows=rows,summary=summary,foreign_correctness_processes_visible=True)
    (clone/'matrix/s94-entry-direct-component.json').write_text(json.dumps(report,indent=2))
    print(json.dumps(summary),flush=True)
finally:
    if (lock/'owner.txt').read_text()==owner:
        record('RELEASE');(lock/'owner.txt').unlink();lock.rmdir()
