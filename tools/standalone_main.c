/* Numeric command-line ABI. The generated header contains only integer slot
   indices and type tags. No interpreter, Python headers, or dynamic CRT. */
#include <errno.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "signature.h"

extern int64_t recompyler_kernel(int64_t *slots);

static int read_arg(const char *s, int floating, int64_t *dst) {
    char *end;
    if (!*s || strspn(s, floating ? "+-0123456789.eE" : "+-0123456789") != strlen(s))
        return 0;
    errno = 0;
    if (floating) {
        double value = strtod(s, &end);
        if (!isfinite(value)) return 0;
        memcpy(dst, &value, sizeof(value));
    } else {
        *dst = strtoll(s, &end, 10);
        if (errno == ERANGE) return 0;
    }
    return end != s && !*end;
}

/* Each file is a packed vector of 8-byte values, with length derived from
   its byte count. Keep ownership outside slots, which are scratch on return. */
static int read_array(const char *path, int is_float, int64_t *dst, void **owner) {
    FILE *file;
    if (fopen_s(&file, path, "rb") != 0) return 0;
    int ok = 0;
    if (_fseeki64(file, 0, SEEK_END)) goto done;
    int64_t bytes = _ftelli64(file);
    if (bytes < 0 || bytes % 8 || _fseeki64(file, 0, SEEK_SET)) goto done;
    void *data = malloc(bytes ? (size_t)bytes : 8);
    if (!data) goto done;
    *owner = data;
    if (fread(data, 1, (size_t)bytes, file) != (size_t)bytes) goto done;
    if (is_float) {
        for (int64_t i = 0; i < bytes / 8; ++i)
            if (!isfinite(((double *)data)[i])) goto done;
    }
    dst[0] = (int64_t)(intptr_t)data;
    dst[1] = bytes / 8;
    ok = 1;
done:
    fclose(file);
    return ok;
}

int main(int argc, char **argv) {
    int64_t slots[SLOT_COUNT] = {0};
    void *owners[ARG_COUNT] = {0};
    if (argc != ARG_COUNT + 1) {
        fprintf(stderr, "expected %d arguments\n", ARG_COUNT);
        return 2;
    }
    for (int i = 0; i < ARG_COUNT; ++i) {
        if (arrays[i]) {
            if (read_array(argv[i + 1], floating[i], &slots[indices[i]], &owners[i])) continue;
            fprintf(stderr, "argument %d requires a readable packed %s file\n", i + 1,
                    floating[i] ? "finite float64" : "int64");
            goto invalid;
        }
        if (!read_arg(argv[i + 1], floating[i], &slots[indices[i]])) {
            fprintf(stderr, "argument %d requires a decimal %s\n", i + 1,
                    floating[i] ? "finite float" : "signed 64-bit integer");
            goto invalid;
        }
    }
    int64_t tag = recompyler_kernel(slots);
    for (int i = 0; i < ARG_COUNT; ++i) free(owners[i]);
    switch (tag) {
    case 1: printf("%" PRId64 "\n", slots[0]); break;
    case 2: {
        double value;
        memcpy(&value, slots, sizeof(value));
        printf("%.17g\n", value);
        break;
    }
    case 3: puts("None"); break;
    case 5: puts(slots[0] ? "True" : "False"); break;
    case -2:
        fputs("native call depth limit exceeded\n", stderr);
        return 4;
    case -3:
        fputs("native list is too large or allocation failed\n", stderr);
        return 5;
    default:
        fputs("native arithmetic or bounds guard failed (no Python fallback)\n", stderr);
        return 3;
    }
    return 0;
invalid:
    for (int i = 0; i < ARG_COUNT; ++i) free(owners[i]);
    return 2;
}
