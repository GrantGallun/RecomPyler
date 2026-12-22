"""Check full scripts against the remaining Whole 51 inventory and isolate startup."""
import argparse
from contextlib import redirect_stdout
from hashlib import sha256
from io import StringIO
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
MANIFEST = LAB / "whole46.json"
CASES = json.loads(MANIFEST.read_bytes())

# Use large batches because these programs are short. Only the isolated
# launcher runs the probe. It never enters the end-to-end comparison.
PROBE = r"""
    if (binary && tag == 3 && output && !h->nargs && !h->arrays && !ctx.loop_count) {
        enum { iterations = 512 };
        LARGE_INTEGER a, b, c, hz;
        QueryPerformanceFrequency(&hz);
        QueryPerformanceCounter(&a);
        for (int i = 0; i < iterations; ++i) {
            if (ctx.invoke(image->mem + RC_ST_ENTRY, slots, &breaker) != 3) goto done;
        }
        QueryPerformanceCounter(&b);
        for (int i = 0; i < iterations; ++i) {
            result->used = 0;
            if (ctx.invoke(image->mem + RC_ST_ENTRY, slots, &breaker) != 3 ||
                !rc_output(data + fixed, output, h, owned, slots, result, binary)) goto done;
        }
        QueryPerformanceCounter(&c);
        FILE *log = NULL;
        const wchar_t *path = _wgetenv(L"WHOLE46_SAMPLES");
        if (path && !_wfopen_s(&log, path, L"a")) {
            fprintf(log, "%lld %lld %lld %d\n", b.QuadPart - a.QuadPart, c.QuadPart - b.QuadPart,
                    hz.QuadPart, iterations);
            fclose(log);
        }
    }
"""


def meter(folder):
    import build_release as build
    lib = folder / "runtime/Lib"
    entry = (lib / "site-packages/_recompyler_entry.py").read_text("utf8")
    abi = re.search(r'bytes.fromhex\("([0-9a-f]+)"\)', entry)
    if not abi or bytes.fromhex(abi[1]) != build._native_abi(lib):
        raise ValueError("Use a release matching the checkout")
    header = folder / "native_run.h"
    code = (ROOT / "tools" / header.name).read_text("utf8")
    anchor = "    if (stats) fprintf(stderr, \"[recompyler] mode=%s instructions="
    include = '#include "native_run.h"'
    if code.count(anchor) != 1 or build.LAUNCHER_C.count(include) != 1:
        raise ValueError("Check measurement locations")
    header.write_text(code.replace(anchor, PROBE + anchor), "utf8")
    launcher = build.LAUNCHER_C.replace(include, f'#include "{header.as_posix()}"')
    with patch.object(build, "LAUNCHER_C", launcher):
        if not build._compile_launcher(folder / "recompyler.exe", build.DEFAULT_FORK):
            raise RuntimeError("MSVC required")
    return folder / "recompyler.exe"


def python_times(name, script, count):
    source = script.read_bytes()
    if sha256(source).hexdigest() != CASES[name]["sha256"]:
        raise ValueError("Source changed")
    code = compile(source, str(script), "exec")
    times, expected = [], None
    for _ in range(count + 1):
        namespace = dict(__name__="__main__", __file__=str(script))
        with redirect_stdout(StringIO()) as out:
            start = perf_counter_ns()
            exec(code, namespace)
            times.append((perf_counter_ns() - start) / 1000)
        if expected is not None and expected != out.getvalue():
            raise ValueError("Unstable result")
        expected = out.getvalue()
    return dict(us=times[1:], output=expected, version=sys.version)


def inspect(exe, paths):
    sys.path.insert(0, str(exe.parent / "runtime/Lib/site-packages"))
    import _native_run as planner
    from recompyler import _stencil_compile as st

    results = {}
    for name, script in paths.items():
        data = Path(script).read_bytes()
        sites = set()
        st._direct_site = sites.add
        tree = planner._parse(data)
        future = planner._PlanFacts(tree).library == "__future__"
        recipe = planner._closed_script(tree, future=True) if future else planner.plan(data)
        # The worker must separately validate any linked provider.
        from recompyler import _native_programs
        spec, _ = _native_programs.lower(tree, future=future)
        if not recipe or planner._encode_spec(spec, (), (), None, literal=True) != recipe:
            raise ValueError(f"Unexpected lowering of {name}")
        rows = spec[2]
        results[name] = dict(sites=sorted(sites), instructions=len(rows),
                             arithmetic=sum(row[0] in st._I_BINOPS.values() for row in rows),
                             fields=sum(type(p) is tuple for p in rows[-1][4]),
                             recipe_sha256=sha256(recipe).hexdigest())
    return results


def run(args):
    sys.path[:0] = [str(LAB), str(ROOT / "tools"), str(ROOT / "src")]
    from whole51 import digest, source
    from native_coverage_loop import measure, summarize
    from semantic_routes import options
    builds, archives = {}, {}
    for side, folder in (("before", args.baseline), ("after", args.candidate)):
        exe, = (folder.resolve(strict=True) / "final").glob("*/recompyler.exe")
        builds[side] = exe
        archives[side] = digest(exe.parent.parent / (exe.parent.name + ".zip"))
    if archives["before"] == archives["after"]:
        raise ValueError("Use distinct builds")
    original = json.loads((ROOT / "docs/whole51-evidence.json").read_bytes())
    targets = set(original["summary"]["not_observed"])
    if len(targets) != 46:
        raise ValueError("Check the previous inventory")
    paths = {n: source(n, CASES[n], args.programs, args.fetch) for n in args.case or CASES}
    audit = json.loads(subprocess.check_output(
        [sys.executable, "-B", "-I", __file__, "--inspect", builds["after"]],
        input=json.dumps(paths, default=str).encode(), timeout=90))
    rows = {}
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        probe = meter(shutil.copytree(builds["after"].parent, root / "probe"))
        python = builds["before"].parent / "runtime/python.exe"
        for name, script in paths.items():
            env = options(root / "stock")
            stock = subprocess.run([sys.executable, "-I", "-B", script], capture_output=True, check=True,
                                   timeout=60, env=env)
            sites = root / "sites.json"
            profiled = subprocess.run([sys.executable, "-I", "-B", LAB / "native_opcode_panel.py",
                                       "--profile", script, sites], capture_output=True, check=True,
                                      timeout=60, env=env)
            executed, _ = json.loads(sites.read_bytes())
            if not stock.stdout or stock.stderr or profiled.stderr or profiled.stdout != stock.stdout:
                raise ValueError(f"Unstable output for {name}")
            hit = targets & set().union(*executed.values())
            if not hit or hit - set(audit[name]["sites"]):
                raise ValueError(f"Unconfirmed instruction coverage for {name}")
            row = rows[name] = dict(**CASES[name], targets=sorted(hit), executed=executed, audit=audit[name],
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
            for trial in range(args.rounds):
                values = {}
                for side in (("python", "native") if trial % 2 == 0 else ("native", "python")):
                    with TemporaryDirectory(dir=root) as scratch:
                        env = options(Path(scratch))
                        if side == "python":
                            run = subprocess.run([python, "-I", "-B", "-S", __file__, "--compute",
                                                  name, script, "101"], capture_output=True,
                                                 env=env, check=True, timeout=60)
                            result = json.loads(run.stdout)
                            if run.stderr or result["output"] != row["stdout"].replace("\r\n", "\n"):
                                raise ValueError(f"{name} Python mismatch")
                            values["python"] = result["us"]
                            row["runtime"] = result["version"]
                        else:
                            log = Path(scratch) / "samples.txt"
                            env["WHOLE46_SAMPLES"] = str(log)
                            result = measure(probe, script, stock.stdout, env, args.steady)
                            if result["routes"] != ["child", "native"] + ["reused"] * args.steady:
                                raise ValueError(f"{name} probe routes")
                            ticks = [tuple(map(int, line.split())) for line in log.read_text().splitlines()]
                            if len(ticks) != args.steady + 1:
                                raise ValueError(f"{name} expected one probe per worker entry")
                            values["ticks"] = ticks[1:]
                            for j, key in enumerate(("invoke", "rendered")):
                                values[key] = [t[j] * 1e6 / t[2] / t[3] for t in ticks[1:]]
                row["compute"].append(values)
            for key in ("python", "invoke", "rendered"):
                row[key + "_us"] = median(median(t[key]) for t in row["compute"])
            row["compute_ratio"] = row["python_us"] / row["rendered_us"]
            summarize({name: row})
            print(name, *(round(row[k], 5) for k in ("python_us", "invoke_us", "rendered_us",
                  "before_cold_ms", "after_cold_ms", "before_warm_ms", "after_warm_ms")), flush=True)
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
    results = run(args)
    args.output.write_text(json.dumps(results, indent=2) + "\n", "utf8", newline="\n")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--compute"]:
        print(json.dumps(python_times(sys.argv[2], Path(sys.argv[3]), int(sys.argv[4]))))
    elif sys.argv[1:2] == ["--inspect"]:
        print(json.dumps(inspect(Path(sys.argv[2]), json.load(sys.stdin))))
    else:
        main()
