"""Build the neutral benchmark counter locally; no installation or downloads."""
import ctypes
import os
from pathlib import Path
from setuptools import Extension,setup
ROOT=Path(__file__).resolve().parents[1]
os.chdir(ROOT)
if os.name=='nt':ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
setup(name='recompyler-bench-account-local',ext_modules=[Extension('bench.libs._account_native',['bench/libs/_account_native.c'])],
    script_args=['build_ext','--build-lib','.', '--build-temp','.cache/build/bench-account'])
