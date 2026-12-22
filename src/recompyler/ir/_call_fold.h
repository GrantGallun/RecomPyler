/* Compose a scalar helper with a caller's integer fold. Only the call
   wiring survives changes to the helper. Never retain a function, a
   namespace or a frame in the compiled plan. */
#include "internal/pycore_function.h"

#define RC_CALL_DEPTH 4
typedef struct {
    int name, nargs, actual[INDEX_DEP_ARGS];
    uint32_t body;
} FoldSite;

typedef struct CallFold {
    int local, count, inputs[INDEX_DEP_ARGS], editable, depth;
    FoldSite sites[RC_CALL_DEPTH];
} CallFold;

static int fold_arguments(IndexedCursor *c, FoldSite *site) {
    while (site->nargs < INDEX_DEP_ARGS) {
        int packed = indexed_take(c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1);
        if (packed >= 0) {
            if (site->nargs + 2 > INDEX_DEP_ARGS) return 0;
            site->actual[site->nargs++] = packed >> 4;
            site->actual[site->nargs++] = packed & 15;
        } else {
            int slot = indexed_fast(c);
            if (slot < 0) break;
            site->actual[site->nargs++] = slot;
        }
    }
    return site->nargs && indexed_take(c, CALL, site->nargs) >= 0;
}

static int call_fold_plan(IndexedCursor c, PyCodeObject *co, IndexedReduction *p) {
    int args = co->co_argcount + co->co_kwonlyargcount;
    if (!args || co->co_nlocalsplus != co->co_nlocals ||
        co->co_flags & (CO_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
        PyBytes_GET_SIZE(co->co_exceptiontable) || indexed_take(&c, RESUME, 0) < 0)
        return 0;
    int seed = indexed_take(&c, LOAD_SMALL_INT, -1);
    int acc = indexed_take(&c, STORE_FAST, -1);
    int outer = indexed_fast(&c);
    if (seed < 0 || acc < args || acc >= co->co_nlocals || outer < 0 || outer >= args ||
        indexed_take(&c, GET_ITER, 0) < 0) return 0;
    int header = c.pos, span = indexed_take(&c, FOR_ITER, -1), lhs;
    if (span < 0) return 0;
    int item = flow_store(&c, &lhs);
    int packed_fn = lhs < 0 ? indexed_take(&c, LOAD_FAST_BORROW_LOAD_FAST_BORROW, -1) : -1;
    if (lhs < 0) lhs = packed_fn >= 0 ? packed_fn >> 4 : indexed_fast(&c);
    if (item < args || item >= co->co_nlocals || item == acc || lhs != acc) return 0;
    CallFold plan = {.local = -1, .count = 1, .inputs = {outer}};
    FoldSite *root = plan.sites;
    int global = packed_fn < 0 ? indexed_take(&c, LOAD_GLOBAL, -1) : -1;
    if (global >= 0) {
        if (!(global & 1) || !indexed_name(co, global/2)) return 0;
        root->name = global/2;
    } else {
        plan.local = packed_fn >= 0 ? packed_fn & 15 : indexed_fast(&c);
        if (plan.local < 0 || plan.local >= args || indexed_take(&c, PUSH_NULL, 0) < 0)
            return 0;
    }
    if (!fold_arguments(&c, root)) return 0;
    int uses_item = 0;
    for (int i = 0; i < root->nargs; ++i) {
        int slot = root->actual[i];
        if (slot == item) { uses_item = 1; continue; }
        if (slot >= args || slot == plan.local) return 0;
        int j = 0;
        while (j < plan.count && plan.inputs[j] != slot) ++j;
        if (j == plan.count) {
            if (j == INDEX_DEP_ARGS) return 0;
            plan.inputs[plan.count++] = slot;
        }
    }
    if (!uses_item) return 0;
    int update = flow_update(&c, acc);
    if (update < 0 || !flow_end(&c, header, header+2+span) || indexed_fast(&c) != acc ||
        indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return 0;
    p->call = PyMem_Malloc(sizeof(plan));
    if (!p->call) return 0;
    *p->call = plan;
    p->outer = outer;
    p->cell = item;
    p->seed = seed;
    p->update = update;
    p->float_seed = p->subscript = -1;
    p->flow = (ViewFlow){.local = -1};
    return 1;
}

/* Decode the helper using the same view and bound parser as inline
   reductions. Reject extra instructions, exception handlers and defaults
   that would require the Python argument binder. */
static int call_fold_body(IndexedCursor c, PyCodeObject *co, IndexedReduction *p, int level) {
    FoldSite *site = &p->call->sites[level];
    CallFold *call = p->call;
    IndexedReduction inner = {.exhausted = c.end, .flow = {.local = -1}};
    if (indexed_take(&c, RESUME, 0) < 0) return 0;
    /* A private slice binding is the only extra local we can eliminate.
       Exclude it from the source and every bound before mapping formals.
       view_plan then requires each consumer to read this exact local. */
    if (co->co_nlocals != site->nargs) {
        int temp = site->nargs;
        if (co->co_nlocals != temp + 1 ||
            !index_source(&c, co, &inner.source, temp) || !inner.source.sliced ||
            indexed_take(&c, STORE_FAST, temp) < 0) return 0;
        inner.flow.local = temp;
    }
    if (!view_plan(c, co, &inner, 1)) {
        /* A pure forwarding function can permute and duplicate parameters.
           Compose its map directly into the original caller's slot space. */
        if (inner.flow.local >= 0 || level + 1 >= RC_CALL_DEPTH) return 0;
        int name = indexed_take(&c, LOAD_GLOBAL, -1);
        if (name < 0 || !(name & 1) || !indexed_name(co, name/2)) return 0;
        FoldSite next = {.name = name/2};
        if (!fold_arguments(&c, &next) || indexed_take(&c, RETURN_VALUE, 0) < 0 ||
            c.pos != c.end) return 0;
        for (int j = 0; j < next.nargs; ++j) {
            if (next.actual[j] >= site->nargs) return 0;
            next.actual[j] = site->actual[next.actual[j]];
        }
        call->sites[level+1] = next;
        call->depth = 0;
        return 1;
    }
    if (inner.kinds[0] & (VIEW_LIST | VIEW_TUPLE)) return 0;
    c.pos = inner.after;
    if (inner.consumers == 2) {
        inner.pair_op = indexed_take(&c, BINARY_OP, -1);
        if (inner.pair_op != NB_ADD && inner.pair_op != NB_SUBTRACT) return 0;
    }
    if (indexed_take(&c, RETURN_VALUE, 0) < 0 || c.pos != c.end) return 0;
    IndexSource source = inner.source;
    source.slot = site->actual[source.slot];
    IndexBound *bounds[] = {&source.start, &source.stop, &source.step};
    for (int i = 0; i < 3; ++i) {
        IndexBound *b = bounds[i];
        if (b->slot >= 0) b->slot = site->actual[b->slot];
        if (b->op && b->rhs_slot >= 0) b->rhs_slot = site->actual[b->rhs_slot];
    }
    /* If a sequence also controls the iteration order, require an exact
       match. Slot zero in the dependency vector is always the outer input. */
    call->editable = source.slot == p->cell ? 0 : -1;
    for (int i = 1; i < call->count; ++i)
        if (source.slot == call->inputs[i]) call->editable = i;
    p->source = source;
    p->expr = -1;
    p->kinds[1] = 0;
    p->consumers = inner.consumers;
    p->pair_op = inner.pair_op;
    for (int i = 0; i < inner.consumers; ++i) {
        p->kinds[i] = inner.kinds[i];
        p->names[i] = inner.names[i];
    }
    call->depth = level + 1;
    return 1;
}

static int call_fold_bind(PyThreadState *ts, PyCodeObject *caller, PyObject *globals,
                          PyObject *local, IndexedReduction *p) {
    CallFold *call = p->call;
    for (int level = 0; level < RC_CALL_DEPTH; ++level) {
        FoldSite *site = &call->sites[level];
        PyObject *target;
        if (!level && call->local >= 0) target = local;
        else {
            if (!PyDict_CheckExact(globals) || !DK_IS_UNICODE(((PyDictObject *)globals)->ma_keys))
                return 0;
            target = PyDict_GetItem(globals, indexed_name(caller, site->name));
        }
        if (!target || !PyFunction_Check(target)) return 0;
        PyFunctionObject *fn = (PyFunctionObject *)target;
        PyCodeObject *co = (PyCodeObject *)fn->func_code;
        /* Replacing vectorcall or __code__ clears the function version. */
        if (!_PyFunction_IsVersionValid(fn->func_version) || fn->func_version != co->co_version ||
            co->co_argcount != site->nargs || co->co_kwonlyargcount ||
            co->co_nlocalsplus != co->co_nlocals ||
            co->co_flags & (CO_GENERATOR | CO_COROUTINE | CO_ASYNC_GENERATOR | CO_VARARGS | CO_VARKEYWORDS) ||
            PyBytes_GET_SIZE(co->co_exceptiontable) || Py_SIZE(co) > 1024 ||
            !tier0_unobserved(ts, co)) return 0;
        if (site->body != co->co_version) {
            PyObject *raw = PyCode_GetCode(co);
            if (!raw) { PyErr_Clear(); return 0; }
            IndexedCursor c = {(unsigned char *)PyBytes_AS_STRING(raw), 0, (int)Py_SIZE(co)};
            int ok = call_fold_body(c, co, p, level);
            Py_DECREF(raw);
            if (!ok) return 0;
            site->body = co->co_version;
            indexed_forget(&p->memo);
            p->memo.cooldown = 0;
        }
        /* Shared code does not imply a shared namespace. Resolve the
           next edge or the terminal builtins in this function's globals. */
        if (call->depth == level + 1)
            return indexed_names(ts, co, fn->func_globals, fn->func_builtins, p);
        globals = fn->func_globals;
        caller = co;
    }
    return 0;
}
