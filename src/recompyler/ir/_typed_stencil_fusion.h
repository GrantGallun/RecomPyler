/* Register forwarding at the slot-IR / copy-and-patch boundary.
   All control flow still targets the original instruction indices. No
   executable memory is modified here: choose templates before layout. */
#pragma once

typedef struct {
    int st_id, off_a, off_b, off_d;
    uint64_t imm64;
    int target;
    unsigned char entry, fused, size;
    unsigned char bytes[64];
} RcStInst;

typedef struct {
    unsigned groups, ops, loads, stores, bytes, loops;
} RcFusionStats;

enum { RC_F_BARRIER, RC_F_COPY, RC_F_INT, RC_F_DOUBLE };
enum {
    RC_F_CHECK = 1, RC_F_COMMUTE = 2, RC_F_UNARY = 4, RC_F_MASK = 8,
    RC_F_ADDEND = 16, RC_F_SUB = 32, RC_F_DIV = 64, RC_F_CONVERT = 128
};
typedef struct {
    unsigned char bank, opcode, flags;
} RcForm;

/* These are register/memory stencils, not combinations of expressions.
   Each writes D. Reads include the packed extra operands on masked forms.
   Checked failures branch to the original decline protocol. All unlisted
   effects (including calls, stores and polls) stop a group. ARR_LOAD
   and FIELD_LOAD read only guarded native data, never Python objects.
   Preserve FP operand order, NaN propagation and every rounding point. */
static RcForm rc_form(int op) {
    switch (op) {
    case ST_MOV:  return (RcForm){RC_F_COPY, 0, RC_F_UNARY};
    case ST_ARR_LOAD: return (RcForm){RC_F_COPY, 0, 0};
    case ST_FIELD_LOAD: return (RcForm){RC_F_DOUBLE, 0, RC_F_UNARY};
    case ST_IADD: return (RcForm){RC_F_INT, 0x03, RC_F_CHECK | RC_F_COMMUTE};
    case ST_ISUB: return (RcForm){RC_F_INT, 0x2b, RC_F_CHECK};
    case ST_IMUL: return (RcForm){RC_F_INT, 0xaf, RC_F_CHECK | RC_F_COMMUTE};
    case ST_IAND: return (RcForm){RC_F_INT, 0x23, RC_F_COMMUTE};
    case ST_IOR:  return (RcForm){RC_F_INT, 0x0b, RC_F_COMMUTE};
    case ST_IXOR: return (RcForm){RC_F_INT, 0x33, RC_F_COMMUTE};
    case ST_IRSHIFT: return (RcForm){RC_F_INT, 0, 0};
    case ST_INEG: return (RcForm){RC_F_INT, 0, RC_F_CHECK | RC_F_UNARY};
    case ST_IADD_MASK: return (RcForm){RC_F_INT, 0x03, RC_F_MASK | RC_F_COMMUTE};
    case ST_ISUB_MASK: return (RcForm){RC_F_INT, 0x2b, RC_F_MASK};
    case ST_IMUL_MASK: return (RcForm){RC_F_INT, 0xaf, RC_F_MASK | RC_F_COMMUTE};
    case ST_IMUL_ADD_MASK: return (RcForm){RC_F_INT, 0xaf, RC_F_MASK | RC_F_ADDEND};
    case ST_IMUL_SUB_MASK: return (RcForm){RC_F_INT, 0xaf, RC_F_MASK | RC_F_ADDEND | RC_F_SUB};
    case ST_I64_TO_F64: return (RcForm){RC_F_DOUBLE, 0, RC_F_CONVERT | RC_F_UNARY};
    case ST_FADD: return (RcForm){RC_F_DOUBLE, 0x58, 0};
    case ST_FSUB: return (RcForm){RC_F_DOUBLE, 0x5c, 0};
    case ST_FMUL: return (RcForm){RC_F_DOUBLE, 0x59, 0};
    case ST_FDIV: return (RcForm){RC_F_DOUBLE, 0x5e, RC_F_DIV};
    default:      return (RcForm){RC_F_BARRIER, 0, 0};
    }
}

static int rc_f_reads(const RcStInst *v, int slot) {
    int flags = rc_form(v->st_id).flags;
    return v->off_a == slot || (!(flags & RC_F_UNARY) && v->off_b == slot) ||
        ((v->st_id == ST_ARR_LOAD || v->st_id == ST_ARR_STORE) && v->off_a + 8 == slot) ||
        (v->st_id == ST_ARR_STORE && v->off_d == slot) ||
        ((flags & RC_F_ADDEND) && (int32_t)v->imm64 == slot) ||
        ((flags & RC_F_MASK) && (int32_t)(v->imm64 >> 32) == slot);
}

#define RC_F_REGS 4
#define RC_F_RELOADS 2
#define RC_F_BASE 24
#define RC_F_LIMIT 64

typedef struct {
    unsigned char last, store;
} RcFUse;

static RcFUse rc_f_use(const RcStInst *v, int i, int n) {
    RcFUse use = {(unsigned char)i, 1};
    int d = v[i].off_d;
    for (int j = i+1; j < n; ++j) {
        if (rc_f_reads(&v[j], d)) use.last = (unsigned char)j;
        if (v[j].st_id != ST_ARR_STORE && v[j].off_d == d) {
            use.store = 0;
            break;
        }
    }
    return use;
}

/* Extend a window while its definitions feed later instructions. An edge
   crossing a cut needs a register. An overwritten slot saves a writeback.
   Ordinary groups can stop at a cheap cut, but a range needs its full body.
   These are admission estimates only: the allocator also checks scratch and
   carry requirements, and the emitter measures exact code size. */
static int rc_f_width(const RcStInst *v, int n, int loop, RcFUse *uses) {
    int delta[RC_F_LIMIT] = {0}, savings = 0, live = 0, excess = 0;
    int limit = n - (v[n-1].st_id == ST_ARR_STORE);
    for (int j = 0; j < limit; ++j) {
        RcFUse use = rc_f_use(v, j, n);
        uses[j] = use;
        if (use.last > j) {
            ++delta[j];
            --delta[use.last];
            ++savings;
        }
        savings += !use.store;
        live += delta[j];
        /* Each excess live range must cost at least one reload. The
           allocator below verifies that a clean victim actually exists. */
        if (live - RC_F_REGS > excess) excess = live - RC_F_REGS;
        if (excess > RC_F_RELOADS) return RC_F_BASE;
        if (!loop && j+1 >= RC_F_BASE && !live) {
            n = j+1;
            break;
        }
    }
    /* Require at least one projected slot saving per two operations to
       justify the longer live-range scan. Sparse regions retain short groups. */
    return (savings - excess) * 2 >= n ? n : RC_F_BASE;
}
/* ghccc trampoline: r13 = slot base, rbp = breaker. Only r8..r11 or
   xmm0..xmm3 are live between the scalar stencils in one group. */
static unsigned char *rc_f_emit(unsigned char *p, int fp, unsigned char opcode,
                                int dst, int src, int slot) {
    if (fp) {
        *p++ = 0xf2;
        if (src < 0) *p++ = 0x41;
        *p++ = 0x0f;
    } else {
        *p++ = 0x4d;
        if (opcode == 0xaf) *p++ = 0x0f;
    }
    *p++ = opcode;
    if (src >= 0) {
        *p++ = (unsigned char)(0xc0 | (dst << 3) | src);
    } else if (slot < 128) {
        *p++ = (unsigned char)(0x45 | (dst << 3));
        *p++ = (unsigned char)slot;
    } else {
        *p++ = (unsigned char)(0x85 | (dst << 3));
        memcpy(p, &slot, 4);
        p += 4;
    }
    return p;
}

/* The trampoline calls the entry at an aligned offset. Reserve eight bytes
   immediately before it for the shared checked-arithmetic decline return. */
#define RC_ST_ENTRY ((sizeof(STENCIL_TRAMPOLINE_CODE) + 8 + 15) & ~(size_t)15)
static void rc_f_decline_stub(unsigned char *mem) {
    static const unsigned char decline[] = {0x48,0xc7,0xc0,0xff,0xff,0xff,0xff,0xc3};
    memcpy(mem + RC_ST_ENTRY - sizeof(decline), decline, sizeof(decline));
}

static unsigned char *rc_f_branch(unsigned char *p, unsigned char *base,
                                  size_t offset, int condition) {
    *p++ = 0x0f;
    *p++ = (unsigned char)condition;
    int32_t rel = (int32_t)((intptr_t)RC_ST_ENTRY - 8 -
                            (intptr_t)(offset + (p - base) + 4));
    memcpy(p, &rel, 4);
    return p + 4;
}

/* Load a frame word into volatile scratch rax, rcx or rdx. */
static unsigned char *rc_f_scratch(unsigned char *p, int reg, int slot) {
    *p++ = 0x49; *p++ = 0x8b;
    if (slot < 128) {
        *p++ = (unsigned char)(0x45 | (reg << 3));
        *p++ = (unsigned char)slot;
        return p;
    }
    *p++ = (unsigned char)(0x85 | (reg << 3));
    memcpy(p, &slot, 4);
    return p + 4;
}

/* A move can carry an index or pointer in an xmm register. Recover its
   exact bits in rax before using it as an address or converting to double. */
static unsigned char *rc_f_bits(unsigned char *p, int fp, int reg, int slot) {
    if (reg < 0) return rc_f_scratch(p, 0, slot);
    if (!fp) {
        *p++ = 0x49; *p++ = 0x8b; *p++ = (unsigned char)(0xc0 | reg);
        return p;
    }
    *p++ = 0x66; *p++ = 0x48; *p++ = 0x0f; *p++ = 0x7e;
    *p++ = (unsigned char)(0xc0 | (reg << 3));
    return p;
}

/* Preserve Python negative indexing. An unsigned comparison after adding
   length rejects both positive overflow and indices below -len. */
static unsigned char *rc_f_index(unsigned char *p, RcStInst *ins, size_t offset,
                                 int fp, int reg, int index) {
    p = rc_f_bits(p, fp, index, ins->off_b);
    p = rc_f_scratch(p, 1, ins->off_a + 8);             /* rcx = length */
    *p++ = 0x48; *p++ = 0x8d; *p++ = 0x14; *p++ = 0x08; /* lea rdx,[rax+rcx] */
    *p++ = 0x48; *p++ = 0x85; *p++ = 0xc0;             /* test rax,rax */
    *p++ = 0x48; *p++ = 0x0f; *p++ = 0x48; *p++ = 0xc2; /* cmovs rax,rdx */
    *p++ = 0x48; *p++ = 0x39; *p++ = 0xc8;             /* cmp rax,rcx */
    p = rc_f_branch(p, ins->bytes, offset, 0x83);        /* jae decline */
    p = rc_f_scratch(p, 2, ins->off_a);                 /* rdx = data */
    int store = ins->st_id == ST_ARR_STORE;
    if (fp) { *p++ = 0xf2; *p++ = 0x0f; *p++ = store ? 0x11 : 0x10; }
    else { *p++ = 0x4c; *p++ = store ? 0x89 : 0x8b; }
    *p++ = (unsigned char)(0x04 | (reg << 3));
    *p++ = 0xc2;                                        /* [rdx+rax*8] */
    return p;
}

/* Find each definition's final consumer and whether it reaches the group
   exit. The bounded window keeps the planner linear in program length.
   Never drop a potentially visible slot merely because it looks temporary. */
static int rc_f_group(RcStInst *v, int count, int fp, size_t offset, RcFusionStats *stats,
                      const int *carry, int lanes, const RcFUse *uses) {
    int value[RC_F_REGS] = {-1,-1,-1,-1}, until[RC_F_REGS] = {-1,-1,-1,-1};
    int clean[RC_F_REGS] = {0}, reloads = 0;
    unsigned saved_loads = 0, saved_stores = 0, original = 0, size = 0;
    for (int r = 0; r < lanes; ++r) {
        /* Each incoming value is live up to its last read before redefinition. */
        value[r] = carry[r];
        for (int j = 0; j < count; ++j) {
            if (rc_f_reads(&v[j], carry[r])) until[r] = j;
            if (v[j].off_d == carry[r]) break;
        }
        if (until[r] < 0) return 0;
    }
    for (int i = 0; i < count; ++i) {
        RcStInst *ins = &v[i];
        RcForm form = rc_form(ins->st_id);
        original += STENCIL_DESCS[ins->st_id].code_len;
        int a = ins->off_a, b = ins->off_b, d = ins->off_d;
        int binary = !(form.flags & RC_F_UNARY);
        int c = (int32_t)ins->imm64, m = (int32_t)(ins->imm64 >> 32);
        int left = -1, right = -1, addend = -1, mask = -1, free_reg = -1, source = -1;
        for (int r = 0; r < RC_F_REGS; ++r) {
            if (until[r] < i) { free_reg = r; continue; }
            /* The pointer and length are read together from the frame.
               Split before the access if either was just computed. */
            if ((ins->st_id == ST_ARR_LOAD || ins->st_id == ST_ARR_STORE) &&
                    (value[r] == a || value[r] == a + 8))
                return -1;
            if (value[r] == d) source = r;
            if (value[r] == a) left = r;
            if (binary && value[r] == b) right = r;
            if ((form.flags & RC_F_ADDEND) && value[r] == c) addend = r;
            if ((form.flags & RC_F_MASK) && value[r] == m) mask = r;
        }
        /* A terminal store consumes D without overwriting its slot. Keep
           the ordinary writeback so later groups can still read D. */
        if (ins->st_id == ST_ARR_STORE) {
            if (source < 0 || i != count - 1) return -1;
            unsigned char *p = rc_f_index(ins->bytes, ins, offset + size, fp, source, right);
            saved_loads += 1 + (right >= 0);
            ins->size = (unsigned char)(p - ins->bytes);
            size += ins->size;
            continue;
        }
        if ((form.flags & RC_F_COMMUTE) && right >= 0 && until[right] == i &&
                (left < 0 || until[left] > i)) {
            int t = left; left = right; right = t;
            t = a; a = b; b = t;
        }
        int dst = left >= 0 && until[left] == i && left != addend && left != mask ? left : free_reg;
        if (ins->st_id == ST_ARR_LOAD && right >= 0 && until[right] == i) dst = right;
        /* A slot already written back can be read from the frame later.
           Prefer the most distant single remaining consumer. Never evict
           an input, an unmaterialized definition or either end of a carry. */
        if (dst < 0 && reloads < RC_F_RELOADS) {
            for (int r = 0; r < RC_F_REGS; ++r) {
                if (!clean[r] || until[r] <= i || (dst >= 0 && until[r] <= until[dst]))
                    continue;
                int j = i;
                while (j < until[r] && !rc_f_reads(&v[j], value[r])) ++j;
                if (j == until[r]) dst = r;
            }
            if (dst >= 0) ++reloads;
        }
        if (dst < 0) return -1;  /* retry a shorter prefix under pressure */
        RcFUse use = uses ? uses[i] : rc_f_use(v, i, count);
        int last = use.last, store = use.store;
        unsigned char *p = ins->bytes;
        if (ins->st_id == ST_ARR_LOAD) {
            p = rc_f_index(p, ins, offset + size, fp, dst, right);
            binary = 0;
        } else if (ins->st_id == ST_FIELD_LOAD) {
            if (ins->imm64 >= 128 || (ins->imm64 & 7)) return 0;
            p = rc_f_bits(p, fp, left, a);
            *p++ = 0xf2; *p++ = 0x0f; *p++ = 0x10;
            *p++ = (unsigned char)(0x40 | (dst << 3));
            *p++ = (unsigned char)ins->imm64;  /* movsd xmm,[rax+field] */
        } else if (form.flags & RC_F_CONVERT) {
            p = rc_f_bits(p, fp, left, a);
            /* Legacy cvtsi2sd merges the old upper lane. Break that false
               dependency across iterations once the input is safe in rax. */
            *p++ = 0x66; *p++ = 0x0f; *p++ = 0xef;
            *p++ = (unsigned char)(0xc0 | (dst << 3) | dst);  /* pxor dst, dst */
            *p++ = 0xf2; *p++ = 0x48; *p++ = 0x0f; *p++ = 0x2a;
            *p++ = (unsigned char)(0xc0 | (dst << 3));  /* cvtsi2sd xmm, rax */
        } else if (left != dst) {
            p = rc_f_emit(p, fp, fp ? 0x10 : 0x8b, dst, left, a);
        }
        if (form.flags & RC_F_DIV) {
            p = rc_f_bits(p, fp, right, b);
            *p++ = 0x48; *p++ = 0x01; *p++ = 0xc0;  /* shift away sign: +/-0 */
            p = rc_f_branch(p, ins->bytes, offset + size, 0x84);
        }
        if (ins->st_id == ST_IRSHIFT) {
            if (right < 0) p = rc_f_scratch(p, 1, b);
            else {
                *p++ = 0x49; *p++ = 0x8b; *p++ = (unsigned char)(0xc8 | right);
            }
            /* Match the scalar stencil. For a signed word all counts >= 63
               replicate the sign. A negative count must replay in Python.
               x86 uses only the low six bits of cl, so clamp before sar. */
            *p++ = 0x48; *p++ = 0x83; *p++ = 0xf9; *p++ = 63;
            *p++ = 0x76; *p++ = 11;  /* jbe shift (unsigned) */
            *p++ = 0x48; *p++ = 0x85; *p++ = 0xc9;  /* test rcx, rcx */
            p = rc_f_branch(p, ins->bytes, offset + size, 0x88);  /* js decline */
            *p++ = 0xb1; *p++ = 63;  /* mov cl, 63 */
            *p++ = 0x49; *p++ = 0xd3; *p++ = (unsigned char)(0xf8 | dst);
        } else if (binary)
            p = rc_f_emit(p, fp, form.opcode, dst, right, b);
        if (ins->st_id == ST_INEG) {
            *p++ = 0x49; *p++ = 0xf7; *p++ = (unsigned char)(0xd8 | dst);
        }
        if (form.flags & RC_F_CHECK)
            p = rc_f_branch(p, ins->bytes, offset + size, 0x80);
        if (form.flags & RC_F_ADDEND)
            p = rc_f_emit(p, 0, (form.flags & RC_F_SUB) ? 0x2b : 0x03, dst, addend, c);
        if (form.flags & RC_F_MASK)
            p = rc_f_emit(p, 0, 0x23, dst, mask, m);
        /* Put each final definition back in its designated backedge lane.
           The value may still feed later instructions this iteration. Never
           evict an unrelated temporary whose last use is still ahead. */
        for (int r = 0; store && r < lanes; ++r) {
            if (d != carry[r]) continue;
            if (dst != r) {
                if (until[r] > i) return -1;
                p = rc_f_emit(p, fp, fp ? 0x10 : 0x8b, r, dst, 0);
                until[dst] = i;
                dst = r;
            }
            last = count;
            break;
        }
        clean[dst] = store && last != count;
        if (clean[dst])
            p = rc_f_emit(p, fp, fp ? 0x11 : 0x89, dst, -1, d);
        value[dst] = d;
        until[dst] = last;
        saved_loads += (left >= 0) + (right >= 0) + (mask >= 0) + (addend >= 0);
        saved_stores += !store;
        /* Indexed read at most 7+7+4+3+4+3+6+7+5+9 = 55 bytes. */
        ins->size = (unsigned char)(p - ins->bytes);
        size += ins->size;
    }
    if (saved_loads < (unsigned)lanes) return 0;
    saved_loads -= lanes;  /* one static load per lane in the preheader */
    if (saved_loads + saved_stores < 2u * reloads) return -1;
    if (!saved_loads || size > original) return 0;
    stats->groups++;
    stats->ops += count;
    stats->loads += saved_loads;
    stats->stores += saved_stores;
    stats->bytes += original - size;
    return 1;
}

/* Single-entry, unit-step range. The ghccc trampoline saves rsi/rdi.
   No register form in the body touches them. Keep cursor and stop there.
   Empty ranges skip writeback. Checked failures and the per-iteration
   poll use the normal decline stub. */
static int rc_f_loop(RcStInst *v, int i, size_t *offsets, size_t *offset,
                     RcFusionStats *stats) {
    RcStInst *head = &v[i];
    int end = head->target, n = end - i - 3;
    if (n < 2 || n > RC_F_LIMIT || v[end-2].st_id != ST_POLL_BREAKER ||
        v[end-1].st_id != ST_JMP || v[end-1].target != i ||
        v[end-1].entry || v[end-2].entry) return 0;
    int cur = head->off_a, stop = head->off_b, index = head->off_d;
    int bank = 0;
    if (cur == stop || cur == index || stop == index) return 0;
    unsigned original = 0;
    for (int k = i; k < end; ++k) {
        original += STENCIL_DESCS[v[k].st_id].code_len;
        if (k == i || k >= end-2) continue;
        int next = rc_form(v[k].st_id).bank;
        if (v[k].entry || next == RC_F_BARRIER || v[k].st_id == ST_ARR_STORE ||
            rc_f_reads(&v[k], cur) ||
            v[k].off_d == cur || v[k].off_d == stop) return 0;
        if (next != RC_F_COPY) {
            if (bank && next != bank) return 0;
            bank = next;
        }
    }
    if (!bank) return 0;
    RcFUse uses[RC_F_LIMIT];
    if (n > RC_F_BASE && rc_f_width(v+i+1, n, 1, uses) != n) return 0;
    /* A register is worth carrying only if the slot is both written and
       read before its first definition. Prefer the last reduction so the
       one-lane fallback retains the original allocation under pressure. */
    int carry[2], lanes = 0;
    for (int k = end-3; k > i && lanes < 2; --k) {
        int slot = v[k].off_d;
        if (slot == index || (lanes && slot == carry[0])) continue;
        for (int j = i+1; j <= k; ++j) {
            if (rc_f_reads(&v[j], slot)) {
                carry[lanes++] = slot;
                break;
            }
            if (v[j].off_d == slot) break;
        }
    }
    if (!lanes) return 0;
    int fp = bank == RC_F_DOUBLE;
    unsigned char *p = rc_f_scratch(head->bytes, 6, cur); /* rsi */
    p = rc_f_scratch(p, 7, stop);                          /* rdi */
    *p++ = 0x48; *p++ = 0x39; *p++ = 0xfe;                /* cmp rsi,rdi */
    *p++ = 0x0f; *p++ = 0x8d;                             /* jge exit */
    unsigned char *skip = p;
    p += 4;
    unsigned char *preheader = p;
    RcFusionStats trial;
    size_t top;
    for (;;) {
        p = preheader;
        for (int r = 0; r < lanes; ++r)
            p = rc_f_emit(p, fp, fp ? 0x10 : 0x8b, r, -1, carry[r]);
        top = *offset + (p - head->bytes);
        *p++ = 0x49; *p++ = 0x89; *p++ = 0xb5;           /* [r13+index] = rsi */
        memcpy(p, &index, 4); p += 4;
        *p++ = 0x48; *p++ = 0xff; *p++ = 0xc6;           /* inc rsi */
        head->size = (unsigned char)(p - head->bytes);
        trial = *stats;
        if (rc_f_group(v+i+1, n, fp, *offset + head->size, &trial, carry, lanes,
                       n > RC_F_BASE ? uses : NULL) == 1) break;
        if (--lanes == 0) return 0;
    }

    size_t pos = *offset;
    for (int k = i; k < end-2; ++k) {
        offsets[k] = pos;
        pos += v[k].size;
    }
    RcStInst *poll = &v[end-2], *tail = &v[end-1];
    offsets[end-2] = pos;
    p = poll->bytes;
    uint64_t mask = (uint64_t)RC_ST_POLL_MASK;
    *p++ = 0x48; *p++ = 0xb8;
    memcpy(p, &mask, 8); p += 8;
    *p++ = 0x48; *p++ = 0x85; *p++ = 0x45; *p++ = 0;    /* test [rbp],rax */
    p = rc_f_branch(p, poll->bytes, pos, 0x85);           /* jne decline */
    poll->size = (unsigned char)(p - poll->bytes);
    pos += poll->size;
    offsets[end-1] = pos;
    p = tail->bytes;
    *p++ = 0x48; *p++ = 0x39; *p++ = 0xfe;
    *p++ = 0x0f; *p++ = 0x8c;                             /* jl top */
    int32_t back = (int32_t)((intptr_t)top - (intptr_t)(pos + 9));
    memcpy(p, &back, 4); p += 4;
    *p++ = 0x49; *p++ = 0x89; *p++ = 0xb5;               /* [r13+cur] = rsi */
    memcpy(p, &cur, 4); p += 4;
    for (int r = 0; r < lanes; ++r)
        p = rc_f_emit(p, fp, fp ? 0x11 : 0x89, r, -1, carry[r]);
    tail->size = (unsigned char)(p - tail->bytes);
    pos += tail->size;
    if (pos - *offset > original) return 0;
    int32_t forward = (int32_t)(pos - *offset - (skip + 4 - head->bytes));
    memcpy(skip, &forward, 4);
    for (int k = i; k < end; ++k) v[k].fused = 1;
    trial.bytes = stats->bytes + original - (unsigned)(pos - *offset);
    trial.ops += 3;
    trial.loops++;
    *stats = trial;
    *offset = pos;
    return 1;
}

static int rc_f_enabled(int allow) {
    wchar_t flag[2];
    return allow && !(GetEnvironmentVariableW(L"RECOMPYLER_STENCIL_FUSION", flag, 2) == 1
                      && flag[0] == L'0');
}

static size_t rc_f_layout(RcStInst *v, int n, size_t *offsets, int allow,
                          RcFusionStats *stats) {
    for (int i = 0; i < n; ++i) v[i].entry = 0;
    for (int i = 0; i < n; ++i)
        if (STENCIL_DESCS[v[i].st_id].rel_branch >= 0) v[v[i].target].entry = 1;
    size_t offset = RC_ST_ENTRY;
    for (int i = 0; i < n;) {
        if (allow && v[i].st_id == ST_RANGE_NEXT && rc_f_loop(v, i, offsets, &offset, stats)) {
            i = v[i].target;
            continue;
        }
        int end = i, bank = 0, base_bank = 0;
        if (allow) {
            while (end < n && end - i < RC_F_LIMIT && (end == i || !v[end].entry)) {
                if (end - i == RC_F_BASE) base_bank = bank;
                /* Keep stores as loop barriers and never move a later
                   access ahead of a potentially aliasing write. */
                if (v[end].st_id == ST_ARR_STORE && end > i) {
                    if (!bank) bank = RC_F_INT;  /* raw 64-bit copies */
                    ++end;
                    break;
                }
                int next = rc_form(v[end].st_id).bank;
                if (next == RC_F_BARRIER) break;
                if (next != RC_F_COPY) {
                    if (bank && bank != next) break;
                    bank = next;
                }
                ++end;
            }
        }
        if (end == i) ++end;
        RcFUse uses[RC_F_LIMIT];
        int planned = end - i;
        if (end - i > RC_F_BASE) {
            end = i + (bank ? rc_f_width(v+i, planned, 0, uses) : RC_F_BASE);
            if (end - i == RC_F_BASE) bank = base_bank;
        }
        int fused = 0;
        while (end - i >= 2 && bank) {
            /* A shorter prefix needs fresh writeback decisions, even at a
               cut with zero live registers: later overwrites no longer count. */
            int result = rc_f_group(v + i, end - i, bank == RC_F_DOUBLE, offset, stats, NULL, 0,
                                    planned > RC_F_BASE && end - i == planned ? uses : NULL);
            if (result != 1 && end - i > RC_F_BASE) {
                end = i + RC_F_BASE;
                bank = base_bank;
                continue;
            }
            if (result >= 0) {
                fused = result;
                break;
            }
            /* A store with no forwarded value must not split an otherwise
               profitable arithmetic group. */
            if (v[end-1].st_id == ST_ARR_STORE) {
                --end;
                continue;
            }
            /* Shorten live ranges by spilling at a group boundary. The
               next group starts with a clean register file. */
            end = i + (end - i) / 2;
        }
        for (; i < end; ++i) {
            offsets[i] = offset;
            v[i].fused = (unsigned char)fused;
            offset += fused ? v[i].size : STENCIL_DESCS[v[i].st_id].code_len;
        }
    }
    return offsets[n] = offset;
}
