"""Measure normal launches against both stock Python and the packaged runtime.

Use a trusted local pyperformance 1.14.0 checkout. This is a deterministic
driver panel, not a pyperf run. Each script is started in its own process.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from statistics import geometric_mean, median
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench_external import CASES, launch, wait_for_worker


# Keep benchmark definitions intact, replacing just harness setup and timing.
DRIVERS = {
    "pidigits": ("pidigits", "print(calc_ndigits(1500))"),
    "richards": ("richards", """
ok = Richards().run(1)
assert ok
print(ok, taskWorkArea.holdCount, taskWorkArea.qpktCount)
"""),
    "deltablue": ("deltablue", """
for _ in range(5):
    delta_blue(100)
print(planner.current_mark)
"""),
    "decimal_pi": ("decimal_pi", """
for precision in (9, 19):
    decimal.getcontext().prec = precision
    print(sum(pi_decimal() for _ in range(5000)))
"""),
    "tree": ("generators", """
root = tree(range(50000))
print([hash(tuple(root)) for _ in range(3)])
"""),
    "widgets": ("comprehensions", """
items = make_some_widgets()
print(hash(tuple(tuple(w.widget_id for w in WidgetTray(1, items).sorted_widgets)
                 for _ in range(1500))))
"""),
    "scimark_mc": ("scimark", "print(MonteCarlo(120000).hex())"),
    "scimark_fft": ("scimark", """
vec = Random(7).RandomVector(2048)
for _ in range(15):
    FFT_transform(2048, vec)
    FFT_inverse(2048, vec)
print(tuple(v.hex() for v in vec))
"""),
    "barnes_hut": ("barnes_hut", """
system = create_deterministic_galaxy(120, 500.0, 400.0)
for _ in range(8):
    advance_system(system, DEFAULT_THETA, TIME_STEP, 1000, 800)
print(calculate_system_energy(system).hex())
"""),
    "meteor": ("meteor_contest", """
board, cti, pieces = get_puzzle(WIDTH, HEIGHT)
solutions = []
solve(SOLVE_ARG, 0, frozenset(range(len(board))), [-1]*len(board),
      list(range(len(pieces))), solutions, get_footprints(board, cti, pieces),
      get_senh(board, cti))
assert solutions == SOLUTIONS
print(solutions)
"""),
}


def sources(corpus, names):
    for name in names:
        if name in CASES:
            yield name, CASES[name]
            continue
        module, driver = DRIVERS[name]
        path = corpus / f"bm_{module}/run_benchmark.py"
        source = path.read_text(encoding="utf8")
        prefix, separator, _ = source.partition("if __name__ ==")
        if not separator or "\nimport pyperf\n" not in prefix:
            raise ValueError(f"unexpected harness in {path}")
        yield name, prefix.replace("\nimport pyperf\n", "\n") + "\n" + driver + "\n"


def compare_cache(script, command, cache, env, expected, pairs):
    """Use the launcher's temporary tuning route. Never save a tuning decision."""
    packs = {path.parent for path in cache.rglob("*.typed-module")}
    if len(packs) != 1:
        return dict(skipped="no unique compiled pack")
    # Match _recompyler_run._tune_marker for a script without arguments.
    fields = (os.path.normcase(os.getcwd()), (), None, None, None, None)
    key = sha256(repr(fields).encode("utf8", "surrogatepass")).hexdigest()
    marker = packs.pop() / ("bypass-" + key)
    routes = [env, dict(env, _RECOMPYLER_TUNE_TRIAL="bypass:" + str(marker))]

    def check_modes():
        for route, mode in zip(routes, ("warm-cache", "tuned-passthrough")):
            stderr = launch([*command, "--stats"], script, route, expected)[2]
            if f"[recompyler] mode={mode} " not in stderr:
                raise ValueError(f"could not verify {mode} route: {stderr[-300:]}")

    check_modes()
    samples = [[], []]
    for i in range(pairs):
        for side in (i % 2, 1 - i % 2):
            samples[side].append(launch(command, script, routes[side], expected)[0])
    check_modes()
    native, bypass = samples
    return dict(native=native, bypass=bypass, vs_bypass=median(bypass)/median(native),
                wins=sum(a < b for a, b in zip(native, bypass)))


def run_case(script, launcher, pairs, cache_pairs=0):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "RECOMPYLER_", "_RECOMPYLER_"))}
    cache = script.with_suffix(".cache")
    env.update(PYTHON_JIT="0", PYTHONHASHSEED="0", RECOMPYLER_LIBRARY_CACHE=str(cache))
    commands = [[sys.executable], [launcher.parent / "runtime/python.exe"], [launcher, "run"]]
    expected = launch(commands[0], script, env)[1]
    if not expected.strip():
        raise ValueError("empty output")
    launch(commands[1], script, env, expected)
    cold = launch(commands[2], script, env, expected)[0]
    wait, published = wait_for_worker(cache)

    def stats():
        diag = dict(env, RECOMPYLER_ENTRY_STATS="1")
        stderr = launch([*commands[2], "--stats"], script, diag, expected)[2]
        entries = [s for s in stderr.splitlines() if s.startswith("[recompyler] entry=")]
        mode = next((s for s in stderr.splitlines() if "[recompyler] mode=" in s), stderr[-300:])
        return mode, entries

    start, _ = stats()
    times = [[], [], []]
    for i in range(pairs):
        for j in range(3):
            side = (i + (-j if i % 2 else j)) % 3
            times[side].append(launch(commands[side], script, env, expected)[0])
    end, entries = stats()
    stock, runtime, current = map(median, times)
    modes = [re.search(r"\bmode=([\w-]+)", s) for s in (start, end)]
    comparison = None
    if cache_pairs:
        if all(m and m[1] in ("tier0", "warm-passthrough") for m in modes) and modes[0][1] == modes[1][1]:
            comparison = dict(skipped=f"{modes[0][1]} has no warm-cache route")
        else:
            comparison = compare_cache(script, commands[2], cache, env, expected, cache_pairs)
    return dict(cache_trial=comparison, source_sha256=sha256(script.read_bytes()).hexdigest(),
                stdout_sha256=sha256(expected).hexdigest(),
                stock=times[0], runtime=times[1], current=times[2], first=cold,
                mode=[m[1] if m else "unknown" for m in modes],
                stats=[start, end], entries=entries, wait_s=wait, published=published,
                vs_stock=stock/current, vs_runtime=runtime/current,
                wins=sum(x > y for x, y in zip(times[0], times[2])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--launcher", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, default=Path(__file__).resolve().parents[4]
                        / "recompyler-coverage/corpus/pyperformance-1.14.0/benchmarks")
    parser.add_argument("--cases", nargs="+", choices=[*DRIVERS, *CASES])
    parser.add_argument("--packages", action="store_true", help="include the installed package panel")
    parser.add_argument("--cache-pairs", type=int, default=0, help="additional default vs bypass pairs for compiled packs")
    parser.add_argument("--pairs", type=int, default=6)
    parser.add_argument("--output", required=True, type=Path, help="new JSON result file")
    args = parser.parse_args()
    names = args.cases or [*DRIVERS, *(CASES if args.packages else ())]
    if args.pairs < 1 or args.cache_pairs < 0 or len(set(names)) != len(names):
        parser.error("use positive pairs and distinct cases")
    if args.output.suffix != ".json" or args.output.exists():
        parser.error("supply a new .json output path")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    launcher = args.launcher.resolve(strict=True)
    cases = {}
    with TemporaryDirectory(prefix="rp-field-", ignore_cleanup_errors=True) as tmp:
        for name, source in sources(args.corpus, names):
            # A driver called e.g. "numpy.py" would shadow its own import.
            script = Path(tmp) / f"rp_case_{name}.py"
            script.write_text(source, encoding="utf8")
            try:
                r = run_case(script, launcher, args.pairs, args.cache_pairs)
                cases[name] = r
                print(f"{name:14} stock {median(r['stock']):.2f} runtime {median(r['runtime']):.2f} "
                      f"first {r['first']:.2f} repeat {median(r['current']):.2f} "
                      f"{r['vs_stock']:.3f}x stock {r['vs_runtime']:.3f}x runtime "
                      f"{r['wins']}/{args.pairs} {'/'.join(r['mode'])}", flush=True)
                trial = r["cache_trial"]
                if trial and "vs_bypass" in trial:
                    print(f"  vs bypass {trial['vs_bypass']:.3f}x  {trial['wins']}/{args.cache_pairs}", flush=True)
                elif trial:
                    print("  cache trial skipped:", trial["skipped"], flush=True)
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                cases[name] = dict(error=str(exc))
                print(name, "FAILED", exc, flush=True)
            args.output.write_text(json.dumps(dict(python=sys.version, launcher=str(launcher),
                                                   pairs=args.pairs, cases=cases), indent=2)+"\n", encoding="utf8")
    if any("error" in r for r in cases.values()):
        return 1
    for label, group in (("drivers", DRIVERS), ("packages", CASES)):
        results = [r for k, r in cases.items() if k in group]
        if results:
            print(label, len(results), "geomeans",
                  {k: round(geometric_mean(r[k] for r in results), 3) for k in ("vs_stock", "vs_runtime")})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
