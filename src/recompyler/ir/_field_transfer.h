/* A loop over actions whose methods move one ordinary field between
   two records. Resolve paths per batch, then copy references in order:
   each row can consume the value produced by the previous row. */
#include "internal/pycore_list.h"
#include "internal/pycore_tuple.h"

typedef struct {
    Py_ssize_t flag, yes, no;
    int64_t test;
    int invert;
} TransferPath;

/* A left-associated expression of guarded record fields, or an empty
   action. Both arms of a conditional use this same representation. */
typedef struct {
    TransferPath inputs[4], target;
    int count, ops[3];
    PyObject *read, *write;
    PyTypeObject *record;
    Py_ssize_t src, dst;
} TransferExpr;

typedef struct {
    RecordGuard guard;
    TransferPath condition;
    TransferExpr branch[2];
} Transfer;

static int transfer_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    if (PyBytes_GET_SIZE(co->co_exceptiontable) || indexed_fast(&c) != p->cell) return 0;
    int attr = indexed_take(&c, LOAD_ATTR, -1);
    if (attr < 0 || !(attr & 1) || attr/2 >= PyTuple_GET_SIZE(co->co_names) ||
        indexed_take(&c, CALL, 0) < 0 || indexed_take(&c, POP_TOP, 0) < 0 ||
        indexed_take(&c, JUMP_BACKWARD, c.pos+2-p->header) < 0 || c.pos != p->exhausted-1) return 0;
    p->flow.sink = FLOW_TRANSFER;
    p->flow.key = attr/2;
    p->after = c.pos-2;
    p->expr = p->prefix = p->names[0] = -1;
    p->distinct = 0;
    p->consumers = 1;
    return 1;
}

/* Resolve exact integer constants without executing class lookup hooks. */
static int transfer_constant(IndexedCursor *c, PyCodeObject *co, PyObject *fn, int64_t *test) {
    int k = indexed_take(c, LOAD_SMALL_INT, -1);
    if (k >= 0) { *test = k; return 1; }
    k = indexed_take(c, LOAD_CONST, -1);
    if (k >= 0) return k < PyTuple_GET_SIZE(co->co_consts) && flow_int(PyTuple_GET_ITEM(co->co_consts,k),test);
    k = indexed_take(c, LOAD_GLOBAL, -1);
    if (k < 0 || k & 1) return 0;
    PyObject *g = PyFunction_GET_GLOBALS(fn), *name = indexed_name(co, k/2);
    if (!name || !PyDict_CheckExact(g) || !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys)) return 0;
    PyObject *value = PyDict_GetItem(g, name);
    if (!value) return 0;
    if (Py_IS_TYPE(value, &PyType_Type)) {
        int attr = indexed_take(c, LOAD_ATTR, -1);
        name = attr < 0 || attr & 1 ? NULL : indexed_name(co, attr/2);
        if (!name || _PyType_Lookup(&PyType_Type, name) || !record_plain_type((PyTypeObject *)value))
            return 0;
        value = _PyType_Lookup((PyTypeObject *)value, name);
    }
    return value && flow_int(value, test);
}

/* Only a batch-local plan may resolve conditional selectors against live
   globals. A reusable getter must be a single unconditional field load. */
static int record_getter(PyCodeObject *body, PyTypeObject *type, PyObject *fn, TransferPath *path) {
    PyObject *raw = PyCode_GetCode(body);
    if (!raw) return 0;
    IndexedCursor cur = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(body)};
    int ok = 0;
    if (indexed_take(&cur, RESUME, 0) < 0) goto done;
    Py_ssize_t off = indexed_field_load(&cur, body, type);
    if (!off) goto done;
    if (indexed_take(&cur, RETURN_VALUE, 0) >= 0) {
        path->yes = off;
        ok = cur.pos == cur.end;
        goto done;
    }
    path->flag = off;
    if (!fn || !transfer_constant(&cur, body, fn, &path->test)) goto done;
    int cmp = indexed_take(&cur, COMPARE_OP, -1);
    if (cmp < 0 || !(cmp & 16) || ((cmp >> 5) != Py_EQ && (cmp >> 5) != Py_NE)) goto done;
    path->invert = (cmp >> 5) == Py_NE;
    int jump = indexed_take(&cur, POP_JUMP_IF_FALSE, -1), other = cur.pos + jump;
    if (jump < 0 || indexed_take(&cur, NOT_TAKEN, 0) < 0) goto done;
    path->yes = indexed_field_load(&cur, body, type);
    if (!path->yes || indexed_take(&cur, RETURN_VALUE, 0) < 0 || cur.pos != other) goto done;
    path->no = indexed_field_load(&cur, body, type);
    ok = path->no && indexed_take(&cur, RETURN_VALUE, 0) >= 0 && cur.pos == cur.end;
done:
    Py_DECREF(raw);
    return ok;
}

static int transfer_path(PyThreadState *ts, Transfer *plan, IndexedCursor *c,
                         PyCodeObject *co, TransferPath *path) {
    if (indexed_fast(c) != 0) return 0;
    int attr = indexed_take(c, LOAD_ATTR, -1);
    if (attr < 0) return 0;
    PyObject *name = indexed_name(co, attr/2);
    if (!(attr & 1)) return name && (path->yes = rc_st_ref_offset(plan->guard.type, name)) != 0;
    if (indexed_take(c, CALL, 0) < 0) return 0;
    PyObject *fn;
    PyCodeObject *body = record_method(ts, &plan->guard, name, &fn, 1);
    return body && record_getter(body, plan->guard.type, fn, path);
}

static int transfer_expr(PyThreadState *ts, Transfer *plan, IndexedCursor *c,
                         PyCodeObject *body, TransferExpr *expr) {
    int literal = indexed_take(c, LOAD_CONST, -1);
    if (literal < 0) {
        for (;;) {
            TransferPath path = {0};
            if (!transfer_path(ts, plan, c, body, &path)) return 0;
            int read = indexed_take(c, LOAD_ATTR, -1);
            if (read < 0) {
                expr->target = path;
                break;
            }
            if ((read & 1) || expr->count == 4) return 0;
            PyObject *name = indexed_name(body, read/2);
            if (!name) return 0;
            if (expr->count) {
                int op = indexed_take(c, BINARY_OP, -1);
                if (name != expr->read || (op != NB_MULTIPLY && op != NB_ADD &&
                    op != NB_SUBTRACT && op != NB_TRUE_DIVIDE)) return 0;
                expr->ops[expr->count-1] = op;
            }
            expr->read = name;
            expr->inputs[expr->count++] = path;
        }
        expr->write = indexed_name(body, indexed_take(c, STORE_ATTR, -1));
        if (!expr->count || !expr->write) return 0;
        literal = indexed_take(c, LOAD_CONST, -1);
    }
    return literal >= 0 && literal < PyTuple_GET_SIZE(body->co_consts) &&
           PyTuple_GET_ITEM(body->co_consts, literal) == Py_None &&
           indexed_take(c, RETURN_VALUE, 0) >= 0;
}

static int transfer_decode(PyThreadState *ts, Transfer *plan, PyObject *name) {
    if (!record_plain_type(plan->guard.type)) return 0;
    PyObject *fn;
    PyCodeObject *body = record_method(ts, &plan->guard, name, &fn, 1);
    if (!body) return 0;
    PyObject *raw = PyCode_GetCode(body);
    if (!raw) return 0;
    IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(body)};
    int ok = 0;
    if (indexed_take(&c, RESUME, 0) < 0) goto done;
    IndexedCursor test = c;
    Py_ssize_t flag = indexed_field_load(&test, body, plan->guard.type);
    if (flag && test.pos < test.end && test.s[2*test.pos] != LOAD_ATTR) {
        TransferPath *cond = &plan->condition;
        cond->flag = flag;
        if (!transfer_constant(&test, body, fn, &cond->test)) goto done;
        int cmp = indexed_take(&test, COMPARE_OP, -1);
        int jump = indexed_take(&test, POP_JUMP_IF_FALSE, -1), other = test.pos + jump;
        if (cmp < 0 || !(cmp & 16) || ((cmp >> 5) != Py_EQ && (cmp >> 5) != Py_NE) ||
            jump < 0 || indexed_take(&test, NOT_TAKEN, 0) < 0) goto done;
        cond->invert = (cmp >> 5) == Py_NE;
        if (!transfer_expr(ts, plan, &test, body, plan->branch+1) || test.pos != other) goto done;
        c = test;
    }
    ok = transfer_expr(ts, plan, &c, body, plan->branch) && c.pos == c.end;
done:
    Py_DECREF(raw);
    return ok;
}

static PyObject *transfer_select(PyObject *row, TransferPath *path) {
    Py_ssize_t offset = path->yes;
    if (path->flag) {
        PyObject **flag = record_at(row, path->flag);
        int64_t v;
        if (!flag || !*flag || !flow_int(*flag, &v)) return NULL;
        if ((v == path->test) == path->invert) offset = path->no;
    }
    PyObject **value = record_at(row, offset);
    return value ? *value : NULL;
}

static int transfer_stage(Transfer *plan, PyObject *row, IndexedBatch *batch,
                          PyObject **temp) {
    if (!record_receiver(&plan->guard, row)) return 0;
    TransferPath *cond = &plan->condition;
    int branch = 0;
    if (cond->flag) {
        PyObject **flag = record_at(row, cond->flag);
        int64_t value;
        if (!flag || !*flag || !flow_int(*flag, &value)) return 0;
        branch = (value == cond->test) != cond->invert;
    }
    TransferExpr *e = plan->branch + branch;
    if (!e->count) return 1;
    PyObject *a = transfer_select(row, e->inputs), *b = transfer_select(row, &e->target);
    if (!a || !b) return 0;
    if (!e->record) {
        e->record = Py_TYPE(a);
        if (e->record->tp_setattro != PyObject_GenericSetAttr || !record_plain_type(e->record))
            return 0;
        e->src = rc_st_ref_offset(e->record, e->read);
        e->dst = rc_st_ref_offset(e->record, e->write);
        if (!e->src || !e->dst) return 0;
    }
    if (!Py_IS_TYPE(a, e->record) || !Py_IS_TYPE(b, e->record) || !record_unwatched(b)) return 0;
    PyObject **src = record_at(a, e->src), **dst = record_at(b, e->dst);
    if (e->count > 1) {
        if (!src || !indexed_scalar(*src)) return 0;
        PyObject *value = Py_NewRef(indexed_pending(batch, src));
        for (int i = 1; i < e->count; ++i) {
            PyObject *rhs = transfer_select(row, e->inputs+i);
            PyObject **ptr = rhs && Py_IS_TYPE(rhs, e->record) ? record_at(rhs, e->src) : NULL;
            if (!ptr || !indexed_scalar(*ptr)) { Py_DECREF(value); return 0; }
            PyObject *operand = indexed_pending(batch, ptr);
            if (value == Py_None || operand == Py_None) { Py_DECREF(value); return 0; }
            int op = e->ops[i-1];
            PyObject *next = op == NB_ADD ? PyNumber_Add(value, operand) :
                             op == NB_SUBTRACT ? PyNumber_Subtract(value, operand) :
                             op == NB_MULTIPLY ? PyNumber_Multiply(value, operand) :
                             PyNumber_TrueDivide(value, operand);
            Py_DECREF(value);
            if (!next) { PyErr_Clear(); return 0; }
            value = next;
        }
        *temp = value;
        src = temp;
    }
    return indexed_stage(batch, src, dst);
}

/* Only lift an unobserved traversal of an argument or ordinary field
   with no work after exhaustion. All other callers keep the backedge. */
static int transfer_outer(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    c.pos = 0;
    int args = co->co_argcount + co->co_kwonlyargcount;
    if (p->cell < args || co->co_nlocalsplus != co->co_nlocals ||
        indexed_take(&c, RESUME, 0) < 0) return -1;
    int rows = indexed_fast(&c);
    if (rows < 0 || rows >= args) return -1;
    int attr = indexed_take(&c, LOAD_ATTR, -1);
    if ((attr >= 0 && ((attr & 1) || !indexed_name(co, attr/2))) ||
        indexed_take(&c, GET_ITER, 0) < 0 || c.pos != p->header) return -1;
    c.pos = p->exhausted + 1;
    int none = indexed_take(&c, LOAD_CONST, -1);
    if (none < 0 || none >= PyTuple_GET_SIZE(co->co_consts) ||
        PyTuple_GET_ITEM(co->co_consts, none) != Py_None ||
        indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return -1;
    p->flow.base = attr < 0 ? -1 : attr/2;
    return rows;
}

static int transfer_whole(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p,
                          PyObject *rows, PyObject **result) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    if (p->flow.base >= 0) {
        if (!record_plain_type(Py_TYPE(rows))) return Py_RP_DECLINE;
        PyObject *name = indexed_name(co, p->flow.base);
        PyObject **ptr = record_at(rows, rc_st_ref_offset(Py_TYPE(rows), name));
        rows = ptr ? *ptr : NULL;
    }
    /* A list subclass with the original iterator traverses list storage
       directly. An overridden __iter__ must run through Python. */
    if (!rows || !((PyList_Check(rows) && Py_TYPE(rows)->tp_iter == PyList_Type.tp_iter) ||
                   PyTuple_CheckExact(rows)) || Py_SIZE(rows) > 256) return Py_RP_DECLINE;
    IndexedMove moves[256];
    PyObject *temps[256] = {0};
    Transfer plans[4] = {0};
    IndexedBatch batch = {.moves = moves};
    int types = 0, complete = 0;
    for (Py_ssize_t i = 0; i < Py_SIZE(rows); ++i) {
        PyObject *row = PySequence_Fast_GET_ITEM(rows, i);
        int k = 0;
        while (k < types && plans[k].guard.type != Py_TYPE(row)) ++k;
        if (k == types) {
            if (types == 4) goto done;
            plans[types++].guard.type = Py_TYPE(row);
            if (!transfer_decode(ts, plans+k, indexed_name(co, p->flow.key))) goto done;
        }
        if (!transfer_stage(plans+k, row, &batch, temps+i)) goto done;
    }
    /* A store into an action could change a future selector or method. */
    for (int i = 0; i < types; ++i)
        for (int j = 0; j < types; ++j)
            for (int b = 0; b < 2; ++b)
                if (plans[i].guard.type == plans[j].branch[b].record) goto done;
    if (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK) goto done;
    indexed_publish(moves, batch.count);
    complete = 1;
done:
    for (Py_ssize_t i = 0; i < Py_SIZE(rows); ++i) Py_XDECREF(temps[i]);
    if (!complete) return PyErr_Occurred() ? Py_RP_ERROR : Py_RP_DECLINE;
    p->folded_calls += Py_SIZE(rows);
    indexed_commit(p, Py_SIZE(rows), 1);
    f->instr_ptr = _PyCode_CODE(co) + Py_SIZE(co) - 1;
    *result = Py_NewRef(Py_None);
    return Py_RP_RETURN;
}

static int transfer_run(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p, PyObject *it) {
    PyCodeObject *co = _PyFrame_GetCode(f);
    if (!tier0_unobserved(ts, co) || Py_TYPE(it) != &PyListIter_Type) return Py_RP_DECLINE;
    _PyListIterObject *iter = (_PyListIterObject *)it;
    PyListObject *rows = iter->it_seq;
    Py_ssize_t start = iter->it_index;
    PyObject *old = indexed_local(f, p->cell);
    if (!rows || start < 0 || start >= Py_SIZE(rows) || (old && Py_REFCNT(old) == 1 && !indexed_plain(old)))
        return Py_RP_DECLINE;
    Transfer plan = {.guard = {.type = Py_TYPE(PyList_GET_ITEM(rows, start))}};
    /* Avoid decoding the same unsupported body on every backedge.
       Retry at a new loop or on type changes. No positives are cached. */
    if (start > 1 && p->declined_version && p->declined_version == plan.guard.type->tp_version_tag)
        return Py_RP_DECLINE;
    if (!transfer_decode(ts, &plan, indexed_name(co, p->flow.key))) {
        p->declined_version = plan.guard.type->tp_version_tag;
        return PyErr_Occurred() ? Py_RP_ERROR : Py_RP_DECLINE;
    }
    p->declined_version = 0;
    Py_ssize_t pos = start;
    for (; pos < Py_SIZE(rows); ++pos) {
        if (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK) break;
        PyObject *row = PyList_GET_ITEM(rows, pos);
        IndexedMove move;
        PyObject *temp = NULL;
        IndexedBatch batch = {.moves = &move};
        if (!Py_IS_TYPE(row, plan.guard.type) || !transfer_stage(&plan, row, &batch, &temp)) {
            Py_XDECREF(temp);
            break;
        }
        indexed_publish(&move, batch.count);
        Py_XDECREF(temp);
    }
    if (pos == start) return Py_RP_DECLINE;
    iter->it_index = pos;
    flow_set(f, p->cell, Py_NewRef(PyList_GET_ITEM(rows, pos-1)));
    p->folded_calls += pos-start;
    indexed_commit(p, pos-start, 0);
    /* Recheck pending events on the original backedge. Unsupported
       rows have not been consumed and are still owned by Python. */
    return Py_RP_CONTINUE;
}
