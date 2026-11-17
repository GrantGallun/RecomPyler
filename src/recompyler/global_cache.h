/* Per-operation namespace position cache. It owns only its exact source name,
 * never a function, namespace dictionary, or namespace value. */
#ifndef RECOMPYLER_GLOBAL_CACHE_H
#define RECOMPYLER_GLOBAL_CACHE_H
typedef struct {
    PyObject *name;
    uint32_t globals_version, builtins_version;
    Py_ssize_t index;
    int origin;
} RcGlobalCache;

static inline PyDictKeysObject *rc_global_keys(PyObject *namespace)
{
    if (!PyDict_CheckExact(namespace)) return NULL;
    PyDictObject *dictionary = (PyDictObject *)namespace;
    if (dictionary->ma_values || dictionary->ma_keys->dk_kind != DICT_KEYS_UNICODE) return NULL;
    return dictionary->ma_keys;
}

static inline PyObject *rc_global_inline_hit(PyObject *fn, PyObject *name, RcGlobalCache *cache)
{
    if (cache->name != name || !cache->globals_version) return NULL;
    PyDictKeysObject *keys = rc_global_keys(PyFunction_GET_GLOBALS(fn));
    if (!keys || keys->dk_version != cache->globals_version) return NULL;
    if (cache->origin) {
        keys = rc_global_keys(((PyFunctionObject *)fn)->func_builtins);
        if (!keys || keys->dk_version != cache->builtins_version) return NULL;
    }
    /* Positive key versions certify this live entry's name and index. Values
     * may change without a keys-version change: always read the current value. */
    return DK_UNICODE_ENTRIES(keys)[cache->index].me_value;
}
#endif
