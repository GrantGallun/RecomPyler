"""Compare read-only object packing and ray tracing in two portable runtimes."""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter_ns


def run():
    from _recompyler_adapter import adapter
    from recompyler._stencil_compile import compile_stencil
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from bench_suite import WORKLOADS

    def project(points):
        total = 0.0
        for p in points:
            total += p.x * p.y + p.z
        return total

    def sample(name, fn, args, calls, *, measure=None):
        timed = measure or fn
        inputs = () if measure else args
        expected = timed(*inputs)
        spec = compile_stencil(fn, arg0=args[0])
        if spec is None:
            raise RuntimeError(name)
        handle = adapter.install_stencil(fn, *spec)
        try:
            if timed(*inputs) != expected:
                raise RuntimeError(f"{name} warm-up mismatch")
            start = perf_counter_ns()
            for _ in range(calls):
                result = timed(*inputs)
            elapsed = perf_counter_ns() - start
            if result != expected or handle.owner.hits != calls + 1:
                raise RuntimeError((name, result, expected, handle.owner.hits))
            if hasattr(handle.owner, "field_packs") and handle.owner.field_packs != (calls + 1) * len(args):
                raise RuntimeError((name, "unexpected field pack count", handle.owner.field_packs))
            results[name] = [elapsed / calls / 1000, repr(expected)]
        finally:
            handle.close()

    results = {}
    for kind in ("inline", "slots"):
        source = WORKLOADS["10_ray_oop"]
        if kind == "slots":
            source = source.replace("class Vec3:", "class Vec3:\n    __slots__ = ('z', 'y', 'x')")
        ns = {}
        exec(source + """
def lengths(points):
    total = 0.0
    for p in points:
        total += p.norm2()
    return total
""", ns)
        # Use the fixture itself to construct exactly the inputs it passes.
        trace = ns["trace_rays"]
        captured = []
        ns["trace_rays"] = lambda *args: captured.append(args) or (0, 0.0)
        ns["run"]()
        ns["trace_rays"] = trace
        points, spheres = captured[0]
        sample(kind + "_fields", project, (points,), 160)
        sample(kind + "_method", ns["lengths"], (points,), 160)
        if kind == "inline":
            sample("ray_prepared", trace, (points, spheres), 40)
            sample("ray_with_setup", trace, (points, spheres), 20, measure=ns["run"])
    print(json.dumps(results))


def setup():
    """Isolate creation and teardown with no native tracing work."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from bench_suite import WORKLOADS

    source = WORKLOADS["10_ray_oop"]
    cases = {
        "original": source,
        "slots": source.replace("class Vec3:", "class Vec3:\n    __slots__ = ('x', 'y', 'z')"),
        "tuples": source.replace("dirs = [Vec3(", "dirs = [("),
    }
    funcs = {}
    for name, code in cases.items():
        ns = {}
        exec(code, ns)
        ns["trace_rays"] = lambda points, spheres: (len(points), float(len(spheres)))
        funcs[name] = ns["run"]
        if ns["run"]() != "4800:10.0000":
            raise RuntimeError("unexpected fixture shape")
    samples = {name: [] for name in funcs}
    order = list(funcs)
    for trial in range(18):
        for name in order:
            fn = funcs[name]
            start = perf_counter_ns()
            for _ in range(20):
                fn()
            samples[name].append((perf_counter_ns() - start) / 20000)
        order = order[1:] + order[:1]
    for name, times in samples.items():
        print(f"{name:10} {median(times):8.2f} us")


def compare(previous, current, pairs):
    samples = {}
    expected = None
    for pair in range(pairs):
        for side in (pair % 2, 1 - pair % 2):
            runtime = (previous, current)[side].resolve().parent / "runtime" / "python.exe"
            data = json.loads(subprocess.check_output(
                [runtime, "-I", __file__, "--worker"], timeout=30, env=dict(os.environ, PYTHON_JIT="0")))
            output = {k: v[1] for k, v in data.items()}
            if expected is not None and expected != output:
                raise RuntimeError((expected, output))
            expected = output
            for name, (us, _) in data.items():
                samples.setdefault(name, ([], []))[side].append(us)
    for name, (a, b) in samples.items():
        print(f"{name:18} {median(a):8.2f} -> {median(b):8.2f} us "
              f"{median(a) / median(b):.3f}x  {sum(x > y for x, y in zip(a, b))}/{pairs}")


if __name__ == "__main__":
    if sys.argv[1:] == ["--worker"]:
        run()
    elif sys.argv[1:] == ["--setup"]:
        setup()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("previous", type=Path)
        parser.add_argument("current", type=Path)
        parser.add_argument("--pairs", type=int, default=12)
        args = parser.parse_args()
        if args.pairs < 1:
            parser.error("--pairs must be positive")
        compare(args.previous, args.current, args.pairs)
