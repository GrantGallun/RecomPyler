/* Normalize the consumer separately from how the projection was built.
   Only the temporary tuple may be read between its store and the update. */
static int scan_builtin(PyThreadState *, _PyInterpreterFrame *, int);

static int projection_head(IndexedCursor *c, PyCodeObject *co, int cell, ProjectionFold *p) {
    int args = co->co_argcount + co->co_kwonlyargcount;
    if (co->co_flags & (CO_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        co->co_nfreevars || co->co_ncellvars != (cell >= 0) ||
        indexed_take(c, RESUME, 0) < 0) return 0;
    p->seed = indexed_take(c, LOAD_SMALL_INT, -1);
    p->acc = indexed_take(c, STORE_FAST, -1);
    p->rows = indexed_fast(c);
    if (p->seed < 0 || p->acc < args || p->acc >= co->co_nlocals ||
        p->rows < 0 || p->rows >= args || indexed_take(c, GET_ITER, 0) < 0) return 0;
    p->header = c->pos;
    int span = indexed_take(c, FOR_ITER, -1);
    p->end = c->pos + span;
    int captured = cell >= args;
    p->item = indexed_take(c, captured ? STORE_DEREF : STORE_FAST, -1);
    return span >= 0 && p->end < c->end && p->item >= args && p->item != p->acc &&
           (captured ? p->item == cell : p->item < co->co_nlocals);
}

static int projection_key(IndexedCursor *c, PyCodeObject *co, int64_t *key) {
    int literal = indexed_take(c, LOAD_SMALL_INT, -1);
    if (literal >= 0) *key = literal;
    else {
        int k = indexed_take(c, LOAD_CONST, -1);
        if (k < 0 || k >= PyTuple_GET_SIZE(co->co_consts) ||
            !flow_int(PyTuple_GET_ITEM(co->co_consts, k), key)) return 0;
    }
    return indexed_take(c, BINARY_OP, NB_SUBSCR) >= 0;
}

static int projection_tail(IndexedCursor c, PyCodeObject *co, ProjectionFold *p, int comprehension) {
    int tmp = indexed_take(&c, STORE_FAST, -1), left, right;
    if (tmp < co->co_argcount + co->co_kwonlyargcount || tmp >= co->co_nlocals ||
        tmp == p->acc || tmp == p->item) return 0;
    p->hash = -1;
    p->count = 0;
    IndexedCursor start = c;
    if (flow_load_pair(&c, &left, &right)) {
        if (left != p->acc || right != tmp || !projection_key(&c, co, p->keys)) return 0;
        p->count = 1;
        if (indexed_take(&c, LOAD_FAST_BORROW, tmp) >= 0 || indexed_take(&c, LOAD_FAST, tmp) >= 0) {
            if (!projection_key(&c, co, p->keys+1)) return 0;
            p->combine = indexed_take(&c, BINARY_OP, -1);
            if (p->combine != NB_ADD && p->combine != NB_SUBTRACT) return 0;
            p->count++;
        }
    } else {
        c = start;
        if (indexed_fast(&c) != p->acc) return 0;
        int pos = c.pos;
        if (!indexed_global(&c, co, "hash") || indexed_fast(&c) != tmp ||
            indexed_take(&c, CALL, 1) < 0) return 0;
        p->hash = c.s[2*pos+1] >> 1;
    }
    p->update = flow_update(&c, p->acc);
    if (p->update < 0 || !flow_end(&c, p->header, p->end) || indexed_fast(&c) != p->acc)
        return 0;
    p->ret = c.pos;
    if (indexed_take(&c, RETURN_VALUE, 0) < 0) return 0;
    if (comprehension) {
        if (c.pos+3 >= c.end || !flow_cleanup(&c, c.s[2*(c.pos+3)+1])) return 0;
    } else if (PyBytes_GET_SIZE(co->co_exceptiontable)) return 0;
    return c.pos == c.end;
}

#include "internal/pycore_tuple.h"

/* Use the pinned interpreter's tuple hash without materializing a
   nonescaping tuple. Never hash a user object on a restartable path. */
static inline Py_uhash_t projection_mix(Py_uhash_t h, Py_hash_t lane) {
    h += (Py_uhash_t)lane * _PyTuple_HASH_XXPRIME_2;
    return _PyTuple_HASH_XXROTATE(h) * _PyTuple_HASH_XXPRIME_1;
}

static inline Py_hash_t projection_digest(Py_uhash_t h, Py_ssize_t n) {
    h += (Py_uhash_t)n ^ (_PyTuple_HASH_XXPRIME_5 ^ 3527539UL);
    return h == (Py_uhash_t)-1 ? 1546275796 : (Py_hash_t)h;
}

/* Hash only exact integer tuples. For subscripts validate even the
   unconsumed indices so an earlier IndexError still wins. */
static inline int projection_value(ProjectionFold *p, PyObject *row, IndexView *v, int64_t *term) {
    PyObject *items[256];
    if (!index_items(row, v, items)) return 0;
    if (p->hash >= 0) {
        Py_uhash_t h = _PyTuple_HASH_XXPRIME_5;
        for (Py_ssize_t j = 0; j < v->count; ++j) {
            if (!PyLong_CheckExact(items[j])) return 0;
            h = projection_mix(h, PyObject_Hash(items[j]));
        }
        *term = projection_digest(h, v->count);
        return 1;
    }
    int64_t x[2] = {0};
    for (int j = 0; j < p->count; ++j) {
        int64_t pos = p->keys[j];
        if (pos < 0) pos += v->count;
        if (pos < 0 || pos >= v->count || !flow_int(items[pos], x+j)) return 0;
    }
    *term = p->count == 1 ? x[0] : p->combine == NB_ADD ? x[0]+x[1] : x[0]-x[1];
    return 1;
}

static int project_fold(PyThreadState *ts, _PyInterpreterFrame *f, ProjectionFold *p,
                        IndexSource *src, PyObject *pool, PyObject **result,
                        unsigned long long *steps) {
    PyObject *rows = indexed_local(f, p->rows);
    if (!rows || (!PyList_CheckExact(rows) && !PyTuple_CheckExact(rows)) ||
        (p->hash >= 0 && !scan_builtin(ts, f, p->hash))) return 0;
    IndexView v = {0};
    if (!pool && Py_SIZE(rows) && !index_view(f, src, indexed_local(f, src->slot), 256, &v))
        return 0;
    /* A signed hash per row fits in two words even for a PY_SSIZE_T_MAX
       length input. Carry in unsigned arithmetic and box just once. */
    uint64_t words[2] = {(uint64_t)p->seed, 0};
    for (Py_ssize_t i = 0; i < Py_SIZE(rows); ++i) {
        if (!(i & 63) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            return 0;
        PyObject *item = PySequence_Fast_GET_ITEM(rows, i);
        if (pool && !index_view(f, src, item, 256, &v)) return 0;
        int64_t value;
        if (!projection_value(p, pool ? pool : item, &v, &value)) {
            if (PyErr_Occurred()) PyErr_Clear();
            return 0;
        }
        /* Subtract with a borrow. Negating a lane first would give
           INT64_MIN the wrong sign when extended to two words. */
        uint64_t lane = (uint64_t)value;
        if (flow_subtracts(p->update)) {
            words[1] += (lane >> 63) - (uint64_t)(words[0] < lane);
            words[0] -= lane;
        } else {
            words[0] += lane;
            words[1] += (uint64_t)(words[0] < lane) - (lane >> 63);
        }
        *steps += v.count;
    }
    *result = PyLong_FromNativeBytes(words, sizeof(words), Py_ASNATIVEBYTES_LITTLE_ENDIAN);
    if (!*result) { PyErr_Clear(); return 0; }
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + p->ret;
    return 1;
}
