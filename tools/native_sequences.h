#include <intrin.h>

/* Private variable-length integer columns. Handles are one-based indices.
   No process addresses occur in a program or survive an invocation. */
typedef struct {
    int64_t *items;
    size_t size, capacity;
} RcSeq;

typedef struct {
    RcSeq *rows;
    size_t used, capacity;
} RcSeqPool;

typedef struct RcSequences {
    RcSeqPool vectors, strings;
    size_t words;
    unsigned fuel;
} RcSequences;

static RcSequences *rc_sequences(RcNativeCtx *ctx) {
    if (!ctx->sequences) {
        ctx->sequences = calloc(1, sizeof(RcSequences));
        if (ctx->sequences) ctx->sequences->fuel = 100000000;
    }
    return ctx->sequences;
}

static void rc_seq_free(RcSequences *pool) {
    if (!pool) return;
    RcSeqPool *tables[] = { &pool->vectors, &pool->strings };
    for (int k = 0; k < 2; ++k) {
        RcSeqPool *t = tables[k];
        for (size_t i = 0; i < t->capacity; ++i) free(t->rows[i].items);
        free(t->rows);
    }
    free(pool);
}

static RcSeq *rc_seq_at(RcSeqPool *pool, int64_t handle) {
    return handle > 0 && (uint64_t)handle <= pool->used ? pool->rows + (handle - 1) : NULL;
}

enum { RC_SEQ_MAX_ITEMS = 1u << 20 };

static int rc_seq_space(RcSequences *pool, RcSeq *v, size_t want) {
    if (want > RC_SEQ_MAX_ITEMS) return 0;
    if (v->capacity >= want) return 1;
    size_t cap = v->capacity ? v->capacity : 4;
    while (cap < want) cap *= 2;
    if (pool->words + cap - v->capacity > (1u << 22)) return 0;
    int64_t *items = realloc(v->items, cap * sizeof(int64_t));
    if (!items) return 0;
    pool->words += cap - v->capacity;
    v->items = items;
    v->capacity = cap;
    return 1;
}

static RcSeq *rc_seq_create(RcSeqPool *pool, int64_t *slot) {
    if (pool->used == pool->capacity) {
        if (pool->capacity >= (1u << 17)) return NULL;
        size_t cap = pool->capacity ? pool->capacity * 2 : 64;
        RcSeq *rows = realloc(pool->rows, cap * sizeof(RcSeq));
        if (!rows) return NULL;
        memset(rows + pool->capacity, 0, (cap - pool->capacity) * sizeof(RcSeq));
        pool->rows = rows;
        pool->capacity = cap;
    }
    RcSeq *v = pool->rows + pool->used++;
    *slot = (int64_t)pool->used;
    v->size = 0;
    return v;
}

static int rc_seq_append(RcSequences *pool, RcSeq *v, int64_t value) {
    if (!rc_seq_space(pool, v, v->size + 1)) return 0;
    v->items[v->size++] = value;
    return 1;
}

/* For list(set(xs)) the actual iteration order is observable. Mirror
   CPython 3.14's clean integer table, including the first resize and
   negative hash remapping. No deletes, hash callbacks or dummy cells. */
static int rc_seq_place(int64_t *table, size_t mask, int64_t key) {
    int64_t hash = key % INT64_C(2305843009213693951);
    size_t perturb = (size_t)(hash == -1 ? -2 : hash);
    size_t index = perturb & mask;
    for (;;) {
        size_t stop = index + 9 <= mask ? index + 9 : index;
        for (size_t i = index; i <= stop; ++i) {
            if (table[i] == key) return 0;
            if (table[i] == INT64_MIN) {
                table[i] = key;
                return 1;
            }
        }
        perturb >>= 5;
        index = (index * 5 + 1 + perturb) & mask;
    }
}

static int rc_seq_rehash(RcSequences *pool, RcSeq *v, RcSeq *out) {
    if (v->size > 16) return 0;
    int64_t table[32], old[8];
    size_t mask = 7, n = 0;
    for (int i = 0; i < 32; ++i) table[i] = INT64_MIN;
    for (size_t i = 0; i < v->size; ++i) {
        int64_t key = v->items[i];
        if (key == INT64_MIN) return 0;
        if (!rc_seq_place(table, mask, key)) continue;
        if (++n * 5 >= mask * 3) {
            if (mask != 7) return 0;
            memcpy(old, table, sizeof(old));
            mask = 31;
            for (int j = 0; j < 8; ++j) table[j] = INT64_MIN;
            for (int j = 0; j < 8; ++j)
                if (old[j] != INT64_MIN) rc_seq_place(table, mask, old[j]);
        }
    }
    for (size_t i = 0; i <= mask; ++i)
        if (table[i] != INT64_MIN && !rc_seq_append(pool, out, table[i])) return 0;
    return 1;
}

static int rc_seq_compare(const RcSeq *a, const RcSeq *b) {
    for (size_t i = 0; i < a->size && i < b->size; ++i)
        if (a->items[i] != b->items[i]) return a->items[i] < b->items[i] ? -1 : 1;
    return (a->size > b->size) - (a->size < b->size);
}

#define RC_SEQUENCE(name) \
    static int64_t rc_seq_##name(int64_t *slots, int64_t sa, int64_t sb, int64_t sd) { \
        RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX]; \
        RcSequences *pool = rc_sequences(ctx); \
        int64_t a = slots[sa >> 3], b = slots[sb >> 3], *d = slots + (sd >> 3); \
        if (!pool || !pool->fuel) return -1; \
        --pool->fuel;
#define RC_COLUMN(var, id) \
    RcSeq *var = rc_seq_at(&pool->vectors, id); \
    if (!var) return -1;
#define RC_TEXT(var, id) \
    RcSeq *var = rc_seq_at(&pool->strings, id); \
    if (!var) return -1;

RC_SEQUENCE(new)
    return rc_seq_create(&pool->vectors, d) ? 0 : -1;
}
RC_SEQUENCE(length)
    RC_COLUMN(v, a)
    *d = (int64_t)v->size;
    return 0;
}
RC_SEQUENCE(push)
    RC_COLUMN(v, a)
    return rc_seq_append(pool, v, b) ? 0 : -1;
}
RC_SEQUENCE(get)
    RC_COLUMN(v, a)
    if (b < 0) b += (int64_t)v->size;
    if ((uint64_t)b >= v->size) return -1;
    *d = v->items[b];
    return 0;
}
RC_SEQUENCE(set)
    RC_COLUMN(v, a)
    if (b < 0) b += (int64_t)v->size;
    if ((uint64_t)b >= v->size) return -1;
    v->items[b] = *d;
    return 0;
}
RC_SEQUENCE(prefix)
    RcSeq *out = rc_seq_create(&pool->vectors, d);
    RC_COLUMN(v, a)
    if (!out) return -1;
    if (b < 0) b += (int64_t)v->size;
    size_t n = b < 0 ? 0 : (uint64_t)b < v->size ? (size_t)b : v->size;
    if (!rc_seq_space(pool, out, n)) return -1;
    if (n) memcpy(out->items, v->items, n * sizeof(int64_t));
    out->size = n;
    return 0;
}
RC_SEQUENCE(remove)
    RC_COLUMN(v, a)
    for (size_t i = 0; i < v->size; ++i) {
        if (v->items[i] != b) continue;
        --v->size;
        memmove(v->items + i, v->items + i + 1, (v->size - i) * sizeof(int64_t));
        return 0;
    }
    return -1;
}
RC_SEQUENCE(fill)
    RcSeq *out = rc_seq_create(&pool->vectors, d);
    if (!out || b > (1 << 20)) return -1;
    if (b <= 0) return 0;
    if (!rc_seq_space(pool, out, (size_t)b)) return -1;
    for (int64_t i = 0; i < b; ++i) out->items[i] = a;
    out->size = (size_t)b;
    return 0;
}
RC_SEQUENCE(equal)
    RC_COLUMN(x, a)
    RC_COLUMN(y, b)
    *d = rc_seq_compare(x, y) == 0;
    return 0;
}
RC_SEQUENCE(lookup)
    RC_COLUMN(v, a)
    if (v->size & 1) return -1;
    for (size_t i = v->size; i > 0; i -= 2)
        if (v->items[i - 2] == b) {
            *d = v->items[i - 1];
            return 0;
        }
    return -1;
}
RC_SEQUENCE(contains)
    RC_COLUMN(v, a)
    if (v->size & 1) return -1;
    *d = 0;
    for (size_t i = v->size; i > 0; i -= 2)
        if (v->items[i - 2] == b) {
            *d = 1;
            break;
        }
    return 0;
}
RC_SEQUENCE(unique)
    RcSeq *out = rc_seq_create(&pool->vectors, d);
    RC_COLUMN(v, a)
    return out && rc_seq_rehash(pool, v, out) ? 0 : -1;
}
RC_SEQUENCE(mask)
    RC_COLUMN(v, a)
    uint64_t mask = 0;
    for (size_t i = 0; i < v->size; ++i) {
        if ((uint64_t)v->items[i] >= 63) return -1;
        mask |= UINT64_C(1) << v->items[i];
    }
    *d = (int64_t)mask;
    return 0;
}
RC_SEQUENCE(count)
    if (a < 0) return -1;
    int64_t n = 0;
    for (; a; a &= a - 1) ++n;
    *d = n;
    return 0;
}
RC_SEQUENCE(minimum)
    unsigned long i;
    if (a <= 0 || !_BitScanForward64(&i, (uint64_t)a)) return -1;
    *d = i;
    return 0;
}
RC_SEQUENCE(scatter)
    RC_COLUMN(v, a)
    if (b < 0) return -1;
    for (; b; b &= b - 1) {
        unsigned long i;
        _BitScanForward64(&i, (uint64_t)b);
        if (i >= v->size) return -1;
        v->items[i] = *d;
    }
    return 0;
}

/* Strings contain decimal digits only. Builders are private until complete.
   Their handles are independent of the recursive list allocation mark. */
RC_SEQUENCE(chunk)
    RcSeq *text = a ? rc_seq_at(&pool->strings, a) : rc_seq_create(&pool->strings, d);
    if (!text) return -1;
    if (a) *d = a;
    for (uint64_t x = (uint64_t)b; x; x >>= 8) {
        int ch = x & 255;
        if (ch < '0' || ch > '9' || !rc_seq_append(pool, text, ch)) return -1;
    }
    return 0;
}
RC_SEQUENCE(join)
    RC_COLUMN(v, a)
    RcSeq *text = rc_seq_create(&pool->strings, d);
    if (!text || !rc_seq_space(pool, text, v->size)) return -1;
    for (size_t i = 0; i < v->size; ++i) {
        if ((uint64_t)v->items[i] > 9) return -1;
        text->items[i] = '0' + v->items[i];
    }
    text->size = v->size;
    return 0;
}
RC_SEQUENCE(reverse)
    RcSeq *out = rc_seq_create(&pool->strings, d);
    RC_TEXT(text, a)
    if (!out || !rc_seq_space(pool, out, text->size)) return -1;
    for (size_t i = 0; i < text->size; ++i)
        out->items[i] = text->items[text->size - i - 1];
    out->size = text->size;
    return 0;
}
RC_SEQUENCE(bisect)
    RC_COLUMN(v, a)
    RC_TEXT(text, b)
    size_t lo = 0, hi = v->size;
    while (lo < hi) {
        size_t mid = lo + (hi - lo) / 2;
        RC_TEXT(other, v->items[mid])
        if (rc_seq_compare(text, other) < 0) hi = mid;
        else lo = mid + 1;
    }
    *d = (int64_t)lo;
    return 0;
}
RC_SEQUENCE(insert)
    RC_COLUMN(v, a)
    if (b < 0) b += (int64_t)v->size;
    size_t n = b < 0 ? 0 : (uint64_t)b < v->size ? (size_t)b : v->size;
    if (!rc_seq_space(pool, v, v->size + 1)) return -1;
    memmove(v->items + n + 1, v->items + n, (v->size - n) * sizeof(int64_t));
    v->items[n] = *d;
    ++v->size;
    return 0;
}
RC_SEQUENCE(strings_equal)
    RC_COLUMN(x, a)
    RC_COLUMN(y, b)
    *d = 0;
    if (x->size != y->size) return 0;
    for (size_t i = 0; i < x->size; ++i) {
        RC_TEXT(left, x->items[i])
        RC_TEXT(right, y->items[i])
        if (rc_seq_compare(left, right)) return 0;
    }
    *d = 1;
    return 0;
}
RC_SEQUENCE(range)
    RcSeq *out = rc_seq_create(&pool->vectors, d);
    if (!out || a > (1 << 20)) return -1;
    if (a <= 0) return 0;
    if (!rc_seq_space(pool, out, (size_t)a)) return -1;
    for (int64_t i = 0; i < a; ++i) out->items[i] = i;
    out->size = (size_t)a;
    return 0;
}
RC_SEQUENCE(tick)
    return 0;
}
RC_SEQUENCE(exact)
    if (a <= -INT64_C(9007199254740992) || a >= INT64_C(9007199254740992)) return -1;
    *d = a;
    return 0;
}
#undef RC_TEXT
#undef RC_COLUMN
#undef RC_SEQUENCE

/* Ordered as in _native_sequences.py. */
enum { RC_FRAME = 400, RC_SEQUENCE_FIRST = 420, RC_SEQUENCE_TICK = 443 };
static const StencilHelperFn rc_sequence_helpers[] = {
    rc_seq_new, rc_seq_length, rc_seq_push, rc_seq_get, rc_seq_set, rc_seq_prefix,
    rc_seq_remove, rc_seq_fill, rc_seq_equal, rc_seq_lookup, rc_seq_contains,
    rc_seq_unique, rc_seq_mask, rc_seq_count, rc_seq_minimum, rc_seq_scatter,
    rc_seq_chunk, rc_seq_join, rc_seq_reverse, rc_seq_bisect, rc_seq_insert,
    rc_seq_strings_equal, rc_seq_range, rc_seq_tick, rc_seq_exact
};

static int rc_is_sequence(uint64_t op) {
    return op >= RC_SEQUENCE_FIRST && op - RC_SEQUENCE_FIRST < _countof(rc_sequence_helpers);
}

static int rc_is_frame(uint64_t op) {
    return op >= RC_FRAME && op < RC_FRAME + 12;
}
