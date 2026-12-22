/* Prefixes of range loops on the real interpreter stack. Each operation
   ends with an empty operand stack above the iterator. A failed guard can
   therefore resume at that operation, even after an earlier store. */
enum { SCAN_ADD, SCAN_ROTATE, SCAN_DIFFERENCE, SCAN_CONSTANT };
typedef struct {
    int kind, target, arg, after;
} ScanOp;

typedef struct {
    int header, index, count, entry, condition, bound, reversed, range;
    int compare, equal, other, repeat;
    int ret, times, limit, reverse, range_name, reverse_name;
    ScanOp ops[4];
    uint64_t edges[16];
    unsigned long long steps;
} IndexedScan;

/* Return the first slot in a pair of locals ending in the induction slot. */
static int scan_pair(IndexedCursor *c, int index) {
    int pair = indexed_take(c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1);
    if (pair >= 0) return (pair & 15) == index ? pair >> 4 : -1;
    int slot = indexed_fast(c);
    return slot >= 0 && indexed_fast(c) == index ? slot : -1;
}

static int scan_none(IndexedCursor *c, PyCodeObject *co) {
    int arg = indexed_take(c, LOAD_CONST, -1);
    return arg >= 0 && arg < PyTuple_GET_SIZE(co->co_consts) &&
        PyTuple_GET_ITEM(co->co_consts, arg) == Py_None;
}

static int scan_operation(IndexedCursor c, PyCodeObject *co, int index, ScanOp *out) {
    int target, kind, arg = indexed_take(&c, LOAD_SMALL_INT, -1);
    if (arg >= 0) {
        kind = SCAN_CONSTANT;
        target = scan_pair(&c, index);
        if (indexed_take(&c, STORE_SUBSCR, -1) < 0) return 0;
    } else {
        target = scan_pair(&c, index);
        if (target < 0 || target == index || target >= co->co_nlocals) return 0;
        if (indexed_take(&c, COPY, 2) >= 0) {
            kind = SCAN_ADD;
            if (indexed_take(&c, COPY, 2) < 0 || indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0)
                return 0;
            arg = indexed_take(&c, LOAD_SMALL_INT, -1);
            int op = indexed_take(&c, BINARY_OP, -1);
            if (arg < 0 || (op != NB_INPLACE_ADD && op != NB_INPLACE_SUBTRACT) ||
                indexed_take(&c, SWAP, 3) < 0 || indexed_take(&c, SWAP, 2) < 0 ||
                indexed_take(&c, STORE_SUBSCR, -1) < 0) return 0;
            if (op == NB_INPLACE_SUBTRACT) arg = -arg;
        } else if (indexed_take(&c, BINARY_OP, NB_SUBTRACT) >= 0) {
            kind = SCAN_DIFFERENCE;
            arg = target;
            target = scan_pair(&c, index);
            if (indexed_take(&c, STORE_SUBSCR, -1) < 0) return 0;
        } else {
            /* a[i:] = a[i+1:] + a[i:i+1] */
            kind = SCAN_ROTATE;
            if (indexed_take(&c, LOAD_SMALL_INT, 1) < 0 ||
                indexed_take(&c, BINARY_OP, NB_ADD) < 0 || !scan_none(&c, co) ||
                indexed_take(&c, BINARY_SLICE, -1) < 0 || scan_pair(&c, index) != target ||
                indexed_fast(&c) != index || indexed_take(&c, LOAD_SMALL_INT, 1) < 0 ||
                indexed_take(&c, BINARY_OP, NB_ADD) < 0 ||
                indexed_take(&c, BINARY_SLICE, -1) < 0 || indexed_take(&c, BINARY_OP, NB_ADD) < 0 ||
                scan_pair(&c, index) != target || !scan_none(&c, co) ||
                indexed_take(&c, STORE_SLICE, -1) < 0) return 0;
        }
    }
    if (target < 0 || target == index || target >= co->co_nlocals) return 0;
    *out = (ScanOp){kind, target, arg, c.pos};
    return 1;
}

/* Optionally enter from an enclosing while loop that creates the range.
   A replaced builtin or non-integer condition leaves the whole setup to Python. */
static int scan_entry(IndexedCursor c, PyCodeObject *co, IndexedScan *p) {
    int condition = indexed_fast(&c);
    if (condition >= 0 && (condition >= co->co_nlocals || indexed_take(&c, TO_BOOL, -1) < 0 ||
        indexed_take(&c, POP_JUMP_IF_FALSE, -1) < 0 || indexed_take(&c, NOT_TAKEN, -1) < 0))
        return 0;
    int rev = c.pos;
    if (!indexed_global(&c, co, "reversed")) return 0;
    int range = c.pos;
    if (!indexed_global(&c, co, "range")) return 0;
    int bound = indexed_fast(&c);
    if (bound < 0 || bound >= co->co_nlocals || indexed_take(&c, CALL, 1) < 0 ||
        indexed_take(&c, CALL, 1) < 0 || indexed_take(&c, GET_ITER, -1) < 0 ||
        c.pos != p->header) return 0;
    p->condition = condition;
    p->bound = bound;
    p->reversed = c.s[2*rev+1] >> 1;
    p->range = c.s[2*range+1] >> 1;
    return 1;
}

static int scan_plan(IndexedCursor c, PyCodeObject *co, IndexedScan *plan) {
    IndexedScan p = {0};
    p.header = c.pos;
    p.entry = p.compare = p.repeat = -1;
    int span = indexed_take(&c, FOR_ITER, -1);
    int end = c.pos + span;
    p.index = indexed_take(&c, STORE_FAST, -1);
    if (span < 0 || p.index < 0 || p.index >= co->co_nlocals || end >= c.end ||
        c.s[2*end] != END_FOR) return 0;
    while (p.count < 4 && scan_operation(c, co, p.index, &p.ops[p.count])) {
        ScanOp *op = &p.ops[p.count++];
        c.pos = op->after;
        if (p.count == 1 && op->kind == SCAN_ADD) {
            IndexedCursor branch = c;
            if (scan_pair(&branch, p.index) == op->target &&
                indexed_take(&branch, BINARY_OP, NB_SUBSCR) >= 0) {
                int value = indexed_take(&branch, LOAD_SMALL_INT, -1);
                /* CPython 3.14 COMPARE_OP bool(==). */
                if (value >= 0 && indexed_take(&branch, COMPARE_OP, 88) >= 0) {
                    int skip = indexed_take(&branch, POP_JUMP_IF_FALSE, -1);
                    if (skip >= 0 && branch.pos + skip <= end &&
                        indexed_take(&branch, NOT_TAKEN, -1) >= 0) {
                        p.compare = value;
                        p.other = branch.pos - 1 + skip;
                        p.equal = branch.pos;
                        c = branch;
                    }
                }
            }
        }
    }
    if (!p.count || c.pos > end) return 0;
    int found = 0;
    /* The enclosing loop may continue after END_FOR (for example after break). */
    for (int j = c.pos; j < c.end; ++j) {
        if (c.s[2*j] != JUMP_BACKWARD) continue;
        int to = j + 2 - c.s[2*j+1];
        if (to == p.header && j < end) {
            if (j == c.pos) p.repeat = j;
        } else if (to >= 0 && to < p.header && p.entry < 0 &&
                   scan_entry((IndexedCursor){c.s, to, c.end}, co, &p)) {
            p.entry = j;
        } else continue;
        p.edges[j >> 6] |= 1ULL << (j & 63);
        found = 1;
    }
    /* Do not displace a larger stencil for a lone, partial integer store. */
    if (!found || (p.entry < 0 && p.repeat < 0 && p.ops[0].kind != SCAN_ROTATE)) return 0;
    *plan = p;
    return 1;
}

static int scan_builtin(PyThreadState *ts, _PyInterpreterFrame *f, int slot) {
    PyObject *g = f->f_globals, *b = f->f_builtins, *base = ts->interp->builtins_copy;
    if (!base || !PyDict_CheckExact(g) || !PyDict_CheckExact(b) ||
        !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) || !DK_IS_UNICODE(((PyDictObject *)b)->ma_keys))
        return 0;
    PyObject *name = PyTuple_GET_ITEM(_PyFrame_GetCode(f)->co_names, slot);
    PyObject *expected = PyDict_GetItem(base, name);
    return expected && !PyDict_GetItem(g, name) && PyDict_GetItem(b, name) == expected;
}

static int scan_int(PyObject *x) {
    return x && PyLong_CheckExact(x) && PyUnstable_Long_IsCompact((PyLongObject *)x);
}

/* Reuse the inner scan proof. Match only a complete enclosing range or
   countdown and an immediate return of the mutated argument. */
static int scan_outer(IndexedCursor c, PyCodeObject *co, IndexedScan *p) {
    int args = co->co_argcount + co->co_kwonlyargcount;
    if (co->co_flags & (CO_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        co->co_nlocalsplus != co->co_nlocals || PyBytes_GET_SIZE(co->co_exceptiontable) ||
        indexed_take(&c, RESUME, 0) < 0 || p->index < args || p->repeat < 0) return 0;
    ScanOp op = p->ops[0];
    if (op.target >= args || (op.kind == SCAN_DIFFERENCE && op.arg >= args)) return 0;
    int times, header, end, exit = -1;
    if (p->compare >= 0) {
        if (p->count != 2 || op.kind != SCAN_ADD ||
            p->ops[1].target != op.target || p->ops[1].kind != SCAN_CONSTANT) return 0;
        header = c.pos;
        times = indexed_fast(&c);
        if (indexed_take(&c, TO_BOOL, 0) < 0) return 0;
        int skip = indexed_take(&c, POP_JUMP_IF_FALSE, -1);
        exit = c.pos + skip;
        if (skip < 0 || indexed_take(&c, NOT_TAKEN, 0) < 0) return 0;
        end = -1;
    } else {
        if (p->count != 1 || !indexed_global(&c, co, "range")) return 0;
        times = indexed_fast(&c);
        if (indexed_take(&c, CALL, 1) < 0 || indexed_take(&c, GET_ITER, 0) < 0) return 0;
        header = c.pos;
        int span = indexed_take(&c, FOR_ITER, -1);
        end = c.pos + span;
        int outer = indexed_take(&c, STORE_FAST, -1);
        if (span < 0 || outer < args || outer >= co->co_nlocals || outer == p->index) return 0;
    }
    if (times < 0 || times >= args) return 0;
    IndexedCursor saved = c;
    int rev = indexed_global(&c, co, "reversed");
    if (!rev) c = saved;
    int range = c.pos;
    if (!indexed_global(&c, co, "range")) return 0;
    int limit = indexed_fast(&c);
    if (limit < 0 || limit >= args || (exit >= 0 && times == limit) ||
        indexed_take(&c, CALL, 1) < 0 || (rev && indexed_take(&c, CALL, 1) < 0) ||
        indexed_take(&c, GET_ITER, 0) < 0 || c.pos != p->header) return 0;
    int span = indexed_take(&c, FOR_ITER, -1);
    int stop = c.pos + span;
    if (p->repeat != p->ops[p->count-1].after) return 0;
    c.pos = p->repeat;
    if (indexed_take(&c, JUMP_BACKWARD, c.pos+2-p->header) < 0) return 0;
    if (exit >= 0 && (c.pos != p->other || indexed_take(&c, POP_TOP, 0) < 0 ||
                      indexed_take(&c, JUMP_FORWARD, 2) < 0)) return 0;
    if (c.pos != stop || indexed_take(&c, END_FOR, 0) < 0 || indexed_take(&c, POP_ITER, 0) < 0)
        return 0;
    if (exit >= 0) {
        if (indexed_fast(&c) != times || indexed_take(&c, LOAD_SMALL_INT, 1) < 0 ||
            indexed_take(&c, BINARY_OP, NB_INPLACE_SUBTRACT) < 0 ||
            indexed_take(&c, STORE_FAST, times) < 0 ||
            indexed_take(&c, JUMP_BACKWARD, c.pos+2-header) < 0 || c.pos != exit) return 0;
    } else if (!flow_end(&c, header, end)) return 0;
    if (indexed_fast(&c) != op.target || indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end)
        return 0;
    p->times = times;
    p->limit = limit;
    p->reverse = rev;
    p->reverse_name = c.s[2*saved.pos+1] >> 1;
    p->range_name = c.s[2*range+1] >> 1;
    p->ret = c.pos-1;
    return 1;
}

/* Compose the index permutation in scratch space. The final commit
   transfers each owned pointer once, including duplicate references. */
static void scan_permute(PyObject **items, int n, int width, int reverse, int repeats) {
    int map[256], next[256];
    PyObject *scratch[256];
    for (int i = 0; i < n; ++i) map[i] = i;
    for (int k = 0; k < width; ++k) {
        int i = reverse ? width-1-k : k, first = map[i];
        memmove(map+i, map+i+1, (n-i-1)*sizeof(int));
        map[n-1] = first;
    }
    for (;;) {
        if (repeats & 1) {
            for (int i = 0; i < n; ++i) scratch[i] = items[map[i]];
            memcpy(items, scratch, n*sizeof(*items));
        }
        if (!(repeats >>= 1)) break;
        for (int i = 0; i < n; ++i) next[i] = map[map[i]];
        memcpy(map, next, n*sizeof(int));
    }
}

/* Compute exact integer stores privately. A failed guard, event or
   allocation before publication leaves the input entirely untouched. */
static int scan_whole(PyThreadState *ts, _PyInterpreterFrame *f, IndexedScan *p, PyObject **out) {
    ScanOp op = p->ops[0];
    PyObject *a = indexed_local(f, op.target);
    int64_t width, repeats, base = 0;
    if (!a || !PyList_CheckExact(a) || !scan_builtin(ts, f, p->range_name) ||
        (p->reverse && !scan_builtin(ts, f, p->reverse_name)) ||
        !flow_int(indexed_local(f, p->limit), &width) ||
        !flow_int(indexed_local(f, p->times), &repeats) ||
        width <= 0 || width > 256 || repeats <= 0 || width > PyList_GET_SIZE(a)) return 0;
    PyObject **items = ((PyListObject *)a)->ob_item;
    unsigned long long steps = 0;
    if (op.kind == SCAN_ROTATE) {
        if (PyList_GET_SIZE(a) > 256) return 0;
        scan_permute(items, (int)PyList_GET_SIZE(a), (int)width, p->reverse, (int)repeats);
        steps = width*repeats;
    } else {
        if (op.kind == SCAN_DIFFERENCE && !flow_int(indexed_local(f, op.arg), &base)) return 0;
        PyObject *fresh[256];
        int64_t calls = repeats;
        int n = 0;
        for (; n < width && calls; ++n) {
            int i = p->reverse ? (int)width-1-n : n;
            int64_t x;
            if (!flow_int(items[i], &x)) goto miss;
            steps += calls;
            if (p->compare >= 0) {
                /* Only equality propagates to the next index. Count the
                   first crossing and subsequent full reset cycles. */
                int64_t distance = p->compare - x, delta = op.arg;
                if (!delta) goto miss;
                int64_t first = distance / delta;
                if (distance % delta || first <= 0 || first > calls) {
                    x += calls * delta;
                    calls = 0;
                } else {
                    int64_t reset = p->ops[1].arg, remaining = calls-first;
                    int64_t period = (p->compare-reset) / delta;
                    calls = 1;
                    if ((p->compare-reset) % delta == 0 && period > 0) {
                        calls += remaining/period;
                        remaining %= period;
                    }
                    x = reset + remaining*delta;
                }
            } else if (op.kind == SCAN_ADD) x += op.arg*calls;
            else x = op.kind == SCAN_CONSTANT ? op.arg : base-i;
            fresh[n] = PyLong_FromLongLong(x);
            if (!fresh[n]) { PyErr_Clear(); goto miss; }
        }
        for (int j = 0; j < n; ++j) {
            int pos = p->reverse ? (int)width-1-j : j;
            Py_SETREF(items[pos], fresh[j]);
        }
        goto done;
miss:
        while (n) Py_DECREF(fresh[--n]);
        return 0;
    }
done:
    p->steps += steps;
    *out = Py_NewRef(a);
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + p->ret;
    return 1;
}

static _PyRangeIterObject *scan_reversed(PyThreadState *ts, _PyInterpreterFrame *f, IndexedScan *p) {
    if (p->condition >= 0) {
        PyObject *cond = indexed_local(f, p->condition);
        if (cond != Py_True && (!scan_int(cond) || !PyUnstable_Long_CompactValue((PyLongObject *)cond)))
            return NULL;
    }
    PyObject *limit = indexed_local(f, p->bound);
    if (!scan_int(limit) || !scan_builtin(ts, f, p->reversed) || !scan_builtin(ts, f, p->range))
        return NULL;
    long n = (long)PyUnstable_Long_CompactValue((PyLongObject *)limit);
    if (n <= 0) return NULL;
    _PyRangeIterObject *it = PyObject_New(_PyRangeIterObject, &PyRangeIter_Type);
    if (!it) { PyErr_Clear(); return NULL; }
    it->start = n-1;
    it->step = -1;
    it->len = n;
    return it;
}

/* Only exact integer stores can release a reference here. Rotation moves
   owned pointers within one list, with no incref/decref or temporary slices. */
static int scan_apply(_PyInterpreterFrame *f, ScanOp op, long i, long long *value) {
    PyObject *a = indexed_local(f, op.target);
    if (!a || !PyList_CheckExact(a) || i < 0 || i >= PyList_GET_SIZE(a)) return 0;
    PyObject **items = ((PyListObject *)a)->ob_item + i;
    if (op.kind == SCAN_ROTATE) {
        Py_ssize_t count = PyList_GET_SIZE(a) - i;
        if (count > 256) return 0;
        if (count > 1) {
            PyObject *head = items[0];
            memmove(items, items + 1, (count - 1) * sizeof(*items));
            items[count-1] = head;
        }
        return 1;
    }
    PyObject *old = items[0];
    if (!scan_int(old)) return 0;
    if (op.kind == SCAN_ADD)
        *value = (long long)PyUnstable_Long_CompactValue((PyLongObject *)old) + op.arg;
    else if (op.kind == SCAN_CONSTANT) *value = op.arg;
    else {
        PyObject *base = indexed_local(f, op.arg);
        if (!scan_int(base)) return 0;
        *value = (long long)PyUnstable_Long_CompactValue((PyLongObject *)base) - i;
    }
    PyObject *fresh = PyLong_FromLongLong(*value);
    if (!fresh) { PyErr_Clear(); return 0; }
    items[0] = fresh;
    Py_DECREF(old);
    return 1;
}

static int scan_run(PyThreadState *ts, _PyInterpreterFrame *f, IndexedScan *p, int pc) {
    _PyRangeIterObject *it;
    int entering = pc == p->entry;
    if (entering) {
        it = scan_reversed(ts, f, p);
        if (!it) return 0;
    } else {
        if (f->stackpointer <= _PyFrame_Stackbase(f)) return 0;
        PyObject *obj = PyStackRef_AsPyObjectBorrow(f->stackpointer[-1]);
        if (Py_TYPE(obj) != &PyRangeIter_Type) return 0;
        it = (_PyRangeIterObject *)obj;
    }
    PyObject *prev = indexed_local(f, p->index);
    int consumed = 0, resume = p->header;
    if (!prev || PyLong_CheckExact(prev)) {
        /* Bound the delay before returning to the interpreter's event poll. */
        while (it->len > 0 && consumed < 32) {
            long i = it->start;
            if (i < 0) break;
            PyObject *index = PyLong_FromLong(i);
            if (!index) { PyErr_Clear(); break; }
            long long value = 0;
            if (!scan_apply(f, p->ops[0], i, &value)) {
                Py_DECREF(index);
                break;
            }
            if (entering && !consumed)
                *f->stackpointer++ = PyStackRef_FromPyObjectSteal((PyObject *)it);
            ++consumed;
            it->start = (long)((unsigned long)i + (unsigned long)it->step);
            --it->len;
            _PyStackRef previous = f->localsplus[p->index];
            f->localsplus[p->index] = PyStackRef_FromPyObjectSteal(index);
            PyStackRef_XCLOSE(previous);
            resume = p->ops[0].after;
            if (p->compare >= 0) {
                if (value != p->compare) { resume = p->other; break; }
                resume = p->equal;
            }
            for (int j = 1; j < p->count; ++j) {
                if (!scan_apply(f, p->ops[j], i, &value)) break;
                resume = p->ops[j].after;
            }
            if (resume != p->repeat) break;
            resume = p->header;
        }
    }
    if (!consumed) {
        if (entering) Py_DECREF(it);
        return 0;
    }
    p->steps += consumed;
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + resume;
    return 1;
}
