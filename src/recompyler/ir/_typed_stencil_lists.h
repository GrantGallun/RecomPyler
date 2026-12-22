/* The small initial allocation is shared by all local arrays. Only an
   overflowing vector gets its own buffer. References use the same slot
   pair so growth never leaves a stale pointer in an alias. */
static int64_t *rc_st_reserve(int64_t *slots, int st, int64_t need, int preserve) {
    RcListStorage *ctx = rc_st_storage(slots);
    if (!ctx || need < 0 || need > INT64_MAX / 8) return NULL;
    for (int k = 0; k < ctx->count; k++) {
        if (ctx->indices[k] != st) continue;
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
    return NULL;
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
    slots[st+1] = n+1;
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
    for (int k = 0; k < ctx->count; ++k) {
        if (ctx->indices[k] != st) continue;
        if (slots[st+1] < 0 || slots[st+1] > ctx->capacity[k]) return NULL;
        int64_t *data = ctx->grown[k] ? ctx->grown[k] : ctx->scratch + k * STENCIL_LOCAL_ARR_CAP;
        return (uintptr_t)data == (uintptr_t)slots[st] ? data : NULL;
    }
    return NULL;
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
    slots[st+1] = n - 1;
    slots[d >> 3] = value;
    return 0;
}

static int64_t rc_st_local_clear(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b; (void)d;
    if (!rc_st_list_data(slots, (int)(a >> 3))) return -1;
    slots[(a >> 3) + 1] = 0;
    return 0;
}

static int64_t rc_st_local_reverse(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b; (void)d;
    int st = (int)(a >> 3);
    int64_t n = slots[st+1];
    int64_t *data = rc_st_list_data(slots, st);
    if (!data) return -1;
    for (int64_t i = 0; i < n / 2; ++i) {
        int64_t value = data[i];
        data[i] = data[n - 1 - i];
        data[n - 1 - i] = value;
    }
    return 0;
}

#ifdef RC_ST_HOSTED_SLICES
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
    slots[st+1] = n + 1;
    return 0;
}

static int64_t rc_st_local_copy(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)d;
    int src = (int)(b >> 3), dst = (int)(a >> 3);
    int64_t *source = rc_st_list_data(slots, src);
    if (src == dst || !source || !rc_st_list_data(slots, dst)) return -1;
    int64_t n = slots[src+1];
    int64_t *data = rc_st_reserve(slots, dst, n, 0);
    if (!data) return -1;
    memcpy(data, source, (size_t)n * sizeof(*data));
    slots[dst+1] = n;
    return 0;
}

/* xs[:stop] = xs[start::-1]. Python clips each bound independently.
   Only equal lengths permit in-place reversal. */
static int64_t rc_st_local_reverse_prefix(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int st = (int)(a >> 3);
    int64_t *data = rc_st_list_data(slots, st);
    if (!data) return -1;
    int64_t n = slots[st+1], start = slots[b >> 3], stop = slots[d >> 3];
    if (start < 0) start = start < -n ? -1 : n + start;
    if (start >= n) start = n - 1;
    if (stop < 0) stop = stop < -n ? 0 : n + stop;
    if (stop > n) stop = n;
    if (start + 1 != stop) return -1;
    for (int64_t i = 0; i < stop / 2; ++i) {
        int64_t value = data[i];
        data[i] = data[start - i];
        data[start - i] = value;
    }
    return 0;
}
#endif
