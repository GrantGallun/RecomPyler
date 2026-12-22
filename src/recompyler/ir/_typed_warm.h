/* Typed-module format 3. Shared with typed_loader.py and typed_cache.py.
   Included by _fork_entry_native.c to reuse its guarded entry and mapper. */

enum { WARM_HASH_SIZE = 32, WARM_HEADER_SIZE = 4 + WARM_HASH_SIZE };

typedef struct {
    PyObject *loads, *load_keywords, *frames, *helpers, *addresses, *signature;
    uintptr_t image_low, image_high;
    int tried;
    unsigned long long registered, loaded, functions_loaded, rejected;
    PyTime_t hook_ns, pack_ns, signature_ns, register_ns;
    PyTime_t load_ns, code_ns, payload_ns, checksum_ns, resolve_ns, map_ns, close_ns;
} WarmRuntime;

typedef struct {
    PyObject *runtime_owner;
    const char *view, *payload;
    Py_ssize_t size, payload_size;
} WarmPack;

typedef struct {
    PyObject *pack_owner, *function_ref, *root_ref, *code_ref;
    PyObject *expected_root, *expected_code;
    int valid, loaded;
} WarmGroup;

static PyTypeObject WarmFloatList = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir._typed_cache_bindings._ShadowFloatList",
    .tp_basicsize = sizeof(PyObject),
    .tp_flags = Py_TPFLAGS_DEFAULT,
};

static PyTypeObject WarmIntList = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir._typed_cache_bindings._ShadowIntList",
    .tp_basicsize = sizeof(PyObject),
    .tp_flags = Py_TPFLAGS_DEFAULT,
};

static PyTypeObject WarmNoArray = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir._typed_cache_bindings._NoArrayType",
    .tp_basicsize = sizeof(PyObject),
    .tp_flags = Py_TPFLAGS_DEFAULT,
};

static int warm_init_types(PyObject *module) {
    return PyModule_AddType(module, &WarmFloatList) < 0 ||
           PyModule_AddType(module, &WarmIntList) < 0 ||
           PyType_Ready(&WarmNoArray) < 0 ? -1 : 0;
}

static PyTime_t warm_now(void) {
    PyTime_t time = 0;
    (void)PyTime_PerfCounterRaw(&time);
    return time;
}

static int warm_tuple(PyObject *value, Py_ssize_t size) {
    return value && PyTuple_CheckExact(value) && PyTuple_GET_SIZE(value) == size;
}

static int warm_is(PyObject *value, const char *text) {
    return PyUnicode_CheckExact(value) && PyUnicode_CompareWithASCIIString(value, text) == 0;
}

static PyObject *warm_miss(void) {
    PyErr_SetString(PyExc_ValueError, "incompatible typed cache entry");
    return NULL;
}

static int warm_sha256(const char *data, Py_ssize_t size, unsigned char *digest) {
    return size >= 0 && size <= ULONG_MAX &&
           BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, (PUCHAR)data, (ULONG)size,
                      digest, WARM_HASH_SIZE) == 0;
}

static int warm_hash_matches(const char *data, Py_ssize_t size, const char *expected) {
    unsigned char digest[WARM_HASH_SIZE];
    return warm_sha256(data, size, digest) && !memcmp(digest, expected, sizeof(digest));
}

/* Trusted local packs use CRC32C with SSE4.2 for large payloads. Preserve
   SHA-256 support for packs made on machines without the instruction. */
#ifdef _M_X64
static int warm_has_crc32c(void) {
    /* CPUID serializes execution. Share its result across payloads and
       sessions, including the negative result on pre-SSE4.2 hosts. */
    static volatile LONG support;
    LONG known = InterlockedCompareExchange(&support, 0, 0);
    if (!known) {
        int registers[4];
        __cpuid(registers, 1);
        known = (registers[2] & (1 << 20)) ? 1 : -1;
        InterlockedExchange(&support, known);
    }
    return known > 0;
}

static uint32_t warm_crc32c(const char *data, Py_ssize_t size) {
    uint64_t crc = UINT32_MAX;
    while (size >= (Py_ssize_t)sizeof(uint64_t)) {
        uint64_t word;
        memcpy(&word, data, sizeof(word));
        crc = _mm_crc32_u64(crc, word);
        data += sizeof(word);
        size -= sizeof(word);
    }
    for (Py_ssize_t i = 0; i < size; i++)
        crc = _mm_crc32_u8((uint32_t)crc, (unsigned char)data[i]);
    return (uint32_t)crc ^ UINT32_MAX;
}
#endif

static int warm_payload_matches(const char *data, Py_ssize_t size, PyObject *expected) {
    if (!PyBytes_CheckExact(expected)) return 0;
    Py_ssize_t length = PyBytes_GET_SIZE(expected);
#ifdef _M_X64
    if (length == sizeof(uint32_t) && warm_has_crc32c()) {
        uint32_t crc = warm_crc32c(data, size), stored;
        memcpy(&stored, PyBytes_AS_STRING(expected), sizeof(stored));
        return crc == stored;
    }
#endif
    return length == WARM_HASH_SIZE && warm_hash_matches(data, size, PyBytes_AS_STRING(expected));
}

static PyObject *warm_payload_digest(PyObject *module, PyObject *payload) {
    if (!PyBytes_CheckExact(payload)) {
        PyErr_SetString(PyExc_TypeError, "an exact payload byte string is required");
        return NULL;
    }
    const char *data = PyBytes_AS_STRING(payload);
    Py_ssize_t size = PyBytes_GET_SIZE(payload);
#ifdef _M_X64
    if (warm_has_crc32c()) {
        uint32_t crc = warm_crc32c(data, size);
        return PyBytes_FromStringAndSize((const char *)&crc, sizeof(crc));
    }
#endif
    unsigned char digest[WARM_HASH_SIZE];
    if (!warm_sha256(data, size, digest)) return warm_miss();
    return PyBytes_FromStringAndSize((const char *)digest, sizeof(digest));
}

static void warm_hex(const unsigned char *data, Py_ssize_t size, char *text) {
    static const char digits[] = "0123456789abcdef";
    for (Py_ssize_t i = 0; i < size; i++) {
        text[2*i] = digits[data[i] >> 4];
        text[2*i+1] = digits[data[i] & 15];
    }
}

static PyObject *warm_unmarshal(WarmRuntime *runtime, const char *data, Py_ssize_t size) {
    /* The exact builtin consumes the borrowed, read-only view synchronously. */
    PyObject *view = PyMemoryView_FromMemory((char *)data, size, PyBUF_READ);
    if (!view) return NULL;
    PyObject *args[] = {view, Py_False};
    PyObject *result = PyObject_Vectorcall(runtime->loads, args, 1, runtime->load_keywords);
    Py_DECREF(view);
    return result;
}

static void warm_runtime_free(PyObject *owner) {
    WarmRuntime *runtime = PyCapsule_GetPointer(owner, "typed_cache.runtime");
    Py_XDECREF(runtime->loads);
    Py_XDECREF(runtime->load_keywords);
    Py_XDECREF(runtime->frames);
    Py_XDECREF(runtime->helpers);
    Py_XDECREF(runtime->addresses);
    Py_XDECREF(runtime->signature);
    PyMem_Free(runtime);
}

static void warm_pack_free(PyObject *owner) {
    WarmPack *pack = PyCapsule_GetPointer(owner, "typed_cache.pack");
    if (pack->view) UnmapViewOfFile(pack->view);
    Py_DECREF(pack->runtime_owner);
    PyMem_Free(pack);
}

static void warm_group_free(PyObject *owner) {
    WarmGroup *group = PyCapsule_GetPointer(owner, "typed_cache.group");
    Py_XDECREF(group->function_ref);
    Py_XDECREF(group->root_ref);
    Py_XDECREF(group->code_ref);
    Py_DECREF(group->expected_root);
    Py_DECREF(group->expected_code);
    Py_DECREF(group->pack_owner);
    PyMem_Free(group);
}

static PyObject *warm_group_new(PyObject *pack, PyObject *function, PyObject *root,
                                PyObject *code, PyObject *expected_root, PyObject *expected_code) {
    WarmGroup *group = PyMem_Calloc(1, sizeof(*group));
    if (!group) return PyErr_NoMemory();
    PyObject *owner = PyCapsule_New(group, "typed_cache.group", warm_group_free);
    if (!owner) {
        PyMem_Free(group);
        return NULL;
    }
    group->pack_owner = Py_NewRef(pack);
    group->expected_root = Py_NewRef(expected_root);
    group->expected_code = Py_NewRef(expected_code);
    group->function_ref = PyWeakref_NewRef(function, NULL);
    group->root_ref = PyWeakref_NewRef(root, NULL);
    group->code_ref = PyWeakref_NewRef(code, NULL);
    if (!group->function_ref || !group->root_ref || !group->code_ref) {
        Py_DECREF(owner);
        return NULL;
    }
    return owner;
}

#include "_typed_warm_bindings.h"

static PyObject *warm_load(PyObject *context, PyObject *unused) {
    WarmGroup *group = PyCapsule_GetPointer(PyTuple_GET_ITEM(context, 0), "typed_cache.group");
    WarmPack *pack = PyCapsule_GetPointer(group->pack_owner, "typed_cache.pack");
    WarmRuntime *runtime = PyCapsule_GetPointer(pack->runtime_owner, "typed_cache.runtime");
    PyTime_t start = warm_now(), stage = start;
    PyObject *result = NULL, *payload = NULL;
    PyObject *function = Py_NewRef(PyWeakref_GET_OBJECT(group->function_ref));
    PyObject *root = Py_NewRef(PyWeakref_GET_OBJECT(group->root_ref));
    PyObject *code = Py_NewRef(PyWeakref_GET_OBJECT(group->code_ref));
    if (function != Py_None && root != Py_None && code != Py_None &&
        PyFunction_GET_CODE(function) == root && group->valid >= 0) {
        if (!group->valid) {
            group->valid = warm_code_matches(root, group->expected_root) &&
                           (root == code || warm_code_matches(code, group->expected_code)) ? 1 : -1;
        }
    }
    else {
        group->valid = -1;
    }
    runtime->code_ns += warm_now() - stage;
    if (group->valid < 0) goto done;

    stage = warm_now();
    PyObject *record = PyTuple_GET_ITEM(context, 1);
    if (warm_tuple(record, 3)) {
        PyObject *offset = PyTuple_GET_ITEM(record, 0), *size = PyTuple_GET_ITEM(record, 1);
        PyObject *expected = PyTuple_GET_ITEM(record, 2);
        if (PyLong_CheckExact(offset) && PyLong_CheckExact(size)) {
            Py_ssize_t position = PyLong_AsSsize_t(offset), length = PyLong_AsSsize_t(size);
            if (position >= 0 && length > 0 && position <= pack->payload_size &&
                length <= pack->payload_size - position) {
                PyTime_t checksum_start = warm_now();
                int intact = warm_payload_matches(pack->payload + position, length, expected);
                runtime->checksum_ns += warm_now() - checksum_start;
                if (intact) payload = warm_unmarshal(runtime, pack->payload + position, length);
            }
        }
    }
    runtime->payload_ns += warm_now() - stage;
    if (payload) result = warm_link(runtime, function, (PyCodeObject *)code, payload);
done:
    Py_DECREF(code);
    Py_DECREF(root);
    Py_DECREF(function);
    Py_XDECREF(payload);
    runtime->load_ns += warm_now() - start;
    if (!result) {
        runtime->rejected++;
        /* Operations here take exact builtins with audit hooks barred by
           load_entry. There are no application callbacks to intercept. */
        PyErr_Clear();
        Py_RETURN_NONE;
    }
    if (!group->loaded) {
        group->loaded = 1;
        runtime->functions_loaded++;
    }
    runtime->loaded++;
    return result;
}

static PyMethodDef warm_load_method = {"_load_typed_image", warm_load, METH_NOARGS, NULL};

static int warm_file_view(PyObject *path, const char **view, Py_ssize_t *size) {
    wchar_t *filename = PyUnicode_AsWideCharString(path, NULL);
    if (!filename) return 0;
    HANDLE file = CreateFileW(filename, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                              NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    PyMem_Free(filename);
    if (file == INVALID_HANDLE_VALUE) return 0;
    LARGE_INTEGER length;
    HANDLE mapping = NULL;
    if (GetFileSizeEx(file, &length) && length.QuadPart > 0 && length.QuadPart <= ULONG_MAX)
        mapping = CreateFileMappingW(file, NULL, PAGE_READONLY, 0, 0, NULL);
    *view = mapping ? MapViewOfFile(mapping, FILE_MAP_READ, 0, 0, 0) : NULL;
    if (mapping) CloseHandle(mapping);
    CloseHandle(file);
    if (!*view) return 0;
    *size = (Py_ssize_t)length.QuadPart;
    return 1;
}

static int warm_runtime_prepare(WarmRuntime *runtime) {
    if (runtime->tried) return runtime->signature != NULL;
    runtime->tried = 1;
    PyTime_t start = warm_now();
    PyObject *image = python_image(NULL, NULL);
    PyObject *signature = image && image != Py_None ? warm_signature(image, 1, NULL) : NULL;
    if (signature) {
        runtime->image_low = (uintptr_t)PyLong_AsVoidPtr(PyTuple_GET_ITEM(image, 1));
        runtime->image_high = (uintptr_t)PyLong_AsVoidPtr(PyTuple_GET_ITEM(image, 2));
        if (!PyErr_Occurred()) runtime->signature = Py_NewRef(signature);
    }
    Py_XDECREF(signature);
    Py_XDECREF(image);
    runtime->signature_ns += warm_now() - start;
    return runtime->signature != NULL;
}

PyObject *rc_warm_frame_addresses(void);

static int warm_prepare_addresses(WarmRuntime *runtime, PyObject *adapter) {
    if (runtime->addresses) return 1;
    PyTime_t start = warm_now();
    PyObject *frames = rc_warm_frame_addresses();
    PyObject *addresses = frames ? PyDict_New() : NULL;
    if (addresses) {
        PyObject *base = PyLong_FromVoidPtr((void *)runtime->image_low);
        if (base && PyDict_SetItemString(addresses, "rpdll_base", base) == 0) {
            runtime->addresses = Py_NewRef(addresses);
            runtime->helpers = Py_NewRef(frames);
            runtime->frames = Py_NewRef(adapter);  /* Owns the linked helper addresses. */
        }
        Py_XDECREF(base);
    }
    Py_XDECREF(addresses);
    Py_XDECREF(frames);
    runtime->signature_ns += warm_now() - start;
    return runtime->addresses != NULL;
}

typedef struct {
    PyObject_HEAD
    PyObject *names, *directory, *adapter, *runtime_owner, *handles, *excluded;
    PyObject *path_finder, *source_loader, *sourceless_loader;
    PyObject *main_globals, *main_name, *main_pack, *main_index;
    int closed, main_watcher;
} WarmSession;

typedef struct {
    PyObject_HEAD
    WarmSession *session;
    PyObject *original;
} WarmLoader;

static PyObject *warm_map_pack(WarmSession *session, PyObject *name) {
    Py_ssize_t length;
    const char *utf8 = PyUnicode_AsUTF8AndSize(name, &length);
    unsigned char digest[WARM_HASH_SIZE];
    if (!utf8 || !warm_sha256(utf8, length, digest)) return NULL;
    char filename[2*WARM_HASH_SIZE + 1] = {0};
    warm_hex(digest, sizeof(digest), filename);
    PyObject *path = PyUnicode_FromFormat("%U\\%s.typed-module", session->directory, filename);
    if (!path) return NULL;
    WarmPack *pack = PyMem_Calloc(1, sizeof(*pack));
    if (!pack) {
        Py_DECREF(path);
        return PyErr_NoMemory();
    }
    PyObject *owner = PyCapsule_New(pack, "typed_cache.pack", warm_pack_free);
    if (!owner) {
        PyMem_Free(pack);
        Py_DECREF(path);
        return NULL;
    }
    pack->runtime_owner = Py_NewRef(session->runtime_owner);
    int opened = warm_file_view(path, &pack->view, &pack->size);
    Py_DECREF(path);
    if (!opened) {
        Py_DECREF(owner);
        return NULL;
    }
    return owner;
}

static PyObject *warm_index(WarmSession *session, PyObject *name, WarmPack *pack) {
    WarmRuntime *runtime = PyCapsule_GetPointer(pack->runtime_owner, "typed_cache.runtime");
    if (pack->size <= WARM_HEADER_SIZE) return NULL;
    uint32_t size;
    memcpy(&size, pack->view, sizeof(size));
    if (!size || size > pack->size - WARM_HEADER_SIZE ||
        !warm_hash_matches(pack->view + WARM_HEADER_SIZE, size, pack->view + 4)) return NULL;
    PyObject *header = warm_unmarshal(runtime, pack->view + WARM_HEADER_SIZE, size);
    if (!header) return NULL;
    PyObject *result = NULL;
    pack->payload = pack->view + WARM_HEADER_SIZE + size;
    pack->payload_size = pack->size - WARM_HEADER_SIZE - size;
    if (warm_tuple(header, 4)) {
        PyObject *signature = PyTuple_GET_ITEM(header, 0), *module = PyTuple_GET_ITEM(header, 1);
        PyObject *payload_size = PyTuple_GET_ITEM(header, 2), *index = PyTuple_GET_ITEM(header, 3);
        if (warm_tuple(signature, 7) && PyUnicode_CheckExact(module) && PyLong_CheckExact(payload_size) &&
            PyDict_CheckExact(index) && PyDict_Size(index) &&
            PyUnicode_Compare(name, module) == 0 && PyLong_AsSsize_t(payload_size) == pack->payload_size &&
            warm_runtime_prepare(runtime) &&
            PyObject_RichCompareBool(signature, runtime->signature, Py_EQ) == 1 &&
            warm_prepare_addresses(runtime, session->adapter)) {
            result = Py_NewRef(index);
        }
    }
    Py_DECREF(header);
    return result;
}

static PyObject *warm_nested_code(PyObject *root, PyObject *path) {
    if (!PyTuple_CheckExact(path)) return NULL;
    PyObject *code = root;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(path); i++) {
        PyObject *item = PyTuple_GET_ITEM(path, i);
        if (!PyLong_CheckExact(item)) return NULL;
        Py_ssize_t index = PyLong_AsSsize_t(item);
        PyObject *constants = ((PyCodeObject *)code)->co_consts;
        if (index < 0 || index >= PyTuple_GET_SIZE(constants)) return NULL;
        code = PyTuple_GET_ITEM(constants, index);
        if (!PyCode_Check(code)) return NULL;
    }
    return code;
}

static PyObject *warm_table(PyObject *group, PyObject *entries, PyObject **backedge) {
    if (!PyTuple_CheckExact(entries) || !PyTuple_GET_SIZE(entries)) return NULL;
    PyObject *table = PyTuple_New(PyTuple_GET_SIZE(entries));
    if (!table) return NULL;
    Py_ssize_t backedges = 0;
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(entries); i++) {
        PyObject *entry = PyTuple_GET_ITEM(entries, i);
        if (!warm_tuple(entry, 3)) goto invalid;
        PyObject *event = PyTuple_GET_ITEM(entry, 0), *pc = PyTuple_GET_ITEM(entry, 1);
        if (!PyLong_CheckExact(event) || !PyLong_CheckExact(pc)) goto invalid;
        if (PyLong_AsLong(event) == Py_RP_BACKEDGE) {
            backedges++;
            *backedge = pc;
        }
        PyObject *context = PyTuple_Pack(2, group, PyTuple_GET_ITEM(entry, 2));
        PyObject *loader = context ? PyCFunction_New(&warm_load_method, context) : NULL;
        Py_XDECREF(context);
        PyObject *item = loader ? PyTuple_Pack(4, pc, Py_None, loader, event) : NULL;
        Py_XDECREF(loader);
        if (!item) goto invalid;
        PyTuple_SET_ITEM(table, i, item);
    }
    if (backedges != 1) *backedge = NULL;
    return table;
invalid:
    Py_DECREF(table);
    return NULL;
}

static void warm_install_group(WarmSession *session, WarmRuntime *runtime, PyObject *pack,
                               PyObject *function, PyObject *root, PyObject *digest, PyObject *recipe) {
    if (session->closed || !warm_tuple(recipe, 4)) return;
    PyObject *path = PyTuple_GET_ITEM(recipe, 0), *expected = PyTuple_GET_ITEM(recipe, 1);
    PyObject *entries = PyTuple_GET_ITEM(recipe, 2), *direct = PyTuple_GET_ITEM(recipe, 3);
    PyObject *code = warm_nested_code(root, path);
    if (!code || !PyUnicode_CheckExact(expected) || !PyBool_Check(direct)) return;
    PyObject *observer = PyDict_GetItemString(runtime->helpers, "observers_active");
    if (!observer) return;
    PyObject *group = warm_group_new(pack, function, root, code, digest, expected), *backedge = NULL;
    PyObject *table = group ? warm_table(group, entries, &backedge) : NULL;
    Py_XDECREF(group);
    if (!table) return;
    PyObject *args = PyTuple_Pack(10, function, code, table, observer, runtime->frames,
                                  Py_False, Py_True, code == root ? Py_False : Py_True, Py_True, direct);
    Py_DECREF(table);
    PyObject *handle = args ? install(NULL, args) : NULL;
    Py_XDECREF(args);
    if (!handle) return;
    if (backedge) {
        PyObject *result = PyObject_CallMethod(handle, "restrict_backedge", "O", backedge);
        if (!result && !PyErr_ExceptionMatches(PyExc_AttributeError)) goto close;
        PyErr_Clear();
        Py_XDECREF(result);
    }
    // Closing a retired handle clears handle.owner. Retain the entry counters
    // for diagnostics without keeping the dispatch hook installed.
    PyObject *owner = PyObject_GetAttrString(handle, "owner");
    if (!owner) goto close;
    if (!Py_IS_TYPE(owner, &ForkOwner_Type)) { Py_DECREF(owner); goto close; }
    ForkOwner *native = (ForkOwner *)owner;
    native->warm_handle_ref = PyWeakref_NewRef(handle, NULL);
    PyObject *pair = native->warm_handle_ref ? PyTuple_Pack(2, handle, owner) : NULL;
    Py_DECREF(owner);
    if (!pair) goto close;
    int added = !session->closed && PyList_Append(session->handles, pair) == 0;
    Py_DECREF(pair);
    if (!added) goto close;
    runtime->registered++;
    Py_DECREF(handle);
    return;
close:
    PyErr_Clear();
    PyUnstable_RPNative_Close(handle);
    Py_DECREF(handle);
}

static void warm_install_function(WarmSession *session, WarmRuntime *runtime, PyObject *pack,
                                  PyObject *index, PyObject *function, PyObject *seen) {
    PyCodeObject *root = (PyCodeObject *)Py_NewRef(PyFunction_GET_CODE(function));
    PyObject *selector = Py_BuildValue("(Oi)", root->co_qualname, root->co_firstlineno);
    PyObject *record = selector ? PyDict_GetItemWithError(index, selector) : NULL;
    if (record && warm_tuple(record, 2) &&
        (!seen || (PySet_Contains(seen, function) == 0 && PySet_Add(seen, function) == 0))) {
        PyObject *expected = PyTuple_GET_ITEM(record, 0), *groups = PyTuple_GET_ITEM(record, 1);
        if (PyUnicode_CheckExact(expected) && PyTuple_CheckExact(groups)) {
            /* Offline tuning can skip this root and its nested code objects.
               Preserve the original pack and all guards for other entries. */
            if (session->excluded && PySet_Contains(session->excluded, expected) != 0) {
                Py_DECREF(selector);
                Py_DECREF(root);
                return;
            }
            for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(groups); i++) {
                warm_install_group(session, runtime, pack, function, (PyObject *)root,
                                   expected, PyTuple_GET_ITEM(groups, i));
                PyErr_Clear();
            }
        }
    }
    Py_XDECREF(selector);
    Py_DECREF(root);
}

static void warm_scan_function(WarmSession *session, WarmRuntime *runtime, PyObject *pack,
                               PyObject *index, PyObject *function, PyObject *name, PyObject *seen) {
    if (PyFunction_Check(function)) {
        PyFunctionObject *func = (PyFunctionObject *)function;
        if (func->func_module && PyUnicode_CheckExact(func->func_module) &&
            PyUnicode_Compare(func->func_module, name) == 0) {
            warm_install_function(session, runtime, pack, index, function, seen);
        }
    }
    PyErr_Clear();
}

static void warm_scan(WarmSession *session, WarmRuntime *runtime, PyObject *pack, PyObject *index,
                      PyObject *dict, PyObject *name, PyObject *seen, int in_class) {
    PyObject *values = PyDict_Values(dict);
    if (!values) return;
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(values); i++) {
        PyObject *value = PyList_GET_ITEM(values, i);
        if (PyType_Check(value) && !in_class) {
            PyObject *attributes = PyType_GetDict((PyTypeObject *)value);
            if (attributes) {
                warm_scan(session, runtime, pack, index, attributes, name, seen, 1);
                Py_DECREF(attributes);
            }
            continue;
        }
        PyObject *function = Py_IS_TYPE(value, &PyStaticMethod_Type) ||
                             Py_IS_TYPE(value, &PyClassMethod_Type) ?
                             PyObject_GetAttrString(value, "__func__") : Py_NewRef(value);
        if (!function) {
            PyErr_Clear();
            continue;
        }
        if (Py_IS_TYPE(function, &PyProperty_Type)) {
            static const char *accessors[] = {"fget", "fset", "fdel"};
            for (size_t j = 0; j < Py_ARRAY_LENGTH(accessors); j++) {
                PyObject *accessor = PyObject_GetAttrString(function, accessors[j]);
                if (accessor) {
                    warm_scan_function(session, runtime, pack, index, accessor, name, seen);
                    Py_DECREF(accessor);
                }
                else PyErr_Clear();
            }
        }
        else warm_scan_function(session, runtime, pack, index, function, name, seen);
        Py_DECREF(function);
    }
    Py_DECREF(values);
}

static int warm_can_read(WarmRuntime *runtime) {
    PyThreadState *thread = PyThreadState_Get();
    return runtime->loads && !thread->interp->audit_hooks && !thread->interp->runtime->audit_hooks.head;
}

static PyObject *warm_read_pack(WarmSession *session, WarmRuntime *runtime, PyObject *name,
                                PyObject **owner) {
    PyTime_t start = warm_now(), signature_before = runtime->signature_ns;
    PyObject *mapped = warm_map_pack(session, name), *index = NULL;
    if (mapped) {
        WarmPack *pack = PyCapsule_GetPointer(mapped, "typed_cache.pack");
        index = warm_index(session, name, pack);
        if (session->closed) Py_CLEAR(index);
        if (index) *owner = mapped;
        else Py_DECREF(mapped);
    }
    runtime->pack_ns += warm_now() - start - (runtime->signature_ns - signature_before);
    return index;
}

static int warm_register(WarmSession *session, PyObject *module, PyObject *name) {
    if (session->closed || !PyModule_CheckExact(module)) return 0;
    WarmRuntime *runtime = PyCapsule_GetPointer(session->runtime_owner, "typed_cache.runtime");
    if (!warm_can_read(runtime)) return 0;
    PyObject *owner = NULL, *index = warm_read_pack(session, runtime, name, &owner);
    PyTime_t stage = warm_now();
    if (index && !session->closed) {
        /* Use one validated snapshot for existing and future definitions.
           The watcher still verifies the live code and each payload on use. */
        if (!session->main_pack && warm_is(name, "__main__")) {
            session->main_pack = Py_NewRef(owner);
            session->main_index = Py_NewRef(index);
        }
        PyObject *seen = PySet_New(NULL);
        if (seen) {
            warm_scan(session, runtime, owner, index, PyModule_GetDict(module), name, seen, 0);
            Py_DECREF(seen);
        }
    }
    Py_XDECREF(index);
    Py_XDECREF(owner);
    runtime->register_ns += warm_now() - stage;
    if (PyErr_Occurred() &&
        !PyErr_ExceptionMatches(PyExc_ImportError) && !PyErr_ExceptionMatches(PyExc_OSError) &&
        !PyErr_ExceptionMatches(PyExc_AttributeError) && !PyErr_ExceptionMatches(PyExc_EOFError) &&
        !PyErr_ExceptionMatches(PyExc_LookupError) && !PyErr_ExceptionMatches(PyExc_OverflowError) &&
        !PyErr_ExceptionMatches(PyExc_RuntimeError) && !PyErr_ExceptionMatches(PyExc_TypeError) &&
        !PyErr_ExceptionMatches(PyExc_ValueError)) return -1;
    PyErr_Clear();
    return 0;
}

static const char warm_main_session_key[] = "_recompyler.typed_main";

static int warm_main_function(PyFunction_WatchEvent event, PyFunctionObject *function,
                              PyObject *unused) {
    if (event != PyFunction_EVENT_CREATE) return 0;
    PyObject *state = PyInterpreterState_GetDict(PyInterpreterState_Get());
    WarmSession *session = state ? (WarmSession *)PyDict_GetItemString(state, warm_main_session_key) : NULL;
    if (session && session->main_globals == function->func_globals && session->main_index &&
        function->func_module == session->main_name) {
        WarmRuntime *runtime = PyCapsule_GetPointer(session->runtime_owner, "typed_cache.runtime");
        PyTime_t start = warm_now();
        warm_install_function(session, runtime, session->main_pack, session->main_index,
                              (PyObject *)function, NULL);
        runtime->register_ns += warm_now() - start;
    }
    PyErr_Clear();
    return 0;
}

static void warm_remove_main(WarmSession *self) {
    if (self->main_watcher >= 0) {
        PyObject *state = PyInterpreterState_GetDict(PyInterpreterState_Get());
        int watcher = self->main_watcher;
        self->main_watcher = -1;
        if (PyFunction_ClearWatcher(watcher) < 0) PyErr_Clear();
        if (state && PyDict_GetItemString(state, warm_main_session_key) == (PyObject *)self &&
            PyDict_DelItemString(state, warm_main_session_key) < 0) PyErr_Clear();
    }
    Py_CLEAR(self->main_globals);
    Py_CLEAR(self->main_name);
    Py_CLEAR(self->main_index);
    Py_CLEAR(self->main_pack);
}

static PyObject *warm_watch_main(WarmSession *self, PyObject *unused) {
    if (self->closed || self->main_watcher >= 0) Py_RETURN_NONE;
    WarmRuntime *runtime = PyCapsule_GetPointer(self->runtime_owner, "typed_cache.runtime");
    if (!warm_can_read(runtime)) Py_RETURN_NONE;
    PyObject *state = PyInterpreterState_GetDict(PyInterpreterState_Get());
    if (!state || PyDict_GetItemString(state, warm_main_session_key)) Py_RETURN_NONE;

    PyObject *main = PyImport_AddModule("__main__");
    if (!main) return NULL;
    self->main_name = PyModule_GetNameObject(main);
    if (!self->main_name) return NULL;
    self->main_globals = Py_NewRef(PyModule_GetDict(main));

    if (!warm_is(self->main_name, "__main__")) {
        Py_CLEAR(self->main_index);
        Py_CLEAR(self->main_pack);
    }
    if (!self->main_index)
        self->main_index = warm_read_pack(self, runtime, self->main_name, &self->main_pack);
    if (self->main_index) {
        self->main_watcher = PyFunction_AddWatcher(warm_main_function);
        if (self->main_watcher >= 0 &&
            PyDict_SetItemString(state, warm_main_session_key, (PyObject *)self) == 0) Py_RETURN_NONE;
    }
    PyErr_Clear();
    warm_remove_main(self);
    Py_RETURN_NONE;
}

static int warm_session_traverse(WarmSession *self, visitproc visit, void *arg) {
    Py_VISIT(self->names);
    Py_VISIT(self->excluded);
    Py_VISIT(self->directory);
    Py_VISIT(self->adapter);
    Py_VISIT(self->runtime_owner);
    Py_VISIT(self->handles);
    Py_VISIT(self->path_finder);
    Py_VISIT(self->source_loader);
    Py_VISIT(self->sourceless_loader);
    Py_VISIT(self->main_globals);
    Py_VISIT(self->main_name);
    Py_VISIT(self->main_index);
    Py_VISIT(self->main_pack);
    return 0;
}

static void warm_remove_finder(WarmSession *self) {
    PyObject *meta = PySys_GetObject("meta_path");
    if (!meta || !PyList_CheckExact(meta)) return;
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(meta); i++) {
        if (PyList_GET_ITEM(meta, i) == (PyObject *)self) {
            if (PyList_SetSlice(meta, i, i+1, NULL) < 0) PyErr_Clear();
            break;
        }
    }
}

static void warm_remove_entries(WarmSession *self) {
    self->closed = 1;
    warm_remove_main(self);
    if (!self->handles) return;
    for (Py_ssize_t i = PyList_GET_SIZE(self->handles); i > 0; i--) {
        if (PyUnstable_RPNative_Close(PyTuple_GET_ITEM(PyList_GET_ITEM(self->handles, i-1), 0)) < 0) PyErr_Clear();
    }
    Py_CLEAR(self->handles);
}

static PyObject *warm_close(WarmSession *self, PyObject *unused) {
    PyTime_t start = warm_now();
    if (!self->closed) {
        warm_remove_finder(self);
        warm_remove_entries(self);
    }
    WarmRuntime *runtime = PyCapsule_GetPointer(self->runtime_owner, "typed_cache.runtime");
    runtime->close_ns += warm_now() - start;
    Py_RETURN_NONE;
}

static int warm_session_clear(WarmSession *self) {
    warm_remove_entries(self);
    Py_CLEAR(self->names);
    Py_CLEAR(self->excluded);
    Py_CLEAR(self->directory);
    Py_CLEAR(self->adapter);
    Py_CLEAR(self->runtime_owner);
    Py_CLEAR(self->path_finder);
    Py_CLEAR(self->source_loader);
    Py_CLEAR(self->sourceless_loader);
    return 0;
}

static void warm_session_dealloc(WarmSession *self) {
    PyObject_GC_UnTrack(self);
    warm_session_clear(self);
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *warm_stats(WarmSession *self, void *closure) {
    WarmRuntime *r = PyCapsule_GetPointer(self->runtime_owner, "typed_cache.runtime");
    return Py_BuildValue("{s:K,s:K,s:K,s:K,s:L,s:L,s:L,s:L,s:L,s:L,s:L,s:L,s:L,s:L,s:L,s:L}",
                         "registered", r->registered, "loaded", r->loaded,
                         "functions_loaded", r->functions_loaded, "rejected", r->rejected,
                         "delivery_ns", (long long)(r->hook_ns + r->pack_ns + r->signature_ns + r->register_ns),
                         "hook_ns", (long long)r->hook_ns, "pack_ns", (long long)r->pack_ns,
                         "signature_ns", (long long)r->signature_ns, "register_ns", (long long)r->register_ns,
                         "load_ns", (long long)r->load_ns, "code_ns", (long long)r->code_ns,
                         "payload_ns", (long long)r->payload_ns,
                         "checksum_ns", (long long)r->checksum_ns, "resolve_ns", (long long)r->resolve_ns,
                         "map_ns", (long long)r->map_ns, "close_ns", (long long)r->close_ns);
}

static int warm_loader_traverse(WarmLoader *self, visitproc visit, void *arg) {
    Py_VISIT(self->session);
    Py_VISIT(self->original);
    return 0;
}

static int warm_loader_clear(WarmLoader *self) {
    Py_CLEAR(self->session);
    Py_CLEAR(self->original);
    return 0;
}

static void warm_loader_dealloc(WarmLoader *self) {
    PyObject_GC_UnTrack(self);
    warm_loader_clear(self);
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *warm_loader_getattro(PyObject *object, PyObject *name) {
    PyObject *result = PyObject_GenericGetAttr(object, name);
    if (!result && PyErr_ExceptionMatches(PyExc_AttributeError)) {
        WarmLoader *loader = (WarmLoader *)object;
        if (loader->original) {
            PyErr_Clear();
            result = PyObject_GetAttr(loader->original, name);
        }
    }
    return result;
}

static PyObject *warm_create_module(WarmLoader *self, PyObject *spec) {
    if (PyObject_SetAttrString(spec, "loader", self->original) < 0) return NULL;
    PyObject *module = PyObject_CallMethod(self->original, "create_module", "O", spec);
    PyObject *error = PyErr_GetRaisedException();
    if (PyObject_SetAttrString(spec, "loader", (PyObject *)self) < 0) Py_CLEAR(module);
    if (error) PyErr_SetRaisedException(error);
    return module;
}

static PyObject *warm_exec_module(WarmLoader *self, PyObject *module) {
    PyObject *spec = PyObject_GetAttrString(module, "__spec__");
    if (!spec) return NULL;
    int restored = PyObject_SetAttrString(spec, "loader", self->original) == 0 &&
                   PyObject_SetAttrString(module, "__loader__", self->original) == 0;
    Py_DECREF(spec);
    if (!restored) return NULL;
    PyObject *result = PyObject_CallMethod(self->original, "exec_module", "O", module);
    if (result && PyModule_CheckExact(module)) {
        PyObject *name = PyModule_GetNameObject(module);
        if (!name) {
            /* A module can remove or replace its own name during execution. */
            PyErr_Clear();
        }
        else {
            if (PyUnicode_CheckExact(name) && PySet_Contains(self->session->names, name) == 1 &&
                warm_register(self->session, module, name) < 0) Py_CLEAR(result);
            Py_DECREF(name);
        }
    }
    return result;
}

static PyMethodDef warm_loader_methods[] = {
    {"create_module", (PyCFunction)warm_create_module, METH_O, NULL},
    {"exec_module", (PyCFunction)warm_exec_module, METH_O, NULL},
    {NULL}
};

static PyTypeObject WarmLoader_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir._TypedCacheLoader",
    .tp_basicsize = sizeof(WarmLoader),
    .tp_flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC,
    .tp_traverse = (traverseproc)warm_loader_traverse,
    .tp_clear = (inquiry)warm_loader_clear,
    .tp_dealloc = (destructor)warm_loader_dealloc,
    .tp_getattro = warm_loader_getattro,
    .tp_methods = warm_loader_methods,
};

static PyObject *warm_find_spec(WarmSession *self, PyObject *args) {
    PyObject *name, *path = Py_None, *target = Py_None;
    if (!PyArg_ParseTuple(args, "O|OO", &name, &path, &target)) return NULL;
    if (self->closed || !PyUnicode_CheckExact(name)) Py_RETURN_NONE;
    int selected = PySet_Contains(self->names, name);
    if (selected < 0) return NULL;
    if (!selected) Py_RETURN_NONE;

    PyObject *spec = PyObject_CallMethod(self->path_finder, "find_spec", "OOO", name, path, target);
    if (!spec || spec == Py_None) return spec;
    PyObject *loader = PyObject_GetAttrString(spec, "loader");
    if (!loader) {
        Py_DECREF(spec);
        return NULL;
    }
    if ((PyObject *)Py_TYPE(loader) != self->source_loader &&
        (PyObject *)Py_TYPE(loader) != self->sourceless_loader) {
        Py_DECREF(loader);
        return spec;
    }
    WarmLoader *wrapper = PyObject_GC_New(WarmLoader, &WarmLoader_Type);
    if (!wrapper) {
        Py_DECREF(loader);
        Py_DECREF(spec);
        return NULL;
    }
    wrapper->session = (WarmSession *)Py_NewRef(self);
    wrapper->original = loader;
    PyObject_GC_Track(wrapper);
    int status = PyObject_SetAttrString(spec, "loader", (PyObject *)wrapper);
    Py_DECREF(wrapper);
    if (status < 0) Py_CLEAR(spec);
    return spec;
}

/* Read the existing retirement counters only on request. Snapshot the
   handles before allocating rows, since a finalizer can close the session. */
static PyObject *warm_entry_stats(WarmSession *session, PyObject *unused) {
    PyObject *rows = PyList_New(0);
    if (!rows || !session->handles) return rows;
    PyObject *handles = PyList_AsTuple(session->handles);
    if (!handles) { Py_DECREF(rows); return NULL; }
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(handles); ++i) {
        PyObject *pair = PyTuple_GET_ITEM(handles, i);
        ForkOwner *native = (ForkOwner *)PyTuple_GET_ITEM(pair, 1);
        PyObject *object = NULL;
        int live = native->code_ref ? PyWeakref_GetRef(native->code_ref, &object) : 0;
        if (live <= 0) {
            if (live < 0) goto error;
            continue;
        }
        PyCodeObject *code = (PyCodeObject *)object;
        for (Py_ssize_t k = 0; k < native->size; ++k) {
            ForkEntry *entry = &native->entries[k];
            int leaf = native->leaf_entries != 0;
            PyObject *row = Py_BuildValue("(OOiinIIi)", code->co_filename, code->co_qualname,
                code->co_firstlineno, entry->event, entry->offset,
                (unsigned int)(leaf ? native->leaf_entries : entry->total_entries),
                (unsigned int)(leaf ? native->leaf_deopts : entry->total_deopts),
                leaf ? native->all_retired : entry->retired);
            if (!row || PyList_Append(rows, row) < 0) {
                Py_XDECREF(row);
                Py_DECREF(object);
                goto error;
            }
            Py_DECREF(row);
        }
        Py_DECREF(object);
    }
    Py_DECREF(handles);
    return rows;
error:
    Py_DECREF(handles);
    Py_DECREF(rows);
    return NULL;
}

static PyMethodDef warm_session_methods[] = {
    {"entry_stats", (PyCFunction)warm_entry_stats, METH_NOARGS, NULL},
    {"find_spec", (PyCFunction)warm_find_spec, METH_VARARGS, NULL},
    {"close", (PyCFunction)warm_close, METH_NOARGS, NULL},
    {"watch_main", (PyCFunction)warm_watch_main, METH_NOARGS, NULL},
    {NULL}
};

static PyGetSetDef warm_session_getset[] = {
    {"stats", (getter)warm_stats, NULL, NULL, NULL},
    {NULL}
};

static PyTypeObject WarmSession_Type = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler.ir._TypedCacheSession",
    .tp_basicsize = sizeof(WarmSession),
    .tp_flags = Py_TPFLAGS_DEFAULT | Py_TPFLAGS_HAVE_GC,
    .tp_traverse = (traverseproc)warm_session_traverse,
    .tp_clear = (inquiry)warm_session_clear,
    .tp_dealloc = (destructor)warm_session_dealloc,
    .tp_methods = warm_session_methods,
    .tp_getset = warm_session_getset,
};

static int warm_add_finder(WarmSession *session) {
    PyObject *bootstrap = PyImport_ImportModule("_frozen_importlib_external");
    if (!bootstrap) return -1;
    session->path_finder = PyObject_GetAttrString(bootstrap, "PathFinder");
    session->source_loader = PyObject_GetAttrString(bootstrap, "SourceFileLoader");
    session->sourceless_loader = PyObject_GetAttrString(bootstrap, "SourcelessFileLoader");
    Py_DECREF(bootstrap);
    if (!session->path_finder || !session->source_loader || !session->sourceless_loader) return -1;
    PyObject *meta = PySys_GetObject("meta_path");
    if (meta && PyList_CheckExact(meta)) {
        for (Py_ssize_t i = 0; i < PyList_GET_SIZE(meta); i++) {
            if (PyList_GET_ITEM(meta, i) == session->path_finder)
                return PyList_Insert(meta, i, (PyObject *)session);
        }
    }
    return 0;
}

static PyObject *warm_open(PyObject *adapter, PyObject *args) {
    PyTime_t start = warm_now();
    PyObject *names, *directory, *excluded = NULL;
    if (!PyArg_ParseTuple(args, "OU|O!", &names, &directory, &PyFrozenSet_Type, &excluded)) return NULL;
    if (excluded) {
        Py_ssize_t pos = 0;
        PyObject *key;
        Py_hash_t hash;
        while (_PySet_NextEntry(excluded, &pos, &key, &hash)) {
            if (!PyUnicode_CheckExact(key)) {
                PyErr_SetString(PyExc_TypeError, "expected code digest strings");
                return NULL;
            }
        }
    }
    if (PyType_Ready(&WarmSession_Type) < 0 || PyType_Ready(&WarmLoader_Type) < 0) return NULL;

    WarmRuntime *runtime = PyMem_Calloc(1, sizeof(*runtime));
    if (!runtime) return PyErr_NoMemory();
    PyObject *owner = PyCapsule_New(runtime, "typed_cache.runtime", warm_runtime_free);
    if (!owner) {
        PyMem_Free(runtime);
        return NULL;
    }
    WarmSession *session = PyObject_GC_New(WarmSession, &WarmSession_Type);
    if (!session) {
        Py_DECREF(owner);
        return NULL;
    }
    session->names = PyFrozenSet_New(names);
    session->excluded = Py_XNewRef(excluded);
    session->directory = Py_NewRef(directory);
    session->adapter = Py_NewRef(adapter);
    session->runtime_owner = owner;
    session->handles = PyList_New(0);
    session->path_finder = session->source_loader = session->sourceless_loader = NULL;
    session->main_globals = session->main_name = session->main_pack = session->main_index = NULL;
    session->main_watcher = -1;
    session->closed = 0;
    if (!session->names || !session->handles) goto fail;
    PyObject_GC_Track(session);

    PyThreadState *thread = PyThreadState_Get();
    PyObject *jit = PySys_GetObject("_jit");
    PyObject *enabled = jit ? PyObject_CallMethod(jit, "is_enabled", NULL) : NULL;
    int use_cache = enabled == Py_False && PySet_GET_SIZE(session->names) &&
                    !thread->interp->audit_hooks && !thread->interp->runtime->audit_hooks.head;
    Py_XDECREF(enabled);
    if (PyErr_Occurred()) goto fail;

    if (use_cache) {
        PyObject *marshal = PyImport_ImportModule("marshal");
        if (!marshal) goto fail;
        PyObject *loads = PyObject_GetAttrString(marshal, "loads");
        if (loads && PyCFunction_CheckExact(loads) && PyCFunction_GET_SELF(loads) == marshal) {
            runtime->loads = Py_NewRef(loads);
            PyObject *keyword = PyUnicode_InternFromString("allow_code");
            runtime->load_keywords = keyword ? PyTuple_Pack(1, keyword) : NULL;
            Py_XDECREF(keyword);
        }
        Py_XDECREF(loads);
        Py_DECREF(marshal);
        if (PyErr_Occurred() || (runtime->loads && warm_add_finder(session) < 0)) goto fail;
        use_cache = runtime->loads != NULL;
    }
    runtime->hook_ns += warm_now() - start;

    if (use_cache) {
        PyObject *iterator = PyObject_GetIter(session->names);
        if (!iterator) goto fail;
        PyObject *name;
        while ((name = PyIter_Next(iterator))) {
            PyObject *module = warm_module(name);
            int status = module ? warm_register(session, module, name) : 0;
            Py_XDECREF(module);
            Py_DECREF(name);
            if (status < 0 || PyErr_Occurred()) break;
        }
        Py_DECREF(iterator);
        if (PyErr_Occurred()) goto fail;
    }
    return (PyObject *)session;
fail:
    warm_remove_finder(session);
    Py_DECREF(session);
    return NULL;
}
