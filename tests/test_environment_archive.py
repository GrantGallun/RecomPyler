"""Offline archive catalogues are availability metadata, never admission."""
import dataclasses
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import pytest


def library(tmp_path, name='example', value=42):
    from recompyler.libraries.library_cache import LibrarySpec, LibraryArtifactCache
    root=tmp_path/name;root.mkdir()
    (root/'unit.py').write_text(f'def f(): return {value}\n')
    spec=LibrarySpec(name,'1',root,('unit.py',),'fixture-producer-v1')
    artifact=LibraryArtifactCache(tmp_path/'objects').get_or_build(
        spec,lambda:(f'object-{name}-{value}'.encode(),{'exports':{'f':name+'_f'}}))
    return spec,artifact


def entry(artifact):
    return dict(key=artifact.key,object_digest=hashlib.sha256(artifact.object_bytes).hexdigest(),manifest=artifact.manifest)


def publish(tmp_path):
    from recompyler.libraries.environment_archive import ArchiveLibrary,publish_archive
    first,a=library(tmp_path)
    second,b=library(tmp_path,'second',7)
    directory=tmp_path/'environment'
    snapshot=publish_archive(directory,b'linked-image-v1',[
        ArchiveLibrary(first,a,('example.unit','example')),
        ArchiveLibrary(second,b,('second',))],{'loader':'existing-producer','slots':['example_f','second_f']})
    return directory,snapshot,first,second,a,b


def test_module_lookup_keeps_existing_manifest_and_image(tmp_path):
    directory,snapshot,first,second,a,b=publish(tmp_path)
    assert snapshot.image_path.read_bytes()==b'linked-image-v1'
    assert snapshot.image_path.parent==directory/'images'
    assert snapshot.select('example.unit',first)==entry(a)
    assert snapshot.select('second',second)==entry(b)
    assert snapshot.select('not.imported',first) is None
    assert snapshot.select('example',second) is None
    assert snapshot.manifest=={'loader':'existing-producer','slots':['example_f','second_f']}
    # An archive catalogue must not publish the canonical approval prefilter.
    assert not (directory/'approved.rpi').exists()


def test_fresh_process_reads_same_image_without_compiling_or_source_imports(tmp_path):
    directory,snapshot,first,*_=publish(tmp_path)
    code='''
import json,sys
from pathlib import Path
from recompyler.libraries.environment_archive import read_archive
from recompyler.libraries.library_cache import LibrarySpec
archive=read_archive(sys.argv[1])
spec=LibrarySpec('example','1',Path(sys.argv[2]),('unit.py',),'fixture-producer-v1')
selected=archive.select('example',spec)
assert selected is not None
assert not any(n.split('.')[0] in {'numpy','numba','llvmlite','example','second'} or n.startswith(('recompyler.ir','recompyler.heap','recompyler.libraries.hook','recompyler.libraries.admission')) for n in sys.modules)
print(json.dumps({'path':str(archive.image_path),'key':selected['key']}))
'''
    child=subprocess.run([sys.executable,'-c',code,str(directory),str(first.root)],capture_output=True,text=True,timeout=30)
    assert child.returncode==0,child.stdout+child.stderr
    result=json.loads(child.stdout)
    assert result=={'path':str(snapshot.image_path),'key':snapshot.select('example',first)['key']}


def test_update_changes_only_selected_library_record_and_preserves_old_snapshot(tmp_path):
    from recompyler.libraries.environment_archive import ArchiveLibrary,publish_archive,read_archive
    from recompyler.libraries.library_cache import LibraryArtifactCache
    directory,old,first,second,a,b=publish(tmp_path)
    (first.root/'unit.py').write_text('def f(): return 43\n')
    updated=dataclasses.replace(first,version='2')
    changed=LibraryArtifactCache(tmp_path/'objects').get_or_build(updated,lambda:(b'new-object',{'exports':{'f':'example_f_v2'}}))
    current=publish_archive(directory,b'linked-image-v2',[
        ArchiveLibrary(updated,changed,('example','example.unit')),
        ArchiveLibrary(second,b,('second',))],{'loader':'existing-producer-v2'})
    assert current.select('example',updated)==entry(changed)
    assert current.select('second',second)==old.select('second',second)==entry(b)
    assert old.image_path.read_bytes()==b'linked-image-v1'
    assert current.image_path!=old.image_path
    assert old.select('example',first) is None
    assert read_archive(directory).select('example',updated)==entry(changed)
    assert len(list((tmp_path/'objects'/'libraries').glob('*.json')))==3


def test_deterministic_index_reuses_identical_image(tmp_path):
    from recompyler.libraries.environment_archive import ArchiveLibrary,publish_archive
    directory,old,first,second,a,b=publish(tmp_path)
    before=(directory/'archive.json').read_bytes();stat=old.image_path.stat()
    new=publish_archive(directory,b'linked-image-v1',[
        ArchiveLibrary(second,b,('second',)),ArchiveLibrary(first,a,('example','example.unit'))],old.manifest)
    assert (directory/'archive.json').read_bytes()==before
    assert new.image_path.stat().st_mtime_ns==stat.st_mtime_ns


@pytest.mark.parametrize('damage',['image','index','malformed','runtime','module-key','path','schema'])
def test_corrupt_archive_refuses_lookup(tmp_path,damage):
    from recompyler.libraries.environment_archive import read_archive
    directory,snapshot,*_=publish(tmp_path)
    index=directory/'archive.json';row=json.loads(index.read_text())
    if damage=='image':snapshot.image_path.write_bytes(b'changed')
    elif damage=='malformed':index.write_text('[]')
    else:
        if damage=='index':row['manifest']['loader']='changed without digest'
        elif damage=='runtime':row['runtime']['build']='wrong'
        elif damage=='module-key':row['modules']['example']='f'*64
        elif damage=='path':row['image']['path']='../../elsewhere.dll'
        elif damage=='schema':row['schema']=True
        # Even self-consistent incompatible/malformed metadata must be refused.
        if damage!='index':
            row.pop('record_digest')
            row['record_digest']=hashlib.sha256(json.dumps(row,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
        index.write_text(json.dumps(row))
    assert read_archive(directory) is None


def test_missing_archive_read_does_not_create_files(tmp_path):
    from recompyler.libraries.environment_archive import read_archive
    assert read_archive(tmp_path/'absent') is None
    assert not (tmp_path/'absent').exists()


@pytest.mark.parametrize('kind',['source','stamp','key','empty-object','duplicate-module','bad-module','duplicate-library'])
def test_publication_rejects_stale_or_ambiguous_library(tmp_path,kind):
    from recompyler.libraries.environment_archive import ArchiveLibrary,publish_archive
    first,artifact=library(tmp_path);items=[ArchiveLibrary(first,artifact,('example',))]
    if kind=='source':(first.root/'unit.py').write_text('changed')
    elif kind=='stamp':items=[ArchiveLibrary(dataclasses.replace(first,compiler_stamp='wrong'),artifact,('example',))]
    elif kind=='key':items=[ArchiveLibrary(first,dataclasses.replace(artifact,key='f'*64),('example',))]
    elif kind=='empty-object':items=[ArchiveLibrary(first,dataclasses.replace(artifact,object_bytes=b''),('example',))]
    elif kind=='duplicate-module':
        second,other=library(tmp_path,'second');items.append(ArchiveLibrary(second,other,('example',)))
    elif kind=='bad-module':items=[ArchiveLibrary(first,artifact,('example..unit',))]
    elif kind=='duplicate-library':items.append(ArchiveLibrary(first,artifact,('example.other',)))
    with pytest.raises(ValueError):publish_archive(tmp_path/'environment',b'image',items,{})
    assert not (tmp_path/'environment'/'archive.json').exists()


def test_failed_index_replace_keeps_previous_generation(tmp_path,monkeypatch):
    from recompyler.libraries import environment_archive as module
    directory,old,first,second,a,b=publish(tmp_path)
    atomic=module._atomic
    def fail_index(path,data):
        if path.name=='archive.json':raise OSError('interrupted publication')
        atomic(path,data)
    monkeypatch.setattr(module,'_atomic',fail_index)
    with pytest.raises(OSError,match='interrupted'):
        module.publish_archive(directory,b'new-image',[module.ArchiveLibrary(first,a,('example',)),module.ArchiveLibrary(second,b,('second',))],{})
    current=module.read_archive(directory)
    assert current.image_path==old.image_path
    assert current.select('example',first)==entry(a)


def test_source_changes_during_publication_are_not_published(tmp_path,monkeypatch):
    from recompyler.libraries import environment_archive as module
    first,a=library(tmp_path);atomic=module._atomic
    def edit_source(path,data):
        atomic(path,data)
        if path.suffix=='.dll':(first.root/'unit.py').write_text('changed while publishing')
    monkeypatch.setattr(module,'_atomic',edit_source)
    with pytest.raises(ValueError,match='changed'):
        module.publish_archive(tmp_path/'environment',b'image',[module.ArchiveLibrary(first,a,('example',))],{})
    assert module.read_archive(tmp_path/'environment') is None
