"""Public inactive startup never loads delivery machinery."""
import os
from pathlib import Path
import subprocess
import sys
import pytest
ROOT=Path(__file__).resolve().parents[1]

@pytest.mark.parametrize('index_kind',['missing','empty','unrelated'])
def test_public_startup_defers_delivery_until_approved_module_import(tmp_path,index_kind):
    from recompyler import _rploader
    if index_kind!='missing':
        modules=b'never_imported_fixture\n' if index_kind=='unrelated' else b''
        (tmp_path/'approved.rpi').write_bytes(b'RecompylerApprovedV1\n'+_rploader.build_stamp().encode()+b'\n'+modules)
    script="""import sys
sys.path.insert(0,sys.argv[1])
forbidden=('recompyler.libraries','recompyler.ir','recompyler.heap','recompyler.lift','numpy','numba','llvmlite','pathlib','json')
class Block:
 def find_spec(self,name,path=None,target=None):
  assert not any(name==n or name.startswith(n+'.') for n in forbidden),name
sys.meta_path.insert(0,Block())
import recompyler
before=tuple(sys.meta_path)
session=recompyler.enable(cache_dir=sys.argv[2])
assert session.installation_snapshot()==(0,[])
assert session.process_function(lambda:None) is not None
import math
recompyler.disable()
assert tuple(sys.meta_path)==before
assert not any(n==f or n.startswith(f+'.') for n in sys.modules for f in forbidden)
print('inactive-exact')
"""
    result=subprocess.run([sys.executable,'-I','-S','-c',script,str(ROOT/'src'),str(tmp_path)],
        text=True,capture_output=True,timeout=20,creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr



def test_approved_filter_preserves_an_earlier_custom_importer(tmp_path,monkeypatch):
    import importlib.abc,importlib.util,types
    import recompyler
    from recompyler import _rploader
    name='approved_custom_fixture'
    (tmp_path/(name+'.py')).write_text("value='path-finder'\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    (tmp_path/'approved.rpi').write_bytes(b'RecompylerApprovedV1\n'+_rploader.build_stamp().encode()+b'\n'+name.encode()+b'\n')
    class Loader(importlib.abc.Loader):
        def create_module(self,spec):return None
        def exec_module(self,module):module.value='custom'
    class Finder(importlib.abc.MetaPathFinder):
        def find_spec(self,fullname,path=None,target=None):
            return importlib.util.spec_from_loader(fullname,Loader()) if fullname==name else None
    finder=Finder();monkeypatch.setattr(sys,'meta_path',[finder,*sys.meta_path])
    session=recompyler.enable(cache_dir=tmp_path)
    try:
        assert importlib.import_module(name).value=='custom'
        assert session._session is None,'approved filter bypassed an earlier custom importer'
    finally:recompyler.disable();sys.modules.pop(name,None)
