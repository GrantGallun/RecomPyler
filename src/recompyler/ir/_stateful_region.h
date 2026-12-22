#include <opcode.h>

/* Transactional state for a numeric method inlined into a range loop.
   Installed metadata contains names, immutable constants and weak references. All addresses
   below are resolved afresh under the GIL for one guarded invocation. */
static int state_float_binding(PyObject *fn) {
    PyObject *g = PyFunction_GET_GLOBALS(fn), *b = ((PyFunctionObject *)fn)->func_builtins;
    return PyDict_CheckExact(g) && PyDict_CheckExact(b) &&
           DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) && DK_IS_UNICODE(((PyDictObject *)b)->ma_keys) &&
           !PyDict_GetItemString(g, "float") && PyDict_GetItemString(b, "float") == (PyObject *)&PyFloat_Type;
}

/* A class constant must still be unshadowed. Only exact scalar types
   pass the caller's checks, so no descriptor participates in the read. */
static PyObject *state_constant(PyObject *obj, PyObject *name) {
    PyTypeObject *tp = Py_TYPE(obj);
    if (tp->tp_flags & Py_TPFLAGS_INLINE_VALUES) {
        PyDictValues *v = _PyObject_InlineValues(obj);
        PyDictKeysObject *keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
        if (!v->valid || !keys || keys->dk_kind != DICT_KEYS_SPLIT) return NULL;
        int index = rc_st_split_index(keys, name);
        if (index != -1 && (index < 0 || index >= v->capacity || v->values[index])) return NULL;
    } else if (tp->tp_dictoffset) return NULL;
    return _PyType_Lookup(tp, name);
}

static int state_run(PyThreadState *ts, _PyInterpreterFrame *f, ListCompOwner *owner,
                     ListCompLoopEntry *lp, _PyRangeIterObject *r, int64_t *slots) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    PyObject *name, *fnref, *coderef, *fields, *outputs;
    int edge, receiver, cast;
    if (!PyArg_ParseTuple(lp->state, "iiOOOOOi", &edge, &receiver, &name, &fnref, &coderef,
                          &fields, &outputs, &cast)) return Py_RP_ERROR;
    if (receiver < 0 || receiver >= co->co_nlocals || !PyUnicode_CheckExact(name) ||
        !PyWeakref_CheckRef(fnref) || !PyWeakref_CheckRef(coderef) ||
        !PyTuple_CheckExact(fields) || PyTuple_GET_SIZE(fields) > 16 ||
        !PyTuple_CheckExact(outputs) || PyTuple_GET_SIZE(outputs) > STENCIL_MAX_ARGS ||
        PyStackRef_IsNull(f->localsplus[receiver]) || f->frame_obj || ts->py_recursion_remaining < 8 ||
        f->stackpointer != _PyFrame_Stackbase(f)+1 || !tier0_unobserved(ts, co))
        return Py_RP_DECLINE;
    PyObject *obj = PyStackRef_AsPyObjectBorrow(f->localsplus[receiver]);
    PyTypeObject *tp = Py_TYPE(obj);
    PyObject *fn = PyWeakref_GET_OBJECT(fnref), *body = PyWeakref_GET_OBJECT(coderef);
    if (!(tp->tp_flags & Py_TPFLAGS_HEAPTYPE) || tp->tp_getattro != PyObject_GenericGetAttr ||
        tp->tp_setattro != PyObject_GenericSetAttr || !PyFunction_Check(fn) ||
        PyFunction_GET_CODE(fn) != body || !tier0_unobserved(ts, (PyCodeObject *)body) ||
        (cast && !state_float_binding(fn))) return Py_RP_DECLINE;
    if (!record_plain_type(tp)) return Py_RP_DECLINE;
    if (!rc_st_self_method(obj, name, fn)) return Py_RP_DECLINE;
    if (!record_unwatched(obj)) return Py_RP_DECLINE;

    Py_buffer view = {0};
    void *shadow = NULL;
    PyObject **dest[16], **locations[16];
    int source[16], small_only[16], writes = 0;
    int locals[STENCIL_MAX_ARGS], dirty[STENCIL_MAX_ARGS], committed[STENCIL_MAX_ARGS];
    PyObject *boxed[16 + STENCIL_MAX_ARGS + 1] = {0};
    int count = 0, action = Py_RP_DECLINE;
    for (Py_ssize_t j = 0; j < PyTuple_GET_SIZE(fields); ++j) {
        PyObject *field;
        int kind, slot, write;
        if (!PyArg_ParseTuple(PyTuple_GET_ITEM(fields, j), "Oiii", &field, &kind, &slot, &write) ||
            !PyUnicode_CheckExact(field) || slot < 5 || slot >= STENCIL_MAX_SLOTS) goto done;
        PyObject **address = record_at(obj, rc_st_ref_offset(tp, field));
        /* Two names can refer to the same inherited slot. */
        for (int k = 0; address && k < j; ++k) if (locations[k] == address) goto done;
        locations[j] = address;
        PyObject *value = address ? *address : state_constant(obj, field);
        if (!value) goto done;
        if (write) {
            if (!address || kind != ST_ARG_I64) goto done;
            small_only[writes] = write == 2;
            dest[writes] = address;
            source[writes++] = slot;
        }
        if (kind == ST_ARG_I64) {
            if (!rc_st_unbox_i64(value, slots + slot)) goto done;
        } else if (kind == ST_ARG_F64) {
            if (!PyFloat_CheckExact(value) || !isfinite(PyFloat_AS_DOUBLE(value))) goto done;
            double scalar = PyFloat_AS_DOUBLE(value);
            memcpy(slots + slot, &scalar, 8);
        } else if (kind == 3) {
            if (!PyBool_Check(value)) goto done;
            slots[slot] = value == Py_True;
        } else if (kind == 4) {
            char fmt;
            Py_ssize_t n;
            if (!address || shadow || slot+1 >= STENCIL_MAX_SLOTS || !tier0_owns_storage(value) ||
                !tier0_get_1d_buf(value, &view, 1, &fmt, &n)) goto done;
            if (fmt != 'd' || n <= 0 || n > 65536 || view.len != n * 8) goto done;
            shadow = PyMem_Malloc(n * 8);
            if (!shadow) goto done;
            memcpy(shadow, view.buf, n * 8);
            for (Py_ssize_t k = 0; k < n; ++k) if (!isfinite(((double *)shadow)[k])) goto done;
            slots[slot] = (int64_t)(uintptr_t)shadow;
            slots[slot+1] = n;
        } else goto done;
    }
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(outputs); ++i) {
        if (!PyArg_ParseTuple(PyTuple_GET_ITEM(outputs, i), "ii", locals+i, dirty+i) ||
            dirty[i] < 5 || dirty[i] >= STENCIL_MAX_SLOTS) goto done;
        int py = locals[i];
        if (py < 0 || py >= co->co_nlocals || py == receiver || py == lp->index_local) goto done;
        int found = 0;
        for (int j = 0; j < lp->n_extra; ++j) if (lp->extra[j].py_slot == py) ++found;
        if (found != 1) goto done;
    }
    if (((StencilTrampolineFn)lp->code_mem)(lp->entry_pc, slots, &ts->eval_breaker) != 3)
        goto done;

    /* Allocate everything before the first visible write. All replaced
       values are exact scalars, so decrefs cannot call user code. */
    for (int j = 0; j < writes; ++j) {
        /* An assignment from an alias may have to retain the very same
           integer object. Only rebox those stores in CPython's small cache. */
        int64_t v = slots[source[j]];
        if (small_only[j] && (v < -5 || v > 256)) goto done;
        boxed[count] = PyLong_FromLongLong(v);
        if (!boxed[count]) goto done;
        ++count;
    }
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(outputs); ++i) {
        if (!slots[dirty[i]]) continue;  /* Untouched conditional accumulator. */
        int py = locals[i];
        committed[count-writes] = py;
        for (int j = 0; j < lp->n_extra; ++j) {
            StencilArgSpec *arg = lp->extra + j;
            if (arg->py_slot != py) continue;
            int64_t word = slots[arg->st_slot];
            double dv;
            memcpy(&dv, &word, 8);
            boxed[count] = arg->kind == ST_ARG_I64 ? PyLong_FromLongLong(word) : PyFloat_FromDouble(dv);
            if (!boxed[count]) goto done;
            ++count;
        }
    }
    PyObject *last = PyLong_FromLongLong(slots[2] - r->step);
    if (!last) goto done;
    if (shadow) memcpy(view.buf, shadow, view.len);
    for (int j = 0; j < writes; ++j) Py_SETREF(*dest[j], boxed[j]);
    for (int j = writes; j < count; ++j) {
        int py = committed[j-writes];
        PyStackRef_XCLOSE(f->localsplus[py]);
        f->localsplus[py] = PyStackRef_FromPyObjectSteal(boxed[j]);
    }
    count = 0;
    PyStackRef_XCLOSE(f->localsplus[lp->index_local]);
    f->localsplus[lp->index_local] = PyStackRef_FromPyObjectSteal(last);
    owner->steps += r->len;
    r->len = 0;
    f->instr_ptr = _PyCode_CODE(co) + (lp->exit_pc + 2) / 2;
    ++owner->hits;
    ++g_rc_native_entries;
    ++g_rc_native_completions;
    action = Py_RP_CONTINUE;
done:
    while (count) Py_DECREF(boxed[--count]);
    PyMem_Free(shadow);
    if (view.obj) PyBuffer_Release(&view);
    if (PyErr_Occurred()) PyErr_Clear();
    if (action == Py_RP_DECLINE) lp->retired = 1;
    return action;
}

/* A scalar tail can fail after a successful loop. Only exact numbers
   participate, so a miss can restart at the first tail instruction. */
static PyObject *state_tail(PyObject *value, PyObject *bound, int cast, PyObject *ops) {
    if (!PyFloat_CheckExact(value) && !PyLong_CheckExact(value)) return NULL;
    PyObject *acc = cast ? PyNumber_Float(value) : Py_NewRef(value);
    for (Py_ssize_t i = 0; acc && i < PyTuple_GET_SIZE(ops); ++i) {
        PyObject *rhs, *next = NULL;
        int op;
        if (!PyArg_ParseTuple(PyTuple_GET_ITEM(ops, i), "iO", &op, &rhs)) goto stop;
        if (rhs == Py_None) rhs = bound;
        if (!PyLong_CheckExact(rhs) && !PyFloat_CheckExact(rhs)) goto stop;
        switch (op) {
            case NB_ADD: next = PyNumber_Add(acc, rhs); break;
            case NB_SUBTRACT: next = PyNumber_Subtract(acc, rhs); break;
            case NB_MULTIPLY: next = PyNumber_Multiply(acc, rhs); break;
            case NB_TRUE_DIVIDE: next = PyNumber_TrueDivide(acc, rhs); break;
        }
        Py_SETREF(acc, next);
    }
    return acc;
stop:
    Py_XDECREF(acc);
    return NULL;
}

/* Call the live constructor once. Keep the actual receiver, accumulator
   and range iterator on the frame so each subsequent miss can resume at
   its own boundary without rerunning user code. */
static int state_start(PyThreadState *ts, _PyInterpreterFrame *f, ListCompOwner *owner,
                       ListCompLoopEntry *lp, PyObject **result) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    PyObject *name, *arg, *seed, *ops;
    int call, store, receiver, total, limit, range, header, cast;
    if (lp->retired || f->frame_obj || f->stackpointer != _PyFrame_Stackbase(f) ||
        ts->py_recursion_remaining < 12 || !tier0_unobserved(ts, co)) return Py_RP_DECLINE;
    if (!PyArg_ParseTuple(lp->entry, "UOiiiOiiiiiO", &name, &arg, &call, &store, &receiver,
                          &seed, &total, &limit, &range, &header, &cast, &ops)) return Py_RP_ERROR;
    if (receiver < 0 || receiver >= co->co_nlocals || total < 0 || total >= co->co_nlocals ||
        limit < 0 || limit >= co->co_nlocals || total == receiver || !PyTuple_CheckExact(ops) ||
        !PyStackRef_IsNull(f->localsplus[receiver]) || !PyStackRef_IsNull(f->localsplus[total]) ||
        PyStackRef_IsNull(f->localsplus[limit]) || call < 0 || call >= store || store >= range ||
        range >= header || header >= lp->exit_pc || lp->exit_pc+4 >= 2*Py_SIZE(co) ||
        !PyDict_CheckExact(f->f_globals) || !DK_IS_UNICODE(((PyDictObject *)f->f_globals)->ma_keys))
        return Py_RP_DECLINE;
    PyObject *bound = PyStackRef_AsPyObjectBorrow(f->localsplus[limit]);
    int64_t n;
    if (!rc_st_unbox_i64(bound, &n) || n < 16 || n > LONG_MAX) return Py_RP_DECLINE;
    int64_t slots[STENCIL_MAX_SLOTS + 4] = {0};
    slots[ST_SLOT_OSR_ID] = -1;
    slots[1] = n;
    slots[3] = 1;
    for (int j = 0; j < lp->n_extra; ++j) {
        StencilArgSpec *spec = lp->extra+j;
        if (spec->py_slot != total) {
            if (!PyStackRef_IsNull(f->localsplus[spec->py_slot])) return Py_RP_DECLINE;
        } else if (spec->kind == ST_ARG_I64) {
            if (!rc_st_unbox_i64(seed, slots+spec->st_slot)) return Py_RP_DECLINE;
        } else {
            if (!PyFloat_CheckExact(seed)) return Py_RP_DECLINE;
            double x = PyFloat_AS_DOUBLE(seed);
            memcpy(slots+spec->st_slot, &x, 8);
        }
    }
    PyObject *cls = PyDict_GetItem(f->f_globals, name);
    if (!cls || !Py_IS_TYPE(cls, &PyType_Type)) return Py_RP_DECLINE;
    _Py_CODEUNIT *base = _PyCode_CODE(co);
    f->instr_ptr = base+call/2;
    Py_INCREF(cls);
    PyObject *obj = PyObject_CallOneArg(cls, arg);
    Py_DECREF(cls);
    if (!obj) return Py_RP_ERROR;
    if (f->frame_obj || !tier0_unobserved(ts, co)) {
        *f->stackpointer++ = PyStackRef_FromPyObjectSteal(obj);
        f->instr_ptr = base+store/2;
        return Py_RP_CONTINUE;
    }
    f->localsplus[receiver] = PyStackRef_FromPyObjectSteal(obj);
    f->localsplus[total] = PyStackRef_FromPyObjectNew(seed);
    f->instr_ptr = base+range/2;
    PyObject *g = f->f_globals, *b = f->f_builtins;
    if (!PyDict_CheckExact(b) || !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) ||
        !DK_IS_UNICODE(((PyDictObject *)b)->ma_keys) || PyDict_GetItemString(g, "range") ||
        PyDict_GetItemString(b, "range") != (PyObject *)&PyRange_Type) return Py_RP_CONTINUE;
    PyObject *seq = PyObject_CallOneArg((PyObject *)&PyRange_Type, bound);
    if (!seq) return Py_RP_ERROR;
    PyObject *iter = PyObject_GetIter(seq);
    Py_DECREF(seq);
    if (!iter) return Py_RP_ERROR;
    *f->stackpointer++ = PyStackRef_FromPyObjectSteal(iter);
    f->instr_ptr = base+header/2;
    if (!Py_IS_TYPE(iter, &PyRangeIter_Type)) return Py_RP_CONTINUE;
    int action = state_run(ts, f, owner, lp, (_PyRangeIterObject *)iter, slots);
    if (action == Py_RP_ERROR) return action;
    if (action != Py_RP_CONTINUE) return Py_RP_CONTINUE;
    _PyStackRef done = *--f->stackpointer;
    PyStackRef_CLOSE(done);
    f->instr_ptr = base+(lp->exit_pc+4)/2;
    if (cast && (PyDict_GetItemString(g, "float") ||
                 PyDict_GetItemString(b, "float") != (PyObject *)&PyFloat_Type)) return Py_RP_CONTINUE;
    *result = state_tail(PyStackRef_AsPyObjectBorrow(f->localsplus[total]), bound, cast, ops);
    if (!*result) {
        if (PyErr_Occurred()) PyErr_Clear();
        return Py_RP_CONTINUE;
    }
    f->instr_ptr = base+Py_SIZE(co)-1;
    ++owner->whole_hits;
    return Py_RP_RETURN;
}
