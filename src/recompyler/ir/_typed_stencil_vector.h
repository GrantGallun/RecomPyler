/* Shared Windows x64 packed-double emitter. The caller validates and
   binds a schedule. No Python runtime is needed to emit or execute it. */
#pragma once
#include <limits.h>
#define RC_VEC_REGS 6
#define RC_VEC_OPS 32
#define RC_VEC_SLOTS 64
#define RC_VEC_OUTPUTS 8
/* Sign mask and reciprocal numerator, outside the caller's index space. */
#define RC_VEC_FIRST_OUT (RC_VEC_SLOTS + 2)
#define RC_VEC_PTRS (RC_VEC_FIRST_OUT + RC_VEC_OUTPUTS)
typedef void (*RcVecKernel)(const double *const *, size_t, unsigned, double *);

typedef struct {
    unsigned char opcode, left, right, dest, mode;
} RcVecOp;

typedef struct {
    RcVecOp ops[RC_VEC_OPS];
    unsigned inputs, outputs, slots, count, steps, workers, exception_mask;
    const double *data[RC_VEC_PTRS];
    double scalar[RC_VEC_FIRST_OUT];
    unsigned char broadcast[RC_VEC_FIRST_OUT];
    unsigned extra, prefix, stream;
    size_t size;
    RcVecKernel kernel;
    volatile LONG next, failed;
} RcVecJob;

/* RCX is the pointer table, RDX the element offset, R8D the iteration
   count and R9 the worker's private vector storage. */
static unsigned char *rc_vec_memory(unsigned char *p, unsigned slot, unsigned reg,
                                    int store, int scalar) {
    uint32_t offset = (slot + (store ? RC_VEC_FIRST_OUT : 0)) * 8;
    *p++ = 0x48; *p++ = 0x8b; *p++ = 0x81; /* mov rax,[rcx+disp32] */
    memcpy(p, &offset, sizeof(offset));
    p += 4;
    if (scalar) {
        *p++ = 0xc4; *p++ = 0xe2; *p++ = 0x7d; *p++ = 0x19;
        *p++ = (unsigned char)(reg << 3);  /* vbroadcastsd ymm,[rax] */
    } else {
        *p++ = 0xc5; *p++ = 0xfd; *p++ = store ? 0x11 : 0x10;
        *p++ = (unsigned char)(4 | (reg << 3)); *p++ = 0xd0; /* vmovupd [rax+rdx*8] */
    }
    return p;
}

/* vmovupd ymm,[r9+disp32] or its store counterpart. Only validated writable
   slots have backing memory. Invariant inputs can always be loaded again. */
static unsigned char *rc_vec_private(unsigned char *p, unsigned slot, unsigned reg, int store) {
    uint32_t offset = slot * 32;
    *p++ = 0xc4; *p++ = 0xc1; *p++ = 0x7d; *p++ = store ? 0x11 : 0x10;
    *p++ = (unsigned char)(0x81 | (reg << 3));
    memcpy(p, &offset, sizeof(offset));
    return p + 4;
}

typedef struct {
    int pinned[RC_VEC_FIRST_OUT];
    int resident[RC_VEC_REGS];
    int dirty[RC_VEC_REGS];
    unsigned fixed;
    unsigned char *p;
} RcVecAllocation;

static void rc_vec_allocate(RcVecAllocation *a, const RcVecJob *job) {
    unsigned n = job->slots + job->extra;
    memset(a->pinned, -1, sizeof(a->pinned));
    memset(a->resident, -1, sizeof(a->resident));
    if (n <= RC_VEC_REGS) {
        a->fixed = n;
        for (unsigned i = 0; i < n; ++i) a->pinned[i] = (int)i;
        return;
    }
    /* Keep the busiest values across the backedge. Favor outputs because
       they also need a final store. Reserve two registers for any input pair. */
    unsigned score[RC_VEC_FIRST_OUT] = {0};
    for (unsigned i = 0; i < job->outputs; ++i) score[i] = 2;
    for (unsigned i = 0; i < job->count; ++i) {
        const RcVecOp *op = &job->ops[i];
        ++score[op->left];
        if (op->left != op->right) ++score[op->right];
        ++score[op->dest];
    }
    a->fixed = RC_VEC_REGS - 2;
    for (unsigned r = 0; r < a->fixed; ++r) {
        unsigned best = n;
        for (unsigned s = 0; s < n; ++s) {
            if (a->pinned[s] < 0 && (best == n || score[s] > score[best])) best = s;
        }
        a->pinned[best] = (int)r;
    }
}

/* The next use of a named output after the body is its final store. A
   redefinition before any read kills the current value, including a spill. */
static unsigned rc_vec_next_read(const RcVecJob *job, unsigned slot, unsigned from) {
    for (unsigned i = from; i < job->count; ++i) {
        const RcVecOp *v = &job->ops[i];
        if (v->left == slot || v->right == slot) return i;
        if (v->dest == slot) return UINT_MAX;
    }
    return slot < job->outputs ? job->count : UINT_MAX;
}

static unsigned rc_vec_reg(RcVecAllocation *a, const RcVecJob *job, unsigned slot,
                           unsigned pc, unsigned avoid, int write) {
    if (a->pinned[slot] >= 0) return (unsigned)a->pinned[slot];
    unsigned choice = RC_VEC_REGS, farthest = 0;
    for (unsigned r = a->fixed; r < RC_VEC_REGS; ++r) {
        if (a->resident[r] == (int)slot) {
            if (write) a->dirty[r] = 1;
            return r;
        }
        if (r == avoid) continue;
        unsigned next = a->resident[r] < 0 ? UINT_MAX :
            rc_vec_next_read(job, (unsigned)a->resident[r], pc + write);
        if (choice == RC_VEC_REGS || next > farthest) {
            choice = r;
            farthest = next;
        }
    }
    if (a->dirty[choice] && farthest != UINT_MAX) {
        a->p = rc_vec_private(a->p, a->resident[choice], choice, 1);
    }
    a->resident[choice] = (int)slot;
    a->dirty[choice] = write;
    if (!write) {
        if (slot >= job->outputs && job->data[slot]) {
            a->p = rc_vec_memory(a->p, slot, choice, 0, job->broadcast[slot]);
        } else {
            a->p = rc_vec_private(a->p, slot, choice, 0);
        }
    }
    return choice;
}

/* Validate the proposed loop boundary after lowering, including implicit
   sign and reciprocal constants. Each prefix source must be immutable or
   already defined by the prefix. Body writes cannot kill pinned values. */
static int rc_vec_prefix_ok(const RcVecJob *job) {
    if (!job->prefix) return 1;
    if (job->prefix >= job->count || job->slots + job->extra > RC_VEC_REGS) return 0;
    unsigned written = 0, initialized = 0;
    for (unsigned i = 0; i < job->count; ++i)
        written |= 1u << job->ops[i].dest;
    for (unsigned i = 0; i < job->prefix; ++i) {
        const RcVecOp *op = &job->ops[i];
        unsigned reads = (1u << op->left) | (1u << op->right);
        if (reads & written & ~initialized) return 0;
        initialized |= 1u << op->dest;
    }
    for (unsigned i = job->prefix; i < job->count; ++i)
        if (initialized & (1u << job->ops[i].dest)) return 0;
    return 1;
}

static unsigned char *rc_vec_repeat(unsigned char *p, const unsigned char *body) {
    *p++ = 0x41; *p++ = 0xff; *p++ = 0xc8; /* dec r8d */
    *p++ = 0x0f; *p++ = 0x85;             /* jnz body */
    int32_t distance = (int32_t)(body - (p + 4));
    memcpy(p, &distance, sizeof(distance));
    p += 4;
    return p;
}

static RcVecKernel rc_vec_compile(const RcVecJob *job) {
    if (!rc_vec_prefix_ok(job)) return NULL;
    /* Each source may need a spill (9 bytes) plus a reload (12), and a
       destination at most one spill. Include the prologue and final stores. */
    const size_t capacity = RC_VEC_REGS * 12 + RC_VEC_OUTPUTS * 2 * 21 +
                            RC_VEC_OPS * (2 * 21 + 9 + 6) + RC_VEC_REGS * 9 + 17;
    unsigned char *code = VirtualAlloc(NULL, capacity, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!code) return NULL;
    RcVecAllocation alloc = {0};
    rc_vec_allocate(&alloc, job);
    alloc.p = code;
    for (unsigned i = 0; i < job->slots + job->extra; ++i) {
        if (!job->data[i]) continue;
        if (alloc.pinned[i] >= 0) {
            alloc.p = rc_vec_memory(alloc.p, i, alloc.pinned[i], 0, job->broadcast[i]);
        } else if (i < job->outputs) {
            alloc.p = rc_vec_memory(alloc.p, i, alloc.fixed, 0, 0);
            alloc.p = rc_vec_private(alloc.p, i, alloc.fixed, 1);
        }
    }
    unsigned char *body = alloc.p;
    for (unsigned i = 0; i < job->count; ++i) {
        if (i == job->prefix) body = alloc.p;
        const RcVecOp *op = &job->ops[i];
        unsigned left = rc_vec_reg(&alloc, job, op->left, i, RC_VEC_REGS, 0);
        unsigned right = rc_vec_reg(&alloc, job, op->right, i, left, 0);
        /* AVX reads both operands before writing the result. The destination
           can therefore reuse either input register after its last read. */
        unsigned dest = rc_vec_reg(&alloc, job, op->dest, i, RC_VEC_REGS, 1);
        unsigned char operands = (unsigned char)(0xc0 | (dest << 3) | right);
        if (op->opcode == 0x09) {
            /* VROUNDPD, explicit direction with precision exceptions masked. */
            *alloc.p++ = 0xc4;
            *alloc.p++ = 0xe3;
            *alloc.p++ = 0x7d;
            *alloc.p++ = op->opcode;
            *alloc.p++ = operands;
            *alloc.p++ = (unsigned char)(8 | op->mode);
            continue;
        }
        /* VEX.256.66.0F packed double arithmetic. Keep each rounding point. */
        if (op->opcode == 0x51) left = 0; /* VSQRTPD has no first source. */
        *alloc.p++ = 0xc5;
        *alloc.p++ = (unsigned char)(0xfd ^ (left << 3));
        *alloc.p++ = op->opcode;
        *alloc.p++ = operands;
    }
    unsigned char *p = alloc.p;
    for (unsigned r = alloc.fixed; r < RC_VEC_REGS; ++r) {
        if (alloc.dirty[r] && (unsigned)alloc.resident[r] < job->outputs)
            p = rc_vec_private(p, alloc.resident[r], r, 1);
    }
    if (!job->stream) p = rc_vec_repeat(p, body);
    for (unsigned i = 0; i < job->outputs; ++i) {
        int reg = alloc.pinned[i];
        if (reg < 0) {
            reg = (int)alloc.fixed;
            p = rc_vec_private(p, i, reg, 0);
        }
        p = rc_vec_memory(p, i, reg, 1, 0);
    }
    if (job->stream) {
        /* Independent groups reload inputs and store outputs on every
           trip. Hosted iterative jobs instead repeat just the arithmetic. */
        *p++ = 0x48; *p++ = 0x83; *p++ = 0xc2; *p++ = 4; /* add rdx,4 */
        p = rc_vec_repeat(p, code);
    }
    *p++ = 0xc5; *p++ = 0xf8; *p++ = 0x77; *p++ = 0xc3; /* vzeroupper, ret */
    DWORD previous;
    if (!VirtualProtect(code, capacity, PAGE_EXECUTE_READ, &previous) ||
        !FlushInstructionCache(GetCurrentProcess(), code, (SIZE_T)(p - code))) {
        VirtualFree(code, 0, MEM_RELEASE);
        return NULL;
    }
    return (RcVecKernel)code;
}
