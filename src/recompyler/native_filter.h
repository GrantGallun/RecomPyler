#ifndef RECOMPYLER_NATIVE_FILTER_H
#define RECOMPYLER_NATIVE_FILTER_H

/* The caller owns placement/removal in sys.meta_path and all delivery policy.
 * This gate only prevents unrelated imports from calling Python delivery code. */
typedef struct {
    PyObject_HEAD
    PyObject *modules, *delegate;
} RPModuleFilter;

static int rpf_traverse(RPModuleFilter *self, visitproc visit, void *arg)
{
    Py_VISIT(self->modules);
    Py_VISIT(self->delegate);
    return 0;
}

static int rpf_clear(RPModuleFilter *self)
{
    Py_CLEAR(self->modules);
    Py_CLEAR(self->delegate);
    return 0;
}

static void rpf_dealloc(RPModuleFilter *self)
{
    PyObject_GC_UnTrack(self);
    rpf_clear(self);
    --rploader_events.module_filters_live;
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *rpf_private_new(PyTypeObject *type, PyObject *args, PyObject *kwargs)
{
    PyErr_SetString(PyExc_TypeError, "module filters require the native factory");
    return NULL;
}

static PyObject *rpf_find_spec(RPModuleFilter *self, PyObject *const *args,
                              Py_ssize_t nargs, PyObject *keywords)
{
    PyObject *values[3] = {NULL, Py_None, Py_None};
    int supplied[3] = {0, 0, 0};
    static const char *names[] = {"fullname", "path", "target"};
    if (nargs > 3) {
        PyErr_SetString(PyExc_TypeError, "find_spec takes at most three arguments");
        return NULL;
    }
    for (Py_ssize_t i = 0; i < nargs; i++) { values[i] = args[i]; supplied[i] = 1; }
    Py_ssize_t nkeys = keywords ? PyTuple_GET_SIZE(keywords) : 0;
    for (Py_ssize_t i = 0; i < nkeys; i++) {
        PyObject *key = PyTuple_GET_ITEM(keywords, i);
        int index = 0;
        while (index < 3 && PyUnicode_CompareWithASCIIString(key, names[index])) index++;
        if (index == 3 || supplied[index]) {
            PyErr_SetString(PyExc_TypeError, "unknown or duplicate find_spec keyword");
            return NULL;
        }
        supplied[index] = 1;
        values[index] = args[nargs + i];
    }
    if (!supplied[0]) {
        PyErr_SetString(PyExc_TypeError, "find_spec requires fullname");
        return NULL;
    }
    /* Exact strings ensure even hostile str subclasses cannot execute a hash
     * or equality callback on a miss. Cleared/resurrected cycles are inert. */
    if (!self->modules || !self->delegate || !PyUnicode_CheckExact(values[0])) Py_RETURN_NONE;
    int found = PySet_Contains(self->modules, values[0]);
    if (found < 0) return NULL;
    if (!found) Py_RETURN_NONE;
    return PyObject_Vectorcall(self->delegate, values, 3, NULL);
}

static PyMethodDef rpf_methods[] = {
    {"find_spec", (PyCFunction)(void (*)(void))rpf_find_spec, METH_FASTCALL | METH_KEYWORDS, NULL},
    {NULL}
};

static PyTypeObject RPModuleFilterType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler._rploader.ModuleFilter",
    .tp_basicsize = sizeof(RPModuleFilter),
    .tp_flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC,
    .tp_dealloc = (destructor)rpf_dealloc,
    .tp_traverse = (traverseproc)rpf_traverse,
    .tp_clear = (inquiry)rpf_clear,
    .tp_new = rpf_private_new,
    .tp_methods = rpf_methods,
};

static PyObject *rploader_module_filter(PyObject *module, PyObject *args)
{
    PyObject *modules, *delegate, *frozen;
    RPModuleFilter *result;
    if (!PyArg_ParseTuple(args, "OO:module_filter", &modules, &delegate)) return NULL;
    if (!PyTuple_CheckExact(modules) || !PyCallable_Check(delegate)) {
        PyErr_SetString(PyExc_TypeError, "exact module tuple and callable delegate required");
        return NULL;
    }
    if (PyTuple_GET_SIZE(modules) > RPI_MAX_MODULES) {
        PyErr_SetString(PyExc_ValueError, "too many approved modules");
        return NULL;
    }
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(modules); i++) {
        PyObject *name = PyTuple_GET_ITEM(modules, i);
        Py_ssize_t size;
        if (!PyUnicode_CheckExact(name)) {
            PyErr_SetString(PyExc_TypeError, "exact module names required");
            return NULL;
        }
        const char *data = PyUnicode_AsUTF8AndSize(name, &size);
        if (!data) return NULL;
        if (!rpi_module_name(data, (size_t)size)) {
            PyErr_SetString(PyExc_ValueError, "ASCII dotted module identifier required");
            return NULL;
        }
    }
    /* Empty-index startup never constructs this type or a delivery delegate. */
    if (!(RPModuleFilterType.tp_flags & Py_TPFLAGS_READY) && PyType_Ready(&RPModuleFilterType) < 0) return NULL;
    frozen = PyFrozenSet_New(modules);
    if (!frozen) return NULL;
    result = PyObject_GC_New(RPModuleFilter, &RPModuleFilterType);
    if (!result) { Py_DECREF(frozen); return NULL; }
    result->modules = frozen;
    result->delegate = Py_NewRef(delegate);
    ++rploader_events.module_filters_live;
    PyObject_GC_Track(result);
    return (PyObject *)result;
}

#endif /* RECOMPYLER_NATIVE_FILTER_H */
