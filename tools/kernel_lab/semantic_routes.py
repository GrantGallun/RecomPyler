"""Probe equivalent computations in a portable release, outside the acceptance suite.

python -I -B -u tools/kernel_lab/semantic_routes.py --run-root .cache/lifetime --output .cache/semantic-study/lifetime.json

An offline trace reports the first rejecting planner boundary. A second, independent
probe asks whether the original function lowers directly. Neither probe installs
code. Execution and child statistics use separate workers and empty caches.
Cold includes worker launch and the first response. Second includes any image
load. Steady measures subsequent requests including the client and transport.
Compare with both a fresh bundled Python process and calls to an already loaded
Python function. Estimated payback assumes stable costs after request two.
"""
import argparse
from collections import Counter
import json
import math
import os
import re
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import indent
from time import perf_counter_ns


def programs():
    # No observable side effects on these inputs, even for eager predicates.
    # Float sum() and left folds get distinct oracles, even on a coincident result.
    for family, reducer, expr in (
        ("sum", "sum", "x * x - 3 * x + 7"),
        ("strided", "sum", "x * x - 3 * x + 7"),
        ("filtered_list", "sum", "(x * 19 + 7) % 251"),
        ("predicate", "any", "x % 8191 == 617"),
        ("float", "sum", "x * 0.1"),
    ):
        setup = ""
        source = "range(start, stop, step)" if family in ("strided", "filtered_list") else "range(stop)"
        predicate = ""
        if family == "filtered_list":
            setup = f"values = list({source})\n"
            source = "values"
            predicate = " if x % 5"
        suffix = ".hex()" if family == "float" else ""
        forms = ["map", "lambda_map", "generator", "helper_generator",
                 "comprehension", "helper_comprehension", "loop", "helper_loop"]
        if family == "sum":
            forms += [f"{binding}_{form}" for binding in ("positional", "keyword")
                      for form in ("generator", "comprehension", "loop")]
        for form in forms:
            helper = form.startswith("helper_") or form == "map"
            definitions = f"def transform(x):\n    return {expr}\n" if helper else ""
            value = "transform(x)" if helper else expr
            if form.startswith(("positional_", "keyword_")):
                definitions = "def transform(x, bias):\n    return x * x - 3 * x + bias\n"
                value = "transform(x=x, bias=7)" if form.startswith("keyword_") else "transform(x, 7)"
            if form.endswith("loop"):
                head = f"for x in {source}:\n"
                if predicate:
                    head += "    if not x % 5:\n        continue\n"
                if reducer == "any":
                    body = head + f"    if {value}:\n        return True\nreturn False"
                else:
                    initial = "0.0" if suffix else "0"
                    body = f"total = {initial}\n{head}    total += {value}\nreturn total{suffix}"
            else:
                if form.endswith("map"):
                    fn = "transform" if helper else f"lambda x: {expr}"
                    seq = f"filter(lambda x: x % 5, {source})" if predicate else source
                    stream = f"map({fn}, {seq})"
                else:
                    stream = f"{value} for x in {source}{predicate}"
                    if form.endswith("comprehension"):
                        stream = f"[{stream}]"
                body = f"return {reducer}({stream}){suffix}"
            yield family, form, definitions + "def compute(start, stop, step):\n" + indent(setup + body, "    ") + "\n"
    yield "control", "identity", "def compute(start, stop, step):\n    return start\n"


def diagnose(script, function):
    """Observe actual returns. A declined optional normalizer is not a rejection."""
    import _native_run as planner
    from recompyler import _stencil_compile as st

    def probe(call):
        info = {}

        def watch(frame, event, value):
            if event != "return":
                return
            name = frame.f_code.co_name
            module = frame.f_globals.get("__name__", "")
            if module not in ("_native_run", "recompyler._native_driver",
                              "recompyler._stencil_compile", "recompyler._stencil_dependencies"):
                return
            if name == "runtime_dependencies" and value:
                info["dependencies"] = sorted(value)
            if name == "supported" and value is False:
                local = frame.f_locals
                code = local["code"]
                info.setdefault("excluded", {})[code.co_name] = sorted(set(code.co_names) - local["allowed"])
            if name == "compile_body" and value and value[0] is False:
                info.setdefault("body_failure", dict(line=frame.f_lineno, opcode=frame.f_locals.get("op")))
            if value is not None:
                return
            if name == "_plan_tree":
                local = frame.f_locals
                if "spec" in local and local["spec"] is not None:
                    stage = "recipe"
                elif "namespace" in local and local["names"] - local["namespace"].keys():
                    stage = "namespace"
                else:
                    stage = "module"
            else:
                stage = {"driver": "driver", "compile_print_entry": "entry",
                         "_compile_stencil_impl": "lowering", "hosted_list_spec": "dependencies"}.get(name)
            if stage:
                info.setdefault("rejection", dict(stage=stage, function=name, line=frame.f_lineno))

        old = sys.getprofile()
        sys.setprofile(watch)
        try:
            result = call()
        except ValueError as exc:
            info["message"] = str(exc)
            result = None
        finally:
            sys.setprofile(old)
        info["accepted"] = result is not None
        if info["accepted"]:
            info.pop("rejection", None)
        else:
            info.setdefault("rejection", {"stage": "unknown"})
        return info

    plan = probe(lambda: planner.plan(script))
    if function is None:
        return dict(plan=plan)
    direct = probe(lambda: st.compile_print_entry(function, (st.ST_ARG_I64,) * 3, comprehensions=True))
    return dict(plan=plan, direct=direct)


DRIVER = "print(compute(int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3])))\n"


def source_for(definitions):
    return "import sys\n" + definitions + DRIVER


def check(result, path, expected, *, stats=False):
    if result.returncode or result.stdout != expected or (result.stderr and not stats):
        raise RuntimeError(f"{path.stem} expected {expected!r}, got {result!r}")


def options(scratch):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHON_JIT="0",
               PYTHONHASHSEED="0", RECOMPYLER_CACHE=str(scratch / "cache"),
               RECOMPYLER_LIBRARY_CACHE=str(scratch / "library"))
    return env


def sample(exe, path, function, args, trials, steady):
    from recompyler.engine import NativeEngine

    argv = list(map(str, args))
    answer = function(*args)
    expected = (str(answer) + os.linesep).encode("ascii")
    samples = []
    for trial in range(trials):
        with TemporaryDirectory(dir=path.parent) as tmp:
            env = options(Path(tmp))
            row = dict(routes=[], engine_ns=[])
            # Alternate the order of fresh Python and engine requests.
            for python in (trial % 2 == 0, trial % 2 != 0):
                start = perf_counter_ns()
                if python:
                    result = subprocess.run([sys.executable, path, *argv], capture_output=True,
                                            env=env, timeout=30)
                    row["python_ns"] = perf_counter_ns() - start
                    check(result, path, expected)
                else:
                    with NativeEngine(exe, env=env) as engine:
                        for i in range(2 + steady):
                            if i:
                                start = perf_counter_ns()
                            result = engine.run(path, argv)
                            row["engine_ns"].append(perf_counter_ns() - start)
                            row["routes"].append(result.route)
                            check(result, path, expected)
            # The function control excludes startup, I/O, argument parsing and IPC.
            count = max(1, min(1000, 100000 // max(1, len(range(*args)))))
            if path.stem.startswith("control."):
                count = 1000
            start = perf_counter_ns()
            for _ in range(count):
                last = function(*args)
            row["function_ns"] = (perf_counter_ns() - start) / count
            if last != answer:
                raise RuntimeError(f"{path.stem} unstable Python result")
            samples.append(row)

    timed = [row["engine_ns"] for row in samples]
    first = median(t[0] for t in timed)
    second = median(t[1] for t in timed)
    warm = median(t for row in timed for t in row[2:])
    process = median(row["python_ns"] for row in samples)
    call = median(row["function_ns"] for row in samples)
    # Smallest N >= 2 beyond which the engine beats repeated fresh launches.
    saved = process - warm
    crossover = None if saved <= 0 else 2 + max(0, math.floor((first + second - 2 * process) / saved) + 1)
    routes = Counter(r for row in samples for r in row["routes"][2:])
    return dict(args=args, python_result=answer, samples=samples, steady_routes=routes,
                median_ns=dict(cold=first, second=second, steady=warm, python_process=process,
                               python_function=call), estimated_payback_requests=crossover,
                cold_speedup_vs_process=process / first, steady_speedup_vs_process=process / warm,
                steady_speedup_vs_function=call / warm)


def diagnostics(exe, path, function, family, inputs):
    """Change sizes in one worker. Include controls for empty and overflowing inputs."""
    from recompyler.engine import NativeEngine

    cases = [inputs[0], *inputs]
    if family != "float":
        cases.append((0, 0, 1))
    if family in ("strided", "filtered_list"):
        cases.extend([(7, -61, -3), (2**35, 2**35 + 10, 2)])
    cases.append(inputs[0])
    data = []
    with TemporaryDirectory(dir=path.parent) as tmp:
        env = dict(options(Path(tmp)), RECOMPYLER_STATS="1")
        with NativeEngine(exe, env=env) as engine:
            for args in cases:
                result = engine.run(path, list(map(str, args)), timeout=30)
                expected = (str(function(*args)) + os.linesep).encode("ascii")
                check(result, path, expected, stats=True)
                stats = result.stderr.decode(errors="replace")
                hits = re.search(r"\bhits=(\d+)", stats)
                data.append(dict(args=args, route=result.route, stdout=expected.decode().strip(),
                                 hits=int(hits[1]) if hits else None, stats=stats))
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--steady", type=int, default=3)
    parser.add_argument("--sizes", type=int, nargs="+", default=[13, 100003])
    args = parser.parse_args()
    if min(args.trials, args.steady, *args.sizes) < 1:
        parser.error("trials, steady calls and sizes must be positive")
    root = args.run_root.resolve(strict=True)
    exe, = (root / "final").glob("*/recompyler.exe")
    py = exe.parent / "runtime/python.exe"
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if not sys.flags.isolated or Path(sys.executable).resolve() != py.resolve():
        with TemporaryDirectory(dir=output.parent) as tmp:
            return subprocess.call([py, "-I", "-B", "-u", Path(__file__).resolve(), *sys.argv[1:]],
                                   env=options(Path(tmp)))

    inputs = [(0, n, 1) for n in args.sizes]
    records = {}
    report = dict(launcher=str(exe), python=sys.version, trials=args.trials, steady=args.steady,
                  sizes=args.sizes, cases=records)
    references = {}
    with TemporaryDirectory(dir=output.parent) as tmp:
        for family, form, definitions in programs():
            name = f"{family}.{form}"
            group = "sum" if family == "strided" else family
            if family == "float" and form.endswith("loop"):
                group = "float_left_fold"
            namespace = {}
            exec(definitions, namespace)
            function = namespace["compute"]
            text = source_for(definitions)
            path = Path(tmp) / (name + ".py")
            path.write_bytes(text.encode())
            detail = diagnose(text.encode(), function)
            data = [sample(exe, path, function, args_, args.trials, args.steady) for args_ in inputs]
            diagnostics_rows = diagnostics(exe, path, function, family, inputs)
            answers = [row["python_result"] for row in data]
            if references.setdefault(group, answers) != answers:
                raise RuntimeError(f"Unequal Python outputs in {group} at {name}")
            records[name] = dict(group=group, source=text, **detail, timings=data, diagnostics=diagnostics_rows)
            stage = detail["plan"].get("rejection", {}).get("stage", "planned")
            for row in data:
                routes = set(row["steady_routes"])
                if routes <= {"reused", "native"}:
                    row["first_loss"] = None
                elif routes == {"child"}:
                    row["first_loss"] = "after_planning" if stage == "planned" else stage
                else:
                    row["first_loss"] = "mixed_routes"
            print(name, stage, *(f"{dict(row['steady_routes'])} {row['steady_speedup_vs_function']:.2f}x"
                                 for row in data), flush=True)
    report["python_results"] = references
    output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("Wrote", len(records), "cases to", output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
