"""Offline S115a catalogue for a linker-produced environment image.

This index describes availability, never installation authority. Producers own
image format, PIC/relocation validation, native mapping and per-process slots.
Consumers still require canonical whole-program receipts and source/ABI guards.
Keep this Python writer/validator off the default startup path.
"""
from dataclasses import dataclass
import json
from pathlib import Path
import re

from .library_cache import LibraryArtifact, _atomic, _digest, _json, library_key, runtime_identity

_SHA=re.compile(r'[0-9a-f]{64}\Z')
_MODULE=re.compile(r'[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*\Z')


def _sha(value):
    return type(value) is str and _SHA.fullmatch(value) is not None


@dataclass(frozen=True)
class ArchiveLibrary:
    spec: object
    artifact: LibraryArtifact
    modules: tuple


@dataclass(frozen=True)
class EnvironmentArchive:
    """Verified metadata snapshot; select hashes only the requested library.

    image_path is the same content-addressed file across processes. This class
    does not map/execute it or assert that code pages were shared. select returns
    a key, object_digest and the unchanged producer manifest, without opening
    separate object files. Its result confers no approval to install code.
    """
    image_path: Path
    manifest: dict
    _libraries: dict
    _modules: dict

    def select(self,module,spec):
        key=self._modules.get(module) if type(module) is str else None
        if key is None:return None
        row=self._libraries[key]
        try:
            if spec.identity()!=row['identity']:return None
            selected=json.loads(_json(dict(key=key,object_digest=row['object_digest'],manifest=row['manifest'])))
            if spec.identity()!=row['identity']:return None
            return selected
        except (OSError,ValueError,TypeError,RecursionError):return None


def _snapshot(directory,row):
    return EnvironmentArchive(directory/row['image']['path'],row['manifest'],row['libraries'],row['modules'])


def publish_archive(directory,image,libraries,manifest):
    """Atomically pair an existing linked image with layer-one library records.

    All inputs are explicit and offline. No compiler, linker, loader, source
    module or admission policy is imported/called. Image/producer manifests
    remain opaque JSON. Replacing archive.json commits one complete generation;
    old images remain available to existing readers. Native producers must
    supply an image built from exactly these objects and validate their own ABI.
    """
    if type(image) is not bytes or not image:raise ValueError('nonempty linked image bytes required')
    if type(manifest) is not dict:raise ValueError('image producer manifest must be a JSON object')
    libraries=tuple(libraries)
    if not libraries:raise ValueError('nonempty library set required')
    runtime=runtime_identity();records={};modules={};names=set();inputs=[]
    for item in libraries:
        identity=item.spec.identity();artifact=item.artifact;key=library_key(identity)
        if identity['runtime']!=runtime:raise ValueError('library runtime changed')
        if key!=artifact.key:raise ValueError('library inputs changed or artifact key differs')
        if key in records or identity['name'] in names:raise ValueError('duplicate library')
        if type(artifact.object_bytes) is not bytes or not artifact.object_bytes:raise ValueError('nonempty library object required')
        if type(artifact.manifest) is not dict:raise ValueError('library producer manifest must be a JSON object')
        if not isinstance(item.modules,(tuple,list)) or not item.modules:raise ValueError('explicit module names required')
        for name in item.modules:
            if type(name) is not str or _MODULE.fullmatch(name) is None:raise ValueError('native module name required')
            if name in modules:raise ValueError('duplicate module ownership')
            modules[name]=key
        names.add(identity['name']);inputs.append((item.spec,identity))
        records[key]=dict(identity=identity,object_digest=_digest(artifact.object_bytes),manifest=artifact.manifest)
    digest=_digest(image)
    row=json.loads(_json(dict(schema=1,runtime=runtime,image=dict(path='images/'+digest+'.dll',sha256=digest,size=len(image)),
        libraries=records,modules=modules,manifest=manifest)))
    row['record_digest']=_digest(_json(row))
    directory=Path(directory).resolve();image_path=directory/row['image']['path']
    try:same=image_path.read_bytes()==image
    except OSError:same=False
    if not same:_atomic(image_path,image)
    # A source edit during image publication must not commit a stale generation.
    if runtime_identity()!=runtime or any(spec.identity()!=identity for spec,identity in inputs):
        raise ValueError('library inputs changed during archive publication')
    _atomic(directory/'archive.json',_json(row))
    return _snapshot(directory,row)


def read_archive(directory):
    """Read and verify a catalogue and its paired image; a miss writes nothing.

    This is an OFFLINE validator, including a full image digest. The native
    startup stamp/index reader and lazy binder remain the canonical loader's
    responsibility; do not import this module on an empty default path.
    """
    directory=Path(directory).resolve()
    try:
        row=json.loads((directory/'archive.json').read_bytes())
        if type(row) is not dict:return None
        signature=row.pop('record_digest',None)
        if signature!=_digest(_json(row)):return None
        if type(row.get('schema')) is not int or row['schema']!=1 or row.get('runtime')!=runtime_identity():return None
        image=row['image'];records=row['libraries'];modules=row['modules']
        if (type(image) is not dict or not _sha(image.get('sha256'))
                or image.get('path')!='images/'+image['sha256']+'.dll'
                or type(image.get('size')) is not int or image['size']<=0):return None
        if type(records) is not dict or not records or type(modules) is not dict or not modules or type(row.get('manifest')) is not dict:return None
        names=set()
        for key,library in records.items():
            if not _sha(key) or type(library) is not dict:return None
            identity=library['identity']
            if (type(identity) is not dict or library_key(identity)!=key
                    or type(identity.get('schema')) is not int or identity['schema']!=1
                    or identity.get('runtime')!=row['runtime']
                    or any(type(identity.get(n)) is not str or not identity[n] for n in ('name','version','compiler_stamp'))
                    or type(identity.get('files')) is not dict or not identity['files']
                    or any(type(name) is not str or not _sha(value) for name,value in identity['files'].items())
                    or not _sha(library.get('object_digest')) or type(library.get('manifest')) is not dict
                    or identity['name'] in names):return None
            names.add(identity['name'])
        if any(_MODULE.fullmatch(name) is None or type(key) is not str or key not in records for name,key in modules.items()):return None
        if set(modules.values())!=set(records):return None
        data=(directory/image['path']).read_bytes()
        if len(data)!=image['size'] or _digest(data)!=image['sha256']:return None
        return _snapshot(directory,row)
    except (OSError,ValueError,TypeError,KeyError,RecursionError):return None
