#ifndef RECOMPYLER_NATIVE_INDEX_H
#define RECOMPYLER_NATIVE_INDEX_H

/* A prefilter, never installation authority. Whole-program membership and DLL
 * provenance are validated by delivery policy after this one bounded read. */
#define RPI_MAX_BYTES 65536
#define RPI_MAX_MODULES 4096

static int rpi_module_name(const char *name, size_t length)
{
    int initial = 1;
    if (!length) return 0;
    for (size_t i = 0; i < length; i++) {
        unsigned char c = (unsigned char)name[i];
        if (c == '.') {
            if (initial) return 0;
            initial = 1;
        } else {
            int letter = c == '_' || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
            if (!letter && (initial || c < '0' || c > '9')) return 0;
            initial = 0;
        }
    }
    return !initial;
}

static PyObject *rpi_parse(const char *data, size_t size)
{
    static const char magic[] = "RecompylerApprovedV1\n";
    const size_t prefix = sizeof(magic) - 1 + 64 + 1;
    const char *cursor, *end, *previous = NULL;
    size_t count = 0, previous_size = 0;
    if (size < prefix || memcmp(data, magic, sizeof(magic) - 1) ||
        memcmp(data + sizeof(magic) - 1, RECOMPYLER_RUNTIME_STAMP, 64) ||
        data[prefix - 1] != '\n') return PyTuple_New(0);
    cursor = data + prefix;
    end = data + size;
    while (cursor < end) {
        const char *newline = memchr(cursor, '\n', (size_t)(end - cursor));
        if (!newline || count == RPI_MAX_MODULES) return PyTuple_New(0);
        size_t length = (size_t)(newline - cursor);
        if (!rpi_module_name(cursor, length)) return PyTuple_New(0);
        if (previous) {
            size_t common = previous_size < length ? previous_size : length;
            int order = memcmp(previous, cursor, common);
            if (order > 0 || (order == 0 && previous_size >= length)) return PyTuple_New(0);
        }
        previous = cursor;
        previous_size = length;
        count++;
        cursor = newline + 1;
    }
    PyObject *result = PyTuple_New((Py_ssize_t)count);
    if (!result) return NULL;
    cursor = data + prefix;
    for (size_t i = 0; i < count; i++) {
        const char *newline = memchr(cursor, '\n', (size_t)(end - cursor));
        PyObject *name = PyUnicode_DecodeASCII(cursor, (Py_ssize_t)(newline - cursor), NULL);
        if (!name) { Py_DECREF(result); return NULL; }
        PyTuple_SET_ITEM(result, (Py_ssize_t)i, name);
        cursor = newline + 1;
    }
    return result;
}

static PyObject *rploader_approved_modules(PyObject *module, PyObject *filename)
{
    PyObject *path = PyOS_FSPath(filename);
    Py_ssize_t length;
    wchar_t *wide;
    HANDLE file;
    LARGE_INTEGER size;
    char *data;
    DWORD received = 0;
    PyObject *result;
    (void)module;
    if (!path) return NULL;
    if (!PyUnicode_Check(path)) {
        Py_DECREF(path);
        PyErr_SetString(PyExc_TypeError, "approval index path must be text");
        return NULL;
    }
    wide = PyUnicode_AsWideCharString(path, &length);
    Py_DECREF(path);
    if (!wide) return NULL;
    if ((Py_ssize_t)wcslen(wide) != length) {
        PyMem_Free(wide);
        PyErr_SetString(PyExc_ValueError, "embedded null in approval index path");
        return NULL;
    }
    /* Offline writers replace atomically; this handle retains its own snapshot
     * while allowing that replacement. A short/changing file fails closed. */
    file = CreateFileW(wide, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                       NULL, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, NULL);
    PyMem_Free(wide);
    if (file == INVALID_HANDLE_VALUE) return PyTuple_New(0);
    if (!GetFileSizeEx(file, &size) || size.QuadPart <= 0 || size.QuadPart > RPI_MAX_BYTES) {
        CloseHandle(file);
        return PyTuple_New(0);
    }
    data = PyMem_Malloc((size_t)size.QuadPart);
    if (!data) { CloseHandle(file); return PyErr_NoMemory(); }
    if (!ReadFile(file, data, (DWORD)size.QuadPart, &received, NULL) || received != (DWORD)size.QuadPart) {
        CloseHandle(file);
        PyMem_Free(data);
        return PyTuple_New(0);
    }
    CloseHandle(file);
    result = rpi_parse(data, (size_t)received);
    PyMem_Free(data);
    return result;
}

#endif /* RECOMPYLER_NATIVE_INDEX_H */
