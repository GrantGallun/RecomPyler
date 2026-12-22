#include "internal/pycore_ceval.h"

/* Fuse an indexed reduction into its equality test and yield. Verify
   both exits of the comparison, including the cleanup path of a chained
   comparison. The producer remains an actual iterator on the frame. */
typedef struct IndexedFilter {
    IndexedInit init;
    int producer, arg, resume, ret, binary;
} IndexedFilter;

static int filter_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    if (p->consumers || p->prefix < 0 || p->expr < 0 || p->source.sliced ||
        !(co->co_flags & CO_GENERATOR)) return 0;
    IndexedFilter plan = {0};
    if (!init_decode(&c, co, &plan.init) || plan.init.cell != p->cell) return 0;
    int fn = indexed_take(&c, LOAD_GLOBAL, -1);
    if (fn >= 0 && (!(fn & 1) || !indexed_name(co, fn/2))) return 0;
    plan.producer = fn < 0 ? -1 : fn/2;
    plan.arg = indexed_fast(&c);
    if (plan.arg < 0 || plan.arg >= co->co_nlocals ||
        (fn >= 0 && indexed_take(&c, CALL, 1) < 0) ||
        indexed_take(&c, GET_ITER, 0) < 0 || c.pos != p->header) return 0;
    c.pos = p->after;
    int cleanup = -1, second = -1;
    if (indexed_take(&c, SWAP, 2) >= 0) {
        if (indexed_take(&c, COPY, 2) < 0 || indexed_take(&c, COMPARE_OP, 88) < 0) return 0;
        int skip = indexed_take(&c, POP_JUMP_IF_FALSE, -1);
        cleanup = c.pos+skip;
        if (skip < 0 || indexed_take(&c, NOT_TAKEN, 0) < 0 ||
            !indexed_global(&c, co, p->distinct ? "len" : "sum") ||
            (p->distinct && !indexed_global(&c, co, "set"))) return 0;
        IndexSource other;
        if (!indexed_generator(&c, co, p->cell, p->distinct, &other, &second, &plan.binary) ||
            other.sliced || other.slot != p->source.slot) return 0;
    }
    if (indexed_take(&c, COMPARE_OP, 88) < 0) return 0;
    int delta = indexed_take(&c, POP_JUMP_IF_TRUE, -1), yes = c.pos+delta;
    if (delta < 0 || indexed_take(&c, NOT_TAKEN, 0) < 0 ||
        indexed_take(&c, JUMP_BACKWARD, c.pos+2-p->header) < 0) return 0;
    if (second >= 0) {
        if (c.pos != yes) return 0;
        int jump = indexed_take(&c, JUMP_FORWARD, -1);
        yes = c.pos + jump;
        if (jump < 0 || c.pos != cleanup ||
            indexed_take(&c, POP_TOP, 0) < 0 ||
            indexed_take(&c, JUMP_BACKWARD, c.pos+2-p->header) < 0) return 0;
    }
    if (c.pos != yes || indexed_take(&c, LOAD_DEREF, p->cell) < 0 ||
        indexed_take(&c, YIELD_VALUE, 0) < 0) return 0;
    plan.resume = c.pos;
    if (indexed_take(&c, RESUME, -1) < 0 || indexed_take(&c, POP_TOP, 0) < 0 ||
        indexed_take(&c, JUMP_BACKWARD, c.pos+2-p->header) < 0 ||
        c.pos != p->exhausted-1 || indexed_take(&c, END_FOR, 0) < 0 ||
        indexed_take(&c, POP_ITER, 0) < 0) return 0;
    int none = indexed_take(&c, LOAD_CONST, -1);
    plan.ret = c.pos;
    if (none < 0 || none >= PyTuple_GET_SIZE(co->co_consts) ||
        PyTuple_GET_ITEM(co->co_consts, none) != Py_None ||
        indexed_take(&c, RETURN_VALUE, 0) < 0) return 0;
    p->filter = PyMem_Malloc(sizeof(plan));
    if (!p->filter) return 0;
    *p->filter = plan;
    p->second_expr = second;
    return 1;
}

/* Creating an exact generator binds arguments but does not execute its
   body. No call to a wrapper, factory, or arbitrary callable is allowed. */
static PyObject *filter_iter(PyThreadState *ts, _PyInterpreterFrame *f, IndexedFilter *q) {
    PyObject *arg = indexed_local(f, q->arg);
    if (!arg) return NULL;
    if (q->producer < 0) return init_sequence(arg) ? PyObject_GetIter(arg) : NULL;
    PyObject *g = f->f_globals;
    if (!PyDict_CheckExact(g) || !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys)) return NULL;
    PyObject *fn = PyDict_GetItem(g, indexed_name(_PyFrame_GetCode(f), q->producer));
    if (!fn || !PyFunction_Check(fn)) return NULL;
    PyCodeObject *co = (PyCodeObject *)PyFunction_GET_CODE(fn);
    if (!(co->co_flags & CO_GENERATOR) || (co->co_flags & (CO_COROUTINE | CO_ASYNC_GENERATOR)) ||
        !tier0_unobserved(ts, co)) return NULL;
    return PyObject_CallOneArg(fn, arg);
}

static int filter_run(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p,
                      int event, PyObject **out) {
    IndexedFilter *q = p->filter;
    PyCodeObject *co = _PyFrame_GetCode(f);
    _Py_CODEUNIT *base = _PyCode_CODE(co);
    if (f->owner != FRAME_OWNED_BY_GENERATOR || f->frame_obj || ts->current_frame != f ||
        ts->py_recursion_remaining < 12 || !tier0_unobserved(ts, co)) return Py_RP_DECLINE;
    PyObject *it;
    if (event == Py_RP_START) {
        if (f->stackpointer != _PyFrame_Stackbase(f) || !init_run(ts, f, &q->init))
            return Py_RP_DECLINE;
        it = filter_iter(ts, f, q);
        if (!it) {
            if (PyErr_Occurred()) PyErr_Clear();
            return Py_RP_CONTINUE;
        }
        *f->stackpointer++ = PyStackRef_FromPyObjectSteal(it);
    } else {
        if (event != Py_RP_RESUME || f->instr_ptr != base + q->resume ||
            f->stackpointer != _PyFrame_Stackbase(f)+2 ||
            PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]) != Py_None) return Py_RP_DECLINE;
        it = PyStackRef_AsPyObjectBorrow(f->stackpointer[-2]);
        if (!PyGen_CheckExact(it) && !Py_IS_TYPE(it, &PyListIter_Type) &&
            !Py_IS_TYPE(it, &PyTupleIter_Type)) return Py_RP_DECLINE;
        _PyStackRef sent = *--f->stackpointer;
        PyStackRef_CLOSE(sent);
        ++p->suspension.resumes;
    }
    f->instr_ptr = base + p->header;
    PyObject *cell = indexed_local(f, p->cell), *keys = indexed_local(f, p->source.slot);
    PyObject *limit = indexed_local(f, p->prefix);
    int64_t target;
    IndexView view;
    if (!cell || !PyCell_Check(cell) || !limit || !flow_int(limit, &target) ||
        !keys || !Py_IS_TYPE(keys, &PyRange_Type) || !index_view(f, &p->source, keys, 128, &view))
        return Py_RP_CONTINUE;
    unsigned long long rows = 0;
    for (;;) {
        if (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK) {
            /* Use the interpreter's own periodic check at the verified
               loop edge. It may run handlers or expose this frame. */
            f->instr_ptr = base + q->resume + 2;
            if (_Py_HandlePending(ts) < 0) return Py_RP_ERROR;
            f->instr_ptr = base + p->header;
            if (f->frame_obj || !tier0_unobserved(ts, co)) {
                if (rows) indexed_commit(p, rows, 0);
                return Py_RP_CONTINUE;
            }
        }
        /* PyIter_Next may execute arbitrary producer code. Recheck all
           live assumptions after it returns, before replacing the cell. */
        PyObject *row = PyIter_Next(it);
        if (!row) {
            if (PyErr_Occurred()) return Py_RP_ERROR;
            if (f->frame_obj || !tier0_unobserved(ts, co))
                return indexed_resume(f, p, INDEX_EXHAUSTED, NULL);
            _PyStackRef end = *--f->stackpointer;
            PyStackRef_CLOSE(end);
            f->instr_ptr = base+q->ret;
            *out = Py_NewRef(Py_None);
            indexed_commit(p, rows, 1);
            return Py_RP_RETURN;
        }
        /* A producer allocation can request collection during next().
           At this point the item belongs to the real stack, even if a
           handler raises or reads the caller frame. Never repeat next(). */
        if (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK) {
            indexed_resume(f, p, INDEX_PENDING, row);
            if (_Py_HandlePending(ts) < 0) return Py_RP_ERROR;
            row = PyStackRef_AsPyObjectSteal(*--f->stackpointer);
            f->instr_ptr = base + p->header;
        }
        int64_t first, second;
        if (f->frame_obj || !tier0_unobserved(ts, co) || !indexed_bindings(ts, f, p) ||
            !tier0_unobserved(ts, (PyCodeObject *)PyTuple_GET_ITEM(co->co_consts, p->expr)) ||
            !indexed_plain(PyCell_GET(cell)) ||
            !indexed_fold(p->binary, p->distinct, row, view, &first)) goto pending;
        int match = first == target;
        if (match && p->second_expr >= 0) {
            if (!tier0_unobserved(ts, (PyCodeObject *)PyTuple_GET_ITEM(co->co_consts, p->second_expr)) ||
                !indexed_fold(q->binary, p->distinct, row, view, &second)) goto pending;
            match = second == first;
            p->second_entries += view.count+1;
        }
        PyCell_Set(cell, row);
        p->fused_entries += view.count+1;
        ++rows;
        if (match) {
            *out = row;
            ++p->suspension.yields;
            f->instr_ptr = base+q->resume;
            indexed_commit(p, rows, 1);
            return Py_RP_YIELD;
        }
        Py_DECREF(row);
        continue;
pending:
        if (rows) indexed_commit(p, rows, 0);
        return indexed_resume(f, p, INDEX_PENDING, row);
    }
}
