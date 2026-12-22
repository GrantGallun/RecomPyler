/* Shared guards for object-backed regions. No user-level attribute lookup
   or persistent pointer to an instance field is permitted here. */
static int record_plain_type(PyTypeObject *tp) {
    if (!tp->tp_mro || tp->tp_getattro != PyObject_GenericGetAttr) return 0;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(tp->tp_mro); ++i) {
        PyObject *dict = PyType_GetDict((PyTypeObject *)PyTuple_GET_ITEM(tp->tp_mro, i));
        if (!dict || !DK_IS_UNICODE(((PyDictObject *)dict)->ma_keys)) return 0;
    }
    return 1;
}

static int record_unwatched(PyObject *obj) {
    if (!(Py_TYPE(obj)->tp_flags & Py_TPFLAGS_MANAGED_DICT)) return 1;
    PyDictObject *dict = _PyObject_GetManagedDict(obj);
    return !dict || !(dict->_ma_watcher_tag & DICT_WATCHER_MASK);
}

/* Normalize a group of fields once. The caller checks exact type and the
   highest required inline key on every row before using byte offsets. */
static inline Py_ssize_t record_inline_offset(PyTypeObject *tp, int index, int *highest) {
    if (index > *highest) *highest = index;
    return tp->tp_basicsize + offsetof(PyDictValues, values) + index * sizeof(PyObject *);
}

static inline PyDictValues *record_values(PyObject *obj, Py_ssize_t highest) {
    PyDictValues *v = _PyObject_InlineValues(obj);
    return v->valid && highest < v->capacity ? v : NULL;
}

static inline PyObject **record_at(PyObject *obj, Py_ssize_t off) {
    if (off > 0) return (PyObject **)((char *)obj + off);
    if (off < 0) {
        PyDictValues *v = record_values(obj, -off-1);
        if (v) return v->values + (-off-1);
    }
    return NULL;
}

/* Cache a position, never a borrowed global. Recheck key identity and
   reload the current value after every rebinding or dictionary resize. */
static inline PyObject *record_global(PyObject *dict, PyObject *key, Py_ssize_t *cached) {
    PyDictKeysObject *keys = ((PyDictObject *)dict)->ma_keys;
    if (keys->dk_kind != DICT_KEYS_UNICODE) return PyDict_GetItem(dict, key);
    PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(keys);
    Py_ssize_t k = *cached;
    if (k >= 0 && k < keys->dk_nentries && entries[k].me_key == key)
        return entries[k].me_value;
    if (k != -2) {
        for (k = 0; k < keys->dk_nentries && k < 256; ++k) {
            if (entries[k].me_key == key) {
                *cached = k;
                return entries[k].me_value;
            }
        }
        *cached = -2;
    }
    return PyDict_GetItem(dict, key);
}

/* Guard a chain of ordinary methods. For inline values
   the caller must also check each shadow slot on every receiver. */
typedef struct {
    PyTypeObject *type;
    int shadows[3], n;
} RecordGuard;

static int record_receiver(RecordGuard *guard, PyObject *row) {
    if (guard->type->tp_flags & Py_TPFLAGS_INLINE_VALUES) {
        PyDictValues *v = _PyObject_InlineValues(row);
        if (!v->valid) return 0;
        for (int k = 0; k < guard->n; ++k)
            if (guard->shadows[k] >= v->capacity || v->values[guard->shadows[k]]) return 0;
    }
    return 1;
}

static PyCodeObject *record_method(PyThreadState *ts, RecordGuard *plan, PyObject *name,
                                   PyObject **fn, int arity) {
    PyTypeObject *tp = plan->type;
    if (!name || plan->n >= 3) return NULL;
    *fn = _PyType_Lookup(tp, name);
    if (!*fn || !PyFunction_Check(*fn)) return NULL;
    if (tp->tp_flags & Py_TPFLAGS_INLINE_VALUES) {
        PyDictKeysObject *keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
        if (!keys || keys->dk_kind != DICT_KEYS_SPLIT) return NULL;
        int index = rc_st_split_index(keys, name);
        if (index < -1) return NULL;
        if (index >= 0) plan->shadows[plan->n++] = index;
    } else if (tp->tp_dictoffset) return NULL;
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(*fn);
    if (code->co_argcount != arity || code->co_nlocalsplus != arity || code->co_kwonlyargcount ||
        code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        Py_SIZE(code) > (arity == 1 ? 256 : 2048) || PyBytes_GET_SIZE(code->co_exceptiontable) ||
        !tier0_unobserved(ts, code)) return NULL;
    return code;
}
