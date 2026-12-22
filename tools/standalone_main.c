/* Scalar command-line ABI. The generated header contains only integer slot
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

int main(int argc, char **argv) {
    int64_t slots[SLOT_COUNT] = {0};
    if (argc != ARG_COUNT + 1) {
        fprintf(stderr, "expected %d scalar arguments\n", ARG_COUNT);
        return 2;
    }
    for (int i = 0; i < ARG_COUNT; ++i) {
        if (!read_arg(argv[i + 1], floating[i], &slots[indices[i]])) {
            fprintf(stderr, "argument %d requires a decimal %s\n", i + 1,
                    floating[i] ? "finite float" : "signed 64-bit integer");
            return 2;
        }
    }
    int64_t tag = recompyler_kernel(slots);
    if (tag == 7 && (uint64_t)slots[1] < ARG_COUNT)
        tag = floating[slots[1]] ? 2 : 1;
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
    default:
        fputs("native arithmetic guard failed (no Python fallback)\n", stderr);
        return 3;
    }
    return 0;
}
