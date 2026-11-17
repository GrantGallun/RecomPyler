/* One binary for the package shim and cached native loader. __init__.py remains
 * the only public API source; its bytecode is embedded by the offline build. */
#include "_rploader.c"
#include <marshal.h>
#include "recompyler_bootstrap.h"

static PyModuleDef package_definition = {
    PyModuleDef_HEAD_INIT, "recompyler", NULL, -1, methods
};

static void restore_module(PyObject *modules, const char *name, PyObject *current, PyObject *previous)
{
    if (PyDict_GetItemString(modules, name) != current) return;
    if (previous) (void)PyDict_SetItemString(modules, name, previous);
    else (void)PyDict_DelItemString(modules, name);
}

PyMODINIT_FUNC PyInit_recompyler(void)
{
    PyObject *module = rploader_new_module(&package_definition);
    PyObject *directory = NULL, *path = NULL, *name = NULL, *code = NULL, *executed = NULL;
    PyObject *modules = PyImport_GetModuleDict();
    PyObject *old_root = Py_XNewRef(PyDict_GetItemString(modules, "recompyler"));
    PyObject *old_loader = Py_XNewRef(PyDict_GetItemString(modules, "recompyler._rploader"));
    if (!module) goto done;
    directory = package_directory();
    path = directory ? PyList_New(1) : NULL;
    name = PyUnicode_FromString("recompyler");
    if (!path || !name) goto fail;
    PyList_SET_ITEM(path, 0, Py_NewRef(directory));
    PyObject *globals = PyModule_GetDict(module);
    if (PyDict_SetItemString(globals, "__package__", name) < 0 ||
        PyDict_SetItemString(globals, "__path__", path) < 0 ||
        PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins()) < 0 ||
        PyModule_AddObjectRef(module, "_rploader", module) < 0 ||
        PyDict_SetItemString(modules, "recompyler", module) < 0 ||
        PyDict_SetItemString(modules, "recompyler._rploader", module) < 0) goto fail;
    code = PyMarshal_ReadObjectFromString((const char *)recompyler_bootstrap, sizeof(recompyler_bootstrap));
    if (!code) goto fail;
    if (!PyCode_Check(code)) {
        PyErr_SetString(PyExc_ImportError, "native package initializer must be code");
        goto fail;
    }
    executed = PyEval_EvalCode(code, globals, globals);
    if (!executed) goto fail;
    goto done;
fail: {
    PyObject *error = PyErr_GetRaisedException();
    restore_module(modules, "recompyler._rploader", module, old_loader);
    restore_module(modules, "recompyler", module, old_root);
    Py_CLEAR(module);
    PyErr_Clear();
    PyErr_SetRaisedException(error);
}
done:
    Py_XDECREF(executed);Py_XDECREF(code);Py_XDECREF(name);Py_XDECREF(path);Py_XDECREF(directory);
    Py_XDECREF(old_loader);Py_XDECREF(old_root);
    return module;
}

/* setuptools builds the package's __init__ filename; normal package imports
 * request PyInit_recompyler. An explicit __init__ import shares its native state. */
PyMODINIT_FUNC PyInit___init__(void)
{
    return PyImport_ImportModule("recompyler");
}
