"""Separate diagnostic passes for trusted, single-threaded audit inputs."""
from collections import Counter
from statistics import median
import subprocess
import sys
from tempfile import TemporaryFile
from time import monotonic, sleep


def bytecodes(codes, execute):
    """Count actual CPython INSTRUCTION events, including nested code and loops.

    Do not attach this monitor to native execution. Monitoring changes which
    entries the runtime can use. Aggregate by offset before decoding opcodes.
    """
    import dis

    mon = sys.monitoring
    tool = 4
    bins = {id(code): [0] * (len(code.co_code) // 2) for code in codes.objects}

    returns = {}

    def returned(code, offset, value):
        # Count logical result volume, including aliases. Never call a
        # user-defined __len__ or assume an observed result was allocated.
        kind = type(value)
        if (kind is not list and kind is not tuple and kind is not dict and
                kind is not set and kind is not frozenset and kind is not bytes and
                kind is not bytearray and kind is not str):
            return
        caller = sys._getframe(1).f_back
        site = "outside script"
        if caller is not None and id(caller.f_code) in codes:
            site = f"{codes[id(caller.f_code)]}:{caller.f_lineno}"
        key = id(code), site, kind.__name__
        volume = returns.setdefault(key, [0, 0])
        volume[0] += 1
        volume[1] += len(value)

    def count(code, offset):
        bins[id(code)][offset // 2] += 1

    mon.use_tool_id(tool, "bytecode work")
    try:
        mon.register_callback(tool, mon.events.INSTRUCTION, count)
        mon.register_callback(tool, mon.events.PY_RETURN, returned)
        for code in codes.objects:
            mon.set_local_events(tool, code, mon.events.INSTRUCTION | mon.events.PY_RETURN)
        execute()
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)
    rows = {}
    for code in codes.objects:
        counts = bins[id(code)]
        if not any(counts):
            continue
        by_op, by_line = Counter(), Counter()
        raw = code.co_code
        for i, hits in enumerate(counts):
            if hits:
                by_op[dis.opname[raw[2*i]]] += hits
        for start, end, line in code.co_lines():
            hits = sum(counts[start//2:end//2])
            if hits:
                by_line[str(line)] += hits
        rows[codes[id(code)]] = dict(events=sum(counts), opcodes=dict(by_op.most_common()),
                                     lines=dict(by_line.most_common()))
    for (key, caller, kind), (calls, elements) in returns.items():
        if codes[key] in rows:
            rows[codes[key]].setdefault("returns", []).append(
                dict(caller=caller, kind=kind, calls=calls, elements=elements))
    return rows


def sample_worker(command, filename, env, timeout, expected):
    """Read stacks of our own native worker without installing tracing hooks."""
    try:
        from _remote_debugging import RemoteUnwinder
    except ImportError as exc:
        raise RuntimeError("stack sampling needs the CPython remote unwinder") from exc

    samples = Counter()
    errors = 0
    deadline = monotonic() + timeout
    unwinder = None
    # Files avoid pipe backpressure while the parent samples.
    with TemporaryFile() as out, TemporaryFile() as err:
        with subprocess.Popen(command, stdout=out, stderr=err, env=env) as child:
            try:
                while child.poll() is None:
                    if monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(command, timeout)
                    # Windows can round a sub-millisecond sleep to a full
                    # scheduler tick. Yield between stack reads instead.
                    sleep(0 if unwinder else 0.001)
                    try:
                        if unwinder is None:
                            unwinder = RemoteUnwinder(child.pid)
                        threads = unwinder.get_stack_trace()
                    except (RuntimeError, OSError, UnicodeError):
                        # Startup, torn stacks and shutdown can fail to unwind.
                        errors += 1
                        continue
                    for thread in threads:
                        frames = thread.frame_info
                        for depth, frame in enumerate(frames):
                            if frame.filename == filename:
                                samples[frame.funcname, frame.lineno, depth != 0] += 1
                                break
            finally:
                if child.poll() is None:
                    child.kill()
        out.seek(0)
        err.seek(0)
        if child.returncode:
            raise RuntimeError(err.read().decode(errors="replace")[-1000:])
        if out.read() != expected:
            raise ValueError("sampled native output differs")
    if unwinder is None:
        raise RuntimeError("could not attach the Python 3.14 stack sampler")
    return dict(samples=sum(samples.values()), failed_reads=errors,
                locations=[dict(function=name, line=line, external_callee=external, samples=n)
                           for (name, line, external), n in samples.most_common()])


def summarize(build, counts, sampled):
    """Rank measured job costs independently from the baseline entry model."""
    job, plain = median(build["job"]), median(build["plain_job"])
    by_frame = Counter()
    for row in sampled["locations"]:
        by_frame[row["function"], row["external_callee"]] += row["samples"]
    # Sampled names can collide across code objects. Keep these rows
    # separate from exact code identities and never invent line-level timings.
    return dict(job_ms=job, plain_ms=plain, saved_ms=plain-job,
                compile_ms=median(build["compile_ms"]),
                process_overhead_ms=median(p-j for p, j in zip(build["process"], build["job"], strict=True)),
                baseline_instructions=sum(item["events"] for item in counts.values()),
                returned_elements=sum(v["elements"] for item in counts.values()
                                      for v in item.get("returns", ())),
                bytecodes=counts, native=sampled,
                frames=[dict(function=name, external_callee=external, samples=n,
                             share=n/sampled["samples"], job_weight_ms=job*n/sampled["samples"])
                        for (name, external), n in by_frame.most_common()])


def ranked_work(records):
    rows = []
    for case, result in records.items():
        profile = result.get("work_profile")
        if profile:
            rows.append(dict(case=case, **{key: value for key, value in profile.items()
                                           if key not in ("bytecodes", "native", "frames")},
                             samples=profile["native"]["samples"],
                             hottest=profile["frames"][0] if profile["frames"] else None))
    return sorted(rows, key=lambda row: -row["job_ms"])


def priorities(records):
    """Rank investigation costs, never inferred speedups.

    Each distinct source contributes at most one current job. Scale down
    exclusive baseline weights when they exceed execution time, but never
    scale up to fill unused time. Include module work in the cap. Keep
    measured program times even when all functions have native entries.
    """
    seen, duplicates, errors = set(), [], []
    programs, sites, groups = [], [], {}
    for case, record in records.items():
        if "error" in record:
            errors.append(case)
            continue
        digest = record.get("source_sha256")
        if digest and digest in seen:
            duplicates.append(case)
            continue
        seen.add(digest)
        build = record["builds"][-1]
        jobs, setup = build["job"], build.get("compile_ms")
        run = median(jobs)
        if setup:
            run = median(max(0., j - c) for j, c in zip(jobs, setup, strict=True))
        outside = median(p - j for p, j in zip(build["process"], jobs, strict=True))
        programs.append(dict(case=case, execution_ms=run, outside_ms=outside,
                             setup_ms=median(setup) if setup else None))
        rows = build["rows"]
        total = sum(r["remaining_ms"] + r.get("under_caller_ms", 0.) for r in rows)
        scale = run / total if total > run else 1.
        for row in rows:
            if row["name"].endswith("#0"):
                continue
            reason = row["reason"]
            if reason == "not probed":
                reason = row.get("entry", reason)
            if row.get("replay"):
                # Alternative compilation attempts describe one cost.
                site = row["replay"][0]
                reason = " / ".join(x for x in (reason, site["stage"], site.get("opcode")) if x)
            for lane, field in (("exposed", "remaining_ms"),
                                ("under native caller", "under_caller_ms")):
                weight = row.get(field, 0.) * scale
                if weight <= 0:
                    continue
                constraint = reason if lane == "exposed" else "verify call boundary"
                sites.append(dict(case=case, name=row["name"], calls=row.get("observed_calls", row["calls"]),
                                  shapes=row.get("shapes", []), lane=lane,
                                  constraint=constraint, weight_ms=weight))
                groups.setdefault((lane, constraint), Counter())[case] += weight
    ranked = []
    for (lane, constraint), by_case in groups.items():
        largest, cost = by_case.most_common(1)[0]
        ranked.append(dict(lane=lane, constraint=constraint, sources=len(by_case),
                           weight_ms=by_case.total(), largest_case=largest,
                           largest_share=cost / by_case.total()))
    return dict(programs=sorted(programs, key=lambda r: -r["execution_ms"]),
                sites=sorted(sites, key=lambda r: -r["weight_ms"]),
                groups=sorted(ranked, key=lambda r: -r["weight_ms"]),
                duplicates=duplicates, errors=errors)
