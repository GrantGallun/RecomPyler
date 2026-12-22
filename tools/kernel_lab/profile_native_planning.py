"""Count attempts in the portable standalone planner without running input code.

Use --candidate path/to/final and optionally --baseline path/to/other/final.
With no --inputs, verify the fixed application panel against its source manifest.
Use --require-retention to fail on any lost baseline plan, even with net gains.
Pass --candidate-requests and --baseline-requests to compare verified JSONL
worker observations. A plan with no observed native execution may still work
on other inputs. The planner never consumes these observations.
The in-process timings exclude module loading, linking, publication and execution.
They measure planner work only. Compare worker latency separately.
"""
import argparse
import ast
from collections import Counter
from enum import StrEnum
from functools import cache
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from time import perf_counter_ns
from typing import TypedDict


LAB = Path(__file__).resolve().parent
COMPILER = "recompyler._stencil_compile"
COUNTS = ("ast_compiles", "lowerings", "stencil_attempts")


class Loss(StrEnum):
    NO_NATIVE_PLAN = "NO_NATIVE_PLAN"


Fallback = TypedDict("Fallback", {
    "function": str, "loss": Loss, "pass": str, "reason": str,
    "site": str, "source_line": int | None,
})


@cache
def return_guards(filename):
    # Read the guard from the actual release. A table keyed by compiler
    # line numbers would silently assign stale causes after an edit.
    try:
        tree = ast.parse(Path(filename).read_bytes())
    except (OSError, SyntaxError):
        return {}
    guards = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.If):
            test = node.test
            if len(node.orelse) == 1 and isinstance(node.orelse[0], ast.Return):
                guards[node.orelse[0].lineno] = f"not ({ast.unparse(test)})"
        elif isinstance(node, ast.match_case):
            test = node.pattern
        else:
            continue
        if len(node.body) == 1 and isinstance(node.body[0], ast.Return):
            guards[node.body[0].lineno] = ast.unparse(test)
    return guards


def fallback(stage, reason, frame=None, *, line=None) -> Fallback:
    function = "<module>"
    site = "source"
    if frame is not None:
        site = f"{frame.f_globals['__name__']}.{frame.f_code.co_name}:{frame.f_lineno}"
        local = frame.f_locals
        if not reason:
            guard = return_guards(frame.f_code.co_filename).get(frame.f_lineno)
            op = local.get("op") if frame.f_code.co_name == "compile_body" else None
            reason = f"{op or frame.f_code.co_name} declined"
            if guard:
                reason += f" when {guard}"
        if stage == "lowering":
            code = local.get("code")
            if local.get("depth"):
                # Inlined helpers have a separate bytecode stream. Do not
                # attribute a nested offset to the outer application's code.
                parent = frame.f_back.f_locals
                code = parent.get("ccode") if parent.get("in_ops") is local.get("c_ops") else None
            if code:
                function = code.co_qualname
                off = local.get("off")
                if off is not None:
                    line = next((n for start, end, n in code.co_lines() if start <= off < end), None)
            else:
                function = "<nested>"
        elif isinstance(local.get("entry"), str):
            function = local["entry"]
        elif stage == "admission" and isinstance(node := local.get("node"), ast.AST):
            line = getattr(node, "lineno", None)
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                function = node.name
        if function == "__rp_entry":
            function = "<module>"
    return {"function": function, "loss": Loss.NO_NATIVE_PLAN, "pass": stage,
            "reason": reason, "site": site, "source_line": line}


def grouped(programs):
    groups = {}
    for name, row in programs.items():
        if cause := row.get("fallback"):
            key = cause["loss"], cause["pass"], cause["reason"]
            groups.setdefault(key, set()).add(name)
    return [{"loss": loss, "pass": stage, "reason": reason, "programs": sorted(names)}
            for (loss, stage, reason), names in sorted(groups.items())]


def sources(folder):
    if folder is not None:
        if not folder.is_dir():
            raise ValueError(f"Missing source directory {folder}")
        paths = sorted(folder.rglob("*.py"))
        if not paths:
            raise ValueError(f"No Python files in {folder}")
        return {p.relative_to(folder).as_posix(): p.read_bytes() for p in paths}
    cases = json.loads((LAB / "native-work-159.json").read_bytes())["cases"]
    root = LAB.parents[1] / ".cache/parity-1215/fixtures"
    data = {}
    for name, spec in cases.items():
        data[name] = (root / (name + ".py")).read_bytes()
        if sha256(data[name]).hexdigest() != spec["source_sha256"]:
            raise ValueError(f"Changed input {name}")
    return data


def attempt(planner, source, diagnostics=None):
    # plan() is the single-source API. As in prepare(), don't silently
    # optimize away parser warnings or plan oversized scripts.
    if not source or len(source) > 262144:
        if diagnostics is not None:
            diagnostics["fallback"] = fallback("input", "empty or oversized source")
        return None, "source size"
    try:
        with planner._parser_warnings():
            return planner.plan(source), None
    except (ValueError, SyntaxError, Warning, OverflowError, RecursionError) as exc:
        if diagnostics is not None:
            tb = exc.__traceback__
            while tb.tb_next:
                tb = tb.tb_next
            syntax = isinstance(exc, (SyntaxError, Warning))
            stage = "syntax" if syntax else "admission"
            reason = exc.msg if isinstance(exc, SyntaxError) else str(exc)
            diagnostics["fallback"] = fallback(stage, reason or type(exc).__name__, tb.tb_frame,
                                                line=getattr(exc, "lineno", None))
        return None, type(exc).__name__


def timed(planner, data, repeat):
    # Prime imports and specialize the planner before starting the clock.
    expected = {name: attempt(planner, src) for name, src in data.items()}
    times = {name: [] for name in data}
    for i in range(repeat):
        for name in reversed(data) if i % 2 else data:
            source = data[name]
            start = perf_counter_ns()
            result = attempt(planner, source)
            elapsed = perf_counter_ns() - start
            if result != expected[name]:
                raise RuntimeError(f"Unstable planning result for {name}")
            times[name].append(elapsed)
    rows = {}
    for name, (payload, error) in expected.items():
        rows[name] = dict(source=sha256(data[name]).hexdigest(), error=error,
                          payload=sha256(payload).hexdigest() if payload else None,
                          ns=times[name])
    return rows


def counters(planner, data, rows):
    # Install the audit hook only after every timed iteration. A CPython
    # compile event on an AST denotes bytecode compilation, whereas ast.parse
    # emits an event on bytes or text. Count attempts, including failures.
    def audit(event, args):
        if active and event == "compile" and isinstance(args[0], ast.AST):
            row["ast_compiles"] += 1
            caller = sys._getframe(1)
            row.setdefault("compile_sites", []).append(
                f"{caller.f_globals.get('__name__')}.{caller.f_code.co_name}:{caller.f_lineno}")

    def profile(frame, event, result):
        if frame.f_code is planner._plan_tree.__code__ and event == "return" and result is None:
            if "fallback" not in row:
                stage = "serialization" if frame.f_locals.get("spec") is not None else "admission"
                row["fallback"] = fallback(stage, None, frame)
            return
        if frame.f_globals.get("__name__") != COMPILER:
            return
        name = frame.f_code.co_name
        if event == "call":
            if name == "compile_print_entry":
                row["lowerings"] += 1
            elif name == "_compile_stencil_impl":
                row["stencil_attempts"] += 1
        elif event == "return":
            if "failure" not in row and (
                    name == "compile_body" and isinstance(result, tuple) and result[0] is False
                    or name in ("compile_print_entry", "_compile_stencil_impl") and result is None):
                row["failure"] = [frame.f_locals.get("op", name), frame.f_lineno]
                row["fallback"] = fallback("lowering", None, frame)

    # Audit hooks cannot be removed. Only collect while profiling one source.
    active = False
    sys.addaudithook(audit)
    for name, source in data.items():
        row = rows[name]
        row.update(dict.fromkeys(COUNTS, 0))
        sys.setprofile(profile)
        active = True
        try:
            payload, error = attempt(planner, source, row)
        finally:
            active = False
            sys.setprofile(None)
        if row["error"] != error or row["payload"] != (sha256(payload).hexdigest() if payload else None):
            raise RuntimeError(f"Instrumentation changed result for {name}")
        if payload:
            row.pop("failure", None)
            row.pop("fallback", None)


def measure(args):
    import _native_run as planner

    if not Path(planner.__file__).resolve().is_relative_to(Path(sys.executable).parent):
        raise RuntimeError("Planner not from the portable interpreter")
    data = sources(args.inputs)
    rows = timed(planner, data, args.repeat)
    counters(planner, data, rows)
    print(json.dumps(dict(python=sys.executable, planner=sha256(Path(planner.__file__).read_bytes()).hexdigest(),
                          programs=rows, fallbacks=grouped(rows))))


def run(folder, args):
    exe = folder / "runtime/python.exe"
    if not exe.is_file():
        exe, = folder.glob("*/runtime/python.exe")
    cmd = [exe, "-I", "-B", __file__, "--measure", "--repeat", str(args.repeat)]
    if args.inputs:
        cmd.extend(["--inputs", args.inputs])
    return json.loads(subprocess.check_output(cmd))


def report(label, rows):
    accepted = [r for r in rows if r["payload"]]
    declined = [r for r in rows if not r["payload"]]
    print(label, "programs", len(rows), "accepted", len(accepted), "declined", len(declined))
    for group, sample in (("all", rows), ("accepted", accepted), ("declined", declined)):
        counts = {k: sum(r[k] for r in sample) for k in COUNTS}
        total = sum(median(r["ns"]) for r in sample)
        print(" ", group, counts, "sum of program medians ms", round(total / 1e6, 3))
    sites = Counter(site for r in rows for site in r.get("compile_sites", ()))
    def order(pair):
        return -pair[1], str(pair[0])

    print("  bytecode compilation sites", sorted(sites.items(), key=order))
    failures = Counter(tuple(r["failure"]) for r in declined if "failure" in r)
    print("  first failed lowering returns (operation, source line)", sorted(failures.items(), key=order)[:12])


def compare(before, after):
    if {n: r["source"] for n, r in before.items()} != {n: r["source"] for n, r in after.items()}:
        raise ValueError("Different source inputs")
    old = {n for n in before if before[n]["payload"]}
    new = {n for n in after if after[n]["payload"]}
    same = sum(before[n]["payload"] == after[n]["payload"] for n in old & new)
    print("Added", len(new - old), "lost", len(old - new), "unchanged payloads", same, "of", len(old & new))
    for k in COUNTS:
        delta = [before[n][k] - after[n][k] for n in before if n not in old | new]
        print(k, "on common declines, avoided", sum(max(d, 0) for d in delta),
              "added", sum(max(-d, 0) for d in delta))
    return sorted(old - new)


def observed_use(rows, path):
    """Join plans to ordered, cold-start worker traces by source and input."""
    traces = {key: [] for key in rows}
    with path.open(encoding="utf-8") as log:
        for line in log:
            r = json.loads(line)
            key = r["case"]
            if key not in rows:
                key += ".py"
            if key not in rows or rows[key]["source"] != r["source"]:
                raise ValueError(f"Different request source for {key}")
            route = r["route"]
            if (r["ok"] is not True or r["expected"] != r["got"]
                    or route not in ("child", "native", "reused")
                    or route != "child" and (not traces[key] or r["expected"][0])):
                raise ValueError(f"Invalid worker observation for {key}")
            traces[key].append((r["arg"], r["expected"], route))
    groups = {}
    for key, trace in traces.items():
        if not trace:
            raise ValueError(f"No worker observation for {key}")
        routes = Counter(route for _, _, route in trace)
        if routes["reused"]:
            group = "reused"
        elif routes["native"]:
            group = "executed_without_reuse"
        elif not rows[key]["payload"]:
            group = "declined"
        elif any(not result[0] for _, result, _ in trace[1:]):
            group = "never_native"
        else:
            group = "no_successful_repeat"
        groups.setdefault(group, []).append(key)
    return {group: sorted(names) for group, names in sorted(groups.items())}, traces


def lost_reuse(before, after):
    lost = []
    for key, old in before.items():
        new = after[key]
        if [r[:2] for r in old] != [r[:2] for r in new]:
            raise ValueError(f"Different worker inputs or expected results for {key}")
        if any(a[2] == "reused" and b[2] != "reused" for a, b in zip(old, new)):
            lost.append(key)
    return sorted(lost)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--baseline-requests", type=Path, help="verified baseline worker trace")
    parser.add_argument("--candidate-requests", type=Path, help="verified candidate worker trace")
    parser.add_argument("--require-retention", action="store_true",
                        help="fail on lost baseline plans or observed reuse with paired traces")
    parser.add_argument("--inputs", type=Path, help="directory of independent .py sources")
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--output", type=Path, help="new JSON file for per-program observations")
    parser.add_argument("--measure", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("Use a positive repeat count")
    if args.measure:
        return measure(args)
    if args.require_retention and not args.baseline:
        parser.error("--require-retention requires --baseline")
    if args.baseline_requests and not (args.baseline and args.candidate_requests):
        parser.error("Baseline observations require a baseline and candidate observations")
    if args.baseline and args.candidate_requests and not args.baseline_requests:
        parser.error("Supply observations for both releases")
    if not args.candidate or args.output and args.output.exists():
        parser.error("Specify --candidate and use a fresh output filename")
    results = {}
    traces = {}
    for label, folder in (("baseline", args.baseline), ("candidate", args.candidate)):
        if folder:
            results[label] = run(folder, args)
            report(label, list(results[label]["programs"].values()))
            path = getattr(args, label + "_requests")
            if path:
                usage, traces[label] = observed_use(results[label]["programs"], path)
                results[label]["observed_use"] = usage
                print("  observed use", {kind: len(names) for kind, names in usage.items()})
            for group in results[label]["fallbacks"]:
                names = group["programs"]
                more = f" and {len(names) - 1} more" if len(names) > 1 else ""
                print(" ", group["loss"], group["pass"], group["reason"], f"({names[0]}{more})")
    lost = []
    if args.baseline:
        lost = compare(results["baseline"]["programs"], results["candidate"]["programs"])
    missed = lost_reuse(traces["baseline"], traces["candidate"]) if args.baseline_requests else []
    if missed:
        print("Lost reuse on matching requests", missed)
    if args.output:
        with args.output.open("x", encoding="utf-8") as dest:
            json.dump(results, dest, indent=2)
    if lost and args.require_retention:
        raise SystemExit("Lost baseline plans for " + ", ".join(lost))
    if missed and args.require_retention:
        raise SystemExit("Lost baseline reuse for " + ", ".join(missed))


if __name__ == "__main__":
    main()
