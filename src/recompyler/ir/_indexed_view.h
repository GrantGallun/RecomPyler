/* A view contains borrowed keys, a start and a stride, or an arithmetic
   progression for range. No pointer into a list survives a Python callback. */
typedef struct {
    PyObject *keys;
    Py_ssize_t offset, stride, count;
    int64_t first, step;
} IndexView;

static PyObject *indexed_local(_PyInterpreterFrame *f, int i);
static inline PyObject *indexed_lookup(PyObject *, PyObject *, Py_ssize_t, int64_t *);

/* Decode up to four operands, including adjacent loads packed by CPython.
   Consume only locals, compact integer constants and None. */
static int index_source(IndexedCursor *c, PyCodeObject *co, IndexSource *out, int excluded) {
    IndexBound args[6] = {{-2}, {-2}, {-2}, {-2}, {-2}, {-2}};
    int n = 0;
    while (n < 6) {
        /* Keep a bound such as i + width symbolic until the new loop
           variable is available. Never execute arbitrary Python arithmetic. */
        if (n >= 3 && c->pos < c->end && c->s[c->pos*2] == BINARY_OP) {
            int op = indexed_take(c, BINARY_OP, -1);
            if ((op != NB_ADD && op != NB_SUBTRACT) || args[n-1].op ||
                args[n-2].op || args[n-1].slot == -2 || args[n-2].slot == -2) return 0;
            --n;
            args[n-1].op = op == NB_ADD ? 1 : -1;
            args[n-1].rhs_slot = args[n].slot;
            args[n-1].rhs_value = args[n].value;
            args[n] = (IndexBound){-2};
            continue;
        }
        int pair = indexed_take(c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1);
        if (pair >= 0) {
            if (n > 4) return 0;
            args[n++].slot = pair >> 4;
            args[n++].slot = pair & 15;
            continue;
        }
        int slot = indexed_fast(c);
        if (slot >= 0) {
            args[n++].slot = slot;
            continue;
        }
        int literal = indexed_take(c, LOAD_SMALL_INT, -1);
        if (literal >= 0) {
            args[n++] = (IndexBound){-1, literal};
            continue;
        }
        int k = indexed_take(c, LOAD_CONST, -1);
        if (k < 0) break;
        if (k >= PyTuple_GET_SIZE(co->co_consts)) return 0;
        PyObject *v = PyTuple_GET_ITEM(co->co_consts, k);
        /* CPython can fold constant slices, including row[:], into a
           single LOAD_CONST followed by subscription. */
        if (n == 1 && PySlice_Check(v)) {
            PySliceObject *slice = (PySliceObject *)v;
            PyObject *parts[] = {slice->start, slice->stop, slice->step};
            for (int j = 0; j < 3; ++j) {
                if (parts[j] == Py_None) continue;
                if (!PyLong_CheckExact(parts[j]) ||
                    !PyUnstable_Long_IsCompact((PyLongObject *)parts[j])) return 0;
                args[j+1] = (IndexBound){-1, PyUnstable_Long_CompactValue((PyLongObject *)parts[j])};
            }
            if (args[0].slot < 0 || args[0].slot >= co->co_nlocals || args[0].slot == excluded ||
                indexed_take(c, BINARY_OP, NB_SUBSCR) < 0) return 0;
            *out = (IndexSource){args[0].slot, 1, args[1], args[2], args[3]};
            return 1;
        }
        if (v != Py_None) {
            if (!PyLong_CheckExact(v) || !PyUnstable_Long_IsCompact((PyLongObject *)v)) return 0;
            args[n] = (IndexBound){-1, PyUnstable_Long_CompactValue((PyLongObject *)v)};
        }
        ++n;
    }
    if (args[0].slot < 0) return 0;
    for (int j = 0; j < n; ++j) {
        if (args[j].slot >= co->co_nlocals || (excluded >= 0 && args[j].slot == excluded)) return 0;
        if (args[j].op && (args[j].rhs_slot >= co->co_nlocals ||
            (excluded >= 0 && args[j].rhs_slot == excluded))) return 0;
    }
    if (n == 3) {
        if (indexed_take(c, BINARY_SLICE, -1) < 0) return 0;
    } else if (n == 4) {
        if (indexed_take(c, BUILD_SLICE, 3) < 0 || indexed_take(c, BINARY_OP, NB_SUBSCR) < 0)
            return 0;
    } else if (n != 1) return 0;
    *out = (IndexSource){args[0].slot, n > 1, args[1], args[2], args[3]};
    return 1;
}

static int bound_value(_PyInterpreterFrame *f, const IndexBound *b, Py_ssize_t fallback, Py_ssize_t *dest) {
    if (b->slot == -2) { *dest = fallback; return 1; }
    Py_ssize_t lhs = b->value, rhs = b->rhs_value;
    if (b->slot >= 0) {
        PyObject *v = indexed_local(f, b->slot);
        if (v == Py_None && !b->op) { *dest = fallback; return 1; }
        if (!v || !PyLong_CheckExact(v) || !PyUnstable_Long_IsCompact((PyLongObject *)v)) return 0;
        lhs = PyUnstable_Long_CompactValue((PyLongObject *)v);
    }
    if (b->op && b->rhs_slot >= 0) {
        PyObject *v = indexed_local(f, b->rhs_slot);
        if (!v || !PyLong_CheckExact(v) || !PyUnstable_Long_IsCompact((PyLongObject *)v)) return 0;
        rhs = PyUnstable_Long_CompactValue((PyLongObject *)v);
    }
    *dest = lhs + b->op * rhs;
    return 1;
}

static inline int index_adjust(_PyInterpreterFrame *f, const IndexSource *src,
                               Py_ssize_t limit, IndexView *v) {
    if (src->sliced) {
        Py_ssize_t stop;
        if (!bound_value(f, &src->step, 1, &v->stride) || !v->stride ||
            !bound_value(f, &src->start, v->stride < 0 ? PY_SSIZE_T_MAX : 0, &v->offset) ||
            !bound_value(f, &src->stop, v->stride < 0 ? PY_SSIZE_T_MIN : PY_SSIZE_T_MAX, &stop))
            return 0;
        v->count = PySlice_AdjustIndices(v->count, &v->offset, &stop, v->stride);
        if (!v->keys && v->count) {
            v->first += v->offset * v->step;
            v->step = v->count > 1 ? v->step * v->stride : 0;
        }
    }
    return v->count >= 0 && v->count <= limit;
}

static inline int index_view(_PyInterpreterFrame *f, const IndexSource *src, PyObject *seq,
                             Py_ssize_t limit, IndexView *v) {
    if (!seq) return 0;
    *v = (IndexView){.stride = 1};
    if (Py_TYPE(seq) == &PyRange_Type) {
        PyObject *it = PyObject_GetIter(seq);
        if (!it) { PyErr_Clear(); return 0; }
        if (Py_TYPE(it) != &PyRangeIter_Type) { Py_DECREF(it); return 0; }
        _PyRangeIterObject *r = (_PyRangeIterObject *)it;
        v->first = r->start;
        v->step = r->step;
        v->count = r->len;
        Py_DECREF(it);
    } else if (PyTuple_CheckExact(seq) || PyList_CheckExact(seq)) {
        v->keys = seq;
        v->count = Py_SIZE(seq);
    } else return 0;
    return index_adjust(f, src, limit, v);
}

static PyObject *index_tuple(PyObject *row, const IndexView *v) {
    if (!row || (!PyList_CheckExact(row) && !PyTuple_CheckExact(row))) return NULL;
    PyObject *items[256];
    if (v->count > 256) return NULL;
    int64_t i = v->first;
    for (Py_ssize_t k = 0; k < v->count; ++k, i += v->step) {
        items[k] = indexed_lookup(row, v->keys, v->offset + k*v->stride, &i);
        if (!items[k]) return NULL;
    }
    /* Pin selected references before allocation. Nothing borrowed from
       the view or the source list is read again after this point. */
    for (int k = 0; k < v->count; ++k) Py_INCREF(items[k]);
    PyObject *out = PyTuple_New(v->count);
    if (!out) {
        for (int k = 0; k < v->count; ++k) Py_DECREF(items[k]);
        return NULL;
    }
    for (int k = 0; k < v->count; ++k) PyTuple_SET_ITEM(out, k, items[k]);
    return out;
}
