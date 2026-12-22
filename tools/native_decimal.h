/* Private decimal values use the same checked slot indices as scalar stencils.
   No object pointers in user slots, shared images or serialized recipes. */
#include <mpdecimal64vc.h>

typedef struct RcDecimals {
    mpd_context_t context;
    mpd_t *values[STENCIL_MAX_SLOTS];
    unsigned remaining;
} RcDecimals;

static void rc_decimal_free(RcDecimals *state) {
    if (!state) return;
    for (unsigned i = 0; i < STENCIL_MAX_SLOTS; ++i)
        if (state->values[i]) mpd_del(state->values[i]);
    free(state);
}

static int64_t rc_decimal_context(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    int64_t precision = slots[a / 8], rounding = slots[b / 8];
    if (precision < 1 || precision > 256 || rounding < 0 || rounding > MPD_ROUND_05UP)
        return -1;
    if (!ctx->decimals) {
        ctx->decimals = calloc(1, sizeof(RcDecimals));
        if (!ctx->decimals) return -1;
        ctx->decimals->remaining = 1000000;
    }
    mpd_context_t *c = &ctx->decimals->context;
    mpd_defaultcontext(c);
    c->prec = precision;
    c->round = (int)rounding;
    c->emax = 999999;
    c->emin = -999999;
    return 0;
}

static int64_t rc_decimal_op(int64_t *slots, int64_t a, int64_t b, int64_t d, unsigned op) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    RcDecimals *state = ctx->decimals;
    if (!state || !state->remaining) return -1;
    --state->remaining;
    mpd_t *x = state->values[a / 8], *y = state->values[b / 8];
    if ((op != 310 && !x) || (op >= 312 && !y)) return -1;
    uint32_t status = 0;
    if (op == 312) {
        slots[d / 8] = mpd_qcmp(x, y, &status);
        return status ? -1 : 0;
    }
    mpd_t *out = state->values[d / 8];
    if (!out) {
        out = state->values[d / 8] = mpd_qnew();
        if (!out) return -1;
    }
    switch (op) {
        case 310: mpd_qset_i64_exact(out, slots[a / 8], &status); break;
        case 311: if (out != x && !mpd_qcopy(out, x, &status)) return -1; break;
        case 313: mpd_qadd(out, x, y, &state->context, &status); break;
        case 314: mpd_qsub(out, x, y, &state->context, &status); break;
        case 315: mpd_qmul(out, x, y, &state->context, &status); break;
        case 316: mpd_qdiv(out, x, y, &state->context, &status); break;
        default: return -1;
    }
    /* No read of sticky flags is admitted. Retry all exceptional conditions
       in Python before any output is committed, including non-trapping ones. */
    return status & ~(MPD_Inexact | MPD_Rounded) ? -1 : 0;
}

#define RC_DECIMAL_OP(id) \
static int64_t rc_decimal_##id(int64_t *slots, int64_t a, int64_t b, int64_t d) { \
    return rc_decimal_op(slots, a, b, d, id); \
}
RC_DECIMAL_OP(310)
RC_DECIMAL_OP(311)
RC_DECIMAL_OP(312)
RC_DECIMAL_OP(313)
RC_DECIMAL_OP(314)
RC_DECIMAL_OP(315)
RC_DECIMAL_OP(316)
#undef RC_DECIMAL_OP

static int64_t (*const rc_decimal_helpers[])(int64_t *, int64_t, int64_t, int64_t) = {
    rc_decimal_context, rc_decimal_310, rc_decimal_311, rc_decimal_312,
    rc_decimal_313, rc_decimal_314, rc_decimal_315, rc_decimal_316
};
static int rc_is_decimal(uint64_t id) {
    return id >= 309 && id - 309 < _countof(rc_decimal_helpers);
}
