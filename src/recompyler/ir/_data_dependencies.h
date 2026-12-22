/* Exact data dependencies for pure projections and packed arguments.
   Use a storage generation or compare every slot under the GIL, with no
   callbacks. Pin immutable leaves so address recycling cannot forge a hit.
   Row boundaries are part of the key. Different lists with the same leaves
   may share a read-only result, including aliases of the same row. */
#define RC_DEP_LIMIT 16384
#define RC_DEP_WATCH_MIN 4096
#define RC_DEP_SHARE_MIN 128
enum { RC_DEP_SCALAR, RC_DEP_FLAT, RC_DEP_ROWS, RC_DEP_PAIRS };

/* Older forks and non-Windows hosts use the same exact fallback. */
static uint64_t (*rc_list_epoch)(PyObject *);
typedef uint64_t (*RcDirtyPages)(PyObject *, uint64_t, uint32_t *);
static RcDirtyPages rc_dirty_pages;

#ifdef MS_WINDOWS
static void rc_dep_init(void) {
    char enabled[2];
    if (GetEnvironmentVariableA("RECOMPYLER_LIST_EPOCHS", enabled, sizeof(enabled)) != 1 ||
        enabled[0] != '1') return;
    HMODULE core = loaded_python();
    if (!core) return;
    int (*enable)(void) = (int (*)(void))GetProcAddress(core, "PyUnstable_RPListEnableEpochs");
    uint64_t (*epoch)(PyObject *) = (uint64_t (*)(PyObject *))
        GetProcAddress(core, "PyUnstable_RPListEpoch");
    if (!enable || !epoch || !enable()) return;
    rc_list_epoch = epoch;
    if (GetEnvironmentVariableA("RECOMPYLER_LIST_DIRTY_PAGES", enabled, sizeof(enabled)) == 1 &&
        enabled[0] == '0') return;
    rc_dirty_pages = (RcDirtyPages)GetProcAddress(core, "PyUnstable_RPListDirtyPages");
}
#endif

typedef struct {
    unsigned long long hits, misses, slots, epoch_hits, epoch_slots;
    unsigned long long repairs, changed_slots, recomputed;
    unsigned long long dirty_spans, dirty_slots, skipped_slots, vector_slots, shared_slots;
} RcDepStats;

typedef struct {
    int shape;
    unsigned char reused, has_epochs;
    Py_ssize_t size, count;
    PyObject **items;  /* then row lengths, epochs and prior alias groups */
    uint16_t *groups;
} RcDeps;

/* If an input changed before the very first hit, building snapshots
   repeatedly is usually more expensive than simply executing the loop. */
static inline int rc_dep_delay(const RcDeps *d) {
    return d->reused ? 1 : 64;
}

static inline int rc_dep_seq(PyObject *v) {
    return PyList_CheckExact(v) || PyTuple_CheckExact(v);
}

static inline int rc_dep_number(PyObject *v) {
    return PyFloat_CheckExact(v) ||
           (PyLong_CheckExact(v) && PyUnstable_Long_IsCompact((PyLongObject *)v));
}

static void rc_dep_drop(RcDeps *d) {
    if (!d) return;
    for (Py_ssize_t i = 0; i < d->count; ++i) Py_DECREF(d->items[i]);
    PyMem_Free(d);
}

static RcDeps *rc_dep_capture(PyObject *obj, int shape) {
    int rows = shape == RC_DEP_ROWS;
    if (shape != RC_DEP_SCALAR && !rc_dep_seq(obj)) return NULL;
    Py_ssize_t n = shape == RC_DEP_SCALAR ? 1 : Py_SIZE(obj);
    if (n > RC_DEP_LIMIT) return NULL;
    Py_ssize_t words = n;
    size_t watches = !rows && n >= RC_DEP_WATCH_MIN;
    size_t groups = !rows && n >= RC_DEP_SHARE_MIN;
    if (rows) {
        for (Py_ssize_t i = 0; i < n; ++i) {
            PyObject *row = PySequence_Fast_GET_ITEM(obj, i);
            if (!rc_dep_seq(row) || Py_SIZE(row) > RC_DEP_LIMIT - words) return NULL;
            words += Py_SIZE(row);
            watches += Py_SIZE(row) >= RC_DEP_WATCH_MIN;
            groups += Py_SIZE(row) >= RC_DEP_SHARE_MIN;
        }
    }
    if (!rc_list_epoch) watches = 0;
    RcDeps *d = PyMem_Malloc(sizeof(*d) + (size_t)words * sizeof(PyObject *) +
                              watches * sizeof(uint64_t) + groups * sizeof(uint16_t));
    if (!d) return NULL;
    d->items = (PyObject **)(d + 1);
    d->shape = shape;
    d->reused = 0;
    d->has_epochs = watches != 0;
    d->size = n;
    d->count = 0;
    Py_ssize_t *sizes = (Py_ssize_t *)(d->items + words - (rows ? n : 0));
    uint64_t *epochs = (uint64_t *)(d->items + words);
    d->groups = (uint16_t *)(epochs + watches);
    memset(d->groups, 0, groups * sizeof(uint16_t));
    for (Py_ssize_t i = 0; i < (rows ? n : 1); ++i) {
        PyObject *seq = rows ? PySequence_Fast_GET_ITEM(obj, i) : obj;
        Py_ssize_t m = rows ? Py_SIZE(seq) : n;
        if (rows) sizes[i] = m;
        if (watches && m >= RC_DEP_WATCH_MIN) *epochs++ = rc_list_epoch(seq);
        for (Py_ssize_t j = 0; j < m; ++j) {
            PyObject *v = shape == RC_DEP_SCALAR ? obj : PySequence_Fast_GET_ITEM(seq, j);
            if (shape == RC_DEP_PAIRS) {
                if (!PyTuple_CheckExact(v) || Py_SIZE(v) != 2 ||
                    !rc_dep_number(PyTuple_GET_ITEM(v, 0)) ||
                    !rc_dep_number(PyTuple_GET_ITEM(v, 1))) goto reject;
            } else if (!rc_dep_number(v)) goto reject;
            d->items[d->count++] = Py_NewRef(v);
        }
    }
    return d;
reject:
    rc_dep_drop(d);
    return NULL;
}

/* Borrowed, ordered edits are valid only under the GIL. A failed check
   discards the entire snapshot, including any refreshed row generations.
   Bound the work for dense replacements, even in large nested inputs. */
#define RC_DEP_MAX_EDITS 32
typedef struct {
    int count;
    Py_ssize_t pos[RC_DEP_MAX_EDITS];
    PyObject *value[RC_DEP_MAX_EDITS];
} RcDepDelta;

static inline int rc_dep_edit(RcDepDelta *delta, Py_ssize_t pos, PyObject *value) {
    if (delta->count == RC_DEP_MAX_EDITS || !rc_dep_number(value)) return 0;
    delta->pos[delta->count] = pos;
    delta->value[delta->count++] = value;
    return 1;
}

#ifdef RC_ST_HAS_X64_INTRIN
static inline __m256i rc_dep_equal4(const unsigned char *old, PyObject **live) {
    return _mm256_cmpeq_epi64(_mm256_loadu_si256((const __m256i *)old),
                              _mm256_loadu_si256((const __m256i *)live));
}

/* Keep the equality masks until we know a group differs. Exact guards
   stop there. Repairs extract only changed lanes, in increasing order. */
static __declspec(noinline) int rc_dep_vectors(const unsigned char *old, PyObject **items,
                                              Py_ssize_t n, Py_ssize_t offset,
                                              RcDepDelta *delta, RcDepStats *stats) {
    for (Py_ssize_t i = 0; i < n; i += 16) {
        const unsigned char *p = old + i * sizeof(*items);
        __m256i a = rc_dep_equal4(p, items+i);
        __m256i b = rc_dep_equal4(p+32, items+i+4);
        __m256i c = rc_dep_equal4(p+64, items+i+8);
        __m256i d = rc_dep_equal4(p+96, items+i+12);
        __m256i same = _mm256_and_si256(_mm256_and_si256(a, b), _mm256_and_si256(c, d));
        if (_mm256_movemask_pd(_mm256_castsi256_pd(same)) == 15) continue;
        if (!delta) {
            if (stats) stats->vector_slots += i + 16;
            return 0;
        }
        unsigned mask = 0xffffu ^ (_mm256_movemask_pd(_mm256_castsi256_pd(a)) |
            (_mm256_movemask_pd(_mm256_castsi256_pd(b)) << 4) |
            (_mm256_movemask_pd(_mm256_castsi256_pd(c)) << 8) |
            (_mm256_movemask_pd(_mm256_castsi256_pd(d)) << 12));
        while (mask) {
            unsigned long bit;
            _BitScanForward(&bit, mask);
            if (!rc_dep_edit(delta, offset+i+bit, items[i+bit])) {
                if (stats) stats->vector_slots += i + 16;
                return 0;
            }
            mask &= mask - 1;
        }
    }
    if (stats) stats->vector_slots += n;
    return 1;
}
#endif

/* Compare the saved side as bytes. This also permits a preliminary trial
   with no pinned objects. Only values in the live sequence are inspected.
   Never pre-scan a repairable span just to find out if it changed. */
static int rc_dep_compare(const unsigned char *old, PyObject **items, Py_ssize_t n,
                          Py_ssize_t offset, RcDepDelta *delta, RcDepStats *stats) {
    Py_ssize_t i = 0;
#ifdef RC_ST_HAS_X64_INTRIN
    if (n >= 16 && rc_st_has_avx2()) {
        i = n & ~(Py_ssize_t)15;
        if (!rc_dep_vectors(old, items, i, offset, delta, stats)) return 0;
    }
#endif
    if (!delta) return i == n || !memcmp(old + i * sizeof(*items), items + i,
                                        (size_t)(n - i) * sizeof(*items));
    for (; i < n; i += 128) {
        Py_ssize_t end = Py_MIN(i + 128, n);
        if (!memcmp(old + i * sizeof(*items), items + i, (end - i) * sizeof(*items))) continue;
        for (Py_ssize_t j = i; j < end; ++j) {
            if (!memcmp(old + j * sizeof(*items), items + j, sizeof(*items))) continue;
            if (!rc_dep_edit(delta, offset+j, items[j])) return 0;
        }
    }
    return 1;
}

static void rc_dep_apply(RcDeps *d, const RcDepDelta *delta) {
    for (int i = 0; i < delta->count; ++i) {
        Py_SETREF(d->items[delta->pos[i]], Py_NewRef(delta->value[i]));
    }
}

/* A repair invalidates the old value. Count it separately from a clean
   hit. Several changed inputs can contribute to the same output term. */
static void rc_dep_repaired(RcDepStats *stats, int changed, int work) {
    ++stats->misses;
    ++stats->repairs;
    stats->changed_slots += changed;
    stats->recomputed += work;
}

/* The optional fork API returns one bit per 512 pointers. Check dirty
   pages in ascending order so merged edits retain their global positions.
   The last page can include unused allocation capacity. */
static int rc_dep_check_pages(PyObject **items, PyObject **live, Py_ssize_t n,
                              Py_ssize_t offset, uint32_t pages, RcDepDelta *delta,
                              RcDepStats *stats) {
    Py_ssize_t checked = 0;
    for (Py_ssize_t start = 0; pages && start < n; start += 512, pages >>= 1) {
        if (!(pages & 1)) continue;
        Py_ssize_t count = Py_MIN(512, n - start);
        if (!rc_dep_compare((const unsigned char *)(items + start), live + start,
                            count, offset + start, delta, stats)) return 0;
        checked += count;
    }
    ++stats->dirty_spans;
    stats->dirty_slots += checked;
    stats->skipped_slots += n - checked;
    return 1;
}

/* Each large leaf sequence has a separate generation. The outer storage
   alone says nothing about mutations through row aliases. */
static inline int rc_dep_span(PyObject *seq, PyObject **items, Py_ssize_t n,
                              uint64_t **epochs, RcDepStats *stats,
                              Py_ssize_t offset, RcDepDelta *delta) {
    uint64_t *saved = NULL, epoch = 0;
    if (n >= RC_DEP_WATCH_MIN && *epochs) {
        saved = (*epochs)++;
        uint32_t pages = UINT32_MAX;
        epoch = rc_dirty_pages && *saved ? rc_dirty_pages(seq, *saved, &pages) : rc_list_epoch(seq);
        if (epoch && epoch == *saved) {
            ++stats->epoch_hits;
            stats->epoch_slots += n;
            return 1;
        }
        /* A zero generation or an unknown history cannot prove a skip. */
        if (epoch && pages && pages != UINT32_MAX) {
            if (!rc_dep_check_pages(items, PySequence_Fast_ITEMS(seq), n, offset,
                                    pages, delta, stats)) return 0;
            *saved = epoch;
            return 1;
        }
    }
    if (n && !rc_dep_compare((const unsigned char *)items, PySequence_Fast_ITEMS(seq),
                             n, offset, delta, stats)) return 0;
    /* A different list or a write restoring the original values. */
    if (saved) *saved = epoch;
    return 1;
}

/* A batch lives only inside one callback-free validation. Group numbers
   describe which pinned spans were identical at the last successful check.
   The first check (group zero) is always independent. Reassign groups from
   live aliases on every pass, even on a split or a join. Callers discard
   every participating snapshot on failure, or apply all pending edits. */
typedef struct {
    PyObject *seq;
    RcDepDelta *delta;
    Py_ssize_t offset;
    int first;
    uint16_t prior, group;
} RcDepSource;

typedef struct {
    int used, serial;
    RcDepSource sources[8];
} RcDepBatch;

static RcDepSource *rc_dep_source(RcDepBatch *batch, uint16_t *tag, PyObject *seq,
                                  Py_ssize_t offset, RcDepDelta *delta) {
    for (int i = 0; i < batch->used; ++i) {
        RcDepSource *src = &batch->sources[i];
        if (src->seq != seq) continue;
        int same = *tag && *tag == src->prior;
        *tag = src->group;
        return same ? src : NULL;
    }
    /* Eviction only loses reuse. At most four arguments of 16K slots
       divided by 128 slots per span fit comfortably in a uint16_t. */
    int capacity = Py_ARRAY_LENGTH(batch->sources);
    int i = batch->used < capacity ? batch->used++ : batch->serial % capacity;
    batch->sources[i] = (RcDepSource){
        seq, delta, offset, delta ? delta->count : 0, *tag, (uint16_t)++batch->serial
    };
    *tag = batch->sources[i].group;
    return NULL;
}

static int rc_dep_validate(RcDepBatch *batch, uint16_t **groups, PyObject *seq,
                           PyObject **items, Py_ssize_t n, uint64_t **epochs,
                           RcDepStats *stats, Py_ssize_t offset, RcDepDelta *delta) {
    RcDepSource *src = n >= RC_DEP_SHARE_MIN
        ? rc_dep_source(batch, (*groups)++, seq, offset, delta) : NULL;
    if (!src) return rc_dep_span(seq, items, n, epochs, stats, offset, delta);

    /* A repeated row may append to its own edit stream. Replay only the
       source interval. An exact guard cannot accept even one edit. */
    RcDepDelta *edits = src->delta;
    int end = edits ? edits->count : 0;
    for (int j = src->first; j < end; ++j) {
        Py_ssize_t k = edits->pos[j] - src->offset;
        if (k >= n) break;
        if (!delta || delta->count >= RC_DEP_MAX_EDITS) return 0;
        delta->pos[delta->count] = offset + k;
        delta->value[delta->count++] = edits->value[j];
    }
    /* A skipped generation cannot certify this snapshot after a split. */
    if (n >= RC_DEP_WATCH_MIN && *epochs) *(*epochs)++ = 0;
    stats->shared_slots += n;
    return 1;
}

static int rc_dep_check(RcDeps *d, PyObject *obj, RcDepStats *stats, RcDepDelta *delta,
                        RcDepBatch *batch) {
    if (delta) delta->count = 0;
    if (d->shape == RC_DEP_SCALAR) return obj == d->items[0];
    if (!rc_dep_seq(obj) || Py_SIZE(obj) != d->size) return 0;
    int rows = d->shape == RC_DEP_ROWS;
    const Py_ssize_t *sizes = (const Py_ssize_t *)(d->items + d->count);
    uint64_t *epochs = d->has_epochs ? (uint64_t *)(sizes + (rows ? d->size : 0)) : NULL;
    uint16_t *groups = d->groups;
    if (!rows) return rc_dep_validate(batch, &groups, obj, d->items, d->size, &epochs, stats, 0, delta);
    Py_ssize_t pos = 0;
    for (Py_ssize_t i = 0; i < d->size; ++i) {
        PyObject *row = PySequence_Fast_GET_ITEM(obj, i);
        if (!rc_dep_seq(row) || Py_SIZE(row) != sizes[i] ||
            !rc_dep_validate(batch, &groups, row, d->items + pos, sizes[i],
                             &epochs, stats, pos, delta)) return 0;
        pos += sizes[i];
    }
    return 1;
}

static inline unsigned long long rc_dep_slots(const RcDeps *d) {
    return d->count + (d->shape == RC_DEP_ROWS ? d->size : 0);
}

static inline unsigned long long rc_dep_stat(const RcDepStats *stats, void *which) {
    switch ((uintptr_t)which) {
        case 0: return stats->hits;
        case 1: return stats->misses;
        case 2: return stats->slots;
        case 3: return stats->epoch_hits;
        case 4: return stats->epoch_slots;
        case 5: return stats->repairs;
        case 6: return stats->changed_slots;
        case 7: return stats->recomputed;
        case 8: return stats->dirty_spans;
        case 9: return stats->dirty_slots;
        case 10: return stats->skipped_slots;
        case 11: return stats->vector_slots;
        default: return stats->shared_slots;
    }
}

#define RC_DEP_COUNTERS(get) \
    {"dependency_hits", (getter)get, NULL, NULL, NULL}, \
    {"dependency_invalidations", (getter)get, NULL, NULL, (void *)1}, \
    {"dependency_slots", (getter)get, NULL, NULL, (void *)2}, \
    {"dependency_epoch_hits", (getter)get, NULL, NULL, (void *)3}, \
    {"dependency_epoch_slots", (getter)get, NULL, NULL, (void *)4}, \
    {"dependency_repairs", (getter)get, NULL, NULL, (void *)5}, \
    {"dependency_changed_slots", (getter)get, NULL, NULL, (void *)6}, \
    {"dependency_recomputed", (getter)get, NULL, NULL, (void *)7}, \
    {"dependency_dirty_spans", (getter)get, NULL, NULL, (void *)8}, \
    {"dependency_dirty_slots", (getter)get, NULL, NULL, (void *)9}, \
    {"dependency_skipped_slots", (getter)get, NULL, NULL, (void *)10}, \
    {"dependency_vector_slots", (getter)get, NULL, NULL, (void *)11}, \
    {"dependency_shared_slots", (getter)get, NULL, NULL, (void *)12}
