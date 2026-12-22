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
    from . import work_profile
    from .reference_coverage import reference_cases, library_cases
    from .mixed_coverage import mixed_cases, mixed_checks, completion_checks
    from .entry_coverage import entry_cases, entry_checks, probe_stencils
    from .view_flow import matrix, check_flow
    from .bench_native_coverage import functions, native_counts
else:
    import work_profile
    from reference_coverage import reference_cases, library_cases
    from mixed_coverage import mixed_cases, mixed_checks, completion_checks
    from entry_coverage import entry_cases, entry_checks, probe_stencils
    from view_flow import matrix, check_flow
    from bench_native_coverage import functions, native_counts


WORK_COUNTERS = ("folded_calls", "retained_calls", "reused_helper_calls", "view_reads", "reused_views", "repair_windows", "indexed_windows",
                 "widened_hits", "projected_calls",
                 "reused_calls", "materialized_pairs", "checked_pairs", "prefix_pairs",
                 "dependency_hits", "dependency_invalidations", "dependency_slots",
                 "dependency_epoch_hits", "dependency_epoch_slots",
                 "dependency_repairs", "dependency_changed_slots", "dependency_recomputed",
                 "dependency_dirty_spans", "dependency_dirty_slots", "dependency_skipped_slots",
                 "dependency_vector_slots", "dependency_shared_slots")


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
            owner = source
            if local.get("depth") != 0:
                # An inlined body has its own bytecode offsets. Only name
                # the callee if the calling compiler frame confirms the stream.
                caller = frame.f_back.f_locals
                if caller.get("in_ops") is not local.get("c_ops"):
                    return
                owner = caller.get("ccode")
                if type(owner) is not type(source):
                    return
            offset = local.get("off")
            line = next((n for start, end, n in owner.co_lines()
                         if offset is not None and start <= offset < end), None)
            site = dict(stage=where, compiler_line=frame.f_lineno,
                        opcode=local.get("op"), script_line=line)
            # Use the compiler's decoded operands. Never repr script
            # objects or invoke descriptors to explain a rejected plan.
            op = site["opcode"]
            if op in ("LOAD_GLOBAL", "LOAD_ATTR", "STORE_ATTR") and type(local.get("argval")) is str:
                site["operand"] = local["argval"]
            elif (op == "CALL" and local.get("callee_t") == compiler.T_EXACT_TYPE
                  and type(local.get("callee_v")) is type):
                site["constructor"] = local["callee_v"].__qualname__
            if owner is not source:
                site["callee"] = owner.co_qualname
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


def entry_stage(key, discovery, candidate, tried):
    """Distinguish absence from the inventory from a missed live call."""
    if key in tried:
        return "probed"
    if not discovery["active"]:
        return "session inactive"
    if key not in discovery["inventory"]:
        return "outside inventory"
    if not candidate:
        return "filtered"
    if key in discovery["attempted"]:
        return "deferred"
    return "call not observed"


def entry_diagnostics(codes, discovery, tried, counters):
    # Run after all native handles and monitoring are gone. Ask the actual
    # backend for plans without invoking functions or installing anything.
    from _recompyler_run import _may_have_stencil_loop
    from recompyler._stencil_compile import compile_range_regions
    for code in codes.objects:
        if not code.co_flags & 1:
            continue
        key = id(code)
        row = counters.setdefault(codes[key], {})
        candidate = _may_have_stencil_loop(code)
        row["entry"] = entry_stage(key, discovery, candidate, tried)
        row["candidate"] = candidate
        if not row.get("installed"):
            row["available_regions"] = len(compile_range_regions(code) or ())


def worker(mode, result, filename, *arguments):
    from recompyler._session import _run_one
    from _recompyler_adapter import adapter
    if not hasattr(adapter, "install_stencil") or sys._jit.is_enabled():
        raise RuntimeError("use a portable build with the native adapter and JIT off")
    root = compile(Path(filename).read_bytes(), filename, "exec", dont_inherit=True)
    codes = Codes(root)

    def execute():
        _run_one(root, filename, arguments, False, False)

    if mode == "instructions":
        data = work_profile.bytecodes(codes, execute)
    elif mode == "profile":
        data = profile(codes, execute)
    elif mode == "admission":
        data = probe_stencils(codes, execute)
    elif mode == "diagnose":
        data = diagnose(root, codes, execute, arguments)
    elif mode == "native":
        fused, scans = Counter(), Counter()
        bound, steps = Counter(), Counter()
        yields, resumes = Counter(), Counter()
        views, projections, shared = Counter(), Counter(), Counter()
        discovery = {}
        view_work = {key: Counter() for key in WORK_COUNTERS}
        hits, regions, tried = native_counts(root, execute, arguments, discovery=discovery, view_work=view_work,
                                            fused=fused, scans=scans, yields=yields, resumes=resumes,
                                            views=views, projections=projections, shared=shared, bound=bound, steps=steps)
        data = {codes[k]: dict(hits=hits[k], regions=regions[k], fused=fused[k], scan_steps=scans[k],
                               slice_views=views[k], projections=projections[k], shared_views=shared[k],
                               bound_views=bound[k], stream_steps=steps[k],
                               native_yields=yields[k], native_resumes=resumes[k],
                               **{field: totals[k] for field, totals in view_work.items()},
                               installed=k in hits or k in regions)
                for k in tried.union(fused) if k in codes}
        entry_diagnostics(codes, discovery, tried, data)
    else:
        start = perf_counter_ns()
        execute()
        data = (perf_counter_ns() - start) / 1e6
    Path(result).write_text(json.dumps(data), encoding="utf8")


def attribute(trace, counters, elapsed_ms):
    """Allocate baseline time once. A region hit gives no whole-call credit.

    A native outer call may absorb a recursive subtree. If completions
    exceed outer calls, they include nested calls. Estimate only the
    function's own work in that case and leave children uncredited.
    """
    nodes = trace["nodes"]
    total = sum(n["ns"] for n in nodes)
    if not total:
        raise ValueError("empty timing trace")
    calls = Counter()
    recursive = set()
    all_calls = Counter()
    for i, node in enumerate(nodes):
        all_calls[node["name"]] += node["calls"]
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
        nested_hits = hits > calls[name] and all_calls[name] > calls[name]
        denominator = all_calls[name] if nested_hits else calls[name]
        fraction = 0 if i in recursive and not nested_hits else min(1, hits / denominator)
        incoming = 1 if parent < 0 else exposed[parent]
        remaining = incoming * (1 - fraction)
        exposed.append(incoming if nested_hits else remaining)
        row = rows.setdefault(name, dict(name=name, calls=denominator, observed_calls=all_calls[name], hits=hits,
                              regions=counter.get("regions", 0), self_ms=0., gap_ms=0.,
                              under_caller_ms=0.,
                              shapes=trace["signatures"].get(name, [])))
        ms = elapsed_ms * node["ns"] / total
        row["self_ms"] += ms
        row["gap_ms"] += ms * remaining
        # A completed parent may inline the child or call back into
        # Python. The entry count alone cannot distinguish these cases.
        row["under_caller_ms"] += ms * (1 - incoming) * (1 - fraction)
    for name, row in rows.items():
        counter = counters.get(name)
        for field in ("slice_views", "projections", "shared_views", "bound_views", "stream_steps"):
            row[field] = counter.get(field, 0) if counter else 0
        for field in ("scan_steps", "native_yields", "native_resumes", *WORK_COUNTERS):
            row[field] = counter.get(field, 0) if counter else 0
        row["fused"] = counter.get("fused", 0) if counter else 0
        # Native generator reductions consume one start and a resume per
        # yielded item. Charge only the unfused remainder to the queue.
        # Preserve gap_ms as the independent whole-function measure.
        if row["fused"] > row["calls"]:
            raise ValueError(f"more fused entries than baseline entries for {name}")
        row["remaining_ms"] = row["gap_ms"] * ((row["calls"] - row["fused"]) / row["calls"])
        row["under_caller_ms"] *= (row["calls"] - row["fused"]) / row["calls"]
        if counter and "entry" in counter:
            row.update(entry=counter["entry"], candidate=counter["candidate"],
                       available_regions=counter.get("available_regions", 0))
        if name.endswith("#0"):
            reason = "module / imports"
        elif not row["gap_ms"]:
            reason = "covered scope"
        elif row["fused"]:
            reason = "fused generator"
        elif row["regions"]:
            reason = "partial hits and regions" if row["hits"] else "region only"
        elif row["hits"]:
            reason = "partial hits"
        elif not counter or counter.get("entry", "probed") != "probed":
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


def execution_summary(records, side=-1):
    """Partition cases by observed execution. Timing estimates can round to zero."""
    counts = dict(whole=0, region_only=0, no_hits=0, errors=0)
    for case in records.values():
        if "error" in case:
            counts["errors"] += 1
            continue
        rows = case["builds"][side]["rows"]
        if any(row["hits"] for row in rows):
            counts["whole"] += 1
        elif any(row["regions"] for row in rows):
            counts["region_only"] += 1
        else:
            counts["no_hits"] += 1
    return counts


def setup_time(stderr):
    """A script without an eligible function never creates a native session."""
    lines = [line for line in stderr.splitlines() if line.startswith(b"[recompyler] job=1 ")]
    if len(lines) != 1:
        raise ValueError("missing or ambiguous session diagnostics")
    if b" native_hits=" not in lines[0] and b" stencil_hits=" not in lines[0]:
        return 0.
    values = re.findall(rb" compile_ms=([0-9.]+)", lines[0])
    if len(values) != 1:
        raise ValueError("missing or ambiguous native compilation diagnostics")
    return float(values[0])


def audit(script, launchers, args, tmp):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_"))}
    env.update(PYTHONHASHSEED="0", PYTHON_JIT="0", PYTHONDONTWRITEBYTECODE="1")
    argv = [str(script), *args.args]
    reference = check_run([sys.executable, *argv], env, args.timeout)[0].stdout
    result = tmp / "worker.json"

    candidate_env = dict(env, RECOMPYLER_LIST_EPOCHS="1") if args.list_epochs or args.compare_dirty_pages else env
    previous_env = (dict(candidate_env, RECOMPYLER_LIST_DIRTY_PAGES="0")
                    if args.compare_dirty_pages else env)

    def collect(launcher, mode, run_env=candidate_env):
        result.unlink(missing_ok=True)
        python = launcher.parent / "runtime" / "python.exe"
        check_run([python, Path(__file__).resolve(), "--worker", mode, result, *argv],
                  run_env, args.timeout, reference)
        return json.loads(result.read_text(encoding="utf8"))

    trace = collect(launchers[0], "profile", env)
    elapsed = median(collect(launchers[0], "baseline", env) for _ in range(args.samples))
    builds = []
    for index, launcher in enumerate(launchers):
        run_env = candidate_env if index == len(launchers) - 1 else previous_env
        rows = attribute(trace, collect(launcher, "native", run_env), elapsed)
        gap = sum(r["gap_ms"] for r in rows)
        builds.append(dict(launcher=str(launcher), rows=rows, process=[], job=[],
                           list_epochs_requested="RECOMPYLER_LIST_EPOCHS" in run_env,
                           dirty_pages_requested=run_env is candidate_env and candidate_env is not env,
                           coverage=max(0., 1 - gap / elapsed) if elapsed and any(r["hits"] for r in rows) else 0.,
                           gap_ms=gap))
    if args.explain:
        missed = [r for r in builds[-1]["rows"] if r["reason"] == "not probed" and "entry" in r]
        if missed:
            outcomes = collect(launchers[-1], "admission")
            for row in missed:
                row["offline_stencil"] = outcomes.get(row["name"], "not observed")
    if args.explain and any(r["reason"] == "no plan installed" for r in builds[-1]["rows"]):
        sites = collect(launchers[-1], "diagnose")
        for row in builds[-1]["rows"]:
            if row["reason"] == "no plan installed" and sites.get(row["name"]):
                row["replay"] = sites[row["name"]]
    stock = []
    if args.paired:
        for build in builds:
            build.update(plain_process=[], plain_job=[], compile_ms=[])
    for i in range(args.samples):
        # Keep each session pair adjacent. Rotate the stock launch and
        # builds independently of the order within each pair.
        order = list(range(len(builds)+1))
        order = order[i % len(order):] + order[:i % len(order)]
        # Reverse a complete rotation, not every other round (two
        # competitors would otherwise always run in the same order).
        for side in (reversed(order) if (i // len(order)) % 2 and len(order) > 2 else order):
            if not side:
                stock.append(check_run([sys.executable, *argv], env, args.timeout, reference)[1])
                continue
            build = builds[side-1]
            run_env = candidate_env if side == len(builds) else previous_env
            modes = ("--native", "--no-jit") if args.paired else ("--native",)
            for mode in (reversed(modes) if i % 2 else modes):
                proc, ms = check_run([build["launcher"], "session", mode, "--stats",
                                      "--repeat", "1", *argv], run_env, args.timeout, reference)
                stats = re.findall(rb"^\[recompyler\] job=1 .*wall_ms=([0-9.]+)", proc.stderr, re.M)
                if len(stats) != 1:
                    raise ValueError("missing or ambiguous job diagnostics")
                if mode == "--native":
                    native = proc
                    prefix = ""
                else:
                    prefix = "plain_"
                build[prefix + "process"].append(ms)
                build[prefix + "job"].append(float(stats[0]))
            proc = native
            if args.paired:
                build["compile_ms"].append(setup_time(proc.stderr))
            # Fail closed if the instrument-free launcher and the separate
            # owner inspection disagree about whole-function completions.
            counts = re.findall(rb"^\[recompyler\] job=1 .*stencil_hits=(\d+)", proc.stderr, re.M)
            expected_hits = sum(row["hits"] for row in build["rows"])
            if (int(counts[0]) if counts else 0) != expected_hits:
                raise ValueError("native completions changed across launches")
            regions = re.findall(rb"^\[recompyler\] job=1 .*region_hits=(\d+)", proc.stderr, re.M)
            if (int(regions[0]) if regions else 0) != sum(r["regions"] for r in build["rows"]):
                raise ValueError("native region counts changed across launches")

    record = dict(source_sha256=sha256(script.read_bytes()).hexdigest(),
                  stdout_sha256=sha256(reference).hexdigest(), baseline_ms=elapsed,
                  stock_process=stock, builds=builds)
    if args.work_profile:
        launcher = launchers[-1]
        counts = collect(launcher, "instructions")
        python = launcher.parent / "runtime" / "python.exe"
        result.unlink(missing_ok=True)
        sampled = work_profile.sample_worker(
            [python, Path(__file__).resolve(), "--worker", "native", result, *argv],
            str(script), candidate_env, args.timeout, reference)
        observed = json.loads(result.read_text(encoding="utf8"))
        for row in builds[-1]["rows"]:
            for key in ("hits", "regions"):
                if row[key] != observed.get(row["name"], {}).get(key, 0):
                    raise ValueError("sampling changed native execution for " + row["name"])
        record["work_profile"] = work_profile.summarize(builds[-1], counts, sampled)
    return record


def reuse_cases():
    """Out-of-suite probes for reuse, conversion and their break-even cases."""
    for name, expr, starts in (
        ("overlap", "sum(values[pos:pos+span])", "list(range(12031)) * 5"),
        ("reversed", "sum(values[pos:pos-span:-1])", "list(range(313, 12159, 3)) * 17"),
        ("scattered", "min(values[pos:pos+span:2]) + max(values[pos:pos+span:2])",
         "[(j*211) % 11917 for j in range(181)] * 311"),
        ("unique", "min(values[pos:pos+span])", "list(range(12031))"),
        ("tiny", "sum(values[pos:pos+span])", "[3, 12, 214, 502]"),
    ):
        yield "reuse_" + name, f"""
def accumulate(values, offsets, span):
    score = 13
    for pos in offsets:
        score -= {expr}
    return score

data = [(i * 17) % 239 - 113 for i in range(12347)]
print(accumulate(data, {starts}, 233))
"""
    for name, replacement in (("bounded", ""), ("guard_miss", "b[-7] = 2**55+1")):
        yield "reuse_" + name, f"""
def reduce_columns(a, b, c):
    score = 0
    for x, y, z in zip(a, b, c):
        score += (y-z)*x
    return score

a = [p/8 if p % 3 == 0 else p for p in range(18317)]
b = [p/2 if p % 7 == 0 else -p for p in range(18317)]
c = tuple(p/3 if p % 5 == 0 else p+1 for p in range(18317))
{replacement}
print([reduce_columns(a, b, c) for _ in range(29)])
"""


def dependency_cases():
    """Independent stable inputs, sparse changes, aliases and churn."""
    for name, change in (("stable", ""), ("sparse", "if t % 40 == 39: alias[-1] += 3"),
                         ("churn", "alias[-1] += 3")):
        yield "deps_windows_" + name, f"""
def reduce_ranges(data, offsets, width):
    acc = 17
    for i in offsets:
        acc -= max(data[i:i+width]) - min(data[i:i+width])
    return acc

values = [(j*17) % 91 for j in range(2048)]
alias = values
offsets = list(range(1952)) + [1953]
answers = []
for t in range(96):
    {change}
    answers.append(reduce_ranges(values, offsets, 95))
print(answers)
"""
    for name, formula, change in (
        ("integers", "i - 700", ""),
        ("floats", "i * 0.125", ""),
        ("write", "i - 700", "alias[-1] += 1"),
    ):
        program = f"""
def weighted(a, b):
    total = 0
    for x, y in zip(a, b):
        total += x*y
    return total

a = [{formula} for i in range(12041)]
b = a[::-1]
alias = a
answers = []
for t in range(150):
    {change}
    answers.append(weighted(a, b))
print(answers)
"""
        yield "deps_zip_" + name, program
        yield "deps_pack_" + name, program.replace(
            "for x, y in zip(a, b):\n        total += x*y",
            "for i in range(len(a)):\n        total += a[i]*b[i]")
    yield "deps_nested", """
def blend(rows):
    score = 0
    for row in rows:
        score += sum(row[1:-1])
    return score

data = [list(range(start, start + 84)) for start in range(91)]
alias = data[-1]
output = []
for t in range(650):
    if t % 101 == 100:
        alias[-2] += 1
    output.append(blend(data))
print(output)
"""
    # Same shape and loop, with independent changes to edit density and type.
    for name, init, edit in (
        ("overlap", "i % 271", "a[t] += 1; b[t] -= 3; b[-1-t] += 1"),
        ("dense", "i % 271", "a.reverse()"),
        ("float", "i * 0.25", "b[t] += 0.125"),
    ):
        yield "deps_edits_" + name, f"""
def accumulate(a, b):
    total = 7
    for x, y in zip(a, b):
        total -= x * y
    return total

a = [{init} for i in range(9000)]
b = a[::-1]
out = []
for t in range(200):
    if t >= 8:
        {edit}
    out.append(accumulate(a, b))
print(out)
"""
    for name, distance in (("clustered", 1), ("scattered", 523)):
        yield "deps_pages_" + name, f"""
def accumulate(xs, ys):
    total = 0
    for x, y in zip(xs, ys):
        total += x * y
    return total

values = list(range(15001))
weights = values[::-1]
out = []
for t in range(260):
    for j in range(6):
        values[(t*179 + j*{distance}) % len(values)] += 2
    out.append(accumulate(values, weights))
print(out)
"""
    yield "deps_shared_rows", """
def total(groups):
    result = 0
    for row in groups:
        result += sum(row[1:-1])
    return result

source = list(range(5011))
groups = [source, (), source.copy(), source]
results = []
for t in range(500):
    if t % 120 == 119:
        groups[-1][t] -= 123
    results.append(total(groups))
print(results)
"""
    # Same computation with shared, separate and intermittently joined
    # storage. The same list can play two roles with different histories.
    for name, right in (("shared", "a"), ("separate", "b"),
                        ("rejoin", "a if (t // 11) % 2 else b")):
        yield "deps_columns_" + name, f"""
def product(xs, ys):
    score = 3
    for x, y in zip(xs, ys):
        score += x * y
    return score

a = [i % 67 for i in range(7381)]
b = a.copy()
out = []
for t in range(480):
    if t >= 8:
        a[-1] += 1
        b[41] -= 2
    out.append(product(a, {right}))
print(out)
"""
    yield "deps_repeated_rows", """
def combine(groups):
    result = 0
    for group in groups:
        result -= sum(group[2:-1])
    return result

left = list(range(1823))
right = left[::-1]
groups = [left, (), right, left, right, left, left, right, left]
results = []
for t in range(700):
    if t >= 8:
        left[43] += 3
        right[-8] -= 1
    results.append(combine(groups))
print(results)
"""


def call_cases():
    """Compare a direct fold, a passed callback and a chain in separate processes."""
    for name, expr, change in (
        ("inline", "max(row[1:]) - min(row[1:])", "alias[10] += 97"),
        ("global", "spread(row)", "alias[10] += 97"),
        ("named", "spread(row)", "alias[10] += 97"),
        ("passed", "op(row)", "alias[10] += 97"),
        ("dense", "spread(row)", "alias[:] = [t] * len(alias)"),
    ):
        body = ("part = row[1:]\n    return max(part) - min(part)" if name == "named"
                else "return max(row[1:]) - min(row[1:])")
        yield "call_" + name, f"""
def spread(row):
    {body}

def total({'op, ' if name == 'passed' else ''}rows):
    result = 9
    for row in rows:
        result += {expr}
    return result

rows = [list(range(j, j+96)) for j in range(120)]
alias = rows[4]
rows[60] = alias
answers = []
for t in range(120):
    {change}
    answers.append(total({'spread, ' if name == 'passed' else ''}rows))
print(answers)
"""
    for name, body, starts in (
        ("forward", "return sum(data[index:index+width])", "list(range(1080))"),
        ("reverse", "return sum(data[index:index+width:2])", "list(range(1079, -1, -1))"),
        ("unordered", "return sum(data[index:index+width])", "[(i * 73) % 1080 for i in range(1080)]"),
        ("linear", "return len(data[index:index+width]) - sum(data[index:index+width])", "list(range(1080))"),
        ("named_linear", "part = data[index:index+width]\n    return len(part) - sum(part)", "list(range(1080))"),
    ):
        yield "call_" + name, f"""
def band(data, index, width):
    {body}

def measure(width, data, index):
    return band(data, index, width)

def total(data, starts, n):
    result = 3
    for i in starts:
        result -= measure(n, data, i)
    return result

values = list(range(1200))
offsets = {starts}
answers = []
for t in range(90):
    values[500] += 41
    answers.append(total(values, offsets, 65))
print(answers)
"""


def window_order_cases():
    """Exercise locality, lifetime and edit density independently of helper syntax."""
    from random import Random

    rng = Random(391)
    starts = list(range(80, 3470, 2))
    rng.shuffle(starts)
    duplicates = [rng.randrange(90, 3400) for _ in range(2517)]
    sparse = "data[(t * 127) % len(data)] += 19"
    for name, offsets, body, edit, runs in (
        ("inline", starts, "sum(data[i:i+59])", sparse, 120),
        ("duplicates", duplicates, "sum(data[i:i-83:-4])", sparse, 120),
        ("extrema", starts, "max(data[i:i+37]) - min(data[i:i+37])", sparse, 120),
        ("ragged", starts, "sum(data[i:3499:5])", "data[t % 300] -= 3", 90),
        ("multi", starts, "sum(data[i:i+44])", "data[t] += 7\n    data[t+3] -= 5\n    data[3200-t] += 9", 120),
        ("short", starts, "sum(data[i:i+59])", sparse, 5),
        ("dense", starts, "sum(data[i:i+59])", "data[300:400] = [t] * 100", 90),
        ("broad", starts, "sum(data[i:])", "data[-1] += 3", 90),
        ("churn", starts, "sum(data[i:i+59])", sparse + "\n    offsets[t] = t", 90),
    ):
        yield "windows_" + name, f"""
def total(data, offsets):
    result = 2
    for i in offsets:
        result += {body}
    return result

data = list(range(3701))
offsets = {offsets!r}
answers = []
for t in range({runs}):
    {edit}
    answers.append(total(data, offsets))
print(answers)
"""


def demand_cases():
    """Independent producers, immediate consumers, repeated and changing rows."""
    streams = {
        "stride": """        for pair in zip(row[::2], row[1::2]):
            output.append(pair)""",
        "anchor": """        for item in row[2:]:
            output.append((row[1], item))""",
    }
    for name, source, body in (
        ("length", "stride", "score += len(emit(rows))"),
        ("field", "anchor", "score -= emit(rows)[-5][-1]"),
        ("pair", "stride", "score += sum(emit(rows)[21])"),
        ("private", "anchor", "values = emit(rows)\n        score -= len(values) * values[3][1]"),
        ("changing", "stride", "values = emit(rows)\n        score += values[-1][1]"),
        ("escape", "anchor", "values = emit(rows)\n        score += inspect_list(values)"),
    ):
        yield "demand_" + name, f"""
def emit(groups):
    output = []
    for row in groups:
{streams[source]}
    return output

def inspect_list(values):
    values.reverse()
    return values[2][0] + len(values)

def consume(batches):
    score = 17
    for rows in batches:
        {body}
    return score

rows = [tuple(range(i, i+72)) for i in range(57)]
different = rows[:-1] + [rows[-1][:-1] + (123456,)]
print(consume([rows, {"different" if name == "changing" else "rows"}] * 225))
"""


def slice_examples(corpus):
    """Isolate two slice uses from pyperformance with deterministic drivers."""
    import ast
    from textwrap import indent, dedent
    if __package__:
        from .bench_numeric_inputs import definitions
    else:
        from bench_numeric_inputs import definitions

    yield "nbody_pairs", definitions(corpus / "bm_nbody/run_benchmark.py", ["combinations"]) + """
def job():
    total = 0
    data = list(range(100))
    for _ in range(480):
        result = combinations(data)
        total += len(result) + result[-1][0]
    return total
print(job())
"""
    src = definitions(corpus / "bm_bpe_tokeniser/run_benchmark.py", ["bpe_train"])
    # Preserve the original nested loop, omitting regex and vocabulary setup.
    candidates = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.For)
                  and isinstance(n.iter, ast.Name) and n.iter.id == "words"
                  and any(isinstance(c, ast.Call) and isinstance(c.func, ast.Name)
                          and c.func.id == "zip" for c in ast.walk(n))]
    if len(candidates) != 1:
        raise ValueError("expected one pair-counting loop in bpe_train")
    body = dedent(ast.get_source_segment(src, candidates[0], padded=True))
    yield "bpe_pairs", """import collections
def count(words):
    stats = collections.Counter()
""" + indent(body, "    ") + """
    return sorted(stats.items())

pieces = [[bytes([j % 16]) for j in range(32)] for _ in range(64)]
print(count(pieces * 240))
"""


def consumer_variants():
    """Direct slice consumers with no index generator or comprehension."""
    for name, storage, expr in (
        ("rolling_sum", "list", "sum(data[i:i + width])"),
        ("window_span", "tuple", "max(data[i:i + width]) - min(data[i:i + width])"),
        ("sum_length", "list", "sum(data[i:i + width]) + len(data[i:i + width])"),
        ("strided_min", "tuple", "min(data[i:i + width:3])"),
        ("bytes_max", "bytes", "max(data[i:i + width])"),
        ("bytes_sum", "bytearray", "sum(data[i:i + width])"),
        ("prefix_len", "list", "len(data[:i])"),
        ("any_zeroes", "list", "any(data[i:i + width])"),
        ("all_ones", "tuple", "all(data[i:i + width])"),
        ("tuple_copy", "list", "tuple(data[i:i + width])[0]"),
        ("list_copy", "tuple", "list(data[i:i + width])[0]"),
    ):
        values = "0" if name == "any_zeroes" else "1" if name == "all_ones" else "(k * 37 + 9) % 251"
        yield name, f"""
def score(data, starts, width):
    total = 0
    for i in starts:
        total += {expr}
    return total

data = {storage}({values} for k in range(1024))
print(score(data, list(range(768)) * 180, 128))
"""
    yield "row_sum", """
def score(rows):
    total = 0
    for row in rows:
        total += sum(row[2:-2])
    return total
print(score([tuple(range(i, i + 132)) for i in range(96)] * 1400))
"""
    yield "constant_slice", """
def score(rows):
    total = 0
    for row in rows:
        total += max(row[:]) - min(row[:])
    return total
print(score([list(range(i, i + 128)) for i in range(96)] * 1400))
"""
    # Escaping windows require independent copies. Float windows need
    # the interpreter's compensated summation order.
    yield "escaping_windows", """
def collect(data, starts):
    out = []
    for i in starts:
        out.append(data[i:i+4])
    data[1] = -1
    out[0][1] = 77
    return out[1][0], out[0][1], data[1], len(out)
print(collect(list(range(260)), list(range(256))*100))
"""
    yield "float_windows", """
def score(data, starts):
    total = 0.0
    for i in starts:
        total += sum(data[i:i+128])
    return total
print(score([0.1, 0.25, -0.4] * 130, list(range(256))*320))
"""


def consumer_checks(records):
    """Verify the current launcher's work independently of output and timing."""
    checks = {}

    def check(case, expected, function=None):
        if case not in records or "error" in records[case]:
            return
        rows = records[case]["builds"][-1]["rows"]
        if function:
            rows = [r for r in rows if r.get("name", "").partition("@")[0] == function]
        actual = {k: sum(row.get(k, 0) for row in rows) for k in expected}
        checks[case] = dict(expected=expected, actual=actual, passed=actual == expected)

    # Only check the named function so an additional native caller or helper
    # in an external benchmark cannot mask lost work in the consumer.
    check("float", dict(hits=1, regions=0, slice_views=1, stream_steps=100000-1), "maximize")
    check("scimark_mc", dict(hits=1, regions=0, stream_steps=120000), "MonteCarlo")
    check("deltablue", dict(hits=700, regions=0, stream_steps=60800), "Plan.execute")
    check("richards", dict(hits=1, regions=0, stream_steps=106604), "schedule")
    check("barnes_hut", dict(hits=44011, regions=0), "QuadTree.calculate_force")
    # Singleton splits bypass two empty recursive calls apiece.
    check("tree", dict(hits=50001-2*17233, regions=50000, stream_steps=50000), "tree")
    check("decimal_pi", dict(hits=10000, regions=0, stream_steps=195000), "pi_decimal")
    check("nbody_pairs", dict(hits=480, regions=0, stream_steps=480*4950), "combinations")
    for width in (3, 8, 32, 128):
        orders = 128 * max(1, 2400000 // (128 * width))
        check(f"gather_{width}", dict(hits=1, regions=0, projections=orders,
                                       stream_steps=width*orders), "project")
    for form in ("range", "tuple", "list", "comprehension"):
        check(f"variant_gather_{form}", dict(hits=1, regions=0, stream_steps=32*64*600), "score")
    for form in ("direct", "prefix", "middle", "reverse", "strided"):
        check(f"view_{form}", dict(hits=1, regions=0, projections=128*1100,
                                    stream_steps=16*128*1100), "select")
    for order in ("forward", "reverse"):
        for name, steps in (("rotate", 32*16001), ("scan_reset", 128*24000),
                            ("scan_increment", 128*24000)):
            check(f"{name}_{order}", dict(hits=1, regions=0, scan_steps=steps), "run")
    # Count activations through the final return independently for the
    # producer and its filtering consumer. A suspension alone is insufficient.
    for case, count, matches in (("nqueens", 40320, 92), ("nqueens_9", 362880, 352)):
        check(case, dict(hits=count+1, regions=0, native_yields=count, native_resumes=count,
                         projections=count), "permutations")
        producer = checks.get(case)
        if producer:
            check(case, dict(hits=matches+1, regions=0, native_yields=matches,
                             native_resumes=matches, stream_steps=count), "n_queens")
            checks[case]["producer"] = producer
            checks[case]["passed"] &= producer["passed"]
    check("scan_carry", dict(hits=1, regions=0, scan_steps=sum(500003 >> j for j in range(24))),
          "advance")
    check("ref_fallback", dict(hits=48, regions=0, stream_steps=48*4), "kernel")
    check("ref_sparse", dict(hits=48, regions=0, stream_steps=48*2), "kernel")
    check("bpe_pairs", dict(hits=1, regions=0, slice_views=2*64*240,
                            stream_steps=31*64*240), "count")
    for case, _ in consumer_variants():
        iterations = 96 * 1400 if case in ("row_sum", "constant_slice") else 768 * 180
        # A full entry includes the first iteration.
        if case == "escaping_windows":
            # Scalar observations need independent snapshot cells but no
            # bound list. Require the full loop, including the first row.
            n = 256 * 100
            check(case, dict(hits=1, regions=0, slice_views=n, bound_views=0,
                             shared_views=0, stream_steps=n), "collect")
            continue
        steps = 256*320 if case == "float_windows" else iterations
        pairs = steps if case in ("window_span", "sum_length", "constant_slice") else 0
        check(case, dict(hits=int(bool(steps)), regions=0, slice_views=steps + pairs, shared_views=pairs))
    return checks


def view_variants():
    """Keep the selected positions fixed while changing the index source."""
    for form, expression in (("direct", "order"), ("prefix", "order[:end]"),
                             ("middle", "order[begin:end]"), ("reverse", "order[::-1]"),
                             ("strided", "order[begin:end:step]")):
        yield f"view_{form}", f"""
def select(pool, orders, begin, end, step):
    total = 0
    for order in orders:
        values = tuple(pool[i] for i in {expression})
        total += hash(values)
    return total

def encode(row, mode):
    if mode == "prefix": return row + [999]
    if mode == "middle": return [999] + row + [999]
    if mode == "reverse": return row[::-1]
    if mode == "strided": return [t for item in row for t in (999, item)]
    return row

pool = tuple(range(257))
orders = [encode([((k * 37 + shift) % 257) - 128 for k in range(16)], "{form}") for shift in range(128)]
print(select(pool, orders * 1100, 1, {dict(prefix=16, middle=17, strided=32).get(form,16)}, 2))
"""
    for name, op in (("weighted", "sum(row[i] * i for i in keys[start:stop:stride])"),
                     ("distinct", "len(set(row[i] + i for i in keys[start:stop:stride]))"),
                     ("list", "sum([row[i] * i for i in keys[start:stop:stride]])")):
        yield f"view_{name}", f"""
def compute(rows, keys, start, stop, stride):
    total = 0
    for row in rows:
        total += {op}
    return total
rows = [tuple(range(i, i + 64)) for i in range(128)]
print(compute(rows * 580, list(range(-32, 32)), -1, None, -2))
"""


def scan_variants():
    """Exercise the same state updates without a permutation producer."""
    for order, source in (("forward", "range(width)"), ("reverse", "reversed(range(width))")):
        yield f"rotate_{order}", f"""
def run(data, width, repeats):
    for _ in range(repeats):
        for i in {source}:
            data[i:] = data[i + 1:] + data[i:i + 1]
    return data
print(run(list(range(32)), 32, 16001))
"""
        for name, statement in (("increment", "data[i] += 2"), ("reset", "data[i] = width - i")):
            yield f"scan_{name}_{order}", f"""
def run(data, width, repeats):
    for _ in range(repeats):
        for i in {source}:
            {statement}
    return data
print(run(list(range(128)), 128, 24000))
"""
    yield "scan_carry", """
def advance(digits, width, repeats):
    while repeats:
        for i in reversed(range(width)):
            digits[i] -= 1
            if digits[i] == 0:
                digits[i] = 2
            else:
                break
        repeats -= 1
    return digits
print(advance([2] * 24, 24, 500003))
"""


def indexed_variants():
    """Hold the work fixed while changing the representation or expression."""
    for family, consumer, value in (
        ("sum", "sum({})", "row[i] * i"),
        ("distinct", "len(set({}))", "row[i] + i"),
        ("gather", "tuple({})", "row[i]"),
    ):
        body = value + " for i in positions"
        for form, indices, expr in (
            ("range", "order", body),
            ("list", "list(order)", body),
            ("tuple", "tuple(order)", body),
            ("comprehension", "order", "[" + body + "]"),
        ):
            reduction = consumer.format(expr)
            yield f"variant_{family}_{form}", f"""
def score(rows, positions):
    total = 0
    for row in rows:
        result = {reduction}
        total += {"hash(result)" if family == "gather" else "result"}
    return total

data = [tuple((j * j + j * start) % 41 for j in range(32)) for start in range(-32, 32)]
order = range(31, -1, -1)
print(score(data * 600, {indices}))
"""


def variant_groups(records):
    """Describe differences using completed work, including partial regions."""
    groups = {}
    for case, record in records.items():
        if "error" in record or not case.startswith("variant_"):
            continue
        family, form = case[len("variant_"):].split("_", 1)
        current = record["builds"][-1]
        rows = current["rows"]
        groups.setdefault(family, {})[form] = dict(
            stdout=record["stdout_sha256"], hits=sum(r["hits"] for r in rows),
            regions=sum(r["regions"] for r in rows), fused=sum(r["fused"] for r in rows),
            vs_stock=median(record["stock_process"]) / median(current["process"]))
    return groups


def fixtures(args):
    for suite in args.suite:
        if suite == "references":
            yield from ((name, source) for name, source, _ in reference_cases())
        elif suite == "ref_external":
            yield from library_cases()
        elif suite == "mixed":
            yield from ((name, source) for name, source, _ in mixed_cases())
        elif suite == "entry":
            yield from ((name, source) for name, source, _ in entry_cases())
        elif suite == "field":
            if __package__:
                from .bench_field import DRIVERS, sources
            else:
                from bench_field import DRIVERS, sources
            yield from sources(args.corpus, DRIVERS)
        elif suite == "numeric":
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
                if name == "fannkuch":
                    yield "fannkuch_default", source + "\nprint(fannkuch(DEFAULT_ARG))\n"
        elif suite == "indexed":
            path = args.corpus / "bm_nqueens/run_benchmark.py"
            source = path.read_text(encoding="utf8").split('if __name__ == "__main__":')[0]
            yield "nqueens_9", source.replace("import pyperf", "") + "\nprint(list(n_queens(9)))\n"
            yield "weighted_rows", """
def score(rows, positions):
    total = 0
    for row in rows:
        total += sum(row[i] * i for i in positions)
    return total
data = [tuple(range(start, start + 32)) for start in range(-64, 64)]
print(score(data * 800, range(31, -1, -2)))
"""
        elif suite == "calls":
            yield from call_cases()
        elif suite == "window_order":
            yield from window_order_cases()
        elif suite == "dependencies":
            yield from dependency_cases()
        elif suite == "demand":
            yield from demand_cases()
        elif suite == "reuse":
            yield from reuse_cases()
        elif suite == "slice_examples":
            yield from slice_examples(args.corpus)
        elif suite == "flow":
            for name, script, _ in matrix():
                yield name, script
        elif suite == "consumers":
            yield from consumer_variants()
        elif suite == "views":
            yield from view_variants()
        elif suite == "scan":
            yield from scan_variants()
        elif suite == "variants":
            yield from indexed_variants()
        elif suite == "gather":
            for width in (3, 8, 32, 128):
                yield f"gather_{width}", f"""
def project(pool, orders):
    checksum = 0
    for order in orders:
        picked = tuple(pool[i] for i in order)
        checksum += picked[0] + picked[-1]
    return checksum

pool = tuple(range(257))
orders = [[((i * 37 + shift) % 257) - 128 for i in range({width})] for shift in range(128)]
print(project(pool, orders * {max(1, 2400000 // (128 * width))}))
"""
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
            yield "mixed_vectors", fn + """
a = [1, 2, 3, 4] * 4096
b = [2.0, 5.25, 6.5, 7.75] * 4096
c = [1.5, 2, 3, 4.75] * 4096
pairs = [(a, b), (b, a), (b, c), (c, b)]
for i in range(160):
    x, y = pairs[i % 4]
    print(vdiff_hypot2(x, y))
"""
        else:
            if suite == "standard":
                from bench_suite import WORKLOADS
            else:
                from _planner_cases import WORKLOADS
            for name, source in WORKLOADS.items():
                yield name, source + "\nprint(run())\n"


def select_cases(candidates, names):
    """Select reproducible fixtures without silently accepting a typo."""
    selected = {}
    for name, source in candidates:
        if not names or name in names:
            selected[name] = source
    missing = set(names).difference(selected)
    if missing:
        raise ValueError("unknown case in selected suites: " + ", ".join(sorted(missing)))
    return selected.items()


def native_work(case):
    """Keep counts per function so new hits cannot mask a lost entry."""
    if "native" in case:  # Compact coverage snapshot.
        return case["native"]
    return {r["name"]: {key: r.get(key, 0) for key in ("hits", "regions", "stream_steps")}
            for r in case["builds"][-1]["rows"] if r["hits"] or r["regions"]}


def parity_checks(records, baseline, *, require_whole=False):
    """Compare end-to-end medians. Require the same inputs, outputs and work."""
    checks = {}
    for name in sorted(records.keys() | baseline.keys()):
        old, new = baseline.get(name), records.get(name)
        failures = []
        check = checks[name] = dict(failures=failures)
        if not old or not new or "error" in old or "error" in new:
            failures.append("missing or failed case")
            continue
        for key in ("source_sha256", "stdout_sha256"):
            if new[key] != old[key]:
                failures.append(key + " changed")
        work = native_work(new)
        if not work:
            failures.append("no native execution")
        calls = {r["name"]: r.get("calls") for r in new["builds"][-1]["rows"]}
        for fn, required in native_work(old).items():
            # Backedges disappear when every profiled call of this exact
            # function returns at entry. Keep the stream-work floor too.
            current = work.get(fn, {})
            regional = required.get("regions", 0) > 0 and not required.get("hits")
            promoted = (regional and current.get("regions") == 0 and
                        current.get("hits", 0) > 0 and current["hits"] == calls.get(fn))
            if require_whole and regional and not promoted:
                failures.append(f"{fn} did not complete every profiled call at native entry")
            for key, count in required.items():
                if key == "regions" and promoted:
                    continue
                actual = work.get(fn, {}).get(key, 0)
                if actual < count:
                    failures.append(f"{fn} {key} dropped from {count} to {actual}")
        stock, native = new["stock_process"], new["builds"][-1]["process"]
        check.update(stock_ms=median(stock), native_ms=median(native), samples=len(stock),
                     wins=sum(b < a for a, b in zip(stock, native, strict=True)))
        if check["native_ms"] > check["stock_ms"]:
            failures.append("slower than stock CPython")
    return checks


def session_comparisons(records):
    """Measure the current launcher against its own interpreter, including setup."""
    rows = []
    for name, result in records.items():
        if "error" in result:
            continue
        build = result["builds"][-1]
        if not build.get("plain_job"):
            continue
        hits = sum(row["hits"] for row in build["rows"])
        regions = sum(row["regions"] for row in build["rows"])
        n = len(build["job"])
        row = dict(case=name, hits=hits, regions=regions, samples=n)
        for metric in ("job", "process"):
            plain, native = build["plain_" + metric], build[metric]
            delta = [b - a for a, b in zip(plain, native, strict=True)]
            losses = sum(d > 0 for d in delta)
            row[metric] = dict(plain_ms=median(plain), native_ms=median(native),
                               delta_ms=median(delta), losses=losses,
                               slowdown=n >= 4 and losses*4 >= 3*n and
                               median(delta) >= max(0.1, 0.05*median(plain)))
        # The timer includes discovery and installation. Subtract it
        # within each pair, not from an unrelated aggregate. The remainder
        # still includes dispatch, guards, fallback and Python work.
        if build.get("compile_ms"):
            residual = [native - plain - setup for native, plain, setup in
                        zip(build["job"], build["plain_job"], build["compile_ms"], strict=True)]
            row.update(compile_ms=median(build["compile_ms"]), residual_ms=median(residual))
        rows.append(row)
    return sorted(rows, key=lambda r: -r["job"]["delta_ms"])


def performance_flags(records):
    """Identify new work without a win, or a repeatable process slowdown."""
    flags = []
    for name, result in records.items():
        if "error" in result or len(result["builds"]) != 2:
            continue
        a, b = result["builds"]
        n = len(a["process"])
        if n < 4 or len(b["process"]) != n:
            continue
        before, after = median(a["process"]), median(b["process"])
        wins = sum(x > y for x, y in zip(a["process"], b["process"]))
        losses = sum(x < y for x, y in zip(a["process"], b["process"]))
        added = [k for k in ("hits", "regions", "fused", "stream_steps", "slice_views",
                             "shared_views", "scan_steps", "projections", "native_yields", "native_resumes")
                 if sum(r.get(k, 0) for r in b["rows"]) > sum(r.get(k, 0) for r in a["rows"])]
        if after >= before * 1.05 and losses * 4 >= 3*n:
            reason = "possible regression"
        elif added and (before < after * 1.10 or wins * 4 < 3*n or after >= median(result["stock_process"])):
            reason = "extra work without a confirmed win"
        else:
            continue
        flags.append(dict(case=name, reason=reason, added=added, wins=wins, samples=n,
                          process_delta_ms=after-before))
    return sorted(flags, key=lambda r: -r["process_delta_ms"])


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
                                 previous_regions=before["regions"], previous_fused=before["fused"],
                                 gap_removed_ms=before["gap_ms"] - r["gap_ms"]))
    return sorted(rows, key=lambda r: -r["remaining_ms"])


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
        regions = [sum(r["regions"] for r in b["rows"]) for b in builds]
        if any(regions):
            delta += "   region hits " + " -> ".join(map(str, regions))
        scans = [sum(r.get("scan_steps", 0) for r in b["rows"]) for b in builds]
        if any(scans):
            delta += "   range steps " + " -> ".join(map(str, scans))
        for field in ("slice_views", "projections", "shared_views", "bound_views", "stream_steps"):
            counts = [sum(r.get(field, 0) for r in b["rows"]) for b in builds]
            if any(counts):
                delta += f"   {field} " + " -> ".join(map(str, counts))
        # Previous launchers may not expose these counters. A zero in the
        # prior build therefore cannot establish that more work was done.
        work = {field: sum(r.get(field, 0) for r in current["rows"]) for field in WORK_COUNTERS}
        for field, count in work.items():
            if count or (field == "materialized_pairs" and work["projected_calls"]):
                delta += f"   {field}={count}"
        if len(builds) == 2 and median(current["job"]) > 0:
            delta += f"   job vs previous {median(prev['job'])/median(current['job']):.3f}x"
        print(f"{case:<23} whole-call scope {scope}   process {process:.2f} ms"
              f"   vs Python {stock/process:.3f}x{delta}")
    entries = Counter()
    for record in records.values():
        if "error" not in record:
            entries.update(r["entry"] for r in record["builds"][-1]["rows"] if "entry" in r)
    if entries:
        print("\nExecuted functions by discovery stage", dict(entries))
    ranking = opportunities(records)
    probes = Counter(r["offline_stencil"] for r in ranking if "offline_stencil" in r)
    if probes:
        print("Offline stencil attempts without the loop requirement", dict(probes))
    for r in ranking:
        if r.get("offline_stencil") == "plan":
            print(f"Unprobed stencil plan  {r['case']}  {r['name']}  {r['entry']}")
        if r.get("available_regions") and r["remaining_ms"] > 0:
            print(f"Uninstalled range plan  {r['case']}  {r['name']}  {r['entry']}  "
                  f"{r['available_regions']} regions")
    changes = [r for r in ranking if r["previous_hits"] != r["hits"]]
    if changes:
        print("\nChanged native hits and estimated baseline milliseconds covered (+) or lost (-)")
        for r in sorted(changes, key=lambda r: -abs(r["gap_removed_ms"]))[:limit]:
            print(f"{r['gap_removed_ms']:+9.3f}  {r['case']}  {r['name'].rsplit('#', 1)[0]}  "
                  f"{r['previous_hits']} -> {r['hits']} of {r['calls']}")
    regional = [r for r in ranking if r["previous_regions"] != r["regions"]]
    if regional:
        print("\nChanged loop region hits (no whole-call credit)")
        for r in sorted(regional, key=lambda r: -abs(r["regions"] - r["previous_regions"]))[:limit]:
            print(f"  {r['case']}  {r['name'].rsplit('#', 1)[0]}  "
                  f"{r['previous_regions']} -> {r['regions']}")
    fused = [r for r in ranking if r["fused"] != r["previous_fused"]]
    if fused:
        print("\nGenerator entries absorbed by loop regions")
        for r in sorted(fused, key=lambda r: -abs(r["fused"] - r["previous_fused"]))[:limit]:
            print(f"  {r['case']}  {r['name'].rsplit('#', 1)[0]}  "
                  f"{r['previous_fused']} -> {r['fused']} of {r['calls']}")
    print("\nLargest remaining baseline gaps in ms (partial loop bodies may still be included)")
    for r in ranking[:limit]:
        if not r["remaining_ms"]:
            break
        count = (f"{r['regions']} region hits" if r["regions"]
                 else f"{r['fused']}/{r['calls']} fused" if r["fused"]
                 else f"{r['hits']}/{r['calls']} entries")
        reason = r.get("entry", r["reason"]) if r["reason"] == "not probed" else r["reason"]
        print(f"{r['remaining_ms']:9.3f}  {r['case']}  {r['name'].rsplit('#', 1)[0]}  "
              f"{reason}  {count}  {' | '.join(r['shapes'])}")

        for site in r.get("replay", ()):
            where = f" at _stencil_compile.py:{site['compiler_line']}" if "compiler_line" in site else ""
            operand = site.get("operand") or site.get("constructor")
            detail = f" {operand}" if operand else ""
            op = f"  {site['opcode']}{detail} on script line {site['script_line']}" if site.get("opcode") else ""
            callee = f" in {site['callee']}" if "callee" in site else ""
            print(f"           replay {site['stage']}{where}{op}{callee}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--compare-dirty-pages", action="store_true",
                        help="enable list epochs on both builds and dirty-page checks only on --launcher")
    parser.add_argument("--list-epochs", action="store_true",
                        help="enable optional list write tracking for --launcher only")
    parser.add_argument("--suite", action="append", default=[],
                        choices=["standard", "planner", "numeric", "external", "changing", "indexed", "gather", "variants", "scan", "views", "consumers", "reuse", "demand", "dependencies", "calls", "window_order", "slice_examples", "flow", "field", "entry", "mixed", "references", "ref_external"])
    parser.add_argument("--case", action="append", default=[],
                        help="restrict suites to this case name, repeat for multiple cases")
    parser.add_argument("--corpus", type=Path, default=Path(__file__).resolve().parents[4]
                        / "recompyler-coverage/corpus/pyperformance-1.14.0/benchmarks")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--work-profile", action="store_true",
                        help="pair sessions, count baseline Python instructions and sample native stacks")
    parser.add_argument("--paired", action="store_true",
                        help="alternate native and --no-jit sessions on each bundled interpreter")
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--explain", action="store_true",
                        help="replay compiler declines and try missed functions without requiring a loop")
    parser.add_argument("--require-whole", action="store_true",
                        help="require every region-only baseline function to complete all calls at entry")
    parser.add_argument("--check-parity", type=Path, metavar="BASELINE",
                        help="require stock process parity and preserve all work in a prior coverage JSON")
    parser.add_argument("--fail-regressions", action="store_true",
                        help="return failure on repeatable process slowdowns of at least five percent")
    parser.add_argument("--check-references", action="store_true",
                        help="require the expected hits on object and reference operations")
    parser.add_argument("--check-mixed", action="store_true",
                        help="check mixed numeric layouts and custom operator fallback")
    parser.add_argument("--check-entry", action="store_true",
                        help="require native execution across equivalent scopes and calling conventions")
    parser.add_argument("--check-flow", action="store_true",
                        help="require expected native work for equivalent slice expressions")
    parser.add_argument("--check-consumers", action="store_true",
                        help="include the consumer suite and require exact slice and sharing counts")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--output", type=Path, help="machine-readable report")
    parser.add_argument("scripts", type=Path, nargs="*")
    parser.add_argument("--args", nargs=argparse.REMAINDER, default=[])
    args = parser.parse_args()
    if args.compare_dirty_pages and not args.previous:
        parser.error("--compare-dirty-pages requires --previous (may be the same executable)")
    if args.samples < 1 or args.timeout <= 0 or args.limit < 1:
        parser.error("samples, timeout and limit must be positive")
    if args.work_profile:
        if sys.version_info < (3, 14):
            parser.error("--work-profile needs a CPython 3.14 host with stack sampling")
        args.paired = True
    if args.require_whole and not args.check_parity:
        parser.error("--require-whole needs --check-parity BASELINE")
    if args.check_parity:
        if args.samples < 4:
            parser.error("--check-parity needs at least four samples")
        if args.output and args.output.resolve() == args.check_parity.resolve():
            parser.error("parity baseline and output must be separate")
        baseline = json.loads(args.check_parity.read_text(encoding="utf8"))["cases"]
        if not baseline:
            parser.error("empty parity baseline")
    if args.fail_regressions and (not args.previous or args.samples < 4):
        parser.error("--fail-regressions requires --previous and at least four samples")
    if args.check_references and "references" not in args.suite:
        args.suite.append("references")
    if args.check_mixed and "mixed" not in args.suite:
        args.suite.append("mixed")
    if args.check_entry and "entry" not in args.suite:
        args.suite.append("entry")
    if args.check_flow and "flow" not in args.suite:
        args.suite.append("flow")
    if args.check_consumers and "consumers" not in args.suite:
        args.suite.append("consumers")
    if not args.scripts and not args.suite:
        args.suite = ["standard"]
    launchers = [p.resolve(strict=True) for p in (args.previous, args.launcher) if p]
    records = {}
    with TemporaryDirectory() as temp:
        tmp = Path(temp)
        scripts = [(str(p.resolve()), p.resolve(strict=True)) for p in args.scripts]
        try:
            cases = select_cases(fixtures(args), args.case)
        except ValueError as exc:
            parser.error(str(exc))
        for name, source in cases:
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
    groups = variant_groups(records)
    mismatch = False
    mixed = mixed_checks(records)
    references = completion_checks(records, reference_cases(), 48)
    for label, enabled, checks in (("mixed", args.check_mixed, mixed),
                                   ("references", args.check_references, references)):
        if not enabled:
            continue
        if not checks:
            parser.error(f"--check-{label} needs at least one completed case")
        for case, check in checks.items():
            if not check["passed"]:
                print(f"ERROR {case} expected {check['expected']} hits, got {check['counts']}",
                      file=sys.stderr)
                mismatch = True
        print(f"{label.capitalize()} checks {sum(c['passed'] for c in checks.values())}/{len(checks)}")
    entries = entry_checks(records)
    if args.check_entry:
        if not entries:
            parser.error("--check-entry needs at least one completed entry case")
        for case, check in entries.items():
            if not check["passed"]:
                print(f"ERROR {case} expected one {check['required']} count, got {check['counts']}",
                      file=sys.stderr)
                mismatch = True
        print(f"Entry checks {sum(c['passed'] for c in entries.values())}/{len(entries)}")
    flow = check_flow(records)
    if args.check_flow:
        if not flow:
            parser.error("--check-flow needs at least one completed flow case")
        for case, check in flow.items():
            if not check["passed"]:
                print(f"ERROR {case} expected {check['expected']} observed {check['actual']}", file=sys.stderr)
                mismatch = True
        print(f"Flow checks {sum(c['passed'] for c in flow.values())}/{len(flow)}")
    checks = consumer_checks(records)
    if args.check_consumers:
        if not checks:
            parser.error("--check-consumers needs at least one completed consumer case")
        for case, check in checks.items():
            if not check["passed"]:
                print(f"ERROR {case} expected {check['expected']} observed {check['actual']}", file=sys.stderr)
                mismatch = True
        print(f"Consumer checks {sum(c['passed'] for c in checks.values())}/{len(checks)}")
    for family, forms in groups.items():
        if len({item["stdout"] for item in forms.values()}) > 1:
            print(f"ERROR inconsistent stock outputs across {family} variants", file=sys.stderr)
            mismatch = True
        print(f"\n{family} variants (vs stock Python)")
        for form, item in forms.items():
            kind = "native" if item["hits"] else "region" if item["regions"] else "miss"
            print(f"  {form:16} {kind:6} {item['vs_stock']:.3f}x  {item['fused']} fused")
    execution = [execution_summary(records, i) for i in range(len(launchers))]
    for launcher, counts in zip(launchers, execution):
        print(f"Cases for {launcher}: {counts['whole']} with whole calls, "
              f"{counts['region_only']} region only, {counts['no_hits']} without hits, "
              f"{counts['errors']} errors")
    parity = parity_checks(records, baseline, require_whole=args.require_whole) if args.check_parity else {}
    if parity:
        failed = {n: row["failures"] for n, row in parity.items() if row["failures"]}
        for name, reasons in failed.items():
            print(f"Parity failed {name}  {', '.join(reasons)}", file=sys.stderr)
        print(f"Stock parity with native work {len(parity)-len(failed)}/{len(parity)}")
        mismatch |= bool(failed)
    comparisons = session_comparisons(records)
    for item in comparisons:
        for metric in ("job", "process"):
            times = item[metric]
            if times["slowdown"]:
                print(f"Slower {item['case']} {metric} {times['delta_ms']:+.2f} ms "
                      f"{times['losses']}/{item['samples']} losses "
                      f"({item['hits']} hits, {item['regions']} regions, "
                      f"setup {item['compile_ms']:.2f} ms, job after setup {item['residual_ms']:+.2f} ms)")
    flags = performance_flags(records)
    if args.fail_regressions and any(f["reason"] == "possible regression" for f in flags):
        mismatch = True
    for flag in flags:
        print(f"Review {flag['case']}  {flag['reason']}  {flag['process_delta_ms']:+.2f} ms")
    if args.work_profile:
        print("Native job cost, baseline bytecodes and sampled frames")
        for row in work_profile.ranked_work(records)[:args.limit]:
            hot = row["hottest"]
            where = "no script samples"
            if hot:
                where = f"{hot['function']} {hot['share']:.0%}"
                if hot["external_callee"]:
                    where += " in external calls"
            print(f"{row['case']} {row['job_ms']:.3f} ms, saved {row['saved_ms']:+.3f} ms, "
                  f"{row['baseline_instructions']:,} bytecodes, {row['samples']} samples, {where}")
    priorities = work_profile.priorities(records)
    print("\nCross-program priorities (baseline weights capped by job time, not savings)")
    for group in priorities["groups"][:args.limit]:
        print(f"{group['weight_ms']:9.3f} ms  {group['lane']}  {group['constraint']}  "
              f"{group['sources']} sources, largest {group['largest_share']:.0%}")
    if args.output:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(json.dumps(dict(version=1, cases=records, execution=execution, variants=groups,
                                               entry_checks=entries, mixed_checks=mixed,
                                               reference_checks=references,
                                               consumer_checks=checks, flow_checks=flow,
                                               session_comparisons=comparisons, parity_checks=parity,
                                               performance_flags=flags, priorities=priorities,
                                               opportunities=opportunities(records)), indent=2) + "\n",
                               encoding="utf8")
    return int(mismatch or any("error" in r for r in records.values()))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(*sys.argv[2:])
    else:
        raise SystemExit(main())
