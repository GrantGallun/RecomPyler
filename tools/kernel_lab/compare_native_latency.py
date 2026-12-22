"""Alternate steady requests to two audited releases. Report baseline / candidate latency."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from statistics import geometric_mean, median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[1]
sys.path.insert(0, str(LAB))
from verify_native_release import check_output, environment, read, resident


def selection(roots, *, group_filter="resident"):
    proof = read(LAB / "native-work-159.json")["cases"]
    snapshots = [read(root / "all_apps.json") for root in roots]
    if len(proof) != 159 or any(data.keys() != proof.keys() for data in snapshots):
        raise ValueError("Expected both audited snapshots to cover all 159 applications")
    before, after = map(resident, snapshots)
    selected = {}
    for name, spec in proof.items():
        source = (ROOT / ".cache/parity-1215/fixtures" / (name + ".py")).read_bytes()
        if sha256(source).hexdigest() != spec["source_sha256"]:
            raise ValueError(f"Changed fixture {name}")
        if name in before:
            group = "shared" if name in after else "lost"
        else:
            group = "added" if name in after else "fallback"
        cohort = "fallback" if group == "fallback" else "resident"
        if group_filter in ("all", cohort):
            selected[name] = (source, spec, [snapshot[name] for snapshot in snapshots], group)
    return selected


def compare(exes, selected, pairs, repetitions, reverse):
    from recompyler.engine import NativeEngine

    records = {name: dict(group=group, routes=routes, samples_ns=[])
               for name, (_, _, routes, group) in selected.items()}
    for rep in range(repetitions):
        flip = reverse ^ (rep % 2)
        names = list(selected)
        if flip:
            names.reverse()
        with TemporaryDirectory(dir=ROOT / ".cache") as tmp, ExitStack() as stack:
            scratch = Path(tmp)
            engines = [stack.enter_context(NativeEngine(exe, env=environment(scratch / str(index))))
                       for index, exe in enumerate(exes)]
            for name in names:
                source, spec, routes, _ = selected[name]
                path = scratch / (name + ".py")
                path.write_bytes(source)
                for index, engine in enumerate(engines):
                    for route in routes[index]:
                        result = engine.run(path, cwd=ROOT, timeout=45)
                        validate(name, index, result, route, spec)
                batch = []
                for pair in range(pairs):
                    elapsed = [0, 0]
                    for index in ((1, 0) if (pair + flip) % 2 else (0, 1)):
                        start = perf_counter_ns()
                        result = engines[index].run(path, cwd=ROOT)
                        elapsed[index] = perf_counter_ns() - start
                        validate(name, index, result, routes[index][-1], spec)
                    batch.append(elapsed)
                records[name]["samples_ns"].append(batch)
        print(f"Completed pass {rep + 1}/{repetitions}", flush=True)
    return records


def validate(name, index, result, route, spec):
    check_output(name, f"worker {index}", result, spec)
    if result.route != route:
        raise RuntimeError(f"{name} worker {index} expected {route}, got {result.route}")


def summarize(records):
    for row in records.values():
        pairs = [pair for batch in row["samples_ns"] for pair in batch]
        a, b = map(median, zip(*pairs))
        row.update(median_ns=[a, b], speedup=a / b, wins=sum(x > y for x, y in pairs))
    groups = {}
    for group in ("shared", "added", "lost", "fallback", "all"):
        rows = [row for row in records.values() if group == "all" or row["group"] == group]
        if not rows:
            continue
        speedups = [row["speedup"] for row in rows]
        groups[group] = dict(apps=len(rows), geometric_mean=geometric_mean(speedups),
                             median=median(speedups), app_wins=sum(s > 1 for s in speedups),
                             pair_wins=sum(row["wins"] for row in rows),
                             pairs=sum(len(batch) for row in rows for batch in row["samples_ns"]))
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--group", choices=("resident", "fallback", "all"), default="resident",
                        help="Measure applications resident in either release, in neither, or the complete panel")
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--repeat", type=int, default=1, help="Passes with fresh workers and caches")
    parser.add_argument("--reverse", action="store_true", help="Start in reversed application and pair order")
    parser.add_argument("--dry-run", action="store_true", help="Verify selection without starting workers")
    args = parser.parse_args()
    if args.pairs < 4 or args.pairs % 2 or args.repeat < 1:
        parser.error("Use an even number of pairs >= 4 and a positive repeat count")
    if not args.dry_run and not args.output:
        parser.error("Specify --output for a timing run")
    roots = [root.resolve(strict=True) for root in (args.baseline, args.candidate)]
    exes = []
    for root in roots:
        exe, = (root / "final").glob("*/recompyler.exe")
        exes.append(exe)
    selected = selection(roots, group_filter=args.group)
    print("Verified 159 fixtures.", len(selected), "selected,", 159 - len(selected), "excluded")
    if args.dry_run:
        return
    # Use one client and identical call arguments for both worker processes.
    sys.path.insert(0, str(exes[0].parent / "runtime/Lib/site-packages"))
    records = compare(exes, selected, args.pairs, args.repeat, args.reverse)
    summary = summarize(records)
    report = dict(launchers=list(map(str, exes)), pairs=args.pairs, repeat=args.repeat,
                  reverse=args.reverse, group=args.group, summary=summary, cases=records)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    for group, s in summary.items():
        print(f"{group} geomean {s['geometric_mean']:.4f}x median {s['median']:.4f}x "
              f"candidate wins {s['app_wins']}/{s['apps']} apps, {s['pair_wins']}/{s['pairs']} pairs")


if __name__ == "__main__":
    main()
