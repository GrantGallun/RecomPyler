"""Paired installed scalar vs automatic dispatch, plus optional compiler comparison.

Run with the patched Python and PYTHONPATH=src. --previous-package takes
a previous release's runtime/Lib/site-packages/recompyler directory.
"""
import argparse
from array import array
from importlib import import_module
import os
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns
from types import FunctionType, ModuleType

from _recompyler_adapter import adapter
from recompyler import _stencil_compile as st
from bench_stencil_simd import blend, saxpy


def pressure(n, x):
    for i in range(n):
        a = i * 1.5
        b = i * 2.5
        c = i * 3.5
        d = i * 4.5
        x += a
        x += b
        x += c
        x += d
    return x


def scan(xs):
    total = 0
    for i in range(len(xs)):
        total += xs[i]
    return total


def compare_compilers(path, pairs):
    # Import both pure Python planners in one interpreter. Exclude import,
    # native installation and kernel execution from this measurement.
    module = ModuleType("baseline")
    module.__path__ = [str(path.resolve())]
    sys.modules[module.__name__] = module
    old = import_module("baseline._stencil_compile")
    for fn, kwargs in [(saxpy, dict(arg0=0.35)), (blend, dict(arg0=0.35)),
                       (pressure, dict(arg_kinds=(st.ST_ARG_I64, st.ST_ARG_F64))),
                       (scan, dict(arg_kinds=(st.ST_ARG_I64_SEQ_RO,)))]:
        timings = [[], []]
        for i in range(pairs + 2):
            for side in (i % 2, 1 - i % 2):
                compile_fn = (old, st)[side].compile_stencil
                start = perf_counter_ns()
                for _ in range(8):
                    spec = compile_fn(fn, **kwargs)
                elapsed = (perf_counter_ns() - start) / 8000
                if spec is None:
                    raise RuntimeError(fn.__name__)
                if i >= 2:
                    timings[side].append(elapsed)
        a, b = map(median, timings)
        print(f"planner {fn.__name__:9} {a:7.2f} -> {b:7.2f} us")


def measure(fn, size, pairs):
    x = array("d", ((i % 97) * 0.01 - 0.5 for i in range(size)))
    seed = array("d", ((i % 53) * 0.02 for i in range(size)))
    y = seed[:]
    fn(0.35, x, y)
    expected = y.tobytes()
    old = os.environ.get("RECOMPYLER_STENCIL_SIMD")
    handles, funcs = [], []
    try:
        for flag in ("0", "1"):
            os.environ["RECOMPYLER_STENCIL_SIMD"] = flag
            clone = FunctionType(fn.__code__.replace(), fn.__globals__)
            spec = st.compile_stencil(clone, require_loop=True, arg0=0.35)
            funcs.append(clone)
            handles.append(adapter.install_stencil(clone, *spec))
        timings = [[], []]
        for i in range(pairs + 2):
            for side in (i % 2, 1 - i % 2):
                y[:] = seed
                start = perf_counter_ns()
                funcs[side](0.35, x, y)
                elapsed = (perf_counter_ns() - start) / 1000
                if y.tobytes() != expected:
                    raise RuntimeError((fn.__name__, size, side))
                if i >= 2:
                    timings[side].append(elapsed)
        if any(h.owner.hits != pairs + 2 for h in handles) or handles[0].owner.simd_hits:
            raise RuntimeError("expected installed scalar baseline and no declines")
        a, b = map(median, timings)
        hits = handles[1].owner.simd_hits
        print(f"dispatch {fn.__name__:6} {size:7} {a:8.2f} -> {b:8.2f} us "
              f"{a/b:.3f}x SIMD {hits}/{pairs+2}")
    finally:
        for h in handles:
            h.close()
        if old is None:
            os.environ.pop("RECOMPYLER_STENCIL_SIMD", None)
        else:
            os.environ["RECOMPYLER_STENCIL_SIMD"] = old


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--previous-package", type=Path)
    parser.add_argument("--pairs", type=int, default=64)
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("positive pair count required")
    if args.previous_package:
        compare_compilers(args.previous_package, args.pairs)
    for f in (saxpy, blend):
        for n in (2048, 8191, 8192, 20000, 65537, 262144):
            measure(f, n, args.pairs)
