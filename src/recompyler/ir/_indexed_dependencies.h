/* Cache only scalar values or proof of a previous private result. Guard
   names, observers and the complete frame independently on every entry. */
#define INDEX_DEP_ARGS 4
typedef struct {
    RcDeps *args[INDEX_DEP_ARGS];
    struct ViewSpan *spans;
    uint16_t *max_hi;
    int nspans, ordered, unaffected;
    unsigned char *trial;
    size_t trial_bytes;
    int count, cooldown, floating;
    double real;
    int64_t scalar;
    unsigned long long steps, reads;
} IndexedMemo;

static void indexed_forget(IndexedMemo *memo) {
    for (int i = 0; i < memo->count; ++i) rc_dep_drop(memo->args[i]);
    memo->count = 0;
    PyMem_Free(memo->spans);
    memo->spans = NULL;
    PyMem_Free(memo->max_hi);
    memo->max_hi = NULL;
    memo->nspans = memo->ordered = memo->unaffected = 0;
    PyMem_Free(memo->trial);
    memo->trial = NULL;
}

static int indexed_invalidate(IndexedMemo *memo, RcDepStats *stats) {
    memo->cooldown = rc_dep_delay(memo->args[0]);
    indexed_forget(memo);
    ++stats->misses;
    return 0;
}

/* Permit edits only for arguments whose consumer can repair its result.
   All other dependencies (including bounds) must still match exactly.
   On success the caller must apply every edit or discard the memo. */
static int indexed_check(IndexedMemo *memo, RcDepStats *stats, PyObject **objects,
                         int first, int count, RcDepDelta *edits) {
    unsigned long long slots = 0;
    int changed = 0;
    RcDepBatch batch;
    batch.used = batch.serial = 0;
    for (int i = 0; i < memo->count; ++i) {
        RcDepDelta *delta = i >= first && i < first + count ? &edits[i - first] : NULL;
        if (!rc_dep_check(memo->args[i], objects[i], stats, delta, &batch))
            return indexed_invalidate(memo, stats);
        if (delta) changed += delta->count;
        slots += rc_dep_slots(memo->args[i]);
    }
    if (!changed) {
        memo->args[0]->reused = 1;
        ++stats->hits;
        stats->slots += slots;
    }
    return 1;
}

static int indexed_match(IndexedMemo *memo, RcDepStats *stats, PyObject **objects) {
    return indexed_check(memo, stats, objects, 0, 0, NULL);
}

/* Admission only. For a scalar result, first observe the bytes of the
   outer slots without retaining their referents. Never dereference the
   saved bytes or use them to establish a cache hit. A coincidental match
   merely permits capture from a freshly executed, fully checked call. */
static int indexed_stable(IndexedMemo *memo, PyObject **objects, int n, int editable) {
    size_t bytes = 0, sizes[INDEX_DEP_ARGS];
    PyObject **sources[INDEX_DEP_ARGS];
    for (int i = 0; i < n; ++i) {
        PyObject *v = objects[i];
        if (rc_dep_seq(v)) {
            if (Py_SIZE(v) > RC_DEP_LIMIT) goto changed;
            sources[i] = PySequence_Fast_ITEMS(v);
            sizes[i] = (size_t)Py_SIZE(v) * sizeof(PyObject *);
        } else {
            sources[i] = &objects[i];
            sizes[i] = sizeof(PyObject *);
        }
        bytes += sizes[i];
    }
    if (memo->trial) {
        if (memo->trial_bytes != bytes) goto changed;
        size_t pos = 0;
        for (int i = 0; i < n; ++i) {
            /* Trial contents never authorize a hit or supply a repair. */
            RcDepDelta trial;
            trial.count = 0;
            int sparse = (editable & (1 << i)) && sizes[i] >= 1024 * sizeof(PyObject *);
            if (sizes[i] && !rc_dep_compare(memo->trial + pos, sources[i],
                    sizes[i] / sizeof(PyObject *), 0, sparse ? &trial : NULL, NULL)) goto changed;
            pos += sizes[i];
        }
        indexed_forget(memo);
        return 1;
    }
    memo->trial = PyMem_Malloc(bytes);
    if (!memo->trial) goto changed;
    memo->trial_bytes = bytes;
    size_t offset = 0;
    for (int i = 0; i < n; ++i) {
        if (sizes[i]) memcpy(memo->trial + offset, sources[i], sizes[i]);
        offset += sizes[i];
    }
    return 0;
changed:
    indexed_forget(memo);
    memo->cooldown = 64;
    return 0;
}

/* A bit per repairable argument. Pair output admission is instead
   established by the per-pair ownership check. */
enum { INDEX_PRIVATE_PAIRS = -1, INDEX_TRIAL = 0 };
#define INDEX_EDITABLE(i) (1 << (i))
static int indexed_remember(IndexedMemo *memo, PyObject **objects, int n, int policy) {
    int pairs = policy == INDEX_PRIVATE_PAIRS;
    if (!pairs && !indexed_stable(memo, objects, n, policy)) return 0;
    for (int i = 0; i < n; ++i) {
        PyObject *v = objects[i];
        int shape = !rc_dep_seq(v) ? RC_DEP_SCALAR : pairs && i == 1 ? RC_DEP_PAIRS :
            Py_SIZE(v) && rc_dep_seq(PySequence_Fast_GET_ITEM(v, 0)) ? RC_DEP_ROWS : RC_DEP_FLAT;
        RcDeps *d = rc_dep_capture(v, shape);
        if (!d) {
            indexed_forget(memo);
            memo->cooldown = 64;
            return 0;
        }
        memo->args[memo->count++] = d;
    }
    return 1;
}
