/* A direct slice consumer is a guarded builtin call with a single
   nonescaping slice argument. Two adjacent calls may read the same
   view if the operand bytecode is identical and neither invokes Python. */
enum { VIEW_LEN = 1, VIEW_SUM = 2, VIEW_MIN = 4, VIEW_MAX = 8,
       VIEW_ANY = 16, VIEW_ALL = 32, VIEW_TUPLE = 64, VIEW_LIST = 128 };

static int view_builtin(IndexedCursor *c, PyCodeObject *co, int *name) {
    static const char *const names[] = {"len", "sum", "min", "max", "any", "all", "tuple", "list"};
    int arg = indexed_take(c, LOAD_GLOBAL, -1);
    if (arg < 0 || !(arg & 1) || arg/2 >= PyTuple_GET_SIZE(co->co_names)) return 0;
    *name = arg/2;
    PyObject *key = PyTuple_GET_ITEM(co->co_names, *name);
    for (int i = 0; i < 8; ++i)
        if (!PyUnicode_CompareWithASCIIString(key, names[i])) return 1 << i;
    return 0;
}

static int view_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p, int allow_whole) {
    int first = view_builtin(&c, co, &p->names[0]);
    if (!first) return 0;
    int start = c.pos;
    if (p->flow.local >= 0) {
        if (indexed_fast(&c) != p->flow.local) return 0;
    } else if (!index_source(&c, co, &p->source, -1) || (!allow_whole && !p->source.sliced)) return 0;
    int width = c.pos - start;
    if (indexed_take(&c, CALL, 1) < 0 || c.pos >= p->exhausted) return 0;
    p->after = c.pos;
    p->expr = -1;
    p->distinct = 0;
    p->consumers = 1;
    p->kinds[0] = first;
    p->kinds[1] = 0;
    if (first & (VIEW_TUPLE | VIEW_LIST)) return 1;
    int second = view_builtin(&c, co, &p->names[1]);
    if (second && !(second & (VIEW_TUPLE | VIEW_LIST)) && c.pos + width < p->exhausted &&
        !memcmp(c.s + 2*start, c.s + 2*c.pos, (size_t)width * 2)) {
        c.pos += width;
        if (indexed_take(&c, CALL, 1) >= 0 && c.pos < p->exhausted) {
            p->consumers = 2;
            p->kinds[1] = second;
            p->after = c.pos;
        }
    }
    return 1;
}

/* A conversion must return an actual collection. Copy once into its
   final storage and keep the identity of an exact, fully sliced tuple. */
static PyObject *view_copy(PyObject *seq, const IndexView *v, int kind) {
    if (!v->keys) return NULL;
    if (kind == VIEW_TUPLE && PyTuple_CheckExact(seq) && v->stride == 1 &&
        v->offset == 0 && v->count == PyTuple_GET_SIZE(seq)) return Py_NewRef(seq);
    /* list(iterable) rounds capacity to an even number on this fork.
       Keep its observable size and next-append behavior. */
    PyObject *out = kind == VIEW_TUPLE ? PyTuple_New(v->count) : PyList_New((v->count + 1) & ~(Py_ssize_t)1);
    if (!out) return NULL;
    if (kind == VIEW_LIST) Py_SET_SIZE(out, v->count);
    PyObject **source = PyTuple_CheckExact(seq) ? ((PyTupleObject *)seq)->ob_item
                                                : ((PyListObject *)seq)->ob_item;
    PyObject **dest = kind == VIEW_TUPLE ? ((PyTupleObject *)out)->ob_item
                                         : ((PyListObject *)out)->ob_item;
    for (Py_ssize_t k = 0; k < v->count; ++k)
        dest[k] = Py_NewRef(source[v->offset + k*v->stride]);
    return out;
}

typedef struct {
    int64_t sum, low, high;
    PyObject *lo_obj, *hi_obj;
    int any, all;
} ViewStats;

static PyObject *view_box(const IndexView *v, const ViewStats *s, int kind) {
    switch (kind) {
        case VIEW_LEN: return PyLong_FromSsize_t(v->count);
        case VIEW_SUM: return PyLong_FromLongLong(s->sum);
        case VIEW_MIN: return s->lo_obj ? Py_NewRef(s->lo_obj) : PyLong_FromLongLong(s->low);
        case VIEW_MAX: return s->hi_obj ? Py_NewRef(s->hi_obj) : PyLong_FromLongLong(s->high);
        case VIEW_ANY: return PyBool_FromLong(s->any);
        case VIEW_ALL: return PyBool_FromLong(s->all);
        default: return NULL;
    }
}

static int view_resolve(IndexedReduction *p, _PyInterpreterFrame *f, PyObject *seq,
                        int snapshot, IndexView *out, const unsigned char **bytes) {
    int mask = p->kinds[0] | p->kinds[1];
    /* Scanning compact integer slots needs no scratch array, and even a
       full dependency span sums safely in int64. Keep materialization and
       range arithmetic on their own bounds. */
    Py_ssize_t limit = mask == VIEW_LEN ? PY_SSIZE_T_MAX :
        rc_dep_seq(seq) && !(mask & (VIEW_LIST | VIEW_TUPLE)) ? RC_DEP_LIMIT : 2048;
    IndexView v;
    if (snapshot) {
        v = (IndexView){.keys = seq, .stride = 1, .count = Py_SIZE(seq)};
    } else if (PyBytes_CheckExact(seq) || PyByteArray_CheckExact(seq)) {
        v = (IndexView){.stride = 1, .count = Py_SIZE(seq)};
        if (!index_adjust(f, &p->source, limit, &v)) return 0;
        *bytes = (const unsigned char *)(PyBytes_CheckExact(seq) ? PyBytes_AS_STRING(seq)
                                                                 : PyByteArray_AS_STRING(seq));
    } else if (!index_view(f, &p->source, seq, limit, &v)) return 0;
    *out = v;
    return 1;
}

static inline int view_number(PyObject *obj, int ops, int64_t *x) {
    if (PyLong_CheckExact(obj) && PyUnstable_Long_IsCompact((PyLongObject *)obj))
        *x = PyUnstable_Long_CompactValue((PyLongObject *)obj);
    else if (PyBool_Check(obj)) *x = obj == Py_True;
    else if (obj == Py_None && !(ops & (VIEW_SUM | VIEW_MIN | VIEW_MAX))) *x = 0;
    else return 0;
    return 1;
}

/* Bounded exact integers keep sums within int64. Strict comparisons
   preserve the first winning object on ties. Truth tests short circuit. */
static int view_scan_items(IndexView v, PyObject **items, const unsigned char *bytes, int mask,
                           ViewStats *out, unsigned long long *reads) {
    if (!v.count && (mask & (VIEW_MIN | VIEW_MAX))) return 0;
    ViewStats s = {.low = INT64_MAX, .high = INT64_MIN, .all = 1};
    int ops = mask & ~VIEW_LEN;
    Py_ssize_t k = 0;
    for (; ops && k < v.count; ++k) {
        Py_ssize_t pos = v.offset + k*v.stride;
        PyObject *obj = NULL;
        int64_t x;
        if (items) {
            obj = items[pos];
            if (!view_number(obj, ops, &x)) return 0;
        } else x = bytes ? bytes[pos] : v.first + k*v.step;
        if (ops & VIEW_SUM) s.sum += x;
        if ((ops & VIEW_MIN) && x < s.low) { s.low = x; s.lo_obj = obj; }
        if ((ops & VIEW_MAX) && x > s.high) { s.high = x; s.hi_obj = obj; }
        if ((ops & VIEW_ANY) && x) { s.any = 1; ops &= ~VIEW_ANY; }
        if ((ops & VIEW_ALL) && !x) { s.all = 0; ops &= ~VIEW_ALL; }
    }
    if (reads) *reads += k;
    *out = s;
    return 1;
}

static int view_scan(IndexView v, const unsigned char *bytes, int mask,
                     ViewStats *out, unsigned long long *reads) {
    PyObject **items = v.keys ? PySequence_Fast_ITEMS(v.keys) : NULL;
    return view_scan_items(v, items, bytes, mask, out, reads);
}

static PyObject *view_evaluate(IndexedReduction *p, _PyInterpreterFrame *f, PyObject *snapshot,
                               PyObject **extra) {
    PyObject *seq = snapshot ? snapshot : indexed_local(f, p->source.slot);
    int mask = p->kinds[0] | p->kinds[1];
    const unsigned char *bytes = NULL;
    IndexView v;
    ViewStats s;
    if (!seq || !view_resolve(p, f, seq, snapshot != NULL, &v, &bytes)) return NULL;
    if (mask & (VIEW_LIST | VIEW_TUPLE)) return view_copy(seq, &v, mask);
    if (!view_scan(v, bytes, mask, &s, NULL)) return NULL;
    PyObject *value = view_box(&v, &s, p->kinds[0]);
    if (value && p->consumers == 2) {
        *extra = view_box(&v, &s, p->kinds[1]);
        if (!*extra) { Py_DECREF(value); return NULL; }
    }
    return value;
}
