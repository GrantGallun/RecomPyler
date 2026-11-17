"""Cached frame bodies use the existing JIT executor and native source binder."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import pytest

ROOT=Path(__file__).resolve().parents[1]
SOURCE="""def accumulate(n, /, *, delta):
    total=0
    for index in range(n):
        total+=index
    return total+delta
"""
exec(SOURCE)


@pytest.fixture(scope='module')
def frame_artifact(tmp_path_factory):
    from recompyler import _rploader
    from setuptools import Distribution,Extension
    from setuptools.command.build_ext import build_ext
    folder=tmp_path_factory.mktemp('linked-frame-artifact')
    digest=','.join(str(n) for n in _rploader.code_digest(accumulate.__code__))
    import dis
    instructions=list(dis.get_instructions(accumulate))
    entry_pc=next(op.offset for op in instructions if op.opname=='RESUME')
    branch_pcs=[op.offset for op in instructions if op.opname in ('POP_JUMP_IF_NONE','POP_JUMP_IF_NOT_NONE','POP_JUMP_IF_FALSE','POP_JUMP_IF_TRUE')]
    metadata='static uint32_t branch_pcs[]={'+(','.join(map(str,branch_pcs)) or '0')+'};\n'
    metadata+='static RecompylerFrameV1 frame={sizeof(RecompylerFrameV1),'+str(entry_pc)+','+str(len(branch_pcs))+',branch_pcs};\n'
    metadata+='static RecompylerFrameV1 bad_offset={sizeof(RecompylerFrameV1),'+str(entry_pc+2)+',0,NULL};\n'
    metadata+='static uint32_t invalid_pcs[]={1};static RecompylerFrameV1 bad_branch={sizeof(RecompylerFrameV1),'+str(entry_pc)+',1,invalid_pcs};\n'
    def entry(name,bind,frame):
        return '{sizeof(RecompylerEntryV1),3,"'+name+'",{'+digest+'},(void*)frame_body,NULL,'+bind+','+frame+'}'
    entries=','.join(entry(*parts) for parts in [('accumulate','NULL','&frame'),('bad-offset','NULL','&bad_offset'),
        ('bad-branch','NULL','&bad_branch'),('missing-metadata','NULL','NULL'),('bind-fails','bind_fail','&frame'),('bind-mutation','bind_mutation','&frame')])
    source=folder/'frame_artifact.c'
    source.write_text(r'''#define Py_BUILD_CORE_MODULE
#include <Python.h>
#include "internal/pycore_interpframe.h"
#include "native_artifact.h"
static unsigned long long hits=0;
static _Py_CODEUNIT *frame_body(_PyInterpreterFrame *frame,_PyStackRef *stack,PyThreadState *thread){
    ++hits;frame->stackpointer=stack;thread->current_executor=NULL;
    PyCodeObject *code=_PyFrame_GetCode(frame);
    return _PyCode_CODE(code)+code->_co_firsttraceable+1;
}
static PyObject *bind_fail(PyObject *fn,PyObject *entry,PyObject *heap){
    PyErr_SetString(PyExc_ValueError,"guard contract mismatch");return NULL;
}
static PyObject *bind_mutation(PyObject *fn,PyObject *entry,PyObject *heap){
    PyObject *replacement=PyDict_GetItemString(PyFunction_GetGlobals(fn),"replacement");
    if(!replacement){PyErr_SetString(PyExc_ValueError,"missing replacement");return NULL;}
    if(PyObject_SetAttrString(fn,"__code__",PyFunction_GetCode(replacement))<0)return NULL;
    return Py_NewRef(Py_None);
}
__declspec(dllexport) unsigned long long Recompyler_FrameHits(void){return hits;}
'''+metadata+r'''static RecompylerEntryV1 entries[]={'''+entries+r'''};
static RecompylerArtifactV1 manifest={sizeof(RecompylerArtifactV1),1,"'''+_rploader.build_stamp()+r'''",6,entries};
__declspec(dllexport) const RecompylerArtifactV1 *Recompyler_ArtifactV1(void){return &manifest;}
PyMODINIT_FUNC PyInit_rp_frame_fixture(void){PyErr_SetString(PyExc_AssertionError,"artifact PyInit must not execute");return NULL;}
''')
    dist=Distribution({'ext_modules':[Extension('rp_frame_fixture',[str(source)],include_dirs=[str(ROOT/'src/recompyler')])]})
    build=build_ext(dist);build.build_lib=str(folder);build.build_temp=str(folder/'obj');build.ensure_finalized();build.run()
    return Path(build.get_ext_fullpath('rp_frame_fixture')).resolve()


def run_frame(artifact,jit):
    script=SOURCE+textwrap.dedent('''
        import sys,ctypes,weakref,gc
        from types import FunctionType
        sys.path.insert(0,sys.argv[1])
        assert sys._jit.is_enabled()==(sys.argv[3]=='1')
        class Block:
            def find_spec(self,name,path=None,target=None):
                assert name.split('.')[0] not in ('numpy','numba','llvmlite','setuptools'),name
                assert name not in ('recompyler.ir','recompyler.heap','recompyler.lift','recompyler._pycc'),name
        sys.meta_path.insert(0,Block())
        compiles=[]
        def audit(event,args):
            if event=='compile':compiles.append(args[1])
        sys.addaudithook(audit)
        from recompyler import _rploader
        fn=FunctionType(accumulate.__code__,globals())
        handle=_rploader.attach(fn,sys.argv[2],'accumulate')
        if sys.argv[3]=='0':assert handle is None
        else:assert handle is not None and handle.active
        library=ctypes.WinDLL(sys.argv[2]);library.Recompyler_FrameHits.restype=ctypes.c_ulonglong
        before=library.Recompyler_FrameHits()
        for count in (0,1,5,100):assert fn(count,delta=7)==accumulate(count,delta=7)
        assert (library.Recompyler_FrameHits()>before)==(handle is not None)
        try:fn(1)
        except TypeError as got:
            try:accumulate(1)
            except TypeError as want:assert str(got)==str(want)
            else:raise AssertionError('source accepted missing keyword')
        else:raise AssertionError('native accepted missing keyword')
        ref=weakref.ref(fn);del fn;gc.collect();assert ref() is None
        if handle:assert not handle.active;handle.close()
        assert not compiles,compiles
        assert 'recompyler.ir' not in sys.modules
        print('frame-cache-exact')
    ''')
    env=dict(os.environ,PYTHON_JIT=str(jit));env.pop('PYTHONPYCACHEPREFIX',None)
    p=subprocess.run([sys.executable,'-S','-P','-c',script,str(ROOT/'src'),str(artifact),str(jit)],env=env,
        capture_output=True,text=True,timeout=30,creationflags=0x08004000 if os.name=='nt' else 0)
    assert p.returncode==0,p.stdout+p.stderr
    assert 'frame-cache-exact' in p.stdout


@pytest.mark.parametrize('jit',[0,1])
def test_cached_frame_entry_exact_binding_lifetime_and_compiler_free_load(frame_artifact,jit):
    run_frame(frame_artifact,jit)


@pytest.mark.parametrize('case',['bad-offset','bad-branch','missing-metadata','bind-fails','bind-mutation','missing-binder'])
def test_frame_decline_retires_prepared_owner_and_preserves_source(frame_artifact,case):
    script=SOURCE+textwrap.dedent('''
        import sys
        from types import FunctionType
        sys.path.insert(0,sys.argv[1])
        assert sys._jit.is_enabled()
        from recompyler import _rploader
        def replacement(n, /, *, delta):return n+delta+1000
        fn=FunctionType(accumulate.__code__,globals())
        entry=sys.argv[3]
        if entry=='missing-binder':
            sys.modules['recompyler._source_frames_native']=object();entry='accumulate'
        assert _rploader.attach(fn,sys.argv[2],entry) is None
        assert fn(5,delta=7)==(1012 if sys.argv[3]=='bind-mutation' else 17)
        if sys.argv[3]=='missing-binder':del sys.modules['recompyler._source_frames_native']
        fn.__code__=accumulate.__code__
        handle=_rploader.attach(fn,sys.argv[2],'accumulate')
        try:assert handle is not None and handle.active and fn(5,delta=7)==17
        finally:
            if handle:handle.close()
        print('frame-decline-exact')
    ''')
    env=dict(os.environ,PYTHON_JIT='1');env.pop('PYTHONPYCACHEPREFIX',None)
    p=subprocess.run([sys.executable,'-S','-P','-c',script,str(ROOT/'src'),str(frame_artifact),case],env=env,
        capture_output=True,text=True,timeout=30,creationflags=0x08004000 if os.name=='nt' else 0)
    assert p.returncode==0,p.stdout+p.stderr
    assert 'frame-decline-exact' in p.stdout
