"""One native image lease, lazy per-process raw slots; no source admission."""
import gc
import pytest
from test_ir_heap_buffers import nbody_kernel,nbody_dll
from test_ir_fixed_lists import bits
from test_native_materialize import fault_loader


def test_shared_image_binds_slots_without_reloading_and_pins_until_last_slot(nbody_dll,nbody_kernel):
    from recompyler import _rploader
    path,symbol=nbody_dll;fn,kernel=nbody_kernel;digest=bytes.fromhex(kernel.source_digest)
    before=_rploader.loader_snapshot()
    image=_rploader.open_heap_image(path)
    assert image is not None
    opened=_rploader.loader_snapshot()
    assert opened['artifact_load_calls']==before['artifact_load_calls']+1
    assert opened['artifact_owners_live']==before['artifact_owners_live']+1
    assert opened['arena_backing_allocations']==before['arena_backing_allocations']
    a=_rploader.bind_heap_kernel(image,0,symbol,digest)
    b=_rploader.bind_heap_kernel(image,0,symbol,digest)
    assert a is not None and b is not None
    assert _rploader.loader_snapshot()==opened
    assert bits(a())==bits(fn()) and bits(b())==bits(fn())
    del image,a;gc.collect()
    kept=_rploader.loader_snapshot()
    assert kept['artifact_owners_live']==before['artifact_owners_live']+1
    assert kept['artifact_unload_calls']==before['artifact_unload_calls']
    assert bits(b())==bits(fn())
    del b;gc.collect()
    ended=_rploader.loader_snapshot()
    assert ended['artifact_owners_live']==before['artifact_owners_live']
    assert ended['artifact_unload_calls']==before['artifact_unload_calls']+1
    assert ended['arena_backing_bytes_live']==before['arena_backing_bytes_live']


@pytest.mark.parametrize('field',['index','name','digest'])
def test_shared_slot_mismatch_declines_without_load_or_body(nbody_dll,nbody_kernel,field):
    from recompyler import _rploader
    path,symbol=nbody_dll;kernel=nbody_kernel[1]
    image=_rploader.open_heap_image(path);before=_rploader.loader_snapshot()
    index=1 if field=='index' else 0;name='missing' if field=='name' else symbol
    digest=bytes(32) if field=='digest' else bytes.fromhex(kernel.source_digest)
    assert _rploader.bind_heap_kernel(image,index,name,digest) is None
    assert _rploader.loader_snapshot()==before


def test_shared_slot_allocation_failure_keeps_image_available_for_retry(fault_loader,nbody_dll,nbody_kernel):
    path,symbol=nbody_dll;kernel=nbody_kernel[1]
    image=fault_loader.open_heap_image(path);before=fault_loader.loader_snapshot()
    fault_loader.arm(1,0)
    with pytest.raises(MemoryError):fault_loader.bind_heap_kernel(image,0,symbol,bytes.fromhex(kernel.source_digest))
    assert fault_loader.loader_snapshot()==before
    call=fault_loader.bind_heap_kernel(image,0,symbol,bytes.fromhex(kernel.source_digest))
    assert bits(call())==bits(nbody_kernel[0]())


def test_shared_slot_requires_canonical_owner_and_literal_index(nbody_dll,nbody_kernel):
    from recompyler import _rploader
    path,symbol=nbody_dll;kernel=nbody_kernel[1];digest=bytes.fromhex(kernel.source_digest)
    image=_rploader.open_heap_image(path);before=_rploader.loader_snapshot()
    class Index(int):pass
    for owner,index in ((object(),0),(image,Index(0)),(image,True)):
        with pytest.raises(TypeError):_rploader.bind_heap_kernel(owner,index,symbol,digest)
    assert _rploader.loader_snapshot()==before
    legacy=_rploader.load_heap_kernel(path,symbol,digest)
    with pytest.raises(TypeError):_rploader.bind_heap_kernel(legacy.__self__,0,symbol,digest)


@pytest.mark.parametrize('field',['name','body','schema'])
def test_shared_bind_refuses_outside_image_metadata_pointers(nbody_dll,nbody_kernel,tmp_path,field):
    from recompyler import _rploader
    path,symbol=nbody_dll;kernel=nbody_kernel[1];digest=bytes.fromhex(kernel.source_digest)
    data=bytearray(path.read_bytes());at=data.find(digest);assert at>=16
    offset={'name':-8,'body':32,'schema':48}[field]
    data[at+offset:at+offset+8]=(1).to_bytes(8,'little')
    damaged=tmp_path/(field+'.dll');damaged.write_bytes(data)
    image=_rploader.open_heap_image(damaged);assert image is not None
    before=_rploader.loader_snapshot()
    assert _rploader.bind_heap_kernel(image,0,symbol,digest) is None
    assert _rploader.loader_snapshot()==before
    assert _rploader.load_heap_kernel(damaged,symbol,digest) is None


@pytest.mark.parametrize('field',['stamp','entries','count','size'])
def test_shared_open_refuses_invalid_manifest_spans(nbody_dll,tmp_path,field):
    import struct
    from recompyler import _rploader
    path,symbol=nbody_dll;data=bytearray(path.read_bytes())
    marker=struct.pack('<II',32,1)
    candidates=[at for at in range(len(data)-32) if data[at:at+8]==marker and data[at+16:at+24]==(1).to_bytes(8,'little')]
    assert len(candidates)==1;c=candidates[0]
    if field in ('stamp','entries'):
        offset={'stamp':8,'entries':24}[field];data[c+offset:c+offset+8]=(1).to_bytes(8,'little')
    elif field=='count':data[c+16:c+24]=(4097).to_bytes(8,'little')
    else:data[c:c+4]=(33).to_bytes(4,'little')
    damaged=tmp_path/(field+'.dll');damaged.write_bytes(data)
    before=_rploader.loader_snapshot()
    assert _rploader.open_heap_image(damaged) is None
    after=_rploader.loader_snapshot()
    assert after['artifact_load_calls']==before['artifact_load_calls']+1
    assert after['artifact_unload_calls']==before['artifact_unload_calls']+1
    assert after['artifact_owners_live']==before['artifact_owners_live']


def test_two_archive_libraries_bind_physical_sorted_slots_from_one_open(compiled_library,tmp_path):
    import dataclasses,inspect
    from recompyler import _rploader
    from recompyler.ir.heap_buffers import lower_heap_program
    from recompyler.libraries.buffer_artifacts import cache_buffer_library,link_buffer_archive
    from recompyler.libraries.environment_archive import ArchiveLibrary
    from test_ir_fixed_lists import plain_matrix,clipped_matrix,program
    spec,cache,artifact,events,build=compiled_library
    root=tmp_path/'other';root.mkdir();(root/'matrix.py').write_text(inspect.getsource(clipped_matrix))
    other=dataclasses.replace(spec,name='second',root=root)
    other_artifact=cache_buffer_library(cache,other,lambda:(lower_heap_program(program(clipped_matrix)),))
    archive=link_buffer_archive(tmp_path/'image',[ArchiveLibrary(other,other_artifact,('second',)),ArchiveLibrary(spec,artifact,('matrix',))])
    before=_rploader.loader_snapshot();image=_rploader.open_heap_image(archive.image_path)
    handles=[]
    for item,fn in ((artifact,plain_matrix),(other_artifact,clipped_matrix)):
        name,record=next(iter(item.manifest['buffer_kernels'].items()))
        index=archive.manifest['library_slots'][item.key][name]
        assert index==archive.manifest['buffer_kernels'][name]['slot_index']
        call=_rploader.bind_heap_kernel(image,index,name,bytes.fromhex(record['source_digest']))
        assert bits(call())==bits(fn());handles.append(call)
    assert _rploader.loader_snapshot()['artifact_load_calls']==before['artifact_load_calls']+1
    assert [row['slot_index'] for _,row in sorted(archive.manifest['buffer_kernels'].items())]==[0,1]

from test_buffer_library_archive import compiled_library
