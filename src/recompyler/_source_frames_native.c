/* CPython-owned source activations. Application values use the canonical
 * managed-reference ABI; this file adds only a nonescaping frame pointer.
 * The emitter must preserve original instruction/operand lifetimes. */
#define PY_SSIZE_T_CLEAN
#define Py_BUILD_CORE_MODULE
#include <Python.h>
#include <stdint.h>
#if PY_VERSION_HEX != 0x030e04f0 || defined(Py_GIL_DISABLED) || defined(Py_DEBUG) || defined(Py_TRACE_REFS)
#error Source activations require CPython 3.14.4 release GIL ABI
#endif
#include "internal/pycore_interpframe.h"
#include "internal/pycore_ceval.h"
#include "internal/pycore_interp.h"

#define MAX_NATIVE_DEPTH 1024
#define MAX_POSITIONAL 64
#ifdef _MSC_VER
#define RC_THREAD __declspec(thread)
#else
#define RC_THREAD _Thread_local
#endif
typedef struct {
    PyThreadState *thread;
    _PyInterpreterFrame *frame;
} SourceRecord;
typedef struct Boundary {
    struct Boundary *previous;
    PyThreadState *thread;
    int depth;
} Boundary;
static RC_THREAD Boundary *boundary = NULL;
static RC_THREAD int depth = 0;
static RC_THREAD SourceRecord records[MAX_NATIVE_DEPTH];

static int observed(PyThreadState *thread, PyCodeObject *code) {
    if (thread->c_tracefunc || thread->c_profilefunc ||
        _PyInterpreterState_GetEvalFrameFunc(thread->interp) != _PyEval_EvalFrameDefault)
        return 1;
    for (int i = 0; i < _PY_MONITORING_UNGROUPED_EVENTS; i++)
        if (thread->interp->monitors.tools[i]) return 1;
    if (code->_co_monitoring)
        for (int i = 0; i < _PY_MONITORING_LOCAL_EVENTS; i++)
            if (code->_co_monitoring->local_monitors.tools[i]) return 1;
    return 0;
}
static int valid_pc(PyCodeObject *code, Py_ssize_t pc) {
    if (pc < code->_co_firsttraceable*2 || pc >= _PyCode_NBYTES(code) || pc&1) {
        PyErr_SetString(PyExc_ValueError, "invalid source instruction");
        return 0;
    }
    return 1;
}
static int current(_PyInterpreterFrame *frame) {
    PyThreadState *thread = PyThreadState_Get();
    /* Compare opaque pointers before accessing frame memory, including stale
       handles. Native frames may only be used by their owning entry/thread. */
    if (!boundary || boundary->thread != thread || depth <= boundary->depth ||
        records[depth-1].thread != thread || records[depth-1].frame != frame ||
        thread->current_frame != frame) {
        PyErr_SetString(PyExc_RuntimeError, "inactive source activation");
        return 0;
    }
    return 1;
}
static void pop_frame(_PyInterpreterFrame *frame) {
    PyThreadState *thread = PyThreadState_Get();
    depth--;
    thread->current_frame = frame->previous;
    thread->py_recursion_remaining++;
    _PyEval_FrameClearAndPop(thread, frame);
    Py_LeaveRecursiveCall();
}
static _PyInterpreterFrame *enter(PyObject *function, PyObject *expected,
        PyObject *const *args, Py_ssize_t nargs, Py_ssize_t pc) {
    PyThreadState *thread = PyThreadState_Get();
    if (!boundary || boundary->thread != thread) {
        PyErr_SetString(PyExc_RuntimeError, "source activation requires run_entry");
        return NULL;
    }
    if (!PyFunction_Check(function) || PyFunction_GetCode(function) != expected) {
        PyErr_SetString(PyExc_TypeError, "source function/code changed");
        return NULL;
    }
    PyCodeObject *code = (PyCodeObject *)expected;
    if (nargs < 0 || nargs > MAX_POSITIONAL || nargs != code->co_argcount ||
        code->co_kwonlyargcount ||
        (code->co_flags & (CO_OPTIMIZED|CO_NEWLOCALS)) != (CO_OPTIMIZED|CO_NEWLOCALS) ||
        code->co_flags & (CO_VARARGS|CO_VARKEYWORDS|CO_GENERATOR|CO_COROUTINE|CO_ASYNC_GENERATOR) ||
        PyBytes_GET_SIZE(code->co_exceptiontable)) {
        PyErr_SetString(PyExc_TypeError, "source activation requires fixed ordinary unprotected scope");
        return NULL;
    }
    if (!valid_pc(code, pc)) return NULL;
    if (observed(thread, code)) {
        PyErr_SetString(PyExc_RuntimeError, "source activation requires unobserved interpreter");
        return NULL;
    }
    if (depth == MAX_NATIVE_DEPTH || thread->py_recursion_remaining <= 0) {
        PyErr_SetString(PyExc_RecursionError, "maximum recursion depth exceeded");
        return NULL;
    }
    if (Py_EnterRecursiveCall(" while entering compiled source")) return NULL;
    _PyStackRef actuals[MAX_POSITIONAL];
    for (Py_ssize_t i=0; i<nargs; i++) actuals[i] = PyStackRef_FromPyObjectNew(args[i]);
    _PyInterpreterFrame *frame = _PyEvalFramePushAndInit(thread,
        PyStackRef_FromPyObjectNew(function), NULL, actuals, nargs, NULL, thread->current_frame);
    if (!frame) {Py_LeaveRecursiveCall(); return NULL;}
    /* MAKE_CELL and COPY_FREE_VARS precede RESUME. Keep the frame incomplete
       during allocation, just as CPython does, then publish its first site. */
    thread->py_recursion_remaining--;
    records[depth++] = (SourceRecord){thread, frame};
    thread->current_frame = frame;
    int free_index = 0;
    PyObject *closure = PyFunction_GetClosure(function);
    for (int i=0; i<code->co_nlocalsplus; i++) {
        unsigned char kind = (unsigned char)PyBytes_AS_STRING(code->co_localspluskinds)[i];
        if (kind & CO_FAST_FREE) {
            frame->localsplus[i] = PyStackRef_FromPyObjectNew(PyTuple_GET_ITEM(closure, free_index++));
        } else if (kind & CO_FAST_CELL) {
            _PyStackRef previous = frame->localsplus[i];
            PyObject *cell = PyCell_New(PyStackRef_IsNull(previous) ? NULL : PyStackRef_AsPyObjectBorrow(previous));
            if (!cell) {pop_frame(frame); return NULL;}
            frame->localsplus[i] = PyStackRef_FromPyObjectSteal(cell);
            PyStackRef_XCLOSE(previous);
        }
    }
    frame->instr_ptr = _PyFrame_GetBytecode(frame) + pc/2;
    return frame;
}
static int mark(_PyInterpreterFrame *frame, Py_ssize_t pc) {
    if (!current(frame) || !valid_pc(_PyFrame_GetCode(frame), pc)) return -1;
    frame->instr_ptr = _PyFrame_GetBytecode(frame) + pc/2;
    return 0;
}
static int slot(_PyInterpreterFrame *frame, Py_ssize_t index) {
    if (!current(frame)) return 0;
    if (index < 0 || index >= _PyFrame_GetCode(frame)->co_nlocalsplus) {
        PyErr_SetString(PyExc_IndexError, "source local index");
        return 0;
    }
    return 1;
}
static int cell_kind(_PyInterpreterFrame *frame, Py_ssize_t index) {
    unsigned char kind = (unsigned char)PyBytes_AS_STRING(_PyFrame_GetCode(frame)->co_localspluskinds)[index];
    return kind & (CO_FAST_CELL|CO_FAST_FREE);
}
static void unbound(_PyInterpreterFrame *frame, Py_ssize_t index) {
    PyCodeObject *code = _PyFrame_GetCode(frame);
    unsigned char kind = (unsigned char)PyBytes_AS_STRING(code->co_localspluskinds)[index];
    PyObject *name = PyTuple_GET_ITEM(code->co_localsplusnames, index);
    if (kind & CO_FAST_FREE) {
        PyErr_Format(PyExc_NameError,
            "cannot access free variable '%U' where it is not associated with a value in enclosing scope", name);
        /* LOAD_DEREF also supplies NameError.name. */
        PyObject *error = PyErr_GetRaisedException();
        if (error) {PyObject_SetAttrString(error, "name", name); PyErr_SetRaisedException(error);}
    } else PyErr_Format(PyExc_UnboundLocalError,
        "cannot access local variable '%U' where it is not associated with a value", name);
}
static PyObject *load(_PyInterpreterFrame *frame, Py_ssize_t index) {
    if (!slot(frame,index)) return NULL;
    _PyStackRef value = frame->localsplus[index];
    PyObject *result = NULL;
    if (!PyStackRef_IsNull(value)) {
        PyObject *object = PyStackRef_AsPyObjectBorrow(value);
        result = cell_kind(frame,index) ? PyCell_GET(object) : object;
    }
    if (!result) {unbound(frame,index); return NULL;}
    return Py_NewRef(result);
}
static int store(_PyInterpreterFrame *frame, Py_ssize_t index, PyObject *value) {
    if (!slot(frame,index)) return -1;
    if (!value) {PyErr_SetString(PyExc_SystemError,"NULL source store"); return -1;}
    if (cell_kind(frame,index)) return PyCell_Set(PyStackRef_AsPyObjectBorrow(frame->localsplus[index]),value);
    _PyStackRef prior = frame->localsplus[index];
    frame->localsplus[index] = PyStackRef_FromPyObjectNew(value);
    PyStackRef_XCLOSE(prior);
    return 0;
}
static int delete_local(_PyInterpreterFrame *frame, Py_ssize_t index) {
    if (!slot(frame,index)) return -1;
    if (cell_kind(frame,index)) {
        PyObject *cell=PyStackRef_AsPyObjectBorrow(frame->localsplus[index]);
        if (!PyCell_GET(cell)) {unbound(frame,index); return -1;}
        return PyCell_Set(cell,NULL);
    }
    _PyStackRef prior=frame->localsplus[index];
    if (PyStackRef_IsNull(prior)) {unbound(frame,index); return -1;}
    frame->localsplus[index]=PyStackRef_NULL;
    PyStackRef_CLOSE(prior);
    return 0;
}
static PyObject *cell(_PyInterpreterFrame *frame, Py_ssize_t index) {
    if (!slot(frame,index)) return NULL;
    if (!cell_kind(frame,index)) {PyErr_SetString(PyExc_TypeError,"source slot is not a cell"); return NULL;}
    return PyStackRef_AsPyObjectNew(frame->localsplus[index]);
}
static int push(_PyInterpreterFrame *frame, PyObject *value) {
    if (!current(frame)) return -1;
    if (frame->stackpointer >= _PyFrame_Stackbase(frame)+_PyFrame_GetCode(frame)->co_stacksize) {
        PyErr_SetString(PyExc_OverflowError,"source operand stack full"); return -1;
    }
    _PyFrame_StackPush(frame,value ? PyStackRef_FromPyObjectNew(value) : PyStackRef_NULL);
    return 0;
}
static PyObject *pop(_PyInterpreterFrame *frame) {
    if (!current(frame)) return NULL;
    if (frame->stackpointer <= _PyFrame_Stackbase(frame)) {
        PyErr_SetString(PyExc_IndexError,"source operand stack empty"); return NULL;
    }
    _PyStackRef value=_PyFrame_StackPop(frame);
    if (PyStackRef_IsNull(value)) {PyErr_SetString(PyExc_SystemError,"NULL source operand"); return NULL;}
    return PyStackRef_AsPyObjectSteal(value);
}
static void clear_stack(_PyInterpreterFrame *frame) {
    while (frame->stackpointer > _PyFrame_Stackbase(frame)) {
        _PyStackRef value=_PyFrame_StackPop(frame);
        PyStackRef_XCLOSE(value);
    }
}
static int attach_error(void) {
    PyObject *error=PyErr_GetRaisedException();
    if (!error) {PyErr_SetString(PyExc_SystemError,"source unwind missing error"); return -1;}
    PyFrameObject *materialized=PyThreadState_GetFrame(PyThreadState_Get());
    if (!materialized) {Py_DECREF(error); return -1;}
    PyErr_SetRaisedException(error);
    int result=PyTraceBack_Here(materialized);
    Py_DECREF(materialized);
    return result;
}
static int leave(_PyInterpreterFrame *frame, PyObject *errors, int success, Py_ssize_t pc) {
    if (!current(frame)) return -1;
    int result=0;
    if (success) {
        result=mark(frame,pc);
        if (!result && frame->stackpointer != _PyFrame_Stackbase(frame)) {
            PyErr_SetString(PyExc_SystemError,"source return has live operands");result=-1;
        }
    } else if (!PyList_CheckExact(errors) || PyList_GET_SIZE(errors)!=1 ||
               !PyExceptionInstance_Check(PyList_GET_ITEM(errors,0))) {
        PyErr_SetString(PyExc_SystemError,"source unwind missing error packet");result=-1;
    } else {
        PyErr_SetRaisedException(Py_NewRef(PyList_GET_ITEM(errors,0)));
        attach_error();
        /* Exception creation/materialization precedes operand unwinding. */
        clear_stack(frame);
        PyObject *error=PyErr_GetRaisedException();
        if (!error) {PyErr_SetString(PyExc_SystemError,"source unwind lost error");result=-1;}
        else result=PyList_SetItem(errors,0,error);
    }
    if (result<0) clear_stack(frame);
    pop_frame(frame);
    return result;
}
static PyObject *addresses(PyObject *self, PyObject *unused) {
    return Py_BuildValue("{s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K,s:K}",
        "enter",(unsigned long long)(uintptr_t)enter,
        "mark",(unsigned long long)(uintptr_t)mark,
        "load",(unsigned long long)(uintptr_t)load,
        "store",(unsigned long long)(uintptr_t)store,
        "delete",(unsigned long long)(uintptr_t)delete_local,
        "cell",(unsigned long long)(uintptr_t)cell,
        "push",(unsigned long long)(uintptr_t)push,
        "pop",(unsigned long long)(uintptr_t)pop,
        "leave",(unsigned long long)(uintptr_t)leave);
}
static PyObject *run_entry(PyObject *self, PyObject *args) {
    PyObject *callable,*arguments;
    if (!PyArg_ParseTuple(args,"OO!",&callable,&PyTuple_Type,&arguments)) return NULL;
    if (!PyCFunction_Check(callable)) {
        PyErr_SetString(PyExc_TypeError,"source barrier requires direct native entry");return NULL;
    }
    Boundary active={boundary,PyThreadState_Get(),depth};
    boundary=&active;
    PyObject *result=PyObject_CallObject(callable,arguments);
    while (depth>active.depth) {
        _PyInterpreterFrame *frame=records[depth-1].frame;
        if (result) {Py_DECREF(result);result=NULL;
            PyErr_SetString(PyExc_SystemError,"native body left active source frame");}
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_SystemError,"native body missing error");
        attach_error();
        clear_stack(frame);
        pop_frame(frame);
    }
    boundary=active.previous;
    return result;
}
static PyObject *state(PyObject *self, PyObject *unused) {
    return PyLong_FromLong(depth);
}
static PyMethodDef methods[]={
    {"addresses",addresses,METH_NOARGS,NULL},
    {"run_entry",run_entry,METH_VARARGS,NULL},
    {"active_depth",state,METH_NOARGS,NULL},
    {NULL}
};
static struct PyModuleDef module={PyModuleDef_HEAD_INIT,"_source_frames_native",NULL,-1,methods};
PyMODINIT_FUNC PyInit__source_frames_native(void) {return PyModule_Create(&module);}

