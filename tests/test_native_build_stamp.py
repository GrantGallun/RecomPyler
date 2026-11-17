"""An ordinary incremental native build must never advertise an obsolete stamp."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

ROOT=Path(__file__).resolve().parents[1]


def test_incremental_native_build_refreshes_stamp_and_header_dependencies(tmp_path):
    shutil.copy2(ROOT/'setup.py',tmp_path/'setup.py')
    package=tmp_path/'src/recompyler';package.mkdir(parents=True)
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
        command.build_temp='obj';command.build_lib='src';command.inplace=True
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
    # Ensure distutils sees the helper source as newer, without a blocking sleep.
    newer=helper.stat().st_mtime+5;os.utime(helper,(newer,newer))
    changed,value=build_and_read();assert value=='2'
    assert changed!=initial,'loader stamp stayed stale after native helper source changed'
    header.write_text('#define VALUE 2\n');newer=helper.stat().st_mtime+5;os.utime(header,(newer,newer))
    final,value=build_and_read()
    assert value=='3','native helper did not rebuild after its header changed'
    assert final!=changed,'loader stamp stayed stale after native header changed'

    policy.write_text('POLICY = 2\n')
    updated,value=build_and_read();assert value=='3'
    assert updated!=final,'loader stamp stayed stale after compiler/proof policy changed'
