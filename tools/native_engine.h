/* Serial, private stdin/stdout worker for trusted applications. No Python
   initialization, import machinery or application callbacks in this process.
   Both streams use raw Windows I/O, never the CRT's text translation. */
typedef struct {
    DWORD status, route, out_size, err_size;
    BYTE *out, *err;
} RcReply;
#include "native_child.h"

enum { RC_CHILD, RC_NATIVE, RC_REUSED, RC_ERROR };
enum { RC_MAX_REQUEST = 1 << 20, RC_MAX_STRINGS = 4096 };
typedef struct {
    RcPlan plans[16];
    uint64_t tick;
    BYTE buffer[262144 + 32];
    int allowed;
} RcEngine;

/* The worker's compiler, CPU configuration and environment are fixed.
   Check the current source even on a hit, including after atomic replacement.
   A decline is cached only if the planner sealed a source-level rejection. */
static RcPlan *rc_lookup(RcEngine *engine, const wchar_t *script) {
    BYTE key[32];
    if (!engine->allowed) return NULL;
    if (!rc_source_key(script, engine->buffer, key)) return NULL;
    RcPlan *victim = engine->plans;
    /* Identical drivers in multiple applications often link the same
       relative names to different bytes. Hash those files once per lookup
       while comparing against consecutive versions of the same manifest. */
    const BYTE *manifest = NULL;
    BYTE graph[32];
    int valid = 0;
    for (int i = 0; i < _countof(engine->plans); ++i) {
        RcPlan *p = &engine->plans[i];
        if (p->plain.pbData && !memcmp(p->key, key, sizeof(key))) {
            if (p->dependencies.pbData &&
                (!manifest || memcmp(manifest, p->dependencies.pbData, 32))) {
                manifest = p->dependencies.pbData;
                valid = rc_graph_key(script, p, engine->buffer, graph);
            }
            if (!p->dependencies.pbData || (valid && !memcmp(graph, p->linked_key, sizeof(graph)))) {
                p->used = ++engine->tick;
                return p;
            }
        }
        if (p->used < victim->used) victim = p;
    }
    /* A missing directory is a cold miss too. Both paths install only a
       reopened recipe, leaving the LRU slot intact on a failed lookup. */
    if (!rc_open_plan(engine->buffer, key, script, victim) &&
        !rc_prepare_source(script, engine->buffer, key, victim)) return NULL;
    victim->used = ++engine->tick;
    return victim;
}

static int rc_send(HANDLE stream, const void *src, DWORD size) {
    const BYTE *p = src;
    while (size) {
        DWORD n;
        if (!WriteFile(stream, p, size, &n, NULL) || !n) return 0;
        p += n;
        size -= n;
    }
    return 1;
}

/* Distinguish a clean EOF between jobs from an interrupted request. */
static int rc_receive(HANDLE stream, void *dst, DWORD size) {
    BYTE *p = dst;
    while (size) {
        DWORD n;
        if (!ReadFile(stream, p, size, &n, NULL)) {
            if (GetLastError() != ERROR_BROKEN_PIPE) return -1;
            n = 0;
        }
        if (!n) return p == dst ? 0 : -1;
        p += n;
        size -= n;
    }
    return 1;
}

static int rc_reply(HANDLE stream, const RcReply *reply) {
    DWORD header[] = {0, reply->status, reply->route, reply->out_size, reply->err_size};
    memcpy(header, "RPR1", 4);
    return rc_send(stream, header, sizeof(header)) &&
           rc_send(stream, reply->out, reply->out_size) &&
           rc_send(stream, reply->err, reply->err_size);
}

static int rc_failure(HANDLE stream, DWORD error) {
    char message[100];
    int n = snprintf(message, sizeof(message), "recompyler engine: request failed (Windows error %lu)\r\n", error);
    RcReply reply = {1, RC_ERROR, 0, (DWORD)n, NULL, (BYTE *)message};
    return rc_reply(stream, &reply);
}

static int rc_absolute(const wchar_t *s) {
    return (s[0] == L'\\' && s[1] == L'\\') ||
           (((s[0] >= L'A' && s[0] <= L'Z') || (s[0] >= L'a' && s[0] <= L'z')) &&
            s[1] == L':' && (s[2] == L'\\' || s[2] == L'/'));
}

static int rc_dispatch(RcEngine *engine, HANDLE stream, const wchar_t *exe,
                       const wchar_t *cwd, int argc, wchar_t **argv) {
    if (!rc_absolute(cwd) || !rc_absolute(argv[0])) return rc_failure(stream, ERROR_INVALID_NAME);
    DWORD attrs = GetFileAttributesW(cwd);
    if (attrs == INVALID_FILE_ATTRIBUTES || !(attrs & FILE_ATTRIBUTE_DIRECTORY))
        return rc_failure(stream, ERROR_DIRECTORY);
    RcPlan *plan = rc_lookup(engine, argv[0]);
    RcReply reply = {0};
    if (plan) {
        RcResult result;
        reply.route = plan->image.mem ? RC_REUSED : RC_NATIVE;
        if (rc_run_plan(plan, argc, argv, 0, 0, &result, 1)) {
            size_t n = strlen(result.data);
            memcpy(result.data + n, "\r\n", 2);
            reply.out = (BYTE *)result.data;
            reply.out_size = (DWORD)n + 2;
            int sent = rc_reply(stream, &reply);
            rc_result_free(&result);
            return sent;
        }
        rc_result_free(&result);
    }
    /* Only a pre-output decline may reach this point. Never replay a child
       or a completed native call, even on a capture or transport error. */
    reply.route = RC_CHILD;
    int captured = rc_child(exe, cwd, argc, argv, !plan && engine->allowed, &reply);
    int sent = captured ? rc_reply(stream, &reply) : rc_failure(stream, GetLastError());
    free(reply.out);
    free(reply.err);
    return sent;
}

static int rc_request(RcEngine *engine, HANDLE stream, const wchar_t *exe,
                      char *body, DWORD bytes, DWORD count) {
    /* Convert a complete, bounded frame at once, retaining embedded NUL
       separators. Exactly count strings must consume the entire body. */
    wchar_t *text = malloc(bytes * sizeof(*text));
    wchar_t **argv = malloc(count * sizeof(*argv));
    int sent;
    if (!text || !argv) {
        sent = rc_failure(stream, ERROR_OUTOFMEMORY);
        goto done;
    }
    int size = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, body, bytes, text, bytes);
    if (!size || text[size - 1]) goto invalid;
    int at = 0;
    for (DWORD i = 0; i < count; ++i) {
        if (at >= size) goto invalid;
        argv[i] = text + at;
        at += (int)wcslen(argv[i]) + 1;
    }
    if (at != size) goto invalid;
    sent = rc_dispatch(engine, stream, exe, argv[0], (int)count - 1, argv + 1);
    goto done;
invalid:
    sent = rc_failure(stream, ERROR_INVALID_DATA);
done:
    free(text);
    free(argv);
    return sent;
}

/* A relative cache root is relative to the worker, even when requests
   target different project directories. Normalize once before any child. */
static int rc_engine_root(void) {
    const wchar_t *roots[] = {L"RECOMPYLER_LIBRARY_CACHE", L"RECOMPYLER_CACHE"};
    for (int i = 0; i < _countof(roots); ++i) {
        wchar_t relative[4096], full[4096];
        DWORD n = GetEnvironmentVariableW(roots[i], relative, _countof(relative));
        if (!n) continue;
        if (n >= _countof(relative)) return 0;
        n = GetFullPathNameW(relative, _countof(full), full, NULL);
        return n && n < _countof(full) && SetEnvironmentVariableW(roots[i], full);
    }
    return 1;
}

static int rc_engine_main(const wchar_t *exe) {
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE), output = GetStdHandle(STD_OUTPUT_HANDLE);
    if (!rc_engine_root()) return 2;
    RcEngine *engine = calloc(1, sizeof(*engine));
    if (!engine) return 2;
    engine->allowed = rc_native_allowed();
    int status = 2;
    for (;;) {
        DWORD header[3];
        int got = rc_receive(input, header, sizeof(header));
        if (!got) { status = 0; break; }
        if (got < 0 || memcmp(header, "RPE1", 4) || header[1] > RC_MAX_REQUEST ||
            header[2] < 2 || header[2] > RC_MAX_STRINGS || header[1] < header[2]) break;
        char *body = malloc(header[1]);
        if (!body) break;
        int ok = rc_receive(input, body, header[1]) == 1 &&
                 rc_request(engine, output, exe, body, header[1], header[2]);
        free(body);
        if (!ok) break;
    }
    for (int i = 0; i < _countof(engine->plans); ++i) rc_plan_free(&engine->plans[i]);
    free(engine);
    return status;
}
