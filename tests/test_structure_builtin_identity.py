"""Builtin specialization authenticates the interpreter callable, not metadata."""
import os
from pathlib import Path
import subprocess
import sys

PROBE = "import builtins\nimport ctypes\nimport importlib\nimport operator\nimport sys\nimport types\nimport numba\nimport llvmlite.ir\nimport llvmlite.binding\nfrom recompyler import heap, _managed_native, _structures, _call_bridge\nassert 'recompyler._structure_ops' not in sys.modules\n\nclass Definition(ctypes.Structure):\n    _fields_=[('name',ctypes.c_char_p),('function',ctypes.c_void_p),('flags',ctypes.c_int),('doc',ctypes.c_char_p)]\nget_function=ctypes.PYFUNCTYPE(ctypes.c_void_p,ctypes.py_object)(('PyCFunction_GetFunction',ctypes.pythonapi))\nget_flags=ctypes.PYFUNCTYPE(ctypes.c_int,ctypes.py_object)(('PyCFunction_GetFlags',ctypes.pythonapi))\nmake_function=ctypes.PYFUNCTYPE(ctypes.py_object,ctypes.POINTER(Definition),ctypes.py_object,ctypes.py_object)(('PyCFunction_NewEx',ctypes.pythonapi))\nreplacement=types.ModuleType('builtins')\nreplacement.__dict__.update(vars(builtins))\ndefinition=Definition(b'isinstance',get_function(operator.is_),get_flags(operator.is_),None)\naction=make_function(ctypes.byref(definition),replacement,'builtins')\nreplacement.isinstance=action\nsys.modules['builtins']=replacement\ntry:\n    ops=importlib.import_module('recompyler._structure_ops')\nfinally:\n    sys.modules['builtins']=builtins\n\ndef invoke(action,value,kind):\n    return action(value,kind)\n\nregion=heap.lift_structures(invoke,callees=())\nassert region.run is not None,region.problem\nexpected=invoke(action,42,int)\nactual=region(action,42,int)\nassert expected is False\nassert actual is expected, (expected,actual)\nassert region.compiled_calls==1 and region.fallback_calls==0\n"

def test_metadata_compatible_builtin_alias_keeps_its_actual_behavior(tmp_path):
    child=tmp_path/'builtin_identity.py'
    child.write_text(PROBE)
    env=os.environ.copy()
    env['PYTHONPATH']=str(Path(__file__).resolve().parents[1]/'src')
    result=subprocess.run([sys.executable,str(child)],env=env,capture_output=True,text=True,timeout=120)
    assert result.returncode==0,result.stdout+result.stderr
