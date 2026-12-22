/* A guarded linked-record loop. A partial plan resumes at the false
   branch target. A complete plan dispatches the action on the real frame. */
typedef struct {
    uint32_t version, body, getter_body;
    PyObject *fn, *action; /* borrowed ONLY while the receiver type version matches */
    Py_ssize_t link, getter, offsets[4];
    int action_shadow, keys, shadow, negate, stop_true, count;
} WalkShape;

typedef struct PredicateWalk {
    int method, link, flag;
    int root, head, action, call, store, ret;
    Py_ssize_t global_index;
    WalkShape shapes[4];
} PredicateWalk;

/* Verify both edges of a dispatch loop. An application call is an
   effect boundary unless proved to be a plain field read. Never replay
   an action after crossing that boundary. */
static void walk_entry(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    PredicateWalk *w = p->walk;
    c.pos = 0;
    if (indexed_take(&c, RESUME, 0) < 0) return;
    int root = indexed_take(&c, LOAD_GLOBAL, -1), head = indexed_take(&c, LOAD_ATTR, -1);
    if (root < 0 || (root & 1) || head < 0 || (head & 1) ||
        !indexed_name(co, root/2) || !indexed_name(co, head/2) ||
        indexed_take(&c, STORE_FAST, p->cell) < 0 || c.pos != p->header) return;
    c.pos = p->after;
    if (w->flag >= 0 && indexed_take(&c, LOAD_GLOBAL, 2*w->flag) >= 0) {
        if (indexed_take(&c, TO_BOOL, 0) < 0) return;
        int skip = indexed_take(&c, POP_JUMP_IF_FALSE, -1);
        if (skip <= 0 || c.pos+skip >= p->exhausted) return;
        c.pos += skip;
    }
    if (indexed_fast(&c) != p->cell) return;
    int action = indexed_take(&c, LOAD_ATTR, -1);
    w->call = c.pos;
    if (action < 0 || !(action & 1) || !indexed_name(co, action/2) ||
        indexed_take(&c, CALL, 0) < 0) return;
    w->store = c.pos;
    if (indexed_take(&c, STORE_FAST, p->cell) < 0 ||
        indexed_take(&c, JUMP_BACKWARD, c.pos+2-p->header) < 0 || c.pos != p->exhausted ||
        !scan_none(&c, co)) return;
    int ret = c.pos;
    if (indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return;
    w->root = root/2;
    w->head = head/2;
    w->action = action/2;
    w->ret = ret;
}

static int walk_plan(PyCodeObject *co, IndexedCursor raw, IndexedReduction *p) {
    if (PyBytes_GET_SIZE(co->co_exceptiontable) ||
        co->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR)) return 0;
    for (int pc = 1; pc < raw.end; ++pc) {
        if (raw.s[2*pc] != POP_JUMP_IF_NONE) continue;
        IndexedCursor c = raw;
        int header = c.pos = pc-1;
        int local = indexed_fast(&c);
        if (local < 0 || local >= co->co_nlocals) continue;
        int jump = indexed_take(&c, POP_JUMP_IF_NONE, -1), exit = c.pos+jump;
        if (jump <= 0 || exit >= c.end || indexed_take(&c, NOT_TAKEN, 0) < 0) continue;
        /* An optional debug branch must still be disabled on every entry. */
        int flag = indexed_take(&c, LOAD_GLOBAL, -1);
        if (flag >= 0) {
            if ((flag & 1) || !indexed_name(co, flag/2) || indexed_take(&c, TO_BOOL, 0) < 0) continue;
            int skip = indexed_take(&c, POP_JUMP_IF_FALSE, -1);
            if (skip <= 0 || c.pos+skip >= exit) continue;
            c.pos += skip;
        }
        if (indexed_fast(&c) != local) continue;
        int method = indexed_take(&c, LOAD_ATTR, -1);
        if (method < 0 || !(method & 1) || !indexed_name(co, method/2) ||
            indexed_take(&c, CALL, 0) < 0 || indexed_take(&c, TO_BOOL, 0) < 0) continue;
        int span = indexed_take(&c, POP_JUMP_IF_FALSE, -1), action = c.pos+span;
        if (span < 0 || action > exit || indexed_take(&c, NOT_TAKEN, 0) < 0 ||
            indexed_fast(&c) != local) continue;
        int link = indexed_take(&c, LOAD_ATTR, -1);
        if (link < 0 || link & 1 || !indexed_name(co, link/2) ||
            indexed_take(&c, STORE_FAST, local) < 0 ||
            indexed_take(&c, JUMP_BACKWARD, c.pos+2-header) < 0 || c.pos != action) continue;
        PredicateWalk *w = PyMem_Calloc(1, sizeof(*w));
        if (!w) return 0;
        p->walk = w;
        w->method = method/2;
        w->link = link/2;
        w->flag = flag < 0 ? -1 : flag/2;
        w->global_index = -1;
        p->cell = local;
        p->header = header;
        p->after = action;
        p->exhausted = exit;
        p->expr = -1;
        memset(p->edges, 0, sizeof(p->edges));
        for (int i = c.pos-2; i < exit; ++i)
            if (raw.s[2*i] == JUMP_BACKWARD && raw.s[2*i-2] != EXTENDED_ARG &&
                i+2-raw.s[2*i+1] == header)
                p->edges[i >> 6] |= 1ULL << (i & 63);
        walk_entry(raw, co, p);
        return 1;
    }
    return 0;
}

/* Decode a short-circuit chain of plain boolean fields. Every short
   circuit must target the same final return. No speculative reads. */
static int walk_decode(PyThreadState *ts, PyCodeObject *co, PredicateWalk *w,
                       PyTypeObject *tp, WalkShape *out) {
    if (!record_plain_type(tp)) return 0;
    RecordGuard guard = {.type = tp};
    WalkShape shape = {0};
    PyCodeObject *code = record_method(ts, &guard, indexed_name(co, w->method), &shape.fn, 1);
    if (!code || !tp->tp_version_tag || !code->co_version) return 0;
    shape.action_shadow = -1;
    if (w->ret) {
        PyObject *name = indexed_name(co, w->action);
        PyObject *fn = _PyType_Lookup(tp, name);
        if (tp->tp_flags & Py_TPFLAGS_INLINE_VALUES)
            shape.action_shadow = rc_st_split_index(((PyHeapTypeObject *)tp)->ht_cached_keys, name);
        if (shape.action_shadow >= -1 && fn && PyFunction_Check(fn)) {
            shape.action = fn;
            RecordGuard action = {.type = tp};
            PyCodeObject *body = record_method(ts, &action, name, &fn, 1);
            TransferPath path = {0};
            if (body && body->co_version && record_getter(body, tp, NULL, &path)) {
                shape.getter_body = body->co_version;
                shape.getter = path.yes;
            }
            if (PyErr_Occurred()) return 0;
        }
    }
    shape.version = tp->tp_version_tag;
    shape.body = code->co_version;
    shape.shadow = guard.n ? guard.shadows[0] : -1;
    shape.keys = tp->tp_flags & Py_TPFLAGS_INLINE_VALUES ?
        (int)((PyHeapTypeObject *)tp)->ht_cached_keys->dk_nentries : -1;
    shape.link = rc_st_ref_offset(tp, indexed_name(co, w->link));
    if (!shape.link) return 0;
    PyObject *raw = PyCode_GetCode(code);
    if (!raw) return 0;
    IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(code)};
    int ok = 0;
    if (indexed_take(&c, RESUME, 0) < 0) goto done;
    for (int i = 0; i < 4; ++i) {
        shape.offsets[i] = indexed_field_load(&c, code, tp);
        if (!shape.offsets[i]) break;
        if (indexed_take(&c, TO_BOOL, 0) >= 0) {
            if (indexed_take(&c, UNARY_NOT, 0) < 0) break;
            shape.negate |= 1 << i;
        }
        if (indexed_take(&c, RETURN_VALUE, 0) >= 0) {
            if (c.pos == c.end) {
                shape.count = i+1;
                *out = shape;
                ok = 1;
            }
            break;
        }
        if (indexed_take(&c, COPY, 1) < 0 || indexed_take(&c, TO_BOOL, 0) < 0) break;
        int delta = indexed_take(&c, POP_JUMP_IF_TRUE, -1);
        if (delta >= 0) shape.stop_true |= 1 << i;
        else delta = indexed_take(&c, POP_JUMP_IF_FALSE, -1);
        if (delta < 0 || c.pos+delta != c.end-1 || indexed_take(&c, NOT_TAKEN, 0) < 0 ||
            indexed_take(&c, POP_TOP, 0) < 0) break;
    }
done:
    Py_DECREF(raw);
    return ok;
}

static int walk_flag_off(PredicateWalk *w, PyCodeObject *co, PyObject *g) {
    if (!PyDict_CheckExact(g)) return 0;
    if (((PyDictObject *)g)->ma_keys->dk_kind != DICT_KEYS_UNICODE) return 0;
    return record_global(g, indexed_name(co, w->flag), &w->global_index) == Py_False;
}

static int walk_dispatch(PyThreadState *ts, _PyInterpreterFrame *f, int event,
                         PyObject *owner, PyObject **result) {
    IndexedReduction *p = (IndexedReduction *)owner;
    PredicateWalk *w = p->walk;
    PyCodeObject *co = _PyFrame_GetCode(f);
    _Py_CODEUNIT *base = _PyCode_CODE(co);
    Py_ssize_t pc = f->instr_ptr - base;
    int entry = event == Py_RP_START && w->ret;
    if (f->frame_obj || ts->current_frame != f || ts->py_recursion_remaining < 8 ||
        f->stackpointer != _PyFrame_Stackbase(f) ||
        (w->flag >= 0 && !walk_flag_off(w, co, f->f_globals))) return Py_RP_DECLINE;
    if (entry) {
        PyObject *g = f->f_globals;
        if (indexed_local(f, p->cell) || !tier0_unobserved(ts, co) ||
            !PyDict_CheckExact(g) || !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys)) return Py_RP_DECLINE;
        PyObject *root = PyDict_GetItem(g, indexed_name(co, w->root));
        if (!root) return Py_RP_DECLINE;
        Py_ssize_t off = rc_st_ref_offset(Py_TYPE(root), indexed_name(co, w->head));
        PyObject **head = off ? record_at(root, off) : NULL;
        if (!head || !*head) return Py_RP_DECLINE;
        flow_set(f, p->cell, Py_NewRef(*head));
    } else if (event != Py_RP_BACKEDGE || pc < 0 || pc >= 1024 ||
               !(p->edges[pc >> 6] & (1ULL << (pc & 63)))) return Py_RP_DECLINE;
    PyObject *node = indexed_local(f, p->cell);
    unsigned long long steps = 0;
    int resume = p->header;
    /* Global monitoring changes invalidate this snapshot. Local monitoring
       on the caller or predicate is checked separately. */
    uintptr_t monitoring = ts->interp->ceval.instrumentation_version;
    _PyFrameEvalFunction evaluator = ts->interp->eval_frame;
    while (node && node != Py_None) {
        PyTypeObject *tp = Py_TYPE(node);
        uint32_t version = tp->tp_version_tag;
        int k = 0;
        while (k < 4 && w->shapes[k].version && w->shapes[k].version != version) ++k;
        if (k == 4) break;
        WalkShape *shape = w->shapes+k;
        if (!shape->version) {
            if (version && version == p->declined_version) break;
            if (!walk_decode(ts, co, w, tp, shape)) {
                if (PyErr_Occurred()) return Py_RP_ERROR;
                p->declined_version = tp->tp_version_tag;
                break;
            }
        }
        /* A type version protects the function binding, not fn.__code__.
           Monitoring storage can outlive the event subscriptions. */
        PyCodeObject *body = (PyCodeObject *)PyFunction_GET_CODE(shape->fn);
        if (body->co_version != shape->body ||
            (body->_co_monitoring && !tier0_unobserved(ts, body))) break;
        if (shape->keys >= 0) {
            PyDictValues *v = _PyObject_InlineValues(node);
            if (!v->valid || ((PyHeapTypeObject *)tp)->ht_cached_keys->dk_nentries != shape->keys ||
                (shape->shadow >= 0 && (shape->shadow >= v->capacity || v->values[shape->shadow]))) break;
        }
        int truth = 0;
        for (int i = 0; i < shape->count; ++i) {
            PyObject **field = record_at(node, shape->offsets[i]);
            if (!field || (*field != Py_True && *field != Py_False)) goto finish;
            truth = (*field == Py_True) ^ ((shape->negate >> i) & 1);
            if (truth == ((shape->stop_true >> i) & 1)) break;
        }
        int callback = 0;
        if (!truth) {
            ++p->folded_calls;
            ++steps;
            resume = p->after;
            if (!entry) break;
            PyObject *fn = shape->action;
            if (!fn) break;
            if (shape->action_shadow >= 0) {
                PyDictValues *v = _PyObject_InlineValues(node);
                if (shape->action_shadow >= v->capacity || v->values[shape->action_shadow]) break;
            }
            PyObject *next = NULL;
            if (shape->getter && Py_REFCNT(node) > 1) {
                PyCodeObject *action = (PyCodeObject *)PyFunction_GET_CODE(fn);
                if (action->co_version == shape->getter_body &&
                    (!action->_co_monitoring || tier0_unobserved(ts, action))) {
                    PyObject **slot = record_at(node, shape->getter);
                    if (slot && *slot) {
                        next = Py_NewRef(*slot);
                        ++p->folded_calls;
                    }
                }
            }
            if (!next) {
                callback = 1;
                f->instr_ptr = base+w->call;
                Py_INCREF(fn);
                ++p->retained_calls;
                next = ((PyFunctionObject *)fn)->vectorcall(fn, &node, 1, NULL);
                Py_DECREF(fn);
                if (!next) return Py_RP_ERROR;
            }
            f->instr_ptr = base+w->store;
            flow_set(f, p->cell, next);
            node = next;
            resume = p->header;
        } else {
            PyObject **link = record_at(node, shape->link);
            /* A finalizer or weakref callback on the old node must run in
               Python, with the original frame and assignment order. */
            if (!link || !*link || Py_REFCNT(node) <= 1) break;
            node = *link;
            flow_set(f, p->cell, Py_NewRef(node));
            ++p->folded_calls;
            ++steps;
        }
        if (entry) {
            if (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK) {
                f->instr_ptr = base + (truth ? p->after : p->exhausted) - 2;
                if (_Py_HandlePending(ts) < 0) return Py_RP_ERROR;
            } else if (!callback) continue;
            if (f->frame_obj || ts->c_tracefunc || ts->c_profilefunc ||
                ts->interp->ceval.instrumentation_version != monitoring ||
                ts->interp->eval_frame != evaluator || (co->_co_monitoring && !tier0_unobserved(ts, co)) ||
                (w->flag >= 0 && !walk_flag_off(w, co, f->f_globals))) goto finish;
            continue;
        }
        if (node == Py_None) { resume = p->exhausted; break; }
        if (steps == 256 || (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK)) {
            /* Decline at the current backedge to run its event check. */
            resume = -1;
            break;
        }
    }
    if (entry && node == Py_None && resume == p->header) {
        f->instr_ptr = base+w->ret;
        indexed_commit(p, steps, 1);
        *result = Py_NewRef(Py_None);
        return Py_RP_RETURN;
    }
finish:
    if (!steps && !entry) return Py_RP_DECLINE;
    if (steps) indexed_commit(p, steps, 0);
    if (resume < 0) return Py_RP_DECLINE;
    f->instr_ptr = base + resume;
    return Py_RP_CONTINUE;
}
