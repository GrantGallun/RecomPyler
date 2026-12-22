"""Compare two portable builds on equivalent programs and trusted standalone scripts.

Run under stock CPython. Use only trusted releases and scripts. --corpus
indexes examples without execution unless --verify-panel is explicitly used.
"""
import argparse
import ast
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns

LAB = Path(__file__).resolve().parent


def programs(size, *, contexts=False):
    expr = "(i * 17 + 3) % 997"
    inline = f"{expr} for i in range(n)"
    named = f"def seq(n):\n    for i in range(n):\n        yield {expr}\n"
    forms = {
        "inline": ("", inline),
        "named": (named, "seq(n)"),
        "returned": (f"def seq(n):\n    return ({inline})\n", "seq(n)"),
        "delegated": (f"def seq(n):\n    yield from ({inline})\n", "seq(n)"),
        "forwarded": (named + "def relay(n):\n    yield from seq(n)\n", "relay(n)"),
        "mapped": (f"def transform(i):\n    return {expr}\n", "map(transform, range(n))"),
        "bound": (named, "stream"),
    }
    cases = {}
    for family, (helper, arg) in forms.items():
        header = f"{helper}def compute(n):\n"
        setup = "    stream = seq(n)\n" if family == "bound" else ""
        for consumer, value in {
            "sum": "sum({})", "distinct": "len(set({}))", "list": "sum(list({}))",
            "tuple": "sum(tuple({}))", "minimum": "min({})", "maximum": "max({})",
        }.items():
            cases[family + "." + consumer] = (
                f"{header}{setup}    return {value.format(arg)}\nprint(compute({size}))\n")
        for label, action in (("fold", "total += item"),
                              ("early", "if item > 25:\n            total = item\n            break")):
            cases[family + "." + label] = (
                f"{header}    total = 0\n{setup}    for item in ({arg}):\n"
                f"        {action}\n    return total\nprint(compute({size}))\n")
        if contexts:
            body = f"{header}{setup}    return sum({arg})\n"
            if not setup:
                cases["assigned." + family] = (
                    f"{helper}n = {size}\nanswer = sum({arg})\nprint(answer)\n")
            cases["main." + family] = body + f'if __name__ == "__main__":\n    print(compute({size}))\n'
            cases["setup." + family] = body + f"size = {size}\nprint(compute(size))\n"
            for factory in ("list", "tuple"):
                cases[f"sequence_{factory}.{family}"] = (
                    body.replace("range(n)", "n") + f"print(compute({factory}(range({size}))))\n")
    return cases


def features(source):
    """Index syntax and call spellings without importing the program."""
    result = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                result.add(node.func.id + "()")
            elif isinstance(node.func, ast.Attribute):
                result.add("." + node.func.attr + "()")
        elif isinstance(node, (ast.expr, ast.stmt, ast.operator, ast.cmpop)):
            result.add(type(node).__name__)
    return result


def panel_gaps(routes, examples):
    """Rank syntax overrepresented among fallbacks. Co-occurrence is not causation."""
    fallback = {name + ".py" for name, route in routes.items() if "reused" not in route}
    panel = {name + ".py" for name in routes}
    gaps = []
    for tag, paths in examples.items():
        present = panel.intersection(paths)
        hits = fallback & present
        if len(hits) > 1 and len(hits) * len(panel) > len(present) * len(fallback):
            gaps.append(dict(feature=tag, fallback=sorted(hits), resident_count=len(present - hits)))

    def rank(gap):
        count = len(gap["fallback"])
        # Weight reach by the fraction of examples that actually fell back.
        return (-count * count / (count + gap["resident_count"]), -count, gap["feature"])

    return sorted(gaps, key=rank)


def resident_history(routes):
    """Cold success may come from either planner. Require every later reuse."""
    return (len(routes) >= 3 and routes[:2] in (["child", "native"], ["native", "reused"])
            and all(route == "reused" for route in routes[2:]))


def summarize(rows):
    summary = {"gained": [], "lost": [], "reused": [], "remaining": []}
    costs = Counter()
    gained = {}
    for name, row in rows.items():
        for side in ("before", "after"):
            trials = row[side]
            row[side + "_resident"] = bool(trials) and all(resident_history(t["routes"]) for t in trials)
            row[side + "_cold_ms"] = median(t["ms"][0] for t in trials)
            row[side + "_warm_ms"] = median(median(t["ms"][2:]) for t in trials)
        family = name if name.startswith("external.") else name.partition(".")[0]
        if row["after_resident"]:
            summary["reused"].append(name)
        else:
            summary["remaining"].append(name)
            costs[family] += row["after_warm_ms"]
        if row["before_resident"] != row["after_resident"]:
            summary["gained" if row["after_resident"] else "lost"].append(name)
        if row["after_resident"] and not row["before_resident"]:
            gained.setdefault(family, []).append(row)
    summary["improvements"] = {}
    for family, cases in gained.items():
        medians = {key: median(r[key] for r in cases)
                   for key in ("before_cold_ms", "after_cold_ms", "before_warm_ms", "after_warm_ms")}
        wins = sum(r["after_warm_ms"] < r["before_warm_ms"] for r in cases)
        summary["improvements"][family] = dict(count=len(cases), **medians, warm_wins=wins)
    summary["remaining_ms"] = costs.most_common()
    return summary


def measure(exe, script, expected, env, steady):
    from recompyler.engine import NativeEngine
    routes, times = [], []
    start = perf_counter_ns()
    with NativeEngine(exe, env=env) as worker:
        for i in range(steady + 2):
            if i:
                start = perf_counter_ns()
            result = worker.run(script, [], timeout=60)
            times.append((perf_counter_ns() - start) / 1e6)
            if result.returncode or result.stdout != expected or result.stderr:
                raise RuntimeError(f"{script.name} request {i} failed on {exe}: {result!r}")
            routes.append(result.route)
    return dict(routes=routes, ms=times)


def diagnose(exe, scripts, env):
    # Inspect the same planner version as the candidate without installing it
    # into the stock process. Never execute the scripts during diagnosis.
    command = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from semantic_routes import diagnose
print(json.dumps({name: diagnose(Path(path).read_bytes(), None)["plan"]
                  for name, path in json.load(sys.stdin).items()}))
"""
    return json.loads(subprocess.check_output(
        [exe.parent / "runtime/python.exe", "-I", "-B", "-c", command, LAB],
        input=json.dumps({k: str(v) for k, v in scripts.items()}).encode(), env=env, timeout=90))


def fallback_sources(routes, proof, fixtures):
    """Select misses using measured baseline routes, keeping only verified bytes."""
    if routes.keys() != proof.keys():
        raise ValueError("baseline requires a complete verified panel")
    selected = {}
    for name, spec in proof.items():
        if "reused" in routes[name]:
            continue
        source = (fixtures / (name + ".py")).read_bytes()
        if sha256(source).hexdigest() != spec["source_sha256"]:
            raise ValueError(f"changed fixture {name}")
        selected[name] = source
    return selected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, help="static examples directory")
    parser.add_argument("--verify-panel", action="store_true",
                        help="run the pinned application audit and index correlated fallback features")
    parser.add_argument("--fallback-panel", action="store_true",
                        help="benchmark every pinned baseline miss (requires --verify-panel)")
    parser.add_argument("--extra", type=Path, action="append", default=[],
                        help="execute a trusted deterministic standalone script without arguments")
    parser.add_argument("--contexts", action="store_true", help="also vary entry points and sequence types")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--steady", type=int, default=3)
    parser.add_argument("--size", type=int, default=100003)
    args = parser.parse_args()
    if min(args.rounds, args.steady, args.size) < 1:
        parser.error("size, rounds and steady must be positive")
    sys.path[:0] = [str(LAB), str(LAB.parents[1] / "src")]
    from semantic_routes import options
    builds = {}
    for side, path in (("before", args.baseline), ("after", args.candidate)):
        exe, = (path.resolve(strict=True) / "final").glob("*/recompyler.exe")
        builds[side] = exe
    if args.fallback_panel and not args.verify_panel:
        parser.error("--fallback-panel requires --verify-panel")
    if args.verify_panel:
        if not args.corpus:
            parser.error("--verify-panel requires --corpus with the pinned fixtures")
        subprocess.run([sys.executable, "-I", "-B", LAB / "verify_native_release.py",
                        "--baseline", args.baseline, "--candidate", args.candidate,
                        "--fixtures", args.corpus], check=True)
    examples = {}
    if args.corpus:
        for file in sorted(args.corpus.resolve(strict=True).rglob("*.py")):
            try:
                tags = features(file.read_bytes())
            except (SyntaxError, ValueError):
                continue
            for tag in tags:
                examples.setdefault(tag, []).append(str(file.relative_to(args.corpus.resolve())))
    rows = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        scripts = {}
        for name, source in programs(args.size, contexts=args.contexts).items():
            script = root / (name + ".py")
            script.write_bytes(source.encode())
            scripts[name] = script
        if args.fallback_panel:
            proof = json.loads((LAB / "native-work-159.json").read_bytes())["cases"]
            routes = json.loads((args.baseline / "all_apps.json").read_bytes())
            panel = root / "panel"
            panel.mkdir()
            for key, data in fallback_sources(routes, proof, args.corpus).items():
                script = panel / (key + ".py")
                script.write_bytes(data)
                scripts["panel." + key] = script
        for path in args.extra:
            name = "external." + path.stem
            if name in scripts:
                parser.error(f"Duplicate script name {name}")
            scripts[name] = path.resolve(strict=True)
        plans = diagnose(builds["after"], scripts, options(root / "probe"))
        controls = {}
        for name, script in scripts.items():
            source = script.read_bytes()
            stock = subprocess.run([sys.executable, "-B", script], capture_output=True,
                                   env=options(root / "stock"), timeout=60, check=True)
            if stock.stderr or not stock.stdout:
                raise ValueError(f"{name} must have deterministic stdout and no stderr")
            family, _, consumer = name.partition(".")
            if family in ("main", "setup", "sequence_list", "sequence_tuple", "assigned"):
                consumer = "sum"
            if family == "panel" and sha256(stock.stdout).hexdigest() != proof[consumer]["stdout_sha256"]:
                raise ValueError(f"wrong output {name}")
            if family not in ("external", "panel") and controls.setdefault(consumer, stock.stdout) != stock.stdout:
                raise ValueError(f"{name} disagrees with its inline control")
            row = rows[name] = dict(before=[], after=[], features=sorted(features(source)),
                                    source_sha256=sha256(source).hexdigest(), plan=plans[name],
                                    stdout_sha256=sha256(stock.stdout).hexdigest())
            for trial in range(args.rounds):
                for side in (reversed(builds) if trial % 2 else builds):
                    with TemporaryDirectory(dir=root) as scratch:
                        row[side].append(measure(builds[side], script, stock.stdout,
                                                 options(Path(scratch)), args.steady))
    summary = summarize(rows)
    if args.verify_panel:
        routes = json.loads((args.candidate / "all_apps.json").read_text(encoding="utf-8"))
        summary["panel_fallbacks"] = sorted(k for k, v in routes.items() if "reused" not in v)
        summary["panel_features"] = panel_gaps(routes, examples)
        if args.fallback_panel:
            summary["remaining_apps_ms"] = sorted(
                [(k.removeprefix("panel."), rows[k]["after_warm_ms"])
                 for k in summary["remaining"] if k.startswith("panel.")],
                key=lambda app: app[1], reverse=True)
            print("Remaining apps by repeat cost", summary["remaining_apps_ms"])
    report = dict(summary=summary, builds=builds, python=sys.version, settings=vars(args),
                  rows=rows, examples=examples)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    print(f'{len(summary["reused"])} of {len(rows)} reused, {len(summary["gained"])} gained, '
          f'{len(summary["lost"])} lost')
    for label in ("gained", "lost", "remaining", "remaining_ms"):
        print(label, summary[label])
    for family, data in summary["improvements"].items():
        print(f'{family} ({data["count"]}) cold {data["before_cold_ms"]:.3f} -> {data["after_cold_ms"]:.3f} ms, '
              f'warm {data["before_warm_ms"]:.3f} -> {data["after_warm_ms"]:.3f} ms, '
              f'{data["warm_wins"]} warm wins')
    for gap in summary.get("panel_features", [])[:10]:
        print(gap["feature"], gap["fallback"], "residents", gap["resident_count"])
    return int(bool(summary["lost"]))


if __name__ == "__main__":
    raise SystemExit(main())
