"""Compare ordinary or --native launches on two audited Windows releases.

Each row covers matched stock, bundled, baseline and candidate invocations.
Classification comes from the worker audit, independent of process timing.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import geometric_mean, median
import sys
from tempfile import TemporaryDirectory

from compare_native_latency import selection
from profile_native_process import ProcessTree, observe
from verify_native_release import environment


def measure(tree, commands, target, source, spec, index, rep):
    script = target / "main.py"
    script.write_bytes(source)
    work = target / "work"
    work.mkdir()
    order = list(commands)
    # Reverse each adjacent pair of rounds. Rotate the starting lane across inputs.
    shift = (index + rep // 2) % len(order)
    order = order[shift:] + order[:shift]
    if (index + rep) % 2:
        order.reverse()
    samples = {}
    for lane in order:
        env = environment(target / lane)
        for phase in (("", "_repeat") if lane in ("baseline", "candidate") else ("",)):
            key = lane + phase
            sample = observe(tree, [*commands[lane], script], env, work)
            if (sample["stdout"] != spec["stdout_sha256"] or sample["stderr"] != sha256(b"").hexdigest()
                    or sample["files"] or script.read_bytes() != source):
                raise RuntimeError(f"{key} changed output or files: {sample}")
            samples[key] = {field: sample[field] for field in ("process_ms", "tail_ms")}
    return samples


def summarize(records):
    groups = {}
    for group in ("shared", "added", "lost", "fallback", "all"):
        results = [v["samples"] for v in records.values() if group == "all" or v["group"] == group]
        if not results:
            continue
        summary = groups[group] = {"programs": len(results)}
        for phase in ("", "_repeat"):
            lane = "candidate" + phase
            def times(key):
                return [median(row[key]["process_ms"] for row in rows) for rows in results]
            actual = times(lane)
            stats = summary[lane] = {"sum_medians_ms": sum(actual)}
            for key in ("stock", "bundled", "baseline" + phase):
                ratios = [a / b for a, b in zip(times(key), actual)]
                stats[key] = {"speedup": geometric_mean(ratios), "wins": sum(x > 1 for x in ratios)}
            for key in (lane, "baseline" + phase):
                stats[key + "_tail_ms"] = sum(row[key]["tail_ms"] for rows in results for row in rows)
    return groups


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--candidate", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--native", action="store_true")
    p.add_argument("--rounds", type=int, default=2)
    p.add_argument("--group", choices=("all", "added", "shared", "fallback"), default="all")
    args = p.parse_args()
    if args.rounds < 1 or args.output.exists() or sys.platform != "win32":
        p.error("require Windows, positive rounds and a fresh output path")
    roots = [r.resolve(strict=True) for r in (args.baseline, args.candidate)]
    selected = selection(roots, group_filter="all")
    flags = ["run", "--native"] if args.native else []
    commands = {"stock": [sys.executable]}
    for key, root in zip(("baseline", "candidate"), roots):
        launcher, = (root / "final").glob("*/recompyler.exe")
        commands[key] = [launcher, *flags]
    commands["bundled"] = [commands["candidate"][0].parent / "runtime/python.exe"]
    records = {}
    tree = ProcessTree()
    for name, (source, spec, routes, group) in selected.items():
        if args.group not in ("all", group):
            continue
        rows = []
        for rep in range(args.rounds):
            with TemporaryDirectory(dir=roots[1]) as folder:
                try:
                    rows.append(measure(tree, commands, Path(folder), source, spec, len(records), rep))
                except Exception as exc:
                    raise RuntimeError(f"{name} round {rep+1}") from exc
        records[name] = dict(group=group, routes=routes, source_sha256=spec["source_sha256"], samples=rows)
        print(len(records), name, group, flush=True)
    if not records:
        p.error("no matching programs")
    groups = summarize(records)
    with args.output.open("x", encoding="utf8") as stream:
        json.dump(dict(commands=commands, groups=groups, records=records), stream, default=str, indent=2)
    print(json.dumps(groups))


if __name__ == "__main__":
    main()
