"""The canonical structure-lowered frame DLL must not retain compiler pointers."""
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize('structures,owned', [(False,False),(True,False),(True,True)])
def test_nbody_structure_frame_dll_first_call_is_exact(tmp_path, structures, owned):
    from bench.libs.programs import manifest
    from recompyler.ir import build
    from recompyler.ir.lower_llvm import lower
    from recompyler.ir.structure_lowerings import StructureCalls
    from recompyler.ir.symbols import CPythonSymbols
    from recompyler import _structure_ops_native
    from recompyler.libraries.native_dll import build_native_dll
    function = manifest('train')['nbody'].prepare()
    calls = StructureCalls(CPythonSymbols(), _structure_ops_native) if structures else None
    body = lower(build(function), frame_entry=True, structure_calls=calls,
                 owned_readonly_loops=owned)
    path = tmp_path / 'nbody.dll'
    build_native_dll({'run': (function, body)}, path, counted=True)
    root = Path(__file__).resolve().parents[1]
    script = '''import ctypes,faulthandler,json,sys
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
faulthandler.enable()
from bench.libs.programs import manifest
from bench.libs.workloads import output_digest
from recompyler import _rploader
function=manifest('train')['nbody'].prepare()
handle=_rploader.attach(function,sys.argv[1],'run')
assert handle is not None and handle.active
library=ctypes.WinDLL(sys.argv[1]);hits=library.Recompyler_EntryHits
hits.argtypes=[ctypes.c_size_t];hits.restype=ctypes.c_uint64
before=hits(0)
actual=output_digest(function())
handle.close()
expected=output_digest(function())
assert actual==expected and hits(0)==before+1
print(json.dumps(dict(digest=actual,hits=hits(0)-before)))
'''
    result = subprocess.run([sys.executable,'-P','-c',script,str(path)],
                            capture_output=True,text=True,timeout=60,
                            creationflags=0x08004000,
                            env=dict(os.environ, PYTHON_JIT='1',
                                     PYTHONPATH=str(root/'src')+';'+str(root)))
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['hits'] == 1
