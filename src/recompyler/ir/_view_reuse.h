/* Whole-call scalar consumers cannot expose a window or its winning
   object. The outer list/tuple and arguments keep every input alive.
   All reads are guarded, under the GIL, with no calls to user code.
   Prefix sums and direct-mapped term tables are invocation-local. */
typedef struct {
    PyObject *seq;
    Py_ssize_t offset, count, stride;
    int64_t term;
} ViewMemo;

typedef struct {
    unsigned long long reads, reused;
    Py_ssize_t rows;
    int attempted, observed;
    Py_ssize_t last_offset;
    int64_t *prefix;
    ViewMemo *memo;
    size_t slots;
} ViewWork;

/* Choose a summary only after there is evidence of expensive reads.
   A prefix has at most 32768 compact ints (sum fits in 46 bits).
   Failure to summarize an unrequested element must not change the result. */
static void view_prepare(ViewWork *w, PyObject *seq, const unsigned char *bytes,
                         int ops, int fixed, const IndexView *v) {
    int sum = (ops & ~VIEW_LEN) == VIEW_SUM && (v->stride == 1 || v->stride == -1);
    /* A strictly increasing sequence of starts cannot revisit an earlier
       normalized view. Wait for an actual reversal or tie before memoizing. */
    if (fixed && !sum && (!w->observed || v->offset > w->last_offset)) {
        w->observed = 1;
        w->last_offset = v->offset;
        return;
    }
    w->attempted = 1;
    if (fixed && sum) {
        Py_ssize_t n = Py_SIZE(seq);
        if (n > 0 && n <= 32768 && w->rows >= 4*n/v->count) {
            int64_t *prefix = PyMem_Malloc((n+1) * sizeof(*prefix));
            if (!prefix) return;
            prefix[0] = 0;
            for (Py_ssize_t i = 0; i < n; ++i) {
                int64_t x;
                ++w->reads;
                if (bytes) x = bytes[i];
                else if (!view_number(PySequence_Fast_GET_ITEM(seq, i), ops, &x)) {
                    PyMem_Free(prefix);
                    return;
                }
                prefix[i+1] = prefix[i] + x;
            }
            w->prefix = prefix;
            return;
        }
    }
    /* Direct mapping bounds both allocation and collision cost. A miss
       replaces the old key only after the complete reduction succeeds. */
    w->slots = 64;
    while (w->slots < 2048 && w->slots < (size_t)w->rows / 4) w->slots *= 2;
    w->memo = PyMem_Calloc(w->slots, sizeof(ViewMemo));
}

static inline int64_t view_scalar(int kind, const IndexView *v, const ViewStats *s) {
    switch (kind) {
        case VIEW_LEN: return v->count;
        case VIEW_SUM: return s->sum;
        case VIEW_MIN: return s->low;
        case VIEW_MAX: return s->high;
        case VIEW_ANY: return s->any;
        default: return s->all;  /* list and tuple are handled by projection */
    }
}

static inline int view_combine(IndexedReduction *p, IndexView *v, ViewStats *s, int64_t *x) {
    *x = view_scalar(p->kinds[0], v, s);
    return p->consumers == 1 || flow_add(p->pair_op, view_scalar(p->kinds[1], v, s), x);
}

static int view_term(IndexedReduction *p, _PyInterpreterFrame *f, ViewWork *w, int64_t *x) {
    PyObject *seq = indexed_local(f, p->source.slot);
    const unsigned char *bytes = NULL;
    IndexView v;
    if (!seq || !view_resolve(p, f, seq, 0, &v, &bytes)) return 0;
    int mask = p->kinds[0] | p->kinds[1];
    if (mask == VIEW_LEN) {
        *x = v.count;
        return p->consumers == 1 || flow_add(p->pair_op, v.count, x);
    }
    ViewMemo *entry = NULL;
    ViewStats s = {0};
    if (!w->attempted && w->rows >= 128 && w->reads >= 256 && v.count >= 8 && (v.keys || bytes))
        view_prepare(w, seq, bytes, mask, p->source.slot != p->cell, &v);
    if (w->prefix && v.count && (v.stride == 1 || v.stride == -1)) {
        Py_ssize_t first = v.stride == 1 ? v.offset : v.offset - v.count + 1;
        s.sum = w->prefix[first + v.count] - w->prefix[first];
        ++w->reused;
    } else {
        if (w->memo && (v.keys || bytes) && v.count >= 8) {
            size_t hash = ((uintptr_t)seq >> 4) ^ (size_t)v.offset;
            hash ^= hash >> 13;
            entry = w->memo + (hash & (w->slots-1));
            if (entry->seq == seq && entry->offset == v.offset &&
                entry->count == v.count && entry->stride == v.stride) {
                *x = entry->term;
                ++w->reused;
                return 1;
            }
        }
        if (!view_scan(v, bytes, mask, &s, &w->reads)) return 0;
    }
    if (!view_combine(p, &v, &s, x)) return 0;
    if (entry) *entry = (ViewMemo){seq, v.offset, v.count, v.stride, *x};
    return 1;
}

/* Reuse normalized slice bounds for the saved and live leaves. Every row
   boundary, offset and bound has already been checked. Shared rows occur
   once per logical position, overlapping windows once per outer iteration. */
static int view_repair_term(IndexedReduction *p, IndexView v, RcDeps *d,
                            RcDepDelta *delta, Py_ssize_t base, int first, int end,
                            ViewWork *work, int64_t *total, int *terms) {
    int mask = p->kinds[0] | p->kinds[1];
    int linear = (mask & ~VIEW_LEN) == VIEW_SUM;
    int64_t change = 0;
    int affected = 0;
    for (int i = first; i < end; ++i) {
        Py_ssize_t diff = delta->pos[i] - base - v.offset;
        if (!v.count || diff % v.stride || (size_t)(diff / v.stride) >= (size_t)v.count)
            continue;
        affected = 1;
        if (!linear) break;
        int64_t old, now;
        if (!flow_int(d->items[delta->pos[i]], &old) || !flow_int(delta->value[i], &now))
            return 0;
        change += now - old;
        work->reads += 2;
    }
    if (!affected) return 1;
    if (linear && p->consumers == 2) {
        /* The snapshot proves length is unchanged. Combine the two
           differences with the original operand order and sign. */
        IndexView shape = {0};
        ViewStats diff = {.sum = change};
        if (!view_combine(p, &shape, &diff, &change)) return 0;
    } else if (!linear) {
        /* A single shared value may change nearly every window. Limit
           speculative rescans using the actual reads from the full run,
           which already account for any prefix or repeated-view reuse. */
        if (work->reads + 2 * (uint64_t)v.count > p->memo.reads / 4) return 0;
        ViewStats before, after;
        int64_t old, now;
        if (!view_scan_items(v, d->items + base, NULL, mask, &before, &work->reads) ||
            !view_scan(v, NULL, mask, &after, &work->reads) ||
            !view_combine(p, &v, &before, &old) || !view_combine(p, &v, &after, &now))
            return 0;
        /* At most two reductions over RC_DEP_LIMIT compact integers. */
        change = now - old;
    }
    ++*terms;
    return flow_add(p->update, change, total);
}

static int view_editable_arg(IndexedReduction *p, int nargs) {
    if (p->subscript >= 0 || p->expr >= 0) return -1;
    if (p->call) return p->call->editable;
    int arg = p->source.slot;
    if (arg == p->cell) return p->outer;
    /* A changed source cannot also define the iteration order. Distinct
       arguments that alias are covered by the exact outer check. */
    return arg >= 0 && arg < nargs && arg != p->outer ? arg : -1;
}

/* Snapshot only normalized positions, never the source address. The
   dependency limit bounds both endpoints and every multi-item stride.
   A single item may have an arbitrarily large step, so canonicalize it. */
typedef struct ViewSpan {
    uint16_t lo, hi;  /* inclusive */
    int16_t stride;
} ViewSpan;

static void view_record_span(IndexedMemo *m, IndexView v) {
    if (!v.count) return;
    Py_ssize_t last = v.offset + (v.count - 1) * v.stride;
    ViewSpan s = {(uint16_t)Py_MIN(v.offset, last), (uint16_t)Py_MAX(v.offset, last),
                  (int16_t)(v.count == 1 ? 1 : v.stride)};
    if (m->nspans) {
        ViewSpan prev = m->spans[m->nspans - 1];
        if (prev.lo > s.lo || prev.hi > s.hi) m->ordered &= ~1;
        if (prev.lo < s.lo || prev.hi < s.hi) m->ordered &= ~2;
    }
    m->spans[m->nspans++] = s;
}

static inline ViewSpan view_span(IndexedMemo *m, int i) {
    return m->spans[m->ordered == 2 ? m->nspans - 1 - i : i];
}

/* Only private, checked integer contributions can reach this point.
   Reorder their bounds, never the caller's indices. Two stable byte
   passes cover every uint16_t position and preserve duplicate windows.
   Allocation failure leaves a usable linear scan in either order. */
static int view_order_spans(IndexedMemo *m) {
    int n = m->nspans;
    ViewSpan *tmp = PyMem_Malloc((size_t)n * sizeof(ViewSpan));
    if (!tmp) return 0;
    for (int shift = 0; shift <= 8; shift += 8) {
        ViewSpan *src = shift ? tmp : m->spans, *dst = shift ? m->spans : tmp;
        int next[256] = {0};
        for (int i = 0; i < n; ++i) ++next[(src[i].lo >> shift) & 255];
        int pos = 0;
        for (int j = 0; j < 256; ++j) {
            int size = next[j];
            next[j] = pos;
            pos += size;
        }
        for (int i = 0; i < n; ++i)
            dst[next[(src[i].lo >> shift) & 255]++] = src[i];
    }
    PyMem_Free(tmp);
    /* Clipping, nesting and non-unit strides can make upper endpoints
       decrease. Search the prefix maximum, then verify the actual span. */
    for (int i = 1; i < n; ++i) {
        if (m->spans[i].hi >= m->spans[i-1].hi) continue;
        m->max_hi = PyMem_Malloc((size_t)n * sizeof(uint16_t));
        if (!m->max_hi) return 0;
        uint16_t high = 0;
        for (int j = 0; j < n; ++j) {
            high = Py_MAX(high, m->spans[j].hi);
            m->max_hi[j] = high;
        }
        break;
    }
    m->ordered = 1;
    return 1;
}

/* Both search keys must be monotone to skip windows. Merge the sorted
   edits with the spans, jumping over gaps by upper endpoint. Each
   candidate is checked once against all remaining edits, including when
   several edits intersect one window or fall between its strided reads. */
static int view_seek(IndexedMemo *m, RcDepDelta *delta, int *first, int k) {
    while (k < m->nspans && *first < delta->count) {
        Py_ssize_t edit = delta->pos[*first];
        ViewSpan s = view_span(m, k);
        if (s.lo > edit) { ++*first; continue; }
        if (s.hi >= edit) return k;
        if (m->max_hi && m->max_hi[k] >= edit) { ++k; continue; }
        int stop = m->nspans;
        while (k < stop) {
            int mid = (k + stop) / 2;
            int high = m->max_hi ? m->max_hi[mid] : view_span(m, mid).hi;
            if (high < edit) k = mid + 1;
            else stop = mid;
        }
    }
    return m->nspans;
}

static int view_match(PyThreadState *ts, IndexedReduction *p, _PyInterpreterFrame *f, PyObject **inputs,
                      ViewWork *work) {
    IndexedMemo *memo = &p->memo;
    int nested = p->source.slot == p->cell;
    int arg = view_editable_arg(p, memo->count);
    if (arg < 0 || memo->args[arg]->shape != (nested ? RC_DEP_ROWS : RC_DEP_FLAT))
        return indexed_match(memo, &p->deps, inputs);
    RcDepDelta delta;
    if (!indexed_check(memo, &p->deps, inputs, arg, 1, &delta)) return 0;
    if (!delta.count) return 1;
    RcDeps *d = memo->args[arg];
    PyObject *outer = indexed_local(f, p->outer);
    int64_t total = memo->scalar;
    int first = 0, terms = 0;
    Py_ssize_t pos = 0;
    /* Build on the first actual repair, while resolving the bounds we
       need anyway. All indices, bounds and lengths must still match on
       every subsequent use. Delay sorting until successful repairs have
       skipped enough terms to offset two passes over these records. */
    int saved = memo->spans != NULL;
    int count = saved ? memo->nspans : (int)Py_SIZE(outer);
    if (!saved && !nested && count >= 128 && RC_DEP_LIMIT <= INT16_MAX) {
        memo->spans = PyMem_Malloc((size_t)count * sizeof(ViewSpan));
        memo->ordered = 3;
    } else if (saved && !memo->ordered && memo->unaffected >= 2 * count) {
        memo->unaffected = 0;
        if (view_order_spans(memo)) p->indexed_windows += count;
    }
    for (int k = 0; k < count; ++k) {
        if (!(k & 255) && (_Py_atomic_load_uintptr_relaxed(&ts->eval_breaker) & _PY_EVAL_EVENTS_MASK))
            return indexed_invalidate(memo, &p->deps);
        IndexView v;
        int end = delta.count;
        if (saved) {
            if (memo->ordered) k = view_seek(memo, &delta, &first, k);
            if (k == count) break;
            ViewSpan s = view_span(memo, k);
            v = (IndexView){.keys = inputs[arg], .offset = s.stride > 0 ? s.lo : s.hi,
                            .stride = s.stride, .count = 1 + (s.hi - s.lo) / abs(s.stride)};
        } else {
            PyObject *item = PySequence_Fast_GET_ITEM(outer, k);
            PyObject *seq = nested ? item : inputs[arg];
            if (nested) {
                end = first;
                while (end < delta.count && delta.pos[end] < pos + Py_SIZE(seq)) ++end;
                if (end == first) { pos += Py_SIZE(seq); continue; }
            }
            f->localsplus[p->cell] = PyStackRef_FromPyObjectNew(item);
            int ok = index_view(f, &p->source, seq, RC_DEP_LIMIT, &v);
            PyStackRef_CLEAR(f->localsplus[p->cell]);
            if (!ok) return indexed_invalidate(memo, &p->deps);
            if (memo->spans) view_record_span(memo, v);
        }
        ++p->repair_windows;
        if (!view_repair_term(p, v, d, &delta, pos, first, end, work, &total, &terms))
            return indexed_invalidate(memo, &p->deps);
        if (nested) {
            if (end == delta.count) break;
            first = end;
            pos += Py_SIZE(v.keys);
        }
    }
    if (memo->spans && !memo->ordered) {
        if (2 * terms >= memo->nspans) memo->unaffected = 0;
        else memo->unaffected += memo->nspans - terms;
    }
    rc_dep_apply(d, &delta);
    memo->scalar = total;
    memo->args[0]->reused = 1;
    rc_dep_repaired(&p->deps, delta.count, terms);
    return 1;
}
