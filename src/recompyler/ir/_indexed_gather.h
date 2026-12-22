/* Bulk consumption at CPython's LIST_APPEND backedge. The real first
   yield proves we are in the tuple constructor's fast branch. We leave
   exhaustion, tuple conversion and the outer suspension to CPython. */
#include "internal/pycore_genobject.h"
#include "internal/pycore_list.h"
#include "internal/pycore_tuple.h"

#include "_indexed_scan.h"

/* An immediately consumed projection can run before the generator
   and the temporary list are constructed. The original LIST_APPEND
   backedge remains available if the full projection declines. */
typedef struct {
    IndexSource source;
    ProjectionFold fold;
    int pool, expr, builtin, after, site;
    int header, outer, whole;
    uint64_t edges[16];
} Projection;

static int projection_parse(IndexedCursor c, PyCodeObject *co, Projection *p) {
    int global = indexed_take(&c, LOAD_GLOBAL, -1);
    if (global < 0 || global & 1 || global/2 >= PyTuple_GET_SIZE(co->co_names) ||
        PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(co->co_names, global/2), "tuple") ||
        indexed_take(&c, COPY, 1) < 0 || indexed_take(&c, LOAD_COMMON_CONSTANT, 2) < 0 ||
        indexed_take(&c, IS_OP, 0) < 0 || indexed_take(&c, POP_JUMP_IF_FALSE, -1) < 0 ||
        indexed_take(&c, NOT_TAKEN, -1) < 0 || indexed_take(&c, POP_TOP, -1) < 0 ||
        indexed_take(&c, BUILD_LIST, 0) < 0) return 0;
    p->builtin = global/2;
    p->pool = indexed_fast(&c);
    if (p->pool < 0 || p->pool >= co->co_nlocalsplus ||
        indexed_take(&c, BUILD_TUPLE, 1) < 0) return 0;
    p->expr = indexed_take(&c, LOAD_CONST, -1);
    if (p->expr < 0 || indexed_take(&c, MAKE_FUNCTION, 0) < 0 ||
        indexed_take(&c, SET_FUNCTION_ATTRIBUTE, 8) < 0 ||
        !index_source(&c, co, &p->source, -1) ||
        indexed_take(&c, GET_ITER, -1) < 0 || indexed_take(&c, CALL, 0) < 0 ||
        indexed_take(&c, FOR_ITER, 3) < 0 || indexed_take(&c, LIST_APPEND, 2) < 0 ||
        indexed_take(&c, JUMP_BACKWARD, 5) < 0 || indexed_take(&c, END_FOR, -1) < 0 ||
        indexed_take(&c, POP_ITER, -1) < 0 || indexed_take(&c, CALL_INTRINSIC_1, 6) < 0)
        return 0;
    p->after = c.pos;
    return 1;
}

/* At START, MAKE_CELL has already wrapped the source argument. Only
   bypass the tuple constructor when its fast branch returns immediately.
   The ordinary backedge remains available for longer or unusual inputs. */
static int projection_entry(IndexedCursor c, PyCodeObject *co, Projection *out) {
    int args = co->co_argcount + co->co_kwonlyargcount;
    if (co->co_flags & (CO_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        co->co_nlocals != args || co->co_ncellvars != 1 || co->co_nfreevars ||
        PyBytes_GET_SIZE(co->co_exceptiontable)) return 0;
    int cell = indexed_take(&c, MAKE_CELL, -1);
    Projection p = {.header = -1, .whole = 1};
    if (cell < 0 || cell >= args || indexed_take(&c, RESUME, 0) < 0 ||
        !projection_parse(c, co, &p) || p.pool != cell) return 0;
    c.pos = p.after;
    if (indexed_take(&c, RETURN_VALUE, 0) < 0) return 0;
    *out = p;
    return 1;
}

static int projection_reduction(IndexedCursor c, PyCodeObject *co, Projection *out) {
    Projection p = {.whole = 1};
    int cell = indexed_take(&c, MAKE_CELL, -1);
    if (cell < 0 || !projection_head(&c, co, cell, &p.fold) ||
        !projection_parse(c, co, &p) || p.pool != cell) return 0;
    int varying = cell == p.fold.item;
    if (varying ? p.source.slot >= co->co_argcount + co->co_kwonlyargcount
                : p.source.slot != p.fold.item) return 0;
    c.pos = p.after;
    int jump = indexed_take(&c, JUMP_FORWARD, -1);
    if (jump < 0 || jump >= c.end - c.pos) return 0;
    c.pos += jump;
    if (!projection_tail(c, co, &p.fold, 0)) return 0;
    p.header = -1;
    *out = p;
    return 1;
}

static int projection_loop(IndexedCursor c, PyCodeObject *co, Projection *out) {
    Projection p = {.header = c.pos};
    int span = indexed_take(&c, FOR_ITER, -1);
    int end = c.pos + span;
    p.outer = indexed_take(&c, STORE_FAST, -1);
    if (span < 0 || end >= c.end || c.s[2*end] != END_FOR ||
        p.outer < 0 || p.outer >= co->co_nlocals || !projection_parse(c, co, &p) ||
        p.source.slot != p.outer || p.after >= end ||
        p.source.start.slot == p.outer || p.source.stop.slot == p.outer ||
        p.source.step.slot == p.outer ||
        (p.source.start.op && p.source.start.rhs_slot == p.outer) ||
        (p.source.stop.op && p.source.stop.rhs_slot == p.outer) ||
        (p.source.step.op && p.source.step.rhs_slot == p.outer)) return 0;
    int found = 0;
    for (int j = p.after; j < end; ++j) {
        if (c.s[2*j] == JUMP_BACKWARD && j+2-c.s[2*j+1] == p.header) {
            p.edges[j >> 6] |= 1ULL << (j & 63);
            found = 1;
        }
    }
    if (found) *out = p;
    return found;
}

/* A local lookup and an in-place exchange are independent operations.
   Commit each at its own bytecode boundary, never before validating both
   operands. Later Python code observes the updated local and list. */
typedef struct {
    int load, key, dest, after_load;
    int list, left, right, negate, after_swap;
} IndexMoves;

static int move_pair(IndexedCursor *c, PyCodeObject *co, int *a, int *b) {
    int pair = indexed_take(c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1);
    if (pair >= 0) { *a = pair >> 4; *b = pair & 15; }
    else { *a = indexed_fast(c); *b = indexed_fast(c); }
    return *a >= 0 && *b >= 0 && *a < co->co_nlocals && *b < co->co_nlocals;
}

static int move_plan(IndexedCursor c, PyCodeObject *co, IndexMoves *m, Projection *out) {
    IndexMoves v = {0};
    IndexedCursor start = c;
    if (move_pair(&c, co, &v.load, &v.key) && indexed_take(&c, BINARY_OP, NB_SUBSCR) >= 0 &&
        (v.dest = indexed_take(&c, STORE_FAST, -1)) >= 0 && v.dest < co->co_nlocals)
        v.after_load = c.pos;
    else c = start;
    start = c;
    if (move_pair(&c, co, &v.list, &v.right)) {
        v.negate = indexed_take(&c, UNARY_NEGATIVE, -1) >= 0;
        int a;
        if (indexed_take(&c, BINARY_OP, NB_SUBSCR) >= 0 &&
            move_pair(&c, co, &a, &v.left) && a == v.list &&
            indexed_take(&c, BINARY_OP, NB_SUBSCR) >= 0 && indexed_take(&c, SWAP, 2) >= 0 &&
            scan_pair(&c, v.left) == v.list && indexed_take(&c, STORE_SUBSCR, -1) >= 0 &&
            scan_pair(&c, v.right) == v.list &&
            (!v.negate || indexed_take(&c, UNARY_NEGATIVE, -1) >= 0) &&
            indexed_take(&c, STORE_SUBSCR, -1) >= 0) v.after_swap = c.pos;
    }
    if (!v.after_swap) c = start;
    Projection p = {0};
    if (!projection_parse(c, co, &p)) return 0;
    *out = p;
    *m = v;
    return 1;
}

static int move_index(_PyInterpreterFrame *f, int slot, int negate, Py_ssize_t size, Py_ssize_t *pos) {
    PyObject *key = indexed_local(f, slot);
    if (!scan_int(key)) return 0;
    Py_ssize_t i = PyUnstable_Long_CompactValue((PyLongObject *)key);
    if (negate) i = -i;
    if (i < 0) i += size;
    if (i < 0 || i >= size) return 0;
    *pos = i;
    return 1;
}

static int move_run(_PyInterpreterFrame *f, const IndexMoves *m) {
    _Py_CODEUNIT *base = _PyCode_CODE(_PyFrame_GetCode(f));
    Py_ssize_t i, j;
    if (m->after_load) {
        PyObject *a = indexed_local(f, m->load), *prev = indexed_local(f, m->dest);
        if (!a || !PyList_CheckExact(a) || (prev && !PyLong_CheckExact(prev)) ||
            !move_index(f, m->key, 0, PyList_GET_SIZE(a), &i)) return 0;
        PyObject *value = PyList_GET_ITEM(a, i);
        _PyStackRef old = f->localsplus[m->dest];
        f->localsplus[m->dest] = PyStackRef_FromPyObjectNew(value);
        PyStackRef_XCLOSE(old);
        f->instr_ptr = base + m->after_load;
    }
    if (m->after_swap) {
        PyObject *a = indexed_local(f, m->list);
        if (!a || !PyList_CheckExact(a) ||
            !move_index(f, m->left, 0, PyList_GET_SIZE(a), &i) ||
            !move_index(f, m->right, m->negate, PyList_GET_SIZE(a), &j)) return 0;
        PyObject **items = ((PyListObject *)a)->ob_item;
        PyObject *tmp = items[i];
        items[i] = items[j];
        items[j] = tmp;
        f->instr_ptr = base + m->after_swap;
    }
    return 1;
}

/* Link an initial projection to an existing scan when both lead to
   the same loop head. Exhaustion must be a plain return of None. */
typedef struct {
    IndexedInit init;
    Projection first;
    IndexedSuspension initial;
    int ret;
} GatherInit;

static int gather_init_plan(IndexedCursor c, PyCodeObject *co, IndexedScan *scan,
                            IndexedSuspension *s, GatherInit *plan) {
    if (!s->edge || scan->entry != s->edge || !init_decode(&c, co, &plan->init) ||
        !projection_parse(c, co, &plan->first) || plan->first.pool != plan->init.cell) return 0;
    plan->first.header = -1;
    indexed_suspend_point(c, plan->first.after, &plan->initial);
    if (!plan->initial.resume) return 0;
    c.pos = plan->initial.resume+1;
    if (indexed_take(&c, POP_TOP, 0) < 0 || c.pos != s->edge+2-c.s[2*s->edge+1]) return 0;
    c.pos = scan->header;
    int span = indexed_take(&c, FOR_ITER, -1);
    if (span < 0) return 0;
    c.pos += span;
    if (indexed_take(&c, END_FOR, 0) < 0 || indexed_take(&c, POP_ITER, 0) < 0 ||
        !scan_none(&c, co)) return 0;
    plan->ret = c.pos;
    return indexed_take(&c, RETURN_VALUE, 0) >= 0;
}

#define GATHER_SITES 16
#define GATHER_LIMIT 256

typedef struct {
    PyObject_HEAD
    uint64_t edges[16];
    unsigned long long hits, whole_hits, steps;
    GatherInit *setup;
    IndexedScan scan;
    IndexedSuspension suspension;
    Projection projection;
    IndexMoves moves;
    unsigned long long views, projections;
    int n, expr[GATHER_SITES];
    unsigned long long entries[GATHER_SITES];
} IndexedGather;

/* Peek at the next order without advancing a user iterator. Commit only
   on success, so a declined projection executes its original FOR_ITER. */
static int project_tuple(PyThreadState *ts, _PyInterpreterFrame *f, IndexedGather *p,
                         Projection *q, PyObject **returned) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    PyObject *cell = indexed_local(f, q->pool);
    if (returned && q->fold.ret) {
        if (!cell || !PyCell_Check(cell) || !scan_builtin(ts, f, q->builtin) ||
            !tier0_unobserved(ts, (PyCodeObject *)PyTuple_GET_ITEM(co->co_consts, q->expr))) return 0;
        PyObject *pool = PyCell_GET(cell);
        if ((q->pool == q->fold.item) != (pool == NULL)) return 0;
        unsigned long long steps = 0;
        if (!project_fold(ts, f, &q->fold, &q->source, pool, returned, &steps)) return 0;
        Py_ssize_t n = Py_SIZE(indexed_local(f, q->fold.rows));
        p->steps += steps;
        p->entries[q->site] += steps + n;
        p->projections += n;
        if (q->source.sliced) p->views += n;
        return 1;
    }
    PyObject *order;
    Py_ssize_t *pos = NULL;
    if (q->header >= 0) {
        if (f->stackpointer <= _PyFrame_Stackbase(f)) return 0;
        PyObject *it = PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]);
        PyObject *seq;
        if (Py_TYPE(it) == &PyListIter_Type) {
            _PyListIterObject *cur = (_PyListIterObject *)it;
            seq = (PyObject *)cur->it_seq;
            pos = &cur->it_index;
        } else if (Py_TYPE(it) == &PyTupleIter_Type) {
            _PyTupleIterObject *cur = (_PyTupleIterObject *)it;
            seq = (PyObject *)cur->it_seq;
            pos = &cur->it_index;
        } else return 0;
        if (!seq || *pos < 0 || *pos >= Py_SIZE(seq)) return 0;
        order = PyList_Check(seq) ? PyList_GET_ITEM(seq, *pos) : PyTuple_GET_ITEM(seq, *pos);
        PyObject *prev = indexed_local(f, q->outer);
        if (prev && Py_REFCNT(prev) == 1 && !indexed_plain(prev)) return 0;
    } else order = indexed_local(f, q->source.slot);
    IndexView view;
    if (!index_view(f, &q->source, order, GATHER_LIMIT, &view)) return 0;
    /* Decline oversized orders before probing the builtin and generator. */
    if (!cell || !PyCell_Check(cell) || !scan_builtin(ts, f, q->builtin) ||
        !tier0_unobserved(ts, (PyCodeObject *)PyTuple_GET_ITEM(co->co_consts, q->expr))) return 0;
    PyObject *result = index_tuple(PyCell_GET(cell), &view);
    if (!result) {
        if (PyErr_Occurred()) PyErr_Clear();
        return 0;
    }
    if (pos) {
        ++*pos;
        _PyStackRef old = f->localsplus[q->outer];
        f->localsplus[q->outer] = PyStackRef_FromPyObjectNew(order);
        PyStackRef_XCLOSE(old);
    }
    if (returned) *returned = result;
    else *f->stackpointer++ = PyStackRef_FromPyObjectSteal(result);
    f->instr_ptr = _PyCode_CODE(co) + q->after;
    p->entries[q->site] += view.count + 1;
    ++p->projections;
    p->views += q->source.sliced;
    return 1;
}

static PyObject *projection_count(IndexedGather *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->projections);
}
static PyObject *gather_whole_hits(IndexedGather *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(ignored ? p->steps : p->whole_hits);
}
static PyObject *gather_views(IndexedGather *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->views);
}

static PyObject *gather_hits(IndexedGather *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->hits);
}

static PyObject *gather_fused(IndexedGather *p, void *ignored) {
    PyObject *items = PyTuple_New(p->n);
    if (!items) return NULL;
    for (int i = 0; i < p->n; ++i) {
        PyObject *item = Py_BuildValue("(iK)", p->expr[i], p->entries[i]);
        if (!item) { Py_DECREF(items); return NULL; }
        PyTuple_SET_ITEM(items, i, item);
    }
    return items;
}

static PyObject *scan_steps(IndexedGather *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->scan.steps);
}

static PyObject *gather_suspensions(IndexedGather *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(ignored ? p->suspension.resumes :
        p->suspension.yields + (p->setup ? p->setup->initial.yields : 0));
}

static PyGetSetDef gather_getset[] = {
    {"native_yields", (getter)gather_suspensions, NULL, NULL, NULL},
    {"native_resumes", (getter)gather_suspensions, NULL, NULL, (void *)1},
    {"stream_steps", (getter)gather_whole_hits, NULL, NULL, (void *)1},
    {"whole_hits", (getter)gather_whole_hits, NULL, NULL, NULL},
    {"slice_views", (getter)gather_views, NULL, NULL, NULL},
    {"projections", (getter)projection_count, NULL, NULL, NULL},
    {"scan_steps", (getter)scan_steps, NULL, NULL, NULL},
    {"fused_generators", (getter)gather_fused, NULL, NULL, NULL},
    {"hits", (getter)gather_hits, NULL, NULL, NULL}, {NULL}
};
static void gather_free(IndexedGather *p) {
    PyMem_Free(p->setup);
    PyObject_Del(p);
}

static PyTypeObject IndexedGather_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_dealloc = (destructor)gather_free,
    .tp_name = "recompyler.ir.IndexedGather",
    .tp_basicsize = sizeof(IndexedGather),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_getset = gather_getset,
};

/* All reads precede the first append. In particular, a bad index later
   in the sequence must raise from its original Python instruction. */
static int gather_tail(PyObject *out, PyObject *pool, PyObject *it) {
    PyObject *keys = NULL;
    Py_ssize_t *cursor = NULL;
    _PyRangeIterObject *range = NULL;
    int64_t start = 0, step = 0, count;
    if (Py_TYPE(it) == &PyRangeIter_Type) {
        range = (_PyRangeIterObject *)it;
        start = range->start;
        step = range->step;
        count = range->len;
    } else {
        if (Py_TYPE(it) == &PyListIter_Type) {
            _PyListIterObject *seq = (_PyListIterObject *)it;
            keys = (PyObject *)seq->it_seq;
            cursor = &seq->it_index;
        } else if (Py_TYPE(it) == &PyTupleIter_Type) {
            _PyTupleIterObject *seq = (_PyTupleIterObject *)it;
            keys = (PyObject *)seq->it_seq;
            cursor = &seq->it_index;
        } else return 0;
        if (!keys || keys == out || *cursor < 0 ||
            (!PyList_CheckExact(keys) && !PyTuple_CheckExact(keys))) return 0;
        count = Py_SIZE(keys) - *cursor;
    }
    if (count < 2) return 0;
    /* Bound time between interpreter polls even for a very long input. */
    if (count > GATHER_LIMIT) count = GATHER_LIMIT;

    PyObject *values[GATHER_LIMIT];
    Py_ssize_t offset = cursor ? *cursor : 0;
    for (int j = 0; j < count; ++j) {
        int64_t i = start + step*j;
        values[j] = indexed_lookup(pool, keys, offset + j, &i);
        if (!values[j]) return 0;
    }

    /* This fork only supports the GIL build. As in its list_resize,
       ob_item belongs to PyMem. Reserve once before changing any
       reference or cursor. Nothing after this point can call Python. */
    PyListObject *list = (PyListObject *)out;
    Py_ssize_t old = PyList_GET_SIZE(out);
    if (old > PY_SSIZE_T_MAX / (2 * sizeof(PyObject *)) - GATHER_LIMIT) return 0;
    Py_ssize_t length = old + (Py_ssize_t)count;
    if (list->allocated < length) {
        Py_ssize_t capacity = old > GATHER_LIMIT ? length + (length >> 3) : length;
        PyObject **items = PyMem_Realloc(list->ob_item, (size_t)capacity * sizeof(*items));
        if (!items) return 0;
        list->ob_item = items;
        list->allocated = capacity;
    }
    for (int j = 0; j < count; ++j) list->ob_item[old+j] = Py_NewRef(values[j]);
    Py_SET_SIZE(list, length);
    if (range) {
        range->len -= (long)count;
        if (range->len) range->start = (long)(start + step*count);
    }
    else *cursor += (Py_ssize_t)count;
    return (int)count;
}

static int gather_dispatch(PyThreadState *ts, _PyInterpreterFrame *f, int event,
                           PyObject *owner, PyObject **result) {
    IndexedGather *p = (IndexedGather *)owner;
    PyCodeObject *co = _PyFrame_GetCode(f);
    if (ts->current_frame != f || f->frame_obj || ts->py_recursion_remaining < 8)
        return Py_RP_DECLINE;
    if (event == Py_RP_START) {
        if (f->stackpointer != _PyFrame_Stackbase(f) || !tier0_unobserved(ts, co))
            return Py_RP_DECLINE;
        if (p->setup) {
            if (f->owner != FRAME_OWNED_BY_GENERATOR || !init_run(ts, f, &p->setup->init))
                return Py_RP_DECLINE;
            if (!project_tuple(ts, f, p, &p->setup->first, NULL)) return Py_RP_CONTINUE;
            ++p->hits;
            ++p->whole_hits;
            ++g_rc_native_entries;
            ++g_rc_native_completions;
            return indexed_suspend(f, &p->setup->initial, result);
        }
        if (p->scan.ret) {
            if (!scan_whole(ts, f, &p->scan, result)) return Py_RP_DECLINE;
            p->steps = p->scan.steps;
        } else if (!p->projection.whole || !project_tuple(ts, f, p, &p->projection, result)) return Py_RP_DECLINE;
        ++p->whole_hits;
        ++p->hits;
        ++g_rc_native_entries;
        ++g_rc_native_completions;
        return Py_RP_RETURN;
    }
    Py_ssize_t pc = f->instr_ptr - _PyCode_CODE(co);
    int resumed = event == Py_RP_RESUME;
    int initial_resume = resumed && p->setup && pc == p->setup->initial.resume;
    if (resumed) {
        if ((!initial_resume && pc != p->suspension.resume) || f->owner != FRAME_OWNED_BY_GENERATOR ||
            f->stackpointer != _PyFrame_Stackbase(f)+(initial_resume ? 1 : 2) ||
            PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]) != Py_None ||
            (!initial_resume && Py_TYPE(PyStackRef_AsPyObjectBorrow(f->stackpointer[-2])) != &PyRangeIter_Type) ||
            (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            return Py_RP_DECLINE;
        pc = p->suspension.edge;
    } else if (event != Py_RP_BACKEDGE) return Py_RP_DECLINE;
    if (pc < 0 || pc >= 1024) return Py_RP_DECLINE;
    if (p->scan.edges[pc >> 6] & (1ULL << (pc & 63))) {
        _PyStackRef sent, iterator;
        if (resumed) {
            sent = *--f->stackpointer;
            if (!initial_resume) iterator = *--f->stackpointer;
        }
        if (!scan_run(ts, f, &p->scan, (int)pc)) {
            if (resumed) {
                if (!initial_resume) *f->stackpointer++ = iterator;
                *f->stackpointer++ = sent;
            }
            return Py_RP_DECLINE;
        }
        if (resumed) {
            PyStackRef_CLOSE(sent);
            if (!initial_resume) PyStackRef_CLOSE(iterator);
            ++p->suspension.resumes;
        }
        int projected = p->projection.after && f->instr_ptr == _PyCode_CODE(co) + p->scan.other &&
                        move_run(f, &p->moves) && project_tuple(ts, f, p, &p->projection, NULL);
        ++p->hits;
        ++g_rc_native_entries;
        ++g_rc_native_completions;
        if (projected) {
            if (resumed && p->setup) ++p->whole_hits;
            return indexed_suspend(f, &p->suspension, result);
        }
        if (resumed && p->setup && f->instr_ptr == _PyCode_CODE(co)+p->scan.header &&
            f->stackpointer == _PyFrame_Stackbase(f)+1) {
            PyObject *it = PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]);
            if (Py_IS_TYPE(it, &PyRangeIter_Type) && !((_PyRangeIterObject *)it)->len) {
                _PyStackRef exhausted = *--f->stackpointer;
                PyStackRef_CLOSE(exhausted);
                f->instr_ptr = _PyCode_CODE(co)+p->setup->ret;
                *result = Py_NewRef(Py_None);
                ++p->whole_hits;
                return Py_RP_RETURN;
            }
        }
        return Py_RP_CONTINUE;
    }
    if (p->projection.edges[pc >> 6] & (1ULL << (pc & 63))) {
        if (!project_tuple(ts, f, p, &p->projection, NULL)) return Py_RP_DECLINE;
        ++p->hits;
        ++g_rc_native_entries;
        ++g_rc_native_completions;
        return indexed_suspend(f, &p->suspension, result);
    }
    if (!(p->edges[pc >> 6] & (1ULL << (pc & 63))) ||
        f->stackpointer - _PyFrame_Stackbase(f) < 2) return Py_RP_DECLINE;
    PyObject *out = PyStackRef_AsPyObjectBorrow(f->stackpointer[-2]);
    PyObject *obj = PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]);
    if (!PyList_CheckExact(out) || Py_REFCNT(out) != 1 || (PyList_GET_SIZE(out)-1) % (GATHER_LIMIT+1) != 0 ||
        !PyGen_CheckExact(obj) || Py_REFCNT(obj) != 1) return Py_RP_DECLINE;
    PyGenObject *gen = (PyGenObject *)obj;
    _PyInterpreterFrame *inner = &gen->gi_iframe;
    if (gen->gi_frame_state != FRAME_SUSPENDED || gen->gi_weakreflist || inner->frame_obj)
        return Py_RP_DECLINE;
    PyCodeObject *child = _PyFrame_GetCode(inner);
    int site = 0;
    while (site < p->n && PyTuple_GET_ITEM(co->co_consts, p->expr[site]) != (PyObject *)child)
        ++site;
    if (site == p->n || !tier0_unobserved(ts, child) ||
        inner->stackpointer != _PyFrame_Stackbase(inner) + 1) return Py_RP_DECLINE;
    PyObject *cell = indexed_local(inner, 2);
    PyObject *pool = cell && PyCell_Check(cell) ? PyCell_GET(cell) : NULL;
    PyObject *it = indexed_local(inner, 0);
    PyObject *first = indexed_local(inner, 1);
    if (!pool || pool == out || (!PyTuple_CheckExact(pool) && !PyList_CheckExact(pool)) ||
        !first || !PyLong_CheckExact(first) || !it || Py_REFCNT(it) != 2 ||
        it != PyStackRef_AsPyObjectBorrow(inner->stackpointer[-1])) return Py_RP_DECLINE;
    int consumed = gather_tail(out, pool, it);
    if (!consumed) return Py_RP_DECLINE;
    p->entries[site] += consumed;
    ++p->hits;
    ++g_rc_native_entries;
    ++g_rc_native_completions;
    /* Normal FOR_ITER resumes the generator for exhaustion or the next chunk. */
    f->instr_ptr -= 3;
    return Py_RP_CONTINUE;
}

static PyObject *install_indexed_gather(PyObject *module, PyObject *fn) {
    if (!PyFunction_Check(fn)) Py_RETURN_NONE;
    PyCodeObject *co = (PyCodeObject *)PyFunction_GET_CODE(fn);
    if (Py_SIZE(co) > 1024 || co->co_stacksize < 3 ||
        co->co_flags & (CO_COROUTINE | CO_ASYNC_GENERATOR)) Py_RETURN_NONE;
    if (PyType_Ready(&IndexedGather_Type) < 0) return NULL;
    PyObject *raw = PyCode_GetCode(co);
    if (!raw) return NULL;
    const unsigned char *s = (unsigned char *)PyBytes_AS_STRING(raw);
    uint64_t edges[16] = {0};
    IndexedScan scan = {0};
    int extended = 0;
    for (int i = 0; i < Py_SIZE(co); ++i)
        if (s[2*i] == EXTENDED_ARG) extended = 1;
    int found = 0, only = -1, repeated = 0, hot = -1;
    for (int i = 0; i < Py_SIZE(co); ++i) {
        if (s[2*i] != FOR_ITER || (i && s[2*i-2] == EXTENDED_ARG)) continue;
        IndexedCursor c = {s, i, (int)Py_SIZE(co)};
        if (!extended && !scan.count) scan_plan(c, co, &scan);
        if (indexed_take(&c, FOR_ITER, 3) >= 0 && indexed_take(&c, LIST_APPEND, 2) >= 0 &&
            indexed_take(&c, JUMP_BACKWARD, 5) >= 0 && indexed_take(&c, END_FOR, -1) >= 0 &&
            indexed_take(&c, POP_ITER, -1) >= 0 && indexed_take(&c, CALL_INTRINSIC_1, 6) >= 0) {
            int pc = i + 3;
            edges[pc >> 6] |= 1ULL << (pc & 63);
            ++found;
            only = pc;
            /* Prefer a single recurring site over one-off setup gathers.
               This also skips native dispatch on unrelated loop edges. */
            for (int j = c.pos; j < Py_SIZE(co); ++j) {
                if (s[2*j] == JUMP_BACKWARD && j+2-s[2*j+1] <= i) {
                    ++repeated;
                    hot = pc;
                    break;
                }
            }
        }
    }
    if (!extended && scan.count) scan_outer((IndexedCursor){s, 0, (int)Py_SIZE(co)}, co, &scan);
    Projection proj = {0};
    IndexMoves moves = {0};
    if (!extended && found) {
        if (scan.count && scan.compare >= 0) {
            if (move_plan((IndexedCursor){s, scan.other, (int)Py_SIZE(co)}, co, &moves, &proj))
                proj.header = -1;
        } else if (!scan.count && !projection_entry((IndexedCursor){s, 0, (int)Py_SIZE(co)}, co, &proj)
                   && !projection_reduction((IndexedCursor){s, 0, (int)Py_SIZE(co)}, co, &proj)) {
            for (int i = 0; i < Py_SIZE(co); ++i) {
                if (s[2*i] == FOR_ITER && projection_loop(
                        (IndexedCursor){s, i, (int)Py_SIZE(co)}, co, &proj)) break;
            }
        }
    }
    IndexedSuspension suspension = {0};
    if ((co->co_flags & CO_GENERATOR) && proj.after)
        indexed_suspend_point((IndexedCursor){s, 0, (int)Py_SIZE(co)}, proj.after, &suspension);
    GatherInit setup = {0};
    int initial = gather_init_plan((IndexedCursor){s, 0, (int)Py_SIZE(co)}, co,
                                   &scan, &suspension, &setup);
    Py_DECREF(raw);
    if (!found && !scan.count) Py_RETURN_NONE;
    IndexedGather *p = PyObject_New(IndexedGather, &IndexedGather_Type);
    if (!p) return NULL;
    p->setup = NULL;
    p->scan = scan;
    p->suspension = suspension;
    p->projection = (Projection){0};
    p->moves = moves;
    p->views = p->projections = 0;
    p->n = 0;
    p->hits = p->whole_hits = p->steps = 0;
    memcpy(p->edges, edges, sizeof(edges));
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(co->co_consts) && p->n < GATHER_SITES; ++i) {
        PyObject *child = PyTuple_GET_ITEM(co->co_consts, i);
        int binary;
        if (PyCode_Check(child) && indexed_expr((PyCodeObject *)child, &binary) && binary == -1) {
            if (initial && setup.first.expr == i) {
                setup.first.site = p->n;
                p->setup = PyMem_Malloc(sizeof(setup));
                if (p->setup) *p->setup = setup;
            }
            if (proj.after && proj.expr == i) {
                proj.site = p->n;
                p->projection = proj;
            }
            p->expr[p->n] = (int)i;
            p->entries[p->n++] = 0;
        }
        if (PyErr_Occurred()) { Py_DECREF(p); return NULL; }
    }
    if (!scan.count && (!found || !p->n)) { Py_DECREF(p); Py_RETURN_NONE; }
    int events = Py_RP_BACKEDGE;
    if (!p->projection.after) { PyMem_Free(p->setup); p->setup = NULL; }
    if (p->setup || p->projection.whole || scan.ret) events |= Py_RP_START;
    if (p->projection.after && suspension.edge && suspension.edge == scan.entry)
        events |= Py_RP_RESUME;
    PyObject *handle = PyUnstable_RPCode_SetNative(co, gather_dispatch, (PyObject *)p, events);
    Py_DECREF(p);
    if (handle && handle != Py_None && !scan.count && !p->projection.after && (found == 1 || repeated == 1)) {
        int offset = 2 * (found == 1 ? only : hot);
        PyObject *ok = PyObject_CallMethod(handle, "restrict_backedge", "i", offset);
        if (!ok) { Py_DECREF(handle); return NULL; }
        Py_DECREF(ok);
    }
    return handle;
}
