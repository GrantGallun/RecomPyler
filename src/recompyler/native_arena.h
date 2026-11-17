#ifndef RECOMPYLER_NATIVE_ARENA_H
#define RECOMPYLER_NATIVE_ARENA_H

/* Private fixed-size owners for the existing 1D writable MemoryView ABI. */
#include <Python.h>

typedef struct {
    PyObject_HEAD
    void *data;
    Py_ssize_t nbytes;
    Py_ssize_t count;
    Py_ssize_t itemsize;
    char format[2];
} RPArenaBuffer;

static void rpa_buffer_dealloc(RPArenaBuffer *self)
{
    if (self->data != NULL) {
        PyMem_Free(self->data);
        ++rploader_events.arena_backing_frees;
        rploader_events.arena_backing_bytes_live -= (unsigned long long)self->nbytes;
    }
    Py_TYPE(self)->tp_free((PyObject *)self);
}

static PyObject *rpa_buffer_new(PyTypeObject *type, PyObject *args, PyObject *kwargs)
{
    (void)type;
    (void)args;
    (void)kwargs;
    PyErr_SetString(PyExc_TypeError, "native arena buffer owners are private");
    return NULL;
}

static int rpa_getbuffer(PyObject *object, Py_buffer *view, int flags)
{
    RPArenaBuffer *self = (RPArenaBuffer *)object;
    if (view == NULL) {
        PyErr_SetString(PyExc_BufferError, "native arena requires a buffer view");
        return -1;
    }
    /* FillInfo retains the owner. Shape/stride/format storage lives in that
     * owner and remains fixed until the last exported view releases it. */
    if (PyBuffer_FillInfo(view, object, self->data, self->nbytes, 0, flags) < 0) {
        return -1;
    }
    view->itemsize = self->itemsize;
    view->ndim = 1;
    view->format = (flags & PyBUF_FORMAT) ? self->format : NULL;
    view->shape = (flags & PyBUF_ND) ? &self->count : NULL;
    view->strides = ((flags & PyBUF_STRIDES) == PyBUF_STRIDES) ? &self->itemsize : NULL;
    view->suboffsets = NULL;
    view->internal = NULL;
    return 0;
}

static PyBufferProcs rpa_buffer_protocol = {
    .bf_getbuffer = rpa_getbuffer,
    .bf_releasebuffer = NULL,
};

static PyTypeObject RPArenaBufferType = {
    PyVarObject_HEAD_INIT(NULL, 0)
    .tp_name = "recompyler._rploader._ArenaBuffer",
    .tp_basicsize = sizeof(RPArenaBuffer),
    .tp_dealloc = (destructor)rpa_buffer_dealloc,
    .tp_as_buffer = &rpa_buffer_protocol,
    .tp_flags = Py_TPFLAGS_DEFAULT,
    .tp_new = rpa_buffer_new,
};

static int rploader_arena_ready(void)
{
    if (RPArenaBufferType.tp_flags & Py_TPFLAGS_READY) return 0;
    return PyType_Ready(&RPArenaBufferType);
}

static PyObject *rpa_new_view(Py_ssize_t count, Py_ssize_t itemsize, char format)
{
    RPArenaBuffer *owner;
    PyObject *view;
    /* Callers use only positive counts and native d/q/B sizes; still keep the
     * allocation helper overflow-safe for later native bind factories. */
    if (count <= 0 || itemsize <= 0) {
        PyErr_SetString(PyExc_ValueError, "native arena size must be positive");
        return NULL;
    }
    if (count > PY_SSIZE_T_MAX / itemsize) {
        PyErr_SetString(PyExc_OverflowError, "native arena byte size overflows Py_ssize_t");
        return NULL;
    }
    owner = PyObject_New(RPArenaBuffer, &RPArenaBufferType);
    if (owner == NULL) return NULL;
    owner->data = NULL;
    owner->nbytes = count * itemsize;
    owner->count = count;
    owner->itemsize = itemsize;
    owner->format[0] = format;
    owner->format[1] = '\0';
    owner->data = PyMem_Calloc((size_t)count, (size_t)itemsize);
    if (owner->data == NULL) {
        Py_DECREF(owner);
        return PyErr_NoMemory();
    }
    ++rploader_events.arena_backing_allocations;
    rploader_events.arena_backing_bytes_live += (unsigned long long)owner->nbytes;
    view = PyMemoryView_FromObject((PyObject *)owner);
    Py_DECREF(owner);
    return view;
}

static PyObject *rploader_heap_buffers(PyObject *module, PyObject *slots)
{
    Py_ssize_t count;
    PyObject *floats = NULL, *bytes = NULL, *ints = NULL;
    PyObject *top = NULL, *status = NULL, *result = NULL;
    (void)module;
    if (!PyLong_CheckExact(slots)) {
        PyErr_SetString(PyExc_TypeError, "native arena slots must be an exact int");
        return NULL;
    }
    count = PyLong_AsSsize_t(slots);
    if (count == -1 && PyErr_Occurred()) return NULL;
    if (count <= 0) {
        PyErr_SetString(PyExc_ValueError, "native arena slots must be positive");
        return NULL;
    }
    if (count > PY_SSIZE_T_MAX / 8) {
        PyErr_SetString(PyExc_OverflowError, "native arena byte size overflows Py_ssize_t");
        return NULL;
    }
    if (rploader_arena_ready() < 0) return NULL;
    floats = rpa_new_view(count, 8, 'd');
    if (floats == NULL) goto done;
    /* memoryview casts must pass through bytes when changing between two
     * non-byte formats. Both casts share the original managed buffer, so I
     * alone retains F's allocation after F and the result tuple are gone. */
    bytes = PyObject_CallMethod(floats, "cast", "s", "B");
    if (bytes == NULL) goto done;
    ints = PyObject_CallMethod(bytes, "cast", "s", "q");
    if (ints == NULL) goto done;
    top = rpa_new_view(4, 8, 'q');
    if (top == NULL) goto done;
    status = rpa_new_view(1, 1, 'B');
    if (status == NULL) goto done;
    result = PyTuple_Pack(4, floats, ints, top, status);
 done:
    Py_XDECREF(status);
    Py_XDECREF(top);
    Py_XDECREF(ints);
    Py_XDECREF(bytes);
    Py_XDECREF(floats);
    return result;
}

#endif /* RECOMPYLER_NATIVE_ARENA_H */
