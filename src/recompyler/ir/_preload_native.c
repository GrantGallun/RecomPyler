/* Global lookup modelled on CinderX Jit/hir/preload.cpp @ f3dc0e8.
MIT License

Copyright (c) Meta Platforms, Inc. and affiliates.

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.

*/
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#if PY_VERSION_HEX != 0x030e04f0 || defined(Py_GIL_DISABLED) || defined(Py_DEBUG)
#error Preloading requires release GIL-enabled CPython 3.14.4
#endif
#include <stdint.h>
#include <stddef.h>
#define Py_BUILD_CORE
#include "internal/pycore_dict.h"
#include "internal/pycore_interp_structs.h"
#undef Py_BUILD_CORE
#include "../global_cache.h"

static void drop_global_cache(PyObject *capsule) {
    RcGlobalCache *cache=PyCapsule_GetPointer(capsule,"recompyler.global-cache.v1");
    if (cache) {Py_XDECREF(cache->name);PyMem_Free(cache);}
}
static PyObject *new_global_cache(PyObject *self,PyObject *unused) {
    RcGlobalCache *cache=PyMem_Calloc(1,sizeof(RcGlobalCache));
    if (!cache) return PyErr_NoMemory();
    PyObject *capsule=PyCapsule_New(cache,"recompyler.global-cache.v1",drop_global_cache);
    if (!capsule) PyMem_Free(cache);
    return capsule;
}
static PyObject *global_cache_address(PyObject *self,PyObject *capsule) {
    void *cache=PyCapsule_GetPointer(capsule,"recompyler.global-cache.v1");
    return cache?PyLong_FromVoidPtr(cache):NULL;
}
static PyObject *global_cache_layout(PyObject *self,PyObject *unused) {
    return Py_BuildValue("(nnnnnn)",(Py_ssize_t)sizeof(RcGlobalCache),
        (Py_ssize_t)offsetof(RcGlobalCache,name),(Py_ssize_t)offsetof(RcGlobalCache,globals_version),
        (Py_ssize_t)offsetof(RcGlobalCache,builtins_version),(Py_ssize_t)offsetof(RcGlobalCache,index),
        (Py_ssize_t)offsetof(RcGlobalCache,origin));
}
static Py_ssize_t unicode_position(PyDictKeysObject *keys,PyObject *name) {
    PyDictUnicodeEntry *entries=DK_UNICODE_ENTRIES(keys);
    for (Py_ssize_t index=0;index<keys->dk_nentries;index++) {
        PyObject *key=entries[index].me_key;
        if (key && entries[index].me_value &&
                (key==name || PyUnicode_Compare(key,name)==0)) return index;
    }
    return -1;
}
static uint32_t namespace_version(PyDictKeysObject *keys) {
    /* Canonical interpreter key-version counter, exactly as CPython's global
     * specialization and the existing identity-key cache. Wrap disables caching. */
    if (!keys->dk_version) {
        PyInterpreterState *interp=PyInterpreterState_Get();
        if (interp->dict_state.next_keys_version) keys->dk_version=interp->dict_state.next_keys_version++;
    }
    return keys->dk_version;
}
/* BORROWED nullable result. No hash/equality/application callback or exception
 * is permitted. Cold source execution owns every unsupported namespace/error. */
__declspec(dllexport) PyObject *rc_preload_try_global(PyObject *fn,PyObject *name,RcGlobalCache *cache) {
    if (!PyFunction_Check(fn) || !PyUnicode_CheckExact(name)) return NULL;
    PyDictKeysObject *globals=rc_global_keys(PyFunction_GET_GLOBALS(fn));
    if (!globals) return NULL;
    PyDictKeysObject *selected=globals;
    Py_ssize_t index=unicode_position(globals,name);
    uint32_t builtins_version=0;int origin=0;
    if (index<0) {
        selected=rc_global_keys(((PyFunctionObject *)fn)->func_builtins);
        if (!selected) return NULL;
        index=unicode_position(selected,name);
        if (index<0 || !(builtins_version=namespace_version(selected))) return NULL;
        origin=1;
    }
    uint32_t globals_version=namespace_version(globals);
    if (!globals_version) return NULL;
    Py_XSETREF(cache->name,Py_NewRef(name));
    cache->globals_version=globals_version;cache->builtins_version=builtins_version;
    cache->index=index;cache->origin=origin;
    return DK_UNICODE_ENTRIES(selected)[index].me_value;
}
static int unicode_keys(PyObject *dict) {
    Py_ssize_t position=0;PyObject *key,*value;
    while(PyDict_Next(dict,&position,&key,&value))
        if(!PyUnicode_CheckExact(key))return 0;
    return 1;
}
static PyObject *lookup(PyObject *module,PyObject *args) {
    PyObject *globals,*builtins,*name;
    if(!PyArg_ParseTuple(args,"OOO:lookup",&globals,&builtins,&name))return NULL;
    if(!PyDict_CheckExact(globals)||!PyDict_CheckExact(builtins)||!PyUnicode_CheckExact(name)) {
        PyErr_SetString(PyExc_TypeError,"exact dicts and Unicode global name required");return NULL;
    }
    /* No allocations/callbacks between key validation and lookup: foreign keys
       cannot inject equality/hash code into compilation's namespace reads. */
    if(!unicode_keys(globals)||!unicode_keys(builtins)) {
        PyErr_SetString(PyExc_ValueError,"namespace contains non-exact Unicode keys");return NULL;
    }
    PyObject *value=NULL;
    int origin=0;int found=PyDict_GetItemRef(globals,name,&value);
    if(found<0)return NULL;
    if(!found){origin=1;found=PyDict_GetItemRef(builtins,name,&value);if(found<0)return NULL;}
    if(!found){origin=-1;value=Py_NewRef(Py_None);}
    return Py_BuildValue("(iN)",origin,value);
}
static PyMethodDef methods[]={{"lookup",lookup,METH_VARARGS,NULL},
    {"new_global_cache",new_global_cache,METH_NOARGS,NULL},
    {"global_cache_address",global_cache_address,METH_O,NULL},
    {"global_cache_layout",global_cache_layout,METH_NOARGS,NULL},{NULL}};
static PyModuleDef definition={PyModuleDef_HEAD_INIT,"_preload_native",NULL,-1,methods};
PyMODINIT_FUNC PyInit__preload_native(void){return PyModule_Create(&definition);}
