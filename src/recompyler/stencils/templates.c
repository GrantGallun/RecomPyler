/* Build-time only: each definition is compiled to one immutable stencil.
 * Runtime code only copies and patches these bytes. No LLVM runtime is used. */
#include "Python.h"
#include <stdint.h>
#if defined(RP_ATTR) || defined(RP_GLOBAL)
#define Py_BUILD_CORE
#include "internal/pycore_dict.h"
#include "internal/pycore_object.h"
#if defined(RP_ATTR)
#include "../structure_cache.h"
#else
#include "../global_cache.h"
#endif
#undef Py_BUILD_CORE
#endif
PyAPI_FUNC(int) rc_ir_callback_free_guard(void);
PyAPI_FUNC(PyObject *) rc_ir_saved_vectorcall(PyObject *, PyObject *const *, size_t, PyObject *);
PyAPI_FUNC(PyObject *) _JIT_CONTINUE(PyObject *, PyObject *const *, size_t, PyObject *);
PyAPI_DATA(uint64_t) _JIT_OPERAND0;
PyAPI_DATA(const char) _JIT_OPERAND1;
PyAPI_DATA(const char) _JIT_OPERAND2;
typedef PyObject *(*RPEntry)(PyObject *, PyObject *const *, size_t, PyObject *);
PyAPI_FUNC(PyObject *) rc_structure_try_load_attr(PyObject *, PyObject *, void *);
PyAPI_FUNC(PyObject *) rc_preload_try_global(PyObject *, PyObject *, void *);

PyObject *_JIT_ENTRY(PyObject *fn, PyObject *const *args, size_t aux, PyObject *top)
{
#if defined(RP_ENTRY) || defined(RP_ENTRY_ARG)
    if (PyVectorcall_NARGS(aux) != (size_t)&_JIT_OPERAND0 || top || !rc_ir_callback_free_guard()) {
        __attribute__((musttail)) return rc_ir_saved_vectorcall(fn, args, aux, top);
    }
#if defined(RP_ENTRY_ARG)
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, 0, args[(size_t)&_JIT_OPERAND1]);
#else
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, 0, NULL);
#endif
#elif defined(RP_ARG)
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, (size_t)top, args[(size_t)&_JIT_OPERAND0]);
#elif defined(RP_CONST)
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
    PyObject *value = PyTuple_GET_ITEM(code->co_consts, (size_t)&_JIT_OPERAND0);
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, (size_t)top, value);
#elif defined(RP_SMALL_INT)
    /* Classifier proves 0..255: these are canonical immortal cached ints, so
     * this helper allocates nothing, cannot fail or call application code. */
    PyObject *value = PyLong_FromLong((long)(size_t)&_JIT_OPERAND0);
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, aux, value);
#elif defined(RP_INDEX_CONST) || defined(RP_INDEX)
    /* No user protocol, allocation, or owned temporary on this borrowed path.
     * The original arguments/constants still root every container in the chain. */
    PyObject *value;
    PyObject *owner = top;
    Py_ssize_t index;
#if defined(RP_INDEX)
    if (!PyLong_CheckExact(top) || !PyUnstable_Long_IsCompact((PyLongObject *)top)) goto index_miss;
    index = PyUnstable_Long_CompactValue((PyLongObject *)top);
    owner = (PyObject *)aux;
#else
    index = (Py_ssize_t)(uintptr_t)&_JIT_OPERAND0;
#endif
    Py_ssize_t length;
    if (PyList_CheckExact(owner)) {
        length = PyList_GET_SIZE(owner);
        if (index < 0) index += length;
        if ((size_t)index >= (size_t)length) goto index_miss;
        value = PyList_GET_ITEM(owner, index);
    }
    else if (PyTuple_CheckExact(owner)) {
        length = PyTuple_GET_SIZE(owner);
        if (index < 0) index += length;
        if ((size_t)index >= (size_t)length) goto index_miss;
        value = PyTuple_GET_ITEM(owner, index);
    }
    else goto index_miss;
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, aux, value);
index_miss:;
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
    __attribute__((musttail)) return rc_ir_saved_vectorcall(fn, args, (size_t)code->co_argcount, NULL);
#elif defined(RP_ATTR)
    PyObject *name = (PyObject *)&_JIT_OPERAND0;
    PyObject *value = rc_structure_inline_hit(top, name, (AttrCache *)&_JIT_OPERAND1);
    if (!value) {
        __attribute__((musttail)) return ((RPEntry)&_JIT_OPERAND2)(fn, args, aux, top);
    }
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, aux, value);
#elif defined(RP_ATTR_MISS)
    PyObject *name = (PyObject *)&_JIT_OPERAND0;
    PyObject *value = rc_structure_try_load_attr(top, name, (void *)&_JIT_OPERAND1);
    if (!value) {
        /* Every preceding operation is a callback-free borrowed read. The
         * original source graph and positional binding remain unchanged. */
        PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
        __attribute__((musttail)) return rc_ir_saved_vectorcall(fn, args, (size_t)code->co_argcount, NULL);
    }
    __attribute__((musttail)) return ((RPEntry)&_JIT_OPERAND2)(fn, args, aux, value);
#elif defined(RP_GLOBAL)
    PyObject *name = (PyObject *)&_JIT_OPERAND0;
    PyObject *value = rc_global_inline_hit(fn, name, (RcGlobalCache *)&_JIT_OPERAND1);
    if (!value) {
        __attribute__((musttail)) return ((RPEntry)&_JIT_OPERAND2)(fn, args, aux, top);
    }
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, aux, value);
#elif defined(RP_GLOBAL_MISS)
    PyObject *name = (PyObject *)&_JIT_OPERAND0;
    PyObject *value = rc_preload_try_global(fn, name, (void *)&_JIT_OPERAND1);
    if (!value) {
        PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
        __attribute__((musttail)) return rc_ir_saved_vectorcall(fn, args, (size_t)code->co_argcount, NULL);
    }
    __attribute__((musttail)) return ((RPEntry)&_JIT_OPERAND2)(fn, args, aux, value);
#elif defined(RP_COUNTED_RETURN)
    ++_JIT_OPERAND0;
    Py_INCREF(top);
    return top;
#elif defined(RP_RETURN)
    Py_INCREF(top);
    return top;
#else
#error "Choose a stencil"
#endif
}
