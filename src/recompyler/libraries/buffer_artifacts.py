"""Offline PIC buffer objects and one canonical environment-image link step.

LibraryArtifactCache owns identities/publication; environment_archive owns the
catalogue. This producer owns native object contracts and uses native_dll's
same ABI validator, stamped shim and linker. Nothing here runs on startup or
admits source functions. Closed raw leaves have no cross-library call ABI yet.
"""
import hashlib
import json
import re
import struct
import sys
import tempfile
from pathlib import Path
from .artifacts import UnportableBody
from .library_cache import _json,library_key

_FORMAT='llvm-heap-buffers-object-v1'
_IMPORTS={'_fltused','__chkstk','memcpy','memmove','memset'}


def buffer_compiler_stamp():
    """Offline identity includes compiler sources, loader ABI and exact options."""
    from .cache import compiler_identity
    from recompyler import _rploader
    from llvmlite import binding
    return hashlib.sha256(_json(dict(compiler=compiler_identity(),runtime=_rploader.build_stamp(),
        producer=_FORMAT,target=binding.get_process_triple(),cpu='generic',features='',
        llvm_version=binding.llvm_version_info,llvm_binary=hashlib.sha256(Path(binding.ffi.lib._lib._name).read_bytes()).hexdigest(),
        optimization=3,reloc='pic',codemodel='default'))).hexdigest()


def _coff(data):
    """Verify AMD64 COFF bounds, readonly code and relative code relocations."""
    def fail():raise UnportableBody('invalid or non-PIC closed buffer object')
    if type(data) is not bytes or len(data)<20:fail()
    machine,count,_,symbols,nsyms,optional,_=struct.unpack_from('<HHIIIHH',data)
    if machine!=0x8664 or not 1<=count<=4096 or optional or not nsyms or symbols<20+40*count or symbols+18*nsyms+4>len(data):fail()
    string_start=symbols+18*nsyms;string_size=struct.unpack_from('<I',data,string_start)[0]
    if string_size<4 or string_start+string_size>len(data):fail()
    text_relocations=[];imports=[];exports=[];index=0
    while index<nsyms:
        at=symbols+18*index;raw=data[at:at+8]
        if raw[:4]==bytes(4):
            offset=struct.unpack_from('<I',raw,4)[0]
            if not 4<=offset<string_size:fail()
            end=data.find(b'\0',string_start+offset,string_start+string_size)
            if end<0:fail()
            raw=data[string_start+offset:end]
        else:raw=raw.split(b'\0',1)[0]
        try:name=raw.decode('ascii')
        except UnicodeError:fail()
        value,section,_,storage,aux=struct.unpack_from('<IhHBB',data,at+8)
        if index+1+aux>nsyms or section>count:fail()
        if storage==2:
            if section==0:
                if value or name not in _IMPORTS:fail()
                imports.append(name)
            elif section>0:exports.append(name)
        index+=1+aux
    for section in range(count):
        at=20+40*section
        size,raw,relocations=struct.unpack_from('<III',data,at+16)
        nreloc=struct.unpack_from('<H',data,at+32)[0];flags=struct.unpack_from('<I',data,at+36)[0]
        if raw+size>len(data) or (nreloc and (not relocations or relocations+10*nreloc>len(data))) or flags&0x01000000:fail()
        executable=bool(flags&0x20000000)
        if executable and flags&0x80000000:fail()
        for item in range(nreloc):
            offset,symbol,kind=struct.unpack_from('<IIH',data,relocations+10*item)
            if offset>=size or symbol>=nsyms:fail()
            if executable:
                if kind not in (3,4,5,6,7,8,9):fail()
                text_relocations.append(kind)
    return dict(text_relocations=sorted(set(text_relocations)),imports=sorted(set(imports)),exports=sorted(set(exports)))


def compile_buffer_library(kernels):
    """Return one PIC object plus its manifest; explicit offline compilation."""
    if sys.platform!='win32':raise UnportableBody('Windows DLL toolchain required')
    if type(kernels) is not tuple or not 1<=len(kernels)<=4096:raise ValueError('1..4096 raw kernels required')
    from llvmlite import binding
    from recompyler import _rploader
    from .native_dll import _prepare_buffer_kernel
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    machine=binding.Target.from_default_triple().create_target_machine(cpu='generic',features='',codemodel='default',reloc='pic',opt=3)
    stamp=buffer_compiler_stamp();merged=None;reports={}
    for kernel in kernels:
        native,record=_prepare_buffer_kernel(kernel,machine)
        if kernel.symbol in reports:raise ValueError('duplicate raw kernel symbol')
        reports[kernel.symbol]=record
        if merged is None:merged=native
        else:binding.link_modules(merged,native)
    merged.verify();data=machine.emit_object(merged);facts=_coff(data)
    if not set(reports)<=set(facts['exports']):raise UnportableBody('missing raw object exports')
    if buffer_compiler_stamp()!=stamp:raise UnportableBody('compiler changed during object emission')
    manifest=dict(producer=_FORMAT,abi='heap-buffers-v1',runtime_stamp=_rploader.build_stamp(),
        compiler_stamp=stamp,pic=True,target=binding.get_process_triple(),object_digest=hashlib.sha256(data).hexdigest(),
        buffer_kernels=reports,**facts)
    return data,manifest


def cache_buffer_library(cache,spec,builder):
    """Reuse canonical library identity; builder returns kernels only on a miss."""
    if spec.compiler_stamp!=buffer_compiler_stamp():raise UnportableBody('buffer compiler stamp differs')
    return cache.get_or_build(spec,lambda:compile_buffer_library(builder()))


def _validate(artifact,stamp,runtime):
    from llvmlite import binding
    manifest=artifact.manifest
    if (type(manifest) is not dict or manifest.get('producer')!=_FORMAT or manifest.get('abi')!='heap-buffers-v1'
        or manifest.get('compiler_stamp')!=stamp or manifest.get('runtime_stamp')!=runtime or manifest.get('pic') is not True
        or manifest.get('target')!=binding.get_process_triple()
        or type(artifact.object_bytes) is not bytes or hashlib.sha256(artifact.object_bytes).hexdigest()!=manifest.get('object_digest')):
        raise UnportableBody('cached buffer object contract differs')
    facts=_coff(artifact.object_bytes)
    if any(manifest.get(key)!=value for key,value in facts.items()):raise UnportableBody('cached COFF facts differ')
    records=manifest.get('buffer_kernels')
    if type(records) is not dict or not 1<=len(records)<=4096:raise UnportableBody('cached raw kernel records required')
    for name,record in records.items():
        if (type(name) is not str or re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*',name) is None or name not in facts['exports']
            or type(record) is not dict or record.get('abi')!='heap-buffers-v1'
            or type(record.get('source_digest')) is not str or re.fullmatch(r'[0-9a-f]{64}',record['source_digest']) is None
            or type(record.get('result_schema_code')) is not str or len(record['result_schema_code'])>32
            or record['result_schema_code'] and re.fullmatch(r'L+[fib]',record['result_schema_code']) is None
            or type(record.get('functions')) is not int or record['functions']<1
            or type(record.get('representation')) is not str or type(record.get('float_domain_proved')) is not bool):
            raise UnportableBody('invalid cached raw kernel descriptor')
    return records


def link_buffer_archive(directory,libraries):
    """Link cached objects once, publish through the canonical environment index.

    This produces only explicit raw leaves (zero source entries/default installs).
    It does not import modules, patch code pages or infer admission from a cache.
    """
    from recompyler import _rploader
    from .native_dll import _shim,_buffer_shim,_link_image,_indexed_buffer_reports
    from .environment_archive import publish_archive,ArchiveLibrary
    from .library_cache import LibraryArtifact
    # The caller owns mutable manifest dictionaries. A compiler/linker child
    # releases the GIL; capture one generation before any external operation.
    try:
        libraries=tuple(ArchiveLibrary(item.spec,LibraryArtifact(item.artifact.key,item.artifact.object_bytes,
            json.loads(_json(item.artifact.manifest))),tuple(item.modules)) for item in libraries)
    except (TypeError,ValueError,RecursionError) as exc:
        raise UnportableBody('JSON library manifests required') from exc
    directory=Path(directory).resolve()
    if not libraries:raise ValueError('nonempty library set required')
    stamp=buffer_compiler_stamp();runtime=_rploader.build_stamp();objects={};records={}
    for item in libraries:
        identity=item.spec.identity();artifact=item.artifact
        if artifact.key!=library_key(identity) or item.spec.compiler_stamp!=stamp:raise UnportableBody('library identity differs')
        own=_validate(artifact,stamp,runtime);digest=artifact.manifest['object_digest']
        if digest in objects:
            if objects[digest].manifest!=artifact.manifest:raise UnportableBody('same object has different descriptors')
            continue
        if set(records).intersection(own):raise UnportableBody('overlapping exports require identical cached objects')
        objects[digest]=artifact;records.update(own)
    if len(records)>4096:raise UnportableBody('too many archive raw kernels')
    records=_indexed_buffer_reports(records)
    directory.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.link-',dir=directory) as temporary:
        folder=Path(temporary);paths=[]
        for index,artifact in enumerate(objects.values()):
            path=folder/f'library_{index}.obj';path.write_bytes(artifact.object_bytes);paths.append(str(path))
        source=folder/'artifact.c';source.write_text(_shim([],set(),runtime,counted=False,entry_helpers=[],root_entries=set())+_buffer_shim(records,runtime),encoding='utf-8')
        output=folder/'environment.dll';_link_image(source,paths,folder,output,records);data=output.read_bytes()
        if buffer_compiler_stamp()!=stamp or _rploader.build_stamp()!=runtime:raise UnportableBody('compiler changed during archive linking')
        report=dict(backend='llvm-O3-coff-pic',entries=0,functions={},counted=False,runtime_stamp=runtime,
            compiler_stamp=stamp,object_digest=hashlib.sha256(data).hexdigest(),buffer_kernels=records,
            library_objects={item.artifact.key:item.artifact.manifest['object_digest'] for item in libraries},
            library_slots={item.artifact.key:{name:records[name]['slot_index'] for name in item.artifact.manifest['buffer_kernels']} for item in libraries})
        return publish_archive(directory,data,libraries,report)
