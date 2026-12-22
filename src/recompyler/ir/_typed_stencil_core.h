/* Shared by the CPython adapter and the interpreter-free portable entry.
   Callers supply the poll mask, helper addresses and allocator. */
#pragma once
#include <math.h>
#include "_typed_stencil_fusion.h"

#define STENCIL_MAX_SLOTS      128
#define STENCIL_MAX_ARGS       16
#define STENCIL_MAX_INSTS      4096
#define STENCIL_MAX_LOCAL_ARRS 8
#define STENCIL_LOCAL_ARR_CAP  1024
#define ST_SLOT_EXEC_CTX       131
enum {
    ST_HELPER_INT_POW = 59,
    ST_HELPER_LOCAL_FILL = 81, ST_HELPER_LOCAL_APPEND = 82, ST_HELPER_LOCAL_RANGE = 84,
    ST_HELPER_LOCAL_POP = 85, ST_HELPER_LOCAL_CLEAR = 86, ST_HELPER_LOCAL_REVERSE = 87,
    ST_HELPER_LOCAL_INSERT = 92, ST_HELPER_LOCAL_COPY = 93, ST_HELPER_LOCAL_REVERSE_PREFIX = 94
};
typedef int64_t (*StencilHelperFn)(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d);
typedef int64_t (*StencilTrampolineFn)(void *entry_pc, int64_t *slots, uintptr_t *breaker);

enum {
    ST_MATH_EXP = 0,
    ST_MATH_SIN = 1,
    ST_MATH_COS = 2,
    ST_MATH_LOG = 3,
    ST_MATH_COUNT = 4,
};

static inline int rc_st_mul_i64_checked(int64_t a, int64_t b, int64_t *out) {
    if (a == 0 || b == 0) { *out = 0; return 1; }
    if (a == INT64_MIN || b == INT64_MIN) {
        if (a == 1) { *out = b; return 1; }
        if (b == 1) { *out = a; return 1; }
        return 0;
    }
    uint64_t ua = (a < 0) ? (uint64_t)(-a) : (uint64_t)a;
    uint64_t ub = (b < 0) ? (uint64_t)(-b) : (uint64_t)b;
    int neg = (a < 0) != (b < 0);
    uint64_t lim = neg ? ((uint64_t)INT64_MAX + 1ULL) : (uint64_t)INT64_MAX;
    if (ua > lim / ub) return 0;
    uint64_t prod = ua * ub;
    *out = neg ? (prod == ((uint64_t)INT64_MAX + 1ULL) ? INT64_MIN : -(int64_t)prod) : (int64_t)prod;
    return 1;
}

static int64_t rc_st_int_pow(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int64_t base = slots[off_a >> 3];
    int64_t exp = slots[off_b >> 3];
    if (exp < 0) return -1;
    if (exp == 0) { slots[off_d >> 3] = 1; return 0; }
    if (base == 0) { slots[off_d >> 3] = 0; return 0; }
    if (base == 1) { slots[off_d >> 3] = 1; return 0; }
    if (base == -1) { slots[off_d >> 3] = (exp & 1) ? -1 : 1; return 0; }
    if (exp > 63) return -1;
    int64_t res = 1;
    int64_t b = base;
    uint64_t e = (uint64_t)exp;
    while (e > 0) {
        if (e & 1ULL) {
            if (!rc_st_mul_i64_checked(res, b, &res)) return -1;
        }
        e >>= 1;
        if (e > 0) {
            if (!rc_st_mul_i64_checked(b, b, &b)) return -1;
        }
    }
    slots[off_d >> 3] = res;
    return 0;
}

static double rc_st_exp(double x) { return exp(x); }
static double rc_st_sin(double x) { return sin(x); }
static double rc_st_cos(double x) { return cos(x); }
static double rc_st_log(double x) { return log(x); }

typedef double (*StencilMathFn1)(double);
static const StencilMathFn1 STENCIL_MATH_FNS[ST_MATH_COUNT] = {
    rc_st_exp, rc_st_sin, rc_st_cos, rc_st_log,
};

static int stencil_is_terminator(int st_id) {
    return st_id == ST_RET_I64 || st_id == ST_RET_F64 ||
           st_id == ST_RET_NONE || st_id == ST_RET_I64_PAIR ||
           st_id == ST_RET_BOOL || st_id == ST_RET_PYOBJ || st_id == ST_RET_ARG ||
           st_id == ST_DEOPT || st_id == ST_JMP;
}

static int rc_st_operands_ok(const StencilDesc *desc, int max_off, int n_insts,
                             int off_a, int off_b, int off_d, uint64_t imm64, int target) {
    return !((desc->off_a[0] >= 0 && (off_a < 0 || off_a > max_off || (off_a & 7))) ||
            (desc->off_a8[0] >= 0 && (off_a < 0 || off_a > max_off - 8 || (off_a & 7))) ||
            (desc->off_b[0] >= 0 && (off_b < 0 || off_b > max_off || (off_b & 7))) ||
            (desc->off_c >= 0 && ((uint32_t)imm64 > (uint32_t)max_off || (imm64 & 7))) ||
            (desc->off_mask >= 0 && ((imm64 >> 32) > (uint32_t)max_off || ((imm64 >> 32) & 7))) ||
            (desc->off_d[0] >= 0 && (off_d < 0 || off_d > max_off || (off_d & 7))) ||
            (desc->rel_branch >= 0 && (target < 0 || target >= n_insts)));
}

static void rc_st_init_code(unsigned char *mem) {
    size_t code_start = RC_ST_ENTRY;
    memcpy(mem, STENCIL_TRAMPOLINE_CODE, sizeof(STENCIL_TRAMPOLINE_CODE));
    if (code_start > sizeof(STENCIL_TRAMPOLINE_CODE)) {
        memset(mem + sizeof(STENCIL_TRAMPOLINE_CODE), 0xCC,
               code_start - sizeof(STENCIL_TRAMPOLINE_CODE));
    }

    rc_f_decline_stub(mem);
}

static void rc_st_patch(unsigned char *mem, const size_t *offsets, int i,
                        const RcStInst *pi, uint64_t v) {
    const StencilDesc *desc = &STENCIL_DESCS[pi->st_id];
    unsigned char *dst = mem + offsets[i];
    memcpy(dst, STENCIL_CODE_BLOB + desc->code_off, desc->code_len);
    /* Masked arithmetic packs the addend and mask slot offsets into the immediate field. */
    if (desc->off_c >= 0) {
        int32_t offset = (int32_t)(uint32_t)pi->imm64;
        memcpy(dst + desc->off_c, &offset, sizeof(offset));
    }
    if (desc->off_mask >= 0) {
        int32_t mask = (int32_t)(pi->imm64 >> 32);
        memcpy(dst + desc->off_mask, &mask, sizeof(mask));
    }
    for (int k = 0; k < 4; k++) {
        if (desc->off_a[k] >= 0) { int32_t v = (int32_t)pi->off_a; memcpy(dst + desc->off_a[k], &v, 4); }
        if (desc->off_a8[k] >= 0) { int32_t v = (int32_t)(pi->off_a + 8); memcpy(dst + desc->off_a8[k], &v, 4); }
    }
    for (int k = 0; k < 2; k++) {
        if (desc->off_b[k] >= 0) { int32_t v = (int32_t)pi->off_b; memcpy(dst + desc->off_b[k], &v, 4); }
        if (desc->off_d[k] >= 0) { int32_t v = (int32_t)pi->off_d; memcpy(dst + desc->off_d[k], &v, 4); }
    }
    if (desc->off_imm >= 0) {
        memcpy(dst + desc->off_imm, &v, 8);
    }
    if (desc->rel_next0 >= 0) {
        intptr_t from = (intptr_t)(offsets[i] + (size_t)desc->rel_next0 + 4);
        int32_t rel = (int32_t)((intptr_t)offsets[i + 1] - from);
        memcpy(dst + desc->rel_next0, &rel, 4);
    }
    if (desc->rel_next1 >= 0) {
        intptr_t from = (intptr_t)(offsets[i] + (size_t)desc->rel_next1 + 4);
        int32_t rel = (int32_t)((intptr_t)offsets[i + 1] - from);
        memcpy(dst + desc->rel_next1, &rel, 4);
    }
    if (desc->rel_branch >= 0) {
        intptr_t from = (intptr_t)(offsets[i] + (size_t)desc->rel_branch + 4);
        int32_t rel = (int32_t)((intptr_t)offsets[pi->target] - from);
        memcpy(dst + desc->rel_branch, &rel, 4);
    }
}

typedef struct {
    int count;
    const uint8_t *indices;
    int64_t *scratch;
    int64_t *grown[STENCIL_MAX_LOCAL_ARRS];
    int64_t capacity[STENCIL_MAX_LOCAL_ARRS];
} RcListStorage;
