
"""Foreground side of the fork's automatic script cache."""
import marshal
import os
import sys
from _sha2 import sha256
from time import time_ns
from types import CodeType, FunctionType, ModuleType

_MISS = (EOFError, OSError, TypeError, ValueError)
_ROOT = os.path.dirname(os.path.abspath(__file__))
_WORKER = os.path.join(_ROOT, "recompyler", "_run_cache_worker.py")


def file_stamp(path):
    info = os.stat(path)
    return info.st_mtime_ns, info.st_size, info.st_ino


_GENERATOR = 0x20
# Larger control-flow graphs can dominate background compilation on code that
# ran briefly during import. Leave these to CPython's adaptive interpreter.
_MAX_CODE = 2304


def _sources(code):
    yield code
    for value in code.co_consts:
        if type(value) is CodeType:
            for child in _sources(value):
                if child.co_flags & _GENERATOR:
                    yield child


def _functions(namespace):
    for value in tuple(namespace.values()):
        if issubclass(type(value), type):
            yield from type.__dict__["__dict__"].__get__(value).values()
        else:
            yield value


def _snapshot(counts, limit, script):
    hot = {}
    for weak, entries in counts.values():
        code = weak()
        if code is None or len(code.co_code) > _MAX_CODE:
            continue
        entries = tuple(entry for entry, count in entries.items() if count >= limit)
        if entries:
            hot[id(code)] = code, entries
    if not hot:
        return {}

    filenames = {code.co_filename for code, _ in hot.values()}
    result = {}
    for name, module in tuple(sys.modules.items()):
        if type(module) is not ModuleType or type(name) is not str or name.startswith("recompyler"):
            continue
        namespace = vars(module)
        source = script if name == "__main__" else namespace.get("__file__")
        if type(source) is not str or (
                name != "__main__" and source not in filenames and f"<frozen {name}>" not in filenames):
            continue
        module_name = namespace.get("__name__")
        if type(module_name) is not str or module_name != name:
            continue

        functions, bindings, pending = {}, {}, []
        for value in _functions(namespace):
            if type(value) in (staticmethod, classmethod):
                value = value.__func__
            candidates = (value.fget, value.fset, value.fdel) if type(value) is property else (value,)
            for function in candidates:
                if (type(function) is FunctionType and function.__globals__ is namespace
                        and type(function.__module__) is str and function.__module__ == name
                        and any(id(code) in hot for code in _sources(function.__code__))):
                    pending.append(function)
        if not pending:
            continue

        while pending:
            function = pending.pop()
            code = function.__code__
            key = id(function)
            if key in functions:
                continue
            observed = tuple((child, hot[id(child)][1], child._co_code_adaptive)
                             for child in _sources(code) if id(child) in hot)
            functions[key] = code, observed
            for child in _sources(code):
                for global_name in child.co_names:
                    if global_name not in namespace or global_name in bindings:
                        continue
                    value = namespace[global_name]
                    if (type(value) is FunctionType and value.__globals__ is namespace
                            and len(value.__code__.co_code) <= _MAX_CODE):
                        bindings[global_name] = True, id(value)
                        pending.append(value)
                    elif (type(value).__name__ == "builtin_function_or_method"
                          and getattr(value, "__module__", None) in ("math", "builtins")
                          and (getattr(value, "__self__", None) is None
                               or type(getattr(value, "__self__", None)) is ModuleType)):
                        bindings[global_name] = 2, (value.__module__, value.__name__)
                    else:
                        # Preserve shadowing without persisting application data.
                        bindings[global_name] = False, None

        try:
            source = os.path.abspath(source)
            stamp = file_stamp(source)
        except OSError:
            continue
        result[name] = source, stamp, functions, bindings
    return result


def _ready(directory, source_stamp):
    try:
        with open(os.path.join(directory, "ready"), "rb") as stream:
            source, generation, names, inputs, retry_at = marshal.loads(stream.read(), allow_code=False)
        if (source != source_stamp or type(generation) is not str or not generation.isdecimal()
                or retry_at and time_ns() >= retry_at):
            return None
        pack = os.path.join(directory, generation)
        if (type(names) is tuple and all(type(name) is str for name in names)
                and all(file_stamp(os.path.join(pack, path)) == stamp for path, stamp in inputs)):
            return names, pack
    except _MISS:
        pass
    return None


def arm(adapter, script, cache_dir, paths):
    """Set up delivery or collect a snapshot at interpreter shutdown."""
    if sys._jit.is_enabled():
        return
    try:
        build = adapter.run_cache_build()
        if build is None:  # Keep the implicit cache invisible to audit hooks.
            return
        image = adapter.python_image()
        if image is None:
            return
        cache = cache_dir or os.environ.get("RECOMPYLER_LIBRARY_CACHE") or os.path.join(
            os.environ.get("RECOMPYLER_CACHE") or os.environ["LOCALAPPDATA"],
            "recompyler", "typed-run",
        )
        identity = marshal.dumps((os.path.normcase(script), image[0], adapter.COMPILER_DIGEST, build))
        directory = os.path.abspath(os.path.join(cache, "run", sha256(identity).hexdigest()))
        source_stamp = file_stamp(script)
    except (KeyError, OSError, ValueError):
        return

    ready = _ready(directory, source_stamp)
    if ready is not None:
        names, pack = ready
        if names:
            session = adapter.open_warm_cache(names, pack)
            if "__main__" in names:
                session.watch_main()
        return

    from atexit import register
    from _thread import allocate_lock, start_new_thread
    from _weakref import ref

    paths = tuple(os.path.abspath(path) for path in paths if type(path) is str)

    monitor = sys.monitoring
    # Leave the named debugger, coverage, profiler, and optimizer IDs free.
    tool = next((slot for slot in (4, 3) if monitor.get_tool(slot) is None), None)
    if tool is None:
        return
    counts = {}
    limit = 64
    disable = monitor.DISABLE
    events = monitor.events
    root = None

    def record(code, event, offset):
        key = id(code)
        item = counts.get(key)
        if item is None or item[0]() is not code:
            counts[key] = item = ref(code), {}
        locations = item[1]
        entry = event, offset
        locations[entry] = count = locations.get(entry, 0) + 1
        return disable if count >= limit else None

    def start(code, offset):
        nonlocal root
        if root is None:
            if code.co_name == "<module>" and code.co_filename == script:
                root = code
                monitor.set_local_events(tool, code, events.PY_RETURN)
            return disable
        return record(code, 1, offset if code.co_flags & 0x20 else None)

    def end(code, *_):
        if code is root:
            monitor.set_events(tool, 0)

    def resume(code, offset):
        return record(code, 2, offset)

    def jump(code, offset, destination):
        return record(code, 4, offset) if destination < offset else disable

    generation = f"{time_ns()}{os.getpid():010}"
    staging = os.path.join(directory, generation)
    task = os.path.join(staging, "feedback")
    pending = task + ".tmp"
    spawned = allocate_lock()
    spawned.acquire()
    launched = False

    def launch():
        nonlocal launched
        try:
            launched = adapter.spawn_run_compiler(_WORKER, task)
        except _MISS:
            pass
        finally:
            spawned.release()

    def finish():
        if monitor.get_tool(tool) != "recompyler run":
            return
        monitor.clear_tool_id(tool)
        monitor.free_tool_id(tool)
        try:
            if adapter.run_cache_build() is None or file_stamp(script) != source_stamp:
                return
            job = _snapshot(counts, limit, script)
            os.makedirs(staging)
            with open(pending, "wb") as stream:
                marshal.dump((source_stamp, paths, job), stream)
            os.replace(pending, task)
            # The small launcher has usually finished while the script ran.
            # Keep it alive until CreateProcess has returned on very short runs.
            with spawned:
                if not launched and not adapter.spawn_run_compiler(_WORKER, task):
                    os.unlink(task)
        except _MISS:
            pass  # Private cache failures never change the application's exit.

    try:
        start_new_thread(launch, ())
    except RuntimeError:
        spawned.release()  # Retry from finish when threads are unavailable.
    monitor.use_tool_id(tool, "recompyler run")
    monitor.register_callback(tool, events.PY_START, start)
    monitor.register_callback(tool, events.PY_RETURN, end)
    monitor.register_callback(tool, events.PY_UNWIND, end)
    monitor.register_callback(tool, events.PY_RESUME, resume)
    monitor.register_callback(tool, events.JUMP, jump)
    register(finish)
    monitor.set_events(tool, events.PY_START | events.PY_RESUME | events.JUMP | events.PY_UNWIND)


def arm_console(adapter, script):
    arm(adapter, os.path.abspath(script), None, sys.path)


def run(adapter, script, arguments, cache_dir=None):
    original = sys.orig_argv
    module = next((index for index in range(1, len(original) - 1)
                   if original[index:index + 2] == ["-m", "recompyler"]), None)
    paths = sys.path[not sys.flags.safe_path:]
    if module is not None:
        sys.orig_argv = [*original[:module], script, *arguments]
    sys.argv = [script, *arguments]
    script = os.path.abspath(script)
    if not sys.flags.safe_path:
        if module is not None:
            sys.path[0] = os.path.dirname(script)
        else:
            sys.path.insert(0, os.path.dirname(script))
    # runpy executed the CLI in the same module site initialization can
    # already have referenced. Remove CLI globals while keeping its identity.
    namespace = vars(sys.modules["__main__"])
    namespace.clear()
    namespace.update(__name__="__main__", __doc__=None, __package__=None,
                     __loader__=None, __spec__=None)
    try:
        arm(adapter, script, cache_dir, paths)
    except _MISS:
        pass
    skip_first_line = module is not None and "-x" in original[1:module]
    return adapter.run_file(script, skip_first_line)
