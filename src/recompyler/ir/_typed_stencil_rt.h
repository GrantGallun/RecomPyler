/* Tier-0 Copy-and-Patch Typed Stencil Stitcher and Runtime Dispatcher.
   Stitches pre-compiled LLVM -O3 (-fma) x86-64 machine-code stencils in <0.1 ms
   with ZERO runtime llvmlite dependency.
   Transactional exactness: writable lists/buffers/object-attributes execute on
   shadow copies and only commit on normal return (tag >= 1). Any runtime bailout
   (overflow, div-by-zero, OOB index, non-finite math, eval_breaker, type mismatch)
   returns -1 -> Py_RP_DECLINE with zero Python state mutated. */

#include <math.h>
#include <stddef.h>
#include "internal/pycore_list.h"
#include "internal/pycore_dict.h"
#include "internal/pycore_object.h"
#include "internal/pycore_setobject.h"
#include "internal/pycore_range.h"
#include "_typed_stencils_gen.h"
#define RC_ST_POLL_MASK (_PY_EVAL_EVENTS_MASK & ~(uintptr_t)_PY_GIL_DROP_REQUEST_BIT)
#include "_typed_stencil_core.h"

static PyObject *rc_fusion_stats(const RcFusionStats *s) {
    return Py_BuildValue("(IIIII)", s->groups, s->ops, s->loads, s->stores, s->bytes);
}

typedef char _rc_assert_dict_ma_used[offsetof(PyDictObject, ma_used) == 16 ? 1 : -1];
typedef char _rc_assert_var_ob_size[offsetof(PyVarObject, ob_size) == 16 ? 1 : -1];

enum {
    ST_ARG_I64          = 0,
    ST_ARG_F64          = 1,
    ST_ARG_ASCII_STR    = 2,
    ST_ARG_F64_SEQ_RO   = 3,
    ST_ARG_F64_SEQ_RW   = 4,
    ST_ARG_I64_SEQ_RO   = 5,
    ST_ARG_I64_SEQ_RW   = 6,
    ST_ARG_OBJ_F64_LIST = 7,
    ST_ARG_CALLABLE     = 8,
    ST_ARG_INT_SET      = 9,
    ST_ARG_PYOBJ_LIST   = 10,
    ST_ARG_EXACT_TYPE   = 11,
    ST_ARG_DICT         = 12,
    ST_ARG_PY_LIST      = 13,
    ST_ARG_PYOBJ        = 14,
    ST_ARG_I64_ROWS     = 15,
    ST_ARG_NUMERIC_SEQ_RO = 16,
    ST_ARG_REF_SEQ_RO     = 17,
    ST_ARG_REF_INDEX_RO   = 18,
    ST_ARG_RECEIVER       = 19,
    ST_ARG_RANGE          = 20,  /* immutable start, exclusive bound, step */
};

enum {
    ST_GUARD_RANGE     = 1,
    ST_GUARD_ORD       = 2,
    ST_GUARD_ABS       = 4,
    ST_GUARD_LEN       = 8,
    ST_GUARD_LIST      = 16,
    ST_GUARD_SUM       = 32,
    ST_GUARD_MAX       = 64,
    ST_GUARD_MIN       = 128,
    ST_GUARD_ANY       = 256,
    ST_GUARD_ALL       = 512,
    ST_GUARD_ZIP       = 1024,
    ST_GUARD_ENUMERATE = 2048,
    ST_GUARD_MAP       = 4096,
    ST_GUARD_FILTER    = 8192,
    ST_GUARD_ISINSTANCE = 16384,
    ST_GUARD_SET       = 32768,
    ST_GUARD_DICT      = 65536,
    ST_GUARD_BATCH_BUFFERS = 131072,
    ST_GUARD_DISJOINT  = 262144, /* reordered loops need independent storage */
    ST_RESUME_PAIR = 524288, /* deliver a numeric pair to UNPACK_SEQUENCE */
    ST_GUARD_PRIVATE_LISTS = 1048576,
    ST_GUARD_BOUNDED_FLOAT = 2097152,
    ST_GUARD_LINKED = 4194304,
};

enum {
    ST_HELPER_LIST_NEW         = 0,
    ST_HELPER_DICT_NEW         = 1,
    ST_HELPER_SET_NEW          = 2,
    ST_HELPER_LIST_APPEND_I64  = 3,
    ST_HELPER_LIST_APPEND_F64  = 4,
    ST_HELPER_LIST_APPEND_OBJ  = 5,
    ST_HELPER_SET_ADD_I64      = 6,
    ST_HELPER_SET_ADD_OBJ      = 7,
    ST_HELPER_DICT_GET_OBJ_I64 = 8,
    ST_HELPER_DICT_GET_I64_I64 = 9,
    ST_HELPER_DICT_SET_OBJ_I64 = 10,
    ST_HELPER_DICT_SET_I64_I64 = 11,
    ST_HELPER_DICT_INC_OBJ     = 12,
    ST_HELPER_DICT_HAS_OBJ     = 13,
    ST_HELPER_DICT_HAS_I64     = 14,
    ST_HELPER_SELF_CALL_I64_1  = 15,
    ST_HELPER_SELF_CALL_I64_2  = 16,
    ST_HELPER_CALL_PY_OBJ_1    = 17,
    ST_HELPER_VOBJ_NEW         = 18,
    ST_HELPER_VSTR_FROM_STR    = 19,
    ST_HELPER_VSTR_FROM_BYTES  = 20,
    ST_HELPER_VSTR_STRIP_STR   = 21,
    ST_HELPER_VSTR_STRIP_BYTES = 22,
    ST_HELPER_VSTR_STARTSWITH  = 23,
    ST_HELPER_VSTR_ENDSWITH    = 24,
    ST_HELPER_VSTR_FIND        = 25,
    ST_HELPER_VSTR_EQ          = 26,
    ST_HELPER_TO_BOOL_PYOBJ    = 27,
    ST_HELPER_DICT_GETITEM_I64    = 28,
    ST_HELPER_DICT_INC_I64        = 29,
    ST_HELPER_VSTR_LSTRIP_STR     = 30,
    ST_HELPER_VSTR_LSTRIP_BYTES   = 31,
    ST_HELPER_VSTR_RSTRIP_STR     = 32,
    ST_HELPER_VSTR_RSTRIP_BYTES   = 33,
    ST_HELPER_VSTR_COUNT          = 34,
    ST_HELPER_VSTR_LOWER          = 35,
    ST_HELPER_VSTR_UPPER          = 36,
    ST_HELPER_VSTR_SPLIT_NEXT     = 37,
    ST_HELPER_VSTR_WS_SPLIT_STR   = 38,
    ST_HELPER_VSTR_WS_SPLIT_BYTES = 39,
    ST_HELPER_VSTR_UNPACK_CHECK   = 40,
    ST_HELPER_VSTR_PARSE_INT_STR  = 41,
    ST_HELPER_VSTR_PARSE_INT_BYTES = 42,
    ST_HELPER_VSTR_PARSE_FLOAT_STR = 43,
    ST_HELPER_VSTR_PARSE_FLOAT_BYTES = 44,
    ST_HELPER_DICT_GET_I64_F64     = 45,
    ST_HELPER_DICT_SET_I64_F64     = 46,
    ST_HELPER_DICT_INC_I64_F64     = 47,
    ST_HELPER_DICT_GETITEM_I64_F64 = 48,
    ST_HELPER_DICT_ITER_INIT       = 49,
    ST_HELPER_DICT_NEXT_KEY_I64    = 50,
    ST_HELPER_DICT_NEXT_VAL_I64    = 51,
    ST_HELPER_DICT_NEXT_VAL_F64    = 52,
    ST_HELPER_DICT_NEXT_ITEM_I64   = 53,
    ST_HELPER_DICT_NEXT_ITEM_F64   = 54,
    ST_HELPER_SET_ITER_INIT        = 55,
    ST_HELPER_SET_NEXT_I64         = 56,
    ST_HELPER_COMPLEX_DIV          = 57,
    ST_HELPER_COMPLEX_ABS          = 58,
    ST_HELPER_MATH_FLOOR           = 60,
    ST_HELPER_MATH_CEIL            = 61,
    ST_HELPER_MATH_TRUNC           = 62,
    ST_HELPER_MATH_ATAN2           = 63,
    ST_HELPER_SET_LEN              = 78,
    ST_HELPER_DICT_GETITEM_OBJ_I64 = 79,
    ST_HELPER_DICT_GETITEM_OBJ_F64 = 80,
    ST_HELPER_I64_ROW              = 83,
    ST_HELPER_CHECK_SIZE           = 88,
    ST_HELPER_CHECK_WINDOW         = 89,
    ST_HELPER_BOX_INTS             = 90,
    ST_HELPER_BOX_FLOATS           = 91,
    ST_HELPER_REF_I64              = 95,
    ST_HELPER_REF_F64              = 96,
    ST_HELPER_BOX_REFS             = 97,
    ST_HELPER_REF_GET              = 98,
    ST_HELPER_REF_GATHER           = 99,
    ST_HELPER_REF_FIELD            = 100,
    ST_HELPER_REF_INDIRECT         = 101,
    ST_HELPER_REF_ITEM             = 102,
    ST_HELPER_BATCH_GET            = 103,
    ST_HELPER_BATCH_FIELD          = 104,
    ST_HELPER_BATCH_ITEM           = 105,
    ST_HELPER_REF_ADD              = 106,
    ST_HELPER_REF_AND              = 107,
    ST_HELPER_REF_FLOORDIVIDE      = 108,
    ST_HELPER_REF_LSHIFT           = 109,
    ST_HELPER_REF_MULTIPLY         = 110,
    ST_HELPER_REF_REMAINDER        = 111,
    ST_HELPER_REF_OR               = 112,
    ST_HELPER_REF_RSHIFT           = 113,
    ST_HELPER_REF_SUBTRACT         = 114,
    ST_HELPER_REF_TRUEDIVIDE       = 115,
    ST_HELPER_REF_XOR              = 116,
    ST_HELPER_REF_TUPLE            = 117,
    ST_HELPER_REF_INT              = 118,
    ST_HELPER_REF_FLOAT            = 119,
    ST_HELPER_REF_HOLD             = 120,
    ST_HELPER_REF_LT               = 121,
    ST_HELPER_REF_LE               = 122,
    ST_HELPER_REF_EQ               = 123,
    ST_HELPER_REF_NE               = 124,
    ST_HELPER_REF_GT               = 125,
    ST_HELPER_REF_GE               = 126,
    ST_HELPER_RANGE_SUM            = 127,
    ST_HELPER_COUNT                = ST_HELPER_RANGE_SUM + 1,
};

enum {
    ST_OSR_I64        = 0,
    ST_OSR_F64        = 1,
    ST_OSR_BOOL       = 2,
    ST_OSR_PYOBJ      = 3,
    ST_OSR_RANGE_ITER = 4,
    ST_OSR_LIST_ITER  = 5,
};

/* Two immutable snapshots per owner, at most 256 KiB of packed data plus
   the two strong tuple references. Tiny inputs are cheaper to repack. */
#define STENCIL_PACK_SLOTS     2
#define STENCIL_PACK_MIN_WORDS 64
#define STENCIL_PACK_MAX_WORDS 16384
#define STENCIL_MAX_GGUARDS    16
#define STENCIL_MAX_FIELDS     16
#define STENCIL_MAX_DEOPTS     16
#define STENCIL_MAX_OSR_LOCALS 16
#define STENCIL_MAX_OSR_STACK  4
#define ST_SLOT_OWNED_LO       128
#define ST_SLOT_OWNED_HI       129
#define ST_SLOT_OSR_ID         130

typedef struct {
    uint8_t py_slot;
    uint8_t kind;
    uint8_t st_slot;
    uint8_t tuple_index, tuple_width;  /* zero width denotes a direct frame binding */
    uint8_t field_base, field_count;
    uint8_t pack_slot;  /* 1-based, zero disables retention */
    uint16_t method_guards;
} StencilArgSpec;

typedef struct RcStencilSimd RcStencilSimd;
typedef struct {
    PyObject *plan;
    const StencilArgSpec *args;
    RcStencilSimd *checked;
    int nargs;
} RcSimdCandidate;

typedef struct {
    uint8_t py_slot;
    uint8_t st_slot;
    uint8_t kind;
} StencilOsrLocal;

typedef struct {
    uint8_t kind;
    uint8_t st_slot;
    uint8_t aux1;
    uint8_t aux2;
} StencilOsrStack;

typedef struct {
    Py_ssize_t pc;
    int n_locals;
    StencilOsrLocal locals[STENCIL_MAX_OSR_LOCALS];
    int n_stack;
    StencilOsrStack stack[STENCIL_MAX_OSR_STACK];
} StencilDeoptPoint;

typedef struct {
    PyObject *key;  /* exact tuple of exact ints or exact tuples of exact ints */
    void *data;
    RcDeps *deps;
    int mode, cooldown;
} StencilTuplePack;

static void rc_st_drop_pack(StencilTuplePack *pack) {
    Py_XDECREF(pack->key);
    rc_dep_drop(pack->deps);
    PyMem_Free(pack->data);
    *pack = (StencilTuplePack){0};
}

/* Keep only the validated operands, through target. The trailing fusion
   workspace in RcStInst is scratch and never participates in equality. */
enum { RC_INPUT_BYTES = offsetof(RcStInst, entry) };
typedef struct {
    int count, allow_fusion;
    RcFusionStats fusion;
    uint8_t needs_gil;
    unsigned char inputs[];
} RcPagePlan;

typedef struct {
    PyObject_HEAD
    PyObject *code_ref;
    unsigned char *code_mem;
    void *entry_pc;
    size_t code_size;
    int reusable_page;
    RcPagePlan *page_plan;
    uint32_t guard_flags;
    PyObject *str_range;
    PyObject *str_ord;
    PyObject *str_abs;
    PyObject *str_len;
    PyObject *str_list;
    PyObject *str_sum;
    PyObject *str_max;
    PyObject *str_min;
    PyObject *str_any;
    PyObject *str_all;
    PyObject *str_zip;
    PyObject *str_enumerate;
    PyObject *str_map;
    PyObject *str_filter;
    PyObject *str_isinstance;
    PyObject *str_set;
    PyObject *str_dict;
    PyObject *orig_ord;
    PyObject *orig_abs;
    PyObject *orig_len;
    PyObject *orig_sum;
    PyObject *orig_max;
    PyObject *orig_min;
    PyObject *orig_any;
    PyObject *orig_all;
    PyObject *orig_zip;
    PyObject *orig_enumerate;
    PyObject *orig_map;
    PyObject *orig_filter;
    PyObject *orig_isinstance;
    int n_gguards;
    PyObject *gguard_names[STENCIL_MAX_GGUARDS];
    PyObject *gguard_objs[STENCIL_MAX_GGUARDS];
    int n_mguards;
    PyObject *mguard_mods[STENCIL_MAX_GGUARDS];
    PyObject *mguard_names[STENCIL_MAX_GGUARDS];
    PyObject *mguard_objs[STENCIL_MAX_GGUARDS];
    unsigned int mguard_versions[STENCIL_MAX_GGUARDS];
    int n_fields;
    unsigned pair_float_mask;
    PyObject *field_names[STENCIL_MAX_FIELDS];
    unsigned int field_versions[STENCIL_MAX_FIELDS];
    Py_ssize_t field_offsets[STENCIL_MAX_FIELDS];
    uint32_t dirty_field_mask;
    int n_local_arrs;
    uint8_t local_arr_slots[STENCIL_MAX_LOCAL_ARRS];
    int n_args;
    int n_states;  /* zero for borrowed/scalar arguments without shadows or alias checks */
    StencilArgSpec args[STENCIL_MAX_ARGS];
    PyObject *arg_guard_objs[STENCIL_MAX_ARGS];
    /* Binding identity alone misses in-place changes to inlined helpers. */
    int n_helpers;
    struct {
        PyObject *function;  /* borrowed from the existing guard arrays */
        PyObject *code, *defaults;
    } helpers[2 * STENCIL_MAX_GGUARDS + STENCIL_MAX_ARGS];
    int n_deopts;
    StencilDeoptPoint *deopts;
    uint8_t needs_gil;
    PyObject *obs_buf; /* [0]=ran, [1]=no address constants, [4..7]=seen_list_mask */
    Py_ssize_t ret_pc;
    unsigned long long dispatches, hits, widened_hits;
    int failed_column;
    Py_ssize_t failed_index;  /* position only, never retain the input */
    unsigned long long pack_hits;
    unsigned long long field_packs;
    unsigned long long simd_hits, closed_forms;
    RcStencilSimd *simd;
    StencilTuplePack packs[STENCIL_PACK_SLOTS];
    RcDepStats deps;
    int track_inputs;
    RcFusionStats fusion;
    PyObject *alternate;  /* owned next numeric layout, bounded at installation */
} StencilOwner;

#if defined(RC_ST_HAS_X64_INTRIN) && !defined(Py_GIL_DISABLED)
#define RC_ST_AUTO_SIMD 1
static void rc_st_simd_free(RcStencilSimd *simd);
static RcStencilSimd *rc_st_simd_validate(const RcSimdCandidate *candidate,
                                          const RcStInst *insts, int n);
#endif

/* The GIL protects the idle list. A released, address-free page and its
   optional non-executable plan always transfer together to a single owner. */
enum { RC_IDLE_LIMIT = 64, RC_IDLE_BYTES = 4096 };
typedef struct {
    unsigned char *mem;
    size_t size;
    RcPagePlan *plan;
} RcIdlePage;
static RcIdlePage rc_idle[RC_IDLE_LIMIT];
static unsigned rc_idle_count, rc_next_victim;
static uint64_t rc_pages_new, rc_pages_reused, rc_pages_evicted;
static uint64_t rc_pages_stitched, rc_plans_reused;
static int rc_idle_enabled;

static void rc_st_add_fusion(RcFusionStats *sum, const RcFusionStats *part) {
    sum->groups += part->groups;
    sum->ops += part->ops;
    sum->loads += part->loads;
    sum->stores += part->stores;
    sum->bytes += part->bytes;
    sum->loops += part->loops;
}

static RcIdlePage rc_st_take_plan(const RcStInst *insts, int count, int allow, int can_hold_gil) {
    for (unsigned n = rc_idle_count; n; --n) {
        RcIdlePage page = rc_idle[n - 1];
        const RcPagePlan *plan = page.plan;
        if (!plan || count != plan->count || allow != plan->allow_fusion ||
            (!can_hold_gil && plan->needs_gil)) continue;
        int i = 0;
        while (i < count && !memcmp(plan->inputs + i * RC_INPUT_BYTES,
                                    &insts[i], RC_INPUT_BYTES)) ++i;
        if (i != count) continue;
        rc_idle[n - 1] = rc_idle[--rc_idle_count];
        ++rc_pages_reused;
        ++rc_plans_reused;
        return page;
    }
    return (RcIdlePage){0};
}

static unsigned char *rc_st_take_page(const unsigned char *image, size_t size) {
    for (unsigned n = rc_idle_count; n; --n) {
        RcIdlePage page = rc_idle[n - 1];
        if (page.size == size && !memcmp(page.mem, image, size)) {
            rc_idle[n - 1] = rc_idle[--rc_idle_count];
            ++rc_pages_reused;
            free(page.plan);
            return page.mem;
        }
    }
    return NULL;
}

static void rc_st_release_page(unsigned char *mem, size_t size, int reusable, RcPagePlan *plan) {
    if (!reusable || !rc_idle_enabled || size > RC_IDLE_BYTES) {
        free(plan);
        VirtualFree(mem, 0, MEM_RELEASE);
        return;
    }
    unsigned i = rc_idle_count;
    if (i == RC_IDLE_LIMIT) {
        i = rc_next_victim++ % RC_IDLE_LIMIT;
        free(rc_idle[i].plan);
        VirtualFree(rc_idle[i].mem, 0, MEM_RELEASE);
        ++rc_pages_evicted;
    } else {
        ++rc_idle_count;
    }
    rc_idle[i] = (RcIdlePage){mem, size, plan};
}

static void rc_st_clear_pages(void *module) {
    rc_idle_enabled = 0;
    while (rc_idle_count) {
        RcIdlePage page = rc_idle[--rc_idle_count];
        free(page.plan);
        VirtualFree(page.mem, 0, MEM_RELEASE);
    }
}

static PyObject *stencil_page_stats(PyObject *module, PyObject *unused) {
    return Py_BuildValue("{sK,sK,sK,sK,sK,sI,si}", "mapped", rc_pages_new, "reused", rc_pages_reused,
                         "stitched", rc_pages_stitched, "plan_hits", rc_plans_reused,
                         "evicted", rc_pages_evicted, "idle", rc_idle_count, "capacity", RC_IDLE_LIMIT);
}

static void stencil_owner_dealloc(StencilOwner *self) {
    Py_XDECREF(self->alternate);
#ifdef RC_ST_AUTO_SIMD
    rc_st_simd_free(self->simd);
#endif
    for (int i = 0; i < STENCIL_PACK_SLOTS; i++) rc_st_drop_pack(&self->packs[i]);
    for (int i = 0; i < self->n_helpers; ++i) {
        Py_DECREF(self->helpers[i].code);
        Py_XDECREF(self->helpers[i].defaults);
    }
    if (self->code_mem) {
        rc_st_release_page(self->code_mem, self->code_size, self->reusable_page, self->page_plan);
        self->code_mem = NULL;
    }
    if (self->deopts) {
        PyMem_Free(self->deopts);
        self->deopts = NULL;
    }
    Py_XDECREF(self->code_ref);
    Py_XDECREF(self->obs_buf);
    Py_XDECREF(self->str_range);
    Py_XDECREF(self->str_ord);
    Py_XDECREF(self->str_abs);
    Py_XDECREF(self->str_len);
    Py_XDECREF(self->str_list);
    Py_XDECREF(self->str_sum);
    Py_XDECREF(self->str_max);
    Py_XDECREF(self->str_min);
    Py_XDECREF(self->str_any);
    Py_XDECREF(self->str_all);
    Py_XDECREF(self->str_zip);
    Py_XDECREF(self->str_enumerate);
    Py_XDECREF(self->str_map);
    Py_XDECREF(self->str_filter);
    Py_XDECREF(self->str_isinstance);
    Py_XDECREF(self->str_set);
    Py_XDECREF(self->str_dict);
    Py_XDECREF(self->orig_ord);
    Py_XDECREF(self->orig_abs);
    Py_XDECREF(self->orig_len);
    Py_XDECREF(self->orig_sum);
    Py_XDECREF(self->orig_max);
    Py_XDECREF(self->orig_min);
    Py_XDECREF(self->orig_any);
    Py_XDECREF(self->orig_all);
    Py_XDECREF(self->orig_zip);
    Py_XDECREF(self->orig_enumerate);
    Py_XDECREF(self->orig_map);
    Py_XDECREF(self->orig_filter);
    Py_XDECREF(self->orig_isinstance);
    for (int i = 0; i < self->n_gguards; i++) {
        Py_XDECREF(self->gguard_names[i]);
        Py_XDECREF(self->gguard_objs[i]);
    }
    for (int i = 0; i < self->n_mguards; i++) {
        Py_XDECREF(self->mguard_mods[i]);
        Py_XDECREF(self->mguard_names[i]);
        Py_XDECREF(self->mguard_objs[i]);
    }
    for (int i = 0; i < self->n_args; i++) {
        Py_XDECREF(self->arg_guard_objs[i]);
    }
    for (int i = 0; i < self->n_fields; i++) {
        Py_XDECREF(self->field_names[i]);
    }
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *stencil_dispatch_count(StencilOwner *self, void *closure) {
    return PyLong_FromUnsignedLongLong(self->dispatches);
}
static PyObject *stencil_hit_count(StencilOwner *self, void *closure) {
    unsigned long long total = 0;
    for (; self; self = (StencilOwner *)self->alternate)
        total += closure ? self->widened_hits : self->hits;
    return PyLong_FromUnsignedLongLong(total);
}
static PyObject *stencil_alternate_hits(StencilOwner *self, void *closure) {
    if (!self->alternate) Py_RETURN_NONE;
    return stencil_hit_count((StencilOwner *)self->alternate, closure);
}
static PyObject *stencil_pack_hits(StencilOwner *self, void *closure) {
    unsigned long long total = 0;
    for (; self; self = (StencilOwner *)self->alternate) total += self->pack_hits;
    return PyLong_FromUnsignedLongLong(total);
}
static PyObject *stencil_field_packs(StencilOwner *self, void *closure) {
    return PyLong_FromUnsignedLongLong(self->field_packs);
}
static PyObject *stencil_simd_hits(StencilOwner *self, void *closure) {
    return PyLong_FromUnsignedLongLong(self->simd_hits);
}
static PyObject *stencil_closed_forms(StencilOwner *self, void *closure) {
    return PyLong_FromUnsignedLongLong(self->closed_forms);
}
static PyObject *stencil_fusion_stats(StencilOwner *self, void *closure) {
    return rc_fusion_stats(&self->fusion);
}
static PyObject *stencil_carried_loops(StencilOwner *self, void *closure) {
    return PyLong_FromUnsignedLong(self->fusion.loops);
}
static PyObject *stencil_dep_stats(StencilOwner *self, void *which) {
    unsigned long long total = 0;
    for (; self; self = (StencilOwner *)self->alternate)
        total += rc_dep_stat(&self->deps, which);
    return PyLong_FromUnsignedLongLong(total);
}

/* The observer needs the exact same helper identities as the entry
   guards, including helpers reachable only through an alternate layout. */
static PyObject *stencil_helper_codes(StencilOwner *self, void *closure) {
    Py_ssize_t count = 0;
    for (StencilOwner *p = self; p; p = (StencilOwner *)p->alternate)
        count += p->n_helpers;
    PyObject *codes = PyTuple_New(count);
    if (codes == NULL) return NULL;
    Py_ssize_t index = 0;
    for (StencilOwner *p = self; p; p = (StencilOwner *)p->alternate) {
        for (int i = 0; i < p->n_helpers; ++i) {
            PyTuple_SET_ITEM(codes, index, Py_NewRef(p->helpers[i].code));
            index++;
        }
    }
    return codes;
}

static PyGetSetDef stencil_properties[] = {
    {"helper_codes", (getter)stencil_helper_codes, NULL, NULL, NULL},
    RC_DEP_COUNTERS(stencil_dep_stats),
    {"closed_forms", (getter)stencil_closed_forms, NULL, NULL, NULL},
    {"simd_hits", (getter)stencil_simd_hits, NULL, NULL, NULL},
    {"pack_hits", (getter)stencil_pack_hits, NULL, NULL, NULL},
    {"field_packs", (getter)stencil_field_packs, NULL, NULL, NULL},
    {"carried_loops", (getter)stencil_carried_loops, NULL, NULL, NULL},
    {"fusion", (getter)stencil_fusion_stats, NULL, NULL, NULL},
    {"dispatches", (getter)stencil_dispatch_count, NULL, NULL, NULL},
    {"alternate_hits", (getter)stencil_alternate_hits, NULL, NULL, NULL},
    {"widened_hits", (getter)stencil_hit_count, NULL, NULL, (void *)1},
    {"hits", (getter)stencil_hit_count, NULL, NULL, NULL}, {NULL}
};

static PyTypeObject StencilOwner_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir.Tier0StencilOwner",
    .tp_basicsize = sizeof(StencilOwner),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_dealloc = (destructor)stencil_owner_dealloc,
    .tp_getset = stencil_properties,
};

/* Constructor lowering assumes ordinary attribute lookup, allocation and
   destruction. A method identity check alone cannot cover these assumptions. */
static PyObject *stencil_type_version(PyObject *module, PyObject *cls) {
    if (!Py_IS_TYPE(cls, &PyType_Type)) Py_RETURN_NONE;
    PyTypeObject *tp = (PyTypeObject *)cls;
    if (!tp->tp_version_tag && !PyUnstable_Type_AssignVersionTag(tp)) Py_RETURN_NONE;
    return PyLong_FromUnsignedLong(tp->tp_version_tag);
}

static void stencil_guard_helper(StencilOwner *self, PyObject *fn) {
    if (!fn || !PyFunction_Check(fn)) return;
    int i = self->n_helpers++;
    self->helpers[i].function = fn;
    self->helpers[i].code = Py_NewRef((PyObject *)PyFunction_GET_CODE(fn));
    self->helpers[i].defaults = Py_XNewRef(PyFunction_GET_DEFAULTS(fn));
}

static int stencil_guards_ok(StencilOwner *self, _PyInterpreterFrame *frame, PyThreadState *ts) {
    if (self->n_helpers && ts->py_recursion_remaining <= 2) return 0;
    for (int i = 0; i < self->n_helpers; ++i) {
        PyObject *fn = self->helpers[i].function;
        PyCodeObject *body = (PyCodeObject *)PyFunction_GET_CODE(fn);
        if ((PyObject *)body != self->helpers[i].code ||
            PyFunction_GET_DEFAULTS(fn) != self->helpers[i].defaults ||
            (body->_co_monitoring && !tier0_unobserved(ts, body))) return 0;
    }
    if (self->guard_flags == 0 && self->n_gguards == 0 && self->n_mguards == 0) return 1;
    PyObject *g = frame->f_globals;
    PyObject *b = frame->f_builtins;
    if (!g || !b || !PyDict_CheckExact(g) || !PyDict_CheckExact(b)) return 0;
    if ((self->guard_flags & ST_GUARD_LINKED) &&
        (!DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) ||
         !DK_IS_UNICODE(((PyDictObject *)b)->ma_keys))) return 0;
    if (self->guard_flags & ST_GUARD_RANGE) {
        if (PyDict_GetItemWithError(g, self->str_range) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_range) != (PyObject *)&PyRange_Type) return 0;
    }
    if (self->guard_flags & ST_GUARD_ORD) {
        if (PyDict_GetItemWithError(g, self->str_ord) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_ord) != self->orig_ord) return 0;
    }
    if (self->guard_flags & ST_GUARD_ABS) {
        if (PyDict_GetItemWithError(g, self->str_abs) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_abs) != self->orig_abs) return 0;
    }
    if (self->guard_flags & ST_GUARD_LEN) {
        if (PyDict_GetItemWithError(g, self->str_len) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_len) != self->orig_len) return 0;
    }
    if (self->guard_flags & ST_GUARD_LIST) {
        if (PyDict_GetItemWithError(g, self->str_list) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_list) != (PyObject *)&PyList_Type) return 0;
    }
    if (self->guard_flags & ST_GUARD_SUM) {
        if (PyDict_GetItemWithError(g, self->str_sum) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_sum) != self->orig_sum) return 0;
    }
    if (self->guard_flags & ST_GUARD_MAX) {
        if (PyDict_GetItemWithError(g, self->str_max) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_max) != self->orig_max) return 0;
    }
    if (self->guard_flags & ST_GUARD_MIN) {
        if (PyDict_GetItemWithError(g, self->str_min) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_min) != self->orig_min) return 0;
    }
    if (self->guard_flags & ST_GUARD_ANY) {
        if (PyDict_GetItemWithError(g, self->str_any) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_any) != self->orig_any) return 0;
    }
    if (self->guard_flags & ST_GUARD_ALL) {
        if (PyDict_GetItemWithError(g, self->str_all) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_all) != self->orig_all) return 0;
    }
    if (self->guard_flags & ST_GUARD_ZIP) {
        if (PyDict_GetItemWithError(g, self->str_zip) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_zip) != self->orig_zip) return 0;
    }
    if (self->guard_flags & ST_GUARD_ENUMERATE) {
        if (PyDict_GetItemWithError(g, self->str_enumerate) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_enumerate) != self->orig_enumerate) return 0;
    }
    if (self->guard_flags & ST_GUARD_MAP) {
        if (PyDict_GetItemWithError(g, self->str_map) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_map) != self->orig_map) return 0;
    }
    if (self->guard_flags & ST_GUARD_FILTER) {
        if (PyDict_GetItemWithError(g, self->str_filter) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_filter) != self->orig_filter) return 0;
    }
    if (self->guard_flags & ST_GUARD_ISINSTANCE) {
        if (PyDict_GetItemWithError(g, self->str_isinstance) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_isinstance) != self->orig_isinstance) return 0;
    }
    if (self->guard_flags & ST_GUARD_SET) {
        if (PyDict_GetItemWithError(g, self->str_set) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_set) != (PyObject *)&PySet_Type) return 0;
    }
    if (self->guard_flags & ST_GUARD_DICT) {
        if (PyDict_GetItemWithError(g, self->str_dict) != NULL || PyErr_Occurred()) return 0;
        if (PyDict_GetItemWithError(b, self->str_dict) != (PyObject *)&PyDict_Type) return 0;
    }
    for (int i = 0; i < self->n_gguards; i++) {
        PyObject *found = PyDict_GetItemWithError(g, self->gguard_names[i]);
        if (!found) {
            if (PyErr_Occurred()) return 0;
            found = PyDict_GetItemWithError(b, self->gguard_names[i]);
        }
        if (found != self->gguard_objs[i])
            return 0;
    }
    for (int i = 0; i < self->n_mguards; i++) {
        PyObject *owner = self->mguard_mods[i];
        if (self->mguard_versions[i] &&
            ((PyTypeObject *)owner)->tp_version_tag != self->mguard_versions[i]) return 0;
        if (PyModule_Check(owner) && !PyModule_CheckExact(owner)) return 0;
        PyObject *md = PyModule_Check(owner)
            ? PyModule_GetDict(owner)
            : (PyType_Check(owner) ? ((PyTypeObject *)owner)->tp_dict : NULL);
        if (!md || !DK_IS_UNICODE(((PyDictObject *)md)->ma_keys) ||
            PyDict_GetItemWithError(md, self->mguard_names[i]) != self->mguard_objs[i])
            return 0;
    }
    return 1;
}

typedef struct {
    PyObject *obj;
    Py_buffer view;
    int has_view;
    int is_list;
    int writable;
    int elem_is_i64;
    int is_obj_list;
    Py_ssize_t len;
    void *shadow;   /* owned PyMem_Malloc buffer, or NULL if zero-copy RO */
    void *data_ptr; /* active buffer passed to stencil */
    PyObject *pack_key; /* owned while this call holds an immutable snapshot */
    RcDeps *deps;
    int mode;
} StencilArgState;

static int rc_st_check_pack(StencilTuplePack *, PyObject *, int, int, RcDepStats *);

/* Move ownership to the active call before any GIL release. Record the
   dependencies when packing, never from potentially changed inputs at exit. */
static int rc_st_dep_probe(StencilOwner *self, int i, int kind, int widen,
                           StencilArgState *state, int64_t *dst) {
    StencilTuplePack *pack = &self->packs[self->args[i].pack_slot - 1];
    int mode = kind + (widen ? 256 : 0);
    if (pack->deps) {
        if (pack->mode == mode && rc_st_check_pack(pack, state->obj, kind, widen, &self->deps)) {
            pack->deps->reused = 1;
            state->deps = pack->deps;
            state->mode = mode;
            state->shadow = pack->data;
            state->len = Py_SIZE(state->obj);
            if (kind == ST_ARG_I64_SEQ_RO || kind == ST_ARG_F64_SEQ_RO) {
                state->elem_is_i64 = kind == ST_ARG_I64_SEQ_RO;
                state->is_list = PyList_CheckExact(state->obj);
                state->data_ptr = state->shadow;
            }
            dst[0] = (int64_t)(uintptr_t)state->shadow;
            dst[1] = state->len;
            *pack = (StencilTuplePack){0};
            return 1;
        }
        int delay = rc_dep_delay(pack->deps);
        rc_st_drop_pack(pack);
        ++self->deps.misses;
        pack->cooldown = delay;
    }
    if (pack->cooldown) --pack->cooldown;
    else if (self->hits && rc_dep_seq(state->obj)) state->mode = mode;
    return 0;
}

#ifdef RC_ST_AUTO_SIMD
static int rc_st_simd_run(RcStencilSimd *simd, StencilArgState *states, PyThreadState *thread);
#endif

static void stencil_release_args(StencilOwner *self, StencilArgState *states, int commit) {
    for (int i = 0; i < self->n_states; i++) {
        if (states[i].pack_key || states[i].deps) {
            if (commit) {
                StencilTuplePack *pack = &self->packs[self->args[i].pack_slot - 1];
                rc_st_drop_pack(pack);
                pack->key = states[i].pack_key;
                pack->deps = states[i].deps;
                pack->mode = states[i].mode;
                pack->data = states[i].shadow;
                states[i].shadow = NULL;
            } else {
                Py_XDECREF(states[i].pack_key);
                rc_dep_drop(states[i].deps);
            }
        }
        if (states[i].shadow) {
            PyMem_Free(states[i].shadow);
            states[i].shadow = NULL;
        }
        if (states[i].has_view) {
            PyBuffer_Release(&states[i].view);
            states[i].has_view = 0;
        }
    }
}

#define RC_MAP_ALLOC PyMem_Malloc
#define RC_MAP_FREE PyMem_Free
#include "_typed_stencil_maps.h"
#undef RC_MAP_FREE
#undef RC_MAP_ALLOC

typedef struct {
    PyTypeObject *type;
    Py_ssize_t offset;  /* positive byte offset or -(inline index + 1) */
} RcRefField;

typedef struct {
    RcMapStorage maps;  /* shared helper context prefix */
    StencilOwner *self;
    PyThreadState *thread;
    uintptr_t *brk;
    int rec_depth;
    int max_depth;
    RcListStorage lists;
    RcRefField fields[STENCIL_MAX_FIELDS][2];
    /* Less frequent receiver types share a bounded table across fields. */
    RcRefField overflow[32];
    uint8_t overflow_field[32];
    uint32_t occupied;
} StencilExecCtx;

static RcListStorage *rc_st_storage(int64_t *slots) {
    StencilExecCtx *ctx = (StencilExecCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    return ctx && !ctx->rec_depth ? &ctx->lists : NULL;
}

#define RC_ST_REALLOC PyMem_Realloc
#include "_typed_stencil_lists.h"
#undef RC_ST_REALLOC

static inline int rc_st_unbox_i64(PyObject *obj, int64_t *out) {
    if (!PyLong_CheckExact(obj)) return 0;
    if (PyUnstable_Long_IsCompact((PyLongObject *)obj)) {
        *out = (int64_t)PyUnstable_Long_CompactValue((PyLongObject *)obj);
        return 1;
    }
    int ovf = 0;
    long long lv = PyLong_AsLongLongAndOverflow(obj, &ovf);
    if (ovf) return 0;
    *out = (int64_t)lv;
    return 1;
}

static inline int rc_st_pack_ints(PyObject **items, Py_ssize_t n, int64_t *dst) {
    for (Py_ssize_t i = 0; i < n; i++) {
        if (!rc_st_unbox_i64(items[i], dst + i)) return 0;
    }
    return 1;
}

/* Resolve field names only once per call. Split keys have at most
   SHARED_KEYS_MAX_SIZE entries. Equal non-interned names matter for
   instance method shadowing, even when the first instance lacks the key. */
static int rc_st_split_index(PyDictKeysObject *keys, PyObject *name) {
    PyDictUnicodeEntry *entries = DK_UNICODE_ENTRIES(keys);
    for (Py_ssize_t i = 0; i < keys->dk_nentries; ++i) {
        PyObject *key = entries[i].me_key;
        if (!key || !PyUnicode_CheckExact(key)) return -2;
        if (key == name || PyUnicode_Compare(key, name) == 0) return (int)i;
    }
    return -1;
}

#include "_record_access.h"

/* An ordinary method is a non-data descriptor. Check both the MRO and
   instance storage without invoking a descriptor or materializing a dict. */
static int rc_st_self_method(PyObject *obj, PyObject *name, PyObject *fn) {
    PyTypeObject *tp = Py_TYPE(obj);
    if (tp->tp_getattro != PyObject_GenericGetAttr || !PyFunction_Check(fn) ||
        _PyType_Lookup(tp, name) != fn) return 0;
    if (!(tp->tp_flags & Py_TPFLAGS_INLINE_VALUES)) return tp->tp_dictoffset == 0;
    PyDictKeysObject *keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
    PyDictValues *values = _PyObject_InlineValues(obj);
    if (!keys || keys->dk_kind != DICT_KEYS_SPLIT || !values->valid) return 0;
    int index = rc_st_split_index(keys, name);
    return index == -1 || (index >= 0 && index < values->capacity && !values->values[index]);
}

static Py_ssize_t rc_st_member_offset(PyTypeObject *tp, PyObject *desc) {
    if (!desc || !Py_IS_TYPE(desc, &PyMemberDescr_Type) ||
        !PyType_IsSubtype(tp, PyDescr_TYPE(desc))) return 0;
    const PyMemberDef *member = ((PyMemberDescrObject *)desc)->d_member;
    if (member->type != Py_T_OBJECT_EX || member->flags ||
        member->offset < (Py_ssize_t)sizeof(PyObject) ||
        member->offset > tp->tp_basicsize - (Py_ssize_t)sizeof(PyObject *) ||
        member->offset % sizeof(PyObject *)) return 0;
    return member->offset;
}

/* Read-only layouts only. No retained instance, dictionary or offset
   survives this GIL-held pass. On any miss the ordinary packer rechecks
   the whole list, including members backed by materialized dictionaries. */
static int rc_st_pack_fields(StencilOwner *self, const StencilArgSpec *layout,
                             PyObject *list, Py_ssize_t n, double *dst) {
    PyTypeObject *tp = Py_TYPE(PyList_GET_ITEM(list, 0));
    if (!(tp->tp_flags & Py_TPFLAGS_HEAPTYPE) ||
        tp->tp_getattro != PyObject_GenericGetAttr ||
        tp->tp_setattro != PyObject_GenericSetAttr) return 0;
    PyDictKeysObject *keys = NULL;
    if (tp->tp_flags & Py_TPFLAGS_INLINE_VALUES) {
        keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
        if (!keys || keys->dk_kind != DICT_KEYS_SPLIT ||
            keys->dk_nentries > SHARED_KEYS_MAX_SIZE) return 0;
    } else if (tp->tp_dictoffset != 0) {
        return 0;
    }
    Py_ssize_t offsets[STENCIL_MAX_FIELDS];
    int shadows[STENCIL_MAX_GGUARDS], nshadow = 0, max_index = -1;
    int nf = layout->field_count;
    if (nf > STENCIL_MAX_FIELDS) return 0;
    /* A writable matrix has a marker after each row's values, followed
       by a table of checked destinations at the end of the matrix. */
    PyObject ***targets = NULL;
    if (self->dirty_field_mask) {
        if (!keys || !record_plain_type(tp)) return 0;
        targets = (PyObject ***)(dst + 2 * n * nf);
    }
    for (int f = 0; f < nf; ++f) {
        PyObject *name = self->field_names[layout->field_base + f];
        PyObject *desc = _PyType_Lookup(tp, name);
        if (keys) {
            if (desc) return 0;
            int idx = rc_st_split_index(keys, name);
            if (idx < 0) return 0;
            offsets[f] = record_inline_offset(tp, idx, &max_index);
        } else {
            offsets[f] = rc_st_member_offset(tp, desc);
            if (!offsets[f]) return 0;
        }
    }
    for (int g = 0; g < self->n_mguards; ++g) {
        if (!(layout->method_guards & (1u << g))) continue;
        PyObject *name = self->mguard_names[g];
        if ((PyObject *)tp != self->mguard_mods[g] ||
            _PyType_Lookup(tp, name) != self->mguard_objs[g]) return 0;
        if (keys) {
            int idx = rc_st_split_index(keys, name);
            if (idx == -2) return 0;
            if (idx >= 0) shadows[nshadow++] = idx;
        }
    }
    for (Py_ssize_t k = 0; k < n; ++k) {
        PyObject *obj = PyList_GET_ITEM(list, k);
        if (!Py_IS_TYPE(obj, tp)) return 0;
        if (keys) {
            PyDictValues *values = record_values(obj, max_index);
            if (!values) return 0;
            for (int j = 0; j < nshadow; ++j) {
                int idx = shadows[j];
                if (idx < values->capacity && values->values[idx]) return 0;
            }
        }
        if (targets && !record_unwatched(obj)) return 0;
        for (int f = 0; f < nf; ++f) {
            PyObject **slot = (PyObject **)((char *)obj + offsets[f]);
            PyObject *value = *slot;
            if (!value || !PyFloat_CheckExact(value)) return 0;
            *dst++ = PyFloat_AS_DOUBLE(value);
            if (targets) *targets++ = slot;
        }
        if (targets) dst += nf;
    }
    return 1;
}

/* The compiler proved that each store produces a fresh float. Box all
   executed stores before publishing any. The GIL stays held, destinations
   are unwatched inline slots and displaced exact floats cannot call out. */
static int rc_st_publish_fields(const StencilArgState *state, int nf) {
    Py_ssize_t count = state->len * nf;
    if (!count) return 1;
    double *mat = state->shadow;
    PyObject ***targets = (PyObject ***)(mat + 2 * count);
    PyObject **values = PyMem_Calloc(count, sizeof(*values));
    if (!values) return 0;
    for (Py_ssize_t i = 0; i < count; ++i) {
        Py_ssize_t k = i + (i / nf) * nf;
        uint64_t marker;
        memcpy(&marker, mat + k + nf, sizeof(marker));
        if (!marker) continue;
        values[i] = PyFloat_FromDouble(mat[k]);
        if (!values[i]) {
            while (i) { --i; Py_XDECREF(values[i]); }
            PyMem_Free(values);
            return 0;
        }
    }
    for (Py_ssize_t i = 0; i < count; ++i)
        if (values[i]) Py_SETREF(*targets[i], values[i]);
    PyMem_Free(values);
    return 1;
}

/* Pack exact list/tuple rows as (address,length) pairs followed by the
   unboxed integers. Both passes run under the GIL without Python callbacks. */
static int rc_st_pack_rows(PyObject *obj, StencilArgState *state, int64_t *dst, int immutable) {
    if (!PyList_CheckExact(obj) && !PyTuple_CheckExact(obj)) return 0;
    Py_ssize_t n = PySequence_Fast_GET_SIZE(obj);
    if (n > PY_SSIZE_T_MAX / 16) return 0;
    Py_ssize_t words = 2 * n;
    int lists = PyList_CheckExact(obj);
    for (Py_ssize_t i = 0; i < n; ++i) {
        PyObject *row = PySequence_Fast_GET_ITEM(obj, i);
        if (!PyList_CheckExact(row) && !PyTuple_CheckExact(row)) return 0;
        if (PyList_CheckExact(row)) immutable = 0;
        else lists = 0;
        Py_ssize_t m = PySequence_Fast_GET_SIZE(row);
        if (m > PY_SSIZE_T_MAX / 8 - words) return 0;
        words += m;
    }
    int64_t *rows = (int64_t *)PyMem_Malloc((size_t)(words ? words : 1) * 8);
    if (!rows) return 0;
    state->shadow = rows;
    int64_t *data = rows + 2*n;
    for (Py_ssize_t i = 0; i < n; ++i) {
        PyObject *row = PySequence_Fast_GET_ITEM(obj, i);
        Py_ssize_t m = PySequence_Fast_GET_SIZE(row);
        rows[2*i] = (int64_t)(uintptr_t)data;
        rows[2*i+1] = m;
        if (!rc_st_pack_ints(PySequence_Fast_ITEMS(row), m, data)) return 0;
        data += m;
    }
    dst[0] = (int64_t)(uintptr_t)rows;
    dst[1] = n;
    /* A direct typed traversal can avoid a fresh conversion too large
       for the reusable pack. Both levels need exact list subscripts. */
    state->is_list = lists && words > STENCIL_PACK_MAX_WORDS;
    if (immutable && words >= STENCIL_PACK_MIN_WORDS && words <= STENCIL_PACK_MAX_WORDS)
        state->pack_key = Py_NewRef(obj);
    return 1;
}

static int64_t rc_st_i64_row(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    int64_t index = slots[b >> 3], n = slots[(a >> 3) + 1];
    if (index < 0) index += n;
    if ((uint64_t)index >= (uint64_t)n) return -1;
    int64_t *rows = (int64_t *)(uintptr_t)slots[a >> 3];
    memcpy(slots + (d >> 3), rows + 2*index, 16);
    return 0;
}

static inline int rc_st_is_owned(const int64_t *slots, int idx) {
    if (idx < 0 || idx >= STENCIL_MAX_SLOTS) return 0;
    uint64_t m = (idx < 64) ? (uint64_t)slots[ST_SLOT_OWNED_LO] : (uint64_t)slots[ST_SLOT_OWNED_HI];
    return (m & (1ULL << (idx & 63))) != 0;
}

static inline void rc_st_clear_owned(int64_t *slots, int idx) {
    if (idx < 0 || idx >= STENCIL_MAX_SLOTS) return;
    if (idx < 64) slots[ST_SLOT_OWNED_LO] = (int64_t)((uint64_t)slots[ST_SLOT_OWNED_LO] & ~(1ULL << idx));
    else slots[ST_SLOT_OWNED_HI] = (int64_t)((uint64_t)slots[ST_SLOT_OWNED_HI] & ~(1ULL << (idx - 64)));
}

static inline void rc_st_store_owned(int64_t *slots, int idx, PyObject *obj) {
    if (rc_st_is_owned(slots, idx)) {
        PyObject *old = (PyObject *)(uintptr_t)slots[idx];
        Py_XDECREF(old);
    }
    slots[idx] = (int64_t)(uintptr_t)obj;
    if (idx < 64) slots[ST_SLOT_OWNED_LO] = (int64_t)((uint64_t)slots[ST_SLOT_OWNED_LO] | (1ULL << idx));
    else slots[ST_SLOT_OWNED_HI] = (int64_t)((uint64_t)slots[ST_SLOT_OWNED_HI] | (1ULL << (idx - 64)));
}

static void rc_st_release_owned(int64_t *slots) {
    uint64_t lo = (uint64_t)slots[ST_SLOT_OWNED_LO];
    uint64_t hi = (uint64_t)slots[ST_SLOT_OWNED_HI];
    slots[ST_SLOT_OWNED_LO] = 0;
    slots[ST_SLOT_OWNED_HI] = 0;
    for (int i = 0; lo && i < 64; i++, lo >>= 1) {
        if (lo & 1ULL) Py_XDECREF((PyObject *)(uintptr_t)slots[i]);
    }
    for (int i = 0; hi && i < 64; i++, hi >>= 1) {
        if (hi & 1ULL) Py_XDECREF((PyObject *)(uintptr_t)slots[64 + i]);
    }
}

/* Locally allocated dictionaries start empty. Guard existing entries before an
   external dictionary can enter the same helper paths. Integer/string keys
   cannot call user equality, and replacing an exact int cannot run a finalizer. */
static int rc_st_dict_arg_ok(PyObject *dict) {
    if (!PyDict_CheckExact(dict)) return 0;
    Py_ssize_t pos = 0;
    PyObject *key, *value;
    while (PyDict_Next(dict, &pos, &key, &value)) {
        if ((!PyLong_CheckExact(key) && !PyUnicode_CheckExact(key)) ||
            (!PyLong_CheckExact(value) && !PyFloat_CheckExact(value)))
            return 0;
    }
    return 1;
}

/* Locally inserted and entry-guarded keys are exact str or exact int. */
static inline int rc_st_dict_key_ok(PyObject *d, PyObject *k) {
    if (PyLong_CheckExact(k)) return 1;
    if (PyUnicode_CheckExact(k))
        return ((PyDictObject *)d)->ma_keys->dk_kind != DICT_KEYS_GENERAL;
    return 0;
}

static int64_t rc_st_list_new(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_a; (void)off_b;
    PyObject *lst = PyList_New(0);
    if (!lst) { PyErr_Clear(); return -1; }
    rc_st_store_owned(slots, (int)(off_d >> 3), lst);
    return 0;
}

static int64_t rc_st_dict_new(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_a; (void)off_b;
    PyObject *d = PyDict_New();
    if (!d) { PyErr_Clear(); return -1; }
    rc_st_store_owned(slots, (int)(off_d >> 3), d);
    return 0;
}

static int64_t rc_st_set_new(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_a; (void)off_b;
    PyObject *s = PySet_New(NULL);
    if (!s) { PyErr_Clear(); return -1; }
    rc_st_store_owned(slots, (int)(off_d >> 3), s);
    return 0;
}

static int64_t rc_st_list_append_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_d;
    PyObject *lst = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *v = PyLong_FromLongLong((long long)slots[off_b >> 3]);
    if (!v) { PyErr_Clear(); return -1; }
    int rc = PyList_Append(lst, v);
    Py_DECREF(v);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_list_append_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_d;
    PyObject *lst = (PyObject *)(uintptr_t)slots[off_a >> 3];
    double dv;
    memcpy(&dv, &slots[off_b >> 3], 8);
    PyObject *v = PyFloat_FromDouble(dv);
    if (!v) { PyErr_Clear(); return -1; }
    int rc = PyList_Append(lst, v);
    Py_DECREF(v);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_list_append_obj(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_d;
    PyObject *lst = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *v = (PyObject *)(uintptr_t)slots[off_b >> 3];
    if (PyList_Append(lst, v) < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_set_add_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_d;
    PyObject *s = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *v = PyLong_FromLongLong((long long)slots[off_b >> 3]);
    if (!v) { PyErr_Clear(); return -1; }
    int rc = PySet_Add(s, v);
    Py_DECREF(v);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_set_add_obj(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_d;
    PyObject *s = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *v = (PyObject *)(uintptr_t)slots[off_b >> 3];
    if (!PyUnicode_CheckExact(v) && !PyLong_CheckExact(v)) return -1;  /* hashing must not run Python code */
    if (PySet_Add(s, v) < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static inline int64_t rc_st_dict_read_obj(int64_t *slots, int64_t off_a, int64_t off_b,
                                           int64_t off_d, int allow_missing, int as_double) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *k = (PyObject *)(uintptr_t)slots[off_b >> 3];
    if (!rc_st_dict_key_ok(d, k)) return -1;
    PyObject *cur = NULL;
    if (PyUnicode_CheckExact(k)) {
        Py_hash_t h = ((PyASCIIObject *)k)->hash;
        if (h == -1) {
            h = PyObject_Hash(k);
            if (h == -1) { PyErr_Clear(); return -1; }
        }
        cur = _PyDict_GetItem_KnownHash(d, k, h);
    } else {
        cur = PyDict_GetItemWithError(d, k);
        if (!cur && PyErr_Occurred()) { PyErr_Clear(); return -1; }
    }
    if (cur == NULL) return allow_missing ? 0 : -1;
    if (as_double) {
        if (!PyFloat_CheckExact(cur)) return -1;
        double value = PyFloat_AS_DOUBLE(cur);
        memcpy(&slots[off_d >> 3], &value, sizeof(value));
        return 0;
    }
    if (!PyLong_CheckExact(cur)) return -1;
    int ovf = 0;
    long long cv = PyLong_AsLongLongAndOverflow(cur, &ovf);
    if (ovf) return -1;
    slots[off_d >> 3] = (int64_t)cv;
    return 0;
}

static int64_t rc_st_dict_get_obj_i64(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_dict_read_obj(slots, a, b, d, 1, 0);
}

static int64_t rc_st_dict_getitem_obj_i64(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_dict_read_obj(slots, a, b, d, 0, 0);
}

static int64_t rc_st_dict_getitem_obj_f64(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_dict_read_obj(slots, a, b, d, 0, 1);
}

static int64_t rc_st_dict_get_i64_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *k = PyLong_FromLongLong((long long)slots[off_b >> 3]);
    if (!k) { PyErr_Clear(); return -1; }
    PyObject *cur = PyDict_GetItemWithError(d, k);
    Py_DECREF(k);
    if (!cur) {
        if (PyErr_Occurred()) { PyErr_Clear(); return -1; }
        return 0;
    }
    if (!PyLong_CheckExact(cur)) return -1;
    int ovf = 0;
    long long cv = PyLong_AsLongLongAndOverflow(cur, &ovf);
    if (ovf) return -1;
    slots[off_d >> 3] = (int64_t)cv;
    return 0;
}

static int64_t rc_st_dict_set_obj_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *k = (PyObject *)(uintptr_t)slots[off_b >> 3];
    if (!rc_st_dict_key_ok(d, k)) return -1;
    PyObject *v = PyLong_FromLongLong((long long)slots[off_d >> 3]);
    if (!v) { PyErr_Clear(); return -1; }
    int rc;
    if (PyUnicode_CheckExact(k)) {
        Py_hash_t h = ((PyASCIIObject *)k)->hash;
        if (h == -1) {
            h = PyObject_Hash(k);
            if (h == -1) { Py_DECREF(v); PyErr_Clear(); return -1; }
        }
        rc = _PyDict_SetItem_KnownHash(d, k, v, h);
    } else {
        rc = PyDict_SetItem(d, k, v);
    }
    Py_DECREF(v);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_dict_set_i64_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *k = PyLong_FromLongLong((long long)slots[off_b >> 3]);
    PyObject *v = PyLong_FromLongLong((long long)slots[off_d >> 3]);
    if (!k || !v) { Py_XDECREF(k); Py_XDECREF(v); PyErr_Clear(); return -1; }
    int rc = PyDict_SetItem(d, k, v);
    Py_DECREF(k);
    Py_DECREF(v);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_dict_inc_obj(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *k = (PyObject *)(uintptr_t)slots[off_b >> 3];
    if (!rc_st_dict_key_ok(d, k)) return -1;
    int64_t delta = slots[off_d >> 3];
    PyObject *cur = NULL;
    Py_hash_t h = -1;
    if (PyUnicode_CheckExact(k)) {
        h = ((PyASCIIObject *)k)->hash;
        if (h == -1) {
            h = PyObject_Hash(k);
            if (h == -1) { PyErr_Clear(); return -1; }
        }
        cur = _PyDict_GetItem_KnownHash(d, k, h);
    } else {
        cur = PyDict_GetItemWithError(d, k);
        if (!cur && PyErr_Occurred()) { PyErr_Clear(); return -1; }
    }
    int64_t next_v = delta;
    if (cur != NULL) {
        if (!PyLong_CheckExact(cur)) return -1;
        int ovf = 0;
        long long cv = PyLong_AsLongLongAndOverflow(cur, &ovf);
        if (ovf) return -1;
        if ((delta > 0 && cv > INT64_MAX - delta) || (delta < 0 && cv < INT64_MIN - delta))
            return -1;
        next_v = (int64_t)cv + delta;
    }
    PyObject *nv = PyLong_FromLongLong((long long)next_v);
    if (!nv) { PyErr_Clear(); return -1; }
    int rc = (h != -1) ? _PyDict_SetItem_KnownHash(d, k, nv, h) : PyDict_SetItem(d, k, nv);
    Py_DECREF(nv);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_dict_has_obj(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *k = (PyObject *)(uintptr_t)slots[off_b >> 3];
    if (!rc_st_dict_key_ok(d, k)) return -1;
    PyObject *cur = NULL;
    if (PyUnicode_CheckExact(k)) {
        Py_hash_t h = ((PyASCIIObject *)k)->hash;
        if (h == -1) {
            h = PyObject_Hash(k);
            if (h == -1) { PyErr_Clear(); return -1; }
        }
        cur = _PyDict_GetItem_KnownHash(d, k, h);
    } else {
        cur = PyDict_GetItemWithError(d, k);
        if (!cur && PyErr_Occurred()) { PyErr_Clear(); return -1; }
    }
    slots[off_d >> 3] = (cur != NULL) ? 1 : 0;
    return 0;
}

static int64_t rc_st_dict_has_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *k = PyLong_FromLongLong((long long)slots[off_b >> 3]);
    if (!k) { PyErr_Clear(); return -1; }
    PyObject *cur = PyDict_GetItemWithError(d, k);
    Py_DECREF(k);
    if (!cur && PyErr_Occurred()) { PyErr_Clear(); return -1; }
    slots[off_d >> 3] = (cur != NULL) ? 1 : 0;
    return 0;
}

static int64_t rc_st_self_call(int argc, int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    StencilExecCtx *ctx = (StencilExecCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    if (!ctx || ctx->rec_depth >= ctx->max_depth) return -1;
    if ((_Py_atomic_load_uintptr_relaxed(ctx->brk) & (_PY_EVAL_EVENTS_MASK & ~(uintptr_t)_PY_GIL_DROP_REQUEST_BIT)) != 0)
        return -1;
    int64_t sub[STENCIL_MAX_SLOTS + 4];
    sub[ST_SLOT_OWNED_LO] = 0;
    sub[ST_SLOT_OWNED_HI] = 0;
    sub[ST_SLOT_OSR_ID] = -1;
    sub[ST_SLOT_EXEC_CTX] = slots[ST_SLOT_EXEC_CTX];
    StencilArgSpec *args = ctx->self->args;
    int base = args[0].kind == ST_ARG_RECEIVER;
    if (ctx->self->n_args != base + argc) return -1;
    if (base) sub[args[0].st_slot] = slots[args[0].st_slot];
    sub[args[base].st_slot] = slots[off_a >> 3];
    if (argc == 2) sub[args[base + 1].st_slot] = slots[off_b >> 3];
    ctx->rec_depth++;
    int64_t tag = ((StencilTrampolineFn)ctx->self->code_mem)(ctx->self->entry_pc, sub, ctx->brk);
    ctx->rec_depth--;
    if (sub[ST_SLOT_OWNED_LO] || sub[ST_SLOT_OWNED_HI]) rc_st_release_owned(sub);
    if (tag != 1 && tag != 7) return -1;
    slots[off_d >> 3] = sub[0];
    return 0;
}

static int64_t rc_st_self_call_i64_1(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_self_call(1, slots, a, b, d);
}

static int64_t rc_st_self_call_i64_2(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_self_call(2, slots, a, b, d);
}

static int64_t rc_st_call_py_obj_1(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *fn = (PyObject *)(uintptr_t)slots[off_a >> 3];
    PyObject *arg = (PyObject *)(uintptr_t)slots[off_b >> 3];
    PyObject *res = PyObject_CallOneArg(fn, arg);
    if (!res) { PyErr_Clear(); return -1; }
    rc_st_store_owned(slots, (int)(off_d >> 3), res);
    return 0;
}

static int64_t rc_st_vobj_new(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int base = (int)(off_a >> 3);
    int64_t desc = slots[off_b >> 3];
    int nargs = (int)((desc >> 8) & 0xF);
    if (nargs < 1 || nargs > 4) return -1;
    PyObject *cls = (PyObject *)(uintptr_t)slots[base];
    PyObject *args[4] = {NULL, NULL, NULL, NULL};
    for (int i = 0; i < nargs; i++) {
        int tag = (int)((desc >> (2 * i)) & 3);
        int64_t raw = slots[base + 1 + i];
        if (tag == 0) {
            args[i] = PyLong_FromLongLong((long long)raw);
        } else if (tag == 1) {
            double dv;
            memcpy(&dv, &raw, sizeof(double));
            args[i] = PyFloat_FromDouble(dv);
        } else {
            args[i] = Py_NewRef(raw ? Py_True : Py_False);
        }
        if (!args[i]) {
            for (int j = 0; j < i; j++) Py_DECREF(args[j]);
            PyErr_Clear();
            return -1;
        }
    }
    PyObject *res = PyObject_Vectorcall(cls, args, (size_t)nargs, NULL);
    for (int i = 0; i < nargs; i++) Py_DECREF(args[i]);
    if (!res) { PyErr_Clear(); return -1; }
    rc_st_store_owned(slots, (int)(off_d >> 3), res);
    return 0;
}

static int64_t rc_st_vstr_from_str(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    PyObject *obj = (PyObject *)(uintptr_t)slots[off_a >> 3];
    if (!PyUnicode_CheckExact(obj) || !PyUnicode_IS_COMPACT_ASCII(obj)) return -1;
    int d = (int)(off_d >> 3);
    slots[d]     = (int64_t)(uintptr_t)PyUnicode_1BYTE_DATA(obj);
    slots[d + 1] = (int64_t)PyUnicode_GET_LENGTH(obj);
    return 0;
}

static int64_t rc_st_vstr_from_bytes(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    PyObject *obj = (PyObject *)(uintptr_t)slots[off_a >> 3];
    if (!PyBytes_CheckExact(obj)) return -1;
    int d = (int)(off_d >> 3);
    slots[d]     = (int64_t)(uintptr_t)PyBytes_AS_STRING(obj);
    slots[d + 1] = (int64_t)PyBytes_GET_SIZE(obj);
    return 0;
}

static inline int rc_st_is_str_ws(uint8_t c) {
    return (c == 0x20 || (c >= 0x09 && c <= 0x0D) || (c >= 0x1C && c <= 0x1F));
}

static inline int rc_st_is_bytes_ws(uint8_t c) {
    return (c == 0x20 || (c >= 0x09 && c <= 0x0D));
}

static int64_t rc_st_vstr_strip_str(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3);
    int d = (int)(off_d >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    int64_t lo = 0, hi = n;
    while (lo < hi && rc_st_is_str_ws(p[lo])) lo++;
    while (hi > lo && rc_st_is_str_ws(p[hi - 1])) hi--;
    slots[d]     = (int64_t)(uintptr_t)(p + lo);
    slots[d + 1] = hi - lo;
    return 0;
}

static int64_t rc_st_vstr_strip_bytes(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3);
    int d = (int)(off_d >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    int64_t lo = 0, hi = n;
    while (lo < hi && rc_st_is_bytes_ws(p[lo])) lo++;
    while (hi > lo && rc_st_is_bytes_ws(p[hi - 1])) hi--;
    slots[d]     = (int64_t)(uintptr_t)(p + lo);
    slots[d + 1] = hi - lo;
    return 0;
}

static int64_t rc_st_vstr_startswith(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int a = (int)(off_a >> 3);
    int b = (int)(off_b >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    const uint8_t *q = (const uint8_t *)(uintptr_t)slots[b];
    int64_t m = slots[b + 1];
    slots[off_d >> 3] = (n >= m && (m == 0 || memcmp(p, q, (size_t)m) == 0)) ? 1 : 0;
    return 0;
}

static int64_t rc_st_vstr_endswith(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int a = (int)(off_a >> 3);
    int b = (int)(off_b >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    const uint8_t *q = (const uint8_t *)(uintptr_t)slots[b];
    int64_t m = slots[b + 1];
    slots[off_d >> 3] = (n >= m && (m == 0 || memcmp(p + n - m, q, (size_t)m) == 0)) ? 1 : 0;
    return 0;
}

#ifdef RC_ST_HAS_X64_INTRIN
static int rc_st_avx2_state = -1;

static int rc_st_has_avx2(void) {
    if (rc_st_avx2_state < 0) {
        int info[4];
        __cpuid(info, 0);
        int max_leaf = info[0];
        int ok = 0;
        if (max_leaf >= 7) {
            __cpuid(info, 1);
            int has_osxsave = (info[2] & (1 << 27)) != 0;
            int has_popcnt  = (info[2] & (1 << 23)) != 0;
            if (has_osxsave && has_popcnt && ((_xgetbv(0) & 0x6) == 0x6)) {
                __cpuidex(info, 7, 0);
                if (info[1] & (1 << 5)) ok = 1;
            }
        }
        rc_st_avx2_state = ok;
    }
    return rc_st_avx2_state;
}

static inline const uint8_t *rc_st_memchr_fast(const uint8_t *p, uint8_t needle, size_t n) {
    if (n >= 32 && rc_st_has_avx2()) {
        __m256i vn = _mm256_set1_epi8((char)needle);
        size_t i = 0;
        for (; i + 32 <= n; i += 32) {
            __m256i chunk = _mm256_loadu_si256((const __m256i *)(p + i));
            uint32_t mask = (uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(chunk, vn));
            if (mask) {
                unsigned long bit;
                _BitScanForward(&bit, mask);
                return p + i + bit;
            }
        }
        if (i < n) return (const uint8_t *)memchr(p + i, needle, n - i);
        return NULL;
    }
    return (const uint8_t *)memchr(p, needle, n);
}

static inline int64_t rc_st_count_byte_fast(const uint8_t *p, uint8_t needle, size_t n) {
    int64_t cnt = 0;
    size_t i = 0;
    if (n >= 32 && rc_st_has_avx2()) {
        __m256i vn = _mm256_set1_epi8((char)needle);
        for (; i + 32 <= n; i += 32) {
            __m256i chunk = _mm256_loadu_si256((const __m256i *)(p + i));
            uint32_t mask = (uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(chunk, vn));
            cnt += (int64_t)__popcnt(mask);
        }
    }
    for (; i < n; i++) {
        if (p[i] == needle) cnt++;
    }
    return cnt;
}
#else
static inline const uint8_t *rc_st_memchr_fast(const uint8_t *p, uint8_t needle, size_t n) {
    return (const uint8_t *)memchr(p, needle, n);
}
static inline int64_t rc_st_count_byte_fast(const uint8_t *p, uint8_t needle, size_t n) {
    int64_t cnt = 0;
    for (size_t i = 0; i < n; i++) if (p[i] == needle) cnt++;
    return cnt;
}
#endif

static int64_t rc_st_vstr_find(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int a = (int)(off_a >> 3);
    int b = (int)(off_b >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    const uint8_t *q = (const uint8_t *)(uintptr_t)slots[b];
    int64_t m = slots[b + 1];
    if (m == 0) { slots[off_d >> 3] = 0; return 0; }
    if (m > n) { slots[off_d >> 3] = -1; return 0; }
    if (m == 1) {
        const uint8_t *hit = rc_st_memchr_fast(p, q[0], (size_t)n);
        slots[off_d >> 3] = hit ? (int64_t)(hit - p) : -1;
        return 0;
    }
    const uint8_t *cur = p;
    const uint8_t *end = p + (n - m + 1);
    while (cur < end) {
        const uint8_t *hit = rc_st_memchr_fast(cur, q[0], (size_t)(end - cur));
        if (!hit) break;
        if (memcmp(hit + 1, q + 1, (size_t)(m - 1)) == 0) {
            slots[off_d >> 3] = (int64_t)(hit - p);
            return 0;
        }
        cur = hit + 1;
    }
    slots[off_d >> 3] = -1;
    return 0;
}

static int64_t rc_st_vstr_lstrip_str(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3), d = (int)(off_d >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1], lo = 0;
    while (lo < n && rc_st_is_str_ws(p[lo])) lo++;
    slots[d] = (int64_t)(uintptr_t)(p + lo);
    slots[d + 1] = n - lo;
    return 0;
}

static int64_t rc_st_vstr_lstrip_bytes(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3), d = (int)(off_d >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1], lo = 0;
    while (lo < n && rc_st_is_bytes_ws(p[lo])) lo++;
    slots[d] = (int64_t)(uintptr_t)(p + lo);
    slots[d + 1] = n - lo;
    return 0;
}

static int64_t rc_st_vstr_rstrip_str(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3), d = (int)(off_d >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t hi = slots[a + 1];
    while (hi > 0 && rc_st_is_str_ws(p[hi - 1])) hi--;
    slots[d] = (int64_t)(uintptr_t)p;
    slots[d + 1] = hi;
    return 0;
}

static int64_t rc_st_vstr_rstrip_bytes(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3), d = (int)(off_d >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t hi = slots[a + 1];
    while (hi > 0 && rc_st_is_bytes_ws(p[hi - 1])) hi--;
    slots[d] = (int64_t)(uintptr_t)p;
    slots[d + 1] = hi;
    return 0;
}

static int64_t rc_st_vstr_count(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int a = (int)(off_a >> 3), b = (int)(off_b >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    const uint8_t *q = (const uint8_t *)(uintptr_t)slots[b];
    int64_t m = slots[b + 1];
    if (m == 0) { slots[off_d >> 3] = n + 1; return 0; }
    if (m > n) { slots[off_d >> 3] = 0; return 0; }
    if (m == 1) {
        slots[off_d >> 3] = rc_st_count_byte_fast(p, q[0], (size_t)n);
        return 0;
    }
    int64_t cnt = 0;
    const uint8_t *cur = p;
    const uint8_t *end = p + (n - m + 1);
    while (cur < end) {
        const uint8_t *hit = rc_st_memchr_fast(cur, q[0], (size_t)(end - cur));
        if (!hit) break;
        if (memcmp(hit + 1, q + 1, (size_t)(m - 1)) == 0) {
            cnt++;
            cur = hit + m;
        } else {
            cur = hit + 1;
        }
    }
    slots[off_d >> 3] = cnt;
    return 0;
}

static int64_t rc_st_vstr_case_impl(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d, int to_upper) {
    int a = (int)(off_a >> 3), b = (int)(off_b >> 3), d = (int)(off_d >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    uint8_t lo_c = to_upper ? 'a' : 'A';
    uint8_t hi_c = to_upper ? 'z' : 'Z';
    int has_chg = 0;
    for (int64_t i = 0; i < n; i++) {
        uint8_t c = p[i];
        if (c >= lo_c && c <= hi_c) { has_chg = 1; break; }
    }
    if (!has_chg) {
        slots[d] = (int64_t)(uintptr_t)p;
        slots[d + 1] = n;
        return 0;
    }
    PyObject *ba = rc_st_is_owned(slots, b) ? (PyObject *)(uintptr_t)slots[b] : NULL;
    if (!ba) {
        Py_ssize_t cap = (n < 64) ? 64 : (Py_ssize_t)n;
        ba = PyByteArray_FromStringAndSize(NULL, cap);
        if (!ba) { PyErr_Clear(); return -1; }
        rc_st_store_owned(slots, b, ba);
    } else if (PyByteArray_GET_SIZE(ba) < (Py_ssize_t)n) {
        if (PyByteArray_Resize(ba, (Py_ssize_t)n) < 0) { PyErr_Clear(); return -1; }
    }
    uint8_t *out = (uint8_t *)PyByteArray_AS_STRING(ba);
    for (int64_t i = 0; i < n; i++) {
        uint8_t c = p[i];
        if (c >= lo_c && c <= hi_c) c = (uint8_t)(to_upper ? (c - 32) : (c + 32));
        out[i] = c;
    }
    slots[d] = (int64_t)(uintptr_t)out;
    slots[d + 1] = n;
    return 0;
}

static int64_t rc_st_vstr_lower(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    return rc_st_vstr_case_impl(slots, off_a, off_b, off_d, 0);
}

static int64_t rc_st_vstr_upper(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    return rc_st_vstr_case_impl(slots, off_a, off_b, off_d, 1);
}

static int64_t rc_st_vstr_split_next(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int a = (int)(off_a >> 3), b = (int)(off_b >> 3), d = (int)(off_d >> 3);
    int64_t pos = slots[a + 2];
    if (pos < 0) {
        slots[d] = 0;
        slots[d + 1] = -1;
        return 0;
    }
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    const uint8_t *q = (const uint8_t *)(uintptr_t)slots[b];
    int64_t m = slots[b + 1];
    const uint8_t *start = p + pos;
    int64_t rem = n - pos;
    if (m <= 0) return -1;
    if (m <= rem) {
        if (m == 1) {
            const uint8_t *hit = rc_st_memchr_fast(start, q[0], (size_t)rem);
            if (hit) {
                slots[d] = (int64_t)(uintptr_t)start;
                slots[d + 1] = (int64_t)(hit - start);
                slots[a + 2] = (int64_t)(hit - p) + 1;
                return 0;
            }
        } else {
            const uint8_t *cur = start;
            const uint8_t *end = p + (n - m + 1);
            while (cur < end) {
                const uint8_t *hit = rc_st_memchr_fast(cur, q[0], (size_t)(end - cur));
                if (!hit) break;
                if (memcmp(hit + 1, q + 1, (size_t)(m - 1)) == 0) {
                    slots[d] = (int64_t)(uintptr_t)start;
                    slots[d + 1] = (int64_t)(hit - start);
                    slots[a + 2] = (int64_t)(hit - p) + m;
                    return 0;
                }
                cur = hit + 1;
            }
        }
    }
    slots[d] = (int64_t)(uintptr_t)start;
    slots[d + 1] = rem;
    slots[a + 2] = -1;
    return 0;
}

static int64_t rc_st_vstr_ws_split_str(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3), d = (int)(off_d >> 3);
    int64_t pos = slots[a + 2];
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    if (pos < 0) { slots[d] = 0; slots[d + 1] = -1; return 0; }
    while (pos < n && rc_st_is_str_ws(p[pos])) pos++;
    if (pos >= n) {
        slots[a + 2] = -1;
        slots[d] = 0;
        slots[d + 1] = -1;
        return 0;
    }
    int64_t start = pos;
    while (pos < n && !rc_st_is_str_ws(p[pos])) pos++;
    slots[d] = (int64_t)(uintptr_t)(p + start);
    slots[d + 1] = pos - start;
    slots[a + 2] = (pos < n) ? pos : -1;
    return 0;
}

static int64_t rc_st_vstr_ws_split_bytes(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int a = (int)(off_a >> 3), d = (int)(off_d >> 3);
    int64_t pos = slots[a + 2];
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    if (pos < 0) { slots[d] = 0; slots[d + 1] = -1; return 0; }
    while (pos < n && rc_st_is_bytes_ws(p[pos])) pos++;
    if (pos >= n) {
        slots[a + 2] = -1;
        slots[d] = 0;
        slots[d + 1] = -1;
        return 0;
    }
    int64_t start = pos;
    while (pos < n && !rc_st_is_bytes_ws(p[pos])) pos++;
    slots[d] = (int64_t)(uintptr_t)(p + start);
    slots[d + 1] = pos - start;
    slots[a + 2] = (pos < n) ? pos : -1;
    return 0;
}

static int64_t rc_st_vstr_unpack_check(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_d;
    if (slots[off_a >> 3] < 0 || slots[off_b >> 3] >= 0) return -1;
    return 0;
}

/* Unlike str.strip(), numeric conversion does not accept ASCII 0x1c..0x1f.
   Both string and bytes stencils operate on ASCII input here. */
static int64_t rc_st_vstr_parse_int_impl(int64_t *slots, int64_t off_a, int64_t off_d) {
    int a = (int)(off_a >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    int64_t lo = 0, hi = n;
    while (lo < hi && rc_st_is_bytes_ws(p[lo])) lo++;
    while (hi > lo && rc_st_is_bytes_ws(p[hi - 1])) hi--;
    if (lo >= hi) return -1;
    int neg = 0;
    if (p[lo] == '-') { neg = 1; lo++; }
    else if (p[lo] == '+') { lo++; }
    /* Leading zeros count too. Defer the configurable limit to int(). */
    if (lo >= hi || hi - lo > _PY_LONG_MAX_STR_DIGITS_THRESHOLD) return -1;
    uint64_t acc = 0;
    uint64_t limit = neg ? ((uint64_t)INT64_MAX + 1ULL) : (uint64_t)INT64_MAX;
    for (int64_t i = lo; i < hi; i++) {
        uint8_t c = p[i];
        if (c < '0' || c > '9') return -1;
        uint64_t digit = (uint64_t)(c - '0');
        if (acc > (limit - digit) / 10ULL) return -1;
        acc = acc * 10ULL + digit;
    }
    int64_t val = neg ? (acc == ((uint64_t)INT64_MAX + 1ULL) ? INT64_MIN : -(int64_t)acc) : (int64_t)acc;
    slots[off_d >> 3] = val;
    return 0;
}

static int64_t rc_st_vstr_parse_int_str(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    return rc_st_vstr_parse_int_impl(slots, off_a, off_d);
}

static int64_t rc_st_vstr_parse_int_bytes(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    return rc_st_vstr_parse_int_impl(slots, off_a, off_d);
}

static const double rc_st_pow10_tab[16] = {
    1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7,
    1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15
};

static int64_t rc_st_vstr_parse_float_impl(int64_t *slots, int64_t off_a, int64_t off_d) {
    int a = (int)(off_a >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    int64_t lo = 0, hi = n;
    while (lo < hi && rc_st_is_bytes_ws(p[lo])) lo++;
    while (hi > lo && rc_st_is_bytes_ws(p[hi - 1])) hi--;
    int64_t slen = hi - lo;
    if (slen <= 0) return -1;

    /* Fast exact IEEE-754 path: [-+]?digits(.digits)? with <= 15 total digits */
    int64_t i = lo;
    int neg = 0;
    if (p[i] == '-') { neg = 1; i++; }
    else if (p[i] == '+') { i++; }
    uint64_t mant = 0;
    int digits = 0, frac = 0, seen_dot = 0, fast_ok = 1;
    while (i < hi) {
        uint8_t c = p[i];
        if (c >= '0' && c <= '9') {
            digits++;
            if (digits > 15) { fast_ok = 0; break; }
            mant = mant * 10ULL + (uint64_t)(c - '0');
            if (seen_dot) frac++;
            i++;
        } else if (c == '.' && !seen_dot) {
            seen_dot = 1;
            i++;
        } else {
            fast_ok = 0;
            break;
        }
    }
    if (fast_ok && digits > 0 && frac <= 15) {
        double dv = (frac == 0) ? (double)mant : ((double)mant / rc_st_pow10_tab[frac]);
        if (neg) dv = -dv;
        memcpy(&slots[off_d >> 3], &dv, 8);
        return 0;
    }

    /* Fallback to CPython's exact David Gay PyOS_string_to_double for exponents / inf / nan / >15 digits.
       Bail out on '_' so CPython's underscore validation rules apply identically. */
    if (slen >= 127) return -1;
    char buf[128];
    for (int64_t k = 0; k < slen; k++) {
        uint8_t c = p[lo + k];
        if (c == '_' || c == 0) return -1;
        buf[k] = (char)c;
    }
    buf[slen] = '\0';
    char *endptr = NULL;
    double dv = PyOS_string_to_double(buf, &endptr, NULL);
    if (PyErr_Occurred() || endptr != buf + slen) {
        PyErr_Clear();
        return -1;
    }
    memcpy(&slots[off_d >> 3], &dv, 8);
    return 0;
}

static int64_t rc_st_vstr_parse_float_str(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    return rc_st_vstr_parse_float_impl(slots, off_a, off_d);
}

static int64_t rc_st_vstr_parse_float_bytes(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    return rc_st_vstr_parse_float_impl(slots, off_a, off_d);
}

static int64_t rc_st_vstr_eq(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int a = (int)(off_a >> 3);
    int b = (int)(off_b >> 3);
    const uint8_t *p = (const uint8_t *)(uintptr_t)slots[a];
    int64_t n = slots[a + 1];
    const uint8_t *q = (const uint8_t *)(uintptr_t)slots[b];
    int64_t m = slots[b + 1];
    slots[off_d >> 3] = (n == m && (n == 0 || memcmp(p, q, (size_t)n) == 0)) ? 1 : 0;
    return 0;
}

static int64_t rc_st_to_bool_pyobj(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    PyObject *obj = (PyObject *)(uintptr_t)slots[off_a >> 3];
    int res;
    if (obj == Py_True) {
        res = 1;
    } else if (obj == Py_False || obj == Py_None) {
        res = 0;
    } else if (PyLong_CheckExact(obj)) {
        res = PyUnstable_Long_IsCompact((PyLongObject *)obj)
            ? (PyUnstable_Long_CompactValue((PyLongObject *)obj) != 0)
            : 1;
    } else if (PyFloat_CheckExact(obj)) {
        res = (PyFloat_AS_DOUBLE(obj) != 0.0);
    } else if (PyUnicode_CheckExact(obj)) {
        res = (PyUnicode_GET_LENGTH(obj) != 0);
    } else if (PyList_CheckExact(obj) || PyTuple_CheckExact(obj) || PyBytes_CheckExact(obj)) {
        res = (Py_SIZE(obj) != 0);
    } else if (PyDict_CheckExact(obj)) {
        res = (((PyDictObject *)obj)->ma_used != 0);
    } else if (PyAnySet_CheckExact(obj)) {
        res = (PySet_GET_SIZE(obj) != 0);
    } else {
        /* Plain records are true. Never call __bool__ or __len__ while
           borrowing a sequence's storage, even for a false result. */
        PyTypeObject *tp = Py_TYPE(obj);
        if ((tp->tp_as_number && tp->tp_as_number->nb_bool) ||
            (tp->tp_as_mapping && tp->tp_as_mapping->mp_length) ||
            (tp->tp_as_sequence && tp->tp_as_sequence->sq_length))
            return -1;
        res = 1;
    }
    slots[off_d >> 3] = res;
    return 0;
}

static PyObject *rc_st_small_ints[256];
static int rc_st_small_ints_ready = 0;

static inline PyObject *rc_st_get_small_int(int64_t kv) {
    if (!rc_st_small_ints_ready) {
        for (int i = 0; i < 256; i++) {
            rc_st_small_ints[i] = PyLong_FromLong(i);
        }
        rc_st_small_ints_ready = 1;
    }
    return rc_st_small_ints[kv];
}

static int64_t rc_st_dict_getitem_i64_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    int64_t kv = slots[off_b >> 3];
    PyObject *v;
    if ((uint64_t)kv < 256ULL) {
        PyObject *k = rc_st_get_small_int(kv);
        v = _PyDict_GetItem_KnownHash(d, k, (Py_hash_t)kv);
    } else {
        PyObject *k = PyLong_FromLongLong((long long)kv);
        if (!k) { PyErr_Clear(); return -1; }
        v = (kv >= 0 && kv < ((1LL << 61) - 1))
            ? _PyDict_GetItem_KnownHash(d, k, (Py_hash_t)kv)
            : PyDict_GetItemWithError(d, k);
        Py_DECREF(k);
    }
    if (!v || !PyLong_CheckExact(v)) { PyErr_Clear(); return -1; }
    if (PyUnstable_Long_IsCompact((PyLongObject *)v)) {
        slots[off_d >> 3] = (int64_t)PyUnstable_Long_CompactValue((PyLongObject *)v);
        return 0;
    }
    int ovf = 0;
    long long lv = PyLong_AsLongLongAndOverflow(v, &ovf);
    if (ovf) return -1;
    slots[off_d >> 3] = (int64_t)lv;
    return 0;
}

static int64_t rc_st_dict_inc_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    int64_t kv = slots[off_b >> 3];
    int64_t delta = slots[off_d >> 3];
    int is_small = ((uint64_t)kv < 256ULL);
    int fast_h = is_small || (kv >= 0 && kv < ((1LL << 61) - 1));
    PyObject *k = is_small ? rc_st_get_small_int(kv) : PyLong_FromLongLong((long long)kv);
    if (!k) { PyErr_Clear(); return -1; }
    PyObject *cur = fast_h ? _PyDict_GetItem_KnownHash(d, k, (Py_hash_t)kv) : PyDict_GetItemWithError(d, k);
    if (!cur && PyErr_Occurred()) { if (!is_small) Py_DECREF(k); PyErr_Clear(); return -1; }
    int64_t next_v = delta;
    if (cur != NULL) {
        if (!PyLong_CheckExact(cur)) { if (!is_small) Py_DECREF(k); return -1; }
        int64_t cv;
        if (PyUnstable_Long_IsCompact((PyLongObject *)cur)) {
            cv = (int64_t)PyUnstable_Long_CompactValue((PyLongObject *)cur);
        } else {
            int ovf = 0;
            long long clv = PyLong_AsLongLongAndOverflow(cur, &ovf);
            if (ovf) { if (!is_small) Py_DECREF(k); return -1; }
            cv = (int64_t)clv;
        }
        if ((delta > 0 && cv > INT64_MAX - delta) || (delta < 0 && cv < INT64_MIN - delta)) {
            if (!is_small) Py_DECREF(k);
            return -1;
        }
        next_v = cv + delta;
    }
    int nv_small = ((uint64_t)next_v < 256ULL);
    PyObject *nv = nv_small ? rc_st_get_small_int(next_v) : PyLong_FromLongLong((long long)next_v);
    if (!nv) { if (!is_small) Py_DECREF(k); PyErr_Clear(); return -1; }
    int rc = fast_h ? _PyDict_SetItem_KnownHash(d, k, nv, (Py_hash_t)kv) : PyDict_SetItem(d, k, nv);
    if (!is_small) Py_DECREF(k);
    if (!nv_small) Py_DECREF(nv);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_dict_get_i64_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    int64_t kv = slots[off_b >> 3];
    int is_small = ((uint64_t)kv < 256ULL);
    int fast_h = is_small || (kv >= 0 && kv < ((1LL << 61) - 1));
    PyObject *k = is_small ? rc_st_get_small_int(kv) : PyLong_FromLongLong((long long)kv);
    if (!k) { PyErr_Clear(); return -1; }
    PyObject *v = fast_h ? _PyDict_GetItem_KnownHash(d, k, (Py_hash_t)kv) : PyDict_GetItemWithError(d, k);
    if (!is_small) Py_DECREF(k);
    if (!v) {
        if (PyErr_Occurred()) { PyErr_Clear(); return -1; }
        return 0; /* default already in slots[off_d >> 3] */
    }
    if (!PyFloat_CheckExact(v)) return -1;
    double dv = PyFloat_AS_DOUBLE(v);
    memcpy(&slots[off_d >> 3], &dv, 8);
    return 0;
}

static int64_t rc_st_dict_set_i64_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    int64_t kv = slots[off_b >> 3];
    double dv;
    memcpy(&dv, &slots[off_d >> 3], 8);
    int is_small = ((uint64_t)kv < 256ULL);
    int fast_h = is_small || (kv >= 0 && kv < ((1LL << 61) - 1));
    PyObject *k = is_small ? rc_st_get_small_int(kv) : PyLong_FromLongLong((long long)kv);
    if (!k) { PyErr_Clear(); return -1; }
    PyObject *fv = PyFloat_FromDouble(dv);
    if (!fv) { if (!is_small) Py_DECREF(k); PyErr_Clear(); return -1; }
    int rc = fast_h ? _PyDict_SetItem_KnownHash(d, k, fv, (Py_hash_t)kv) : PyDict_SetItem(d, k, fv);
    if (!is_small) Py_DECREF(k);
    Py_DECREF(fv);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_dict_inc_i64_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    int64_t kv = slots[off_b >> 3];
    double delta;
    memcpy(&delta, &slots[off_d >> 3], 8);
    int is_small = ((uint64_t)kv < 256ULL);
    int fast_h = is_small || (kv >= 0 && kv < ((1LL << 61) - 1));
    PyObject *k = is_small ? rc_st_get_small_int(kv) : PyLong_FromLongLong((long long)kv);
    if (!k) { PyErr_Clear(); return -1; }
    PyObject *cur = fast_h ? _PyDict_GetItem_KnownHash(d, k, (Py_hash_t)kv) : PyDict_GetItemWithError(d, k);
    if (!cur && PyErr_Occurred()) { if (!is_small) Py_DECREF(k); PyErr_Clear(); return -1; }
    double next_v = delta;
    if (cur != NULL) {
        if (!PyFloat_CheckExact(cur)) { if (!is_small) Py_DECREF(k); return -1; }
        next_v = PyFloat_AS_DOUBLE(cur) + delta;
    }
    PyObject *fv = PyFloat_FromDouble(next_v);
    if (!fv) { if (!is_small) Py_DECREF(k); PyErr_Clear(); return -1; }
    int rc = fast_h ? _PyDict_SetItem_KnownHash(d, k, fv, (Py_hash_t)kv) : PyDict_SetItem(d, k, fv);
    if (!is_small) Py_DECREF(k);
    Py_DECREF(fv);
    if (rc < 0) { PyErr_Clear(); return -1; }
    return 0;
}

static int64_t rc_st_dict_getitem_i64_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    int64_t kv = slots[off_b >> 3];
    PyObject *v;
    if ((uint64_t)kv < 256ULL) {
        PyObject *k = rc_st_get_small_int(kv);
        v = _PyDict_GetItem_KnownHash(d, k, (Py_hash_t)kv);
    } else {
        PyObject *k = PyLong_FromLongLong((long long)kv);
        if (!k) { PyErr_Clear(); return -1; }
        v = (kv >= 0 && kv < ((1LL << 61) - 1))
            ? _PyDict_GetItem_KnownHash(d, k, (Py_hash_t)kv)
            : PyDict_GetItemWithError(d, k);
        Py_DECREF(k);
    }
    if (!v || !PyFloat_CheckExact(v)) { PyErr_Clear(); return -1; }
    double dv = PyFloat_AS_DOUBLE(v);
    memcpy(&slots[off_d >> 3], &dv, 8);
    return 0;
}

static int64_t rc_st_dict_iter_init(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    PyObject *d = (PyObject *)(uintptr_t)slots[off_a >> 3];
    if (!PyDict_CheckExact(d)) return -1;
    int st = (int)(off_d >> 3);
    slots[st]     = (int64_t)(uintptr_t)d;
    slots[st + 1] = 0;
    slots[st + 2] = (int64_t)((PyDictObject *)d)->ma_used;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_dict_next_key_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int st = (int)(off_a >> 3);
    PyObject *d = (PyObject *)(uintptr_t)slots[st];
    if (((PyDictObject *)d)->ma_used != (Py_ssize_t)slots[st + 2]) return -1;
    Py_ssize_t pos = (Py_ssize_t)slots[st + 1];
    PyObject *k = NULL, *v = NULL;
    if (!PyDict_Next(d, &pos, &k, &v)) {
        slots[st + 3] = 1;
        return 0;
    }
    slots[st + 1] = (int64_t)pos;
    int64_t kv;
    if (!rc_st_unbox_i64(k, &kv)) return -1;
    slots[off_d >> 3] = kv;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_dict_next_val_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int st = (int)(off_a >> 3);
    PyObject *d = (PyObject *)(uintptr_t)slots[st];
    if (((PyDictObject *)d)->ma_used != (Py_ssize_t)slots[st + 2]) return -1;
    Py_ssize_t pos = (Py_ssize_t)slots[st + 1];
    PyObject *k = NULL, *v = NULL;
    if (!PyDict_Next(d, &pos, &k, &v)) {
        slots[st + 3] = 1;
        return 0;
    }
    slots[st + 1] = (int64_t)pos;
    int64_t vv;
    if (!rc_st_unbox_i64(v, &vv)) return -1;
    slots[off_d >> 3] = vv;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_dict_next_val_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int st = (int)(off_a >> 3);
    PyObject *d = (PyObject *)(uintptr_t)slots[st];
    if (((PyDictObject *)d)->ma_used != (Py_ssize_t)slots[st + 2]) return -1;
    Py_ssize_t pos = (Py_ssize_t)slots[st + 1];
    PyObject *k = NULL, *v = NULL;
    if (!PyDict_Next(d, &pos, &k, &v)) {
        slots[st + 3] = 1;
        return 0;
    }
    slots[st + 1] = (int64_t)pos;
    if (!PyFloat_CheckExact(v)) return -1;
    double dv = PyFloat_AS_DOUBLE(v);
    memcpy(&slots[off_d >> 3], &dv, 8);
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_dict_next_item_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int st = (int)(off_a >> 3);
    PyObject *d = (PyObject *)(uintptr_t)slots[st];
    if (((PyDictObject *)d)->ma_used != (Py_ssize_t)slots[st + 2]) return -1;
    Py_ssize_t pos = (Py_ssize_t)slots[st + 1];
    PyObject *k = NULL, *v = NULL;
    if (!PyDict_Next(d, &pos, &k, &v)) {
        slots[st + 3] = 1;
        return 0;
    }
    slots[st + 1] = (int64_t)pos;
    int64_t kv, vv;
    if (!rc_st_unbox_i64(k, &kv) || !rc_st_unbox_i64(v, &vv)) return -1;
    slots[off_d >> 3] = kv;
    slots[off_b >> 3] = vv;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_dict_next_item_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int st = (int)(off_a >> 3);
    PyObject *d = (PyObject *)(uintptr_t)slots[st];
    if (((PyDictObject *)d)->ma_used != (Py_ssize_t)slots[st + 2]) return -1;
    Py_ssize_t pos = (Py_ssize_t)slots[st + 1];
    PyObject *k = NULL, *v = NULL;
    if (!PyDict_Next(d, &pos, &k, &v)) {
        slots[st + 3] = 1;
        return 0;
    }
    slots[st + 1] = (int64_t)pos;
    int64_t kv;
    if (!rc_st_unbox_i64(k, &kv) || !PyFloat_CheckExact(v)) return -1;
    double dv = PyFloat_AS_DOUBLE(v);
    slots[off_d >> 3] = kv;
    memcpy(&slots[off_b >> 3], &dv, 8);
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_set_len(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    PyObject *s = (PyObject *)(uintptr_t)slots[off_a >> 3];
    if (!PyAnySet_CheckExact(s)) return -1;
    slots[off_d >> 3] = PySet_GET_SIZE(s);
    return 0;
}

static int64_t rc_st_set_iter_init(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    PyObject *s = (PyObject *)(uintptr_t)slots[off_a >> 3];
    if (!PyAnySet_CheckExact(s)) return -1;
    int st = (int)(off_d >> 3);
    slots[st]     = (int64_t)(uintptr_t)s;
    slots[st + 1] = 0;
    slots[st + 2] = (int64_t)PySet_GET_SIZE(s);
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_set_next_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int st = (int)(off_a >> 3);
    PyObject *s = (PyObject *)(uintptr_t)slots[st];
    if (PySet_GET_SIZE(s) != (Py_ssize_t)slots[st + 2]) return -1;
    Py_ssize_t pos = (Py_ssize_t)slots[st + 1];
    PyObject *k = NULL;
    Py_hash_t h = 0;
    if (!_PySet_NextEntry(s, &pos, &k, &h)) {
        slots[st + 3] = 1;
        return 0;
    }
    slots[st + 1] = (int64_t)pos;
    int64_t kv;
    if (!rc_st_unbox_i64(k, &kv)) return -1;
    slots[off_d >> 3] = kv;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_complex_div(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int a_i = (int)(off_a >> 3), b_i = (int)(off_b >> 3), d_i = (int)(off_d >> 3);
    double a, b, c, d;
    memcpy(&a, &slots[a_i], 8);
    memcpy(&b, &slots[a_i + 1], 8);
    memcpy(&c, &slots[b_i], 8);
    memcpy(&d, &slots[b_i + 1], 8);
    if (isnan(c) || isnan(d)) return -1;
    double abs_c = fabs(c), abs_d = fabs(d);
    double out_re, out_im;
    if (abs_c >= abs_d) {
        if (abs_c == 0.0) return -1; /* ZeroDivisionError */
        double ratio = d / c;
        double denom = c + d * ratio;
        out_re = (a + b * ratio) / denom;
        out_im = (b - a * ratio) / denom;
    } else {
        double ratio = c / d;
        double denom = d + c * ratio;
        out_re = (a * ratio + b) / denom;
        out_im = (b * ratio - a) / denom;
    }
    memcpy(&slots[d_i], &out_re, 8);
    memcpy(&slots[d_i + 1], &out_im, 8);
    return 0;
}

static int64_t rc_st_complex_abs(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    double re, im;
    memcpy(&re, &slots[off_a >> 3], 8);
    memcpy(&im, &slots[off_b >> 3], 8);
    double res = hypot(re, im);
    if (isinf(res) && !isinf(re) && !isinf(im)) return -1; /* OverflowError */
    memcpy(&slots[off_d >> 3], &res, 8);
    return 0;
}

static int64_t rc_st_math_floor(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    double x;
    memcpy(&x, &slots[off_a >> 3], 8);
    if (!isfinite(x)) return -1;
    double r = floor(x);
    if (r < -9223372036854775808.0 || r >= 9223372036854775808.0) return -1;
    slots[off_d >> 3] = (int64_t)r;
    return 0;
}

static int64_t rc_st_math_ceil(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    double x;
    memcpy(&x, &slots[off_a >> 3], 8);
    if (!isfinite(x)) return -1;
    double r = ceil(x);
    if (r < -9223372036854775808.0 || r >= 9223372036854775808.0) return -1;
    slots[off_d >> 3] = (int64_t)r;
    return 0;
}

static int64_t rc_st_math_trunc(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    double x;
    memcpy(&x, &slots[off_a >> 3], 8);
    if (!isfinite(x)) return -1;
    double r = trunc(x);
    if (r < -9223372036854775808.0 || r >= 9223372036854775808.0) return -1;
    slots[off_d >> 3] = (int64_t)r;
    return 0;
}

static int64_t rc_st_math_atan2(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    double y, x;
    memcpy(&y, &slots[off_a >> 3], 8);
    memcpy(&x, &slots[off_b >> 3], 8);
    double r = atan2(y, x);
    memcpy(&slots[off_d >> 3], &r, 8);
    return 0;
}

/* A private, unread list needs no backing store during the loop. Preserve
   the growable list's size limit and allocation failure before entering it.
   This helper runs under the GIL like the original fill. */
static int64_t rc_st_check_size(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)d;
    int64_t n = slots[a >> 3];
    /* b encodes a minimum length in aligned bytes. New programs use
       a distinct helper id above one word so older runtimes reject them. */
    if (b && n < (b >> 3)) return -1;
    if (n <= STENCIL_LOCAL_ARR_CAP) return 0;
    if (n > INT64_MAX / 8) return -1;
    void *probe = PyMem_Malloc((size_t)n * 8);
    if (!probe) return -1;
    PyMem_Free(probe);
    return 0;
}

/* Only a proven full traversal reaches this boundary. Keep the output
   private until all items have been allocated successfully. */
static int64_t rc_st_box_list(int64_t *slots, int64_t a, int64_t d, int kind) {
    RcListStorage *ctx = rc_st_storage(slots);
    int st = (int)(a >> 3);
    if (!ctx) return -1;
    for (int k = 0; k < ctx->count; ++k) {
        if (ctx->indices[k] != st) continue;
        int64_t n = slots[st + 1];
        int64_t *data = ctx->grown[k] ? ctx->grown[k] : ctx->scratch + k * STENCIL_LOCAL_ARR_CAP;
        if (n < 0 || n > ctx->capacity[k] || data != (int64_t *)(uintptr_t)slots[st]) return -1;
        /* The list allocation may run GC. Pin each borrowed reference
           before allocating, then transfer those references to the list. */
        if (kind == ST_HELPER_BOX_REFS)
            for (Py_ssize_t i = 0; i < n; ++i) Py_INCREF((PyObject *)(uintptr_t)data[i]);
        /* BOX_REFS immediately returns this private builder. On GIL builds
           both rc_st_reserve and list storage use PyMem. Transfer an exact
           allocation, preserving the returned list's observable capacity.
           Inline scratch, spare capacity and free-threaded arrays must copy. */
        int transfer = 0;
#ifndef Py_GIL_DISABLED
        transfer = kind == ST_HELPER_BOX_REFS && ctx->grown[k] && n == ctx->capacity[k]
                   && sizeof(PyObject *) == sizeof(*data);
#endif
        PyObject *out = PyList_New(transfer ? 0 : (Py_ssize_t)n);
        if (!out) {
            if (kind == ST_HELPER_BOX_REFS)
                for (Py_ssize_t i = 0; i < n; ++i) Py_DECREF((PyObject *)(uintptr_t)data[i]);
            PyErr_Clear();
            return -1;
        }
        if (kind == ST_HELPER_BOX_REFS) {
            PyListObject *list = (PyListObject *)out;
            if (transfer) {
                ctx->grown[k] = NULL;
                ctx->capacity[k] = slots[st] = slots[st + 1] = 0;
                list->ob_item = (PyObject **)data;
                list->allocated = (Py_ssize_t)n;
                Py_SET_SIZE(list, (Py_ssize_t)n);
            } else if (n) {
                memcpy(list->ob_item, data, (size_t)n * sizeof(PyObject *));
            }
            rc_st_store_owned(slots, (int)(d >> 3), out);
            return 0;
        }
        for (Py_ssize_t i = 0; i < n; ++i) {
            PyObject *item;
            if (kind == ST_HELPER_BOX_FLOATS) {
                double value;
                memcpy(&value, data + i, sizeof(value));
                item = PyFloat_FromDouble(value);
            } else {
                item = PyLong_FromLongLong(data[i]);
            }
            if (!item) { Py_DECREF(out); PyErr_Clear(); return -1; }
            PyList_SET_ITEM(out, i, item);
        }
        rc_st_store_owned(slots, (int)(d >> 3), out);
        return 0;
    }
    return -1;
}

static int64_t rc_st_box_ints(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    return rc_st_box_list(slots, a, d, ST_HELPER_BOX_INTS);
}

static int64_t rc_st_box_floats(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    return rc_st_box_list(slots, a, d, ST_HELPER_BOX_FLOATS);
}

static int64_t rc_st_box_refs(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    return rc_st_box_list(slots, a, d, ST_HELPER_BOX_REFS);
}

/* These guards read a borrowed word. A failed guard restarts Python
   before any visible effect. Never invoke user conversion methods. */
static int64_t rc_st_ref_i64(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    PyObject *obj = (PyObject *)(uintptr_t)slots[a >> 3];
    return obj && rc_st_unbox_i64(obj, &slots[d >> 3]) ? 0 : -1;
}

static int64_t rc_st_ref_f64(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    PyObject *obj = (PyObject *)(uintptr_t)slots[a >> 3];
    if (!obj) return -1;
    double value;
    if (PyFloat_CheckExact(obj)) value = PyFloat_AS_DOUBLE(obj);
    else {
        int64_t integer;
        if (!rc_st_unbox_i64(obj, &integer)) return -1;
        value = (double)integer;
    }
    memcpy(&slots[d >> 3], &value, sizeof(value));
    return 0;
}

/* A dictionary lookup must not call user hash/equality code. The
   unicode-only key table already certifies its stored keys. */
static int rc_st_ref_key(PyObject *key) {
    return PyLong_CheckExact(key) || PyFloat_CheckExact(key) || PyBool_Check(key) ||
           PyUnicode_CheckExact(key) || key == Py_None;
}

static int rc_st_readable_dict(PyObject *dict) {
    if (((PyDictObject *)dict)->ma_keys->dk_kind != DICT_KEYS_GENERAL) return 1;
    Py_ssize_t pos = 0;
    PyObject *key, *value;
    while (PyDict_Next(dict, &pos, &key, &value))
        if (!rc_st_ref_key(key)) return 0;
    return 1;
}

static inline PyObject *rc_st_ref_at(PyObject *owner, int64_t index) {
    Py_ssize_t n = Py_SIZE(owner);
    if (index < 0) index += n;
    if (index < 0 || index >= n) return NULL;
    return PySequence_Fast_GET_ITEM(owner, index);
}

static inline PyObject *rc_st_lookup_item(PyObject *owner, PyObject *key) {
    if (!owner || !key) return NULL;
    PyObject *value;
    if (PyDict_CheckExact(owner)) {
        if (!rc_st_ref_key(key)) return NULL;
        value = PyDict_GetItemWithError(owner, key);
        if (!value) { PyErr_Clear(); return NULL; }
    } else {
        int64_t index;
        if ((!PyList_CheckExact(owner) && !PyTuple_CheckExact(owner)) ||
            !rc_st_unbox_i64(key, &index)) return NULL;
        value = rc_st_ref_at(owner, index);
    }
    return value;
}

static inline PyObject *rc_st_lookup_ref(int64_t *slots, int64_t a, int64_t b) {
    return rc_st_lookup_item((PyObject *)(uintptr_t)slots[a >> 3],
                             (PyObject *)(uintptr_t)slots[b >> 3]);
}

static int64_t rc_st_ref_get(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    PyObject *value = rc_st_lookup_ref(slots, a, b);
    if (!value) return -1;
    slots[d >> 3] = (int64_t)(uintptr_t)value;
    return 0;
}

static int64_t rc_st_ref_gather(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    PyObject *value = rc_st_lookup_ref(slots, a, b);
    if (!value) return -1;
    return rc_st_append_word(slots, d, (int64_t)(uintptr_t)value);
}

/* Resolve a field once per type during this read-only, GIL-held pass.
   Check the class dictionaries directly so no descriptor, hash override
   or lookup hook can run while the program holds borrowed pointers. */
static Py_ssize_t rc_st_ref_offset(PyTypeObject *tp, PyObject *name) {
    if (!(tp->tp_flags & Py_TPFLAGS_HEAPTYPE) ||
        tp->tp_getattro != PyObject_GenericGetAttr || !tp->tp_mro ||
        !PyUnicode_CheckExact(name)) return 0;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(tp->tp_mro); ++i) {
        PyTypeObject *base = (PyTypeObject *)PyTuple_GET_ITEM(tp->tp_mro, i);
        PyObject *dict = PyType_GetDict(base);
        if (!dict || ((PyDictObject *)dict)->ma_keys->dk_kind == DICT_KEYS_GENERAL) return 0;
        PyObject *desc = PyDict_GetItemWithError(dict, name);
        if (desc) return rc_st_member_offset(tp, desc);
        if (PyErr_Occurred()) { PyErr_Clear(); return 0; }
    }
    if (!(tp->tp_flags & Py_TPFLAGS_INLINE_VALUES)) return 0;
    PyDictKeysObject *keys = ((PyHeapTypeObject *)tp)->ht_cached_keys;
    if (!keys || keys->dk_kind != DICT_KEYS_SPLIT ||
        keys->dk_nentries > SHARED_KEYS_MAX_SIZE) return 0;
    int index = rc_st_split_index(keys, name);
    return index < 0 ? 0 : -(index + 1);
}

static Py_ssize_t rc_st_more_types(StencilExecCtx *ctx, PyTypeObject *tp, int64_t field) {
    uintptr_t bits = (uintptr_t)tp;
    unsigned start = (unsigned)((bits >> 4) ^ (bits >> 10) ^ (bits >> 16) ^ field);
    for (unsigned j = 0; j < 32; ++j) {
        unsigned pos = (start + j) & 31;
        uint32_t bit = 1u << pos;
        RcRefField *entry = &ctx->overflow[pos];
        if (!(ctx->occupied & bit)) {
            Py_ssize_t offset = rc_st_ref_offset(tp, ctx->self->field_names[field]);
            if (!offset) return 0;
            entry->type = tp;
            entry->offset = offset;
            ctx->overflow_field[pos] = (uint8_t)field;
            ctx->occupied |= bit;
            return offset;
        }
        if (entry->type == tp && ctx->overflow_field[pos] == field) return entry->offset;
    }
    /* Restart instead of resolving the same class on every iteration. */
    return 0;
}

static inline PyObject *rc_st_read_field(StencilExecCtx *ctx, PyObject *obj, int64_t field) {
    RcRefField *ways = ctx->fields[field];
    PyTypeObject *tp = Py_TYPE(obj);
    Py_ssize_t offset;
    if (ways[0].type == tp) offset = ways[0].offset;
    else if (ways[1].type == tp) offset = ways[1].offset;
    else if (ways[1].type) {
        offset = rc_st_more_types(ctx, tp, field);
        if (!offset) return NULL;
    }
    else {
        /* Keep the first receiver's resolved offset across short calls.
           A nonzero CPython type version guards the MRO and descriptors.
           Retain no object pointer across calls. Instance storage and the
           field value are still checked below on every access. */
        StencilOwner *owner = ctx->self;
        unsigned int version = tp->tp_version_tag;
        if (version && version == owner->field_versions[field]) {
            offset = owner->field_offsets[field];
        } else {
            offset = rc_st_ref_offset(tp, owner->field_names[field]);
            if (!offset) return NULL;
            if (version && !ways[0].type) {
                owner->field_offsets[field] = offset;
                owner->field_versions[field] = version;
            }
        }
        ways[1] = ways[0];
        ways[0].type = tp;
        ways[0].offset = offset;
    }
    PyObject *value;
    if (offset < 0) {
        PyDictValues *values = _PyObject_InlineValues(obj);
        Py_ssize_t index = -offset - 1;
        if (!values->valid || index >= values->capacity) return NULL;
        value = values->values[index];
    } else {
        value = *(PyObject **)((char *)obj + offset);
    }
    return value;
}

static int64_t rc_st_ref_field(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    StencilExecCtx *ctx = (StencilExecCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    PyObject *obj = (PyObject *)(uintptr_t)slots[a >> 3];
    int64_t field = slots[b >> 3];
    if (!ctx || !obj || field < 0 || field >= ctx->self->n_fields) return -1;
    PyObject *value = rc_st_read_field(ctx, obj, field);
    if (!value) return -1;
    slots[d >> 3] = (int64_t)(uintptr_t)value;
    return 0;
}

/* A nested owner has no entry guard. Validate it at the point of use.
   Only unicode tables certify their keys in constant time here. */
static int64_t rc_st_ref_indirect(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    PyObject *owner = (PyObject *)(uintptr_t)slots[a >> 3];
    if (!owner || (PyDict_CheckExact(owner) &&
        ((PyDictObject *)owner)->ma_keys->dk_kind == DICT_KEYS_GENERAL)) return -1;
    return rc_st_ref_get(slots, a, b, d);
}

static int64_t rc_st_ref_item(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    PyObject *owner = (PyObject *)(uintptr_t)slots[a >> 3];
    if (!owner || (!PyList_CheckExact(owner) && !PyTuple_CheckExact(owner))) return -1;
    PyObject *value = rc_st_ref_at(owner, slots[b >> 3]);
    if (!value) return -1;
    slots[d >> 3] = (int64_t)(uintptr_t)value;
    return 0;
}

/* A complete projection has known length and exactly one write per
   iteration. Reserve once and leave result ownership to BOX_REFS. */
static inline int64_t rc_st_batch_refs(int64_t *slots, int64_t a, int64_t b, int64_t d, int op) {
    StencilExecCtx *ctx = (StencilExecCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    PyObject **src = (PyObject **)(uintptr_t)slots[a >> 3];
    int64_t n = slots[(a >> 3) + 1], selector = slots[b >> 3];
    if (!ctx || n < 0 || (n && !src)) return -1;
    PyObject *owner = (PyObject *)(uintptr_t)selector;
    if (op == ST_HELPER_BATCH_GET) {
        if (!owner) return -1;
        if (PyDict_CheckExact(owner)) {
            PyDictKeysObject *keys = ((PyDictObject *)owner)->ma_keys;
            /* Count tombstones too. Avoid linear validation for sparse reads. */
            if (keys->dk_kind == DICT_KEYS_GENERAL &&
                (keys->dk_nentries > 16 && keys->dk_nentries > n)) return -1;
            if (!rc_st_readable_dict(owner)) return -1;
        } else if (!PyList_CheckExact(owner) && !PyTuple_CheckExact(owner)) return -1;
    }
    if (op == ST_HELPER_BATCH_FIELD &&
        (selector < 0 || selector >= ctx->self->n_fields)) return -1;
    int st = (int)(d >> 3);
    int64_t *dst = rc_st_reserve(slots, st, n, 0);
    if (!dst) return -1;
    for (int64_t i = 0; i < n; ++i) {
        if ((i & 255) == 0 && (_Py_atomic_load_uintptr_relaxed(ctx->brk) & RC_ST_POLL_MASK))
            return -1;
        PyObject *value;
        if (op == ST_HELPER_BATCH_GET) {
            value = rc_st_lookup_item(owner, src[i]);
        } else if (op == ST_HELPER_BATCH_FIELD) {
            value = rc_st_read_field(ctx, src[i], selector);
        } else {
            if (!PyList_CheckExact(src[i]) && !PyTuple_CheckExact(src[i])) return -1;
            value = rc_st_ref_at(src[i], selector);
        }
        if (!value) return -1;
        dst[i] = (int64_t)(uintptr_t)value;
    }
    slots[st + 1] = n;
    return 0;
}

static int64_t rc_st_batch_get(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_batch_refs(slots, a, b, d, ST_HELPER_BATCH_GET);
}

static int64_t rc_st_batch_field(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_batch_refs(slots, a, b, d, ST_HELPER_BATCH_FIELD);
}

static int64_t rc_st_batch_item(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    return rc_st_batch_refs(slots, a, b, d, ST_HELPER_BATCH_ITEM);
}

/* Straight-line operations keep exact builtins boxed. No reflected methods,
   coercion hooks or mutation on a guard miss. Each result has a fresh owner
   slot, including temporaries that have since been copied to other locals. */
static inline int rc_st_number(PyObject *x) {
    return PyLong_CheckExact(x) || PyFloat_CheckExact(x) ||
           PyComplex_CheckExact(x) || PyBool_Check(x);
}

static inline int64_t rc_st_keep(int64_t *slots, int64_t d, PyObject *value) {
    if (!value) {
        /* Restart ordinary, pure failures to preserve the exact traceback
           and Python locals. Leave interrupts and resource errors pending. */
        if (PyErr_ExceptionMatches(PyExc_ArithmeticError) ||
            PyErr_ExceptionMatches(PyExc_TypeError) ||
            PyErr_ExceptionMatches(PyExc_ValueError))
            PyErr_Clear();
        return -1;
    }
    /* Two NaNs can propagate different sign or payload bits in CPython's
       specialized bytecode and its abstract numeric slots. Restart at the
       first nonfinite result, before a later operation can hide it. */
    if ((PyFloat_CheckExact(value) && !isfinite(PyFloat_AS_DOUBLE(value))) ||
        (PyComplex_CheckExact(value) &&
         (!isfinite(((PyComplexObject *)value)->cval.real) ||
          !isfinite(((PyComplexObject *)value)->cval.imag)))) {
        Py_DECREF(value);
        return -1;
    }
    rc_st_store_owned(slots, (int)(d >> 3), value);
    return 0;
}

/* Dropping the same k low digits gives a/(b+1) < |x/y| < (a+1)/b.
   For a = q*b+r, r >= q proves q < |x/y| < q+1. Exact multiples
   and ambiguous prefixes use the normal arbitrary-precision slot. */
static PyObject *rc_st_long_floor(PyLongObject *x, PyLongObject *y) {
    Py_ssize_t nx = _PyLong_DigitCount(x), ny = _PyLong_DigitCount(y);
    if (nx >= 3 && (nx == ny || nx == ny + 1)) {
        const digit *xd = x->long_value.ob_digit, *yd = y->long_value.ob_digit;
        uint64_t a = ((uint64_t)xd[nx-1] << PyLong_SHIFT) | xd[nx-2];
        uint64_t b = yd[ny-1];
        if (nx == ny) b = (b << PyLong_SHIFT) | yd[ny-2];
        uint64_t q = a / b;
        if (a % b >= q) {
            int opposite = _PyLong_IsNegative(x) != _PyLong_IsNegative(y);
            return PyLong_FromLongLong(opposite ? -1 - (int64_t)q : (int64_t)q);
        }
    }
    return PyLong_Type.tp_as_number->nb_floor_divide((PyObject *)x, (PyObject *)y);
}

#define RC_ST_BINARY(name, slot) \
static int64_t rc_st_##name(int64_t *slots, int64_t a, int64_t b, int64_t d) { \
    PyObject *x = (PyObject *)(uintptr_t)slots[a >> 3]; \
    PyObject *y = (PyObject *)(uintptr_t)slots[b >> 3]; \
    if (!x || !y) return -1; \
    if (PyLong_CheckExact(x) && PyLong_CheckExact(y)) { \
        if (PyNumber_##name == PyNumber_FloorDivide) \
            return rc_st_keep(slots, d, rc_st_long_floor((PyLongObject *)x, (PyLongObject *)y)); \
        return rc_st_keep(slots, d, PyLong_Type.tp_as_number->nb_##slot(x, y)); \
    } \
    if (!(rc_st_number(x) && rc_st_number(y)) && \
        !(PyNumber_##name == PyNumber_Add && Py_TYPE(x) == Py_TYPE(y) && \
          (PyUnicode_CheckExact(x) || PyBytes_CheckExact(x)))) return -1; \
    return rc_st_keep(slots, d, PyNumber_##name(x, y)); \
}
RC_ST_BINARY(Add, add)
RC_ST_BINARY(And, and)
RC_ST_BINARY(FloorDivide, floor_divide)
RC_ST_BINARY(Lshift, lshift)
RC_ST_BINARY(Multiply, multiply)
RC_ST_BINARY(Remainder, remainder)
RC_ST_BINARY(Or, or)
RC_ST_BINARY(Rshift, rshift)
RC_ST_BINARY(Subtract, subtract)
RC_ST_BINARY(TrueDivide, true_divide)
RC_ST_BINARY(Xor, xor)
#undef RC_ST_BINARY

static int64_t rc_st_ref_int(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    return rc_st_keep(slots, d, PyLong_FromLongLong(slots[a >> 3]));
}

static int64_t rc_st_ref_float(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    double x;
    memcpy(&x, slots + (a >> 3), sizeof(x));
    return rc_st_keep(slots, d, PyFloat_FromDouble(x));
}

/* Comparison returns a boolean word, never an owned reference. Avoid
   RichCompareBool's identity shortcut (the same NaN is unequal to itself). */
#define RC_ST_COMPARE(op) \
static int64_t rc_st_cmp_##op(int64_t *slots, int64_t a, int64_t b, int64_t d) { \
    PyObject *x = (PyObject *)(uintptr_t)slots[a >> 3]; \
    PyObject *y = (PyObject *)(uintptr_t)slots[b >> 3]; \
    if (!x || !y || (!(rc_st_number(x) && rc_st_number(y)) && \
        !(Py_TYPE(x) == Py_TYPE(y) && (PyUnicode_CheckExact(x) || PyBytes_CheckExact(x))))) return -1; \
    PyObject *v = PyObject_RichCompare(x, y, Py_##op); \
    if (!v) return rc_st_keep(slots, d, NULL); \
    slots[d >> 3] = v == Py_True; \
    Py_DECREF(v); \
    return 0; \
}
RC_ST_COMPARE(LT)
RC_ST_COMPARE(LE)
RC_ST_COMPARE(EQ)
RC_ST_COMPARE(NE)
RC_ST_COMPARE(GT)
RC_ST_COMPARE(GE)
#undef RC_ST_COMPARE

static int64_t rc_st_ref_hold(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    (void)b;
    PyObject *value = (PyObject *)(uintptr_t)slots[a >> 3];
    if (!value) return -1;
    return rc_st_keep(slots, d, Py_NewRef(value));
}

static int64_t rc_st_ref_tuple(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    /* Both ends of the inclusive span are checked by the stitcher. */
    if (b < a) return -1;
    Py_ssize_t n = ((b - a) >> 3) + 1;
    PyObject *tuple = PyTuple_New(n);
    if (!tuple) return -1;
    for (Py_ssize_t i = 0; i < n; ++i) {
        PyObject *item = (PyObject *)(uintptr_t)slots[(a >> 3) + i];
        if (!item) { Py_DECREF(tuple); return -1; }
        PyTuple_SET_ITEM(tuple, i, Py_NewRef(item));
    }
    return rc_st_keep(slots, d, tuple);
}

static PyObject *range_sum(const int *, int64_t, int64_t, int64_t, int64_t, int64_t);

/* The planner supplies start, stop, step, accumulator and c,b,a. Keep
   endpoints within signed 32 bits so every product in range_sum fits.
   The result itself is arbitrary precision. Empty ranges must preserve
   the original accumulator object and a zero step must still raise. */
static int64_t rc_st_range_sum(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    if (a != 0 || b != 6 * 8 || d != 7 * 8) return -1;
    for (int i = 0; i < 7; ++i) {
        if (i != 3 && (slots[i] < INT32_MIN || slots[i] > INT32_MAX)) return -1;
    }
    int64_t x = slots[0], stop = slots[1], step = slots[2];
    if (step == 0 || (step > 0 ? x >= stop : x <= stop)) return -1;
    int64_t n = 1 + (stop - x - (step > 0 ? 1 : -1)) / step;
    int64_t y = x + (n - 1) * step;
    int coeff[] = {(int)slots[4], (int)slots[5], (int)slots[6]};
    if (rc_st_keep(slots, d, range_sum(coeff, slots[3], x, y, step, n)) < 0) return -1;
    StencilExecCtx *ctx = (StencilExecCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    ctx->self->closed_forms++;
    return 0;
}

static const StencilHelperFn STENCIL_HELPERS[ST_HELPER_COUNT] = {
    rc_st_list_new,
    rc_st_dict_new,
    rc_st_set_new,
    rc_st_list_append_i64,
    rc_st_list_append_f64,
    rc_st_list_append_obj,
    rc_st_set_add_i64,
    rc_st_set_add_obj,
    rc_st_dict_get_obj_i64,
    rc_st_dict_get_i64_i64,
    rc_st_dict_set_obj_i64,
    rc_st_dict_set_i64_i64,
    rc_st_dict_inc_obj,
    rc_st_dict_has_obj,
    rc_st_dict_has_i64,
    rc_st_self_call_i64_1,
    rc_st_self_call_i64_2,
    rc_st_call_py_obj_1,
    rc_st_vobj_new,
    rc_st_vstr_from_str,
    rc_st_vstr_from_bytes,
    rc_st_vstr_strip_str,
    rc_st_vstr_strip_bytes,
    rc_st_vstr_startswith,
    rc_st_vstr_endswith,
    rc_st_vstr_find,
    rc_st_vstr_eq,
    rc_st_to_bool_pyobj,
    rc_st_dict_getitem_i64_i64,
    rc_st_dict_inc_i64,
    rc_st_vstr_lstrip_str,
    rc_st_vstr_lstrip_bytes,
    rc_st_vstr_rstrip_str,
    rc_st_vstr_rstrip_bytes,
    rc_st_vstr_count,
    rc_st_vstr_lower,
    rc_st_vstr_upper,
    rc_st_vstr_split_next,
    rc_st_vstr_ws_split_str,
    rc_st_vstr_ws_split_bytes,
    rc_st_vstr_unpack_check,
    rc_st_vstr_parse_int_str,
    rc_st_vstr_parse_int_bytes,
    rc_st_vstr_parse_float_str,
    rc_st_vstr_parse_float_bytes,
    rc_st_dict_get_i64_f64,
    rc_st_dict_set_i64_f64,
    rc_st_dict_inc_i64_f64,
    rc_st_dict_getitem_i64_f64,
    rc_st_dict_iter_init,
    rc_st_dict_next_key_i64,
    rc_st_dict_next_val_i64,
    rc_st_dict_next_val_f64,
    rc_st_dict_next_item_i64,
    rc_st_dict_next_item_f64,
    rc_st_set_iter_init,
    rc_st_set_next_i64,
    rc_st_complex_div,
    rc_st_complex_abs,
    rc_st_int_pow,
    rc_st_math_floor,
    rc_st_math_ceil,
    rc_st_math_trunc,
    rc_st_math_atan2,
    RC_MAP_HELPERS,
    rc_st_set_len,
    rc_st_dict_getitem_obj_i64,
    rc_st_dict_getitem_obj_f64,
    rc_st_local_fill,
    rc_st_local_append,
    rc_st_i64_row,
    rc_st_local_range,
    rc_st_local_pop,
    rc_st_local_clear,
    rc_st_local_reverse,
    rc_st_check_size,
    rc_st_check_size,
    rc_st_box_ints,
    rc_st_box_floats,
    rc_st_local_insert,
    rc_st_local_copy,
    rc_st_local_reverse_prefix,
    rc_st_ref_i64,
    rc_st_ref_f64,
    rc_st_box_refs,
    rc_st_ref_get,
    rc_st_ref_gather,
    rc_st_ref_field,
    rc_st_ref_indirect,
    rc_st_ref_item,
    rc_st_batch_get,
    rc_st_batch_field,
    rc_st_batch_item,
    rc_st_Add,
    rc_st_And,
    rc_st_FloorDivide,
    rc_st_Lshift,
    rc_st_Multiply,
    rc_st_Remainder,
    rc_st_Or,
    rc_st_Rshift,
    rc_st_Subtract,
    rc_st_TrueDivide,
    rc_st_Xor,
    rc_st_ref_tuple,
    rc_st_ref_int,
    rc_st_ref_float,
    rc_st_ref_hold,
    rc_st_cmp_LT, rc_st_cmp_LE, rc_st_cmp_EQ, rc_st_cmp_NE, rc_st_cmp_GT, rc_st_cmp_GE,
    rc_st_range_sum,
};

/* Locals, evaluation stack entries and normal numeric results share the
   same scalar representation. The returned reference belongs to the caller. */
static inline PyObject *rc_st_box_value(int kind, int64_t bits) {
    if (kind == ST_OSR_I64) return PyLong_FromLongLong((long long)bits);
    if (kind == ST_OSR_F64) {
        double value;
        memcpy(&value, &bits, sizeof(value));
        return PyFloat_FromDouble(value);
    }
    if (kind == ST_OSR_BOOL) return PyBool_FromLong(bits != 0);
    if (kind == ST_OSR_PYOBJ && bits) return Py_NewRef((PyObject *)(uintptr_t)bits);
    return NULL;
}

static int stencil_osr_materialize(StencilOwner *self, _PyInterpreterFrame *frame, PyCodeObject *code,
                                   int64_t *slots, int deopt_id) {
    if (deopt_id < 0 || deopt_id >= self->n_deopts || !self->deopts) return 0;
    const StencilDeoptPoint *dp = &self->deopts[deopt_id];
    PyObject *loc_vals[STENCIL_MAX_OSR_LOCALS];
    PyObject *stk_vals[STENCIL_MAX_OSR_STACK];
    int nl = 0, ns = 0;

    for (int i = 0; i < dp->n_locals; i++) {
        const StencilOsrLocal *lc = &dp->locals[i];
        if (lc->kind == ST_OSR_PYOBJ && !slots[lc->st_slot]) {
            loc_vals[nl++] = NULL;  /* keep the unassigned local untouched */
            continue;
        }
        PyObject *v = rc_st_box_value(lc->kind, slots[lc->st_slot]);
        if (!v) { PyErr_Clear(); goto fail; }
        loc_vals[nl++] = v;
    }

    for (int i = 0; i < dp->n_stack; i++) {
        const StencilOsrStack *sk = &dp->stack[i];
        PyObject *v = NULL;
        if (sk->kind <= ST_OSR_PYOBJ) {
            v = rc_st_box_value(sk->kind, slots[sk->st_slot]);
        } else if (sk->kind == ST_OSR_RANGE_ITER) {
            int64_t cur = slots[sk->st_slot];
            int64_t stop = slots[sk->aux1];
            int64_t step = (sk->aux2 == 255) ? 1 : slots[sk->aux2];
            PyObject *rng = PyObject_CallFunction((PyObject *)&PyRange_Type, "LLL",
                                                  (long long)cur, (long long)stop, (long long)step);
            if (rng) {
                v = PyObject_GetIter(rng);
                Py_DECREF(rng);
            }
        } else if (sk->kind == ST_OSR_LIST_ITER) {
            if (!sk->aux2 && PyStackRef_IsNull(frame->localsplus[sk->st_slot])) goto fail;
            PyObject *lst = (sk->aux2 == 1)
                ? (PyObject *)(uintptr_t)slots[sk->st_slot]
                : PyStackRef_AsPyObjectBorrow(frame->localsplus[sk->st_slot]);
            if (lst && PyList_CheckExact(lst)) {
                PyObject *it = PyObject_GetIter(lst);
                if (it && Py_TYPE(it) == &PyListIter_Type) {
                    ((_PyListIterObject *)it)->it_index = (Py_ssize_t)slots[sk->aux1];
                    v = it;
                } else {
                    Py_XDECREF(it);
                }
            }
        }
        if (!v) { PyErr_Clear(); goto fail; }
        stk_vals[ns++] = v;
    }

    for (int i = 0; i < nl; i++) {
        if (!loc_vals[i]) continue;
        uint8_t py_slot = dp->locals[i].py_slot;
        PyStackRef_XCLOSE(frame->localsplus[py_slot]);
        frame->localsplus[py_slot] = PyStackRef_FromPyObjectSteal(loc_vals[i]);
    }
    _PyStackRef *base = _PyFrame_Stackbase(frame);
    while (frame->stackpointer > base) {
        PyStackRef_CLOSE(*--frame->stackpointer);
    }
    for (int i = 0; i < ns; i++) {
        *frame->stackpointer++ = PyStackRef_FromPyObjectSteal(stk_vals[i]);
    }
    frame->instr_ptr = _PyCode_CODE(code) + dp->pc / 2;
    return 1;

fail:
    for (int i = 0; i < nl; i++) Py_XDECREF(loc_vals[i]);
    for (int i = 0; i < ns; i++) Py_DECREF(stk_vals[i]);
    return 0;
}

static inline int bounded_double(PyObject *item, double *value) {
    if (PyFloat_CheckExact(item)) {
        *value = PyFloat_AS_DOUBLE(item);
        return isfinite(*value);
    }
    int64_t x;
    if (!rc_st_unbox_i64(item, &x) || x <= -65536 || x >= 65536) return 0;
    *value = (double)x;
    return 1;
}

/* Same-shape rows keep their address/length table. Only the flattened
   data needs patching. This pack is private and the caller destroys it
   on any failed conversion, before retrying the ordinary layout path. */
static int rc_st_check_pack(StencilTuplePack *pack, PyObject *obj, int kind,
                            int widen, RcDepStats *stats) {
    RcDepDelta delta;
    RcDeps *d = pack->deps;
    RcDepBatch batch;
    batch.used = batch.serial = 0;
    if (!rc_dep_check(d, obj, stats, &delta, &batch)) return 0;
    if (!delta.count) {
        ++stats->hits;
        stats->slots += rc_dep_slots(d);
        return 1;
    }
    for (int k = 0; k < delta.count; ++k) {
        Py_ssize_t j = delta.pos[k];
        PyObject *v = delta.value[k];
        if (kind == ST_ARG_I64_SEQ_RO || kind == ST_ARG_I64_ROWS) {
            if (kind == ST_ARG_I64_ROWS) j += 2 * d->size;
            if (!rc_st_unbox_i64(v, (int64_t *)pack->data + j)) return 0;
        } else {
            double *out = (double *)pack->data + j;
            if (widen) {
                if (!bounded_double(v, out)) return 0;
            } else if (PyFloat_CheckExact(v)) {
                *out = PyFloat_AS_DOUBLE(v);
            } else if (kind == ST_ARG_NUMERIC_SEQ_RO) {
                int64_t x;
                if (!rc_st_unbox_i64(v, &x)) return 0;
                *out = (double)x;
            } else return 0;
        }
    }
    rc_dep_apply(d, &delta);
    rc_dep_repaired(stats, delta.count, delta.count);
    return 1;
}

/* Probe the last failed position before allocating or copying any column.
   A successful probe never replaces the full bounds checks during packing. */
static int can_widen(StencilOwner *head, _PyInterpreterFrame *frame) {
    for (int i = 0; i < head->n_args; ++i) {
        PyObject *seq = PyStackRef_AsPyObjectBorrow(frame->localsplus[head->args[i].py_slot]);
        if ((!PyList_CheckExact(seq) && !PyTuple_CheckExact(seq)) || !Py_SIZE(seq) ||
            !PyFloat_CheckExact(PySequence_Fast_GET_ITEM(seq, 0))) return 0;
        double dummy;
        if (i == head->failed_column && head->failed_index < Py_SIZE(seq) &&
            !bounded_double(PySequence_Fast_GET_ITEM(seq, head->failed_index), &dummy)) return 0;
    }
    return 1;
}

/* Only the exact builtin may supply this compact iterator. Its three C
   longs fit signed 32 bits on Windows. Widen before computing the bound. */
static inline int rc_compact_range(PyObject *obj, int64_t *first, int64_t *step,
                                   Py_ssize_t *count) {
    if (!Py_IS_TYPE(obj, &PyRange_Type)) return 0;
    PyObject *it = PyObject_GetIter(obj);
    if (!it) { PyErr_Clear(); return 0; }
    if (!Py_IS_TYPE(it, &PyRangeIter_Type)) { Py_DECREF(it); return 0; }
    _PyRangeIterObject *r = (_PyRangeIterObject *)it;
    *first = r->start;
    *step = r->step;
    *count = r->len;
    Py_DECREF(it);
    return 1;
}

static int stencil_dispatch(PyThreadState *thread, _PyInterpreterFrame *frame, int event,
                            PyObject *object, PyObject **result) {
    if (event != Py_RP_START) return Py_RP_DECLINE;
    StencilOwner *self = (StencilOwner *)object;
    PyCodeObject *code = _PyFrame_GetCode(frame);
    if (!self->code_ref || PyWeakref_GET_OBJECT(self->code_ref) != (PyObject *)code)
        return Py_RP_DECLINE;
    /* Count starts once on the head, including failed argument guards.
       A retry with another numeric layout is still the same invocation. */
    self->dispatches++;
    /* A sample selects a candidate only. Its normal guards still check
       every element and every binding. Never replay after running a body. */
    unsigned mixed = 0;
    int require_refs = 0;
select_layout:
    self = (StencilOwner *)object;
    unsigned retryable = 0;
    int widen = 0;
    if (self->alternate) {
        /* A bit per argument, independent of the number of compiled layouts.
           A mixed sample needs a proven conversion for that column. */
        unsigned ints = mixed, floats = mixed, buffers = 0, ranges = 0;
        for (int i = 0; i < self->n_args; ++i) {
            if (self->args[i].kind == ST_ARG_PYOBJ) continue;
            _PyStackRef ref = frame->localsplus[self->args[i].py_slot];
            if (PyStackRef_IsNull(ref)) return Py_RP_DECLINE;
            PyObject *obj = PyStackRef_AsPyObjectBorrow(ref);
            unsigned bit = 1u << i;
            if (PyLong_CheckExact(obj)) ints |= bit;
            else if (PyFloat_CheckExact(obj)) floats |= bit;
            else if (Py_IS_TYPE(obj, &PyRange_Type)) ranges |= bit;
            else if (PyList_CheckExact(obj) || PyTuple_CheckExact(obj)) {
                Py_ssize_t n = Py_SIZE(obj);
                if (!n) continue;
                PyObject **items = PySequence_Fast_ITEMS(obj);
                PyObject *sample[3] = {items[0], items[n / 2], items[n - 1]};
                for (int j = 0; j < 3; j++) {
                    if (PyLong_CheckExact(sample[j])) ints |= bit;
                    else if (PyFloat_CheckExact(sample[j])) floats |= bit;
                    else if (PyBool_Check(sample[j]) || PyComplex_CheckExact(sample[j])) require_refs = 1;
                    else return Py_RP_DECLINE;
                }
            } else buffers |= bit;
        }
        StencilOwner *chosen = NULL;
        if (!buffers) retryable = ~(ints & floats);
        for (StencilOwner *p = self; p; p = (StencilOwner *)p->alternate) {
            int i;
            for (i = 0; i < p->n_args; ++i) {
                unsigned bit = 1u << i;
                int k = p->args[i].kind;
                if (k == ST_ARG_RANGE || (ranges & bit)) {
                    if (k != ST_ARG_RANGE || !(ranges & bit)) break;
                    continue;
                }
                if (k == ST_ARG_I64_SEQ_RW || k == ST_ARG_F64_SEQ_RW) continue;
                if (k == ST_ARG_PYOBJ) continue;
                if (require_refs && k != ST_ARG_REF_SEQ_RO) break;
                if (k == ST_ARG_REF_SEQ_RO || k == ST_ARG_NUMERIC_SEQ_RO) {
                    if (buffers & bit) break;
                } else if (k == ST_ARG_I64 || k == ST_ARG_I64_SEQ_RO) {
                    if (floats & bit) break;
                } else if (ints & bit) break;
            }
            if (i == p->n_args) { chosen = p; break; }
        }
        if (!chosen) return Py_RP_DECLINE;
        /* Only widen in place of the reference fallback. All normal
           typed bodies, especially exact integer results, take priority. */
        if (!require_refs && !buffers && (self->guard_flags & ST_GUARD_BOUNDED_FLOAT) &&
            chosen->args[0].kind == ST_ARG_REF_SEQ_RO && can_widen(self, frame)) {
            for (StencilOwner *p = self; p; p = (StencilOwner *)p->alternate) {
                int i = 0;
                while (i < p->n_args && p->args[i].kind == ST_ARG_F64_SEQ_RO) ++i;
                if (i == p->n_args) {
                    chosen = p;
                    widen = 1;
                    break;
                }
            }
        }
        self = chosen;
    }
    if (thread->current_frame != frame || !tier0_unobserved(thread, code) ||
        !stencil_guards_ok(self, frame, thread))
        return Py_RP_DECLINE;
    if (self->n_helpers && (self->guard_flags &
            (ST_GUARD_PRIVATE_LISTS | ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT))) {
        if (thread->py_recursion_remaining <= 1) return Py_RP_DECLINE;
        for (int i = 0; i < self->n_helpers; ++i) {
            PyFunctionObject *fn = (PyFunctionObject *)self->helpers[i].function;
            if (fn->func_globals != frame->f_globals || fn->func_builtins != frame->f_builtins ||
                !tier0_unobserved(thread, (PyCodeObject *)fn->func_code))
                return Py_RP_DECLINE;
        }
    }
    if ((self->guard_flags & ST_GUARD_BATCH_BUFFERS) &&
        (!self->orig_len || !PyCFunction_Check(self->orig_len) ||
         strcmp(((PyCFunctionObject *)self->orig_len)->m_ml->ml_name, "len") != 0))
        return Py_RP_DECLINE;

    int64_t slots[STENCIL_MAX_SLOTS + 4];
    memset(slots, 0, sizeof(slots));
    slots[ST_SLOT_OSR_ID] = -1;
    StencilExecCtx exec_ctx;
    exec_ctx.self = self;
    exec_ctx.occupied = 0;
    if (self->n_fields)
        memset(exec_ctx.fields, 0, self->n_fields * sizeof(exec_ctx.fields[0]));
    exec_ctx.lists.count = self->n_local_arrs;
    exec_ctx.lists.indices = self->local_arr_slots;
    exec_ctx.thread = thread;
    exec_ctx.brk = &thread->eval_breaker;
    exec_ctx.rec_depth = 0;
    exec_ctx.maps.n_vdicts = 0;
    exec_ctx.maps.reuse = 0;
    memset(exec_ctx.lists.grown, 0, sizeof(exec_ctx.lists.grown));
    exec_ctx.max_depth = (thread->py_recursion_remaining > 48)
        ? ((thread->py_recursion_remaining - 32 < 100) ? (thread->py_recursion_remaining - 32) : 100)
        : 0;
    slots[ST_SLOT_EXEC_CTX] = (int64_t)(uintptr_t)&exec_ctx;
    StencilArgState astate[STENCIL_MAX_ARGS];
#ifdef RC_ST_AUTO_SIMD
    StencilArgState *deferred_copy = NULL;
#endif
    memset(astate, 0, (size_t)self->n_states * sizeof(StencilArgState));
    int64_t *local_mem = NULL;
    int status = Py_RP_DECLINE;

    int64_t first_integer = 0;
    for (int i = 0; i < self->n_args; i++) {
        uint8_t py_slot = self->args[i].py_slot;
        _PyStackRef ref = frame->localsplus[py_slot];
        if (PyStackRef_IsNull(ref)) goto cleanup;
        PyObject *obj = PyStackRef_AsPyObjectBorrow(ref);
        if ((_PyLocals_GetKind(code->co_localspluskinds, py_slot) & (CO_FAST_CELL | CO_FAST_FREE)) &&
            PyCell_Check(obj)) {
            obj = PyCell_GET(obj);
            if (!obj) goto cleanup;
        }
        if (self->args[i].tuple_width) {
            if (!PyTuple_CheckExact(obj) || PyTuple_GET_SIZE(obj) != self->args[i].tuple_width)
                goto cleanup;
            obj = PyTuple_GET_ITEM(obj, self->args[i].tuple_index);
        }
        uint8_t st = self->args[i].st_slot;
        uint8_t kind = self->args[i].kind;
        astate[i].obj = obj;  /* ST_RET_ARG also uses this for borrowed args */
        if (kind == ST_ARG_RECEIVER || kind == ST_ARG_PYOBJ) {
            if (kind == ST_ARG_RECEIVER &&
                !rc_st_self_method(obj, code->co_name, PyStackRef_AsPyObjectBorrow(frame->f_funcobj)))
                goto cleanup;
            slots[st] = (int64_t)(uintptr_t)obj;
            continue;
        }

        if (kind == ST_ARG_RANGE) {
            Py_ssize_t count;
            if (!rc_compact_range(obj, slots + st, slots + st + 2, &count)) goto cleanup;
            if (count < 0 || count > INT32_MAX || slots[st] < INT32_MIN || slots[st] > INT32_MAX ||
                slots[st + 2] < INT32_MIN || slots[st + 2] > INT32_MAX) goto cleanup;
            slots[st + 1] = slots[st] + slots[st + 2] * count;
            continue;
        }
        if (widen) kind = ST_ARG_NUMERIC_SEQ_RO;
        int immutable = !widen && self->args[i].pack_slot && PyTuple_CheckExact(obj);
        if (immutable) {
            StencilTuplePack *pack = &self->packs[self->args[i].pack_slot - 1];
            if (pack->key == obj) {
                /* Transfer ownership to this call before any callbacks or
                   GIL release. A concurrent invocation may fill the slot. */
                astate[i].pack_key = pack->key;
                astate[i].shadow = pack->data;
                astate[i].len = PyTuple_GET_SIZE(obj);
                if (kind == ST_ARG_I64_SEQ_RO || kind == ST_ARG_F64_SEQ_RO) {
                    astate[i].data_ptr = pack->data;
                    astate[i].elem_is_i64 = kind == ST_ARG_I64_SEQ_RO;
                }
                slots[st] = (int64_t)(uintptr_t)pack->data;
                slots[st + 1] = astate[i].len;
                pack->key = NULL;
                pack->data = NULL;
                self->pack_hits++;
                continue;
            }
        }

        int track = self->track_inputs && self->args[i].pack_slot;
        /* Only pure read-only argument layouts can track inputs. Borrow
           the first identical conversion for this call, leaving its owner
           solely responsible for deallocation and cache publication. */
        if (track && i && rc_dep_seq(obj)) {
            int j = 0;
            while (j < i && (astate[j].obj != obj || !astate[j].shadow ||
                             self->args[j].kind != self->args[i].kind)) ++j;
            if (j < i) {
                slots[st] = (int64_t)(uintptr_t)astate[j].shadow;
                slots[st + 1] = Py_SIZE(obj);
                if (astate[j].deps) self->deps.shared_slots += astate[j].deps->count;
                continue;
            }
        }
        /* After conversion, an exact tuple of exact numbers needs only
           one strong reference. Don't reuse a mutable list's O(n) snapshot
           for a new tuple, even if it contains the same object pointers. */
        int flat_tuple = immutable && (kind == ST_ARG_I64_SEQ_RO ||
            kind == ST_ARG_F64_SEQ_RO || kind == ST_ARG_NUMERIC_SEQ_RO);
        if (track && !flat_tuple &&
            rc_st_dep_probe(self, i, kind, widen, &astate[i], slots + st)) continue;

        if (kind == ST_ARG_I64) {
            if (!rc_st_unbox_i64(obj, slots + st)) goto cleanup;
            if (!i) first_integer = slots[st];
        }
        else if (kind == ST_ARG_F64) {
            if (!PyFloat_CheckExact(obj)) goto cleanup;
            double dv = PyFloat_AS_DOUBLE(obj);
            memcpy(&slots[st], &dv, 8);
        }
        else if (kind == ST_ARG_ASCII_STR) {
            if (!PyUnicode_CheckExact(obj) || !PyUnicode_IS_COMPACT_ASCII(obj))
                goto cleanup;
            slots[st]     = (int64_t)(uintptr_t)PyUnicode_1BYTE_DATA(obj);
            slots[st + 1] = 0;
            slots[st + 2] = (int64_t)PyUnicode_GET_LENGTH(obj);
        }
        else if (kind == ST_ARG_F64_SEQ_RO || kind == ST_ARG_F64_SEQ_RW ||
                 kind == ST_ARG_I64_SEQ_RO || kind == ST_ARG_I64_SEQ_RW) {
            int want_rw = (kind == ST_ARG_F64_SEQ_RW || kind == ST_ARG_I64_SEQ_RW);
            int want_i64 = (kind == ST_ARG_I64_SEQ_RO || kind == ST_ARG_I64_SEQ_RW);
            char want_fmt = want_i64 ? 'q' : 'd';
            astate[i].writable = want_rw;
            astate[i].elem_is_i64 = want_i64;

            /* Never rebox untouched list elements or mutate identity on
               an empty batch. The ordinary buffer path checks format,
               exporter semantics, contiguity and writability. */
            int guarded_update = self->guard_flags & (ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT);
            if (guarded_update) {
                if ((want_rw || (self->guard_flags & ST_GUARD_BATCH_BUFFERS)) &&
                    (PyList_CheckExact(obj) || PyTuple_CheckExact(obj))) goto cleanup;
                /* Two disjoint virtual addresses may map the same file.
                   Require a backing store with ordinary owned memory. */
                if (PyMemoryView_Check(obj) &&
                    !tier0_owns_storage(PyMemoryView_GET_BASE(obj))) goto cleanup;
            }

            /* Check aliasing against an earlier sequence arg with the exact same Python object. */
            int alias = -1;
            for (int j = 0; j < i; j++) {
                if (astate[j].obj == obj && astate[j].data_ptr != NULL &&
                    astate[j].elem_is_i64 == want_i64 && !astate[j].is_obj_list) {
                    alias = j;
                    break;
                }
            }
            if (alias >= 0) {
                if (guarded_update && (want_rw || astate[alias].writable)) goto cleanup;
                /* If earlier arg was RO zero-copy and this arg is RW, decline cleanly. */
                if (want_rw && !astate[alias].writable) goto cleanup;
                astate[i].len = astate[alias].len;
                astate[i].data_ptr = astate[alias].data_ptr;
                slots[st]     = (int64_t)(uintptr_t)astate[i].data_ptr;
                slots[st + 1] = (int64_t)astate[i].len;
                continue;
            }

            char fmt = 0;
            Py_ssize_t n = 0;
            if (tier0_get_1d_buf(obj, &astate[i].view, want_rw, &fmt, &n)) {
                astate[i].has_view = 1;
                if (fmt != want_fmt) goto cleanup;
                astate[i].len = n;
                if (want_rw) {
                    size_t bytes = (size_t)(n > 0 ? n : 1) * 8;
                    void *sh = PyMem_Malloc(bytes);
                    if (!sh) goto cleanup;
                    /* Validated vector loops write every destination lane
                       and read the original view. Only scalar execution
                       needs the shadow initialized from the destination. */
#ifdef RC_ST_AUTO_SIMD
                    if (self->simd && n > 0) deferred_copy = &astate[i];
                    else
#endif
                    if (n > 0) memcpy(sh, astate[i].view.buf, (size_t)n * 8);
                    astate[i].shadow = sh;
                    astate[i].data_ptr = sh;
                } else {
                    astate[i].data_ptr = astate[i].view.buf;
                }
            }
            else if (PyList_CheckExact(obj) || (!want_rw && PyTuple_CheckExact(obj))) {
                int is_lst = PyList_CheckExact(obj);
                n = is_lst ? PyList_GET_SIZE(obj) : PyTuple_GET_SIZE(obj);
                astate[i].is_list = is_lst;
                astate[i].len = n;
                size_t bytes = (size_t)(n > 0 ? n : 1) * 8;
                void *sh = PyMem_Malloc(bytes);
                if (!sh) goto cleanup;
                astate[i].shadow = sh;
                astate[i].data_ptr = sh;
                PyObject **items = is_lst ? ((PyListObject *)obj)->ob_item : ((PyTupleObject *)obj)->ob_item;
                if (want_i64) {
                    if (!rc_st_pack_ints(items, n, (int64_t *)sh)) {
                        if (retryable & (1u << i)) {
                            mixed |= 1u << i;
                            goto refine_layout;
                        }
                        goto cleanup;
                    }
                } else {
                    double *dst = (double *)sh;
                    for (Py_ssize_t k = 0; k < n; k++) {
                        PyObject *it = items[k];
                        if (!PyFloat_CheckExact(it)) {
                            if (rc_st_number(it) && (retryable & (1u << i))) {
                                mixed |= 1u << i;
                                goto refine_layout;
                            }
                            goto cleanup;
                        }
                        dst[k] = PyFloat_AS_DOUBLE(it);
                    }
                }
            }
            else {
                goto cleanup;
            }
            slots[st]     = (int64_t)(uintptr_t)astate[i].data_ptr;
            slots[st + 1] = (int64_t)astate[i].len;
        }
        else if (kind == ST_ARG_NUMERIC_SEQ_RO) {
            /* Conversion is either explicit in the original dataflow or
               proven exact by the bounded-reduction analysis. */
            if (!PyList_CheckExact(obj) && !PyTuple_CheckExact(obj)) goto cleanup;
            Py_ssize_t n = Py_SIZE(obj);
            /* Only the first equivalent input owns the converted storage.
               Strict float and writable arguments have different guards. */
            int owner = 0;
            while (owner < i && (astate[owner].obj != obj ||
                   (!widen && self->args[owner].kind != ST_ARG_NUMERIC_SEQ_RO))) ++owner;
            if (owner < i) {
                slots[st] = (int64_t)(uintptr_t)astate[owner].shadow;
                slots[st + 1] = n;
                continue;
            }
            PyObject **items = PySequence_Fast_ITEMS(obj);
            double *data = PyMem_Malloc((size_t)(n ? n : 1) * sizeof(double));
            if (!data) goto cleanup;
            astate[i].shadow = data;
            if (widen) {
                for (Py_ssize_t j = 0; j < n; ++j) {
                    if (bounded_double(items[j], data+j)) continue;
                    StencilOwner *head = (StencilOwner *)object;
                    head->failed_column = i;
                    head->failed_index = j;
                    require_refs = 1;
                    goto refine_layout;
                }
            } else {
                for (Py_ssize_t j = 0; j < n; j++) {
                    PyObject *item = items[j];
                    if (PyFloat_CheckExact(item)) data[j] = PyFloat_AS_DOUBLE(item);
                    else {
                        int64_t number;
                        if (!rc_st_unbox_i64(item, &number)) {
                            if (!retryable || !rc_st_number(item)) goto cleanup;
                            require_refs = 1;
                            goto refine_layout;
                        }
                        /* A rounded conversion can depend on the calling
                           thread's FP mode. Cache only exact conversions. */
                        if (flat_tuple && (number < -(1LL << 53) || number > (1LL << 53)))
                            flat_tuple = 0;
                        data[j] = (double)number;
                    }
                }
            }
            slots[st] = (int64_t)(uintptr_t)data;
            slots[st + 1] = n;
        }
        else if (kind == ST_ARG_I64_ROWS) {
            if (!rc_st_pack_rows(obj, &astate[i], slots + st, immutable)) goto cleanup;
        }
        else if (kind == ST_ARG_OBJ_F64_LIST) {
            if (!PyList_CheckExact(obj) || self->n_fields <= 0) goto cleanup;
            Py_ssize_t n = PyList_GET_SIZE(obj);
            if (self->dirty_field_mask != 0 && n > 64) goto cleanup;
            /* Reject duplicate object references in a mutated object list for exact aliasing. */
            if (self->dirty_field_mask != 0 && n > 1) {
                for (Py_ssize_t a = 0; a < n; a++) {
                    PyObject *oa = PyList_GET_ITEM(obj, a);
                    for (Py_ssize_t b = a + 1; b < n; b++) {
                        if (oa == PyList_GET_ITEM(obj, b)) goto cleanup;
                    }
                }
            }
            const StencilArgSpec *layout = &self->args[i];
            int nf = layout->field_count;
            PyObject **names = self->field_names + layout->field_base;
            if (nf <= 0 || n > PY_SSIZE_T_MAX / (8 * nf)) goto cleanup;
            size_t bytes = (size_t)(n > 0 ? n : 1) * (size_t)nf * sizeof(double);
            double *mat = self->dirty_field_mask ? PyMem_Calloc(3, bytes) : PyMem_Malloc(bytes);
            if (!mat) goto cleanup;
            astate[i].is_obj_list = 1;
            astate[i].writable = (self->dirty_field_mask != 0);
            astate[i].len = n;
            astate[i].shadow = mat;
            astate[i].data_ptr = mat;
            if (!n || ((self->dirty_field_mask || n >= 8) &&
                       rc_st_pack_fields(self, layout, obj, n, mat))) {
                if (n) ++self->field_packs;
                slots[st] = (int64_t)(uintptr_t)mat;
                slots[st + 1] = (int64_t)n;
                continue;
            }
            if (self->dirty_field_mask) goto cleanup;
            PyTypeObject *tp0 = NULL;
            for (Py_ssize_t k = 0; k < n; k++) {
                PyObject *elem = PyList_GET_ITEM(obj, k);
                if (k == 0) {
                    tp0 = Py_TYPE(elem);
                    /* Generic dispatch only. A simple slot member is safe
                       to read, unlike an arbitrary property or descriptor. */
                    if (tp0->tp_getattro != PyObject_GenericGetAttr ||
                        tp0->tp_setattro != PyObject_GenericSetAttr)
                        goto cleanup;
                    for (int f = 0; f < nf; f++) {
                        PyObject *desc = _PyType_Lookup(tp0, names[f]);
                        if (desc && (self->dirty_field_mask || !Py_IS_TYPE(desc, &PyMemberDescr_Type)))
                            goto cleanup;
                    }
                }
                else if (Py_TYPE(elem) != tp0) goto cleanup;
                /* Class guards cover rebinding and code/default changes.
                   Check instance shadowing before using an inlined method. */
                if (layout->method_guards) {
                    for (int g = 0; g < self->n_mguards; g++) {
                        if (!(layout->method_guards & (1u << g))) continue;
                        if ((PyObject *)tp0 != self->mguard_mods[g]) goto cleanup;
                        PyObject *bound = PyObject_GetAttr(elem, self->mguard_names[g]);
                        if (!bound) { PyErr_Clear(); goto cleanup; }
                        int matches = PyMethod_Check(bound) && PyMethod_GET_SELF(bound) == elem &&
                            PyMethod_GET_FUNCTION(bound) == self->mguard_objs[g];
                        Py_DECREF(bound);
                        if (!matches) goto cleanup;
                    }
                }
                for (int f = 0; f < nf; f++) {
                    PyObject *val = PyObject_GetAttr(elem, names[f]);
                    if (!val) {
                        PyErr_Clear();
                        goto cleanup;
                    }
                    int ok = PyFloat_CheckExact(val);
                    double dv = ok ? PyFloat_AS_DOUBLE(val) : 0.0;
                    Py_DECREF(val);
                    if (!ok) goto cleanup;
                    mat[k * nf + f] = dv;
                }
            }
            slots[st]     = (int64_t)(uintptr_t)mat;
            slots[st + 1] = (int64_t)n;
        }
        else if (kind == ST_ARG_CALLABLE) {
            if (!self->arg_guard_objs[i] || obj != self->arg_guard_objs[i])
                goto cleanup;
        }
        else if (kind == ST_ARG_INT_SET) {
            if (!PySet_CheckExact(obj) && !PyFrozenSet_CheckExact(obj))
                goto cleanup;
            PySetObject *so = (PySetObject *)obj;
            slots[st]     = (int64_t)(uintptr_t)so->table;
            slots[st + 1] = (int64_t)so->mask;
            slots[st + 2] = (int64_t)so->used;
        }
        else if (kind == ST_ARG_REF_SEQ_RO || kind == ST_ARG_REF_INDEX_RO) {
            /* The frame owns the sequence. Its borrowed words stay valid
               under the GIL throughout an effect-free kernel. Resolve
               singleton and owner addresses here, never in cached code. */
            if (kind == ST_ARG_REF_INDEX_RO && PyDict_CheckExact(obj)) {
                if (!rc_st_readable_dict(obj)) goto cleanup;
                slots[st] = 0;  /* no direct element loads in this layout */
                slots[st + 1] = PyDict_GET_SIZE(obj);
            } else {
                if (!PyList_CheckExact(obj) && !PyTuple_CheckExact(obj)) goto cleanup;
                PyObject **items = PySequence_Fast_ITEMS(obj);
                Py_ssize_t count = Py_SIZE(obj);
                if ((PyObject *)self != object) {
                    /* Last numeric layout only. Reject non-numeric items
                       before doing expensive arithmetic on a long prefix.
                       General reference traversals still guard on use. */
                    for (Py_ssize_t j = 0; j < count; ++j)
                        if (!rc_st_number(items[j])) goto cleanup;
                }
                slots[st] = (int64_t)(uintptr_t)items;
                slots[st + 1] = count;
            }
            slots[st + 2] = (int64_t)(uintptr_t)obj;
            slots[st + 3] = (int64_t)(uintptr_t)Py_None;
        }
        else if (kind == ST_ARG_PYOBJ_LIST) {
            if (!PyList_CheckExact(obj))
                goto cleanup;
            astate[i].len = PyList_GET_SIZE(obj);
            slots[st]     = (int64_t)(uintptr_t)((PyListObject *)obj)->ob_item;
            slots[st + 1] = astate[i].len;
        }
        else if (kind == ST_ARG_EXACT_TYPE) {
            if (!PyType_CheckExact(obj))
                goto cleanup;
            slots[st] = (int64_t)(uintptr_t)obj;
        }
        else if (kind == ST_ARG_DICT) {
            if (!rc_st_dict_arg_ok(obj))
                goto cleanup;
            slots[st] = (int64_t)(uintptr_t)obj;
        }
        else if (kind == ST_ARG_PY_LIST) {
            if (!PyList_CheckExact(obj))
                goto cleanup;
            slots[st] = (int64_t)(uintptr_t)obj;
        }
        else {
            goto cleanup;
        }
        if (flat_tuple && astate[i].shadow && PyTuple_GET_SIZE(obj) >= STENCIL_PACK_MIN_WORDS &&
            PyTuple_GET_SIZE(obj) <= STENCIL_PACK_MAX_WORDS)
            astate[i].pack_key = Py_NewRef(obj);
        if (track && astate[i].mode && astate[i].shadow && !astate[i].pack_key) {
            int rows = kind == ST_ARG_I64_ROWS;
            Py_ssize_t n = Py_SIZE(obj);
            if (rows || (n >= STENCIL_PACK_MIN_WORDS && n <= STENCIL_PACK_MAX_WORDS)) {
                RcDeps *d = rc_dep_capture(obj, rows ? RC_DEP_ROWS : RC_DEP_FLAT);
                if (d && rc_dep_slots(d) >= STENCIL_PACK_MIN_WORDS &&
                    rc_dep_slots(d) + (rows ? n : 0) <= STENCIL_PACK_MAX_WORDS)
                    astate[i].deps = d;
                else {
                    rc_dep_drop(d);
                    self->packs[self->args[i].pack_slot - 1].cooldown = 8;
                }
            }
        }
    }

    /* Mutable Python containers (list/dict args mutated in place) must not alias any other
       argument: list iteration snapshots ob_item and sequence args may run on shadows. */
    for (int i = 0; i < self->n_states; i++) {
        uint8_t ki = self->args[i].kind;
        if (ki != ST_ARG_DICT && ki != ST_ARG_PY_LIST) continue;
        for (int j = 0; j < self->n_args; j++) {
            if (j != i && astate[j].obj == astate[i].obj) goto cleanup;
        }
    }

    /* Check cross-aliasing and partial byte-range overlaps (e.g. arr vs memoryview(arr)[1:]). */
    for (int i = 0; i < self->n_states; i++) {
        if (!astate[i].writable || astate[i].is_obj_list || !astate[i].shadow) continue;
        for (int j = 0; j < self->n_args; j++) {
            if (j == i || astate[j].is_obj_list || !astate[j].data_ptr) continue;
            if (astate[j].obj == astate[i].obj) {
                if (astate[j].elem_is_i64 != astate[i].elem_is_i64) goto cleanup;
                if (j < i) slots[self->args[j].st_slot] = (int64_t)(uintptr_t)astate[i].shadow;
            }
            else if (astate[j].has_view && astate[i].has_view && astate[j].len > 0 && astate[i].len > 0) {
                uintptr_t si = (uintptr_t)astate[i].view.buf;
                uintptr_t ei = si + (uintptr_t)astate[i].len * 8;
                uintptr_t sj = (uintptr_t)astate[j].view.buf;
                uintptr_t ej = sj + (uintptr_t)astate[j].len * 8;
                if (si < ej && sj < ei) {
                    /* Even a full overlap can feed the next iteration.
                       A reordered loop may already have lifted that read. */
                    if (self->guard_flags & (ST_GUARD_DISJOINT | ST_GUARD_BATCH_BUFFERS)) goto cleanup;
                    if (si == sj && ei == ej && astate[j].elem_is_i64 == astate[i].elem_is_i64 && !astate[j].writable) {
                        slots[self->args[j].st_slot] = (int64_t)(uintptr_t)astate[i].shadow;
                    } else {
                        /* Partial overlap or dual writable alias: decline to CPython for exact order. */
                        goto cleanup;
                    }
                }
            }
        }
    }

    if (self->n_local_arrs > 0) {
        local_mem = (int64_t *)PyMem_Malloc((size_t)self->n_local_arrs * STENCIL_LOCAL_ARR_CAP * sizeof(int64_t));
        if (!local_mem) goto cleanup;
        exec_ctx.lists.scratch = local_mem;
        for (int k = 0; k < self->n_local_arrs; k++) {
            uint8_t st = self->local_arr_slots[k];
            exec_ctx.lists.capacity[k] = STENCIL_LOCAL_ARR_CAP;
            slots[st]     = (int64_t)(uintptr_t)(local_mem + (size_t)k * STENCIL_LOCAL_ARR_CAP);
            slots[st + 1] = 0;
        }
    }

    int64_t tag;
#ifdef RC_ST_AUTO_SIMD
    /* The vector path uses the same guarded views, private shadow, commit
       and feedback as the scalar trampoline. Never replay a dirty shadow. */
    int vectorized = self->simd && !self->n_local_arrs
        ? rc_st_simd_run(self->simd, astate, thread) : 0;
    if (vectorized < 0) goto cleanup;
    if (!vectorized && deferred_copy)
        memcpy(deferred_copy->shadow, deferred_copy->view.buf, (size_t)deferred_copy->len * 8);
    if (vectorized) {
        tag = 3;  /* ST_RET_NONE */
        self->simd_hits++;
    } else
#endif
    if (self->needs_gil) {
        tag = ((StencilTrampolineFn)self->code_mem)(self->entry_pc, slots, &thread->eval_breaker);
    } else {
        Py_BEGIN_ALLOW_THREADS
        tag = ((StencilTrampolineFn)self->code_mem)(self->entry_pc, slots, &thread->eval_breaker);
        Py_END_ALLOW_THREADS
    }
    if (tag < 1 || tag > 7 || (tag == 7 && (uint64_t)slots[1] >= self->n_args)) {
        /* Never swallow a pending interrupt or resource error. */
        if (PyErr_Occurred()) {
            status = Py_RP_ERROR;
            goto cleanup;
        }
        if (tag == -1 && slots[ST_SLOT_OSR_ID] >= 0 && slots[ST_SLOT_OSR_ID] < self->n_deopts) {
            if (stencil_osr_materialize(self, frame, code, slots, (int)slots[ST_SLOT_OSR_ID])) {
                g_rc_native_entries++;
                g_rc_native_deopts++;
                status = Py_RP_CONTINUE;
            }
        }
        goto cleanup;
    }

    /* Transactional commit of writable buffers / lists / object fields ONLY on normal return! */
    for (int i = 0; i < self->n_states; i++) {
        if (!astate[i].writable || !astate[i].shadow) continue;
        Py_ssize_t n = astate[i].len;
        if (astate[i].is_obj_list) continue;  /* publish after boxing the return */
        else if (astate[i].has_view) {
            if (n > 0) memcpy(astate[i].view.buf, astate[i].shadow, (size_t)n * 8);
        }
        else if (astate[i].is_list) {
            if (astate[i].elem_is_i64) {
                int64_t *src = (int64_t *)astate[i].shadow;
                for (Py_ssize_t k = 0; k < n; k++) {
                    PyObject *nv = PyLong_FromLongLong((long long)src[k]);
                    if (!nv) { PyErr_Clear(); goto cleanup; }
                    PyObject *old = PyList_GET_ITEM(astate[i].obj, k);
                    PyList_SET_ITEM(astate[i].obj, k, nv);
                    Py_DECREF(old);
                }
            } else {
                double *src = (double *)astate[i].shadow;
                for (Py_ssize_t k = 0; k < n; k++) {
                    PyObject *nv = PyFloat_FromDouble(src[k]);
                    if (!nv) { PyErr_Clear(); goto cleanup; }
                    PyObject *old = PyList_GET_ITEM(astate[i].obj, k);
                    PyList_SET_ITEM(astate[i].obj, k, nv);
                    Py_DECREF(old);
                }
            }
        }
    }

    PyObject *ret_obj = NULL;
    if (tag == 1) {
        ret_obj = rc_st_box_value(ST_OSR_I64, slots[0]);
    }
    else if (tag == 2) {
        ret_obj = rc_st_box_value(ST_OSR_F64, slots[0]);
    }
    else if (tag == 3) {
        ret_obj = Py_NewRef(Py_None);
    }
    else if (tag == 4) {
        ret_obj = PyTuple_New(2);
        if (ret_obj) {
            PyObject *v0 = rc_st_box_value((self->pair_float_mask & 1) ? ST_OSR_F64 : ST_OSR_I64, slots[0]);
            PyObject *v1 = rc_st_box_value((self->pair_float_mask & 2) ? ST_OSR_F64 : ST_OSR_I64, slots[1]);
            if (!v0 || !v1) {
                Py_XDECREF(v0);
                Py_XDECREF(v1);
                Py_CLEAR(ret_obj);
            } else {
                PyTuple_SET_ITEM(ret_obj, 0, v0);
                PyTuple_SET_ITEM(ret_obj, 1, v1);
            }
        }
    }
    else if (tag == 5) {
        ret_obj = rc_st_box_value(ST_OSR_BOOL, slots[0]);
    }
    else if (tag == 7) {
        ret_obj = Py_NewRef(astate[slots[1]].obj);
    }
    else if (tag == 6) {
        int src_idx = (int)(slots[ST_SLOT_OSR_ID] >> 3);
        PyObject *raw = (PyObject *)(uintptr_t)slots[0];
        if (raw) {
            if (rc_st_is_owned(slots, src_idx)) {
                rc_st_clear_owned(slots, src_idx);
                ret_obj = raw;
            } else {
                ret_obj = Py_NewRef(raw);
            }
        }
    }
    if (!ret_obj) {
        PyErr_Clear();
        goto cleanup;
    }

    if (self->dirty_field_mask) {
        for (int i = 0; i < self->n_states; ++i) {
            if (astate[i].is_obj_list && !rc_st_publish_fields(&astate[i], self->n_fields)) {
                Py_DECREF(ret_obj);
                PyErr_Clear();
                goto cleanup;
            }
        }
    }

    if (self->guard_flags & ST_RESUME_PAIR) {
        if (tag != 4 || frame->stackpointer != _PyFrame_Stackbase(frame)) {
            Py_DECREF(ret_obj);
            goto cleanup;
        }
        *frame->stackpointer++ = PyStackRef_FromPyObjectSteal(ret_obj);
        status = Py_RP_CONTINUE;
    } else {
        *result = ret_obj;
        status = Py_RP_RETURN;
    }
    self->hits++;
    self->widened_hits += widen;
    g_rc_native_entries++;
    g_rc_native_completions++;
    if (self->obs_buf && PyByteArray_CheckExact(self->obs_buf) && PyByteArray_GET_SIZE(self->obs_buf) >= 8) {
        unsigned char *obs = (unsigned char *)PyByteArray_AS_STRING(self->obs_buf);
        uint32_t mask = 0;
        memcpy(&mask, obs + 4, 4);
        for (int i = 0; i < self->n_states && i < 32; i++) {
            if (self->args[i].py_slot >= 32) continue;
            uint32_t bit = 1u << self->args[i].py_slot;
            if (self->args[i].kind == ST_ARG_I64_ROWS) {
                /* Only promote a row layout when every completion agrees. */
                if (!astate[i].is_list) mask &= ~bit;
                else if (!obs[0]) mask |= bit;
            }
            else if (astate[i].is_list || astate[i].is_obj_list)
                mask |= bit;
        }
        obs[0] = 1;
        memcpy(obs + 4, &mask, 4);
        /* Training only. Source 1 is the scalar range input. Higher
           values select a list length saved at entry, before slot reuse. */
        if (obs[3] && PyByteArray_GET_SIZE(self->obs_buf) == 24) {
            int index = (int)obs[3] - 2;
            int scalar = index == -1 && self->n_args == 1 &&
                self->args[0].kind == ST_ARG_I64 && !self->args[0].py_slot &&
                !self->args[0].tuple_width;
            if (scalar || (index >= 0 && index < self->n_args &&
                           self->args[index].kind == ST_ARG_PYOBJ_LIST)) {
                int64_t extent = scalar ? first_integer : astate[index].len;
                int64_t low, high;
                memcpy(&low, obs + 8, 8);
                memcpy(&high, obs + 16, 8);
                if (!obs[2] || extent < low) memcpy(obs + 8, &extent, 8);
                if (!obs[2] || extent > high) memcpy(obs + 16, &extent, 8);
                obs[2] = 1;
            }
        }
    }
    frame->instr_ptr = _PyCode_CODE(code) + self->ret_pc / 2;

cleanup:
    if (exec_ctx.maps.n_vdicts) rc_st_vdict_release_all(&exec_ctx.maps);
    if (slots[ST_SLOT_OWNED_LO] || slots[ST_SLOT_OWNED_HI]) rc_st_release_owned(slots);
    if (local_mem) {
        for (int k = 0; k < self->n_local_arrs; k++) PyMem_Free(exec_ctx.lists.grown[k]);
        PyMem_Free(local_mem);
    }
    stencil_release_args(self, astate, status == Py_RP_RETURN);
    return status;

refine_layout:
    /* Only during packing exact builtins, before executing a single row.
       Require another mixed column or force the last reference layout.
       No retry can start after executing a single instruction. */
    stencil_release_args(self, astate, 0);
    goto select_layout;
}

/* One validator, layout and relocation path for whole functions and
   backedge programs. Regions have no mechanism to request the GIL. */
static unsigned char *rc_st_stitch(PyObject *instrs_obj, int n_slots, int restartable,
                                    RcFusionStats *fusion, size_t *out_size, uint8_t *needs_gil,
                                    RcSimdCandidate *candidate, int scalarized, int reusable,
                                    RcPagePlan **out_plan) {
    *out_plan = NULL;
    PyObject *inst_seq = PySequence_Fast(instrs_obj, "instrs must be a sequence");
    if (!inst_seq) return NULL;
    Py_ssize_t n_insts = PySequence_Fast_GET_SIZE(inst_seq);
    if (n_insts <= 0 || n_insts > STENCIL_MAX_INSTS) {
        Py_DECREF(inst_seq);
        PyErr_SetString(PyExc_ValueError, "invalid stencil instruction count");
        return NULL;
    }

    RcStInst *insts = (RcStInst *)PyMem_Malloc((size_t)n_insts * sizeof(RcStInst));
    size_t *offsets = (size_t *)PyMem_Malloc((size_t)(n_insts + 1) * sizeof(size_t));
    if (!insts || !offsets) {
        PyMem_Free(insts);
        PyMem_Free(offsets);
        Py_DECREF(inst_seq);
        PyErr_NoMemory();
        return NULL;
    }

    int max_off = (n_slots - 1) * 8;

    for (Py_ssize_t i = 0; i < n_insts; i++) {
        PyObject *item = PySequence_Fast_GET_ITEM(inst_seq, i);
        int st_id, off_a, off_b, off_d, target;
        unsigned long long imm64;
        if (!PyArg_ParseTuple(item, "iiiiKi", &st_id, &off_a, &off_b, &off_d, &imm64, &target)) {
            goto fail_parse;
        }
        if (st_id < 0 || st_id >= STENCIL_COUNT) {
            PyErr_SetString(PyExc_ValueError, "invalid stencil id");
            goto fail_parse;
        }
        /* All private storage can disappear after scalar replacement.
           A plan without owners must no longer access a backing array. */
        if (scalarized && ((st_id >= ST_STR_NEXT && st_id <= ST_FIELD_STORE) ||
                (st_id == ST_CALL_HELPER && imm64 != ST_HELPER_CHECK_SIZE &&
                 imm64 != ST_HELPER_CHECK_WINDOW))) {
            PyErr_SetString(PyExc_ValueError, "private list stencil lacks storage");
            goto fail_parse;
        }
        const StencilDesc *desc = &STENCIL_DESCS[st_id];
        if (!rc_st_operands_ok(desc, max_off, (int)n_insts, off_a, off_b, off_d, imm64, target) ||
            (st_id == ST_CALL_F64_1 && imm64 >= ST_MATH_COUNT) ||
            (st_id == ST_CALL_HELPER && imm64 >= ST_HELPER_LOCAL_FILL && imm64 <= ST_HELPER_LOCAL_REVERSE &&
                (off_a > max_off - 8 || (imm64 == ST_HELPER_I64_ROW && off_d > max_off - 8) ||
                 (imm64 == ST_HELPER_LOCAL_RANGE && off_b > max_off - 8))) ||
            (st_id == ST_CALL_HELPER && (imm64 >= ST_HELPER_COUNT ||
                (imm64 >= ST_HELPER_LOCAL_INSERT && imm64 <= ST_HELPER_LOCAL_REVERSE_PREFIX && (off_a > max_off - 8 ||
                    (imm64 == ST_HELPER_LOCAL_COPY && off_b > max_off - 8))) ||
                ((imm64 == ST_HELPER_BOX_INTS || imm64 == ST_HELPER_BOX_FLOATS ||
                  imm64 == ST_HELPER_BOX_REFS) && off_a > max_off - 8) ||
                (imm64 == ST_HELPER_REF_GATHER && off_d > max_off - 8) ||
                (imm64 >= ST_HELPER_BATCH_GET && imm64 <= ST_HELPER_BATCH_ITEM &&
                 (off_a > max_off - 8 || off_d > max_off - 8)) ||
                !rc_st_map_span_ok(imm64, off_a, off_d, max_off)))) {
            PyErr_SetString(PyExc_ValueError, "stencil operand out of bounds");
            goto fail_parse;
        }
        insts[i].st_id = st_id;
        insts[i].off_a = off_a;
        insts[i].off_b = off_b;
        insts[i].off_d = off_d;
        insts[i].imm64 = imm64;
        insts[i].target = target;
    }
    if (!stencil_is_terminator(insts[n_insts - 1].st_id)) {
        PyErr_SetString(PyExc_ValueError, "stencil program must end with a terminator");
        goto fail_parse;
    }
    Py_DECREF(inst_seq);
    inst_seq = NULL;

#ifdef RC_ST_AUTO_SIMD
    if (candidate && candidate->plan != Py_None)
        candidate->checked = rc_st_simd_validate(candidate, insts, (int)n_insts);
#endif
    /* Every installation, including a hit, validates the new slots,
       terminator, scalar replacement and optional vector plan above. */
    int allow = rc_f_enabled(restartable);
    size_t plan_size = sizeof(RcPagePlan) + n_insts * RC_INPUT_BYTES;
    int remember = reusable && rc_idle_enabled && plan_size <= RC_IDLE_BYTES;
    if (remember && rc_idle_count) {
        RcIdlePage page = rc_st_take_plan(insts, (int)n_insts, allow, needs_gil != NULL);
        if (page.mem) {
            *out_plan = page.plan;
            *out_size = page.size;
            if (needs_gil) *needs_gil = page.plan->needs_gil;
            rc_st_add_fusion(fusion, &page.plan->fusion);
            PyMem_Free(insts);
            PyMem_Free(offsets);
            return page.mem;
        }
    }
    RcFusionStats local = {0};
    size_t total_size = rc_f_layout(insts, (int)n_insts, offsets, allow, &local);
    ++rc_pages_stitched;
    rc_st_add_fusion(fusion, &local);
    int probe = reusable && rc_idle_count && total_size <= RC_IDLE_BYTES;
    unsigned char *mem = probe ? PyMem_Calloc(1, total_size)
                               : VirtualAlloc(NULL, total_size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!mem) {
        DWORD error = GetLastError();
        PyMem_Free(insts);
        PyMem_Free(offsets);
        if (probe) PyErr_NoMemory();
        else PyErr_SetFromWindowsErr(error);
        return NULL;
    }

    rc_st_init_code(mem);
    uint8_t inst_needs_gil = 0;
    for (Py_ssize_t i = 0; i < n_insts; i++) {
        const RcStInst *pi = &insts[i];
        if (pi->fused) {
            memcpy(mem + offsets[i], pi->bytes, pi->size);
            continue;
        }
        const StencilDesc *desc = &STENCIL_DESCS[pi->st_id];
        if (pi->st_id == ST_SET_HAS_I64 || pi->st_id == ST_ISINSTANCE_EXACT ||
            pi->st_id == ST_PYOBJ_LEN16 || pi->st_id == ST_PYOBJ_SUBSCR_I64 ||
            pi->st_id == ST_RET_PYOBJ ||
            (pi->st_id == ST_CALL_HELPER &&
             pi->imm64 != ST_HELPER_SELF_CALL_I64_1 && pi->imm64 != ST_HELPER_SELF_CALL_I64_2)) {
            if (!needs_gil) {
                if (probe) PyMem_Free(mem);
                else VirtualFree(mem, 0, MEM_RELEASE);
                PyErr_SetString(PyExc_ValueError, "region stencil requires GIL");
                goto fail_parse;
            }
            inst_needs_gil = 1;
        }
        uint64_t v = pi->imm64;
        if (desc->off_imm >= 0) {
            if (pi->st_id == ST_POLL_BREAKER) v = (uint64_t)RC_ST_POLL_MASK;
            else if (pi->st_id == ST_INIT_RANGE || pi->st_id == ST_INIT_FILL) v = (uint64_t)STENCIL_LOCAL_ARR_CAP;
            else if (pi->st_id == ST_CALL_F64_1) v = (uint64_t)(uintptr_t)STENCIL_MATH_FNS[pi->imm64];
            else if (pi->st_id == ST_SET_HAS_I64) v = (uint64_t)(uintptr_t)&PyLong_Type;
            else if (pi->st_id == ST_ISINSTANCE_EXACT) v = (uint64_t)(uintptr_t)&PyType_IsSubtype;
            else if (pi->st_id == ST_CALL_HELPER) v = (uint64_t)(uintptr_t)STENCIL_HELPERS[pi->imm64];
        }
        rc_st_patch(mem, offsets, (int)i, pi, v);
    }
    PyMem_Free(offsets);

    *out_size = total_size;
    if (needs_gil) *needs_gil = inst_needs_gil;
    if (probe) {
        unsigned char *match = rc_st_take_page(mem, total_size);
        if (match) {
            PyMem_Free(mem);
            mem = match;
            goto ready;
        }
        unsigned char *image = mem;
        mem = VirtualAlloc(NULL, total_size, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (!mem) {
            DWORD error = GetLastError();
            PyMem_Free(image);
            PyMem_Free(insts);
            PyErr_SetFromWindowsErr(error);
            return NULL;
        }
        memcpy(mem, image, total_size);
        PyMem_Free(image);
    }
    DWORD old_prot = 0;
    if (!VirtualProtect(mem, total_size, PAGE_EXECUTE_READ, &old_prot) ||
        !FlushInstructionCache(GetCurrentProcess(), mem, total_size)) {
        DWORD error = GetLastError();
        VirtualFree(mem, 0, MEM_RELEASE);
        PyMem_Free(insts);
        PyErr_SetFromWindowsErr(error);
        return NULL;
    }

    ++rc_pages_new;
ready:
    if (remember && total_size <= RC_IDLE_BYTES) {
        /* Layout writes only the scratch fields following target. Store no
           Python references or runtime pointers. Allocation is optional. */
        RcPagePlan *plan = malloc(plan_size);
        if (plan) {
            plan->count = (int)n_insts;
            plan->allow_fusion = allow;
            plan->fusion = local;
            plan->needs_gil = inst_needs_gil;
            for (int i = 0; i < n_insts; ++i)
                memcpy(plan->inputs + i * RC_INPUT_BYTES, &insts[i], RC_INPUT_BYTES);
            *out_plan = plan;
        }
    }
    PyMem_Free(insts);
    return mem;

fail_parse:
    PyMem_Free(insts);
    PyMem_Free(offsets);
    Py_XDECREF(inst_seq);
    return NULL;
}

static PyObject *prepare_stencil(PyObject *args) {
    PyObject *function, *arg_specs_obj, *instrs_obj, *extra_obj = Py_None;
    int n_slots;
    unsigned int guard_flags;
    Py_ssize_t ret_pc;
    if (!PyArg_ParseTuple(args, "OOiOIn|O:install_stencil",
                          &function, &arg_specs_obj, &n_slots, &instrs_obj,
                          &guard_flags, &ret_pc, &extra_obj))
        return NULL;
    if (!PyFunction_Check(function)) {
        PyErr_SetString(PyExc_TypeError, "function required");
        return NULL;
    }
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(function);
    if (!code || (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR))) {
        PyErr_SetString(PyExc_ValueError, "ordinary function required");
        return NULL;
    }
    if (n_slots <= 0 || n_slots > STENCIL_MAX_SLOTS) {
        PyErr_SetString(PyExc_ValueError, "invalid stencil slot count");
        return NULL;
    }
    if (guard_flags & ST_RESUME_PAIR) {
        PyObject *bytes = PyCode_GetCode(code);
        if (!bytes) return NULL;
        const unsigned char *ops = (const unsigned char *)PyBytes_AS_STRING(bytes);
        int valid = ret_pc > 0 && !(ret_pc & 1) && ret_pc <= PyBytes_GET_SIZE(bytes) - 2 &&
                    ops[ret_pc] == UNPACK_SEQUENCE && ops[ret_pc + 1] == 2 && code->co_stacksize >= 2;
        Py_DECREF(bytes);
        if (!valid) {
            PyErr_SetString(PyExc_ValueError, "invalid pair continuation");
            return NULL;
        }
    }
    if (PyType_Ready(&StencilOwner_Type) < 0) return NULL;

    PyObject *arg_seq = PySequence_Fast(arg_specs_obj, "arg_specs must be a sequence");
    if (!arg_seq) return NULL;
    Py_ssize_t n_args = PySequence_Fast_GET_SIZE(arg_seq);
    if (n_args < 0 || n_args > STENCIL_MAX_ARGS) {
        Py_DECREF(arg_seq);
        PyErr_SetString(PyExc_ValueError, "too many stencil args");
        return NULL;
    }
    StencilArgSpec parsed_args[STENCIL_MAX_ARGS] = {0};
    for (Py_ssize_t i = 0; i < n_args; i++) {
        PyObject *item = PySequence_Fast_GET_ITEM(arg_seq, i);
        int py_slot, kind, st_slot, index = 0, width = 0;
        int projected = PyTuple_CheckExact(item) && PyTuple_GET_SIZE(item) == 3 &&
                        PyTuple_CheckExact(PyTuple_GET_ITEM(item, 0));
        int valid = projected
            ? PyArg_ParseTuple(item, "(iii)ii", &py_slot, &index, &width, &kind, &st_slot)
            : PyArg_ParseTuple(item, "iii", &py_slot, &kind, &st_slot);
        if (!valid || py_slot < 0 || py_slot > UINT8_MAX || py_slot >= code->co_nlocalsplus ||
            (py_slot >= code->co_nlocals && (kind != ST_ARG_I64 ||
                !(_PyLocals_GetKind(code->co_localspluskinds, py_slot) & CO_FAST_FREE))) ||
            (projected && (py_slot >= code->co_argcount || width < 2 || width > STENCIL_MAX_ARGS ||
                           index < 0 || index >= width ||
                           (kind != ST_ARG_I64 && kind != ST_ARG_F64 && kind != ST_ARG_I64_SEQ_RO &&
                            kind != ST_ARG_F64_SEQ_RO && kind != ST_ARG_NUMERIC_SEQ_RO && kind != ST_ARG_PYOBJ))) ||
            kind < 0 || kind > ST_ARG_RANGE || st_slot < 0 || st_slot >= n_slots ||
            ((kind == ST_ARG_REF_SEQ_RO || kind == ST_ARG_REF_INDEX_RO) && st_slot + 3 >= n_slots) ||
            ((kind == ST_ARG_ASCII_STR || kind == ST_ARG_INT_SET || kind == ST_ARG_RANGE)
             && st_slot + 2 >= n_slots) ||
            (((kind >= ST_ARG_F64_SEQ_RO && kind <= ST_ARG_OBJ_F64_LIST) ||
              kind == ST_ARG_PYOBJ_LIST || kind == ST_ARG_I64_ROWS ||
              kind == ST_ARG_NUMERIC_SEQ_RO) && st_slot + 1 >= n_slots)) {
            Py_DECREF(arg_seq);
            if (!PyErr_Occurred())
                PyErr_SetString(PyExc_ValueError, "invalid stencil arg spec");
            return NULL;
        }
        parsed_args[i].tuple_index = (uint8_t)index;
        parsed_args[i].tuple_width = (uint8_t)width;
        parsed_args[i].py_slot = (uint8_t)py_slot;
        parsed_args[i].kind = (uint8_t)kind;
        parsed_args[i].st_slot = (uint8_t)st_slot;
    }
    Py_DECREF(arg_seq);

    /* Optional layout, pair mask, update code identities and vector plan. */
    PyObject *gguards_obj = NULL, *fields_obj = NULL, *local_arrs_obj = NULL;
    PyObject *obs_buf_obj = Py_None, *arg_guards_obj = Py_None, *mguards_obj = Py_None, *deopts_obj = Py_None;
    unsigned int dirty_mask = 0;
    PyObject *layouts = Py_None, *update_codes = Py_None, *simd_plan = Py_None;
    unsigned int pair_mask = 0;
    if (extra_obj != Py_None) {
        if (!PyArg_ParseTuple(extra_obj, "OOIO|OOOOOIOO", &gguards_obj, &fields_obj, &dirty_mask,
                              &local_arrs_obj, &obs_buf_obj, &arg_guards_obj, &mguards_obj, &deopts_obj,
                              &layouts, &pair_mask, &update_codes, &simd_plan))
            return NULL;
        if (dirty_mask && !(dirty_mask & (1u << 31))) {
            PyErr_SetString(PyExc_ValueError, "field writes require per-row store markers");
            return NULL;
        }
        dirty_mask &= ~(1u << 31);
        if (pair_mask > 3 || (layouts != Py_None && !PyTuple_CheckExact(layouts))) {
            PyErr_SetString(PyExc_ValueError, "invalid stencil return or layout metadata");
            return NULL;
        }
    }

    /* A partial resume can observe an intermediate slot. Keep the original
       templates until a resume map explicitly describes register locations. */
    int restartable = deopts_obj == Py_None ||
        (PyTuple_CheckExact(deopts_obj) && !PyTuple_GET_SIZE(deopts_obj));
    RcFusionStats fusion = {0};
    size_t total_size;
    uint8_t inst_needs_gil;
    RcSimdCandidate candidate = {simd_plan, parsed_args, NULL, (int)n_args};
    int eligible = n_args > 0 && restartable &&
        (guard_flags & ~(ST_GUARD_ABS | ST_GUARD_DISJOINT)) == (ST_GUARD_RANGE | ST_GUARD_LEN);
    int scalarized = (guard_flags & ST_GUARD_PRIVATE_LISTS) && local_arrs_obj &&
                     PyTuple_CheckExact(local_arrs_obj) && !PyTuple_GET_SIZE(local_arrs_obj);
    int reusable = rc_idle_enabled && PyByteArray_CheckExact(obs_buf_obj) &&
        PyByteArray_GET_SIZE(obs_buf_obj) >= 8 && PyByteArray_AS_STRING(obs_buf_obj)[1] == 1;
    RcPagePlan *page_plan;
    unsigned char *mem = rc_st_stitch(instrs_obj, n_slots, restartable, &fusion,
                                      &total_size, &inst_needs_gil, eligible ? &candidate : NULL,
                                      scalarized, reusable, &page_plan);
    StencilOwner *self = mem ? PyObject_New(StencilOwner, &StencilOwner_Type) : NULL;
    if (!self) {
#ifdef RC_ST_AUTO_SIMD
        rc_st_simd_free(candidate.checked);
#endif
        if (mem) VirtualFree(mem, 0, MEM_RELEASE);
        free(page_plan);
        return NULL;
    }
    PyObject *builtins = PyEval_GetBuiltins();
    self->alternate = NULL;
    self->simd = candidate.checked;
    self->simd_hits = self->closed_forms = 0;
    self->code_ref = PyWeakref_NewRef((PyObject *)code, NULL);
    memset(self->packs, 0, sizeof(self->packs));
    self->pack_hits = 0;
    self->field_packs = 0;
    self->code_mem = mem;
    self->entry_pc = mem + RC_ST_ENTRY;
    self->code_size = total_size;
    self->reusable_page = reusable;
    self->page_plan = page_plan;
    self->fusion = fusion;
    self->guard_flags = guard_flags;
    self->str_range = (guard_flags & ST_GUARD_RANGE) ? PyUnicode_InternFromString("range") : NULL;
    self->str_ord   = (guard_flags & ST_GUARD_ORD)   ? PyUnicode_InternFromString("ord") : NULL;
    self->str_abs   = (guard_flags & ST_GUARD_ABS)   ? PyUnicode_InternFromString("abs") : NULL;
    self->str_len   = (guard_flags & ST_GUARD_LEN)   ? PyUnicode_InternFromString("len") : NULL;
    self->str_list  = (guard_flags & ST_GUARD_LIST)  ? PyUnicode_InternFromString("list") : NULL;
    self->str_sum   = (guard_flags & ST_GUARD_SUM)   ? PyUnicode_InternFromString("sum") : NULL;
    self->str_max   = (guard_flags & ST_GUARD_MAX)   ? PyUnicode_InternFromString("max") : NULL;
    self->str_min   = (guard_flags & ST_GUARD_MIN)   ? PyUnicode_InternFromString("min") : NULL;
    self->str_any       = (guard_flags & ST_GUARD_ANY)       ? PyUnicode_InternFromString("any") : NULL;
    self->str_all       = (guard_flags & ST_GUARD_ALL)       ? PyUnicode_InternFromString("all") : NULL;
    self->str_zip       = (guard_flags & ST_GUARD_ZIP)       ? PyUnicode_InternFromString("zip") : NULL;
    self->str_enumerate = (guard_flags & ST_GUARD_ENUMERATE) ? PyUnicode_InternFromString("enumerate") : NULL;
    self->str_map       = (guard_flags & ST_GUARD_MAP)       ? PyUnicode_InternFromString("map") : NULL;
    self->str_filter    = (guard_flags & ST_GUARD_FILTER)    ? PyUnicode_InternFromString("filter") : NULL;
    self->str_isinstance = (guard_flags & ST_GUARD_ISINSTANCE) ? PyUnicode_InternFromString("isinstance") : NULL;
    self->str_set        = (guard_flags & ST_GUARD_SET)        ? PyUnicode_InternFromString("set") : NULL;
    self->str_dict       = (guard_flags & ST_GUARD_DICT)       ? PyUnicode_InternFromString("dict") : NULL;
    self->orig_ord       = (guard_flags & ST_GUARD_ORD) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "ord")) : NULL;
    self->orig_abs       = (guard_flags & ST_GUARD_ABS) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "abs")) : NULL;
    self->orig_len       = (guard_flags & ST_GUARD_LEN) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "len")) : NULL;
    self->orig_sum       = (guard_flags & ST_GUARD_SUM) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "sum")) : NULL;
    self->orig_max       = (guard_flags & ST_GUARD_MAX) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "max")) : NULL;
    self->orig_min       = (guard_flags & ST_GUARD_MIN) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "min")) : NULL;
    self->orig_any       = (guard_flags & ST_GUARD_ANY) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "any")) : NULL;
    self->orig_all       = (guard_flags & ST_GUARD_ALL) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "all")) : NULL;
    self->orig_zip       = (guard_flags & ST_GUARD_ZIP) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "zip")) : NULL;
    self->orig_enumerate = (guard_flags & ST_GUARD_ENUMERATE) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "enumerate")) : NULL;
    self->orig_map       = (guard_flags & ST_GUARD_MAP) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "map")) : NULL;
    self->orig_filter    = (guard_flags & ST_GUARD_FILTER) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "filter")) : NULL;
    self->orig_isinstance = (guard_flags & ST_GUARD_ISINSTANCE) && builtins ? Py_XNewRef(PyDict_GetItemString(builtins, "isinstance")) : NULL;
    self->n_gguards = 0;
    self->n_mguards = 0;
    self->n_helpers = 0;
    self->n_fields = 0;
    self->pair_float_mask = pair_mask;
    self->dirty_field_mask = dirty_mask;
    self->n_local_arrs = 0;
    self->n_args = (int)n_args;
    self->n_states = 0;
    self->n_deopts = 0;
    self->deopts = NULL;
    self->needs_gil = dirty_mask || inst_needs_gil ||
        (guard_flags & (ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT | ST_GUARD_PRIVATE_LISTS | ST_GUARD_LINKED));
    self->deps = (RcDepStats){0};
    self->track_inputs = !(guard_flags & (ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT));
    for (int i = 0; i < (int)n_args; ++i) {
        int k = parsed_args[i].kind;
        if (k != ST_ARG_I64 && k != ST_ARG_F64 && k != ST_ARG_I64_SEQ_RO &&
            k != ST_ARG_F64_SEQ_RO && k != ST_ARG_I64_ROWS && k != ST_ARG_NUMERIC_SEQ_RO)
            self->track_inputs = 0;
    }
    int pack_slots = 0;
    for (int i = 0; i < (int)n_args; i++) {
        self->args[i] = parsed_args[i];
        int kind = parsed_args[i].kind;
        if (kind != ST_ARG_PYOBJ && kind != ST_ARG_RECEIVER && kind != ST_ARG_REF_SEQ_RO && kind != ST_ARG_REF_INDEX_RO &&
            kind != ST_ARG_I64 && kind != ST_ARG_F64)
            self->n_states = self->n_args;
        if (pack_slots < STENCIL_PACK_SLOTS &&
                (kind == ST_ARG_I64_SEQ_RO || kind == ST_ARG_I64_ROWS ||
                 (self->track_inputs && (kind == ST_ARG_F64_SEQ_RO || kind == ST_ARG_NUMERIC_SEQ_RO))))
            self->args[i].pack_slot = (uint8_t)++pack_slots;
        self->arg_guard_objs[i] = NULL;
        if (kind == ST_ARG_RECEIVER || kind == ST_ARG_REF_SEQ_RO || kind == ST_ARG_REF_INDEX_RO ||
            parsed_args[i].kind == ST_ARG_INT_SET ||
            parsed_args[i].kind == ST_ARG_PYOBJ_LIST ||
            parsed_args[i].kind == ST_ARG_EXACT_TYPE || parsed_args[i].kind == ST_ARG_DICT ||
            parsed_args[i].kind == ST_ARG_PY_LIST || parsed_args[i].kind == ST_ARG_PYOBJ) {
            self->needs_gil = 1;
        }
    }
    self->obs_buf = (obs_buf_obj && PyByteArray_CheckExact(obs_buf_obj) && PyByteArray_GET_SIZE(obs_buf_obj) >= 8)
        ? Py_NewRef(obs_buf_obj) : NULL;
    self->ret_pc = ret_pc;
    self->dispatches = self->hits = self->widened_hits = 0;
    self->failed_column = -1;
    self->failed_index = 0;

    if (gguards_obj && gguards_obj != Py_None) {
        PyObject *seq = PySequence_Fast(gguards_obj, "global_guards must be a sequence");
        if (!seq) { Py_DECREF(self); return NULL; }
        Py_ssize_t ng = PySequence_Fast_GET_SIZE(seq);
        if (ng > STENCIL_MAX_GGUARDS) {
            Py_DECREF(seq); Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "too many global guards");
            return NULL;
        }
        for (Py_ssize_t i = 0; i < ng; i++) {
            PyObject *gname, *gobj;
            if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(seq, i), "UO", &gname, &gobj)) {
                Py_DECREF(seq); Py_DECREF(self); return NULL;
            }
            self->gguard_names[self->n_gguards] = Py_NewRef(gname);
            PyUnicode_InternInPlace(&self->gguard_names[self->n_gguards]);
            self->gguard_objs[self->n_gguards] = Py_NewRef(gobj);
            self->n_gguards++;
        }
        Py_DECREF(seq);
    }

    if (fields_obj && fields_obj != Py_None) {
        PyObject *seq = PySequence_Fast(fields_obj, "field_names must be a sequence");
        if (!seq) { Py_DECREF(self); return NULL; }
        Py_ssize_t nf = PySequence_Fast_GET_SIZE(seq);
        if (nf > STENCIL_MAX_FIELDS) {
            Py_DECREF(seq); Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "too many object fields");
            return NULL;
        }
        for (Py_ssize_t i = 0; i < nf; i++) {
            PyObject *fnm = PySequence_Fast_GET_ITEM(seq, i);
            if (!PyUnicode_Check(fnm)) {
                Py_DECREF(seq); Py_DECREF(self);
                PyErr_SetString(PyExc_TypeError, "field name must be str");
                return NULL;
            }
            self->field_versions[self->n_fields] = 0;
            self->field_names[self->n_fields] = Py_NewRef(fnm);
            PyUnicode_InternInPlace(&self->field_names[self->n_fields]);
            self->n_fields++;
        }
        Py_DECREF(seq);
    }

    if (local_arrs_obj && local_arrs_obj != Py_None) {
        PyObject *seq = PySequence_Fast(local_arrs_obj, "local_arr_slots must be a sequence");
        if (!seq) { Py_DECREF(self); return NULL; }
        Py_ssize_t nl = PySequence_Fast_GET_SIZE(seq);
        if (nl > STENCIL_MAX_LOCAL_ARRS) {
            Py_DECREF(seq); Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "too many local arrays");
            return NULL;
        }
        for (Py_ssize_t i = 0; i < nl; i++) {
            long sl = PyLong_AsLong(PySequence_Fast_GET_ITEM(seq, i));
            if (sl < 0 || sl + 1 >= n_slots) {
                Py_DECREF(seq); Py_DECREF(self);
                if (!PyErr_Occurred())
                    PyErr_SetString(PyExc_ValueError, "invalid local array slot");
                return NULL;
            }
            self->local_arr_slots[self->n_local_arrs++] = (uint8_t)sl;
        }
        Py_DECREF(seq);
    }

    if (arg_guards_obj && arg_guards_obj != Py_None) {
        PyObject *seq = PySequence_Fast(arg_guards_obj, "arg_guards must be a sequence");
        if (!seq) { Py_DECREF(self); return NULL; }
        Py_ssize_t na = PySequence_Fast_GET_SIZE(seq);
        for (Py_ssize_t i = 0; i < na; i++) {
            int aidx;
            PyObject *aobj;
            if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(seq, i), "iO", &aidx, &aobj) ||
                aidx < 0 || aidx >= self->n_args) {
                Py_DECREF(seq); Py_DECREF(self);
                if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, "invalid arg guard");
                return NULL;
            }
            Py_XSETREF(self->arg_guard_objs[aidx], Py_NewRef(aobj));
        }
        Py_DECREF(seq);
    }

    if (mguards_obj && mguards_obj != Py_None) {
        PyObject *seq = PySequence_Fast(mguards_obj, "mguards must be a sequence");
        if (!seq) { Py_DECREF(self); return NULL; }
        Py_ssize_t nm = PySequence_Fast_GET_SIZE(seq);
        if (nm > STENCIL_MAX_GGUARDS) {
            Py_DECREF(seq); Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "too many module attr guards");
            return NULL;
        }
        for (Py_ssize_t i = 0; i < nm; i++) {
            PyObject *mmod, *mname, *mobj;
            unsigned int version = 0;
            PyObject *code = NULL;
            if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(seq, i), "OUO|IO", &mmod, &mname, &mobj,
                                  &version, &code) ||
                (!PyModule_Check(mmod) && !PyType_Check(mmod)) ||
                ((version || code) && (!version || !Py_IS_TYPE(mmod, &PyType_Type) ||
                    ((PyTypeObject *)mmod)->tp_version_tag != version ||
                    !PyFunction_Check(mobj) || PyFunction_GET_CODE(mobj) != code))) {
                Py_DECREF(seq); Py_DECREF(self);
                if (!PyErr_Occurred()) PyErr_SetString(PyExc_TypeError, "invalid module attr guard");
                return NULL;
            }
            self->mguard_versions[self->n_mguards] = version;
            self->mguard_mods[self->n_mguards] = Py_NewRef(mmod);
            self->mguard_names[self->n_mguards] = Py_NewRef(mname);
            PyUnicode_InternInPlace(&self->mguard_names[self->n_mguards]);
            self->mguard_objs[self->n_mguards] = Py_NewRef(mobj);
            self->n_mguards++;
        }
        Py_DECREF(seq);
    }
    int n_obj = 0;
    for (int i = 0; i < self->n_args; ++i) {
        if (self->args[i].kind == ST_ARG_OBJ_F64_LIST) {
            self->args[i].field_count = (uint8_t)self->n_fields;
            n_obj++;
        }
    }
    if (layouts != Py_None && PyTuple_GET_SIZE(layouts)) {
        int base = 0, last_arg = -1;
        int valid = PyTuple_GET_SIZE(layouts) == n_obj && (!dirty_mask || n_obj == 1);
        for (int i = 0; valid && i < n_obj; i++) {
            int arg, start, count;
            PyObject *guards;
            if (!PyArg_ParseTuple(PyTuple_GET_ITEM(layouts, i), "iiiO!", &arg, &start, &count,
                                  &PyTuple_Type, &guards) ||
                arg <= last_arg || arg >= self->n_args || self->args[arg].kind != ST_ARG_OBJ_F64_LIST ||
                start != base || count <= 0 || count > self->n_fields - base) {
                valid = 0;
                break;
            }
            StencilArgSpec *layout = &self->args[arg];
            layout->field_base = (uint8_t)base;
            layout->field_count = (uint8_t)count;
            for (Py_ssize_t j = 0; j < PyTuple_GET_SIZE(guards); j++) {
                long g = PyLong_AsLong(PyTuple_GET_ITEM(guards, j));
                if (g < 0 || g >= self->n_mguards || !PyType_Check(self->mguard_mods[g]) ||
                    !PyFunction_Check(self->mguard_objs[g])) {
                    valid = 0;
                    break;
                }
                layout->method_guards |= (uint16_t)(1u << g);
            }
            base += count;
            last_arg = arg;
        }
        if (!valid || base != self->n_fields) {
            Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "invalid per-argument field layout");
            return NULL;
        }
    }
    for (int i = 0; i < self->n_gguards; i++) stencil_guard_helper(self, self->gguard_objs[i]);
    for (int i = 0; i < self->n_mguards; i++) stencil_guard_helper(self, self->mguard_objs[i]);
    for (int i = 0; i < self->n_args; i++) stencil_guard_helper(self, self->arg_guard_objs[i]);
    /* Installation can happen after a Python function has changed its
       __code__. The dispatch guards only cover changes after installation. */
    if (guard_flags & ST_GUARD_LINKED) {
        int valid = PyTuple_CheckExact(update_codes) && PyTuple_GET_SIZE(update_codes) > 1 &&
                    PyTuple_GET_ITEM(update_codes, 0) == (PyObject *)code;
        for (Py_ssize_t i = 1; valid && i < PyTuple_GET_SIZE(update_codes); ++i) {
            PyObject *item = PyTuple_GET_ITEM(update_codes, i);
            valid = 0;
            if (!PyTuple_CheckExact(item) || PyTuple_GET_SIZE(item) != 3) break;
            for (int k = 0; k < self->n_helpers; ++k) {
                if (self->helpers[k].function == PyTuple_GET_ITEM(item, 0) &&
                    self->helpers[k].code == PyTuple_GET_ITEM(item, 1) &&
                    (self->helpers[k].defaults ? self->helpers[k].defaults : Py_None) == PyTuple_GET_ITEM(item, 2)) {
                    valid = 1;
                    break;
                }
            }
        }
        if (!valid) {
            Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "stale linked stencil helper");
            return NULL;
        }
    }
    if (guard_flags & (ST_GUARD_PRIVATE_LISTS | ST_GUARD_BATCH_BUFFERS | ST_GUARD_DISJOINT)) {
        int private_lists = guard_flags & ST_GUARD_PRIVATE_LISTS;
        int batch = guard_flags & ST_GUARD_BATCH_BUFFERS;
        int valid = PyTuple_CheckExact(update_codes) && PyTuple_GET_SIZE(update_codes) >= 1 &&
            PyTuple_GET_ITEM(update_codes, 0) == (PyObject *)code;
        if (private_lists && ((!self->n_local_arrs && !scalarized) ||
                              self->n_helpers != self->n_gguards)) valid = 0;
        if (batch && self->n_helpers != 1) valid = 0;
        /* A plain disjoint buffer plan has no inlined update. */
        if (valid && !private_lists && !batch && PyTuple_GET_SIZE(update_codes) == 2 &&
            PyTuple_GET_ITEM(update_codes, 1) == Py_None) {
            valid = self->n_helpers == 0;
        } else {
            valid = valid && PyTuple_GET_SIZE(update_codes) == self->n_helpers + 1;
            for (int i = 0; valid && i < self->n_helpers; ++i) {
                valid = PyTuple_GET_ITEM(update_codes, i + 1) == self->helpers[i].code &&
                        (!private_lists || self->helpers[i].defaults == NULL);
            }
        }
        if (!valid) {
            Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, private_lists ?
                            "stale private list stencil code" : "stale stencil update code");
            return NULL;
        }
    }

    if (deopts_obj && deopts_obj != Py_None) {
        PyObject *dseq = PySequence_Fast(deopts_obj, "deopts must be a sequence");
        if (!dseq) { Py_DECREF(self); return NULL; }
        Py_ssize_t nd = PySequence_Fast_GET_SIZE(dseq);
        if (nd < 0 || nd > STENCIL_MAX_DEOPTS) {
            Py_DECREF(dseq); Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "too many stencil deopt points");
            return NULL;
        }
        if (nd > 0) {
            self->deopts = (StencilDeoptPoint *)PyMem_Calloc((size_t)nd, sizeof(StencilDeoptPoint));
            if (!self->deopts) {
                Py_DECREF(dseq); Py_DECREF(self);
                return PyErr_NoMemory();
            }
            for (Py_ssize_t i = 0; i < nd; i++) {
                Py_ssize_t dpc;
                PyObject *locs_obj, *stks_obj;
                if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(dseq, i), "nOO", &dpc, &locs_obj, &stks_obj)) {
                    Py_DECREF(dseq); Py_DECREF(self); return NULL;
                }
                StencilDeoptPoint *dp = &self->deopts[i];
                if (dpc < 0 || (dpc & 1) || dpc >= _PyCode_NBYTES(code)) {
                    Py_DECREF(dseq); Py_DECREF(self);
                    PyErr_SetString(PyExc_ValueError, "invalid osr resume offset");
                    return NULL;
                }
                dp->pc = dpc;
                PyObject *lseq = PySequence_Fast(locs_obj, "osr locals must be a sequence");
                if (!lseq) { Py_DECREF(dseq); Py_DECREF(self); return NULL; }
                Py_ssize_t nl = PySequence_Fast_GET_SIZE(lseq);
                if (nl < 0 || nl > STENCIL_MAX_OSR_LOCALS) {
                    Py_DECREF(lseq); Py_DECREF(dseq); Py_DECREF(self);
                    PyErr_SetString(PyExc_ValueError, "too many osr locals");
                    return NULL;
                }
                for (Py_ssize_t j = 0; j < nl; j++) {
                    int ps, ss, kd;
                    if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(lseq, j), "iii", &ps, &ss, &kd) ||
                        ps < 0 || ps > UINT8_MAX || ps >= code->co_nlocals || ss < 0 || ss >= n_slots ||
                        kd < ST_OSR_I64 || kd > ST_OSR_PYOBJ) {
                        Py_DECREF(lseq); Py_DECREF(dseq); Py_DECREF(self);
                        if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, "invalid osr local");
                        return NULL;
                    }
                    dp->locals[j].py_slot = (uint8_t)ps;
                    dp->locals[j].st_slot = (uint8_t)ss;
                    dp->locals[j].kind = (uint8_t)kd;
                }
                dp->n_locals = (int)nl;
                Py_DECREF(lseq);

                PyObject *sseq = PySequence_Fast(stks_obj, "osr stack must be a sequence");
                if (!sseq) { Py_DECREF(dseq); Py_DECREF(self); return NULL; }
                Py_ssize_t ns = PySequence_Fast_GET_SIZE(sseq);
                if (ns < 0 || ns > STENCIL_MAX_OSR_STACK || ns > code->co_stacksize) {
                    Py_DECREF(sseq); Py_DECREF(dseq); Py_DECREF(self);
                    PyErr_SetString(PyExc_ValueError, "too many osr stack entries");
                    return NULL;
                }
                for (Py_ssize_t j = 0; j < ns; j++) {
                    int kd, ss, a1, a2;
                    if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(sseq, j), "iiii", &kd, &ss, &a1, &a2)) {
                        Py_DECREF(sseq); Py_DECREF(dseq); Py_DECREF(self); return NULL;
                    }
                    int source_limit = (kd == ST_OSR_LIST_ITER && a2 == 0) ? code->co_nlocals : n_slots;
                    if (kd < ST_OSR_I64 || kd > ST_OSR_LIST_ITER ||
                        ss < 0 || ss > UINT8_MAX || ss >= source_limit ||
                        (kd <= ST_OSR_PYOBJ && (a1 || a2)) ||
                        (kd >= ST_OSR_RANGE_ITER && (a1 < 0 || a1 >= n_slots)) ||
                        (kd == ST_OSR_RANGE_ITER && a2 != 255 && (a2 < 0 || a2 >= n_slots)) ||
                        (kd == ST_OSR_LIST_ITER && a2 != 0 && a2 != 1)) {
                        Py_DECREF(sseq); Py_DECREF(dseq); Py_DECREF(self);
                        PyErr_SetString(PyExc_ValueError, "invalid osr stack entry");
                        return NULL;
                    }
                    dp->stack[j].kind = (uint8_t)kd;
                    dp->stack[j].st_slot = (uint8_t)ss;
                    dp->stack[j].aux1 = (uint8_t)a1;
                    dp->stack[j].aux2 = (uint8_t)a2;
                }
                dp->n_stack = (int)ns;
                Py_DECREF(sseq);
            }
            self->n_deopts = (int)nd;
        }
        Py_DECREF(dseq);
    }

    if (!self->code_ref ||
        ((guard_flags & ST_GUARD_RANGE) && !self->str_range) ||
        ((guard_flags & ST_GUARD_ORD) && (!self->str_ord || !self->orig_ord)) ||
        ((guard_flags & ST_GUARD_ABS) && (!self->str_abs || !self->orig_abs)) ||
        ((guard_flags & ST_GUARD_LEN) && (!self->str_len || !self->orig_len)) ||
        ((guard_flags & ST_GUARD_LIST) && !self->str_list) ||
        ((guard_flags & ST_GUARD_SUM) && (!self->str_sum || !self->orig_sum)) ||
        ((guard_flags & ST_GUARD_MAX) && (!self->str_max || !self->orig_max)) ||
        ((guard_flags & ST_GUARD_MIN) && (!self->str_min || !self->orig_min)) ||
        ((guard_flags & ST_GUARD_ANY) && (!self->str_any || !self->orig_any)) ||
        ((guard_flags & ST_GUARD_ALL) && (!self->str_all || !self->orig_all)) ||
        ((guard_flags & ST_GUARD_ISINSTANCE) && (!self->str_isinstance || !self->orig_isinstance)) ||
        ((guard_flags & ST_GUARD_SET) && !self->str_set) ||
        ((guard_flags & ST_GUARD_DICT) && !self->str_dict)) {
        Py_DECREF(self);
        if (!PyErr_Occurred())
            PyErr_SetString(PyExc_RuntimeError, "stencil guard initialization failed");
        return NULL;
    }

    return (PyObject *)self;
}

static PyObject *publish_stencil(PyObject *function, StencilOwner *self) {
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(function);
    HMODULE library = loaded_python();
    typedef PyObject *(*SetNative)(PyObject *, PyCodeObject *, Py_RPNativeEntry, PyObject *);
    SetNative set_native = library
        ? (SetNative)GetProcAddress(library, "PyUnstable_RPFunction_SetNative") : NULL;
    PyObject *handle = set_native
        ? set_native(function, code, stencil_dispatch, (PyObject *)self)
        : PyUnstable_RPCode_SetNative(code, stencil_dispatch, (PyObject *)self, Py_RP_START);
    Py_DECREF(self);
    return handle;
}

static PyObject *install_stencil(PyObject *module, PyObject *args) {
    StencilOwner *self = (StencilOwner *)prepare_stencil(args);
    if (!self) return NULL;
    return publish_stencil(PyTuple_GET_ITEM(args, 0), self);
}

/* Numeric layouts share a function, argument roles and continuation.
   Publish only after every independent body has been validated. */
static PyObject *install_stencil_variants(PyObject *module, PyObject *args) {
    (void)module;
    Py_ssize_t n = PyTuple_GET_SIZE(args);
    StencilOwner *head = NULL, *last = NULL;
    PyObject *function = NULL;
    if (n < 2 || n > 8) goto invalid;
    for (Py_ssize_t j = 0; j < n; j++) {
        PyObject *spec = PyTuple_GET_ITEM(args, j);
        if (!PyTuple_CheckExact(spec)) goto invalid;
        StencilOwner *p = (StencilOwner *)prepare_stencil(spec);
        if (!p) { Py_XDECREF(head); return NULL; }
        if (last) last->alternate = (PyObject *)p;
        else {
            head = p;
            function = PyTuple_GET_ITEM(spec, 0);
        }
        last = p;
        if (function != PyTuple_GET_ITEM(spec, 0) || !p->n_args || p->n_args > 4 ||
            p->n_args != head->n_args || p->n_deopts || p->guard_flags != head->guard_flags ||
            p->ret_pc != head->ret_pc ||
            p->n_args != ((PyCodeObject *)PyFunction_GET_CODE(function))->co_argcount)
            goto invalid;
        int sequences = 0, refs = 0;
        for (int i = 0; i < p->n_args; i++) {
            StencilArgSpec *a = &p->args[i];
            int k = a->kind;
            int seq = (k == ST_ARG_I64_SEQ_RO || k == ST_ARG_F64_SEQ_RO ||
                       k == ST_ARG_NUMERIC_SEQ_RO || k == ST_ARG_REF_SEQ_RO || k == ST_ARG_RANGE);
            refs += k == ST_ARG_REF_SEQ_RO;
            int primary = head->args[i].kind;
            if (a->tuple_width || a->py_slot != i) goto invalid;
            if (primary == ST_ARG_PYOBJ && k == ST_ARG_PYOBJ) continue;
            if (primary == ST_ARG_I64_SEQ_RW || primary == ST_ARG_F64_SEQ_RW) {
                if (!(head->guard_flags & ST_GUARD_DISJOINT) || primary != k) goto invalid;
                sequences++;
                continue;
            }
            if (primary == ST_ARG_PYOBJ || (!seq && k != ST_ARG_I64 && k != ST_ARG_F64) ||
                seq != (primary == ST_ARG_I64_SEQ_RO || primary == ST_ARG_F64_SEQ_RO ||
                        primary == ST_ARG_NUMERIC_SEQ_RO)) goto invalid;
            sequences += seq;
        }
        /* A reference layout may only be a final read-only alternative.
           Never treat a writable buffer or scalar as a borrowed column. */
        if (!sequences || (refs && (j != n - 1 || refs != sequences))) goto invalid;
        for (StencilOwner *q = head; q != p; q = (StencilOwner *)q->alternate) {
            int i;
            for (i = 0; i < p->n_args; i++)
                if (q->args[i].kind != p->args[i].kind) break;
            if (i == p->n_args) goto invalid;
        }
    }
    return publish_stencil(function, head);
invalid:
    Py_XDECREF(head);
    PyErr_SetString(PyExc_ValueError, "incompatible numeric stencil variants");
    return NULL;
}

static PyObject *install_stencil_pair(PyObject *module, PyObject *args) {
    PyObject *first, *second;
    if (!PyArg_ParseTuple(args, "O!O!:install_stencil_pair",
                          &PyTuple_Type, &first, &PyTuple_Type, &second))
        return NULL;
    StencilOwner *self = (StencilOwner *)prepare_stencil(first);
    if (!self) return NULL;
    self->alternate = prepare_stencil(second);
    if (!self->alternate) { Py_DECREF(self); return NULL; }
    StencilOwner *other = (StencilOwner *)self->alternate;
    PyObject *function = PyTuple_GET_ITEM(first, 0);
    if (function != PyTuple_GET_ITEM(second, 0) || !self->n_args ||
        self->n_args != other->n_args || self->ret_pc != other->ret_pc ||
        self->n_deopts || other->n_deopts || self->guard_flags != other->guard_flags)
        goto invalid;
    for (int i = 0; i < self->n_args; ++i) {
        StencilArgSpec *a = &self->args[i], *b = &other->args[i];
        if (a->tuple_width || b->tuple_width || a->py_slot != i || b->py_slot != i ||
            i >= ((PyCodeObject *)PyFunction_GET_CODE(function))->co_argcount ||
            a->kind != self->args[0].kind ||
            !((a->kind == ST_ARG_I64_SEQ_RO && b->kind == ST_ARG_F64_SEQ_RO) ||
              (a->kind == ST_ARG_F64_SEQ_RO && b->kind == ST_ARG_I64_SEQ_RO)))
            goto invalid;
    }
    return publish_stencil(function, self);
invalid:
    Py_DECREF(self);
    PyErr_SetString(PyExc_ValueError, "incompatible numeric stencil variants");
    return NULL;
}

/* ============================================================================
   Fused NumPy Expression-Chain Native Dispatcher (install_fused_np).
   Runs a compiled single-pass AVX2/scalar kernel directly over C-contiguous
   float64 numpy.ndarray data pointers with zero intermediate allocations.
   ============================================================================ */

enum {
    NP_RET_ARRAY      = 0,
    NP_RET_F64        = 1,
    NP_RET_BOOL       = 2,
    NP_RET_F64_1D     = 3,
    NP_RET_EXACT_SUM  = 4,
    NP_RET_EXACT_MEAN = 5,
    NP_RET_BASE_MASK  = 15,
    NP_FLAG_F32       = 16,
    NP_FLAG_PAR_OK    = 32,
};

#define FUSED_NP_MAX_ARRS    8
#define FUSED_NP_MAX_SCALARS 8
#define FUSED_NP_MAX_THREADS 8
#define FUSED_NP_PAR_MIN_N   262144

typedef int64_t (*FusedNpKernelFn)(
    const void *const *in_ptrs,
    const double *scalars,
    void *out_ptr,
    int64_t n,
    double *ret_val,
    uintptr_t *breaker
);

/* Lightweight lazy Win32 threadpool for embarrassingly parallel NumPy DAGs (zero GIL). */
typedef struct {
    FusedNpKernelFn kernel;
    const void *const *base_in_ptrs;
    int n_arrs;
    const double *scalars;
    void *base_out_ptr;
    int64_t elem_size;
    int64_t total_n;
    uintptr_t *breaker;
    int n_chunks;
    volatile LONG remaining;
    volatile LONG any_err;
} FusedNpJob;

static SRWLOCK g_np_exec_lock = SRWLOCK_INIT;
static SRWLOCK g_np_pool_lock = SRWLOCK_INIT;
static CONDITION_VARIABLE g_np_pool_cv_start = CONDITION_VARIABLE_INIT;
static CONDITION_VARIABLE g_np_pool_cv_done = CONDITION_VARIABLE_INIT;
static int g_np_pool_threads = 0; /* 0 = uninit, 1 = disabled/single-core, >=2 = active */
static uint64_t g_np_pool_gen = 0;
static FusedNpJob g_np_job;
static HANDLE g_np_workers[FUSED_NP_MAX_THREADS];

static void fused_np_run_chunk(const FusedNpJob *job, int tid) {
    int64_t per = (job->total_n / job->n_chunks) & ~(int64_t)7;
    if (per < 8) per = 8;
    int64_t start = (int64_t)tid * per;
    if (start >= job->total_n) return;
    int64_t end = (tid == job->n_chunks - 1) ? job->total_n : start + per;
    if (end > job->total_n) end = job->total_n;
    int64_t len = end - start;
    if (len <= 0) return;

    const void *chunk_in[FUSED_NP_MAX_ARRS];
    for (int k = 0; k < job->n_arrs; k++) {
        chunk_in[k] = (const char *)job->base_in_ptrs[k] + start * job->elem_size;
    }
    void *chunk_out = (char *)job->base_out_ptr + start * job->elem_size;
    double dummy_ret = 0.0;
    int64_t rc = job->kernel(chunk_in, job->scalars, chunk_out, len, &dummy_ret, job->breaker);
    if (rc != 0) {
        InterlockedExchange(&g_np_job.any_err, 1);
    }
}

static DWORD WINAPI fused_np_worker_proc(LPVOID arg) {
    int tid = (int)(intptr_t)arg;
    uint64_t seen = 0;
    AcquireSRWLockExclusive(&g_np_pool_lock);
    for (;;) {
        while (g_np_pool_gen == seen) {
            SleepConditionVariableSRW(&g_np_pool_cv_start, &g_np_pool_lock, INFINITE, 0);
        }
        seen = g_np_pool_gen;
        FusedNpJob local_job = g_np_job;
        ReleaseSRWLockExclusive(&g_np_pool_lock);

        if (tid < local_job.n_chunks) {
            fused_np_run_chunk(&local_job, tid);
        }

        AcquireSRWLockExclusive(&g_np_pool_lock);
        if (InterlockedDecrement(&g_np_job.remaining) == 0) {
            WakeConditionVariable(&g_np_pool_cv_done);
        }
    }
    return 0;
}

static int fused_np_pool_init(void) {
    if (g_np_pool_threads != 0) return g_np_pool_threads;
    AcquireSRWLockExclusive(&g_np_pool_lock);
    if (g_np_pool_threads == 0) {
        int want = 0;
        const char *env = getenv("RECOMPYLER_THREADS");
        if (env && env[0]) {
            want = atoi(env);
        } else {
            SYSTEM_INFO si;
            GetSystemInfo(&si);
            want = (int)si.dwNumberOfProcessors;
            if (want > FUSED_NP_MAX_THREADS) want = FUSED_NP_MAX_THREADS;
        }
        if (want < 2) {
            g_np_pool_threads = 1;
        } else {
            if (want > FUSED_NP_MAX_THREADS) want = FUSED_NP_MAX_THREADS;
            int created = 1;
            for (int i = 1; i < want; i++) {
                HANDLE h = CreateThread(NULL, 0, fused_np_worker_proc, (LPVOID)(intptr_t)i, 0, NULL);
                if (!h) break;
                g_np_workers[created++] = h;
            }
            g_np_pool_threads = created;
        }
    }
    int res = g_np_pool_threads;
    ReleaseSRWLockExclusive(&g_np_pool_lock);
    return res;
}

static int64_t fused_np_exec_parallel(FusedNpKernelFn kernel, const void *const *in_ptrs, int n_arrs,
                                      const double *scalars, void *out_ptr, int64_t elem_size,
                                      int64_t n, uintptr_t *breaker) {
    int nt = fused_np_pool_init();
    if (nt < 2 || n < FUSED_NP_PAR_MIN_N || !TryAcquireSRWLockExclusive(&g_np_exec_lock)) {
        double dummy = 0.0;
        return kernel(in_ptrs, scalars, out_ptr, n, &dummy, breaker);
    }
    AcquireSRWLockExclusive(&g_np_pool_lock);
    g_np_job.kernel = kernel;
    g_np_job.base_in_ptrs = in_ptrs;
    g_np_job.n_arrs = n_arrs;
    g_np_job.scalars = scalars;
    g_np_job.base_out_ptr = out_ptr;
    g_np_job.elem_size = elem_size;
    g_np_job.total_n = n;
    g_np_job.breaker = breaker;
    g_np_job.n_chunks = nt;
    g_np_job.remaining = nt - 1;
    g_np_job.any_err = 0;
    g_np_pool_gen++;
    WakeAllConditionVariable(&g_np_pool_cv_start);
    FusedNpJob local_job = g_np_job;
    ReleaseSRWLockExclusive(&g_np_pool_lock);

    /* Master executes chunk 0 concurrently with workers 1..nt-1. */
    fused_np_run_chunk(&local_job, 0);

    AcquireSRWLockExclusive(&g_np_pool_lock);
    while (g_np_job.remaining > 0) {
        SleepConditionVariableSRW(&g_np_pool_cv_done, &g_np_pool_lock, INFINITE, 0);
    }
    int64_t rc = g_np_job.any_err ? -1 : 0;
    ReleaseSRWLockExclusive(&g_np_pool_lock);
    ReleaseSRWLockExclusive(&g_np_exec_lock);
    return rc;
}

typedef struct {
    PyObject_HEAD
    PyObject *code_ref;
    FusedNpKernelFn kernel;
    PyObject *keepalive;
    PyObject *np_ndarray_type;
    PyObject *np_empty_fn;
    PyObject *np_float64_dtype;
    int n_arrs;
    uint8_t arr_slots[FUSED_NP_MAX_ARRS];
    int n_scalars;
    uint8_t scalar_slots[FUSED_NP_MAX_SCALARS];
    int n_gguards;
    PyObject *gguard_names[STENCIL_MAX_GGUARDS];
    PyObject *gguard_objs[STENCIL_MAX_GGUARDS];
    PyObject *obs_buf_obj;
    unsigned char *obs_buf;
    int ret_kind;
    Py_ssize_t ret_pc;
    unsigned long long hits;
} FusedNpOwner;

static void fused_np_dealloc(FusedNpOwner *self) {
    Py_XDECREF(self->code_ref);
    Py_XDECREF(self->keepalive);
    Py_XDECREF(self->np_ndarray_type);
    Py_XDECREF(self->np_empty_fn);
    Py_XDECREF(self->np_float64_dtype);
    Py_XDECREF(self->obs_buf_obj);
    for (int i = 0; i < self->n_gguards; i++) {
        Py_XDECREF(self->gguard_names[i]);
        Py_XDECREF(self->gguard_objs[i]);
    }
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyTypeObject FusedNpOwner_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir.FusedNpOwner",
    .tp_basicsize = sizeof(FusedNpOwner),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_dealloc = (destructor)fused_np_dealloc,
};

static int fused_np_get_fp_nd(PyObject *obj, PyObject *ndarray_type, int is_f32, Py_buffer *view) {
    if ((PyObject *)Py_TYPE(obj) != ndarray_type) return 0;
    if (PyObject_GetBuffer(obj, view, PyBUF_STRIDES | PyBUF_FORMAT | PyBUF_C_CONTIGUOUS) < 0) {
        PyErr_Clear();
        return 0;
    }
    Py_ssize_t want_sz = is_f32 ? 4 : 8;
    char want_fmt = is_f32 ? 'f' : 'd';
    if (!view->buf || !view->format || view->itemsize != want_sz || view->ndim < 1) {
        PyBuffer_Release(view);
        return 0;
    }
    const char *f = view->format;
    if (f[0] == '=' || f[0] == '@' || f[0] == '<') f++;
    if (f[0] != want_fmt || f[1] != '\0') {
        PyBuffer_Release(view);
        return 0;
    }
    return 1;
}

static int fused_np_dispatch(PyThreadState *thread, _PyInterpreterFrame *frame, int event,
                             PyObject *object, PyObject **result) {
    if (event != Py_RP_START) return Py_RP_DECLINE;
    FusedNpOwner *self = (FusedNpOwner *)object;
    PyCodeObject *code = _PyFrame_GetCode(frame);
    if (!self->code_ref || PyWeakref_GET_OBJECT(self->code_ref) != (PyObject *)code)
        return Py_RP_DECLINE;
    if (thread->current_frame != frame || !tier0_unobserved(thread, code))
        return Py_RP_DECLINE;
    if (self->n_gguards > 0) {
        PyObject *g = frame->f_globals;
        if (!g || !PyDict_CheckExact(g)) return Py_RP_DECLINE;
        for (int i = 0; i < self->n_gguards; i++) {
            if (PyDict_GetItemWithError(g, self->gguard_names[i]) != self->gguard_objs[i])
                return Py_RP_DECLINE;
        }
    }

    int base_ret = self->ret_kind & NP_RET_BASE_MASK;
    int is_f32 = (self->ret_kind & NP_FLAG_F32) != 0;
    int par_ok = (self->ret_kind & NP_FLAG_PAR_OK) != 0;
    int64_t elem_size = is_f32 ? 4 : 8;

    Py_buffer views[FUSED_NP_MAX_ARRS];
    int n_acquired = 0;
    const void *in_ptrs[FUSED_NP_MAX_ARRS];
    double scalars[FUSED_NP_MAX_SCALARS];
    PyObject *out_arr = NULL;
    Py_buffer out_view;
    int has_out_view = 0;
    int status = Py_RP_DECLINE;

    for (int i = 0; i < self->n_arrs; i++) {
        uint8_t py_slot = self->arr_slots[i];
        _PyStackRef ref = frame->localsplus[py_slot];
        if (PyStackRef_IsNull(ref)) goto cleanup;
        PyObject *obj = PyStackRef_AsPyObjectBorrow(ref);
        if ((_PyLocals_GetKind(code->co_localspluskinds, py_slot) & CO_FAST_CELL) && PyCell_Check(obj)) {
            obj = PyCell_GET(obj);
            if (!obj) goto cleanup;
        }
        if (!fused_np_get_fp_nd(obj, self->np_ndarray_type, is_f32, &views[i]))
            goto cleanup;
        n_acquired = i + 1;
        if (i == 0 && base_ret == NP_RET_F64_1D && views[0].ndim != 1)
            goto cleanup;
        if (i > 0) {
            if (views[i].ndim != views[0].ndim) goto cleanup;
            for (int d = 0; d < views[0].ndim; d++) {
                if (views[i].shape[d] != views[0].shape[d]) goto cleanup;
            }
        }
        in_ptrs[i] = views[i].buf;
    }

    for (int i = 0; i < self->n_scalars; i++) {
        uint8_t py_slot = self->scalar_slots[i];
        _PyStackRef ref = frame->localsplus[py_slot];
        if (PyStackRef_IsNull(ref)) goto cleanup;
        PyObject *obj = PyStackRef_AsPyObjectBorrow(ref);
        if ((_PyLocals_GetKind(code->co_localspluskinds, py_slot) & CO_FAST_CELL) && PyCell_Check(obj)) {
            obj = PyCell_GET(obj);
            if (!obj) goto cleanup;
        }
        if (is_f32) {
            /* NEP 50: float32 arrays stay float32 with Python float/int or np.float32,
               but promote to float64 with np.float64 (which is a float subclass). */
            if (!tier0_as_double(obj, &scalars[i])) {
                if (strcmp(Py_TYPE(obj)->tp_name, "numpy.float32") == 0) {
                    scalars[i] = PyFloat_AsDouble(obj);
                    if (scalars[i] == -1.0 && PyErr_Occurred()) {
                        PyErr_Clear();
                        goto cleanup;
                    }
                } else {
                    goto cleanup;
                }
            } else if (isfinite(scalars[i]) && fabs(scalars[i]) > 3.4028234663852886e+38) {
                goto cleanup;
            }
        } else {
            if (!tier0_as_double(obj, &scalars[i])) {
                if (PyFloat_Check(obj)) scalars[i] = PyFloat_AS_DOUBLE(obj);
                else goto cleanup;
            }
        }
    }

    int64_t n = (int64_t)(views[0].len / elem_size);
    void *out_ptr = NULL;

    if (base_ret == NP_RET_ARRAY ||
        base_ret == NP_RET_EXACT_SUM ||
        base_ret == NP_RET_EXACT_MEAN) {
        PyObject *shape_tuple = NULL;
        if (base_ret == NP_RET_ARRAY) {
            shape_tuple = PyTuple_New(views[0].ndim);
            if (!shape_tuple) { PyErr_Clear(); goto cleanup; }
            for (int d = 0; d < views[0].ndim; d++) {
                PyObject *dim = PyLong_FromSsize_t(views[0].shape[d]);
                if (!dim) { Py_DECREF(shape_tuple); PyErr_Clear(); goto cleanup; }
                PyTuple_SET_ITEM(shape_tuple, d, dim);
            }
        } else {
            /* 1D compacted buffer of size (n + 8) so branchless 4/8-lane masked compaction never OOBs. */
            shape_tuple = PyTuple_New(1);
            if (!shape_tuple) { PyErr_Clear(); goto cleanup; }
            PyObject *dim = PyLong_FromLongLong((long long)n + 8);
            if (!dim) { Py_DECREF(shape_tuple); PyErr_Clear(); goto cleanup; }
            PyTuple_SET_ITEM(shape_tuple, 0, dim);
        }
        out_arr = PyObject_CallFunctionObjArgs(self->np_empty_fn, shape_tuple, self->np_float64_dtype, NULL);
        Py_DECREF(shape_tuple);
        if (!out_arr) { PyErr_Clear(); goto cleanup; }
        if (PyObject_GetBuffer(out_arr, &out_view, PyBUF_WRITABLE | PyBUF_C_CONTIGUOUS) < 0) {
            PyErr_Clear();
            goto cleanup;
        }
        has_out_view = 1;
        out_ptr = out_view.buf;
    }

    double ret_val = 0.0;
    int64_t rc;
    Py_BEGIN_ALLOW_THREADS
    if (par_ok && out_ptr != NULL && n >= FUSED_NP_PAR_MIN_N) {
        rc = fused_np_exec_parallel(self->kernel, in_ptrs, self->n_arrs,
                                    scalars, out_ptr, elem_size, n, &thread->eval_breaker);
        if (rc == 0 && (base_ret == NP_RET_EXACT_SUM || base_ret == NP_RET_EXACT_MEAN)) {
            ret_val = (double)n;
        }
    } else {
        rc = self->kernel(in_ptrs, scalars, out_ptr, n, &ret_val, &thread->eval_breaker);
    }
    Py_END_ALLOW_THREADS

    if (has_out_view) {
        PyBuffer_Release(&out_view);
        has_out_view = 0;
    }
    if (rc != 0) goto cleanup;

    PyObject *ret_obj = NULL;
    if (base_ret == NP_RET_ARRAY) {
        ret_obj = out_arr;
        out_arr = NULL;
    }
    else if (base_ret == NP_RET_EXACT_SUM || base_ret == NP_RET_EXACT_MEAN) {
        Py_ssize_t k = (Py_ssize_t)ret_val;
        if (k < 0 || k > (Py_ssize_t)n) goto cleanup;
        if (k == 0 && base_ret == NP_RET_EXACT_MEAN) goto cleanup;
        PyObject *stop_obj = PyLong_FromSsize_t(k);
        if (!stop_obj) { PyErr_Clear(); goto cleanup; }
        PyObject *sl = PySlice_New(NULL, stop_obj, NULL);
        Py_DECREF(stop_obj);
        if (!sl) { PyErr_Clear(); goto cleanup; }
        PyObject *sub = PyObject_GetItem(out_arr, sl);
        Py_DECREF(sl);
        if (!sub) { PyErr_Clear(); goto cleanup; }
        ret_obj = PyObject_CallMethod(sub, base_ret == NP_RET_EXACT_SUM ? "sum" : "mean", NULL);
        Py_DECREF(sub);
        if (!ret_obj) { PyErr_Clear(); goto cleanup; }
    }
    else if (base_ret == NP_RET_F64 || base_ret == NP_RET_F64_1D) {
        PyObject *pyf = PyFloat_FromDouble(ret_val);
        if (!pyf) { PyErr_Clear(); goto cleanup; }
        ret_obj = PyObject_CallOneArg(self->np_float64_dtype, pyf);
        Py_DECREF(pyf);
        if (!ret_obj) { PyErr_Clear(); goto cleanup; }
    }
    else if (base_ret == NP_RET_BOOL) {
        ret_obj = PyObject_CallOneArg(self->np_float64_dtype, ret_val != 0.0 ? Py_True : Py_False);
        if (!ret_obj) { PyErr_Clear(); goto cleanup; }
    }
    if (!ret_obj) { PyErr_Clear(); goto cleanup; }

    *result = ret_obj;
    self->hits++;
    g_rc_native_entries++;
    g_rc_native_completions++;
    if (self->obs_buf) self->obs_buf[0] = 1;
    frame->instr_ptr = _PyCode_CODE(code) + self->ret_pc / 2;
    status = Py_RP_RETURN;

cleanup:
    if (has_out_view) PyBuffer_Release(&out_view);
    Py_XDECREF(out_arr);
    for (int i = 0; i < n_acquired; i++) PyBuffer_Release(&views[i]);
    return status;
}

static PyObject *install_fused_np(PyObject *module, PyObject *args) {
    PyObject *function, *arr_slots_obj, *scalar_slots_obj, *keepalive, *gguards_obj;
    PyObject *ndarray_type, *empty_fn, *float64_dtype, *obs_buf_obj = Py_None;
    int ret_kind;
    unsigned long long kernel_addr;
    Py_ssize_t ret_pc;
    if (!PyArg_ParseTuple(args, "OOOiKOOnOOO|O:install_fused_np",
                          &function, &arr_slots_obj, &scalar_slots_obj, &ret_kind,
                          &kernel_addr, &keepalive, &gguards_obj, &ret_pc,
                          &ndarray_type, &empty_fn, &float64_dtype, &obs_buf_obj))
        return NULL;
    if (!PyFunction_Check(function) || !kernel_addr) {
        PyErr_SetString(PyExc_ValueError, "invalid function or kernel address");
        return NULL;
    }
    PyCodeObject *code = (PyCodeObject *)PyFunction_GET_CODE(function);
    if (!code || (code->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR))) {
        PyErr_SetString(PyExc_ValueError, "ordinary function required");
        return NULL;
    }
    if (PyType_Ready(&FusedNpOwner_Type) < 0) return NULL;

    PyObject *aseq = PySequence_Fast(arr_slots_obj, "arr_slots must be a sequence");
    if (!aseq) return NULL;
    Py_ssize_t n_arrs = PySequence_Fast_GET_SIZE(aseq);
    if (n_arrs <= 0 || n_arrs > FUSED_NP_MAX_ARRS) {
        Py_DECREF(aseq);
        PyErr_SetString(PyExc_ValueError, "invalid array arg count");
        return NULL;
    }
    uint8_t parsed_arrs[FUSED_NP_MAX_ARRS];
    for (Py_ssize_t i = 0; i < n_arrs; i++) {
        long s = PyLong_AsLong(PySequence_Fast_GET_ITEM(aseq, i));
        if (s < 0 || s >= code->co_nlocals) {
            Py_DECREF(aseq);
            if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, "invalid arr slot");
            return NULL;
        }
        parsed_arrs[i] = (uint8_t)s;
    }
    Py_DECREF(aseq);

    PyObject *sseq = PySequence_Fast(scalar_slots_obj, "scalar_slots must be a sequence");
    if (!sseq) return NULL;
    Py_ssize_t n_scalars = PySequence_Fast_GET_SIZE(sseq);
    if (n_scalars < 0 || n_scalars > FUSED_NP_MAX_SCALARS) {
        Py_DECREF(sseq);
        PyErr_SetString(PyExc_ValueError, "invalid scalar arg count");
        return NULL;
    }
    uint8_t parsed_scalars[FUSED_NP_MAX_SCALARS];
    for (Py_ssize_t i = 0; i < n_scalars; i++) {
        long s = PyLong_AsLong(PySequence_Fast_GET_ITEM(sseq, i));
        if (s < 0 || s >= code->co_nlocals) {
            Py_DECREF(sseq);
            if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, "invalid scalar slot");
            return NULL;
        }
        parsed_scalars[i] = (uint8_t)s;
    }
    Py_DECREF(sseq);

    FusedNpOwner *self = PyObject_New(FusedNpOwner, &FusedNpOwner_Type);
    if (!self) return NULL;
    self->code_ref = PyWeakref_NewRef((PyObject *)code, NULL);
    self->kernel = (FusedNpKernelFn)(uintptr_t)kernel_addr;
    self->keepalive = Py_NewRef(keepalive);
    self->np_ndarray_type = Py_NewRef(ndarray_type);
    self->np_empty_fn = Py_NewRef(empty_fn);
    self->np_float64_dtype = Py_NewRef(float64_dtype);
    self->n_arrs = (int)n_arrs;
    for (int i = 0; i < (int)n_arrs; i++) self->arr_slots[i] = parsed_arrs[i];
    self->n_scalars = (int)n_scalars;
    for (int i = 0; i < (int)n_scalars; i++) self->scalar_slots[i] = parsed_scalars[i];
    self->n_gguards = 0;
    self->obs_buf_obj = NULL;
    self->obs_buf = NULL;
    if (obs_buf_obj && obs_buf_obj != Py_None && PyByteArray_CheckExact(obs_buf_obj) &&
        PyByteArray_GET_SIZE(obs_buf_obj) >= 1) {
        self->obs_buf_obj = Py_NewRef(obs_buf_obj);
        self->obs_buf = (unsigned char *)PyByteArray_AS_STRING(obs_buf_obj);
    }
    self->ret_kind = ret_kind;
    self->ret_pc = ret_pc;
    self->hits = 0;

    if (gguards_obj && gguards_obj != Py_None) {
        PyObject *gseq = PySequence_Fast(gguards_obj, "gguards must be a sequence");
        if (!gseq) { Py_DECREF(self); return NULL; }
        Py_ssize_t ng = PySequence_Fast_GET_SIZE(gseq);
        if (ng > STENCIL_MAX_GGUARDS) {
            Py_DECREF(gseq); Py_DECREF(self);
            PyErr_SetString(PyExc_ValueError, "too many global guards");
            return NULL;
        }
        for (Py_ssize_t i = 0; i < ng; i++) {
            PyObject *gn, *go;
            if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(gseq, i), "UO", &gn, &go)) {
                Py_DECREF(gseq); Py_DECREF(self); return NULL;
            }
            self->gguard_names[self->n_gguards] = Py_NewRef(gn);
            PyUnicode_InternInPlace(&self->gguard_names[self->n_gguards]);
            self->gguard_objs[self->n_gguards] = Py_NewRef(go);
            self->n_gguards++;
        }
        Py_DECREF(gseq);
    }

    if (!self->code_ref) {
        Py_DECREF(self);
        return NULL;
    }

    HMODULE library = loaded_python();
    typedef PyObject *(*SetNative)(PyObject *, PyCodeObject *, Py_RPNativeEntry, PyObject *);
    SetNative set_native = library
        ? (SetNative)GetProcAddress(library, "PyUnstable_RPFunction_SetNative") : NULL;
    PyObject *handle = set_native
        ? set_native(function, code, fused_np_dispatch, (PyObject *)self)
        : PyUnstable_RPCode_SetNative(code, fused_np_dispatch, (PyObject *)self, Py_RP_START);
    Py_DECREF(self);
    return handle;
}

/* Tier-0 Py_RP_BACKEDGE regions: PEP 709 list comprehensions and reductions. */
#define STENCIL_MAX_LC_LOOPS 8

typedef struct {
    Py_ssize_t header_pc;
    Py_ssize_t exit_pc;
    uint8_t elem_is_f64;
    int index_local, acc_local, acc_slot;  /* -1 for list comprehensions */
    int polynomial, coeff[3];
    PyObject *state, *entry;
    Py_ssize_t alternate_pc;
    uint8_t retired;
    int n_extra;
    StencilArgSpec extra[STENCIL_MAX_ARGS];
    unsigned char *code_mem;
    void *entry_pc;
    size_t code_size;
    RcPagePlan *page_plan;
} ListCompLoopEntry;

typedef struct {
    PyObject_HEAD
    PyObject *code_ref;
    int n_loops;
    ListCompLoopEntry loops[STENCIL_MAX_LC_LOOPS];
    unsigned long long hits;
    unsigned long long closed_forms, steps, whole_hits;
    RcFusionStats fusion;
} ListCompOwner;

static void listcomp_owner_dealloc(ListCompOwner *self) {
    for (int i = 0; i < self->n_loops; i++) {
        Py_XDECREF(self->loops[i].state);
        Py_XDECREF(self->loops[i].entry);
        if (self->loops[i].code_mem) {
            rc_st_release_page(self->loops[i].code_mem, self->loops[i].code_size, 1,
                               self->loops[i].page_plan);
            self->loops[i].code_mem = NULL;
        }
    }
    Py_XDECREF(self->code_ref);
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *region_hits(ListCompOwner *self, void *closure) {
    if (closure == (void *)2) return PyLong_FromUnsignedLongLong(self->whole_hits);
    return PyLong_FromUnsignedLongLong(closure ? self->closed_forms : self->hits);
}
static PyObject *region_fusion_stats(ListCompOwner *self, void *closure) {
    return rc_fusion_stats(&self->fusion);
}
static PyObject *region_steps(ListCompOwner *self, void *closure) {
    return PyLong_FromUnsignedLongLong(self->steps);
}
static PyGetSetDef region_properties[] = {
    {"stream_steps", (getter)region_steps, NULL, NULL, NULL},
    {"fusion", (getter)region_fusion_stats, NULL, NULL, NULL},
    {"hits", (getter)region_hits, NULL, NULL, NULL},
    {"whole_hits", (getter)region_hits, NULL, NULL, (void *)2},
    {"closed_forms", (getter)region_hits, NULL, NULL, (void *)1}, {NULL}
};
static PyTypeObject ListCompOwner_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir.Tier0ListCompOwner",
    .tp_basicsize = sizeof(ListCompOwner),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_dealloc = (destructor)listcomp_owner_dealloc,
    .tp_getset = region_properties,
};

static int listcomp_unobserved(PyThreadState *thread, PyCodeObject *code) {
    if (thread->c_tracefunc || thread->c_profilefunc ||
        _PyInterpreterState_GetEvalFrameFunc(thread->interp) != _PyEval_EvalFrameDefault)
        return 0;
    if (_Py_atomic_load_uintptr_relaxed(&thread->eval_breaker) & _PY_EVAL_EVENTS_MASK)
        return 0;
    /* Straight-line arithmetic listcomp loop cannot trigger PY_START/RESUME/RETURN/YIELD/CALL (0..4). */
    for (int i = 5; i < _PY_MONITORING_UNGROUPED_EVENTS; i++)
        if (thread->interp->monitors.tools[i]) return 0;
    if (code->_co_monitoring)
        for (int i = 5; i < _PY_MONITORING_LOCAL_EVENTS; i++)
            if (code->_co_monitoring->local_monitors.tools[i]) return 0;
    return 1;
}

/* For an arithmetic progression with endpoints x,y, step d, the mean of
   i*i is (2*(x*x+x*y+y*y)+(y-x)*d)/6. Form the weighted sum in PyLong
   arithmetic. On Windows each range endpoint is a signed 32-bit long. */
static PyObject *range_sum(const int *coeff, int64_t acc, int64_t x,
                           int64_t y, int64_t d, int64_t n) {
    int64_t a = coeff[2], b = coeff[1], c = coeff[0];
    int64_t values[] = {x+y, x*x, x*y, y*y, (y-x)*d};
    int64_t factors[] = {3*b, 2*a, 2*a, 2*a, a};
    PyObject *sum = PyLong_FromLongLong(6*c);
    for (int k = 0; sum && k < 5; k++) {
        if (!factors[k]) continue;
        PyObject *u = PyLong_FromLongLong(values[k]);
        PyObject *v = u ? PyLong_FromLongLong(factors[k]) : NULL;
        PyObject *term = v ? PyNumber_Multiply(u, v) : NULL;
        Py_XDECREF(u);
        Py_XDECREF(v);
        PyObject *next = term ? PyNumber_Add(sum, term) : NULL;
        Py_XDECREF(term);
        Py_SETREF(sum, next);
    }
    if (!sum) return NULL;
    PyObject *length = PyLong_FromLongLong(n);
    PyObject *product = length ? PyNumber_Multiply(sum, length) : NULL;
    Py_DECREF(sum);
    Py_XDECREF(length);
    if (!product) return NULL;
    PyObject *six = PyLong_FromLong(6);
    PyObject *delta = six ? PyNumber_FloorDivide(product, six) : NULL;
    Py_DECREF(product);
    Py_XDECREF(six);
    if (!delta) return NULL;
    PyObject *start = PyLong_FromLongLong(acc);
    PyObject *answer = start ? PyNumber_Add(start, delta) : NULL;
    Py_XDECREF(start);
    Py_DECREF(delta);
    return answer;
}

#include "_stateful_region.h"

static int listcomp_dispatch(PyThreadState *thread, _PyInterpreterFrame *frame, int event,
                             PyObject *object, PyObject **result) {
    ListCompOwner *self = (ListCompOwner *)object;
    PyCodeObject *code = _PyFrame_GetCode(frame);
    if (!self->code_ref || PyWeakref_GET_OBJECT(self->code_ref) != (PyObject *)code)
        return Py_RP_DECLINE;
    if (thread->current_frame != frame || !listcomp_unobserved(thread, code))
        return Py_RP_DECLINE;

    if (event == Py_RP_START && self->n_loops == 1 && self->loops[0].entry)
        return state_start(thread, frame, self, self->loops, result);
    if (event != Py_RP_BACKEDGE) return Py_RP_DECLINE;
    Py_ssize_t cur_pc = (frame->instr_ptr - _PyCode_CODE(code)) * 2;
    ListCompLoopEntry *lp = NULL;
    for (int i = 0; i < self->n_loops; i++) {
        if (self->loops[i].header_pc == cur_pc || self->loops[i].exit_pc == cur_pc ||
            (self->loops[i].state && self->loops[i].alternate_pc == cur_pc)) { lp = &self->loops[i]; break; }
    }
    if (!lp || lp->retired) return Py_RP_DECLINE;

    _PyStackRef *base = _PyFrame_Stackbase(frame);
    int reduce = lp->acc_slot >= 0;
    if (frame->stackpointer - base < (reduce ? 1 : 2)) return Py_RP_DECLINE;
    PyObject *iter_obj = PyStackRef_AsPyObjectBorrow(frame->stackpointer[-1]);
    if (!iter_obj || Py_TYPE(iter_obj) != &PyRangeIter_Type) return Py_RP_DECLINE;
    PyObject *list_obj = NULL;
    if (reduce) {
        /* Avoid consuming externally owned iterators or replacing objects
           whose finalizers could run during a speculative commit. */
        if (Py_REFCNT(iter_obj) != 1) return Py_RP_DECLINE;
        _PyStackRef ix = frame->localsplus[lp->index_local];
        _PyStackRef acc = frame->localsplus[lp->acc_local];
        if (PyStackRef_IsNull(ix) || PyStackRef_IsNull(acc) ||
            !PyLong_CheckExact(PyStackRef_AsPyObjectBorrow(ix)) ||
            !(lp->elem_is_f64 ? PyFloat_CheckExact(PyStackRef_AsPyObjectBorrow(acc))
                              : PyLong_CheckExact(PyStackRef_AsPyObjectBorrow(acc)))) return Py_RP_DECLINE;
    } else {
        list_obj = PyStackRef_AsPyObjectBorrow(frame->stackpointer[-2]);
        if (!list_obj || !PyList_CheckExact(list_obj) || Py_REFCNT(list_obj) != 1)
            return Py_RP_DECLINE;
    }

    _PyRangeIterObject *r = (_PyRangeIterObject *)iter_obj;
    long rem = r->len;
    if (rem < 16) return Py_RP_DECLINE;
    long cur = r->start;
    long step = r->step;

    int64_t slots[STENCIL_MAX_SLOTS + 4];
    memset(slots, 0, sizeof(slots));
    slots[ST_SLOT_OSR_ID] = -1;

    for (int i = 0; i < lp->n_extra; i++) {
        uint8_t py_slot = lp->extra[i].py_slot;
        _PyStackRef ref = frame->localsplus[py_slot];
        if (PyStackRef_IsNull(ref)) return Py_RP_DECLINE;
        PyObject *obj = PyStackRef_AsPyObjectBorrow(ref);
        uint8_t st = lp->extra[i].st_slot;
        if (lp->extra[i].kind == ST_ARG_I64) {
            if (!rc_st_unbox_i64(obj, slots + st)) return Py_RP_DECLINE;
        } else if (lp->extra[i].kind == ST_ARG_F64) {
            if (!PyFloat_CheckExact(obj)) return Py_RP_DECLINE;
            double dv = PyFloat_AS_DOUBLE(obj);
            memcpy(&slots[st], &dv, 8);
        } else {
            return Py_RP_DECLINE;
        }
    }

    int64_t *out_buf = reduce ? NULL : (int64_t *)PyMem_Malloc((size_t)rem * sizeof(int64_t));
    if (!reduce && !out_buf) return Py_RP_DECLINE;

    slots[0] = (int64_t)(uintptr_t)out_buf;
    slots[1] = (int64_t)rem;
    slots[2] = (int64_t)cur;
    slots[3] = (int64_t)step;
    slots[4] = 0;

    if (lp->state) return state_run(thread, frame, self, lp, r, slots);
    int64_t tag = 3;
    int closed = reduce && lp->polynomial && rem >= 256 && sizeof(long) == 4;
    if (closed) {
        slots[2] = cur + (int64_t)step * rem;
    } else if (reduce) {
        /* Keep live frame locals stable until commit. ST_POLL_BREAKER
           returns control to the interpreter on a pending GIL request. */
        tag = ((StencilTrampolineFn)lp->code_mem)(lp->entry_pc, slots, &thread->eval_breaker);
    } else {
        Py_BEGIN_ALLOW_THREADS
        tag = ((StencilTrampolineFn)lp->code_mem)(lp->entry_pc, slots, &thread->eval_breaker);
        Py_END_ALLOW_THREADS
    }

    if (tag != 3) {
        PyMem_Free(out_buf);
        if (tag == -1) lp->retired = 1;
        return Py_RP_DECLINE;
    }

    if (reduce) {
        /* No frame or iterator mutation until both boxes are available.
           Overflow and interruptions resume at the original backedge. */
        PyObject *acc;
        if (lp->elem_is_f64) {
            double result;
            memcpy(&result, slots + lp->acc_slot, sizeof(result));
            acc = PyFloat_FromDouble(result);
        } else {
            acc = closed ? range_sum(lp->coeff, slots[lp->acc_slot], cur, slots[2] - step, step, rem)
                         : PyLong_FromLongLong(slots[lp->acc_slot]);
        }
        PyObject *last = acc ? PyLong_FromLongLong(slots[2] - (int64_t)step) : NULL;
        if (!last) {
            Py_XDECREF(acc);
            PyErr_Clear();
            return Py_RP_DECLINE;
        }
        PyStackRef_CLOSE(frame->localsplus[lp->index_local]);
        frame->localsplus[lp->index_local] = PyStackRef_FromPyObjectSteal(last);
        PyStackRef_CLOSE(frame->localsplus[lp->acc_local]);
        frame->localsplus[lp->acc_local] = PyStackRef_FromPyObjectSteal(acc);
        r->len = 0;
        frame->instr_ptr = _PyCode_CODE(code) + (lp->exit_pc + 2) / 2;
        self->closed_forms += closed;
        self->hits++;
        g_rc_native_entries++;
        g_rc_native_completions++;
        return Py_RP_CONTINUE;
    }
    Py_ssize_t old_len = PyList_GET_SIZE(list_obj);
    Py_ssize_t new_len = old_len + (Py_ssize_t)rem;
    PyObject *new_list = PyList_New(new_len);
    if (!new_list) {
        PyErr_Clear();
        PyMem_Free(out_buf);
        return Py_RP_DECLINE;
    }
    for (Py_ssize_t j = 0; j < old_len; j++) {
        PyList_SET_ITEM(new_list, j, Py_NewRef(PyList_GET_ITEM(list_obj, j)));
    }
    if (lp->elem_is_f64) {
        const double *dbuf = (const double *)out_buf;
        for (Py_ssize_t k = 0; k < (Py_ssize_t)rem; k++) {
            PyObject *fv = PyFloat_FromDouble(dbuf[k]);
            if (!fv) { PyErr_Clear(); Py_DECREF(new_list); PyMem_Free(out_buf); return Py_RP_DECLINE; }
            PyList_SET_ITEM(new_list, old_len + k, fv);
        }
    } else {
        for (Py_ssize_t k = 0; k < (Py_ssize_t)rem; k++) {
            int64_t iv = out_buf[k];
            PyObject *lv = ((uint64_t)iv < 256ULL)
                ? Py_NewRef(rc_st_get_small_int(iv))
                : PyLong_FromLongLong((long long)iv);
            if (!lv) { PyErr_Clear(); Py_DECREF(new_list); PyMem_Free(out_buf); return Py_RP_DECLINE; }
            PyList_SET_ITEM(new_list, old_len + k, lv);
        }
    }
    PyMem_Free(out_buf);

    _PyStackRef old_ref = frame->stackpointer[-2];
    frame->stackpointer[-2] = PyStackRef_FromPyObjectSteal(new_list);
    PyStackRef_CLOSE(old_ref);
    r->start += r->step * r->len;
    r->len = 0;
    frame->instr_ptr = _PyCode_CODE(code) + (lp->exit_pc + 2) / 2;
    self->hits++;
    g_rc_native_entries++;
    g_rc_native_completions++;
    return Py_RP_CONTINUE;
}

static PyObject *install_listcomp_loops(PyObject *module, PyObject *args) {
    (void)module;
    if (PyType_Ready(&ListCompOwner_Type) < 0)
        return NULL;
    PyObject *fn, *loops_obj;
    if (!PyArg_ParseTuple(args, "OO", &fn, &loops_obj))
        return NULL;
    PyCodeObject *code = NULL;
    if (PyFunction_Check(fn)) code = (PyCodeObject *)PyFunction_GET_CODE(fn);
    else if (PyCode_Check(fn)) code = (PyCodeObject *)fn;
    else { PyErr_SetString(PyExc_TypeError, "expected function or code"); return NULL; }

    PyObject *seq = PySequence_Fast(loops_obj, "loops must be a sequence");
    if (!seq) return NULL;
    Py_ssize_t n_loops = PySequence_Fast_GET_SIZE(seq);
    if (n_loops <= 0 || n_loops > STENCIL_MAX_LC_LOOPS) {
        Py_DECREF(seq);
        PyErr_SetString(PyExc_ValueError, "invalid loop count");
        return NULL;
    }
    ListCompOwner *self = PyObject_New(ListCompOwner, &ListCompOwner_Type);
    if (!self) { Py_DECREF(seq); return NULL; }
    self->code_ref = PyWeakref_NewRef((PyObject *)code, NULL);
    self->n_loops = 0;
    self->steps = 0;
    self->hits = 0;
    self->closed_forms = self->whole_hits = 0;
    memset(&self->fusion, 0, sizeof(self->fusion));
    for (Py_ssize_t i = 0; i < n_loops; i++) {
        Py_ssize_t hdr_pc, exit_pc;
        int is_f64, n_slots;
        PyObject *extra_obj, *instrs_obj;
        int index_local = -1, acc_local = -1, acc_slot = -1;
        PyObject *poly = NULL, *state = NULL, *entry = NULL;
        if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(seq, i), "nniiOO|iiiOOO",
                              &hdr_pc, &exit_pc, &is_f64, &n_slots, &extra_obj, &instrs_obj,
                              &index_local, &acc_local, &acc_slot, &poly, &state, &entry)) {
            Py_DECREF(self); Py_DECREF(seq); return NULL;
        }
        if (poly == Py_None) poly = NULL;
        if (state && (poly || acc_slot < 0 || !PyTuple_CheckExact(state) || PyTuple_GET_SIZE(state) != 8 ||
                      !PyLong_CheckExact(PyTuple_GET_ITEM(state, 0)))) {
            PyErr_SetString(PyExc_ValueError, "invalid stateful loop");
            Py_DECREF(self); Py_DECREF(seq); return NULL;
        }
        if ((index_local != -1 || acc_local != -1 || acc_slot != -1) &&
            (index_local < 0 || index_local >= code->co_nlocals ||
             acc_local < 0 || acc_local >= code->co_nlocals || acc_local == index_local ||
             acc_slot < 5 || acc_slot >= n_slots || (is_f64 && poly))) {
            PyErr_SetString(PyExc_ValueError, "invalid reduction slots");
            Py_DECREF(self); Py_DECREF(seq); return NULL;
        }
        ListCompLoopEntry *lp = &self->loops[self->n_loops];
        memset(lp, 0, sizeof(*lp));
        lp->header_pc = hdr_pc;
        lp->exit_pc = exit_pc;
        lp->elem_is_f64 = (uint8_t)(is_f64 ? 1 : 0);
        lp->index_local = index_local;
        lp->acc_local = acc_local;
        lp->acc_slot = acc_slot;
        if (poly) {
            if (!PyArg_ParseTuple(poly, "iii", &lp->coeff[0], &lp->coeff[1], &lp->coeff[2])) {
                Py_DECREF(self); Py_DECREF(seq); return NULL;
            }
            lp->polynomial = 1;
        }
        PyObject *eseq = PySequence_Fast(extra_obj, "extra must be a sequence");
        if (!eseq) { Py_DECREF(self); Py_DECREF(seq); return NULL; }
        Py_ssize_t ne = PySequence_Fast_GET_SIZE(eseq);
        if (ne > STENCIL_MAX_ARGS) { Py_DECREF(eseq); Py_DECREF(self); Py_DECREF(seq); return NULL; }
        for (Py_ssize_t j = 0; j < ne; j++) {
            int ps, kd, ss;
            if (!PyArg_ParseTuple(PySequence_Fast_GET_ITEM(eseq, j), "iii", &ps, &kd, &ss)) {
                Py_DECREF(eseq); Py_DECREF(self); Py_DECREF(seq); return NULL;
            }
            if (ps < 0 || ps >= code->co_nlocals || ps > 255 || ss < 5 || ss >= n_slots ||
                (kd != ST_ARG_I64 && kd != ST_ARG_F64)) {
                PyErr_SetString(PyExc_ValueError, "invalid region input");
                Py_DECREF(eseq); Py_DECREF(self); Py_DECREF(seq); return NULL;
            }
            lp->extra[j].py_slot = (uint8_t)ps;
            lp->extra[j].kind = (uint8_t)kd;
            lp->extra[j].st_slot = (uint8_t)ss;
        }
        if (acc_slot >= 0) {
            int found = 0;
            for (int j = 0; j < ne; ++j)
                if (lp->extra[j].st_slot == acc_slot && lp->extra[j].py_slot == acc_local &&
                    lp->extra[j].kind == (is_f64 ? ST_ARG_F64 : ST_ARG_I64)) found++;
            if (found != 1) {
                Py_DECREF(eseq); Py_DECREF(self); Py_DECREF(seq);
                PyErr_SetString(PyExc_ValueError, "invalid reduction input");
                return NULL;
            }
        }
        lp->n_extra = (int)ne;
        Py_DECREF(eseq);
        if (n_slots < 5 || n_slots > STENCIL_MAX_SLOTS) {
            PyErr_SetString(PyExc_ValueError, "invalid region slot count");
            Py_DECREF(self); Py_DECREF(seq); return NULL;
        }
        lp->code_mem = rc_st_stitch(instrs_obj, n_slots, 1, &self->fusion, &lp->code_size,
                                    NULL, NULL, 0, 1, &lp->page_plan);
        if (!lp->code_mem) { Py_DECREF(self); Py_DECREF(seq); return NULL; }
        lp->entry_pc = lp->code_mem + RC_ST_ENTRY;
        self->n_loops++;
        if (state) {
            lp->alternate_pc = PyLong_AsSsize_t(PyTuple_GET_ITEM(state, 0));
            if (PyErr_Occurred()) { Py_DECREF(self); Py_DECREF(seq); return NULL; }
            lp->state = Py_NewRef(state);
            lp->entry = Py_XNewRef(entry);
        }
    }
    Py_DECREF(seq);

    int events = Py_RP_BACKEDGE;
    if (n_loops == 1 && self->loops[0].entry) events |= Py_RP_START;
    PyObject *handle = PyUnstable_RPCode_SetNative(code, listcomp_dispatch, (PyObject *)self, events);
    Py_DECREF(self);
    return handle;
}

