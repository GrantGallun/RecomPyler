"""Offline-only production of OS-linked native DLLs for the canonical C loader.

The LLVM pipeline and entry registry are shared with the ordinary lowerer. Source
pointers live in a per-attachment capsule, never DLL-global relocation cells.
"""
import dis
import hashlib
import json
from pathlib import Path
import re
import sys
from types import FunctionType

from .artifacts import UnportableBody, _normalise


def _context_ir(text, count, index, abi, *, counted=False):
    """Turn normalised object symbols into checked per-function SSA slot loads."""
    pattern=r'define i8\* @"body"\((.*?)\)\n\{\n([^:\n]+):\n'
    match=re.search(pattern,text)
    if match is None:raise UnportableBody('canonical typed body required')
    signature,label=match.groups()
    arguments=signature.split(', ')
    expected=3 if abi=='frame' else 4
    if len(arguments)!=expected:raise UnportableBody('entry signature mismatch')
    datum=arguments[0].split(' ',1)[1]
    fallback='rc_ir_artifact_frame_decline' if abi=='frame' else 'rc_ir_saved_vectorcall'
    entry=[f'rpl_context_entry:',f'  %rpl_slots = call i8** @"rpl_context_{index}"(i8* {datum})',
           '  %rpl_valid = icmp ne i8** %rpl_slots, null',
           '  br i1 %rpl_valid, label %rpl_context_ready, label %rpl_context_miss',
           'rpl_context_miss:',f'  %rpl_fallback = musttail call i8* @"{fallback}"({signature})',
           '  ret i8* %rpl_fallback','rpl_context_ready:']
    # First remove external declarations, then replace constant expressions in
    # instructions. A remaining object symbol anywhere else is unsupported.
    for slot in range(count):
        symbol=f'@"rc_library_object_{slot}"'
        text=text.replace('\n'+symbol+' = external global i8\n','\n')
        tagged=r'ptrtoint \(i8\* getelementptr \(i8, i8\* '+re.escape(symbol)+r', i64 (\d+)\) to i64\)'
        tags=set(re.findall(tagged,text))
        entry += [f'  %rpl_at_{slot} = getelementptr i8*, i8** %rpl_slots, i64 {slot}',
                  f'  %rpl_object_{slot} = load i8*, i8** %rpl_at_{slot}']
        for tag in sorted(tags):
            entry += [f'  %rpl_tag_{slot}_{tag} = getelementptr i8, i8* %rpl_object_{slot}, i64 {tag}',
                      f'  %rpl_word_{slot}_{tag} = ptrtoint i8* %rpl_tag_{slot}_{tag} to i64']
        text=re.sub(tagged,lambda m:f'%rpl_word_{slot}_{m[1]}',text)
        text=text.replace(symbol,f'%rpl_object_{slot}')
    if counted:
        entry += [f'  %rpl_hits = load i64, i64* @"rpl_hits_{index}"',
                  '  %rpl_next = add i64 %rpl_hits, 1',
                  f'  store i64 %rpl_next, i64* @"rpl_hits_{index}"']
        text+=f'\n@"rpl_hits_{index}" = global i64 0\n'
    entry.append(f'  br label %"{label}"')
    # Definitions have no source effects before this prologue. The fallback may
    # call Python, allocate and retire an entry: deliberately no purity attrs.
    text=re.sub(pattern,lambda m:f'define i8* @"rpl_body_{index}"({signature})\n{{\n'+ '\n'.join(entry)+'\n'+label+':\n',text,count=1)
    text+=f'\ndeclare i8** @"rpl_context_{index}"(i8*)\n'
    if not re.search(r'declare .*@"'+fallback+r'"',text):
        text+=f'\ndeclare i8* @"{fallback}"({", ".join(a.rsplit(" ",1)[0] for a in arguments)})\n'
    if 'rc_library_object_' in text:raise UnportableBody('object reference outside canonical body')
    return text


_COMMON=r'''
#include <Python.h>
#include <stdint.h>
#include <windows.h>
#include "native_artifact.h"
typedef struct {int kind,index;} Relocation;
typedef struct {uint64_t version,count;PyObject *keepalive;void *slots[1];} Context;
static void destroy_context(PyObject *capsule){
    Context *ctx=PyCapsule_GetPointer(capsule,"recompyler.native_context.v1");
    if(ctx){Py_XDECREF(ctx->keepalive);PyMem_Free(ctx);}
}
static PyObject *call_native(PyObject *module,const char *name){
    PyObject *method=PyObject_GetAttrString(module,name);
    if(!method)return NULL;
    if(!PyCFunction_Check(method) || PyCFunction_GET_SELF(method)!=module || PyCFunction_GET_FLAGS(method)!=METH_NOARGS){Py_DECREF(method);PyErr_SetString(PyExc_ValueError,"canonical native factory required");return NULL;}
    PyObject *result=PyObject_CallNoArgs(method);Py_DECREF(method);return result;
}
static int set_helper(void **cell,PyObject *addresses,const char *name){
    if(!PyDict_CheckExact(addresses)){PyErr_SetString(PyExc_ValueError,"native address dictionary required");return -1;}
    PyObject *value=PyDict_GetItemString(addresses,name);
    if(!value){PyErr_SetString(PyExc_ValueError,"native helper absent");return -1;}
    void *address=PyLong_AsVoidPtr(value);
    if(!address || PyErr_Occurred())return -1;
    if(*cell && *cell!=address){PyErr_SetString(PyExc_ValueError,"native helper changed");return -1;}
    *cell=address;return 0;
}
static int structure_helper(void **cell,PyObject *module,const char *name){
    PyObject *factory=PyObject_GetAttrString(module,"new_cache");
    if(!factory)return -1;
    HMODULE image=NULL;
    int ok=PyCFunction_Check(factory) && PyCFunction_GET_SELF(factory)==module && PyCFunction_GET_FLAGS(factory)==METH_NOARGS && GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS|GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,(LPCWSTR)PyCFunction_GetFunction(factory),&image);
    Py_DECREF(factory);
    void *address=ok?(void*)GetProcAddress(image,name):NULL;
    if(!address || (*cell && *cell!=address)){PyErr_SetString(PyExc_ValueError,"canonical structure helper required");return -1;}
    *cell=address;return 0;
}
static void **context_slots(PyObject *owner,uint64_t count){
    if(!owner)return NULL;
    PyObject *capsule=Recompyler_ResourcesV1(owner);
    if(!capsule || !PyCapsule_IsValid(capsule,"recompyler.native_context.v1"))return NULL;
    Context *ctx=PyCapsule_GetPointer(capsule,"recompyler.native_context.v1");
    return ctx && ctx->version==1 && ctx->count==count?ctx->slots:NULL;
}
static PyObject *new_context(PyObject *fn,PyObject *structures,const Relocation *items,size_t count){
    Context *ctx=PyMem_Calloc(1,sizeof(Context)+count*sizeof(void*));
    if(!ctx)return PyErr_NoMemory();
    ctx->version=1;ctx->count=count;ctx->keepalive=PyList_New(0);
    if(!ctx->keepalive){PyMem_Free(ctx);return NULL;}
    /* Hold code only during binding. Published context pointers are borrowed
     * from the actual function/code owner, exactly like the existing lowerer. */
    PyCodeObject *code=(PyCodeObject*)Py_NewRef(PyFunction_GET_CODE(fn));
    int failed=0;
    for(size_t i=0;i<count && !failed;i++){
        int kind=items[i].kind,index=items[i].index;
        PyObject *value=NULL;
        if(kind==0)value=(PyObject*)code;
        else if(kind==1)value=PyTuple_GetItem(code->co_consts,index);
        else if(kind==2)value=PyTuple_GetItem(code->co_names,index);
        else if(kind==3){
            PyObject *cache=call_native(structures,"new_cache");
            if(!cache){failed=1;break;}
            PyObject *method=PyObject_GetAttrString(structures,"address"),*address=NULL;
            if(method && PyCFunction_Check(method) && PyCFunction_GET_SELF(method)==structures && PyCFunction_GET_FLAGS(method)==METH_O)address=PyObject_CallOneArg(method,cache);
            else if(!PyErr_Occurred())PyErr_SetString(PyExc_ValueError,"canonical cache address required");
            Py_XDECREF(method);
            if(address){ctx->slots[i]=PyLong_AsVoidPtr(address);Py_DECREF(address);}
            if(!ctx->slots[i] || PyErr_Occurred() || PyList_Append(ctx->keepalive,cache)<0)failed=1;
            Py_DECREF(cache);continue;
        }
        else if(kind==4){
            if(index==0)value=Py_None;else if(index==1)value=Py_True;else if(index==2)value=Py_False;
            else if(index==3)value=(PyObject*)&PyFloat_Type;else if(index==4)value=(PyObject*)&PyLong_Type;
            else if(index==5)value=PyExc_SystemError;
            else if(index==6){value=PyUnicode_New(0,0);Py_XDECREF(value);}
        }
        else if(kind==5){value=PyLong_FromLong(index);Py_XDECREF(value);}
        if(!value){failed=1;if(!PyErr_Occurred())PyErr_SetString(PyExc_ValueError,"invalid native relocation");}
        ctx->slots[i]=value;
    }
    Py_DECREF(code);
    if(!failed && structures && PyList_Append(ctx->keepalive,structures)<0)failed=1;
    if(failed){Py_DECREF(ctx->keepalive);PyMem_Free(ctx);return NULL;}
    PyObject *capsule=PyCapsule_New(ctx,"recompyler.native_context.v1",destroy_context);
    if(!capsule){Py_DECREF(ctx->keepalive);PyMem_Free(ctx);}return capsule;
}
'''


def _shim(entries, helpers, stamp, *, counted=False):
    declarations=[];rows=[];factories=[]
    for name in sorted(helpers):declarations.append(f'void *__imp_{name}=NULL;')
    immortal={'None':0,'True':1,'False':2,'float_type':3,'int_type':4,'SystemError':5,'empty':6}
    kinds={'code':0,'constant':1,'name':2,'structure_cache':3,'immortal':4,'small_int':5}
    for i,item in enumerate(entries):
        fn,owner,relocations,name,digest=item
        frame=owner.abi=='frame'
        owner_symbol='rc_ir_artifact_frame_owner' if frame else 'rc_ir_callback_free_owner'
        declarations += [f'extern void *rpl_body_{i};',
            f'__declspec(dllexport) void **rpl_context_{i}(void *datum){{return context_slots(((PyObject*(*)(void*))__imp_{owner_symbol})(datum),{len(relocations)});}}']
        encoded=[]
        for d in relocations:
            if d[0] not in kinds:raise UnportableBody('unsupported DLL relocation: '+d[0])
            n=immortal[d[1]] if d[0]=='immortal' else d[1] if len(d)>1 else 0
            encoded.append('{'+str(kinds[d[0]])+','+str(n)+'}')
        declarations.append(f'static const Relocation relocations_{i}[]={{'+(','.join(encoded) or '{0,0}')+'};')
        statements=[]
        has_structure=any(h.startswith('rc_structure_') for h in helpers) or any(d[0]=='structure_cache' for d in relocations)
        groups={}
        for h in sorted(helpers):
            if h.startswith('rc_structure_'):
                statements.append(f'if(structure_helper(&__imp_{h},structures,"{h}")<0)goto error;');continue
            if h.startswith('rc_ir_artifact_frame_'):group,key='artifact',h.removeprefix('rc_ir_artifact_')
            elif h.startswith('rc_ir_frame_'):group,key='frames',h.removeprefix('rc_ir_frame_')
            elif h=='rc_ir_saved_vectorcall':group,key='entry','saved'
            elif h.startswith('rc_ir_callback_free_'):group,key='entry',h.removeprefix('rc_ir_callback_free_')
            else:raise UnportableBody('DLL helper lacks canonical native binder: '+h)
            groups[group]=True
            statements.append(f'if(set_helper(&__imp_{h},{group},"{key}")<0)goto error;')
        setup=['PyObject *entry=NULL,*artifact=NULL,*frames=NULL,*provider=NULL,*structures=NULL,*result=NULL;']
        if has_structure:setup.append('structures=PyImport_ImportModule("recompyler._structure_ops_native");if(!structures)goto error;')
        for group in groups:
            if group=='frames':
                setup.append('provider=PyImport_ImportModule("recompyler._source_frames_native");if(!provider)goto error;frames=call_native(provider,"addresses");if(!frames)goto error;')
            else:
                method='_artifact_entry_addresses' if group=='artifact' else '_callback_free_addresses'
                setup.append(f'{group}=call_native(native,"{method}");if(!{group})goto error;')
        cleanup='Py_XDECREF(entry);Py_XDECREF(artifact);Py_XDECREF(frames);Py_XDECREF(provider);Py_XDECREF(structures);return result;'
        factories.append(f'static PyObject *bind_{i}(PyObject *fn,PyObject *native,PyObject *heap){{'+''.join(setup+statements)+f'result=new_context(fn,structures,relocations_{i},{len(relocations)});error:'+cleanup+'}')
        frame_metadata='NULL'
        if frame:
            pcs=sorted(op.offset for op in dis.get_instructions(fn) if op.opname in ('POP_JUMP_IF_NONE','POP_JUMP_IF_NOT_NONE','POP_JUMP_IF_TRUE','POP_JUMP_IF_FALSE'))
            declarations.append(f'static const uint32_t branches_{i}[]={{'+(','.join(map(str,pcs)) or '0')+'};')
            declarations.append(f'static const RecompylerFrameV1 frame_{i}={{sizeof(RecompylerFrameV1),{owner.entry_offset},{len(pcs)},branches_{i}}};')
            frame_metadata=f'&frame_{i}'
        rows.append('{sizeof(RecompylerEntryV1),'+str(3 if frame else 4)+','+json.dumps(name)+',{'+','.join(map(str,digest))+f'}},(void*)&rpl_body_{i},NULL,bind_{i},{frame_metadata}'+'}')
    if counted:
        declarations += [f'extern uint64_t rpl_hits_{i};' for i in range(len(entries))]
        cases=''.join(f'case {i}:return rpl_hits_{i};' for i in range(len(entries)))
        factories.append('__declspec(dllexport) uint64_t Recompyler_EntryHits(size_t index){switch(index){'+cases+'default:return 0;}}')
    return _COMMON+'\n'+'\n'.join(declarations+factories)+ '\nstatic const RecompylerEntryV1 entries[]={'+','.join(rows)+'};\n'+f'static const RecompylerArtifactV1 manifest={{sizeof(RecompylerArtifactV1),1,"{stamp}",{len(rows)},entries}};\n'+ '__declspec(dllexport) const RecompylerArtifactV1 *Recompyler_ArtifactV1(void){return &manifest;}\n'


def _certified_owner(function, compiled, code):
    from recompyler.ir.frameless import FramelessCandidate
    from recompyler.ir.lower_llvm import LoweredFunction, ExecutionOwner
    if type(compiled) is FramelessCandidate:
        if not compiled.source_matches(function) or compiled.counted:
            raise UnportableBody('current uncounted frameless source certificate required')
        owner=compiled.owner
        if owner.emission_certificate is None or not owner.emission_certificate.matches(code,owner.module):
            raise UnportableBody('emitted body source certificate mismatch')
        return owner
    if type(compiled) is LoweredFunction:
        if compiled.graph.code is not code or compiled.graph.function is not function:
            raise UnportableBody('lowered body source certificate mismatch')
        owner=compiled.execution_owner
        if owner.emission_certificate is None or not owner.emission_certificate.matches(code,owner.module):
            raise UnportableBody('emitted body source certificate mismatch')
        return owner
    if type(compiled) is ExecutionOwner:
        from recompyler.ir import _entry_native
        state=_entry_native._compilation_owner(function)
        if state is not None and state[0] is code and state[1] is compiled:
            if compiled.emission_certificate is not None and compiled.emission_certificate.matches(code,compiled.module):return compiled
    raise UnportableBody('current source certificate required; use the candidate or lowered function')


def build_native_dll(entries, output, *, counted=False):
    """Link name -> (function, FramelessCandidate/LoweredFunction), offline only.

    Admission and default-install receipts remain the caller's whole-program
    responsibility. This function never installs or executes a source function.
    """
    if type(counted) is not bool:raise TypeError('counted must be bool')
    from llvmlite import binding
    from recompyler import _rploader
    from recompyler.ir.llvm_semantics import optimize_module
    if sys.platform!='win32':raise UnportableBody('Windows DLL toolchain required')
    if not entries or len(entries)>4096:raise ValueError('1..4096 unique entries required')
    output=Path(output).resolve();folder=output.parent/(output.name+'.build');folder.mkdir(parents=True,exist_ok=True)
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    machine=binding.Target.from_default_triple().create_target_machine(codemodel='default',opt=3)
    items=[];objects=[];helpers=set()
    for i,(name,pair) in enumerate(entries.items()):
        fn,compiled=pair
        if type(name) is not str or not name or '\0' in name or not name.isascii():raise ValueError('nonempty ASCII entry name required')
        if type(fn) is not FunctionType:raise TypeError('exact source function required')
        code=fn.__code__;owner=_certified_owner(fn,compiled,code)
        if owner.optimization_level!=3:raise UnportableBody('canonical LLVM O3 owner required')
        if owner.cold_address or owner.cold_plans or owner.cold_state is not None:raise UnportableBody('cold maps need a native resource binder')
        digest=_rploader.code_digest(code)
        text,relocations=_normalise(fn,owner,code=code)
        text=_context_ir(text,len(relocations),i,owner.abi,counted=counted)
        native=binding.parse_assembly(text);native.verify()
        owner_helper='rc_ir_artifact_frame_owner' if owner.abi=='frame' else 'rc_ir_callback_free_owner'
        helpers.add(owner_helper)
        # Canonical helper IATs hold only process-stable C addresses. The OS
        # resolves all code/data relocations when it maps this linked image.
        for value in list(native.functions)+list(native.global_variables):
            if value.is_declaration and value.name.startswith('rc_'):
                helpers.add(value.name);value.storage_class='dllimport'
            elif value.is_declaration and not value.name.startswith(('llvm.','rpl_context_')):
                value.storage_class='dllimport'
            elif not value.is_declaration and value.name not in (f'rpl_body_{i}',f'rpl_hits_{i}'):
                value.linkage='internal'
        native.triple=binding.get_process_triple();native.data_layout=str(machine.target_data)
        optimize_module(native,machine);data=machine.emit_object(native)
        target=folder/f'body_{i}.obj';target.write_bytes(data);objects.append(str(target))
        if fn.__code__ is not code:raise UnportableBody('source changed during DLL export')
        items.append((fn,owner,relocations,name,digest))
    source=folder/'artifact.c';source.write_text(_shim(items,helpers,_rploader.build_stamp(),counted=counted),encoding='utf-8')
    from setuptools._distutils.ccompiler import new_compiler
    from setuptools._distutils.sysconfig import customize_compiler
    import sysconfig
    compiler=new_compiler();customize_compiler(compiler)
    compiled=compiler.compile([str(source)],output_dir=str(folder/'obj'),include_dirs=[sysconfig.get_path('include'),str(Path(__file__).resolve().parents[1])],extra_postargs=['/O2'])
    compiler.link_shared_object(compiled+objects,str(output),libraries=['python314'],library_dirs=[str(Path(sys.base_prefix)/'libs')],extra_postargs=['/INCREMENTAL:NO'])
    for fn,owner,relocations,name,digest in items:
        if _rploader.code_digest(fn.__code__)!=digest:raise UnportableBody('source changed during DLL linking')
    report={'path':str(output),'entries':len(items),'backend':'llvm-O3-coff','counted':counted,'runtime_stamp':_rploader.build_stamp(),
            'object_digest':hashlib.sha256(output.read_bytes()).hexdigest(),
            'functions':{name:{'code_digest':digest.hex(),'abi':owner.abi,'compile_options':dict(owner.compile_options)} for fn,owner,relocations,name,digest in items}}
    output.with_suffix(output.suffix+'.json').write_text(json.dumps(report,sort_keys=True,indent=2),encoding='utf-8')
    return report
