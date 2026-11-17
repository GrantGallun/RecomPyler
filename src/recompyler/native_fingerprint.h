#ifndef RECOMPYLER_NATIVE_FINGERPRINT_H
#define RECOMPYLER_NATIVE_FINGERPRINT_H

/* Versioned, location-independent CPython code fingerprints. No Python imports. */
#include <Python.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <windows.h>
#include <bcrypt.h>

#define RPF_MAX_BYTES ((Py_ssize_t)8 * 1024 * 1024)
#define RPF_MAX_NODES ((Py_ssize_t)100000)
#define RPF_MAX_DEPTH 64

typedef struct {
    Py_ssize_t remaining;
    Py_ssize_t nodes;
} RPFContext;

typedef struct {
    unsigned char *data;
    Py_ssize_t size;
    Py_ssize_t capacity;
    RPFContext *context;
} RPFBuffer;

static int rpf_decline(const char *reason)
{
    PyErr_SetString(PyExc_ValueError, reason);
    return -1;
}

/* Cumulative accounting includes temporary frozenset encodings and their copy
 * into the enclosing buffer, bounding both nested work and live allocation. */
static int rpf_reserve(RPFBuffer *buffer, Py_ssize_t amount)
{
    Py_ssize_t needed, capacity;
    unsigned char *data;
    if (amount < 0 || amount > RPF_MAX_BYTES - buffer->size ||
        amount > buffer->context->remaining) {
        return rpf_decline("code fingerprint exceeds serialization limit");
    }
    needed = buffer->size + amount;
    if (needed > buffer->capacity) {
        capacity = buffer->capacity ? buffer->capacity : 256;
        while (capacity < needed) {
            if (capacity > RPF_MAX_BYTES / 2) {
                capacity = RPF_MAX_BYTES;
                break;
            }
            capacity *= 2;
        }
        data = (unsigned char *)PyMem_Realloc(buffer->data, (size_t)capacity);
        if (data == NULL) {
            PyErr_NoMemory();
            return -1;
        }
        buffer->data = data;
        buffer->capacity = capacity;
    }
    buffer->context->remaining -= amount;
    return 0;
}

static int rpf_append(RPFBuffer *buffer, const void *data, Py_ssize_t size)
{
    if (rpf_reserve(buffer, size) < 0) {
        return -1;
    }
    if (size) {
        memcpy(buffer->data + buffer->size, data, (size_t)size);
    }
    buffer->size += size;
    return 0;
}

static int rpf_u8(RPFBuffer *buffer, unsigned char value)
{
    return rpf_append(buffer, &value, 1);
}

static int rpf_u32(RPFBuffer *buffer, uint32_t value)
{
    unsigned char bytes[4];
    int i;
    for (i = 0; i < 4; i++) {
        bytes[i] = (unsigned char)(value >> (i * 8));
    }
    return rpf_append(buffer, bytes, 4);
}

static int rpf_u64(RPFBuffer *buffer, uint64_t value)
{
    unsigned char bytes[8];
    int i;
    for (i = 0; i < 8; i++) {
        bytes[i] = (unsigned char)(value >> (i * 8));
    }
    return rpf_append(buffer, bytes, 8);
}

static int rpf_object(RPFBuffer *, PyObject *, int);

static int rpf_locals_kinds(RPFBuffer *buffer, PyObject *kinds)
{
    Py_ssize_t size, i;
    const unsigned char *data;
    if (!PyBytes_CheckExact(kinds)) {
        return rpf_decline("invalid locals metadata in code fingerprint");
    }
    if (buffer->context->nodes >= RPF_MAX_NODES) {
        return rpf_decline("code fingerprint exceeds constant count limit");
    }
    buffer->context->nodes++;
    size = PyBytes_GET_SIZE(kinds);
    data = (const unsigned char *)PyBytes_AS_STRING(kinds);
    if (rpf_u8(buffer, 8) < 0 || rpf_u64(buffer, (uint64_t)size) < 0 ||
        rpf_reserve(buffer, size) < 0) return -1;
    /* Pinned CPython 3.14.4 pycore_code.h: CO_FAST_ARG_POS/KW/VAR occupy
     * 0x02/0x04/0x08. code.replace() drops these redundant argument hints;
     * argcounts and co_flags above already describe the signature exactly.
     * Keep CO_FAST_HIDDEN/LOCAL/CELL/FREE and every other bit unchanged. */
    for (i = 0; i < size; i++) {
        buffer->data[buffer->size + i] = (unsigned char)(data[i] & ~0x0e);
    }
    buffer->size += size;
    return 0;
}

static int rpf_code(RPFBuffer *buffer, PyCodeObject *code, int depth)
{
    PyObject *parts[4] = {NULL, NULL, NULL, NULL};
    int result = -1;
    int i;
    /* All integer fields are fixed-width little endian; sequence fields are
     * typed and length-delimited. Source locations are intentionally absent. */
    if (rpf_u32(buffer, (uint32_t)code->co_argcount) < 0 ||
        rpf_u32(buffer, (uint32_t)code->co_posonlyargcount) < 0 ||
        rpf_u32(buffer, (uint32_t)code->co_kwonlyargcount) < 0 ||
        rpf_u32(buffer, (uint32_t)code->co_nlocals) < 0 ||
        rpf_u32(buffer, (uint32_t)code->co_stacksize) < 0 ||
        rpf_u32(buffer, (uint32_t)code->co_flags) < 0) {
        goto done;
    }
    parts[0] = PyCode_GetCode(code);
    if (parts[0] == NULL) goto done;
    parts[1] = PyCode_GetVarnames(code);
    if (parts[1] == NULL) goto done;
    parts[2] = PyCode_GetFreevars(code);
    if (parts[2] == NULL) goto done;
    parts[3] = PyCode_GetCellvars(code);
    if (parts[3] == NULL) goto done;
    if (rpf_object(buffer, parts[0], depth + 1) < 0 ||
        rpf_object(buffer, code->co_consts, depth + 1) < 0 ||
        rpf_object(buffer, code->co_names, depth + 1) < 0 ||
        rpf_object(buffer, parts[1], depth + 1) < 0 ||
        rpf_object(buffer, parts[2], depth + 1) < 0 ||
        rpf_object(buffer, parts[3], depth + 1) < 0 ||
        rpf_object(buffer, code->co_exceptiontable, depth + 1) < 0 ||
        rpf_object(buffer, code->co_name, depth + 1) < 0 ||
        rpf_object(buffer, code->co_qualname, depth + 1) < 0 ||
        rpf_object(buffer, code->co_localsplusnames, depth + 1) < 0 ||
        rpf_locals_kinds(buffer, code->co_localspluskinds) < 0) {
        goto done;
    }
    result = 0;
 done:
    for (i = 0; i < 4; i++) {
        Py_XDECREF(parts[i]);
    }
    return result;
}

static int rpf_encoded_compare(const void *left_ptr, const void *right_ptr)
{
    const RPFBuffer *left = (const RPFBuffer *)left_ptr;
    const RPFBuffer *right = (const RPFBuffer *)right_ptr;
    Py_ssize_t common = left->size < right->size ? left->size : right->size;
    int order = memcmp(left->data, right->data, (size_t)common);
    if (order) return order;
    return (left->size > right->size) - (left->size < right->size);
}

static int rpf_frozenset(RPFBuffer *buffer, PyObject *value, int depth)
{
    Py_ssize_t count = PySet_GET_SIZE(value), i;
    RPFBuffer *items = NULL;
    PyObject *iterator = NULL, *item = NULL;
    int result = -1;
    if (count > RPF_MAX_NODES - buffer->context->nodes) {
        return rpf_decline("code fingerprint exceeds constant count limit");
    }
    if (rpf_u64(buffer, (uint64_t)count) < 0) return -1;
    if (!count) return 0;
    items = (RPFBuffer *)PyMem_Calloc((size_t)count, sizeof(*items));
    if (items == NULL) {
        PyErr_NoMemory();
        return -1;
    }
    iterator = PyObject_GetIter(value);
    if (iterator == NULL) goto done;
    for (i = 0; i < count; i++) {
        items[i].context = buffer->context;
        item = PyIter_Next(iterator);
        if (item == NULL) {
            if (!PyErr_Occurred()) {
                rpf_decline("frozenset changed during code fingerprint");
            }
            goto done;
        }
        if (rpf_object(&items[i], item, depth + 1) < 0) goto done;
        Py_CLEAR(item);
    }
    if (count > 1) {
        qsort(items, (size_t)count, sizeof(*items), rpf_encoded_compare);
    }
    for (i = 0; i < count; i++) {
        if (rpf_append(buffer, items[i].data, items[i].size) < 0) goto done;
    }
    result = 0;
 done:
    Py_XDECREF(item);
    Py_XDECREF(iterator);
    for (i = 0; i < count; i++) PyMem_Free(items[i].data);
    PyMem_Free(items);
    return result;
}

static int rpf_object(RPFBuffer *buffer, PyObject *value, int depth)
{
    Py_ssize_t size, i;
    uint64_t bits;
    if (depth > RPF_MAX_DEPTH) {
        return rpf_decline("code fingerprint exceeds constant nesting limit");
    }
    if (buffer->context->nodes >= RPF_MAX_NODES) {
        return rpf_decline("code fingerprint exceeds constant count limit");
    }
    buffer->context->nodes++;
    if (value == Py_None) return rpf_u8(buffer, 0);
    if (value == Py_Ellipsis) return rpf_u8(buffer, 1);
    if (value == Py_False) return rpf_u8(buffer, 2);
    if (value == Py_True) return rpf_u8(buffer, 3);
    if (PyLong_CheckExact(value)) {
        Py_ssize_t written;
        if (rpf_u8(buffer, 4) < 0) return -1;
        /* No UNSIGNED_BUFFER or ALLOW_INDEX: retain the sign and never call
         * user conversion hooks. All integer bytes have explicit endianness. */
        size = PyLong_AsNativeBytes(value, NULL, 0, Py_ASNATIVEBYTES_LITTLE_ENDIAN);
        if (size < 0) return -1;
        if (rpf_u64(buffer, (uint64_t)size) < 0 || rpf_reserve(buffer, size) < 0) return -1;
        written = PyLong_AsNativeBytes(value, buffer->data + buffer->size, size,
                                      Py_ASNATIVEBYTES_LITTLE_ENDIAN);
        if (written < 0) return -1;
        if (written > size) return rpf_decline("integer changed during code fingerprint");
        buffer->size += size;
        return 0;
    }
    if (PyFloat_CheckExact(value)) {
        if (rpf_u8(buffer, 5) < 0) return -1;
        memcpy(&bits, &((PyFloatObject *)value)->ob_fval, sizeof(bits));
        return rpf_u64(buffer, bits);
    }
    if (PyComplex_CheckExact(value)) {
        if (rpf_u8(buffer, 6) < 0) return -1;
        memcpy(&bits, &((PyComplexObject *)value)->cval.real, sizeof(bits));
        if (rpf_u64(buffer, bits) < 0) return -1;
        memcpy(&bits, &((PyComplexObject *)value)->cval.imag, sizeof(bits));
        return rpf_u64(buffer, bits);
    }
    if (PyUnicode_CheckExact(value)) {
        int kind = PyUnicode_KIND(value);
        const void *data = PyUnicode_DATA(value);
        size = PyUnicode_GET_LENGTH(value);
        if (size > RPF_MAX_BYTES / 4) {
            return rpf_decline("code fingerprint exceeds string size limit");
        }
        if (rpf_u8(buffer, 7) < 0 || rpf_u64(buffer, (uint64_t)size) < 0) return -1;
        for (i = 0; i < size; i++) {
            if (rpf_u32(buffer, PyUnicode_READ(kind, data, i)) < 0) return -1;
        }
        return 0;
    }
    if (PyBytes_CheckExact(value)) {
        size = PyBytes_GET_SIZE(value);
        if (rpf_u8(buffer, 8) < 0 || rpf_u64(buffer, (uint64_t)size) < 0) return -1;
        return rpf_append(buffer, PyBytes_AS_STRING(value), size);
    }
    if (PyTuple_CheckExact(value)) {
        size = PyTuple_GET_SIZE(value);
        if (size > RPF_MAX_NODES - buffer->context->nodes) {
            return rpf_decline("code fingerprint exceeds constant count limit");
        }
        if (rpf_u8(buffer, 9) < 0 || rpf_u64(buffer, (uint64_t)size) < 0) return -1;
        for (i = 0; i < size; i++) {
            if (rpf_object(buffer, PyTuple_GET_ITEM(value, i), depth + 1) < 0) return -1;
        }
        return 0;
    }
    if (PyFrozenSet_CheckExact(value)) {
        if (rpf_u8(buffer, 10) < 0) return -1;
        return rpf_frozenset(buffer, value, depth);
    }
    if (PyCode_Check(value)) {
        if (rpf_u8(buffer, 11) < 0) return -1;
        return rpf_code(buffer, (PyCodeObject *)value, depth);
    }
    return rpf_decline("unsupported constant type in code fingerprint");
}

static PyObject *rploader_code_digest(PyCodeObject *code)
{
    static const unsigned char domain[] = "recompyler-code-fingerprint-v1";
    RPFContext context = {RPF_MAX_BYTES, 0};
    RPFBuffer buffer = {NULL, 0, 0, &context};
    BCRYPT_ALG_HANDLE algorithm = NULL;
    unsigned char digest[32];
    NTSTATUS status;
    PyObject *result = NULL;
    if (code == NULL || !PyCode_Check((PyObject *)code)) {
        PyErr_SetString(PyExc_TypeError, "code fingerprint requires a code object");
        return NULL;
    }
    if (rpf_append(&buffer, domain, (Py_ssize_t)sizeof(domain)) < 0 ||
        rpf_object(&buffer, (PyObject *)code, 0) < 0) goto done;
    status = BCryptOpenAlgorithmProvider(&algorithm, BCRYPT_SHA256_ALGORITHM, NULL, 0);
    if (status != 0) {
        PyErr_Format(PyExc_OSError, "BCryptOpenAlgorithmProvider failed (0x%08lx)",
                     (unsigned long)(ULONG)status);
        goto done;
    }
    status = BCryptHash(algorithm, NULL, 0, buffer.data, (ULONG)buffer.size,
                        digest, (ULONG)sizeof(digest));
    if (status != 0) {
        PyErr_Format(PyExc_OSError, "BCryptHash failed (0x%08lx)",
                     (unsigned long)(ULONG)status);
        goto done;
    }
    result = PyBytes_FromStringAndSize((const char *)digest, sizeof(digest));
 done:
    if (algorithm != NULL) BCryptCloseAlgorithmProvider(algorithm, 0);
    PyMem_Free(buffer.data);
    return result;
}

#endif /* RECOMPYLER_NATIVE_FINGERPRINT_H */
