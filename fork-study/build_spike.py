"""Build the read-only native-floor comparator entirely inside this clone."""
import ctypes
import hashlib
import json
from pathlib import Path
import subprocess
import sys
ROOT=Path(__file__).resolve().parents[1]
if not getattr(ctypes.pythonapi,'PyUnstable_RPCode_SetNative',None):
    raise RuntimeError('use the fork environment')
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
reference=ROOT.parent/'claude-spike-native-floor/rpspike.c'
source=reference.read_bytes()
target=ROOT/'fork-study/runtime-spike';stage=target/'source';stage.mkdir(parents=True,exist_ok=True)
(target/'.gitignore').write_text('*\n')
(stage/'rpspike.c').write_bytes(source)
# Relative source names avoid setuptools writing obj/lib/exp beside an absolute
# source path. Every generated file stays below the ignored local build folder.
command=[sys.executable,'-c',"from setuptools import Extension,setup; setup(name='local-floor-comparator',ext_modules=[Extension('rpspike',['rpspike.c'])],script_args=['build_ext','--build-lib','..','--build-temp','obj'])"]
subprocess.run(command,cwd=stage,check=True,creationflags=0x08004000)
(target/'source.json').write_text(json.dumps({'reference':str(reference),'sha256':hashlib.sha256(source).hexdigest()},indent=2))
