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
    from .reference_coverage import reference_cases, library_cases
    from .mixed_coverage import mixed_cases, mixed_checks, completion_checks
    from .entry_coverage import entry_cases, entry_checks, probe_stencils
    from .view_flow import matrix, check_flow
    from .bench_native_coverage import functions, native_counts
else:
    from reference_coverage import reference_cases, library_cases
    from mixed_coverage import mixed_cases, mixed_checks, completion_checks
    from entry_coverage import entry_cases, entry_checks, probe_stencils
    from view_flow import matrix, check_flow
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

    if mode == "profile":
        data = profile(codes, execute)
    elif mode == "admission":
        data = probe_stencils(codes, execute)
    elif mode == "diagnose":
        data = diagnose(root, codes, execute, arguments)
    elif mode == "native":
        fused, scans = Counter(), Counter()
        bound, steps = Counter(), Counter()
        views, projections, shared = Counter(), Counter(), Counter()
        discovery = {}
        hits, regions, tried = native_counts(root, execute, arguments, discovery=discovery,
                                            fused=fused, scans=scans,
                                            views=views, projections=projections, shared=shared, bound=bound, steps=steps)
        data = {codes[k]: dict(hits=hits[k], regions=regions[k], fused=fused[k], scan_steps=scans[k],
                               slice_views=views[k], projections=projections[k], shared_views=shared[k],
                               bound_views=bound[k], stream_steps=steps[k],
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
        for field in ("slice_views", "projections", "shared_views", "bound_views", "stream_steps"):
            row[field] = counter.get(field, 0) if counter else 0
        row["scan_steps"] = counter.get("scan_steps", 0) if counter else 0
        row["fused"] = counter.get("fused", 0) if counter else 0
        # Native generator reductions consume one start and a resume per
        # yielded item. Charge only the unfused remainder to the queue.
        # Preserve gap_ms as the independent whole-function measure.
        if row["fused"] > row["calls"]:
            raise ValueError(f"more fused entries than baseline entries for {name}")
        row["remaining_ms"] = row["gap_ms"] * ((row["calls"] - row["fused"]) / row["calls"])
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
            reason = "region only"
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
                           coverage=max(0., 1 - gap / elapsed) if elapsed else 0, gap_ms=gap))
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
            regions = re.findall(rb"^\[recompyler\] job=1 .*region_hits=(\d+)", proc.stderr, re.M)
            if (int(regions[0]) if regions else 0) != sum(r["regions"] for r in build["rows"]):
                raise ValueError("native region counts changed across launches")
            build["process"].append(ms)
            build["job"].append(float(stats[0]))
    return dict(source_sha256=sha256(script.read_bytes()).hexdigest(),
                stdout_sha256=sha256(reference).hexdigest(), baseline_ms=elapsed,
                stock_process=stock, builds=builds)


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
    # These controls must retain ordinary Python semantics. One window
    # escapes into a list, one needs Python's floating point summation.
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
    for case, _ in consumer_variants():
        if case not in records or "error" in records[case]:
            continue
        rows = records[case]["builds"][-1]["rows"]
        iterations = 96 * 1400 if case in ("row_sum", "constant_slice") else 768 * 180
        # The first iteration reaches the backedge through Python.
        steps = 0 if case in ("escaping_windows", "float_windows") else iterations - 1
        pairs = steps if case in ("window_span", "sum_length", "constant_slice") else 0
        expected = dict(slice_views=steps + pairs, shared_views=pairs)
        actual = {k: sum(row.get(k, 0) for row in rows) for k in expected}
        checks[case] = dict(expected=expected, actual=actual, passed=actual == expected)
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
                             "shared_views", "scan_steps", "projections")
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
            op = f"  {site['opcode']} on script line {site['script_line']}" if site.get("opcode") else ""
            callee = f" in {site['callee']}" if "callee" in site else ""
            print(f"           replay {site['stage']}{where}{op}{callee}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--previous", type=Path)
    parser.add_argument("--suite", action="append", default=[],
                        choices=["standard", "planner", "numeric", "external", "changing", "indexed", "gather", "variants", "scan", "views", "consumers", "slice_examples", "flow", "field", "entry", "mixed", "references", "ref_external"])
    parser.add_argument("--case", action="append", default=[],
                        help="restrict suites to this case name, repeat for multiple cases")
    parser.add_argument("--corpus", type=Path, default=Path(__file__).resolve().parents[4]
                        / "recompyler-coverage/corpus/pyperformance-1.14.0/benchmarks")
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--explain", action="store_true",
                        help="replay compiler declines and try missed functions without requiring a loop")
    parser.add_argument("--fail-regressions", action="store_true",
                        help="return failure on repeatable process slowdowns of at least five percent")
    parser.add_argument("--check-references", action="store_true",
                        help="require the expected hits on object and reference operations")
    parser.add_argument("--check-mixed", action="store_true",
                        help="check mixed numeric layouts and integer fallback")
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
    if args.samples < 1 or args.timeout <= 0 or args.limit < 1:
        parser.error("samples, timeout and limit must be positive")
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
    flags = performance_flags(records)
    if args.fail_regressions and any(f["reason"] == "possible regression" for f in flags):
        mismatch = True
    for flag in flags:
        print(f"Review {flag['case']}  {flag['reason']}  {flag['process_delta_ms']:+.2f} ms")
    if args.output:
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(json.dumps(dict(version=1, cases=records, variants=groups, entry_checks=entries, mixed_checks=mixed,
                                               reference_checks=references,
                                               consumer_checks=checks, flow_checks=flow,
                                               performance_flags=flags, opportunities=opportunities(records)), indent=2) + "\n",
                               encoding="utf8")
    return int(mismatch or any("error" in r for r in records.values()))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        worker(*sys.argv[2:])
    else:
        raise SystemExit(main())
