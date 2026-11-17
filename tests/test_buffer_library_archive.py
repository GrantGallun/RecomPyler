"""Cached PIC buffer objects link into the canonical environment image."""
import dataclasses
import json
from pathlib import Path
import pytest
from test_ir_fixed_lists import program,plain_matrix,bits


@pytest.fixture
def compiled_library(tmp_path):
    from recompyler.ir.heap_buffers import lower_heap_program
    from recompyler.libraries.library_cache import LibrarySpec,LibraryArtifactCache
    from recompyler.libraries.buffer_artifacts import buffer_compiler_stamp,cache_buffer_library
    import inspect
    source=tmp_path/'source';source.mkdir();(source/'matrix.py').write_text(inspect.getsource(plain_matrix))
    spec=LibrarySpec('matrix','1',source,('matrix.py',),buffer_compiler_stamp())
    cache=LibraryArtifactCache(tmp_path/'cache');calls=[]
    def build():calls.append('compile');return (lower_heap_program(program(plain_matrix)),)
    artifact=cache_buffer_library(cache,spec,build)
    return spec,cache,artifact,calls,build


def test_actual_cached_pic_objects_link_and_run_through_native_slots(compiled_library,tmp_path):
    from recompyler import _rploader
    from recompyler.libraries.buffer_artifacts import cache_buffer_library,link_buffer_archive
    from recompyler.libraries.environment_archive import ArchiveLibrary,read_archive
    spec,cache,artifact,calls,build=compiled_library
    reused=cache_buffer_library(cache,spec,lambda:pytest.fail('cache hit compiled'))
    assert artifact==reused and calls==['compile'] and cache.counters['build_calls']==1
    assert artifact.object_bytes[:2]==b'\x64\x86'
    assert artifact.manifest['pic'] is True
    assert all(kind in (3,4,5,6,7,8,9) for kind in artifact.manifest['text_relocations'])
    archive=link_buffer_archive(tmp_path/'environment',[ArchiveLibrary(spec,artifact,('matrix',))])
    assert archive.image_path.exists() and read_archive(tmp_path/'environment').image_path==archive.image_path
    selected=archive.select('matrix',spec);assert selected['key']==artifact.key
    symbol,record=next(iter(selected['manifest']['buffer_kernels'].items()))
    call=_rploader.load_heap_kernel(archive.image_path,symbol,bytes.fromhex(record['source_digest']))
    assert bits(call())==bits(plain_matrix())
    assert archive.manifest['entries']==0 and archive.manifest['functions']=={}


def test_library_source_update_rebuilds_only_its_object(compiled_library,tmp_path):
    from recompyler.libraries.buffer_artifacts import cache_buffer_library,link_buffer_archive
    from recompyler.libraries.environment_archive import ArchiveLibrary
    spec,cache,first,calls,build=compiled_library
    other=dataclasses.replace(spec,name='other',version='2')
    second=cache_buffer_library(cache,other,build)
    before=link_buffer_archive(tmp_path/'environment',[ArchiveLibrary(spec,first,('matrix',)),ArchiveLibrary(other,second,('other',))])
    # Identical kernel symbols are deduplicated only with identical bytes and
    # descriptors; the two library identities remain distinct in the index.
    assert len(before.manifest['buffer_kernels'])==1
    moved=tmp_path/'other-source';moved.mkdir();(moved/'matrix.py').write_bytes((spec.root/'matrix.py').read_bytes())
    other=dataclasses.replace(other,root=moved)
    (spec.root/'matrix.py').write_text((spec.root/'matrix.py').read_text()+'\n# updated source closure\n')
    changed=cache_buffer_library(cache,spec,build)
    assert changed.key!=first.key
    assert cache_buffer_library(cache,other,lambda:pytest.fail('unchanged library compiled'))==second
    after=link_buffer_archive(tmp_path/'environment',[ArchiveLibrary(spec,changed,('matrix',)),ArchiveLibrary(other,second,('other',))])
    assert after.select('matrix',spec)['key']==changed.key
    assert after.select('other',other)['key']==second.key
    assert calls==['compile']*3 and before.select('matrix',spec) is None


@pytest.mark.parametrize('damage',['digest','stamp','compiler','pic','target','machine','truncated'])
def test_cached_object_contract_rejected_before_link(compiled_library,tmp_path,damage):
    from recompyler.libraries.buffer_artifacts import link_buffer_archive
    from recompyler.libraries.environment_archive import ArchiveLibrary
    from recompyler.libraries.artifacts import UnportableBody
    spec,cache,artifact,calls,build=compiled_library
    manifest=json.loads(json.dumps(artifact.manifest));data=artifact.object_bytes
    if damage=='digest':manifest['object_digest']='0'*64
    elif damage=='stamp':manifest['runtime_stamp']='wrong'
    elif damage=='compiler':manifest['compiler_stamp']='wrong'
    elif damage=='pic':manifest['pic']=False
    elif damage=='target':manifest['target']='wrong'
    elif damage=='machine':data=b'\0\0'+data[2:]
    else:data=data[:10]
    changed=dataclasses.replace(artifact,object_bytes=data,manifest=manifest)
    with pytest.raises(UnportableBody):link_buffer_archive(tmp_path/'bad',[ArchiveLibrary(spec,changed,('matrix',))])
    assert not (tmp_path/'bad'/'archive.json').exists()


def test_distinct_libraries_share_one_image_and_fresh_loader_only_runtime(compiled_library,tmp_path):
    import inspect,os,subprocess,sys
    from test_ir_fixed_lists import clipped_matrix
    from recompyler.ir.heap_buffers import lower_heap_program
    from recompyler.libraries.buffer_artifacts import cache_buffer_library,link_buffer_archive
    from recompyler.libraries.environment_archive import ArchiveLibrary
    spec,cache,artifact,calls,build=compiled_library
    source=tmp_path/'second';source.mkdir();(source/'matrix.py').write_text(inspect.getsource(clipped_matrix))
    other=dataclasses.replace(spec,name='second',root=source)
    second=cache_buffer_library(cache,other,lambda:(lower_heap_program(program(clipped_matrix)),))
    archive=link_buffer_archive(tmp_path/'environment',[ArchiveLibrary(spec,artifact,('matrix',)),ArchiveLibrary(other,second,('second',))])
    assert len(archive.manifest['buffer_kernels'])==2
    records=[]
    for fn,item in ((plain_matrix,artifact),(clipped_matrix,second)):
        symbol,record=next(iter(item.manifest['buffer_kernels'].items()))
        records.append([symbol,archive.manifest['buffer_kernels'][symbol]['slot_index'],record['source_digest'],[[part.hex() for part in row] for row in bits(fn())]])
    script='''
import json,struct,sys
sys.path.insert(0,sys.argv[1])
forbidden={'numpy','numba','llvmlite','recompyler.heap','recompyler.lift','recompyler.ir','recompyler.libraries'}
class Block:
 def find_spec(self,name,path=None,target=None):
  assert name not in forbidden and name.split('.')[0] not in forbidden,name
sys.meta_path.insert(0,Block())
compiles=[]
sys.addaudithook(lambda event,args:compiles.append(event) if event=='compile' else None)
from recompyler import _rploader
before=_rploader.loader_snapshot()
image=_rploader.open_heap_image(sys.argv[2])
assert image is not None
for name,index,digest,wanted in json.loads(sys.argv[3]):
 call=_rploader.bind_heap_kernel(image,index,name,bytes.fromhex(digest))
 for _ in range(2):
  actual=call()
  assert [[struct.pack('=d',value).hex() for value in row] for row in actual]==wanted
assert _rploader.loader_snapshot()['buffer_kernel_calls']==before['buffer_kernel_calls']+4
assert _rploader.loader_snapshot()['artifact_load_calls']==before['artifact_load_calls']+1
assert not compiles,compiles
assert not forbidden.intersection(sys.modules)
print('archive-native-exact')
'''
    root=Path(__file__).resolve().parents[1]
    for _ in range(2):
        child=subprocess.run([sys.executable,'-I','-S','-c',script,str(root/'src'),str(archive.image_path),json.dumps(records)],capture_output=True,text=True,timeout=30,creationflags=0x08004000)
        assert child.returncode==0,child.stdout+child.stderr
        assert 'archive-native-exact' in child.stdout
    assert cache.counters['build_calls']==2


def test_new_offline_cache_client_reuses_object_without_builder(compiled_library):
    import os,subprocess,sys
    spec,cache,artifact,calls,build=compiled_library
    script='''
import sys
from recompyler.libraries.library_cache import LibrarySpec,LibraryArtifactCache
from recompyler.libraries.buffer_artifacts import cache_buffer_library
spec=LibrarySpec('matrix','1',sys.argv[1],('matrix.py',),sys.argv[3])
cache=LibraryArtifactCache(sys.argv[2])
def build():raise AssertionError('second client compiled')
artifact=cache_buffer_library(cache,spec,build)
assert artifact.key==sys.argv[4]
assert cache.counters==dict(lookups=1,hits=1,misses=0,build_calls=0)
print('cache-zero-builds')
'''
    child=subprocess.run([sys.executable,'-P','-c',script,str(spec.root),str(cache.directory),spec.compiler_stamp,artifact.key],capture_output=True,text=True,timeout=30,creationflags=0x08004000,env=dict(os.environ))
    assert child.returncode==0,child.stdout+child.stderr
    assert 'cache-zero-builds' in child.stdout


@pytest.mark.parametrize('damage',['absolute_code_relocation','writable_code'])
def test_actual_coff_unsafe_code_rejected_even_with_new_content_digest(compiled_library,tmp_path,damage):
    import hashlib,struct
    from recompyler.libraries.buffer_artifacts import link_buffer_archive
    from recompyler.libraries.environment_archive import ArchiveLibrary
    from recompyler.libraries.artifacts import UnportableBody
    spec,cache,artifact,calls,build=compiled_library
    data=bytearray(artifact.object_bytes);count=struct.unpack_from('<H',data,2)[0]
    for index in range(count):
        section=20+40*index;flags=struct.unpack_from('<I',data,section+36)[0]
        if flags&0x20000000:
            if damage=='writable_code':struct.pack_into('<I',data,section+36,flags|0x80000000)
            else:
                relocations=struct.unpack_from('<I',data,section+24)[0]
                assert struct.unpack_from('<H',data,section+32)[0]>0
                struct.pack_into('<H',data,relocations+8,1)
            break
    else:pytest.fail('no executable section')
    data=bytes(data);manifest=json.loads(json.dumps(artifact.manifest));manifest['object_digest']=hashlib.sha256(data).hexdigest()
    changed=dataclasses.replace(artifact,object_bytes=data,manifest=manifest)
    with pytest.raises(UnportableBody):link_buffer_archive(tmp_path/'unsafe',[ArchiveLibrary(spec,changed,('matrix',))])
    assert not (tmp_path/'unsafe'/'archive.json').exists()


def test_loaded_llvm_binary_build_identity_invalidates_library_spec(compiled_library,tmp_path,monkeypatch):
    from llvmlite import binding
    from recompyler.libraries.buffer_artifacts import buffer_compiler_stamp,cache_buffer_library
    from recompyler.libraries.artifacts import UnportableBody
    spec,cache,artifact,calls,build=compiled_library
    alternative=tmp_path/'different-compiler.dll';alternative.write_bytes(b'different LLVM build bytes')
    monkeypatch.setattr(binding.ffi.lib._lib,'_name',str(alternative))
    assert buffer_compiler_stamp()!=spec.compiler_stamp
    with pytest.raises(UnportableBody,match='stamp'):cache_buffer_library(cache,spec,lambda:pytest.fail('stale spec compiled'))
    assert calls==['compile']


def test_caller_manifest_mutation_during_link_does_not_change_published_generation(compiled_library,tmp_path,monkeypatch):
    from recompyler import _rploader
    from recompyler.libraries import native_dll
    from recompyler.libraries.buffer_artifacts import link_buffer_archive
    from recompyler.libraries.environment_archive import ArchiveLibrary
    spec,cache,artifact,calls,build=compiled_library
    symbol,record=next(iter(artifact.manifest['buffer_kernels'].items()));original=record['source_digest']
    real=native_dll._link_image
    def mutate(*args,**kwargs):
        artifact.manifest['buffer_kernels'][symbol]['source_digest']='0'*64
        return real(*args,**kwargs)
    monkeypatch.setattr(native_dll,'_link_image',mutate)
    archive=link_buffer_archive(tmp_path/'snapshot',[ArchiveLibrary(spec,artifact,('matrix',))])
    selected=archive.select('matrix',spec)
    assert selected['manifest']['buffer_kernels'][symbol]['source_digest']==original
    call=_rploader.load_heap_kernel(archive.image_path,symbol,bytes.fromhex(original))
    assert bits(call())==bits(plain_matrix())
