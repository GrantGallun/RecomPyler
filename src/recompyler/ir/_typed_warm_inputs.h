/* Build-time source/provider digest and a cheap live file-change check.
   The pack carries the training snapshot, including NTFS ChangeTime so an
   in-place edit with restored last-write time still invalidates the pack. */
#include "recompyler_warm_build.h"

enum { WARM_FORMAT = 3 };
static const wchar_t *const warm_compiler_files[] = RC_WARM_COMPILER_FILES;
static const wchar_t *const warm_package_files[] = RC_WARM_PACKAGE_FILES;
enum { WARM_INPUT_COUNT = Py_ARRAY_LENGTH(warm_compiler_files) + Py_ARRAY_LENGTH(warm_package_files) };

typedef struct {
    uint64_t id, change, write, size;
} WarmFileStamp;

static int warm_directory_stamps(wchar_t *path, const wchar_t *const *names,
                                  size_t count, WarmFileStamp *stamps, int *present) {
    HANDLE directory = CreateFileW(path, FILE_LIST_DIRECTORY,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        NULL, OPEN_EXISTING, FILE_FLAG_BACKUP_SEMANTICS, NULL);
    if (directory == INVALID_HANDLE_VALUE) {
        DWORD error = GetLastError();
        *present = error != ERROR_FILE_NOT_FOUND && error != ERROR_PATH_NOT_FOUND &&
                   error != ERROR_INVALID_NAME;
        return 0;
    }
    *present = 1;

    /* Find all tracked files in one directory stream, regardless of enumeration
       order. This also rejects missing, redirected and duplicate inputs. */
    union { FILE_ID_BOTH_DIR_INFO align; char data[16384]; } buffer;
    FILE_INFO_BY_HANDLE_CLASS type = FileIdBothDirectoryRestartInfo;
    /* Valid file IDs are nonzero. Reuse each stamp as its own presence
       flag so adding compiler inputs cannot overflow a fixed-width mask. */
    memset(stamps, 0, count * sizeof(*stamps));
    /* The directory supplies lengths, but its names are not NUL terminated.
       Bucket the build inputs once per scan and compare the full name on
       every candidate. One-based links leave zero as the end of a chain. */
    size_t heads[64] = {0};
    struct { size_t length, next; } inputs[WARM_INPUT_COUNT];
    for (size_t i = 0; i < count; i++) {
        size_t length = wcslen(names[i]), bucket = length % Py_ARRAY_LENGTH(heads);
        inputs[i].length = length;
        inputs[i].next = heads[bucket];
        heads[bucket] = i + 1;
    }
    size_t found = 0;
    while (GetFileInformationByHandleEx(directory, type, buffer.data, sizeof(buffer.data))) {
        FILE_ID_BOTH_DIR_INFO *entry = (FILE_ID_BOTH_DIR_INFO *)buffer.data;
        do {
            size_t length = entry->FileNameLength / sizeof(wchar_t);
            for (size_t link = heads[length % Py_ARRAY_LENGTH(heads)]; link; ) {
                size_t i = link - 1;
                link = inputs[i].next;
                if (inputs[i].length != length || wmemcmp(names[i], entry->FileName, length)) continue;
                if (stamps[i].id || !entry->FileId.QuadPart || !entry->ChangeTime.QuadPart ||
                    (entry->FileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT))) {
                    found = 0;
                    goto done;
                }
                ++found;
                stamps[i] = (WarmFileStamp){entry->FileId.QuadPart, entry->ChangeTime.QuadPart,
                                           entry->LastWriteTime.QuadPart, entry->EndOfFile.QuadPart};
                break;
            }
            if (!entry->NextEntryOffset) break;
            entry = (FILE_ID_BOTH_DIR_INFO *)((char *)entry + entry->NextEntryOffset);
        } while (1);
        if (found == count) break;
        type = FileIdBothDirectoryInfo;
    }
done:
    CloseHandle(directory);
    return found == count;
}

static PyObject *warm_stamps_at(PyObject *root, int *present) {
    Py_ssize_t length;
    wchar_t *path = PyUnicode_AsWideCharString(root, &length);
    if (!path) return NULL;
    const wchar_t package[] = L"\\recompyler";
    const wchar_t ir[] = L"\\ir";
    PyObject *result = NULL;
    WarmFileStamp stamps[WARM_INPUT_COUNT];
    if (wcslen(path) != (size_t)length) goto done;
    const wchar_t *prefix = length ? path : L".";
    if (!length) length = 1;
    wchar_t *directory = PyMem_New(wchar_t, length + Py_ARRAY_LENGTH(package) + Py_ARRAY_LENGTH(ir));
    if (!directory) {
        PyErr_NoMemory();
        goto done;
    }
    wmemcpy(directory, prefix, length);
    wcscpy(directory + length, package);
    if (warm_directory_stamps(directory, warm_package_files, Py_ARRAY_LENGTH(warm_package_files),
                              stamps + Py_ARRAY_LENGTH(warm_compiler_files), present)) {
        wcscpy(directory + length + Py_ARRAY_LENGTH(package) - 1, ir);
        int ir_present;
        if (warm_directory_stamps(directory, warm_compiler_files, Py_ARRAY_LENGTH(warm_compiler_files),
                                  stamps, &ir_present))
            result = PyBytes_FromStringAndSize((const char *)stamps, sizeof(stamps));
    }
    PyMem_Free(directory);
done:
    PyMem_Free(path);
    return result;
}

static PyObject *warm_file_stamps(void) {
    /* Stop at the first candidate even if an input is missing. A partial
       checkout must not enable packs from a later compiler installation. */
    PyObject *path = PySys_GetObject("path");
    if (!path || !PyList_CheckExact(path)) return NULL;
    for (Py_ssize_t i = 0; i < PyList_GET_SIZE(path); i++) {
        PyObject *root = PyList_GET_ITEM(path, i);
        if (!PyUnicode_CheckExact(root)) continue;
        int present = 0;
        PyObject *result = warm_stamps_at(root, &present);
        if (present || result || PyErr_Occurred()) return result;
    }
    return NULL;
}

static PyObject *warm_adapter_build(void) {
#ifdef RECOMPYLER_WARM_BUILTIN
    PyObject *image = image_info(GetModuleHandleW(NULL));
    if (!image || image == Py_None) return image;
    PyObject *build = Py_NewRef(PyTuple_GET_ITEM(image, 0));
    Py_DECREF(image);
    return build;
#else
    return PyUnicode_FromString(RC_WARM_ADAPTER_BUILD);
#endif
}

static PyObject *warm_signature(PyObject *image, int trained, PyObject *root) {
    PyObject *version = PySys_GetObject("version");
    if (!version || !PyUnicode_CheckExact(version) || !RC_WARM_COMPILER_DIGEST[0]) return NULL;
    int present = 0;
    PyObject *stamps = root ? warm_stamps_at(root, &present) : warm_file_stamps();
    if (!stamps) return NULL;
    PyObject *adapter_build = warm_adapter_build();
    PyObject *build = PyTuple_GET_ITEM(image, 0), *signature = NULL;
    if (adapter_build && adapter_build != Py_None) {
        signature = trained ?
            Py_BuildValue("(iOOsOOs)", WARM_FORMAT, build, version, RC_WARM_COMPILER_DIGEST,
                          adapter_build, stamps, "trained") :
            Py_BuildValue("(iOOsOO)", WARM_FORMAT, build, version, RC_WARM_COMPILER_DIGEST,
                          adapter_build, stamps);
    }
    Py_XDECREF(adapter_build);
    Py_DECREF(stamps);
    return signature;
}

static PyObject *warm_cache_signature(PyObject *adapter, PyObject *args) {
    PyObject *root = NULL;
    if (!PyArg_ParseTuple(args, "|U:cache_signature", &root)) return NULL;
    PyObject *image = python_image(NULL, NULL);
    if (!image || image == Py_None) return image;
    PyObject *signature = warm_signature(image, 0, root);
    Py_DECREF(image);
    if (!signature && !PyErr_Occurred()) Py_RETURN_NONE;
    return signature;
}
