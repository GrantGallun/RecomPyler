/* Minimal cached-program delivery: OS load, native stamp/code checks, canonical
 * entry installation. Offline compilation and default-winner policy live elsewhere. */
#define PY_SSIZE_T_CLEAN
#define _WIN32_WINNT 0x0A00
#include <Python.h>
#include <windows.h>
#include <stdint.h>
#include <string.h>
#include <wchar.h>
#include "native_artifact.h"
#include "native_fingerprint.h"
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
    if(self->image)FreeLibrary(self->image);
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
static PyObject *entry_path(void){
    HMODULE own=NULL;
    if(!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS|GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                          (LPCWSTR)(uintptr_t)PyInit__rploader,&own))return PyErr_SetFromWindowsErr(0);
    wchar_t path[32768];DWORD length=GetModuleFileNameW(own,path,32768);
    if(!length || length>=32768)return PyErr_SetFromWindowsErr(ERROR_FILENAME_EXCED_RANGE);
    wchar_t *slash=wcsrchr(path,L'\\');
    if(!slash){PyErr_SetString(PyExc_ImportError,"native loader package path unavailable");return NULL;}
    PyObject *directory=PyUnicode_FromWideChar(path,slash-path+1);
    if(!directory)return NULL;
    PyObject *result=PyUnicode_FromFormat("%Uir\\_entry_native%s",directory,RECOMPYLER_EXTENSION_SUFFIX);
    Py_DECREF(directory);return result;
}
static PyObject *canonical_entry(void){
    const char *fullname="recompyler.ir._entry_native";
    PyObject *bootstrap=PyImport_ImportModule("_frozen_importlib");
    PyObject *external=bootstrap?PyImport_ImportModule("_frozen_importlib_external"):NULL;
    if(!external){Py_XDECREF(bootstrap);return NULL;}
    PyObject *name=PyUnicode_FromString(fullname),*manager_type=PyObject_GetAttrString(bootstrap,"_ModuleLockManager");
    PyObject *manager=name&&manager_type?PyObject_CallOneArg(manager_type,name):NULL;
    Py_XDECREF(manager_type);
    PyObject *entered=manager?PyObject_CallMethod(manager,"__enter__",NULL):NULL;
    PyObject *module=NULL;
    if(!entered)goto done;
    Py_DECREF(entered);
    module=PyImport_GetModule(name);
    if(!module && !PyErr_Occurred()){
        PyObject *path=entry_path(),*loader_type=PyObject_GetAttrString(external,"ExtensionFileLoader");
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
        if(!definition || strcmp(definition->m_name,"_entry_native")){
            Py_CLEAR(module);
            PyErr_SetString(PyExc_ImportError,"canonical native entry module required");
        }
    }
done:
    Py_XDECREF(manager);Py_XDECREF(name);Py_DECREF(external);Py_DECREF(bootstrap);
    return module;
}
static PyObject *native_method(PyObject *module,const char *name){
    PyObject *method=PyDict_GetItemString(PyModule_GetDict(module),name);
    if(!method || !Py_IS_TYPE(method,&PyCFunction_Type) || PyCFunction_GET_SELF(method)!=module ||
       PyCFunction_GET_FLAGS(method)!=METH_VARARGS){
        PyErr_SetString(PyExc_RuntimeError,"canonical native entry method unavailable");return NULL;
    }
    return Py_NewRef(method);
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
    PyMem_Free(absolute);return image;
}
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
    if(!entry || !entry->body || (entry->entry_abi!=4 && entry->entry_abi!=5) ||
       memcmp(entry->code_digest,PyBytes_AS_STRING(digest),32)){
        FreeLibrary(image);Py_DECREF(expected);Py_DECREF(digest);Py_RETURN_NONE;
    }
    Py_DECREF(digest);
    ArtifactOwner *owner=PyObject_GC_New(ArtifactOwner,&ArtifactOwnerType);
    if(!owner){FreeLibrary(image);Py_DECREF(expected);return NULL;}
    owner->image=image;owner->resources=NULL;PyObject_GC_Track(owner);
    PyObject *native=canonical_entry(),*heap=NULL,*installer=NULL,*result=NULL;
    if(!native){
        if(PyErr_ExceptionMatches(PyExc_ImportError)){PyErr_Clear();result=Py_NewRef(Py_None);}
        goto done;
    }
    if(entry->bind){
        heap=PyImport_ImportModule("recompyler._heap");
        if(!heap)goto done;
        owner->resources=entry->bind(function,native,heap);
        if(!owner->resources)goto done;
    }
    if(PyFunction_GetCode(function)!=expected){result=Py_NewRef(Py_None);goto done;}
    installer=native_method(native,entry->entry_abi==4?"_install_callback_free_entry":"install_vectorcall_entry");
    if(!installer)goto done;
    PyObject *address=PyLong_FromVoidPtr(entry->body),*cold=entry->cold_body?PyLong_FromVoidPtr(entry->cold_body):Py_NewRef(Py_None);
    if(address && cold){
        if(entry->entry_abi==4)
            result=PyObject_CallFunctionObjArgs(installer,function,address,owner,expected,cold,NULL);
        else result=PyObject_CallFunctionObjArgs(installer,function,address,owner,expected,NULL);
    }
    Py_XDECREF(address);Py_XDECREF(cold);
    if(result){
        PyObject *active=PyObject_GetAttrString(result,"active");
        int admitted=active?PyObject_IsTrue(active):-1;Py_XDECREF(active);
        if(admitted<0)Py_CLEAR(result);
        else if(!admitted){Py_DECREF(result);result=Py_NewRef(Py_None);}
    }
done:
    Py_XDECREF(installer);Py_XDECREF(heap);Py_XDECREF(native);Py_DECREF(owner);Py_DECREF(expected);
    return result;
}
static PyMethodDef methods[]={
    {"build_stamp",build_stamp,METH_NOARGS,NULL},
    {"code_digest",code_digest,METH_O,NULL},
    {"attach",attach,METH_VARARGS,NULL},{NULL}
};
static PyModuleDef definition={PyModuleDef_HEAD_INIT,"_rploader",NULL,-1,methods};
PyMODINIT_FUNC PyInit__rploader(void){
    if(Py_Version!=PY_VERSION_HEX){PyErr_SetString(PyExc_ImportError,"native loader CPython ABI mismatch");return NULL;}
    if(PyType_Ready(&ArtifactOwnerType)<0)return NULL;
    return PyModule_Create(&definition);
}
