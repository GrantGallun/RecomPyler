/* Canonical attribute-cache layout shared by its owner and offline stencils.
 * Include after Python.h and internal/pycore_object.h with Py_BUILD_CORE set. */
#ifndef RECOMPYLER_STRUCTURE_CACHE_H
#define RECOMPYLER_STRUCTURE_CACHE_H
typedef struct {
    PyObject *name;
    unsigned int version;
    Py_ssize_t index;
    unsigned long long hits;
} AttrCache;

/* A positive version/index is issued only by callback-free specialization.
 * It certifies generic attribute access, an inline values layout, and a class
 * namespace containing no descriptor or hostile equality key. */
static inline PyObject *
rc_structure_inline_hit(PyObject *owner, PyObject *name, AttrCache *cache)
{
    PyTypeObject *type = Py_TYPE(owner);
    if (cache->name != name || !cache->version ||
            type->tp_version_tag != cache->version || cache->index < 0) return NULL;
    PyDictValues *values = _PyObject_InlineValues(owner);
    if (!values->valid || cache->index >= values->capacity ||
            _PyObject_GetManagedDict(owner)) return NULL;
    return values->values[cache->index];
}
#endif
