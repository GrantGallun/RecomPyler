"""Only indexed imports may invoke the deferred Python delivery delegate."""
import gc
import os
from pathlib import Path
import subprocess
import sys
import weakref
import pytest

ROOT=Path(__file__).resolve().parents[1]


def test_native_filter_calls_delegate_only_for_exact_approved_names():
    from recompyler import _rploader
    calls=[];marker=object()
    def delegate(name,path,target):
        calls.append((name,path,target));return marker
    finder=_rploader.module_filter(('json.encoder','our_package'),delegate)
    for name in ('json','json.decoder','json.encoder.child','our_package.child','unrelated',None,1):
        assert finder.find_spec(name) is None
    assert calls==[]
    path=[];target=object()
    assert finder.find_spec('json.encoder',path,target) is marker
    assert calls==[('json.encoder',path,target)]
    assert finder.find_spec(fullname='our_package',target=target,path=path) is marker
    assert calls[-1]==('our_package',path,target)


def test_native_filter_miss_never_hashes_or_compares_string_subclasses():
    from recompyler import _rploader
    def forbidden(*args):raise AssertionError('delegate called')
    class Name(str):
        def __hash__(self):raise AssertionError('user hash called')
        def __eq__(self,other):raise AssertionError('user equality called')
    finder=_rploader.module_filter(('json',),forbidden)
    assert finder.find_spec(Name('json')) is None


def test_native_filter_propagates_matching_callback_errors_and_releases_cycles():
    from recompyler import _rploader
    class Delegate:
        def __call__(self,*args):raise LookupError('literal delegate failure')
    callback=Delegate();ref=weakref.ref(callback)
    finder=_rploader.module_filter(('approved',),callback);callback.finder=finder
    assert finder.find_spec('unrelated') is None
    with pytest.raises(LookupError,match='literal delegate failure'):
        finder.find_spec('approved')
    del finder,callback;gc.collect();assert ref() is None


@pytest.mark.parametrize('modules,delegate',[
    ([],lambda *args:None),(('invalid.name.',),lambda *args:None),
    ((1,),lambda *args:None),(('caf\u00e9',),lambda *args:None),(('approved',),None),
])
def test_native_filter_rejects_unvalidated_modules_and_noncallable_delegate(modules,delegate):
    from recompyler import _rploader
    with pytest.raises((TypeError,ValueError)):_rploader.module_filter(modules,delegate)


@pytest.mark.parametrize('case',['missing','many','unknown','duplicate','private-constructor'])
def test_native_filter_rejects_invalid_find_spec_calls(case):
    from recompyler import _rploader
    finder=_rploader.module_filter(('approved',),lambda *args:None)
    with pytest.raises(TypeError):
        if case=='missing':finder.find_spec()
        elif case=='many':finder.find_spec('a',None,None,None)
        elif case=='unknown':finder.find_spec('a',wrong=True)
        elif case=='duplicate':finder.find_spec('a',fullname='b')
        else:type(finder)()


def test_native_filter_does_no_python_delivery_work_on_unrelated_real_import():
    script=r"""
import sys
sys.path.insert(0,sys.argv[1])
forbidden=('recompyler.libraries','recompyler.ir','recompyler.heap','recompyler.lift','recompyler._pycc','numpy','numba','llvmlite')
class Block:
    def find_spec(self,name,path=None,target=None):
        assert not any(name==n or name.startswith(n+'.') for n in forbidden),name
sys.meta_path.insert(0,Block())
compiles=[]
def audit(event,args):
    if event=='compile':compiles.append(args[1])
sys.addaudithook(audit)
from recompyler import _rploader
def forbidden_delegate(*args):raise AssertionError('unrelated import reached Python delivery')
finder=_rploader.module_filter(('one_approved_unused_module',),forbidden_delegate)
sys.meta_path.insert(0,finder)
try:
    import math
    assert math.isqrt(144)==12
finally:sys.meta_path.remove(finder)
assert compiles==[],compiles
assert not any(n==f or n.startswith(f+'.') for n in sys.modules for f in forbidden)
print('unmatched-import-no-Python-delivery')
"""
    result=subprocess.run([sys.executable,'-I','-S','-c',script,str(ROOT/'src')],
        text=True,capture_output=True,timeout=20,creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'unmatched-import-no-Python-delivery' in result.stdout
