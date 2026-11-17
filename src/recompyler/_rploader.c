/* Minimal cached-program delivery: OS load, native stamp/code checks, canonical
 * entry installation. Offline compilation and default-winner policy live elsewhere. */
#define PY_SSIZE_T_CLEAN
#define Py_BUILD_CORE_MODULE
#define _WIN32_WINNT 0x0A00
#include <Python.h>
#include <windows.h>
#include <stdint.h>
#include <string.h>
#include <wchar.h>
#include "internal/pycore_interp_structs.h"
#include "opcode_ids.h"
#include "native_artifact.h"
#include "native_fingerprint.h"
/* GIL-held C-image events, shared by package/loader aliases. Lifecycle fields
 * never change on source operations or unrelated imports. buffer_kernel_calls
 * increments only when an explicitly bound raw slot actually invokes its body. */
static struct {
    unsigned long long artifact_load_calls, artifact_unload_calls;
    unsigned long long artifact_owners_live, artifact_attach_successes;
    unsigned long long arena_backing_allocations, arena_backing_frees;
    unsigned long long arena_backing_bytes_live, module_filters_live, buffer_kernel_calls;
} rploader_events;
static void rploader_release_image(HMODULE image){
    if(FreeLibrary(image))++rploader_events.artifact_unload_calls;
}
#include "native_arena.h"
#include "native_materialize.h"
#include "native_index.h"
#include "native_filter.h"
#if PY_VERSION_HEX != 0x030e04f0 || defined(Py_GIL_DISABLED) || defined(Py_DEBUG) || defined(Py_TRACE_REFS)
#error Native artifacts require release GIL-enabled CPython 3.14.4
#endif
#ifndef RECOMPYLER_RUNTIME_STAMP
#error Build-time native runtime stamp required
#endif
#ifndef RECOMPYLER_EXTENSION_SUFFIX
#error Build-time extension suffix required
#endif
PyMODINIT_FUNC PyInit__rploader(void);

typedef RecompylerOwnerV1 ArtifactOwner;
static int owner_traverse(ArtifactOwner *self,visitproc visit,void *arg){Py_VISIT(self->resources);return 0;}
static int owner_clear(ArtifactOwner *self){Py_CLEAR(self->resources);return 0;}
static void owner_dealloc(ArtifactOwner *self){
    PyObject_GC_UnTrack(self);
    owner_clear(self); /* Native resource destructors execute while DLL is mapped. */
    if(self->image){
        rploader_release_image(self->image);
        --rploader_events.artifact_owners_live;
    }
    Py_TYPE(self)->tp_free((PyObject*)self);
}
static PyTypeObject ArtifactOwnerType={
    PyVarObject_HEAD_INIT(NULL,0)
    .tp_name="recompyler._rploader.ArtifactOwner",.tp_basicsize=sizeof(ArtifactOwner),
    .tp_dealloc=(destructor)owner_dealloc,.tp_flags=Py_TPFLAGS_DEFAULT|Py_TPFLAGS_HAVE_GC,
    .tp_traverse=(traverseproc)owner_traverse,.tp_clear=(inquiry)owner_clear,
};

/* Resolve the canonical extension beside this binary. Importing ir/__init__.py
 * would import the compiler. Frozen importlib performs the normal dynamic load
 * under its per-module lock, without resolving a Python parent package. */
static PyObject *package_directory(void){
    HMODULE own=NULL;
    if(!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS|GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                          (LPCWSTR)(uintptr_t)PyInit__rploader,&own))return PyErr_SetFromWindowsErr(0);
    wchar_t path[32768];DWORD length=GetModuleFileNameW(own,path,32768);
    if(!length || length>=32768)return PyErr_SetFromWindowsErr(ERROR_FILENAME_EXCED_RANGE);
    wchar_t *slash=wcsrchr(path,L'\\');
    if(!slash){PyErr_SetString(PyExc_ImportError,"native loader package path unavailable");return NULL;}
    return PyUnicode_FromWideChar(path,slash-path+1);
}
static PyObject *native_path(const char *shortname){
    PyObject *directory=package_directory();
    if(!directory)return NULL;
    PyObject *result=PyUnicode_FromFormat("%Uir\\%s%s",directory,shortname,RECOMPYLER_EXTENSION_SUFFIX);
    Py_DECREF(directory);return result;
}
static PyObject *canonical_native(const char *shortname){
    PyObject *bootstrap=PyImport_ImportModule("_frozen_importlib");
    PyObject *external=bootstrap?PyImport_ImportModule("_frozen_importlib_external"):NULL;
    if(!external){Py_XDECREF(bootstrap);return NULL;}
    PyObject *name=PyUnicode_FromFormat("recompyler.ir.%s",shortname),*manager_type=PyObject_GetAttrString(bootstrap,"_ModuleLockManager");
    PyObject *manager=name&&manager_type?PyObject_CallOneArg(manager_type,name):NULL;
    Py_XDECREF(manager_type);
    PyObject *entered=manager?PyObject_CallMethod(manager,"__enter__",NULL):NULL;
    PyObject *module=NULL;
    if(!entered)goto done;
    Py_DECREF(entered);
    module=PyImport_GetModule(name);
    if(!module && !PyErr_Occurred()){
        PyObject *path=native_path(shortname),*loader_type=PyObject_GetAttrString(external,"ExtensionFileLoader");
        PyObject *loader=path&&loader_type?PyObject_CallFunctionObjArgs(loader_type,name,path,NULL):NULL;
        PyObject *spec_type=loader?PyObject_GetAttrString(bootstrap,"ModuleSpec"):NULL;
        PyObject *spec=spec_type?PyObject_CallFunctionObjArgs(spec_type,name,loader,NULL):NULL;
        if(spec){
            if(PyObject_SetAttrString(spec,"origin",path)==0)
                module=PyObject_CallMethod(bootstrap,"_load_unlocked","O",spec);
        }
        Py_XDECREF(spec);Py_XDECREF(spec_type);Py_XDECREF(loader);Py_XDECREF(loader_type);Py_XDECREF(path);
    }
    /* Preserve a real loader failure while releasing the import lock. */
    PyObject *error=PyErr_GetRaisedException();
    PyObject *exited=PyObject_CallMethod(manager,"__exit__","OOO",Py_None,Py_None,Py_None);
    if(error){PyErr_Clear();PyErr_SetRaisedException(error);}
    else if(!exited)Py_CLEAR(module);
    Py_XDECREF(exited);
    if(module){
        PyModuleDef *definition=PyModule_CheckExact(module)?PyModule_GetDef(module):NULL;
        if(!definition || strcmp(definition->m_name,shortname)){
            Py_CLEAR(module);
            PyErr_SetString(PyExc_ImportError,"canonical native runtime module required");
        }
    }
done:
    Py_XDECREF(manager);Py_XDECREF(name);Py_DECREF(external);Py_DECREF(bootstrap);
    return module;
}
static PyObject *native_method_flags(PyObject *module,const char *name,int flags){
    if(!PyModule_CheckExact(module)){PyErr_SetString(PyExc_ImportError,"canonical native module required");return NULL;}
    PyModuleDef *definition=PyModule_GetDef(module);
    PyMethodDef *declared=definition?definition->m_methods:NULL;
    while(declared && declared->ml_name && strcmp(declared->ml_name,name))++declared;
    PyObject *method=PyDict_GetItemString(PyModule_GetDict(module),name);
    /* Module dictionaries are mutable. Same-self/same-flags aliases can select
     * an installer with a different native body ABI; trust the C method table. */
    if(!declared || !declared->ml_name || declared->ml_flags!=flags ||
       !method || !Py_IS_TYPE(method,&PyCFunction_Type) || PyCFunction_GET_SELF(method)!=module ||
       PyCFunction_GET_FLAGS(method)!=flags || PyCFunction_GET_FUNCTION(method)!=declared->ml_meth){
        PyErr_SetString(PyExc_RuntimeError,"canonical native entry method unavailable");return NULL;
    }
    return Py_NewRef(method);
}
static PyObject *native_method(PyObject *module,const char *name){return native_method_flags(module,name,METH_VARARGS);}
static int frame_metadata_valid(const RecompylerFrameV1 *metadata,PyCodeObject *code){
    if(!metadata || metadata->struct_size!=sizeof(*metadata) ||
       metadata->entry_offset!=(uint32_t)(code->_co_firsttraceable*2) ||
       code->co_flags&(CO_GENERATOR|CO_COROUTINE|CO_ASYNC_GENERATOR))return 0;
    PyObject *bytes=PyCode_GetCode(code);
    if(!bytes)return -1;
    Py_ssize_t length=PyBytes_GET_SIZE(bytes);
    const unsigned char *words=(const unsigned char*)PyBytes_AS_STRING(bytes);
    int valid=metadata->branch_count<=(size_t)length/2 && (!metadata->branch_count || metadata->branch_pcs);
    if(metadata->entry_offset>=(uint32_t)length || words[metadata->entry_offset]!=RESUME)valid=0;
    for(size_t i=0;valid && i<metadata->branch_count;i++){
        uint32_t pc=metadata->branch_pcs[i];
        if(pc&1 || (uint64_t)pc+2>=(uint64_t)length){valid=0;break;}
        unsigned char op=words[pc];
        if(op!=POP_JUMP_IF_NONE && op!=POP_JUMP_IF_NOT_NONE && op!=POP_JUMP_IF_FALSE && op!=POP_JUMP_IF_TRUE)valid=0;
        if(i && metadata->branch_pcs[i-1]>=pc)valid=0;
    }
    Py_DECREF(bytes);return valid;
}
static PyObject *install_frame_artifact(PyObject *native,PyObject *function,PyObject *address,
                                       PyObject *owner,PyObject *expected,PyObject *prepared,
                                       const RecompylerFrameV1 *metadata){
    PyObject *frames=PyImport_ImportModule("recompyler._source_frames_native"),*method=NULL,*addresses=NULL;
    PyObject *values=NULL,*names=NULL,*varnames=NULL,*branches=NULL,*offset=NULL,*depth=NULL,*installer=NULL,*result=NULL;
    if(!frames)goto done;
    PyModuleDef *definition=PyModule_CheckExact(frames)?PyModule_GetDef(frames):NULL;
    if(!definition || strcmp(definition->m_name,"_source_frames_native")){
        PyErr_SetString(PyExc_ImportError,"canonical native source binder required");goto done;
    }
    method=native_method_flags(frames,"addresses",METH_NOARGS);
    if(!method)goto done;
    addresses=PyObject_CallNoArgs(method);
    if(!addresses)goto done;
    if(!PyDict_CheckExact(addresses)){PyErr_SetString(PyExc_TypeError,"native binder address dictionary required");goto done;}
    PyObject *enter=PyDict_GetItemString(addresses,"enter"),*leave=PyDict_GetItemString(addresses,"leave_raw");
    PyObject *run=PyDict_GetItemString(addresses,"run_vectorcall"),*keywords=PyDict_GetItemString(addresses,"enter_keywords");
    if(!enter || !leave || !run || !keywords){PyErr_SetString(PyExc_ImportError,"native binder addresses unavailable");goto done;}
    PyCodeObject *code=(PyCodeObject*)expected;
    Py_ssize_t argc=code->co_argcount,kwonly=code->co_kwonlyargcount;
    values=PyTuple_New(argc+kwonly);if(!values)goto done;
    for(Py_ssize_t i=0;i<argc+kwonly;i++)PyTuple_SET_ITEM(values,i,Py_NewRef(Py_None));
    if(kwonly){
        varnames=PyCode_GetVarnames(code);if(!varnames)goto done;
        names=PyTuple_GetSlice(varnames,argc,argc+kwonly);
    }else names=Py_NewRef(Py_None);
    branches=PyTuple_New((Py_ssize_t)metadata->branch_count);if(!branches)goto done;
    for(Py_ssize_t i=0;i<(Py_ssize_t)metadata->branch_count;i++){
        PyObject *pc=PyLong_FromUnsignedLong(metadata->branch_pcs[i]);if(!pc)goto done;
        PyTuple_SET_ITEM(branches,i,pc);
    }
    offset=PyLong_FromUnsignedLong(metadata->entry_offset);depth=PyLong_FromLong(0);
    installer=native_method(native,"install_frame_entry");
    if(names && offset && depth && installer)
        result=PyObject_CallFunctionObjArgs(installer,function,address,owner,values,enter,leave,run,
            branches,offset,expected,prepared,depth,names,keywords,NULL);
done:
    Py_XDECREF(installer);Py_XDECREF(depth);Py_XDECREF(offset);Py_XDECREF(branches);Py_XDECREF(varnames);
    Py_XDECREF(names);Py_XDECREF(values);Py_XDECREF(addresses);Py_XDECREF(method);Py_XDECREF(frames);
    return result;
}
static HMODULE load_image(PyObject *filename){
    PyObject *path=PyOS_FSPath(filename);
    if(!path)return NULL;
    if(!PyUnicode_Check(path)){Py_DECREF(path);PyErr_SetString(PyExc_TypeError,"artifact path must be text");return NULL;}
    Py_ssize_t size=0;wchar_t *wide=PyUnicode_AsWideCharString(path,&size);Py_DECREF(path);
    if(!wide)return NULL;
    if((Py_ssize_t)wcslen(wide)!=size){PyMem_Free(wide);PyErr_SetString(PyExc_ValueError,"embedded null in artifact path");return NULL;}
    DWORD required=GetFullPathNameW(wide,0,NULL,NULL);
    if(!required){PyMem_Free(wide);return NULL;}
    wchar_t *absolute=PyMem_Malloc((size_t)required*sizeof(wchar_t));
    if(!absolute){PyMem_Free(wide);PyErr_NoMemory();return NULL;}
    DWORD actual=GetFullPathNameW(wide,required,absolute,NULL);PyMem_Free(wide);
    HMODULE image=actual && actual<required?LoadLibraryExW(absolute,NULL,
        LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR|LOAD_LIBRARY_SEARCH_DEFAULT_DIRS):NULL;
    PyMem_Free(absolute);
    if(image)++rploader_events.artifact_load_calls;
    return image;
}
#include "native_buffer_slots.h"
static PyObject *build_stamp(PyObject *module,PyObject *unused){return PyUnicode_FromString(RECOMPYLER_RUNTIME_STAMP);}
static PyObject *code_digest(PyObject *module,PyObject *code){
    if(!PyCode_Check(code)){PyErr_SetString(PyExc_TypeError,"code object required");return NULL;}
    return rploader_code_digest((PyCodeObject*)code);
}
static PyObject *attach(PyObject *module,PyObject *args){
    PyObject *function,*filename;const char *entry_name;
    if(!PyArg_ParseTuple(args,"OOs:attach",&function,&filename,&entry_name))return NULL;
    if(!PyFunction_Check(function)){PyErr_SetString(PyExc_TypeError,"original Python function required");return NULL;}
    if(PyInterpreterState_GetID(PyInterpreterState_Get())!=0){PyErr_SetString(PyExc_RuntimeError,"native artifacts require main interpreter");return NULL;}
    PyObject *expected=Py_NewRef((PyObject*)PyFunction_GetCode(function));
    PyObject *digest=rploader_code_digest((PyCodeObject*)expected);
    if(!digest){
        Py_DECREF(expected);
        if(PyErr_ExceptionMatches(PyExc_ValueError)){PyErr_Clear();Py_RETURN_NONE;}
        return NULL;
    }
    HMODULE image=load_image(filename);
    if(!image){Py_DECREF(expected);Py_DECREF(digest);if(PyErr_Occurred())return NULL;Py_RETURN_NONE;}
    RecompylerArtifactGetterV1 getter=(RecompylerArtifactGetterV1)(uintptr_t)GetProcAddress(image,"Recompyler_ArtifactV1");
    const RecompylerArtifactV1 *manifest=getter?getter():NULL;
    const RecompylerEntryV1 *entry=NULL;
    if(manifest && manifest->struct_size==sizeof(*manifest) && manifest->version==RECOMPYLER_ARTIFACT_VERSION &&
       manifest->runtime_stamp && !strcmp(manifest->runtime_stamp,RECOMPYLER_RUNTIME_STAMP) &&
       manifest->entry_count<=4096 && (manifest->entries || !manifest->entry_count)){
        for(size_t i=0;i<manifest->entry_count;i++){
            const RecompylerEntryV1 *candidate=manifest->entries+i;
            if(candidate->struct_size!=sizeof(*candidate) || !candidate->name){entry=NULL;break;}
            if(!strcmp(candidate->name,entry_name)){
                if(entry){entry=NULL;break;} /* Ambiguous manifest names decline. */
                entry=candidate;
            }
        }
    }
    if(!entry || !entry->body || (entry->entry_abi!=3 && entry->entry_abi!=4 && entry->entry_abi!=5) ||
       memcmp(entry->code_digest,PyBytes_AS_STRING(digest),32)){
        rploader_release_image(image);Py_DECREF(expected);Py_DECREF(digest);Py_RETURN_NONE;
    }
    Py_DECREF(digest);
    if(entry->entry_abi==3){
        int valid=PyThreadState_Get()->interp->jit?frame_metadata_valid(entry->frame,(PyCodeObject*)expected):0;
        if(valid<=0){rploader_release_image(image);Py_DECREF(expected);if(valid<0)return NULL;Py_RETURN_NONE;}
    }
    if(!(ArtifactOwnerType.tp_flags & Py_TPFLAGS_READY) && PyType_Ready(&ArtifactOwnerType)<0){
        rploader_release_image(image);Py_DECREF(expected);return NULL;
    }
    ArtifactOwner *owner=PyObject_GC_New(ArtifactOwner,&ArtifactOwnerType);
    if(!owner){rploader_release_image(image);Py_DECREF(expected);return NULL;}
    owner->image=image;owner->resources=NULL;
    ++rploader_events.artifact_owners_live;PyObject_GC_Track(owner);
    PyObject *native=canonical_native("_entry_native"),*heap=NULL,*installer=NULL,*result=NULL,*prepared=NULL;
    PyObject *address=PyLong_FromVoidPtr(entry->body);
    if(!address)goto done;
    if(!native){
        if(PyErr_ExceptionMatches(PyExc_ImportError)){PyErr_Clear();result=Py_NewRef(Py_None);}
        goto done;
    }
    if(entry->entry_abi==3){
        installer=native_method(native,"prepare_frame_entry");
        if(!installer)goto done;
        prepared=PyObject_CallFunctionObjArgs(installer,function,address,owner,expected,NULL);
        Py_CLEAR(installer);
        if(!prepared)goto done;
    }
    if(entry->bind){
        heap=PyImport_ImportModule("recompyler._heap");
        if(!heap)goto done;
        owner->resources=entry->bind(function,native,heap);
        if(!owner->resources){
            if(PyErr_ExceptionMatches(PyExc_ValueError)){PyErr_Clear();result=Py_NewRef(Py_None);}
            goto done;
        }
    }
    if(PyFunction_GetCode(function)!=expected){result=Py_NewRef(Py_None);goto done;}
    if(entry->entry_abi==3){
        result=install_frame_artifact(native,function,address,(PyObject*)owner,expected,prepared,entry->frame);
        if(!result && (PyErr_ExceptionMatches(PyExc_ValueError) || PyErr_ExceptionMatches(PyExc_RuntimeError) || PyErr_ExceptionMatches(PyExc_ImportError))){
            PyErr_Clear();result=Py_NewRef(Py_None);
        }
        goto check_active;
    }
    installer=native_method(native,entry->entry_abi==4?"_install_callback_free_entry":"install_vectorcall_entry");
    if(!installer)goto done;
    PyObject *cold=entry->cold_body?PyLong_FromVoidPtr(entry->cold_body):Py_NewRef(Py_None);
    if(address && cold){
        if(entry->entry_abi==4)
            result=PyObject_CallFunctionObjArgs(installer,function,address,owner,expected,cold,NULL);
        else result=PyObject_CallFunctionObjArgs(installer,function,address,owner,expected,NULL);
    }
    Py_XDECREF(cold);
check_active:
    if(result && result!=Py_None){
        PyObject *active=PyObject_GetAttrString(result,"active");
        int admitted=active?PyObject_IsTrue(active):-1;Py_XDECREF(active);
        if(admitted<0)Py_CLEAR(result);
        else if(!admitted){Py_DECREF(result);result=Py_NewRef(Py_None);}
        else ++rploader_events.artifact_attach_successes;
    }
done:
    if(prepared && (!result || result==Py_None)){
        PyObject *error=PyErr_GetRaisedException();
        PyObject *closed=PyObject_CallMethod(prepared,"close",NULL);Py_XDECREF(closed);
        if(error){PyErr_Clear();PyErr_SetRaisedException(error);}
        else if(!closed)Py_CLEAR(result);
    }
    Py_XDECREF(prepared);Py_XDECREF(address);Py_XDECREF(installer);Py_XDECREF(heap);
    Py_XDECREF(native);Py_DECREF(owner);Py_DECREF(expected);return result;
}
/* Only this fixed native module is exposed to factories; no caller-selected
 * module name or path. Existing weak-plan and native registry ABIs are reused. */
static PyObject *load_deopt_native(PyObject *module,PyObject *unused){return canonical_native("_deopt_native");}
static PyObject *loader_snapshot(PyObject *module,PyObject *unused){
    return Py_BuildValue("{s:i,s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K}",
        "schema_version",1,
        "artifact_load_calls",rploader_events.artifact_load_calls,
        "artifact_unload_calls",rploader_events.artifact_unload_calls,
        "artifact_owners_live",rploader_events.artifact_owners_live,
        "artifact_attach_successes",rploader_events.artifact_attach_successes,
        "arena_backing_allocations",rploader_events.arena_backing_allocations,
        "arena_backing_frees",rploader_events.arena_backing_frees,
        "arena_backing_bytes_live",rploader_events.arena_backing_bytes_live,
        "module_filters_live",rploader_events.module_filters_live,
        "buffer_kernel_calls",rploader_events.buffer_kernel_calls);
}
static PyMethodDef methods[]={
    {"loader_snapshot",loader_snapshot,METH_NOARGS,
     "C-image cumulative loader lifecycle events, returned in a new dictionary.\n"
     "Successful artifact OS load/release calls count references, not unique DLLs;\n"
     "attach successes count completed active attaches, not default approvals.\n"
     "Arena counts cover backing storage only, not total Python allocations.\n"
     "Live owner/filter/arena byte counts reflect retained native resources.\n"
     "buffer_kernel_calls counts raw native invocations, including status exits.\n"
     "No reset, source-entry crossing/guard/deopt counts, or DLL body extents."},
    {"module_filter",rploader_module_filter,METH_VARARGS,NULL},
    {"approved_modules",rploader_approved_modules,METH_O,NULL},
    {"_load_deopt_native",load_deopt_native,METH_NOARGS,NULL},
    {"heap_buffers",rploader_heap_buffers,METH_O,NULL},
    {"open_heap_image",rploader_open_heap_image,METH_O,"Open one stamped raw heap image; no source admission."},
    {"bind_heap_kernel",rploader_bind_heap_kernel,METH_VARARGS,"Bind one validated raw slot from an existing image."},
    {"load_heap_kernel",rploader_load_heap_kernel,METH_VARARGS,NULL},
    {"materialize_heap",rploader_materialize_heap,METH_VARARGS,
     "Snapshot paired native arenas into a closed numeric/list result graph. Raw conversion only; no source admission."},
    {"build_stamp",build_stamp,METH_NOARGS,NULL},
    {"code_digest",code_digest,METH_O,NULL},
    {"attach",attach,METH_VARARGS,NULL},{NULL}
};
static PyModuleDef definition={PyModuleDef_HEAD_INIT,"_rploader",NULL,-1,methods};
static PyObject *rploader_new_module(PyModuleDef *module_definition){
    if(Py_Version!=PY_VERSION_HEX){PyErr_SetString(PyExc_ImportError,"native loader CPython ABI mismatch");return NULL;}
    return PyModule_Create(module_definition);
}
PyMODINIT_FUNC PyInit__rploader(void){return rploader_new_module(&definition);}
