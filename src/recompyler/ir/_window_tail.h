/* The append loop already proved that each row is a fresh slice.
   A scalar-only tail can retain just the observed cells. The snapshot
   key is (output position, column), not the source address: two identical
   slices must remain independent even after the source is overwritten. */
#define WINDOW_USES 16
typedef struct {
    int snapshot, store, literal, length;
    int64_t row, col;
} WindowUse;

typedef struct WindowTail {
    WindowUse uses[WINDOW_USES];
    int count, outputs, tuple;
} WindowTail;

static int window_outer(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    c.pos = 0;
    int args = co->co_argcount + co->co_kwonlyargcount;
    if (co->co_nlocals != co->co_nlocalsplus || p->cell < args ||
        p->flow.dest < args || p->source.slot >= args ||
        indexed_take(&c, RESUME, 0) < 0 || indexed_take(&c, BUILD_LIST, 0) < 0 ||
        indexed_take(&c, STORE_FAST, p->flow.dest) < 0) return -1;
    int rows = indexed_fast(&c);
    if (rows < 0 || rows >= args || indexed_take(&c, GET_ITER, 0) < 0 || c.pos != p->header)
        return -1;
    c.pos = p->exhausted + 1;
    WindowTail tail = {0};
    while (tail.count < WINDOW_USES && c.pos < c.end &&
           c.s[2*c.pos] != BUILD_TUPLE && c.s[2*c.pos] != RETURN_VALUE) {
        WindowUse *u = tail.uses + tail.count++;
        if (c.s[2*c.pos] == LOAD_GLOBAL) {
            u->length = pair_name(&c, co, "len");
            if (u->length < 0 || indexed_fast(&c) != p->flow.dest || indexed_take(&c, CALL, 1) < 0)
                return -1;
            ++u->length;
            ++tail.outputs;
            continue;
        }
        /* Preserve the code object's own constant, including identity. */
        int k = indexed_take(&c, LOAD_CONST, -1);
        if (k >= 0) {
            if (k >= PyTuple_GET_SIZE(co->co_consts) || !indexed_scalar(PyTuple_GET_ITEM(co->co_consts, k)))
                return -1;
            u->store = 1;
            u->literal = ~k;
        } else {
            u->literal = indexed_take(&c, LOAD_SMALL_INT, -1);
            u->store = u->literal >= 0;
        }
        if (u->store && tail.outputs) return -1;
        int base = indexed_fast(&c);
        if (base == p->flow.dest) {
            if (!projection_key(&c, co, &u->row)) return -1;
            u->snapshot = 1;
        } else if (base != p->source.slot) return -1;
        if (u->store) {
            int num = indexed_take(&c, LOAD_SMALL_INT, -1);
            if (num >= 0) u->col = num;
            else {
                k = indexed_take(&c, LOAD_CONST, -1);
                if (k < 0 || k >= PyTuple_GET_SIZE(co->co_consts) ||
                    !flow_int(PyTuple_GET_ITEM(co->co_consts, k), &u->col)) return -1;
            }
            if (indexed_take(&c, STORE_SUBSCR, 0) < 0) return -1;
        } else {
            if (!projection_key(&c, co, &u->col)) return -1;
            ++tail.outputs;
        }
    }
    tail.tuple = indexed_take(&c, BUILD_TUPLE, tail.outputs) >= 0;
    if (!tail.outputs || (!tail.tuple && tail.outputs != 1) ||
        indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return -1;
    p->windows = PyMem_Malloc(sizeof(tail));
    if (!p->windows) return -1;
    *p->windows = tail;
    return rows;
}

typedef struct {
    Py_ssize_t row, col;
    PyObject *value;
} WindowCell;

static int window_whole(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p,
                        PyObject *rows, PyObject **result) {
    WindowTail *tail = p->windows;
    PyObject *data = indexed_local(f, p->source.slot);
    if (!data || !PyList_CheckExact(data) || !PyStackRef_IsNull(f->localsplus[p->cell]))
        return Py_RP_DECLINE;
    Py_ssize_t n = Py_SIZE(rows);
    /* Even discarded windows may raise in the slice bounds. Neither
       the loop local nor the source is changed on a guard failure. */
    for (Py_ssize_t i = 0; i < n; ++i) {
        if (!(i & 255) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            return Py_RP_DECLINE;
        PyObject *index = PySequence_Fast_GET_ITEM(rows, i);
        if (!PyLong_CheckExact(index)) return Py_RP_DECLINE;
        f->localsplus[p->cell] = PyStackRef_FromPyObjectBorrow(index);
        IndexView v;
        int valid = index_view(f, &p->source, data, PY_SSIZE_T_MAX, &v);
        f->localsplus[p->cell] = PyStackRef_NULL;
        if (!valid) return Py_RP_DECLINE;
    }
    PyCodeObject *co = _PyFrame_GetCode(f);
    IndexedMove moves[WINDOW_USES];
    WindowCell cells[WINDOW_USES];
    PyObject *values[WINDOW_USES], *constants[WINDOW_USES];
    IndexedBatch batch = {.moves = moves};
    int outputs = 0, used = 0, action = Py_RP_DECLINE;
    for (int j = 0; j < tail->count; ++j) {
        WindowUse *u = tail->uses+j;
        if (u->length) {
            if (!scan_builtin(ts, f, u->length-1)) goto done;
            PyObject *length = PyLong_FromSsize_t(n);
            if (!length) goto done;
            values[outputs++] = length;
            continue;
        }
        PyObject **slot;
        if (u->snapshot) {
            Py_ssize_t row = u->row < 0 ? u->row+n : u->row;
            if (row < 0 || row >= n) goto done;
            PyObject *index = PySequence_Fast_GET_ITEM(rows, row);
            f->localsplus[p->cell] = PyStackRef_FromPyObjectBorrow(index);
            IndexView v;
            int valid = index_view(f, &p->source, data, PY_SSIZE_T_MAX, &v);
            f->localsplus[p->cell] = PyStackRef_NULL;
            if (!valid) goto done;
            Py_ssize_t col = u->col < 0 ? u->col+v.count : u->col;
            if (col < 0 || col >= v.count) goto done;
            int k = 0;
            while (k < used && (cells[k].row != row || cells[k].col != col)) ++k;
            if (k == used) cells[used++] = (WindowCell){row, col, Py_NewRef(flow_item(&v, col))};
            slot = &cells[k].value;
        } else {
            Py_ssize_t col = u->col < 0 ? u->col+Py_SIZE(data) : u->col;
            if (col < 0 || col >= Py_SIZE(data)) goto done;
            slot = &PyList_GET_ITEM(data, col);
        }
        if (u->store) {
            int writes = batch.count;
            constants[writes] = u->literal < 0 ? Py_NewRef(PyTuple_GET_ITEM(co->co_consts, ~u->literal))
                                               : PyLong_FromLong(u->literal);
            if (!constants[writes]) goto done;
            if (!indexed_stage(&batch, constants+writes, slot)) {
                Py_DECREF(constants[writes]);
                goto done;
            }
        } else values[outputs++] = Py_NewRef(indexed_pending(&batch, slot));
    }
    if (tail->tuple) {
        *result = PyTuple_New(outputs);
        if (!*result) goto done;
        int track = 0;
        for (int k = 0; k < outputs; ++k) {
            track |= PyType_IS_GC(Py_TYPE(values[k]));
            PyTuple_SET_ITEM(*result, k, values[k]);
        }
        if (!track) PyObject_GC_UnTrack(*result);
    } else *result = values[0];
    outputs = 0;
    indexed_publish(moves, batch.count);
    p->views += n;
    indexed_commit(p, n, 1);
    f->instr_ptr = _PyCode_CODE(co) + Py_SIZE(co) - 1;
    action = Py_RP_RETURN;
done:
    while (used) { --used; Py_DECREF(cells[used].value); }
    while (outputs) { --outputs; Py_DECREF(values[outputs]); }
    while (batch.count) { --batch.count; Py_DECREF(constants[batch.count]); }
    if (action == Py_RP_DECLINE && PyErr_Occurred()) PyErr_Clear();
    return action;
}
