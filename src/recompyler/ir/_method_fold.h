/* Reduce an exact sequence into a stable receiver. The caller proves
   how the accumulator flows. The live method proves what each field does.
   No receiver, code object or layout is retained across invocations. */
typedef struct {
    Py_ssize_t offset;
    int op;             /* Py_LT through Py_GE, or one of the updates below */
    double value;
    PyObject *winner;   /* Preserve the selected object, including ties and NaNs. */
} FoldField;

enum { FOLD_ADD = -1, FOLD_SUB = -2 };

static int fold_field_load(IndexedCursor *c, int local, int attr) {
    return indexed_fast(c) == local && indexed_take(c, LOAD_ATTR, attr) >= 0;
}

static int fold_return(IndexedCursor *c, PyCodeObject *co, int assigns) {
    if (indexed_fast(c) != 0) {
        int k = indexed_take(c, LOAD_CONST, -1);
        if (assigns || k < 0 || k >= PyTuple_GET_SIZE(co->co_consts) ||
            PyTuple_GET_ITEM(co->co_consts, k) != Py_None) return 0;
    }
    return indexed_take(c, RETURN_VALUE, 0) >= 0;
}

/* Recognize the shared-store and duplicated-return shapes emitted for
   a conditional expression. Verify both targets, including the join. */
static int fold_select(IndexedCursor *c, PyCodeObject *co, int attr, int assigns) {
    int jump = indexed_take(c, POP_JUMP_IF_FALSE, -1);
    int other = c->pos + jump;
    if (jump < 0 || indexed_take(c, NOT_TAKEN, -1) < 0 || !fold_field_load(c, 0, attr)) return 0;
    int skip = indexed_take(c, JUMP_FORWARD, -1);
    int join = c->pos + skip;
    if (skip < 0 && (indexed_fast(c) != 0 || indexed_take(c, STORE_ATTR, attr/2) < 0 ||
                     !fold_return(c, co, assigns))) return 0;
    if (c->pos != other || !fold_field_load(c, 1, attr) ||
        (skip >= 0 && c->pos != join) || indexed_fast(c) != 0 ||
        indexed_take(c, STORE_ATTR, attr/2) < 0) return 0;
    return skip >= 0 || (fold_return(c, co, assigns) && c->pos == c->end);
}

static int fold_fields(IndexedCursor c, PyCodeObject *co, PyTypeObject *type,
                       int assigns, FoldField *fields) {
    if (indexed_take(&c, RESUME, 0) < 0) return 0;
    int n = 0;
    while (c.pos < c.end) {
        IndexedCursor tail = c;
        if (fold_return(&tail, co, assigns) && tail.pos == tail.end) return n;
        if (n == STENCIL_MAX_FIELDS || indexed_fast(&c) != 0) return 0;
        int inplace = indexed_take(&c, COPY, 1) >= 0;
        int attr = indexed_take(&c, LOAD_ATTR, -1);
        if (attr < 0 || (attr & 1) || attr/2 >= PyTuple_GET_SIZE(co->co_names) ||
            !fold_field_load(&c, 1, attr)) return 0;
        PyObject *name = PyTuple_GET_ITEM(co->co_names, attr/2);
        Py_ssize_t off = rc_st_ref_offset(type, name);
        if (!off) return 0;
        for (int j = 0; j < n; ++j) if (fields[j].offset == off) return 0;
        int cmp = indexed_take(&c, COMPARE_OP, -1);
        int op;
        if (cmp >= 0) {
            op = cmp >> 5;
            if (inplace || !(cmp & 16) || (op != Py_LT && op != Py_LE && op != Py_GT && op != Py_GE) ||
                !fold_select(&c, co, attr, assigns)) return 0;
        } else {
            int bin = indexed_take(&c, BINARY_OP, -1);
            if (bin == NB_ADD || bin == NB_INPLACE_ADD) op = FOLD_ADD;
            else if (bin == NB_SUBTRACT || bin == NB_INPLACE_SUBTRACT) op = FOLD_SUB;
            else return 0;
            if (inplace ? indexed_take(&c, SWAP, 2) < 0 : indexed_fast(&c) != 0) return 0;
            if (indexed_take(&c, STORE_ATTR, attr/2) < 0 || c.pos == c.end) return 0;
        }
        fields[n++] = (FoldField){.offset = off, .op = op};
    }
    return n;
}

static int fold_number(PyObject *obj, int op, double *value) {
    if (!obj) return 0;
    if (PyFloat_CheckExact(obj)) {
        *value = PyFloat_AS_DOUBLE(obj);
        return 1;
    }
    int64_t i;
    if (op < 0 || !flow_int(obj, &i)) return 0;
    *value = (double)i;
    return 1;
}

static int method_fold_run(PyThreadState *ts, _PyInterpreterFrame *f,
                           IndexedReduction *p, PyObject *rows, PyObject **result) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    int start = p->prefix < 0;
    if (Py_SIZE(rows) <= start) return Py_RP_DECLINE;
    PyObject *acc = start ? PySequence_Fast_GET_ITEM(rows, 0) : indexed_local(f, p->prefix);
    if (!acc) return Py_RP_DECLINE;
    PyTypeObject *tp = Py_TYPE(acc);
    if (!(tp->tp_flags & Py_TPFLAGS_HEAPTYPE) || !record_plain_type(tp) ||
        tp->tp_setattro != PyObject_GenericSetAttr || !record_unwatched(acc))
        return Py_RP_DECLINE;
    PyObject *name = PyTuple_GET_ITEM(co->co_names, p->method);
    RecordGuard guard = {.type = tp};
    PyObject *fn;
    PyCodeObject *body = record_method(ts, &guard, name, &fn, 2);
    if (!body || !record_receiver(&guard, acc)) return Py_RP_DECLINE;
    PyObject *raw = PyCode_GetCode(body);
    if (!raw) return Py_RP_ERROR;
    FoldField fields[STENCIL_MAX_FIELDS];
    int n = fold_fields((IndexedCursor){(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(body)},
                        body, tp, p->assigns_receiver, fields);
    Py_DECREF(raw);
    if (!n) return Py_RP_DECLINE;
    int highest = -1;
    for (int j = 0; j < n; ++j) {
        FoldField *field = fields + j;
        PyObject **slot = record_at(acc, field->offset);
        if (!slot) return Py_RP_DECLINE;
        field->winner = *slot;
        if (!fold_number(field->winner, field->op, &field->value)) return Py_RP_DECLINE;
        if (field->offset < 0)
            field->offset = record_inline_offset(tp, (int)(-field->offset-1), &highest);
    }
    /* No Python calls, allocations or visible stores while input words are
       borrowed. If the receiver reappears, read its latest pending value. */
    PyObject **items = PySequence_Fast_ITEMS(rows);
    Py_ssize_t count = Py_SIZE(rows);
    for (Py_ssize_t i = start; i < count; ++i) {
        if (!(i & 255) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            return Py_RP_DECLINE;
        PyObject *row = items[i];
        if (!Py_IS_TYPE(row, tp) || (highest >= 0 && !record_values(row, highest)))
            return Py_RP_DECLINE;
        for (int j = 0; j < n; ++j) {
            FoldField *field = fields + j;
            double lhs = field->value, rhs = lhs;
            PyObject *value = field->winner;
            if (row != acc) {
                value = *(PyObject **)((char *)row + field->offset);
                if (!fold_number(value, field->op, &rhs)) return Py_RP_DECLINE;
            }
            int op = field->op;
            if (op < 0) {
                field->value = op == FOLD_ADD ? lhs + rhs : lhs - rhs;
                /* Two NaNs can propagate different payloads when the compiler
                   exchanges operands. Replay before any visible writes. */
                if (!isfinite(field->value)) return Py_RP_DECLINE;
            } else if (!(op == Py_GT ? lhs > rhs : op == Py_GE ? lhs >= rhs :
                       op == Py_LT ? lhs < rhs : lhs <= rhs)) {
                field->value = rhs;
                field->winner = value;
            }
        }
    }
    /* Pin all outputs before changing any slot, including aliased numbers. */
    for (int j = 0; j < n; ++j) {
        FoldField *field = fields + j;
        field->winner = field->op < 0 ? PyFloat_FromDouble(field->value) : Py_NewRef(field->winner);
        if (!field->winner) {
            while (j) Py_DECREF(fields[--j].winner);
            return Py_RP_ERROR;
        }
    }
    for (int j = 0; j < n; ++j) {
        PyObject **slot = (PyObject **)((char *)acc + fields[j].offset);
        Py_SETREF(*slot, fields[j].winner);
    }
    *result = Py_NewRef(acc);
    p->views += start;
    p->folded_calls += count - start;
    indexed_commit(p, count - start, 1);
    f->instr_ptr = _PyCode_CODE(co) + p->after;
    return Py_RP_RETURN;
}
