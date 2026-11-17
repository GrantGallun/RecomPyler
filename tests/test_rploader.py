"""Linked native artifacts attach without importing a Python compiler runtime."""
import ctypes
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap
import weakref
import pytest

ROOT=Path(__file__).resolve().parents[1]


def identity(value):return value


def callback(value):return value()


def _loader():
    from recompyler import _rploader
    return _rploader


def test_native_loader_exposes_build_stamp_and_code_digest():
    loader=_loader()
    assert isinstance(loader.build_stamp(),str) and len(loader.build_stamp())==64
    assert len(loader.code_digest(identity.__code__))==32


@pytest.fixture(scope='module')
def artifact(tmp_path_factory):
    loader=_loader()
    from setuptools import Distribution,Extension
    from setuptools.command.build_ext import build_ext
    folder=tmp_path_factory.mktemp('linked-native-artifact')
    def entry(name,fn,body):
        digest=','.join(str(n) for n in loader.code_digest(fn.__code__))
        return '{sizeof(RecompylerEntryV1),5,"'+name+'",{'+digest+'},(void*)'+body+',NULL,NULL}'
    source=folder/'artifact.c'
    source.write_text(r'''#include <Python.h>
#include "native_artifact.h"
static unsigned long long hits=0;
static PyObject *identity_body(PyObject *fn,PyObject *const *args,size_t n,PyObject *names,vectorcallfunc saved){
    if(PyVectorcall_NARGS(n)!=1 || names)return saved(fn,args,n,names);
    ++hits;return Py_NewRef(args[0]);
}
static PyObject *forward_body(PyObject *fn,PyObject *const *args,size_t n,PyObject *names,vectorcallfunc saved){
    return saved(fn,args,n,names);
}
__declspec(dllexport) unsigned long long Recompyler_TestHits(void){return hits;}
static RecompylerEntryV1 entries[]={'''+entry('identity',identity,'identity_body')+','+entry('callback',callback,'forward_body')+r'''};
static RecompylerArtifactV1 manifest={sizeof(RecompylerArtifactV1),1,"'''+loader.build_stamp()+r'''",2,entries};
__declspec(dllexport) const RecompylerArtifactV1 *Recompyler_ArtifactV1(void){return &manifest;}
PyMODINIT_FUNC PyInit_rp_artifact_fixture(void){PyErr_SetString(PyExc_AssertionError,"artifact PyInit must never execute");return NULL;}
''')
    ext=Extension('rp_artifact_fixture',[str(source)],include_dirs=[str(ROOT/'src/recompyler')])
    dist=Distribution({'ext_modules':[ext]});command=build_ext(dist)
    command.build_lib=str(folder);command.build_temp=str(folder/'obj');command.ensure_finalized();command.run()
    return Path(command.get_ext_fullpath('rp_artifact_fixture')).resolve()


def run_isolated(script,*args):
    p=subprocess.run([sys.executable,'-B','-I','-S','-c',textwrap.dedent(script),str(ROOT/'src'),*map(str,args)],
        capture_output=True,text=True,timeout=30,creationflags=0x4000|0x08000000 if os.name=='nt' else 0)
    assert p.returncode==0,p.stdout+p.stderr
    return p.stdout


def test_real_dll_attaches_without_compiler_imports_or_runtime_compile(artifact):
    out=run_isolated('''
        import sys,ctypes,weakref,gc
        sys.path.insert(0,sys.argv[1])
        def identity(value):return value
        forbidden=('recompyler.heap','recompyler.lift','recompyler._pycc','recompyler.ir','numpy','numba','llvmlite')
        class Block:
            def find_spec(self,name,path=None,target=None):
                assert not any(name==n or name.startswith(n+'.') for n in forbidden),name
        sys.meta_path.insert(0,Block())
        compiles=[]
        def audit(event,args):
            if event=='compile':compiles.append(args)
        sys.addaudithook(audit)
        from recompyler import _rploader
        handle=_rploader.attach(identity,sys.argv[2],'identity')
        assert handle is not None and handle.active
        library=ctypes.WinDLL(sys.argv[2]);library.Recompyler_TestHits.restype=ctypes.c_ulonglong
        before=library.Recompyler_TestHits()
        marker=object()
        for _ in range(23):assert identity(marker) is marker
        assert library.Recompyler_TestHits()==before+23
        assert identity(value=marker) is marker
        assert library.Recompyler_TestHits()==before+23
        assert 'recompyler.ir' not in sys.modules
        assert not compiles,compiles
        ref=weakref.ref(identity);del identity;gc.collect();assert ref() is None
        assert not handle.active
        handle.close()
        assert not any(n==f or n.startswith(f+'.') for n in sys.modules for f in forbidden if f!='recompyler.ir')
        print('native-exact-no-compiler')
    ''',artifact)
    assert 'native-exact-no-compiler' in out


def test_mismatched_code_installs_nothing(artifact):
    loader=_loader()
    def identity(value):return value+1
    assert loader.attach(identity,str(artifact),'identity') is None
    assert identity(3)==4
    assert loader.attach(identity,str(artifact),'absent') is None
    assert loader.attach(identity,str(artifact)+'.missing','identity') is None


def test_owner_stays_pinned_while_source_callback_closes_handle(artifact):
    loader=_loader()
    from types import FunctionType
    fn=FunctionType(callback.__code__,globals())
    handle=loader.attach(fn,str(artifact),'callback')
    assert handle is not None and handle.active
    assert fn(lambda:(handle.close(),42)[1])==42
    assert not handle.active
    assert fn(lambda:43)==43


def test_canonical_entry_module_is_reused_and_observers_restore_source(artifact):
    loader=_loader()
    from types import FunctionType
    fn=FunctionType(identity.__code__,globals())
    handle=loader.attach(fn,str(artifact),'identity')
    assert handle is not None and handle.active
    native=sys.modules['recompyler.ir._entry_native']
    from recompyler.ir import _entry_native
    assert _entry_native is native
    seen=[]
    def trace(frame,event,arg):
        if frame.f_code is fn.__code__:seen.append(event)
        return trace
    try:
        sys.settrace(trace);assert fn(42)==42
    finally:sys.settrace(None)
    assert 'call' in seen and not handle.active
    handle.close()


def test_relocated_prebuilt_package_and_artifact_need_no_build_tools(artifact,tmp_path):
    import compileall
    from py_compile import PycInvalidationMode
    package=tmp_path/'src/recompyler';shutil.copytree(ROOT/'src/recompyler',package,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    prefix=sys.pycache_prefix
    try:
        sys.pycache_prefix=None
        assert compileall.compile_dir(str(package),quiet=1,invalidation_mode=PycInvalidationMode.CHECKED_HASH)
    finally:sys.pycache_prefix=prefix
    target=tmp_path/artifact.name;shutil.copy2(artifact,target)
    out=run_isolated('''
        import sys
        sys.path[:]=[sys.argv[2],*[p for p in sys.path if 'site-packages' not in p]]
        def identity(value):return value
        class Block:
            def find_spec(self,name,path=None,target=None):
                assert name.split('.')[0] not in ('numpy','numba','llvmlite','setuptools','distutils'),name
                assert name not in ('recompyler.heap','recompyler.lift','recompyler.ir'),name
        sys.meta_path.insert(0,Block())
        def audit(event,args):assert event!='compile',args
        sys.addaudithook(audit)
        from recompyler import _rploader
        with _rploader.attach(identity,sys.argv[3],'identity') as handle:
            assert handle.active and identity(42)==42
        print('relocated-prebuilt-exact')
    ''',tmp_path/'src',target)
    assert 'relocated-prebuilt-exact' in out


def test_canonical_vectorcall_install_checks_expected_source_before_publication():
    from recompyler.ir import _entry_native
    def other(value):return value+1
    with pytest.raises(_entry_native.CompilationChanged):
        _entry_native.install_vectorcall_entry(identity,1,object(),other.__code__)
    assert identity(42)==42


def test_mismatched_runtime_stamp_installs_nothing(artifact,tmp_path):
    loader=_loader();old=loader.build_stamp().encode()
    data=artifact.read_bytes()
    assert old in data
    target=tmp_path/artifact.name
    target.write_bytes(data.replace(old,b'0'*64))
    assert loader.attach(identity,target,'identity') is None
    marker=object();assert identity(marker) is marker


def test_nonartifact_image_installs_nothing(tmp_path):
    loader=_loader();target=tmp_path/'not-a-library.dll';target.write_bytes(b'plain source')
    assert loader.attach(identity,target,'identity') is None


def test_function_code_mutation_invalidates_loaded_entry(artifact):
    from types import FunctionType
    fn=FunctionType(identity.__code__,globals())
    handle=_loader().attach(fn,artifact,'identity')
    assert handle is not None and handle.active
    def replacement(value):return value+1
    fn.__code__=replacement.__code__
    assert not handle.active and fn(41)==42
    handle.close()


def test_noncanonical_entry_module_is_declined_without_crash(artifact):
    out=run_isolated('''
        import sys
        sys.path.insert(0,sys.argv[1])
        def identity(value):return value
        from recompyler import _rploader
        sys.modules['recompyler.ir._entry_native']=object()
        assert _rploader.attach(identity,sys.argv[2],'identity') is None
        assert identity(42)==42
        print('noncanonical-declined')
    ''',artifact)
    assert 'noncanonical-declined' in out


def test_cached_deopt_bootstrap_uses_real_weak_plan_without_compiler_imports():
    out=run_isolated('''
        import sys,gc,weakref
        sys.path.insert(0,sys.argv[1])
        forbidden=('recompyler.ir','recompyler.heap','recompyler.lift','recompyler._pycc','numpy','numba','llvmlite')
        class Block:
            def find_spec(self,name,path=None,target=None):
                assert not any(name==n or name.startswith(n+'.') for n in forbidden),name
        sys.meta_path.insert(0,Block())
        compiles=[]
        def audit(event,args):
            if event=='compile':compiles.append(args[1])
        sys.addaudithook(audit)
        from recompyler import _rploader
        native=_rploader._load_deopt_native()
        assert native is sys.modules['recompyler.ir._deopt_native']
        assert _rploader._load_deopt_native() is native
        assert type(native.addresses()['reify']) is int and native.addresses()['reify']>0
        def source(value):return value
        code=source.__code__.replace()
        ref=weakref.ref(code)
        plan=native.plan(code,0,0,(0,),(),(0,),(0,),True)
        try:native.plan(code,0,0,(),(),(0,),(0,),True)
        except ValueError:pass
        else:raise AssertionError('invalid plan accepted')
        del code;gc.collect();assert ref() is None
        assert type(plan).__name__=='DeoptPlan'
        assert 'recompyler.ir' not in sys.modules
        assert compiles==[],compiles
        print('native-deopt-exact-no-compiler')
    ''')
    assert 'native-deopt-exact-no-compiler' in out


@pytest.mark.parametrize('poison',['object','python-module'])
def test_deopt_bootstrap_declines_noncanonical_module_and_allows_retry(poison):
    out=run_isolated('''
        import sys,types
        sys.path.insert(0,sys.argv[1])
        from recompyler import _rploader
        name='recompyler.ir._deopt_native'
        sys.modules[name]=object() if sys.argv[2]=='object' else types.ModuleType(name)
        try:_rploader._load_deopt_native()
        except ImportError:pass
        else:raise AssertionError('noncanonical deopt module accepted')
        del sys.modules[name]
        native=_rploader._load_deopt_native()
        assert _rploader._load_deopt_native() is native
        assert native.addresses()['reify']>0
        assert 'recompyler.ir' not in sys.modules
        print('native-deopt-retry-exact')
    ''',poison)
    assert 'native-deopt-retry-exact' in out



def test_loader_snapshot_empty_path_and_exact_buffer_filter_lifetimes():
    out=run_isolated("""
        import sys,gc
        sys.path.insert(0,sys.argv[1])
        import recompyler
        from recompyler import _rploader as loader
        expected={
            'schema_version':1,
            'artifact_load_calls':0,'artifact_unload_calls':0,
            'artifact_owners_live':0,'artifact_attach_successes':0,
            'arena_backing_allocations':0,'arena_backing_frees':0,
            'arena_backing_bytes_live':0,'module_filters_live':0,'buffer_kernel_calls':0,
        }
        assert loader.loader_snapshot()==expected
        assert recompyler.loader_snapshot()==expected
        assert loader.approved_modules(sys.argv[1]+'/missing.rpi')==()
        assert loader.loader_snapshot()==expected
        changed=loader.loader_snapshot();changed['module_filters_live']=999
        assert loader.loader_snapshot()==expected
        finder=loader.module_filter(('approved',),lambda *args:None)
        expected['module_filters_live']=1
        assert loader.loader_snapshot()==expected
        for _ in range(100):assert finder.find_spec('unrelated') is None
        assert loader.loader_snapshot()==expected
        del finder;gc.collect()
        expected['module_filters_live']=0
        assert loader.loader_snapshot()==expected
        try:loader.heap_buffers(0)
        except ValueError:pass
        else:raise AssertionError('invalid arena accepted')
        assert loader.loader_snapshot()==expected
        buffers=loader.heap_buffers(8)
        expected['arena_backing_allocations']=3
        expected['arena_backing_bytes_live']=97
        assert loader.loader_snapshot()==expected
        ints=buffers[1];del buffers;gc.collect()
        expected['arena_backing_frees']=2
        expected['arena_backing_bytes_live']=64
        assert loader.loader_snapshot()==expected
        ints[0]=42
        assert ints[0]==42
        del ints;gc.collect()
        expected['arena_backing_frees']=3
        expected['arena_backing_bytes_live']=0
        assert loader.loader_snapshot()==expected
        print('native-loader-counter-lifetimes-exact')
    """)
    assert 'native-loader-counter-lifetimes-exact' in out


def test_loader_snapshot_counts_real_dll_lifecycle_without_per_call_updates(artifact):
    out=run_isolated("""
        import sys,gc
        sys.path.insert(0,sys.argv[1])
        from recompyler import _rploader as loader
        def identity(value):return value
        baseline=loader.loader_snapshot()
        assert loader.attach(identity,sys.argv[2]+'.missing','identity') is None
        assert loader.loader_snapshot()==baseline
        assert loader.attach(identity,sys.argv[2],'absent') is None
        expected=dict(baseline,artifact_load_calls=1,artifact_unload_calls=1)
        assert loader.loader_snapshot()==expected
        handle=loader.attach(identity,sys.argv[2],'identity')
        assert handle is not None and handle.active
        expected.update(artifact_load_calls=2,artifact_owners_live=1,artifact_attach_successes=1)
        assert loader.loader_snapshot()==expected
        marker=object()
        for _ in range(1000):assert identity(marker) is marker
        assert loader.loader_snapshot()==expected
        handle.close();del handle;gc.collect()
        expected.update(artifact_unload_calls=2,artifact_owners_live=0)
        assert loader.loader_snapshot()==expected
        assert identity(marker) is marker
        handle=loader.attach(identity,sys.argv[2],'identity')
        assert handle is not None and handle.active
        expected.update(artifact_load_calls=3,artifact_owners_live=1,artifact_attach_successes=2)
        assert loader.loader_snapshot()==expected
        del identity;gc.collect()
        assert not handle.active
        handle.close();del handle;gc.collect()
        expected.update(artifact_unload_calls=3,artifact_owners_live=0)
        assert loader.loader_snapshot()==expected
        print('native-loader-counter-dll-exact')
    """,artifact)
    assert 'native-loader-counter-dll-exact' in out


def test_native_loader_rejects_same_module_installer_alias_before_attachment(artifact):
    out=run_isolated("""
        import sys
        sys.path.insert(0,sys.argv[1])
        def identity(value):return value
        from recompyler import _rploader
        first=_rploader.attach(identity,sys.argv[2],'identity')
        assert first is not None and first.active
        first.close()
        native=sys.modules['recompyler.ir._entry_native']
        original=native.install_vectorcall_entry
        native.install_vectorcall_entry=native._install_callback_free_entry
        before=_rploader.loader_snapshot()
        unexpected=None
        try:
            try:unexpected=_rploader.attach(identity,sys.argv[2],'identity')
            except RuntimeError as error:
                assert 'canonical native entry method' in str(error)
            else:raise AssertionError('same-module installer alias accepted an incompatible body ABI')
        finally:
            if unexpected is not None:unexpected.close()
            native.install_vectorcall_entry=original
        after=_rploader.loader_snapshot()
        assert after['artifact_owners_live']==before['artifact_owners_live']
        assert after['artifact_attach_successes']==before['artifact_attach_successes']
        assert after['artifact_load_calls']==before['artifact_load_calls']+1
        assert after['artifact_unload_calls']==before['artifact_unload_calls']+1
        retry=_rploader.attach(identity,sys.argv[2],'identity')
        try:
            assert retry is not None and retry.active
            marker=object()
            assert identity(marker) is marker
            assert identity(value=marker) is marker
        finally:retry.close()
        print('canonical-method-alias-refused-retry-exact')
    """,artifact)
    assert 'canonical-method-alias-refused-retry-exact' in out
