"""Run the final union once and seal the exact tested source and test tree."""
from pathlib import Path
import argparse,hashlib,json,subprocess,sys
from freeze_build_step0 import inventory,write,D,R,W

def main():
 p=argparse.ArgumentParser();p.add_argument('--output',type=Path,required=True);p.add_argument('--lock-label',required=True);o=p.parse_args()
 owner=(W/'TIMING.lock/owner.txt').read_text();assert 'wave16-inplace' in owner and 'purpose: '+o.lock_label+'\n' in owner
 output=o.output.resolve();assert output.is_relative_to(D) and not output.exists();output.mkdir()
 frozen=dict(source=inventory(R/'src'),tests=inventory(R/'tests'),harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
 write(output/'freeze.json',frozen)
 command=[sys.executable,'-m','pytest','tests','-q','--basetemp',str(output/'pytest-temp')]
 try:
  child=subprocess.run(command,cwd=R)
  assert child.returncode==0,('Union failed',child.returncode)
  assert frozen==dict(source=inventory(R/'src'),tests=inventory(R/'tests'),harness_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
  write(output/'complete.json',dict(complete=True,lock_label=o.lock_label,command=command,freeze_sha256=hashlib.sha256((output/'freeze.json').read_bytes()).hexdigest(),source=frozen['source'],tests=frozen['tests']))
 except BaseException as exc:
  write(output/'FAILED.json',dict(error=type(exc).__name__+': '+str(exc),aggregate_eligible=False));raise
if __name__=='__main__':main()
