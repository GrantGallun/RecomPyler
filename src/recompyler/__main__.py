import sys


def positive(value):
    number = int(value)
    if number < 1:
        import argparse

        raise argparse.ArgumentTypeError("must be positive")
    return number


def quick_run(argv):
    """The arguments of a plain ``run`` command line (``run [--plan P] [--json J]
    [--force] script args...``), or None for anything else, which argparse parses.
    Building the full parser loads modules a script that compiles nothing would
    otherwise not pay for."""
    if argv[:1] != ["run"]:
        return None
    options, at = {"plan": None, "json": None, "force": False}, 1
    while at < len(argv) and argv[at].startswith("-"):
        flag = argv[at]
        if flag == "--force":
            options["force"] = True
            at += 1
        elif flag in ("--plan", "--json") and at + 1 < len(argv) and not argv[at + 1].startswith("-"):
            options[flag[2:]] = argv[at + 1]
            at += 2
        else:
            return None
    if at >= len(argv) or options["plan"] is None:
        return None
    from pathlib import Path

    forwarded = argv[at + 1:]
    return argparse_free(command="run", plan=Path(options["plan"]), json=options["json"] and Path(options["json"]),
                         force=options["force"], script=Path(argv[at]),
                         script_args=forwarded[1:] if forwarded[:1] == ["--"] else forwarded)


class argparse_free:
    def __init__(self, **values):
        self.__dict__.update(values)


def _session_error(args):
    if args.library_package:
        if not args.native:
            return "--library-package requires --native"
        for name in args.library_package:
            if (not all(part.isidentifier() for part in name.split("."))
                    or name.partition(".")[0] in ("recompyler", "__main__")):
                return f"invalid library package: {name!r}"
    if args.native and (args.no_jit or args.state == "process"):
        return "--native needs a persistent interpreter with compilation enabled"
    if args.preload_numpy and args.state == "process":
        return "--preload-numpy needs a persistent interpreter"
    if args.arrays and args.no_jit:
        return "--arrays and --no-jit are mutually exclusive"


def quick_session(argv):
    """Parse ordinary sessions without constructing every CLI subparser.

    Help, errors, abbreviations and unusual spellings go to argparse.
    Once the script is reached, all remaining switches belong to it.
    """
    args = argparse_free(version=False, command="session", repeat=None, jobs=None,
                         state="shared", preload_numpy=False, native=False,
                         arrays=False, no_jit=False, stats=False, library_package=[])
    at = 1
    while at < len(argv) and argv[at].startswith("-"):
        flag = argv[at]
        at += 1
        if flag in ("--native", "--stats", "--arrays", "--no-jit", "--preload-numpy"):
            setattr(args, flag[2:].replace("-", "_"), True)
            continue
        if flag not in ("--repeat", "--jobs", "--state", "--library-package") or at == len(argv):
            return None
        value = argv[at]
        at += 1
        if value.startswith("-") and value != "-":
            return None
        if flag == "--repeat":
            if not value.isdecimal() or len(value) > 18 or int(value) < 1:
                return None
            args.repeat = int(value)
        elif flag == "--jobs":
            args.jobs = value
        elif flag == "--library-package":
            args.library_package.append(value)
        elif value in ("shared", "local", "auto", "process"):
            args.state = value
        else:
            return None
    if (at == len(argv) or (args.repeat is None) == (args.jobs is None)
            or _session_error(args)):
        return None
    args.script = argv[at]
    args.script_args = argv[at + 1:]
    if args.script_args[:1] == ["--"]:
        args.script_args = args.script_args[1:]
    return args


def report_conflict(output, script, plan=None):
    """Return the input label if the resolved report path would overwrite it."""
    if output is not None:
        for label, path in (("script", script), ("plan", plan)):
            if path is not None and (output == path.resolve() or (
                    output.exists() and path.exists() and output.samefile(path))):
                return label
    return None


def run_main(args):
    from .runner import print_run, run_script

    script = args.script.resolve()
    if not script.is_file():
        return None
    if not args.plan.is_file():
        return None
    if args.json:
        args.json = args.json.resolve()
        if report_conflict(args.json, script, args.plan):
            return None  # Let argparse report the input conflict.
    report = run_script(script, args.script_args, args.plan.resolve(), args.force)
    print_run(report)
    if args.json:
        import json

        try:
            args.json.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        except OSError as exc:
            print(f"recompyler: could not write report: {exc}", file=sys.stderr)
            return 2
    if report["exit_code"] not in (None, 0):
        return report["exit_code"] if isinstance(report["exit_code"], int) else 1
    return 0


def run_library(script, arguments, *, reexec, **options):
    from .libraries.cli import ensure_entry_backend, run_script

    if reexec:
        ensure_entry_backend()
    return run_script(script, arguments, restore=False, **options)


def fork_run(script, arguments, cache_dir=None, *, jit="auto", stats=False):
    if sys.platform == "win32" and hasattr(sys, "_jit"):
        try:
            from _recompyler_adapter import adapter
        except ImportError:
            return None
        if hasattr(adapter, "run_file"):
            from _recompyler_run import run

            return run(adapter, script, arguments, cache_dir, jit=jit, stats=stats)
    return None


def _default_cache_root(cache_dir=None):
    import os
    from pathlib import Path
    if cache_dir is not None:
        return Path(cache_dir).resolve()
    env = os.environ.get("RECOMPYLER_LIBRARY_CACHE")
    if env:
        return Path(env).resolve()
    base = os.environ.get("RECOMPYLER_CACHE") or os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/.cache")
    return (Path(base) / "recompyler" / "typed-run").resolve()


def _dir_stats(path):
    total_bytes = 0
    file_count = 0
    if not path.exists():
        return 0, 0
    for item in path.rglob("*"):
        if item.is_file():
            file_count += 1
            try:
                total_bytes += item.stat().st_size
            except OSError:
                pass
    return file_count, total_bytes


def run_doctor(cache_dir=None):
    import ctypes
    import importlib.util
    from . import __version__

    print(f"RecomPyler {__version__}")
    print(f"  Python:        {sys.version.split()[0]} ({sys.executable})")
    has_hook = hasattr(ctypes.pythonapi, "PyUnstable_RPCode_SetNative")
    print(f"  Native hook:   {'available' if has_hook else 'unavailable (stock CPython; library/profile mode only)'}")
    adapter_status = "unavailable"
    features = []
    if has_hook:
        try:
            from _recompyler_adapter import adapter
            adapter_status = getattr(adapter, "__file__", "built-in")
            if hasattr(adapter, "install_tier0"):
                features.append("Tier-0 C kernels")
            if hasattr(adapter, "install_stencil"):
                features.append("Tier-0 Stencils + Generator Fusion")
            if hasattr(adapter, "install_fused_np"):
                features.append("NumPy AVX2 DAG Fusion")
            if hasattr(adapter, "open_warm_cache"):
                features.append("Tier-2 Warm Cache")
        except Exception as exc:
            adapter_status = f"error ({exc})"
    print(f"  Fork adapter:  {adapter_status}")
    if features:
        print(f"  Capabilities:  {', '.join(features)}")
    for pkg in ("llvmlite", "numpy", "numba"):
        spec = importlib.util.find_spec(pkg)
        if spec is not None:
            try:
                mod = __import__(pkg)
                ver = getattr(mod, "__version__", "installed")
            except Exception:
                ver = "installed"
            print(f"  {pkg + ':':14s} {ver}")
        else:
            print(f"  {pkg + ':':14s} not installed")
    croot = _default_cache_root(cache_dir)
    run_dir = croot / "run"
    entries = sum(1 for p in run_dir.iterdir() if p.is_dir()) if run_dir.is_dir() else 0
    files, nbytes = _dir_stats(croot)
    print(f"  Cache dir:     {croot} ({entries} cached scripts, {files} files, {nbytes / (1024 * 1024):.2f} MiB)")
    return 0


def run_cache_cmd(action, cache_dir=None):
    import shutil
    croot = _default_cache_root(cache_dir)
    run_dir = croot / "run"
    if action == "clean":
        if not croot.exists():
            print(f"Cache already empty: {croot}")
            return 0
        files, nbytes = _dir_stats(croot)
        shutil.rmtree(croot, ignore_errors=True)
        print(f"Cleared {files} files ({nbytes / (1024 * 1024):.2f} MiB) from {croot}")
        return 0
    entries = sum(1 for p in run_dir.iterdir() if p.is_dir()) if run_dir.is_dir() else 0
    files, nbytes = _dir_stats(croot)
    print(f"Cache dir:      {croot}")
    print(f"Cached scripts: {entries}")
    print(f"Files:          {files}")
    print(f"Size:           {nbytes / (1024 * 1024):.2f} MiB")
    return 0


def library_exit_status(report):
    if report["exit_message"] is not None:
        print(report["exit_message"], file=sys.stderr)
    return report["exit_code"] if report["exit_code"] is not None else 0


def main(argv=None):
    arguments = sys.argv[1:] if argv is None else list(argv)
    if argv is None and arguments[:1] == ["-m"]:
        arguments = ["run", *arguments]
    if arguments[:1] == ["session"]:
        session_args = quick_session(arguments)
        if session_args is not None:
            from ._session import run_session
            return run_session(session_args)
    if arguments in (["--version"], ["-V"]):
        from . import __version__
        print(f"recompyler {__version__}")
        return 0
    # Drop-in shorthand: `recompyler script.py [args...]` -> `recompyler run script.py [args...]`
    if arguments and not arguments[0].startswith("-") and arguments[0] not in (
        "run", "session", "tune", "profile", "compile", "map", "benchmark", "doctor", "cache"
    ):
        from os.path import isfile
        if isfile(arguments[0]):
            arguments = ["run", *arguments]
    if len(arguments) >= 2 and arguments[0] == "run":
        import os
        from os.path import isfile

        jit_mode = "auto"
        strict_np_reduce = False
        fast_mode = False
        show_stats = False
        script_idx = 1
        while script_idx < len(arguments) and arguments[script_idx] in (
            "--jit", "--async-jit", "--no-jit", "--fast", "--strict-np-reduce", "--stats"
        ):
            fl = arguments[script_idx]
            if fl == "--jit":
                jit_mode = "eager"
            elif fl == "--async-jit":
                jit_mode = "async"
            elif fl == "--no-jit":
                jit_mode = "off"
            elif fl == "--fast":
                fast_mode = True
            elif fl == "--strict-np-reduce":
                strict_np_reduce = True
            elif fl == "--stats":
                show_stats = True
            script_idx += 1
        as_module = argv is None and arguments[script_idx:script_idx + 1] == ["-m"]
        if as_module and (script_idx + 1 == len(arguments) or arguments[script_idx + 1].startswith("-")):
            print("recompyler run -m requires a module name", file=sys.stderr)
            return 2
        if as_module or (script_idx < len(arguments) and not arguments[script_idx].startswith("-")
                         and isfile(arguments[script_idx])):
            if fast_mode:
                os.environ["RECOMPYLER_FAST"] = "1"
            if strict_np_reduce:
                os.environ["RECOMPYLER_STRICT_NP_REDUCE"] = "1"
            forwarded = arguments[script_idx + 1:]
            if as_module:
                from _recompyler_run import run_module
                return run_module(forwarded[0], forwarded[1:], jit=jit_mode, stats=show_stats)
            if argv is None:
                status = fork_run(arguments[script_idx], forwarded, jit=jit_mode, stats=show_stats)
                if status is not None:
                    return status
            if forwarded[:1] == ["--"]:
                forwarded = forwarded[1:]
            return library_exit_status(run_library(arguments[script_idx], forwarded, reexec=argv is None))
    quick = quick_run(arguments)
    if quick is not None:
        status = run_main(quick)
        if status is not None:
            return status
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(
        prog="recompyler",
        description="Automatic multi-tier native compiler and fusion engine for Python and NumPy.",
        epilog="Shorthand: `recompyler script.py [args...]` runs a script directly (same as `recompyler run script.py [args...]`).",
    )
    parser.add_argument("-V", "--version", action="store_true", help="print version and exit")
    commands = parser.add_subparsers(dest="command", required=True)
    session = commands.add_parser(
        "session", help="run repeated jobs with shared, local or separate process state",
        description="Run a trusted script with fresh globals for each job. Imports and process state "
                    "can persist. Use --state process for a new interpreter on every job.")
    jobs = session.add_mutually_exclusive_group(required=True)
    jobs.add_argument("--repeat", type=positive, metavar="N", help="run the same arguments N times")
    jobs.add_argument("--jobs", metavar="FILE", help="append one JSON array of strings per line, or - for stdin")
    session.add_argument("--state", choices=("shared", "local", "process", "auto"), default="shared",
                         help="keep imports (default), reset local helpers, isolate jobs, or select per job with auto")
    session.add_argument("--preload-numpy", action="store_true",
                         help="load NumPy before accepting jobs in a persistent interpreter")
    mode = session.add_mutually_exclusive_group()
    session.add_argument("--native", action="store_true", help="compile eligible script and imported Python functions (included in auto)")
    session.add_argument("--library-package", action="append", default=[], metavar="NAME",
                         help="limit library entry discovery to this package and its submodules, including dynamic imports (repeatable, requires --native)")
    mode.add_argument("--arrays", action="store_true", help="enable experimental NumPy loop compilation")
    mode.add_argument("--no-jit", action="store_true", help="disable session compilation and import pack")
    session.add_argument("--stats", action="store_true", help="print per-job timing and loop hits on stderr")
    session.add_argument("script")
    session.add_argument("script_args", nargs=argparse.REMAINDER)
    tune = commands.add_parser("tune", help="compare warm execution routes for a repeatable workload",
                               description="Run a replay-safe batch script up to 13 times plus 11 per tested function. "
                               "File writes and other side effects repeat. A consistent result sets "
                               "the warm route for this script, working directory and arguments.")
    tune.add_argument("--functions", type=int, default=0, metavar="N",
                      help="also test excluding up to N cached functions, largest first (0-32)")
    tune.add_argument("script", type=Path)
    tune.add_argument("script_args", nargs=argparse.REMAINDER)
    profile = commands.add_parser("profile", help="run a Python script and report its hotspots")
    profile.add_argument("--json", type=Path, help="also save the report as JSON")
    profile.add_argument("--format", choices=("text", "compact"), default="text",
                         help="emit a human-readable report or versioned compact JSON")
    profile.add_argument("--limit", type=positive, default=128,
                         help="compiler-attempt ceiling (default: 128); hotspot count with --no-compile")
    profile.add_argument("--samples", type=positive, default=64, help="maximum captured calls per helper")
    profile.add_argument("--no-compile", action="store_true", help="only profile the script")
    profile.add_argument("--include", type=Path, action="append", default=[], metavar="PATH",
                         help="also time functions in this file or folder (repeatable)")
    profile.add_argument("--types", action="append", default=[], metavar="SOURCE=TYPE[,TYPE]",
                         help="number types an input can select, e.g. args.exact=int,float; "
                              "those variants are checked and built too (repeatable)")
    profile.add_argument("script", type=Path)
    profile.add_argument("script_args", nargs=argparse.REMAINDER)
    deps = commands.add_parser("map", help="show a script's call graph, regions and what depends on its inputs")
    deps.add_argument("--plan", type=Path, help="a JSON report from recompyler profile, for calls and times")
    deps.add_argument("--json", type=Path, help="also save the map as JSON")
    deps.add_argument("script", type=Path)
    run = commands.add_parser("run", help="run a script with automatic native compilation and fusion",
                              epilog="Use run [--stats] -m package.module [args...] to launch a module. "
                                     "The portable Windows launcher also accepts run --native for "
                                     "closed numeric scripts. Warm hits skip Python startup and site hooks.")
    run.add_argument("--plan", type=Path, help="a JSON report from recompyler profile")
    run.add_argument("--cache-dir", type=Path, help="library decision and native artifact cache")
    run.add_argument("--library-package", action="append", default=[], help="limit opt-in imports to this package (repeatable)")
    run.add_argument("--library-profile", action="store_true", help="count library calls without retaining arguments")
    run.add_argument("--json", type=Path, help="also save the call counts as JSON")
    run.add_argument("--force", action="store_true",
                     help="use the recommended functions even if loading the compiler costs more than they save")
    run.add_argument("--async-jit", action="store_true",
                     help="experimentally compile sampled hot code in a private background process")
    run.add_argument("--jit", action="store_true",
                     help="compile hot loops eagerly mid-run on cold executions")
    run.add_argument("--no-jit", action="store_true",
                     help="disable automatic mid-run Tier-1 JIT on cold executions")
    run.add_argument("--fast", action="store_true",
                     help="opt in to register-fused SIMD reassociation for NumPy sum/mean/dot reductions")
    run.add_argument("--strict-np-reduce", action="store_true",
                     help="enforce strict bit-exact NumPy reductions (default)")
    run.add_argument("--stats", action="store_true",
                     help="print native compilation and fusion summary to stderr at exit")
    run.add_argument("script", type=Path)
    run.add_argument("script_args", nargs=argparse.REMAINDER)
    doc = commands.add_parser("doctor", help="inspect RecomPyler runtime, native adapter, and cache status")
    doc.add_argument("--cache-dir", type=Path, help="override cache directory")
    cache_cmd = commands.add_parser("cache", help="inspect or clean the compiled script cache")
    cache_cmd.add_argument("action", nargs="?", choices=("info", "clean"), default="info")
    cache_cmd.add_argument("--cache-dir", type=Path, help="override cache directory")
    aot = commands.add_parser("compile", help="prepare native artifacts for loaded package definitions")
    aot.add_argument("--cache-dir", type=Path)
    aot.add_argument("--json", type=Path)
    aot.add_argument("--budget", type=positive, default=120)
    aot.add_argument('--measure',metavar='WORKLOAD',help='offline whole-program admission using a shared benchmark workload')
    aot.add_argument('--measure-predictions',type=Path,help='independent saving models for exact candidate sets')
    aot.add_argument('--measure-split',default='libraries',choices=('libraries','train','cpu','cpu_long','cpu_scoreboard'))
    aot.add_argument("package")
    bench = commands.add_parser("benchmark", help="compare CPU and CUDA on a particle simulation")
    bench.add_argument("--json", type=Path, help="also save the results as JSON")
    bench.add_argument("--sizes", nargs="+", type=positive, default=[32, 512, 4096, 32768])
    bench.add_argument("--repeats", type=positive, default=3)
    bench.add_argument("--cpu-only", action="store_true")
    args = parser.parse_args(arguments)
    if args.command == "session":
        error = _session_error(args)
        if error:
            parser.error(error)
        from ._session import run_session
        return run_session(args)
    if args.command == "doctor":
        return run_doctor(args.cache_dir)
    if args.command == "cache":
        return run_cache_cmd(args.action, args.cache_dir)
    if getattr(args, "json", None):
        args.json = args.json.resolve()
        if args.command in ("run", "map"):
            conflict = report_conflict(args.json, args.script, args.plan)
            if conflict:
                parser.error(f"the report path must differ from the {conflict} path")

    compact = args.command == "profile" and args.format == "compact"
    if getattr(args, "json", None) or compact:
        import json

    if args.command == "tune":
        from ._run_tuning import tune_script
        try:
            return tune_script(args.script, args.script_args, functions=args.functions)
        except (OSError, RuntimeError, ValueError) as exc:
            parser.exit(1, f"recompyler tune: {exc}\n")
    if args.command == "run":
        script = args.script.resolve()
        if not script.is_file():
            parser.error(f"script does not exist: {script}")
        forwarded = args.script_args[1:] if args.script_args[:1] == ["--"] else args.script_args
        if args.plan is None:
            if args.force: parser.error('--force requires --plan')
            if argv is None and not (args.json or args.library_package or args.library_profile):
                import os
                if args.fast:
                    os.environ["RECOMPYLER_FAST"] = "1"
                if args.strict_np_reduce:
                    os.environ["RECOMPYLER_STRICT_NP_REDUCE"] = "1"
                jit_mode = "async" if args.async_jit else "eager" if args.jit else "off" if args.no_jit else "auto"
                status = fork_run(str(args.script), args.script_args, args.cache_dir,
                                  jit=jit_mode, stats=args.stats)
                if status is not None:
                    return status
            report = run_library(script, forwarded, reexec=argv is None, cache_dir=args.cache_dir,
                                 packages=args.library_package, profile=args.library_profile)
        else:
            if not args.plan.is_file(): parser.error(f"plan does not exist: {args.plan}")
            from .runner import print_run, run_script

            report = run_script(script, forwarded, args.plan.resolve(), args.force)
            print_run(report)
    elif args.command == "compile":
        import importlib.util
        if args.json:
            spec=importlib.util.find_spec(args.package)
            if spec and spec.origin and Path(spec.origin).is_file():
                source=Path(spec.origin).resolve()
                if args.json==source or args.json.exists() and args.json.samefile(source):
                    parser.error('the report path must differ from the package source')
        from .libraries.cli import compile_package
        report=compile_package(args.package,cache_dir=args.cache_dir,budget=args.budget,measure=args.measure,measure_split=args.measure_split,measure_predictions=args.measure_predictions)
        if args.json:
            for filename in report['source_files']:
                source=Path(filename)
                if args.json==source or args.json.exists() and source.exists() and args.json.samefile(source):
                    parser.error('the report path must differ from package source files')
        print(f"recompyler: prepared {report['prepared']}/{report['total']}, portable {report['portable']}, installed {report['installed']}",file=sys.stderr)
    elif args.command == "map":
        from .depmap import main_map

        script = args.script.resolve()
        if not script.is_file():
            parser.error(f"script does not exist: {script}")
        main_map(script, args.plan, args.json)
        return 0
    elif args.command == "profile":
        from .profiler import profile_script, print_profile
        from .variants import parse, print_variants

        try:
            declared = parse(args.types)
        except ValueError as exc:
            parser.error(str(exc))

        script = args.script.resolve()
        if not script.is_file():
            parser.error(f"script does not exist: {script}")
        if report_conflict(args.json, script):
            parser.error("the report path must differ from the script path")
        forwarded = args.script_args
        if forwarded[:1] == ["--"]:
            forwarded = forwarded[1:]
        report = profile_script(script, forwarded, args.limit, args.samples, not args.no_compile,
                                [path.resolve() for path in args.include], declared)
        if compact:
            from .report import compact_profile

            report = compact_profile(report)
            print(json.dumps(report, separators=(",", ":"), allow_nan=False), file=sys.stderr)
        else:
            print_profile(report)
            print_variants(report.get("declared"), sys.stderr)
    else:
        from .benchmark import benchmark, print_benchmark

        try:
            report = benchmark(args.sizes, args.repeats, args.cpu_only)
        except ImportError:
            parser.error('the benchmark requires the optional dependencies. Install with pip install ".[compile]"')
        print_benchmark(report)

    if args.json:
        try:
            args.json.write_text(json.dumps(report, indent=None if compact else 2,
                                            separators=(",", ":") if compact else None, allow_nan=False) + "\n",
                                 encoding="utf-8")
        except OSError as exc:
            parser.error(f"could not write report: {exc}")
    if args.command == 'run' and args.plan is None:
        return library_exit_status(report)
    if args.command == "run" and report["exit_code"] not in (None, 0):
        return report["exit_code"] if isinstance(report["exit_code"], int) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
