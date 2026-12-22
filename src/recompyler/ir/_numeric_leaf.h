/* Read-only numeric paths. Resolve all borrowed addresses under the GIL
   on each call. Only a type version and offset survive the invocation. */
typedef struct {
    int kind, parent, key, slot;
    uint32_t version;
    Py_ssize_t offset, member;
} LeafInput;

typedef struct {
    PyObject_HEAD
    unsigned char *mem;
    size_t code_size;
    RcPagePlan *page_plan;
    int count, ret;
    unsigned long long hits;
    RcFusionStats fusion;
    LeafInput inputs[32];
} LeafOwner;

static void leaf_free(LeafOwner *p) {
    if (p->mem) rc_st_release_page(p->mem, p->code_size, 1, p->page_plan);
    PyObject_Del(p);
}
static PyObject *leaf_hits(LeafOwner *p, void *unused) {
    return PyLong_FromUnsignedLongLong(p->hits);
}
static PyObject *leaf_fusion(LeafOwner *p, void *unused) {
    return rc_fusion_stats(&p->fusion);
}
static PyGetSetDef leaf_getset[] = {
    {"hits", (getter)leaf_hits}, {"whole_hits", (getter)leaf_hits},
    {"fusion", (getter)leaf_fusion}, {NULL}
};
static PyTypeObject LeafOwner_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir.NumericLeaf",
    .tp_basicsize = sizeof(LeafOwner),
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_dealloc = (destructor)leaf_free,
    .tp_getset = leaf_getset,
};

static int leaf_sqrt(PyObject *mod, PyObject *name, Py_ssize_t *cached) {
    if (!mod || !PyModule_CheckExact(mod)) return 0;
    PyObject *d = PyModule_GetDict(mod);
    if (!d || !DK_IS_UNICODE(((PyDictObject *)d)->ma_keys)) return 0;
    PyObject *fn = record_global(d, name, cached);
    if (!fn || !PyCFunction_Check(fn) || PyCFunction_GET_SELF(fn) != mod) return 0;
    PyModuleDef *def = PyModule_GetDef(mod);
    return def && !strcmp(def->m_name, "math") &&
           !strcmp(((PyCFunctionObject *)fn)->m_ml->ml_name, "sqrt");
}

static int leaf_dispatch(PyThreadState *ts, _PyInterpreterFrame *f, int event,
                         PyObject *owner, PyObject **result) {
    LeafOwner *p = (LeafOwner *)owner;
    PyCodeObject *co = _PyFrame_GetCode(f);
    PyObject *g = f->f_globals, *b = f->f_builtins, *names = co->co_names;
    if (f->frame_obj || ts->current_frame != f || f->stackpointer != _PyFrame_Stackbase(f) ||
        ts->py_recursion_remaining < 8 || !PyDict_CheckExact(g) || !PyDict_CheckExact(b) ||
        !DK_IS_UNICODE(((PyDictObject *)g)->ma_keys) || !DK_IS_UNICODE(((PyDictObject *)b)->ma_keys))
        return Py_RP_DECLINE;
    int64_t slots[STENCIL_MAX_SLOTS+4];
    PyObject *refs[32];
    for (int i = 0; i < p->count; ++i) {
        LeafInput *op = p->inputs+i;
        int parent = op->parent;
        PyObject *obj;
        if (op->kind < 5) {
            obj = parent < 0 ? indexed_local(f, -1-parent) : refs[parent];
            if (!obj) return Py_RP_DECLINE;
        } else {
            PyObject *key = PyTuple_GET_ITEM(names, op->key);
            if (op->kind == 7) {
                PyObject *original = ts->interp->builtins_copy;
                if (!original || PyDict_GetItem(g, key) ||
                    PyDict_GetItem(b, key) != PyDict_GetItem(original, key)) return Py_RP_DECLINE;
                continue;
            }
            if (op->kind == 6) {
                PyObject *mod = record_global(g, PyTuple_GET_ITEM(names, parent), &op->offset);
                if (!leaf_sqrt(mod, key, &op->member))
                    return Py_RP_DECLINE;
                continue;
            }
            obj = record_global(g, key, &op->offset);
            if (!obj) return Py_RP_DECLINE;
        }
        switch (op->kind) {
            case 0: {
                PyTypeObject *tp = Py_TYPE(obj);
                if (!op->version || op->version != tp->tp_version_tag) {
                    Py_ssize_t off = rc_st_ref_offset(tp, PyTuple_GET_ITEM(names, op->key));
                    if (!off || (!tp->tp_version_tag && !PyUnstable_Type_AssignVersionTag(tp)))
                        return Py_RP_DECLINE;
                    op->version = tp->tp_version_tag;
                    op->offset = off;
                }
                PyObject **at = record_at(obj, op->offset);
                if (!at || !*at) return Py_RP_DECLINE;
                refs[i] = *at;
                break;
            }
            case 1: case 5: {
                if (!PyFloat_CheckExact(obj)) return Py_RP_DECLINE;
                double value = PyFloat_AS_DOUBLE(obj);
                if (!isfinite(value)) return Py_RP_DECLINE;
                memcpy(slots+op->slot, &value, 8);
                break;
            }
            case 2:
                if (!PyBool_Check(obj)) return Py_RP_DECLINE;
                slots[op->slot] = obj == Py_True;
                break;
            case 3:
                if (!PyList_CheckExact(obj) && !PyTuple_CheckExact(obj)) return Py_RP_DECLINE;
                slots[op->slot] = Py_SIZE(obj);
                break;
            case 4: {
                if ((!PyList_CheckExact(obj) && !PyTuple_CheckExact(obj)) || !Py_SIZE(obj))
                    return Py_RP_DECLINE;
                PyObject *item = PySequence_Fast_GET_ITEM(obj, 0), *other = indexed_local(f, op->key);
                if (!other || !Py_IS_TYPE(item, Py_TYPE(other)) ||
                    Py_TYPE(item)->tp_richcompare != PyBaseObject_Type.tp_richcompare) return Py_RP_DECLINE;
                slots[op->slot] = item == other;
                break;
            }
        }
    }
    slots[ST_SLOT_OSR_ID] = -1;
    if (((StencilTrampolineFn)p->mem)(p->mem+RC_ST_ENTRY, slots, &ts->eval_breaker) != 3)
        return PyErr_Occurred() ? Py_RP_ERROR : Py_RP_DECLINE;
    double a, bval;
    memcpy(&a, slots+2, 8);
    memcpy(&bval, slots+3, 8);
    if (!isfinite(a) || !isfinite(bval)) return Py_RP_DECLINE;
    f->instr_ptr = _PyCode_CODE(co)+p->ret;
    PyObject *left = PyFloat_FromDouble(a);
    PyObject *right = left ? PyFloat_FromDouble(bval) : NULL;
    PyObject *pair = right ? PyTuple_New(2) : NULL;
    if (!pair) {
        Py_XDECREF(left);
        Py_XDECREF(right);
        return Py_RP_ERROR;
    }
    PyTuple_SET_ITEM(pair, 0, left);
    PyTuple_SET_ITEM(pair, 1, right);
    *result = pair;
    ++p->hits;
    ++g_rc_native_entries;
    ++g_rc_native_completions;
    return Py_RP_RETURN;
}

static PyObject *install_numeric_leaf(PyObject *module, PyObject *args) {
    PyObject *fn, *instrs, *inputs;
    int nslots, ret;
    if (!PyArg_ParseTuple(args, "OiOOi", &fn, &nslots, &instrs, &inputs, &ret)) return NULL;
    if (!PyFunction_Check(fn) || !PyTuple_CheckExact(inputs) || PyTuple_GET_SIZE(inputs) > 32 ||
        nslots < 5 || nslots > STENCIL_MAX_SLOTS) Py_RETURN_NONE;
    PyCodeObject *co = (PyCodeObject *)PyFunction_GET_CODE(fn);
    if (ret < 0 || ret >= Py_SIZE(co)) Py_RETURN_NONE;
    if (PyType_Ready(&LeafOwner_Type) < 0) return NULL;
    LeafOwner *p = PyObject_New(LeafOwner, &LeafOwner_Type);
    if (!p) return NULL;
    p->mem = NULL;
    p->hits = 0;
    p->ret = ret;
    p->count = (int)PyTuple_GET_SIZE(inputs);
    Py_ssize_t names = PyTuple_GET_SIZE(co->co_names);
    for (int i = 0; i < p->count; ++i) {
        LeafInput *op = p->inputs+i;
        op->version = 0;
        op->offset = op->member = -1;
        if (!PyArg_ParseTuple(PyTuple_GET_ITEM(inputs,i), "iiii", &op->kind, &op->parent,
                              &op->key, &op->slot)) { Py_DECREF(p); return NULL; }
        int k = op->kind, src = op->parent;
        if (k < 0 || k > 7 || op->key < 0 || ((k == 0 || k >= 5) && op->key >= names) ||
            (k == 4 && op->key >= co->co_argcount) || (k == 6 && (src < 0 || src >= names)) ||
            (k < 5 && (src < -co->co_argcount || src >= i || (src >= 0 && p->inputs[src].kind))) ||
            (k > 0 && k < 6 && (op->slot < 5 || op->slot >= nslots))) {
            Py_DECREF(p);
            Py_RETURN_NONE;
        }
    }
    memset(&p->fusion, 0, sizeof(p->fusion));
    p->mem = rc_st_stitch(instrs, nslots, 1, &p->fusion, &p->code_size, NULL, NULL, 0, 1,
                          &p->page_plan);
    if (!p->mem) { Py_DECREF(p); return NULL; }
    PyObject *handle = PyUnstable_RPCode_SetNative(co, leaf_dispatch, (PyObject *)p, Py_RP_START);
    Py_DECREF(p);
    return handle;
}
