"""The matrix observer must detect defects before it can certify coverage."""
from pathlib import Path
import sys
import types
import pytest
R=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(R/'matrix'));sys.path.insert(0,str(R/'src'))
import run_matrix as matrix
from catalogue import Case

def test_oracle_preserves_result_argument_aliasing():
    state=types.SimpleNamespace(EVENTS=[],COUNTER=0)
    a=matrix.outcome(lambda x:x,([1,2],),state)
    b=matrix.outcome(lambda x:list(x),([1,2],),state)
    assert a!=b

def test_oracle_checks_state_and_exception_context():
    state=types.SimpleNamespace(EVENTS=[],COUNTER=0)
    def a(x):state.EVENTS.append(1);return x
    assert matrix.outcome(a,(3,),state)!=matrix.outcome(lambda x:x,(3,),state)
    def implicit(x):
        try:raise TypeError('inner')
        except TypeError:raise ValueError('outer')
    def suppressed(x):
        try:raise TypeError('inner')
        except TypeError:raise ValueError('outer') from None
    assert matrix.outcome(implicit,(3,),state)!=matrix.outcome(suppressed,(3,),state)

def test_oracle_refuses_unknown_opaque_result():
    with pytest.raises(TypeError,match='stable projection'):matrix.freeze(object())

@pytest.mark.parametrize('native,verdict',[(True,'wrong'),(False,'crash')])
def test_wrong_wrapper_cannot_become_a_decline(monkeypatch,native,verdict):
    class Wrapper:
        compiled_calls=0
        def __call__(self,*a,**k):
            if native:self.compiled_calls+=1
            return 999
    monkeypatch.setattr(matrix.profiler,'test_candidate',lambda *a,**k:dict(status='verified',_lifted=Wrapper()))
    row=matrix.run_case(Case('harness.wrong','harness','return x+1'))
    assert row['verdict']==verdict,row

def test_swallowed_lifter_compilation_error_is_visible(monkeypatch):
    module=__import__('recompyler.lift',fromlist=['Lifted'])
    from numba.core.errors import TypingError
    def broken(self,*a,**k):raise TypingError('matrix injected backend error')
    monkeypatch.setattr(module.Lifted,'_run',broken)
    row=matrix.run_case(Case('harness.swallowed','harness','return x+1'))
    assert row['verdict']=='crash' and row.get('internal_errors'),row
    assert 'matrix injected' in row['reason']

def test_generator_draining_uses_native_adapter():
    class Region:
        compiled_calls=0
        def original(self,x):yield x
        def values(self,args):self.compiled_calls+=1;return [args[0]]
    region=Region();got=matrix.native_callable(region)(3)
    assert matrix.freeze(got)==matrix.freeze(matrix.Yielded([3],True,False,None))
    assert region.compiled_calls==1
