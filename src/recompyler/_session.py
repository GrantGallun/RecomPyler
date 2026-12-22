"""Run one trusted script repeatedly, keeping imported modules alive."""
from contextvars import copy_context
import gc
import os
import sys
from time import perf_counter_ns
from types import ModuleType


class _InputError(Exception):
    pass


def _jobs(args):
    if args.repeat is not None:
        for _ in range(args.repeat):
            yield args.state, args.script_args
        return
    import json
    if args.jobs == "-":
        stream = getattr(sys.stdin, "buffer", sys.stdin)
    else:
        try:
            stream = open(args.jobs, "rb")
        except OSError as exc:
            raise _InputError(str(exc)) from exc
    try:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                argv = json.loads(line)
            except ValueError as exc:
                raise _InputError(f"{args.jobs}, line {number}: {exc}") from exc
            state = args.state
            if isinstance(argv, dict):
                # A single request can ask for stronger isolation. Never let
                # input data downgrade the caller's process boundary.
                if argv.keys() != {"state", "args"} or argv["state"] != "process":
                    raise _InputError(f"{args.jobs}, line {number}: expected state=process and args")
                state, argv = "process", argv["args"]
            if not isinstance(argv, list) or any(type(s) is not str or "\0" in s for s in argv):
                raise _InputError(f"{args.jobs}, line {number}: expected a JSON array of argument strings")
            yield state, [*args.script_args, *argv]
    finally:
        if args.jobs != "-":
            stream.close()


def _drop_local_modules(before, directory):
    """Discard new, purely local Python module trees. Keep native packages intact."""
    root = os.path.normcase(os.path.join(directory, ""))
    library = os.path.normcase(os.path.join(sys._stdlib_dir, "")) if sys._stdlib_dir else None
    local, keep = [], set()
    for name in sys.modules.keys() - before:
        module = sys.modules.get(name)
        if type(name) is not str or not isinstance(module, ModuleType):
            continue
        top = name.partition(".")[0]
        origin = vars(module).get("__file__")
        if type(origin) is not str:
            # Namespace packages can contain both local and installed trees.
            continue
        path = os.path.normcase(os.path.abspath(origin))
        if (path.startswith(root) and not (library and path.startswith(library))
                and path.endswith((".py", ".pyc"))
                and "site-packages" not in path[len(root):].split(os.sep)):
            local.append((name, top, module))
        else:
            keep.add(top)
    for name, top, module in local:
        if top in keep:
            continue
        # A retained parent (e.g. a namespace package) otherwise still serves
        # the old module on "from parent import child".
        parent, _, leaf = name.rpartition(".")
        package = sys.modules.get(parent)
        if isinstance(package, ModuleType) and vars(package).get(leaf) is module:
            del vars(package)[leaf]
        sys.modules.pop(name, None)


def _run_one(code, script, arguments, pipe, local):
    # Replace the module too, so import __main__ and pickling see this job.
    main = ModuleType("__main__")
    main.__file__ = code.co_filename
    main.__cached__ = None
    previous = sys.modules["__main__"]
    argv, original, path = sys.argv, sys.orig_argv, sys.path
    streams = sys.stdin, sys.stdout, sys.stderr
    cwd = os.getcwd()
    environ = os.environ
    saved = environ.copy()
    null = open(os.devnull, "r") if pipe else None
    if local:
        before = set(sys.modules)
    try:
        sys.modules["__main__"] = main
        sys.argv = [script, *arguments]
        sys.orig_argv = [sys.executable, *sys.argv]
        sys.path = path.copy()
        if not sys.flags.safe_path:
            sys.path.insert(0, os.path.dirname(code.co_filename))
        if null is not None:
            sys.stdin = null
        try:
            exec(code, main.__dict__)
        except SystemExit as exc:
            if exc.code is not None and not (isinstance(exc.code, int) and exc.code == 0):
                raise
    finally:
        sys.modules["__main__"] = previous
        sys.argv, sys.orig_argv, sys.path = argv, original, path
        sys.stdin, sys.stdout, sys.stderr = streams
        if null is not None:
            null.close()
        os.environ = environ
        for key in environ.keys() - saved.keys():
            del environ[key]
        for key, value in saved.items():
            if environ.get(key) != value:
                environ[key] = value
        os.chdir(cwd)
        if local:
            _drop_local_modules(before, os.path.dirname(code.co_filename))
        # Publish partial output before a traceback or the next request.
        # A broken stream must not replace the original job exception.
        failed = sys.exc_info()[0] is not None
        for stream in streams[1:]:
            try:
                stream.flush()
            except Exception:
                if not failed:
                    raise


def _process(args, arguments, arrays):
    """Let the ordinary runner own the whole lifecycle, including atexit."""
    import subprocess

    runtime = os.path.dirname(sys.executable)
    launcher = os.path.join(os.path.dirname(runtime), "recompyler.exe")
    if (os.path.isfile(os.path.join(runtime, "Lib", "site-packages", "_recompyler_entry.py"))
            and os.path.isfile(launcher)):
        command = [launcher, "run"]
    else:
        command = [sys.executable, "-m", "recompyler", "run"]
    if args.no_jit:
        command.append("--no-jit")
    if args.stats:
        command.append("--stats")
    command.extend([os.path.abspath(args.script) if args.script.startswith("-") else args.script, *arguments])
    env = dict(os.environ, RECOMPYLER_ARRAY_LOOPS="1" if arrays else "0")
    try:
        child = subprocess.run(command, env=env, stdin=subprocess.DEVNULL if args.jobs == "-" else None)
    except OSError as exc:
        raise _InputError(f"cannot start job: {exc}") from exc
    return child.returncode if child.returncode >= 0 else 128 - child.returncode


def _preload(filename):
    # Don't let preloading run a script-local numpy.py before any request.
    from importlib.util import find_spec
    directory = os.path.dirname(filename)
    path = sys.path
    try:
        if not sys.flags.safe_path:
            sys.path = [directory, *path]
        spec = find_spec("numpy")
        if spec is None or not spec.origin:
            raise _InputError("NumPy is unavailable for preloading")
        origin = os.path.normcase(os.path.abspath(spec.origin))
        if (origin == os.path.normcase(os.path.join(directory, "numpy.py"))
                or origin.startswith(os.path.normcase(os.path.join(directory, "numpy", "")))):
            raise _InputError("cannot preload a script-local NumPy module")
        import numpy
    except ImportError as exc:
        raise _InputError(f"cannot preload NumPy: {exc}") from exc
    finally:
        sys.path = path


def run_session(args):
    arrays = not args.no_jit and (args.arrays or os.environ.get("RECOMPYLER_ARRAY_LOOPS") == "1")
    filename = os.path.abspath(args.script)
    hits = report = policy = native = None
    if args.state == "process":
        if not os.path.isfile(filename):
            print(f"recompyler session: no such script: {filename}", file=sys.stderr)
            return 2
    else:
        try:
            with open(filename, "rb") as source:
                raw = source.read()
            code = compile(raw, filename, "exec", dont_inherit=True)
            if args.state == "auto":
                from ._session_policy import SessionPolicy
                policy = SessionPolicy(raw, filename, learn=not args.no_jit, persist=True, arrays=arrays)
            del raw
        except OSError as exc:
            print(f"recompyler session: {exc}", file=sys.stderr)
            return 2
    if arrays and args.state != "process":
        import _imp
        if os.environ.get("RECOMPYLER_IMPORT_PACK") != "0" and _imp.is_frozen("_recompyler_imports"):
            from _recompyler_imports import install, report
            install()
        from ._array_loops import arm_script, disarm_script
        hits = arm_script(filename, args.stats, compiled=code, repeats=args.repeat or 1)

    jobs = _jobs(args)
    try:
        if ((args.native or args.state == "auto") and not args.no_jit
                and os.environ.get("RECOMPYLER_JIT") != "0"):
            from ._session_native import start_session
            native = start_session(code)
        if args.preload_numpy:
            _preload(filename)
        if args.stats:
            print(f"[recompyler] session=ready state={args.state} preload_numpy={int(args.preload_numpy)}",
                  file=sys.stderr, flush=True)
        for index, (state, arguments) in enumerate(jobs, 1):
            automatic = state == "auto"
            reason = "explicit"
            if automatic:
                state, reason = policy.choose(arguments)
            route = f" reason={reason}" if policy is not None else ""
            if state == "process":
                start = perf_counter_ns()
                status = _process(args, arguments, arrays)
                elapsed = (perf_counter_ns() - start) / 1e6
                if automatic and not status and reason in ("timing-trial", "measured-faster", "cached-faster"):
                    policy.observe(arguments, state, elapsed)
                if args.stats:
                    print(f"[recompyler] job={index} state=process status={status}{route} wall_ms={elapsed:.3f}",
                          file=sys.stderr, flush=True)
                if status:
                    return status
                continue
            if hits is not None:
                hits[0] = 0
            start = perf_counter_ns()
            if native:
                native.begin(arguments)
            try:
                copy_context().run(_run_one, code, args.script, arguments, args.jobs == "-", state == "local")
            finally:
                if native:
                    native.end()
            # A script-defined function can hold its globals, including large
            # arrays, in a cycle. Reclaim young cycles between requests.
            gc.collect(0)
            elapsed = (perf_counter_ns() - start) / 1e6
            if automatic:
                policy.observe(arguments, state, elapsed)
                route = f" state={state}{route}"
            if args.stats:
                if native:
                    route += native.stats()
                print(f"[recompyler] job={index} array_loops={hits[0] if hits else 0}{route} "
                      f"wall_ms={elapsed:.3f}", file=sys.stderr, flush=True)
    except _InputError as exc:
        print(f"recompyler session: {exc}", file=sys.stderr)
        return 2
    finally:
        jobs.close()
        if native:
            native.close()
        if hits is not None:
            disarm_script()
    if policy is not None:
        policy.save()
    if args.stats and report:
        report()
    return 0
