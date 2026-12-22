"""Verify a portable candidate against a previously validated release.

Pass release directories, e.g. --baseline .cache/previous --candidate .cache/current.
The baseline supplies all_apps.json and parity/work.json. The candidate supplies
final/<bundle>/recompyler.exe and its bundled interpreter. The candidate's two
snapshots are replaced only after both the route and function checks succeed.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory


LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[1]
CHILD = ["child", "child", "child"]
IMMEDIATE = ["native", "reused", "reused"]


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_output(name, mode, result, spec):
    actual = sha256(result.stdout).hexdigest()
    if result.returncode or actual != spec["stdout_sha256"]:
        raise RuntimeError(f"{name} {mode} exited {result.returncode}, stdout digest {actual}, "
                           f"stderr tail {result.stderr[-300:]!r}")


def environment(directory):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    env.update(PYTHONNOUSERSITE="1", PYTHONDONTWRITEBYTECODE="1", PYTHON_JIT="0",
               PYTHONHASHSEED="0", RECOMPYLER_LIST_EPOCHS="0",
               RECOMPYLER_CACHE=str(directory / "cache"),
               RECOMPYLER_LIBRARY_CACHE=str(directory / "library"))
    return env


def resident(routes):
    from native_coverage_loop import resident_history

    unexpected = {k: v for k, v in routes.items()
                  if len(v) != 3 or (v != CHILD and not resident_history(v))}
    if unexpected:
        raise ValueError(f"Unexpected launch routes {unexpected}")
    return {k for k, v in routes.items() if v != CHILD}


def verify_routes(exe, fixtures, proof, before, scratch):
    from recompyler import engine
    if not Path(engine.__file__).resolve().is_relative_to(exe.parent / "runtime"):
        raise RuntimeError("NativeEngine did not come from the candidate runtime")
    routes = {}
    with engine.NativeEngine(exe, env=environment(scratch / "routes")) as worker:
        for name, spec in proof.items():
            path = fixtures / (name + ".py")
            routes[name] = []
            for iteration in range(3):
                r = worker.run(path, cwd=ROOT, timeout=45)
                check_output(name, f"launch {iteration + 1}", r, spec)
                routes[name].append(r.route)
            if len(routes) % 25 == 0:
                print(f"Checked {len(routes)} of {len(proof)} applications", flush=True)
    after = resident(routes)
    print(f"Matched {3 * len(routes)} outputs. Resident applications {len(before)} to {len(after)}")
    print("Added", sorted(after - before), "lost", sorted(before - after))
    if not before <= after:
        raise RuntimeError("Previously resident applications required Python")
    return routes


def verify_functions(py, fixtures, proof, previous, scratch, *, serial=False):
    import coverage_audit as audit

    env = environment(scratch / "audit")

    def collect(name):
        path = fixtures / (name + ".py")
        data = {}
        for mode in ("profile", "native"):
            target = scratch / f"{name}.{mode}.json"
            result = subprocess.run([py, LAB / "coverage_audit.py", "--worker", mode, target, path],
                                    cwd=ROOT, capture_output=True, env=env, timeout=90)
            check_output(name, mode, result, proof[name])
            data[mode] = read(target)
        rows = audit.attribute(data["profile"], data["native"], 1.0)
        return name, dict(stdout_sha256=proof[name]["stdout_sha256"], builds=[dict(rows=rows)])

    if serial:
        results = dict(map(collect, proof))
    else:
        with ThreadPoolExecutor(4) as pool:
            results = dict(pool.map(collect, proof))
    work = {name: audit.native_work(v) for name, v in results.items()}
    changed = [name for name in proof if previous[name] != work[name]]
    print("Applications", len(work), "functions", sum(map(len, work.values())), "changed", changed)
    if changed:
        raise RuntimeError(f"Function work differs from the baseline for {changed}")
    checks = [audit.mixed_checks(results), audit.completion_checks(results, audit.reference_cases(), 48),
              audit.entry_checks(results), audit.check_flow(results), audit.consumer_checks(results)]
    counts = list(map(len, checks))
    failures = [k for group in checks for k, v in group.items() if not v["passed"]]
    print("Checks", counts, "failed", failures)
    if counts != [13, 17, 19, 17, 48] or failures:
        raise RuntimeError("Missing or failed native checks")
    return work


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--serial", action="store_true",
                        help="Run one verification job at a time to reduce peak memory.")
    parser.add_argument("--fixtures", type=Path, default=ROOT / ".cache/parity-1215/fixtures",
                        help="Source directory matching native-work-159.json")
    args = parser.parse_args()
    baseline = args.baseline.resolve(strict=True)
    candidate = args.candidate.resolve(strict=True)
    if candidate.is_relative_to(baseline) or baseline.is_relative_to(candidate):
        parser.error("Require disjoint baseline and candidate directories")
    parity = candidate / "parity"
    if parity.resolve() != parity:
        parser.error("Refusing a redirected candidate parity directory")
    launchers = list((candidate / "final").glob("*/recompyler.exe"))
    if len(launchers) != 1:
        parser.error("Expected one launcher under candidate/final/<bundle>")
    exe = launchers[0]
    py = exe.parent / "runtime/python.exe"
    for path in (exe, py):
        if not path.is_file() or not path.resolve().is_relative_to(candidate):
            parser.error(f"Missing or redirected candidate file {path}")
    if Path(sys.executable).resolve() != py.resolve() or not sys.flags.isolated:
        # Never import the checkout or the host's installed package as the engine.
        with TemporaryDirectory(dir=candidate) as startup:
            return subprocess.call([py, "-I", "-B", "-u", Path(__file__).resolve(), *sys.argv[1:]],
                                   env=environment(Path(startup)))

    sys.path.insert(0, str(LAB))
    proof = read(LAB / "native-work-159.json")["cases"]
    old_routes = read(baseline / "all_apps.json")
    previous = read(baseline / "parity/work.json")
    if len(proof) != 159 or old_routes.keys() != proof.keys() or previous.keys() != proof.keys():
        parser.error("Baseline and pinned corpus must cover the same 159 applications")
    before = resident(old_routes)
    if sum(map(len, previous.values())) != sum(len(v["native"]) for v in proof.values()):
        parser.error("Incomplete baseline function records")
    print("Baseline", baseline, "candidate", candidate)
    with TemporaryDirectory(dir=candidate, prefix="verify-") as tmp:
        scratch = Path(tmp)
        fixtures = scratch / "fixtures"
        fixtures.mkdir()
        for name, spec in proof.items():
            source = (args.fixtures / (name + ".py")).read_bytes()
            if sha256(source).hexdigest() != spec["source_sha256"]:
                parser.error(f"Changed source for {name}")
            (fixtures / (name + ".py")).write_bytes(source)
        # Keep both measurements independent, including the worker's cold cache.
        if args.serial:
            routes = verify_routes(exe, fixtures, proof, before, scratch)
            work = verify_functions(py, fixtures, proof, previous, scratch, serial=True)
        else:
            with ThreadPoolExecutor(1) as pool:
                task = pool.submit(verify_functions, py, fixtures, proof, previous, scratch)
                routes = verify_routes(exe, fixtures, proof, before, scratch)
                work = task.result()
        immediate = {k for k, v in routes.items() if v == IMMEDIATE}
        previous_immediate = {k for k, v in old_routes.items() if v == IMMEDIATE}
        print("First-request native", len(previous_immediate), "to", len(immediate))
        if not previous_immediate <= immediate:
            raise RuntimeError(f"First-request native coverage lost for {sorted(previous_immediate - immediate)}")
        parity.mkdir(exist_ok=True)
        for path, data in ((candidate / "all_apps.json", routes), (parity / "work.json", work)):
            # A rename out of the private scratch directory can retain
            # its restrictive Windows ACL. Inherit the destination's ACL
            # so a subsequent release can read its baseline snapshots.
            out = NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
            staged = Path(out.name)
            try:
                with out:
                    json.dump(data, out)
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
