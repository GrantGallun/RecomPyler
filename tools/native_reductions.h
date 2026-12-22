/* Private exact-typed sequences. Keep this order in sync with ST_NATIVE_REDUCTIONS. */
#include <math.h>

enum {
    RC_NATIVE_SUM = RC_NATIVE_REPEAT + 1, RC_NATIVE_MIN, RC_NATIVE_MAX, RC_NATIVE_ANY, RC_NATIVE_ALL,
    RC_NATIVE_FSUM, RC_NATIVE_FMIN, RC_NATIVE_FMAX, RC_NATIVE_FANY, RC_NATIVE_FALL,
    RC_NATIVE_STEP_SUM, RC_NATIVE_STEP_MIN, RC_NATIVE_STEP_MAX, RC_NATIVE_STEP_ANY, RC_NATIVE_STEP_ALL,
    RC_NATIVE_STEP_FSUM, RC_NATIVE_STEP_FMIN, RC_NATIVE_STEP_FMAX, RC_NATIVE_STEP_FANY, RC_NATIVE_STEP_FALL
};

static int rc_is_reduction(uint64_t id) {
    return id >= RC_NATIVE_SUM && id <= RC_NATIVE_STEP_FALL;
}

static int rc_reduction_words(uint64_t id) {
    return id >= RC_NATIVE_STEP_SUM ? 3 : 2;
}

static inline double rc_reduce_double(const int64_t *word) {
    double value;
    memcpy(&value, word, sizeof(value));
    return value;
}

#ifdef _MSC_VER
#pragma float_control(precise, on, push)
#define RC_REDUCE_INLINE __forceinline
#else
#define RC_REDUCE_INLINE inline
#endif

/* A validated monotone progression stays in bounds. Computing the offset
   for each accessed element avoids advancing past an extreme final step. */
static RC_REDUCE_INLINE int64_t rc_reduce_words(int64_t *slots, int64_t a, int64_t b, int64_t d,
                                               int op, int floating, int strided) {
    int base = (int)(a >> 3), bounds = (int)(b >> 3);
    const int64_t *data = rc_st_list_data(slots, base);
    int64_t n = slots[base + 1], first = slots[bounds], count = slots[bounds + 1], step = 1;
    if (!data) return -1;
    if (strided) {
        step = slots[bounds + 2];
        if (!step || count < 0) return -1;
        if (count) {
            if (first < 0 || first >= n) return -1;
            uint64_t distance = (uint64_t)(step > 0 ? n - 1 - first : first);
            uint64_t stride = step > 0 ? (uint64_t)step : 0ULL - (uint64_t)step;
            if ((uint64_t)(count - 1) > distance / stride) return -1;
        } else if (first < (step < 0 ? -1 : 0) || first > n) return -1;
    } else {
        /* Contiguous bounds are [first, stop). */
        if (first < 0 || count < first || count > n) return -1;
        count -= first;
    }

    int64_t result;
    if (op == RC_NATIVE_ANY || op == RC_NATIVE_ALL) {
        result = op == RC_NATIVE_ALL;
        for (int64_t k = 0; k < count; ++k) {
            const int64_t *word = data + (first + k * step);
            int truth = floating ? rc_reduce_double(word) != 0.0 : *word != 0;
            if (truth != result) {
                result = truth;
                break;
            }
        }
    } else if (floating) {
        /* Empty sum is the integer zero. Empty extrema raise ValueError. */
        if (!count) return -1;
        double value = rc_reduce_double(data + first);
        if (op == RC_NATIVE_SUM) {
            /* CPython adds the integer start to the first float, then
               accumulates in order with cs_add and cs_to_double. */
            value = 0.0 + value;
            double low = 0.0;
            for (int64_t k = 1; k < count; ++k) {
                double x = rc_reduce_double(data + (first + k * step));
                double next = value + x;
                low += fabs(value) >= fabs(x) ? (value - next) + x : (x - next) + value;
                value = next;
            }
            if (low != 0.0 && isfinite(low)) value += low;
        } else {
            if (isnan(value)) return -1;
            for (int64_t k = 1; k < count; ++k) {
                double x = rc_reduce_double(data + (first + k * step));
                if (isnan(x)) return -1;
                /* Strict comparisons keep the first signed zero on ties. */
                if (op == RC_NATIVE_MIN ? x < value : x > value) value = x;
            }
        }
        memcpy(&result, &value, sizeof(result));
    } else if (op == RC_NATIVE_SUM) {
        /* Python may need a big integer even if the final result fits. */
        uint64_t total = 0, overflow = 0;
        for (int64_t k = 0; k < count; ++k) {
            uint64_t x = (uint64_t)data[first + k * step], next = total + x;
            overflow |= (total ^ next) & (x ^ next);
            total = next;
        }
        if (overflow >> 63) return -1;
        memcpy(&result, &total, sizeof(result));
    } else if (!strided) {
        /* Keep unit-stride extrema as simple contiguous loops. MSVC
           vectorizes these independently of the signed-stride traversal. */
        if (!count) return -1;
        int64_t end = first + count;
        result = data[first++];
        if (op == RC_NATIVE_MIN) {
            for (int64_t i = first; i < end; ++i) if (data[i] < result) result = data[i];
        } else {
            for (int64_t i = first; i < end; ++i) if (data[i] > result) result = data[i];
        }
    } else {
        if (!count) return -1;
        result = data[first];
        for (int64_t k = 1; k < count; ++k) {
            int64_t x = data[first + k * step];
            if (op == RC_NATIVE_MIN ? x < result : x > result) result = x;
        }
    }
    slots[d >> 3] = result;
    return 0;
}
#undef RC_REDUCE_INLINE
#ifdef _MSC_VER
#pragma float_control(pop)
#endif

#define RC_REDUCER(name, op, floating, strided) \
    static int64_t name(int64_t *s, int64_t a, int64_t b, int64_t d) { \
        return rc_reduce_words(s, a, b, d, op, floating, strided); \
    }
#define RC_REDUCERS(suffix, floating, strided) \
    RC_REDUCER(rc_sum_##suffix, RC_NATIVE_SUM, floating, strided) \
    RC_REDUCER(rc_min_##suffix, RC_NATIVE_MIN, floating, strided) \
    RC_REDUCER(rc_max_##suffix, RC_NATIVE_MAX, floating, strided) \
    RC_REDUCER(rc_any_##suffix, RC_NATIVE_ANY, floating, strided) \
    RC_REDUCER(rc_all_##suffix, RC_NATIVE_ALL, floating, strided)
RC_REDUCERS(i64, 0, 0)
RC_REDUCERS(f64, 1, 0)
RC_REDUCERS(step_i64, 0, 1)
RC_REDUCERS(step_f64, 1, 1)
#undef RC_REDUCERS
#undef RC_REDUCER

#define RC_REDUCER_ROW(suffix) \
    rc_sum_##suffix, rc_min_##suffix, rc_max_##suffix, rc_any_##suffix, rc_all_##suffix
static const StencilHelperFn rc_reducers[] = {
    RC_REDUCER_ROW(i64), RC_REDUCER_ROW(f64), RC_REDUCER_ROW(step_i64), RC_REDUCER_ROW(step_f64)
};
#undef RC_REDUCER_ROW
