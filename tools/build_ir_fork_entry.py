"""Build only the optional fork backend in this checkout; never install."""
import ctypes
import py_compile
import sys
from setuptools import Extension, setup
if not getattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative', None):
    raise RuntimeError('build with the RecomPyler CPython fork')
ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
setup(name='recompyler-ir-fork-entry-local',
      ext_modules=[Extension('recompyler.ir._fork_entry_native', ['src/recompyler/ir/_fork_entry_native.c'],
                             depends=['src/recompyler/ir/_typed_warm.h',
                                      'src/recompyler/ir/_typed_warm_bindings.h'],
                             libraries=['bcrypt'] if sys.platform == 'win32' else [])],
      script_args=['build_ext','--build-lib','src','--build-temp','.cache/ir-fork-entry/obj'])

# The worker sets PYTHONDONTWRITEBYTECODE during runs. Prepare this package
# initializer now so the warm import can reuse it.
py_compile.compile('src/recompyler/ir/__init__.py', doraise=True)
