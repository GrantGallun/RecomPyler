/* Whole sequence entries use the same ViewFlow operands as nested slices.
   Prove the source and epilogue once. Only the operation differs per sink.
   Publish the plan after validation so a miss can still use a backedge. */
static int sequence_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    int args = co->co_argcount + co->co_kwonlyargcount, n = co->co_nlocals;
    if (!args || co->co_flags & (CO_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        co->co_nlocalsplus != n || indexed_take(&c, RESUME, 0) < 0) return 0;

    ViewFlow flow = {.local = -1, .other = -1};
    int seed = indexed_take(&c, LOAD_SMALL_INT, -1), acc = -1;
    if (seed >= 0) {
        acc = indexed_take(&c, STORE_FAST, -1);
        if (acc < args || acc >= n) return 0;
    }
    int rows, zip = -1;
    if (seed >= 0 && c.pos < c.end && c.s[2*c.pos] == LOAD_GLOBAL) {
        zip = c.s[2*c.pos+1] >> 1;
        if (!indexed_global(&c, co, "zip") || !flow_load_pair(&c, &rows, &flow.right.slot) ||
            flow.right.slot >= args || indexed_take(&c, CALL, 2) < 0) return 0;
    } else {
        rows = indexed_fast(&c);
    }
    if (rows < 0 || rows >= args) return 0;
    /* A receiver may be supplied by the caller or by rows[0] before rows[1:]. */
    if (seed < 0 && indexed_take(&c, LOAD_SMALL_INT, 0) >= 0) {
        if (indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0) return 0;
        acc = indexed_take(&c, STORE_FAST, -1);
        if (acc < args || acc >= n || indexed_fast(&c) != rows) return 0;
        int k = indexed_take(&c, LOAD_CONST, -1);
        if (k < 0 || k >= PyTuple_GET_SIZE(co->co_consts)) return 0;
        PyObject *constant = PyTuple_GET_ITEM(co->co_consts, k);
        if (!PySlice_Check(constant)) return 0;
        PySliceObject *s = (PySliceObject *)constant;
        int64_t first;
        if (!flow_int(s->start, &first) || first != 1 || s->stop != Py_None ||
            s->step != Py_None || indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0) return 0;
    }
    if (indexed_take(&c, GET_ITER, 0) < 0) return 0;
    int saved = indexed_take(&c, LOAD_FAST_AND_CLEAR, -1);
    if (saved >= 0) {
        if (acc >= 0 || saved < args || saved >= n || indexed_take(&c, SWAP, 2) < 0 ||
            indexed_take(&c, BUILD_LIST, 0) < 0 || indexed_take(&c, SWAP, 2) < 0) return 0;
    } else if (PyBytes_GET_SIZE(co->co_exceptiontable)) return 0;

    int header = c.pos, span = indexed_take(&c, FOR_ITER, -1);
    if (span < 0) return 0;
    int method = -1, assigns = 0, operand;
    if (zip >= 0) {
        if (indexed_take(&c, UNPACK_SEQUENCE, 2) < 0 || !flow_unpack(&c, &flow, n, &operand) ||
            flow.dest != acc || flow.item < args || flow.other < args ||
            flow.item == acc || flow.other == acc || !flow_reduce(&c, &flow, 1, operand)) return 0;
        flow.sink = FLOW_DOT;
    } else if (saved >= 0) {
        flow.item = flow_store(&c, &flow.base);
        if (flow.base < 0) flow.base = indexed_fast(&c);
        if (flow.item != saved || flow.base < 0 || flow.base >= args ||
            indexed_fast(&c) != saved || indexed_take(&c, BINARY_OP, NB_SUBSCR) < 0 ||
            indexed_take(&c, LIST_APPEND, 2) < 0) return 0;
        flow.sink = FLOW_GATHER;
    } else if (seed >= 0) {
        flow.item = indexed_take(&c, STORE_FAST, -1);
        if (seed != 0 || flow.item < args || flow.item >= n || flow.item == acc ||
            indexed_fast(&c) != flow.item || indexed_take(&c, POP_JUMP_IF_NOT_NONE, 3) < 0 ||
            indexed_take(&c, NOT_TAKEN, 0) < 0 || indexed_take(&c, JUMP_BACKWARD, c.pos+2-header) < 0 ||
            !flow_load_pair(&c, &flow.dest, &operand) || flow.dest != acc ||
            !flow_reduce(&c, &flow, 0, operand) ||
            (flow.op != NB_ADD && flow.op != NB_INPLACE_ADD)) return 0;
        flow.sink = FLOW_OPTIONAL_SUM;
    } else {
        flow.item = flow_store(&c, &flow.dest);
        if (flow.dest < 0) flow.dest = indexed_fast(&c);
        if (flow.item < args || flow.item >= n || flow.item == flow.dest || flow.dest < 0 ||
            (acc < 0 ? flow.dest >= args || flow.dest == rows : flow.dest != acc)) return 0;
        int attr = indexed_take(&c, LOAD_ATTR, -1);
        if (attr < 0 || !(attr & 1) || attr/2 >= PyTuple_GET_SIZE(co->co_names) ||
            indexed_fast(&c) != flow.item || indexed_take(&c, CALL, 1) < 0) return 0;
        method = attr/2;
        assigns = indexed_take(&c, STORE_FAST, flow.dest) >= 0;
        if (!assigns && indexed_take(&c, POP_TOP, 0) < 0) return 0;
    }
    if (!flow_end(&c, header, header+2+span)) return 0;
    if (saved >= 0) {
        if (indexed_take(&c, SWAP, 2) < 0 || indexed_take(&c, STORE_FAST, saved) < 0) return 0;
    } else if (indexed_fast(&c) != flow.dest) return 0;
    int ret = c.pos;
    if (indexed_take(&c, RETURN_VALUE, 0) < 0) return 0;
    if (saved >= 0 && !flow_cleanup(&c, saved)) return 0;
    if (c.pos != c.end) return 0;

    p->flow = flow;
    p->outer = rows;
    p->header = header;
    p->after = ret;
    p->seed = seed;
    p->consumers = zip >= 0;
    p->names[0] = zip;
    p->method = method;
    p->prefix = acc < 0 ? flow.dest : -1;
    p->assigns_receiver = assigns;
    return 1;
}

/* Recreate the two builtin iterators at the first untouched pair. Slicing
   the tails would hide list mutations made by the next Python operator. */
static PyObject *stream_iterator(PyObject *seq, Py_ssize_t done) {
    PyObject *it = PyObject_GetIter(seq);
    if (!it) return NULL;
    PyObject *ok = PyObject_CallMethod(it, "__setstate__", "n", done);
    if (!ok) { Py_DECREF(it); return NULL; }
    Py_DECREF(ok);
    return it;
}

/* A Python special method can be a literal leaf. Prove the live type,
   binding and complete body before skipping dispatch. Only an exact
   builtin RHS rules out a higher-priority reflected subclass method.
   Do not cache a positive across a rebind or a __code__ change. */
static int stream_literal_product(PyThreadState *ts, PyObject *x, PyObject *y, int64_t *out) {
    PyTypeObject *tp = Py_TYPE(x);
    if (!(tp->tp_flags & Py_TPFLAGS_HEAPTYPE) || tp->tp_base != &PyLong_Type ||
        !Py_IS_TYPE(tp, &PyType_Type) || (!PyLong_CheckExact(y) && !PyFloat_CheckExact(y)) ||
        !tp->tp_as_number || !tp->tp_as_number->nb_multiply || !record_plain_type(tp) ||
        ts->py_recursion_remaining < 8) return 0;
    PyObject *fn = PyDict_GetItemString(PyType_GetDict(tp), "__mul__");
    if (!fn || !PyFunction_Check(fn)) return 0;
    PyCodeObject *co = (PyCodeObject *)PyFunction_GET_CODE(fn);
    if (co->co_argcount != 2 || co->co_kwonlyargcount || co->co_nlocalsplus != 2 ||
        Py_SIZE(co) != 3 || PyBytes_GET_SIZE(co->co_exceptiontable) ||
        co->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        !tier0_unobserved(ts, co)) return 0;
    PyObject *raw = PyCode_GetCode(co);
    if (!raw) { PyErr_Clear(); return 0; }
    IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(co)};
    int ok = 0;
    if (indexed_take(&c, RESUME, 0) >= 0) {
        int literal = indexed_take(&c, LOAD_SMALL_INT, -1);
        if (literal >= 0) { *out = literal; ok = 1; }
        else {
            int k = indexed_take(&c, LOAD_CONST, -1);
            ok = k >= 0 && k < PyTuple_GET_SIZE(co->co_consts) &&
                 flow_int(PyTuple_GET_ITEM(co->co_consts, k), out);
        }
        ok = ok && indexed_take(&c, RETURN_VALUE, 0) >= 0 && c.pos == c.end;
    }
    Py_DECREF(raw);
    return ok;
}

/* Integer products form an exact additive reduction. Merge the ordered
   edit streams so an index changed in both columns contributes once. */
static int stream_dot_match(IndexedReduction *p, PyObject **inputs, Py_ssize_t n) {
    IndexedMemo *memo = &p->memo;
    if (memo->floating) return indexed_match(memo, &p->deps, inputs);
    RcDepDelta delta[2];
    if (!indexed_check(memo, &p->deps, inputs, 0, 2, delta)) return 0;
    int changes = delta[0].count + delta[1].count;
    if (!changes) return 1;
    int64_t total = memo->scalar;
    int a = 0, b = 0, terms = 0;
    while (a < delta[0].count || b < delta[1].count) {
        Py_ssize_t i = a < delta[0].count ? delta[0].pos[a] : PY_SSIZE_T_MAX;
        Py_ssize_t j = b < delta[1].count ? delta[1].pos[b] : PY_SSIZE_T_MAX;
        Py_ssize_t k = Py_MIN(i, j);
        if (k >= n) break;  /* zip ignores the longer tail */
        int64_t x, y, u, v;
        if (!flow_int(memo->args[0]->items[k], &x) ||
            !flow_int(memo->args[1]->items[k], &y) ||
            !flow_int(PySequence_Fast_GET_ITEM(inputs[0], k), &u) ||
            !flow_int(PySequence_Fast_GET_ITEM(inputs[1], k), &v) ||
            !flow_add(p->flow.op, u*v - x*y, &total))
            return indexed_invalidate(memo, &p->deps);
        a += i == k;
        b += j == k;
        ++terms;
    }
    for (int i = 0; i < 2; ++i) rc_dep_apply(memo->args[i], &delta[i]);
    memo->scalar = total;
    memo->args[0]->reused = 1;
    rc_dep_repaired(&p->deps, changes, terms);
    return 1;
}

static int stream_dot(PyThreadState *ts, _PyInterpreterFrame *f, IndexedReduction *p,
                      PyObject *a, PyObject **result) {
    PyObject *b = indexed_local(f, p->flow.right.slot);
    if (!b || (!PyList_CheckExact(b) && !PyTuple_CheckExact(b))) return Py_RP_DECLINE;
    Py_ssize_t n = Py_MIN(Py_SIZE(a), Py_SIZE(b)), i = 0;
    PyObject **left = PySequence_Fast_ITEMS(a), **right = PySequence_Fast_ITEMS(b);
    int subtract = flow_subtracts(p->flow.op);
    int floating = 0;
    int64_t total = p->seed;
    double real = 0.;
    PyObject *inputs[] = {a, b};
    int cache = p->whole_hits && n >= 256 && Py_SIZE(a) <= RC_DEP_LIMIT && Py_SIZE(b) <= RC_DEP_LIMIT;
    if (cache && p->memo.cooldown) { --p->memo.cooldown; cache = 0; }
    /* Floating arithmetic depends on the current rounding and denormal
       controls. Only reuse under the default masked x64 environment. */
#ifdef RC_ST_HAS_X64_INTRIN
    int default_fp = (_mm_getcsr() & 0xffc0) == 0x1f80;
#else
    int default_fp = 0;
#endif
    if (p->memo.count && p->memo.floating && !default_fp) cache = 0;
    if (cache && p->memo.count) {
        if (stream_dot_match(p, inputs, n)) {
            total = p->memo.scalar;
            floating = p->memo.floating;
            real = p->memo.real;
            i = n;
        }
        cache = 0;
    }
    for (; i < n; ++i) {
        if (!(i & 255) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            break;
        PyObject *x = left[i], *y = right[i];
        /* Decode equal operands once, even across distinct sequences.
           The identity shortcut applies only after exact-type guards.
           Preserve integer multiplication before floating promotion. */
        int64_t u, v, product;
        double term, prev;
        if (PyFloat_CheckExact(x)) {
            double lhs = PyFloat_AS_DOUBLE(x);
            if (x == y) term = lhs * lhs;
            else if (PyFloat_CheckExact(y)) term = lhs * PyFloat_AS_DOUBLE(y);
            else if (flow_int(y, &v)) term = lhs * (double)v;
            else break;
        } else {
            if (!flow_int(x, &u)) {
                if (!stream_literal_product(ts, x, y, &product)) break;
            } else if (x == y) product = u * u;
            else if (flow_int(y, &v)) product = u * v;
            else if (PyFloat_CheckExact(y)) {
                term = (double)u * PyFloat_AS_DOUBLE(y);
                goto promote;
            } else break;
            if (!floating) {
                if (!flow_add(p->flow.op, product, &total)) break;
                continue;
            }
            term = (double)product;
        }
promote:
        prev = floating ? real : (double)total;
        double next = subtract ? prev - term : prev + term;
        if (!isfinite(next)) break;
        real = next;
        floating = 1;
    }
    if (!i) return Py_RP_DECLINE;
    PyObject *sum = floating ? PyFloat_FromDouble(real) : PyLong_FromLongLong(total);
    if (!sum) return Py_RP_ERROR;
    if (i == n) {
        if (cache && (!floating || default_fp) && indexed_remember(&p->memo, inputs, 2,
                floating ? INDEX_TRIAL : INDEX_EDITABLE(0) | INDEX_EDITABLE(1))) {
            p->memo.scalar = total;
            p->memo.real = real;
            p->memo.floating = floating;
        }
        *result = sum;
        f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + p->after;
    } else {
        PyObject *l = stream_iterator(a, i);
        PyObject *r = l ? stream_iterator(b, i) : NULL;
        PyObject *it = r ? PyObject_CallFunctionObjArgs((PyObject *)&PyZip_Type, l, r, NULL) : NULL;
        Py_XDECREF(l);
        Py_XDECREF(r);
        if (!it) { Py_DECREF(sum); return Py_RP_ERROR; }
        flow_set(f, p->flow.dest, sum);
        flow_set(f, p->flow.item, Py_NewRef(PySequence_Fast_GET_ITEM(a, i-1)));
        flow_set(f, p->flow.other, Py_NewRef(PySequence_Fast_GET_ITEM(b, i-1)));
        *f->stackpointer++ = PyStackRef_FromPyObjectSteal(it);
        f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + p->header;
    }
    indexed_commit(p, i, i == n);
    return i == n ? Py_RP_RETURN : Py_RP_CONTINUE;
}

/* An exact integer in the first hash bucket proves a hit without
   inspecting unrelated keys. A collision, tombstone or miss declines
   before any possible custom equality. CPython 3.14 combined tables. */
static PyObject *ref_sparse_lookup(PyDictKeysObject *keys, PyObject *key) {
    int64_t value, stored;
    if (!flow_int(key, &value)) return NULL;
    /* A compact integer fits in one hash digit. CPython reserves -1. */
    Py_hash_t hash = value == -1 ? -2 : (Py_hash_t)value;
    size_t i = (size_t)hash & (DK_SIZE(keys)-1);
    Py_ssize_t index;
    if (keys->dk_log2_size < 8) index = ((int8_t *)keys->dk_indices)[i];
    else if (keys->dk_log2_size < 16) index = ((int16_t *)keys->dk_indices)[i];
    else if (keys->dk_log2_size < 32) index = ((int32_t *)keys->dk_indices)[i];
    else index = (Py_ssize_t)((int64_t *)keys->dk_indices)[i];
    if (index < 0 || index >= keys->dk_nentries) return NULL;
    PyDictKeyEntry *e = DK_ENTRIES(keys)+index;
    if (e->me_hash != hash || !e->me_key ||
        !flow_int(e->me_key, &stored) || stored != value) return NULL;
    return e->me_value;
}

static int ref_entry_run(PyThreadState *ts, _PyInterpreterFrame *f,
                         IndexedReduction *p, PyObject *seq, PyObject **result) {
    /* Check before allocating the output. The allocation can schedule
       a GC pass itself. Poll again every 256 elements, as in stream_dot. */
    if (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK)
        return Py_RP_DECLINE;
    PyObject *out = NULL, *table = NULL;
    PyDictKeysObject *sparse = NULL;
    if (p->flow.sink == FLOW_GATHER) {
        table = indexed_local(f, p->flow.base);
        if (!table) return Py_RP_DECLINE;
        out = PyList_New(0);
        if (!out) return Py_RP_ERROR;
        if (PyDict_CheckExact(table)) {
            PyDictKeysObject *keys = ((PyDictObject *)table)->ma_keys;
            if (keys->dk_kind == DICT_KEYS_GENERAL && keys->dk_nentries > 16 &&
                keys->dk_nentries > Py_SIZE(seq)) sparse = keys;
            else if (!rc_st_readable_dict(table)) goto miss;
        } else if (!PyList_CheckExact(table) && !PyTuple_CheckExact(table)) goto miss;
    }
    Py_ssize_t n = Py_SIZE(seq);
    PyObject **items = PySequence_Fast_ITEMS(seq);
    int64_t total = 0;
    for (Py_ssize_t i = 0; i < n; ++i) {
        if (i && !(i & 255) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            goto miss;
        PyObject *x = items[i];
        if (table) {
            PyObject *v = sparse ? ref_sparse_lookup(sparse, x) : rc_st_lookup_item(table, x);
            if (!v || PyList_Append(out, v) < 0) goto miss;
        } else if (x != Py_None) {
            int64_t word;
            if (!out && rc_st_unbox_i64(x, &word) && flow_add(p->flow.op, word, &total)) continue;
            if (!PyLong_CheckExact(x) && !PyFloat_CheckExact(x)) goto miss;
            if (!out) out = PyLong_FromLongLong(total);
            if (!out) goto miss;
            Py_SETREF(out, PyNumber_Add(out, x));
            if (!out) goto miss;
        }
    }
    if (!out) out = PyLong_FromLongLong(total);
    if (!out) return Py_RP_ERROR;
    *result = out;
    indexed_commit(p, n, 1);
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + p->after;
    return Py_RP_RETURN;
miss:
    Py_XDECREF(out);
    if (PyErr_Occurred()) PyErr_Clear();
    return Py_RP_DECLINE;
}
