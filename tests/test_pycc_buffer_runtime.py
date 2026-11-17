"""A real cached buffer extension can attach without NumPy or a compiler."""
import os
from pathlib import Path
import subprocess
import sys
import textwrap
import pytest


def _update(values,delta):
    values[0]+=delta
    return len(values),values[0]


def test_cached_buffer_extension_imports_and_executes_without_numpy(tmp_path):
    from numba import types
    from recompyler._pycc import CC
    cc=CC('rc_buffer_only_probe');cc.output_dir=str(tmp_path);cc.use_numpy=False
    signature=types.Tuple((types.int64,types.float64))(types.MemoryView(types.float64,1,'C'),types.float64)
    cc.export('update',signature)(_update);cc.compile()
    script=textwrap.dedent("""
        import array,sys
        sys.path.insert(0,sys.argv[1])
        class Forbidden:
            def find_spec(self,name,path=None,target=None):
                if name.split('.')[0] in ('numpy','numba','llvmlite'):
                    raise AssertionError('forbidden cached extension import: '+name)
        sys.meta_path.insert(0,Forbidden())
        compiles=[]
        def audit(event,args):
            if event=='compile':compiles.append(args[1])
        sys.addaudithook(audit)
        import rc_buffer_only_probe as artifact
        data=array.array('d',[1.5,2.5])
        assert artifact.update(memoryview(data),2.0)==(2,3.5)
        assert data.tolist()==[3.5,2.5]
        assert not {'numpy','numba','llvmlite'}.intersection(sys.modules)
        assert compiles==[],compiles
        print('buffer-native-exact')
    """)
    p=subprocess.run([sys.executable,'-I','-S','-c',script,str(tmp_path)],capture_output=True,text=True,timeout=30,
                     creationflags=0x4000|0x08000000 if os.name=='nt' else 0)
    assert p.returncode==0,p.stdout+p.stderr
    assert 'buffer-native-exact' in p.stdout


@pytest.mark.parametrize('kind',['array','array-return','object','complex','nested-complex'])
def test_numpy_free_mode_refuses_numpy_or_object_export_contracts(kind):
    from numba import types
    from recompyler._pycc import CC
    cc=CC('rc_invalid_buffer_contract');cc.use_numpy=False
    array=types.float64[::1]
    signature={'array':types.float64(array),'array-return':array(types.float64),'object':types.pyobject(types.float64),
               'complex':types.complex128(types.complex128),
               'nested-complex':types.complex128(types.Tuple((types.int64,types.complex128)))}[kind]
    cc.export('invalid',signature)(lambda value:value)
    with pytest.raises(ValueError,match='NumPy-free'):
        cc._get_mixin_defines()


def test_numpy_free_complex_conversion_is_declined_before_native_publication(tmp_path):
    script=textwrap.dedent("""
        import sys
        from numba import types
        from recompyler._pycc import CC
        cc=CC('rc_unsafe_complex_probe');cc.output_dir=sys.argv[1];cc.use_numpy=False
        cc.export('identity',types.complex128(types.complex128))(lambda value:value)
        try:cc.compile()
        except ValueError as exc:assert 'NumPy-free' in str(exc)
        else:
            import rc_unsafe_complex_probe
            for value in (1.0,1):assert rc_unsafe_complex_probe.identity(value)==complex(value)
            raise AssertionError('unsafe complex export was published')
        print('unsafe-complex-declined')
    """)
    p=subprocess.run([sys.executable,'-c',script,str(tmp_path)],capture_output=True,text=True,timeout=30,
                     creationflags=0x4000|0x08000000 if os.name=='nt' else 0)
    assert p.returncode==0,p.stdout+p.stderr
    assert 'unsafe-complex-declined' in p.stdout
    assert not list(tmp_path.glob('rc_unsafe_complex_probe*'))
