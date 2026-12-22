"""Rank uncovered native-session work and verify two portable releases.

Runs trusted, deterministic scripts repeatedly in separate processes. The
profile, native counter collection and wall-time samples are independent.
"""
import argparse
from collections import Counter
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

if __package__:
    from .bench_native_coverage import functions, native_counts
else:
    from bench_native_coverage import functions, native_counts


def shape(x):
    t = type(x)
    if t is tuple or t is list:
        if not x:
            return t.__name__ + "[]"
        return t.__name__ + "[" + scalar(type(x[0])) + "]"
    return scalar(t)


def scalar(t):
    for known in (int, float, str, bool, list, tuple, dict, bytes, memoryview, type(None)):
        if known is t:
            return known.__name__
    return "object"


def profile(codes, execute):
    """Time exclusive script frames, grouping by parent path for attribution."""
    mon = sys.monitoring
    tool = 4
    nodes, index, stack, signatures = [], {}, [], {}
    counts = Counter()

    def enter(code, offset, *rest, sample=True):
        key = id(code)
        if key not in codes:
            return
        if stack:
            parent, start = stack[-1]
            nodes[parent]["ns"] += perf_counter_ns() - start
        else:
            parent = -1
        number = index.get((parent, key))
        if number is None:
            number = len(nodes)
            index[parent, key] = number
            nodes.append(dict(parent=parent, name=codes[key], calls=0, ns=0))
        nodes[number]["calls"] += 1
        counts[key] += 1
        if sample and code.co_argcount and (counts[key] <= 8 or counts[key] % 127 == 0):
            samples = signatures.setdefault(codes[key], [])
            if len(samples) < 8:
                values = sys._getframe(1).f_locals
                types = ", ".join(shape(values.get(s)) for s in code.co_varnames[:code.co_argcount])
                if types not in samples:
                    samples.append(types)
        stack.append([number, perf_counter_ns()])

    def resume(code, offset, *rest):
        enter(code, offset, sample=False)

    def leave(code, offset, *rest):
        key = id(code)
        if key not in codes:
            return
        now = perf_counter_ns()
        number, start = stack.pop()
        if nodes[number]["name"] != codes[key]:
            raise RuntimeError("unbalanced profile, use single-threaded inputs")
        nodes[number]["ns"] += now - start
        if stack:
            stack[-1][1] = perf_counter_ns()

    mon.use_tool_id(tool, "coverage audit")
    try:
        e = mon.events
        mon.register_callback(tool, e.PY_START, enter)
        for event in (e.PY_RESUME, e.PY_THROW):
            mon.register_callback(tool, event, resume)
        for event in (e.PY_YIELD, e.PY_RETURN, e.PY_UNWIND):
            mon.register_callback(tool, event, leave)
        mon.set_events(tool, e.PY_THROW | e.PY_UNWIND)
        for code in codes.objects:
            mon.set_local_events(tool, code, e.PY_START | e.PY_RESUME | e.PY_YIELD | e.PY_RETURN)
        execute()
        if stack:
            raise RuntimeError("profile ended inside a script frame")
        return dict(nodes=nodes, signatures=signatures)
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)


class Codes(dict):
    def __init__(self, root):
        self.objects = [root, *functions(root)]
        super().__init__((id(c), f"{c.co_qualname}@{c.co_firstlineno}#{i}")
                         for i, c in enumerate(self.objects))


def trace_decline(compiler, fn, arg0):
    """Replay one compilation without installing code or running the function."""
    source = fn.__code__
    sites = []
    filename = compiler._compile_stencil_impl.__code__.co_filename

    def returned(frame, event, result):
        if event != "return" or frame.f_code.co_filename != filename:
            return
        where = frame.f_code.co_name
        if where == "compile_body":
            if not isinstance(result, tuple) or result[0]:
                return
            local = frame.f_locals
            if local.get("depth") != 0:
                return
            offset = local.get("off")
            line = next((n for start, end, n in source.co_lines()
                         if offset is not None and start <= offset < end), None)
            site = dict(stage=where, compiler_line=frame.f_lineno,
                        opcode=local.get("op"), script_line=line)
        elif where in ("_prepare_stencil", "_compile_stencil_impl", "_compile_stencil_auto"):
            if result is not None or frame.f_locals.get("code") is not source:
                return
            if sites:
                return  # prefer the inner failure to a caller propagating it
            site = dict(stage=where, compiler_line=frame.f_lineno)
        else:
            return
        if site not in sites and len(sites) < 4:
            sites.append(site)

    previous = sys.getprofile()
    try:
        sys.setprofile(returned)
        plan = compiler.compile_stencil_with_feedback(fn, arg0=arg0, require_loop=True)
    except Exception as exc:
        return [dict(stage=type(exc).__name__)]
    finally:
        sys.setprofile(previous)
    return sites if plan is None else []


def diagnose(root, codes, execute, arguments):
    """Keep mutable inputs only in this opt-in diagnostic subprocess."""
    from recompyler import _stencil_compile as compiler
    original = compiler.compile_stencil_with_feedback
    failed = {}

    def remember(fn, *args, **kwargs):
        result = original(fn, *args, **kwargs)
        key = id(fn.__code__)
        if result is None and key in codes:
            failed.setdefault(codes[key], (fn, kwargs.get("arg0")))
        return result

    try:
        compiler.compile_stencil_with_feedback = remember
        native_counts(root, execute, arguments)
    finally:
        compiler.compile_stencil_with_feedback = original
    return {name: trace_decline(compiler, fn, arg) for name, (fn, arg) in failed.items()}


def worker(mode, result, filename, *arguments):
    from recompyler._session import _run_one
    from _recompyler_adapter import adapter
    if not hasattr(adapter, "install_stencil") or sys._jit.is_enabled():
        raise RuntimeError("use a portable build with the native adapter and JIT off")
    root = compile(Path(filename).read_bytes(), filename, "exec", dont_inherit=True)
    codes = Codes(root)

    def execute():
        _run_one(root, filename, arguments, False, False)

    if mode == "profile":
        data = profile(codes, execute)
    elif mode == "diagnose":
        data = diagnose(root, codes, execute, arguments)
    elif mode == "native":
        hits, regions, tried = native_counts(root, execute, arguments)
        data = {codes[k]: dict(hits=hits[k], regions=regions[k], installed=k in hits or k in regions)
                for k in tried if k in codes}
    else:
        start = perf_counter_ns()
        execute()
        data = (perf_counter_ns() - start) / 1e6
    Path(result).write_text(json.dumps(data), encoding="utf8")


def attribute(trace, counters, elapsed_ms):
    """Allocate baseline time once. A region hit gives no whole-call credit.

    Use outer entries as the denominator for recursion. For partially hit
    functions, estimate a common hit fraction across the observed callers.
    """
    nodes = trace["nodes"]
    total = sum(n["ns"] for n in nodes)
    if not total:
        raise ValueError("empty timing trace")
    calls = Counter()
    recursive = set()
    for i, node in enumerate(nodes):
        parent = node["parent"]
        while parent >= 0:
            if nodes[parent]["name"] == node["name"]:
                recursive.add(i)
                break
            parent = nodes[parent]["parent"]
        if i not in recursive:
            calls[node["name"]] += node["calls"]
    exposed, rows = [], {}
    for i, node in enumerate(nodes):
        name, parent = node["name"], node["parent"]
        counter = counters.get(name, {})
        hits = counter.get("hits", 0)
        fraction = 0 if i in recursive else min(1, hits / calls[name])
        incoming = 1 if parent < 0 else exposed[parent]
        exposed.append(incoming * (1 - fraction))
        row = rows.setdefault(name, dict(name=name, calls=calls[name], hits=hits,
                              regions=counter.get("regions", 0), self_ms=0., gap_ms=0.,
                              shapes=trace["signatures"].get(name, [])))
        ms = elapsed_ms * node["ns"] / total
        row["self_ms"] += ms
        row["gap_ms"] += ms * exposed[-1]
    for name, row in rows.items():
        counter = counters.get(name)
        if name.endswith("#0"):
            reason = "module / imports"
        elif not row["gap_ms"]:
            reason = "covered scope"
        elif row["regions"]:
            reason = "region only"
        elif row["hits"]:
            reason = "partial hits"
        elif counter is None:
            reason = "not probed"
        elif counter["installed"]:
            reason = "installed, zero hits"
        else:
            reason = "no plan installed"
        row["reason"] = reason
    return sorted(rows.values(), key=lambda r: -r["gap_ms"])


def check_run(command, env, timeout, expected=None):
    start = perf_counter_ns()
    proc = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                          timeout=timeout)
    elapsed = (perf_counter_ns() - start) / 1e6
    if proc.returncode:
        raise RuntimeError(f"exit {proc.returncode} from {command[0]}\n"
                           + proc.stderr[-1200:].decode(errors="replace"))
    if expected is not None and proc.stdout != expected:
        offset = next((i for i, (a, b) in enumerate(zip(expected, proc.stdout)) if a != b),
                      min(len(expected), len(proc.stdout)))
        raise ValueError(f"stdout differs from stock Python at byte {offset}")
    return proc, elapsed


def audit(script, launchers, args, tmp):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(PYTHONHASHSEED="0", PYTHON_JIT="0", PYTHONDONTWRITEBYTECODE="1")
    argv = [str(script), *args.args]
    reference = check_run([sys.executable, *argv], env, args.timeout)[0].stdout
    result = tmp / "worker.json"

    def collect(launcher, mode):
        result.unlink(missing_ok=True)
        python = launcher.parent / "runtime" / "python.exe"
        check_run([python, Path(__file__).resolve(), "--worker", mode, result, *argv],
                  env, args.timeout, reference)
        return json.loads(result.read_text(encoding="utf8"))

    trace = collect(launchers[0], "profile")
    elapsed = median(collect(launchers[0], "baseline") for _ in range(args.samples))
    builds = []
    for launcher in launchers:
        rows = attribute(trace, collect(launcher, "native"), elapsed)
        gap = sum(r["gap_ms"] for r in rows)
        builds.append(dict(launcher=str(launcher), rows=rows, process=[], job=[],
                           coverage=1 - gap / elapsed if elapsed else 0, gap_ms=gap))
    if args.explain and any(r["reason"] == "no plan installed" for r in builds[-1]["rows"]):
        sites = collect(launchers[-1], "diagnose")
        for row in builds[-1]["rows"]:
            if row["reason"] == "no plan installed" and sites.get(row["name"]):
                row["replay"] = sites[row["name"]]
    stock = []
    for i in range(args.samples):
        order = list(range(len(builds)+1))
        order = order[i % len(order):] + order[:i % len(order)]
        for side in (reversed(order) if i % 2 else order):
            if not side:
                stock.append(check_run([sys.executable, *argv], env, args.timeout, reference)[1])
                continue
            build = builds[side-1]
            proc, ms = check_run([build["launcher"], "session", "--native", "--stats",
                                  "--repeat", "1", *argv], env, args.timeout, reference)
            stats = re.findall(rb"^\[recompyler\] job=1 .*wall_ms=([0-9.]+)", proc.stderr, re.M)
            if len(stats) != 1:
                raise ValueError("missing or ambiguous job diagnostics")
            # Fail closed if the instrument-free launcher and the separate
            # owner inspection disagree about whole-function completions.
            counts = re.findall(rb"^\[recompyler\] job=1 .*stencil_hits=(\d+)", proc.stderr, re.M)
            expected_hits = sum(row["hits"] for row in build["rows"])
            if (int(counts[0]) if counts else 0) != expected_hits:
                raise ValueError("native completions changed across launches")
            build["process"].append(ms)
            build["job"].append(float(stats[0]))
    return dict(source_sha256=sha256(script.read_bytes()).hexdigest(),
                stdout_sha256=sha256(reference).hexdigest(), baseline_ms=elapsed,
                stock_process=stock, builds=builds)


def fixtures(args):
    for suite in args.suite:
        if suite == "numeric":
            from bench_numeric_inputs import sources
            yield from sources(args.corpus)
        elif suite == "external":
            from bench_numeric_inputs import definitions
            path = args.corpus
            yield "pyflate", definitions(path / "bm_pyflate/run_benchmark.py",
                                          ["reverse_bits", "reverse_bytes"]) + """
def run():
    result = 0
    for i in range(65536):
        result += reverse_bits(i, 16) + reverse_bytes(i, 16)
    return result
print(run())
"""
            for name, driver in (("float", "print(benchmark(100000))"),
                                 ("fannkuch", "print(fannkuch(8))"),
                                 ("nqueens", "print(list(n_queens(8)))")):
                source = (path / f"bm_{name}/run_benchmark.py").read_text(encoding="utf8")
                source = source.split('if __name__ == "__main__":')[0].replace("import pyperf", "")
                yield name, source + "\n" + driver + "\n"
        elif suite == "changing":
            from bench_numeric_inputs import definitions
            import importlib.util
            path = Path(importlib.util.find_spec("fontTools").origin).parent
            fn = definitions(path / "varLib/interpolatableHelpers.py", ["vdiff_hypot2"])
            yield "changing_vectors", fn + """
a = [1, 2, 3, 4] * 4096
b = [2, 5, 6, 7] * 4096
pairs = [(a, b), (list(map(float, a)), list(map(float, b)))]
for i in range(160):
    x, y = pairs[i % 2]
    print(vdiff_hypot2(x, y))
"""
        else:
            if suite == "standard":
                from bench_suite import WORKLOADS
            else:
                from _planner_cases import WORKLOADS
            for name, source in WORKLOADS.items():
                yield name, source + "\nprint(run())\n"


def opportunities(records):
    rows = []
    for case, record in records.items():
        if "error" in record:
            continue
        builds = record["builds"]
        previous = {r["name"]: r for r in builds[0]["rows"]}
        for r in builds[-1]["rows"]:
            if r["name"].endswith("#0"):
                continue  # module setup and imported work are separate
            before = previous[r["name"]]
            if r["gap_ms"] or before["gap_ms"]:
                rows.append(dict(case=case, **r, previous_hits=before["hits"],
                                 gap_removed_ms=before["gap_ms"] - r["gap_ms"]))
    return sorted(rows, key=lambda r: -r["gap_ms"])


def report(records, limit):
    for case, record in records.items():
        if "error" in record:
            print(f"{case} ERROR {record['error']}", flush=True)
            continue
        builds = record["builds"]
        current = builds[-1]
        stock = median(record["stock_process"])
        process = median(current["process"])
        scope = " -> ".join(f"{b['coverage']:.1%}" for b in builds)
        delta = ""
        if len(builds) == 2:
            prev = builds[0]
            wins = sum(a > b for a, b in zip(prev["process"], current["process"]))
            delta = f" vs previous {median(prev['process'])/process:.3f}x ({wins}/{len(current['process'])})"
        print(f"{case:<23} scope {scope}   process {process:.2f} ms"
              f"   vs Python {stock/process:.3f}x{delta}")
    ranking = opportunities(records)
    changes = [r for r in ranking if r["previous_hits"] != r["hits"]]
    if changes:
        print("\nChanged native hits and estimated baseline milliseconds covered (+) or lost (-)")
        for r in sorted(changes, key=lambda r: -abs(r["gap_removed_ms"]))[:limit]:
            print(f"{r['gap_removed_ms']:+9.3f}  {r['case']}  {r['name'].rsplit('#', 1)[0]}  "
                  f"{r['previous_hits']} -> {r['hits']} of {r['calls']}")
    print("\nLargest estimated function gaps in baseline milliseconds")
    for r in ranking[:limit]:
        if not r["gap_ms"]:
            break
        print(f"{r['gap_ms']:9.3f}  {r['case']}  {r['name'].rsplit('#', 1)[0]}  "
              f"{r['reason']}  {r['hits']}/{r['calls']}  {' | '.join(r['shapes'])}")

        for site in r.get("replay", ()):
            where = f" at _stencil_compile.py:{site['compiler_line']}" if "compiler_line" in site else ""
            op = f"  {site['opcode']} on script line {site['script_line']}" if site.get("opcode") else ""
            print(f"           replay {site['stage']}{where}{op}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--suite", action="append", default=[],
                        choices=["standard", "planner", "numeric", "external", "changing"])
    parser.add_argument("--corpus", type=Path, default=Path(__file__).resolve().parents[4]
                        / "recompyler-coverage/corpus/pyperformance-1.14.0/benchmarks")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--explain", action="store_true",
                        help="replay compiler declines in a separate process to locate rejection sites")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--output", type=Path, help="machine-readable report")
    parser.add_argument("scripts", type=Path, nargs="*")
    parser.add_argument("--args", nargs=argparse.REMAINDER, default=[])
    args = parser.parse_args()
    if args.samples < 1 or args.timeout <= 0 or args.limit < 1:
        parser.error("samples, timeout and limit must be positive")
    if not args.scripts and not args.suite:
        args.suite = ["standard"]
    launchers = [p.resolve(strict=True) for p in (args.previous, args.launcher) if p]
    records = {}
    with TemporaryDirectory() as temp:
        tmp = Path(temp)
        scripts = [(str(p.resolve()), p.resolve(strict=True)) for p in args.scripts]
        for name, source in fixtures(args):
            script = tmp / (name + ".py")
            script.write_text(source, encoding="utf8")
            scripts.append((name, script))
        if args.output and args.output.resolve() in [s for _, s in scripts]:
            parser.error("report must be separate from the input")
        for name, script in scripts:
            print("Checking", name, file=sys.stderr, flush=True)
            try:
                records[name] = audit(script, launchers, args, tmp)
            except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as error:
                records[name] = {"error": str(error)}
    report(records, args.limit)
    if args.output:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(json.dumps(dict(version=1, cases=records,
                                               opportunities=opportunities(records)), indent=2) + "\n",
                               encoding="utf8")
    return int(any("error" in r for r in records.values()))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(*sys.argv[2:])
    else:
        raise SystemExit(main())
