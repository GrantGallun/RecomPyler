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
    unsigned extra;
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

static RcVecKernel rc_vec_compile(const RcVecJob *job) {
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

/* None means unsupported (use the NumPy scheduler), False asks the original
   Python loop to reproduce an FP exception. Success returns compilation ns. */
static PyObject *rc_array_run(PyObject *module, PyObject *args) {
    PyObject *schedule, *inputs, *outputs;
    int scratch, steps, workers, ignore_underflow = 0;
    if (!PyArg_ParseTuple(args, "O!O!O!iii|p:run_array_simd", &PyTuple_Type, &schedule,
            &PyTuple_Type, &inputs, &PyTuple_Type, &outputs, &scratch, &steps, &workers,
            &ignore_underflow)) return NULL;
    Py_ssize_t ni = PyTuple_GET_SIZE(inputs), no = PyTuple_GET_SIZE(outputs);
    Py_ssize_t count = PyTuple_GET_SIZE(schedule);
    if (no < 1 || no > RC_VEC_OUTPUTS || no > ni || ni > RC_VEC_SLOTS ||
        scratch < 0 || scratch > RC_VEC_SLOTS - ni ||
        count < 1 || count > RC_VEC_OPS || steps < 1 || steps > 4096 || workers < 1 || workers > 8 ||
        !rc_st_has_avx2() || (_mm_getcsr() & 0xffc0) != 0x1f80) Py_RETURN_NONE;
    RcVecJob job = {0};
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
