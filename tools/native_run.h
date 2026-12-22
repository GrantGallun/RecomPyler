/* Opt-in scripted numeric entry. The on-disk plan contains slot indices
   and instructions only. Validate the authenticated plan before layout.
   Any decline before printing transfers the original argv to Py_Main. */
#include <bcrypt.h>
#include <wincrypt.h>
#include <errno.h>
#include <inttypes.h>
#include "_typed_stencils_gen.h"
#define RC_ST_POLL_MASK 0
#include "_typed_stencil_core.h"
#include "native_abi.h"
#include "_typed_stencil_recipe.h"

int rc_parse_double(const wchar_t *text, int64_t *bits);
int rc_format_double(int64_t bits, char *output, int precision);
int rc_hex_double(int64_t bits, char *output);

#define RC_MAP_ALLOC malloc
#define RC_MAP_FREE free
#include "_typed_stencil_maps.h"
#undef RC_MAP_FREE
#undef RC_MAP_ALLOC

typedef struct RcNativeLoop RcNativeLoop;
enum { RC_NATIVE_CALL = 256, RC_NATIVE_REPEAT = 264, RC_NATIVE_BIND = 300, RC_NATIVE_SAME = 301,
       RC_NATIVE_ROW_EDIT = 302, RC_NATIVE_INT_FLOAT = 303,
       RC_NATIVE_TUPLE_INT = 304, RC_NATIVE_TUPLE_NESTED = 305, RC_NATIVE_TUPLE_FINISH = 306,
       RC_NATIVE_ROTATE = 307, RC_NATIVE_FLOAT_MOD = 308 };
typedef struct { void *entry; unsigned arity, pure, private_frame; } RcCall;
typedef struct { void *entry; unsigned depth; int64_t args[4], value; } RcMemo;

typedef struct {
    RcMapStorage maps;  /* common prefix for the shared map helpers */
    RcListStorage lists;
    uint8_t owner[STENCIL_MAX_SLOTS];  /* physical index + 1, zero for scalars */
    uint8_t refs[STENCIL_MAX_LOCAL_ARRS];
    RcNativeLoop *loops[8];
    unsigned loop_count;
    uint64_t simd_loops, simd_items;
    unsigned depth, count;
    StencilTrampolineFn invoke;
    RcCall *calls;
    RcMemo *memo;
    struct RcDecimals *decimals;
    struct RcWideState *wide;
    struct RcSequences *sequences;
} RcNativeCtx;

#include "native_decimal.h"
#include "native_wide.h"
#include "native_sequences.h"

/* Recursive bodies have integer arguments and one integer result. A
   leading borrowed array stays at its caller's slot pair. Its contents
   can change between calls, so only scalar-only bodies are memoized. */
static int rc_is_call(uint64_t id) {
    return (id >= RC_NATIVE_CALL && id < RC_NATIVE_CALL + 8) || rc_is_frame(id);
}

static int64_t rc_native_call(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    if (ctx->depth >= 64) return -1;
    int base = (int)(b / 8);
    RcCall *fn = ctx->calls + base;
    if (!fn->entry) return -1;
    const int64_t *args = slots + a / 8;
    size_t bytes = fn->arity * sizeof(int64_t);
    RcMemo *memo = NULL;
    if (fn->pure && ctx->memo) {
        uint64_t hash = (unsigned)base * 131u + ctx->depth;
        for (unsigned i = 0; i < fn->arity; i++)
            hash = (hash ^ (uint64_t)args[i]) * UINT64_C(11400714819323198485);
        memo = ctx->memo + (hash >> 52);
        if (memo->entry == fn->entry && memo->depth == ctx->depth &&
                !memcmp(memo->args, args, bytes)) {
            slots[d / 8] = memo->value;
            return 0;
        }
    }
    int64_t frame[ST_SLOT_EXEC_CTX + 1];
    memcpy(frame, slots, ctx->count * sizeof(int64_t));
    memcpy(frame + base, args, bytes);
    frame[ST_SLOT_EXEC_CTX] = slots[ST_SLOT_EXEC_CTX];
    uintptr_t breaker = 0;
    size_t mark = ctx->sequences ? ctx->sequences->vectors.used : 0;
    ctx->depth++;
    int64_t tag = ctx->invoke(fn->entry, frame, &breaker);
    ctx->depth--;
    /* Frame-private lists cannot escape. Digit strings live until output. */
    if (fn->private_frame && ctx->sequences) ctx->sequences->vectors.used = mark;
    if (tag != 1) return -1;
    if (memo) {
        memo->entry = fn->entry;
        memo->depth = ctx->depth;
        memcpy(memo->args, args, bytes);
        memo->value = frame[0];
    }
    slots[d / 8] = frame[0];
    return 0;
}

static const StencilHelperFn rc_map_helpers[] = { RC_MAP_HELPERS };

static RcListStorage *rc_st_storage(int64_t *slots) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    return &ctx->lists;
}

/* The machine code still reads adjacent data and length words. Only the
   list helpers need the owner table. Each owner keeps its scratch space,
   allocation and capacity until the end of this invocation. */
static int rc_native_owner(int64_t *slots, int st, int fresh) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    int old = ctx->owner[st] - 1;
    if (old < 0 || !fresh || ctx->refs[old] == 1) return old;
    /* A shared pair implies at least one unreferenced owner. Reuse it
       for a new list without disturbing any alias of the previous one. */
    RcListStorage *pool = &ctx->lists;
    for (int i = 0; i < pool->count; ++i) {
        if (ctx->refs[i]) continue;
        --ctx->refs[old];
        ctx->refs[i] = 1;
        ctx->owner[st] = (uint8_t)(i + 1);
        int64_t *data = pool->grown[i] ? pool->grown[i] : pool->scratch + i * STENCIL_LOCAL_ARR_CAP;
        slots[st] = (int64_t)(uintptr_t)data;
        slots[st + 1] = 0;
        return i;
    }
    return -1;
}

static void rc_native_publish(int64_t *slots, int st) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    int owner = ctx->owner[st];
    if (ctx->refs[owner - 1] == 1) return;
    for (int i = 0; i < ctx->lists.count; ++i) {
        int dst = ctx->lists.indices[i];
        if (ctx->owner[dst] == owner) {
            slots[dst] = slots[st];
            slots[dst + 1] = slots[st + 1];
        }
    }
}

#define RC_ST_LIST_OWNERS
#define RC_ST_REALLOC realloc
#include "_typed_stencil_lists.h"
#undef RC_ST_REALLOC
#undef RC_ST_LIST_OWNERS
#include "native_reductions.h"

static int64_t rc_native_bind(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)d;
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    int dst = (int)(a >> 3), src = (int)(b >> 3);
    if (!rc_st_list_data(slots, src)) return -1;
    --ctx->refs[ctx->owner[dst] - 1];
    ctx->owner[dst] = ctx->owner[src];
    ++ctx->refs[ctx->owner[dst] - 1];
    slots[dst] = slots[src];
    slots[dst + 1] = slots[src + 1];
    return 0;
}

static int64_t rc_native_same(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    slots[d >> 3] = ctx->owner[a >> 3] == ctx->owner[b >> 3];
    return 0;
}

/* Python's float remainder follows the divisor's sign, including zero.
   Retry exceptional operands in Python before any output is published. */
static int64_t rc_native_float_mod(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    double x = rc_reduce_double(slots + (a >> 3));
    double y = rc_reduce_double(slots + (b >> 3));
    if (!isfinite(x) || !isfinite(y) || y == 0.0) return -1;
    double r = fmod(x, y);
    if (r == 0.0) r = copysign(0.0, y);
    else if ((r < 0.0) != (y < 0.0)) r += y;
    memcpy(slots + (d >> 3), &r, sizeof(r));
    return 0;
}

/* Compare a signed integer with a double without rounding the integer.
   Truncation is defined only inside the signed range. When the integral
   parts tie, the truncated double is itself exactly representable. */
static int64_t rc_native_int_float(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int64_t x = slots[a >> 3];
    double y = rc_reduce_double(slots + (b >> 3));
    int order;
    if (isnan(y)) return -1;
    if (y >= 9223372036854775808.0) order = -1;
    else if (y < -9223372036854775808.0) order = 1;
    else {
        int64_t z = (int64_t)y;
        order = x < z ? -1 : x > z ? 1 : ((double)z > y) - ((double)z < y);
    }
    slots[d >> 3] = order;
    return 0;
}

static int64_t rc_native_repeat(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_copy_words(slots, a, b, slots[d >> 3]);
}

/* CPython 3.14 Objects/tupleobject.c and Include/internal/pycore_tuple.h.
   All arithmetic in the tuple accumulator wraps at the unsigned word size.
   An already computed tuple hash must not be reduced as a Python integer. */
static uint64_t rc_tuple_step(uint64_t state, uint64_t lane) {
    state += lane * UINT64_C(14029467366897019727);
    return ((state << 31) | (state >> 33)) * UINT64_C(11400714785074694791);
}

static int64_t rc_tuple_int(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int64_t lane = slots[b >> 3] % INT64_C(2305843009213693951);
    if (lane == -1) lane = -2;
    slots[d >> 3] = (int64_t)rc_tuple_step((uint64_t)slots[a >> 3], (uint64_t)lane);
    return 0;
}

static int64_t rc_tuple_nested(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    slots[d >> 3] = (int64_t)rc_tuple_step((uint64_t)slots[a >> 3], (uint64_t)slots[b >> 3]);
    return 0;
}

static int64_t rc_tuple_finish(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    if (slots[b >> 3] < 0) return -1;
    uint64_t state = (uint64_t)slots[a >> 3];
    state += (uint64_t)slots[b >> 3] ^ (UINT64_C(2870177450012600261) ^ 3527539u);
    slots[d >> 3] = state == UINT64_MAX ? 1546275796 : (int64_t)state;
    return 0;
}

/* A and B are independently owned row ends and scalar data. D is a
   private four-word request (ordinal, operation, index, value/result).
   No interior pointers survive a resize. */
static int64_t rc_native_row_edit(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int outer = (int)(a >> 3), data = (int)(b >> 3);
    int64_t *ends = rc_st_list_data(slots, outer);
    int64_t *items = rc_st_list_data(slots, data);
    int64_t *args = slots + (d >> 3);
    int64_t rows = slots[outer + 1], n = slots[data + 1];
    int64_t row = args[0], op = args[1], index = args[2];
    if (!ends || !items || ends == items || row < 0 || row >= rows || ends[rows - 1] != n)
        return -1;
    int64_t lo = row ? ends[row - 1] : 0, hi = ends[row];
    if (lo < 0 || hi < lo || hi > n) return -1;
    int64_t length = hi - lo, delta;
    if (op == 0 || op == 1) {  /* append or insert */
        if (n >= INT64_MAX / 8) return -1;
        if (!op || index > length) index = length;
        if (index < 0) index = index < -length ? 0 : length + index;
        int64_t pos = lo + index;
        items = rc_st_reserve(slots, data, n + 1, 1);
        if (!items) return -1;
        if (pos < n) memmove(items + pos + 1, items + pos, (size_t)(n - pos) * sizeof(*items));
        items[pos] = args[3];
        delta = 1;
    } else if (op == 2 || op == 3) {  /* pop or clear */
        if (op == 2) {
            if (index < -length || index >= length) return -1;
            lo += index < 0 ? length + index : index;
            hi = lo + 1;
            args[3] = items[lo];
        }
        if (hi == lo) return 0;
        if (hi < n) memmove(items + lo, items + hi, (size_t)(n - hi) * sizeof(*items));
        delta = lo - hi;
    } else return -1;
    for (int64_t i = row; i < rows; ++i) {
        if (ends[i] < hi || ends[i] > n) return -1;
        ends[i] += delta;
    }
    rc_st_list_resize(slots, data, n + delta);
    return 0;
}

/* Swap two contiguous blocks of a private list without resizing it. All
   checks precede mutation. Raw words preserve signed zero and exact integers. */
static int64_t rc_native_rotate(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int st = (int)(a >> 3);
    int64_t *items = rc_st_list_data(slots, st);
    int64_t lo = slots[b >> 3], hi = slots[(b >> 3) + 1], mid = slots[d >> 3];
    if (!items || lo < 0 || mid < lo || hi < mid || hi > slots[st + 1]) return -1;
    int64_t left = mid - lo, right = hi - mid;
    if (!left || !right) return 0;
    if (left == 1) {
        int64_t first = items[lo];
        memmove(items + lo, items + mid, (size_t)right * sizeof(*items));
        items[hi - 1] = first;
    } else if (right == 1) {
        int64_t last = items[mid];
        memmove(items + lo + 1, items + lo, (size_t)left * sizeof(*items));
        items[lo] = last;
    } else {
        rc_st_reverse_words(items + lo, left);
        rc_st_reverse_words(items + mid, right);
        rc_st_reverse_words(items + lo, hi - lo);
    }
    return 0;
}

static StencilHelperFn rc_list_helper(uint64_t id) {
    if (rc_is_reduction(id)) return rc_reducers[id - RC_NATIVE_SUM];
    switch (id) {
        case ST_HELPER_LOCAL_FILL: return rc_st_local_fill;
        case ST_HELPER_LOCAL_APPEND: return rc_st_local_append;
        case ST_HELPER_LOCAL_RANGE: return rc_st_local_range;
        case ST_HELPER_LOCAL_POP: return rc_st_local_pop;
        case ST_HELPER_LOCAL_CLEAR: return rc_st_local_clear;
        case ST_HELPER_LOCAL_REVERSE: return rc_st_local_reverse;
        case ST_HELPER_LOCAL_COPY: return rc_st_local_copy;
        case ST_HELPER_LOCAL_INSERT: return rc_st_local_insert;
        case ST_HELPER_LOCAL_REVERSE_PREFIX: return rc_st_local_reverse_prefix;
        case RC_NATIVE_REPEAT: return rc_native_repeat;
        case RC_NATIVE_BIND: return rc_native_bind;
        case RC_NATIVE_SAME: return rc_native_same;
        case RC_NATIVE_ROW_EDIT: return rc_native_row_edit;
        case RC_NATIVE_ROTATE: return rc_native_rotate;
        default: return NULL;
    }
}

static int rc_list_slot(const uint8_t *owned, int offset) {
    int slot = offset / 8;
    return owned[slot] || (slot && owned[slot - 1]);
}

static int rc_enabled(const wchar_t *key, wchar_t match);
#include "native_simd.h"

#pragma pack(push, 1)
typedef struct { uint32_t count, nargs, arrays, length; } RcHeader;
typedef struct { uint32_t slot, kind, index; int64_t literal; } RcInput;
typedef struct { int32_t op, a, b, dst; uint64_t imm; int32_t target; } RcRow;
#pragma pack(pop)

static int rc_integer(const wchar_t *text, int64_t *dest) {
    const wchar_t *p = text + (*text == L'-' || *text == L'+');
    if (!*p || wcslen(p) > 19 || wcsspn(p, L"0123456789") != wcslen(p)) return 0;
    wchar_t *end;
    errno = 0;
    *dest = wcstoll(text, &end, 10);
    return errno != ERANGE && !*end;
}

static int rc_decode(RcStInst *pi, const RcRow *row, const RcHeader *h, const uint8_t *owned) {
    int op = row->op, last = (h->count - 1) * 8;
    if (op < 0 || op >= STENCIL_COUNT || row->target < 0 || row->target >= (int)h->length ||
        !rc_st_operands_ok(&STENCIL_DESCS[op], last, h->length, row->a, row->b,
                           row->dst, row->imm, row->target)) return 0;
    if (op == ST_CALL_HELPER && row->imm >= ST_HELPER_VDICT_NEW &&
        row->imm <= ST_HELPER_VDICT_NEXT_ITEM) {
        /* Map iteration reads and writes four adjacent slots. Never let
           these hidden operands overlap a list pointer or length. */
        if (!rc_st_map_span_ok(row->imm, row->a, row->dst, last)) return 0;
        if (row->imm != ST_HELPER_VSET_ADD && rc_list_slot(owned, row->dst)) return 0;
        if (row->imm == ST_HELPER_VDICT_NEXT_ITEM && rc_list_slot(owned, row->b)) return 0;
        if (row->imm >= ST_HELPER_VDICT_ITER_INIT) {
            int state = row->imm == ST_HELPER_VDICT_ITER_INIT ? row->dst : row->a;
            for (int i = 0; i < 4; ++i)
                if (rc_list_slot(owned, state + 8 * i)) return 0;
        }
    } else if (op == ST_CALL_HELPER &&
               (row->imm == ST_HELPER_INT_POW || row->imm == RC_NATIVE_INT_FLOAT ||
                row->imm == RC_NATIVE_FLOAT_MOD || rc_is_decimal(row->imm) || rc_is_wide(row->imm) ||
                (rc_is_sequence(row->imm) && !h->arrays) ||
                (row->imm >= RC_NATIVE_TUPLE_INT && row->imm <= RC_NATIVE_TUPLE_FINISH))) {
        if (rc_list_slot(owned, row->a) || rc_list_slot(owned, row->b) ||
            rc_list_slot(owned, row->dst)) return 0;
    } else if (op == ST_CALL_HELPER && rc_is_call(row->imm)) {
        if (rc_is_frame(row->imm) && h->arrays) return 0;
        int extra = (int)(rc_is_frame(row->imm) ? row->imm - RC_FRAME :
                          (row->imm - RC_NATIVE_CALL) % 4) * 8;
        if (row->a > last - extra || row->b > last - extra || row->target < 2 ||
            rc_list_slot(owned, row->dst)) return 0;
        for (int i = 0; i <= extra; i += 8)
            if (rc_list_slot(owned, row->a + i) || rc_list_slot(owned, row->b + i)) return 0;
    } else if ((op >= ST_SEQ_NEXT && op <= ST_INIT_FILL) || op == ST_CALL_HELPER) {
        if (row->a < 0 || row->a >= last || (row->a & 7) || !owned[row->a / 8]) return 0;
        if (op == ST_CALL_HELPER && row->imm == RC_NATIVE_ROW_EDIT) {
            if (row->a == row->b || row->b < 0 || row->b >= last || (row->b & 7) ||
                !owned[row->b / 8] || row->dst < 0 || row->dst > last - 24 || (row->dst & 7)) return 0;
            for (int i = 0; i < 4; ++i)
                if (rc_list_slot(owned, row->dst + 8 * i)) return 0;
        }
        if (op == ST_CALL_HELPER && (row->imm == RC_NATIVE_BIND || row->imm == RC_NATIVE_SAME)) {
            if (row->b < 0 || row->b >= last || (row->b & 7) || !owned[row->b / 8]) return 0;
            if (row->imm == RC_NATIVE_BIND ? row->dst != 0 : rc_list_slot(owned, row->dst)) return 0;
        }
        if (op == ST_CALL_HELPER && (rc_is_reduction(row->imm) || row->imm == RC_NATIVE_ROTATE)) {
            int words = row->imm == RC_NATIVE_ROTATE ? 2 : rc_reduction_words(row->imm);
            if (row->b < 0 || row->b > last - 8 * (words - 1) || (row->b & 7) ||
                row->dst < 0 || row->dst > last || (row->dst & 7) || rc_list_slot(owned, row->dst)) return 0;
            for (int i = 0; i < words; ++i)
                if (rc_list_slot(owned, row->b + 8 * i)) return 0;
        }
        if (op == ST_CALL_HELPER &&
            (!rc_list_helper(row->imm) ||
             (row->imm == ST_HELPER_LOCAL_RANGE && row->b >= last) ||
             (row->imm == RC_NATIVE_REPEAT && (row->dst < 0 || row->dst > last ||
              (row->dst & 7) || rc_list_slot(owned, row->dst))) ||
             ((row->imm == ST_HELPER_LOCAL_COPY || row->imm == RC_NATIVE_REPEAT) &&
              (row->b < 0 || row->b >= last || (row->b & 7) ||
               !owned[row->b / 8] || row->a == row->b)) ||
             ((row->imm == ST_HELPER_LOCAL_INSERT || row->imm == ST_HELPER_LOCAL_REVERSE_PREFIX) &&
              (row->b < 0 || row->b > last || (row->b & 7) || rc_list_slot(owned, row->b) ||
               row->dst < 0 || row->dst > last || (row->dst & 7) || rc_list_slot(owned, row->dst))) ||
             (row->imm == ST_HELPER_LOCAL_POP && rc_list_slot(owned, row->dst)))) return 0;
    } else if (op == ST_IMIN_ACC || op == ST_IMAX_ACC ||
               op == ST_FMIN_ACC || op == ST_FMAX_ACC ||
               op == ST_FSUM_ACC || op == ST_FSUM_FIN) {
        /* A+8 is the correction or nonempty flag. The descriptor already
           bounds-checks B for updates and D for the sum result. */
        if (row->a < 0 || row->a >= last || (row->a & 7) ||
            rc_list_slot(owned, row->a) || rc_list_slot(owned, row->a + 8) ||
            rc_list_slot(owned, op == ST_FSUM_FIN ? row->dst : row->b)) return 0;
    } else if (op == ST_RANGE_STEP_NEXT) {
        if (row->a >= last || rc_list_slot(owned, row->a) || rc_list_slot(owned, row->a + 8) ||
            rc_list_slot(owned, row->dst)) return 0;
    } else if (op == ST_CALL_F64_1) {
        if (row->imm >= ST_MATH_COUNT || rc_list_slot(owned, row->dst)) return 0;
    } else if (!(op <= ST_FSQRT || (op >= ST_BR_ILT && op <= ST_RANGE_NEXT) ||
                 (op >= ST_IMUL_ADD_MASK && op <= ST_ILSHIFT_MASK) ||
                 op == ST_RET_I64 || op == ST_RET_F64 ||
                 op == ST_RET_BOOL || op == ST_RET_NONE || op == ST_ISQRT || op == ST_DEOPT)) return 0;
    pi->st_id = op;
    pi->off_a = row->a;
    pi->off_b = row->b;
    pi->off_d = row->dst;
    pi->imm64 = row->imm;
    pi->target = row->target;
    return 1;
}

enum { RC_RESULT_SIZE = 4608, RC_RESULT_LIMIT = 65536 };
typedef struct {
    char *data;
    size_t used, capacity;
    char local[RC_RESULT_SIZE + 2];  /* the worker appends CRLF */
} RcResult;

static void rc_result_free(RcResult *out) {
    if (out->data != out->local) free(out->data);
}

/* Leave space for NUL even when a later field turns out to be empty. */
static int rc_append(RcResult *out, const void *data, size_t size) {
    if (size >= RC_RESULT_LIMIT - out->used) return 0;
    if (size >= out->capacity - out->used) {
        size_t capacity = out->capacity;
        while (capacity <= out->used + size) capacity *= 2;
        if (capacity > RC_RESULT_LIMIT) capacity = RC_RESULT_LIMIT;
        /* A repeated period reads the already rendered prefix. Rebase its
           source after growth, including a move from the inline buffer. */
        /* A list period starts just after its opening bracket. */
        int prefix = data == out->data ? 0 : data == out->data + 1 ? 1 : -1;
        int local = out->data == out->local;
        char *grown = realloc(local ? NULL : out->data, capacity + 2);
        if (!grown) return 0;
        if (local) memcpy(grown, out->local, out->used);
        if (prefix >= 0) data = grown + prefix;
        out->data = grown;
        out->capacity = capacity;
    }
    memcpy(out->data + out->used, data, size);
    out->used += size;
    return 1;
}

/* Render high * 10^9 + low with a floor quotient. Neither the combined
   Python integer nor the magnitude of INT64_MIN has to fit a signed word. */
static int rc_wide_output(int64_t high, int64_t low, RcResult *out) {
    if (low < 0 || low >= 1000000000) return 0;
    uint64_t head = (uint64_t)high;
    const char *sign = high < 0 ? "-" : "";
    if (high < 0) {
        head = 0 - head;
        if (low) {
            --head;
            low = 1000000000 - low;
        }
    }
    char item[40];
    int n = head ? snprintf(item, sizeof(item), "%s%" PRIu64 "%09u", sign, head, (unsigned)low)
                 : snprintf(item, sizeof(item), "%s%u", sign, (unsigned)low);
    return n > 0 && (size_t)n < sizeof(item) && rc_append(out, item, (size_t)n);
}

static int rc_scalar_output(unsigned tag, int64_t value, RcResult *out) {
    char item[336];
    if (tag == 128) {
        int count = snprintf(item, sizeof(item), "%" PRId64, value);
        if (count < 0 || count >= (int)sizeof(item)) return 0;
        return rc_append(out, item, count);
    }
    if (tag == 129)
        return rc_append(out, value ? "True" : "False", value ? 4 : 5);
    if (tag == 149 ? !rc_hex_double(value, item)
                   : !rc_format_double(value, item, (int)tag - 131)) return 0;
    return rc_append(out, item, strlen(item));
}

static int rc_count_key(unsigned value, int bytes, RcResult *out) {
    if (!bytes) return rc_scalar_output(128, value, out);
    static const char hex[] = "0123456789abcdef";
    char quote = value == '\'' ? '"' : '\'';
    char text[7] = {'b', quote};
    int n = 2;
    if (value == '\t' || value == '\n' || value == '\r' || value == '\\') {
        text[n++] = '\\';
        text[n++] = value == '\t' ? 't' : value == '\n' ? 'n' : value == '\r' ? 'r' : '\\';
    } else if (value < 32 || value >= 127) {
        text[n++] = '\\';
        text[n++] = 'x';
        text[n++] = hex[value >> 4];
        text[n++] = hex[value & 15];
    } else text[n++] = (char)value;
    text[n++] = quote;
    return rc_append(out, text, n);
}

/* Fixed-width unsigned packing preserves lexicographic order. Only
   positive increments are admitted, so zero always means absent. */
static int rc_sorted_counts(unsigned kind, const int64_t *counts, int64_t n, RcResult *out) {
    int pair = kind >= 2, bytes = kind & 1, first = 1;
    if (n != (pair ? 65536 : 256) || !rc_append(out, "[", 1)) return 0;
    for (unsigned i = 0; i < (unsigned)n; i++) {
        if (!counts[i]) continue;
        if (counts[i] < 0 || (!first && !rc_append(out, ", ", 2)) ||
            !rc_append(out, "(", 1)) return 0;
        first = 0;
        if (pair && (!rc_append(out, "(", 1) || !rc_count_key(i >> 8, bytes, out) ||
                     !rc_append(out, ", ", 2))) return 0;
        if (!rc_count_key(i & 255, bytes, out) || (pair && !rc_append(out, ")", 1)) ||
            !rc_append(out, ", ", 2) || !rc_scalar_output(128, counts[i], out) ||
            !rc_append(out, ")", 1)) return 0;
    }
    return rc_append(out, "]", 1);
}

/* Sequence tags 150..155 encode list/tuple and integer/binary64/Boolean. Only
   invocation-owned storage may be read. The original script can still
   run once if the formatted result exceeds the private line buffer. */
static int rc_tuple_field(unsigned tag) {
    return tag >= 154 ? tag == 155 : tag >= 152;
}

static int rc_sequence_output(unsigned tag, const BYTE *schema,
                              const int64_t *items, int64_t n, RcResult *out) {
    if (schema && n != schema[-1]) return 0;
    int hex = tag == 170 || tag == 171;
    int tuple = hex ? tag == 170 : tag != 160 && rc_tuple_field(tag);
    if (!rc_append(out, tuple ? "(" : "[", 1)) return 0;
    for (int64_t i = 0; i < n; i++) {
        if (i && !rc_append(out, ", ", 2)) return 0;
        if (hex) {
            if (!rc_append(out, "'", 1) || !rc_scalar_output(149, items[i], out) ||
                !rc_append(out, "'", 1)) return 0;
            continue;
        }
        unsigned field = schema ? schema[i] : tag;
        unsigned scalar = field >= 154 ? 129 : (field & 1 ? 130 : 128);
        if (tag == 160) {
            /* Interleaved numeric tag and raw value, with no nested schema. */
            if (i + 1 >= n || (uint64_t)items[i] > 2) return 0;
            scalar = 128 + (unsigned)items[i++];
        }
        if (!rc_scalar_output(scalar, items[i], out)) return 0;
    }
    if (tuple && n == 1 && !rc_append(out, ",", 1)) return 0;
    return rc_append(out, tuple ? ")" : "]", 1);
}

/* All output is buffered until the last field is checked. User literals
   are data only. At most 512 literal bytes and 12 numeric fields fit. */
static int rc_output(const BYTE *p, size_t length, const RcHeader *h,
                     const uint8_t *owned, int64_t *slots, RcResult *out, int binary) {
    /* A complete empty capture has no fields. A missing descriptor
       remains the distinct None return handled in rc_execute. */
    if (length == 1 && p[0] == 174) {
        out->data[0] = 0;
        return 1;
    }
    const BYTE *end = p + length;
    int fields = 0;
    int64_t copies_of_item = 0;
    while (p < end) {
        unsigned tag = *p++;
        if (!tag) {
            /* The worker writes binary frames. The CLI's puts translates LF. */
            if (!rc_append(out, binary ? "\r\n" : "\n", binary ? 2 : 1)) return 0;
            continue;
        }
        if (tag < 128) {
            if (end - p < tag) return 0;
            for (unsigned j = 0; j < tag; ++j)
                if (p[j] < 32 || p[j] > 126) return 0;
            if (!rc_append(out, p, tag)) return 0;
            p += tag;
            continue;
        }
        if (tag == 162) {
            /* Repeat the rendered period, then a prefix of complete lines.
               The sink supplies only the very last newline. */
            if (!fields || end - p != 3) return 0;
            unsigned copies = p[0] | ((unsigned)p[1] << 8), tail = p[2];
            if (!copies) return 0;
            unsigned partial = tail != 0;
            size_t width = out->used, prefix = 0;
            for (size_t i = 0; tail && i < width; ++i) {
                if (out->data[i] == '\n' && --tail == 0) prefix = i + 1 - (binary ? 2 : 1);
            }
            if (tail || prefix > width) return 0;
            for (unsigned i = 1; i < copies + partial; ++i) {
                size_t n = i < copies ? width : prefix;
                if (!rc_append(out, binary ? "\r\n" : "\n", binary ? 2 : 1) ||
                    !rc_append(out, out->data, n)) return 0;
            }
            break;
        }
        if (++fields > 12 || p == end) return 0;
        unsigned slot = *p++;
        if (tag == 172 || tag == 173) {
            RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
            if (slot >= h->count || rc_list_slot(owned, slot * 8) || !ctx->sequences) return 0;
            RcSeq *v = rc_seq_at(&ctx->sequences->vectors, slots[slot]);
            if (!v || !rc_append(out, "[", 1)) return 0;
            for (size_t i = 0; i < v->size; ++i) {
                if (i && !rc_append(out, ", ", 2)) return 0;
                if (tag == 172) {
                    if (!rc_scalar_output(128, v->items[i], out)) return 0;
                } else {
                    RcSeq *s = rc_seq_at(&ctx->sequences->strings, v->items[i]);
                    if (!s || !rc_append(out, "'", 1)) return 0;
                    for (size_t j = 0; j < s->size; ++j) {
                        char ch = (char)s->items[j];
                        if (s->items[j] < '0' || s->items[j] > '9' || !rc_append(out, &ch, 1)) return 0;
                    }
                    if (!rc_append(out, "'", 1)) return 0;
                }
            }
            if (!rc_append(out, "]", 1)) return 0;
            continue;
        }
        if (tag == 167) {
            RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
            if (slot >= h->count || !ctx->decimals || !ctx->decimals->values[slot]) return 0;
            char *text = mpd_to_sci(ctx->decimals->values[slot], 1);
            if (!text) return 0;
            int added = rc_append(out, text, strlen(text));
            mpd_free(text);
            if (!added) return 0;
            continue;
        }
        if (tag == 165) {
            /* Repeat one complete numeric field in a private list. */
            if (fields != 1 || out->used || slot >= h->count || rc_list_slot(owned, slot * 8) ||
                !((end - p == 4 && p[0] == 163) ||
                  (end - p == 2 && p[0] >= 128 && p[0] <= 130))) return 0;
            copies_of_item = slots[slot];
            if (copies_of_item <= 0 || !rc_append(out, "[", 1)) return 0;
            continue;
        }
        if (tag == 163) {
            if (end - p < 2 || p[0] != 128 || p[1] >= h->count || slot >= h->count ||
                rc_list_slot(owned, slot * 8) || rc_list_slot(owned, p[1] * 8) ||
                !rc_wide_output(slots[slot], slots[p[1]], out)) return 0;
            p += 2;
            continue;
        }
        if (tag == 161) {
            /* A runtime numeric choice has separate raw and type slots. */
            if (end - p < 2 || p[0] != 128 || p[1] >= h->count ||
                owned[p[1]] || slot >= h->count || owned[slot]) return 0;
            uint64_t kind = (uint64_t)slots[p[1]];
            if (kind > 2 || !rc_scalar_output(128 + (unsigned)kind, slots[slot], out)) return 0;
            p += 2;
            continue;
        }
        if (tag >= 150) {
            int counts = tag >= 166 && tag <= 169;
            if ((tag > 158 && tag != 160 && tag != 164 && !counts && tag != 170 && tag != 171) ||
                slot + 1 >= h->count || !owned[slot]) return 0;
            const int64_t *items = rc_st_list_data(slots, slot);
            if (!items) return 0;
            int64_t n = slots[slot + 1];
            if (counts) {
                if (fields != 1 || p != end || out->used ||
                    !rc_sorted_counts(tag - 166, items, n, out)) return 0;
                continue;
            }
            if (tag == 164) {
                /* array('q') and array('d') use the same eight-byte native
                   representation as their checked private columns. */
                if (fields != 1 || p != end || out->used || (uint64_t)n > UINT32_MAX / 8) return 0;
                BYTE digest[32];
                if (BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, (PUCHAR)items,
                               (ULONG)n * 8, digest, sizeof(digest)) != 0) return 0;
                static const char hex[] = "0123456789abcdef";
                char text[64];
                for (int i = 0; i < 32; i++) {
                    text[2*i] = hex[digest[i] >> 4];
                    text[2*i+1] = hex[digest[i] & 15];
                }
                if (!rc_append(out, text, sizeof(text))) return 0;
                continue;  /* Finish through the common NUL terminator. */
            }
            if (tag <= 155 || tag == 160 || tag == 170 || tag == 171) {
                if (!rc_sequence_output(tag, NULL, items, n, out)) return 0;
                continue;
            }
            /* 156/157 select an outer list/tuple of typed rows. 158
               selects one bounded window. Consume only complete fields. */
            if (end - p < 2) return 0;
            unsigned inner = *p++, data = *p++;
            const BYTE *schema = NULL;
            if (inner == 159) {
                /* A fixed-width row has a sequence tag per field. */
                if (p == end || !*p || end - p - 1 < *p) return 0;
                unsigned width = *p++;
                schema = p;
                inner = *p;
                for (unsigned j = 0; j < width; ++j) {
                    unsigned field = *p++;
                    if (field < 150 || field > 155 ||
                        rc_tuple_field(field) != rc_tuple_field(inner)) return 0;
                }
            } else if (inner < 150 || inner > 155) return 0;
            if (data + 1 >= h->count || !owned[data]) return 0;
            const int64_t *values = rc_st_list_data(slots, data);
            if (!values) return 0;
            int64_t size = slots[data + 1], lo = 0;
            if (tag == 158) {
                if (slot != data || end - p < 4 || p[0] != 128 || p[2] != 128 ||
                    p[1] >= h->count || p[3] >= h->count || owned[p[1]] || owned[p[3]]) return 0;
                lo = slots[p[1]];
                int64_t hi = slots[p[3]];
                p += 4;
                if (lo < 0 || hi < lo || hi > size ||
                    !rc_sequence_output(inner, schema, values + lo, hi - lo, out)) return 0;
                continue;
            }
            int tuple = tag == 157;
            if (data == slot || !rc_append(out, tuple ? "(" : "[", 1)) return 0;
            for (int64_t i = 0; i < n; i++) {
                int64_t hi = items[i];
                if (hi < lo || hi > size || (i && !rc_append(out, ", ", 2)) ||
                    !rc_sequence_output(inner, schema, values + lo, hi - lo, out)) return 0;
                lo = hi;
            }
            if (lo != size || (tuple && n == 1 && !rc_append(out, ",", 1)) ||
                !rc_append(out, tuple ? ")" : "]", 1)) return 0;
            continue;
        }
        /* A text length may be returned as an integer. Never format a pointer. */
        if (slot >= h->count || owned[slot] || (slot && owned[slot - 1] && tag != 128)) return 0;
        if (!rc_scalar_output(tag, slots[slot], out)) return 0;
    }
    /* Closed drivers may emit only bounded, validated ASCII and line breaks. */
    if (!fields && !out->used) return 0;
    if (copies_of_item) {
        if (out->used <= 1) return 0;
        size_t width = out->used - 1;
        if ((uint64_t)copies_of_item > (RC_RESULT_LIMIT - 1) / (width + 2)) return 0;
        for (int64_t i = 1; i < copies_of_item; ++i)
            if (!rc_append(out, ", ", 2) || !rc_append(out, out->data + 1, width)) return 0;
        if (!rc_append(out, "]", 1)) return 0;
    }
    out->data[out->used] = 0;
    return 1;
}

/* Convert Windows UTF-16 argv once per launch. The number of code
   points cannot exceed the number of code units. Preserve lone surrogates
   and combine only a valid high/low pair. */
static int rc_text_arg(int64_t *slots, int base, const wchar_t *input) {
    int64_t *data = rc_st_reserve(slots, base, (int64_t)wcslen(input), 0);
    if (!data) return 0;
    int64_t length = 0;
    while (*input) {
        uint32_t point = *input++;
        if (point >= 0xd800 && point <= 0xdbff && *input >= 0xdc00 && *input <= 0xdfff) {
            point = 0x10000 + ((point - 0xd800) << 10) + (*input++ - 0xdc00);
        }
        data[length++] = point;
    }
    slots[base + 1] = length;
    return 1;
}

/* Owned by exactly one verified plan. Only code and unbound schedules
   survive a request. Calls point into this image's own RX allocation. */
typedef struct {
    unsigned char *mem;
    RcCall *calls;
    RcNativeLoop *loops[_countof(((RcNativeCtx *)0)->loops)];
    unsigned loop_count, groups;
} RcNativeImage;

static void rc_image_free(RcNativeImage *image) {
    RcNativeCtx ctx = {0};
    ctx.loop_count = image->loop_count;
    memcpy(ctx.loops, image->loops, sizeof(ctx.loops));
    rc_native_vector_free(&ctx);
    free(image->calls);
    if (image->mem) VirtualFree(image->mem, 0, MEM_RELEASE);
    memset(image, 0, sizeof(*image));
}

static int rc_image_build(RcNativeImage *image, const RcHeader *h, const RcRow *rows,
                          const uint8_t *owned, size_t output) {
    int success = 0, n = (int)h->length;
    int bindings = 0, direct_init = 0;
    RcStInst *program = calloc(n, sizeof(RcStInst));
    size_t *offsets = malloc((n + 1) * sizeof(size_t));
    RcNativeCtx ctx = {0};
    unsigned char *mem = NULL;
    if (!program || !offsets) goto done;
    for (int i = 0; i < n; ++i) {
        if (!rc_decode(&program[i], rows + i, h, owned)) goto done;
        if (rows[i].op == ST_CALL_HELPER && rows[i].imm == RC_NATIVE_BIND) bindings = 1;
        if (rows[i].op == ST_INIT_RANGE || rows[i].op == ST_INIT_FILL) direct_init = 1;
        if (program[i].st_id == ST_CALL_HELPER && rc_is_call(program[i].imm64)) {
            const RcRow *entry = rows + program[i].target;
            if (entry[-2].op != ST_CALL_HELPER || entry[-2].imm != rows[i].imm ||
                entry[-2].b != rows[i].b || entry[-2].target != rows[i].target ||
                entry[-1].op != ST_JMP || entry[-1].target <= rows[i].target ||
                entry[-1].target >= n || rows[entry[-1].target - 1].op != ST_RET_I64) goto done;
            /* Child frames cannot own or resize buffers. Their branches
               must stay within this one body and every nested call must
               go back to the same entry with the same signature. */
            int start = rows[i].target, end = entry[-1].target;
            if (i != start - 2 && (i < start || i >= end)) goto done;
            if (i == start - 2) {
                for (int j = start; j < end; j++) {
                    const RcRow *r = rows + j;
                    if (r->op == ST_CALL_HELPER) {
                        if (rc_is_frame(rows[i].imm) && rc_is_sequence(r->imm)) continue;
                        if (r->target != start || r->imm != rows[i].imm || r->b != rows[i].b) goto done;
                    } else if (r->op >= ST_BR_ILT && r->op <= ST_JMP) {
                        if (r->target < start || r->target >= end) goto done;
                        if (r->target <= j && !(rc_is_frame(rows[i].imm) &&
                            rows[r->target].op == ST_CALL_HELPER &&
                            rows[r->target].imm == RC_SEQUENCE_TICK)) goto done;
                    } else if (r->op == ST_ARR_LOAD) {
                        if (rc_is_frame(rows[i].imm) || rows[i].imm < RC_NATIVE_CALL + 4) goto done;
                    } else if (!(r->op <= ST_FSQRT || r->op == ST_DEOPT ||
                                (r->op == ST_RET_I64 && j == end - 1) ||
                                (r->op >= ST_IMUL_ADD_MASK && r->op <= ST_ILSHIFT_MASK))) goto done;
                }
            }
            if (!ctx.calls) {
                ctx.calls = calloc(h->count, sizeof(RcCall));
                if (!ctx.calls) goto done;
            }
        }
        if (program[i].st_id == ST_RET_NONE && program[i].imm64 != output) goto done;
    }
    if (!stencil_is_terminator(program[n - 1].st_id)) goto done;
    /* A copied recursive frame cannot share this invocation's bindings.
       Direct initializers bypass detachment, and SIMD assumes disjoint
       columns for distinct slot pairs. Scalar stencils keep their ABI. */
    if (bindings && (ctx.calls || direct_init)) goto done;
    if (!bindings && !ctx.calls && h->arrays && !rc_enabled(L"RECOMPYLER_STENCIL_SIMD", L'0'))
        rc_native_schedule(&ctx, program, n, owned);
    RcFusionStats fusion = {0};
    /* A call target must retain an independent machine-code entry. */
    size_t bytes = rc_f_layout(program, n, offsets, rc_f_enabled(ctx.calls == NULL), &fusion);
    mem = VirtualAlloc(NULL, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!mem) goto done;
    rc_st_init_code(mem);
    for (int i = 0; i < n; i++) {
        RcStInst *pi = program + i;
        if (pi->fused) {
            memcpy(mem + offsets[i], pi->bytes, pi->size);
            continue;
        }
        uint64_t v = pi->imm64;
        if (pi->st_id == ST_CALL_HELPER) {
            if (v == UINT64_MAX) v = (uintptr_t)rc_native_vector;
            else if (v == ST_HELPER_INT_POW) v = (uintptr_t)rc_st_int_pow;
            else if (v == RC_NATIVE_FLOAT_MOD) v = (uintptr_t)rc_native_float_mod;
            else if (rc_is_decimal(v)) v = (uintptr_t)rc_decimal_helpers[v - 309];
            else if (rc_is_wide(v)) v = (uintptr_t)rc_wide_helpers[v - RC_W_FROM];
            else if (rc_is_sequence(v)) v = (uintptr_t)rc_sequence_helpers[v - RC_SEQUENCE_FIRST];
            else if (v == RC_NATIVE_INT_FLOAT) v = (uintptr_t)rc_native_int_float;
            else if (v == RC_NATIVE_TUPLE_INT) v = (uintptr_t)rc_tuple_int;
            else if (v == RC_NATIVE_TUPLE_NESTED) v = (uintptr_t)rc_tuple_nested;
            else if (v == RC_NATIVE_TUPLE_FINISH) v = (uintptr_t)rc_tuple_finish;
            else if (rc_is_call(v)) {
                RcCall *fn = ctx.calls + pi->off_b / 8;
                void *entry = mem + offsets[pi->target];
                if (fn->entry && fn->entry != entry) goto done;
                fn->entry = entry;
                fn->private_frame = rc_is_frame(v);
                fn->arity = 1 + (fn->private_frame ? (unsigned)(v - RC_FRAME) :
                                 (unsigned)(v - RC_NATIVE_CALL) % 4);
                fn->pure = v < RC_NATIVE_CALL + 4;
                v = (uintptr_t)rc_native_call;
            }
            else if (v >= ST_HELPER_VDICT_NEW && v <= ST_HELPER_VDICT_NEXT_ITEM)
                v = (uintptr_t)rc_map_helpers[v - ST_HELPER_VDICT_NEW];
            else v = (uintptr_t)rc_list_helper(v);
        } else if (pi->st_id == ST_CALL_F64_1) v = (uintptr_t)STENCIL_MATH_FNS[v];
        else if (pi->st_id == ST_INIT_RANGE || pi->st_id == ST_INIT_FILL) v = STENCIL_LOCAL_ARR_CAP;
        else if (pi->st_id == ST_POLL_BREAKER) v = RC_ST_POLL_MASK;
        rc_st_patch(mem, offsets, i, pi, v);
    }
    DWORD old;
    if (!VirtualProtect(mem, bytes, PAGE_EXECUTE_READ, &old) ||
        !FlushInstructionCache(GetCurrentProcess(), mem, bytes)) goto done;
    image->mem = mem;
    image->calls = ctx.calls;
    memcpy(image->loops, ctx.loops, sizeof(image->loops));
    image->loop_count = ctx.loop_count;
    image->groups = fusion.groups;
    success = 1;
done:
    if (!success) {
        rc_native_vector_free(&ctx);
        free(ctx.calls);
        if (mem) VirtualFree(mem, 0, MEM_RELEASE);
    }
    free(offsets);
    free(program);
    return success;
}

/* The serial caller supplies a private, bounded result buffer and only
   publishes it on success. Even a guard failure leaves the image reusable. */
static int rc_execute(const BYTE *data, DWORD size, int argc, wchar_t **argv, int stats, int cold,
                      RcNativeImage *image, RcResult *result, int binary) {
    if (size < sizeof(RcHeader)) return 0;
    const RcHeader *h = (const RcHeader *)data;
    if (!h->count || h->count > STENCIL_MAX_SLOTS || h->nargs > STENCIL_MAX_ARGS ||
        h->arrays > STENCIL_MAX_LOCAL_ARRS || !h->length || h->length > STENCIL_MAX_INSTS)
        return 0;
    size_t fixed = sizeof(*h) + h->nargs * sizeof(RcInput) + h->arrays * 4 + h->length * sizeof(RcRow);
    if (size < fixed || size - fixed > 512) return 0;
    size_t output = size - fixed;
    const RcInput *args = (const RcInput *)(h + 1);
    const uint32_t *arrays = (const uint32_t *)(args + h->nargs);
    const RcRow *rows = (const RcRow *)(arrays + h->arrays);
    int64_t slots[ST_SLOT_EXEC_CTX + 1] = {0};
    uint8_t indices[STENCIL_MAX_LOCAL_ARRS], owned[STENCIL_MAX_SLOTS] = {0};
    for (unsigned i = 0; i < h->nargs; i++) {
        const RcInput *arg = &args[i];
        if (arg->slot >= h->count || arg->index >= (unsigned)argc || arg->kind > 2) return 0;
        if (arg->kind == 2) {
            if (!arg->index || arg->slot + 1 >= h->count) return 0;
            continue;
        }
        slots[arg->slot] = arg->literal;
        if (arg->index) {
            const wchar_t *input = argv[arg->index];
            if (arg->kind == 1) {
                if (!rc_parse_double(input, &slots[arg->slot])) return 0;
            } else if (!rc_integer(input, &slots[arg->slot])) return 0;
        }
    }
    for (unsigned i = 0; i < h->arrays; i++) {
        unsigned slot = arrays[i];
        if (slot >= h->count - 1 || owned[slot] || owned[slot + 1] || (slot && owned[slot - 1])) return 0;
        indices[i] = (uint8_t)slot;
        owned[slot] = 1;
    }
    for (unsigned i = 0; i < h->nargs; ++i) {
        unsigned slot = args[i].slot;
        if (args[i].kind == 2 ? !owned[slot] : rc_list_slot(owned, slot * 8)) return 0;
    }
    if (!image->mem && !rc_image_build(image, h, rows, owned, output)) return 0;
    int success = 0;
    RcNativeCtx ctx = {0};
    ctx.maps.reuse = 1;
    ctx.count = h->count;
    slots[ST_SLOT_EXEC_CTX] = (int64_t)(uintptr_t)&ctx;
    ctx.invoke = (StencilTrampolineFn)image->mem;
    ctx.calls = image->calls;
    if (ctx.calls) ctx.memo = calloc(4096, sizeof(RcMemo));
    RcNativeLoop loops[_countof(ctx.loops)];
    ctx.loop_count = image->loop_count;
    for (unsigned i = 0; i < ctx.loop_count; i++) {
        loops[i] = *image->loops[i];
        ctx.loops[i] = &loops[i];
    }
    int64_t *scratch = NULL;
    if (h->arrays) {
        scratch = calloc(h->arrays * STENCIL_LOCAL_ARR_CAP, sizeof(int64_t));
        if (!scratch) goto done;
        ctx.lists.scratch = scratch;
        ctx.lists.count = h->arrays;
        ctx.lists.indices = indices;
        for (unsigned i = 0; i < h->arrays; i++) {
            ctx.owner[indices[i]] = (uint8_t)(i + 1);
            ctx.refs[i] = 1;
            ctx.lists.capacity[i] = STENCIL_LOCAL_ARR_CAP;
            slots[indices[i]] = (int64_t)(uintptr_t)(scratch + i * STENCIL_LOCAL_ARR_CAP);
        }
    }
    for (unsigned i = 0; i < h->nargs; ++i) {
        if (args[i].kind == 2 && !rc_text_arg(slots, args[i].slot, argv[args[i].index])) goto done;
    }
    uintptr_t breaker = 0;
    int64_t tag = ctx.invoke(image->mem + RC_ST_ENTRY, slots, &breaker);
    if (tag == 1) {
        if (snprintf(result->data, 336, "%" PRId64, slots[0]) < 0) goto done;
    }
    else if (tag == 2) {
        if (!rc_format_double(slots[0], result->data, -1)) goto done;
    }
    else if (tag == 3) {
        if (!output) memcpy(result->data, "None", 5);
        else if (!rc_output(data + fixed, output, h, owned, slots, result, binary)) goto done;
    }
    else if (tag == 5) memcpy(result->data, slots[0] ? "True" : "False", slots[0] ? 5 : 6);
    else goto done;
    if (stats) fprintf(stderr, "[recompyler] mode=%s instructions=%d fusion_groups=%u hits=1"
                       " simd_loops=%" PRIu64 " simd_items=%" PRIu64 "\n",
                       cold ? "native-cold" : "native-run", (int)h->length, image->groups,
                       ctx.simd_loops, ctx.simd_items);
    success = 1;
done:
    /* Lazy SIMD emission uses a per-call pointer table. Retain only the RX
       kernel, never a scalar, data pointer or failed allocation attempt. */
    for (unsigned i = 0; i < ctx.loop_count; i++) {
        if (loops[i].job.kernel && !image->loops[i]->job.kernel) {
            image->loops[i]->job.kernel = loops[i].job.kernel;
            image->loops[i]->attempted = 1;
        }
    }
    rc_st_vdict_release_all(&ctx.maps);
    rc_decimal_free(ctx.decimals);
    rc_wide_free(ctx.wide);
    rc_seq_free(ctx.sequences);
    for (int i = 0; i < ctx.lists.count; i++) free(ctx.lists.grown[i]);
    free(ctx.memo);
    free(scratch);
    return success;
}

static int rc_read_handle(HANDLE file, BYTE *output, DWORD limit, DWORD *length) {
    LARGE_INTEGER size;
    DWORD n = 0;
    int ok = GetFileType(file) == FILE_TYPE_DISK && GetFileSizeEx(file, &size) &&
             size.QuadPart >= 0 && size.QuadPart <= limit &&
             ReadFile(file, output, size.LowPart, &n, NULL) && n == size.LowPart;
    *length = n;
    return ok;
}

static int rc_read_file(const wchar_t *path, BYTE *output, DWORD limit, DWORD *length) {
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                              NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return 0;
    int ok = rc_read_handle(file, output, limit, length);
    CloseHandle(file);
    return ok;
}

static DWORD rc_read(const wchar_t *path, BYTE *output, DWORD limit) {
    DWORD size;
    return rc_read_file(path, output, limit, &size) ? size : 0;
}

static int rc_enabled(const wchar_t *key, wchar_t match) {
    wchar_t value[2];
    return GetEnvironmentVariableW(key, value, 2) == 1 && *value == match;
}

/* The planner can ask for one retry of the original command on a cache
   miss. It cannot supply instructions, a filename or replacement arguments. */
static int rc_pending_argc;
static wchar_t **rc_pending_argv;

static int rc_native_allowed(void) {
    if (rc_enabled(L"RECOMPYLER_STENCIL_CACHE", L'0') ||
        !IsProcessorFeaturePresent(PF_AVX2_INSTRUCTIONS_AVAILABLE)) return 0;
    const wchar_t *custom[] = {
        L"PYTHONPATH", L"PYTHONINSPECT", L"PYTHONOPTIMIZE", L"PYTHONIOENCODING",
        L"PYTHONWARNINGS", L"PYTHONPROFILEIMPORTTIME", L"PYTHONTRACEMALLOC",
        L"PYTHONVERBOSE", L"PYTHONDEVMODE", L"PYTHONDEBUG", L"PYTHONUNBUFFERED"
    };
    for (int i = 0; i < _countof(custom); i++)
        if (GetEnvironmentVariableW(custom[i], NULL, 0) > 1) return 0;
    return 1;
}

/* A plan is addressed by the compiler ABI and all source bytes, never by
   path or time. Only the resident worker retains verified plans. */
typedef struct {
    BYTE key[32];
    DATA_BLOB plain;
    DATA_BLOB dependencies;
    BYTE linked_key[32];
    RcNativeImage image;
    uint64_t used;
} RcPlan;

static void rc_plan_free(RcPlan *plan) {
    rc_image_free(&plan->image);
    if (plan->plain.pbData) LocalFree(plan->plain.pbData);
    if (plan->dependencies.pbData) LocalFree(plan->dependencies.pbData);
    memset(plan, 0, sizeof(*plan));
}

static DWORD rc_source_key(const wchar_t *file, BYTE *buffer, BYTE key[32]) {
    DWORD len = rc_read(file, buffer + 32, 262144);
    if (!len) return 0;
    memcpy(buffer, rc_native_abi, 32);
    return BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, buffer, len + 32, key, 32) == 0 ? len : 0;
}

#include "native_dependencies.h"

/* The cold planner transfers at most two disk handles for one synchronous retry.
   Check identity at the independently derived destination after publication.
   Replacements, unsupported filesystems and ordinary hits take the usual path. */
static HANDLE rc_published[2];

static void rc_release_published(void) {
    for (int i = 0; i < _countof(rc_published); ++i) {
        if (rc_published[i]) CloseHandle(rc_published[i]);
        rc_published[i] = NULL;
    }
}

static DWORD rc_read_recipe(const wchar_t *path, BYTE *buffer) {
    if (rc_published[0]) {
        HANDLE file = CreateFileW(path, FILE_READ_ATTRIBUTES,
                                  FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                                  NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
        if (file != INVALID_HANDLE_VALUE) {
            DWORD length = 0;
            FILE_ID_INFO expected, actual;
            if (GetFileInformationByHandleEx(file, FileIdInfo, &expected, sizeof(expected))) {
                for (int i = 0; i < _countof(rc_published); i++) {
                    HANDLE h = rc_published[i];
                    if (h && GetFileInformationByHandleEx(h, FileIdInfo, &actual, sizeof(actual)) &&
                        !memcmp(&expected, &actual, sizeof(actual)) &&
                        SetFilePointerEx(h, (LARGE_INTEGER){0}, NULL, FILE_BEGIN) &&
                        rc_read_handle(h, buffer, 262144, &length)) break;
                    length = 0;
                }
            }
            CloseHandle(file);
            if (length) return length;
        }
        /* A normal reader cannot coexist with our own open writer. */
        rc_release_published();
    }
    return rc_read(path, buffer, 262144);
}

static int rc_recipe_directory(wchar_t *path, DWORD capacity) {
    DWORD used = GetEnvironmentVariableW(L"RECOMPYLER_LIBRARY_CACHE", path, capacity);
    if (!used) {
        used = GetEnvironmentVariableW(L"RECOMPYLER_CACHE", path, capacity);
        if (!used) used = GetEnvironmentVariableW(L"LOCALAPPDATA", path, capacity);
        if (!used || used > 3900) return 0;
        wcscat_s(path, capacity, L"\\recompyler\\typed-run");
    }
    if (used > 3900) return 0;
    wcscat_s(path, capacity, L"\\native-run");
    return 1;
}

/* Only create directories while publishing a proven source plan. A path
   outside the bounded default layout can still use the full planner. */
static int rc_ensure_directory(wchar_t *path, unsigned depth) {
    DWORD attr = GetFileAttributesW(path);
    if (attr != INVALID_FILE_ATTRIBUTES) return (attr & FILE_ATTRIBUTE_DIRECTORY) != 0;
    wchar_t *part = wcsrchr(path, L'\\');
    if (!depth || !part || part == path || part[-1] == L':' || part[-1] == L'\\') return 0;
    *part = L'\0';
    int ok = rc_ensure_directory(path, depth - 1);
    *part = L'\\';
    return ok && (CreateDirectoryW(path, NULL) || GetLastError() == ERROR_ALREADY_EXISTS);
}

static int rc_recipe_path(wchar_t *path, DWORD capacity, BYTE key[32], int create) {
    if (!rc_recipe_directory(path, capacity)) return 0;
    if (create) {
        for (wchar_t *p = path; *p; ++p) if (*p == L'/') *p = L'\\';
        if (!rc_ensure_directory(path, 32)) return 0;
    }
    if (wcslen(path) + 66 > capacity) return 0;
    wcscat_s(path, capacity, L"\\");
    wchar_t *hex = path + wcslen(path);
    for (int i = 0; i < 32; ++i) swprintf_s(hex + 2*i, 3, L"%02x", key[i]);
    return 1;
}

static int rc_recipe_crypt(DATA_BLOB *input, BYTE key[32], int writing, DATA_BLOB *output) {
    HMODULE crypt = LoadLibraryExW(L"crypt32.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!crypt) return 0;
    BOOL ok = rc_st_recipe_crypt(crypt, input, key, writing, output);
    FreeLibrary(crypt);
    return ok;
}

static int rc_open_blob(BYTE *buffer, BYTE key[32], DATA_BLOB *result) {
    wchar_t path[4096];
    if (!rc_recipe_path(path, _countof(path), key, 0)) return 0;
    DATA_BLOB plain = {0}, input = {0};
    BYTE check[32];
    input.pbData = buffer;
    input.cbData = rc_read_recipe(path, buffer);
    if (!input.cbData) return 0;
    int valid = rc_recipe_crypt(&input, key, 0, &plain);
    if (!valid || plain.cbData <= 32 || BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0,
            plain.pbData + 32, plain.cbData - 32, check, 32) != 0 ||
        memcmp(plain.pbData, check, 32)) {
        if (plain.pbData) LocalFree(plain.pbData);
        return 0;
    }
    *result = plain;
    return 1;
}

/* The small directory record is authenticated under the driver's key.
   Instructions are independently sealed under the full graph key. Never
   install a partial record or discard an existing image on a failed lookup. */
static int rc_open_plan(BYTE *buffer, BYTE key[32], const wchar_t *script, RcPlan *plan) {
    RcPlan candidate = {0};
    memcpy(candidate.key, key, 32);
    if (!rc_open_blob(buffer, key, &candidate.plain)) return 0;
    if (candidate.plain.cbData >= 36 && !memcmp(candidate.plain.pbData + 32, "RPL1", 4)) {
        candidate.dependencies = candidate.plain;
        candidate.plain = (DATA_BLOB){0};
        if (!rc_graph_key(script, &candidate, buffer, candidate.linked_key) ||
            !rc_open_blob(buffer, candidate.linked_key, &candidate.plain)) {
            rc_plan_free(&candidate);
            return 0;
        }
    }
    rc_plan_free(plan);
    *plan = candidate;
    return 1;
}

#include "native_source.h"

/* Mirror _publish_recipe. The compiler supplies untrusted instruction
   data, never executable pages. Always reopen through rc_open_plan. */
static int rc_publish_source(BYTE key[32], DATA_BLOB plain) {
    wchar_t path[4096], tmp[4096];
    if (!rc_recipe_path(path, _countof(path), key, 1) || wcslen(path) + 36 > _countof(tmp)) return 0;
    if (plain.cbData <= 32 || BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0,
            plain.pbData + 32, plain.cbData - 32, plain.pbData, 32) != 0) return 0;
    DATA_BLOB blob = {0};
    if (!rc_recipe_crypt(&plain, key, 1, &blob)) return 0;
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    swprintf_s(tmp, _countof(tmp), L"%ls.%lu.%lld", path, GetCurrentProcessId(), now.QuadPart);
    HANDLE file = CreateFileW(tmp, GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    int ok = 0;
    if (file != INVALID_HANDLE_VALUE) {
        DWORD written = 0;
        ok = WriteFile(file, blob.pbData, blob.cbData, &written, NULL) && written == blob.cbData;
        if (!CloseHandle(file)) ok = 0;
        if (!ok || !MoveFileExW(tmp, path, MOVEFILE_REPLACE_EXISTING)) {
            DeleteFileW(tmp);
            ok = 0;
        }
    }
    LocalFree(blob.pbData);
    return ok;
}

static int rc_prepare_source(const wchar_t *file, BYTE *buffer, BYTE key[32], RcPlan *plan) {
    /* A failed lookup may have overwritten the source buffer with a partial
       blob. Read current source for the compiler and recheck after publish. */
    DWORD n = rc_source_key(file, buffer, key);
    RcPlan draft = {0};
    if (!n || !rf_plan(buffer + 32, n, &draft)) return 0;
    int published = rc_publish_source(key, draft.plain);
    rc_plan_free(&draft);
    return published && rc_source_key(file, buffer, key) && rc_open_plan(buffer, key, file, plan);
}

static int rc_run_plan(RcPlan *plan, int argc, wchar_t **argv, int stats, int cold, RcResult *result, int binary) {
    result->data = result->local;
    result->used = 0;
    result->capacity = RC_RESULT_SIZE;
    DATA_BLOB *plain = &plan->plain;
    if (plain->cbData == 33 && plain->pbData[32] == 0) {
        if (stats) fprintf(stderr, "[recompyler] native_plan=cached-unsupported\n");
        return 0;
    }
    int success = rc_execute(plain->pbData + 32, plain->cbData - 32, argc, argv,
                             stats, cold, &plan->image, result, binary);
    if (!success && stats && !cold) fprintf(stderr, "[recompyler] native_plan=guard-fallback\n");
    return success;
}

static int rc_native_run(int argc, wchar_t **argv, int cold) {
    if (argc < 2) return 0;
    int index = 2, stats = 0, enabled = rc_enabled(L"RECOMPYLER_NATIVE_RUN", L'1');
    if (wcscmp(argv[1], L"run")) {
        const wchar_t *ext = wcsrchr(argv[1], L'.');
        if (!enabled || !ext || _wcsicmp(ext, L".py") || argv[1][0] == L'-') return 0;
        index = 1;
    }
    while (index < argc && argv[index][0] == L'-') {
        if (!wcscmp(argv[index], L"--stats")) stats = 1;
        else if (!wcscmp(argv[index], L"--native")) enabled = 1;
        else if (wcscmp(argv[index], L"--engine-child")) return 0;
        index++;
    }
    if (!enabled || index == argc || !rc_native_allowed()) return 0;
    if (!cold) {
        rc_pending_argc = argc;
        rc_pending_argv = argv;
        /* The worker already missed this request in memory and on disk.
           A concurrent publication can cost us a redundant compile, never
           authorize execution. The planner reads the current source and
           the cold retry below rechecks all inputs and sealed files. */
        if (index == 4 && !wcscmp(argv[1], L"run") && !wcscmp(argv[2], L"--native") &&
            !wcscmp(argv[3], L"--engine-child")) return 0;
    }
    BYTE *buffer = malloc(262144 + 32), key[32];
    if (!buffer) return 0;
    RcPlan plan = {0};
    int readable = rc_source_key(argv[index], buffer, key) != 0;
    int found = readable && rc_open_plan(buffer, key, argv[index], &plan);
    if (!cold && readable && !found && rc_prepare_source(argv[index], buffer, key, &plan)) {
        if (stats) fprintf(stderr, "[recompyler] native_plan=saved frontend=source\n");
        found = cold = 1;
    }
    if (cold) rc_release_published();
    free(buffer);
    if (!found) return 0;
    rc_pending_argc = 0;
    RcResult result;
    int success = rc_run_plan(&plan, argc - index, argv + index, stats, cold, &result, 0);
    if (success) puts(result.data);
    rc_result_free(&result);
    rc_plan_free(&plan);
    return success;
}

__declspec(dllexport) int recompyler_plan_pending_v1(void) {
    return rc_pending_argc != 0;
}

__declspec(dllexport) int recompyler_launch_prepared_v1(void) {
    int argc = rc_pending_argc;
    rc_pending_argc = 0;
    if (!argc || !rc_native_run(argc, rc_pending_argv, 1)) return 0;
    return fflush(stdout) == 0 && !ferror(stdout) ? 1 : -1;
}

__declspec(dllexport) int recompyler_launch_prepared_v2(HANDLE first, HANDLE second) {
    rc_published[0] = first;
    rc_published[1] = second;
    int status = recompyler_launch_prepared_v1();
    rc_release_published();  /* early opt-out before lookup */
    return status;
}
