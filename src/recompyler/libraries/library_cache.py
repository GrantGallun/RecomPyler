"""S115 offline library object cache, independent of programs and admission.

The producer supplies its existing linker manifest. This module neither loads
native code nor grants installation permission. Linkers must validate their
own ABI/relocation contracts and obtain whole-program admission separately.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import platform
import re
import sys
import sysconfig
import tempfile


def _json(value):
    return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode('utf-8')


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def runtime_identity():
    """Python ABI/build and native target, without importing a compiler."""
    return dict(implementation=sys.implementation.name,build=sys.version,
                cache_tag=sys.implementation.cache_tag,soabi=sysconfig.get_config_var('SOABI'),
                debug=sysconfig.get_config_var('Py_DEBUG'),gil_disabled=sysconfig.get_config_var('Py_GIL_DISABLED'),
                platform=sysconfig.get_platform(),machine=platform.machine(),byteorder=sys.byteorder,
                pointer_bits=64 if sys.maxsize>2**32 else 32)


@dataclass(frozen=True)
class LibrarySpec:
    name: str
    version: str
    root: Path
    files: tuple
    # Offline caller must include compiler build, options, target CPU/features
    # and any producer dependencies in this stamp (canonical compiler_identity
    # is available in libraries.cache). Files must cover all source inputs.
    compiler_stamp: str

    def identity(self):
        """Hash declared source inputs offline; no absolute installation paths."""
        for value in (self.name,self.version,self.compiler_stamp):
            if type(value) is not str or not value:raise ValueError('nonempty name, version and compiler stamp required')
        if not isinstance(self.files,(tuple,list)) or not self.files:raise ValueError('explicit nonempty source file list required')
        root=Path(self.root).resolve(strict=True)
        if not root.is_dir():raise ValueError('library source root must be a directory')
        hashes={};seen=set()
        for value in self.files:
            if not isinstance(value,(str,os.PathLike)):raise ValueError('relative source path required')
            name=os.fspath(value).replace('\\','/')
            path=PurePosixPath(name)
            if not name or path.is_absolute() or PureWindowsPath(name).drive or '..' in path.parts:
                raise ValueError('relative library source path required')
            name=path.as_posix()
            if name.casefold() in seen:raise ValueError('duplicate source path')
            seen.add(name.casefold())
            source=(root/name).resolve(strict=True)
            if not source.is_relative_to(root):raise ValueError('source path escapes library root')
            hashes[name]=_digest(source.read_bytes())
        return dict(schema=1,name=self.name,version=self.version,files=dict(sorted(hashes.items())),
                    runtime=runtime_identity(),compiler_stamp=self.compiler_stamp)


def library_key(identity):
    return _digest(_json(identity))


@dataclass(frozen=True)
class LibraryArtifact:
    key: str
    object_bytes: bytes
    manifest: dict


class ArtifactBusy(RuntimeError):
    """Another offline producer owns this key; decline rather than rebuild."""


def _atomic(path,data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as stream:
            temporary=Path(stream.name);stream.write(data)
        os.replace(temporary,path)
    finally:
        if temporary is not None:temporary.unlink(missing_ok=True)


class LibraryArtifactCache:
    """Content-addressed objects and atomic manifests; no implicit compilation.

    get_or_build is an explicit OFFLINE operation. Its counters count callback
    invocations, not native compilations inside an arbitrary producer callback.
    A crashed producer can leave a .building directory; consumers can still
    read published entries, while offline rebuild declines until it is cleared.
    """
    def __init__(self,directory):
        self.directory=Path(directory)
        self.counters=dict(lookups=0,hits=0,misses=0,build_calls=0)

    def _read(self,identity):
        key=library_key(identity)
        try:
            row=json.loads((self.directory/'libraries'/(key+'.json')).read_text(encoding='utf-8'))
            if type(row) is not dict:return None
            signature=row.pop('record_digest',None)
            if signature!=_digest(_json(row)):return None
            if type(row.get('schema')) is not int or row['schema']!=1 or row.get('key')!=key or row.get('identity')!=identity:return None
            digest=row.get('object_digest')
            if type(digest) is not str or re.fullmatch('[0-9a-f]{64}',digest) is None or type(row.get('manifest')) is not dict:return None
            data=(self.directory/'objects'/(digest+'.o')).read_bytes()
            if not data or _digest(data)!=digest:return None
            return LibraryArtifact(key,data,row['manifest'])
        except (OSError,ValueError,TypeError,RecursionError):return None

    def lookup(self,spec):
        """Read and verify only. A miss never invokes a compiler or loader."""
        self.counters['lookups']+=1
        try:
            identity=spec.identity()
            artifact=self._read(identity)
            if artifact is not None and spec.identity()!=identity:artifact=None
        except (OSError,ValueError):artifact=None
        self.counters['hits' if artifact is not None else 'misses']+=1
        return artifact

    def get_or_build(self,spec,builder):
        """Reuse an object or call the supplied producer once under a key lock.

        builder returns (native_object_bytes, existing_linker_manifest).
        Inputs are rehashed after compilation before publishing the entry.
        No consumer program identity enters the shared key.
        """
        identity=spec.identity();key=library_key(identity)
        self.counters['lookups']+=1
        self.counters['misses']+=1
        artifact=self._read(identity)
        if artifact is not None:
            if spec.identity()!=identity:raise ValueError('library inputs changed during cache read')
            self.counters['misses']-=1;self.counters['hits']+=1
            return artifact
        self.directory.mkdir(parents=True,exist_ok=True)
        lock=self.directory/(key+'.building')
        try:lock.mkdir()
        except FileExistsError:raise ArtifactBusy('library artifact producer already active: '+key) from None
        try:
            # A producer may have published between the first lookup and mkdir.
            artifact=self._read(identity)
            if artifact is not None:
                if spec.identity()!=identity:raise ValueError('library inputs changed during cache read')
                self.counters['misses']-=1;self.counters['hits']+=1
                return artifact
            self.counters['build_calls']+=1
            data,manifest=builder()
            if type(data) is not bytes or not data:raise ValueError('nonempty native object bytes required')
            if type(manifest) is not dict:raise ValueError('linker manifest must be a JSON object')
            manifest=json.loads(_json(manifest))
            if spec.identity()!=identity:raise ValueError('library inputs changed during build')
            digest=_digest(data)
            row=dict(schema=1,key=key,identity=identity,object_digest=digest,manifest=manifest)
            row['record_digest']=_digest(_json(row))
            _atomic(self.directory/'objects'/(digest+'.o'),data)
            _atomic(self.directory/'libraries'/(key+'.json'),_json(row))
            return LibraryArtifact(key,data,manifest)
        finally:lock.rmdir()
