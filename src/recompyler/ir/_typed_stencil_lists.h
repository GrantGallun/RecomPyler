/* Hosted aliases share one slot pair. The standalone launcher can also
   rebind individual pairs, resolving them to a bounded pool of owners. */
static inline int rc_st_list_owner(int64_t *slots, RcListStorage *ctx, int st, int fresh) {
#ifdef RC_ST_LIST_OWNERS
    (void)ctx;
    return rc_native_owner(slots, st, fresh);
#else
    (void)slots; (void)fresh;
    for (int k = 0; k < ctx->count; k++)
        if (ctx->indices[k] == st) return k;
    return -1;
#endif
}

static inline void rc_st_list_resize(int64_t *slots, int st, int64_t n) {
    slots[st+1] = n;
#ifdef RC_ST_LIST_OWNERS
    rc_native_publish(slots, st);
#endif
}

/* A non-preserving reservation constructs a fresh sequence. Only an
   overflowing vector gets its own buffer. */
static int64_t *rc_st_reserve(int64_t *slots, int st, int64_t need, int preserve) {
    RcListStorage *ctx = rc_st_storage(slots);
    if (!ctx || need < 0 || need > INT64_MAX / 8) return NULL;
    int k = rc_st_list_owner(slots, ctx, st, !preserve);
    if (k < 0) return NULL;
    int64_t *data = (int64_t *)(uintptr_t)slots[st];
    int64_t cap = ctx->capacity[k];
    if (need <= cap) return data;
    int64_t next = cap <= INT64_MAX / 16 && cap * 2 > need ? cap * 2 : need;
    int copy = preserve && !ctx->grown[k];
    int64_t *buf = (int64_t *)RC_ST_REALLOC(ctx->grown[k], (size_t)next * 8);
    if (!buf) return NULL;
    if (copy) memcpy(buf, data, (size_t)cap * 8);
    ctx->grown[k] = buf;
    ctx->capacity[k] = next;
    slots[st] = (int64_t)(uintptr_t)buf;
    return buf;
}

static int64_t rc_st_local_fill(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int st = (int)(a >> 3);
    int64_t n = slots[b >> 3], item = slots[d >> 3];
    if (n < 0) n = 0;
    int64_t *data = rc_st_reserve(slots, st, n, 0);
    if (!data) return -1;
    for (int64_t j = 0; j < n; j++) data[j] = item;
    slots[st+1] = n;
    return 0;
}

/* B is the start/stop slot pair and D is the step. The distance across
   zero and the magnitude of INT64_MIN need the full unsigned width. */
static int64_t rc_st_local_range(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int st = (int)(a >> 3);
    int64_t first = slots[b >> 3], stop = slots[(b >> 3) + 1], step = slots[d >> 3];
    if (!step) return -1;
    uint64_t count = 0;
    if (step > 0 && first < stop)
        count = 1 + ((uint64_t)stop - (uint64_t)first - 1) / (uint64_t)step;
    else if (step < 0 && first > stop)
        count = 1 + ((uint64_t)first - (uint64_t)stop - 1) / (0ULL - (uint64_t)step);
    if (count > INT64_MAX / 8) return -1;
    int64_t *data = rc_st_reserve(slots, st, (int64_t)count, 0);
    if (!data) return -1;
    uint64_t value = (uint64_t)first;
    for (uint64_t i = 0; i < count; ++i, value += (uint64_t)step) data[i] = (int64_t)value;
    slots[st+1] = (int64_t)count;
    return 0;
}

static inline int64_t rc_st_append_word(int64_t *slots, int64_t a, int64_t value) {
    int st = (int)(a >> 3);
    int64_t n = slots[st+1];
    if (n < 0 || n >= INT64_MAX / 8) return -1;
    int64_t *data = rc_st_reserve(slots, st, n+1, 1);
    if (!data) return -1;
    data[n] = value;
    rc_st_list_resize(slots, st, n+1);
    return 0;
}

static int64_t rc_st_local_append(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_append_word(slots, a, slots[b >> 3]);
}

/* These methods retain the allocation. Numeric items have no reference
   counts or finalizers, so a shorter length is sufficient to drop them. */
static int64_t *rc_st_list_data(int64_t *slots, int st) {
    RcListStorage *ctx = rc_st_storage(slots);
    if (!ctx) return NULL;
    int k = rc_st_list_owner(slots, ctx, st, 0);
    if (k < 0 || slots[st+1] < 0 || slots[st+1] > ctx->capacity[k]) return NULL;
    int64_t *data = ctx->grown[k] ? ctx->grown[k] : ctx->scratch + k * STENCIL_LOCAL_ARR_CAP;
    return (uintptr_t)data == (uintptr_t)slots[st] ? data : NULL;
}

static int64_t rc_st_local_pop(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int st = (int)(a >> 3);
    int64_t n = slots[st+1], i = slots[b >> 3];
    if (n <= 0 || i < -n || i >= n) return -1;
    if (i < 0) i += n;
    int64_t *data = rc_st_list_data(slots, st);
    if (!data) return -1;
    int64_t value = data[i];
    if (i < n - 1) memmove(data + i, data + i + 1, (size_t)(n - i - 1) * sizeof(*data));
    rc_st_list_resize(slots, st, n - 1);
    slots[d >> 3] = value;
    return 0;
}

static int64_t rc_st_local_clear(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b; (void)d;
    if (!rc_st_list_data(slots, (int)(a >> 3))) return -1;
    rc_st_list_resize(slots, (int)(a >> 3), 0);
    return 0;
}

static inline void rc_st_reverse_words(int64_t *data, int64_t n) {
    for (int64_t i = 0; i < n / 2; ++i) {
        int64_t value = data[i];
        data[i] = data[n - 1 - i];
        data[n - 1 - i] = value;
    }
}

static int64_t rc_st_local_reverse(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b; (void)d;
    int st = (int)(a >> 3);
    int64_t *data = rc_st_list_data(slots, st);
    if (!data) return -1;
    rc_st_reverse_words(data, slots[st+1]);
    return 0;
}

/* Repetition and snapshots share ownership, size and allocation checks.
   Both inputs must already be independent private storage descriptors. */
static int64_t rc_st_copy_words(int64_t *slots, int64_t a, int64_t b, int64_t copies) {
    int src = (int)(b >> 3), dst = (int)(a >> 3);
    int64_t *source = rc_st_list_data(slots, src);
    int64_t *target = rc_st_list_data(slots, dst);
    if (!source || !target || source == target) return -1;
    int64_t n = slots[src+1];
    if (copies < 0) copies = 0;
    if (n && copies > INT64_MAX / 8 / n) return -1;
    int64_t count = n * copies;
    int64_t *data = rc_st_reserve(slots, dst, count, 0);
    if (!data) return -1;
    if (count) {
        memcpy(data, source, (size_t)n * sizeof(*data));
        for (int64_t used = n; used < count; used *= 2) {
            int64_t block = used < count - used ? used : count - used;
            memcpy(data + used, data, (size_t)block * sizeof(*data));
        }
    }
    slots[dst+1] = count;
    return 0;
}

static int64_t rc_st_local_copy(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)d;
    return rc_st_copy_words(slots, a, b, 1);
}

/* Only owned numeric buffers enter these operations. A decline discards
   private storage and the interpreter evaluates the original function. */
static int64_t rc_st_local_insert(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int st = (int)(a >> 3);
    if (!rc_st_list_data(slots, st)) return -1;
    int64_t n = slots[st+1], i = slots[b >> 3], value = slots[d >> 3];
    if (n >= INT64_MAX / 8) return -1;
    if (i < 0) i = i < -n ? 0 : n + i;
    if (i > n) i = n;
    int64_t *data = rc_st_reserve(slots, st, n + 1, 1);
    if (!data) return -1;
    if (i < n) memmove(data + i + 1, data + i, (size_t)(n - i) * sizeof(*data));
    data[i] = value;
    rc_st_list_resize(slots, st, n + 1);
    return 0;
}

/* xs[:stop] = xs[start::-1]. Clip each bound independently. The result
   is the reversed original prefix followed by the original tail. */
static int64_t rc_st_local_reverse_prefix(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int st = (int)(a >> 3);
    int64_t *data = rc_st_list_data(slots, st);
    if (!data) return -1;
    int64_t n = slots[st+1], start = slots[b >> 3], stop = slots[d >> 3];
    if (start < 0) start = start < -n ? -1 : n + start;
    if (start >= n) start = n - 1;
    if (stop < 0) stop = stop < -n ? 0 : n + stop;
    if (stop > n) stop = n;
    int64_t prefix = start + 1;
    if (prefix != stop) {
        int64_t tail = n - stop;
        if (prefix > INT64_MAX / 8 - tail) return -1;
        int64_t size = prefix + tail;
        if (size > n) {
            data = rc_st_reserve(slots, st, size, 1);
            if (!data) return -1;
        }
        /* The tail may overlap its destination, but the destination is
           disjoint from [0, prefix). No allocation can fail after this. */
        if (tail) memmove(data + prefix, data + stop, (size_t)tail * sizeof(*data));
        rc_st_list_resize(slots, st, size);
    }
    rc_st_reverse_words(data, prefix);
    return 0;
}
