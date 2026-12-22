/* First-use binding checks mirror _typed_cache_bindings.py. No Python
   resolver, bytecode compiler, or ELF reader is needed in this path. */

static int warm_list(PyObject *value, Py_ssize_t size) {
    return value && PyList_CheckExact(value) && PyList_GET_SIZE(value) == size;
}

static int warm_constant(PyObject *object) {
    PyTypeObject *type = Py_TYPE(object);
    return type == &PyUnicode_Type || type == &PyBytes_Type || type == &PyLong_Type ||
           type == &PyFloat_Type || type == &PyComplex_Type || type == &PyTuple_Type ||
           type == &PyFrozenSet_Type || type == &PySlice_Type || type == &PyBool_Type ||
           object == Py_None || object == Py_Ellipsis;
}

static int warm_marshal_version(PyObject *object, int *version) {
    if (!PyCode_Check(object) && !PyTuple_CheckExact(object) &&
        !PySlice_Check(object) && !PyFrozenSet_CheckExact(object)) return warm_constant(object);
    if (Py_EnterRecursiveCall(" while validating typed cache constants")) return 0;
    int valid = 1;
    if (PyCode_Check(object)) {
        valid = warm_marshal_version(((PyCodeObject *)object)->co_consts, version);
    }
    else if (PyTuple_CheckExact(object)) {
        for (Py_ssize_t i = 0; valid && i < PyTuple_GET_SIZE(object); i++)
            valid = warm_marshal_version(PyTuple_GET_ITEM(object, i), version);
    }
    else if (PySlice_Check(object)) {
        PySliceObject *slice = (PySliceObject *)object;
        *version = 5;
        valid = warm_marshal_version(slice->start, version) &&
                warm_marshal_version(slice->stop, version) &&
                warm_marshal_version(slice->step, version);
    }
    else if (PyFrozenSet_CheckExact(object)) {
        PyObject *iter = PyObject_GetIter(object);
        PyObject *value;
        valid = iter != NULL;
        while (valid && (value = PyIter_Next(iter))) {
            valid = warm_marshal_version(value, version);
            Py_DECREF(value);
        }
        Py_XDECREF(iter);
        if (PyErr_Occurred()) valid = 0;
    }
    Py_LeaveRecursiveCall();
    return valid;
}

/* One identity for stencils, LLVM objects and warm bindings. Retain the
   fork's private slot kinds, including hidden comprehension locals. Source
   locations belong to the executing frame, not the generated instructions. */
static PyObject *warm_body(PyCodeObject *code, PyObject *label) {
    if (Py_EnterRecursiveCall(" while fingerprinting native code")) return NULL;
    PyObject *body = NULL, *instructions = NULL;
    PyObject *constants = PyTuple_New(PyTuple_GET_SIZE(code->co_consts));
    if (!constants) goto done;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(constants); i++) {
        PyObject *c = PyTuple_GET_ITEM(code->co_consts, i);
        int nested = PyCode_Check(c);
        PyObject *value = nested ? warm_body((PyCodeObject *)c, ((PyCodeObject *)c)->co_name) : Py_NewRef(c);
        if (!value) goto done;
        /* An ordinary tuple must never impersonate a nested body. */
        PyObject *entry = Py_BuildValue("(iN)", nested, value);
        if (!entry) goto done;
        PyTuple_SET_ITEM(constants, i, entry);
    }
    instructions = PyCode_GetCode(code);
    if (instructions) {
        body = Py_BuildValue("(iiiiiiOOOOOOO)", code->co_argcount, code->co_posonlyargcount,
            code->co_kwonlyargcount, code->co_nlocals, code->co_stacksize, code->co_flags,
            label, code->co_names, code->co_localsplusnames, code->co_localspluskinds,
            code->co_exceptiontable, instructions, constants);
    }
done:
    Py_XDECREF(instructions);
    Py_XDECREF(constants);
    Py_LeaveRecursiveCall();
    return body;
}

/* An ordinary root label can change without changing a lowering. Keep
   special names and any name used as an operand (including recursion).
   Nested bodies, binding checks and the live loader keep exact names. */
static PyObject *warm_lowering_label(PyCodeObject *code) {
    PyObject *name = code->co_name;
    if (!PyUnicode_CheckExact(name) || !PyUnicode_GET_LENGTH(name) ||
        PyUnicode_READ_CHAR(name, 0) == '<' ||
        (PyUnicode_GET_LENGTH(name) >= 2 && PyUnicode_READ_CHAR(name, 0) == '_' &&
         PyUnicode_READ_CHAR(name, 1) == '_')) return name;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(code->co_names); i++) {
        PyObject *operand = PyTuple_GET_ITEM(code->co_names, i);
        if (!PyUnicode_CheckExact(operand) || PyUnicode_Compare(operand, name) == 0) return name;
    }
    return Py_None;
}

static PyObject *warm_digest(PyObject *code, int lowering) {
    int version = 2;
    if (!PyCode_Check(code) || !warm_marshal_version(code, &version)) {
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError, "unsupported code constant");
        return NULL;
    }
    PyCodeObject *root = (PyCodeObject *)code;
    PyObject *body = warm_body(root, lowering ? warm_lowering_label(root) : root->co_name);
    if (!body) return NULL;
    PyObject *data = PyMarshal_WriteObjectToString(body, version);
    Py_DECREF(body);
    if (!data) return NULL;
    unsigned char digest[WARM_HASH_SIZE];
    char hex[2*WARM_HASH_SIZE + 1] = {0};
    int hashed = warm_sha256(PyBytes_AS_STRING(data), PyBytes_GET_SIZE(data), digest);
    Py_DECREF(data);
    if (!hashed) {
        PyErr_SetString(PyExc_ValueError, "executable digest unavailable");
        return NULL;
    }
    warm_hex(digest, sizeof(digest), hex);
    return PyUnicode_FromString(hex);
}

static PyObject *warm_executable_digest(PyObject *module, PyObject *code) {
    return warm_digest(code, 0);
}

static PyObject *warm_lowering_digest(PyObject *module, PyObject *code) {
    return warm_digest(code, 1);
}

static int warm_code_matches(PyObject *code, PyObject *expected) {
    if (!PyCode_Check(code) || !PyUnicode_CheckExact(expected)) return 0;
    PyObject *actual = warm_executable_digest(NULL, code);
    if (!actual) return 0;
    int matches = PyUnicode_Compare(actual, expected) == 0;
    Py_DECREF(actual);
    return matches;
}

typedef struct {
    WarmRuntime *runtime;
    PyFunctionObject *function;
    PyCodeObject *code;
    PyObject *builtin_ids, *dependencies;
} WarmBindings;

static PyObject *warm_lookup(PyObject *dict, PyObject *key) {
    PyObject *result = NULL;
    if (PyUnicode_CheckExact(key) && warm_string_keys(dict))
        PyDict_GetItemRef(dict, key, &result);
    return result;
}

static PyObject *warm_module(PyObject *name) {
    PyObject *module = warm_lookup(PySys_GetObject("modules"), name);
    if (module && !PyModule_CheckExact(module)) Py_CLEAR(module);
    return module;
}

static PyObject *warm_split(PyObject *name, Py_ssize_t start, Py_ssize_t *next) {
    Py_ssize_t end = PyUnicode_GET_LENGTH(name);
    Py_ssize_t dot = PyUnicode_FindChar(name, '.', start, end, 1);
    if (dot < -1) return NULL;
    *next = dot < 0 ? -1 : dot + 1;
    return PyUnicode_Substring(name, start, dot < 0 ? end : dot);
}

static PyObject *warm_qualified(PyObject *module_name, PyObject *name, PyObject *kind) {
    if (!PyUnicode_CheckExact(name)) return warm_miss();
    PyObject *object = warm_module(module_name);
    for (Py_ssize_t start = 0; object && start >= 0;) {
        PyObject *dict = NULL;
        if (PyModule_CheckExact(object))
            dict = Py_NewRef(PyModule_GetDict(object));
        else if (Py_IS_TYPE(object, &PyType_Type))
            dict = PyType_GetDict((PyTypeObject *)object);
        PyObject *part = warm_split(name, start, &start);
        PyObject *value = dict && part ? warm_lookup(dict, part) : NULL;
        Py_XDECREF(part);
        Py_XDECREF(dict);
        Py_DECREF(object);
        object = value;
        if (object && (Py_IS_TYPE(object, &PyStaticMethod_Type) ||
                       Py_IS_TYPE(object, &PyClassMethod_Type))) {
            value = PyObject_GetAttrString(object, "__func__");
            Py_SETREF(object, value);
        }
    }
    if (object && ((warm_is(kind, "function") && PyFunction_Check(object)) ||
                   (warm_is(kind, "builtin") && PyCFunction_CheckExact(object)) ||
                   (warm_is(kind, "type") && Py_IS_TYPE(object, &PyType_Type)) ||
                   (warm_is(kind, "method_descriptor") && Py_IS_TYPE(object, &PyMethodDescr_Type)))) return object;
    Py_XDECREF(object);
    return warm_miss();
}

static PyObject *warm_runtime_object(WarmBindings *bindings, PyObject *role) {
    if (!PyUnicode_CheckExact(role)) return warm_miss();
    if (warm_is(role, "shadow-float-list")) return Py_NewRef((PyObject *)&WarmFloatList);
    if (warm_is(role, "shadow-int-list")) return Py_NewRef((PyObject *)&WarmIntList);
    if (warm_is(role, "empty-range")) {
        PyObject *zero = PyLong_FromLong(0);
        if (!zero) return NULL;
        PyObject *rng = PyObject_Vectorcall((PyObject *)&PyRange_Type, &zero, 1, NULL);
        Py_DECREF(zero);
        return rng ? rng : warm_miss();
    }
    if (warm_is(role, "array.array")) {
        PyObject *mod_key = PyUnicode_FromString("array");
        if (!mod_key) return NULL;
        PyObject *mod = warm_module(mod_key);
        if (!mod) {
            Py_DECREF(mod_key);
            return Py_NewRef((PyObject *)&WarmNoArray);
        }
        PyObject *cls = warm_lookup(PyModule_GetDict(mod), mod_key);
        Py_DECREF(mod_key);
        Py_DECREF(mod);
        if (cls && Py_IS_TYPE(cls, &PyType_Type)) {
            PyTypeObject *tp = (PyTypeObject *)cls;
            if (tp->tp_name && strcmp(tp->tp_name, "array.array") == 0 &&
                tp->tp_as_buffer && tp->tp_as_buffer->bf_getbuffer) {
                uintptr_t fn = (uintptr_t)tp->tp_as_buffer->bf_getbuffer;
                if (fn >= bindings->runtime->image_low && fn < bindings->runtime->image_high)
                    return cls;
            }
        }
        Py_XDECREF(cls);
        return warm_miss();
    }
    if (warm_is(role, "itertools.count")) {
        PyObject *mod_key = PyUnicode_FromString("itertools");
        if (!mod_key) return NULL;
        PyObject *mod = warm_module(mod_key);
        Py_DECREF(mod_key);
        /* Count is only used in exact-type comparisons. A fresh non-type
           can never match and cannot alias the absent array.array binding.
           warm_relocations keeps it alive with the loaded image. */
        if (!mod) return PyObject_New(PyObject, &PyBaseObject_Type);
        PyObject *attr_key = PyUnicode_FromString("count");
        PyObject *cls = attr_key ? warm_lookup(PyModule_GetDict(mod), attr_key) : NULL;
        Py_XDECREF(attr_key);
        Py_DECREF(mod);
        if (cls && Py_IS_TYPE(cls, &PyType_Type)) {
            PyTypeObject *tp = (PyTypeObject *)cls;
            if (tp->tp_name && strcmp(tp->tp_name, "itertools.count") == 0 && tp->tp_iternext) {
                uintptr_t fn = (uintptr_t)tp->tp_iternext;
                if (fn >= bindings->runtime->image_low && fn < bindings->runtime->image_high)
                    return cls;
            }
        }
        Py_XDECREF(cls);
        return warm_miss();
    }
    if (warm_is(role, "collections.defaultdict")) {
        PyObject *mod_key = PyUnicode_FromString("_collections");
        if (!mod_key) return NULL;
        PyObject *mod = warm_module(mod_key);
        Py_DECREF(mod_key);
        if (!mod) {
            /* This optional type is used only in exact-type guards. */
            return PyObject_New(PyObject, &PyBaseObject_Type);
        }
        PyObject *attr_key = PyUnicode_FromString("defaultdict");
        PyObject *cls = attr_key ? warm_lookup(PyModule_GetDict(mod), attr_key) : NULL;
        Py_XDECREF(attr_key);
        if (cls && Py_IS_TYPE(cls, &PyType_Type)) {
            PyTypeObject *tp = (PyTypeObject *)cls;
            uintptr_t ctor = (uintptr_t)tp->tp_new;
            if ((tp->tp_flags & Py_TPFLAGS_IMMUTABLETYPE) && tp->tp_base == &PyDict_Type &&
                tp->tp_name && strcmp(tp->tp_name, "collections.defaultdict") == 0 &&
                ctor >= bindings->runtime->image_low && ctor < bindings->runtime->image_high &&
                PyType_GetModule(tp) == mod) {
                Py_DECREF(mod);
                return cls;
            }
        }
        Py_DECREF(mod);
        Py_XDECREF(cls);
        return warm_miss();
    }

    Py_ssize_t next;
    PyObject *module_name = warm_split(role, 0, &next);
    PyObject *result = NULL;
    if (module_name && next >= 0 &&
        (warm_is(module_name, "builtins") || warm_is(module_name, "math"))) {
        PyObject *module = warm_module(module_name);
        if (!module && warm_is(module_name, "math")) {
            Py_DECREF(module_name);
            return PyObject_New(PyObject, &WarmNoArray);
        }
        PyObject *name = PyUnicode_Substring(role, next, PyUnicode_GET_LENGTH(role));
        PyObject *builtin = module && name ? warm_lookup(PyModule_GetDict(module), name) : NULL;
        PyObject *expected = PyDict_GetItemWithError(bindings->builtin_ids, role);
        if (builtin && PyCFunction_CheckExact(builtin) && warm_tuple(expected, 5)) {
            PyObject *actual_module = ((PyCFunctionObject *)builtin)->m_module;
            PyObject *qualname = PyObject_GetAttrString(builtin, "__qualname__");
            if (actual_module && PyUnicode_CheckExact(actual_module) &&
                PyUnicode_Compare(actual_module, module_name) == 0 &&
                qualname && PyUnicode_CheckExact(qualname) && PyUnicode_Compare(qualname, name) == 0) {
                PyObject *identity = cache_builtin_identity(NULL, builtin);
                if (identity && PyObject_RichCompareBool(identity, expected, Py_EQ) == 1)
                    result = Py_NewRef(builtin);
                Py_XDECREF(identity);
            }
            Py_XDECREF(qualname);
        }
        Py_XDECREF(builtin);
        Py_XDECREF(name);
        Py_XDECREF(module);
    }
    Py_XDECREF(module_name);
    return result ? result : warm_miss();
}

static int warm_hex_value(unsigned char value) {
    if (value >= '0' && value <= '9') return value - '0';
    if (value >= 'a' && value <= 'f') return value - 'a' + 10;
    return -1;
}

static PyObject *warm_by_value(WarmRuntime *runtime, PyObject *value) {
    if (!PyUnicode_CheckExact(value) || !PyUnicode_IS_ASCII(value)) return warm_miss();
    const unsigned char *hex = PyUnicode_1BYTE_DATA(value);
    Py_ssize_t size = PyUnicode_GET_LENGTH(value);
    if (size % 2) return warm_miss();
    PyObject *bytes = PyBytes_FromStringAndSize(NULL, size / 2);
    if (!bytes) return NULL;
    char *data = PyBytes_AS_STRING(bytes);
    for (Py_ssize_t i = 0; i < size; i += 2) {
        int high = warm_hex_value(hex[i]), low = warm_hex_value(hex[i+1]);
        if (high < 0 || low < 0) {
            Py_DECREF(bytes);
            return warm_miss();
        }
        data[i / 2] = (char)((high << 4) | low);
    }
    PyObject *object = warm_unmarshal(runtime, data, size / 2);
    Py_DECREF(bytes);
    if (object && !warm_constant(object)) Py_CLEAR(object);
    return object;
}

static PyObject *warm_resolve(WarmBindings *bindings, PyObject *descriptor, int *keep);

static PyObject *warm_dependency(WarmBindings *bindings, PyObject *descriptor) {
    if (!bindings->dependencies) {
        bindings->dependencies = PyDict_New();
        if (!bindings->dependencies) return NULL;
    }
    PyObject *role = PyList_GET_ITEM(descriptor, 0);
    int function_code = warm_is(role, "function-code");
    PyObject *key = NULL;
    if (function_code && warm_list(descriptor, 3)) {
        PyObject *owner = PyList_GET_ITEM(descriptor, 1);
        if (!warm_list(owner, 4)) return NULL;
        PyObject *tuple = PyList_AsTuple(owner);
        key = tuple ? PyTuple_Pack(3, role, tuple, PyList_GET_ITEM(descriptor, 2)) : NULL;
        Py_XDECREF(tuple);
    }
    else if ((warm_is(role, "qualified") && warm_list(descriptor, 4)) ||
             (warm_is(role, "module-dict") && warm_list(descriptor, 2))) {
        key = PyList_AsTuple(descriptor);
    }
    if (!key) return NULL;
    PyObject *result = NULL;
    int found = PyDict_GetItemRef(bindings->dependencies, key, &result);
    if (!found) {
        if (warm_is(role, "qualified")) {
            result = warm_qualified(PyList_GET_ITEM(descriptor, 1), PyList_GET_ITEM(descriptor, 2),
                                    PyList_GET_ITEM(descriptor, 3));
        }
        else if (warm_is(role, "module-dict")) {
            PyObject *module = warm_module(PyList_GET_ITEM(descriptor, 1));
            if (module) {
                result = Py_NewRef(PyModule_GetDict(module));
                Py_DECREF(module);
            }
        }
        else {
            int keep;
            PyObject *owner = warm_resolve(bindings, PyList_GET_ITEM(descriptor, 1), &keep);
            if (owner && PyFunction_Check(owner)) {
                PyObject *code = PyFunction_GET_CODE(owner);
                if (warm_code_matches(code, PyList_GET_ITEM(descriptor, 2))) result = Py_NewRef(code);
            }
            Py_XDECREF(owner);
        }
        if (result && PyDict_SetItem(bindings->dependencies, key, result) < 0) Py_CLEAR(result);
    }
    Py_DECREF(key);
    return result;
}

static PyObject *warm_tuple_item(PyObject *tuple, PyObject *key) {
    if (!PyTuple_CheckExact(tuple) || !PyLong_CheckExact(key)) return NULL;
    Py_ssize_t index = PyLong_AsSsize_t(key);
    if (index < 0 || index >= PyTuple_GET_SIZE(tuple)) return NULL;
    return PyTuple_GET_ITEM(tuple, index);
}

static PyObject *warm_code_item(WarmBindings *bindings, PyObject *descriptor, int *keep, int name) {
    PyObject *owner = warm_resolve(bindings, PyList_GET_ITEM(descriptor, 1), keep);
    if (!owner) return NULL;
    PyObject *result = NULL, *key = PyList_GET_ITEM(descriptor, 2);
    if (PyCode_Check(owner)) {
        PyCodeObject *code = (PyCodeObject *)owner;
        if (name) {
            result = warm_tuple_item(code->co_names, key);
        }
        else if (PyList_CheckExact(key)) {
            result = code->co_consts;
            for (Py_ssize_t i = 0; result && i < PyList_GET_SIZE(key); i++)
                result = warm_tuple_item(result, PyList_GET_ITEM(key, i));
        }
    }
    Py_XINCREF(result);
    Py_DECREF(owner);
    return result;
}

static PyObject *warm_resolve(WarmBindings *bindings, PyObject *descriptor, int *keep) {
    if (!PyList_CheckExact(descriptor) || PyList_GET_SIZE(descriptor) == 0 ||
        Py_EnterRecursiveCall(" while resolving a typed cache binding")) return NULL;

    PyObject *role = PyList_GET_ITEM(descriptor, 0), *object = NULL;
    *keep = 0;
    if (warm_list(descriptor, 1)) {
        if (warm_is(role, "code")) object = Py_NewRef((PyObject *)bindings->code);
        else if (warm_is(role, "globals")) object = Py_NewRef(bindings->function->func_globals);
        else if (warm_is(role, "builtins")) object = Py_NewRef(bindings->function->func_builtins);
    }
    else if (warm_is(role, "runtime") && warm_list(descriptor, 2)) {
        *keep = 1;
        object = warm_runtime_object(bindings, PyList_GET_ITEM(descriptor, 1));
    }
    else if (warm_is(role, "qualified") || warm_is(role, "module-dict") || warm_is(role, "function-code")) {
        *keep = 1;
        object = warm_dependency(bindings, descriptor);
    }
    else if (warm_list(descriptor, 3) && (warm_is(role, "name") || warm_is(role, "constant"))) {
        object = warm_code_item(bindings, descriptor, keep, warm_is(role, "name"));
    }
    else if (warm_is(role, "value") && warm_list(descriptor, 2)) {
        *keep = 1;
        object = warm_by_value(bindings->runtime, PyList_GET_ITEM(descriptor, 1));
    }
    Py_LeaveRecursiveCall();
    return object;
}

static int warm_aliases(WarmBindings *bindings, PyObject *aliases, Py_ssize_t start, uintptr_t address) {
    if (!PyList_CheckExact(aliases) || PyList_GET_SIZE(aliases) == 0) return 0;
    for (Py_ssize_t i = start; i < PyList_GET_SIZE(aliases); i++) {
        int keep;
        PyObject *object = warm_resolve(bindings, PyList_GET_ITEM(aliases, i), &keep);
        int same = object && (uintptr_t)object == address;
        Py_XDECREF(object);
        if (!same) return 0;
    }
    return 1;
}

static int warm_static_anchors(WarmBindings *bindings, PyObject *anchors) {
    uintptr_t low = bindings->runtime->image_low, high = bindings->runtime->image_high;
    Py_ssize_t position = 0;
    PyObject *key, *aliases;
    while (PyDict_Next(anchors, &position, &key, &aliases)) {
        if (!PyUnicode_CheckExact(key)) return 0;
        PyObject *number = PyLong_FromUnicodeObject(key, 10);
        if (!number) return 0;
        unsigned long long offset = PyLong_AsUnsignedLongLong(number);
        Py_DECREF(number);
        if (offset >= high - low || !warm_aliases(bindings, aliases, 0, low + (uintptr_t)offset)) return 0;
    }
    return 1;
}

/* Each warm_load unmarshals a private descriptor table. Replace values in
   that table only after all aliases agree. Its keys never change, so the
   existing hash index remains valid for PyDict_Next and symbol lookup. */
static int warm_relocations(WarmBindings *bindings, PyObject *objects, PyObject *keepalive) {
    uintptr_t local[8];
    Py_ssize_t position = 0, count = 0;
    PyObject *name, *aliases, *seen = NULL;
    if (PyDict_GET_SIZE(objects) > Py_ARRAY_LENGTH(local)) {
        seen = PySet_New(NULL);
        if (!seen) return 0;
    }
    int valid = 1;
    while (valid && PyDict_Next(objects, &position, &name, &aliases)) {
        if ((!seen && count >= Py_ARRAY_LENGTH(local)) || !PyUnicode_CheckExact(name) ||
            !PyList_CheckExact(aliases) || !PyList_GET_SIZE(aliases)) {
            valid = 0;
            break;
        }
        int keep;
        PyObject *object = warm_resolve(bindings, PyList_GET_ITEM(aliases, 0), &keep);
        uintptr_t pointer = (uintptr_t)object;
        valid = object && (pointer < bindings->runtime->image_low || pointer >= bindings->runtime->image_high) &&
                warm_aliases(bindings, aliases, 1, pointer);
        if (valid && !seen) {
            for (Py_ssize_t i = 0; i < count; ++i)
                if (local[i] == pointer) valid = 0;
            local[count] = pointer;
        }
        PyObject *address = valid ? PyLong_FromVoidPtr(object) : NULL;
        valid = address && (!seen || (PySet_Add(seen, address) == 0 && PySet_GET_SIZE(seen) == count + 1)) &&
                PyDict_SetItem(objects, name, address) == 0 &&
                (!keep || PyList_Append(keepalive, object) == 0);
        ++count;
        Py_XDECREF(address);
        Py_XDECREF(object);
    }
    Py_XDECREF(seen);
    return valid;
}

/* Use the frame provider's native key space. Only symbols actually linked
   need a fully qualified entry in the session's export cache. */
static PyObject *warm_export(WarmRuntime *runtime, PyObject *name) {
    static const char prefix[] = "rc_ir_frame_";
    Py_ssize_t length = PyUnicode_GET_LENGTH(name);
    if (PyUnicode_IS_ASCII(name) && length > (Py_ssize_t)sizeof(prefix) - 1 &&
        !memcmp(PyUnicode_1BYTE_DATA(name), prefix, sizeof(prefix) - 1)) {
        PyObject *key = PyUnicode_Substring(name, sizeof(prefix) - 1, length);
        if (!key) return NULL;
        PyObject *helper = NULL;
        int found = PyDict_GetItemRef(runtime->helpers, key, &helper);
        Py_DECREF(key);
        if (found != 0) return helper;
    }
    PyObject *base = PyDict_GetItemString(runtime->addresses, "rpdll_base");
    PyObject *args = PyTuple_Pack(2, base, name);
    PyObject *address = args ? cache_export(NULL, args) : NULL;
    Py_XDECREF(args);
    return address;
}

static PyObject *warm_addresses(WarmRuntime *runtime, PyObject *names, PyObject *resolved) {
    PyObject *addresses = PyTuple_New(PyTuple_GET_SIZE(names));
    if (!addresses) return NULL;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(names); i++) {
        PyObject *name = PyTuple_GET_ITEM(names, i);
        if (!PyUnicode_CheckExact(name)) goto invalid;
        PyObject *address = PyDict_GetItemWithError(resolved, name);
        if (!address) address = PyDict_GetItemWithError(runtime->addresses, name);
        if (address) {
            Py_INCREF(address);
        }
        else {
            address = warm_export(runtime, name);
            if (address && PyDict_SetItem(runtime->addresses, name, address) < 0) Py_CLEAR(address);
        }
        if (!address) goto invalid;
        PyTuple_SET_ITEM(addresses, i, address);
    }
    return addresses;
invalid:
    Py_DECREF(addresses);
    return NULL;
}

static PyObject *warm_link(WarmRuntime *runtime, PyObject *function, PyCodeObject *code, PyObject *payload) {
    if (!warm_tuple(payload, 9)) return warm_miss();
    PyObject *const *items = &PyTuple_GET_ITEM(payload, 0);
    PyObject *body = items[0], *text_size = items[1], *image = items[2], *local = items[3], *external = items[4];
    PyObject *names = items[5], *objects = items[6], *anchors = items[7], *builtins = items[8];
    if (!PyLong_CheckExact(body) || !PyLong_CheckExact(text_size) ||
        !(PyBytes_CheckExact(image) || warm_tuple(image, 2)) ||
        !PyBytes_CheckExact(local) || !PyBytes_CheckExact(external) || !PyTuple_CheckExact(names) ||
        !PyDict_CheckExact(objects) || !PyDict_CheckExact(anchors) || !PyDict_CheckExact(builtins))
        return warm_miss();

    PyTime_t start = warm_now();
    WarmBindings bindings = {runtime, (PyFunctionObject *)function, code, builtins, NULL};
    PyObject *keepalive = PyList_New(0), *addresses = NULL;
    if (keepalive && warm_static_anchors(&bindings, anchors) &&
        warm_relocations(&bindings, objects, keepalive))
        addresses = warm_addresses(runtime, names, objects);
    Py_XDECREF(bindings.dependencies);
    runtime->resolve_ns += warm_now() - start;

    PyObject *result = NULL;
    if (addresses) {
        start = warm_now();
        PyObject *args = PyTuple_Pack(6, text_size, body, image, local, external, addresses);
        PyObject *mapped = args ? map_cache_image(NULL, args) : NULL;
        Py_XDECREF(args);
        if (mapped) {
            result = PyTuple_Pack(3, PyTuple_GET_ITEM(mapped, 0), PyTuple_GET_ITEM(mapped, 1), keepalive);
            Py_DECREF(mapped);
        }
        runtime->map_ns += warm_now() - start;
    }
    Py_XDECREF(addresses);
    Py_XDECREF(keepalive);
    return result;
}
