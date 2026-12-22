/* Private sign-magnitude integers for closed native frames on MSVC x64.
   Every address belongs to one invocation. Recipes carry only slot offsets.
   An unrepresentable operation retries the original Python program. */
#include <intrin.h>

#define RC_WIDE_WORDS 2048
typedef struct {
    unsigned n;
    int negative;
    uint64_t digits[RC_WIDE_WORDS + 1];  /* spare carry for quotient verification */
} RcWide;

typedef struct RcWideState {
    RcWide *values[STENCIL_MAX_SLOTS];
    RcWide product;
    unsigned remaining;
} RcWideState;

static void rc_wide_free(RcWideState *state) {
    if (!state) return;
    for (unsigned i = 0; i < STENCIL_MAX_SLOTS; ++i) free(state->values[i]);
    free(state);
}

static void rc_wide_set(RcWide *v, uint64_t magnitude, int negative) {
    v->digits[0] = magnitude;
    v->n = magnitude != 0;
    v->negative = magnitude && negative;
}

static void rc_wide_copy(RcWide *out, const RcWide *x) {
    if (out == x) return;
    out->n = x->n;
    out->negative = x->negative;
    memcpy(out->digits, x->digits, x->n * sizeof(uint64_t));
}

static int rc_wide_cmp_abs(const RcWide *x, const RcWide *y) {
    if (x->n != y->n) return x->n > y->n ? 1 : -1;
    for (unsigned i = x->n; i; --i)
        if (x->digits[i-1] != y->digits[i-1])
            return x->digits[i-1] > y->digits[i-1] ? 1 : -1;
    return 0;
}

static void rc_wide_add(RcWide *out, const RcWide *x, const RcWide *y, int subtract) {
    int sx = x->negative, sy = y->negative ^ subtract;
    if (x->n < y->n || (sx != sy && rc_wide_cmp_abs(x, y) < 0)) {
        const RcWide *swap = x; x = y; y = swap;
        int sign = sx; sx = sy; sy = sign;
    }
    unsigned i = 0, n = x->n;
    unsigned char carry = 0;
    if (sx == sy) {
        for (; i < y->n; ++i)
            carry = _addcarry_u64(carry, x->digits[i], y->digits[i], &out->digits[i]);
        for (; i < n && carry; ++i)
            carry = _addcarry_u64(carry, x->digits[i], 0, &out->digits[i]);
    } else {
        for (; i < y->n; ++i)
            carry = _subborrow_u64(carry, x->digits[i], y->digits[i], &out->digits[i]);
        for (; i < n && carry; ++i)
            carry = _subborrow_u64(carry, x->digits[i], 0, &out->digits[i]);
    }
    if (i < n) memcpy(out->digits+i, x->digits+i, (n-i)*sizeof(uint64_t));
    if (carry) out->digits[n++] = 1;
    while (n && !out->digits[n-1]) --n;
    out->n = n;
    out->negative = n && sx;
}

static void rc_wide_scale(RcWide *out, const RcWide *x, uint64_t word, int negative) {
    if (!word || !x->n) {
        rc_wide_set(out, 0, 0);
        return;
    }
    if (word == 1) {
        rc_wide_copy(out, x);
        out->negative = negative;
        return;
    }
    uint64_t carry = 0;
    for (unsigned i = 0; i < x->n; ++i) {
        uint64_t hi, lo = _umul128(x->digits[i], word, &hi);
        carry = hi + _addcarry_u64(0, lo, carry, &out->digits[i]);
    }
    out->n = x->n;
    if (carry) out->digits[out->n++] = carry;
    out->negative = negative;
}

/* A one-word quotient can still have two very large inputs. Estimate from
   normalized high words, then verify against the full magnitude. Never
   expose an approximate quotient. A nonzero negative remainder rounds down. */
static int rc_wide_floor(RcWide *out, const RcWide *x, const RcWide *y, RcWide *scratch) {
    if (!y->n || x->n > y->n + 1) return 0;
    int negative = x->n && x->negative != y->negative;
    int cmp = rc_wide_cmp_abs(x, y);
    if (cmp <= 0) {
        rc_wide_set(out, cmp == 0 || negative, negative);
        return 1;
    }
    unsigned top = y->n - 1;
    uint64_t high = x->n > y->n ? x->digits[top+1] : 0;
    uint64_t low = x->digits[top], divisor = y->digits[top];
    unsigned long bit;
    _BitScanReverse64(&bit, divisor);
    unsigned shift = 63 - bit;
    if (shift) {
        if (high >> (64 - shift)) return 0;
        high = (high << shift) | (low >> (64 - shift));
        low <<= shift;
        divisor <<= shift;
        if (top) {
            low |= x->digits[top-1] >> (64 - shift);
            divisor |= y->digits[top-1] >> (64 - shift);
        }
    }
    if (high > divisor) return 0;
    uint64_t rem, q = high == divisor ? UINT64_MAX : _udiv128(high, low, divisor, &rem);
    /* Dropping low divisor digits can only increase the estimate. At the
       saturated endpoint verify that the actual quotient fits as well. */
    if (high == divisor) {
        if (x->n != y->n + 1) return 0;
        for (unsigned i = y->n; i; --i) {
            if (x->digits[i] < y->digits[i-1]) break;
            if (x->digits[i] > y->digits[i-1] || i == 1) return 0;
        }
    }
    for (int attempt = 0; attempt < 3; ++attempt) {
        rc_wide_scale(scratch, y, q, 0);
        int order = rc_wide_cmp_abs(x, scratch);
        if (order >= 0) {
            if (negative && order && q == UINT64_MAX) return 0;
            rc_wide_set(out, q + (negative && order), negative);
            return 1;
        }
        if (!q) return 0;
        --q;
    }
    return 0;
}

enum { RC_W_FROM = 320, RC_W_COPY, RC_W_ADD, RC_W_SUB, RC_W_MUL, RC_W_FLOOR,
       RC_W_COMPARE, RC_W_NARROW };

static int64_t rc_wide_op(int64_t *slots, int64_t a, int64_t b, int64_t d, int op) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    if (!ctx->wide) {
        ctx->wide = calloc(1, sizeof(RcWideState));
        if (!ctx->wide) return -1;
        ctx->wide->remaining = 2000000;
    }
    RcWideState *state = ctx->wide;
    if (!state->remaining) return -1;
    --state->remaining;
    unsigned ai = (unsigned)(a / 8), bi = (unsigned)(b / 8), di = (unsigned)(d / 8);
    if (ai >= ctx->count || bi >= ctx->count || di >= ctx->count) return -1;
    RcWide *x = state->values[ai], *y = state->values[bi];
    if (op != RC_W_FROM && !x) return -1;
    if (op >= RC_W_ADD && op <= RC_W_COMPARE && !y) return -1;
    if (op == RC_W_COMPARE) {
        int order = x->negative != y->negative ? 1 : rc_wide_cmp_abs(x, y);
        slots[di] = x->negative ? -order : order;
        return 0;
    }
    if (op == RC_W_NARROW) {
        if (x->n > 1) return -1;
        uint64_t v = x->n ? x->digits[0] : 0;
        if (v > (uint64_t)INT64_MAX + x->negative) return -1;
        slots[di] = v > INT64_MAX ? INT64_MIN : x->negative ? -(int64_t)v : (int64_t)v;
        return 0;
    }
    RcWide *out = state->values[di];
    if (!out) {
        out = state->values[di] = malloc(sizeof(RcWide));
        if (!out) return -1;
    }
    if (op >= RC_W_ADD && (out == x || out == y)) return -1;
    switch (op) {
        case RC_W_FROM: {
            int64_t value = slots[ai];
            rc_wide_set(out, value < 0 ? 0 - (uint64_t)value : (uint64_t)value, value < 0);
            break;
        }
        case RC_W_COPY: rc_wide_copy(out, x); break;
        case RC_W_ADD: case RC_W_SUB: rc_wide_add(out, x, y, op == RC_W_SUB); break;
        case RC_W_MUL:
            if (y->n > 1) { RcWide *swap = x; x = y; y = swap; }
            if (y->n > 1) return -1;
            rc_wide_scale(out, x, y->n ? y->digits[0] : 0, x->negative != y->negative);
            break;
        case RC_W_FLOOR: if (!rc_wide_floor(out, x, y, &state->product)) return -1; break;
        default: return -1;
    }
    return out->n > RC_WIDE_WORDS ? -1 : 0;
}

#define RC_WIDE_HELPER(name) \
static int64_t rc_w_##name(int64_t *s, int64_t a, int64_t b, int64_t d) { \
    return rc_wide_op(s, a, b, d, RC_W_##name); \
}
RC_WIDE_HELPER(FROM)
RC_WIDE_HELPER(COPY)
RC_WIDE_HELPER(ADD)
RC_WIDE_HELPER(SUB)
RC_WIDE_HELPER(MUL)
RC_WIDE_HELPER(FLOOR)
RC_WIDE_HELPER(COMPARE)
RC_WIDE_HELPER(NARROW)
#undef RC_WIDE_HELPER

static const StencilHelperFn rc_wide_helpers[] = {
    rc_w_FROM, rc_w_COPY, rc_w_ADD, rc_w_SUB, rc_w_MUL, rc_w_FLOOR, rc_w_COMPARE, rc_w_NARROW
};
static int rc_is_wide(uint64_t id) {
    return id >= RC_W_FROM && id - RC_W_FROM < _countof(rc_wide_helpers);
}
