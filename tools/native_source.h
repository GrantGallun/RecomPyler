/* Closed integer source reader. Emit only checked RcRow instructions.
   No imports beyond sys, callbacks or visible effects before the final print. */
#include "native_source_ops.h"

enum { RF_LIMIT = 2048, RF_SAME = 65535, RF_MAX_DEPTH = 20 };

/* First token on a physical line carries the indentation. Other tokens
   use RF_SAME. The zero sentinel is a dedent to module scope. Reject tabs,
   continuations, comments (including coding cookies) and non-ASCII bytes. */
typedef struct {
    const BYTE *s;
    unsigned len, indent;
} RfToken;

typedef struct {
    RfToken name;
    int slot;
} RfVar;

typedef struct {
    RfToken name, formal[16];
    int arity, body, end, active, calls, generator;
} RfFunc;

/* Sequence references never enter scalar arithmetic. A view names a
   private, immutable owner and two adjacent slots for [start, stop).
   The slots capture the bounds when the view is created. */
/* RF_ROWS uses its own slot pair for construction, owner for the flat
   integer array and bounds for an array of cumulative row offsets.
   A repeated table names the original table and a single period length.
   No row pointers enter the plan. */
enum RfKind { RF_INT, RF_BOOL, RF_NONE, RF_SET_SIZE, RF_OWNER, RF_VIEW, RF_ROWS, RF_REPEATED, RF_RANGE, RF_STRIDE };
typedef struct {
    enum RfKind kind;
    int owner, bounds;
} RfValue;

typedef struct {
    RfToken tokens[RF_LIMIT + 1];
    RfVar vars[STENCIL_MAX_SLOTS];
    RfValue values[STENCIL_MAX_SLOTS];
    uint32_t arrays[STENCIL_MAX_LOCAL_ARRS];
    RfFunc funcs[16];
    int set_depth, set_slots[STENCIL_MAX_VDICTS];
    int at, count, scope, nvars, nfuncs, depth, has_sys;
    unsigned proved;
    RcHeader h;
    RcInput args[STENCIL_MAX_ARGS];
    RcRow rows[STENCIL_MAX_INSTS];
} RfParser;

static int rf_is(RfToken t, const char *s) { return t.len == strlen(s) && !memcmp(t.s, s, t.len); }

static int rf_eq(RfToken a, RfToken b) { return a.len == b.len && !memcmp(a.s, b.s, a.len); }

static int rf_letter(BYTE c) { return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '_'; }

static int rf_digit(BYTE c) { return c >= '0' && c <= '9'; }

static int rf_lex(RfParser *p, const BYTE *s, size_t n) {
    unsigned indent = 0;
    const BYTE *end = s + n;
    while (s < end) {
        if (*s == '\r' || *s == '\n') {
            if (*s == '\r' && (s + 1 == end || s[1] != '\n')) return 0;
            indent = 0;
            ++s;
            continue;
        }
        if (*s == ' ') {
            if (indent != RF_SAME && ++indent > 256) return 0;
            ++s;
            continue;
        }
        if (p->count >= RF_LIMIT) return 0;
        const BYTE *first = s++;
        if (rf_letter(*first)) {
            while (s < end && (rf_letter(*s) || rf_digit(*s))) ++s;
        } else if (rf_digit(*first)) {
            while (s < end && rf_digit(*s)) ++s;
            if ((*first == '0' && s - first > 1) || s - first > 19 || (s < end && rf_letter(*s)))
                return 0;
        } else {
            if (!*first || !strchr("+-*/%|&^~<>=.,:()[]", *first)) return 0;
            if (s < end && *s == *first && strchr("/<>", *first)) ++s;
            if (s < end && *s == '=' && strchr("+-*/%|&^<>", *first)) ++s;
        }
        if (s - first > 128) return 0;
        p->tokens[p->count++] = (RfToken){first, (unsigned)(s - first), indent};
        indent = RF_SAME;
    }
    return p->count && p->tokens[0].indent == 0;
}

static RfToken rf_peek(RfParser *p) { return p->tokens[p->at]; }

static int rf_take(RfParser *p, const char *s) {
    if (!rf_is(rf_peek(p), s)) return 0;
    ++p->at;
    return 1;
}

static int rf_match(RfParser *p, const char *s) { return rf_peek(p).indent == RF_SAME && rf_take(p, s); }

static int rf_name(RfToken t) {
    if (!t.len || !rf_letter(t.s[0])) return 0;
    /* Special module bindings can change name resolution in later calls. */
    if (t.len >= 2 && t.s[0] == '_' && t.s[1] == '_') return 0;
    for (unsigned i = 0; i < _countof(rf_reserved); ++i)
        if (rf_is(t, rf_reserved[i])) return 0;
    return 1;
}

static int rf_function(RfParser *p, RfToken name) {
    for (int i = 0; i < p->nfuncs; ++i)
        if (rf_eq(p->funcs[i].name, name)) return i;
    return -1;
}

static int rf_lookup(RfParser *p, RfToken name) {
    for (int i = p->nvars - 1; i >= p->scope; --i)
        if (rf_eq(p->vars[i].name, name)) return p->vars[i].slot;
    return -1;
}

static int rf_slot(RfParser *p) { return p->h.count < STENCIL_MAX_SLOTS ? (int)p->h.count++ : -1; }

static int rf_bind(RfParser *p, RfToken name) {
    if (!rf_name(name) || rf_function(p, name) >= 0) return -1;
    int slot = rf_lookup(p, name);
    if (slot >= 0) return p->values[slot].kind == RF_INT ? slot : -1;
    if (p->nvars >= STENCIL_MAX_SLOTS || (slot = rf_slot(p)) < 0) return -1;
    p->vars[p->nvars++] = (RfVar){name, slot};
    return slot;
}

static int rf_emit(RfParser *p, int op, int a, int b, int dst, uint64_t imm, int target) {
    if (p->h.length >= STENCIL_MAX_INSTS || a < 0 || b < 0 || dst < 0 || target < 0) return 0;
    p->rows[p->h.length++] = (RcRow){op, a * 8, b * 8, dst * 8, imm, target};
    return 1;
}

static int rf_const(RfParser *p, int64_t n) {
    int dst = rf_slot(p);
    return rf_emit(p, ST_CONST_I64, 0, 0, dst, (uint64_t)n, 0) ? dst : -1;
}

static int rf_number(RfToken t, int64_t *v) {
    if (!t.len || !rf_digit(t.s[0])) return 0;
    *v = 0;
    for (unsigned i = 0; i < t.len; ++i) {
        int d = t.s[i] - '0';
        if (*v > (INT64_MAX - d) / 10) return 0;
        *v = *v * 10 + d;
    }
    return 1;
}

static int rf_expr(RfParser *p, int level);

static int rf_scalar(RfParser *p, int v) {
    return v >= 0 && p->values[v].kind <= RF_BOOL;
}

static int rf_sequence(RfParser *p, int v) {
    return v >= 0 && p->values[v].kind >= RF_OWNER;
}

static int rf_integer(RfParser *p) {
    int v = rf_expr(p, 1);
    return rf_scalar(p, v) ? v : -1;
}

/* A new binding may share a read-only value. No owner, view or boolean
   may replace an existing binding, even in a loop that never runs. */
static int rf_assign(RfParser *p, RfToken name, int v) {
    if (v < 0) return 0;
    if (p->values[v].kind == RF_INT)
        return rf_emit(p, ST_MOV, v, 0, rf_bind(p, name), 0, 0);
    if (p->nvars >= STENCIL_MAX_SLOTS || rf_lookup(p, name) >= 0 || rf_function(p, name) >= 0)
        return 0;
    p->vars[p->nvars++] = (RfVar){name, v};
    return 1;
}

enum RfBlock { RF_MODULE, RF_FUNCTION, RF_FOR };
/* Positive consumers use the same IDs as reductions of a private view.
   Zero is an ordinary call. A generator must have one immediate consumer. */
enum RfBuild { RF_CONSTRUCT = -1, RF_BRACKET = -2, RF_BYTES = -3, RF_SET = -4 };

static int rf_block(RfParser *p, unsigned indent, enum RfBlock body);
static int rf_collection(RfParser *p, int mode, int split, int end);

/* Bind actuals in evaluation order before entering the local scope. Each
   inlined call gets fresh slots. Global data, recursion and free captures
   are outside this grammar. Any failed proof discards the entire parser. */
static int rf_call(RfParser *p, RfFunc *f, int consumer) {
    int args[16];
    if (f->active || f->generator != (consumer != 0) || !rf_match(p, "(")) return -1;
    for (int i = 0; i < f->arity; ++i) {
        if (i && !rf_match(p, ",")) return -1;
        if ((args[i] = rf_expr(p, 1)) < 0) return -1;
    }
    if (!rf_match(p, ")")) return -1;
    int resume = p->at, scope = p->scope, here = p->nvars;
    p->scope = here;
    for (int i = 0; i < f->arity; ++i)
        if (!rf_assign(p, f->formal[i], args[i])) return -1;
    f->active = 1;
    p->at = f->body;
    int result = consumer ? rf_collection(p, consumer, f->body, f->end)
                          : rf_block(p, rf_peek(p).indent, RF_FUNCTION);
    if (result < 0 || p->at != f->end) return -1;
    ++f->calls;
    f->active = 0;
    p->at = resume;
    p->scope = scope;
    p->nvars = here;
    return result;
}

/* Both range limits must be captured before binding the target. The
   same pair feeds integer iteration and the checked range constructor. */
static int rf_range(RfParser *p, int *step) {
    if (!rf_match(p, "range") || !rf_match(p, "(")) return -1;
    int first = rf_integer(p), bounds = rf_slot(p), stop = rf_slot(p);
    if (first < 0 || stop < 0) return -1;
    if (rf_match(p, ",")) {
        if (!rf_emit(p, ST_MOV, first, 0, bounds, 0, 0)) return -1;
        first = rf_integer(p);
    } else if (!rf_emit(p, ST_CONST_I64, 0, 0, bounds, 0, 0))
        return -1;
    if (!rf_emit(p, ST_MOV, first, 0, stop, 0, 0)) return -1;
    if (step) {
        *step = -1;
        if (rf_match(p, ",") && (*step = rf_integer(p)) < 0) return -1;
    }
    return rf_match(p, ")") ? bounds : -1;
}

static int rf_owner(RfParser *p) {
    if (p->h.arrays >= STENCIL_MAX_LOCAL_ARRS) return -1;
    int base = rf_slot(p);
    if (rf_slot(p) < 0) return -1;
    p->arrays[p->h.arrays++] = (uint32_t)base;
    p->values[base] = (RfValue){RF_OWNER, base, -1};
    return base;
}

/* Snapshot a freshly built integer row before the next iteration reuses
   its scratch storage. An empty outer range has no accessible row numbers.
   On the first actual iteration reset both arrays, even inside a loop. */
static int rf_store_row(RfParser *p, int base, int index, int row) {
    int data = rf_owner(p), offsets = rf_owner(p);
    int zero = rf_const(p, 0), one = rf_const(p, 1);
    if (data < 0 || offsets < 0 ||
        !rf_emit(p, ST_BR_INE, index, zero, 0, 0, p->h.length + 3) ||
        !rf_emit(p, ST_CALL_HELPER, data, zero, zero, ST_HELPER_LOCAL_FILL, 0) ||
        !rf_emit(p, ST_CALL_HELPER, offsets, one, zero, ST_HELPER_LOCAL_FILL, 0)) return 0;
    int cur = rf_const(p, 0), i = rf_slot(p), item = rf_slot(p);
    int head = p->h.length;
    if (!rf_emit(p, ST_RANGE_NEXT, cur, row + 1, i, 0, 0) ||
        !rf_emit(p, ST_POLL_BREAKER, 0, 0, 0, 0, 0) ||
        !rf_emit(p, ST_ARR_LOAD, row, i, item, 0, 0) ||
        !rf_emit(p, ST_CALL_HELPER, data, item, 0, ST_HELPER_LOCAL_APPEND, 0) ||
        !rf_emit(p, ST_JMP, 0, 0, 0, 0, head)) return 0;
    p->rows[head].target = p->h.length;
    p->values[base] = (RfValue){RF_ROWS, data, offsets};
    return rf_emit(p, ST_CALL_HELPER, offsets, data + 1, 0, ST_HELPER_LOCAL_APPEND, 0);
}

static int rf_check_bounds(RfParser *p, int value, int low, int high) {
    int lo = rf_const(p, low), hi = rf_const(p, high);
    return rf_emit(p, ST_BR_ILT, value, lo, 0, 0, p->h.length + 2) &&
           rf_emit(p, ST_BR_ILE, value, hi, 0, 0, p->h.length + 2) &&
           rf_emit(p, ST_DEOPT, 0, 0, 0, 0, 0);
}

/* Bound materialization of lazy ranges. Keep the type distinct so that
   e.g. range(...) * n still fails in Python. Eager list and tuple
   construction already requires allocating the result in Python. */
static int rf_range_owner(RfParser *p, int bounds, int step, int limit) {
    if (bounds < 0) return -1;
    if (step < 0) step = rf_const(p, 1);
    int base = rf_owner(p);
    if (base < 0) return -1;
    if (limit) {
        int width = rf_slot(p);
        if (!rf_emit(p, ST_ISUB, bounds + 1, bounds, width, 0, 0) ||
            !rf_check_bounds(p, width, -limit, limit)) return -1;
        p->values[base].kind = RF_RANGE;
    }
    return rf_emit(p, ST_CALL_HELPER, base, bounds, step, ST_HELPER_LOCAL_RANGE, 0) ? base : -1;
}

/* Find only the for belonging to this argument, never an inner generator. */
static int rf_split(RfParser *p) {
    int depth = 0;
    for (int at = p->at; p->tokens[at].indent == RF_SAME; ++at) {
        RfToken t = p->tokens[at];
        if (!depth && rf_is(t, "for")) return at;
        if (rf_is(t, "(") || rf_is(t, "[")) ++depth;
        if ((rf_is(t, ")") || rf_is(t, "]")) && --depth < 0) break;
    }
    return -1;
}

static int rf_length(RfParser *p, int base);

/* Map an already checked logical index onto its private owner. All
   consumers share the same first/count/step convention for strides. */
static int rf_position(RfParser *p, int base, int index) {
    RfValue seq = p->values[base];
    if (seq.kind != RF_VIEW && seq.kind != RF_STRIDE) return index;
    int pos = rf_slot(p);
    if (seq.kind == RF_STRIDE) {
        if (!rf_emit(p, ST_IMUL, index, seq.bounds + 2, pos, 0, 0)) return -1;
        index = pos;
    }
    return rf_emit(p, ST_IADD, seq.bounds, index, pos, 0, 0) ? pos : -1;
}

/* Only cardinality can escape a private set construction. Keep it
   distinct from an integer until len consumes it. Reuse one map per
   nesting depth, including across different sites in the same frame. */
static int rf_set_size(RfParser *p, int handle) {
    int size = rf_slot(p);
    if (size < 0) return -1;
    p->values[size].kind = RF_SET_SIZE;
    if (handle < 0) return rf_emit(p, ST_CONST_I64, 0, 0, size, 0, 0) ? size : -1;
    --p->set_depth;
    return rf_emit(p, ST_CALL_HELPER, handle, 0, size, ST_HELPER_VDICT_LEN, 0) ? size : -1;
}

static int rf_zero_bytes(RfParser *p, int count) {
    int base = rf_owner(p), zero = rf_const(p, 0);
    if (!rf_check_bounds(p, count, 0, RC_SEQ_MAX_ITEMS)) return -1;
    return rf_emit(p, ST_CALL_HELPER, base, count, zero, ST_HELPER_LOCAL_FILL, 0) ? base : -1;
}

/* All constructors and reductions use the same logical input walk.
   Bytes and bytearray share an integer owner only while private and
   read-only. Even an unused result must validate every input item. */
static int rf_collection(RfParser *p, int mode, int split, int end) {
    int expr = p->at, mapped = split >= 0, reduce = mode > 0 || mode == RF_SET;
    RfToken name = {0};
    if (!mapped && (mode == RF_BRACKET || mode > 0)) return -1;
    if ((mode == RF_SET || mode == RF_BYTES) && rf_match(p, ")"))
        return mode == RF_SET ? rf_set_size(p, -1) : rf_zero_bytes(p, rf_const(p, 0));
    if (mapped) {
        if (end && !rf_is(rf_peek(p), "for")) return -1;
        p->at = split + 1;
        name = rf_peek(p);
        if (name.indent != RF_SAME || !rf_name(name) || rf_function(p, name) >= 0) return -1;
        ++p->at;
        if (!rf_match(p, "in")) return -1;
    }
    int base = -1, source = -1, direct = -1;
    if (rf_is(rf_peek(p), "range")) {
        int step, bounds = rf_range(p, &step);
        if (bounds < 0) return -1;
        /* A scalar consumer needs only the two captured range bounds.
           In particular, a truth test may stop after a single item. */
        if (mode > 0 && step < 0) direct = bounds;
        else {
            int limit = reduce || mode == RF_BYTES ? RC_SEQ_MAX_ITEMS : 0;
            base = source = rf_range_owner(p, bounds, step, limit);
            if (base >= 0 && mode == RF_BYTES) p->values[base].kind = RF_OWNER;
        }
    } else {
        int v = rf_expr(p, 1);
        if (v < 0) return -1;
        if (mode == RF_BYTES && !mapped && rf_scalar(p, v))
            return rf_match(p, ")") ? rf_zero_bytes(p, v) : -1;
        RfValue seq = p->values[v];
        int view = seq.kind == RF_VIEW || seq.kind == RF_STRIDE;
        if (seq.kind != RF_OWNER && seq.kind != RF_RANGE && !view) return -1;
        if (view && !mapped && mode == RF_CONSTRUCT) return rf_match(p, ")") ? v : -1;
        base = reduce ? v : rf_owner(p);
        if (reduce) {
            source = v;
        } else if (view) {
            source = v;
            int n = rf_length(p, v), zero = rf_const(p, 0);
            if (!rf_emit(p, ST_CALL_HELPER, base, n, zero, ST_HELPER_LOCAL_FILL, 0)) return -1;
        } else {
            source = base;
            if (!rf_emit(p, ST_CALL_HELPER, base, v, 0, ST_HELPER_LOCAL_COPY, 0)) return -1;
        }
    }
    if (direct < 0 && base < 0) return -1;
    if (end) {
        /* Accept exactly one for suite containing one yield. Parse its
           expression below, with the induction variable already bound. */
        if (!rf_match(p, ":") || rf_peek(p).indent == RF_SAME ||
            rf_peek(p).indent <= p->tokens[split].indent || !rf_take(p, "yield")) return -1;
        expr = p->at;
    } else if (!rf_match(p, mode == RF_BRACKET ? "]" : ")")) return -1;
    if (!mapped && mode == RF_CONSTRUCT) return base;
    int stop = direct >= 0 ? direct + 1 : rf_length(p, base);
    int result = base, zero = -1;
    int truth = mode == RC_NATIVE_ALL || mode == RC_NATIVE_ANY;
    int extrema = mode == RC_NATIVE_MIN || mode == RC_NATIVE_MAX;
    if (mode > 0) {
        result = rf_const(p, mode == RC_NATIVE_ALL);
        if (result < 0) return -1;
        /* The shared extremum update keeps its nonempty flag in A+1. */
        if (extrema && rf_const(p, 0) < 0) return -1;
        if (extrema || truth) zero = rf_const(p, 0);
    }
    if (mode == RF_SET) {
        if (p->set_depth == STENCIL_MAX_VDICTS) return -1;
        int *slot = &p->set_slots[p->set_depth++];
        if (!*slot) *slot = rf_slot(p) + 1;
        result = *slot - 1;
        if (!rf_emit(p, ST_CALL_HELPER, 0, 0, result, ST_HELPER_VSET_NEW, 0)) return -1;
    }
    int resume = end ? end : p->at, cur = direct >= 0 ? direct : rf_const(p, 0);
    int index = rf_slot(p), item = direct >= 0 ? index : rf_slot(p);
    int head = p->h.length;
    if (p->nvars >= STENCIL_MAX_SLOTS ||
        !rf_emit(p, ST_RANGE_NEXT, cur, stop, index, 0, 0) ||
        !rf_emit(p, ST_POLL_BREAKER, 0, 0, 0, 0, 0)) return -1;
    if (direct < 0) {
        int pos = rf_position(p, source, index);
        if (!rf_emit(p, ST_ARR_LOAD, p->values[source].owner, pos, item, 0, 0)) return -1;
    }
    int first = p->h.count, value = item;
    if (mapped) {
        p->vars[p->nvars++] = (RfVar){name, item};
        p->at = expr;
        value = rf_expr(p, 1);
        if (value < 0 || p->at != (end ? end : split)) return -1;
        --p->nvars;
        p->at = resume;
    }
    if (reduce && !rf_scalar(p, value)) return -1;
    if (truth) {
        /* Continue only for a neutral item. The first decisive value
           leaves the loop before evaluating any later expression. */
        int all = mode == RC_NATIVE_ALL;
        if (!rf_emit(p, all ? ST_BR_INE : ST_BR_IEQ, value, zero, 0, 0, head) ||
            !rf_emit(p, ST_CONST_I64, 0, 0, result, !all, 0)) return -1;
        p->values[result].kind = RF_BOOL;
    } else if (extrema) {
        if (!rf_emit(p, mode == RC_NATIVE_MIN ? ST_IMIN_ACC : ST_IMAX_ACC, result, value, 0, 0, 0))
            return -1;
        p->values[result].kind = p->values[value].kind;
    } else if (mode == RF_SET) {
        if (!rf_emit(p, ST_CALL_HELPER, result, value, 0, ST_HELPER_VSET_ADD, 0)) return -1;
    } else if (mode == RC_NATIVE_SUM) {
        if (!rf_emit(p, ST_IADD, result, value, result, 0, 0)) return -1;
    } else if (mode == RF_BYTES || p->values[value].kind == RF_INT) {
        if (mode == RF_BYTES && (!rf_scalar(p, value) || !rf_check_bounds(p, value, 0, 255))) return -1;
        if (!rf_emit(p, ST_ARR_STORE, base, index, value, 0, 0)) return -1;
    } else if (value < first || p->values[value].kind != RF_OWNER ||
               !rf_store_row(p, base, index, value)) return -1;
    if (!truth && !rf_emit(p, ST_JMP, 0, 0, 0, 0, head)) return -1;
    p->rows[head].target = p->h.length;
    if (extrema && (!rf_emit(p, ST_BR_INE, result + 1, zero, 0, 0, p->h.length + 2) ||
                    !rf_emit(p, ST_DEOPT, 0, 0, 0, 0, 0))) return -1;
    return mode == RF_SET ? rf_set_size(p, result) : result;
}

static int rf_repeat(RfParser *p, int seq, int copies) {
    RfValue src = p->values[seq];
    if ((src.kind != RF_OWNER && src.kind != RF_ROWS) || !rf_scalar(p, copies)) return -1;
    if (src.kind == RF_ROWS) {
        /* Snapshot before any later reassignment. Nonpositive repetition
           must also suppress the first pass, including any failing load. */
        int count = rf_slot(p), length = rf_slot(p), period = rf_slot(p);
        int zero = rf_const(p, 0);
        if (!rf_emit(p, ST_MOV, zero, 0, count, 0, 0) ||
            !rf_emit(p, ST_MOV, zero, 0, period, 0, 0) ||
            !rf_emit(p, ST_BR_ILE, copies, zero, 0, 0, p->h.length + 3) ||
            !rf_emit(p, ST_MOV, copies, 0, count, 0, 0) ||
            !rf_emit(p, ST_MOV, seq + 1, 0, period, 0, 0) ||
            !rf_emit(p, ST_IMUL, period, count, length, 0, 0)) return -1;
        /* A virtual table must not bypass an impossible allocation.
           Above the normal private sequence budget, replay in Python. */
        int limit = rf_const(p, RC_SEQ_MAX_ITEMS);
        if (!rf_emit(p, ST_BR_ILE, length, limit, 0, 0, p->h.length + 2) ||
            !rf_emit(p, ST_DEOPT, 0, 0, 0, 0, 0)) return -1;
        p->values[count] = (RfValue){RF_REPEATED, seq, period};
        return count;
    }
    int base = rf_owner(p);
    if (base < 0) return -1;
    return rf_emit(p, ST_CALL_HELPER, base, seq, copies, RC_NATIVE_REPEAT, 0) ? base : -1;
}

/* Explicit negative bounds count from the end before clipping. Omitted
   endpoints never come here, especially the reverse stop sentinel -1. */
static int rf_clip(RfParser *p, int v, int length, int zero, int low, int high, int dst) {
    if (!rf_emit(p, ST_MOV, v, 0, dst, 0, 0)) return 0;
    int nonnegative = p->h.length;
    if (!rf_emit(p, ST_BR_IGE, dst, zero, 0, 0, 0) ||
        !rf_emit(p, ST_IADD, dst, length, dst, 0, 0) ||
        !rf_emit(p, ST_BR_IGE, dst, low, 0, 0, p->h.length + 2) ||
        !rf_emit(p, ST_MOV, low, 0, dst, 0, 0)) return 0;
    p->rows[nonnegative].target = p->h.length;
    return rf_emit(p, ST_BR_ILE, dst, high, 0, 0, p->h.length + 2) &&
           rf_emit(p, ST_MOV, high, 0, dst, 0, 0);
}

/* Iteration already supplies a position in one period. Explicit indexing
   must first check the logical length and map into that same period. */
static int rf_row_view(RfParser *p, int base, int index) {
    RfValue rows = p->values[base];
    int next = rf_slot(p), one = rf_const(p, 1);
    int lo = rf_slot(p), hi = rf_slot(p);
    if (!rf_emit(p, ST_ARR_LOAD, rows.bounds, index, lo, 0, 0) ||
        !rf_emit(p, ST_IADD, index, one, next, 0, 0) ||
        !rf_emit(p, ST_ARR_LOAD, rows.bounds, next, hi, 0, 0)) return -1;
    p->values[lo] = (RfValue){RF_VIEW, rows.owner, lo};
    return lo;
}

static int rf_length(RfParser *p, int base) {
    if (p->values[base].kind != RF_VIEW) return base + 1;
    int pair = p->values[base].bounds, dst = rf_slot(p);
    return rf_emit(p, ST_ISUB, pair + 1, pair, dst, 0, 0) ? dst : -1;
}

/* A row or slice must reject an invalid index even when the adjacent
   element exists in the flat owner. Translate only after checking both
   ends against the logical length. The owner load remains checked. */
static int rf_relative(RfParser *p, int base, int index) {
    int length = rf_length(p, base), zero = rf_const(p, 0), pos = rf_slot(p);
    if (!rf_emit(p, ST_MOV, index, 0, pos, 0, 0) ||
        !rf_emit(p, ST_BR_IGE, pos, zero, 0, 0, p->h.length + 2) ||
        !rf_emit(p, ST_IADD, pos, length, pos, 0, 0) ||
        !rf_emit(p, ST_BR_ILT, pos, zero, 0, 0, p->h.length + 2) ||
        !rf_emit(p, ST_BR_ILT, pos, length, 0, 0, p->h.length + 2) ||
        !rf_emit(p, ST_DEOPT, 0, 0, 0, 0, 0)) return -1;
    return pos;
}

/* Normalize a signed slice in logical coordinates, then compose it with
   the parent. The count is max(0, 1 + (stop-start-sign) // step).
   This avoids negating INT64_MIN or adding a large step to an endpoint.
   Empty and singleton views never need a composed stride. */
static int rf_stride(RfParser *p, int base, int lo, int hi, int step, int n, int zero) {
    int first = rf_slot(p), count = rf_slot(p), stride = rf_slot(p);
    int one = rf_const(p, 1), sign = rf_slot(p), low = rf_slot(p), high = rf_slot(p);
    int stop = rf_slot(p);
    if (stop < 0 || one < 0 || step < 0) return -1;
    int reverse = p->h.length;
    if (!rf_emit(p, ST_BR_ILT, step, zero, 0, 0, 0) ||
        !rf_emit(p, ST_BR_INE, step, zero, 0, 0, p->h.length + 2) ||
        !rf_emit(p, ST_DEOPT, 0, 0, 0, 0, 0) ||
        !rf_emit(p, ST_MOV, one, 0, sign, 0, 0) ||
        !rf_emit(p, ST_MOV, zero, 0, low, 0, 0) ||
        !rf_emit(p, ST_MOV, n, 0, high, 0, 0) ||
        (lo < 0 && !rf_emit(p, ST_MOV, low, 0, first, 0, 0)) ||
        (hi < 0 && !rf_emit(p, ST_MOV, high, 0, stop, 0, 0))) return -1;
    int forward = p->h.length;
    if (!rf_emit(p, ST_JMP, 0, 0, 0, 0, 0)) return -1;
    p->rows[reverse].target = p->h.length;
    if (!rf_emit(p, ST_INEG, one, 0, sign, 0, 0) ||
        !rf_emit(p, ST_MOV, sign, 0, low, 0, 0) ||
        !rf_emit(p, ST_ISUB, n, one, high, 0, 0) ||
        (lo < 0 && !rf_emit(p, ST_MOV, high, 0, first, 0, 0)) ||
        (hi < 0 && !rf_emit(p, ST_MOV, low, 0, stop, 0, 0))) return -1;
    p->rows[forward].target = p->h.length;
    if ((lo >= 0 && !rf_clip(p, lo, n, zero, low, high, first)) ||
        (hi >= 0 && !rf_clip(p, hi, n, zero, low, high, stop)) ||
        !rf_emit(p, ST_ISUB, stop, first, count, 0, 0) ||
        !rf_emit(p, ST_ISUB, count, sign, count, 0, 0) ||
        !rf_emit(p, ST_IFLOORDIV, count, step, count, 0, 0) ||
        !rf_emit(p, ST_IADD, count, one, count, 0, 0) ||
        !rf_emit(p, ST_MOV, one, 0, stride, 0, 0) ||
        !rf_emit(p, ST_BR_IGT, count, zero, 0, 0, p->h.length + 4) ||
        !rf_emit(p, ST_MOV, zero, 0, count, 0, 0) ||
        !rf_emit(p, ST_MOV, zero, 0, first, 0, 0)) return -1;
    int empty = p->h.length;
    if (!rf_emit(p, ST_JMP, 0, 0, 0, 0, 0)) return -1;
    RfValue seq = p->values[base];
    int pos = rf_position(p, base, first);
    if ((pos != first && !rf_emit(p, ST_MOV, pos, 0, first, 0, 0)) ||
        !rf_emit(p, ST_BR_IEQ, count, one, 0, 0, p->h.length + 2)) return -1;
    if (seq.kind == RF_STRIDE) {
        if (!rf_emit(p, ST_IMUL, seq.bounds + 2, step, stride, 0, 0)) return -1;
    } else if (!rf_emit(p, ST_MOV, step, 0, stride, 0, 0)) return -1;
    p->rows[empty].target = p->h.length;
    p->values[first] = (RfValue){RF_STRIDE, seq.owner, first};
    return first;
}

/* None is a sentinel only in a slice component. It is not a scalar,
   an iterable, or a valid index. A failed parse always declines. */
static int rf_component(RfParser *p, int *value) {
    *value = -1;
    if (rf_is(rf_peek(p), ":") || rf_is(rf_peek(p), "]")) return 1;
    int v = rf_expr(p, 1);
    if (v < 0) return 0;
    if (p->values[v].kind == RF_NONE) return 1;
    if (!rf_scalar(p, v)) return 0;
    *value = v;
    return 1;
}

static int rf_subscript(RfParser *p, int base) {
    if (!rf_sequence(p, base)) return -1;
    RfValue seq = p->values[base];
    int lo, hi, step = -1;
    if (!rf_component(p, &lo)) return -1;
    if (lo >= 0 && rf_match(p, "]")) {
        if (seq.kind == RF_ROWS || seq.kind == RF_REPEATED) {
            lo = rf_relative(p, base, lo);
            if (seq.kind == RF_REPEATED) {
                if (!rf_emit(p, ST_IMOD, lo, seq.bounds, lo, 0, 0)) return -1;
                base = seq.owner;
            }
            return rf_row_view(p, base, lo);
        }
        if (seq.kind == RF_VIEW || seq.kind == RF_STRIDE)
            lo = rf_position(p, base, rf_relative(p, base, lo));
        int dst = rf_slot(p);
        return rf_emit(p, ST_ARR_LOAD, seq.owner, lo, dst, 0, 0) ? dst : -1;
    }
    if (seq.kind == RF_ROWS || seq.kind == RF_REPEATED || !rf_match(p, ":")) return -1;
    int zero = rf_const(p, 0), length = rf_length(p, base);
    if (zero < 0 || length < 0) return -1;
    if (!rf_component(p, &hi)) return -1;
    if (rf_match(p, ":")) {
        if (rf_peek(p).indent == RF_SAME && rf_is(rf_peek(p), "1") &&
            rf_is(p->tokens[p->at + 1], "]")) ++p->at;
        else if (!rf_component(p, &step)) return -1;
    }
    if (!rf_match(p, "]")) return -1;
    if (step >= 0 || seq.kind == RF_STRIDE)
        return rf_stride(p, base, lo, hi, step < 0 ? rf_const(p, 1) : step, length, zero);
    int start = rf_slot(p), stop = rf_slot(p);
    if (!rf_clip(p, lo < 0 ? zero : lo, length, zero, zero, length, start) ||
        !rf_clip(p, hi < 0 ? length : hi, length, zero, zero, length, stop) ||
        !rf_emit(p, ST_BR_IGE, stop, start, 0, 0, p->h.length + 2) ||
        !rf_emit(p, ST_MOV, start, 0, stop, 0, 0)) return -1;
    if (seq.kind == RF_VIEW &&
        (!rf_emit(p, ST_IADD, start, seq.bounds, start, 0, 0) ||
         !rf_emit(p, ST_IADD, stop, seq.bounds, stop, 0, 0))) return -1;
    p->values[start] = (RfValue){RF_VIEW, seq.owner, start};
    return start;
}

static int rf_reduction(RfParser *p, int v, int op) {
    RfValue seq = p->values[v];
    if (!op) return rf_length(p, v);
    if (seq.kind == RF_ROWS || seq.kind == RF_REPEATED) return -1;
    int pair = seq.bounds, dst = rf_slot(p);
    if (seq.kind == RF_OWNER || seq.kind == RF_RANGE) {
        pair = rf_const(p, 0);
        if (pair < 0 || !rf_emit(p, ST_MOV, seq.owner + 1, 0, rf_slot(p), 0, 0)) return -1;
    }
    int helper = seq.kind == RF_STRIDE ? op + (RC_NATIVE_STEP_SUM - RC_NATIVE_SUM) : op;
    if (!rf_emit(p, ST_CALL_HELPER, seq.owner, pair, dst, helper, 0)) return -1;
    if (op == RC_NATIVE_ALL || op == RC_NATIVE_ANY) p->values[dst].kind = RF_BOOL;
    return dst;
}

/* Prove a bare builtin at most once per spelling. Every occurrence must
   be a direct call. This excludes later local assignments, loop targets,
   parameters and comprehension bindings without reserving common scalar
   names such as sum. Private functions take precedence. */
static int rf_builtin(RfParser *p, RfToken name) {
    static const struct { const char *name; int op; } table[] = {
        {"list", RF_CONSTRUCT}, {"tuple", RF_CONSTRUCT}, {"set", RF_SET},
        {"bytes", RF_BYTES}, {"bytearray", RF_BYTES}, {"len", 0}, {"sum", RC_NATIVE_SUM},
        {"min", RC_NATIVE_MIN}, {"max", RC_NATIVE_MAX},
        {"any", RC_NATIVE_ANY}, {"all", RC_NATIVE_ALL}
    };
    for (unsigned i = 0; i < _countof(table); ++i) {
        if (!rf_is(name, table[i].name)) continue;
        if (!(p->proved & (1u << i))) {
            for (int j = 0; j < p->count; ++j) {
                if (rf_eq(p->tokens[j], name) &&
                    ((j && rf_is(p->tokens[j-1], "def")) || !rf_is(p->tokens[j+1], "(")))
                    return -1;
            }
            p->proved |= 1u << i;
        }
        if (!rf_match(p, "(")) return -1;
        int op = table[i].op;
        if (op) {
            int split = rf_split(p);
            if (split >= 0) return rf_collection(p, op, split, 0);
            int f = rf_function(p, rf_peek(p));
            if (f >= 0 && p->funcs[f].generator && rf_peek(p).indent == RF_SAME) {
                ++p->at;
                int result = rf_call(p, &p->funcs[f], op);
                return result >= 0 && rf_match(p, ")") ? result : -1;
            }
            if (op < 0) return rf_collection(p, op, -1, 0);
        }
        int v = rf_expr(p, 1);
        if (v < 0 || !rf_match(p, ")")) return -1;
        if (!op && p->values[v].kind == RF_SET_SIZE) {
            int dst = rf_slot(p);
            return rf_emit(p, ST_MOV, v, 0, dst, 0, 0) ? dst : -1;
        }
        return rf_sequence(p, v) ? rf_reduction(p, v, op) : -1;
    }
    return -1;
}

static int rf_atom(RfParser *p) {
    RfToken tok = rf_peek(p);
    if (tok.indent != RF_SAME) return -1;
    int64_t n;
    if (rf_number(tok, &n)) {
        ++p->at;
        return rf_const(p, n);
    }
    if (rf_match(p, "(")) {
        int a = rf_expr(p, 1);
        return a >= 0 && rf_match(p, ")") ? a : -1;
    }
    if (rf_match(p, "[")) return rf_collection(p, RF_BRACKET, rf_split(p), 0);
    if (rf_match(p, "None")) {
        int slot = rf_slot(p);
        if (slot >= 0) p->values[slot].kind = RF_NONE;
        return slot;
    }
    if (rf_is(tok, "range")) {
        int step = -1, bounds = rf_range(p, &step);
        return rf_range_owner(p, bounds, step, STENCIL_LOCAL_ARR_CAP);
    }
    if (rf_match(p, "~")) {
        /* Inverting bool has its own warning and version semantics. */
        int a = rf_expr(p, 7);
        if (a < 0 || p->values[a].kind != RF_INT) return -1;
        int mask = rf_const(p, -1), dst = rf_slot(p);
        return rf_emit(p, ST_IXOR, a, mask, dst, 0, 0) ? dst : -1;
    }
    if (rf_match(p, "+")) {
        int a = rf_expr(p, 7);
        return a >= 0 && p->values[a].kind == RF_INT ? a : -1;
    }
    if (rf_match(p, "-")) {
        int a = rf_expr(p, 7), dst = rf_slot(p);
        return rf_scalar(p, a) && rf_emit(p, ST_INEG, a, 0, dst, 0, 0) ? dst : -1;
    }
    if (p->has_sys && rf_match(p, "int")) {
        if (!rf_match(p, "(") || !rf_match(p, "sys") || !rf_match(p, ".") || !rf_match(p, "argv") ||
            !rf_match(p, "[") || rf_peek(p).indent != RF_SAME || !rf_number(rf_peek(p), &n) || n <= 0 ||
            n > 65535)
            return -1;
        ++p->at;
        if (!rf_match(p, "]") || !rf_match(p, ")") || p->h.nargs >= STENCIL_MAX_ARGS) return -1;
        int slot = rf_slot(p);
        if (slot < 0) return -1;
        p->args[p->h.nargs++] = (RcInput){(unsigned)slot, 0, (unsigned)n, 0};
        return slot;
    }
    if (!rf_name(tok)) return -1;
    ++p->at;
    int i = rf_function(p, tok);
    if (i >= 0) return rf_call(p, &p->funcs[i], 0);
    return rf_is(rf_peek(p), "(") ? rf_builtin(p, tok) : rf_lookup(p, tok);
}

static int rf_op(RfToken tok) {
    if (tok.indent == RF_SAME)
        for (unsigned i = 0; i < _countof(rf_ops); ++i)
            if (rf_is(tok, rf_ops[i].text)) return (int)i;
    return -1;
}

static int rf_expr(RfParser *p, int level) {
    if (++p->depth > RF_MAX_DEPTH) return -1;
    int lhs = rf_atom(p);
    if (lhs < 0) return -1;
    while (rf_match(p, "[")) {
        lhs = rf_subscript(p, lhs);
        if (lhs < 0) return -1;
    }
    for (;;) {
        int k = rf_op(rf_peek(p));
        if (k < 0 || rf_ops[k].level < level) break;
        ++p->at;
        int rhs = rf_expr(p, rf_ops[k].level + 1);
        if (rhs < 0) return -1;
        if (!rf_scalar(p, lhs) || !rf_scalar(p, rhs)) {
            if (rf_ops[k].op != ST_IMUL) return -1;
            lhs = rf_scalar(p, lhs) ? rf_repeat(p, rhs, lhs) : rf_repeat(p, lhs, rhs);
            if (lhs < 0) return -1;
            continue;
        }
        int dst = rf_slot(p);
        if (!rf_emit(p, rf_ops[k].op, lhs, rhs, dst, 0, 0)) return -1;
        if (p->values[lhs].kind == RF_BOOL && p->values[rhs].kind == RF_BOOL &&
            (rf_ops[k].op == ST_IAND || rf_ops[k].op == ST_IOR || rf_ops[k].op == ST_IXOR))
            p->values[dst].kind = RF_BOOL;
        lhs = dst;
    }
    --p->depth;
    return lhs;
}

/* Recognize a single checked accumulator update on each element, either
   directly or by indexing the same owner from zero to its exact length.
   A fresh induction name cannot escape the loop. A visible one must
   retain its last value. Overflow in either addition replays the source. */
static int rf_sum_loop(RfParser *p, int head, int body, int seq, int target) {
    int element = target * 8;
    if (p->h.count > STENCIL_MAX_SLOTS - 3) return 0;
    if (seq < 0) {
        if (head < 2 || p->h.length != body + 2) return 0;
        RcRow start = p->rows[head - 2], stop = p->rows[head - 1], load = p->rows[body++];
        if (load.op != ST_ARR_LOAD || load.b != element ||
            start.op != ST_CONST_I64 || start.imm || start.dst != p->rows[head].a ||
            stop.op != ST_MOV || stop.a != load.a + 8 || stop.dst != p->rows[head].b)
            return 0;
        seq = load.a / 8;
        element = load.dst;
    }
    if (p->h.length != body + 1) return 0;
    RcRow add = p->rows[body];
    if (add.op != ST_IADD || add.a != add.dst || add.b != element || add.a == target * 8)
        return 0;
    p->h.length = head;
    int sum = rf_reduction(p, seq, RC_NATIVE_SUM);
    return rf_emit(p, ST_IADD, add.a / 8, sum, add.dst / 8, 0, 0) ? 1 : -1;
}

/* A closed repeated traversal may add the same integer contribution once
   per period. Require a final top-level += to the only live-in written by
   the body. The accumulator cannot occur anywhere else, including in
   arguments, nested targets or subscripts. Calls have private frames.
   All other bindings introduced in the body are fresh on every pass. */
static int rf_fold_period(RfParser *p, int seq, int first, int save) {
    if (p->values[seq].kind != RF_REPEATED || p->h.count == STENCIL_MAX_SLOTS ||
        p->h.length >= STENCIL_MAX_INSTS - 1) return 0;
    int last = p->at - 1;
    while (last > first && p->tokens[last].indent == RF_SAME) --last;
    if (p->tokens[last].indent != p->tokens[first].indent ||
        !rf_is(p->tokens[last + 1], "+=")) return 0;
    RfToken name = p->tokens[last];
    int acc = rf_lookup(p, name);
    RcRow *add = &p->rows[p->h.length - 1];
    if (acc < 0 || add->op != ST_IADD || add->a != acc * 8 || add->dst != add->a) return 0;
    int outer = p->scope;
    while (outer < save && p->vars[outer].slot != acc) ++outer;
    if (outer == save) return 0;
    for (int i = first; i < p->at; ++i) {
        RfToken t = p->tokens[i], next = p->tokens[i + 1];
        if (i == last) continue;
        if (rf_eq(t, name)) return 0;
        if ((next.len && next.s[next.len - 1] == '=') || rf_is(p->tokens[i - 1], "for")) {
            for (int j = p->scope; j < save; ++j)
                if (rf_eq(t, p->vars[j].name)) return 0;
        }
    }
    int scaled = rf_slot(p);
    *add = (RcRow){ST_IMUL, add->b, seq * 8, scaled * 8, 0, 0};
    return rf_emit(p, ST_IADD, acc, scaled, acc, 0, 0) ? 1 : -1;
}

/* Snapshot both bounds before binding the target. Only preexisting
   bindings may flow out of a possibly empty loop. */
static int rf_loop(RfParser *p, unsigned indent) {
    int save = p->nvars;
    RfToken name = rf_peek(p);
    if (name.indent != RF_SAME || !rf_name(name)) return 0;
    ++p->at;
    if (!rf_match(p, "in")) return 0;
    int cur, stop, base = -1, index = -1, v = -1;
    if (rf_is(rf_peek(p), "range")) {
        cur = rf_range(p, NULL);
        stop = cur + 1;
    } else {
        v = rf_expr(p, 1);
        if (!rf_sequence(p, v)) return 0;
        RfValue seq = p->values[v];
        base = seq.kind == RF_ROWS || seq.kind == RF_REPEATED ? v : seq.owner;
        if (seq.kind != RF_VIEW) {
            cur = rf_const(p, 0);
            stop = rf_length(p, v);
        } else {
            cur = rf_slot(p);
            stop = seq.bounds + 1;
            if (!rf_emit(p, ST_MOV, seq.bounds, 0, cur, 0, 0)) return 0;
        }
        index = rf_slot(p);
        if (index < 0) return 0;
    }
    if (cur < 0 || !rf_match(p, ":")) return 0;
    unsigned next = rf_peek(p).indent;
    if (next == RF_SAME || next <= indent || ++p->depth > RF_MAX_DEPTH) return 0;
    int left = -1;
    if (v >= 0 && p->values[v].kind == RF_REPEATED) {
        stop = p->values[v].bounds;
        left = rf_slot(p);
        if (!rf_emit(p, ST_MOV, v, 0, left, 0, 0)) return 0;
    }
    int head = p->h.length;
    int fresh = rf_lookup(p, name) < 0;
    int rows = v >= 0 && (p->values[v].kind == RF_ROWS || p->values[v].kind == RF_REPEATED);
    int target = rows ? -1 : rf_bind(p, name);
    if ((!rows && target < 0) ||
        !rf_emit(p, ST_RANGE_NEXT, cur, stop, base < 0 ? target : index, 0, 0)) return 0;
    if (rows) {
        int table = left < 0 ? v : p->values[v].owner;
        if (!fresh || !rf_assign(p, name, rf_row_view(p, table, index))) return 0;
    } else if (base >= 0) {
        if (p->values[v].kind == RF_STRIDE) index = rf_position(p, v, index);
        if (!rf_emit(p, ST_ARR_LOAD, base, index, target, 0, 0)) return 0;
    }
    if (!rf_emit(p, ST_POLL_BREAKER, 0, 0, 0, 0, 0)) return 0;
    int first = p->at, body = p->h.length;
    if (rf_block(p, next, RF_FOR) < 0) return 0;
    int scaled = left < 0 ? 0 : rf_fold_period(p, v, first, save);
    if (scaled < 0) return 0;
    int folded = fresh && !rows ? rf_sum_loop(p, head, body, v, target) : 0;
    if (folded < 0) return 0;
    if (!folded) {
        if (!rf_emit(p, ST_JMP, 0, 0, 0, 0, head)) return 0;
        p->rows[head].target = p->h.length;
        if (left >= 0 && !scaled) {
            /* Replay the period in order for stateful bodies. A zero-trip
               period must finish immediately even for a large count. */
            int zero = rf_const(p, 0), one = rf_const(p, 1);
            int end = p->h.length + 5;
            if (!rf_emit(p, ST_BR_IEQ, cur, zero, 0, 0, end) ||
                !rf_emit(p, ST_ISUB, left, one, left, 0, 0) ||
                !rf_emit(p, ST_BR_ILE, left, zero, 0, 0, end) ||
                !rf_emit(p, ST_MOV, zero, 0, cur, 0, 0) ||
                !rf_emit(p, ST_JMP, 0, 0, 0, 0, head)) return 0;
        }
    }
    --p->depth;
    p->nvars = save; /* a zero trip loop cannot establish new bindings */
    return 1;
}

/* Recognize the header here and validate the entire body when inlined.
   Uncalled definitions decline so even unreachable syntax needs proof. */
static int rf_definition(RfParser *p) {
    RfToken name = rf_peek(p);
    if (p->nfuncs == _countof(p->funcs) || name.indent != RF_SAME || !rf_name(name) ||
        rf_function(p, name) >= 0 || rf_lookup(p, name) >= 0)
        return 0;
    ++p->at;
    RfFunc *f = &p->funcs[p->nfuncs++];
    f->name = name;
    if (!rf_match(p, "(")) return 0;
    if (!rf_match(p, ")")) {
        do {
            RfToken v = rf_peek(p);
            if (v.indent != RF_SAME || !rf_name(v) || f->arity == _countof(f->formal)) return 0;
            for (int i = 0; i < f->arity; ++i)
                if (rf_eq(f->formal[i], v)) return 0;
            f->formal[f->arity++] = v;
            ++p->at;
        } while (rf_match(p, ","));
        if (!rf_match(p, ")")) return 0;
    }
    if (!rf_match(p, ":") || !rf_peek(p).indent || rf_peek(p).indent == RF_SAME) return 0;
    f->body = p->at;
    while (rf_peek(p).indent) {
        if (rf_is(rf_peek(p), "yield")) f->generator = 1;
        ++p->at;
    }
    f->end = p->at;
    return 1;
}

static int rf_block(RfParser *p, unsigned indent, enum RfBlock body) {
    while (p->at < p->count && rf_peek(p).indent == indent) {
        /* Resolve sys only after the module reaches the import. Functions
           are checked at each call, including calls made before import. */
        if (body == RF_MODULE && rf_take(p, "import")) {
            if (!rf_match(p, "sys") || rf_peek(p).indent) return -1;
            p->has_sys = 1;
            continue;
        }
        if (body == RF_MODULE && rf_take(p, "def")) {
            if (!rf_definition(p)) return -1;
            continue;
        }
        if (rf_take(p, "for")) {
            if (!rf_loop(p, indent)) return -1;
            continue;
        }
        if (body == RF_FUNCTION && rf_take(p, "return")) return rf_expr(p, 1);
        if (body == RF_FUNCTION && rf_take(p, "del")) {
            /* Straight-line private bindings cannot have finalizers.
               Drop just this name. A later read needs a fresh binding,
               while aliases retain their original slot and type. */
            RfToken local = rf_peek(p);
            if (local.indent != RF_SAME || !rf_name(local)) return -1;
            int i = p->nvars;
            while (i > p->scope && !rf_eq(p->vars[i - 1].name, local)) --i;
            if (i == p->scope) return -1;
            memmove(p->vars + i - 1, p->vars + i, (p->nvars - i) * sizeof(RfVar));
            --p->nvars;
            ++p->at;
            continue;
        }
        if (body == RF_MODULE && rf_take(p, "print")) {
            if (!rf_match(p, "(")) return -1;
            int result = rf_expr(p, 1);
            return result >= 0 && rf_match(p, ")") ? result : -1;
        }
        RfToken name = rf_peek(p);
        if (!rf_name(name)) return -1;
        ++p->at;
        int k = rf_op(rf_peek(p));
        if (k >= 0 && rf_ops[k].level == 0) {
            ++p->at;
            int lhs = rf_lookup(p, name);
            int rhs = rf_integer(p);
            if (lhs < 0 || p->values[lhs].kind != RF_INT ||
                !rf_emit(p, rf_ops[k].op, lhs, rhs, lhs, 0, 0)) return -1;
        } else {
            if (!rf_match(p, "=")) return -1;
            int rhs = rf_expr(p, 1);
            if (!rf_assign(p, name, rhs)) return -1;
        }
    }
    return body == RF_FOR && rf_peek(p).indent < indent ? 0 : -1;
}

static int rf_compile(RfParser *p, const BYTE *src, size_t n) {
    if (!rf_lex(p, src, n)) return 0;
    int result = rf_block(p, 0, RF_MODULE);
    if (p->at != p->count || !rf_scalar(p, result)) return 0;
    int ret = p->values[result].kind == RF_BOOL ? ST_RET_BOOL : ST_RET_I64;
    if (!rf_emit(p, ret, result, 0, 0, 0, 0)) return 0;
    for (int i = 0; i < p->nfuncs; ++i)
        if (!p->funcs[i].calls) return 0;
    return 1;
}

static int rf_plan(const BYTE *src, size_t n, RcPlan *plan) {
    RfParser *p = calloc(1, sizeof(*p));
    if (!p) return 0;
    if (rf_compile(p, src, n)) {
        size_t inputs = p->h.nargs * sizeof(RcInput), rows = p->h.length * sizeof(RcRow);
        size_t arrays = p->h.arrays * sizeof(uint32_t);
        DWORD bytes = (DWORD)(32 + sizeof(RcHeader) + inputs + arrays + rows);
        BYTE *data = LocalAlloc(LPTR, bytes);
        if (data) {
            memcpy(data + 32, &p->h, sizeof(RcHeader));
            memcpy(data + 32 + sizeof(RcHeader), p->args, inputs);
            memcpy(data + 32 + sizeof(RcHeader) + inputs, p->arrays, arrays);
            memcpy(data + 32 + sizeof(RcHeader) + inputs + arrays, p->rows, rows);
            plan->plain = (DATA_BLOB){bytes, data};
        }
    }
    free(p);
    return plan->plain.pbData != NULL;
}
