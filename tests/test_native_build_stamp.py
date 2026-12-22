"""An ordinary incremental native build must never advertise an obsolete stamp."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import pytest

ROOT=Path(__file__).resolve().parents[1]


def _build_tree(tmp_path):
    shutil.copy2(ROOT / 'setup.py', tmp_path / 'setup.py')
    package = tmp_path / 'src/recompyler'
    (package / 'ir').mkdir(parents=True)
    # The patched interpreter loads this module as part of setup.py.
    shutil.copy2(ROOT / 'src/recompyler/ir/_fork_entry_build.py', package / 'ir')
    return package


@pytest.mark.parametrize('source_present',[True,False])
def test_incremental_native_build_refreshes_stamp_and_header_dependencies(tmp_path,source_present):
    package = _build_tree(tmp_path)
    (package/'__init__.py').write_text('')
    policy=package/'compiler.py';policy.write_text('POLICY = 1\n')
    loader=package/'_rploader.c'
    loader.write_text(r'''#include <Python.h>
static PyObject *stamp(PyObject *m,PyObject *x){return PyUnicode_FromString(RECOMPYLER_RUNTIME_STAMP);}
static PyMethodDef methods[]={{"build_stamp",stamp,METH_NOARGS,NULL},{NULL}};
static PyModuleDef module={PyModuleDef_HEAD_INIT,"_rploader",NULL,-1,methods};
PyMODINIT_FUNC PyInit__rploader(void){return PyModule_Create(&module);}
''')
    header=package/'value.h';header.write_text('#define VALUE 1\n')
    helper=package/'_helper.c'
    helper_source=r'''#include <Python.h>
#include "value.h"
static PyModuleDef module={PyModuleDef_HEAD_INIT,"_helper",NULL,-1,NULL};
PyMODINIT_FUNC PyInit__helper(void){PyObject *m=PyModule_Create(&module);if(m)PyModule_AddIntConstant(m,"value",VALUE + EXTRA);return m;}
'''
    helper.write_text('#define EXTRA 0\n'+helper_source)
    script=textwrap.dedent('''
        import runpy,setuptools
        from setuptools import Distribution,Extension
        captured={};setuptools.setup=lambda **kw:captured.update(kw)
        runpy.run_path('setup.py')
        extensions=[Extension('recompyler._rploader',['src/recompyler/_rploader.c']),
                    Extension('recompyler._helper',['src/recompyler/_helper.c'])]
        distribution=Distribution({'ext_modules':extensions,'package_dir':{'':'src'}})
        command=captured['cmdclass']['build_ext'](distribution)
        command.build_temp='obj';command.build_lib='lib';command.inplace=True
        command.ensure_finalized();command.run()
    ''')
    def python(source):
        env=dict(os.environ);env.pop('PYTHONPATH',None)
        result=subprocess.run([sys.executable,'-c',source],cwd=tmp_path,env=env,capture_output=True,text=True,timeout=60,
            creationflags=0x4000|0x08000000 if os.name=='nt' else 0)
        assert result.returncode==0,result.stdout+result.stderr
        return result.stdout
    def build_and_read():
        python(script)
        return python("import sys;sys.path.insert(0,'src');from recompyler import _rploader,_helper;print(_rploader.build_stamp(),_helper.value)").strip().split()
    initial,value=build_and_read();assert value=='1'
    helper.write_text('#define EXTRA 1\n'+helper_source)
    def mark_changed(path):
        # Base the edit on actual build products. Under load the previous
        # build can take longer than a fixed offset from its source time.
        newest = max(p.stat().st_mtime for p in tmp_path.rglob('*') if p.is_file())
        os.utime(path, (newest + 5, newest + 5))

    mark_changed(helper)
    changed,value=build_and_read();assert value=='2'
    assert changed!=initial,'loader stamp stayed stale after native helper source changed'
    header.write_text('#define VALUE 2\n')
    mark_changed(header)
    final,value=build_and_read()
    assert value=='3','native helper did not rebuild after its header changed'
    assert final!=changed,'loader stamp stayed stale after native header changed'

    policy.write_text('POLICY = 2\n')
    updated,value=build_and_read();assert value=='3'
    assert updated!=final,'loader stamp stayed stale after compiler/proof policy changed'


    # Cached build_lib output must not be copied back after a failed rebuild,
    # even if the previous in-place extension was removed.
    if not source_present:
        for binary in package.glob('_helper*.pyd'):
            binary.unlink()
        assert list((tmp_path/'lib/recompyler').glob('_helper*.pyd'))
        assert not list(package.glob('_helper*.pyd'))
    # A current policy stamp cannot certify an obsolete optional native helper.
    helper.write_text('#error literal native helper rebuild failure\n'+helper_source)
    mark_changed(helper)
    optional_script=script.replace(
        "Extension('recompyler._helper',['src/recompyler/_helper.c'])",
        "Extension('recompyler._helper',['src/recompyler/_helper.c'],optional=True)")
    env=dict(os.environ);env.pop('PYTHONPATH',None)
    failed=subprocess.run([sys.executable,'-c',optional_script],cwd=tmp_path,env=env,
        capture_output=True,text=True,timeout=45,creationflags=0x08004000 if os.name=='nt' else 0)
    assert failed.returncode!=0,'optional helper rebuild succeeded while an obsolete native helper remained certified by a new loader stamp'


def test_optional_native_first_build_can_use_source_fallback(tmp_path):
    package = _build_tree(tmp_path)
    (package/'__init__.py').write_text('VALUE = 71\n')
    (package/'_helper.c').write_text('#error literal optional first build failure\n')
    script=textwrap.dedent("""
        import runpy,setuptools
        from setuptools import Distribution,Extension
        captured={};setuptools.setup=lambda **kw:captured.update(kw)
        runpy.run_path('setup.py')
        extension=Extension('recompyler._helper',['src/recompyler/_helper.c'],optional=True)
        command=captured['cmdclass']['build_ext'](Distribution({'ext_modules':[extension],'package_dir':{'':'src'}}))
        command.build_temp='obj';command.build_lib='lib';command.inplace=True
        command.ensure_finalized();command.run()
        import sys
        sys.path.insert(0,'src')
        import recompyler
        assert recompyler.VALUE==71
    """)
    env=dict(os.environ);env.pop('PYTHONPATH',None)
    result=subprocess.run([sys.executable,'-c',script],cwd=tmp_path,env=env,
        capture_output=True,text=True,timeout=45,creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert not list(package.glob('_helper*.pyd'))
