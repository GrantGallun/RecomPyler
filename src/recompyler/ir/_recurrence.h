/* Compile straight-line recurrence bodies to a bounded register schedule.
   Registers 0..31 are current locals, 32..47 results and 48..55 literals.
   Arithmetic still uses the exact Decimal type's context-aware C slots. */
typedef struct { int op, x, y, pc; } RecurrenceOp;
typedef struct { int local, value, ready; } RecurrenceStore;
typedef struct Recurrence {
    RecurrenceOp ops[16];
    RecurrenceStore stores[16];
    int module, attr, factory, ninit, output, ret;
    unsigned char initial[32], dest[32];
    unsigned int used;
    int literal[8], nlit, nops, nstores, left, right;
} Recurrence;

/* Match a local alias for a module constructor, parallel initialization
   from small literals and a direct return. Unrecognized setup still uses
   the original backedge schedule. */
static int recurrence_entry(PyCodeObject *co, IndexedCursor c, int header, int edge, Recurrence *r) {
    if (co->co_argcount || co->co_kwonlyargcount || co->co_flags & (CO_VARARGS | CO_VARKEYWORDS) ||
        indexed_take(&c, RESUME, 0) < 0) return 0;
    int g = indexed_take(&c, LOAD_GLOBAL, -1), attr = indexed_take(&c, LOAD_ATTR, -1);
    int factory = indexed_take(&c, STORE_FAST, -1);
    if (g < 0 || (g & 1) || !indexed_name(co, g/2) || attr < 0 || (attr & 1) ||
        !indexed_name(co, attr/2) || factory < 0 || factory >= co->co_nlocals) return 0;
    int n = 0;
    while (n < 32 && indexed_fast(&c) == factory) {
        if (indexed_take(&c, PUSH_NULL, 0) < 0) return 0;
        int initial = indexed_take(&c, LOAD_SMALL_INT, -1);
        if (initial < 0 || indexed_take(&c, CALL, 1) < 0) return 0;
        r->initial[n++] = (unsigned char)initial;
    }
    if (!n || indexed_take(&c, BUILD_TUPLE, n) < 0 || indexed_take(&c, UNPACK_SEQUENCE, n) < 0) return 0;
    unsigned mask = 0;
    for (int i = 0; i < n;) {
        int pair = indexed_take(&c, STORE_FAST_STORE_FAST, -1);
        int v = pair < 0 ? indexed_take(&c, STORE_FAST, -1) : pair;
        if (v < 0) return 0;
        for (int j = pair >= 0; j >= 0; --j) {
            int slot = pair < 0 ? v : (v >> (4*j)) & 15;
            if (i >= n || slot >= co->co_nlocals || slot == factory || (mask & (1u << slot))) return 0;
            mask |= 1u << slot;
            r->dest[i++] = (unsigned char)slot;
        }
    }
    if (c.pos != header || (mask & r->used) != r->used) return 0;
    c.pos = edge+2;
    int output = indexed_fast(&c);
    if (output < 0 || output >= co->co_nlocals || !(mask & (1u << output)) ||
        indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return 0;
    r->module = g/2;
    r->attr = attr/2;
    r->factory = factory;
    r->ninit = n;
    r->output = output;
    r->ret = c.pos-1;
    return 1;
}

static int recurrence_plan(PyCodeObject *co, IndexedCursor raw, IndexedReduction *p) {
    if (co->co_nlocalsplus != co->co_nlocals || co->co_nlocals > 32 ||
        PyBytes_GET_SIZE(co->co_exceptiontable) || co->co_flags & CO_GENERATOR) return 0;
    int edge = -1;
    for (int i = 0; i < raw.end; ++i) {
        if (raw.s[2*i] == EXTENDED_ARG) return 0;
        if (raw.s[2*i] == JUMP_BACKWARD) {
            if (edge >= 0) return 0;
            edge = i;
        }
    }
    if (edge < 1) return 0;
    IndexedCursor c = raw;
    int header = c.pos = edge+2-raw.s[2*edge+1];
    Recurrence r = {0};
    if (header <= 0 || header >= edge || !flow_load_pair(&c, &r.left, &r.right) ||
        r.left >= co->co_nlocals || r.right >= co->co_nlocals) return 0;
    p->prefix = c.pos;
    int test = indexed_take(&c, COMPARE_OP, -1);
    if (test < 0 || test >> 5 != Py_NE || !(test & 16) ||
        indexed_take(&c, POP_JUMP_IF_FALSE, edge-c.pos) < 0 ||
        indexed_take(&c, NOT_TAKEN, 0) < 0) return 0;
    r.used = (1u << r.left) | (1u << r.right);
    int regs[32], stack[16], depth = 0;
    for (int i = 0; i < 32; ++i) regs[i] = i;
    while (c.pos < edge) {
        int pc = c.pos, op = c.s[2*pc], arg = c.s[2*pc+1];
        if (op == BINARY_OP) {
            if (depth < 2 || r.nops >= 16 || indexed_take(&c, op, arg) < 0) return 0;
            int y = stack[--depth], x = stack[--depth];
            if (x >= 48) return 0;
            if (arg >= NB_INPLACE_ADD && arg <= NB_INPLACE_XOR) arg -= NB_INPLACE_ADD;
            if (arg != NB_ADD && arg != NB_SUBTRACT && arg != NB_MULTIPLY && arg != NB_TRUE_DIVIDE)
                return 0;
            r.ops[r.nops] = (RecurrenceOp){arg, x, y, pc};
            stack[depth++] = 32+r.nops++;
        } else if (op == LOAD_SMALL_INT) {
            if (r.nlit >= 8 || depth >= 16) return 0;
            stack[depth++] = 48+r.nlit;
            r.literal[r.nlit++] = arg;
            ++c.pos;
        } else {
            int store = op == STORE_FAST || op == STORE_FAST_STORE_FAST;
            int pair = op == LOAD_FAST_BORROW_LOAD_FAST_BORROW || op == STORE_FAST_STORE_FAST;
            if (!pair && !store && op != LOAD_FAST && op != LOAD_FAST_BORROW) return 0;
            ++c.pos;
            for (int k = pair; k >= 0; --k) {
                int local = pair ? (arg >> (4*k)) & 15 : arg;
                if (local >= co->co_nlocals) return 0;
                r.used |= 1u << local;
                if (store) {
                    if (!depth || r.nstores >= 16) return 0;
                    int value = stack[--depth];
                    if (value >= 48) return 0;
                    regs[local] = value;
                    r.stores[r.nstores++] = (RecurrenceStore){local, value, r.nops};
                } else {
                    if (depth >= 16) return 0;
                    stack[depth++] = regs[local];
                }
            }
        }
    }
    if (c.pos != edge || depth || !r.nops || !r.nstores ||
        (regs[r.left] == r.left && regs[r.right] == r.right)) return 0;
    recurrence_entry(co, raw, header, edge, &r);
    p->recurrence = PyMem_Malloc(sizeof(r));
    if (!p->recurrence) return 0;
    *p->recurrence = r;
    p->header = header;
    p->after = edge;
    p->expr = -1;
    return 1;
}

static int recurrence_dispatch(PyThreadState *ts, _PyInterpreterFrame *f, int event,
                               PyObject *owner, PyObject **result) {
    IndexedReduction *p = (IndexedReduction *)owner;
    Recurrence *r = p->recurrence;
    PyCodeObject *co = _PyFrame_GetCode(f);
    _Py_CODEUNIT *base = _PyCode_CODE(co);
    int entering = event == Py_RP_START;
    if ((!entering && f->instr_ptr != base+p->after) || f->frame_obj || ts->current_frame != f ||
        f->stackpointer != _PyFrame_Stackbase(f)) return Py_RP_DECLINE;
    PyTypeObject *tp;
    if (entering) {
        if (!r->ret || !tier0_unobserved(ts, co) || !PyDict_CheckExact(f->f_globals) ||
            !DK_IS_UNICODE(((PyDictObject *)f->f_globals)->ma_keys)) return Py_RP_DECLINE;
        PyObject *mod = PyDict_GetItem(f->f_globals, indexed_name(co, r->module));
        if (!mod || !PyModule_CheckExact(mod)) return Py_RP_DECLINE;
        PyObject *dict = PyModule_GetDict(mod);
        if (!dict || !DK_IS_UNICODE(((PyDictObject *)dict)->ma_keys)) return Py_RP_DECLINE;
        PyObject *type = PyDict_GetItem(dict, indexed_name(co, r->attr));
        if (!type || !PyType_Check(type)) return Py_RP_DECLINE;
        tp = (PyTypeObject *)type;
    } else {
        PyObject *first = indexed_local(f, r->left);
        if (!first) return Py_RP_DECLINE;
        tp = Py_TYPE(first);
    }
    if (!(tp->tp_flags & Py_TPFLAGS_IMMUTABLETYPE) || !tp->tp_as_number ||
        !tp->tp_richcompare || strcmp(tp->tp_name, "decimal.Decimal")) return Py_RP_DECLINE;
    if (!(tp->tp_flags & Py_TPFLAGS_HEAPTYPE)) return Py_RP_DECLINE;
    PyObject *module = PyType_GetModule(tp);
    if (!module) { PyErr_Clear(); return Py_RP_DECLINE; }
    PyModuleDef *def = PyModule_GetDef(module);
    if (!def || strcmp(def->m_name, "decimal")) return Py_RP_DECLINE;
    PyObject *v[56];
    for (int j = 0; !entering && j < co->co_nlocals; ++j) {
        if (!(r->used & (1u << j))) continue;
        v[j] = indexed_local(f, j);
        if (!v[j] || !Py_IS_TYPE(v[j], tp)) return Py_RP_DECLINE;
    }
    binaryfunc slots[16];
    PyNumberMethods *nm = tp->tp_as_number;
    for (int i = 0; i < r->nops; ++i) {
        int op = r->ops[i].op;
        slots[i] = op == NB_ADD ? nm->nb_add : op == NB_SUBTRACT ? nm->nb_subtract :
                   op == NB_MULTIPLY ? nm->nb_multiply : nm->nb_true_divide;
        if (!slots[i]) return Py_RP_DECLINE;
    }
    if (entering) {
        flow_set(f, r->factory, Py_NewRef((PyObject *)tp));
        for (int i = 0; i < r->ninit; ++i) {
            PyObject *arg = PyLong_FromLong(r->initial[i]);
            PyObject *value = arg ? PyObject_CallOneArg((PyObject *)tp, arg) : NULL;
            Py_XDECREF(arg);
            if (!value) return Py_RP_ERROR;
            v[r->dest[i]] = value;
            flow_set(f, r->dest[i], value);
        }
    }
    for (int i = 0; i < r->nlit; ++i) v[48+i] = PyLong_FromLong(r->literal[i]);
    int action = Py_RP_DECLINE;
    unsigned long long steps = 0;
    while (!(_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK)) {
        PyObject *test = tp->tp_richcompare(v[r->left], v[r->right], Py_NE);
        if (!test) {
            f->instr_ptr = base+p->prefix;
            action = Py_RP_ERROR;
            break;
        }
        int done = test == Py_False;
        Py_DECREF(test);
        if (done) {
            if (entering) {
                *result = Py_NewRef(v[r->output]);
                f->instr_ptr = base+r->ret;
                action = Py_RP_RETURN;
            } else {
                f->instr_ptr = base+p->after+2;
                action = Py_RP_CONTINUE;
            }
            break;
        }
        int i = 0;
        for (; i < r->nops; ++i) {
            RecurrenceOp op = r->ops[i];
            v[32+i] = slots[i](v[op.x], v[op.y]);
            if (!v[32+i]) break;
        }
        /* Commit exactly the assignments preceding a trap. Pin old sources
           before replacing any frame local, including parallel assignments. */
        PyObject *pending[16];
        int n = 0;
        while (n < r->nstores && r->stores[n].ready <= i) {
            pending[n] = Py_NewRef(v[r->stores[n].value]);
            ++n;
        }
        for (int j = 0; j < n; ++j) {
            int local = r->stores[j].local;
            v[local] = pending[j];
            flow_set(f, local, pending[j]);
        }
        for (int j = 0; j < i; ++j) Py_DECREF(v[32+j]);
        if (i != r->nops) {
            f->instr_ptr = base+r->ops[i].pc;
            action = Py_RP_ERROR;
            break;
        }
        ++steps;
    }
    for (int i = 0; i < r->nlit; ++i) Py_DECREF(v[48+i]);
    if (entering && action == Py_RP_DECLINE) {
        /* Service a pending event with the completed assignments visible. */
        f->instr_ptr = base+p->after;
        action = Py_RP_CONTINUE;
    }
    if (action == Py_RP_RETURN || (steps && action != Py_RP_ERROR))
        indexed_commit(p, steps, action == Py_RP_RETURN);
    return action;
}
