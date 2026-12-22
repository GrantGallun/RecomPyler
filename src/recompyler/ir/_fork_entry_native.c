/* Fork-only adapter for the canonical real-frame LLVM ABI. */
#define PY_SSIZE_T_CLEAN
#define Py_BUILD_CORE_MODULE
#include <Python.h>
#include <stdint.h>
#ifdef MS_WINDOWS
#include <windows.h>
#include <wincrypt.h>
#include <dpapi.h>
#include <bcrypt.h>
#include <marshal.h>
#ifdef _M_X64
#include <intrin.h>
#include <nmmintrin.h>
#if defined(_MSC_VER)
#include <immintrin.h>
#define RC_ST_HAS_X64_INTRIN 1
static int rc_st_has_avx2(void);
#endif
#endif
#endif
#include "rp_native.h"
#include "internal/pycore_ceval.h"
#include "internal/pycore_dict.h"
#include "internal/pycore_frame.h"
#include "internal/pycore_interpframe.h"
#include "internal/pycore_interp.h"
#include "internal/pycore_long.h"
#include "internal/pycore_setobject.h"
#include "internal/pycore_runtime_structs.h"
#include "opcode_ids.h"
#if PY_VERSION_HEX != 0x030e04f0 || defined(Py_GIL_DISABLED) || defined(Py_DEBUG)
#error Fork frame backend requires release GIL-enabled CPython 3.14.4
#endif

typedef _Py_CODEUNIT *(*FrameBody)(_PyInterpreterFrame *, _PyStackRef *, PyThreadState *);
typedef int (*Observers)(_PyInterpreterFrame *);
typedef struct {
    Py_ssize_t offset;
    void *address;
    int event, attempted;
    uint32_t consec_zero;
    uint32_t total_entries;
    uint32_t total_deopts;
    uint8_t retired;
    uint8_t saw_return;
    uint8_t retry_debt;
} ForkEntry;
typedef struct {
    PyObject_HEAD
    PyObject *function_ref, *code_ref, *owners, *bytecode, *provider, *loaded;
    ForkEntry *entries;
    Py_ssize_t size;
    Py_ssize_t max_loop_offset;
    Observers observed;
    int count, borrow_guards, generator_scope;
    PyObject *warm_handle_ref;
    ForkEntry *retry_start, *retry_loop;
    uint8_t retry_slot, narrow_streak;
    uint8_t all_retired;
    uint32_t leaf_consec_zero;
    uint32_t leaf_entries;
    uint32_t leaf_deopts;
    unsigned long long calls, start, resume, backedge, yields, returns, declines;
} ForkOwner;

static unsigned long long g_rc_native_entries = 0;
static unsigned long long g_rc_native_completions = 0;
static unsigned long long g_rc_native_deopts = 0;
static unsigned long long g_rc_native_retired = 0;
#define RC_RETIRE_CONSEC_DEOPTS 16
static PyTypeObject ForkOwner_Type;

#ifdef MS_WINDOWS
static HMODULE loaded_python(void) {
    HMODULE library;
    if (GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                           GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                           (LPCWSTR)Py_GetVersion, &library))
        return library;
    return NULL;
}
#endif

static int owner_traverse(ForkOwner *self, visitproc visit, void *arg) {
    Py_VISIT(self->function_ref); Py_VISIT(self->code_ref); Py_VISIT(self->owners);
    Py_VISIT(self->warm_handle_ref);
    Py_VISIT(self->bytecode); Py_VISIT(self->provider); Py_VISIT(self->loaded); return 0;
}
static int owner_clear(ForkOwner *self) {
    Py_CLEAR(self->function_ref); Py_CLEAR(self->code_ref); Py_CLEAR(self->owners);
    Py_CLEAR(self->warm_handle_ref);
    Py_CLEAR(self->bytecode); Py_CLEAR(self->provider); Py_CLEAR(self->loaded); return 0;
}
static void owner_dealloc(ForkOwner *self) {
    PyObject_GC_UnTrack(self); owner_clear(self); PyMem_Free(self->entries);
    Py_TYPE(self)->tp_free((PyObject *)self);
}
static PyTypeObject ForkOwner_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name="recompyler.ir.ForkExecutionOwner", .tp_basicsize=sizeof(ForkOwner),
    .tp_flags=Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC,
    .tp_dealloc=(destructor)owner_dealloc, .tp_traverse=(traverseproc)owner_traverse,
    .tp_clear=(inquiry)owner_clear,
};
static void retire_owner(ForkOwner *self) {
    self->all_retired = 1;
    // The fork pins the owner during dispatch. Detach only automatic warm
    // installations, so future calls can specialize normally in CPython.
    if (!self->warm_handle_ref) return;
    PyObject *error = PyErr_GetRaisedException(), *handle = NULL;
    if (PyWeakref_GetRef(self->warm_handle_ref, &handle) > 0) {
        PyUnstable_RPNative_Close(handle);
        Py_DECREF(handle);
    }
    PyErr_SetRaisedException(error);
}

static int decline(ForkOwner *self) {
    if (self->count) self->declines++;
    return Py_RP_DECLINE;
}

/* Only exact strings can be live module/type dictionary keys on a cache
   hit. An exotic key with an equal hash could otherwise call Python __eq__. */
static int warm_string_keys(PyObject *dict) {
    Py_ssize_t position = 0;
    PyObject *key;
    if (!dict || !PyDict_CheckExact(dict)) return 0;
    /* The fork converts Unicode tables to general tables on insertion
       of any non-exact str (including subclasses). Check the live kind
       on every lookup. A general table may have lost its exotic keys. */
    if (DK_IS_UNICODE(((PyDictObject *)dict)->ma_keys)) return 1;
    while (PyDict_Next(dict, &position, &key, NULL))
        if (!PyUnicode_CheckExact(key)) return 0;
    return 1;
}

/* The resolver uses ordinary Python builtins. Avoid executing rebound
   builtins as a side effect of loading an entry. Site-added names are OK. */
static int original_builtins(PyInterpreterState *interp) {
    /* Look only at the builtins used by the resolver. Module metadata and
       site-installed names may change during ordinary Python startup. */
    static const char *const names[] = {
        "any", "bytes", "id", "int", "len", "set", "tuple", "type", "vars", "ValueError",
    };
    PyObject *original = interp->builtins_copy, *current = interp->builtins;
    if (!original || !warm_string_keys(current)) return 0;
    for (size_t i = 0; i < Py_ARRAY_LENGTH(names); i++) {
        PyObject *expected = PyDict_GetItemString(original, names[i]);
        if (!expected || expected != PyDict_GetItemString(current, names[i])) return 0;
    }
    return 1;
}

/* The interpreter saves the original stack before this call. A reentrant
   dispatch on the same entry interprets until the first load has completed. */
static int load_entry(ForkOwner *self, Py_ssize_t index, PyThreadState *thread) {
    ForkEntry *entry = &self->entries[index];
    /* Leave room for the resolver's Python calls before consuming the attempt. */
    if (entry->attempted || thread->py_recursion_remaining < 8 || PyErr_Occurred() ||
        thread->interp->audit_hooks ||
        thread->interp->runtime->audit_hooks.head ||
        !original_builtins(thread->interp)) return 0;
    entry->attempted = 1;
    PyObject *item = PyTuple_GET_ITEM(self->owners, index);
    PyObject *loaded = PyObject_CallNoArgs(PyTuple_GET_ITEM(item, 2));
    if (!loaded) {
        /* Decline an allocation or recursion failure before entering the
           Python resolver. Preserve exceptions raised by application code. */
        if (!PyErr_ExceptionMatches(PyExc_MemoryError) &&
            !PyErr_ExceptionMatches(PyExc_RecursionError)) return -1;
        PyObject *error = PyErr_GetRaisedException();
        PyObject *traceback = PyException_GetTraceback(error);
        if (traceback) {
            Py_DECREF(traceback);
            PyErr_SetRaisedException(error);
            return -1;
        }
        Py_DECREF(error);
        return 0;
    }
    if (loaded == Py_None) {
        Py_DECREF(loaded);
        return 0;
    }
    if (!PyTuple_CheckExact(loaded) || PyTuple_GET_SIZE(loaded) < 2 ||
        !PyLong_CheckExact(PyTuple_GET_ITEM(loaded, 0))) {
        Py_DECREF(loaded);
        PyErr_SetString(PyExc_SystemError, "invalid lazy native entry owner");
        return -1;
    }
    entry->address = PyLong_AsVoidPtr(PyTuple_GET_ITEM(loaded, 0));
    if (!entry->address) {
        Py_DECREF(loaded);
        if (!PyErr_Occurred())
            PyErr_SetString(PyExc_SystemError, "missing lazy native entry address");
        return -1;
    }
    if (PyList_SetItem(self->loaded, index, loaded) < 0) {
        entry->address = NULL;
        return -1;
    }
    return 1;
}

static int ready_after_load(ForkOwner *self, PyThreadState *thread, _PyInterpreterFrame *frame) {
    /* Loading can release the GIL. Apply the fork's pending-event check
       again before executing native code on this frame. */
    return thread->current_frame == frame &&
           !(_Py_atomic_load_uintptr_relaxed(&thread->eval_breaker) & _PY_EVAL_EVENTS_MASK) &&
           !self->observed(frame);
}

static int dispatch_leaf(PyThreadState *thread, _PyInterpreterFrame *frame, int event,
                         PyObject *object, PyObject **result) {
    ForkOwner *self = (ForkOwner *)object;
    if (self->all_retired) return Py_RP_DECLINE;
    ForkEntry *entry = self->entries;
    if (!entry->address) {
        int loaded = load_entry(self, 0, thread);
        if (loaded < 0) return Py_RP_ERROR;
        if (!loaded || !ready_after_load(self, thread, frame) ||
            PyFunction_GET_CODE(PyStackRef_AsPyObjectBorrow(frame->f_funcobj)) !=
                (PyObject *)_PyFrame_GetCode(frame))
            return Py_RP_DECLINE;
    }
    Py_RPNativeEntry leaf = (Py_RPNativeEntry)entry->address;
    g_rc_native_entries++;
    self->leaf_entries++;
    int rc = leaf(thread, frame, event, object, result);
    if (rc == Py_RP_RETURN) {
        g_rc_native_completions++;
        self->leaf_consec_zero = 0;
    } else if (rc == Py_RP_DECLINE) {
        g_rc_native_deopts++;
        self->leaf_deopts++;
        if (++self->leaf_consec_zero >= RC_RETIRE_CONSEC_DEOPTS ||
            (self->leaf_entries >= 64 && self->leaf_deopts * 2 >= self->leaf_entries)) {
            retire_owner(self);
            g_rc_native_retired++;
        }
    }
    return rc;
}

static int check_anchor(ForkOwner *self, _PyInterpreterFrame *frame, PyCodeObject *code) {
    PyObject *function=NULL, *code_object=NULL;
    if (self->borrow_guards) {
        /* The generator's anchor can differ from the executing function. */
        function=PyWeakref_GET_OBJECT(self->function_ref);
        code_object=PyWeakref_GET_OBJECT(self->code_ref);
        if (function==Py_None) function=NULL;
        if (code_object==Py_None) code_object=NULL;
    }
    else {
        if (PyWeakref_GetRef(self->function_ref, &function)<0) return Py_RP_ERROR;
        if (PyWeakref_GetRef(self->code_ref, &code_object)<0) { Py_XDECREF(function); return Py_RP_ERROR; }
    }
    int valid=function && code_object==(PyObject *)code;
    if (valid && self->generator_scope) {
        /* Each execution loads its original cells. The compiler may still embed
           the anchor's global and builtin dictionaries, so guard both identities. */
        PyFunctionObject *anchor=(PyFunctionObject *)function;
        valid=frame->f_globals==anchor->func_globals && frame->f_builtins==anchor->func_builtins;
    }
    else if (valid) {
        valid=PyFunction_GET_CODE(function)==(PyObject *)code &&
            PyStackRef_AsPyObjectBorrow(frame->f_funcobj)==function;
    }
    if (!self->borrow_guards) { Py_XDECREF(function); Py_XDECREF(code_object); }
    return valid;
}

/* Training and warm dispatch must agree on the integer representation the
   frame emitter can unbox. Never retain an object or materialize f_locals. */
static inline int local_width(_PyStackRef ref) {
    if (PyStackRef_IsNullOrInt(ref)) return -1;
    PyObject *value = PyStackRef_AsPyObjectBorrow(ref);
    if (!PyLong_CheckExact(value)) return -1;
    return _PyLong_DigitCount((PyLongObject *)value) > 2;
}

static uint64_t wide_mask(_PyInterpreterFrame *frame, PyCodeObject *code) {
    if (!(code->co_flags & CO_OPTIMIZED) || code->co_nlocals > 64) return 0;
    uint64_t mask = 0;
    for (int i = 0; i < code->co_nlocals; i++) {
        if (local_width(frame->localsplus[i]) == 1) mask |= UINT64_C(1) << i;
    }
    return mask;
}

/* A retired start can have a useful loop with a wider representation.
   Remember one exact wide local on the first fallback, then check only
   that slot at the same jump. A failed body cannot advance the streak. */
static int observe_fallback(ForkOwner *self, ForkEntry *loop,
                            _PyInterpreterFrame *frame, PyCodeObject *code) {
    if (!self->retry_loop) {
        uint64_t mask = wide_mask(frame, code);
        if (!mask) {
            self->retry_start = NULL;
            return 0;
        }
        self->retry_loop = loop;
        self->retry_slot = 0;
        while (!(mask & 1)) {
            self->retry_slot++;
            mask >>= 1;
        }
        return 0;
    }
    if (self->retry_loop != loop) return 0;
    int streak = self->narrow_streak;
    self->narrow_streak = 0;
    return local_width(frame->localsplus[self->retry_slot]) == 0 ? streak + 1 : 0;
}

static inline void complete_entry(ForkOwner *self, ForkEntry *entry, int streak) {
    entry->consec_zero = 0;
    g_rc_native_completions++;
    if (entry->retry_debt) entry->retry_debt--;
    if (!streak || self->retry_loop != entry || !self->retry_start || entry->retired) return;
    if (streak < RC_RETIRE_CONSEC_DEOPTS) {
        self->narrow_streak = (uint8_t)streak;
        return;
    }
    /* Only the next function invocation can try the original checked
       start. A misleading local cannot fund another retry until the
       start has itself completed useful work for a full window. */
    ForkEntry *start = self->retry_start;
    start->retry_debt = RC_RETIRE_CONSEC_DEOPTS;
    start->consec_zero = 0;
    start->retired = 0;
    self->retry_start = NULL;
    self->retry_loop = NULL;
}

static int dispatch(PyThreadState *thread, _PyInterpreterFrame *frame, int event,
                    PyObject *object, PyObject **result) {
    ForkOwner *self=(ForkOwner *)object;
    if (self->all_retired || !self->function_ref || !self->code_ref ||
        thread->current_frame!=frame) return decline(self);
    PyCodeObject *code=_PyFrame_GetCode(frame);
    if (self->borrow_guards && !self->generator_scope) {
        /* As in the fork's _PyRP_Dispatch, both compared objects are held
           by this frame. Read the weak pointers only for identity, never
           dereference a potentially dead target. No callback can intervene. */
        PyObject *function=PyStackRef_AsPyObjectBorrow(frame->f_funcobj);
        if (((PyWeakReference *)self->function_ref)->wr_object!=function ||
            ((PyWeakReference *)self->code_ref)->wr_object!=(PyObject *)code ||
            PyFunction_GET_CODE(function)!=(PyObject *)code)
            return decline(self);
    }
    else {
        int valid=check_anchor(self,frame,code);
        if (valid<0) return Py_RP_ERROR;
        if (!valid) return decline(self);
    }
    Py_ssize_t pc=(frame->instr_ptr-_PyCode_CODE(code))*2;
    FrameBody body=NULL;
    ForkEntry *matched=NULL;
    for (Py_ssize_t i=0;i<self->size;i++) {
        if (self->entries[i].offset==pc && self->entries[i].event==event) {
            if (self->entries[i].retired) return decline(self);
            if (!self->entries[i].address && self->loaded) {
                int loaded=load_entry(self,i,thread);
                if (loaded<0) return Py_RP_ERROR;
                if (!loaded || !ready_after_load(self,thread,frame) ||
                    (!self->generator_scope &&
                     PyFunction_GET_CODE(PyStackRef_AsPyObjectBorrow(frame->f_funcobj))!=(PyObject *)code))
                    return decline(self);
            }
            matched=&self->entries[i];
            body=(FrameBody)matched->address; break;
        }
    }
    if (!body) return decline(self);
    if (self->count) {
        self->calls++;
        if (event==Py_RP_START) self->start++;
        else if (event==Py_RP_RESUME) self->resume++;
        else if (event==Py_RP_BACKEDGE) self->backedge++;
    }
    _Py_CODEUNIT *entry_ptr=frame->instr_ptr;
    g_rc_native_entries++;
    matched->total_entries++;
    int streak = self->retry_start && event == Py_RP_BACKEDGE
        ? observe_fallback(self, matched, frame, code) : 0;
    _Py_CODEUNIT *next=body(frame,frame->stackpointer,thread);
    if (!next) {
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_SystemError,"fork LLVM body returned NULL without error");
        return Py_RP_ERROR;
    }
    uintptr_t base=(uintptr_t)_PyCode_CODE(code), address=(uintptr_t)next;
    Py_ssize_t byte_size=PyBytes_GET_SIZE(self->bytecode);
    if (address<base || address-base>=(uintptr_t)byte_size || (address-base)%2) {
        PyErr_SetString(PyExc_SystemError,"fork LLVM body returned invalid continuation");
        return Py_RP_ERROR;
    }
    frame->instr_ptr=next;
    unsigned char *bytes=(unsigned char *)PyBytes_AS_STRING(self->bytecode);
    Py_ssize_t offset=(Py_ssize_t)(address-base);
    int opcode=bytes[offset], arg=bytes[offset+1];
    _PyStackRef *stack_base=_PyFrame_Stackbase(frame);
    if (!self->observed(frame)) {
        if (opcode==RETURN_VALUE && frame->stackpointer==stack_base+1) {
            *result=PyStackRef_AsPyObjectSteal(*--frame->stackpointer);
            matched->saw_return = 1;
            complete_entry(self, matched, streak);
            if (self->count) self->returns++;
            return Py_RP_RETURN;
        }
        if (opcode==YIELD_VALUE && frame->owner==FRAME_OWNED_BY_GENERATOR &&
            frame->stackpointer>stack_base && (arg==0 || arg==1)) {
            *result=PyStackRef_AsPyObjectSteal(*--frame->stackpointer);
            frame->instr_ptr=next+1;
            complete_entry(self, matched, streak);
            if (self->count) self->yields++;
            return arg ? Py_RP_YIELD_FROM : Py_RP_YIELD;
        }
    }
    /* Detect unproductive guard bailouts (zero progress, mid-loop deopt before
       the loop's backward jump, or start-entry deopt before any loop finishes).
       Clean post-loop exits (offset > loop_limit) count as real completions. */
    int mid_deopt = (next == entry_ptr);
    if (!mid_deopt) {
        if (event == Py_RP_BACKEDGE) {
            mid_deopt = (offset <= matched->offset);
        } else if (event == Py_RP_START && self->max_loop_offset >= 0) {
            mid_deopt = (offset <= self->max_loop_offset);
        } else if (event == Py_RP_START && (matched->saw_return || offset <= matched->offset + 6)) {
            mid_deopt = 1;
        }
    }
    if (mid_deopt) {
        g_rc_native_deopts++;
        matched->total_deopts++;
        if (++matched->consec_zero >= RC_RETIRE_CONSEC_DEOPTS ||
            (matched->total_entries >= 64 && matched->total_deopts * 2 >= matched->total_entries)) {
            matched->retired = 1;
            g_rc_native_retired++;
            int any_live = 0;
            for (Py_ssize_t k = 0; k < self->size; k++) {
                if (!self->entries[k].retired) { any_live = 1; break; }
            }
            if (!any_live) retire_owner(self);
            else if (event == Py_RP_START && self->warm_handle_ref && !self->generator_scope &&
                     !matched->retry_debt && matched->consec_zero == RC_RETIRE_CONSEC_DEOPTS) {
                self->retry_start = matched;
                self->retry_loop = NULL;
                self->narrow_streak = 0;
            }
            else if (matched == self->retry_loop) self->retry_start = NULL;
        }
    } else {
        complete_entry(self, matched, streak);
    }
    return Py_RP_CONTINUE;
}

static PyObject *install_direct(PyObject *function, PyCodeObject *code, ForkOwner *self) {
#ifdef MS_WINDOWS
    /* Older forks expose the general frame API without direct leaf starts. */
    typedef PyObject *(*SetNative)(PyObject *, PyCodeObject *, Py_RPNativeEntry, PyObject *);
    HMODULE library = loaded_python();
    SetNative set_native = library ?
        (SetNative)GetProcAddress(library, "PyUnstable_RPFunction_SetNative") : NULL;
    if (set_native)
        return set_native(function, code, dispatch_leaf, (PyObject *)self);
#endif
    PyErr_SetString(PyExc_ValueError, "fork direct native starts unavailable");
    return NULL;
}

static PyObject *install(PyObject *module, PyObject *args) {
    PyObject *function, *code_object, *entries, *observer_address, *provider;
    int count, borrow_guards=0, generator_scope=0, lazy=0, direct=0;
    if (!PyArg_ParseTuple(args,"OOOOOp|pppp",&function,&code_object,&entries,
                          &observer_address,&provider,&count,&borrow_guards,&generator_scope,&lazy,&direct)) return NULL;
    if (!PyFunction_Check(function) || !PyCode_Check(code_object) || !PyTuple_CheckExact(entries) ||
        PyTuple_GET_SIZE(entries)==0 ||
        (direct && (!lazy || generator_scope || PyTuple_GET_SIZE(entries)!=1)) ||
        (generator_scope
            ? (!(((PyCodeObject *)code_object)->co_flags & CO_GENERATOR) &&
               (PyFunction_GET_CODE(function)==code_object ||
                (((PyCodeObject *)code_object)->co_flags & (CO_COROUTINE | CO_ASYNC_GENERATOR))))
            : PyFunction_GET_CODE(function)!=code_object)) {
        PyErr_SetString(PyExc_ValueError,"unchanged function/code and native entries required"); return NULL;
    }
    if (PyType_Ready(&ForkOwner_Type)<0) return NULL;
    ForkOwner *self=PyObject_GC_New(ForkOwner,&ForkOwner_Type);
    if (!self) return NULL;
    self->function_ref=self->code_ref=self->owners=self->bytecode=self->provider=self->loaded=NULL;
    self->entries=NULL; self->size=PyTuple_GET_SIZE(entries); self->max_loop_offset=-1; self->observed=NULL;
    self->count=count; self->borrow_guards=borrow_guards; self->generator_scope=generator_scope;
    self->warm_handle_ref=NULL;
    self->retry_start=self->retry_loop=NULL;
    self->retry_slot=self->narrow_streak=0;
    self->all_retired=0; self->leaf_consec_zero=0; self->leaf_entries=0; self->leaf_deopts=0;
    self->calls=self->start=self->resume=self->backedge=0;
    self->yields=self->returns=self->declines=0;
    self->function_ref=PyWeakref_NewRef(function,NULL);
    self->code_ref=PyWeakref_NewRef(code_object,NULL);
    self->bytecode=PyCode_GetCode((PyCodeObject *)code_object);
    if (self->bytecode) {
        const unsigned char *bc = (const unsigned char *)PyBytes_AS_STRING(self->bytecode);
        Py_ssize_t blen = PyBytes_GET_SIZE(self->bytecode);
        for (Py_ssize_t off = 0; off + 1 < blen; off += 2) {
            if (bc[off] == JUMP_BACKWARD || bc[off] == JUMP_BACKWARD_NO_INTERRUPT) {
                self->max_loop_offset = off;
            }
        }
    }
    self->owners=Py_NewRef(entries); self->provider=Py_NewRef(provider);
    self->entries=PyMem_Calloc((size_t)self->size,sizeof(ForkEntry));
    self->observed=(Observers)PyLong_AsVoidPtr(observer_address);
    if (!self->entries && !PyErr_Occurred()) PyErr_NoMemory();
    if (!self->observed && !PyErr_Occurred())
        PyErr_SetString(PyExc_ValueError,"nonzero observer address required");
    if (!self->function_ref || !self->code_ref || !self->bytecode || !self->entries ||
        !self->observed || PyErr_Occurred()) { Py_DECREF(self); return NULL; }
    if (lazy) {
        self->loaded=PyList_New(self->size);
        if (!self->loaded) { Py_DECREF(self); return NULL; }
        for (Py_ssize_t i=0;i<self->size;i++) PyList_SET_ITEM(self->loaded,i,Py_NewRef(Py_None));
    }
    unsigned int events=0;
    for (Py_ssize_t i=0;i<self->size;i++) {
        PyObject *item=PyTuple_GET_ITEM(entries,i);
        if (!PyTuple_CheckExact(item) || PyTuple_GET_SIZE(item)!=4) {
            PyErr_SetString(PyExc_ValueError,"native entry must be (offset,address,owner,event)"); Py_DECREF(self); return NULL;
        }
        ForkEntry *entry=&self->entries[i];
        entry->offset=PyLong_AsSsize_t(PyTuple_GET_ITEM(item,0));
        if (!lazy) entry->address=PyLong_AsVoidPtr(PyTuple_GET_ITEM(item,1));
        entry->event=(int)PyLong_AsLong(PyTuple_GET_ITEM(item,3));
        if (PyErr_Occurred()) { Py_DECREF(self); return NULL; }
        if ((lazy ? PyTuple_GET_ITEM(item,1)!=Py_None || !PyCallable_Check(PyTuple_GET_ITEM(item,2))
                  : !entry->address) || entry->offset<0 || entry->offset%2 ||
            entry->offset>=PyBytes_GET_SIZE(self->bytecode) ||
            (entry->event!=1 && entry->event!=2 && entry->event!=4)) {
            PyErr_SetString(PyExc_ValueError,"invalid fork native entry"); Py_DECREF(self); return NULL;
        }
        for (Py_ssize_t j=0;j<i;j++) if (self->entries[j].offset==entry->offset && self->entries[j].event==entry->event) {
            PyErr_SetString(PyExc_ValueError,"duplicate fork native entry"); Py_DECREF(self); return NULL;
        }
        events|=entry->event;
    }
    PyObject_GC_Track(self);
    PyObject *handle;
    if (direct && events != Py_RP_START) {
        PyErr_SetString(PyExc_ValueError, "direct cache entry requires a function start");
        handle = NULL;
    }
    else if (direct) {
        handle = install_direct(function, (PyCodeObject *)code_object, self);
    }
    else {
        handle = PyUnstable_RPCode_SetNative((PyCodeObject *)code_object,
                                             dispatch, (PyObject *)self, events);
    }
    Py_DECREF(self);
    if (handle && !generator_scope && PyFunction_GET_CODE(function)!=code_object) {
        PyUnstable_RPNative_Close(handle); Py_DECREF(handle);
        PyErr_SetString(PyExc_RuntimeError,"source code changed during fork installation"); return NULL;
    }
    return handle;
}
static PyObject *stats(PyObject *module, PyObject *object) {
    if (Py_TYPE(object)!=&ForkOwner_Type) { PyErr_SetString(PyExc_TypeError,"active fork execution owner required"); return NULL; }
    ForkOwner *self=(ForkOwner *)object;
    return Py_BuildValue("{s:K,s:K,s:K,s:K,s:K,s:K,s:K}",
        "calls",self->calls,"start",self->start,"resume",self->resume,"backedge",self->backedge,
        "yield",self->yields,"return",self->returns,"decline",self->declines);
}

#ifdef MS_WINDOWS
/* Read the fingerprint from the loaded image, so replacing files on disk
   cannot mistake a running Release interpreter for a different build. */
static PyObject *image_info(HMODULE library) {
    if (!library) Py_RETURN_NONE;
    const unsigned char *base = (const unsigned char *)library;
    const IMAGE_DOS_HEADER *dos = (const IMAGE_DOS_HEADER *)base;
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) Py_RETURN_NONE;
    const IMAGE_NT_HEADERS *nt = (const IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) Py_RETURN_NONE;
    DWORD size = nt->OptionalHeader.SizeOfImage;
    IMAGE_DATA_DIRECTORY debug = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_DEBUG];
    if (debug.VirtualAddress > size || debug.Size > size - debug.VirtualAddress) Py_RETURN_NONE;
    const IMAGE_DEBUG_DIRECTORY *entries = (const IMAGE_DEBUG_DIRECTORY *)(base + debug.VirtualAddress);
    for (DWORD i = 0; i < debug.Size / sizeof(*entries); i++) {
        DWORD offset = entries[i].AddressOfRawData;
        if (entries[i].Type == IMAGE_DEBUG_TYPE_CODEVIEW && entries[i].SizeOfData >= 24 &&
            offset <= size && size - offset >= 24 && !memcmp(base + offset, "RSDS", 4)) {
            return Py_BuildValue("(y#KK)", base + offset + 4, (Py_ssize_t)20,
                                 (unsigned long long)(uintptr_t)base,
                                 (unsigned long long)((uintptr_t)base + size));
        }
    }
    Py_RETURN_NONE;
}

static PyObject *python_image(PyObject *module, PyObject *unused) {
    return image_info(loaded_python());
}

/* A same-named builtin supplied by another extension is a different
   implementation, even if its writable __module__ was changed. */
static PyObject *cache_builtin_identity(PyObject *module, PyObject *object) {
    if (!PyCFunction_CheckExact(object)) {
        PyErr_SetString(PyExc_ValueError, "exact builtin required for typed binding");
        return NULL;
    }
    PyCFunction address = PyCFunction_GET_FUNCTION(object);
    HMODULE library;
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS |
                            GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            (LPCWSTR)address, &library)) return PyErr_SetFromWindowsErr(0);
    const unsigned char *base = (const unsigned char *)library;
    const IMAGE_DOS_HEADER *dos = (const IMAGE_DOS_HEADER *)base;
    const IMAGE_NT_HEADERS *nt = (const IMAGE_NT_HEADERS *)(base + dos->e_lfanew);
    wchar_t filename[32768];
    DWORD size = GetModuleFileNameW(library, filename, Py_ARRAY_LENGTH(filename));
    if (!size || size == Py_ARRAY_LENGTH(filename)) return PyErr_SetFromWindowsErr(0);
    PyObject *path = PyUnicode_FromWideChar(filename, size);
    if (!path) return NULL;
    return Py_BuildValue("(NkkKi)", path, (unsigned long)nt->FileHeader.TimeDateStamp,
                         (unsigned long)nt->OptionalHeader.SizeOfImage,
                         (unsigned long long)((uintptr_t)address - (uintptr_t)base),
                         PyCFunction_GET_FLAGS(object));
}

static PyObject *cache_export(PyObject *module, PyObject *args) {
    unsigned long long image;
    const char *name;
    if (!PyArg_ParseTuple(args, "Ks", &image, &name)) return NULL;
    HMODULE library = (HMODULE)(uintptr_t)image;
    if (!strcmp(name, "__chkstk")) {
        library = GetModuleHandleW(L"ntdll.dll");
    }
    else if (!strncmp(name, "rc_typed_", 9)) {
        const char *math_name = name + 9;
        if (!strcmp(math_name, "pow") || !strcmp(math_name, "fmod") ||
            !strcmp(math_name, "sin") || !strcmp(math_name, "cos") ||
            !strcmp(math_name, "exp") || !strcmp(math_name, "log") ||
            !strcmp(math_name, "atan2")) {
            library = GetModuleHandleW(L"ucrtbase.dll");
            name = math_name;
        }
    }
    FARPROC address = library ? GetProcAddress(library, name) : NULL;
    if (!address) {
        PyErr_Format(PyExc_LookupError, "native cache export unavailable: %s", name);
        return NULL;
    }
    return PyLong_FromVoidPtr((void *)address);
}

static void unmap_cache_image(PyObject *owner) {
    void *memory = PyCapsule_GetPointer(owner, "typed_cache.image");
    if (memory) VirtualFree(memory, 0, MEM_RELEASE);
}

/* All fields are little-endian, as is the Windows AMD64 JIT target.
   Normalize ELF off the warm path; this loop only adds the live addresses. */
static PyObject *map_cache_image(PyObject *module, PyObject *args) {
    const char *local, *external;
    Py_ssize_t local_size, external_size, text_size, body;
    PyObject *image, *addresses;
    if (!PyArg_ParseTuple(args, "nnOy#y#O!", &text_size, &body, &image,
                          &local, &local_size, &external, &external_size,
                          &PyTuple_Type, &addresses)) return NULL;
    SYSTEM_INFO system;
    GetSystemInfo(&system);
    if (text_size <= 0 || text_size % system.dwPageSize || body < 0 ||
        local_size % 4 || external_size % 8) goto invalid_layout;
    const char *text, *data;
    Py_ssize_t stored, data_size;
    if (PyBytes_CheckExact(image)) {
        /* Older packs include the page-alignment gap in one byte string. */
        if (PyBytes_GET_SIZE(image) < text_size) goto invalid_layout;
        text = PyBytes_AS_STRING(image);
        stored = text_size;
        data = text + text_size;
        data_size = PyBytes_GET_SIZE(image) - text_size;
    } else {
        if (!PyTuple_CheckExact(image) || PyTuple_GET_SIZE(image) != 2) goto invalid_layout;
        PyObject *rx = PyTuple_GET_ITEM(image, 0), *rw = PyTuple_GET_ITEM(image, 1);
        if (!PyBytes_CheckExact(rx) || !PyBytes_CheckExact(rw)) goto invalid_layout;
        text = PyBytes_AS_STRING(rx);
        stored = PyBytes_GET_SIZE(rx);
        data = PyBytes_AS_STRING(rw);
        data_size = PyBytes_GET_SIZE(rw);
    }
    if (stored > text_size || text_size - stored >= system.dwPageSize ||
        body >= stored || data_size > PY_SSIZE_T_MAX - text_size) goto invalid_layout;
    const Py_ssize_t size = text_size + data_size;
    unsigned char *memory = VirtualAlloc(NULL, (SIZE_T)size, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE);
    if (!memory) return PyErr_SetFromWindowsErr(0);
    memcpy(memory, text, stored);
    if (data_size) memcpy(memory + text_size, data, data_size);
    uint64_t base = (uintptr_t)memory;
    for (Py_ssize_t i = 0; i < local_size; i += 4) {
        uint32_t offset;
        uint64_t value;
        memcpy(&offset, local + i, 4);
        if (offset > (size_t)size - 8 ||
            (offset < text_size && (size_t)offset + 8 > (size_t)stored)) goto invalid_fixup;
        memcpy(&value, memory + offset, 8);
        value += base;
        memcpy(memory + offset, &value, 8);
    }
    Py_ssize_t count = PyTuple_GET_SIZE(addresses);
    for (Py_ssize_t i = 0; i < external_size; i += 8) {
        uint32_t offset, symbol;
        uint64_t value;
        memcpy(&offset, external + i, 4);
        memcpy(&symbol, external + i + 4, 4);
        if (offset > (size_t)size - 8 || (symbol >> 1) >= (size_t)count ||
            (offset < text_size && (size_t)offset + 8 > (size_t)stored))
            goto invalid_fixup;
        PyObject *address = PyTuple_GET_ITEM(addresses, symbol >> 1);
        if (!PyLong_CheckExact(address)) goto invalid_fixup;
        uint64_t target = PyLong_AsUnsignedLongLong(address);
        if (PyErr_Occurred()) goto fail;
        if (!target) goto invalid_fixup;
        memcpy(&value, memory + offset, 8);
        value += target - ((symbol & 1) ? base : 0);
        memcpy(memory + offset, &value, 8);
    }
    DWORD protection;
    if (!VirtualProtect(memory, (SIZE_T)text_size, PAGE_EXECUTE_READ, &protection) ||
        !FlushInstructionCache(GetCurrentProcess(), memory, (SIZE_T)text_size)) {
        PyErr_SetFromWindowsErr(0);
        goto fail;
    }
    PyObject *owner = PyCapsule_New(memory, "typed_cache.image", unmap_cache_image);
    if (!owner) goto fail;
    return Py_BuildValue("(KN)", (unsigned long long)(uintptr_t)(memory + body), owner);

invalid_layout:
    PyErr_SetString(PyExc_ValueError, "invalid native cache image layout");
    return NULL;
invalid_fixup:
    PyErr_SetString(PyExc_ValueError, "invalid native cache fixup");
fail:
    VirtualFree(memory, 0, MEM_RELEASE);
    return NULL;
}
#endif

#ifdef MS_WINDOWS
#include "_typed_warm_inputs.h"
#include "_typed_warm.h"
#include "_typed_run.h"
#include "_source_watch.h"
#include "_typed_tier0.h"
#include "_data_dependencies.h"
#include "_typed_stencil_rt.h"
#include "_typed_stencil_recipe.h"
#include "_indexed_reduction.h"
#include "_numeric_leaf.h"
#include "_indexed_gather.h"
#include "_typed_array_simd.h"

/* Stencil recipes control native code generation. Authenticate before
   decoding, including on a shared or explicitly selected cache path.
   Resolve DPAPI only for applications that actually use these recipes. */
static PyObject *stencil_recipe(PyObject *module, PyObject *args) {
    PyObject *payload, *identity;
    int writing;
    if (!PyArg_ParseTuple(args, "SSp", &payload, &identity, &writing)) return NULL;
    if (PyBytes_GET_SIZE(identity) != 32 || PyBytes_GET_SIZE(payload) <= 0 ||
        PyBytes_GET_SIZE(payload) > 1024 * 1024) Py_RETURN_NONE;
    static HMODULE crypt;
    if (!crypt) crypt = LoadLibraryExW(L"crypt32.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!crypt) Py_RETURN_NONE;
    DATA_BLOB input = {(DWORD)PyBytes_GET_SIZE(payload), (BYTE *)PyBytes_AS_STRING(payload)};
    DATA_BLOB out = {0};
    BOOL ok = rc_st_recipe_crypt(crypt, &input, (BYTE *)PyBytes_AS_STRING(identity), writing, &out);
    if (!ok) Py_RETURN_NONE;
    PyObject *result = PyBytes_FromStringAndSize((char *)out.pbData, out.cbData);
    LocalFree(out.pbData);
    return result;
}

/* Only the portable launcher provides this one-shot callback. The launcher
   rechecks source bytes and authenticates the published plan itself. */
static int has_pending_plan(void) {
    typedef int (*Pending)(void);
    Pending pending = (Pending)GetProcAddress(GetModuleHandleW(NULL), "recompyler_plan_pending_v1");
    return pending && pending();
}

static PyObject *plan_pending(PyObject *module, PyObject *Py_UNUSED(ignored)) {
    return PyBool_FromLong(has_pending_plan());
}

static PyObject *launch_prepared(PyObject *module, PyObject *args) {
    PyObject *handles = NULL;
    if (!PyArg_ParseTuple(args, "|O!", &PyList_Type, &handles)) return NULL;
    typedef int (*Launch)(HANDLE, HANDLE);
    Launch launch = (Launch)GetProcAddress(GetModuleHandleW(NULL), "recompyler_launch_prepared_v2");
    int status = 0;
    if (launch) {
        HANDLE files[2] = {NULL};
        if (handles) {
            if (!has_pending_plan()) Py_RETURN_FALSE;
            if (PyList_GET_SIZE(handles) > 2)
                return PyErr_Format(PyExc_ValueError, "too many published files");
            for (Py_ssize_t i = 0; i < PyList_GET_SIZE(handles); ++i) {
                PyObject *item = PyList_GET_ITEM(handles, i);
                if (!PyLong_CheckExact(item))
                    return PyErr_Format(PyExc_TypeError, "expected a Windows file handle");
                files[i] = PyLong_AsVoidPtr(item);
                if (PyErr_Occurred()) return NULL;
            }
            /* Transfer only after every argument passed validation. The
               Python caller closes any handles remaining on failure. */
            if (PyList_Clear(handles) < 0) return NULL;
        }
        status = launch(files[0], files[1]);
    }
    else {
        typedef int (*Retry)(void);
        Retry retry = (Retry)GetProcAddress(GetModuleHandleW(NULL), "recompyler_launch_prepared_v1");
        if (retry) status = retry();
    }
    if (status < 0) {
        PyErr_SetString(PyExc_OSError, "unable to write the native result");
        return NULL;
    }
    return PyBool_FromLong(status);
}
#endif

static PyObject *runtime_stats(PyObject *module, PyObject *Py_UNUSED(ignored)) {
    return Py_BuildValue("{s:K,s:K,s:K,s:K}",
        "entries", g_rc_native_entries,
        "completions", g_rc_native_completions,
        "deopts", g_rc_native_deopts,
        "retired", g_rc_native_retired);
}

/* Called once when a monitored location becomes hot. Read only the live
   function's local slots, without constructing f_locals or retaining values.
   The frame emitter unboxes up to two base-2**30 digits on this fork. */
static PyObject *wide_locals(PyObject *module, PyObject *code) {
    if (!PyCode_Check(code)) Py_RETURN_NONE;
    _PyInterpreterFrame *frame = _PyFrame_GetFirstComplete(PyThreadState_Get()->current_frame);
    /* The monitor calls record through its event callback. */
    for (int i = 0; frame && i < 3; i++) {
        if ((PyObject *)_PyFrame_GetCode(frame) == code) {
            uint64_t mask = wide_mask(frame, (PyCodeObject *)code);
            if (mask) return PyLong_FromUnsignedLongLong(mask);
            break;
        }
        frame = _PyFrame_GetFirstComplete(frame->previous);
    }
    Py_RETURN_NONE;
}

static PyMethodDef methods[]={
    {"install",install,METH_VARARGS,NULL},{"stats",stats,METH_O,NULL},
    {"runtime_stats",runtime_stats,METH_NOARGS,NULL},
    {"wide_locals",wide_locals,METH_O,NULL},
#ifdef MS_WINDOWS
    {"open_warm_cache",warm_open,METH_VARARGS,NULL},
    {"stencil_recipe",stencil_recipe,METH_VARARGS,NULL},
    {"plan_pending",plan_pending,METH_NOARGS,NULL},
    {"launch_prepared",launch_prepared,METH_VARARGS,NULL},
    {"stencil_type_version",stencil_type_version,METH_O,NULL},
    {"run_file",typed_run_file,METH_VARARGS,NULL},
    {"script_config",typed_script_config,METH_NOARGS,NULL},
    {"source_stamp",typed_source_stamp,METH_O,NULL},
    {"watch_source",source_watch_begin,METH_VARARGS,NULL},
    {"run_code",typed_run_code,METH_VARARGS,NULL},
    {"run_cache_build",typed_run_build,METH_NOARGS,NULL},
    {"spawn_run_compiler",typed_run_spawn,METH_VARARGS,NULL},
    {"install_tier0",install_tier0,METH_VARARGS,NULL},
    {"install_stencil",install_stencil,METH_VARARGS,NULL},
    {"stencil_page_stats",stencil_page_stats,METH_NOARGS,NULL},
    {"install_stencil_pair",install_stencil_pair,METH_VARARGS,NULL},
    {"install_stencil_variants",install_stencil_variants,METH_VARARGS,NULL},
    {"install_indexed_gather",install_indexed_gather,METH_O,NULL},
    {"install_indexed_reduction",install_indexed_reduction,METH_O,NULL},
    {"install_numeric_leaf",install_numeric_leaf,METH_VARARGS,NULL},
    {"install_listcomp_loops",install_listcomp_loops,METH_VARARGS,NULL},
    {"install_fused_np",install_fused_np,METH_VARARGS,NULL},
#ifdef RC_ST_HAS_X64_INTRIN
    {"run_array_simd",rc_array_run,METH_VARARGS,NULL},
    {"run_stencil_simd",rc_stencil_simd,METH_VARARGS,NULL},
#endif
    {"python_image",python_image,METH_NOARGS,NULL},
    {"cache_signature",warm_cache_signature,METH_VARARGS,NULL},
    {"cache_payload_digest",warm_payload_digest,METH_O,NULL},
    {"executable_digest",warm_executable_digest,METH_O,NULL},
    {"lowering_digest",warm_lowering_digest,METH_O,NULL},
    {"cache_builtin_identity",cache_builtin_identity,METH_O,NULL},
    {"cache_export",cache_export,METH_VARARGS,NULL},
    {"map_cache_image",map_cache_image,METH_VARARGS,NULL},
#endif
    {NULL}
};
#ifdef MS_WINDOWS
static struct PyModuleDef module={PyModuleDef_HEAD_INIT,"_recompyler_fork",NULL,-1,methods,
                                  NULL,NULL,NULL,rc_st_clear_pages};
PyMODINIT_FUNC PyInit__recompyler_fork(void) {
#else
static struct PyModuleDef module={PyModuleDef_HEAD_INIT,"_fork_entry_native",NULL,-1,methods};
PyMODINIT_FUNC PyInit__fork_entry_native(void) {
#endif
    PyObject *result = PyModule_Create(&module);
#ifdef MS_WINDOWS
    if (result) rc_dep_init();
#ifndef Py_GIL_DISABLED
    if (result) rc_idle_enabled = 1;
#endif
    if (result && (warm_init_types(result) < 0 ||
                   PyModule_AddIntConstant(result, "STENCIL_SIMD_PLAN", 2) < 0 ||
                   PyModule_AddIntConstant(result, "ARRAY_SIMD_PREFIX", 1) < 0 ||
                   PyModule_AddIntConstant(result, "STENCIL_RESUME_PAIR", ST_RESUME_PAIR) < 0 ||
                   PyModule_AddIntConstant(result, "STENCIL_PRIVATE_LISTS", ST_GUARD_PRIVATE_LISTS) < 0 ||
                   PyModule_AddIntConstant(result, "STENCIL_LIST_SLICES", 1) < 0 ||
                   PyModule_AddIntConstant(result, "STENCIL_GUARDED_UPDATES",
                                          ST_GUARD_DISJOINT | ST_GUARD_BATCH_BUFFERS) < 0 ||
                   PyModule_AddStringConstant(result, "FRAME_CACHE_ABI", RC_WARM_FRAME_ABI) < 0 ||
                   PyModule_AddStringConstant(result, "COMPILER_DIGEST", RC_WARM_COMPILER_DIGEST) < 0))
        Py_CLEAR(result);
#endif
    return result;
}
