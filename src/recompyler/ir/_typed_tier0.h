/* Tier-0 zero-LLVM pre-compiled native kernels for cold Run #1 acceleration.
   Compiled with MSVC /O2 /fp:precise; #pragma fp_contract(off) guarantees
   bit-identical IEEE 754 results with CPython 3.14 (zero FMA contraction). */

#ifdef _MSC_VER
#pragma fp_contract(off)
#endif

enum {
    TIER0_SUM_INT    = 1, /* s = 0;   for i in range(len(a)): s += a[i]; return s */
    TIER0_SUM_FLOAT  = 2, /* s = 0.0; for i in range(len(a)): s += a[i]; return s */
    TIER0_DOT_FLOAT  = 3, /* s = 0.0; for i in range(len(a)): s += a[i] * b[i]; return s */
    TIER0_SAXPY_D    = 4, /* for i in range(len(x)): y[i] = alpha * x[i] + y[i] */
    TIER0_ELEM_ADD_D = 5, /* for i in range(len(x)): z[i] = x[i] + y[i] */
    TIER0_ELEM_SUB_D = 6, /* for i in range(len(x)): z[i] = x[i] - y[i] */
    TIER0_ELEM_MUL_D = 7, /* for i in range(len(x)): z[i] = x[i] * y[i] */
};

typedef struct {
    PyObject_HEAD
    PyObject *code_ref;
    PyObject *orig_len;
    PyObject *str_len;
    PyObject *str_range;
    int kind;
    int arg_slots[3]; /* slot indices of (a), (a,b), (alpha,x,y), or (x,y,z) */
    int ret_none;     /* 1 if function returns None, 0 if returns value */
    Py_ssize_t ret_pc;
    unsigned long long hits;
} Tier0Owner;

static void tier0_dealloc(Tier0Owner *self) {
    Py_XDECREF(self->code_ref);
    Py_XDECREF(self->orig_len);
    Py_XDECREF(self->str_len);
    Py_XDECREF(self->str_range);
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *tier0_hit_count(Tier0Owner *self, void *closure) {
    return PyLong_FromUnsignedLongLong(self->hits);
}

static PyGetSetDef tier0_getset[] = {
    {"hits", (getter)tier0_hit_count, NULL, NULL, NULL},
    {NULL}
};

static PyTypeObject Tier0Owner_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir.Tier0KernelOwner",
    .tp_basicsize = sizeof(Tier0Owner),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_dealloc = (destructor)tier0_dealloc,
    .tp_getset = tier0_getset,
};

static int tier0_unobserved(PyThreadState *thread, PyCodeObject *code) {
    if (thread->c_tracefunc || thread->c_profilefunc ||
        _PyInterpreterState_GetEvalFrameFunc(thread->interp) != _PyEval_EvalFrameDefault)
        return 0;
    if (_Py_atomic_load_uintptr_relaxed(&thread->eval_breaker) & _PY_EVAL_EVENTS_MASK)
        return 0;
    for (int i = 0; i < _PY_MONITORING_UNGROUPED_EVENTS; i++)
        if (thread->interp->monitors.tools[i]) return 0;
    if (code->_co_monitoring)
        for (int i = 0; i < _PY_MONITORING_LOCAL_EVENTS; i++)
            if (code->_co_monitoring->local_monitors.tools[i]) return 0;
    return 1;
}

static int tier0_builtins_ok(Tier0Owner *self, _PyInterpreterFrame *frame) {
    PyObject *g = frame->f_globals;
    PyObject *b = frame->f_builtins;
    if (!g || !b || !PyDict_CheckExact(g) || !PyDict_CheckExact(b)) return 0;
    if (PyDict_GetItemWithError(g, self->str_len) != NULL || PyErr_Occurred()) return 0;
    if (PyDict_GetItemWithError(g, self->str_range) != NULL || PyErr_Occurred()) return 0;
    if (PyDict_GetItemWithError(b, self->str_len) != self->orig_len) return 0;
    if (PyDict_GetItemWithError(b, self->str_range) != (PyObject *)&PyRange_Type) return 0;
    return 1;
}

/* Only accept buffers whose indexing has ordinary Python scalar semantics.
   Python subclasses may override indexing or run code in __buffer__. NumPy
   scalars have their own precision, overflow and result types. Explicit
   memoryviews of these exporters still have memoryview indexing semantics. */
static int tier0_owns_storage(PyObject *obj) {
    return obj && (PyBytes_CheckExact(obj) || PyByteArray_CheckExact(obj) ||
        (PyType_HasFeature(Py_TYPE(obj), Py_TPFLAGS_IMMUTABLETYPE) &&
         strcmp(Py_TYPE(obj)->tp_name, "array.array") == 0));
}

static int tier0_get_1d_buf(PyObject *obj, Py_buffer *view, int writable, char *fmt_out, Py_ssize_t *n_out) {
    if (!PyMemoryView_Check(obj) && !tier0_owns_storage(obj)) return 0;
    int flags = PyBUF_STRIDES | PyBUF_FORMAT | (writable ? PyBUF_WRITABLE : 0);
    if (PyObject_GetBuffer(obj, view, flags) < 0) {
        PyErr_Clear();
        return 0;
    }
    if (view->ndim != 1 || !view->buf || !view->shape || !view->strides ||
        view->strides[0] != view->itemsize || !view->format) {
        PyBuffer_Release(view);
        return 0;
    }
    const char *f = view->format;
    /* memoryview indexing only supports native single-character formats. */
    if (f[0] == '@') f++;
    char ch = f[0];
    if (!ch || f[1] != '\0' || view->suboffsets != NULL) {
        PyBuffer_Release(view);
        return 0;
    }
    if ((ch == 'd' && view->itemsize == 8) ||
        (ch == 'f' && view->itemsize == 4) ||
        ((ch == 'q' || (ch == 'l' && sizeof(long) == 8)) && view->itemsize == 8) ||
        ((ch == 'i' || (ch == 'l' && sizeof(long) == 4)) && view->itemsize == 4) ||
        (ch == 'B' && view->itemsize == 1)) {
        if (ch == 'l') ch = (sizeof(long) == 8) ? 'q' : 'i';
        *fmt_out = ch;
        *n_out = view->shape[0];
        return 1;
    }
    PyBuffer_Release(view);
    return 0;
}

static int tier0_as_double(PyObject *obj, double *out) {
    if (PyFloat_CheckExact(obj)) {
        *out = PyFloat_AS_DOUBLE(obj);
        return 1;
    }
    if (PyLong_CheckExact(obj)) {
        int ovf = 0;
        long long v = PyLong_AsLongLongAndOverflow(obj, &ovf);
        if (!ovf && v > -(1LL << 53) && v < (1LL << 53)) {
            *out = (double)v;
            return 1;
        }
    }
    return 0;
}

static int tier0_sum_int_dispatch(PyThreadState *thread, PyObject *seq, PyObject **result) {
    if (PyList_CheckExact(seq)) {
        Py_ssize_t n = PyList_GET_SIZE(seq);
        PyObject **items = ((PyListObject *)seq)->ob_item;
        int64_t s = 0;
        const int64_t limit = (1LL << 61);
        for (Py_ssize_t i = 0; i < n; i++) {
            PyObject *it = items[i];
            if (!PyLong_CheckExact(it)) return Py_RP_DECLINE;
            int ovf = 0;
            long long v = PyLong_AsLongLongAndOverflow(it, &ovf);
            if (ovf || v <= -(1LL << 53) || v >= (1LL << 53)) return Py_RP_DECLINE;
            s += v;
            if (s <= -limit || s >= limit) return Py_RP_DECLINE;
        }
        PyObject *out = PyLong_FromLongLong(s);
        if (!out) return Py_RP_ERROR;
        *result = out;
        return Py_RP_RETURN;
    }
    Py_buffer view;
    char fmt = 0;
    Py_ssize_t n = 0;
    if (!tier0_get_1d_buf(seq, &view, 0, &fmt, &n)) return Py_RP_DECLINE;
    int status = Py_RP_DECLINE;
    if (fmt == 'q') {
        const int64_t *p = (const int64_t *)view.buf;
        int64_t s = 0;
        const int64_t lim_x = (1LL << 53), lim_s = (1LL << 61);
        int ok = 1;
        Py_ssize_t i = 0;
        for (; i + 256 <= n; i += 256) {
            if (s <= -lim_s || s >= lim_s) { ok = 0; break; }
            /* A rejected block may contain INT64_MAX repeatedly. Keep the
               speculative accumulation defined until the bounds check. */
            uint64_t acc = 0, bad = 0;
            for (int k = 0; k < 256; k++) {
                int64_t v = p[i + k];
                bad |= (v <= -lim_x) | (v >= lim_x);
                acc += (uint64_t)v;
            }
            if (bad) { ok = 0; break; }
            s += (int64_t)acc;
        }
        for (; ok && i < n; i++) {
            int64_t v = p[i];
            if (v <= -lim_x || v >= lim_x || s <= -lim_s || s >= lim_s) { ok = 0; break; }
            s += v;
        }
        if (ok) {
            PyObject *out = PyLong_FromLongLong(s);
            status = out ? ((*result = out), Py_RP_RETURN) : Py_RP_ERROR;
        }
    }
    else if (fmt == 'i') {
        const int32_t *p = (const int32_t *)view.buf;
        int64_t s = 0;
        for (Py_ssize_t i = 0; i < n; i++) s += (int64_t)p[i];
        PyObject *out = PyLong_FromLongLong(s);
        status = out ? ((*result = out), Py_RP_RETURN) : Py_RP_ERROR;
    }
    else if (fmt == 'B') {
        const uint8_t *p = (const uint8_t *)view.buf;
        int64_t s = 0;
        for (Py_ssize_t i = 0; i < n; i++) s += (int64_t)p[i];
        PyObject *out = PyLong_FromLongLong(s);
        status = out ? ((*result = out), Py_RP_RETURN) : Py_RP_ERROR;
    }
    else if (fmt == 'd') {
        /* Exact Python: s = 0; s += float -> returns int 0 if empty, else float! */
        if (n == 0) {
            *result = PyLong_FromLong(0);
            status = *result ? Py_RP_RETURN : Py_RP_ERROR;
        } else {
            const double *p = (const double *)view.buf;
            double s = 0.0;
            for (Py_ssize_t i = 0; i < n; i++) s += p[i];
            PyObject *out = PyFloat_FromDouble(s);
            status = out ? ((*result = out), Py_RP_RETURN) : Py_RP_ERROR;
        }
    }
    else if (fmt == 'f') {
        if (n == 0) {
            *result = PyLong_FromLong(0);
            status = *result ? Py_RP_RETURN : Py_RP_ERROR;
        } else {
            const float *p = (const float *)view.buf;
            double s = 0.0;
            for (Py_ssize_t i = 0; i < n; i++) s += (double)p[i];
            PyObject *out = PyFloat_FromDouble(s);
            status = out ? ((*result = out), Py_RP_RETURN) : Py_RP_ERROR;
        }
    }
    PyBuffer_Release(&view);
    return status;
}

static int tier0_sum_float_dispatch(PyThreadState *thread, PyObject *seq, PyObject **result) {
    if (PyList_CheckExact(seq)) {
        Py_ssize_t n = PyList_GET_SIZE(seq);
        PyObject **items = ((PyListObject *)seq)->ob_item;
        double s = 0.0;
        for (Py_ssize_t i = 0; i < n; i++) {
            double v;
            if (!tier0_as_double(items[i], &v)) return Py_RP_DECLINE;
            s += v;
        }
        PyObject *out = PyFloat_FromDouble(s);
        if (!out) return Py_RP_ERROR;
        *result = out;
        return Py_RP_RETURN;
    }
    Py_buffer view;
    char fmt = 0;
    Py_ssize_t n = 0;
    if (!tier0_get_1d_buf(seq, &view, 0, &fmt, &n)) return Py_RP_DECLINE;
    double s = 0.0;
    if (fmt == 'd') {
        const double *p = (const double *)view.buf;
        for (Py_ssize_t i = 0; i < n; i++) s += p[i];
    } else if (fmt == 'f') {
        const float *p = (const float *)view.buf;
        for (Py_ssize_t i = 0; i < n; i++) s += (double)p[i];
    } else if (fmt == 'i') {
        const int32_t *p = (const int32_t *)view.buf;
        for (Py_ssize_t i = 0; i < n; i++) s += (double)p[i];
    } else if (fmt == 'B') {
        const uint8_t *p = (const uint8_t *)view.buf;
        for (Py_ssize_t i = 0; i < n; i++) s += (double)p[i];
    } else {
        PyBuffer_Release(&view);
        return Py_RP_DECLINE;
    }
    PyBuffer_Release(&view);
    PyObject *out = PyFloat_FromDouble(s);
    if (!out) return Py_RP_ERROR;
    *result = out;
    return Py_RP_RETURN;
}

static int tier0_dot_float_dispatch(PyThreadState *thread, PyObject *a, PyObject *b, PyObject **result) {
    if (PyList_CheckExact(a) && PyList_CheckExact(b)) {
        Py_ssize_t n = PyList_GET_SIZE(a);
        if (PyList_GET_SIZE(b) < n) return Py_RP_DECLINE;
        PyObject **pa = ((PyListObject *)a)->ob_item;
        PyObject **pb = ((PyListObject *)b)->ob_item;
        double s = 0.0;
        for (Py_ssize_t i = 0; i < n; i++) {
            double va, vb;
            if (!tier0_as_double(pa[i], &va) || !tier0_as_double(pb[i], &vb)) return Py_RP_DECLINE;
            s += va * vb;
        }
        PyObject *out = PyFloat_FromDouble(s);
        if (!out) return Py_RP_ERROR;
        *result = out;
        return Py_RP_RETURN;
    }
    Py_buffer va, vb;
    char fa = 0, fb = 0;
    Py_ssize_t na = 0, nb = 0;
    if (!tier0_get_1d_buf(a, &va, 0, &fa, &na)) return Py_RP_DECLINE;
    if (!tier0_get_1d_buf(b, &vb, 0, &fb, &nb)) {
        PyBuffer_Release(&va);
        return Py_RP_DECLINE;
    }
    int status = Py_RP_DECLINE;
    if (nb >= na && fa == 'd' && fb == 'd') {
        const double *pa = (const double *)va.buf;
        const double *pb = (const double *)vb.buf;
        double s = 0.0;
        for (Py_ssize_t i = 0; i < na; i++) s += pa[i] * pb[i];
        PyObject *out = PyFloat_FromDouble(s);
        status = out ? ((*result = out), Py_RP_RETURN) : Py_RP_ERROR;
    } else if (nb >= na && fa == 'f' && fb == 'f') {
        const float *pa = (const float *)va.buf;
        const float *pb = (const float *)vb.buf;
        double s = 0.0;
        for (Py_ssize_t i = 0; i < na; i++) s += (double)pa[i] * (double)pb[i];
        PyObject *out = PyFloat_FromDouble(s);
        status = out ? ((*result = out), Py_RP_RETURN) : Py_RP_ERROR;
    }
    PyBuffer_Release(&vb);
    PyBuffer_Release(&va);
    return status;
}

static int tier0_saxpy_dispatch(PyThreadState *thread, PyObject *alpha_obj, PyObject *x_obj, PyObject *y_obj,
                                int ret_none, PyObject **result) {
    double alpha;
    if (!tier0_as_double(alpha_obj, &alpha)) return Py_RP_DECLINE;
    Py_buffer vx, vy;
    char fx = 0, fy = 0;
    Py_ssize_t nx = 0, ny = 0;
    if (!tier0_get_1d_buf(x_obj, &vx, 0, &fx, &nx)) return Py_RP_DECLINE;
    if (!tier0_get_1d_buf(y_obj, &vy, 1, &fy, &ny)) {
        PyBuffer_Release(&vx);
        return Py_RP_DECLINE;
    }
    int status = Py_RP_DECLINE;
    if (ny >= nx && fx == 'd' && fy == 'd') {
        const double *px = (const double *)vx.buf;
        double *py = (double *)vy.buf;
        if (px == py || (py + nx <= px) || (px + nx <= py)) {
            if (px != py) {
                const double * __restrict rx = px;
                double * __restrict ry = py;
                for (Py_ssize_t i = 0; i < nx; i++) ry[i] = alpha * rx[i] + ry[i];
            } else {
                for (Py_ssize_t i = 0; i < nx; i++) py[i] = alpha * px[i] + py[i];
            }
            *result = ret_none ? Py_NewRef(Py_None) : Py_NewRef(y_obj);
            status = Py_RP_RETURN;
        }
    }
    PyBuffer_Release(&vy);
    PyBuffer_Release(&vx);
    return status;
}

static int tier0_elem_dispatch(PyThreadState *thread, int kind, PyObject *x_obj, PyObject *y_obj, PyObject *z_obj,
                               int ret_none, PyObject **result) {
    Py_buffer vx, vy, vz;
    char fx = 0, fy = 0, fz = 0;
    Py_ssize_t nx = 0, ny = 0, nz = 0;
    if (!tier0_get_1d_buf(x_obj, &vx, 0, &fx, &nx)) return Py_RP_DECLINE;
    if (!tier0_get_1d_buf(y_obj, &vy, 0, &fy, &ny)) {
        PyBuffer_Release(&vx);
        return Py_RP_DECLINE;
    }
    if (!tier0_get_1d_buf(z_obj, &vz, 1, &fz, &nz)) {
        PyBuffer_Release(&vy);
        PyBuffer_Release(&vx);
        return Py_RP_DECLINE;
    }
    int status = Py_RP_DECLINE;
    if (ny >= nx && nz >= nx && fx == 'd' && fy == 'd' && fz == 'd') {
        const double *px = (const double *)vx.buf;
        const double *py = (const double *)vy.buf;
        double *pz = (double *)vz.buf;
        int disjoint = ((pz + nx <= px || px + nx <= pz) && (pz + nx <= py || py + nx <= pz));
        if (disjoint) {
            const double * __restrict rx = px;
            const double * __restrict ry = py;
            double * __restrict rz = pz;
            if (kind == TIER0_ELEM_ADD_D)      for (Py_ssize_t i = 0; i < nx; i++) rz[i] = rx[i] + ry[i];
            else if (kind == TIER0_ELEM_SUB_D) for (Py_ssize_t i = 0; i < nx; i++) rz[i] = rx[i] - ry[i];
            else                               for (Py_ssize_t i = 0; i < nx; i++) rz[i] = rx[i] * ry[i];
        } else {
            if (kind == TIER0_ELEM_ADD_D)      for (Py_ssize_t i = 0; i < nx; i++) pz[i] = px[i] + py[i];
            else if (kind == TIER0_ELEM_SUB_D) for (Py_ssize_t i = 0; i < nx; i++) pz[i] = px[i] - py[i];
            else                               for (Py_ssize_t i = 0; i < nx; i++) pz[i] = px[i] * py[i];
        }
        *result = ret_none ? Py_NewRef(Py_None) : Py_NewRef(z_obj);
        status = Py_RP_RETURN;
    }
    PyBuffer_Release(&vz);
    PyBuffer_Release(&vy);
    PyBuffer_Release(&vx);
    return status;
}

static int tier0_dispatch(PyThreadState *thread, _PyInterpreterFrame *frame, int event,
                          PyObject *object, PyObject **result) {
    if (event != Py_RP_START) return Py_RP_DECLINE;
    Tier0Owner *self = (Tier0Owner *)object;
    PyCodeObject *code = _PyFrame_GetCode(frame);
    if (!self->code_ref || PyWeakref_GET_OBJECT(self->code_ref) != (PyObject *)code)
        return Py_RP_DECLINE;
    if (thread->current_frame != frame || !tier0_unobserved(thread, code) ||
        !tier0_builtins_ok(self, frame))
        return Py_RP_DECLINE;
    int status = Py_RP_DECLINE;
    if (self->kind == TIER0_SUM_INT || self->kind == TIER0_SUM_FLOAT) {
        _PyStackRef r0 = frame->localsplus[self->arg_slots[0]];
        if (PyStackRef_IsNull(r0)) return Py_RP_DECLINE;
        PyObject *a = PyStackRef_AsPyObjectBorrow(r0);
        status = (self->kind == TIER0_SUM_INT)
            ? tier0_sum_int_dispatch(thread, a, result)
            : tier0_sum_float_dispatch(thread, a, result);
    }
    else if (self->kind == TIER0_DOT_FLOAT) {
        _PyStackRef r0 = frame->localsplus[self->arg_slots[0]];
        _PyStackRef r1 = frame->localsplus[self->arg_slots[1]];
        if (PyStackRef_IsNull(r0) || PyStackRef_IsNull(r1)) return Py_RP_DECLINE;
        status = tier0_dot_float_dispatch(thread, PyStackRef_AsPyObjectBorrow(r0),
                                          PyStackRef_AsPyObjectBorrow(r1), result);
    }
    else if (self->kind == TIER0_SAXPY_D) {
        _PyStackRef r0 = frame->localsplus[self->arg_slots[0]];
        _PyStackRef r1 = frame->localsplus[self->arg_slots[1]];
        _PyStackRef r2 = frame->localsplus[self->arg_slots[2]];
        if (PyStackRef_IsNull(r0) || PyStackRef_IsNull(r1) || PyStackRef_IsNull(r2))
            return Py_RP_DECLINE;
        status = tier0_saxpy_dispatch(thread, PyStackRef_AsPyObjectBorrow(r0),
                                      PyStackRef_AsPyObjectBorrow(r1),
                                      PyStackRef_AsPyObjectBorrow(r2),
                                      self->ret_none, result);
    }
    else if (self->kind >= TIER0_ELEM_ADD_D && self->kind <= TIER0_ELEM_MUL_D) {
        _PyStackRef r0 = frame->localsplus[self->arg_slots[0]];
        _PyStackRef r1 = frame->localsplus[self->arg_slots[1]];
        _PyStackRef r2 = frame->localsplus[self->arg_slots[2]];
        if (PyStackRef_IsNull(r0) || PyStackRef_IsNull(r1) || PyStackRef_IsNull(r2))
            return Py_RP_DECLINE;
        status = tier0_elem_dispatch(thread, self->kind, PyStackRef_AsPyObjectBorrow(r0),
                                     PyStackRef_AsPyObjectBorrow(r1),
                                     PyStackRef_AsPyObjectBorrow(r2),
                                     self->ret_none, result);
    }
    if (status == Py_RP_RETURN) {
        self->hits++;
        frame->instr_ptr = _PyCode_CODE(code) + self->ret_pc / 2;
    }
    return status;
}

static PyObject *install_tier0(PyObject *module, PyObject *args) {
    PyObject *function;
    int kind, s0, s1, s2, ret_none;
    Py_ssize_t ret_pc;
    if (!PyArg_ParseTuple(args, "Oiiiiin:install_tier0", &function, &kind, &s0, &s1, &s2, &ret_none, &ret_pc))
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
    if (PyType_Ready(&Tier0Owner_Type) < 0) return NULL;
    PyObject *builtins = PyEval_GetBuiltins();
    PyObject *orig_len = builtins ? PyDict_GetItemString(builtins, "len") : NULL;
    if (!orig_len) {
        PyErr_SetString(PyExc_RuntimeError, "builtins.len unavailable");
        return NULL;
    }
    Tier0Owner *self = PyObject_New(Tier0Owner, &Tier0Owner_Type);
    if (!self) return NULL;
    self->code_ref = PyWeakref_NewRef((PyObject *)code, NULL);
    self->orig_len = Py_NewRef(orig_len);
    self->str_len = PyUnicode_InternFromString("len");
    self->str_range = PyUnicode_InternFromString("range");
    self->kind = kind;
    self->arg_slots[0] = s0;
    self->arg_slots[1] = s1;
    self->arg_slots[2] = s2;
    self->ret_none = ret_none;
    self->ret_pc = ret_pc;
    self->hits = 0;
    if (!self->code_ref || !self->str_len || !self->str_range) {
        Py_DECREF(self);
        return NULL;
    }
    HMODULE library = loaded_python();
    typedef PyObject *(*SetNative)(PyObject *, PyCodeObject *, Py_RPNativeEntry, PyObject *);
    SetNative set_native = library
        ? (SetNative)GetProcAddress(library, "PyUnstable_RPFunction_SetNative") : NULL;
    PyObject *handle = set_native
        ? set_native(function, code, tier0_dispatch, (PyObject *)self)
        : PyUnstable_RPCode_SetNative(code, tier0_dispatch, (PyObject *)self, Py_RP_START);
    Py_DECREF(self);
    return handle;
}
