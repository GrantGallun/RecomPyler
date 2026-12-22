/* A private dict subclass accumulates pairs and returns its items.
   The class is resolved at each entry. Never assume that an object named
   Counter, its initializer or its zero-on-miss behavior is still original. */
static int counter_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    c.pos = 0;
    int args = co->co_argcount + co->co_kwonlyargcount;
    ViewFlow *flow = &p->flow;
    if (PyBytes_GET_SIZE(co->co_exceptiontable) || co->co_nlocalsplus != co->co_nlocals ||
        p->cell < args || flow->dest < args || flow->item < args ||
        p->source.slot != p->cell || flow->right.slot != p->cell ||
        indexed_take(&c, RESUME, 0) < 0) return -1;
    int global = indexed_take(&c, LOAD_GLOBAL, -1);
    if (global < 0 || !indexed_name(co, global/2)) return -1;
    p->counter_module = -1;
    p->counter_type = global/2;
    if (!(global & 1)) {
        int attr = indexed_take(&c, LOAD_ATTR, -1);
        if (attr < 0 || attr & 1 || !indexed_name(co, attr/2) || indexed_take(&c, PUSH_NULL, 0) < 0)
            return -1;
        p->counter_module = global/2;
        p->counter_type = attr/2;
    }
    if (indexed_take(&c, CALL, 0) < 0 || indexed_take(&c, STORE_FAST, flow->dest) < 0) return -1;
    int rows = indexed_fast(&c);
    if (rows < 0 || rows >= args || indexed_take(&c, GET_ITER, 0) < 0 || c.pos != p->header)
        return -1;
    c.pos = p->after;
    if (!flow_end(&c, p->header, p->exhausted-1)) return -1;
    int pos = c.pos;
    p->counter_sort = pair_name(&c, co, "sorted");
    if (p->counter_sort < 0) {
        c.pos = pos;
        if ((p->names[1] = pair_name(&c, co, "list")) < 0) return -1;
    } else p->names[1] = p->counter_sort;
    if (indexed_fast(&c) != flow->dest) return -1;
    int items = indexed_take(&c, LOAD_ATTR, -1);
    if (items < 0 || !(items & 1) || !indexed_name(co, items/2) ||
        PyUnicode_CompareWithASCIIString(indexed_name(co, items/2), "items") ||
        indexed_take(&c, CALL, 0) < 0 || indexed_take(&c, CALL, 1) < 0 ||
        indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return -1;
    return rows;
}

static int counter_none(IndexedCursor *c, PyCodeObject *co) {
    int k = indexed_take(c, LOAD_CONST, -1);
    return k >= 0 && k < PyTuple_GET_SIZE(co->co_consts) &&
           PyTuple_GET_ITEM(co->co_consts, k) == Py_None && indexed_take(c, RETURN_VALUE, 0) >= 0;
}

/* Follow only the path taken by an empty constructor. Its super call
   must target dict. update(None, **{}) must skip both conditional bodies. */
static int counter_method(PyThreadState *ts, PyTypeObject *tp, const char *name, int mode) {
    PyObject *fn = PyDict_GetItemString(PyType_GetDict(tp), name);
    if (!fn || !PyFunction_Check(fn)) return -1;
    PyCodeObject *co = (PyCodeObject *)PyFunction_GET_CODE(fn);
    if (!tier0_unobserved(ts, co) || co->co_argcount != 2 || co->co_kwonlyargcount ||
        co->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_VARARGS) ||
        PyBytes_GET_SIZE(co->co_exceptiontable) || Py_SIZE(co) > 512) return -1;
    PyObject *raw = PyCode_GetCode(co);
    if (!raw) return -1;
    IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(co)};
    int value = -1;
    if (mode == 0) {
        if (indexed_take(&c, RESUME, 0) >= 0) {
            int literal = indexed_take(&c, LOAD_SMALL_INT, -1);
            if (literal >= 0 && indexed_take(&c, RETURN_VALUE, 0) >= 0 && c.pos == c.end)
                value = literal;
        }
        goto done;
    }
    if (!(co->co_flags & CO_VARKEYWORDS) || co->co_nfreevars != 1 ||
        indexed_take(&c, COPY_FREE_VARS, 1) < 0 || indexed_take(&c, RESUME, 0) < 0) goto done;
    if (mode == 1) {
        PyObject *defaults = PyFunction_GET_DEFAULTS(fn), *closure = PyFunction_GET_CLOSURE(fn);
        PyObject *g = PyFunction_GET_GLOBALS(fn), *b = ((PyFunctionObject *)fn)->func_builtins;
        if (!defaults || PyTuple_GET_SIZE(defaults) < 1 ||
            PyTuple_GET_ITEM(defaults, PyTuple_GET_SIZE(defaults)-1) != Py_None ||
            !closure || PyCell_GET(PyTuple_GET_ITEM(closure, 0)) != (PyObject *)tp ||
            !PyDict_CheckExact(g) || !PyDict_CheckExact(b) ||
            !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) || !DK_IS_UNICODE(((PyDictObject *)b)->ma_keys) ||
            PyDict_GetItemString(g, "super") || PyDict_GetItemString(b, "super") != (PyObject *)&PySuper_Type)
            goto done;
        int super = indexed_take(&c, LOAD_GLOBAL, -1);
        if (super < 0 || super & 1 || !indexed_name(co, super/2) ||
            PyUnicode_CompareWithASCIIString(indexed_name(co, super/2), "super") ||
            indexed_take(&c, LOAD_DEREF, co->co_nlocals) < 0 || indexed_fast(&c) != 0) goto done;
        int attr = indexed_take(&c, LOAD_SUPER_ATTR, -1);
        if (attr < 0 || (attr & 3) != 1 || !indexed_name(co, attr/4) ||
            PyUnicode_CompareWithASCIIString(indexed_name(co, attr/4), "__init__") ||
            indexed_take(&c, CALL, 0) < 0 || indexed_take(&c, POP_TOP, 0) < 0 ||
            indexed_fast(&c) != 0) goto done;
        int update = indexed_take(&c, LOAD_ATTR, -1);
        if (update < 0 || update & 1 || !indexed_name(co, update/2) ||
            PyUnicode_CompareWithASCIIString(indexed_name(co, update/2), "update") ||
            indexed_take(&c, PUSH_NULL, 0) < 0 || indexed_fast(&c) != 1 ||
            indexed_take(&c, BUILD_TUPLE, 1) < 0 || indexed_take(&c, BUILD_MAP, 0) < 0 ||
            indexed_fast(&c) != 2 || indexed_take(&c, DICT_MERGE, 1) < 0 ||
            indexed_take(&c, CALL_FUNCTION_EX, 0) < 0 || indexed_take(&c, POP_TOP, 0) < 0)
            goto done;
    } else {
        if (indexed_fast(&c) != 1) goto done;
        int skip = indexed_take(&c, POP_JUMP_IF_NONE, -1);
        if (skip < 0) goto done;
        c.pos += skip;
        if (indexed_fast(&c) != 2 || indexed_take(&c, TO_BOOL, 0) < 0) goto done;
        skip = indexed_take(&c, POP_JUMP_IF_FALSE, -1);
        if (skip < 0) goto done;
        c.pos += skip;
    }
    if (counter_none(&c, co) && c.pos == c.end) value = 0;
done:
    Py_DECREF(raw);
    return value;
}

static int counter_default(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    PyObject *g = f->f_globals;
    if (p->counter_module >= 0) {
        PyObject *mod = PyDict_GetItem(g, indexed_name(co, p->counter_module));
        if (!mod || !PyModule_CheckExact(mod)) return -1;
        g = PyModule_GetDict(mod);
        if (!g || !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys)) return -1;
    }
    PyObject *type = PyDict_GetItem(g, indexed_name(co, p->counter_type));
    if (!type || !Py_IS_TYPE(type, &PyType_Type)) return -1;
    PyTypeObject *tp = (PyTypeObject *)type;
    if (tp->tp_base != &PyDict_Type || PyTuple_GET_SIZE(tp->tp_bases) != 1 ||
        !record_plain_type(tp) || tp->tp_new != PyDict_Type.tp_new || tp->tp_finalize ||
        tp->tp_as_mapping->mp_subscript != PyDict_Type.tp_as_mapping->mp_subscript ||
        _PyType_Lookup(tp, p->set_name) != _PyType_Lookup(&PyDict_Type, p->set_name) ||
        PyDict_GetItemString(PyType_GetDict(tp), "items") ||
        !scan_builtin(ts, f, p->names[1])) return -1;
    if (tp->tp_init != PyDict_Type.tp_init &&
        (counter_method(ts, tp, "__init__", 1) < 0 || counter_method(ts, tp, "update", 2) < 0))
        return -1;
    return counter_method(ts, tp, "__missing__", 0);
}

static int counter_run(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p,
                       PyObject *rows, PyObject **result) {
    int missing = counter_default(ts, f, p);
    if (missing < 0) {
        if (PyErr_Occurred()) PyErr_Clear();
        return Py_RP_DECLINE;
    }
    PairTable table = {0};
    unsigned long long steps = 0;
    PyObject *out = NULL;
    for (Py_ssize_t i = 0; i < Py_SIZE(rows); ++i) {
        if (!(i & 31) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            goto miss;
        PyObject *row = PySequence_Fast_GET_ITEM(rows, i);
        IndexView a, b;
        if (!index_view(f, &p->source, row, 2048, &a) || !a.keys ||
            !index_view(f, &p->flow.right, row, 2048, &b) || !b.keys) goto miss;
        Py_ssize_t n = Py_MIN(a.count, b.count);
        if (!pair_increment(&table, &a, &b, n, p->flow.op, missing)) goto miss;
        steps += n;
    }
    out = PyList_New(table.count);
    if (!out) goto miss;
    for (int i = 0; i < table.count; ++i) {
        PairEntry *e = table.entries+i;
        PyObject *item = Py_BuildValue("(OL)", e->key, (long long)e->value);
        if (!item) goto miss;
        PyList_SET_ITEM(out, i, item);
    }
    if (p->counter_sort >= 0 && PyList_Sort(out) < 0) goto miss;
    *result = out;
    p->views += 2*(unsigned long long)Py_SIZE(rows);
    indexed_commit(p, steps, 1);
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f))+Py_SIZE(_PyFrame_GetCode(f))-1;
    for (int i = 0; i < table.count; ++i) Py_DECREF(table.entries[i].key);
    return Py_RP_RETURN;
miss:
    Py_XDECREF(out);
    for (int i = 0; i < table.count; ++i) Py_DECREF(table.entries[i].key);
    if (PyErr_Occurred()) PyErr_Clear();
    return Py_RP_DECLINE;
}
