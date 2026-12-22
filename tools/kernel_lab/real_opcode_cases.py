"""Benchmark pinned public scripts against two portable standalone planners."""
import argparse
import ast
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

LAB = Path(__file__).resolve().parent
SOURCES = json.loads((LAB / "real_opcode_cases.json").read_bytes())
CASES = SOURCES["cases"]


def verified(root, case):
    spec = CASES[case]
    # Restore the repository blob when Git for Windows checks out CRLF.
    data = (root / spec["path"]).read_bytes().replace(b"\r\n", b"\n")
    if sha256(data).hexdigest() != spec["sha256"]:
        raise ValueError(f"Unexpected source for {case}")
    if "function" in spec:
        text = data.decode("utf8")
        fn, = (stmt for stmt in ast.parse(text).body
               if isinstance(stmt, ast.FunctionDef) and stmt.name == spec["function"])
        if fn.decorator_list:
            raise ValueError("Expected an undecorated function")
        data = (ast.get_source_segment(text, fn) + "\n\n" + spec["driver"] + "\n").encode("utf8")
    project, path = spec["path"].split("/", 1)
    return data, SOURCES[project] + path


def coverage(rows):
    # These are CPython observations. A module binding or import can be
    # incidental to the decline. Never infer a missing handler from a hit.
    original = LAB.parents[1] / "docs" / "native-bytecode-evidence.json"
    targets = json.loads(original.read_bytes())["stdlib"]
    return {op: [name for name, row in rows.items()
                 if any(op in sites for sites in row["executed"].values())]
            for op in sorted(targets)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, required=True, help="Parent of alg/ and nayuki/ checkouts")
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--steady", type=int, default=3)
    parser.add_argument("--case", dest="cases", choices=CASES, action="append")
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 14) or min(args.rounds, args.steady) < 1:
        parser.error("use stock CPython 3.14 and positive rounds and steady counts")
    sys.path[:0] = [str(LAB), str(LAB.parents[1] / "src")]
    from native_coverage_loop import measure, summarize
    from semantic_routes import options
    builds = {}
    for side, folder in (("before", args.baseline), ("after", args.candidate)):
        exe, = (folder.resolve(strict=True) / "final").glob("*/recompyler.exe")
        builds[side] = exe
    if builds["before"] == builds["after"]:
        parser.error("choose distinct releases")
    rows = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for case in args.cases or CASES:
            data, source = verified(args.sources, case)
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
            if any(not any(op in counts for counts in executed.values()) for op in ops):
                raise ValueError(f"Missing executed opcode for {case} {ops}")
            result = rows[case] = dict(before=[], after=[], reference=source, executed=executed,
                                       source_sha256=sha256(script.read_bytes()).hexdigest(),
                                       stdout_sha256=sha256(stock.stdout).hexdigest())
            result["function"] = CASES[case].get("function")
            for trial in range(args.rounds):
                for side in (reversed(builds) if trial % 2 else builds):
                    with TemporaryDirectory(dir=root) as scratch:
                        result[side].append(measure(builds[side], script, stock.stdout,
                                                    options(Path(scratch)), args.steady))
            summary = summarize(rows)
            print(case, result["before_resident"], result["after_resident"], *(round(result[f"{s}_{p}_ms"], 3)
                  for p in ("cold", "warm") for s in builds), flush=True)
    summary["opcode_cases"] = coverage(rows)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(dict(
        rows=rows, summary=summary, rounds=args.rounds, steady=args.steady, python=sys.version,
        executables={s: sha256(exe.read_bytes()).hexdigest() for s, exe in builds.items()},
    ), indent=2) + "\n", encoding="utf8", newline="\n")
    return int(set(summary["gained"]) != set(rows))


if __name__ == "__main__":
    raise SystemExit(main())
