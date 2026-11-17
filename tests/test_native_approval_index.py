"""The native approval index selects modules before Python delivery imports."""
import os
from pathlib import Path
import subprocess
import sys
import pytest

ROOT=Path(__file__).resolve().parents[1]
MAGIC=b'RecompylerApprovedV1\n'


def index_bytes(*modules,stamp=None):
    from recompyler import _rploader
    stamp=_rploader.build_stamp().encode('ascii') if stamp is None else stamp
    return MAGIC+stamp+b'\n'+b''.join(name+b'\n' for name in modules)


def test_native_index_returns_only_the_sorted_approved_module_snapshot(tmp_path):
    from recompyler import _rploader
    index=tmp_path/'approved.rpi'
    index.write_bytes(index_bytes(b'__main__',b'json.encoder',b'package._core2'))
    assert _rploader.approved_modules(index)==('__main__','json.encoder','package._core2')
    index.write_bytes(index_bytes(b'tomllib'))
    assert _rploader.approved_modules(str(index))==('tomllib',)


@pytest.mark.parametrize('case',[
    'missing','empty','header-only','stale-stamp','bad-magic','short-stamp','truncated-stamp',
    'truncated-module','duplicate','unsorted','empty-module','leading-dot','trailing-dot',
    'empty-segment','digit-first','digit-segment','space','nul','non-ascii','crlf','oversized','too-many',
])
def test_native_index_misses_and_malformed_snapshots_fail_closed(tmp_path,case):
    from recompyler import _rploader
    index=tmp_path/'approved.rpi'
    if case=='missing':
        assert _rploader.approved_modules(index)==()
        return
    payload=index_bytes(b'json')
    if case=='empty':payload=b''
    elif case=='header-only':payload=index_bytes()
    elif case=='stale-stamp':payload=index_bytes(b'json',stamp=b'0'*64)
    elif case=='bad-magic':payload=b'unknown\n'+payload[len(MAGIC):]
    elif case=='short-stamp':payload=index_bytes(b'json',stamp=b'0'*63)
    elif case=='truncated-stamp':payload=payload[:len(MAGIC)+60]
    elif case=='truncated-module':payload=payload[:-1]
    elif case=='duplicate':payload=index_bytes(b'json',b'json')
    elif case=='unsorted':payload=index_bytes(b'tomllib',b'json')
    elif case=='empty-module':payload=index_bytes(b'')
    elif case=='leading-dot':payload=index_bytes(b'.json')
    elif case=='trailing-dot':payload=index_bytes(b'json.')
    elif case=='empty-segment':payload=index_bytes(b'json..encoder')
    elif case=='digit-first':payload=index_bytes(b'1json')
    elif case=='digit-segment':payload=index_bytes(b'json.1core')
    elif case=='space':payload=index_bytes(b'json encoder')
    elif case=='nul':payload=index_bytes(b'json\x00encoder')
    elif case=='non-ascii':payload=index_bytes('caf\u00e9'.encode('utf-8'))
    elif case=='crlf':payload=payload.replace(b'\n',b'\r\n')
    elif case=='oversized':payload=index_bytes(b'x'*65536)
    elif case=='too-many':payload=index_bytes(*(f'm{i:04d}'.encode('ascii') for i in range(4097)))
    index.write_bytes(payload)
    assert _rploader.approved_modules(index)==()


@pytest.mark.parametrize('value',[None,1,b'bytes-path','embedded\x00nul'])
def test_native_index_rejects_invalid_text_paths(value):
    from recompyler import _rploader
    with pytest.raises((TypeError,ValueError)):
        _rploader.approved_modules(value)


def test_empty_native_index_startup_imports_no_hook_cache_or_compiler(tmp_path):
    index=tmp_path/'approved.rpi'
    index.write_bytes(index_bytes())
    script=r'''
import sys
sys.path.insert(0,sys.argv[1])
forbidden=('recompyler.libraries','recompyler.ir','recompyler.heap','recompyler.lift','recompyler._pycc','numpy','numba','llvmlite','pathlib','json')
class Block:
    def find_spec(self,name,path=None,target=None):
        assert not any(name==n or name.startswith(n+'.') for n in forbidden),name
sys.meta_path.insert(0,Block())
compiles=[]
def audit(event,args):
    if event=='compile':compiles.append(args[1])
sys.addaudithook(audit)
from recompyler import _rploader
before=tuple(sys.meta_path)
assert _rploader.approved_modules(sys.argv[2])==()
assert tuple(sys.meta_path)==before
assert compiles==[],compiles
assert not any(n==f or n.startswith(f+'.') for n in sys.modules for f in forbidden)
print('empty-index-no-delivery-imports')
'''
    result=subprocess.run([sys.executable,'-I','-S','-c',script,str(ROOT/'src'),str(index)],
        text=True,capture_output=True,timeout=20,creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'empty-index-no-delivery-imports' in result.stdout
