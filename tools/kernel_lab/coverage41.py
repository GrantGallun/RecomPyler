"""Check executed CPython 3.14 sites and compare portable worker routes."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from textwrap import dedent, indent

LAB = Path(__file__).resolve().parent
CASES = json.loads((LAB / "coverage41.json").read_bytes())


def verified(root, case):
    spec = CASES[case]
    refs, fragments = [], {}
    for i, part in enumerate(spec["parts"]):
        data = (root / part["path"]).read_bytes().replace(b"\r\n", b"\n")
        if sha256(data).hexdigest() != part["sha256"]:
            raise ValueError(f"CPython library changed for {case}")
        start, end = part["start"], part["end"]
        parts = data.decode("utf8").splitlines(keepends=True)
        fragments[f"@{i}"] = dedent("".join(parts[start - 1:end])).rstrip()
        refs.append(f"https://github.com/python/cpython/blob/v3.14.4/Lib/{part['path']}#L{start}-L{end}")
    lines = []
    for line in spec["driver"].splitlines():
        if line.strip().startswith("@"):
            lines.append(indent(fragments.pop(line.strip()), line[:len(line) - len(line.lstrip())]))
        else:
            lines.append(line)
    if fragments:
        raise ValueError(f"Unused source in {case}")
    return ("\n".join(lines) + "\n").encode(), refs


def inspect_release(folder, lib, cases):
    """Read the packaged planner separately from measured workers."""
    package, = folder.resolve(strict=True).glob("final/*/runtime/Lib/site-packages")
    sys.path.insert(0, str(package))
    import _native_run as planner
    from recompyler import _stencil_compile as st

    rows = {}
    for case in cases:
        data, _ = verified(lib, case)
        visited = set()
        st._direct_site = visited.add
        tree = planner._parse(data)
        if planner._PlanFacts(tree).library == "__future__":
            # The actual worker must independently validate its provider.
            recipe = planner._direct_frames(tree, closed=True)
        else:
            recipe = planner._plan_tree(tree)
        missing = set(CASES[case]["executed"]) - visited
        if not recipe or missing:
            raise RuntimeError(f"{case} did not lower {sorted(missing)}")
        slots, _, _, instructions = struct.unpack_from("<4I", recipe)
        rows[case] = dict(dispatch=sorted(visited), slots=slots, instructions=instructions,
                          sha256=sha256(recipe).hexdigest(), source=sha256(data).hexdigest())
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lib", type=Path, default=Path(sys.base_prefix) / "Lib")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--steady", type=int, default=3)
    parser.add_argument("--case", dest="cases", choices=CASES, action="append")
    args = parser.parse_args()
    if sys.version_info[:3] != (3, 14, 4) or min(args.rounds, args.steady) < 1:
        parser.error("use stock CPython 3.14.4 and positive rounds and steady counts")
    sys.path[:0] = [str(LAB), str(LAB.parents[1] / "src")]
    from native_coverage_loop import measure, summarize
    from semantic_routes import options
    builds = {}
    for side, folder in (("before", args.baseline), ("after", args.candidate)):
        exe, = (folder.resolve(strict=True) / "final").glob("*/recompyler.exe")
        builds[side] = exe
    if builds["before"] == builds["after"]:
        parser.error("choose distinct releases")
    audit = json.loads(subprocess.check_output(
        [sys.executable, "-I", "-B", __file__, "--inspect", args.candidate, args.lib, *(args.cases or CASES)],
        timeout=60))
    rows = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for case in args.cases or CASES:
            data, source = verified(args.lib, case)
            ops = CASES[case]["executed"]
            script = root / (case + ".py")
            script.write_bytes(data)
            sites = root / "sites.json"
            env = options(root / "stock")
            stock = subprocess.run([sys.executable, "-I", "-B", script], capture_output=True,
                                   timeout=60, env=env, check=True)
            probe = subprocess.run([sys.executable, "-I", "-B", LAB / "native_opcode_panel.py",
                                    "--profile", script, sites], capture_output=True, env=env,
                                   timeout=60, check=True)
            executed, _ = json.loads(sites.read_bytes())
            if not stock.stdout or stock.stderr or probe.stderr or probe.stdout != stock.stdout:
                raise ValueError(f"Unstable output for {case}")
            witnesses = CASES[case]["witnesses"]
            if {op for group in witnesses.values() for op in group} != set(ops):
                raise ValueError(f"Incomplete target manifest for {case}")
            for scope, expected in witnesses.items():
                if not set(expected) <= executed.get(scope, {}).keys():
                    raise ValueError(f"Missing executed instructions in {case} {scope}")
            result = rows[case] = dict(before=[], after=[], reference=source, executed=executed,
                                       source_sha256=sha256(script.read_bytes()).hexdigest(),
                                       stdout_sha256=sha256(stock.stdout).hexdigest())
            if audit[case]["source"] != result["source_sha256"]:
                raise ValueError(f"Source changed during inspection of {case}")
            result["recipe"] = audit[case]
            result["targets"] = ops
            for trial in range(args.rounds):
                for side in (reversed(builds) if trial % 2 else builds):
                    with TemporaryDirectory(dir=root) as scratch:
                        result[side].append(measure(builds[side], script, stock.stdout,
                                                    options(Path(scratch)), args.steady))
            summary = summarize(rows)
            print(case, result["before_resident"], result["after_resident"], *(round(result[f"{s}_{p}_ms"], 3)
                  for p in ("cold", "warm") for s in builds), flush=True)
    summary["unexpected_routes"] = [
        name for name, row in rows.items()
        if any(t["routes"] != ["child"] * (args.steady + 2) for t in row["before"])
        or any(t["routes"] != ["child", "native"] + ["reused"] * args.steady for t in row["after"])
    ]
    summary["covered"] = sorted({op for case in summary["gained"] for op in rows[case]["targets"]})
    previous = json.loads((LAB.parents[1] / "docs" / "real-opcode-evidence.json").read_bytes())
    missing = {op for op, hits in previous["summary"]["opcode_cases"].items() if not hits}
    summary["uncovered"] = sorted(missing - set(summary["covered"]))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(dict(
        rows=rows, summary=summary, rounds=args.rounds, steady=args.steady, python=sys.version,
        executables={s: sha256(exe.read_bytes()).hexdigest() for s, exe in builds.items()},
        manifest_sha256=sha256((LAB / "coverage41.json").read_bytes()).hexdigest(),
    ), indent=2) + "\n", encoding="utf8", newline="\n")
    return int(bool(summary["unexpected_routes"]) or set(summary["gained"]) != set(rows) or
               (not args.cases and bool(summary["uncovered"])))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inspect"]:
        print(json.dumps(inspect_release(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4:])))
    else:
        raise SystemExit(main())
