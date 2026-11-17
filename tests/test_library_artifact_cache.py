"""S115 objects are shared across programs without compiler imports."""
import dataclasses
import hashlib
import json
import subprocess
import sys
import pytest


def spec(tmp_path):
    from recompyler.libraries.library_cache import LibrarySpec
    root=tmp_path/'sources';root.mkdir()
    (root/'a.py').write_text('def f(): return 42\n')
    (root/'b.py').write_text('x = 3\n')
    return LibrarySpec('example','1.2',root,('b.py','a.py'),'compiler-v1')


def test_key_stable_across_roots_and_order(tmp_path):
    library=spec(tmp_path);other=tmp_path/'other';other.mkdir()
    for name in library.files:(other/name).write_bytes((library.root/name).read_bytes())
    assert library.identity()==dataclasses.replace(library,root=other,files=tuple(reversed(library.files))).identity()
    identity=library.identity()
    assert list(identity['files'])==['a.py','b.py']
    assert identity['files']['a.py']==hashlib.sha256((library.root/'a.py').read_bytes()).hexdigest()
    assert str(tmp_path) not in json.dumps(identity)


@pytest.mark.parametrize('field,value',[('name','another'),('version','1.3'),('compiler_stamp','compiler-v2')])
def test_identity_changes_key(tmp_path,field,value):
    from recompyler.libraries.library_cache import library_key
    library=spec(tmp_path)
    assert library_key(library.identity())!=library_key(dataclasses.replace(library,**{field:value}).identity())


def test_runtime_and_file_changes_miss(tmp_path,monkeypatch):
    from recompyler.libraries import library_cache as module
    library=spec(tmp_path);cache=module.LibraryArtifactCache(tmp_path/'cache')
    cache.get_or_build(library,lambda:(b'object',{'exports':{'f':'example_f'}}))
    original=module.runtime_identity
    monkeypatch.setattr(module,'runtime_identity',lambda:dict(original(),build='other build'))
    assert cache.lookup(library) is None
    monkeypatch.setattr(module,'runtime_identity',original)
    (library.root/'a.py').write_text('def f(): return 43\n')
    assert cache.lookup(library) is None


def test_second_program_zero_build_calls(tmp_path):
    from recompyler.libraries.library_cache import LibraryArtifactCache
    library=spec(tmp_path);first=LibraryArtifactCache(tmp_path/'cache');calls=[]
    def build():calls.append('compile');return b'object',{'exports':{'f':'example_f'}}
    artifact=first.get_or_build(library,build);second=LibraryArtifactCache(first.directory)
    reused=second.get_or_build(library,lambda:pytest.fail('second program compiled'))
    assert reused==artifact and calls==['compile']
    assert first.counters==dict(lookups=1,hits=0,misses=1,build_calls=1)
    assert second.counters==dict(lookups=1,hits=1,misses=0,build_calls=0)


@pytest.mark.parametrize('damage',['object','record','manifest','identity','malformed'])
def test_corruption_fails_closed(tmp_path,damage):
    from recompyler.libraries.library_cache import LibraryArtifactCache
    library=spec(tmp_path);cache=LibraryArtifactCache(tmp_path/'cache')
    artifact=cache.get_or_build(library,lambda:(b'object',{'entry':'f'}))
    record=cache.directory/'libraries'/(artifact.key+'.json');row=json.loads(record.read_text())
    if damage=='object':(cache.directory/'objects'/(hashlib.sha256(b'object').hexdigest()+'.o')).write_bytes(b'changed')
    elif damage=='malformed':record.write_text('[]')
    else:
        if damage=='manifest':row['manifest']['entry']='wrong'
        if damage=='identity':row['identity']['version']='wrong'
        if damage=='record':row['object_digest']='../outside'
        record.write_text(json.dumps(row))
    assert cache.lookup(library) is None


def test_failed_source_changing_build_not_published(tmp_path):
    from recompyler.libraries.library_cache import LibraryArtifactCache
    library=spec(tmp_path);cache=LibraryArtifactCache(tmp_path/'cache')
    def build():
        (library.root/'a.py').write_text('changed while building')
        return b'object',{}
    with pytest.raises(ValueError,match='changed'):cache.get_or_build(library,build)
    assert cache.lookup(library) is None
    with pytest.raises(RuntimeError,match='producer failed'):
        cache.get_or_build(library,lambda:(_ for _ in ()).throw(RuntimeError('producer failed')))
    assert not list(cache.directory.glob('*.building'))


@pytest.mark.parametrize('files',[('../outside.py',),('/absolute.py',),('a.py','./a.py'),(),('a.py','missing.py')])
def test_bad_sources_refused(tmp_path,files):
    library=spec(tmp_path)
    with pytest.raises((ValueError,OSError)):dataclasses.replace(library,files=files).identity()


def test_busy_build_no_duplicate_compilation(tmp_path):
    from recompyler.libraries.library_cache import LibraryArtifactCache,ArtifactBusy,library_key
    library=spec(tmp_path);cache=LibraryArtifactCache(tmp_path/'cache');cache.directory.mkdir()
    (cache.directory/(library_key(library.identity())+'.building')).mkdir()
    with pytest.raises(ArtifactBusy):cache.get_or_build(library,lambda:pytest.fail('duplicate build'))
    assert cache.counters['build_calls']==0


def test_no_compiler_dependencies():
    code="import sys; from recompyler.libraries.library_cache import runtime_identity; runtime_identity(); assert not any(n.split('.')[0] in {'numpy','numba','llvmlite'} or n.startswith(('recompyler.ir','recompyler.heap')) for n in sys.modules)"
    result=subprocess.run([sys.executable,'-c',code],capture_output=True,text=True)
    assert result.returncode==0,result.stderr


def test_windows_and_posix_source_paths_share_the_same_key(tmp_path):
    library=spec(tmp_path);nested=library.root/'sub';nested.mkdir();(nested/'unit.py').write_text('x=1')
    posix=dataclasses.replace(library,files=('sub/unit.py',))
    windows=dataclasses.replace(library,files=('sub\\unit.py',))
    assert posix.identity()==windows.identity()


def test_existing_native_producer_reused_in_fresh_process(tmp_path):
    from pathlib import Path
    from recompyler.libraries.library_cache import LibrarySpec,LibraryArtifactCache
    from recompyler.libraries.artifacts import ArtifactCache
    from recompyler.ir import compile_function,_entry_native
    import library_artifact_cases
    library=LibrarySpec('fixture','1',Path(library_artifact_cases.__file__).parent,
                        ('library_artifact_cases.py',),'existing-native-producer-fixture')
    calls=[]
    def build():
        calls.append('compile_function')
        compile_function(library_artifact_cases.total,strict=True)
        producer=ArtifactCache(tmp_path/'producer',compiler_tag=library.compiler_stamp)
        try:receipt=producer.store(library_artifact_cases.total)
        finally:_entry_native.forget_compilation(library_artifact_cases.total)
        key=receipt['key']
        return (producer.directory/(key+'.o')).read_bytes(),json.loads((producer.directory/(key+'.json')).read_text())
    first=LibraryArtifactCache(tmp_path/'shared');artifact=first.get_or_build(library,build)
    assert calls==['compile_function'] and first.counters['build_calls']==1
    assert hashlib.sha256(artifact.object_bytes).hexdigest()==artifact.manifest['object_digest']
    code='''
import json,sys
from pathlib import Path
from recompyler.libraries.library_cache import LibrarySpec,LibraryArtifactCache
library=LibrarySpec('fixture','1',Path(sys.argv[1]),('library_artifact_cases.py',),'existing-native-producer-fixture')
cache=LibraryArtifactCache(sys.argv[2])
def forbidden():raise AssertionError('second program compiled')
artifact=cache.get_or_build(library,forbidden)
assert artifact.key==sys.argv[3]
assert not any(n.split('.')[0] in {'numpy','numba','llvmlite'} or n.startswith(('recompyler.ir','recompyler.heap')) for n in sys.modules)
print(json.dumps(dict(counters=cache.counters,object_digest=artifact.manifest['object_digest'])))
'''
    child=subprocess.run([sys.executable,'-c',code,str(library.root),str(first.directory),artifact.key],capture_output=True,text=True,timeout=30)
    assert child.returncode==0,child.stdout+child.stderr
    result=json.loads(child.stdout)
    assert result['counters']==dict(lookups=1,hits=1,misses=0,build_calls=0)
    assert result['object_digest']==artifact.manifest['object_digest']


@pytest.mark.parametrize('operation',['lookup','get_or_build'])
def test_source_change_during_cache_read_refuses_stale_object(tmp_path,monkeypatch,operation):
    from recompyler.libraries.library_cache import LibraryArtifactCache
    library=spec(tmp_path);cache=LibraryArtifactCache(tmp_path/'cache')
    cache.get_or_build(library,lambda:(b'object',{}))
    original=cache._read
    def changing_read(identity):
        artifact=original(identity)
        (library.root/'a.py').write_text('def f(): return 99\n')
        return artifact
    monkeypatch.setattr(cache,'_read',changing_read)
    if operation=='lookup':assert cache.lookup(library) is None
    else:
        with pytest.raises(ValueError,match='changed'):
            cache.get_or_build(library,lambda:pytest.fail('unexpected compile'))
    assert cache.counters==dict(lookups=2,hits=0,misses=2,build_calls=1)
