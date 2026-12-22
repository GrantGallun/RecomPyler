/* Recover independent, unit-stride maps from the already decoded slot IR.
   This pass creates no new on-disk opcodes. A private preheader helper
   advances the cursor only after every column has passed its guard. */
#pragma once
#include "_typed_stencil_vector.h"

struct RcNativeLoop {
    RcVecJob job;
    int cursor, stop;
    int source[RC_VEC_SLOTS]; /* +(column+1), -(uniform+1), or 0 for an operation */
    int output[RC_VEC_OUTPUTS];
    int attempted, fold, accumulator;
};

enum { RC_V_UNKNOWN = -1, RC_V_INDEX = -2, RC_V_SIGN = -STENCIL_MAX_SLOTS - 1 };

typedef struct {
    int value[STENCIL_MAX_SLOTS], column[STENCIL_MAX_SLOTS];
    uint8_t written[STENCIL_MAX_SLOTS], stored[STENCIL_MAX_SLOTS];
} RcLoopFacts;

static int rc_native_node(RcNativeLoop *loop, int source) {
    RcVecJob *job = &loop->job;
    if (job->slots == RC_VEC_SLOTS) return RC_V_UNKNOWN;
    int id = (int)job->slots++;
    loop->source[id] = source;
    job->broadcast[id] = source < 0;
    return id;
}

static int rc_native_read(RcNativeLoop *loop, RcLoopFacts *facts, int slot) {
    if (facts->value[slot] == RC_V_UNKNOWN && !facts->written[slot])
        facts->value[slot] = rc_native_node(loop, -1 - slot);
    /* An undefined value written by this body is a loop-carried dependency. */
    return facts->value[slot];
}

static int rc_native_lower(RcNativeLoop *loop, const RcStInst *header, const RcStInst *back, const uint8_t *owned) {
    RcVecJob *job = &loop->job;
    int seq = header->st_id == ST_SEQ_NEXT;
    int cursor = loop->cursor = (seq ? header->off_b : header->off_a) / 8;
    int stop = loop->stop = seq ? header->off_a / 8 + 1 : header->off_b / 8;
    int index = header->off_d / 8;
    if (cursor == stop || cursor == index || index == stop ||
        rc_list_slot(owned, cursor * 8) || rc_list_slot(owned, header->off_d)) return 0;

    RcLoopFacts facts = {0};
    memset(facts.value, -1, sizeof(facts.value));
    memset(facts.column, -1, sizeof(facts.column));
    facts.value[index] = RC_V_INDEX;
    facts.written[cursor] = 1;
    const RcStInst *end = header + 1;
    int sign = -1;
    for (; end < back; ++end) {
        int op = end->st_id;
        if (op == ST_JMP && end->target == back->target + (end - header) + 1) continue;
        if (op == ST_POLL_BREAKER) continue;  /* launcher poll mask is zero */
        if (op == ST_ARR_STORE) {
            int base = end->off_a / 8;
            if (!facts.stored[base]) {
                if (job->outputs == RC_VEC_OUTPUTS) return 0;
                loop->output[job->outputs++] = base;
                facts.stored[base] = 1;
            }
            continue;
        }
        if (op != ST_MOV && op != ST_ARR_LOAD && op != ST_FADD &&
            op != ST_FSUB && op != ST_FMUL && op != ST_FNEG && op != ST_FABS) return 0;
        int dest = end->off_d / 8;
        if (dest == cursor || dest == stop || dest == index || rc_list_slot(owned, end->off_d))
            return 0;
        facts.written[dest] = 1;
    }
    /* Isolate an ordered scalar update at the very end of a read-only
       loop. The accumulator must be unseen in the vector expression.
       Keep the final two destinations marked written so a dependency
       through either temporary cannot be mistaken for a uniform input. */
    int term = -1;
    if (!job->outputs) {
        while (end > header + 1 && (end[-1].st_id == ST_POLL_BREAKER ||
                                    end[-1].st_id == ST_JMP)) --end;
        if (end - header < 4 || end[-1].st_id != ST_MOV ||
            (end[-2].st_id != ST_FADD && end[-2].st_id != ST_FSUB) ||
            end[-2].off_d != end[-1].off_a || end[-2].off_a != end[-1].off_d)
            return 0;
        end -= 2;
        loop->fold = end->st_id;
        loop->accumulator = end->off_a / 8;
        term = end->off_b / 8;
        job->outputs = 1;
    }
    /* Each definition receives its own node, including loads of the old
       column before a store. Subsequent reads see the newest version. */
    job->slots = job->outputs;
    if (seq) {
        /* A sequence header yields the element, never its integer index. */
        if (!loop->fold) return 0;
        facts.value[index] = rc_native_node(loop, stop);
    }
    for (const RcStInst *p = header + 1; p < end; ++p) {
        int a = p->off_a / 8, b = p->off_b / 8, d = p->off_d / 8;
        if (p->st_id == ST_POLL_BREAKER || p->st_id == ST_JMP) continue;
        if (p->st_id == ST_MOV) {
            int value = rc_native_read(loop, &facts, a);
            if (value == RC_V_UNKNOWN) return 0;
            facts.value[d] = value;
        } else if (p->st_id == ST_ARR_LOAD || p->st_id == ST_ARR_STORE) {
            if (facts.value[b] != RC_V_INDEX) return 0;
            if (p->st_id == ST_ARR_LOAD) {
                if (facts.column[a] < 0) facts.column[a] = rc_native_node(loop, a + 1);
                if (facts.column[a] < 0) return 0;
                facts.value[d] = facts.column[a];
            } else {
                int value = rc_native_read(loop, &facts, d);
                if (value < 0) return 0;
                facts.column[a] = value;
            }
        } else {
            int left, right;
            unsigned char opcode;
            if (p->st_id == ST_FNEG || p->st_id == ST_FABS) {
                if (sign < 0) sign = rc_native_node(loop, RC_V_SIGN);
                left = sign;
                right = rc_native_read(loop, &facts, a);
                opcode = p->st_id == ST_FNEG ? 0x57 : 0x55; /* XORPD / ANDNPD */
            } else {
                left = rc_native_read(loop, &facts, a);
                right = rc_native_read(loop, &facts, b);
                opcode = rc_form(p->st_id).opcode;
            }
            int dest = rc_native_node(loop, 0);
            if (left < 0 || right < 0 || dest < 0 || job->count == RC_VEC_OPS) return 0;
            job->ops[job->count++] = (RcVecOp){opcode, (unsigned char)left,
                                                 (unsigned char)right, (unsigned char)dest};
            facts.value[d] = dest;
        }
    }

    /* The shared emitter writes nodes [0, outputs). Rename only computed
       nodes. Keep input addresses separate even for in-place updates. */
    unsigned char rename[RC_VEC_SLOTS];
    for (unsigned i = 0; i < job->slots; ++i) rename[i] = (unsigned char)i;
    for (unsigned i = 0; i < job->outputs; ++i) {
        int node;
        if (loop->fold) {
            if (facts.value[loop->accumulator] != RC_V_UNKNOWN) return 0;
            node = facts.value[term];
        } else node = facts.column[loop->output[i]];
        if (node < 0 || loop->source[node] || rename[node] != node) return 0;
        rename[node] = (unsigned char)i;
    }
    for (unsigned i = 0; i < job->count; ++i) {
        RcVecOp *op = &job->ops[i];
        op->left = rename[op->left];
        op->right = rename[op->right];
        op->dest = rename[op->dest];
    }
    return 1;
}

static void rc_native_schedule(RcNativeCtx *ctx, RcStInst *code, int n, const uint8_t *owned) {
    for (int i = 1; i < n && ctx->loop_count < sizeof(ctx->loops) / sizeof(*ctx->loops); ++i) {
        RcStInst *init = code + i - 1;
        if ((code[i].st_id != ST_RANGE_NEXT && code[i].st_id != ST_SEQ_NEXT) ||
            init->st_id != ST_MOV) continue;
        int back = code[i].target - 1;
        if (back <= i + 1 || back > i + 96 || code[back].st_id != ST_JMP || code[back].target != i)
            continue;
        RcNativeLoop *loop = calloc(1, sizeof(*loop));
        if (!loop) break;
        if (!rc_native_lower(loop, &code[i], &code[back], owned)) {
            free(loop);
            continue;
        }
        /* Only an internal rewrite can select this helper. rc_decode
           rejects this sentinel in a serialized instruction. */
        init->st_id = ST_CALL_HELPER;
        init->imm64 = UINT64_MAX;
        init->off_b = ctx->loop_count * 8;
        ctx->loops[ctx->loop_count++] = loop;
    }
}

/* Map into a bounded block, then fold in the original order. This keeps
   all rounding points and avoids a full-size temporary or a horizontal sum.
   Only private input pointers move, and entry rebinds them each time. */
static void rc_native_fold(RcNativeLoop *loop, int64_t *slots, size_t bulk, double *spill) {
    RcVecJob *job = &loop->job;
    double terms[256], total;
    memcpy(&total, &slots[loop->accumulator], sizeof(total));
    job->data[RC_VEC_FIRST_OUT] = terms;
    while (bulk) {
        unsigned count = bulk > 256 ? 256 : (unsigned)bulk;
        job->kernel(job->data, 0, count / 4, spill);
        if (loop->fold == ST_FADD) {
            for (unsigned i = 0; i < count; ++i) total += terms[i];
        } else {
            for (unsigned i = 0; i < count; ++i) total -= terms[i];
        }
        bulk -= count;
        for (unsigned i = job->outputs; i < job->slots; ++i)
            if (loop->source[i] > 0) job->data[i] += count;
    }
    job->data[RC_VEC_FIRST_OUT] = NULL;
    memcpy(&slots[loop->accumulator], &total, sizeof(total));
}

static int64_t rc_native_vector(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    slots[d / 8] = slots[a / 8]; /* original MOV, including every decline */
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    RcNativeLoop *loop = ctx->loops[b / 8];
    RcVecJob *job = &loop->job;
    int64_t n = slots[loop->stop];
    if (slots[loop->cursor] || n < 64) return 0;
    /* Rebind on every entry. The private, disjoint allocations may have
       moved since a previous invocation of this same inner loop. */
    for (unsigned i = job->outputs; i < job->slots; ++i) {
        int src = loop->source[i];
        if (src < 0) {
            if (src == RC_V_SIGN) job->scalar[i] = -0.0;
            else memcpy(&job->scalar[i], &slots[-1 - src], sizeof(double));
            job->data[i] = &job->scalar[i];
        } else if (src > 0) {
            job->data[i] = (const double *)rc_st_list_data(slots, src - 1);
            if (!job->data[i] || slots[src] < n) return 0;
        }
    }
    for (unsigned i = 0; !loop->fold && i < job->outputs; ++i) {
        int base = loop->output[i];
        const double *data = (const double *)rc_st_list_data(slots, base);
        if (!data || slots[base + 1] < n) return 0;
        job->data[RC_VEC_FIRST_OUT + i] = data;
    }
    if (!loop->attempted) {
        loop->attempted = 1;
        job->stream = 1;
        job->kernel = rc_vec_compile(job);
    }
    if (!job->kernel) return 0;
    /* Leave at least one iteration to restore all scalar live-outs. */
    size_t bulk = ((size_t)n - 1) & ~(size_t)3;
    double spill[RC_VEC_SLOTS * 4];
    if (loop->fold) rc_native_fold(loop, slots, bulk, spill);
    else for (size_t at = 0; at < bulk;) {
        size_t groups = (bulk - at) / 4;
        if (groups > UINT_MAX) groups = UINT_MAX;
        job->kernel(job->data, at, (unsigned)groups, spill);
        at += groups * 4;
    }
    slots[loop->cursor] = (int64_t)bulk;
    ++ctx->simd_loops;
    ctx->simd_items += bulk;
    return 0;
}

static void rc_native_vector_free(RcNativeCtx *ctx) {
    for (unsigned i = 0; i < ctx->loop_count; ++i) {
        RcNativeLoop *loop = ctx->loops[i];
        if (loop->job.kernel) VirtualFree((void *)loop->job.kernel, 0, MEM_RELEASE);
        free(loop);
    }
}
