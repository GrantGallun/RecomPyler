"""Isolate worker count and temporary reuse in warmed NumPy processes."""
from concurrent.futures import ThreadPoolExecutor
from statistics import median
from time import perf_counter

import numpy as np


def evolve(chunk, ufunc, scale, reuse):
    if reuse:
        x = chunk.copy()
        scratch = np.empty_like(x)
        for _ in range(80):
            ufunc(x, out=scratch)
            np.multiply(scale, x, out=x)
            np.add(scratch, x, out=x)
    else:
        x = chunk
        for _ in range(80):
            x = ufunc(x) + scale * x
    return x


def run(values, ufunc, scale, workers, reuse):
    if workers == 1:
        return evolve(values, ufunc, scale, reuse)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        chunks = np.array_split(values, workers)
        tasks = [pool.submit(evolve, chunk, ufunc, scale, reuse) for chunk in chunks]
        return np.concatenate([task.result() for task in tasks])


def measure(values, ufunc, scale):
    original = values.tobytes()
    expected = run(values, ufunc, scale, 1, False).tobytes()
    variants = [(w, r) for w in (1, 4, 8) for r in (False, True)]
    times = {v: [] for v in variants}
    for i in range(len(variants)):
        for v in variants[i:] + variants[:i]:
            start = perf_counter()
            result = run(values, ufunc, scale, *v)
            times[v].append(1000 * (perf_counter() - start))
            if result.tobytes() != expected or values.tobytes() != original:
                raise AssertionError((ufunc.__name__, values.size, v))
            del result
    for v in variants:
        print(ufunc.__name__, values.size, *v, round(median(times[v]), 2), flush=True)


if __name__ == "__main__":
    print("ufunc elements workers reuse median_ms")
    measure(np.linspace(-2, 3, 1000000), np.sin, 0.02)
    rng = np.random.default_rng(312)
    measure(rng.uniform(-1, 1, 1000003), np.cos, -0.25)
    measure(rng.uniform(-1, 1, 2049), np.sin, 0.02)
