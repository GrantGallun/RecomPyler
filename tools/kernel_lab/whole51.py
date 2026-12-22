"""Run pinned complete scripts on two releases and isolate computation on Windows."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from unittest.mock import patch

LAB = Path(__file__).resolve().parent
ROOT = LAB.parents[1]
MANIFEST = LAB / "whole51.json"
CASES = json.loads(MANIFEST.read_bytes())


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def source(name, spec, folder, fetch):
    script = folder / name / Path(spec["path"]).name
    url = f"{spec['repo']}/{spec['commit']}/{spec['path']}"
    if fetch and not script.exists():
        from urllib.request import urlopen
        with urlopen(f"https://raw.githubusercontent.com/{url}", timeout=30) as response:
            data = response.read(262145)
        if sha256(data).hexdigest() != spec["sha256"]:
            raise ValueError(f"Unexpected download for {name}")
        script.parent.mkdir(exist_ok=True, parents=True)
        with script.open("xb") as stream:
            stream.write(data)
    if digest(script) != spec["sha256"]:
        raise ValueError(f"Unexpected source for {name}")
    return script.resolve()


def meter(folder):
    """Only the disposable copy gets a probe around the outermost entry."""
    import build_release as build
    lib = folder / "runtime/Lib"
    entry = (lib / "site-packages/_recompyler_entry.py").read_text("utf8")
    abi = re.search(r'bytes.fromhex\("([0-9a-f]+)"\)', entry)
    if not abi or bytes.fromhex(abi[1]) != build._native_abi(lib):
        raise ValueError("Use an unpacked candidate built from this checkout")
    include = '#include "native_run.h"'
    header = folder / "native_run.h"
    code = (ROOT / "tools" / header.name).read_text("utf8")
    anchor = "int64_t tag = ctx.invoke(image->mem + RC_ST_ENTRY, slots, &breaker);"
    if code.count(anchor) != 1 or build.LAUNCHER_C.count(include) != 1:
        raise RuntimeError("Launcher changed")
    capture = r"""
    LARGE_INTEGER start_tick, stop_tick, frequency;
    QueryPerformanceCounter(&start_tick);
    @invoke@
    QueryPerformanceCounter(&stop_tick);
    QueryPerformanceFrequency(&frequency);
    FILE *logfile = NULL;
    if (!_wfopen_s(&logfile, _wgetenv(L"WHOLE51_SAMPLES"), L"a")) {
        fprintf(logfile, "%lld %lld\n", stop_tick.QuadPart - start_tick.QuadPart, frequency.QuadPart);
        fclose(logfile);
    }
"""
    header.write_text(code.replace(anchor, capture.replace("@invoke@", anchor)), "utf8")
    launcher = build.LAUNCHER_C.replace(include, f'#include "{header.as_posix()}"')
    with patch.object(build, "LAUNCHER_C", launcher):
        if not build._compile_launcher(folder / "recompyler.exe", build.DEFAULT_FORK):
            raise RuntimeError("MSVC required")
    return folder / "recompyler.exe"


def computation(name, script, count):
    # In a fresh interpreter, initialize the real module once without its
    # print guard. Check every result separately from the function timer.
    spec = CASES[name]
    if digest(script) != spec["sha256"]:
        raise ValueError("Changed source")
    namespace = dict(__file__=str(script), __name__="benchmark")
    exec(compile(script.read_bytes(), str(script), "exec"), namespace)
    fn = namespace[spec["entry"]]
    answer = fn()
    times = []
    for _ in range(count):
        start = perf_counter_ns()
        value = fn()
        times.append((perf_counter_ns() - start) / 1e6)
        if value != answer or type(value) is not type(answer):
            raise ValueError("Inconsistent return value")
    return dict(ms=times, answer=str(answer), version=sys.version)


def benchmark(args):
    sys.path[:0] = [str(LAB), str(ROOT / "tools"), str(ROOT / "src")]
    from native_coverage_loop import measure, summarize
    from semantic_routes import options

    builds, archives = {}, {}
    for side, folder in (("before", args.baseline), ("after", args.candidate)):
        exe, = (folder.resolve(strict=True) / "final").glob("*/recompyler.exe")
        builds[side] = exe
        archives[side] = digest(exe.parent.parent / (exe.parent.name + ".zip"))
    if archives["before"] == archives["after"]:
        raise ValueError("Use distinct builds")
    targets = set(json.loads((ROOT / "docs/native-bytecode-evidence.json").read_bytes())["stdlib"])
    if len(targets) != 51:
        raise ValueError("Check the bytecode inventory")
    rows = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        probe = meter(shutil.copytree(builds["after"].parent, root / "probe"))
        python = builds["before"].parent / "runtime/python.exe"
        for name in args.case or CASES:
            spec = CASES[name]
            script = source(name, spec, args.programs, args.fetch)
            env = options(root / "stock")
            stock = subprocess.run([sys.executable, "-I", "-B", script], capture_output=True, check=True,
                                   timeout=90, env=env)
            sites = root / "sites.json"
            profiled = subprocess.run([sys.executable, "-I", "-B", LAB / "native_opcode_panel.py",
                                       "--profile", script, sites], capture_output=True, check=True,
                                      timeout=150, env=env)
            executed, _ = json.loads(sites.read_bytes())
            if not stock.stdout or stock.stderr or profiled.stderr or profiled.stdout != stock.stdout:
                raise ValueError(f"Unstable output for {name}")
            hit = sorted(targets & set().union(*executed.values()))
            row = rows[name] = dict(**spec, targets=hit, executed=executed,
                                    stdout=stock.stdout.decode("ascii"), before=[], after=[], compute=[])
            for trial in range(args.rounds):
                for side in (reversed(builds) if trial % 2 else builds):
                    with TemporaryDirectory(dir=root) as scratch:
                        sample = measure(builds[side], script, stock.stdout, options(Path(scratch)), args.steady)
                    expected = (["child"] * (args.steady + 2) if side == "before"
                                else ["child", "native"] + ["reused"] * args.steady)
                    if sample["routes"] != expected:
                        raise ValueError(f"{name} {side} routes {sample['routes']}")
                    row[side].append(sample)
            summarize({name: row})
            count = 31 if row["after_warm_ms"] < 2 else args.steady
            for trial in range(args.rounds):
                values = {}
                for side in (("python", "native") if trial % 2 == 0 else ("native", "python")):
                    with TemporaryDirectory(dir=root) as scratch:
                        env = options(Path(scratch))
                        if side == "python":
                            run = subprocess.run([python, "-I", "-B", "-S", __file__, "--compute",
                                                  name, script, str(count)], capture_output=True,
                                                 env=env, check=True, timeout=180)
                            result = json.loads(run.stdout)
                            if run.stderr or result["answer"] != row["stdout"].strip().split(" = ")[-1]:
                                raise ValueError(f"{name} compute result")
                            values["python"] = result["ms"]
                            row["runtime"] = result["version"]
                        else:
                            log = Path(scratch) / "samples.txt"
                            env["WHOLE51_SAMPLES"] = str(log)
                            run = measure(probe, script, stock.stdout, env, count)
                            if run["routes"] != ["child", "native"] + ["reused"] * count:
                                raise ValueError(f"{name} probe routes")
                            ticks = [tuple(map(int, line.split())) for line in log.read_text().splitlines()]
                            # Cold publication can also enter the image in the child.
                            # Keep only the tail matching confirmed reused responses.
                            if len(ticks) not in (count + 1, count + 2):
                                raise ValueError(f"{name} expected {count} repeats, found {len(ticks)} total entries")
                            values["native"] = [t * 1000 / hz for t, hz in ticks[-count:]]
                            values["hz"] = ticks[-1][1]
                            values["excluded_entries"] = len(ticks) - count
                row["compute"].append(values)
            for key in ("python", "native"):
                row[key + "_ms"] = median(median(t[key]) for t in row["compute"])
            row["compute_ratio"] = row["python_ms"] / row["native_ms"]
            print(name, *(round(row[k], 5) for k in ("python_ms", "native_ms", "compute_ratio",
                  "before_cold_ms", "after_cold_ms", "before_warm_ms", "after_warm_ms")), hit, flush=True)
    summary = summarize(rows)
    summary["observed"] = sorted(set().union(*(r["targets"] for r in rows.values())))
    summary["not_observed"] = sorted(targets - set(summary["observed"]))
    return dict(rows=rows, summary=summary, releases=archives, python=sys.version,
                manifest_sha256=digest(MANIFEST), rounds=args.rounds, steady=args.steady)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("baseline", "candidate", "programs", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--fetch", action="store_true", help="download missing pinned programs")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--steady", type=int, default=2)
    args = parser.parse_args()
    if sys.version_info[:2] != (3, 14) or min(args.rounds, args.steady) < 1:
        parser.error("Use stock CPython 3.14 and positive sample counts")
    results = benchmark(args)
    args.output.write_text(json.dumps(results, indent=2) + "\n", "utf8", newline="\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--compute"]:
        print(json.dumps(computation(sys.argv[2], Path(sys.argv[3]), int(sys.argv[4]))))
    else:
        main()
