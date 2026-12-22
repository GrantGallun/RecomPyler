/* A borrowed demand lives only until the end of this native call. Decode
   the actual suspended CALL, never a function name or an assumed caller.
   A direct consumer can be folded into RETURN. A named result must still
   be a complete list at every observable instruction boundary. */
typedef struct {
    _PyInterpreterFrame *caller;
    int resume, length, field;  /* field is one-based, zero keeps the pair */
    Py_ssize_t index;
    PyObject *previous;
} ReturnDemand;

static int scan_int(PyObject *);

static int demand_index(IndexedCursor *c, PyCodeObject *co, Py_ssize_t *index) {
    int n = indexed_take(c, LOAD_SMALL_INT, -1);
    if (n < 0) {
        int k = indexed_take(c, LOAD_CONST, -1);
        if (k < 0 || k >= PyTuple_GET_SIZE(co->co_consts)) return 0;
        PyObject *v = PyTuple_GET_ITEM(co->co_consts, k);
        if (!scan_int(v)) return 0;
        n = (int)PyUnstable_Long_CompactValue((PyLongObject *)v);
    }
    *index = n;
    return indexed_take(c, BINARY_OP, NB_SUBSCR) >= 0;
}

/* Only scalar reads may reach the backedge. Exclude identity, mutation,
   arbitrary consumers and a live result on loop exit. Reuse also requires
   sole ownership and a separate item-by-item identity proof in the producer. */
static PyObject *demand_private(PyThreadState *ts, _PyInterpreterFrame *caller,
                                IndexedCursor c, int call) {
    PyCodeObject *co = _PyFrame_GetCode(caller);
    int acc, slot = flow_store(&c, &acc);
    if (slot < co->co_argcount + co->co_kwonlyargcount || slot >= co->co_nlocals ||
        co->co_nlocalsplus != co->co_nlocals || PyBytes_GET_SIZE(co->co_exceptiontable))
        return NULL;
    PyObject *old = indexed_local(caller, slot);
    if (!old || !PyList_CheckExact(old) || Py_REFCNT(old) != 1 || !Py_SIZE(old)) return NULL;
    int packed = acc < 0 ? indexed_take(&c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1) : -1;
    if (packed >= 0) {
        if ((packed & 15) != slot) return NULL;
        acc = packed >> 4;
    } else if (acc < 0) acc = indexed_fast(&c);
    if (acc < 0 || acc == slot || acc >= co->co_nlocals || !scan_int(indexed_local(caller, acc)))
        return NULL;
    int depth = 0;
    while (c.pos < c.end) {
        if (packed < 0 && c.s[2*c.pos] == LOAD_GLOBAL) {
            int name = pair_name(&c, co, "len");
            if (name < 0 || !scan_builtin(ts, caller, name) ||
                indexed_fast(&c) != slot || indexed_take(&c, CALL, 1) < 0) return NULL;
            ++depth;
        } else if (packed >= 0 || c.s[2*c.pos] == LOAD_FAST || c.s[2*c.pos] == LOAD_FAST_BORROW) {
            if (packed < 0 && indexed_fast(&c) != slot) return NULL;
            packed = -1;
            Py_ssize_t i, field;
            if (!demand_index(&c, co, &i) || !demand_index(&c, co, &field)) return NULL;
            if (i < 0) i += Py_SIZE(old);
            if (field < 0) field += 2;
            if (i < 0 || i >= Py_SIZE(old) || field < 0 || field >= 2) return NULL;
            PyObject *pair = PyList_GET_ITEM(old, i);
            if (!PyTuple_CheckExact(pair) || Py_SIZE(pair) != 2 ||
                !scan_int(PyTuple_GET_ITEM(pair, field))) return NULL;
            ++depth;
        } else if (depth > 1) {
            int op = indexed_take(&c, BINARY_OP, -1);
            if (op != NB_ADD && op != NB_SUBTRACT && op != NB_MULTIPLY) return NULL;
            --depth;
        } else break;
    }
    if (depth != 1 || flow_update(&c, acc) < 0) return NULL;
    int edge = c.pos, back = indexed_take(&c, JUMP_BACKWARD, -1);
    if (back < 0 || indexed_take(&c, END_FOR, 0) < 0 || indexed_take(&c, POP_ITER, 0) < 0 ||
        indexed_fast(&c) != acc || indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end)
        return NULL;
    c.pos = edge + 2 - back;
    if (c.pos < 0 || indexed_take(&c, FOR_ITER, back - 2) < 0 ||
        indexed_take(&c, STORE_FAST, -1) < 0 || indexed_take(&c, LOAD_GLOBAL, -1) < 0 ||
        indexed_fast(&c) < 0 || c.pos != call) return NULL;
    return old;
}

static ReturnDemand return_demand(PyThreadState *ts, _PyInterpreterFrame *f) {
    ReturnDemand d = {0};
    _PyInterpreterFrame *caller = f->previous;
    if (!caller || caller->owner != FRAME_OWNED_BY_THREAD || caller->frame_obj ||
        caller->return_offset != 4 || !caller->stackpointer) return d;
    PyCodeObject *co = _PyFrame_GetCode(caller);
    Py_ssize_t pc = caller->instr_ptr - _PyCode_CODE(co);
    if (pc < 0 || Py_SIZE(co) > 1024 || pc + 4 >= Py_SIZE(co)) return d;
    /* Native entry already excluded global observers. Discovery can leave
       CALL monitoring on other sites. Never skip an instrumented CALL. */
    if (co->_co_monitoring)
        for (int i = 0; i < _PY_MONITORING_LOCAL_EVENTS; ++i)
            if (i != PY_MONITORING_EVENT_CALL && co->_co_monitoring->local_monitors.tools[i])
                return d;
    PyObject *raw = PyCode_GetCode(co);
    if (!raw) { PyErr_Clear(); return d; }
    IndexedCursor c = {(const unsigned char *)PyBytes_AS_STRING(raw), (int)pc, (int)Py_SIZE(co)};
    if (indexed_take(&c, CALL, 1) >= 0) {
        IndexedCursor tail = c;
        if (indexed_take(&c, CALL, 1) >= 0) {
            _PyStackRef *sp = caller->stackpointer;
            if (caller->instr_ptr[4].op.code != INSTRUMENTED_CALL &&
                sp - _PyFrame_Stackbase(caller) >= 2 && PyStackRef_IsNull(sp[-1]) &&
                !PyStackRef_IsNullOrInt(sp[-2]) && ts->interp->builtins_copy &&
                PyStackRef_AsPyObjectBorrow(sp[-2]) ==
                    PyDict_GetItemString(ts->interp->builtins_copy, "len")) {
                d.length = 1;
                d.resume = c.pos - (int)pc;
            }
        } else if (demand_index(&c, co, &d.index)) {
            d.resume = c.pos - (int)pc;
            Py_ssize_t field;
            if (demand_index(&c, co, &field) && field >= -2 && field < 2) {
                d.field = (int)(field < 0 ? field + 3 : field + 1);
                d.resume = c.pos - (int)pc;
            }
        } else {
            d.previous = demand_private(ts, caller, tail, (int)pc);
        }
        d.caller = caller;
    }
    Py_DECREF(raw);
    return d;
}

/* Only after successful validation, with an owned result and no remaining
   fallible operations. The fork's RETURN pushes it at the new stack top. */
static void demand_commit(ReturnDemand d) {
    if (d.length) {
        d.caller->stackpointer -= 2;
        PyStackRef_CLOSE(*d.caller->stackpointer);
    }
    d.caller->return_offset = (uint16_t)d.resume;
}
