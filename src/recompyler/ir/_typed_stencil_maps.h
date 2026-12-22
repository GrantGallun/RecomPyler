/* Numeric map and set operations shared by hosted and interpreter-free
   frames. A slot holds a checked one-based handle into the owning frame.
   Dense keys preserve dictionary insertion order across rehashes. */
#pragma once

enum {
    ST_HELPER_VDICT_NEW            = 64,
    ST_HELPER_VSET_NEW             = 65,
    ST_HELPER_VSET_ADD             = 66,
    ST_HELPER_VDICT_HAS            = 67,
    ST_HELPER_VDICT_LEN            = 68,
    ST_HELPER_VDICT_GET            = 69,
    ST_HELPER_VDICT_SET            = 70,
    ST_HELPER_VDICT_GETITEM        = 71,
    ST_HELPER_VDICT_INC_I64        = 72,
    ST_HELPER_VDICT_INC_F64        = 73,
    ST_HELPER_VDICT_ITER_INIT      = 74,
    ST_HELPER_VDICT_NEXT_KEY       = 75,
    ST_HELPER_VDICT_NEXT_VAL       = 76,
    ST_HELPER_VDICT_NEXT_ITEM      = 77,
};

/* The descriptor checks each explicit operand. Iterator helpers also
   access three slots after their base. Both loaders check that span. */
static int rc_st_map_span_ok(uint64_t id, int a, int d, int last) {
    if (id == ST_HELPER_VDICT_ITER_INIT) return d <= last - 24;
    if (id >= ST_HELPER_VDICT_NEXT_KEY && id <= ST_HELPER_VDICT_NEXT_ITEM) return a <= last - 24;
    return 1;
}

#define STENCIL_MAX_VDICTS     4
#define ST_VDICT_INLINE_CAP    16

typedef struct {
    int64_t *keys;
    int64_t *vals;
    int32_t *index;
    int32_t cap;
    int32_t used;
    uint8_t owner_slot;
    uint8_t is_set;
    uint8_t on_heap;
    int64_t inline_keys[ST_VDICT_INLINE_CAP];
    int64_t inline_vals[ST_VDICT_INLINE_CAP];
    int32_t inline_index[ST_VDICT_INLINE_CAP];
} StencilVDict;

typedef struct {
    int n_vdicts;
    int reuse;
    StencilVDict vdicts[STENCIL_MAX_VDICTS];
} RcMapStorage;

static inline StencilVDict *rc_st_map_at(int64_t *slots, int64_t offset) {
    RcMapStorage *ctx = (RcMapStorage *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    int64_t id = slots[offset >> 3];
    if (!ctx || id <= 0 || id > ctx->n_vdicts) return NULL;
    return &ctx->vdicts[id - 1];
}

static void rc_st_vdict_release_all(RcMapStorage *ctx) {
    for (int i = 0; i < ctx->n_vdicts; i++) {
        if (ctx->vdicts[i].on_heap && ctx->vdicts[i].keys) {
            RC_MAP_FREE(ctx->vdicts[i].keys);
            ctx->vdicts[i].keys = NULL;
            ctx->vdicts[i].on_heap = 0;
        }
    }
    ctx->n_vdicts = 0;
}

static inline uint32_t rc_st_vdict_hash(int64_t k) {
    return (uint32_t)(((uint64_t)k * 11400714819323198485ULL) >> 32);
}

static int rc_st_vdict_grow(StencilVDict *vd) {
    int32_t new_cap = vd->cap * 2;
    if (new_cap <= 0 || new_cap > (1 << 24)) return 0;
    size_t keys_sz = (size_t)new_cap * sizeof(int64_t);
    size_t vals_sz = vd->is_set ? 0 : keys_sz;
    size_t idx_sz  = (size_t)new_cap * sizeof(int32_t);
    uint8_t *blk = (uint8_t *)RC_MAP_ALLOC(keys_sz + vals_sz + idx_sz);
    if (!blk) return 0;
    int64_t *nk = (int64_t *)blk;
    int64_t *nv = vd->is_set ? NULL : (int64_t *)(blk + keys_sz);
    int32_t *ni = (int32_t *)(blk + keys_sz + vals_sz);
    memcpy(nk, vd->keys, (size_t)vd->used * sizeof(int64_t));
    if (!vd->is_set) memcpy(nv, vd->vals, (size_t)vd->used * sizeof(int64_t));
    memset(ni, 0xFF, idx_sz);
    uint32_t mask = (uint32_t)(new_cap - 1);
    for (int32_t i = 0; i < vd->used; i++) {
        uint32_t h = rc_st_vdict_hash(nk[i]) & mask;
        while (ni[h] >= 0) h = (h + 1) & mask;
        ni[h] = i;
    }
    if (vd->on_heap && vd->keys) RC_MAP_FREE(vd->keys);
    vd->keys = nk;
    vd->vals = nv;
    vd->index = ni;
    vd->cap = new_cap;
    vd->on_heap = 1;
    return 1;
}

static inline int32_t rc_st_vdict_find(const StencilVDict *vd, int64_t key, uint32_t *out_slot) {
    uint32_t mask = (uint32_t)(vd->cap - 1);
    uint32_t h = rc_st_vdict_hash(key) & mask;
    const int32_t *index = vd->index;
    const int64_t *keys = vd->keys;
    for (;;) {
        int32_t idx = index[h];
        if (idx < 0) {
            if (out_slot) *out_slot = h;
            return -1;
        }
        if (keys[idx] == key) {
            if (out_slot) *out_slot = h;
            return idx;
        }
        h = (h + 1) & mask;
    }
}

static int64_t rc_st_vdict_new_impl(int64_t *slots, int64_t off_d, uint8_t is_set) {
    RcMapStorage *ctx = (RcMapStorage *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    if (!ctx) return -1;
    /* Only the closed launcher proves that the previous lifetime at this
       allocation site cannot be observed through a surviving alias. */
    if (ctx->reuse) {
        for (int i = 0; i < ctx->n_vdicts; i++) {
            StencilVDict *prev = &ctx->vdicts[i];
            if (prev->owner_slot != (off_d >> 3)) continue;
            if (prev->is_set != is_set) return -1;
            prev->used = 0;
            memset(prev->index, 0xFF, (size_t)prev->cap * sizeof(int32_t));
            slots[off_d >> 3] = i + 1;
            return 0;
        }
    }
    if (ctx->n_vdicts >= STENCIL_MAX_VDICTS) return -1;
    StencilVDict *vd = &ctx->vdicts[ctx->n_vdicts++];
    vd->owner_slot = (uint8_t)(off_d >> 3);
    vd->keys = vd->inline_keys;
    vd->vals = is_set ? NULL : vd->inline_vals;
    vd->index = vd->inline_index;
    vd->cap = ST_VDICT_INLINE_CAP;
    vd->used = 0;
    vd->is_set = is_set;
    vd->on_heap = 0;
    memset(vd->inline_index, 0xFF, sizeof(vd->inline_index));
    slots[off_d >> 3] = ctx->n_vdicts;
    return 0;
}

static int64_t rc_st_vdict_new(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_a; (void)off_b;
    return rc_st_vdict_new_impl(slots, off_d, 0);
}

static int64_t rc_st_vset_new(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_a; (void)off_b;
    return rc_st_vdict_new_impl(slots, off_d, 1);
}

static int64_t rc_st_vset_add(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_d;
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || !vd->is_set) return -1;
    int64_t k = slots[off_b >> 3];
    uint32_t slot;
    if (rc_st_vdict_find(vd, k, &slot) >= 0) return 0;
    if ((vd->used + 1) * 3 > vd->cap * 2) {
        if (!rc_st_vdict_grow(vd)) return -1;
        rc_st_vdict_find(vd, k, &slot);
    }
    int32_t idx = vd->used++;
    vd->keys[idx] = k;
    vd->index[slot] = idx;
    return 0;
}

static int64_t rc_st_vdict_has(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd) return -1;
    int64_t k = slots[off_b >> 3];
    slots[off_d >> 3] = (rc_st_vdict_find(vd, k, NULL) >= 0) ? 1 : 0;
    return 0;
}

static int64_t rc_st_vdict_len(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd) return -1;
    slots[off_d >> 3] = (int64_t)vd->used;
    return 0;
}

static int64_t rc_st_vdict_get(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || vd->is_set) return -1;
    int64_t k = slots[off_b >> 3];
    int32_t idx = rc_st_vdict_find(vd, k, NULL);
    if (idx >= 0) slots[off_d >> 3] = vd->vals[idx];
    return 0;
}

static int64_t rc_st_vdict_set(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || vd->is_set) return -1;
    int64_t k = slots[off_b >> 3];
    int64_t v = slots[off_d >> 3];
    uint32_t slot;
    int32_t idx = rc_st_vdict_find(vd, k, &slot);
    if (idx >= 0) {
        vd->vals[idx] = v;
        return 0;
    }
    if ((vd->used + 1) * 3 > vd->cap * 2) {
        if (!rc_st_vdict_grow(vd)) return -1;
        rc_st_vdict_find(vd, k, &slot);
    }
    idx = vd->used++;
    vd->keys[idx] = k;
    vd->vals[idx] = v;
    vd->index[slot] = idx;
    return 0;
}

static int64_t rc_st_vdict_getitem(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || vd->is_set) return -1;
    int64_t k = slots[off_b >> 3];
    int32_t idx = rc_st_vdict_find(vd, k, NULL);
    if (idx < 0) return -1; /* KeyError bailout */
    slots[off_d >> 3] = vd->vals[idx];
    return 0;
}

static int64_t rc_st_vdict_inc_i64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || vd->is_set) return -1;
    int64_t k = slots[off_b >> 3];
    int64_t delta = slots[off_d >> 3];
    uint32_t slot;
    int32_t idx = rc_st_vdict_find(vd, k, &slot);
    if (idx >= 0) {
        int64_t cv = vd->vals[idx];
        if ((delta > 0 && cv > INT64_MAX - delta) || (delta < 0 && cv < INT64_MIN - delta))
            return -1;
        vd->vals[idx] = cv + delta;
        return 0;
    }
    if ((vd->used + 1) * 3 > vd->cap * 2) {
        if (!rc_st_vdict_grow(vd)) return -1;
        rc_st_vdict_find(vd, k, &slot);
    }
    idx = vd->used++;
    vd->keys[idx] = k;
    vd->vals[idx] = delta;
    vd->index[slot] = idx;
    return 0;
}

static int64_t rc_st_vdict_inc_f64(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || vd->is_set) return -1;
    int64_t k = slots[off_b >> 3];
    double delta;
    memcpy(&delta, &slots[off_d >> 3], 8);
    uint32_t slot;
    int32_t idx = rc_st_vdict_find(vd, k, &slot);
    if (idx >= 0) {
        double cv;
        memcpy(&cv, &vd->vals[idx], 8);
        cv += delta;
        memcpy(&vd->vals[idx], &cv, 8);
        return 0;
    }
    if ((vd->used + 1) * 3 > vd->cap * 2) {
        if (!rc_st_vdict_grow(vd)) return -1;
        rc_st_vdict_find(vd, k, &slot);
    }
    idx = vd->used++;
    vd->keys[idx] = k;
    /* The fused operation includes the positive zero default on miss. */
    delta = 0.0 + delta;
    memcpy(&vd->vals[idx], &delta, 8);
    vd->index[slot] = idx;
    return 0;
}

/* Set algebra only walks keys. Value and item readers below still
   require a dictionary because sets have no value array. */
static int64_t rc_st_vdict_iter_init(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd) return -1;
    int st = (int)(off_d >> 3);
    slots[st]     = slots[off_a >> 3];
    slots[st + 1] = 0;
    slots[st + 2] = (int64_t)vd->used;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_vdict_next_key(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int st = (int)(off_a >> 3);
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd) return -1;
    if ((int64_t)vd->used != slots[st + 2]) return -1;
    int64_t pos = slots[st + 1];
    if (pos < 0) return -1;
    if (pos >= vd->used) { slots[st + 3] = 1; return 0; }
    slots[off_d >> 3] = vd->keys[pos];
    slots[st + 1] = pos + 1;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_vdict_next_val(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    (void)off_b;
    int st = (int)(off_a >> 3);
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || vd->is_set) return -1;
    if ((int64_t)vd->used != slots[st + 2]) return -1;
    int64_t pos = slots[st + 1];
    if (pos < 0) return -1;
    if (pos >= vd->used) { slots[st + 3] = 1; return 0; }
    slots[off_d >> 3] = vd->vals[pos];
    slots[st + 1] = pos + 1;
    slots[st + 3] = 0;
    return 0;
}

static int64_t rc_st_vdict_next_item(int64_t *slots, int64_t off_a, int64_t off_b, int64_t off_d) {
    int st = (int)(off_a >> 3);
    StencilVDict *vd = rc_st_map_at(slots, off_a);
    if (!vd || vd->is_set) return -1;
    if ((int64_t)vd->used != slots[st + 2]) return -1;
    int64_t pos = slots[st + 1];
    if (pos < 0) return -1;
    if (pos >= vd->used) { slots[st + 3] = 1; return 0; }
    slots[off_d >> 3] = vd->keys[pos];
    slots[off_b >> 3] = vd->vals[pos];
    slots[st + 1] = pos + 1;
    slots[st + 3] = 0;
    return 0;
}

#define RC_MAP_HELPERS \
    rc_st_vdict_new, \
    rc_st_vset_new, \
    rc_st_vset_add, \
    rc_st_vdict_has, \
    rc_st_vdict_len, \
    rc_st_vdict_get, \
    rc_st_vdict_set, \
    rc_st_vdict_getitem, \
    rc_st_vdict_inc_i64, \
    rc_st_vdict_inc_f64, \
    rc_st_vdict_iter_init, \
    rc_st_vdict_next_key, \
    rc_st_vdict_next_val, \
    rc_st_vdict_next_item
