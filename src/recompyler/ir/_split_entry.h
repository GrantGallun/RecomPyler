/* Recognize join(recur(seq[:mid]), seq[mid], recur(seq[mid+1:])).
   For a singleton range, both slices are empty. Prove the self binding
   at the call site, then resume at the original join call. */
static int split_leaf(PyCodeObject *co, IndexedCursor c, IndexedReduction *p) {
    if (co->co_argcount != 1 || co->co_kwonlyargcount || co->co_stacksize < 5) return 0;
    int join = indexed_take(&c, LOAD_GLOBAL, -1);
    int recur = indexed_take(&c, LOAD_GLOBAL, -1);
    if (join < 0 || !(join & 1) || recur < 0 || !(recur & 1) ||
        !indexed_name(co, join/2) || !indexed_name(co, recur/2) ||
        indexed_fast(&c) != p->outer) return 0;
    int none = indexed_take(&c, LOAD_CONST, -1), seq, mid;
    if (none < 0 || none >= PyTuple_GET_SIZE(co->co_consts) ||
        PyTuple_GET_ITEM(co->co_consts, none) != Py_None || indexed_fast(&c) != p->prefix ||
        indexed_take(&c, BINARY_SLICE, 0) < 0 || indexed_take(&c, CALL, 1) < 0 ||
        !flow_load_pair(&c, &seq, &mid) || seq != p->outer || mid != p->prefix ||
        indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0 || indexed_take(&c, LOAD_GLOBAL, recur) < 0 ||
        !flow_load_pair(&c, &seq, &mid) || seq != p->outer || mid != p->prefix ||
        indexed_take(&c, LOAD_SMALL_INT, 1) < 0 || indexed_take(&c, BINARY_OP, NB_ADD) < 0 ||
        indexed_take(&c, LOAD_CONST, none) < 0 || indexed_take(&c, BINARY_SLICE, 0) < 0 ||
        indexed_take(&c, CALL, 1) < 0) return 0;
    int pc = c.pos;
    if (indexed_take(&c, CALL, 3) < 0 || indexed_take(&c, RETURN_VALUE, 0) < 0 ||
        c.pos != c.end) return 0;
    p->flow.key = join/2;
    p->flow.other = recur/2;
    return pc;
}

/* A divide-and-conquer prologue over an exact, sized sequence.
   Stop before the first recursive call, leaving constructor evaluation,
   slicing and call order to the original Python frame. */
static int split_plan(PyCodeObject *co, IndexedCursor c, IndexedReduction *p) {
    if (co->co_argcount < 1 || co->co_nlocalsplus != co->co_nlocals ||
        co->co_flags & CO_GENERATOR || PyBytes_GET_SIZE(co->co_exceptiontable) ||
        indexed_take(&c, RESUME, 0) < 0 || !indexed_global(&c, co, "len")) return 0;
    int seq = indexed_fast(&c);
    if (seq < 0 || seq >= co->co_argcount || indexed_take(&c, CALL, 1) < 0) return 0;
    int size = indexed_take(&c, STORE_FAST, -1);
    if (size < co->co_argcount + co->co_kwonlyargcount || size >= co->co_nlocals ||
        indexed_fast(&c) != size || indexed_take(&c, LOAD_SMALL_INT, 0) < 0) return 0;
    int test = indexed_take(&c, COMPARE_OP, -1);
    if (test < 0 || !(test & 16) || test >> 5 != Py_EQ ||
        indexed_take(&c, POP_JUMP_IF_FALSE, 3) < 0 || indexed_take(&c, NOT_TAKEN, 0) < 0) return 0;
    int empty = indexed_take(&c, LOAD_CONST, -1);
    p->exhausted = c.pos;
    if (empty < 0 || empty >= PyTuple_GET_SIZE(co->co_consts) ||
        indexed_take(&c, RETURN_VALUE, 0) < 0 || indexed_fast(&c) != size) return 0;
    int divisor = indexed_take(&c, LOAD_SMALL_INT, -1);
    if (divisor < 2 || indexed_take(&c, BINARY_OP, NB_FLOOR_DIVIDE) < 0) return 0;
    int mid = indexed_take(&c, STORE_FAST, -1);
    if (mid < co->co_argcount + co->co_kwonlyargcount || mid >= co->co_nlocals || mid == size ||
        c.pos >= c.end || co->co_flags & (CO_VARARGS | CO_VARKEYWORDS)) return 0;
    p->expr = -1;
    p->outer = seq;
    p->cell = size;
    p->prefix = mid;
    p->seed = empty;
    p->binary = divisor;
    p->after = c.pos;
    p->consumers = 1;
    p->names[0] = c.s[3] >> 1;
    p->header = split_leaf(co, c, p);
    return 1;
}

static int split_dispatch(PyThreadState *ts, _PyInterpreterFrame *f, int event,
                          PyObject *owner, PyObject **result) {
    IndexedReduction *p = (IndexedReduction *)owner;
    if (ts->current_frame != f || f->frame_obj || f->stackpointer != _PyFrame_Stackbase(f) ||
        !indexed_bindings(ts, f, p)) return Py_RP_DECLINE;
    PyObject *seq = indexed_local(f, p->outer);
    if (!seq || (!Py_IS_TYPE(seq, &PyRange_Type) && !PyList_CheckExact(seq) &&
                 !PyTuple_CheckExact(seq) && !PyBytes_CheckExact(seq))) return Py_RP_DECLINE;
    Py_ssize_t n = PyObject_Size(seq);
    if (n < 0) { PyErr_Clear(); return Py_RP_DECLINE; }
    PyCodeObject *co = _PyFrame_GetCode(f);
    if (!n) {
        *result = Py_NewRef(PyTuple_GET_ITEM(co->co_consts, p->seed));
        f->instr_ptr = _PyCode_CODE(co) + p->exhausted;
    } else {
        PyObject *size = PyLong_FromSsize_t(n);
        PyObject *mid = PyLong_FromSsize_t(n / p->binary);
        if (!size || !mid) { Py_XDECREF(size); Py_XDECREF(mid); return Py_RP_ERROR; }
        flow_set(f, p->cell, size);
        flow_set(f, p->prefix, mid);
        f->instr_ptr = _PyCode_CODE(co) + p->after;
        if (n == 1 && p->header && Py_IS_TYPE(seq, &PyRange_Type) && ts->py_recursion_remaining > 8) {
            PyObject *g = f->f_globals;
            PyObject *recur = PyDict_GetItem(g, PyTuple_GET_ITEM(co->co_names, p->flow.other));
            PyObject *join = PyDict_GetItem(g, PyTuple_GET_ITEM(co->co_names, p->flow.key));
            if (join && recur == PyStackRef_AsPyObjectBorrow(f->f_funcobj) &&
                PyFunction_Check(recur) && PyFunction_GET_CODE(recur) == (PyObject *)co) {
                PyObject *item = PySequence_GetItem(seq, 0);
                if (!item) return Py_RP_ERROR;
                PyObject *empty = PyTuple_GET_ITEM(co->co_consts, p->seed);
                *f->stackpointer++ = PyStackRef_FromPyObjectNew(join);
                *f->stackpointer++ = PyStackRef_NULL;
                *f->stackpointer++ = PyStackRef_FromPyObjectNew(empty);
                *f->stackpointer++ = PyStackRef_FromPyObjectSteal(item);
                *f->stackpointer++ = PyStackRef_FromPyObjectNew(empty);
                f->instr_ptr = _PyCode_CODE(co) + p->header;
            }
        }
    }
    indexed_commit(p, n != 0, !n);
    return n ? Py_RP_CONTINUE : Py_RP_RETURN;
}
