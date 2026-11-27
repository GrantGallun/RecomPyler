/* Tier-0 Copy-and-Patch Typed Stencil Stitcher and Runtime Dispatcher.
   Stitches pre-compiled LLVM -O3 (-fma) x86-64 machine-code stencils in <0.1 ms
   with ZERO runtime llvmlite dependency. Pure functions only: any bailout
   (overflow, div-by-zero, eval_breaker, non-ASCII str) returns -1 -> Py_RP_DECLINE
   with zero Python state mutated. */

#include "_typed_stencils_gen.h"

enum {
    ST_ARG_I64       = 0,
    ST_ARG_F64       = 1,
    ST_ARG_ASCII_STR = 2,
};

enum {
    ST_GUARD_RANGE = 1,
    ST_GUARD_ORD   = 2,
    ST_GUARD_ABS   = 4,
    ST_GUARD_SQRT  = 8,
};

#define STENCIL_MAX_SLOTS 64
#define STENCIL_MAX_ARGS  16
#define STENCIL_MAX_INSTS 4096

typedef struct {
    uint8_t py_slot;
    uint8_t kind;
    uint8_t st_slot;
} StencilArgSpec;

typedef struct {
    PyObject_HEAD
    PyObject *code_ref;
    unsigned char *code_mem;
    void *entry_pc;
    size_t code_size;
    uint32_t guard_flags;
    PyObject *str_range;
    PyObject *str_ord;
    PyObject *str_abs;
    PyObject *str_sqrt;
    PyObject *orig_ord;
    PyObject *orig_abs;
    PyObject *orig_sqrt;
    int n_args;
    StencilArgSpec args[STENCIL_MAX_ARGS];
    Py_ssize_t ret_pc;
    unsigned long long hits;
} StencilOwner;

static void stencil_owner_dealloc(StencilOwner *self) {
    if (self->code_mem) {
        VirtualFree(self->code_mem, 0, MEM_RELEASE);
        self->code_mem = NULL;
    }
    Py_XDECREF(self->code_ref);
    Py_XDECREF(self->str_range);
    Py_XDECREF(self->str_ord);
    Py_XDECREF(self->str_abs);
    Py_XDECREF(self->str_sqrt);
    Py_XDECREF(self->orig_ord);
    Py_XDECREF(self->orig_abs);
    Py_XDECREF(self->orig_sqrt);
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyTypeObject StencilOwner_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir.Tier0StencilOwner",
    .tp_basicsize = sizeof(StencilOwner),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_dealloc = (destructor)stencil_owner_dealloc,
};

static int stencil_guards_ok(StencilOwner *self, _PyInterpreterFrame *frame) {
    if (self->guard_flags == 0) return 1;
    PyObject *g = frame->f_globals;
    PyObject *b = frame->f_builtins;
    if (!g || !b || !PyDict_CheckExact(g) || !PyDict_CheckExact(b)) return 0;
    if (self->guard_flags & ST_GUARD_RANGE) {
        if (PyDict_GetItemWithError(g, self->str_range) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_range) != (PyObject *)&PyRange_Type) return 0;
    }
    if (self->guard_flags & ST_GUARD_ORD) {
        if (PyDict_GetItemWithError(g, self->str_ord) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_ord) != self->orig_ord) return 0;
    }
    if (self->guard_flags & ST_GUARD_ABS) {
        if (PyDict_GetItemWithError(g, self->str_abs) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_abs) != self->orig_abs) return 0;
    }
    if (self->guard_flags & ST_GUARD_SQRT) {
        if (PyDict_GetItemWithError(g, self->str_sqrt) != self->orig_sqrt) return 0;
    }
    return 1;
}

typedef int64_t (*StencilTrampolineFn)(void *entry_pc, int64_t *slots, uintptr_t *breaker);

static int stencil_dispatch(PyThreadState *thread, _PyInterpreterFrame *frame, int event,
                            PyObject *object, PyObject **result) {
    if (event != Py_RP_START) return Py_RP_DECLINE;
    StencilOwner *self = (StencilOwner *)object;
    PyCodeObject *code = _PyFrame_GetCode(frame);
    if (!self->code_ref || PyWeakref_GET_OBJECT(self->code_ref) != (PyObject *)code)
        return Py_RP_DECLINE;
    if (thread->current_frame != frame || !tier0_unobserved(thread, code) ||
        !stencil_guards_ok(self, frame))
        return Py_RP_DECLINE;

    int64_t slots[STENCIL_MAX_SLOTS];
    for (int i = 0; i < self->n_args; i++) {
        _PyStackRef ref = frame->localsplus[self->args[i].py_slot];
        if (PyStackRef_IsNull(ref)) return Py_RP_DECLINE;
        PyObject *obj = PyStackRef_AsPyObjectBorrow(ref);
        uint8_t st = self->args[i].st_slot;
        uint8_t kind = self->args[i].kind;
        if (kind == ST_ARG_I64) {
            if (!PyLong_CheckExact(obj)) return Py_RP_DECLINE;
            int ovf = 0;
            long long v = PyLong_AsLongLongAndOverflow(obj, &ovf);
            if (ovf) return Py_RP_DECLINE;
            slots[st] = (int64_t)v;
        }
        else if (kind == ST_ARG_F64) {
            double dv;
            if (!tier0_as_double(obj, &dv)) return Py_RP_DECLINE;
            memcpy(&slots[st], &dv, 8);
        }
        else if (kind == ST_ARG_ASCII_STR) {
            if (!PyUnicode_CheckExact(obj) || !PyUnicode_IS_COMPACT_ASCII(obj))
                return Py_RP_DECLINE;
            slots[st]     = (int64_t)(uintptr_t)PyUnicode_1BYTE_DATA(obj);
            slots[st + 1] = 0;
            slots[st + 2] = (int64_t)PyUnicode_GET_LENGTH(obj);
        }
        else {
            return Py_RP_DECLINE;
        }
    }

    int64_t tag = ((StencilTrampolineFn)self->code_mem)(self->entry_pc, slots, &thread->eval_breaker);
    if (tag == 1) {
        *result = PyLong_FromLongLong((long long)slots[0]);
    }
    else if (tag == 2) {
        double dv;
        memcpy(&dv, &slots[0], 8);
        *result = PyFloat_FromDouble(dv);
    }
    else if (tag == 3) {
        *result = Py_NewRef(Py_None);
    }
    else {
        return Py_RP_DECLINE;
    }
    if (!*result) {
        PyErr_Clear();
        return Py_RP_DECLINE;
    }
    self->hits++;
    frame->instr_ptr = _PyCode_CODE(code) + self->ret_pc / 2;
    return Py_RP_RETURN;
}

static int stencil_is_terminator(int st_id) {
    return st_id == ST_RET_I64 || st_id == ST_RET_F64 ||
           st_id == ST_RET_NONE || st_id == ST_DEOPT || st_id == ST_JMP;
}

static PyObject *install_stencil(PyObject *module, PyObject *args) {
    PyObject *function, *arg_specs_obj, *instrs_obj, *sqrt_obj;
    int n_slots;
    unsigned int guard_flags;
    Py_ssize_t ret_pc;
    if (!PyArg_ParseTuple(args, "OOiOInO:install_stencil",
                          &function, &arg_specs_obj, &n_slots, &instrs_obj,
                          &guard_flags, &ret_pc, &sqrt_obj))
        return NULL;
    if (!PyFunction_Check(function)) {
        PyErr_SetString(PyExc_TypeError, "function required");
        return NULL;
    }
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(function);
    if (!code || (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR))) {
        PyErr_SetString(PyExc_ValueError, "ordinary function required");
        return NULL;
    }
    if (n_slots <= 0 || n_slots > STENCIL_MAX_SLOTS) {
        PyErr_SetString(PyExc_ValueError, "invalid stencil slot count");
        return NULL;
    }
    if (PyType_Ready(&StencilOwner_Type) < 0) return NULL;

    PyObject *arg_seq = PySequence_Fast(arg_specs_obj, "arg_specs must be a sequence");
    if (!arg_seq) return NULL;
    Py_ssize_t n_args = PySequence_Fast_GET_SIZE(arg_seq);
    if (n_args < 0 || n_args > STENCIL_MAX_ARGS) {
        Py_DECREF(arg_seq);
        PyErr_SetString(PyExc_ValueError, "too many stencil args");
        return NULL;
    }
    StencilArgSpec parsed_args[STENCIL_MAX_ARGS];
    for (Py_ssize_t i = 0; i < n_args; i++) {
        PyObject *item = PySequence_Fast_GET_ITEM(arg_seq, i);
        int py_slot, kind, st_slot;
        if (!PyArg_ParseTuple(item, "iii", &py_slot, &kind, &st_slot) ||
            py_slot < 0 || py_slot >= code->co_nlocals ||
            st_slot < 0 || st_slot >= n_slots ||
            (kind == ST_ARG_ASCII_STR && st_slot + 2 >= n_slots)) {
            Py_DECREF(arg_seq);
            if (!PyErr_Occurred())
                PyErr_SetString(PyExc_ValueError, "invalid stencil arg spec");
            return NULL;
        }
        parsed_args[i].py_slot = (uint8_t)py_slot;
        parsed_args[i].kind = (uint8_t)kind;
        parsed_args[i].st_slot = (uint8_t)st_slot;
    }
    Py_DECREF(arg_seq);

    PyObject *inst_seq = PySequence_Fast(instrs_obj, "instrs must be a sequence");
    if (!inst_seq) return NULL;
    Py_ssize_t n_insts = PySequence_Fast_GET_SIZE(inst_seq);
    if (n_insts <= 0 || n_insts > STENCIL_MAX_INSTS) {
        Py_DECREF(inst_seq);
        PyErr_SetString(PyExc_ValueError, "invalid stencil instruction count");
        return NULL;
    }

    typedef struct {
        int st_id;
        int off_a, off_b, off_d;
        unsigned long long imm64;
        int target;
    } ParsedInst;

    ParsedInst *insts = (ParsedInst *)PyMem_Malloc((size_t)n_insts * sizeof(ParsedInst));
    size_t *offsets = (size_t *)PyMem_Malloc((size_t)(n_insts + 1) * sizeof(size_t));
    if (!insts || !offsets) {
        PyMem_Free(insts);
        PyMem_Free(offsets);
        Py_DECREF(inst_seq);
        return PyErr_NoMemory();
    }

    int max_off = (n_slots - 1) * 8;
    size_t code_start = (sizeof(STENCIL_TRAMPOLINE_CODE) + 15) & ~(size_t)15;
    size_t cur = code_start;

    for (Py_ssize_t i = 0; i < n_insts; i++) {
        PyObject *item = PySequence_Fast_GET_ITEM(inst_seq, i);
        int st_id, off_a, off_b, off_d, target;
        unsigned long long imm64;
        if (!PyArg_ParseTuple(item, "iiiiKi", &st_id, &off_a, &off_b, &off_d, &imm64, &target)) {
            goto fail_parse;
        }
        if (st_id < 0 || st_id >= STENCIL_COUNT) {
            PyErr_SetString(PyExc_ValueError, "invalid stencil id");
            goto fail_parse;
        }
        const StencilDesc *desc = &STENCIL_DESCS[st_id];
        if ((desc->off_a0 >= 0 && (off_a < 0 || off_a > max_off || (off_a & 7))) ||
            (desc->off_a8_0 >= 0 && (off_a < 0 || off_a + 8 > max_off || (off_a & 7))) ||
            (desc->off_b0 >= 0 && (off_b < 0 || off_b > max_off || (off_b & 7))) ||
            (desc->off_d0 >= 0 && (off_d < 0 || off_d > max_off || (off_d & 7))) ||
            (desc->rel_branch >= 0 && (target < 0 || target >= n_insts))) {
            PyErr_SetString(PyExc_ValueError, "stencil operand out of bounds");
            goto fail_parse;
        }
        insts[i].st_id = st_id;
        insts[i].off_a = off_a;
        insts[i].off_b = off_b;
        insts[i].off_d = off_d;
        insts[i].imm64 = imm64;
        insts[i].target = target;
        offsets[i] = cur;
        cur += desc->code_len;
    }
    offsets[n_insts] = cur;
    if (!stencil_is_terminator(insts[n_insts - 1].st_id)) {
        PyErr_SetString(PyExc_ValueError, "stencil program must end with a terminator");
        goto fail_parse;
    }
    Py_DECREF(inst_seq);
    inst_seq = NULL;

    size_t total_size = cur;
    unsigned char *mem = (unsigned char *)VirtualAlloc(NULL, total_size,
                                                       MEM_COMMIT | MEM_RESERVE,
                                                       PAGE_READWRITE);
    if (!mem) {
        PyMem_Free(insts);
        PyMem_Free(offsets);
        return PyErr_SetFromWindowsErr(0);
    }

    /* Copy trampoline at offset 0 and fill alignment gap with INT3. */
    memcpy(mem, STENCIL_TRAMPOLINE_CODE, sizeof(STENCIL_TRAMPOLINE_CODE));
    if (code_start > sizeof(STENCIL_TRAMPOLINE_CODE)) {
        memset(mem + sizeof(STENCIL_TRAMPOLINE_CODE), 0xCC,
               code_start - sizeof(STENCIL_TRAMPOLINE_CODE));
    }

    /* Copy and patch all stencils in a single linear pass! */
    for (Py_ssize_t i = 0; i < n_insts; i++) {
        const ParsedInst *pi = &insts[i];
        const StencilDesc *desc = &STENCIL_DESCS[pi->st_id];
        unsigned char *dst = mem + offsets[i];
        memcpy(dst, STENCIL_CODE_BLOB + desc->code_off, desc->code_len);
        if (desc->off_a0 >= 0) {
            int32_t v = (int32_t)pi->off_a;
            memcpy(dst + desc->off_a0, &v, 4);
        }
        if (desc->off_a1 >= 0) {
            int32_t v = (int32_t)pi->off_a;
            memcpy(dst + desc->off_a1, &v, 4);
        }
        if (desc->off_a8_0 >= 0) {
            int32_t v = (int32_t)(pi->off_a + 8);
            memcpy(dst + desc->off_a8_0, &v, 4);
        }
        if (desc->off_a8_1 >= 0) {
            int32_t v = (int32_t)(pi->off_a + 8);
            memcpy(dst + desc->off_a8_1, &v, 4);
        }
        if (desc->off_b0 >= 0) {
            int32_t v = (int32_t)pi->off_b;
            memcpy(dst + desc->off_b0, &v, 4);
        }
        if (desc->off_b1 >= 0) {
            int32_t v = (int32_t)pi->off_b;
            memcpy(dst + desc->off_b1, &v, 4);
        }
        if (desc->off_d0 >= 0) {
            int32_t v = (int32_t)pi->off_d;
            memcpy(dst + desc->off_d0, &v, 4);
        }
        if (desc->off_d1 >= 0) {
            int32_t v = (int32_t)pi->off_d;
            memcpy(dst + desc->off_d1, &v, 4);
        }
        if (desc->off_imm >= 0) {
            uint64_t v = (pi->st_id == ST_POLL_BREAKER)
                ? (uint64_t)_PY_EVAL_EVENTS_MASK
                : (uint64_t)pi->imm64;
            memcpy(dst + desc->off_imm, &v, 8);
        }
        if (desc->rel_next >= 0) {
            intptr_t from = (intptr_t)(offsets[i] + (size_t)desc->rel_next + 4);
            int32_t rel = (int32_t)((intptr_t)offsets[i + 1] - from);
            memcpy(dst + desc->rel_next, &rel, 4);
        }
        if (desc->rel_branch >= 0) {
            intptr_t from = (intptr_t)(offsets[i] + (size_t)desc->rel_branch + 4);
            int32_t rel = (int32_t)((intptr_t)offsets[pi->target] - from);
            memcpy(dst + desc->rel_branch, &rel, 4);
        }
    }
    PyMem_Free(insts);
    PyMem_Free(offsets);

    DWORD old_prot = 0;
    if (!VirtualProtect(mem, total_size, PAGE_EXECUTE_READ, &old_prot) ||
        !FlushInstructionCache(GetCurrentProcess(), mem, total_size)) {
        VirtualFree(mem, 0, MEM_RELEASE);
        return PyErr_SetFromWindowsErr(0);
    }

    PyObject *builtins = PyEval_GetBuiltins();
    StencilOwner *self = PyObject_New(StencilOwner, &StencilOwner_Type);
    if (!self) {
        VirtualFree(mem, 0, MEM_RELEASE);
        return NULL;
    }
    self->code_ref = PyWeakref_NewRef((PyObject *)code, NULL);
    self->code_mem = mem;
    self->entry_pc = mem + code_start;
    self->code_size = total_size;
    self->guard_flags = guard_flags;
    self->str_range = (guard_flags & ST_GUARD_RANGE) ? PyUnicode_InternFromString("range") : NULL;
    self->str_ord   = (guard_flags & ST_GUARD_ORD)   ? PyUnicode_InternFromString("ord") : NULL;
    self->str_abs   = (guard_flags & ST_GUARD_ABS)   ? PyUnicode_InternFromString("abs") : NULL;
    self->str_sqrt  = (guard_flags & ST_GUARD_SQRT)  ? PyUnicode_InternFromString("sqrt") : NULL;
    self->orig_ord  = (guard_flags & ST_GUARD_ORD) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "ord")) : NULL;
    self->orig_abs  = (guard_flags & ST_GUARD_ABS) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "abs")) : NULL;
    self->orig_sqrt = (guard_flags & ST_GUARD_SQRT) && sqrt_obj != Py_None ? Py_NewRef(sqrt_obj) : NULL;
    self->n_args = (int)n_args;
    for (int i = 0; i < (int)n_args; i++) self->args[i] = parsed_args[i];
    self->ret_pc = ret_pc;
    self->hits = 0;

    if (!self->code_ref ||
        ((guard_flags & ST_GUARD_RANGE) && !self->str_range) ||
        ((guard_flags & ST_GUARD_ORD) && (!self->str_ord || !self->orig_ord)) ||
        ((guard_flags & ST_GUARD_ABS) && (!self->str_abs || !self->orig_abs)) ||
        ((guard_flags & ST_GUARD_SQRT) && (!self->str_sqrt || !self->orig_sqrt))) {
        Py_DECREF(self);
        if (!PyErr_Occurred())
            PyErr_SetString(PyExc_RuntimeError, "stencil guard initialization failed");
        return NULL;
    }

    HMODULE library = loaded_python();
    typedef PyObject *(*SetNative)(PyObject *, PyCodeObject *, Py_RPNativeEntry, PyObject *);
    SetNative set_native = library
        ? (SetNative)GetProcAddress(library, "PyUnstable_RPFunction_SetNative") : NULL;
    PyObject *handle = set_native
        ? set_native(function, code, stencil_dispatch, (PyObject *)self)
        : PyUnstable_RPCode_SetNative(code, stencil_dispatch, (PyObject *)self, Py_RP_START);
    Py_DECREF(self);
    return handle;

fail_parse:
    PyMem_Free(insts);
    PyMem_Free(offsets);
    Py_XDECREF(inst_seq);
    return NULL;
}
