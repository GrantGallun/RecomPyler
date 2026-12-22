/* Fuse an immediately consumed indexed expression at a real FOR_ITER
   backedge. CPython still owns the outer iterator, branches and yields.
   No frame or globals are captured by the plan. CPython 3.14 wordcode. */
#include "internal/pycore_dict.h"
#include <opcode.h>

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
    PyObject_HEAD
    int header, after, exhausted, cell, prefix, binary, expr, distinct, gather;
    IndexSource source;
    int consumers, names[2], kinds[2];
    ViewFlow flow;
    unsigned long long views, shared, bound, steps;
    PyObject *builtin_name, *set_name;
    uint64_t edges[16];
    unsigned long long hits, fused_entries;
} IndexedReduction;

static void indexed_free(IndexedReduction *p) {
    Py_XDECREF(p->builtin_name);
    Py_XDECREF(p->set_name);
    PyObject_Del(p);
}

static PyObject *indexed_hits(IndexedReduction *p, void *ignored) {
    return PyLong_FromUnsignedLongLong(p->hits);
}

static PyObject *indexed_fused(IndexedReduction *p, void *ignored) {
    if (p->expr < 0) Py_RETURN_NONE;
    return Py_BuildValue("(iK)", p->expr, p->fused_entries);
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

static PyGetSetDef indexed_getset[] = {
    {"bound_views", (getter)indexed_bound, NULL, NULL, NULL},
    {"stream_steps", (getter)indexed_steps, NULL, NULL, NULL},
    {"shared_views", (getter)indexed_shared, NULL, NULL, NULL},
    {"slice_views", (getter)indexed_views, NULL, NULL, NULL},
    {"fused_generator", (getter)indexed_fused, NULL, NULL, NULL},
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
    int width = op == LOAD_ATTR ? 10 : op == UNPACK_SEQUENCE ? 2 : op == LOAD_GLOBAL ? 5 : op == CALL ? 4 : op == BINARY_OP ? 6 :
                op == TO_BOOL ? 4 : op == FOR_ITER || op == JUMP_BACKWARD ||
                op == STORE_SUBSCR || op == COMPARE_OP || op == POP_JUMP_IF_FALSE ? 2 : 1;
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
#include "_view_flow.h"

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
    if (local && flow_plan(c, co, p)) return 1;
    p->flow = (ViewFlow){.local = -1};
    p->prefix = indexed_fast(&c);
    if (p->prefix >= co->co_nlocals || p->prefix == p->cell) return 0;
    p->gather = 0;
    p->consumers = 0;
    if (local && view_plan(c, co, p)) return 1;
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
    if (indexed_fast(&c) != p->cell || indexed_take(&c, BUILD_TUPLE, 1) < 0) return 0;
    p->expr = indexed_take(&c, LOAD_CONST, -1);
    if (p->expr < 0 || p->expr >= PyTuple_GET_SIZE(co->co_consts) ||
        indexed_take(&c, MAKE_FUNCTION, 0) < 0 ||
        indexed_take(&c, SET_FUNCTION_ATTRIBUTE, 8) < 0) return 0;
    if (!index_source(&c, co, &p->source, p->cell) ||
        indexed_take(&c, GET_ITER, -1) < 0 || indexed_take(&c, CALL, 0) < 0 ||
        indexed_take(&c, CALL, 1) < 0 || (p->distinct && indexed_take(&c, CALL, 1) < 0)) return 0;
    p->after = c.pos;
    PyObject *child = PyTuple_GET_ITEM(co->co_consts, p->expr);
    return c.pos < p->exhausted && PyCode_Check(child) && indexed_expr((PyCodeObject *)child, &p->binary);
}

static int indexed_bindings(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p) {
    PyObject *g = f->f_globals, *b = f->f_builtins, *original = ts->interp->builtins_copy;
    if (!original || !PyDict_CheckExact(g) || !PyDict_CheckExact(b) ||
        !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) || !DK_IS_UNICODE(((PyDictObject *)b)->ma_keys))
        return 0;
    if (p->consumers) {
        PyCodeObject *co = _PyFrame_GetCode(f);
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
        if (!PyLong_CheckExact(key) || !PyUnstable_Long_IsCompact((PyLongObject *)key)) return NULL;
        *index = PyUnstable_Long_CompactValue((PyLongObject *)key);
    }
    int64_t pos = *index < 0 ? *index + Py_SIZE(row) : *index;
    if (pos < 0 || pos >= Py_SIZE(row)) return NULL;
    return PyTuple_CheckExact(row) ? PyTuple_GET_ITEM(row, pos) : PyList_GET_ITEM(row, pos);
}

static PyObject *indexed_reduce(IndexedReduction *p, PyObject *row, _PyInterpreterFrame *f) {
    IndexView v;
    if ((!PyTuple_CheckExact(row) && !PyList_CheckExact(row)) ||
        !index_view(f, &p->source, indexed_local(f, p->source.slot), 128, &v)) return NULL;
    if (p->gather) return index_tuple(row, &v);
    int64_t i = v.first, step = v.step, count = v.count;
    int64_t total = 0, seen[256];
    uint64_t occupied[4] = {0};
    for (int64_t k = 0; k < count; ++k, i += step) {
        PyObject *item = indexed_lookup(row, v.keys, v.offset + k*v.stride, &i);
        if (!item || !PyLong_CheckExact(item) || !PyUnstable_Long_IsCompact((PyLongObject *)item)) return NULL;
        int64_t value = PyUnstable_Long_CompactValue((PyLongObject *)item);
        /* A compact integer and a Windows range index fit in 30 and 32 bits. */
        switch (p->binary) {
            case NB_ADD: value += i; break;
            case NB_SUBTRACT: value -= i; break;
            case NB_MULTIPLY: value *= i; break;
            case NB_AND: value &= i; break;
            case NB_OR: value |= i; break;
            case NB_XOR: value ^= i; break;
        }
        if (!p->distinct) {
            if ((value > 0 && total > INT64_MAX - value) ||
                (value < 0 && total < INT64_MIN - value)) return NULL;
            total += value;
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
    PyObject *result = PyLong_FromLongLong(total);
    /* One PY_START plus one resume for every yielded item, including
       the final resume to exhaustion. Never credit a rejected row. */
    if (result && p->expr >= 0) p->fused_entries += (unsigned long long)count + 1;
    return result;
}

static int indexed_dispatch(PyThreadState *ts, _PyInterpreterFrame *f, int event,
                            PyObject *owner, PyObject **result) {
    IndexedReduction *p = (IndexedReduction *)owner;
    PyCodeObject *co = _PyFrame_GetCode(f);
    _Py_CODEUNIT *base = _PyCode_CODE(co);
    Py_ssize_t pc = f->instr_ptr - base;
    if (event != Py_RP_BACKEDGE || ts->current_frame != f || f->frame_obj ||
        f->stackpointer != _PyFrame_Stackbase(f) + 1 || ts->py_recursion_remaining < 8 ||
        pc < 0 || pc >= 1024 || !(p->edges[pc >> 6] & (1ULL << (pc & 63))) ||
        (!p->consumers && !indexed_bindings(ts, f, p))) return Py_RP_DECLINE;
    PyObject *it = PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]);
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
        f->instr_ptr = base + p->exhausted;
        return Py_RP_CONTINUE;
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
                f->instr_ptr = base + p->header + 3;
                return Py_RP_CONTINUE;
            }
            if (snapshot) {
                flow_set(f, p->flow.local, snapshot);
                ++p->bound;
            }
            if (p->flow.sink) {
                p->views += (p->flow.local < 0) + p->flow.right.sliced;
                f->instr_ptr = base + p->after;
                ++p->hits;
                ++g_rc_native_entries;
                ++g_rc_native_completions;
                return Py_RP_CONTINUE;
            }
        } else value = indexed_reduce(p, row, f);
    }
    if (!value) {
        if (PyErr_Occurred()) PyErr_Clear();
        *f->stackpointer++ = PyStackRef_FromPyObjectSteal(row);
        f->instr_ptr = base + p->header + 2;  /* STORE_DEREF */
        return Py_RP_CONTINUE;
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
    ++p->hits;
    ++g_rc_native_entries;
    ++g_rc_native_completions;
    return Py_RP_CONTINUE;
}

static PyObject *install_indexed_reduction(PyObject *module, PyObject *fn) {
    if (!PyFunction_Check(fn)) Py_RETURN_NONE;
    PyCodeObject *co = (PyCodeObject *)PyFunction_GET_CODE(fn);
    if (Py_SIZE(co) > 1024 || co->co_stacksize < 3 || co->co_flags & (CO_COROUTINE | CO_ASYNC_GENERATOR))
        Py_RETURN_NONE;
    if (PyType_Ready(&IndexedReduction_Type) < 0) return NULL;
    IndexedReduction *p = PyObject_New(IndexedReduction, &IndexedReduction_Type);
    if (!p) return NULL;
    p->steps = p->bound = p->shared = p->views = p->hits = p->fused_entries = 0;
    p->builtin_name = p->set_name = NULL;
    PyObject *raw = PyCode_GetCode(co);
    if (!raw) { Py_DECREF(p); return NULL; }
    IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(co)};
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
    Py_DECREF(raw);
    if (PyErr_Occurred()) { Py_DECREF(p); return NULL; }
    if (!found) { Py_DECREF(p); Py_RETURN_NONE; }
    p->builtin_name = PyUnicode_InternFromString(p->distinct ? "len" : p->gather ? "tuple" : "sum");
    p->set_name = PyUnicode_InternFromString("set");
    if (!p->builtin_name || !p->set_name) { Py_DECREF(p); return NULL; }
    PyObject *handle = PyUnstable_RPCode_SetNative(co, indexed_dispatch, (PyObject *)p, Py_RP_BACKEDGE);
    Py_DECREF(p);
    return handle;
}
