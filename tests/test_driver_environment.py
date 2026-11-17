"""A runtime driver must preserve the caller's library environment (S121)."""
import types
import pytest


@pytest.mark.parametrize('setting',[None,'ACTIVE','PASSIVE'])
def test_parallel_driver_preserves_caller_openmp_environment(monkeypatch,setting):
    import sys
    import importlib
    module=importlib.import_module('recompyler.lift')
    environment={'UNRELATED':'kept'}
    if setting is not None:environment['OMP_WAIT_POLICY']=setting
    before=dict(environment)
    monkeypatch.setattr(module,'os',types.SimpleNamespace(environ=environment))
    decorators=[]
    def njit(**options):
        decorators.append(options)
        return lambda fn:fn
    monkeypatch.setitem(sys.modules,'numba',types.SimpleNamespace(njit=njit,prange=range,typeof=lambda value:'same'))
    class Compiled:
        overloads={('same','same'):types.SimpleNamespace(signature=types.SimpleNamespace(return_type='double'))}
        def __call__(self,status,value):return value+1.0
    owner=types.SimpleNamespace(_compiled=Compiled(),_flag=0,_kind=lambda value:'f',original=lambda value:value)
    driver,dtype=module.Lifted._driver(owner,('T','f'),([1.0,2.0],),'parallel')
    out=[None,None];status=[0,0];driver(out,status,[1.0,2.0])
    assert out==[2.0,3.0] and status==[0,0]
    assert decorators==[{'parallel':True}]
    assert environment==before
