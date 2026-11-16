"""Characterize new S92 semantic assertions against the existing generic floor."""
import ctypes
from pathlib import Path
import sys
root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'tests'))
import test_ir_numeric_ops as cases
from test_ir_existing_frame import frame_entry
import pytest
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
cases.numeric_entry=lambda function,**options: frame_entry(function,**options)[0]
raise SystemExit(pytest.main([str(root/'tests/test_ir_numeric_ops.py'),'-q','--tb=short','-k',
    'not execution_owner and not yield_send_throw_close']))
