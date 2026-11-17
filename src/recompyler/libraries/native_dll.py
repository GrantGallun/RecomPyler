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

from .artifacts import UnportableBody, _normalise, _immortals


def _source_roots(code, descriptors):
    """Source-retained immutable objects need no per-function context lookup."""
    immortals=_immortals();roots=[]
    for descriptor in descriptors:
        kind=descriptor[0]
        if kind=='immortal' and descriptor[1] in ('None','True','False'):
            roots.append(descriptor);continue
        if kind in ('code','constant','name'):
            roots.append(descriptor);continue
        if kind=='small_int':value=descriptor[1]
        elif kind=='immortal':value=immortals[descriptor[1]]
        else:return None
        slot=next((i for i,item in enumerate(code.co_consts) if item is value),None)
        if slot is not None:roots.append(['constant',slot])
        elif kind=='small_int' and 0<=value<=255:roots.append(descriptor)
        else:return None
    return roots


def _root_loads(roots, datum, layout):
    lines=[];declarations=set()
    def load(name,base,offset):
        lines.extend([f'  %{name}_at = getelementptr i8, i8* {base}, i64 {offset}',
                      f'  %{name}_slot = bitcast i8* %{name}_at to i8**',
                      f'  %{name} = load i8*, i8** %{name}_slot'])
    if any(d[0] in ('code','constant','name') for d in roots):load('rpl_code',datum,layout['function_code'])
    for kind,key in [('constant','code_constants'),('name','code_names')]:
        if any(d[0]==kind for d in roots):load('rpl_'+kind+'s','%rpl_code',layout[key])
    for i,descriptor in enumerate(roots):
        kind=descriptor[0]
        if kind=='code':lines.append(f'  %rpl_object_{i} = getelementptr i8, i8* %rpl_code, i64 0')
        elif kind in ('constant','name'):load('rpl_object_'+str(i),'%rpl_'+kind+'s',layout['tuple_items']+8*descriptor[1])
        elif kind=='immortal':
            symbol={'None':'_Py_NoneStruct','True':'_Py_TrueStruct','False':'_Py_FalseStruct'}[descriptor[1]]
            declarations.add(f'@"{symbol}" = external global i8')
            lines.append(f'  %rpl_object_{i} = getelementptr i8, i8* @"{symbol}", i64 0')
        else:
            declarations.add('declare i8* @"PyLong_FromLong"(i32)')
            lines.append(f'  %rpl_object_{i} = call i8* @"PyLong_FromLong"(i32 {descriptor[1]})')
    return lines,declarations


def _context_ir(text, count, index, abi, *, counted=False, roots=None, layout=None):
    """Load per-attachment slots in the hot body and pinned cold thunks."""
    declarations=set();found_body=False
    for slot in range(count):
        text=text.replace(f'\n@"rc_library_object_{slot}" = external global i8\n','\n')
    pattern=r'define( internal)? i8\* @"([^"\n]+)"\(([^\n]*)\)([^\n]*)\n\{\n([^:\n]+):\n([\s\S]*?)\n\}'
    def rewrite(match):
        nonlocal found_body
        linkage,name,signature,attributes,label,body=match.groups()
        main=name=='body';cold=name=='cold_body' or name.startswith('deopt_resume')
        slots=sorted({int(v) for v in re.findall(r'@"rc_library_object_(\d+)"',body)})
        if not main and not slots:return match[0]
        if not main and not cold:raise UnportableBody('object relocation in unsupported helper')
        arguments=signature.split(', ')
        expected=(3 if abi=='frame' else 4) if main else (5 if name=='cold_body' else 4)
        if len(arguments)!=expected:raise UnportableBody('entry signature mismatch')
        if main:found_body=True
        if main and roots is not None and abi=='callback-free-vectorcall':
            # Read only from the actual function's unchanged code owner. The
            # canonical source watcher still invalidates before code mutation.
            loads,extra=_root_loads(roots,arguments[0].split(' ',1)[1],layout)
            declarations.update(extra)
            for slot in range(count):body=body.replace(f'@"rc_library_object_{slot}"',f'%rpl_object_{slot}')
            body='\n'.join(loads)+('\n' if loads else '')+body
            if counted:
                body=(f'  %rpl_hits = load i64, i64* @"rpl_hits_{index}"\n'
                      '  %rpl_next = add i64 %rpl_hits, 1\n'
                      f'  store i64 %rpl_next, i64* @"rpl_hits_{index}"\n')+body
            return f'define i8* @"rpl_body_{index}"({signature}){attributes}\n{{\n{label}:\n{body}\n}}'
        datum=arguments[0].split(' ',1)[1]
        context=f'rpl_cold_context_{index}' if cold else f'rpl_context_{index}'
        declarations.add(f'declare i8** @"{context}"(i8*)')
        entry=['rpl_context_entry:',f'  %rpl_slots = call i8** @"{context}"(i8* {datum})',
               '  %rpl_valid = icmp ne i8** %rpl_slots, null',
               '  br i1 %rpl_valid, label %rpl_context_ready, label %rpl_context_miss',
               'rpl_context_miss:']
        if cold:
            # A current-state cold transition cannot replay source entry.
            fallback=f'rpl_bad_context_{index}'
            declarations.add(f'declare i8* @"{fallback}"()')
            entry.append(f'  %rpl_fallback = call i8* @"{fallback}"()')
        else:
            fallback='rc_ir_artifact_frame_decline' if abi=='frame' else 'rc_ir_saved_vectorcall'
            if not re.search(r'declare .*@"'+fallback+r'"',text):
                declarations.add(f'declare i8* @"{fallback}"({", ".join(a.rsplit(" ",1)[0] for a in arguments)})')
            entry.append(f'  %rpl_fallback = musttail call i8* @"{fallback}"({signature})')
        entry += ['  ret i8* %rpl_fallback','rpl_context_ready:']
        for slot in slots:
            symbol=f'@"rc_library_object_{slot}"'
            tagged=r'ptrtoint \(i8\* getelementptr \(i8, i8\* '+re.escape(symbol)+r', i64 (\d+)\) to i64\)'
            tags=sorted(set(re.findall(tagged,body)))
            entry += [f'  %rpl_at_{slot} = getelementptr i8*, i8** %rpl_slots, i64 {slot}',
                      f'  %rpl_object_{slot} = load i8*, i8** %rpl_at_{slot}']
            for tag in tags:
                entry += [f'  %rpl_tag_{slot}_{tag} = getelementptr i8, i8* %rpl_object_{slot}, i64 {tag}',
                          f'  %rpl_word_{slot}_{tag} = ptrtoint i8* %rpl_tag_{slot}_{tag} to i64']
            body=re.sub(tagged,lambda m:f'%rpl_word_{slot}_{m[1]}',body)
            body=body.replace(symbol,f'%rpl_object_{slot}')
        if counted and main:
            entry += [f'  %rpl_hits = load i64, i64* @"rpl_hits_{index}"',
                      '  %rpl_next = add i64 %rpl_hits, 1',
                      f'  store i64 %rpl_next, i64* @"rpl_hits_{index}"']
        entry.append(f'  br label %"{label}"')
        exported=f'rpl_body_{index}' if main else f'rpl_cold_{index}' if name=='cold_body' else name
        return f'define{linkage or ""} i8* @"{exported}"({signature}){attributes}\n{{\n'+'\n'.join(entry)+'\n'+label+':\n'+body+'\n}'
    text=re.sub(pattern,rewrite,text)
    if not found_body or 'rc_library_object_' in text:raise UnportableBody('object reference outside canonical body')
    if counted:text+=f'\n@"rpl_hits_{index}" = global i64 0\n'
    return text+'\n'+'\n'.join(sorted(declarations))+'\n'


_COMMON=r'''
#include <Python.h>
#include <stdint.h>
#include <windows.h>
#include "native_artifact.h"
typedef struct {Py_ssize_t cause,next,counts[4];const Py_ssize_t *data;} PlanMap;
typedef struct {int kind,index;const PlanMap *map;} Relocation;
typedef struct {uint64_t version,count;PyObject *keepalive;uint64_t cold_state[2];void *slots[1];} Context;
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
static PyObject *new_weak_plan(PyObject *provider,PyCodeObject *code,int offset){
    PyObject *method=PyObject_GetAttrString(provider,"plan"),*locals=NULL,*kinds=NULL,*empty=NULL,*pc=NULL,*result=NULL;
    if(!method)goto done;
    if(!PyCFunction_Check(method) || PyCFunction_GET_SELF(method)!=provider || PyCFunction_GET_FLAGS(method)!=METH_VARARGS){
        PyErr_SetString(PyExc_ValueError,"canonical native plan factory required");goto done;
    }
    locals=PyTuple_New(code->co_nlocals);kinds=PyTuple_New(code->co_nlocals);empty=PyTuple_New(0);pc=PyLong_FromLong(offset);
    if(!locals || !kinds || !empty || !pc)goto done;
    for(Py_ssize_t i=0;i<code->co_nlocals;i++){
        PyObject *position=PyLong_FromSsize_t(i),*kind=PyLong_FromLong(0);
        if(!position || !kind){Py_XDECREF(position);Py_XDECREF(kind);goto done;}
        PyTuple_SET_ITEM(locals,i,position);PyTuple_SET_ITEM(kinds,i,kind);
    }
    result=PyObject_CallFunctionObjArgs(method,code,pc,pc,locals,empty,locals,kinds,Py_True,NULL);
done:
    Py_XDECREF(method);Py_XDECREF(locals);Py_XDECREF(kinds);Py_XDECREF(empty);Py_XDECREF(pc);return result;
}
static PyObject *new_map_plan(PyObject *provider,PyCodeObject *code,const PlanMap *map){
    PyObject *method=PyObject_GetAttrString(provider,"plan"),*maps[4]={NULL},*cause=NULL,*next=NULL,*result=NULL;
    if(!method)goto done;
    if(!PyCFunction_Check(method) || PyCFunction_GET_SELF(method)!=provider || PyCFunction_GET_FLAGS(method)!=METH_VARARGS){
        PyErr_SetString(PyExc_ValueError,"canonical native plan factory required");goto done;
    }
    cause=PyLong_FromSsize_t(map->cause);next=PyLong_FromSsize_t(map->next);
    if(!cause || !next)goto done;
    Py_ssize_t at=0;
    for(int group=0;group<4;group++){
        maps[group]=PyTuple_New(map->counts[group]);if(!maps[group])goto done;
        for(Py_ssize_t i=0;i<map->counts[group];i++){
            PyObject *value=PyLong_FromSsize_t(map->data[at++]);if(!value)goto done;
            PyTuple_SET_ITEM(maps[group],i,value);
        }
    }
    result=PyObject_CallFunctionObjArgs(method,code,cause,next,maps[0],maps[1],maps[2],maps[3],Py_True,NULL);
done:
    Py_XDECREF(method);Py_XDECREF(cause);Py_XDECREF(next);
    for(int group=0;group<4;group++)Py_XDECREF(maps[group]);return result;
}
static void destroy_raw_state(PyObject *capsule){
    void *state=PyCapsule_GetPointer(capsule,"recompyler.native_raw_state.v1");
    if(state)PyMem_Free(state);
}
static PyObject *new_context(PyObject *fn,PyObject *structures,PyObject *deopt,const Relocation *items,size_t count){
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
        else if(kind==6){ctx->slots[i]=ctx->cold_state;continue;}
        else if(kind==9){
            if(index!=code->co_stacksize+1){PyErr_SetString(PyExc_ValueError,"raw cold-state source capacity mismatch");failed=1;break;}
            void *state=PyMem_Calloc((size_t)index,sizeof(uint64_t));
            if(!state){PyErr_NoMemory();failed=1;break;}
            PyObject *capsule=PyCapsule_New(state,"recompyler.native_raw_state.v1",destroy_raw_state);
            if(!capsule){PyMem_Free(state);failed=1;break;}
            ctx->slots[i]=state;
            if(PyList_Append(ctx->keepalive,capsule)<0)failed=1;
            Py_DECREF(capsule);continue;
        }
        else if(kind==7 || kind==8){
            PyObject *plan=kind==7?new_weak_plan(deopt,code,index):new_map_plan(deopt,code,items[i].map);
            if(!plan){failed=1;break;}
            ctx->slots[i]=plan;
            if(PyList_Append(ctx->keepalive,plan)<0)failed=1;
            Py_DECREF(plan);continue;
        }
        if(!value){failed=1;if(!PyErr_Occurred())PyErr_SetString(PyExc_ValueError,"invalid native relocation");}
        ctx->slots[i]=value;
    }
    Py_DECREF(code);
    if(!failed && structures && PyList_Append(ctx->keepalive,structures)<0)failed=1;
    if(!failed && deopt && PyList_Append(ctx->keepalive,deopt)<0)failed=1;
    if(failed){Py_DECREF(ctx->keepalive);PyMem_Free(ctx);return NULL;}
    PyObject *capsule=PyCapsule_New(ctx,"recompyler.native_context.v1",destroy_context);
    if(!capsule){Py_DECREF(ctx->keepalive);PyMem_Free(ctx);}return capsule;
}
'''


def _shim(entries, helpers, stamp, *, counted=False, entry_helpers=None, root_entries=()):
    declarations=[];rows=[];factories=[]
    for name in sorted(helpers):declarations.append(f'void *__imp_{name}=NULL;')
    immortal={'None':0,'True':1,'False':2,'float_type':3,'int_type':4,'SystemError':5,'empty':6}
    kinds={'code':0,'constant':1,'name':2,'structure_cache':3,'immortal':4,'small_int':5,'cold_state':6,'cold_plan':7,'deopt_plan':8,'raw_state':9}
    for i,item in enumerate(entries):
        fn,owner,relocations,name,digest=item
        frame=owner.abi=='frame'
        owner_symbol='rc_ir_artifact_frame_owner' if frame else 'rc_ir_callback_free_owner'
        declarations.append(f'extern void *rpl_body_{i};')
        if (relocations and i not in root_entries) or frame:
            declarations.append(f'__declspec(dllexport) void **rpl_context_{i}(void *datum){{return context_slots(((PyObject*(*)(void*))__imp_{owner_symbol})(datum),{len(relocations)});}}')
        if owner.cold_address:
            declarations += [f'extern void *rpl_cold_{i};',
                f'__declspec(dllexport) void **rpl_cold_context_{i}(void *datum){{return context_slots(((PyObject*(*)(void*))__imp_rc_ir_callback_free_cold_owner)(datum),{len(relocations)});}}',
                f'__declspec(dllexport) PyObject *rpl_bad_context_{i}(void){{PyErr_SetString(PyExc_SystemError,"missing pinned native cold context");return NULL;}}']
        encoded=[]
        for d in relocations:
            if d[0] not in kinds:raise UnportableBody('unsupported DLL relocation: '+d[0])
            if d[0]=='deopt_plan':
                cause,next_pc,*maps=d[1:]
                label=f'plan_{i}_{len(encoded)}'
                declarations.append(f'static const Py_ssize_t {label}_data[]={{'+','.join(str(n) for values in maps for n in values)+'};')
                declarations.append(f'static const PlanMap {label}={{'+str(cause)+','+str(next_pc)+',{'+','.join(str(len(values)) for values in maps)+'},'+label+'_data};')
                encoded.append('{8,0,&'+label+'}');continue
            n=immortal[d[1]] if d[0]=='immortal' else d[1] if len(d)>1 else 0
            encoded.append('{'+str(kinds[d[0]])+','+str(n)+',NULL}')
        declarations.append(f'static const Relocation relocations_{i}[]={{'+(','.join(encoded) or '{0,0}')+'};')
        statements=[]
        required=helpers if entry_helpers is None else entry_helpers[i]
        has_structure=any(h.startswith('rc_structure_') for h in required) or any(d[0]=='structure_cache' for d in relocations)
        groups={}
        for h in sorted(required):
            if h.startswith('rc_structure_'):
                statements.append(f'if(structure_helper(&__imp_{h},structures,"{h}")<0)goto error;');continue
            if h.startswith('rc_ir_artifact_frame_'):group,key='artifact',h.removeprefix('rc_ir_artifact_')
            elif h.startswith('rc_ir_frame_'):group,key='frames',h.removeprefix('rc_ir_frame_')
            elif h=='rc_ir_deopt_reify':group,key='deopt','reify'
            elif h=='rc_ir_saved_vectorcall':group,key='entry','saved'
            elif h.startswith('rc_ir_callback_free_'):group,key='entry',h.removeprefix('rc_ir_callback_free_')
            else:raise UnportableBody('DLL helper lacks canonical native binder: '+h)
            groups[group]=True
            statements.append(f'if(set_helper(&__imp_{h},{group},"{key}")<0)goto error;')
        setup=['PyObject *entry=NULL,*artifact=NULL,*frames=NULL,*provider=NULL,*structures=NULL,*deopt=NULL,*deopt_provider=NULL,*loader=NULL,*result=NULL;']
        if has_structure:setup.append('structures=PyImport_ImportModule("recompyler._structure_ops_native");if(!structures)goto error;')
        for group in groups:
            if group=='deopt':
                setup.append('loader=PyImport_ImportModule("recompyler._rploader");if(!loader)goto error;deopt_provider=call_native(loader,"_load_deopt_native");if(!deopt_provider)goto error;deopt=call_native(deopt_provider,"addresses");if(!deopt)goto error;')
            elif group=='frames':
                setup.append('provider=PyImport_ImportModule("recompyler._source_frames_native");if(!provider)goto error;frames=call_native(provider,"addresses");if(!frames)goto error;')
            else:
                method='_artifact_entry_addresses' if group=='artifact' else '_callback_free_addresses'
                setup.append(f'{group}=call_native(native,"{method}");if(!{group})goto error;')
        cleanup='Py_XDECREF(entry);Py_XDECREF(artifact);Py_XDECREF(frames);Py_XDECREF(provider);Py_XDECREF(structures);Py_XDECREF(deopt);Py_XDECREF(deopt_provider);Py_XDECREF(loader);return result;'
        result=f'new_context(fn,structures,deopt_provider,relocations_{i},{len(relocations)})' if (relocations and i not in root_entries) or frame else 'Py_NewRef(Py_None)'
        factories.append(f'static PyObject *bind_{i}(PyObject *fn,PyObject *native,PyObject *heap){{'+''.join(setup+statements)+f'result={result};error:'+cleanup+'}')
        frame_metadata='NULL'
        if frame:
            pcs=sorted(op.offset for op in dis.get_instructions(fn) if op.opname in ('POP_JUMP_IF_NONE','POP_JUMP_IF_NOT_NONE','POP_JUMP_IF_TRUE','POP_JUMP_IF_FALSE'))
            declarations.append(f'static const uint32_t branches_{i}[]={{'+(','.join(map(str,pcs)) or '0')+'};')
            declarations.append(f'static const RecompylerFrameV1 frame_{i}={{sizeof(RecompylerFrameV1),{owner.entry_offset},{len(pcs)},branches_{i}}};')
            frame_metadata=f'&frame_{i}'
        cold_address=f'(void*)&rpl_cold_{i}' if owner.cold_address else 'NULL'
        rows.append('{sizeof(RecompylerEntryV1),'+str(3 if frame else 4)+','+json.dumps(name)+',{'+','.join(map(str,digest))+f'}},(void*)&rpl_body_{i},{cold_address},bind_{i},{frame_metadata}'+'}')
    if counted:
        declarations += [f'extern uint64_t rpl_hits_{i};' for i in range(len(entries))]
        cases=''.join(f'case {i}:return rpl_hits_{i};' for i in range(len(entries)))
        factories.append('__declspec(dllexport) uint64_t Recompyler_EntryHits(size_t index){switch(index){'+cases+'default:return 0;}}')
    if not rows:
        return _COMMON+'\n'+f'static const RecompylerArtifactV1 manifest={{sizeof(RecompylerArtifactV1),1,"{stamp}",0,NULL}};\n'+ '__declspec(dllexport) const RecompylerArtifactV1 *Recompyler_ArtifactV1(void){return &manifest;}\n'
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


def _indexed_buffer_reports(kernels):
    """Physical image slots have one deterministic order, independent of JSON."""
    return {name:dict(kernels[name],slot_index=index) for index,name in enumerate(sorted(kernels))}


def _buffer_shim(kernels,stamp):
    declarations=[];rows=[]
    for symbol in sorted(kernels):
        record=kernels[symbol]
        declarations.append(f'extern int64_t {symbol}(double*,int64_t,int64_t*,int64_t,int64_t*,int64_t,uint8_t*,int64_t);')
        digest=','.join(map(str,bytes.fromhex(record['source_digest'])))
        code=record['result_schema_code']
        rows.append('{sizeof(RecompylerBufferEntryV1),1,'+json.dumps(symbol)+',{'+digest+'},'+symbol+','+str(len(code))+','+(json.dumps(code) if code else 'NULL')+'}')
    return '\n'+'\n'.join(declarations)+'\nstatic const RecompylerBufferEntryV1 buffer_entries[]={'+','.join(rows)+'};\n'+f'static const RecompylerBufferArtifactV1 buffer_manifest={{sizeof(RecompylerBufferArtifactV1),1,"{stamp}",{len(rows)},buffer_entries}};\n'+'__declspec(dllexport) const RecompylerBufferArtifactV1 *Recompyler_BufferKernelsV1(void){return &buffer_manifest;}\n'


def _prepare_buffer_kernel(kernel,machine):
    """Canonical raw ABI validation and O3 preparation for DLLs and cached objects."""
    from llvmlite import binding,ir
    from recompyler.ir.heap_buffers import BufferKernel
    from recompyler.ir.llvm_semantics import optimize_module
    if type(kernel) is not BufferKernel:raise TypeError('canonical raw buffer kernel required')
    if type(kernel.symbol) is not str or re.fullmatch(r'[A-Za-z_][A-Za-z_0-9]*',kernel.symbol) is None:
        raise UnportableBody('invalid raw kernel symbol')
    if type(kernel.source_digest) is not str or re.fullmatch(r'[0-9a-f]{64}',kernel.source_digest) is None:
        raise UnportableBody('invalid raw source digest')
    if type(kernel.result_schema_code) is not str or len(kernel.result_schema_code)>32 or (kernel.result_schema_code and re.fullmatch(r'L+[fib]',kernel.result_schema_code) is None):
        raise UnportableBody('invalid closed result schema')
    word=ir.IntType(64)
    prototype=ir.FunctionType(word,[ir.DoubleType().as_pointer(),word,word.as_pointer(),word,
                                    word.as_pointer(),word,ir.IntType(8).as_pointer(),word])
    function=kernel.module.globals.get(kernel.symbol)
    if not isinstance(function,ir.Function) or function.is_declaration or function.function_type!=prototype:
        raise UnportableBody('raw kernel ABI mismatch')
    native=binding.parse_assembly(str(kernel.module));native.verify()
    function=native.get_function(kernel.symbol)
    if function.is_declaration:raise UnportableBody('raw kernel body missing')
    native.triple=binding.get_process_triple();native.data_layout=str(machine.target_data)
    optimize_module(native,machine)
    return native,{'abi':'heap-buffers-v1','source_digest':kernel.source_digest,
                   'functions':kernel.function_count,'result_schema_code':kernel.result_schema_code,
                   'representation':kernel.representation,'float_domain_proved':kernel.float_domain_proved}


def _link_image(source,objects,folder,output,kernel_reports):
    """Link the canonical stamped shim and explicit object subset offline."""
    from setuptools._distutils.ccompiler import new_compiler
    from setuptools._distutils.sysconfig import customize_compiler
    import sysconfig
    compiler=new_compiler();customize_compiler(compiler)
    compiled=compiler.compile([str(source)],output_dir=str(folder/'obj'),include_dirs=[sysconfig.get_path('include'),str(Path(__file__).resolve().parents[1])],extra_postargs=['/O2'])
    exports={'export_symbols':list(kernel_reports)} if kernel_reports else {}
    compiler.link_shared_object(compiled+objects,str(output),libraries=['python314'],library_dirs=[str(Path(sys.base_prefix)/'libs')],extra_postargs=['/INCREMENTAL:NO'],**exports)


def build_native_dll(entries, output, *, counted=False, buffer_kernels=()):
    """Link name -> (function, FramelessCandidate/LoweredFunction), offline only.

    Admission and default-install receipts remain the caller's whole-program
    responsibility. This function never installs or executes a source function.
    Optional raw buffer kernels are linked leaves, with no Python entry or
    semantic admission. Their buffers and source/PC/lifetime proofs belong to
    the native caller. An image containing only leaves installs nothing.
    """
    if type(counted) is not bool:raise TypeError('counted must be bool')
    from llvmlite import binding, ir
    from recompyler import _rploader
    from recompyler.ir.llvm_semantics import optimize_module
    if sys.platform!='win32':raise UnportableBody('Windows DLL toolchain required')
    if type(buffer_kernels) is not tuple:raise TypeError('buffer_kernels must be a tuple')
    if not 1<=len(entries)+len(buffer_kernels)<=4096:raise ValueError('1..4096 entries or raw kernels required')
    output=Path(output).resolve();folder=output.parent/(output.name+'.build');folder.mkdir(parents=True,exist_ok=True)
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    machine=binding.Target.from_default_triple().create_target_machine(codemodel='default',opt=3)
    items=[];objects=[];helpers=set();entry_helpers=[];root_entries=set()
    for i,(name,pair) in enumerate(entries.items()):
        fn,compiled=pair
        if type(name) is not str or not name or '\0' in name or not name.isascii():raise ValueError('nonempty ASCII entry name required')
        if type(fn) is not FunctionType:raise TypeError('exact source function required')
        code=fn.__code__;owner=_certified_owner(fn,compiled,code)
        if owner.optimization_level!=3:raise UnportableBody('canonical LLVM O3 owner required')
        has_cold=bool(owner.cold_address or owner.cold_plans or owner.cold_state is not None)
        if has_cold and (owner.abi!='callback-free-vectorcall' or not owner.cold_address or owner.cold_state is None or not owner.cold_plans or
                dict(owner.compile_options).get('body_kind')!='numeric' and len(owner.cold_plans)!=2):
            raise UnportableBody('incomplete native cold maps')
        digest=_rploader.code_digest(code)
        text,relocations=_normalise(fn,owner,code=code)
        roots=_source_roots(code,relocations) if owner.abi=='callback-free-vectorcall' else None
        layout=None
        if roots is not None:
            from recompyler.ir import _entry_native
            layout=_entry_native._artifact_layout();root_entries.add(i)
        text=_context_ir(text,len(relocations),i,owner.abi,counted=counted,roots=roots,layout=layout)
        native=binding.parse_assembly(text);native.verify()
        owner_helper='rc_ir_artifact_frame_owner' if owner.abi=='frame' else 'rc_ir_callback_free_owner'
        required={owner_helper} if (relocations and i not in root_entries) or owner.abi=='frame' else set()
        if has_cold:required.add('rc_ir_callback_free_cold_owner')
        # Canonical helper IATs hold only process-stable C addresses. The OS
        # resolves all code/data relocations when it maps this linked image.
        for value in list(native.functions)+list(native.global_variables):
            if value.is_declaration and value.name.startswith('rc_'):
                required.add(value.name);value.storage_class='dllimport'
            elif value.is_declaration and not value.name.startswith(('llvm.','rpl_context_')):
                value.storage_class='dllimport'
            elif not value.is_declaration and value.name not in (f'rpl_body_{i}',f'rpl_cold_{i}',f'rpl_hits_{i}'):
                value.linkage='internal'
        helpers.update(required);entry_helpers.append(required)
        native.triple=binding.get_process_triple();native.data_layout=str(machine.target_data)
        optimize_module(native,machine);data=machine.emit_object(native)
        target=folder/f'body_{i}.obj';target.write_bytes(data);objects.append(str(target))
        if fn.__code__ is not code:raise UnportableBody('source changed during DLL export')
        items.append((fn,owner,relocations,name,digest))
    kernel_reports={}
    if buffer_kernels:
        for i,kernel in enumerate(buffer_kernels):
            native,record=_prepare_buffer_kernel(kernel,machine)
            if kernel.symbol in kernel_reports:raise ValueError('duplicate raw kernel symbol')
            target=folder/f'buffer_{i}.obj';target.write_bytes(machine.emit_object(native));objects.append(str(target))
            kernel_reports[kernel.symbol]=record
    kernel_reports=_indexed_buffer_reports(kernel_reports)
    shim=_shim(items,helpers,_rploader.build_stamp(),counted=counted,entry_helpers=entry_helpers,root_entries=root_entries)
    if kernel_reports:shim+=_buffer_shim(kernel_reports,_rploader.build_stamp())
    source=folder/'artifact.c';source.write_text(shim,encoding='utf-8')
    _link_image(source,objects,folder,output,kernel_reports)
    for fn,owner,relocations,name,digest in items:
        if _rploader.code_digest(fn.__code__)!=digest:raise UnportableBody('source changed during DLL linking')
    report={'path':str(output),'entries':len(items),'backend':'llvm-O3-coff','counted':counted,'runtime_stamp':_rploader.build_stamp(),
            'object_digest':hashlib.sha256(output.read_bytes()).hexdigest(),
            'functions':{name:{'code_digest':digest.hex(),'abi':owner.abi,'compile_options':dict(owner.compile_options)} for fn,owner,relocations,name,digest in items}}
    if kernel_reports:report['buffer_kernels']=kernel_reports
    output.with_suffix(output.suffix+'.json').write_text(json.dumps(report,sort_keys=True,indent=2),encoding='utf-8')
    return report
