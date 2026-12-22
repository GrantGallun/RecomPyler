"""Inventory executed bytecode sites in the pinned applications with stock 3.14.

Execute only the trusted, digest-checked fixtures. A bytecode seen exclusively
in fallbacks is a lead, not a compiler rejection. Use the separate planner
trace to distinguish driver rejection, lowerer declines and runtime misses.
"""
import argparse
from collections import Counter
import dis
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import CodeType

LAB = Path(__file__).resolve().parent


def profile(module, *, operations=None):
    """Record a site once, not once per loop iteration, including nested code."""
    mon = sys.monitoring
    tool = next(i for i in range(6) if mon.get_tool(i) is None)
    mon.use_tool_id(tool, "native-opcode-panel")
    sites = {}
    bodies = []

    def record(code, offset):
        sites.setdefault(id(code), set()).add(offset)
        return mon.DISABLE

    def attach(code):
        bodies.append(code)
        mon.set_local_events(tool, code, mon.events.INSTRUCTION)
        for child in code.co_consts:
            if isinstance(child, CodeType):
                attach(child)

    try:
        mon.register_callback(tool, mon.events.INSTRUCTION, record)
        attach(module)
        exec(module, {"__name__": "__main__", "__file__": module.co_filename})
    finally:
        for code in bodies:
            mon.set_local_events(tool, code, 0)
        mon.register_callback(tool, mon.events.INSTRUCTION, None)
        mon.free_tool_id(tool)
    result = {}
    for code in bodies:
        offsets = sites.get(id(code))
        if not offsets:
            continue
        counts = result.setdefault(code.co_qualname, Counter())
        for inst in dis.get_instructions(code):
            if inst.offset in offsets:
                counts[inst.opname] += 1
                if operations is not None and inst.opname in (
                        "BINARY_OP", "COMPARE_OP", "CONVERT_VALUE", "IS_OP", "CONTAINS_OP"):
                    op = f"{inst.opname} {inst.argrepr or inst.arg}"
                    operations.setdefault(code.co_qualname, Counter())[op] += 1
    return result


def rank(rows, exclusive, timing):
    """Keep measured lowering failures separate from correlated bytecodes.

    A program can occur on multiple leads. Its entire repeat time is an upper
    bound for prioritization, never an estimate of the cost of an instruction.
    """
    groups = {"rejected": {}, "exclusive": {}}
    for name, row in rows.items():
        if row["resident"]:
            continue
        failure = row.get("planner", {}).get("body_failure") or {}
        if op := failure.get("opcode"):
            groups["rejected"].setdefault(op, []).append(name)
        for op in exclusive:
            if any(op in counts for field in ("sites", "operations") for counts in row[field].values()):
                groups["exclusive"].setdefault(op, []).append(name)
    result = {}
    for group, table in groups.items():
        leads = []
        for op, apps in table.items():
            cases = [timing.get("panel." + app) for app in apps]
            cost = sum(c["after_warm_ms"] for c in cases) if all(cases) else None
            leads.append(dict(op=op, apps=sorted(apps), repeat_ms=cost))
        result[group] = sorted(leads, key=lambda x: (-(x["repeat_ms"] or 0), -len(x["apps"]), x["op"]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--coverage", type=Path, help="weight by the matching --fallback-panel report")
    args = parser.parse_args()
    sys.path.insert(0, str(LAB))
    from native_coverage_loop import diagnose
    from semantic_routes import options
    proof = json.loads((LAB / "native-work-159.json").read_text())["cases"]
    routes = json.loads((args.release / "all_apps.json").read_bytes())
    if routes.keys() != proof.keys():
        parser.error("release requires a complete verified panel")
    exe, = (args.release / "final").glob("*/recompyler.exe")
    rows, seen, missed = {}, Counter(), Counter()
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        paths = {}
        for name, spec in proof.items():
            source = (args.fixtures / (name + ".py")).read_bytes()
            if sha256(source).hexdigest() != spec["source_sha256"]:
                raise ValueError(f"changed fixture {name}")
            path = paths[name] = root / (name + ".py")
            path.write_bytes(source)
            report = root / "sites.json"
            child = subprocess.run([sys.executable, "-I", "-B", __file__, "--profile", path, report],
                                   capture_output=True, env=options(root), timeout=90, check=True)
            if sha256(child.stdout).hexdigest() != spec["stdout_sha256"]:
                raise ValueError(f"wrong output {name}")
            sites, operations = json.loads(report.read_bytes())
            kinds = {op for counts in sites.values() for op in counts}
            kinds.update(op for counts in operations.values() for op in counts)
            resident = "reused" in routes[name]
            (seen if resident else missed).update(kinds)
            rows[name] = dict(resident=resident, sites=sites, operations=operations,
                              source_sha256=spec["source_sha256"])
        failures = {k: p for k, p in paths.items() if not rows[k]["resident"]}
        if failures:
            for name, stage in diagnose(exe.resolve(), failures, options(root)).items():
                rows[name]["planner"] = stage
    exclusive = {op: count for op, count in missed.most_common() if op not in seen}
    timing = {}
    if args.coverage:
        comparison = json.loads(args.coverage.read_bytes())
        if sorted(failures) != comparison["summary"]["panel_fallbacks"]:
            parser.error("coverage and release have different fallback sets")
        timing = comparison["rows"]
        for name in failures:
            case = timing.get("panel." + name)
            if case and (case["source_sha256"] != rows[name]["source_sha256"] or case["after_resident"]):
                parser.error(f"coverage mismatch for {name}")
    report = dict(version=sys.version, release=str(args.release), rows=rows,
                  leads=rank(rows, exclusive, timing),
                  only_in_fallback=exclusive, fallback=missed, resident=seen)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    print(f"Profiled {len(rows)} scripts, {len(failures)} using children.")
    for group, leads in report["leads"].items():
        print(group, leads)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--profile"]:
        path, report = map(Path, sys.argv[2:])
        sys.argv = [str(path)]
        operations = {}
        sites = profile(compile(path.read_bytes(), str(path), "exec"), operations=operations)
        report.write_text(json.dumps([sites, operations]))
    else:
        main()
