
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
        method_owners = {}
        class_methods = {}
        for cls_name, value in tuple(namespace.items()):
            if (type(value) is type and getattr(value, "__module__", None) == name
                    and getattr(value, "__qualname__", None) == cls_name):
                for attr_name, member in type.__dict__["__dict__"].__get__(value).items():
                    if (type(member) is FunctionType and member.__globals__ is namespace
                            and member.__module__ == name
                            and member.__qualname__ == f"{cls_name}.{attr_name}"
                            and len(member.__code__.co_code) <= _MAX_CODE):
                        method_owners[id(member)] = (cls_name, attr_name, member)
        cdo = 0
        if method_owners:
            try:
                import ctypes as _ct
                from recompyler._source_frames_native import layout as _frame_layout
                cdo = _frame_layout()["code_data_offset"]
            except Exception:
                cdo = 0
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
            observed = []
            for child in _sources(code):
                adaptive = child._co_code_adaptive
                locs = hot[id(child)][1] if id(child) in hot else ()
                hints = []
                if cdo and locs:
                    base = id(child) + cdo
                    n_bytes = len(adaptive)
                    for off in range(0, n_bytes - 18, 2):
                        op = adaptive[off]
                        if op in (182, 183):  # LOAD_ATTR_METHOD_NO_DICT / WITH_VALUES
                            ptr = _ct.c_void_p.from_address(base + off + 12).value
                            owner = method_owners.get(ptr)
                            if owner is not None:
                                cls_name, attr_name, mfn = owner
                                hints.append((off, ptr))
                                class_methods.setdefault(cls_name, {})[attr_name] = ptr
                                pending.append(mfn)
                if locs or child is code:
                    observed.append((child, locs, adaptive, tuple(hints)))
            functions[key] = code, tuple(observed)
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
        for cls_name, methods_map in class_methods.items():
            bindings[cls_name] = 3, methods_map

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


def _find_function(code, cache):
    fn_ref = cache.get(id(code))
    if fn_ref is not None:
        fn = fn_ref()
        if fn is not None and fn.__code__ is code:
            return fn
    from _weakref import ref
    for name, module in tuple(sys.modules.items()):
        if type(module) is not ModuleType or type(name) is not str or name.startswith("recompyler"):
            continue
        namespace = vars(module)
        for value in _functions(namespace):
            if type(value) in (staticmethod, classmethod):
                value = value.__func__
            candidates = (value.fget, value.fset, value.fdel) if type(value) is property else (value,)
            for fn in candidates:
                if type(fn) is FunctionType:
                    cache[id(fn.__code__)] = ref(fn)
                    if fn.__code__ is code:
                        return fn
    return None


def arm(adapter, script, cache_dir, paths, *, jit=False):
    """Set up delivery or collect a snapshot at interpreter shutdown."""
    if sys._jit.is_enabled():
        return
    if not jit and os.environ.get("RECOMPYLER_JIT") == "1":
        jit = True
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
    from _weakref import ref

    paths = tuple(os.path.abspath(path) for path in paths if type(path) is str)

    monitor = sys.monitoring
    # Leave the named debugger, coverage, profiler, and optimizer IDs free.
    tool = next((slot for slot in (4, 3) if monitor.get_tool(slot) is None), None)
    if tool is None:
        return
    counts = {}
    limit = 16
    jit_backedges = 1024
    jit_starts = 64
    disable = monitor.DISABLE
    events = monitor.events
    root = None
    jit_attempted = set()
    jit_handles = []
    fn_cache = {}
    jit_active_callers = set()
    global_events = events.PY_START | events.PY_RESUME | events.JUMP | events.PY_UNWIND
    compiling = False

    def _try_jit_compile(code, trigger_entry):
        nonlocal compiling
        key = id(code)
        if compiling or key in jit_attempted or len(code.co_code) > _MAX_CODE:
            return
        jit_attempted.add(key)
        compiling = True
        try:
            # Pause global monitoring so newly compiled native code can run unobserved.
            monitor.set_events(tool, 0)
            fn = _find_function(code, fn_cache)
            if fn is not None and not (fn.__module__ or "").startswith("recompyler"):
                from recompyler.ir import typed
                item = counts.get(key)
                # Compile ONLY the single outermost observed loop (or function start) at
                # Tier-1 opt_level=0 for sub-100ms cold-run latency; Tier-2 -O3 publishes at exit.
                chosen = trigger_entry
                if trigger_entry[0] == 4 and item is not None:
                    bks = [off for (ev, off), c in item[1].items() if ev == 4 and c >= 1]
                    if bks:
                        chosen = (4, max(bks))
                typed.compile_typed(fn, _observed={key: {chosen}}, opt_level=0)
                handle = typed._HANDLES.get(fn)
                if handle is not None:
                    jit_handles.append(fn)
            # Watch local CALL on the calling frame (e.g. run() or <module>) so subsequent
            # phases/functions in the script re-arm monitoring without observing compiled code.
            try:
                caller = sys._getframe(2)
                while caller is not None:
                    ccode = caller.f_code
                    if ccode is not code and id(ccode) not in jit_attempted:
                        if id(ccode) not in jit_active_callers:
                            jit_active_callers.add(id(ccode))
                            local_ev = events.CALL
                            if ccode is root:
                                local_ev |= events.PY_RETURN
                            monitor.set_local_events(tool, ccode, local_ev)
                        break
                    caller = caller.f_back
            except ValueError:
                pass
        except Exception:
            pass
        finally:
            compiling = False

    def on_call(code, offset, callable_obj, arg0):
        if compiling:
            return None
        target = getattr(callable_obj, "__code__", None)
        if target is None:
            return None
        tid = id(target)
        if tid in jit_attempted or len(target.co_code) > _MAX_CODE:
            return None
        mod = getattr(callable_obj, "__module__", None)
        if type(mod) is str and mod.startswith("recompyler"):
            return None
        monitor.set_events(tool, global_events)
        return None

    def record(code, event, offset):
        key = id(code)
        item = counts.get(key)
        if item is None or item[0]() is not code:
            counts[key] = item = ref(code), {}
        locations = item[1]
        entry = event, offset
        locations[entry] = count = locations.get(entry, 0) + 1
        if jit and key not in jit_attempted:
            threshold = jit_backedges if event == 4 else jit_starts
            if count >= threshold:
                _try_jit_compile(code, entry)
                return disable
            return None
        return disable if count >= limit else None

    def start(code, offset):
        nonlocal root
        if root is None:
            if code.co_name == "<module>" and code.co_filename == script:
                root = code
                local_ev = events.PY_RETURN | (events.CALL if jit else 0)
                monitor.set_local_events(tool, code, local_ev)
                if jit:
                    jit_active_callers.add(id(code))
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

    def finish():
        if monitor.get_tool(tool) != "recompyler run":
            return
        monitor.clear_tool_id(tool)
        monitor.free_tool_id(tool)
        if jit_handles:
            try:
                from recompyler.ir import typed
                while jit_handles:
                    fn = jit_handles.pop()
                    handle = typed._HANDLES.pop(fn, None)
                    if handle is not None:
                        handle.close()
            except Exception:
                pass
        try:
            if adapter.run_cache_build() is None or file_stamp(script) != source_stamp:
                return
            job = _snapshot(counts, limit, script)
            os.makedirs(staging)
            with open(pending, "wb") as stream:
                marshal.dump((source_stamp, paths, job), stream)
            os.replace(pending, task)
            if not adapter.spawn_run_compiler(_WORKER, task):
                os.unlink(task)
        except _MISS:
            pass  # Private cache failures never change the application's exit.

    monitor.use_tool_id(tool, "recompyler run")
    monitor.register_callback(tool, events.PY_START, start)
    monitor.register_callback(tool, events.PY_RETURN, end)
    monitor.register_callback(tool, events.PY_UNWIND, end)
    monitor.register_callback(tool, events.PY_RESUME, resume)
    monitor.register_callback(tool, events.JUMP, jump)
    if jit:
        monitor.register_callback(tool, events.CALL, on_call)
    register(finish)
    monitor.set_events(tool, global_events)


def arm_console(adapter, script):
    arm(adapter, os.path.abspath(script), None, sys.path)


def run(adapter, script, arguments, cache_dir=None, *, jit=False):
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
        arm(adapter, script, cache_dir, paths, jit=jit)
    except _MISS:
        pass
    skip_first_line = module is not None and "-x" in original[1:module]
    return adapter.run_file(script, skip_first_line)
