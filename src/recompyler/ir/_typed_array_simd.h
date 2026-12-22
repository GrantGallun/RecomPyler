/* Windows x64 lowering for the array loop scheduler. Only the six volatile
   YMM registers are used. Wider programs can also address a bounded set of
   private four-double vectors owned by the invoking worker. */
#ifdef RC_ST_HAS_X64_INTRIN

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
    unsigned extra, prefix;
    size_t size;
    RcVecKernel kernel;
    volatile LONG next, failed;
} RcVecJob;

static int rc_vec_slot(PyObject *obj, unsigned limit) {
    if (!PyLong_CheckExact(obj)) return -1;
    int overflow = 0;
    long value = PyLong_AsLongAndOverflow(obj, &overflow);
    return overflow || value < 0 || (unsigned)value >= limit ? -1 : (int)value;
}

/* Validate the schedule independently of the Python planner. In particular a
   write must never clobber a loop-invariant source or an unassigned register. */
static int rc_vec_lower(RcVecJob *job, PyObject *schedule) {
    static const struct { const char *name; unsigned char opcode, arity, mode; } table[] = {
        {"add", 0x58, 2}, {"multiply", 0x59, 2}, {"subtract", 0x5c, 2},
        {"divide", 0x5e, 2}, {"sqrt", 0x51, 1}, {"square", 0x59, 1},
        {"minimum", 0x5d, 2}, {"maximum", 0x5f, 2},
        {"negative", 0x57, 1}, {"absolute", 0x55, 1}, {"fabs", 0x55, 1},
        {"reciprocal", 0x5e, 1}, {"rint", 0x09, 1, 0}, {"floor", 0x09, 1, 1},
        {"ceil", 0x09, 1, 2}, {"trunc", 0x09, 1, 3}
    };
    unsigned sign = 0, one = 0;
    unsigned char available[RC_VEC_SLOTS] = {0};
    unsigned written = 0;
    for (unsigned i = 0; i < job->inputs; ++i) {
        available[i] = job->data[i] != NULL;
    }
    for (unsigned i = 0; i < job->count; ++i) {
        PyObject *op = PyTuple_GET_ITEM(schedule, i);
        if (!PyTuple_CheckExact(op) || PyTuple_GET_SIZE(op) != 3) return 0;
        PyObject *name = PyTuple_GET_ITEM(op, 0), *args = PyTuple_GET_ITEM(op, 1);
        if (!PyUnicode_CheckExact(name) || !PyTuple_CheckExact(args)) return 0;
        size_t k = 0;
        while (k < Py_ARRAY_LENGTH(table) &&
               PyUnicode_CompareWithASCIIString(name, table[k].name) != 0) ++k;
        if (k == Py_ARRAY_LENGTH(table) || PyTuple_GET_SIZE(args) != table[k].arity) return 0;
        int a = rc_vec_slot(PyTuple_GET_ITEM(args, 0), job->slots);
        int b = table[k].arity == 1 ? a : rc_vec_slot(PyTuple_GET_ITEM(args, 1), job->slots);
        int dest = rc_vec_slot(PyTuple_GET_ITEM(op, 2), job->slots);
        if (a < 0 || b < 0 || dest < 0 ||
            ((unsigned)dest >= job->outputs && (unsigned)dest < job->inputs)) return 0;
        if (!available[a] || !available[b] ||
            (job->broadcast[a] && job->broadcast[b])) return 0;
        available[dest] = 1;
        if ((unsigned)dest < job->outputs) written |= 1u << dest;
        RcVecOp *v = &job->ops[i];
        v->opcode = table[k].opcode;
        v->mode = table[k].mode;
        v->left = (unsigned char)a;
        v->right = (unsigned char)b;
        v->dest = (unsigned char)dest;
        int reciprocal = v->opcode == 0x5e && table[k].arity == 1;
        if (v->opcode == 0x57 || v->opcode == 0x55 || reciprocal) {
            /* XOR with the sign bit for negative, AND-NOT for absolute.
               Using subtraction here would get the sign of zero wrong. */
            unsigned *constant = reciprocal ? &one : &sign;
            if (!*constant) *constant = job->slots + job->extra++;
            v->left = (unsigned char)*constant;
            job->scalar[v->left] = reciprocal ? 1.0 : -0.0;
            job->data[v->left] = &job->scalar[v->left];
            job->broadcast[v->left] = 1;
        }
    }
    unsigned required = (1u << job->outputs) - 1;
    return (written & required) == required;
}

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

static RcVecKernel rc_vec_compile(const RcVecJob *job) {
    if (!rc_vec_prefix_ok(job)) return NULL;
    /* Each source may need a spill (9 bytes) plus a reload (12), and a
       destination at most one spill. Include the prologue and final stores. */
    const size_t capacity = RC_VEC_REGS * 12 + RC_VEC_OUTPUTS * 2 * 21 +
                            RC_VEC_OPS * (2 * 21 + 9 + 6) + RC_VEC_REGS * 9 + 13;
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
    *p++ = 0x41; *p++ = 0xff; *p++ = 0xc8; /* dec r8d */
    *p++ = 0x0f; *p++ = 0x85;             /* jnz body */
    int32_t distance = (int32_t)(body - (p + 4));
    memcpy(p, &distance, sizeof(distance));
    p += 4;
    for (unsigned i = 0; i < job->outputs; ++i) {
        int reg = alloc.pinned[i];
        if (reg < 0) {
            reg = (int)alloc.fixed;
            p = rc_vec_private(p, i, reg, 0);
        }
        p = rc_vec_memory(p, i, reg, 1, 0);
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

static void rc_vec_slice(RcVecJob *job) {
    unsigned i = (unsigned)InterlockedIncrement(&job->next) - 1;
    size_t start = job->size * i / job->workers;
    size_t end = job->size * (i + 1) / job->workers;
    unsigned saved = _mm_getcsr();
    _mm_setcsr(0x1f80);  /* nearest-even, masked exceptions, no FTZ/DAZ, clear sticky bits */
    size_t at = start;
    double private_slots[RC_VEC_SLOTS * 4];
    for (; at + 4 <= end; at += 4) job->kernel(job->data, at, job->steps, private_slots);
    /* Read-only inputs, disjoint new outputs. Recompute up to three values
       within this worker's slice instead of reading beyond the last lane. */
    if (at != end) job->kernel(job->data, end - 4, job->steps, private_slots);
    unsigned status = _mm_getcsr();
    _mm_setcsr(saved);
    if (status & job->exception_mask) InterlockedExchange(&job->failed, 1);
}

static VOID CALLBACK rc_vec_work(PTP_CALLBACK_INSTANCE instance, PVOID ctx, PTP_WORK work) {
    rc_vec_slice((RcVecJob *)ctx);
}

static int rc_vec_view(PyObject *obj, Py_buffer *view, int writable, size_t *size) {
    int flags = PyBUF_FORMAT | PyBUF_C_CONTIGUOUS | (writable ? PyBUF_WRITABLE : 0);
    if (PyObject_GetBuffer(obj, view, flags) < 0) return 0;
    if (!view->buf || !view->format || strcmp(view->format, "d") != 0 ||
        view->itemsize != 8 || view->len < 32 || view->len % 8 != 0 ||
        !PyBuffer_IsContiguous(view, 'C')) return 0;
    size_t elements = (size_t)view->len / 8;
    if (*size && *size != elements) return 0;
    *size = elements;
    return 1;
}

/* Internal one-step lowering for same-index stencil experiments. The two
   exact array('d') operands may alias. Hold the GIL through the entire
   transaction, never call Python to service an event with a live snapshot,
   and publish a single private output only on success. */
static int rc_vec_pending(PyThreadState *thread) {
    return (_Py_atomic_load_uintptr_relaxed(&thread->eval_breaker) & _PY_EVAL_EVENTS_MASK) != 0;
}

/* Screen inputs before arithmetic. In particular quiet NaNs may propagate
   through AVX without setting invalid. Compare exponent bits as integers. */
static int rc_vec_finite(const double *data, size_t n) {
    const __m256i exponent = _mm256_set1_epi64x(0x7ff0000000000000LL);
    __m256i bad = _mm256_setzero_si256();
    size_t i = 0;
    for (; i + 4 <= n; i += 4) {
        __m256i bits = _mm256_loadu_si256((const __m256i *)(data + i));
        bad = _mm256_or_si256(bad, _mm256_cmpeq_epi64(_mm256_and_si256(bits, exponent), exponent));
    }
    int reject = !_mm256_testz_si256(bad, bad);
    _mm256_zeroupper();
    if (reject) return 0;
    for (; i < n; ++i) {
        uint64_t bits;
        memcpy(&bits, data + i, sizeof(bits));
        if ((bits & 0x7ff0000000000000ULL) == 0x7ff0000000000000ULL) return 0;
    }
    return 1;
}

static int rc_vec_guarded_slice(RcVecJob *job, PyThreadState *thread) {
    unsigned saved = _mm_getcsr();
    _mm_setcsr(0x1f80);
    double private_slots[RC_VEC_SLOTS * 4];
    int ok = 0;
    for (size_t start = 0; start < job->size; start += 4096) {
        size_t end = Py_MIN(start + 4096, job->size);
        if (rc_vec_pending(thread)) goto done;
        for (unsigned k = 0; k < job->inputs; ++k)
            if (!job->broadcast[k] && !rc_vec_finite(job->data[k] + start, end - start)) goto done;
        size_t at = start;
        for (; at + 4 <= end; at += 4)
            job->kernel(job->data, at, 1, private_slots);
        /* A short final block can overlap the previous block. Re-reading
           inputs is safe because all writes target the private buffer. */
        if (at < end) job->kernel(job->data, end - 4, 1, private_slots);
        if (_mm_getcsr() & 0x1d) goto done;
    }
    ok = 1;
done:
    _mm_setcsr(saved);
    return ok;
}

static int rc_vec_stencil_lower(RcVecJob *job, PyObject *schedule) {
    if (!rc_vec_lower(job, schedule)) return 0;
    for (unsigned i = 0; i < job->count; ++i) {
        const RcVecOp *op = &job->ops[i];
        if (op->dest != (i + 1 == job->count ? 0 : job->inputs + i) ||
            (op->opcode != 0x58 && op->opcode != 0x59 &&
             op->opcode != 0x5c && op->opcode != 0x5e &&
             op->opcode != 0x57 && op->opcode != 0x55 && op->opcode != 0x51) ||
            (op->opcode == 0x5e && op->left >= job->slots)) return 0;
    }
    return 1;
}

#ifdef RC_ST_AUTO_SIMD
/* The owner retains only the checked operations and the lazily compiled
   kernel. All operand addresses and FP state are local to one call. */
struct RcStencilSimd {
    RcVecKernel kernel;
    unsigned count, inputs, extra;
    int order[RC_VEC_SLOTS]; /* state index, or -1 for a validated literal */
    double literal[RC_VEC_SLOTS];
    unsigned char broadcast[RC_VEC_SLOTS];
    RcVecOp ops[RC_VEC_OPS];
};

static void rc_st_simd_free(RcStencilSimd *simd) {
    if (!simd) return;
    if (simd->kernel) VirtualFree((void *)simd->kernel, 0, MEM_RELEASE);
    PyMem_Free(simd);
}

/* Derive each operand independently from the scalar program. A buffer
   symbol encodes its input number, never an address supplied by the plan. */
static RcStencilSimd *rc_st_simd_validate(const RcSimdCandidate *candidate,
                                          const RcStInst *v, int n) {
    PyObject *plan = candidate->plan;
    if (!PyTuple_CheckExact(plan) || PyTuple_GET_SIZE(plan) != 2 || n < 6) return NULL;
    PyObject *schedule = PyTuple_GET_ITEM(plan, 0), *order = PyTuple_GET_ITEM(plan, 1);
    if (!PyTuple_CheckExact(schedule) || PyTuple_GET_SIZE(schedule) < 1 ||
        PyTuple_GET_SIZE(schedule) > RC_VEC_OPS || !PyTuple_CheckExact(order) ||
        PyTuple_GET_SIZE(order) < candidate->nargs || PyTuple_GET_SIZE(order) > RC_VEC_SLOTS)
        return NULL;
    RcVecJob job = {0};
    job.count = (unsigned)PyTuple_GET_SIZE(schedule);
    job.inputs = (unsigned)PyTuple_GET_SIZE(order);
    job.outputs = 1;
    job.slots = job.inputs + job.count - 1;
    if (job.slots > RC_VEC_SLOTS) return NULL;

    enum { UNKNOWN = -1, LENGTH = -2, ZERO = -3, INDEX = -4, BUFFER = -5 };
    int symbol[STENCIL_MAX_SLOTS], positions[RC_VEC_SLOTS];
    unsigned char invariant[STENCIL_MAX_SLOTS] = {0};
    for (int i = 0; i < STENCIL_MAX_SLOTS; ++i) symbol[i] = UNKNOWN;
    unsigned seen = 0;
    for (int k = 0; k < candidate->nargs; ++k) {
        int py = rc_vec_slot(PyTuple_GET_ITEM(order, k), candidate->nargs);
        if (py < 0 || (seen & (1u << py))) return NULL;
        seen |= 1u << py;
        int i = 0;
        while (i < candidate->nargs && candidate->args[i].py_slot != py) ++i;
        if (i == candidate->nargs) return NULL;
        positions[k] = i;
        int slot = candidate->args[i].st_slot, kind = candidate->args[i].kind;
        if (slot >= STENCIL_MAX_SLOTS || symbol[slot] != UNKNOWN) return NULL;
        if (k && kind == ST_ARG_F64) {
            symbol[slot] = k;
            job.broadcast[k] = 1;
        } else {
            if (kind != (k ? ST_ARG_F64_SEQ_RO : ST_ARG_F64_SEQ_RW) ||
                slot + 1 >= STENCIL_MAX_SLOTS || symbol[slot + 1] != UNKNOWN) return NULL;
            symbol[slot] = BUFFER - k;
            symbol[slot + 1] = LENGTH;
            invariant[slot + 1] = 1;
        }
        invariant[slot] = 1;
    }

    unsigned bound = (unsigned)candidate->nargs, op = 0;
    int loop = -1;
    for (int i = 0; i <= n - 4; ++i) {
        /* Some scalar templates ignore offsets. Check even those before
           indexing the symbolic table. */
        if ((unsigned)v[i].off_a >= sizeof(int64_t) * STENCIL_MAX_SLOTS ||
            (unsigned)v[i].off_b >= sizeof(int64_t) * STENCIL_MAX_SLOTS ||
            (unsigned)v[i].off_d >= sizeof(int64_t) * STENCIL_MAX_SLOTS ||
            ((v[i].off_a | v[i].off_b | v[i].off_d) & 7)) return NULL;
        int a = symbol[v[i].off_a / 8], b = symbol[v[i].off_b / 8];
        int slot = v[i].off_d / 8;
        int *d = &symbol[slot];
        int id = v[i].st_id;
        if (i == n - 4) {
            if (loop < 0 || id != ST_ARR_STORE || a != BUFFER || b != INDEX ||
                op != job.count || *d != (int)job.slots) return NULL;
            break;
        }
        if (loop < 0) {
            if (*d != UNKNOWN) return NULL;
            invariant[slot] = 1;
            if (id == ST_CONST_I64 && !v[i].imm64) *d = ZERO;
            else if (id == ST_CONST_F64) {
                if (bound >= job.inputs) return NULL;
                PyObject *ref = PyTuple_GET_ITEM(order, bound);
                int overflow = 0;
                if (!PyLong_CheckExact(ref) ||
                    PyLong_AsLongAndOverflow(ref, &overflow) != ~slot || overflow) return NULL;
                memcpy(&job.scalar[bound], &v[i].imm64, sizeof(double));
                if (!isfinite(job.scalar[bound])) return NULL;
                positions[bound] = -1;
                job.broadcast[bound] = 1;
                *d = (int)bound++;
            } else if (id == ST_MOV && (a == ZERO || a == LENGTH || a >= 0)) *d = a;
            else if (id == ST_RANGE_NEXT && a == ZERO && b == LENGTH && v[i].target == n - 1) {
                if (bound != job.inputs) return NULL;
                for (unsigned k = 0; k < bound; ++k) job.data[k] = &job.scalar[k];
                if (!rc_vec_stencil_lower(&job, schedule)) return NULL;
                loop = i;
                *d = INDEX;
            } else return NULL;
            continue;
        }
        if (invariant[slot] || *d == INDEX) return NULL;
        if (id == ST_MOV && (a == INDEX || a >= 0)) *d = a;
        else if (id == ST_ARR_LOAD && a <= BUFFER && b == INDEX) *d = BUFFER - a;
        else {
            if (op >= job.count || a < 0) return NULL;
            const RcVecOp *step = &job.ops[op];
            if (id == ST_FNEG || id == ST_FABS) {
                if (step->opcode != (id == ST_FNEG ? 0x57 : 0x55) ||
                    step->left != job.slots || step->right != a) return NULL;
            } else if (id == ST_FSQRT) {
                if (step->opcode != 0x51 || step->right != a) return NULL;
            } else if ((id != ST_FADD && id != ST_FSUB && id != ST_FMUL && id != ST_FDIV) ||
                       b < 0 || step->opcode != rc_form(id).opcode ||
                       step->left != a || step->right != b) return NULL;
            *d = (int)(job.inputs + op++);
        }
    }
    if (v[n - 3].st_id != ST_POLL_BREAKER || v[n - 2].st_id != ST_JMP ||
        v[n - 2].target != loop || v[n - 1].st_id != ST_RET_NONE) return NULL;

    RcStencilSimd *simd = PyMem_Calloc(1, sizeof(*simd));
    if (simd) {
        simd->count = job.count;
        simd->inputs = job.inputs;
        simd->extra = job.extra;
        memcpy(simd->order, positions, job.inputs * sizeof(*positions));
        memcpy(simd->literal, job.scalar, job.inputs * sizeof(double));
        memcpy(simd->broadcast, job.broadcast, job.inputs);
        memcpy(simd->ops, job.ops, job.count * sizeof(*job.ops));
    }
    return simd;
}

/* 0 keeps the pristine scalar path. -1 discards speculation and resumes
   Python at entry. 1 commits the existing output shadow under the GIL. */
static int rc_st_simd_run(RcStencilSimd *simd, StencilArgState *states, PyThreadState *thread) {
    StencilArgState *y = states + simd->order[0];
    if (y->len < 8192 || !y->has_view || !y->shadow ||
        !tier0_owns_storage(y->obj) || strcmp(Py_TYPE(y->obj)->tp_name, "array.array") ||
        !rc_st_has_avx2() || (_mm_getcsr() & 0xffc0) != 0x1f80) return 0;
    if (rc_vec_pending(thread)) return -1;
    RcVecJob job = {0};
    job.size = (size_t)y->len;
    job.inputs = simd->inputs;
    job.outputs = 1;
    job.count = simd->count;
    job.slots = job.inputs + job.count - 1;
    job.data[RC_VEC_FIRST_OUT] = y->shadow;
    for (unsigned k = 0; k < job.inputs; ++k) {
        int index = simd->order[k];
        if (simd->broadcast[k]) {
            double val = simd->literal[k];
            if (index >= 0) {
                PyObject *obj = states[index].obj;
                if (!PyFloat_CheckExact(obj) || !isfinite(PyFloat_AS_DOUBLE(obj))) return 0;
                val = PyFloat_AS_DOUBLE(obj);
            }
            job.scalar[k] = val;
            job.data[k] = &job.scalar[k];
            job.broadcast[k] = 1;
        } else {
            StencilArgState *x = states + index;
            if (x->len != y->len || !Py_IS_TYPE(x->obj, Py_TYPE(y->obj))) return 0;
            /* Repeated read operands may share an earlier export. Reads
               through a destination alias must see the original input. */
            job.data[k] = x->obj == y->obj ? y->view.buf : x->data_ptr;
            if (!job.data[k]) return 0;
        }
    }
    if (simd->extra) {
        job.extra = 1;
        job.scalar[job.slots] = -0.0;
        job.data[job.slots] = &job.scalar[job.slots];
        job.broadcast[job.slots] = 1;
    }
    if (!simd->kernel) {
        memcpy(job.ops, simd->ops, job.count * sizeof(*job.ops));
        simd->kernel = rc_vec_compile(&job);
        if (!simd->kernel) return 0;
    }
    job.kernel = simd->kernel;
    return rc_vec_guarded_slice(&job, thread) && !rc_vec_pending(thread) ? 1 : -1;
}
#endif

/* None means unsupported, False requests scalar replay, an exact int gives
   compile time in ns. Never inspect a speculative result by truthiness. */
static PyObject *rc_stencil_simd(PyObject *module, PyObject *args) {
#ifdef Py_GIL_DISABLED
    Py_RETURN_NONE;
#else
    PyObject *schedule, *inputs;
    if (!PyArg_UnpackTuple(args, "run_stencil_simd", 2, 2, &schedule, &inputs)) return NULL;
    if (!PyTuple_CheckExact(schedule) || !PyTuple_CheckExact(inputs) ||
        PyTuple_GET_SIZE(inputs) != 3 || PyTuple_GET_SIZE(schedule) < 1 ||
        PyTuple_GET_SIZE(schedule) > RC_VEC_OPS || !rc_st_has_avx2() ||
        (_mm_getcsr() & 0xffc0) != 0x1f80) Py_RETURN_NONE;
    PyObject *y = PyTuple_GET_ITEM(inputs, 0);
    PyObject *alpha = PyTuple_GET_ITEM(inputs, 1);
    PyObject *x = PyTuple_GET_ITEM(inputs, 2);
    PyTypeObject *tp = Py_TYPE(y);
    if (!Py_IS_TYPE(x, tp) || !(tp->tp_flags & Py_TPFLAGS_IMMUTABLETYPE) ||
        strcmp(tp->tp_name, "array.array") != 0 || !PyFloat_CheckExact(alpha) ||
        !isfinite(PyFloat_AS_DOUBLE(alpha))) Py_RETURN_NONE;
    PyThreadState *thread = PyThreadState_Get();
    if (rc_vec_pending(thread)) Py_RETURN_FALSE;

    RcVecJob job = {0};
    job.count = (unsigned)PyTuple_GET_SIZE(schedule);
    job.inputs = 3;
    job.outputs = 1;
    job.slots = job.inputs + job.count - 1;
    job.steps = job.workers = 1;
    job.scalar[1] = PyFloat_AS_DOUBLE(alpha);
    job.data[1] = &job.scalar[1];
    job.broadcast[1] = 1;
    Py_buffer dst = {0}, src = {0};
    double *out = NULL;
    PyObject *result = NULL;
    LARGE_INTEGER freq, begin, end;
    if (!rc_vec_view(y, &dst, 1, &job.size) ||
        !rc_vec_view(x, &src, 0, &job.size)) goto done;
    job.data[0] = dst.buf;
    job.data[2] = src.buf;
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&begin);
    if (!rc_vec_stencil_lower(&job, schedule)) goto done;
    job.kernel = rc_vec_compile(&job);
    if (!job.kernel) goto done;
    QueryPerformanceCounter(&end);
    out = PyMem_Malloc((size_t)dst.len);
    if (!out) goto done;
    job.data[RC_VEC_FIRST_OUT] = out;
    if (!rc_vec_guarded_slice(&job, thread)) {
        result = Py_NewRef(Py_False);
        goto done;
    }
    result = PyLong_FromLongLong((end.QuadPart - begin.QuadPart) * 1000000000LL / freq.QuadPart);
    if (!result) goto done;
    if (rc_vec_pending(thread)) {
        Py_SETREF(result, Py_NewRef(Py_False));
    } else {
        memcpy(dst.buf, out, (size_t)dst.len);
    }
done:
    PyMem_Free(out);
    if (job.kernel) VirtualFree((void *)job.kernel, 0, MEM_RELEASE);
    if (dst.obj) PyBuffer_Release(&dst);
    if (src.obj) PyBuffer_Release(&src);
    if (!result && !PyErr_Occurred()) Py_RETURN_NONE;
    return result;
#endif
}

/* None means unsupported (use the NumPy scheduler), False asks the original
   Python loop to reproduce an FP exception. Success returns compilation ns. */
static PyObject *rc_array_run(PyObject *module, PyObject *args) {
    PyObject *schedule, *inputs, *outputs;
    int scratch, steps, workers, ignore_underflow = 0, prefix = 0;
    if (!PyArg_ParseTuple(args, "O!O!O!iii|pi:run_array_simd", &PyTuple_Type, &schedule,
            &PyTuple_Type, &inputs, &PyTuple_Type, &outputs, &scratch, &steps, &workers,
            &ignore_underflow, &prefix)) return NULL;
    Py_ssize_t ni = PyTuple_GET_SIZE(inputs), no = PyTuple_GET_SIZE(outputs);
    Py_ssize_t count = PyTuple_GET_SIZE(schedule);
    if (no < 1 || no > RC_VEC_OUTPUTS || no > ni || ni > RC_VEC_SLOTS ||
        scratch < 0 || scratch > RC_VEC_SLOTS - ni || prefix < 0 || prefix >= count ||
        count < 1 || count > RC_VEC_OPS || steps < 1 || steps > 4096 || workers < 1 || workers > 8 ||
        !rc_st_has_avx2() || (_mm_getcsr() & 0xffc0) != 0x1f80) Py_RETURN_NONE;
    RcVecJob job = {0};
    job.prefix = (unsigned)prefix;
    /* Keep gradual underflow enabled. The caller can suppress only its
       replay bit, after checking the active NumPy warning policy. */
    job.exception_mask = ignore_underflow ? 0x0d : 0x1d;
    job.inputs = (unsigned)ni;
    job.outputs = (unsigned)no;
    job.slots = (unsigned)(ni + scratch);
    job.count = (unsigned)count;
    job.steps = steps;
    job.workers = workers;
    Py_buffer views[RC_VEC_PTRS] = {0};
    PyObject *result = NULL;
    LARGE_INTEGER freq, begin, end;
    for (unsigned i = 0; i < job.inputs; ++i) {
        PyObject *value = PyTuple_GET_ITEM(inputs, i);
        if (value == Py_None && i < job.outputs) continue;
        if (PyFloat_CheckExact(value) || PyLong_CheckExact(value)) {
            if (i < job.outputs) goto done;
            job.scalar[i] = PyFloat_AsDouble(value);
            if (PyErr_Occurred() || !isfinite(job.scalar[i])) goto done;
            job.data[i] = &job.scalar[i];
            job.broadcast[i] = 1;
        } else {
            if (!rc_vec_view(value, &views[i], 0, &job.size)) goto done;
            job.data[i] = views[i].buf;
        }
    }
    if (job.size < job.workers * 4) goto done;
    for (unsigned i = 0; i < job.outputs; ++i) {
        unsigned k = RC_VEC_FIRST_OUT + i;
        if (!rc_vec_view(PyTuple_GET_ITEM(outputs, i), &views[k], 1, &job.size)) goto done;
        job.data[k] = views[k].buf;
        uintptr_t a = (uintptr_t)job.data[k];
        for (unsigned j = 0; j < k; ++j) {
            if (!views[j].obj) continue;
            uintptr_t b = (uintptr_t)job.data[j];
            if ((a > b ? a - b : b - a) < job.size * 8) goto done;
        }
    }
    QueryPerformanceFrequency(&freq);
    QueryPerformanceCounter(&begin);
    if (!rc_vec_lower(&job, schedule)) goto done;
    job.kernel = rc_vec_compile(&job);
    if (!job.kernel) goto done;
    QueryPerformanceCounter(&end);
    PTP_WORK work = workers > 1 ? CreateThreadpoolWork(rc_vec_work, &job, NULL) : NULL;
    if (workers > 1 && !work) goto done;
    Py_BEGIN_ALLOW_THREADS
    for (int i = 1; i < workers; ++i) SubmitThreadpoolWork(work);
    rc_vec_slice(&job);
    if (work) {
        WaitForThreadpoolWorkCallbacks(work, FALSE);
        CloseThreadpoolWork(work);
    }
    Py_END_ALLOW_THREADS
    result = job.failed ? Py_NewRef(Py_False) :
        PyLong_FromLongLong((end.QuadPart - begin.QuadPart) * 1000000000LL / freq.QuadPart);
done:
    if (job.kernel) VirtualFree((void *)job.kernel, 0, MEM_RELEASE);
    for (unsigned i = 0; i < RC_VEC_PTRS; ++i) {
        if (views[i].obj) PyBuffer_Release(&views[i]);
    }
    if (PyErr_Occurred()) return NULL;
    if (!result) Py_RETURN_NONE;
    return result;
}
#endif
