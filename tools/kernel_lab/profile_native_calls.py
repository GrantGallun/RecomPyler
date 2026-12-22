"""Compare isolated cold calls in two Windows release directories.

Use python -I -B profile_native_calls.py --baseline OLD --candidate NEW.
Each directory contains final/<bundle>/runtime/python.exe. Timings cover the
Python runner and cleanup, excluding process startup and whole-program planning.
Use uninstrumented engine requests to measure end-to-end performance.
"""


def instrument(script):
    import atexit
    import sys
    from time import perf_counter_ns as clock
    from _recompyler_adapter import adapter
    from _recompyler_run import run
    from recompyler import _stencil_cache as cache

    measurements = {}

    def time_method(owner, method, key):
        original = getattr(owner, method, None)
        if original is None:
            return

        def measured(*args, **kwargs):
            result = None
            start = clock()
            try:
                result = original(*args, **kwargs)
                return result
            finally:
                elapsed = clock() - start
                measurements[key] = measurements.get(key, 0) + elapsed
                if key == "install_ns":
                    measurements["attempts"] = measurements.get("attempts", 0) + 1
                    if result is not None:
                        measurements["installed"] = measurements.get("installed", 0) + 1

        setattr(owner, method, measured)

    # Wrap entry points below the callbacks. Their frame depth matters to
    # live argument discovery. Timers include nested operations.
    for name in ("install_stencil", "install_stencil_variants", "install_tier0",
                 "install_listcomp_loops", "install_indexed_reduction",
                 "install_indexed_gather", "install_numeric_leaf"):
        time_method(adapter, name, "install_ns")
    for name in ("restore", "stage", "flush"):
        time_method(cache.StencilCache, name, name + "_ns")

    def report():
        measurements["runner_ns"] = clock() - started
        import json
        print(json.dumps(measurements), file=sys.stderr)

    atexit.register(report)
    started = clock()
    run(adapter, script, [], background=False)


def main():
    import argparse
    import json
    from pathlib import Path
    from statistics import median
    import subprocess
    import sys
    from tempfile import TemporaryDirectory

    lab = Path(__file__).resolve().parent
    sys.path.insert(0, str(lab))
    from verify_native_release import environment

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=9)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("positive round count required")
    runtimes = []
    for root in (args.baseline, args.candidate):
        runtime, = root.resolve().glob("final/*/runtime/python.exe")
        runtimes.append(runtime)
    # Import as a module because run() clears the __main__ namespace.
    probe = ("import sys; sys.path.insert(0,sys.argv[1]); "
             "import profile_native_calls as p; sys.path.pop(0); p.instrument(sys.argv[2])")
    reduction = "def f(n):\n    s=0\n    for i in range(n): s+=i*i\n    return s\n"
    programs = {
        "filtered": "def f(n): return [i*i+2 for i in range(n) if i%3]\nprint(f(9))",
        "short": reduction + "print(f(5))",
        "long": reduction + "print(f(50000))",
        "sequence": "def f(xs): return [x*3 for x in xs]\nprint(f([2,5,1]))",
        "branch": ("def first(n): return [i+8 for i in range(n)]\n"
                   "def second(n): return [i-9 for i in range(n)]\n"
                   "def choose(n,flag):\n    if flag: return first(n)\n    return second(n)\n"
                   "print(len(choose(1000,False)))"),
        "repeated": "def f(n): return [i*2 for i in range(n)]\nfor n in range(32): print(len(f(n)))",
    }
    results = {}
    with TemporaryDirectory() as folder:
        script = Path(folder) / "app.py"
        for name, source in programs.items():
            script.write_text("import os\n" + source + "\n", encoding="utf-8")
            expected = subprocess.check_output([sys.executable, "-I", "-B", script], timeout=20)
            samples = results[name] = [[], []]
            for i in range(args.rounds):
                for lane in ((1, 0) if i % 2 else (0, 1)):
                    with TemporaryDirectory(dir=folder) as work:
                        path = Path(work)
                        result = subprocess.run([runtimes[lane], "-I", "-B", "-c", probe, lab, script],
                                                cwd=work, env=environment(path), capture_output=True, timeout=20)
                        if result.returncode or result.stdout != expected:
                            raise RuntimeError((lane, name, result.returncode, result.stderr[-500:]))
                        row = json.loads(result.stderr)
                        row["recipes"] = len(list(path.rglob("*.rps")))
                        samples[lane].append(row)
            for label, sample in zip(("baseline", "candidate"), samples):
                print(name, label, {k: median(row.get(k, 0) for row in sample)
                                    for k in ("runner_ns", "install_ns", "stage_ns", "flush_ns",
                                              "restore_ns", "attempts", "installed", "recipes")}, flush=True)
    args.output.write_text(json.dumps({"runtimes": list(map(str, runtimes)), "samples": results}, indent=2))


if __name__ == "__main__":
    main()
