"""Native py-spy sampling of the same whole-program entry point."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from bench.libs.runner import ROOT,timing_lock
from bench.libs.shared_harness import environment
from bench.libs.attribution import summarize,opportunities


def workload_result(stdout):
    for line in stdout.splitlines():
        if line.startswith('{'):
            try:
                row=json.loads(line)
                if 'status' in row: return row
            except ValueError: pass
    return dict(status='error',reason='no benchmark child result')


def record(command,*,env,timeout=90):
    process=subprocess.Popen(command,cwd=ROOT,env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,
        creationflags=0x08004000 if os.name=='nt' else 0)
    try:
        stdout,stderr=process.communicate(timeout=timeout)
        return subprocess.CompletedProcess(command,process.returncode,stdout,stderr)
    except subprocess.TimeoutExpired:
        if os.name=='nt':
            subprocess.run(['taskkill','/PID',str(process.pid),'/T','/F'],capture_output=True)
        else: process.kill()
        if process.poll() is None: process.kill()
        stdout,stderr=process.communicate(timeout=15)
        return subprocess.CompletedProcess(command,124,stdout,stderr+'\nnative sampler exceeded bounded timeout')


def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--spy',type=Path,required=True)
    p.add_argument('--only',nargs='+');p.add_argument('--output',type=Path,required=True)
    p.add_argument('--rate',type=int,default=10);p.add_argument('--timeout',type=float,default=90);args=p.parse_args()
    from bench.libs.programs import manifest
    cases=args.only or list(manifest('train'));reports=[]
    if not set(cases)<=set(manifest('train')): p.error('program outside training set')
    if args.rate<1 or args.timeout<=0: p.error('positive rate and timeout required')
    args.output.mkdir(parents=True,exist_ok=True)
    for name in cases:
        dest=args.output/(name+'.speedscope.json')
        mapping=args.output/(name+'.bodies.json')
        command=[str(args.spy),'record','--native','--rate',str(args.rate),'--format','speedscope','--output',str(dest),
            '--',sys.executable,'-m','bench.libs.program_worker',name,'--engine','recompyler','--repeats','1' if name=='selfcompile' else '64','--body-map',str(mapping)]
        with timing_lock(ROOT.parent/'TIMING.lock',ROOT.parent/'WAVE21-LIBS-PLAN.md',purpose='S94 native samples '+name,expected=300 if name=='selfcompile' else 30):
            completed=record(command,env=environment('recompyler'),timeout=args.timeout)
        child=workload_result(completed.stdout)
        row=dict(name=name,command=command,returncode=completed.returncode,workload=child,stdout=completed.stdout[-3000:],stderr=completed.stderr[-3000:])
        if completed.returncode==0 and child['status']=='ok' and dest.exists() and mapping.exists():
            row.update(status='ok',attribution=summarize(json.loads(dest.read_text()),json.loads(mapping.read_text()) if mapping.exists() else []))
        else: row['status']='unavailable'
        reports.append(row);(args.output/'index.json').write_text(json.dumps(reports,indent=2))
        print(name,row['status'],flush=True)

    return int(any(r['status']!='ok' for r in reports))


if __name__=='__main__':raise SystemExit(main())
