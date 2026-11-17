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
PyAPI_DATA(PyLongObject) rc_cached_integer_base[];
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
    /* Cache geometry and immortality were authenticated once by the canonical
     * native entry module. No boxing call/allocation is needed on this path. */
    PyObject *value = (PyObject *)&rc_cached_integer_base[5+(size_t)&_JIT_OPERAND0];
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, (size_t)top, value);
#elif defined(RP_PASS)
    __asm__ volatile("nop");
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, aux, top);
#elif defined(RP_COPY)
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,(size_t)top,top);
#elif defined(RP_POP)
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,0,NULL);
#elif defined(RP_POP_KEEP)
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,0,(PyObject *)aux);
#elif defined(RP_UNARY_NOT)
    if (top!=Py_True && top!=Py_False) goto branch_miss;
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,aux,top==Py_True ? Py_False : Py_True);
#elif defined(RP_COMPARE)
    PyObject *left=(PyObject *)aux;
    if (!PyLong_CheckExact(left) || !PyLong_CheckExact(top) ||
        !PyUnstable_Long_IsCompact((PyLongObject *)left) ||
        !PyUnstable_Long_IsCompact((PyLongObject *)top)) goto branch_miss;
    Py_ssize_t a=PyUnstable_Long_CompactValue((PyLongObject *)left);
    Py_ssize_t b=PyUnstable_Long_CompactValue((PyLongObject *)top);
    int result;
    size_t comparison=(size_t)&_JIT_OPERAND0;
    /* Relocations may replace a symbol address by zero. Hide the address
     * provenance so LLVM cannot fold bounded immediates as nonnull pointers. */
    __asm__("" : "+r"(comparison));
    switch (comparison) {
        case Py_LT: result=a<b;break;
        case Py_LE: result=a<=b;break;
        case Py_EQ: result=a==b;break;
        case Py_NE: result=a!=b;break;
        case Py_GT: result=a>b;break;
        default: result=a>=b;break;
    }
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,0,result ? Py_True : Py_False);
#elif defined(RP_IS)
    int same=(PyObject *)aux==top;
    size_t invert=(size_t)&_JIT_OPERAND0;
    __asm__("" : "+r"(invert));
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,0,
        (same ^ (int)invert) ? Py_True : Py_False);
#elif defined(RP_TRUTH)
    int truth;
    if (top==Py_True) truth=1;
    else if (top==Py_False || top==Py_None) truth=0;
    else if (PyLong_CheckExact(top))
        truth=!PyUnstable_Long_IsCompact((PyLongObject *)top) ||
            PyUnstable_Long_CompactValue((PyLongObject *)top)!=0;
    else goto branch_miss;
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,aux,truth ? Py_True : Py_False);
#elif defined(RP_JUMP)
    __attribute__((musttail)) return ((RPEntry)&_JIT_OPERAND0)(fn,args,aux,top);
#elif defined(RP_JUMP_FALSE) || defined(RP_JUMP_TRUE) || defined(RP_JUMP_NONE) || defined(RP_JUMP_NOT_NONE) || defined(RP_JUMP_FALSE_KEEP) || defined(RP_JUMP_TRUE_KEEP)
    int taken;
#if defined(RP_JUMP_FALSE) || defined(RP_JUMP_TRUE) || defined(RP_JUMP_FALSE_KEEP) || defined(RP_JUMP_TRUE_KEEP)
    if (top!=Py_True && top!=Py_False) goto branch_miss;
#if defined(RP_JUMP_TRUE) || defined(RP_JUMP_TRUE_KEEP)
    taken=top==Py_True;
#else
    taken=top==Py_False;
#endif
#elif defined(RP_JUMP_NONE)
    taken=top==Py_None;
#else
    taken=top!=Py_None;
#endif
#if defined(RP_JUMP_FALSE_KEEP) || defined(RP_JUMP_TRUE_KEEP)
    PyObject *restored=(PyObject *)aux;
#else
    PyObject *restored=NULL;
#endif
    if (taken) {
        __attribute__((musttail)) return ((RPEntry)&_JIT_OPERAND0)(fn,args,0,restored);
    }
    __attribute__((musttail)) return _JIT_CONTINUE(fn,args,0,restored);
#elif defined(RP_CACHED_ADD) || defined(RP_CACHED_SUB) || defined(RP_CACHED_MUL)
#if PyLong_SHIFT > 30
#error "compact integer arithmetic requires digits of at most 30 bits"
#endif
    PyObject *left = (PyObject *)aux;
    if (!PyLong_CheckExact(left) || !PyLong_CheckExact(top) ||
            !PyUnstable_Long_IsCompact((PyLongObject *)left) ||
            !PyUnstable_Long_IsCompact((PyLongObject *)top)) goto integer_miss;
    Py_ssize_t a = PyUnstable_Long_CompactValue((PyLongObject *)left);
    Py_ssize_t b = PyUnstable_Long_CompactValue((PyLongObject *)top);
    /* Each magnitude is below 2**30; all three operations fit signed 64 bits. */
    _Static_assert(sizeof(Py_ssize_t)==8,"64-bit compact arithmetic required");
#if defined(RP_CACHED_ADD)
    Py_ssize_t result = a+b;
#elif defined(RP_CACHED_SUB)
    Py_ssize_t result = a-b;
#else
    Py_ssize_t result = a*b;
#endif
    if (result < -5 || result > 256) goto integer_miss;
    PyObject *value = (PyObject *)&rc_cached_integer_base[result+5];
    __attribute__((musttail)) return _JIT_CONTINUE(fn, args, 0, value);
integer_miss:;
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(fn);
    __attribute__((musttail)) return rc_ir_saved_vectorcall(fn, args, (size_t)code->co_argcount, NULL);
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
#if defined(RP_COMPARE) || defined(RP_TRUTH) || defined(RP_UNARY_NOT) || defined(RP_JUMP_FALSE) || defined(RP_JUMP_TRUE) || defined(RP_JUMP_FALSE_KEEP) || defined(RP_JUMP_TRUE_KEEP)
branch_miss:;
    PyCodeObject *source_code=(PyCodeObject *)PyFunction_GET_CODE(fn);
    __attribute__((musttail)) return rc_ir_saved_vectorcall(fn,args,(size_t)source_code->co_argcount,NULL);
#endif

}
