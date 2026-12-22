/* Complete private append loops. The inner view parser already verified
   both inputs and the append. Prove the outer source and all result uses. */
static int pair_name(IndexedCursor *c, PyCodeObject *co, const char *name) {
    int pos = c->pos;
    return indexed_global(c, co, name) ? c->s[2*pos+1] >> 1 : -1;
}

static int pair_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    ViewFlow *flow = &p->flow;
    int args = co->co_argcount + co->co_kwonlyargcount;
    c.pos = 0;
    if (co->co_flags & (CO_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        co->co_nlocals != co->co_nlocalsplus || PyBytes_GET_SIZE(co->co_exceptiontable) ||
        flow->dest < args || flow->item < args || p->cell < args ||
        (flow->local >= 0 && flow->local < args) ||
        indexed_take(&c, RESUME, 0) < 0 || indexed_take(&c, BUILD_LIST, 0) < 0 ||
        indexed_take(&c, STORE_FAST, flow->dest) < 0) return -1;
    p->pair_range = p->pair_len = p->pair_hash = p->pair_tuple = p->pair_count = -1;
    p->pair_trim = 0;
    int rows = indexed_fast(&c);
    if (rows < 0) {
        p->pair_range = pair_name(&c, co, "range");
        p->pair_len = pair_name(&c, co, "len");
        rows = indexed_fast(&c);
        if (p->pair_range < 0 || p->pair_len < 0 || flow->sink != FLOW_PAIR ||
            flow->base != rows || flow->key != p->cell || p->source.slot != rows ||
            indexed_take(&c, CALL, 1) < 0) return -1;
        int trim = indexed_take(&c, LOAD_SMALL_INT, -1);
        if (trim >= 0) {
            if (indexed_take(&c, BINARY_OP, NB_SUBTRACT) < 0) return -1;
            p->pair_trim = trim;
        }
        if (indexed_take(&c, CALL, 1) < 0) return -1;
    } else if (p->source.slot != p->cell ||
               (flow->sink == FLOW_PAIR ? flow->base != p->cell || flow->key >= -1
                                        : flow->right.slot != p->cell)) return -1;
    if (rows < 0 || rows >= args || indexed_take(&c, GET_ITER, 0) < 0 || c.pos != p->header)
        return -1;
    c.pos = p->after;
    if (!flow_end(&c, p->header, p->exhausted-1)) return -1;
    if (indexed_fast(&c) != flow->dest) {
        p->pair_count = pair_name(&c, co, "len");
        if (p->pair_count < 0 || indexed_fast(&c) != flow->dest || indexed_take(&c, CALL, 1) < 0)
            return -1;
        if (c.pos < c.end && c.s[2*c.pos] == LOAD_GLOBAL) {
            p->pair_hash = pair_name(&c, co, "hash");
            p->pair_tuple = pair_name(&c, co, "tuple");
            if (p->pair_hash < 0 || p->pair_tuple < 0 || indexed_fast(&c) != flow->dest ||
                indexed_take(&c, CALL, 1) < 0 || indexed_take(&c, CALL, 1) < 0 ||
                indexed_take(&c, BUILD_TUPLE, 2) < 0) return -1;
        }
    }
    if (indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return -1;
    p->pair_ret = c.pos-1;
    return rows;
}

#include "_return_demand.h"
#include "internal/pycore_list.h"

/* zip creates tracked tuples. BUILD_TUPLE can leave a scalar-only pair
   untracked. Use identical allocation rules for a projection and a list. */
static inline PyObject *pair_new(int zipped, PyObject *x, PyObject *y) {
    if (!zipped) return PyTuple_Pack(2, x, y);
    PyObject *pair = PyTuple_New(2);
    if (pair) {
        PyTuple_SET_ITEM(pair, 0, Py_NewRef(x));
        PyTuple_SET_ITEM(pair, 1, Py_NewRef(y));
    }
    return pair;
}

/* After the first differing tuple, transfer only the verified prefix.
   Match append growth, keep the old list intact and publish nothing until
   all remaining rows have passed their guards. */
static PyObject *pair_prefix(PyObject *old, Py_ssize_t count) {
    PyObject *out = PyList_New(0);
    if (!out) return NULL;
    for (Py_ssize_t i = 0; i < count; ++i) {
        PyObject *v = Py_NewRef(PyList_GET_ITEM(old, i));
        if (_PyList_AppendTakeRef((PyListObject *)out, v) < 0) {
            Py_DECREF(out);
            return NULL;
        }
    }
    return out;
}

static int pair_run(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p,
                    PyObject *rows, PyObject **result) {
    int names[] = {p->pair_range, p->pair_len, p->pair_count, p->pair_hash, p->pair_tuple};
    for (int i = 0; i < 5; ++i)
        if (names[i] >= 0 && !scan_builtin(ts, f, names[i])) return Py_RP_DECLINE;
    int range = p->pair_range >= 0, zipped = p->flow.sink == FLOW_ZIP_APPEND;
    Py_ssize_t n = Py_MAX(0, Py_SIZE(rows)-p->pair_trim), total = 0;
    Py_uhash_t digest = _PyTuple_HASH_XXPRIME_5;
    ReturnDemand d = {0};
    if (p->pair_count < 0 && _PyFrame_GetCode(f)->co_argcount == 1 &&
        !_PyFrame_GetCode(f)->co_kwonlyargcount)
        d = return_demand(ts, f);
    /* The caller may change the previous result through a callback or
       alias, so both the input and every output tuple are dependencies.
       Drop pins on a miss before checking private ownership below. */
    PyObject *inputs[] = {rows, d.previous};
    if (d.previous && p->memo.count) {
        if (indexed_match(&p->memo, &p->deps, inputs)) {
            total = Py_SIZE(d.previous);
            *result = Py_NewRef(d.previous);
            ++p->reused_calls;
            goto complete;
        }
    }
    PyObject *out = NULL, *left = NULL, *right = NULL;
    Py_ssize_t prefix = 0;
    /* Reverse row traversal resolves a negative index in a single pass. */
restart:
    total = 0;
    if (p->pair_count < 0 && !d.resume && !d.previous) {
        out = PyList_New(0);
        if (!out) return Py_RP_ERROR;
    }
    for (Py_ssize_t jrow = 0; jrow < n; ++jrow) {
        Py_ssize_t i = d.index < 0 ? n-1-jrow : jrow;
        if (!(jrow & 31) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            goto miss;
        PyObject *row = range ? rows : PySequence_Fast_GET_ITEM(rows, i);
        if ((d.resume || d.previous) && !PyList_CheckExact(row) && !PyTuple_CheckExact(row))
            goto miss;
        IndexSource source = p->source;
        if (range) {
            IndexBound *bounds[] = {&source.start, &source.stop, &source.step};
            for (int j = 0; j < 3; ++j) {
                IndexBound *b = bounds[j];
                if (b->slot == p->cell) { b->slot = -1; b->value = i; }
                if (b->op && b->rhs_slot == p->cell) { b->rhs_slot = -1; b->rhs_value = i; }
            }
        }
        IndexView a, b = {0};
        if (!index_view(f, &source, row, 256, &a) || !a.keys) goto miss;
        Py_ssize_t count = a.count;
        PyObject *anchor = NULL;
        if (zipped) {
            if (!index_view(f, &p->flow.right, row, 256, &b) || !b.keys) goto miss;
            count = Py_MIN(count, b.count);
        } else if (count) {
            int64_t index = range ? i : -2-p->flow.key;
            anchor = indexed_lookup(row, NULL, 0, &index);
            if (!anchor) goto miss;
        }
        if (total > PY_SSIZE_T_MAX-count) goto miss;
        total += count;
        if (d.resume || (p->pair_count >= 0 && p->pair_hash < 0)) {
            /* Continue validating even after finding the requested item. */
            Py_ssize_t k = d.index < 0 ? total + d.index : d.index - (total - count);
            if (d.resume && !d.length && k >= 0 && k < count) {
                left = zipped ? flow_item(&a, k) : anchor;
                right = flow_item(zipped ? &b : &a, k);
            }
            continue;
        }
        for (Py_ssize_t k = 0; k < count; ++k) {
            PyObject *x = zipped ? flow_item(&a, k) : anchor;
            PyObject *y = flow_item(zipped ? &b : &a, k);
            if (d.previous) {
                prefix = total-count+k;
                if (prefix < Py_SIZE(d.previous)) {
                    PyObject *v = PyList_GET_ITEM(d.previous, prefix);
                    ++p->checked_pairs;
                    if (PyTuple_CheckExact(v) && Py_SIZE(v) == 2 && Py_REFCNT(v) == 1 &&
                        PyTuple_GET_ITEM(v, 0) == x && PyTuple_GET_ITEM(v, 1) == y) continue;
                }
                out = pair_prefix(d.previous, prefix);
                if (!out) goto miss;
                d.previous = NULL;
            }
            if (out) {
                PyObject *pair = pair_new(zipped, x, y);
                if (!pair || _PyList_AppendTakeRef((PyListObject *)out, pair) < 0) goto miss;
            } else if (p->pair_hash >= 0) {
                if (!PyLong_CheckExact(x) || !PyLong_CheckExact(y)) goto miss;
                Py_uhash_t h = projection_mix(_PyTuple_HASH_XXPRIME_5, PyObject_Hash(x));
                h = projection_mix(h, PyObject_Hash(y));
                digest = projection_mix(digest, projection_digest(h, 2));
            }
        }
    }
    if (d.previous && total < Py_SIZE(d.previous)) {
        prefix = total;
        out = pair_prefix(d.previous, prefix);
        if (!out) goto miss;
        d.previous = NULL;
    }
    if (d.previous) {
        if (p->memo.cooldown) --p->memo.cooldown;
        else if (total >= 128 && total <= RC_DEP_LIMIT)
            indexed_remember(&p->memo, inputs, 2, INDEX_PRIVATE_PAIRS);
        *result = Py_NewRef(d.previous);
        ++p->reused_calls;
    } else if (d.resume) {
        if (d.length) *result = PyLong_FromSsize_t(total);
        else if (!left) goto ordinary;
        else if (d.field) *result = Py_NewRef(d.field == 1 ? left : right);
        else {
            Py_INCREF(left);
            Py_INCREF(right);
            *result = pair_new(zipped, left, right);
            Py_DECREF(left);
            Py_DECREF(right);
        }
        if (!*result) return Py_RP_ERROR;
        demand_commit(d);
        ++p->projected_calls;
        p->materialized_pairs += !d.length && !d.field;
    } else if (out) {
        *result = out;
        p->materialized_pairs += total - prefix;
        p->prefix_pairs += prefix;
    } else if (p->pair_hash < 0) *result = PyLong_FromSsize_t(total);
    else *result = Py_BuildValue("(nn)", total, projection_digest(digest, total));
    if (!*result) return Py_RP_ERROR;
complete:
    p->views += (unsigned long long)n * (1 + zipped);
    indexed_commit(p, total, 1);
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + p->pair_ret;
    return Py_RP_RETURN;
ordinary:
    /* No writes or callbacks on a failed demand. Build the full list. */
    d = (ReturnDemand){0};
    goto restart;
miss:
    Py_XDECREF(out);
    if (PyErr_Occurred()) PyErr_Clear();
    return Py_RP_DECLINE;
}
