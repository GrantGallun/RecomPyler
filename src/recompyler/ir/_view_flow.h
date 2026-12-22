/* Decode slice creation, optional binding, and use separately. Both
   direct and named sources feed the same builtin or inner loop. */
enum { FLOW_ACCUM = 1, FLOW_APPEND, FLOW_PAIR, FLOW_ZIP_APPEND, FLOW_COUNT, FLOW_WINDOWS, FLOW_DOT, FLOW_TRANSFER, FLOW_OPTIONAL_SUM, FLOW_GATHER };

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

static int flow_append_name(IndexedCursor *c, PyCodeObject *co) {
    int name = indexed_take(c, LOAD_ATTR, -1);
    if (name < 0 || !(name & 1) || name/2 >= PyTuple_GET_SIZE(co->co_names) ||
        PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(co->co_names, name/2), "append"))
        return 0;
    return 1;
}

static int flow_append(IndexedCursor *c, PyCodeObject *co, ViewFlow *flow, int zipped) {
    if (!flow_append_name(c, co)) return 0;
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

/* All sequence plans use the same 3.14 loop boundaries. The target
   encoded in FOR_ITER is the END_FOR, not the first instruction after it. */
static int flow_end(IndexedCursor *c, int header, int end) {
    return indexed_take(c, JUMP_BACKWARD, c->pos + 2 - header) >= 0 && c->pos == end &&
           indexed_take(c, END_FOR, 0) >= 0 && indexed_take(c, POP_ITER, 0) >= 0;
}

/* PEP 709 restores the saved local on the exceptional exit as well. */
static int flow_cleanup(IndexedCursor *c, int saved) {
    return indexed_take(c, SWAP, 2) >= 0 && indexed_take(c, POP_TOP, 0) >= 0 &&
           indexed_take(c, SWAP, 2) >= 0 && indexed_take(c, STORE_FAST, saved) >= 0 &&
           indexed_take(c, RERAISE, 0) >= 0;
}

static int flow_update(IndexedCursor *c, int dest) {
    int op = indexed_take(c, BINARY_OP, -1);
    if (op != NB_INPLACE_ADD && op != NB_ADD && op != NB_INPLACE_SUBTRACT && op != NB_SUBTRACT)
        return -1;
    return indexed_take(c, STORE_FAST, dest) < 0 ? -1 : op;
}

/* Match the common unpack and accumulator operands of a sliced or
   whole zip. Keep the cursor on the first unconsumed instruction. */
static int flow_unpack(IndexedCursor *c, ViewFlow *flow, int n, int *operand) {
    int pair = indexed_take(c, STORE_FAST_STORE_FAST, -1);
    if (pair < 0) return 0;
    flow->item = pair >> 4;
    flow->other = pair & 15;
    return flow->item < n && flow->other < n && flow->other != flow->item &&
           flow_load_pair(c, &flow->dest, operand);
}

static int flow_reduce(IndexedCursor *c, ViewFlow *flow, int zipped, int operand) {
    if (operand < 0) operand = indexed_fast(c);
    if (operand != flow->item) return 0;
    if (zipped && (flow->other < 0 || indexed_fast(c) != flow->other ||
                   indexed_take(c, BINARY_OP, NB_MULTIPLY) < 0)) return 0;
    flow->op = flow_update(c, flow->dest);
    return flow->op >= 0;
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
                return view_plan(c, co, p, 0);
            }
        }
    }
    if (indexed_take(&c, GET_ITER, -1) < 0) return 0;
    int header = c.pos, span = indexed_take(&c, FOR_ITER, -1);
    if (span < 0) return 0;
    int operand = -1;
    if (zipped && indexed_take(&c, UNPACK_SEQUENCE, 2) >= 0) {
        if (!flow_unpack(&c, flow, n, &operand) || flow->other == p->cell) return 0;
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
    if (zipped && flow->other < 0 && operand == flow->item) {
        /* mapping[pair] += literal. Python handles insertion and __missing__. */
        if (indexed_take(&c, COPY, 2) < 0 || indexed_take(&c, COPY, 2) < 0 ||
            indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0) return 0;
        flow->op = indexed_take(&c, LOAD_SMALL_INT, -1);
        if (flow->op < 0 || indexed_take(&c, BINARY_OP, NB_INPLACE_ADD) < 0 ||
            indexed_take(&c, SWAP, 3) < 0 || indexed_take(&c, SWAP, 2) < 0 ||
            indexed_take(&c, STORE_SUBSCR, 0) < 0) return 0;
        flow->sink = FLOW_COUNT;
    } else if (operand < 0 && c.pos < c.end && c.s[2*c.pos] == LOAD_ATTR) {
        if (!flow_append(&c, co, flow, zipped)) return 0;
    } else {
        if (!flow_reduce(&c, flow, zipped, operand)) return 0;
        flow->sink = FLOW_ACCUM;
    }
    if (!flow_end(&c, header, header + 2 + span) || c.pos >= p->exhausted) return 0;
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
    if ((p->flow.local >= 0 && !indexed_plain(indexed_local(f, p->flow.local))) ||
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

/* The inner reduction and outer accumulator can have different signs.
   Pass the operation explicitly so a plan has only one source per sign. */
static inline int flow_subtracts(int op) {
    return op == NB_SUBTRACT || op == NB_INPLACE_SUBTRACT;
}

static inline int flow_add(int op, int64_t x, int64_t *acc) {
    if (flow_subtracts(op)) {
        if (x == INT64_MIN) return 0;
        x = -x;
    }
    /* Unsigned addition wraps safely. Overflow flips both operand signs.
       Leave the last committed prefix intact for interpreter handoff. */
    uint64_t a = (uint64_t)*acc, b = (uint64_t)x, sum = a + b;
    if (((a ^ sum) & (b ^ sum)) >> 63) return 0;
    memcpy(acc, &sum, sizeof(sum));
    return 1;
}

/* No Python-visible effect before checking every arithmetic operation.
   A wider integer or callback restarts at the original slice expression. */
static int flow_total(ViewFlow *flow, IndexView *a, IndexView *b, Py_ssize_t count,
                      int64_t *acc) {
    int64_t total = *acc;
    for (Py_ssize_t k = 0; k < count; ++k) {
        int64_t x, y;
        if (!flow_int(flow_item(a, k), &x)) return 0;
        if (flow->other >= 0) {
            if (!flow_int(flow_item(b, k), &y)) return 0;
            x *= y;  /* Two compact integers fit in 60 bits. */
        }
        if (!flow_add(flow->op, x, &total)) return 0;
    }
    *acc = total;
    return 1;
}

static int flow_accumulate(ViewFlow *flow, _PyInterpreterFrame *f, PyObject *dest,
                           IndexView *a, IndexView *b, Py_ssize_t count) {
    if (!PyLong_CheckExact(dest)) return 0;
    int overflow = 0;
    int64_t total = PyLong_AsLongLongAndOverflow(dest, &overflow);
    if (overflow || !flow_total(flow, a, b, count, &total)) return 0;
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
            /* BUILD_TUPLE skips GC tracking for two non-GC values.
               PyTuple_Pack makes that decision in the running interpreter.
               zip, in contrast, constructs its result with PyTuple_New. */
            PyObject *pair = anchor ? PyTuple_Pack(2, anchor, values[i]) : PyTuple_New(2);
            if (!pair) {
                for (int j = 0; j < count; ++j) Py_DECREF(values[j]);
                if (!anchor) for (int j = i; j < count; ++j) Py_DECREF(other[j]);
                Py_XDECREF(anchor);
                Py_XDECREF(last);
                return 0;
            }
            if (anchor) {
                Py_DECREF(values[i]);  /* Pack took its own reference. */
            } else {
                PyTuple_SET_ITEM(pair, 0, values[i]);
                PyTuple_SET_ITEM(pair, 1, other[i]);
            }
            values[i] = pair;
        }
        Py_XDECREF(anchor);
    }
    if (!last) last = Py_NewRef(values[count-1]);
    for (int i = 0; i < count; ++i) {
        /* Transfer the pinned reference when the exact list has room.
           Leave resizing and its failure path to CPython. */
#ifndef Py_GIL_DISABLED
        Py_ssize_t len = PyList_GET_SIZE(dest);
        if (len < ((PyListObject *)dest)->allocated) {
            PyList_SET_ITEM(dest, len, values[i]);
            Py_SET_SIZE(dest, len + 1);
            continue;
        }
#endif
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

static int flow_views(IndexedReduction *p, _PyInterpreterFrame *f, PyObject *snapshot,
                      IndexView *a, IndexView *b, Py_ssize_t *n) {
    if (snapshot) *a = (IndexView){.keys = snapshot, .stride = 1, .count = Py_SIZE(snapshot)};
    else if (!index_view(f, &p->source, indexed_local(f, p->source.slot), 2048, a) || !a->keys)
        return 0;
    *n = a->count;
    if (p->flow.right.sliced) {
        if (!index_view(f, &p->flow.right, indexed_local(f, p->flow.right.slot), 2048, b) || !b->keys)
            return 0;
        if (b->count < *n) *n = b->count;
    }
    return 1;
}

/* A slice retained by append needs real storage. Match the entire loop
   body. The surrounding setup and any later mutations stay in Python. */
static int flow_windows_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    if (p->prefix < 0 || PyBytes_GET_SIZE(co->co_exceptiontable) || !flow_append_name(&c, co) ||
        !index_source(&c, co, &p->source, -1) || !p->source.sliced ||
        indexed_take(&c, CALL, 1) < 0 || indexed_take(&c, POP_TOP, 0) < 0 ||
        indexed_take(&c, JUMP_BACKWARD, c.pos+2-p->header) < 0 || c.pos != p->exhausted-1) return 0;
    p->flow = (ViewFlow){.sink = FLOW_WINDOWS, .dest = p->prefix, .local = -1};
    p->prefix = p->expr = p->names[0] = -1;
    p->after = c.pos - 2;
    p->distinct = 0;
    p->consumers = 1;
    return 1;
}

/* Batch backedges until a safepoint. The stock iterator stays live, so
   Python can run the next iteration and service pending GC or interrupts.
   A failed slice check resumes with the consumed index on the stack. */
static int flow_windows(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p, PyObject *it) {
    PyObject *out = indexed_local(f, p->flow.dest);
    PyCodeObject *co = _PyFrame_GetCode(f);
    if (!out || !PyList_CheckExact(out) || !tier0_unobserved(ts, co) ||
        (Py_TYPE(it) != &PyListIter_Type && Py_TYPE(it) != &PyTupleIter_Type) ||
        !indexed_plain(indexed_local(f, p->cell))) return Py_RP_DECLINE;
    while (!(_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK)) {
        PyObject *index = PyIter_Next(it);
        if (!index) {
            if (PyErr_Occurred()) return Py_RP_ERROR;
            return indexed_resume(f, p, INDEX_EXHAUSTED, NULL);
        }
        _PyStackRef old = f->localsplus[p->cell];
        f->localsplus[p->cell] = PyStackRef_FromPyObjectSteal(index);
        PyObject *snapshot = PyLong_CheckExact(index) ? flow_snapshot(p, f) : NULL;
        if (!snapshot) {
            f->localsplus[p->cell] = old;
            if (PyErr_Occurred()) { Py_DECREF(index); return Py_RP_ERROR; }
            return indexed_resume(f, p, INDEX_PENDING, index);
        }
        PyStackRef_XCLOSE(old);
        int error = PyList_Append(out, snapshot);
        Py_DECREF(snapshot);
        if (error) return Py_RP_ERROR;
        ++p->views;
        ++p->bound;
        indexed_commit(p, 1, 0);
    }
    /* The current JUMP_BACKWARD will service pending events before
       the next callback. Its iterator and all locals are up to date. */
    return Py_RP_CONTINUE;
}

static int flow_plain_pair(PyObject *pair) {
    if (!PyTuple_CheckExact(pair) || PyTuple_GET_SIZE(pair) != 2) return 0;
    for (int i = 0; i < 2; ++i) {
        PyObject *x = PyTuple_GET_ITEM(pair, i);
        if (!PyLong_CheckExact(x) && !PyBytes_CheckExact(x) && !PyUnicode_CheckExact(x)) return 0;
    }
    return 1;
}

static unsigned flow_pair_hash(PyObject *a, PyObject *b) {
    /* Only exact builtins reach this point. Equal, non-interned objects
       must probe the same bucket as the original tuple components. */
    Py_uhash_t x = (Py_uhash_t)PyObject_Hash(a), y = (Py_uhash_t)PyObject_Hash(b);
    return (unsigned)(x * 17 + y * 37 + (x >> 7) + (y >> 6)) & 127;
}

/* A private counting loop may insert a new key. A visible dictionary
   may only update existing keys. Both paths share equality, collisions,
   insertion order and the small-table bound. */
typedef struct { PyObject *key, *next; int64_t value; int dirty; } PairEntry;
typedef struct {
    PairEntry entries[64];
    unsigned char slots[128];
    int count;
    PyTypeObject *left, *right;
} PairTable;

static int pair_types(PairTable *table, PyObject *x, PyObject *y) {
    if (!table->count) {
        if ((!PyLong_CheckExact(x) && !PyBytes_CheckExact(x) && !PyUnicode_CheckExact(x)) ||
            (!PyLong_CheckExact(y) && !PyBytes_CheckExact(y) && !PyUnicode_CheckExact(y))) return 0;
        table->left = Py_TYPE(x);
        table->right = Py_TYPE(y);
    }
    return Py_IS_TYPE(x, table->left) && Py_IS_TYPE(y, table->right);
}

static int pair_increment(PairTable *table, IndexView *a, IndexView *b, Py_ssize_t count,
                          int increment, int missing) {
    for (Py_ssize_t i = 0; i < count; ++i) {
        PyObject *x = flow_item(a, i), *y = flow_item(b, i);
        if (!pair_types(table, x, y)) return 0;
        unsigned h = flow_pair_hash(x, y);
        for (;;) {
            int index = table->slots[h]-1;
            if (index < 0) {
                if (missing < 0 || table->count == 64) return 0;
                PyObject *key = PyTuple_New(2);
                if (!key) return 0;
                PyTuple_SET_ITEM(key, 0, Py_NewRef(x));
                PyTuple_SET_ITEM(key, 1, Py_NewRef(y));
                index = table->count++;
                table->entries[index] = (PairEntry){key, NULL, (int64_t)missing+increment, 1};
                table->slots[h] = (unsigned char)(index+1);
                break;
            }
            PairEntry *e = table->entries+index;
            PyObject *u = PyTuple_GET_ITEM(e->key, 0), *v = PyTuple_GET_ITEM(e->key, 1);
            if ((u == x || PyObject_RichCompareBool(u, x, Py_EQ) == 1) &&
                (v == y || PyObject_RichCompareBool(v, y, Py_EQ) == 1)) {
                if (!flow_add(NB_ADD, increment, &e->value)) return 0;
                e->dirty = 1;
                break;
            }
            h = (h+1) & 127;
        }
    }
    return 1;
}

/* Coalesce increments only for existing keys of the same exact types.
   A miss anywhere leaves the entire row to Python.
   All stored keys are checked, including possible hash collision peers. */
static int flow_count(IndexedReduction *p, _PyInterpreterFrame *f) {
    ViewFlow *flow = &p->flow;
    PyObject *dest = indexed_local(f, flow->dest), *prev = indexed_local(f, flow->item);
    if (!dest || !PyDict_Check(dest) || (prev && !flow_plain_pair(prev))) return 0;
    PyTypeObject *tp = Py_TYPE(dest);
    if (tp->tp_as_mapping->mp_subscript != PyDict_Type.tp_as_mapping->mp_subscript ||
        _PyType_Lookup(tp, p->set_name) != _PyType_Lookup(&PyDict_Type, p->set_name) ||
        (((PyDictObject *)dest)->_ma_watcher_tag & DICT_WATCHER_MASK) ||
        PyDict_GET_SIZE(dest) <= 0 || PyDict_GET_SIZE(dest) > 64 ||
        ((PyDictObject *)dest)->ma_keys->dk_nentries > 128) return 0;
    IndexView a, b;
    Py_ssize_t count;
    if (!flow_views(p, f, NULL, &a, &b, &count) || !count) return 0;
    PairTable table = {0};
    PairEntry *entries = table.entries;
    Py_ssize_t pos = 0;
    PyObject *key, *value;
    while (PyDict_Next(dest, &pos, &key, &value)) {
        int64_t initial;
        if (!flow_plain_pair(key) || !flow_int(value, &initial)) return 0;
        PyObject *x = PyTuple_GET_ITEM(key, 0), *y = PyTuple_GET_ITEM(key, 1);
        if (!pair_types(&table, x, y)) return 0;
        unsigned h = flow_pair_hash(x, y);
        while (table.slots[h]) h = (h + 1) & 127;
        entries[table.count++] = (PairEntry){key, NULL, initial, 0};
        table.slots[h] = (unsigned char)table.count;
    }
    int n = table.count;
    if (!pair_increment(&table, &a, &b, count, flow->op, -1)) return 0;
    /* Just as for zip append, preserve a real, tracked final tuple.
       It must be distinct from an equal key already in the mapping. */
    PyObject *last = PyTuple_New(2);
    if (!last) return -1;
    PyTuple_SET_ITEM(last, 0, Py_NewRef(flow_item(&a, count-1)));
    PyTuple_SET_ITEM(last, 1, Py_NewRef(flow_item(&b, count-1)));
    for (int i = 0; i < n; ++i) {
        if (!entries[i].dirty) continue;
        entries[i].next = PyLong_FromLongLong(entries[i].value);
        if (!entries[i].next) {
            for (int j = 0; j < i; ++j) if (entries[j].dirty) Py_DECREF(entries[j].next);
            Py_DECREF(last);
            return -1;
        }
    }
    int ok = 1;
    for (int i = 0; i < n; ++i) {
        if (!entries[i].dirty) continue;
        if (ok > 0 && PyDict_SetItem(dest, entries[i].key, entries[i].next) < 0) ok = -1;
        Py_DECREF(entries[i].next);
    }
    if (ok < 0) { Py_DECREF(last); return -1; }
    flow_set(f, flow->item, last);
    p->steps += count;
    return 1;
}

static int flow_execute(IndexedReduction *p, _PyInterpreterFrame *f, PyObject *snapshot) {
    if (p->flow.sink == FLOW_COUNT) return flow_count(p, f);
    IndexView a, b = {0};
    Py_ssize_t n;
    if (!flow_views(p, f, snapshot, &a, &b, &n)) return 0;
    ViewFlow *flow = &p->flow;
    if (!n) return 1;  /* Empty loops leave target and destination untouched. */
    PyObject *dest = indexed_local(f, flow->dest);
    if (!dest || !indexed_plain(indexed_local(f, flow->item)) ||
        (flow->other >= 0 && !indexed_plain(indexed_local(f, flow->other)))) return 0;
    int result = flow->sink == FLOW_ACCUM ? flow_accumulate(flow, f, dest, &a, &b, n)
                                          : flow_collect(flow, f, dest, &a, &b, n);
    if (result > 0) p->steps += n;
    return result;
}
