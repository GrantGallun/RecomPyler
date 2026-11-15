/* Exact-version native vectorcall entry; shared IR owns body semantics. */
#define PY_SSIZE_T_CLEAN
#define Py_BUILD_CORE_MODULE
#include <Python.h>
#include <stddef.h>
#include <stdint.h>
#if PY_VERSION_HEX != 0x030e04f0 || defined(Py_GIL_DISABLED) || defined(Py_DEBUG) || defined(Py_TRACE_REFS)
#error IR entry requires release GIL-enabled CPython 3.14.4
#endif
#include "internal/pycore_interp_structs.h"
#include "internal/pycore_instruments.h"
#include "internal/pycore_ceval.h"

typedef int (*Guard)(PyObject *);
typedef PyObject *(*Runner)(void *,PyObject *,PyObject *const *,size_t,PyObject *);
typedef PyObject *(*OwnedRunner)(void *,PyObject *,PyObject *const *,size_t,PyObject *,PyObject *);
typedef struct Entry Entry;
struct Entry {
    PyObject_HEAD
    vectorcallfunc vectorcall;
    vectorcallfunc body;
    Runner runner;
    OwnedRunner owned_runner;
    PyObject *original, *keepalive;
    Guard *guards;
    Py_ssize_t guard_count;
    Entry *next;
    int valid;
};
static Entry *entries=NULL;
static int watcher=-1;
static vectorcallfunc standard_vectorcall=NULL;

static int changed(PyFunction_WatchEvent event,PyFunctionObject *function,PyObject *new_value) {
    if (event==PyFunction_EVENT_MODIFY_CODE || event==PyFunction_EVENT_MODIFY_DEFAULTS
            || event==PyFunction_EVENT_MODIFY_KWDEFAULTS) {
        for (Entry *entry=entries;entry;entry=entry->next)
            if (entry->original==(PyObject*)function) entry->valid=0;
    }
    return 0;
}

static int observed(PyThreadState *thread,PyCodeObject *code) {
    if (thread->c_tracefunc || thread->c_profilefunc
            || (thread->exc_info && thread->exc_info->exc_value
                && thread->exc_info->exc_value!=Py_None)) return 1;
    _PyFrameEvalFunction eval=thread->interp->eval_frame;
    if (eval && eval!=_PyEval_EvalFrameDefault) return 1;
    for (int i=0;i<_PY_MONITORING_UNGROUPED_EVENTS;i++)
        if (thread->interp->monitors.tools[i]) return 1;
    if (code->_co_monitoring) {
        for (int i=0;i<_PY_MONITORING_LOCAL_EVENTS;i++)
            if (code->_co_monitoring->local_monitors.tools[i]) return 1;
    }
    return 0;
}

static PyObject *entry_call(PyObject *object,PyObject *const *args,size_t nargsf,PyObject *names) {
    Entry *self=(Entry*)object;
    if (!self->original) {
        PyErr_SetString(PyExc_RuntimeError,"cleared IR entry");return NULL;
    }
    PyThreadState *thread=PyThreadState_Get();
    PyFunctionObject *function=(PyFunctionObject*)self->original;
    if (!self->valid || function->vectorcall!=standard_vectorcall || observed(thread,(PyCodeObject*)function->func_code))
        return PyObject_Vectorcall(self->original,args,nargsf,names);
    for (Py_ssize_t i=0;i<self->guard_count;i++) {
        int ok=self->guards[i](self->original);
        if (ok<0) {
            if (!PyErr_Occurred()) PyErr_SetString(PyExc_SystemError,"IR guard failed without an exception");
            return NULL;
        }
        if (!ok) return PyObject_Vectorcall(self->original,args,nargsf,names);
    }
    /* Same CPython stack-limit check; reuse the already-read thread state. */
    if (_Py_EnterRecursiveCallTstate(thread," while calling a Python object")) return NULL;
    PyObject *result=self->owned_runner
        ? self->owned_runner((void*)self->body,self->original,args,nargsf,names,object)
        : self->runner
        ? self->runner((void*)self->body,self->original,args,nargsf,names)
        : self->body(self->original,args,nargsf,names);
    _Py_LeaveRecursiveCallTstate(thread);
    if (!result && !PyErr_Occurred()) PyErr_SetString(PyExc_SystemError,"IR body returned NULL without an exception");
    return result;
}

static int entry_traverse(Entry *self,visitproc visit,void *arg) {
    Py_VISIT(self->original);Py_VISIT(self->keepalive);return 0;
}
static int entry_clear(Entry *self) {
    self->valid=0;Py_CLEAR(self->original);Py_CLEAR(self->keepalive);return 0;
}
static void entry_dealloc(Entry *self) {
    PyObject_GC_UnTrack(self);
    Entry **link=&entries;
    while (*link && *link!=self) link=&(*link)->next;
    if (*link) *link=self->next;
    entry_clear(self);PyMem_Free(self->guards);Py_TYPE(self)->tp_free((PyObject*)self);
}
static PyObject *metadata(Entry *self,void *closure) {
    if (!self->original) {PyErr_SetString(PyExc_RuntimeError,"cleared IR entry");return NULL;}
    return PyObject_GetAttrString(self->original,(const char*)closure);
}
static PyObject *wrapped(Entry *self,void *closure) {
    if (!self->original) Py_RETURN_NONE;
    return Py_NewRef(self->original);
}
static PyObject *descriptor(PyObject *self,PyObject *object,PyObject *type) {
    if (!object || object==Py_None) return Py_NewRef(self);
    return PyMethod_New(self,object);
}
static PyGetSetDef entry_getsets[]={
    {"__wrapped__",(getter)wrapped,NULL,NULL,NULL},
    {"__name__",(getter)metadata,NULL,NULL,"__name__"},
    {"__qualname__",(getter)metadata,NULL,NULL,"__qualname__"},
    {"__doc__",(getter)metadata,NULL,NULL,"__doc__"},
    {"__module__",(getter)metadata,NULL,NULL,"__module__"},
    {NULL}
};
static PyTypeObject EntryType={
    PyVarObject_HEAD_INIT(NULL,0)
    .tp_name="recompyler.ir.NativeEntry",.tp_basicsize=sizeof(Entry),
    .tp_dealloc=(destructor)entry_dealloc,.tp_call=PyVectorcall_Call,
    .tp_vectorcall_offset=offsetof(Entry,vectorcall),
    .tp_flags=Py_TPFLAGS_DEFAULT|Py_TPFLAGS_HAVE_GC|Py_TPFLAGS_HAVE_VECTORCALL,
    .tp_traverse=(traverseproc)entry_traverse,.tp_clear=(inquiry)entry_clear,
    .tp_getset=entry_getsets,.tp_descr_get=descriptor,
};
static PyObject *create(PyObject *module,PyObject *args) {
    PyObject *original,*address,*keepalive,*guard_values,*runner_value,*owned_runner_value=NULL;
    if (!PyArg_ParseTuple(args,"OOOOO|O:create_callable",&original,&address,&keepalive,&guard_values,&runner_value,&owned_runner_value)) return NULL;
    if (!PyFunction_Check(original)) {PyErr_SetString(PyExc_TypeError,"original Python function required");return NULL;}
    void *body=PyLong_AsVoidPtr(address);
    if (!body) {if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError,"nonzero body address required");return NULL;}
    Runner runner=(Runner)PyLong_AsVoidPtr(runner_value);
    if (!runner && PyErr_Occurred()) return NULL;
    OwnedRunner owned_runner=owned_runner_value ? (OwnedRunner)PyLong_AsVoidPtr(owned_runner_value):NULL;
    if (!owned_runner && PyErr_Occurred()) return NULL;
    if (runner && owned_runner) {PyErr_SetString(PyExc_ValueError,"runner hooks are mutually exclusive");return NULL;}
    if (!PyTuple_CheckExact(guard_values)) {PyErr_SetString(PyExc_TypeError,"guard address tuple required");return NULL;}
    if (PyInterpreterState_GetID(PyInterpreterState_Get())!=0) {
        PyErr_SetString(PyExc_RuntimeError,"IR native entry currently requires the main interpreter");return NULL;
    }
    Py_ssize_t count=PyTuple_GET_SIZE(guard_values);
    Guard *guards=count ? PyMem_Calloc((size_t)count,sizeof(Guard)):NULL;
    if (count && !guards) return PyErr_NoMemory();
    for (Py_ssize_t i=0;i<count;i++) {
        guards[i]=(Guard)PyLong_AsVoidPtr(PyTuple_GET_ITEM(guard_values,i));
        if (!guards[i]) {
            PyMem_Free(guards);
            if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError,"nonzero guard address required");
            return NULL;
        }
    }
    if (watcher<0) {
        watcher=PyFunction_AddWatcher(changed);
        if (watcher<0) {PyMem_Free(guards);return NULL;}
    }
    Entry *entry=PyObject_GC_New(Entry,&EntryType);
    if (!entry) {PyMem_Free(guards);return NULL;}
    entry->vectorcall=entry_call;entry->body=(vectorcallfunc)body;entry->runner=runner;entry->owned_runner=owned_runner;
    entry->original=Py_NewRef(original);entry->keepalive=Py_NewRef(keepalive);
    entry->guards=guards;entry->guard_count=count;entry->valid=1;
    entry->next=entries;entries=entry;PyObject_GC_Track(entry);
    return (PyObject*)entry;
}
static PyMethodDef methods[]={{"create_callable",create,METH_VARARGS,NULL},{NULL}};
static struct PyModuleDef definition={PyModuleDef_HEAD_INIT,"_entry_native",NULL,-1,methods};
PyMODINIT_FUNC PyInit__entry_native(void) {
    if (Py_Version!=PY_VERSION_HEX) {PyErr_SetString(PyExc_ImportError,"IR entry CPython ABI mismatch");return NULL;}
    if (!standard_vectorcall) {
        /* Discover the non-exported standard slot from a real CPython function,
         * without executing its code or retaining application default owners. */
        PyCodeObject *code=PyCode_NewEmpty("<recompyler.ir>","vectorcall ABI probe",1);
        if (!code) return NULL;
        PyObject *globals=PyDict_New();
        if (!globals) {Py_DECREF(code);return NULL;}
        PyObject *function=PyFunction_New((PyObject*)code,globals);
        Py_DECREF(code);Py_DECREF(globals);
        if (!function) return NULL;
        standard_vectorcall=((PyFunctionObject*)function)->vectorcall;
        Py_DECREF(function);
    }
    if (PyType_Ready(&EntryType)<0) return NULL;
    PyObject *module=PyModule_Create(&definition);
    if (!module) return NULL;
    if (PyModule_AddObjectRef(module,"NativeEntry",(PyObject*)&EntryType)<0) {Py_DECREF(module);return NULL;}
    return module;
}
