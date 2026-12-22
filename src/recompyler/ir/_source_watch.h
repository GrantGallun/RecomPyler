/* One-shot Windows notifications for live inputs. Read caching alone misses
   rename/replacement. Handle caching also asks the filesystem to break before
   a conflicting rename. A break may require acknowledgement while Python is
   idle or holds the GIL, so a native thread-pool wait closes the file. */
#include <winioctl.h>
#include <winternl.h>

typedef struct {
    OVERLAPPED io;
    REQUEST_OPLOCK_INPUT_BUFFER request;
    REQUEST_OPLOCK_OUTPUT_BUFFER response;
    HANDLE file;
    PTP_WAIT wait;
    int pending;
} SourceWatch;

static VOID CALLBACK source_watch_break(PTP_CALLBACK_INSTANCE instance, PVOID context,
                                        PTP_WAIT wait, TP_WAIT_RESULT result) {
    SourceWatch *watch = context;
    /* No Python, allocation or interpreter lock. Closing acknowledges any
       requested break. The event stays signalled until the owner is gone. */
    CloseHandle(watch->file);
    watch->file = NULL;
}

static void source_watch_free(SourceWatch *watch) {
    if (watch->wait) {
        SetThreadpoolWait(watch->wait, NULL, NULL);
        WaitForThreadpoolWaitCallbacks(watch->wait, TRUE);
        CloseThreadpoolWait(watch->wait);
    }
    /* No callback can access the handle after the wait drains. Closing
       releases the oplock and completes the request. Keep OVERLAPPED and
       its event alive until the kernel has signalled completion. */
    if (watch->file) {
        CloseHandle(watch->file);
        if (watch->pending) WaitForSingleObject(watch->io.hEvent, INFINITE);
    }
    if (watch->io.hEvent) CloseHandle(watch->io.hEvent);
    PyMem_Free(watch);
}

static void source_watch_destroy(PyObject *owner) {
    SourceWatch *watch = PyCapsule_GetPointer(owner, "recompyler.source_watch");
    if (watch) source_watch_free(watch);
}

static int source_watch_allowed(void) {
    PyInterpreterState *interp = PyThreadState_Get()->interp;
    return !interp->audit_hooks && !interp->runtime->audit_hooks.head;
}

static PyObject *source_watch_clean(PyObject *owner, PyObject *unused) {
    SourceWatch *watch = PyCapsule_GetPointer(owner, "recompyler.source_watch");
    if (!watch) return NULL;
    /* Only a still-pending request covers the original snapshot. There is
       no queue to overflow and no dependency on callback scheduling. */
    return PyBool_FromLong(source_watch_allowed() &&
        WaitForSingleObject(watch->io.hEvent, 0) == WAIT_TIMEOUT &&
        !HasOverlappedIoCompleted(&watch->io));
}

static PyMethodDef source_watch_method = {
    "_source_unchanged", source_watch_clean, METH_NOARGS, NULL
};

/* Atomic open-and-request closes the gap in which an editor could fail to
   replace an ordinary open handle. Resolve only direct, local NTFS drives.
   Reject reparses (including parent junctions) and ambiguous DOS names. */
static HANDLE source_watch_open(const wchar_t *path, int directory) {
    if (!path[0] || path[1] != L':' || path[2] != L'\\' ||
        !path[3] || wcspbrk(path + 2, L":/*?")) return NULL;
    for (const wchar_t *p = path + 3; *p; ++p) {
        if ((*p == L' ' || *p == L'.' || *p == L'\\') &&
            (!p[1] || p[1] == L'\\')) return NULL;
    }
    wchar_t drive[] = {path[0], L':', L'\\', 0};
    wchar_t volume[16], full[1024];
    if (GetDriveTypeW(drive) != DRIVE_FIXED ||
        !GetVolumeInformationW(drive, NULL, 0, NULL, NULL, NULL, volume, Py_ARRAY_LENGTH(volume)) ||
        wcscmp(volume, L"NTFS")) return NULL;
    drive[2] = 0;
    if (!QueryDosDeviceW(drive, full, Py_ARRAY_LENGTH(full)) ||
        wcsncmp(full, L"\\Device\\HarddiskVolume", 22)) return NULL;
    size_t prefix = wcslen(full), tail = wcslen(path + 2);
    if (prefix + tail >= Py_ARRAY_LENGTH(full)) return NULL;
    wmemcpy(full + prefix, path + 2, tail + 1);
    UNICODE_STRING name;
    name.Buffer = full;
    name.Length = (USHORT)((prefix + tail) * sizeof(wchar_t));
    name.MaximumLength = sizeof(full);
    OBJECT_ATTRIBUTES attributes;
    InitializeObjectAttributes(&attributes, &name, OBJ_CASE_INSENSITIVE | OBJ_DONT_REPARSE,
                               NULL, NULL);
    IO_STATUS_BLOCK io;
    HANDLE file = NULL;
    typedef NTSTATUS (NTAPI *OpenFileFn)(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES,
        PIO_STATUS_BLOCK, PLARGE_INTEGER, ULONG, ULONG, ULONG, ULONG, PVOID, ULONG);
    HMODULE nt = GetModuleHandleW(L"ntdll.dll");
    OpenFileFn open_file = nt ? (OpenFileFn)GetProcAddress(nt, "NtCreateFile") : NULL;
    if (!open_file || open_file(&file, FILE_READ_ATTRIBUTES, &attributes, &io, NULL, 0,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, FILE_OPEN,
            FILE_OPEN_REQUIRING_OPLOCK | (directory ? FILE_DIRECTORY_FILE : FILE_NON_DIRECTORY_FILE),
            NULL, 0) != 0) return NULL;
    return file;
}

static PyObject *source_watch_begin(PyObject *adapter, PyObject *args) {
    PyObject *path;
    int directory;
    if (!PyArg_ParseTuple(args, "Up:watch_source", &path, &directory)) return NULL;
    if (!source_watch_allowed()) Py_RETURN_NONE;
    SourceWatch *watch = PyMem_Calloc(1, sizeof(*watch));
    if (!watch) return PyErr_NoMemory();
    wchar_t *wide = PyUnicode_AsWideCharString(path, NULL);
    if (!wide) {
        PyMem_Free(watch);
        return NULL;
    }
    watch->io.hEvent = CreateEventW(NULL, TRUE, FALSE, NULL);
    watch->wait = CreateThreadpoolWait(source_watch_break, watch, NULL);
    watch->request.StructureVersion = REQUEST_OPLOCK_CURRENT_VERSION;
    watch->request.StructureLength = sizeof(watch->request);
    watch->request.RequestedOplockLevel = OPLOCK_LEVEL_CACHE_READ | OPLOCK_LEVEL_CACHE_HANDLE;
    watch->request.Flags = REQUEST_OPLOCK_INPUT_FLAG_REQUEST;
    /* After an atomic open, immediately issue the request or close the
       handle. No allocation, Python callback or other file IO in between. */
    Py_BEGIN_ALLOW_THREADS
    if (watch->io.hEvent && watch->wait)
        watch->file = source_watch_open(wide, directory);
    if (watch->file) {
        if (!DeviceIoControl(watch->file, FSCTL_REQUEST_OPLOCK,
                &watch->request, sizeof(watch->request),
                &watch->response, sizeof(watch->response), NULL, &watch->io) &&
            GetLastError() == ERROR_IO_PENDING) {
            watch->pending = 1;
            SetThreadpoolWait(watch->wait, watch->io.hEvent, NULL);
        } else {
            CloseHandle(watch->file);
            watch->file = NULL;
        }
    }
    Py_END_ALLOW_THREADS
    PyMem_Free(wide);
    if (!watch->pending || HasOverlappedIoCompleted(&watch->io)) {
        source_watch_free(watch);
        Py_RETURN_NONE;
    }
    PyObject *owner = PyCapsule_New(watch, "recompyler.source_watch", source_watch_destroy);
    if (!owner) {
        source_watch_free(watch);
        return NULL;
    }
    PyObject *check = PyCFunction_New(&source_watch_method, owner);
    Py_DECREF(owner);
    return check;
}
