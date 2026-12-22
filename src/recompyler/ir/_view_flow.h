/* Decode slice creation, optional binding, and use separately. Both
   direct and named sources feed the same builtin or inner loop. */
enum { FLOW_ACCUM = 1, FLOW_APPEND, FLOW_PAIR, FLOW_ZIP_APPEND };

static int indexed_plain(PyObject *v);

static int flow_load_pair(IndexedCursor *c, int *a, int *b) {
    int pair = indexed_take(c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1);
    if (pair >= 0) {
        *a = pair >> 4;
        *b = pair & 15;
    } else {
        *a = indexed_fast(c);
        *b = indexed_fast(c);
    }
    return *a >= 0 && *b >= 0;
}

static int flow_store(IndexedCursor *c, int *load) {
    int pair = indexed_take(c, STORE_FAST_LOAD_FAST, -1);
    if (pair >= 0) {
        *load = pair & 15;
        return pair >> 4;
    }
    *load = -1;
    return indexed_take(c, STORE_FAST, -1);
}

static int flow_append(IndexedCursor *c, PyCodeObject *co, ViewFlow *flow, int zipped) {
    int name = indexed_take(c, LOAD_ATTR, -1);
    if (name < 0 || !(name & 1) || name/2 >= PyTuple_GET_SIZE(co->co_names) ||
        PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(co->co_names, name/2), "append"))
        return 0;
    IndexedCursor arg = *c;
    if (indexed_fast(c) == flow->item && indexed_take(c, CALL, 1) >= 0) {
        flow->sink = zipped ? FLOW_ZIP_APPEND : FLOW_APPEND;
    } else {
        *c = arg;
        if (zipped) return 0;
        if (!flow_load_pair(c, &flow->base, &flow->key)) {
            *c = arg;
            flow->base = indexed_fast(c);
            int literal = indexed_take(c, LOAD_SMALL_INT, -1);
            if (flow->base < 0 || literal < 0) return 0;
            flow->key = -2-literal;
        }
        if (flow->base >= co->co_nlocals || flow->key >= co->co_nlocals ||
            flow->base == flow->item || flow->key == flow->item ||
            flow->base == flow->local || flow->key == flow->local ||
            flow->base == flow->dest || flow->key == flow->dest ||
            indexed_take(c, BINARY_OP, NB_SUBSCR) < 0 || indexed_fast(c) != flow->item ||
            indexed_take(c, BUILD_TUPLE, 2) < 0 || indexed_take(c, CALL, 1) < 0) return 0;
        flow->sink = FLOW_PAIR;
    }
    return indexed_take(c, POP_TOP, -1) >= 0;
}

static int flow_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    ViewFlow *flow = &p->flow;
    int n = co->co_nlocals;
    p->prefix = -1;
    p->names[0] = -1;
    flow->other = -1;
    int zipped = c.pos < c.end && c.s[2*c.pos] == LOAD_GLOBAL;
    if (zipped) {
        p->names[0] = c.s[2*c.pos+1] >> 1;
        if (!indexed_global(&c, co, "zip")) return 0;
    }
    if (!index_source(&c, co, &p->source, -1) || !p->source.sliced) return 0;
    if (zipped) {
        if (!index_source(&c, co, &flow->right, -1) || !flow->right.sliced ||
            indexed_take(&c, CALL, 2) < 0) return 0;
    } else {
        int load;
        flow->local = flow_store(&c, &load);
        if (flow->local >= 0) {
            if (flow->local >= n || flow->local == p->cell) return 0;
            if (load < 0) load = indexed_fast(&c);
            if (load != flow->local) {
                if (load >= n || load == p->cell) return 0;
                p->prefix = load;
                return view_plan(c, co, p);
            }
        }
    }
    if (indexed_take(&c, GET_ITER, -1) < 0) return 0;
    int header = c.pos, span = indexed_take(&c, FOR_ITER, -1);
    if (span < 0) return 0;
    int operand = -1;
    if (zipped && indexed_take(&c, UNPACK_SEQUENCE, 2) >= 0) {
        int pair = indexed_take(&c, STORE_FAST_STORE_FAST, -1);
        if (pair < 0) return 0;
        flow->item = pair >> 4;
        flow->other = pair & 15;
        if (flow->other >= n || flow->other == flow->item || flow->other == p->cell ||
            !flow_load_pair(&c, &flow->dest, &operand)) return 0;
    } else {
        flow->item = flow_store(&c, &flow->dest);
        if (flow->dest < 0) {
            IndexedCursor start = c;
            if (!flow_load_pair(&c, &flow->dest, &operand)) {
                c = start;
                flow->dest = indexed_fast(&c);
            }
        }
    }
    if (flow->item < 0 || flow->item >= n || flow->dest < 0 || flow->dest >= n ||
        flow->item == flow->dest || flow->item == p->cell || flow->dest == p->cell ||
        flow->dest == flow->other || flow->item == flow->local || flow->dest == flow->local)
        return 0;
    if (operand < 0 && c.pos < c.end && c.s[2*c.pos] == LOAD_ATTR) {
        if (!flow_append(&c, co, flow, zipped)) return 0;
    } else {
        if (operand < 0) operand = indexed_fast(&c);
        if (operand != flow->item) return 0;
        if (zipped && (flow->other < 0 || indexed_fast(&c) != flow->other ||
                       indexed_take(&c, BINARY_OP, NB_MULTIPLY) < 0)) return 0;
        flow->op = indexed_take(&c, BINARY_OP, -1);
        if ((flow->op != NB_INPLACE_ADD && flow->op != NB_ADD &&
             flow->op != NB_INPLACE_SUBTRACT && flow->op != NB_SUBTRACT) ||
            indexed_take(&c, STORE_FAST, flow->dest) < 0) return 0;
        flow->sink = FLOW_ACCUM;
    }
    if (indexed_take(&c, JUMP_BACKWARD, c.pos+2-header) < 0 || c.pos != header+2+span ||
        indexed_take(&c, END_FOR, -1) < 0 || indexed_take(&c, POP_ITER, -1) < 0 ||
        c.pos >= p->exhausted) return 0;
    p->after = c.pos;
    p->expr = -1;
    p->consumers = 1;
    p->distinct = 0;
    return 1;
}

static PyObject *flow_item(const IndexView *v, Py_ssize_t k) {
    Py_ssize_t i = v->offset + k*v->stride;
    return PyList_CheckExact(v->keys) ? PyList_GET_ITEM(v->keys, i) : PyTuple_GET_ITEM(v->keys, i);
}

static void flow_set(_PyInterpreterFrame *f, int slot, PyObject *owned) {
    _PyStackRef old = f->localsplus[slot];
    f->localsplus[slot] = PyStackRef_FromPyObjectSteal(owned);
    PyStackRef_XCLOSE(old);
}

/* Keep the exact Python slice (including list capacity) when it has a
   local binding. No observable local is replaced by a private iterator. */
static PyObject *flow_snapshot(IndexedReduction *p, _PyInterpreterFrame *f) {
    IndexView v;
    PyObject *seq = indexed_local(f, p->source.slot);
    if (!indexed_plain(indexed_local(f, p->flow.local)) ||
        !index_view(f, &p->source, seq, 2048, &v) || !v.keys) return NULL;
    if (v.stride == 1) {
        return PyList_CheckExact(seq) ? PyList_GetSlice(seq, v.offset, v.offset+v.count)
                                      : PyTuple_GetSlice(seq, v.offset, v.offset+v.count);
    }
    PyObject *out = PyList_CheckExact(seq) ? PyList_New(v.count) : PyTuple_New(v.count);
    if (!out) return NULL;
    for (Py_ssize_t i = 0; i < v.count; ++i) {
        PyObject *value = Py_NewRef(flow_item(&v, i));
        if (PyList_CheckExact(seq)) PyList_SET_ITEM(out, i, value);
        else PyTuple_SET_ITEM(out, i, value);
    }
    return out;
}

static int flow_int(PyObject *value, int64_t *x) {
    if (!PyLong_CheckExact(value) || !PyUnstable_Long_IsCompact((PyLongObject *)value))
        return 0;
    *x = PyUnstable_Long_CompactValue((PyLongObject *)value);
    return 1;
}

/* No Python-visible effect before checking every arithmetic operation.
   A wider integer or callback restarts at the original slice expression. */
static int flow_accumulate(ViewFlow *flow, _PyInterpreterFrame *f, PyObject *dest,
                           IndexView *a, IndexView *b, Py_ssize_t count) {
    if (!PyLong_CheckExact(dest)) return 0;
    int overflow = 0;
    int64_t total = PyLong_AsLongLongAndOverflow(dest, &overflow);
    if (overflow) return 0;
    int subtract = flow->op == NB_SUBTRACT || flow->op == NB_INPLACE_SUBTRACT;
    for (Py_ssize_t k = 0; k < count; ++k) {
        int64_t x, y;
        if (!flow_int(flow_item(a, k), &x)) return 0;
        if (flow->other >= 0) {
            if (!flow_int(flow_item(b, k), &y)) return 0;
            x *= y;  /* Two compact integers fit in 60 bits. */
        }
        if (subtract) x = -x;
        if ((x > 0 && total > INT64_MAX - x) || (x < 0 && total < INT64_MIN - x)) return 0;
        total += x;
    }
    PyObject *result = PyLong_FromLongLong(total);
    if (!result) return 0;
    PyObject *lhs = Py_NewRef(flow_item(a, count-1));
    PyObject *rhs = flow->other < 0 ? NULL : Py_NewRef(flow_item(b, count-1));
    flow_set(f, flow->dest, result);
    flow_set(f, flow->item, lhs);
    if (rhs) flow_set(f, flow->other, rhs);
    return 1;
}

/* Pin every input before allocating a pair. Build all output values
   before appending, so a failed guard can never duplicate a prefix. */
static int flow_collect(ViewFlow *flow, _PyInterpreterFrame *f, PyObject *dest,
                        IndexView *a, IndexView *b, Py_ssize_t count) {
    if (!PyList_CheckExact(dest) || dest == a->keys || dest == b->keys || count > 256) return 0;
    PyObject *anchor = NULL;
    if (flow->sink == FLOW_PAIR) {
        PyObject *base = indexed_local(f, flow->base);
        int64_t index;
        if (!base || base == dest || !(PyList_CheckExact(base) || PyTuple_CheckExact(base))) return 0;
        if (flow->key < 0) index = -2-flow->key;
        else {
            PyObject *key = indexed_local(f, flow->key);
            if (!key || !flow_int(key, &index)) return 0;
        }
        anchor = indexed_lookup(base, NULL, 0, &index);
        if (!anchor) return 0;
    }
    PyObject *values[256], *other[256];
    for (int i = 0; i < count; ++i) {
        values[i] = Py_NewRef(flow_item(a, i));
        if (flow->sink == FLOW_ZIP_APPEND) other[i] = Py_NewRef(flow_item(b, i));
    }
    PyObject *last = NULL;
    if (flow->sink == FLOW_PAIR) {
        last = Py_NewRef(values[count-1]);
        Py_INCREF(anchor);
    }
    if (flow->sink != FLOW_APPEND) {
        for (int i = 0; i < count; ++i) {
            PyObject *pair = PyTuple_New(2);
            if (!pair) {
                for (int j = 0; j < count; ++j) Py_DECREF(values[j]);
                if (!anchor) for (int j = i; j < count; ++j) Py_DECREF(other[j]);
                Py_XDECREF(anchor);
                Py_XDECREF(last);
                return 0;
            }
            PyTuple_SET_ITEM(pair, 0, anchor ? Py_NewRef(anchor) : values[i]);
            PyTuple_SET_ITEM(pair, 1, anchor ? values[i] : other[i]);
            values[i] = pair;
        }
        Py_XDECREF(anchor);
    }
    if (!last) last = Py_NewRef(values[count-1]);
    for (int i = 0; i < count; ++i) {
        int error = PyList_Append(dest, values[i]);
        Py_DECREF(values[i]);
        if (error) {
            for (int j = i+1; j < count; ++j) Py_DECREF(values[j]);
            Py_DECREF(last);
            return -1;  /* Some appends may have committed. Never replay. */
        }
    }
    flow_set(f, flow->item, last);
    return 1;
}

static int flow_execute(IndexedReduction *p, _PyInterpreterFrame *f, PyObject *snapshot) {
    ViewFlow *flow = &p->flow;
    IndexView a, b = {0};
    if (snapshot) a = (IndexView){.keys = snapshot, .stride = 1, .count = Py_SIZE(snapshot)};
    else if (!index_view(f, &p->source, indexed_local(f, p->source.slot), 2048, &a) || !a.keys)
        return 0;
    Py_ssize_t n = a.count;
    if (flow->right.sliced) {
        if (!index_view(f, &flow->right, indexed_local(f, flow->right.slot), 2048, &b) || !b.keys)
            return 0;
        if (b.count < n) n = b.count;
    }
    if (!n) return 1;  /* Empty loops leave target and destination untouched. */
    PyObject *dest = indexed_local(f, flow->dest);
    if (!dest || !indexed_plain(indexed_local(f, flow->item)) ||
        (flow->other >= 0 && !indexed_plain(indexed_local(f, flow->other)))) return 0;
    int result = flow->sink == FLOW_ACCUM ? flow_accumulate(flow, f, dest, &a, &b, n)
                                          : flow_collect(flow, f, dest, &a, &b, n);
    if (result > 0) p->steps += n;
    return result;
}
