
/* Windows process entry and detached feedback compilation. */

static PyObject *typed_run_build(PyObject *adapter, PyObject *unused) {
    PyThreadState *thread = PyThreadState_Get();
    if (thread->interp->audit_hooks || thread->interp->runtime->audit_hooks.head) Py_RETURN_NONE;
    return warm_adapter_build();
}

static PyObject *typed_run_file(PyObject *adapter, PyObject *args) {
    PyObject *script;
    int skip_first_line;
    if (!PyArg_ParseTuple(args, "Up:run_file", &script, &skip_first_line)) return NULL;
    if (PySys_Audit("cpython.run_file", "O", script) < 0) return NULL;
    PyObject *filename = PyUnicode_EncodeFSDefault(script);
    if (!filename) return NULL;
    FILE *file = Py_fopen(script, "rb");
    if (!file) {
        Py_DECREF(filename);
        return NULL;
    }
    if (skip_first_line) {
        int character;
        do {
            character = getc(file);
        } while (character != '\n' && character != EOF);
        if (character == '\n') ungetc(character, file);
    }
    if (Py_MakePendingCalls() < 0) {
        Py_fclose(file);
        Py_DECREF(filename);
        return NULL;
    }
    PyCompilerFlags flags = _PyCompilerFlags_INIT;
    int status = PyRun_AnyFileExFlags(file, PyBytes_AS_STRING(filename), 1, &flags);
    Py_DECREF(filename);
    return PyLong_FromLong(status != 0);
}

static PyObject *typed_run_spawn(PyObject *adapter, PyObject *args) {
    PyObject *worker, *task;
    if (!PyArg_ParseTuple(args, "UU:spawn_run_compiler", &worker, &task)) return NULL;
    PyObject *exe = PySys_GetObject("executable");
    if (!exe || !PyUnicode_CheckExact(exe)) Py_RETURN_FALSE;

    /* All three arguments are absolute filenames. Windows filenames cannot
       contain quotes and none of these filenames ends with a separator. */
    PyObject *command = PyUnicode_FromFormat("\"%U\" -I -S \"%U\" \"%U\"", exe, worker, task);
    if (!command) return NULL;
    wchar_t *program = PyUnicode_AsWideCharString(exe, NULL);
    wchar_t *line = PyUnicode_AsWideCharString(command, NULL);
    Py_DECREF(command);
    BOOL created = FALSE;
    if (program && line) {
        STARTUPINFOW startup = {0};
        PROCESS_INFORMATION process;
        startup.cb = sizeof(startup);
        Py_BEGIN_ALLOW_THREADS
        created = CreateProcessW(program, line, NULL, NULL, FALSE,
                                 CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS,
                                 NULL, NULL, &startup, &process);
        if (created) {
            CloseHandle(process.hThread);
            CloseHandle(process.hProcess);
        }
        Py_END_ALLOW_THREADS
    }
    PyMem_Free(line);
    PyMem_Free(program);
    return PyErr_Occurred() ? NULL : PyBool_FromLong(created);
}

#ifdef RECOMPYLER_WARM_BUILTIN
#define RUN_VERSION_TEXT_(v) #v
#define RUN_VERSION_TEXT(v) RUN_VERSION_TEXT_(v)
#define RUN_WIDE_(v) L##v
#define RUN_WIDE(v) RUN_WIDE_(v)
static int typed_run_checkout(void) {
    /* A different checkout or a normal installation uses the package CLI,
       which can select a different adapter. Avoid starting Python twice. */
    const wchar_t *root = _wgetenv(L"PYTHONPATH");
    if (!root || !*root || wcschr(root, L';') || wcslen(root) > 32700) return 0;
    if (GetFileAttributesW(L"recompyler.py") != INVALID_FILE_ATTRIBUTES ||
        GetFileAttributesW(L"recompyler\\__init__.py") != INVALID_FILE_ATTRIBUTES) return 0;
    const wchar_t suffix[] = L"\\_recompyler_fork.cp"
        RUN_WIDE(RUN_VERSION_TEXT(PY_MAJOR_VERSION)) RUN_WIDE(RUN_VERSION_TEXT(PY_MINOR_VERSION))
        L"-win_amd64.pyd.stamp";
    wchar_t *path = PyMem_RawMalloc((wcslen(root) + Py_ARRAY_LENGTH(suffix)) * sizeof(wchar_t));
    if (!path) return 0;
    wcscpy(path, root);
    wcscat(path, suffix);
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
                              NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    PyMem_RawFree(path);
    if (file == INVALID_HANDLE_VALUE) return 0;
    char stamp[256];
    const char expected[] = RC_WARM_COMPILER_DIGEST " " RC_WARM_FRAME_ABI;
    DWORD length = 0;
    BOOL read = ReadFile(file, stamp, sizeof(stamp), &length, NULL);
    CloseHandle(file);
    while (length && (stamp[length-1] == '\n' || stamp[length-1] == '\r')) length--;
    return read && length == sizeof(expected) - 1 && !memcmp(stamp, expected, length);
}

int Recompyler_RunMain(int argc, wchar_t **argv, int *exitcode) {
    if (argc < 5 || wcscmp(argv[1], L"-m") || wcscmp(argv[2], L"recompyler") ||
        wcscmp(argv[3], L"run") || argv[4][0] == L'-') return 0;
    DWORD attributes = GetFileAttributesW(argv[4]);
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_DIRECTORY) ||
        !typed_run_checkout()) return 0;

    /* Give Py_RunMain exactly the command line of direct script execution.
       It owns __main__, file decoding, tracebacks, exit status, and shutdown. */
    PyConfig config;
    PyConfig_InitPythonConfig(&config);
    wchar_t *command = argv[3];
    argv[3] = argv[0];
    PyStatus status = PyConfig_SetArgv(&config, argc - 3, argv + 3);
    argv[3] = command;
    if (!PyStatus_Exception(status)) status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) Py_ExitStatusException(status);

    PyObject *adapter = PyImport_ImportModule("_recompyler_fork");
    PyObject *bootstrap = adapter ? PyImport_ImportModule("_recompyler_run") : NULL;
    PyObject *script = bootstrap ? PyUnicode_FromWideChar(argv[4], -1) : NULL;
    PyObject *armed = script ? PyObject_CallMethod(bootstrap, "arm_console", "OO", adapter, script) : NULL;
    Py_XDECREF(armed);
    Py_XDECREF(script);
    Py_XDECREF(bootstrap);
    Py_XDECREF(adapter);
    PyErr_Clear();  /* An unavailable private optimization does not affect the script. */
    *exitcode = Py_RunMain();
    return 1;
}
#endif
