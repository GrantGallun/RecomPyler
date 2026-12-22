/* Decode the straight-line setup once. Map local loads and packed loads
   to value numbers. Only guarded, callback-free operations are allowed
   before the results are published to the original frame. */
enum { INIT_INPUT, INIT_SMALL, INIT_ADD, INIT_SUB, INIT_DEFAULT, INIT_RANGE,
       INIT_LEN, INIT_LIST, INIT_TUPLE, INIT_REVERSE };
#define INIT_LIMIT 32
typedef struct { int op, left, right, name; } InitStep;
typedef struct {
    InitStep step[INIT_LIMIT];
    int local[INIT_LIMIT], count, cell, end;
} IndexedInit;

static int init_node(IndexedInit *p, int op, int a, int b, int name) {
    if (p->count == INIT_LIMIT) return -1;
    p->step[p->count] = (InitStep){op, a, b, name};
    return p->count++;
}

static int init_name(PyCodeObject *co, int name) {
    PyObject *key = indexed_name(co, name);
    if (!key) return -1;
    if (!PyUnicode_CompareWithASCIIString(key, "range")) return INIT_RANGE;
    if (!PyUnicode_CompareWithASCIIString(key, "len")) return INIT_LEN;
    if (!PyUnicode_CompareWithASCIIString(key, "list")) return INIT_LIST;
    if (!PyUnicode_CompareWithASCIIString(key, "tuple")) return INIT_TUPLE;
    return -1;
}

static int init_decode(IndexedCursor *c, PyCodeObject *co, IndexedInit *p) {
    int args = co->co_argcount + co->co_kwonlyargcount;
    if (!(co->co_flags & CO_GENERATOR) || co->co_flags & (CO_VARARGS | CO_VARKEYWORDS) ||
        co->co_nfreevars || co->co_ncellvars != 1 || co->co_nlocalsplus > INIT_LIMIT) return 0;
    c->pos = 0;
    p->cell = indexed_take(c, MAKE_CELL, co->co_nlocals);
    if (p->cell < 0 || indexed_take(c, RETURN_GENERATOR, 0) < 0 ||
        indexed_take(c, POP_TOP, 0) < 0 || indexed_take(c, RESUME, 0) < 0) return 0;
    for (int i = 0; i < co->co_nlocalsplus; ++i)
        p->local[i] = i < args ? init_node(p, INIT_INPUT, i, 0, -1) : -1;

    int stack[INIT_LIMIT], n = 0;
    while (c->pos < c->end && n < INIT_LIMIT-1 && p->count < INIT_LIMIT) {
        int pc = c->pos, k;
        if ((k = indexed_take(c, LOAD_GLOBAL, -1)) >= 0) {
            if (!(k & 1) || init_name(co, k/2) < 0) {
                c->pos = pc;
                break;
            }
            stack[n++] = ~(k/2);  /* a pending builtin, never a value */
        } else if ((k = indexed_take(c, CALL, -1)) >= 0) {
            if (k < 1 || k > 2 || n <= k || stack[n-k-1] >= 0) return 0;
            int name = ~stack[n-k-1], op = init_name(co, name);
            int a = stack[n-k], b = k == 2 ? stack[n-1] : -1;
            if (a < 0 || (k == 2 && (b < 0 || op != INIT_RANGE))) return 0;
            n -= k;
            stack[n-1] = init_node(p, op, a, b, name);
        } else if ((k = indexed_take(c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1)) >= 0) {
            int a = k >> 4, b = k & 15;
            if (a >= co->co_nlocals || b >= co->co_nlocals || p->local[a] < 0 || p->local[b] < 0)
                return 0;
            stack[n++] = p->local[a];
            stack[n++] = p->local[b];
        } else if ((k = indexed_fast(c)) >= 0 || (k = indexed_take(c, LOAD_DEREF, p->cell)) >= 0) {
            if (!n && c->pos < c->end && c->s[2*c->pos] == GET_ITER) {
                c->pos = pc;
                break;
            }
            if (k >= co->co_nlocalsplus || p->local[k] < 0) return 0;
            stack[n++] = p->local[k];
        } else if ((k = indexed_take(c, LOAD_SMALL_INT, -1)) >= 0) {
            stack[n++] = init_node(p, INIT_SMALL, k, 0, -1);
        } else if ((k = indexed_take(c, BINARY_OP, -1)) >= 0) {
            if ((k != NB_ADD && k != NB_SUBTRACT) || n < 2 ||
                stack[n-2] < 0 || stack[n-1] < 0) return 0;
            stack[n-2] = init_node(p, k == NB_ADD ? INIT_ADD : INIT_SUB, stack[n-2], stack[n-1], -1);
            --n;
        } else if ((k = indexed_take(c, STORE_FAST, -1)) >= 0 ||
                   (k = indexed_take(c, STORE_DEREF, p->cell)) >= 0) {
            if (k >= co->co_nlocalsplus || n != 1 || stack[0] < 0 || p->local[k] >= 0) return 0;
            p->local[k] = stack[--n];
        } else if ((k = indexed_take(c, POP_JUMP_IF_NOT_NONE, -1)) >= 0) {
            int end = c->pos + k;
            if (n != 1 || stack[0] < 0 || stack[0] >= args || indexed_take(c, NOT_TAKEN, 0) < 0)
                return 0;
            int other = indexed_fast(c), slot = stack[--n];
            if (other < 0 || other >= co->co_nlocals || p->local[other] < 0 ||
                indexed_take(c, STORE_FAST, slot) < 0 || c->pos != end) return 0;
            p->local[slot] = init_node(p, INIT_DEFAULT, slot, p->local[other], -1);
        } else if ((k = indexed_take(c, LOAD_CONST, -1)) >= 0) {
            /* The full reverse slice is a pure operation on a new list. */
            if (!n || stack[n-1] < 0 || k >= PyTuple_GET_SIZE(co->co_consts) ||
                PyTuple_GET_ITEM(co->co_consts, k) != Py_None || indexed_take(c, LOAD_CONST, k) < 0)
                return 0;
            k = indexed_take(c, LOAD_CONST, -1);
            int64_t step;
            if (k < 0 || k >= PyTuple_GET_SIZE(co->co_consts) ||
                !flow_int(PyTuple_GET_ITEM(co->co_consts, k), &step) || step != -1 ||
                indexed_take(c, BUILD_SLICE, 3) < 0 || indexed_take(c, BINARY_OP, NB_SUBSCR) < 0)
                return 0;
            stack[n-1] = init_node(p, INIT_REVERSE, stack[n-1], 0, -1);
        } else break;
    }
    p->end = c->pos;
    return !n && c->pos < c->end;
}

static int init_sequence(PyObject *v) {
    return PyList_CheckExact(v) || PyTuple_CheckExact(v) || Py_IS_TYPE(v, &PyRange_Type);
}

static PyObject *init_eval(PyThreadState *ts, _PyInterpreterFrame *f, InitStep s, PyObject **values) {
    if (s.op == INIT_INPUT) return Py_XNewRef(indexed_local(f, s.left));
    if (s.op == INIT_SMALL) return PyLong_FromLong(s.left);
    if (s.name >= 0 && !scan_builtin(ts, f, s.name)) return NULL;
    PyObject *a = values[s.left], *b = s.right >= 0 ? values[s.right] : NULL;
    int64_t x, y;
    if (s.op == INIT_DEFAULT) return Py_NewRef(a == Py_None ? b : a);
    if (s.op == INIT_ADD || s.op == INIT_SUB) {
        if (!flow_int(a, &x) || !flow_int(b, &y)) return NULL;
        return PyLong_FromLongLong(s.op == INIT_ADD ? x+y : x-y);
    }
    if (s.op == INIT_RANGE) {
        if (!flow_int(a, &x) || (b && !flow_int(b, &y))) return NULL;
        return PyObject_CallFunctionObjArgs((PyObject *)&PyRange_Type, a, b, NULL);
    }
    if (!init_sequence(a)) return NULL;
    Py_ssize_t size = PyObject_Length(a);
    if (size < 0) return NULL;
    if (s.op == INIT_LEN) return PyLong_FromSsize_t(size);
    if (size > 256) return NULL;
    if (s.op == INIT_LIST) return PySequence_List(a);
    if (s.op == INIT_TUPLE) return PySequence_Tuple(a);
    if (s.op == INIT_REVERSE && PyList_CheckExact(a)) {
        PyObject *copy = PyList_GetSlice(a, 0, size);
        if (copy && PyList_Reverse(copy) < 0) Py_CLEAR(copy);
        return copy;
    }
    return NULL;
}

static int init_run(PyThreadState *ts, _PyInterpreterFrame *f, IndexedInit *p) {
    PyObject *cell = indexed_local(f, p->cell), *values[INIT_LIMIT];
    if (!cell || !PyCell_Check(cell) || PyCell_GET(cell)) return 0;
    int n = 0, ok = 0;
    for (; n < p->count; ++n) {
        values[n] = init_eval(ts, f, p->step[n], values);
        if (!values[n]) goto done;
    }
    for (int i = 0; i < p->cell; ++i) {
        int result = p->local[i];
        if (result >= 0 && indexed_local(f, i) != values[result])
            flow_set(f, i, Py_NewRef(values[result]));
    }
    if (p->local[p->cell] >= 0) PyCell_Set(cell, values[p->local[p->cell]]);
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + p->end;
    ok = 1;
done:
    while (n) { --n; Py_DECREF(values[n]); }
    if (!ok && PyErr_Occurred()) PyErr_Clear();
    return ok;
}
