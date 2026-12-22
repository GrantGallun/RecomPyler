/* One fresh process per decline. The child never sees the engine's request
   or reply handles, and its cwd and environment changes stay in the child. */
#include <process.h>

/* In a quoted CRT argument, double backslashes before the closing quote
   or a literal quote, then escape the literal quote itself. */
static wchar_t *rc_child_command(const wchar_t *exe, int argc, wchar_t **argv, int plan) {
    const size_t limit = 32767;  /* CreateProcessW counts the trailing NUL */
    wchar_t *line = malloc(limit * sizeof(wchar_t));
    if (!line) return NULL;
    int prefix = _snwprintf_s(line, limit, _TRUNCATE, L"\"%ls\" run %ls", exe,
                              plan ? L"--native --engine-child" : L"--engine-fallback");
    if (prefix < 0) goto too_long;
    size_t used = (size_t)prefix;
    for (int i = 0; i < argc; ++i) {
        if (used + 3 >= limit) goto too_long;
        line[used++] = L' ';
        line[used++] = L'"';
        const wchar_t *p = argv[i];
        for (;;) {
            size_t n = wcsspn(p, L"\\");
            p += n;
            if (*p == L'"' || !*p) n = 2 * n + (*p == L'"');
            if (used + n + 1 >= limit) goto too_long;
            wmemset(line + used, L'\\', n);
            used += n;
            if (!*p) break;
            line[used++] = *p++;
        }
        line[used++] = L'"';
    }
    line[used] = 0;
    return line;
too_long:
    free(line);
    SetLastError(ERROR_FILENAME_EXCED_RANGE);
    return NULL;
}

typedef struct {
    HANDLE reader, thread, failed;
    BYTE *data;
    DWORD size, error;
} RcChildPipe;

/* Drain both streams concurrently. Waiting for exit before draining, or
   reading stdout to completion first, can deadlock on a full pipe. */
static unsigned __stdcall rc_child_drain(void *arg) {
    RcChildPipe *pipe = arg;
    const DWORD limit = 16u << 20;
    BYTE block[8192];
    DWORD count, capacity = 0;
    for (;;) {
        if (!ReadFile(pipe->reader, block, sizeof(block), &count, NULL)) {
            DWORD error = GetLastError();
            if (error == ERROR_BROKEN_PIPE) return 0;
            pipe->error = error;
            break;
        }
        if (!count) continue;
        if (count > limit - pipe->size) {
            pipe->error = ERROR_FILE_TOO_LARGE;
            break;
        }
        if (pipe->size + count > capacity) {
            capacity = capacity ? 2 * capacity : sizeof(block);
            BYTE *data = realloc(pipe->data, capacity);
            if (!data) {
                pipe->error = ERROR_OUTOFMEMORY;
                break;
            }
            pipe->data = data;
        }
        memcpy(pipe->data + pipe->size, block, count);
        pipe->size += count;
    }
    SetEvent(pipe->failed);
    return 1;
}

static int rc_child(const wchar_t *exe, const wchar_t *cwd, int argc, wchar_t **argv,
                    int plan, RcReply *reply) {
    wchar_t *line = rc_child_command(exe, argc, argv, plan);
    if (!line) return 0;
    SECURITY_ATTRIBUTES inherit = {sizeof(inherit), NULL, TRUE};
    STARTUPINFOEXW startup = {0};
    PROCESS_INFORMATION process = {0};
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits = {0};
    RcChildPipe pipes[2] = {0};
    HANDLE stdio[3] = {NULL}, job = NULL, failed = NULL;
    SIZE_T bytes = 0;
    int initialized = 0, captured = 0;
    DWORD error;

    /* Assign at creation, so even a controller timeout during startup
       cannot orphan a suspended child. Never run outside the job. */
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    job = CreateJobObjectW(NULL, NULL);
    if (!job || !SetInformationJobObject(job, JobObjectExtendedLimitInformation,
                                        &limits, sizeof(limits))) goto done;
    failed = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (!failed) goto done;
    stdio[0] = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                           &inherit, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (stdio[0] == INVALID_HANDLE_VALUE) goto done;
    for (int i = 0; i < 2; ++i) {
        RcChildPipe *pipe = &pipes[i];
        pipe->failed = failed;
        if (!CreatePipe(&pipe->reader, &stdio[i + 1], &inherit, 0) ||
            !SetHandleInformation(pipe->reader, HANDLE_FLAG_INHERIT, 0)) goto done;
        pipe->thread = (HANDLE)_beginthreadex(NULL, 0, rc_child_drain, pipe, 0, NULL);
        if (!pipe->thread) goto done;
    }
    startup.StartupInfo.cb = sizeof(startup);
    startup.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
    startup.StartupInfo.hStdInput = stdio[0];
    startup.StartupInfo.hStdOutput = stdio[1];
    startup.StartupInfo.hStdError = stdio[2];
    InitializeProcThreadAttributeList(NULL, 2, 0, &bytes);
    startup.lpAttributeList = malloc(bytes);
    if (!startup.lpAttributeList ||
        !InitializeProcThreadAttributeList(startup.lpAttributeList, 2, 0, &bytes)) goto done;
    initialized = 1;
    if (!UpdateProcThreadAttribute(startup.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                                   stdio, sizeof(stdio), NULL, NULL) ||
        !UpdateProcThreadAttribute(startup.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST,
                                   &job, sizeof(job), NULL, NULL)) goto done;
    /* A hidden console still starts a console host. Pipe-only jobs can opt
       out without changing the inherited handles or job containment. */
    DWORD console = rc_enabled(L"RECOMPYLER_ENGINE_CONSOLE", L'0') ? DETACHED_PROCESS : CREATE_NO_WINDOW;
    if (!CreateProcessW(exe, line, NULL, NULL, TRUE, console | EXTENDED_STARTUPINFO_PRESENT,
                        NULL, cwd, &startup.StartupInfo, &process)) goto done;
    HANDLE waits[] = {process.hProcess, failed};
    if (WaitForMultipleObjects(2, waits, FALSE, INFINITE) == WAIT_OBJECT_0)
        captured = GetExitCodeProcess(process.hProcess, &reply->status);
done:
    error = GetLastError();
    if (initialized) DeleteProcThreadAttributeList(startup.lpAttributeList);
    free(startup.lpAttributeList);
    free(line);
    /* Close all writers before joining readers, including any inherited by
       descendants that otherwise could hold a pipe open indefinitely. */
    if (job) CloseHandle(job);
    if (process.hThread) CloseHandle(process.hThread);
    if (process.hProcess) CloseHandle(process.hProcess);
    for (int i = 0; i < 3; ++i)
        if (stdio[i] && stdio[i] != INVALID_HANDLE_VALUE) CloseHandle(stdio[i]);
    for (int i = 0; i < 2; ++i) {
        if (pipes[i].thread) {
            WaitForSingleObject(pipes[i].thread, INFINITE);
            CloseHandle(pipes[i].thread);
        }
        if (pipes[i].reader) CloseHandle(pipes[i].reader);
        if (pipes[i].error) {
            captured = 0;
            error = pipes[i].error;
        }
    }
    if (failed) CloseHandle(failed);
    reply->out = pipes[0].data;
    reply->out_size = pipes[0].size;
    reply->err = pipes[1].data;
    reply->err_size = pipes[1].size;
    if (!captured) SetLastError(error);
    return captured;
}
