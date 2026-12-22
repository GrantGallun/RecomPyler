/* Opt-in scripted numeric entry. The on-disk plan contains slot indices
   and instructions only. Validate the authenticated plan before layout.
   Any decline before printing transfers the original argv to Py_Main. */
#include <bcrypt.h>
#include <wincrypt.h>
#include <errno.h>
#include <inttypes.h>
#include "_typed_stencils_gen.h"
#define RC_ST_POLL_MASK 0
#include "_typed_stencil_core.h"
#include "native_abi.h"

int rc_parse_double(const wchar_t *text, int64_t *bits);
int rc_format_double(int64_t bits, char *output, int precision);

#define RC_MAP_ALLOC malloc
#define RC_MAP_FREE free
#include "_typed_stencil_maps.h"
#undef RC_MAP_FREE
#undef RC_MAP_ALLOC

typedef struct RcNativeLoop RcNativeLoop;
enum { RC_NATIVE_CALL = 90 };
typedef struct { void *entry; unsigned arity, pure; } RcCall;
typedef struct { void *entry; unsigned depth; int64_t args[4], value; } RcMemo;

typedef struct {
    RcMapStorage maps;  /* common prefix for the shared map helpers */
    RcListStorage lists;
    RcNativeLoop *loops[8];
    unsigned loop_count;
    uint64_t simd_loops, simd_items;
    unsigned depth, count;
    StencilTrampolineFn invoke;
    RcCall *calls;
    RcMemo *memo;
} RcNativeCtx;

/* Recursive bodies have integer arguments and one integer result. A
   leading borrowed array stays at its caller's slot pair. Its contents
   can change between calls, so only scalar-only bodies are memoized. */
static int rc_is_call(uint64_t id) {
    return id >= RC_NATIVE_CALL && id < RC_NATIVE_CALL + 8;
}

static int64_t rc_native_call(int64_t *slots, int64_t a, int64_t b, int64_t d) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    if (ctx->depth >= 64) return -1;
    int base = (int)(b / 8);
    RcCall *fn = ctx->calls + base;
    if (!fn->entry) return -1;
    const int64_t *args = slots + a / 8;
    size_t bytes = fn->arity * sizeof(int64_t);
    RcMemo *memo = NULL;
    if (fn->pure && ctx->memo) {
        uint64_t hash = (unsigned)base * 131u + ctx->depth;
        for (unsigned i = 0; i < fn->arity; i++)
            hash = (hash ^ (uint64_t)args[i]) * UINT64_C(11400714819323198485);
        memo = ctx->memo + (hash >> 52);
        if (memo->entry == fn->entry && memo->depth == ctx->depth &&
                !memcmp(memo->args, args, bytes)) {
            slots[d / 8] = memo->value;
            return 0;
        }
    }
    int64_t frame[ST_SLOT_EXEC_CTX + 1];
    memcpy(frame, slots, ctx->count * sizeof(int64_t));
    memcpy(frame + base, args, bytes);
    frame[ST_SLOT_EXEC_CTX] = slots[ST_SLOT_EXEC_CTX];
    uintptr_t breaker = 0;
    ctx->depth++;
    int64_t tag = ctx->invoke(fn->entry, frame, &breaker);
    ctx->depth--;
    if (tag != 1) return -1;
    if (memo) {
        memo->entry = fn->entry;
        memo->depth = ctx->depth;
        memcpy(memo->args, args, bytes);
        memo->value = frame[0];
    }
    slots[d / 8] = frame[0];
    return 0;
}

static const StencilHelperFn rc_map_helpers[] = { RC_MAP_HELPERS };

static RcListStorage *rc_st_storage(int64_t *slots) {
    RcNativeCtx *ctx = (RcNativeCtx *)(uintptr_t)slots[ST_SLOT_EXEC_CTX];
    return &ctx->lists;
}
#define RC_ST_REALLOC realloc
#include "_typed_stencil_lists.h"
#undef RC_ST_REALLOC

static StencilHelperFn rc_list_helper(uint64_t id) {
    switch (id) {
        case ST_HELPER_LOCAL_FILL: return rc_st_local_fill;
        case ST_HELPER_LOCAL_APPEND: return rc_st_local_append;
        case ST_HELPER_LOCAL_RANGE: return rc_st_local_range;
        case ST_HELPER_LOCAL_POP: return rc_st_local_pop;
        case ST_HELPER_LOCAL_CLEAR: return rc_st_local_clear;
        case ST_HELPER_LOCAL_REVERSE: return rc_st_local_reverse;
        default: return NULL;
    }
}

static int rc_list_slot(const uint8_t *owned, int offset) {
    int slot = offset / 8;
    return owned[slot] || (slot && owned[slot - 1]);
}

static int rc_enabled(const wchar_t *key, wchar_t match);
#include "native_simd.h"

#pragma pack(push, 1)
typedef struct { uint32_t count, nargs, arrays, length; } RcHeader;
typedef struct { uint32_t slot, kind, index; int64_t literal; } RcInput;
typedef struct { int32_t op, a, b, dst; uint64_t imm; int32_t target; } RcRow;
#pragma pack(pop)

static int rc_integer(const wchar_t *text, int64_t *dest) {
    const wchar_t *p = text + (*text == L'-' || *text == L'+');
    if (!*p || wcslen(p) > 19 || wcsspn(p, L"0123456789") != wcslen(p)) return 0;
    wchar_t *end;
    errno = 0;
    *dest = wcstoll(text, &end, 10);
    return errno != ERANGE && !*end;
}

static int rc_decode(RcStInst *pi, const RcRow *row, const RcHeader *h, const uint8_t *owned) {
    int op = row->op, last = (h->count - 1) * 8;
    if (op < 0 || op >= STENCIL_COUNT || row->target < 0 || row->target >= (int)h->length ||
        !rc_st_operands_ok(&STENCIL_DESCS[op], last, h->length, row->a, row->b,
                           row->dst, row->imm, row->target)) return 0;
    if (op == ST_CALL_HELPER && row->imm >= ST_HELPER_VDICT_NEW &&
        row->imm <= ST_HELPER_VDICT_NEXT_ITEM) {
        /* Map iteration reads and writes four adjacent slots. Never let
           these hidden operands overlap a list pointer or length. */
        if (!rc_st_map_span_ok(row->imm, row->a, row->dst, last)) return 0;
        if (row->imm != ST_HELPER_VSET_ADD && rc_list_slot(owned, row->dst)) return 0;
        if (row->imm == ST_HELPER_VDICT_NEXT_ITEM && rc_list_slot(owned, row->b)) return 0;
        if (row->imm >= ST_HELPER_VDICT_ITER_INIT) {
            int state = row->imm == ST_HELPER_VDICT_ITER_INIT ? row->dst : row->a;
            for (int i = 0; i < 4; ++i)
                if (rc_list_slot(owned, state + 8 * i)) return 0;
        }
    } else if (op == ST_CALL_HELPER && rc_is_call(row->imm)) {
        int extra = (int)((row->imm - RC_NATIVE_CALL) % 4) * 8;
        if (row->a > last - extra || row->b > last - extra || row->target < 2 ||
            rc_list_slot(owned, row->dst)) return 0;
        for (int i = 0; i <= extra; i += 8)
            if (rc_list_slot(owned, row->a + i) || rc_list_slot(owned, row->b + i)) return 0;
    } else if ((op >= ST_SEQ_NEXT && op <= ST_INIT_FILL) || op == ST_CALL_HELPER) {
        if (row->a < 0 || row->a >= last || (row->a & 7) || !owned[row->a / 8]) return 0;
        if (op == ST_CALL_HELPER &&
            (!rc_list_helper(row->imm) ||
             (row->imm == ST_HELPER_LOCAL_RANGE && row->b >= last) ||
             (row->imm == ST_HELPER_LOCAL_POP && rc_list_slot(owned, row->dst)))) return 0;
    } else if (op == ST_RANGE_STEP_NEXT) {
        if (row->a >= last || rc_list_slot(owned, row->a) || rc_list_slot(owned, row->a + 8) ||
            rc_list_slot(owned, row->dst)) return 0;
    } else if (op == ST_CALL_F64_1) {
        if (row->imm >= ST_MATH_COUNT || rc_list_slot(owned, row->dst)) return 0;
    } else if (!(op <= ST_FSQRT || (op >= ST_BR_ILT && op <= ST_RANGE_NEXT) ||
                 (op >= ST_IMUL_ADD_MASK && op <= ST_ILSHIFT_MASK) ||
                 op == ST_RET_I64 || op == ST_RET_F64 ||
                 op == ST_RET_BOOL || op == ST_RET_NONE || op == ST_DEOPT)) return 0;
    pi->st_id = op;
    pi->off_a = row->a;
    pi->off_b = row->b;
    pi->off_d = row->dst;
    pi->imm64 = row->imm;
    pi->target = row->target;
    return 1;
}

/* All output is buffered until the last field is checked. User literals
   are data only. At most 512 literal bytes and 12 numeric fields fit. */
static int rc_output(const BYTE *p, size_t length, const RcHeader *h,
                     const uint8_t *owned, const int64_t *slots) {
    char line[512 + 12 * 336 + 1];
    const BYTE *end = p + length;
    char *out = line;
    int fields = 0;
    while (p < end) {
        unsigned tag = *p++;
        if (tag < 128) {
            if (!tag || end - p < tag) return 0;
            for (unsigned j = 0; j < tag; ++j)
                if (p[j] < 32 || p[j] > 126) return 0;
            memcpy(out, p, tag);
            out += tag;
            p += tag;
            continue;
        }
        if (++fields > 12 || tag > 148 || p == end) return 0;
        unsigned slot = *p++;
        /* A text length may be returned as an integer. Never format a pointer. */
        if (slot >= h->count || owned[slot] || (slot && owned[slot - 1] && tag != 128)) return 0;
        int64_t value = slots[slot];
        if (tag == 128) {
            int chars = snprintf(out, 336, "%" PRId64, value);
            if (chars < 0 || chars >= 336) return 0;
            out += chars;
        } else if (tag == 129) {
            memcpy(out, value ? "True" : "False", value ? 4 : 5);
            out += value ? 4 : 5;
        } else {
            if (!rc_format_double(value, out, (int)tag - 131)) return 0;
            out += strlen(out);
        }
    }
    if (!fields) return 0;
    *out = 0;
    puts(line);
    return 1;
}

/* Convert Windows UTF-16 argv once per launch. The number of code
   points cannot exceed the number of code units. Preserve lone surrogates
   and combine only a valid high/low pair. */
static int rc_text_arg(int64_t *slots, int base, const wchar_t *input) {
    int64_t *data = rc_st_reserve(slots, base, (int64_t)wcslen(input), 0);
    if (!data) return 0;
    int64_t length = 0;
    while (*input) {
        uint32_t point = *input++;
        if (point >= 0xd800 && point <= 0xdbff && *input >= 0xdc00 && *input <= 0xdfff) {
            point = 0x10000 + ((point - 0xd800) << 10) + (*input++ - 0xdc00);
        }
        data[length++] = point;
    }
    slots[base + 1] = length;
    return 1;
}

static int rc_execute(const BYTE *data, DWORD size, int argc, wchar_t **argv, int stats, int cold) {
    if (size < sizeof(RcHeader)) return 0;
    const RcHeader *h = (const RcHeader *)data;
    if (!h->count || h->count > STENCIL_MAX_SLOTS || h->nargs > STENCIL_MAX_ARGS ||
        h->arrays > STENCIL_MAX_LOCAL_ARRS || !h->length || h->length > STENCIL_MAX_INSTS)
        return 0;
    size_t fixed = sizeof(*h) + h->nargs * sizeof(RcInput) + h->arrays * 4 + h->length * sizeof(RcRow);
    if (size < fixed || size - fixed > 512) return 0;
    size_t output = size - fixed;
    const RcInput *args = (const RcInput *)(h + 1);
    const uint32_t *arrays = (const uint32_t *)(args + h->nargs);
    const RcRow *rows = (const RcRow *)(arrays + h->arrays);
    int64_t slots[ST_SLOT_EXEC_CTX + 1] = {0};
    uint8_t indices[STENCIL_MAX_LOCAL_ARRS], owned[STENCIL_MAX_SLOTS] = {0};
    for (unsigned i = 0; i < h->nargs; i++) {
        const RcInput *arg = &args[i];
        if (arg->slot >= h->count || arg->index >= (unsigned)argc || arg->kind > 2) return 0;
        if (arg->kind == 2) {
            if (!arg->index || arg->slot + 1 >= h->count) return 0;
            continue;
        }
        slots[arg->slot] = arg->literal;
        if (arg->index) {
            const wchar_t *input = argv[arg->index];
            if (arg->kind == 1) {
                if (!rc_parse_double(input, &slots[arg->slot])) return 0;
            } else if (!rc_integer(input, &slots[arg->slot])) return 0;
        }
    }
    for (unsigned i = 0; i < h->arrays; i++) {
        unsigned slot = arrays[i];
        if (slot >= h->count - 1 || owned[slot] || owned[slot + 1] || (slot && owned[slot - 1])) return 0;
        indices[i] = (uint8_t)slot;
        owned[slot] = 1;
    }
    for (unsigned i = 0; i < h->nargs; ++i) {
        unsigned slot = args[i].slot;
        if (args[i].kind == 2 ? !owned[slot] : rc_list_slot(owned, slot * 8)) return 0;
    }
    int success = 0, n = (int)h->length;
    RcStInst *program = calloc(n, sizeof(RcStInst));
    size_t *offsets = malloc((n + 1) * sizeof(size_t));
    RcNativeCtx ctx = {0};
    ctx.maps.reuse = 1;
    ctx.count = h->count;
    slots[ST_SLOT_EXEC_CTX] = (int64_t)(uintptr_t)&ctx;
    unsigned char *mem = NULL;
    int64_t *scratch = NULL;
    if (!program || !offsets) goto done;
    for (int i = 0; i < n; ++i) {
        if (!rc_decode(&program[i], rows + i, h, owned)) goto done;
        if (program[i].st_id == ST_CALL_HELPER && rc_is_call(program[i].imm64)) {
            const RcRow *entry = rows + program[i].target;
            if (entry[-2].op != ST_CALL_HELPER || entry[-2].imm != rows[i].imm ||
                entry[-2].b != rows[i].b || entry[-2].target != rows[i].target ||
                entry[-1].op != ST_JMP || entry[-1].target <= rows[i].target ||
                entry[-1].target >= n || rows[entry[-1].target - 1].op != ST_RET_I64) goto done;
            /* Child frames cannot own or resize buffers. Their branches
               must stay within this one body and every nested call must
               go back to the same entry with the same signature. */
            int start = rows[i].target, end = entry[-1].target;
            if (i != start - 2 && (i < start || i >= end)) goto done;
            if (i == start - 2) {
                for (int j = start; j < end; j++) {
                    const RcRow *r = rows + j;
                    if (r->op == ST_CALL_HELPER) {
                        if (r->target != start || r->imm != rows[i].imm || r->b != rows[i].b) goto done;
                    } else if (r->op >= ST_BR_ILT && r->op <= ST_JMP) {
                        if (r->target <= j || r->target >= end) goto done;
                    } else if (r->op == ST_ARR_LOAD) {
                        if (rows[i].imm < RC_NATIVE_CALL + 4) goto done;
                    } else if (!(r->op <= ST_FSQRT || r->op == ST_DEOPT ||
                                (r->op == ST_RET_I64 && j == end - 1) ||
                                (r->op >= ST_IMUL_ADD_MASK && r->op <= ST_ILSHIFT_MASK))) goto done;
                }
            }
            if (!ctx.calls) {
                ctx.calls = calloc(h->count, sizeof(RcCall));
                if (!ctx.calls) goto done;
                ctx.memo = calloc(4096, sizeof(RcMemo));
            }
        }
        if (program[i].st_id == ST_RET_NONE && program[i].imm64 != output) goto done;
    }
    if (!stencil_is_terminator(program[n - 1].st_id)) goto done;
    if (!ctx.calls && h->arrays && !rc_enabled(L"RECOMPYLER_STENCIL_SIMD", L'0'))
        rc_native_schedule(&ctx, program, n, owned);
    RcFusionStats fusion = {0};
    /* A call target must retain an independent machine-code entry. */
    size_t bytes = rc_f_layout(program, n, offsets, ctx.calls == NULL, &fusion);
    mem = VirtualAlloc(NULL, bytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!mem) goto done;
    rc_st_init_code(mem);
    ctx.invoke = (StencilTrampolineFn)mem;
    for (int i = 0; i < n; i++) {
        RcStInst *pi = program + i;
        if (pi->fused) {
            memcpy(mem + offsets[i], pi->bytes, pi->size);
            continue;
        }
        uint64_t v = pi->imm64;
        if (pi->st_id == ST_CALL_HELPER) {
            if (v == UINT64_MAX) v = (uintptr_t)rc_native_vector;
            else if (rc_is_call(v)) {
                RcCall *fn = ctx.calls + pi->off_b / 8;
                void *entry = mem + offsets[pi->target];
                if (fn->entry && fn->entry != entry) goto done;
                fn->entry = entry;
                fn->arity = 1 + (unsigned)(v - RC_NATIVE_CALL) % 4;
                fn->pure = v < RC_NATIVE_CALL + 4;
                v = (uintptr_t)rc_native_call;
            }
            else if (v >= ST_HELPER_VDICT_NEW && v <= ST_HELPER_VDICT_NEXT_ITEM)
                v = (uintptr_t)rc_map_helpers[v - ST_HELPER_VDICT_NEW];
            else v = (uintptr_t)rc_list_helper(v);
        } else if (pi->st_id == ST_CALL_F64_1) v = (uintptr_t)STENCIL_MATH_FNS[v];
        else if (pi->st_id == ST_INIT_RANGE || pi->st_id == ST_INIT_FILL) v = STENCIL_LOCAL_ARR_CAP;
        else if (pi->st_id == ST_POLL_BREAKER) v = RC_ST_POLL_MASK;
        rc_st_patch(mem, offsets, i, pi, v);
    }
    DWORD old;
    if (!VirtualProtect(mem, bytes, PAGE_EXECUTE_READ, &old) ||
        !FlushInstructionCache(GetCurrentProcess(), mem, bytes)) goto done;
    if (h->arrays) {
        scratch = malloc(h->arrays * STENCIL_LOCAL_ARR_CAP * sizeof(int64_t));
        if (!scratch) goto done;
        ctx.lists.scratch = scratch;
        ctx.lists.count = h->arrays;
        ctx.lists.indices = indices;
        for (unsigned i = 0; i < h->arrays; i++) {
            ctx.lists.capacity[i] = STENCIL_LOCAL_ARR_CAP;
            slots[indices[i]] = (int64_t)(uintptr_t)(scratch + i * STENCIL_LOCAL_ARR_CAP);
        }
    }
    for (unsigned i = 0; i < h->nargs; ++i) {
        if (args[i].kind == 2 && !rc_text_arg(slots, args[i].slot, argv[args[i].index])) goto done;
    }
    uintptr_t breaker = 0;
    int64_t tag = ((StencilTrampolineFn)mem)(mem + RC_ST_ENTRY, slots, &breaker);
    if (tag == 1) printf("%" PRId64 "\n", slots[0]);
    else if (tag == 2) {
        char repr[336];
        if (!rc_format_double(slots[0], repr, -1)) goto done;
        puts(repr);
    }
    else if (tag == 3) {
        if (!output) puts("None");
        else if (!rc_output(data + fixed, output, h, owned, slots)) goto done;
    }
    else if (tag == 5) puts(slots[0] ? "True" : "False");
    else goto done;
    if (stats) fprintf(stderr, "[recompyler] mode=%s instructions=%d fusion_groups=%u hits=1"
                       " simd_loops=%" PRIu64 " simd_items=%" PRIu64 "\n",
                       cold ? "native-cold" : "native-run", n, fusion.groups,
                       ctx.simd_loops, ctx.simd_items);
    success = 1;
done:
    rc_native_vector_free(&ctx);
    rc_st_vdict_release_all(&ctx.maps);
    for (int i = 0; i < ctx.lists.count; i++) free(ctx.lists.grown[i]);
    free(ctx.calls);
    free(ctx.memo);
    free(scratch);
    if (mem) VirtualFree(mem, 0, MEM_RELEASE);
    free(offsets);
    free(program);
    return success;
}

static DWORD rc_read(const wchar_t *path, BYTE *output, DWORD limit) {
    if (GetFileAttributesW(path) == INVALID_FILE_ATTRIBUTES) return 0;
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                              NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return 0;
    LARGE_INTEGER size;
    DWORD n = 0;
    if (GetFileType(file) != FILE_TYPE_DISK || !GetFileSizeEx(file, &size) ||
        size.QuadPart <= 0 || size.QuadPart > limit ||
        !ReadFile(file, output, size.LowPart, &n, NULL) || n != size.LowPart) n = 0;
    CloseHandle(file);
    return n;
}

static int rc_enabled(const wchar_t *key, wchar_t match) {
    wchar_t value[2];
    return GetEnvironmentVariableW(key, value, 2) == 1 && *value == match;
}

/* The planner can ask for one retry of the original command on a cache
   miss. It cannot supply instructions, a filename or replacement arguments. */
static int rc_pending_argc;
static wchar_t **rc_pending_argv;

static int rc_native_run(int argc, wchar_t **argv, int cold) {
    if (argc < 2) return 0;
    int index = 2, stats = 0, enabled = rc_enabled(L"RECOMPYLER_NATIVE_RUN", L'1');
    if (wcscmp(argv[1], L"run")) {
        const wchar_t *ext = wcsrchr(argv[1], L'.');
        if (!enabled || !ext || _wcsicmp(ext, L".py") || argv[1][0] == L'-') return 0;
        index = 1;
    }
    while (index < argc && argv[index][0] == L'-') {
        if (!wcscmp(argv[index], L"--stats")) stats = 1;
        else if (!wcscmp(argv[index], L"--native")) enabled = 1;
        else return 0;
        index++;
    }
    if (!enabled || index == argc || rc_enabled(L"RECOMPYLER_STENCIL_CACHE", L'0') ||
        !IsProcessorFeaturePresent(PF_AVX2_INSTRUCTIONS_AVAILABLE)) return 0;
    const wchar_t *custom[] = {
        L"PYTHONPATH", L"PYTHONINSPECT", L"PYTHONOPTIMIZE", L"PYTHONIOENCODING",
        L"PYTHONWARNINGS", L"PYTHONPROFILEIMPORTTIME", L"PYTHONTRACEMALLOC",
        L"PYTHONVERBOSE", L"PYTHONDEVMODE", L"PYTHONDEBUG", L"PYTHONUNBUFFERED"
    };
    for (int i = 0; i < _countof(custom); i++)
        if (GetEnvironmentVariableW(custom[i], NULL, 0) > 1) return 0;
    if (!cold) {
        rc_pending_argc = argc;
        rc_pending_argv = argv;
    }
    wchar_t path[4096];
    DWORD used = GetEnvironmentVariableW(L"RECOMPYLER_LIBRARY_CACHE", path, _countof(path));
    if (!used) {
        used = GetEnvironmentVariableW(L"RECOMPYLER_CACHE", path, _countof(path));
        if (!used) used = GetEnvironmentVariableW(L"LOCALAPPDATA", path, _countof(path));
        if (!used || used > 3900) return 0;
        wcscat_s(path, _countof(path), L"\\recompyler\\typed-run");
    }
    if (used > 3900) return 0;
    wcscat_s(path, _countof(path), L"\\native-run\\");
    if (GetFileAttributesW(path) == INVALID_FILE_ATTRIBUTES) return 0;
    BYTE *buffer = malloc(262144 + 32);
    if (!buffer) return 0;
    int success = 0;
    BYTE key[32], check[32];
    DATA_BLOB plain = {0}, input = {0}, entropy = {32, key};
    DWORD len = rc_read(argv[index], buffer + 32, 262144);
    if (!len) goto done;
    memcpy(buffer, rc_native_abi, 32);
    if (BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0, buffer, len + 32, key, 32) != 0) goto done;
    wchar_t *hex = path + wcslen(path);
    for (int i = 0; i < 32; ++i) swprintf_s(hex + 2*i, 3, L"%02x", key[i]);
    input.pbData = buffer;
    input.cbData = rc_read(path, buffer, 262144);
    if (!input.cbData) goto done;
    HMODULE crypt = LoadLibraryExW(L"crypt32.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!crypt) goto done;
    typedef BOOL (WINAPI *Open)(DATA_BLOB *, LPWSTR *, DATA_BLOB *, PVOID,
                                CRYPTPROTECT_PROMPTSTRUCT *, DWORD, DATA_BLOB *);
    Open unseal = (Open)GetProcAddress(crypt, "CryptUnprotectData");
    if (!unseal || !unseal(&input, NULL, &entropy, NULL, NULL, CRYPTPROTECT_UI_FORBIDDEN, &plain) ||
        plain.cbData <= 32 || BCryptHash(BCRYPT_SHA256_ALG_HANDLE, NULL, 0,
             plain.pbData + 32, plain.cbData - 32, check, 32) != 0 ||
        memcmp(plain.pbData, check, 32)) goto done;
    /* A verified source-level decline skips only the planner. Python
       still executes the original file, with the original arguments. */
    if (plain.cbData == 33 && plain.pbData[32] == 0) {
        rc_pending_argc = 0;
        if (stats) fprintf(stderr, "[recompyler] native_plan=cached-unsupported\n");
        goto done;
    }
    /* A failed guard belongs to these arguments, not the program. Keep
       the recipe and avoid compiling it again during Python fallback. */
    rc_pending_argc = 0;
    success = rc_execute(plain.pbData + 32, plain.cbData - 32, argc - index, argv + index, stats, cold);
    if (!success && stats && !cold) fprintf(stderr, "[recompyler] native_plan=guard-fallback\n");
done:
    if (plain.pbData) LocalFree(plain.pbData);
    free(buffer);
    return success;
}

__declspec(dllexport) int recompyler_plan_pending_v1(void) {
    return rc_pending_argc != 0;
}

__declspec(dllexport) int recompyler_launch_prepared_v1(void) {
    int argc = rc_pending_argc;
    rc_pending_argc = 0;
    if (!argc || !rc_native_run(argc, rc_pending_argv, 1)) return 0;
    return fflush(stdout) == 0 && !ferror(stdout) ? 1 : -1;
}
