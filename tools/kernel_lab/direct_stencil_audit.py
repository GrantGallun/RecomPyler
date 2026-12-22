"""Correlate compiler dispatch with two-build portable worker measurements.

Use only trusted release directories. Load each planner in an isolated
process, separately from the timed worker runs.
"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import struct
import subprocess
import sys

LAB = Path(__file__).resolve().parent
sys.path.insert(0, str(LAB))
from native_opcode_cases import CASES


def inspect_build(directory, names):
    package, = directory.resolve(strict=True).glob("final/*/runtime/Lib/site-packages")
    sys.path.insert(0, str(package))
    import _native_run as driver
    from recompyler import _stencil_compile as compiler

    rows = {}
    for name in names:
        sites = set()
        if hasattr(compiler, "_direct_site"):
            compiler._direct_site = sites.add
        source = (LAB / "opcode_examples" / (name + ".py")).read_bytes()
        tree = driver._parse(source)
        if driver._PlanFacts(tree).library == "__future__":
            # The portable worker checks the provider. Compare the two
            # compilers here after that guard, outside the timed process.
            if hasattr(driver, "_direct_frames"):
                payload = driver._direct_frames(tree)
            else:
                from recompyler._native_class_scope import normalize
                payload = driver._plan_tree(normalize(tree, future=True))
        else:
            payload = driver._plan_tree(tree)
        if not payload:
            raise ValueError(f"Missing native recipe for {name}")
        words, _, _, instructions = struct.unpack_from("<4I", payload)
        rows[name] = dict(dispatch=sorted(sites), slots=words, instructions=instructions,
                          digest=sha256(payload).hexdigest(), source=sha256(source).hexdigest())
    return rows


def check(args):
    report = json.loads(args.measurements.read_bytes())
    rows = report["rows"]
    builds = []
    for folder in (args.baseline, args.candidate):
        data = subprocess.check_output([sys.executable, "-I", "-B", __file__,
                                        "--inspect", str(folder), *rows], timeout=60)
        builds.append(json.loads(data))
    before, after = builds
    observed = set()
    results = {}
    for name, row in rows.items():
        ops = CASES[name][2]
        if set(ops) - set(after[name]["dispatch"]):
            raise ValueError(f"Missing direct dispatch for {name}: {after[name]}")
        if before[name]["source"] != row["source_sha256"] or after[name]["source"] != row["source_sha256"]:
            raise ValueError(f"Benchmark source changed for {name}")
        if not all(any(op in counts for counts in row["executed"].values()) for op in ops):
            raise ValueError(f"Missing stock instruction for {name}")
        if not row["before_resident"] or not row["after_resident"]:
            raise ValueError(f"Expected native reuse on both sides of {name}")
        observed.update(ops)
        result = results[name] = dict(opcodes=ops, before=before[name], after=after[name])
        for side in ("before", "after"):
            trials = row[side]
            result[side]["first_ms"] = median(t["ms"][0] for t in trials)
            result[side]["native_ms"] = median(t["ms"][1] for t in trials)
            result[side]["repeat_ms"] = median(median(t["ms"][2:]) for t in trials)
            result[side]["requests_ms"] = [t["ms"] for t in trials]
    if len(observed) != 32:
        raise ValueError(f"Expected the original 32 instructions, got {sorted(observed)}")
    args.output.parent.mkdir(exist_ok=True, parents=True)
    args.output.write_text(json.dumps(dict(python=report["python"], rows=results), indent=2) + "\n", "utf8")
    print(len(observed), "direct instructions across", len(results), "native workloads")


def main():
    if sys.argv[1:2] == ["--inspect"]:
        print(json.dumps(inspect_build(Path(sys.argv[2]), sys.argv[3:])))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--measurements", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    check(parser.parse_args())


if __name__ == "__main__":
    main()
