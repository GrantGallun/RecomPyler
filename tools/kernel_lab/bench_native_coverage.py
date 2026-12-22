"""Estimate the baseline time inside native session call boundaries.

Run with PYTHON_JIT=0 on the fork. No timing hooks run in the native pass.
Charge descendants to their outermost native entry, including inlined and
recursive calls. This measures scope, not time executing machine instructions.
Partial hits use mean call cost. Region hits receive no whole-function credit.
"""
import argparse
from collections import Counter
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
from time import perf_counter_ns
from types import CodeType

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench_suite import WORKLOADS


def functions(root):
    for code in root.co_consts:
        if type(code) is CodeType:
            yield code
            yield from functions(code)


def baseline(root, hits):
    """Partition baseline time without double counting nested calls."""
    mon = sys.monitoring
    tool = 4
    elapsed, calls, stack = Counter(), Counter(), []
    nested = Counter()

    def enter(code, offset):
        now = perf_counter_ns()
        key = id(code)
        if stack:
            _, parent, resume = stack[-1]
            elapsed[parent] += now - resume
            if hits[parent]:
                # The adapter counts outer entries. A self-call inside the
                # stencil does not go through a second native admission.
                if key != parent and hits[key]:
                    nested[key] += 1
                key = parent
            else:
                calls[key] += 1
        else:
            calls[key] += 1
        stack.append((code, key, perf_counter_ns()))

    def leave(code, offset, value):
        now = perf_counter_ns()
        current, key, resume = stack.pop()
        if current is not code:
            raise RuntimeError("unbalanced profiling events")
        elapsed[key] += now - resume
        if stack:
            stack[-1] = stack[-1][0], stack[-1][1], perf_counter_ns()

    mon.use_tool_id(tool, "baseline function times")
    try:
        mon.register_callback(tool, mon.events.PY_START, enter)
        mon.register_callback(tool, mon.events.PY_RETURN, leave)
        for code in functions(root):
            if code.co_flags & 0x3a0:
                raise ValueError("coverage requires synchronous, non-generator fixtures")
            if code.co_flags & 1:
                mon.set_local_events(tool, code, mon.events.PY_START | mon.events.PY_RETURN)
        with redirect_stdout(StringIO()) as output:
            exec(root, {"__name__": "__main__"})
        if stack:
            raise RuntimeError("unbalanced profiling events")
        return output.getvalue(), elapsed, calls, nested
    finally:
        mon.clear_tool_id(tool)
        mon.free_tool_id(tool)


def _active_entries(session):
    # The current auditor also runs inside the previous release when
    # comparing launchers. Older sessions tracked every binding as a trial.
    if hasattr(session, "active_entries"):
        yield from session.active_entries()
    else:
        for (key, _, _), profile in session.profiles.items():
            handle = session.trials.get(profile)
            if handle is not None:
                yield key, handle.owner, profile in session.region_trials


def native_counts(root, execute, arguments=(), *, fused=None, scans=None, views=None, projections=None, shared=None,
                  bound=None, steps=None, discovery=None, yields=None, resumes=None, view_work=None):
    """Run without profiling. Read live handles before the job closes."""
    from recompyler._session_native import start_session

    session = start_session(root)
    hits, regions = Counter(), Counter()
    try:
        if session:
            session.begin(arguments)
        try:
            execute()
            if discovery is not None:
                discovery.update(active=session is not None,
                                 inventory=set(session.codes) if session else set(),
                                 attempted=set(session.attempted) if session else set())
            if session:
                for key, owner, regional in _active_entries(session):
                    if regional:
                        whole = getattr(owner, "whole_hits", 0)
                        regions[key] += owner.hits - whole
                        if whole:
                            hits[key] += whole
                    else:
                        hits[key] += owner.hits
                    if yields is not None:
                        yields[key] += getattr(owner, "native_yields", 0)
                    if resumes is not None:
                        resumes[key] += getattr(owner, "native_resumes", 0)
                    if bound is not None:
                        bound[key] += getattr(owner, "bound_views", 0)
                    if view_work is not None:
                        for field, totals in view_work.items():
                            totals[key] += getattr(owner, field, 0)
                    if steps is not None:
                        steps[key] += getattr(owner, "stream_steps", 0)
                    if shared is not None:
                        shared[key] += getattr(owner, "shared_views", 0)
                    if views is not None:
                        views[key] += getattr(owner, "slice_views", 0)
                    if projections is not None:
                        projections[key] += getattr(owner, "projections", 0)
                    if scans is not None:
                        scans[key] += getattr(owner, "scan_steps", 0)
                    if fused is not None:
                        info = getattr(owner, "fused_generator", None)
                        sites = (info,) if info is not None else getattr(owner, "fused_generators", ())
                        for index, entries in sites:
                            child = session.codes[key].co_consts[index]
                            fused[id(child)] += entries
        finally:
            if session:
                session.end()
        tried = {k[0] for k in session.profiles} if session else set()
        if getattr(session, "direct", None) is not None:
            tried.add(id(session.direct))
        return hits, regions, tried
    finally:
        if session:
            session.close()


def native(root):
    with redirect_stdout(StringIO()) as output:
        hits, regions, _ = native_counts(root, lambda: exec(root, {"__name__": "__main__"}))
    return output.getvalue(), hits, regions


def measure(name, source):
    root = compile(source + "\nprint(run())\n", name + ".py", "exec")
    actual, hits, regions = native(root)
    expected, elapsed, calls, nested = baseline(root, hits)
    if expected != actual:
        raise RuntimeError((name, expected, actual))
    details = []
    for code in functions(root):
        key = id(code)
        if calls[key]:
            # A shared helper might also have been called from a native
            # parent. Only count hits identifiable outside those scopes.
            credited = min(calls[key], max(0, hits[key] - nested[key]))
            share = credited / calls[key]
            details.append((elapsed[key] * (1 - share), code.co_qualname,
                            elapsed[key], calls[key], credited, regions[key]))
    return sorted(details, reverse=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", nargs="+", choices=WORKLOADS, default=list(WORKLOADS))
    parser.add_argument("--details", action="store_true")
    args = parser.parse_args()
    from _recompyler_adapter import adapter
    if not hasattr(adapter, "install_stencil") or sys._jit.is_enabled():
        parser.error("use the native fork with PYTHON_JIT=0")
    for name in args.cases:
        rows = measure(name, WORKLOADS[name])
        total = sum(row[2] for row in rows)
        remaining = sum(row[0] for row in rows)
        largest = f"{rows[0][1]} {rows[0][0]/total:.1%}" if rows[0][0]/total >= .0005 else "<0.05%"
        print(f"{name:20} entry_scope={1 - remaining/total:6.1%} "
              f"region_hits={sum(r[5] for r in rows):5} largest_gap={largest}")
        if args.details:
            for _, fn, elapsed, calls, hits, regions in rows:
                print(f"  {fn:30} {elapsed/total:6.1%} baseline   "
                      f"{hits}/{calls} credited entries   {regions} region hits")


if __name__ == "__main__":
    main()
