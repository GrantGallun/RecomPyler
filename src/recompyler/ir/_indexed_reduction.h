/* Fuse an immediately consumed indexed expression at a real FOR_ITER
   backedge. CPython still owns the outer iterator, branches and yields.
   No frame or globals are captured by the plan. CPython 3.14 wordcode. */
#include "internal/pycore_dict.h"
#include <opcode.h>
#include "_indexed_dependencies.h"

typedef struct {
    int slot;  /* -1 for a constant, -2 for an omitted bound */
    Py_ssize_t value;
    int op, rhs_slot;
    Py_ssize_t rhs_value;
} IndexBound;

typedef struct {
    int slot, sliced;
    IndexBound start, stop, step;
} IndexSource;

/* One bounded stream, optionally zipped with a second. An assigned
   slice remains a real snapshot for later Python reads and frame inspection. */
typedef struct {
    IndexSource right;
    int local, sink, dest, item, other, base, key, op;
} ViewFlow;

typedef struct {
    int rows, acc, seed, header, end, item, hash, count, update, combine, ret;
    int64_t keys[2];
} ProjectionFold;

typedef struct {
    int resume, edge;
    unsigned long long yields, resumes;
} IndexedSuspension;

typedef struct {
    PyObject_HEAD
    IndexedSuspension suspension;
    RcDepStats deps;
    IndexedMemo memo;
    struct CallFold *call;
    ProjectionFold fold;
    int counter_module, counter_type, counter_sort;
    int pair_range, pair_len, pair_tuple, pair_hash, pair_count, pair_trim, pair_ret;
    int header, after, exhausted, cell, prefix, binary, expr, distinct, gather;
    IndexSource source;
    int consumers, names[2], kinds[2];
    ViewFlow flow;
    unsigned long long views, shared, bound, steps, view_reads, reused_views, repair_windows;
    unsigned long long folded_calls, retained_calls, reused_helper_calls, indexed_windows;
    unsigned long long projected_calls, reused_calls, materialized_pairs, checked_pairs, prefix_pairs;
    PyObject *builtin_name, *set_name;
    uint64_t edges[16];
    int outer, seed, float_seed, pair_op, update, subscript;
    int method, assigns_receiver;
    unsigned int declined_version;
    struct PredicateWalk *walk;
    struct Recurrence *recurrence;
    struct WindowTail *windows;
    struct IndexedFilter *filter;
    int second_expr;
    unsigned long long second_entries;
    unsigned long long hits, fused_entries, whole_hits;
} IndexedReduction;

/* A commit records completed work, independently of the next frame
   action. In particular, a partial loop may commit and then decline at
   the original backedge so the interpreter services its pending event. */
static inline void indexed_commit(IndexedReduction *p, unsigned long long steps, int whole) {
    p->steps += steps;
    ++p->hits;
    p->whole_hits += whole;
    ++g_rc_native_entries;
    ++g_rc_native_completions;
}

static void indexed_free(IndexedReduction *p) {
    indexed_forget(&p->memo);
    PyMem_Free(p->call);
    PyMem_Free(p->filter);
    PyMem_Free(p->windows);
    PyMem_Free(p->walk);
    PyMem_Free(p->recurrence);
    Py_XDECREF(p->builtin_name);
    Py_XDECREF(p->set_name);
    PyObject_Del(p);
}

static PyObject *indexed_hits(IndexedReduction *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(ignored ? p->whole_hits : p->hits);
}

static PyObject *indexed_fused(IndexedReduction *p, void *ignored) {
    if (p->expr < 0 || p->second_expr >= 0) Py_RETURN_NONE;
    return Py_BuildValue("(iK)", p->expr, p->fused_entries);
}

static PyObject *indexed_fused_sites(IndexedReduction *p, void *ignored) {
    if (p->second_expr < 0) return PyTuple_New(0);
    return Py_BuildValue("((iK)(iK))", p->expr, p->fused_entries, p->second_expr, p->second_entries);
}

static PyObject *indexed_views(IndexedReduction *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->views);
}

static PyObject *indexed_shared(IndexedReduction *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->shared);
}

static PyObject *indexed_bound(IndexedReduction *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->bound);
}

static PyObject *indexed_steps(IndexedReduction *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->steps);
}

static PyObject *indexed_suspensions(IndexedReduction *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(ignored ? p->suspension.resumes : p->suspension.yields);
}

static PyObject *indexed_view_work(IndexedReduction *p, void *which) {
    unsigned long long counts[] = {p->view_reads, p->reused_views, p->repair_windows, p->indexed_windows};
    return PyLong_FromUnsignedLongLong(counts[(uintptr_t)which]);
}

static PyObject *indexed_demand_work(IndexedReduction *p, void *which) {
    unsigned long long counts[] = {p->projected_calls, p->reused_calls, p->materialized_pairs, p->checked_pairs, p->prefix_pairs,
                                   p->folded_calls, p->reused_helper_calls, p->retained_calls};
    return PyLong_FromUnsignedLongLong(counts[(uintptr_t)which]);
}

static PyObject *indexed_dep_stats(IndexedReduction *p, void *which) {
    return PyLong_FromUnsignedLongLong(rc_dep_stat(&p->deps, which));
}

static PyGetSetDef indexed_getset[] = {
    RC_DEP_COUNTERS(indexed_dep_stats),
    {"projected_calls", (getter)indexed_demand_work, NULL, NULL, NULL},
    {"reused_calls", (getter)indexed_demand_work, NULL, NULL, (void *)1},
    {"materialized_pairs", (getter)indexed_demand_work, NULL, NULL, (void *)2},
    {"checked_pairs", (getter)indexed_demand_work, NULL, NULL, (void *)3},
    {"prefix_pairs", (getter)indexed_demand_work, NULL, NULL, (void *)4},
    {"folded_calls", (getter)indexed_demand_work, NULL, NULL, (void *)5},
    {"reused_helper_calls", (getter)indexed_demand_work, NULL, NULL, (void *)6},
    {"retained_calls", (getter)indexed_demand_work, NULL, NULL, (void *)7},
    {"view_reads", (getter)indexed_view_work, NULL, NULL, NULL},
    {"reused_views", (getter)indexed_view_work, NULL, NULL, (void *)1},
    {"repair_windows", (getter)indexed_view_work, NULL, NULL, (void *)2},
    {"indexed_windows", (getter)indexed_view_work, NULL, NULL, (void *)3},
    {"native_yields", (getter)indexed_suspensions, NULL, NULL, NULL},
    {"native_resumes", (getter)indexed_suspensions, NULL, NULL, (void *)1},
    {"bound_views", (getter)indexed_bound, NULL, NULL, NULL},
    {"stream_steps", (getter)indexed_steps, NULL, NULL, NULL},
    {"shared_views", (getter)indexed_shared, NULL, NULL, NULL},
    {"slice_views", (getter)indexed_views, NULL, NULL, NULL},
    {"fused_generators", (getter)indexed_fused_sites, NULL, NULL, NULL},
    {"fused_generator", (getter)indexed_fused, NULL, NULL, NULL},
    {"whole_hits", (getter)indexed_hits, NULL, NULL, (void *)1},
    {"hits", (getter)indexed_hits, NULL, NULL, NULL}, {NULL}
};
static PyTypeObject IndexedReduction_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir.IndexedReduction",
    .tp_basicsize = sizeof(IndexedReduction),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_dealloc = (destructor)indexed_free,
    .tp_getset = indexed_getset,
};

typedef struct { const unsigned char *s; int pos, end; } IndexedCursor;

/* Cache words are part of the instruction, never candidate operands. */
static int indexed_take(IndexedCursor *c, int op, int arg) {
    int width = op == LOAD_ATTR ? 10 : op == UNPACK_SEQUENCE || op == LOAD_SUPER_ATTR ? 2 :
                op == LOAD_GLOBAL || op == STORE_ATTR ? 5 : op == CALL ? 4 : op == BINARY_OP ? 6 :
                op == TO_BOOL ? 4 : op == FOR_ITER || op == JUMP_BACKWARD ||
                op == STORE_SUBSCR || op == COMPARE_OP || op == POP_JUMP_IF_FALSE ||
                op == POP_JUMP_IF_TRUE || op == POP_JUMP_IF_NONE || op == POP_JUMP_IF_NOT_NONE ? 2 : 1;
    int k = c->pos;
    if (k + width > c->end || c->s[2*k] != op ||
        (arg >= 0 && c->s[2*k+1] != arg)) return -1;
    c->pos += width;
    return c->s[2*k+1];
}
static int indexed_fast(IndexedCursor *c) {
    int i = indexed_take(c, LOAD_FAST_BORROW, -1);
    return i < 0 ? indexed_take(c, LOAD_FAST, -1) : i;
}
#include "_indexed_view.h"

static int indexed_global(IndexedCursor *c, PyCodeObject *co, const char *name) {
    int arg = indexed_take(c, LOAD_GLOBAL, -1);
    if (arg < 0 || !(arg & 1) || (arg >> 1) >= PyTuple_GET_SIZE(co->co_names)) return 0;
    return PyUnicode_CompareWithASCIIString(PyTuple_GET_ITEM(co->co_names, arg >> 1), name) == 0;
}

static int indexed_operation(IndexedCursor *c, int index, int *binary) {
    *binary = -1;
    int operand = indexed_fast(c);
    if (operand < 0) return 1;
    if (operand != index) return 0;
    *binary = indexed_take(c, BINARY_OP, -1);
    switch (*binary) {
        case NB_ADD: case NB_SUBTRACT: case NB_MULTIPLY:
        case NB_XOR: case NB_AND: case NB_OR: return 1;
        default: return 0;
    }
}

/* Exactly one yield per index. Expressions are row[i] with an optional
   integer operation on i. Decline filters, extra calls and other operands. */
static int indexed_expr(PyCodeObject *co, int *binary) {
    if (!(co->co_flags & CO_GENERATOR) || co->co_nfreevars != 1 ||
        co->co_nlocals != 2 || co->co_ncellvars || co->co_argcount != 1) return 0;
    PyObject *raw = PyCode_GetCode(co);
    if (!raw) return 0;
    IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(co)};
    int ok = 0;
    if (indexed_take(&c, COPY_FREE_VARS, 1) < 0 || indexed_take(&c, RETURN_GENERATOR, -1) < 0 ||
        indexed_take(&c, POP_TOP, -1) < 0 || indexed_take(&c, RESUME, 0) < 0 ||
        indexed_fast(&c) != 0) goto done;
    int header = c.pos, span = indexed_take(&c, FOR_ITER, -1);
    if (span < 0 || indexed_take(&c, STORE_FAST, 1) < 0 ||
        indexed_take(&c, LOAD_DEREF, 2) < 0 || indexed_fast(&c) != 1 ||
        indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0) goto done;
    if (!indexed_operation(&c, 1, binary)) goto done;
    if (indexed_take(&c, YIELD_VALUE, 0) < 0 || indexed_take(&c, RESUME, -1) < 0 ||
        indexed_take(&c, POP_TOP, -1) < 0 || indexed_take(&c, JUMP_BACKWARD, c.pos+2-header) < 0 ||
        c.pos != header+2+span || indexed_take(&c, END_FOR, -1) < 0 ||
        indexed_take(&c, POP_ITER, -1) < 0) goto done;
    int ret = indexed_take(&c, LOAD_CONST, -1);
    ok = ret >= 0 && ret < PyTuple_GET_SIZE(co->co_consts) &&
         PyTuple_GET_ITEM(co->co_consts, ret) == Py_None && indexed_take(&c, RETURN_VALUE, -1) >= 0;
done:
    Py_DECREF(raw);
    return ok;
}

/* PEP 709 inlines the comprehension. Prove the temporary list flows
   directly to the builtin and the induction local is saved/restored. */
static int indexed_comprehension(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    p->expr = -1;
    if (!index_source(&c, co, &p->source, p->cell) ||
        indexed_take(&c, GET_ITER, -1) < 0) return 0;
    int index = indexed_take(&c, LOAD_FAST_AND_CLEAR, -1);
    if (index < 0 || index >= co->co_nlocals || index == p->cell ||
        indexed_take(&c, SWAP, 2) < 0 || indexed_take(&c, BUILD_LIST, 0) < 0 ||
        indexed_take(&c, SWAP, 2) < 0) return 0;
    int header = c.pos;
    int span = indexed_take(&c, FOR_ITER, -1);
    if (span < 0) return 0;
    int pair = indexed_take(&c, STORE_FAST_LOAD_FAST, -1);
    if (pair >= 0) {
        if ((pair >> 4) != index || (pair & 15) != p->cell) return 0;
    } else if (indexed_take(&c, STORE_FAST, index) < 0 || indexed_fast(&c) != p->cell) return 0;
    if (indexed_fast(&c) != index || indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0 ||
        !indexed_operation(&c, index, &p->binary) || (p->gather && p->binary != -1) ||
        indexed_take(&c, LIST_APPEND, 2) < 0 ||
        indexed_take(&c, JUMP_BACKWARD, c.pos+2-header) < 0 || c.pos != header+2+span ||
        indexed_take(&c, END_FOR, -1) < 0 || indexed_take(&c, POP_ITER, -1) < 0 ||
        indexed_take(&c, SWAP, 2) < 0 || indexed_take(&c, STORE_FAST, index) < 0 ||
        indexed_take(&c, CALL, 1) < 0 || (p->distinct && indexed_take(&c, CALL, 1) < 0)) return 0;
    p->after = c.pos;
    return c.pos < p->exhausted;
}

#include "_view_consumers.h"
#include "_indexed_effects.h"
#include "_view_flow.h"
static PyObject *indexed_name(PyCodeObject *co, int key) {
    return (key < 0 || key >= PyTuple_GET_SIZE(co->co_names)) ? NULL : PyTuple_GET_ITEM(co->co_names, key);
}

static Py_ssize_t indexed_field_load(IndexedCursor *c, PyCodeObject *co, PyTypeObject *tp) {
    if (indexed_fast(c) != 0) return 0;
    int attr = indexed_take(c, LOAD_ATTR, -1);
    PyObject *name = attr < 0 || attr & 1 ? NULL : indexed_name(co, attr/2);
    return name ? rc_st_ref_offset(tp, name) : 0;
}

#include "_field_transfer.h"

static int indexed_generator(IndexedCursor *cursor, PyCodeObject *co, int cell, int distinct,
                             IndexSource *source, int *expr, int *binary) {
    IndexedCursor c = *cursor;
    if (indexed_fast(&c) != cell || indexed_take(&c, BUILD_TUPLE, 1) < 0) return 0;
    *expr = indexed_take(&c, LOAD_CONST, -1);
    if (*expr < 0 || *expr >= PyTuple_GET_SIZE(co->co_consts) ||
        indexed_take(&c, MAKE_FUNCTION, 0) < 0 ||
        indexed_take(&c, SET_FUNCTION_ATTRIBUTE, 8) < 0) return 0;
    if (!index_source(&c, co, source, cell) ||
        indexed_take(&c, GET_ITER, -1) < 0 || indexed_take(&c, CALL, 0) < 0 ||
        indexed_take(&c, CALL, 1) < 0 || (distinct && indexed_take(&c, CALL, 1) < 0)) return 0;
    *cursor = c;
    PyObject *child = PyTuple_GET_ITEM(co->co_consts, *expr);
    return PyCode_Check(child) && indexed_expr((PyCodeObject *)child, binary);
}

static int indexed_plan(PyCodeObject *co, IndexedCursor c, IndexedReduction *p) {
    p->header = c.pos;
    int span = indexed_take(&c, FOR_ITER, -1);
    p->exhausted = c.pos + span + 1;
    if (span < 0 || p->exhausted >= c.end || c.s[2*(p->exhausted-1)] != END_FOR ||
        c.s[2*p->exhausted] != POP_ITER) return 0;
    p->cell = indexed_take(&c, STORE_DEREF, -1);
    int local = p->cell < 0;
    if (local) {
        p->cell = indexed_take(&c, STORE_FAST, -1);
        if (p->cell >= co->co_nlocals) return 0;
    }
    if (p->cell < 0 || p->cell >= co->co_nlocalsplus) return 0;
    p->flow = (ViewFlow){.local = -1};
    p->gather = 0;
    if (local && transfer_plan(c, co, p)) return 1;
    if (local && flow_plan(c, co, p)) return 1;
    p->flow = (ViewFlow){.local = -1};
    p->prefix = indexed_fast(&c);
    if (p->prefix >= co->co_nlocals || p->prefix == p->cell) return 0;
    p->gather = 0;
    p->consumers = 0;
    if (local && flow_windows_plan(c, co, p)) return 1;
    if (local && view_plan(c, co, p, 0)) return 1;
    IndexedCursor start = c;
    p->distinct = indexed_global(&c, co, "len");
    if (p->distinct) {
        if (!indexed_global(&c, co, "set")) return 0;
    } else {
        c = start;
        if (!indexed_global(&c, co, "sum")) {
            c = start;
            if (!local || !indexed_global(&c, co, "tuple")) return 0;
            p->gather = 1;
        }
    }
    if (local) return indexed_comprehension(c, co, p);
    if (!indexed_generator(&c, co, p->cell, p->distinct, &p->source, &p->expr, &p->binary))
        return 0;
    p->after = c.pos;
    return c.pos < p->exhausted;
}

static int indexed_names(PyThreadState *ts, PyCodeObject *co, PyObject *g,
                         PyObject *b, IndexedReduction *p) {
    PyObject *original = ts->interp->builtins_copy;
    if (!original || !PyDict_CheckExact(g) || !PyDict_CheckExact(b) ||
        !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) || !DK_IS_UNICODE(((PyDictObject *)b)->ma_keys))
        return 0;
    if (p->consumers) {
        for (int i = 0; i < p->consumers; ++i) {
            if (p->names[i] < 0) continue;
            PyObject *key = PyTuple_GET_ITEM(co->co_names, p->names[i]);
            PyObject *base = PyDict_GetItem(original, key);
            if (!base || PyDict_GetItem(g, key) || PyDict_GetItem(b, key) != base) return 0;
        }
        return 1;
    }
    PyObject *expected = PyDict_GetItem(original, p->builtin_name);
    return expected && !PyDict_GetItem(g, p->builtin_name) &&
        PyDict_GetItem(b, p->builtin_name) == expected &&
        (!p->distinct || (!PyDict_GetItem(g, p->set_name) &&
                          PyDict_GetItem(b, p->set_name) == (PyObject *)&PySet_Type));
}

static int indexed_bindings(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p) {
    return indexed_names(ts, _PyFrame_GetCode(f), f->f_globals, f->f_builtins, p);
}

static PyObject *indexed_local(_PyInterpreterFrame *f, int i) {
    _PyStackRef v = f->localsplus[i];
    return PyStackRef_IsNull(v) ? NULL : PyStackRef_AsPyObjectBorrow(v);
}

/* Dropping the previous row must not execute a user finalizer. */
static int indexed_plain(PyObject *v) {
    if (!v || v == Py_None || PyLong_CheckExact(v)) return 1;
    if ((!PyTuple_CheckExact(v) && !PyList_CheckExact(v)) || Py_SIZE(v) > 256) return 0;
    for (Py_ssize_t i = 0; i < Py_SIZE(v); ++i) {
        PyObject *x = PyTuple_CheckExact(v) ? PyTuple_GET_ITEM(v, i) : PyList_GET_ITEM(v, i);
        if (!PyLong_CheckExact(x)) return 0;
    }
    return 1;
}

/* Both consumers read exact list/tuple rows. With no keys the caller
   supplies a range index. Keep the signed index for arithmetic, even
   when the corresponding row position wraps from the end. */
static inline PyObject *indexed_lookup(PyObject *row, PyObject *keys,
                                       Py_ssize_t offset, int64_t *index) {
    if (keys) {
        PyObject *key = PyTuple_CheckExact(keys) ? PyTuple_GET_ITEM(keys, offset)
                                                : PyList_GET_ITEM(keys, offset);
        if (!flow_int(key, index)) return NULL;
    }
    int64_t pos = *index < 0 ? *index + Py_SIZE(row) : *index;
    if (pos < 0 || pos >= Py_SIZE(row)) return NULL;
    return PyTuple_CheckExact(row) ? PyTuple_GET_ITEM(row, pos) : PyList_GET_ITEM(row, pos);
}

/* The same checked fold serves both entry points. A whole function can
   retain its index view and accumulator without allocating a result per row. */
static int indexed_fold(int binary, int distinct, PyObject *row, IndexView v, int64_t *out) {
    if (!PyTuple_CheckExact(row) && !PyList_CheckExact(row)) return 0;
    int64_t i = v.first, step = v.step, count = v.count;
    int64_t total = 0, seen[256];
    uint64_t occupied[4] = {0};
    for (int64_t k = 0; k < count; ++k, i += step) {
        PyObject *item = indexed_lookup(row, v.keys, v.offset + k*v.stride, &i);
        int64_t value;
        if (!item || !flow_int(item, &value)) return 0;
        /* A compact integer and a Windows range index fit in 30 and 32 bits. */
        switch (binary) {
            case NB_ADD: value += i; break;
            case NB_SUBTRACT: value -= i; break;
            case NB_MULTIPLY: value *= i; break;
            case NB_AND: value &= i; break;
            case NB_OR: value |= i; break;
            case NB_XOR: value ^= i; break;
        }
        if (!distinct) {
            if (!flow_add(NB_ADD, value, &total)) return 0;
            continue;
        }
        unsigned slot = (unsigned)value & 255;
        for (;;) {
            uint64_t bit = 1ULL << (slot & 63);
            if (!(occupied[slot >> 6] & bit)) {
                occupied[slot >> 6] |= bit;
                seen[slot] = value;
                ++total;
                break;
            }
            if (seen[slot] == value) break;
            slot = (slot + 1) & 255;
        }
    }
    *out = total;
    return 1;
}

static PyObject *indexed_reduce(IndexedReduction *p, PyObject *row, _PyInterpreterFrame *f) {
    IndexView v;
    if (!index_view(f, &p->source, indexed_local(f, p->source.slot), 128, &v)) return NULL;
    if (p->gather) {
        if (!PyTuple_CheckExact(row) && !PyList_CheckExact(row)) return NULL;
        return index_tuple(row, &v);
    }
    int64_t total;
    if (!indexed_fold(p->binary, p->distinct, row, v, &total)) return NULL;
    PyObject *result = PyLong_FromLongLong(total);
    /* One PY_START plus one resume for every yielded item, including
       the final resume to exhaustion. Never credit a rejected row. */
    if (result && p->expr >= 0) p->fused_entries += (unsigned long long)v.count + 1;
    return result;
}

#include "_projection_fold.h"
#include "_pair_stream.h"
#include "_indexed_init.h"
#include "_indexed_filter.h"
#include "_pair_count.h"
#include "_window_tail.h"

/* A full entry needs a proof for the prologue and the code after the
   existing slice operation. Keep the backedge for all other shapes and
   for calls with an iterator, unsupported values or a late guard miss. */
static int indexed_outer(PyCodeObject *co, IndexedCursor c, IndexedReduction *p) {
    ViewFlow *flow = &p->flow;
    int generator = !p->consumers && p->expr >= 0;
    int comprehension = !p->consumers && p->expr < 0;
    if (flow->sink == FLOW_COUNT) return counter_plan(c, co, p);
    if (flow->sink == FLOW_WINDOWS) return window_outer(c, co, p);
    if (flow->sink == FLOW_TRANSFER) return transfer_outer(c, co, p);
    if (flow->sink == FLOW_PAIR || flow->sink == FLOW_ZIP_APPEND)
        return pair_plan(c, co, p);
    if (p->gather) {
        c.pos = 0;
        if (p->prefix >= 0 || !projection_head(&c, co, -1, &p->fold) ||
            p->fold.item != p->cell || p->fold.header != p->header ||
            p->source.slot >= co->co_argcount + co->co_kwonlyargcount) return -1;
        c.pos = p->after;
        return projection_tail(c, co, &p->fold, 1) ? p->fold.rows : -1;
    }
    if ((flow->sink && flow->sink != FLOW_ACCUM) ||
        co->co_flags & (CO_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        co->co_nlocalsplus != co->co_nlocals + generator ||
        (!comprehension && PyBytes_GET_SIZE(co->co_exceptiontable))) return -1;
    int args = co->co_argcount + co->co_kwonlyargcount;
    int acc = flow->sink ? flow->dest : p->prefix;
    int temporary = !p->consumers && acc < 0;
    if (!p->consumers && p->source.slot >= args) return -1;
    if ((!temporary && acc < args) || p->cell < args || acc == p->cell ||
        (flow->local >= 0 && (flow->local < args || flow->local == acc)) ||
        (flow->sink && (flow->item < args || (flow->other >= 0 &&
            (flow->other < args || flow->other == flow->local))))) return -1;
    c.pos = 0;
    if (generator && (p->cell != co->co_nlocals || indexed_take(&c, MAKE_CELL, p->cell) < 0))
        return -1;
    if (indexed_take(&c, RESUME, 0) < 0) return -1;
    p->float_seed = -1;
    p->seed = indexed_take(&c, LOAD_SMALL_INT, -1);
    if (p->seed < 0) {
        if (flow->sink || p->consumers != 1 || p->kinds[0] != VIEW_SUM) return -1;
        int k = indexed_take(&c, LOAD_CONST, -1);
        if (k < 0 || k >= PyTuple_GET_SIZE(co->co_consts) ||
            !PyFloat_CheckExact(PyTuple_GET_ITEM(co->co_consts, k))) return -1;
        p->float_seed = k;
    }
    acc = indexed_take(&c, STORE_FAST, acc);
    if (acc < args || acc >= co->co_nlocals || acc == p->cell) return -1;
    int outer = indexed_fast(&c);
    if (outer < 0 || outer >= args || indexed_take(&c, GET_ITER, -1) < 0 ||
        c.pos != p->header) return -1;
    c.pos = p->after;
    p->subscript = -1;
    if (!flow->sink) {
        if (temporary) {
            int tmp = indexed_take(&c, STORE_FAST, -1), lhs, rhs;
            if (tmp < args || tmp >= co->co_nlocals || tmp == acc || tmp == p->cell ||
                !flow_load_pair(&c, &lhs, &rhs) || lhs != acc || rhs != tmp) return -1;
        }
        if (p->consumers && (p->kinds[0] & (VIEW_TUPLE | VIEW_LIST))) {
            p->subscript = indexed_take(&c, LOAD_SMALL_INT, -1);
            if (p->subscript < 0 || indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0) return -1;
        }
        if (p->consumers == 2) {
            p->pair_op = indexed_take(&c, BINARY_OP, -1);
            if (p->pair_op != NB_ADD && p->pair_op != NB_SUBTRACT) return -1;
        }
        p->update = flow_update(&c, acc);
        if (p->update < 0) return -1;
    }
    if (!flow_end(&c, p->header, p->exhausted-1) ||
        indexed_fast(&c) != acc || indexed_take(&c, RETURN_VALUE, -1) < 0) return -1;
    if (comprehension && !flow_cleanup(&c, -1)) return -1;
    return c.pos == c.end ? outer : -1;
}

#include "_call_fold.h"
#include "_view_reuse.h"

static int indexed_term(IndexedReduction *p, _PyInterpreterFrame *f, int64_t *acc, ViewWork *work,
                        unsigned long long *steps) {
    int64_t x;
    if (p->flow.sink) {
        IndexView left, right = {0};
        Py_ssize_t n;
        if (!flow_views(p, f, NULL, &left, &right, &n) ||
            !flow_total(&p->flow, &left, &right, n, acc)) return 0;
        *steps += n;
        return 1;
    }
    if (p->subscript >= 0) {
        /* A nonescaping list/tuple conversion immediately indexed by a
           constant has the same item as the corresponding slice view. */
        IndexView v;
        if (!index_view(f, &p->source, indexed_local(f, p->source.slot), 2048, &v) ||
            !v.keys || p->subscript >= v.count ||
            !flow_int(flow_item(&v, p->subscript), &x)) return 0;
    } else if (!view_term(p, f, work, &x)) return 0;
    return flow_add(p->update, x, acc);
}

/* Match CPython 3.14 sum() on exact floats, including its initial
   integer zero and its compensated final addition. Window sums are
   rounded separately before the ordinary outer addition/subtraction. */
static int indexed_float_term(IndexedReduction *p, _PyInterpreterFrame *f, double *total) {
    PyObject *seq = indexed_local(f, p->source.slot);
    IndexView v;
    if (!seq || !(PyList_CheckExact(seq) || PyTuple_CheckExact(seq)) ||
        !index_view(f, &p->source, seq, 2048, &v)) return 0;
    PyObject **items = PySequence_Fast_ITEMS(seq);
    double hi = 0.0, lo = 0.0;
    for (Py_ssize_t k = 0; k < v.count; ++k) {
        PyObject *value = items[v.offset + k*v.stride];
        if (!PyFloat_CheckExact(value)) return 0;
        double x = PyFloat_AS_DOUBLE(value);
        double sum = hi + x;
        lo += fabs(hi) >= fabs(x) ? (hi - sum) + x : (x - sum) + hi;
        hi = sum;
    }
    if (lo && isfinite(lo)) hi += lo;
    if (p->update == NB_ADD || p->update == NB_INPLACE_ADD) *total += hi;
    else *total -= hi;
    return 1;
}

#include "_method_fold.h"
#include "_sequence_entry.h"

static int indexed_whole(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p,
                         PyObject **result) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    if (p->outer < 0 || ts->current_frame != f || f->frame_obj ||
        f->stackpointer != _PyFrame_Stackbase(f) || ts->py_recursion_remaining < 8 ||
        !tier0_unobserved(ts, co)) return Py_RP_DECLINE;
    PyObject *rows = indexed_local(f, p->outer);
    if (rows && p->flow.sink == FLOW_TRANSFER) return transfer_whole(ts, f, p, rows, result);
    if (!rows || (!PyList_CheckExact(rows) && !PyTuple_CheckExact(rows))) return Py_RP_DECLINE;
    if (p->method >= 0) return method_fold_run(ts, f, p, rows, result);
    if (p->flow.sink == FLOW_OPTIONAL_SUM || p->flow.sink == FLOW_GATHER)
        return ref_entry_run(ts, f, p, rows, result);
    if (p->call) {
        PyObject *local = p->call->local < 0 ? NULL : indexed_local(f, p->call->local);
        if (!call_fold_bind(ts, co, f->f_globals, local, p)) return Py_RP_DECLINE;
    } else if (!indexed_bindings(ts, f, p)) return Py_RP_DECLINE;
    if (p->flow.sink == FLOW_COUNT) return counter_run(ts, f, p, rows, result);
    if (p->windows) return window_whole(ts, f, p, rows, result);
    if (p->pair_ret) return pair_run(ts, f, p, rows, result);
    if (p->gather) {
        unsigned long long steps = 0;
        if (!project_fold(ts, f, &p->fold, &p->source, NULL, result, &steps))
            return Py_RP_DECLINE;
        if (p->source.sliced) p->views += Py_SIZE(rows);
        indexed_commit(p, steps, 1);
        return Py_RP_RETURN;
    }
    if (p->flow.sink == FLOW_DOT) return stream_dot(ts, f, p, rows, result);
    if (p->expr >= 0) {
        PyObject *cell = indexed_local(f, p->cell);
        if (!cell || !PyCell_Check(cell) || PyCell_GET(cell) ||
            !tier0_unobserved(ts, (PyCodeObject *)PyTuple_GET_ITEM(co->co_consts, p->expr)))
            return Py_RP_DECLINE;
    } else if (!PyStackRef_IsNull(f->localsplus[p->cell])) return Py_RP_DECLINE;
    Py_ssize_t count = Py_SIZE(rows);
    IndexView keys = {0};
    if (!p->consumers && count &&
        !index_view(f, &p->source, indexed_local(f, p->source.slot), 128, &keys)) return Py_RP_DECLINE;
    PyObject **items = PySequence_Fast_ITEMS(rows);
    int64_t total = p->seed;
    PyObject *seed = p->float_seed < 0 ? NULL : PyTuple_GET_ITEM(co->co_consts, p->float_seed);
    double real = seed ? PyFloat_AS_DOUBLE(seed) : 0.0;
    ViewWork work = {.rows = count};
    unsigned long long steps = 0;
    /* Only integer scalar folds with checked consumers are value-pure.
       A helper projects its formal parameters onto the caller data slots. */
    PyObject *inputs[INDEX_DEP_ARGS];
    int args = p->call ? p->call->count : co->co_argcount + co->co_kwonlyargcount;
    /* Gate admission on measured reads below. A few wide rows can do
       more work than hundreds of narrow rows. */
    int cache = p->consumers && !p->flow.sink && !seed && p->whole_hits &&
                args > 0 && args <= INDEX_DEP_ARGS && count > 0 && count <= RC_DEP_LIMIT;
    if (cache && p->memo.cooldown) { --p->memo.cooldown; cache = 0; }
    if (cache) {
        for (int i = 0; i < args; ++i) {
            inputs[i] = indexed_local(f, p->call ? p->call->inputs[i] : i);
            if (!inputs[i]) { cache = 0; break; }
        }
    }
    if (cache && p->memo.count) {
        unsigned long long before = p->deps.recomputed;
        if (view_match(ts, p, f, inputs, &work)) {
            if (p->call) p->reused_helper_calls += count - (p->deps.recomputed - before);
            total = p->memo.scalar;
            steps = p->memo.steps;
            goto scalar_done;
        }
        cache = 0;
    }
    for (Py_ssize_t k = 0; k < count; ++k) {
        if (!(k & 255) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            goto discard;
        if (!p->consumers) {
            int64_t term;
            if (!indexed_fold(p->binary, p->distinct, items[k], keys, &term) || !flow_add(p->update, term, &total))
                goto discard;
            continue;
        }
        /* The slice evaluator resolves bounds from fast locals. Restore
           the unbound slot before every exit, without advancing an iterator. */
        _PyStackRef row = PyStackRef_FromPyObjectNew(items[k]);
        f->localsplus[p->cell] = row;
        int ok = seed ? indexed_float_term(p, f, &real) : indexed_term(p, f, &total, &work, &steps);
        f->localsplus[p->cell] = PyStackRef_NULL;
        PyStackRef_CLOSE(row);
        if (!ok) goto discard;
    }
    if (cache && work.reads + work.reused >= 256) {
        int arg = view_editable_arg(p, args);
        int policy = arg < 0 ? INDEX_TRIAL : INDEX_EDITABLE(arg);
        if (indexed_remember(&p->memo, inputs, args, policy)) {
            p->memo.reads = work.reads;
            p->memo.scalar = total;
            p->memo.steps = steps;
        }
    }
scalar_done:
    if (p->call) p->folded_calls += count;
    PyMem_Free(work.prefix);
    PyMem_Free(work.memo);
    *result = seed ? (count ? PyFloat_FromDouble(real) : Py_NewRef(seed)) : PyLong_FromLongLong(total);
    if (!*result) return Py_RP_ERROR;
    p->view_reads += work.reads;
    p->reused_views += work.reused;
    if (!p->consumers) {
        if (p->source.sliced) p->views += count;
        if (p->expr >= 0) p->fused_entries += (unsigned long long)count * (keys.count + 1);
    } else {
        p->views += count * (unsigned long long)(p->flow.sink ? 1 + p->flow.right.sliced : p->consumers);
    }
    if (p->consumers == 2) p->shared += count;
    indexed_commit(p, steps, 1);
    f->instr_ptr = _PyCode_CODE(co) + Py_SIZE(co) - 1;
    return Py_RP_RETURN;
discard:
    PyMem_Free(work.prefix);
    PyMem_Free(work.memo);
    return PyErr_Occurred() ? Py_RP_ERROR : Py_RP_DECLINE;
}

static int indexed_dispatch(PyThreadState *ts, _PyInterpreterFrame *f, int event,
                            PyObject *owner, PyObject **result) {
    IndexedReduction *p = (IndexedReduction *)owner;
    PyCodeObject *co = _PyFrame_GetCode(f);
    _Py_CODEUNIT *base = _PyCode_CODE(co);
    if (p->filter && event != Py_RP_BACKEDGE) return filter_run(ts, f, p, event, result);
    if (event == Py_RP_START) return indexed_whole(ts, f, p, result);
    Py_ssize_t pc = f->instr_ptr - base;
    if (event != Py_RP_BACKEDGE || ts->current_frame != f || f->frame_obj ||
        f->stackpointer != _PyFrame_Stackbase(f) + 1 || ts->py_recursion_remaining < 8 ||
        pc < 0 || pc >= 1024 || !(p->edges[pc >> 6] & (1ULL << (pc & 63))) ||
        (!p->consumers && !indexed_bindings(ts, f, p))) return Py_RP_DECLINE;
    PyObject *it = PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]);
    if (p->flow.sink == FLOW_TRANSFER) return transfer_run(ts, f, p, it);
    if (p->flow.sink == FLOW_WINDOWS) return flow_windows(ts, f, p, it);
    if (!PyGen_CheckExact(it) && Py_TYPE(it) != &PyListIter_Type && Py_TYPE(it) != &PyTupleIter_Type &&
        !(p->consumers && Py_TYPE(it) == &PyRangeIter_Type))
        return Py_RP_DECLINE;

    /* FOR_ITER is the only effect before committing a reduction. The
       producer may run arbitrary Python, so recheck everything afterwards.
       Never restart an iterator after requesting the next item. */
    f->instr_ptr = base + p->header;
    if (Py_EnterRecursiveCall(" while advancing an indexed reduction")) return Py_RP_ERROR;
    PyObject *row = PyIter_Next(it);
    Py_LeaveRecursiveCall();
    if (!row) {
        if (PyErr_Occurred()) return Py_RP_ERROR;
        return indexed_resume(f, p, INDEX_EXHAUSTED, NULL);
    }
    PyObject *cell = indexed_local(f, p->cell);
    PyObject *prefix = p->prefix < 0 ? NULL : indexed_local(f, p->prefix);
    PyObject *value = NULL, *extra = NULL;
    int local = p->expr < 0;
    int safe_local = local && ((p->consumers && cell && Py_REFCNT(cell) > 1) || indexed_plain(cell));
    if ((local ? safe_local : (cell && PyCell_Check(cell) && indexed_plain(PyCell_GET(cell)))) &&
        (p->prefix < 0 || (prefix && PyLong_CheckExact(prefix))) &&
        !f->frame_obj && ts->py_recursion_remaining >= 8 && tier0_unobserved(ts, co) &&
        (local || tier0_unobserved(ts, (PyCodeObject *)PyTuple_GET_ITEM(co->co_consts, p->expr))) &&
        indexed_bindings(ts, f, p)) {
        if (p->consumers) {
            /* Install the loop variable before resolving window bounds.
               A decline resumes immediately after STORE_FAST. */
            _PyStackRef old = f->localsplus[p->cell];
            f->localsplus[p->cell] = PyStackRef_FromPyObjectSteal(row);
            PyStackRef_XCLOSE(old);
            PyObject *snapshot = p->flow.local < 0 ? NULL : flow_snapshot(p, f);
            int done = 0;
            if (p->flow.local < 0 || snapshot) {
                if (p->flow.sink) {
                    done = flow_execute(p, f, snapshot);
                    if (done < 0) { Py_XDECREF(snapshot); return Py_RP_ERROR; }
                } else {
                    value = view_evaluate(p, f, snapshot, &extra);
                    done = value != NULL;
                }
            }
            if (!done) {
                Py_XDECREF(snapshot);
                if (PyErr_Occurred()) PyErr_Clear();
                return indexed_resume(f, p, INDEX_BOUND, NULL);
            }
            if (snapshot) {
                flow_set(f, p->flow.local, snapshot);
                ++p->bound;
            }
            if (p->flow.sink) {
                p->views += (p->flow.local < 0) + p->flow.right.sliced;
                f->instr_ptr = base + p->after;
                indexed_commit(p, 0, 0);
                return Py_RP_CONTINUE;
            }
        } else value = indexed_reduce(p, row, f);
    }
    if (!value) {
        if (PyErr_Occurred()) PyErr_Clear();
        return indexed_resume(f, p, INDEX_PENDING, row);
    }
    if (p->consumers) {
        p->shared += p->consumers == 2;
        if (p->flow.local < 0) p->views += p->consumers - 1;
    } else if (local) {
        _PyStackRef previous = f->localsplus[p->cell];
        f->localsplus[p->cell] = PyStackRef_FromPyObjectSteal(row);
        PyStackRef_XCLOSE(previous);
    } else {
        PyCell_Set(cell, row);
        Py_DECREF(row);
    }
    if (prefix) *f->stackpointer++ = PyStackRef_FromPyObjectNew(prefix);
    *f->stackpointer++ = PyStackRef_FromPyObjectSteal(value);
    if (extra) *f->stackpointer++ = PyStackRef_FromPyObjectSteal(extra);
    f->instr_ptr = base + p->after;
    if (p->flow.local < 0) p->views += p->source.sliced;
    indexed_commit(p, 0, 0);
    return indexed_suspend(f, &p->suspension, result);
}

static int scan_none(IndexedCursor *c, PyCodeObject *co);
#include "_predicate_walk.h"
#include "_split_entry.h"
#include "_recurrence.h"

/* Compilation selects a direct callback. No plan switch on hot backedges. */
static Py_RPNativeEntry indexed_compile(PyCodeObject *co, IndexedCursor c,
                                       IndexedReduction *p, int *events) {
    *events = Py_RP_BACKEDGE;
    if (recurrence_plan(co, c, p)) {
        if (p->recurrence->ret) *events |= Py_RP_START;
        return recurrence_dispatch;
    }
    if (split_plan(co, c, p)) {
        *events = Py_RP_START;
        return split_dispatch;
    }
    if (walk_plan(co, c, p)) {
        if (p->walk->ret) *events |= Py_RP_START;
        return walk_dispatch;
    }
    if (co->co_stacksize < 3) return NULL;
    if (sequence_plan(c, co, p) || call_fold_plan(c, co, p)) {
        *events = Py_RP_START;
        return indexed_dispatch;
    }
    int found = 0;
    for (; c.pos < c.end; ++c.pos) {
        if (c.s[2*c.pos] == EXTENDED_ARG) { found = 0; break; }
        if (!found && c.s[2*c.pos] == FOR_ITER && indexed_plan(co, c, p)) found = 1;
        if (PyErr_Occurred()) break;
    }
    if (found) {
        memset(p->edges, 0, sizeof(p->edges));
        found = 0;
        for (int pc = p->after; pc < p->exhausted; ++pc) {
            if (c.s[2*pc] == JUMP_BACKWARD && pc+2-c.s[2*pc+1] == p->header) {
                p->edges[pc >> 6] |= 1ULL << (pc & 63);
                found = 1;
            }
        }
    }
    p->outer = found ? indexed_outer(co, c, p) : -1;
    if (!found || PyErr_Occurred()) return NULL;
    p->builtin_name = PyUnicode_InternFromString(p->distinct ? "len" : p->gather ? "tuple" : "sum");
    p->set_name = PyUnicode_InternFromString(p->flow.sink == FLOW_COUNT ? "__setitem__" : "set");
    if (!p->builtin_name || !p->set_name) return NULL;
    if ((co->co_flags & CO_GENERATOR) && !p->flow.sink && p->prefix < 0 &&
        p->consumers < 2 && !p->gather)
        indexed_suspend_point(c, p->after, &p->suspension);
    if (p->outer >= 0) *events |= Py_RP_START;
    else if (filter_plan(c, co, p)) *events |= Py_RP_START | Py_RP_RESUME;
    return indexed_dispatch;
}

static PyObject *install_indexed_reduction(PyObject *module, PyObject *fn) {
    /* Runtime guards always recheck the bindings in the actual frame. */
    if (!PyFunction_Check(fn) && !PyCode_Check(fn)) Py_RETURN_NONE;
    PyCodeObject *co = PyCode_Check(fn) ? (PyCodeObject *)fn : (PyCodeObject *)PyFunction_GET_CODE(fn);
    if (Py_SIZE(co) > 1024 || co->co_stacksize < 2 || co->co_flags & (CO_COROUTINE | CO_ASYNC_GENERATOR))
        Py_RETURN_NONE;
    if (PyType_Ready(&IndexedReduction_Type) < 0) return NULL;
    IndexedReduction *p = PyObject_New(IndexedReduction, &IndexedReduction_Type);
    if (!p) return NULL;
    p->gather = 0;
    p->pair_ret = 0;
    p->suspension = (IndexedSuspension){0};
    p->memo = (IndexedMemo){0};
    p->deps = (RcDepStats){0};
    p->call = NULL;
    p->filter = NULL;
    p->second_expr = -1;
    p->folded_calls = p->retained_calls = p->reused_helper_calls = 0;
    p->projected_calls = p->reused_calls = p->materialized_pairs = p->checked_pairs = p->prefix_pairs = 0;
    p->view_reads = p->reused_views = p->repair_windows = p->indexed_windows = 0;
    p->second_entries = 0;
    p->windows = NULL;
    p->walk = NULL;
    p->recurrence = NULL;
    p->declined_version = 0;
    p->steps = p->bound = p->shared = p->views = p->hits = p->fused_entries = p->whole_hits = 0;
    p->builtin_name = p->set_name = NULL;
    PyObject *raw = PyCode_GetCode(co);
    if (!raw) { Py_DECREF(p); return NULL; }
    IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(co)};
    p->expr = p->method = -1;
    int events;
    Py_RPNativeEntry entry = indexed_compile(co, c, p, &events);
    Py_DECREF(raw);
    /* Don't hide an unsupported global callee from normal discovery.
       Code-only installs can retry with the live function at first CALL. */
    if (entry && p->call && p->call->local < 0 &&
        (!PyFunction_Check(fn) || !call_fold_bind(PyThreadState_Get(), co,
            PyFunction_GET_GLOBALS(fn), NULL, p))) entry = NULL;
    PyObject *handle = NULL;
    if (!PyErr_Occurred())
        handle = entry ? PyUnstable_RPCode_SetNative(co, entry, (PyObject *)p, events) : Py_NewRef(Py_None);
    Py_DECREF(p);
    return handle;
}
