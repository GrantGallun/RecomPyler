/* There are two safe exits from an indexed plan. Before publication we
   can discard the guarded moves. After advancing an iterator (possibly a
   suspended generator), we have to resume after the consumed operation. */
typedef struct {
    PyObject **source, **dest;
    int prior;
} IndexedMove;

/* Only exact scalars can be displaced. Source and destination storage
   must stay pinned, with no callbacks from validation through publication.
   Read each source at commit time so a chain sees earlier writes. */
static inline int indexed_scalar(PyObject *v) {
    return v && (PyLong_CheckExact(v) || PyFloat_CheckExact(v) || v == Py_None);
}

/* Use one-based indices. The chain handles collisions and repeated
   writes. Keep original storage for publication and index only reads. */
typedef struct {
    IndexedMove *moves;
    int count;
    unsigned short last[128];
} IndexedBatch;

static inline unsigned indexed_bucket(PyObject **slot) {
    uintptr_t x = (uintptr_t)slot;
    return ((x >> 4) ^ (x >> 12)) & 127;
}

static inline int indexed_stage(IndexedBatch *batch, PyObject **source, PyObject **dest) {
    if (!source || !dest || !indexed_scalar(*source) || !indexed_scalar(*dest)) return 0;
    unsigned key = indexed_bucket(dest);
    IndexedMove *move = batch->moves + batch->count;
    move->source = source;
    move->dest = dest;
    move->prior = batch->last[key];
    batch->last[key] = (unsigned short)++batch->count;
    return 1;
}

/* Follow each source as of its assignment. A newer write to that
   source must not retroactively change a value already copied. */
static inline PyObject *indexed_pending(IndexedBatch *batch, PyObject **slot) {
    int before = batch->count+1;
    for (int i = batch->last[indexed_bucket(slot)]; i; ) {
        IndexedMove *move = batch->moves + i-1;
        if (i < before && move->dest == slot) {
            slot = move->source;
            before = i;
            i = batch->last[indexed_bucket(slot)];
        } else i = move->prior;
    }
    return *slot;
}

static inline void indexed_publish(IndexedMove *moves, Py_ssize_t count) {
    for (Py_ssize_t i = 0; i < count; ++i) {
        PyObject *value = Py_NewRef(*moves[i].source);
        Py_SETREF(*moves[i].dest, value);
    }
}

/* Locations are relative to a decoded FOR_ITER, including its cache.
   A consumed value belongs either to the resumed stack or to the loop
   local, never both. The iterator itself stays on the real frame. */
typedef enum { INDEX_PENDING, INDEX_BOUND, INDEX_EXHAUSTED } IndexedProgress;

static inline int indexed_resume(_PyInterpreterFrame *f, IndexedReduction *p,
                                 IndexedProgress progress, PyObject *owned) {
    int pc = p->exhausted;
    if (progress == INDEX_PENDING) {
        *f->stackpointer++ = PyStackRef_FromPyObjectSteal(owned);
        pc = p->header + 2;
    } else if (progress == INDEX_BOUND) {
        pc = p->header + 3;
    }
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + pc;
    return Py_RP_CONTINUE;
}

/* A suspension is not a return. Skip only an unconditional jump to a
   real YIELD_VALUE. Leave the exact iterator stack and the original
   RESUME instruction for send(), throw(), close() and frame inspection. */
static void indexed_suspend_point(IndexedCursor c, int after, IndexedSuspension *s) {
    c.pos = after;
    int jump = indexed_take(&c, JUMP_FORWARD, -1);
    if (jump >= 0) c.pos += jump;
    if (indexed_take(&c, YIELD_VALUE, 0) < 0) return;
    int resume = c.pos;
    if (indexed_take(&c, RESUME, -1) < 0) return;
    s->resume = resume;
    /* A break from a range scan discards the sent value, then its
       iterator. Only fuse these pops when the next edge is proven. */
    if (indexed_take(&c, POP_TOP, 0) >= 0 && indexed_take(&c, POP_TOP, 0) >= 0 &&
        indexed_take(&c, JUMP_BACKWARD, -1) >= 0) s->edge = c.pos-2;
}

static inline int indexed_suspend(_PyInterpreterFrame *f, IndexedSuspension *s, PyObject **out) {
    if (!s->resume || f->owner != FRAME_OWNED_BY_GENERATOR || f->frame_obj)
        return Py_RP_CONTINUE;
    *out = PyStackRef_AsPyObjectSteal(*--f->stackpointer);
    f->instr_ptr = _PyCode_CODE(_PyFrame_GetCode(f)) + s->resume;
    ++s->yields;
    return Py_RP_YIELD;
}
