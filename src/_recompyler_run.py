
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
_STDLIB_DIR = os.path.normcase(os.path.dirname(os.path.abspath(os.__file__))) + os.sep
_STDLIB_SITE_DIR = os.path.normcase(os.path.join(os.path.dirname(os.path.abspath(os.__file__)), "site-packages")) + os.sep
_INTERNAL_MOD_PREFIXES = (
    "recompyler", "_recompyler", "importlib", "_frozen_importlib",
    "encodings", "pkgutil", "zipimport", "numpy", "llvmlite", "numba",
    "ctypes", "typing", "inspect", "warnings", "logging", "json", "re",
    "_distutils_hack", "setuptools", "pkg_resources", "packaging", "pip",
    "wheel", "importlib_metadata", "zipp", "site", "sysconfig", "six",
    "pytest", "_pytest", "pluggy",
)
_INTERNAL_SITE_SEGMENTS = tuple(
    os.sep + p + os.sep for p in (
        "recompyler", "numpy", "llvmlite", "numba", "setuptools",
        "pkg_resources", "_distutils_hack", "packaging", "pip",
        "wheel", "importlib_metadata", "zipp", "pytest", "_pytest", "pluggy",
    )
)
_IMPORT_HOOK_NAMES = frozenset(("find_spec", "find_module", "exec_module", "create_module", "load_module"))


def _is_internal_file(filename):
    if not filename or filename[0] == "<":
        return True
    nc = os.path.normcase(filename)
    # Exclude Python stdlib (Lib/ outside site-packages), while ALLOWING installed
    # third-party packages inside site-packages (except compiler/import/test toolkits).
    if nc.startswith(_STDLIB_DIR) and not nc.startswith(_STDLIB_SITE_DIR):
        return True
    if "site-packages" in nc:
        for seg in _INTERNAL_SITE_SEGMENTS:
            if seg in nc:
                return True
        base = os.path.basename(nc)
        if base.startswith(("_recompyler", "__editable__", "_editable")):
            return True
    return False


def _is_inside_import():
    try:
        f = sys._getframe(2)
        depth = 0
        while f is not None and depth < 32:
            if f.f_code.co_filename.startswith("<frozen importlib"):
                return True
            f = f.f_back
            depth += 1
    except ValueError:
        pass
    return False


def _is_internal_module(name):
    if type(name) is not str:
        return True
    for pref in _INTERNAL_MOD_PREFIXES:
        if name == pref or name.startswith(pref + "."):
            return True
    return False


def file_stamp(path):
    info = os.stat(path)
    return info.st_mtime_ns, info.st_size, info.st_ino


_GENERATOR = 0x20
# Larger control-flow graphs can dominate background compilation on code that
# ran briefly during import. Leave these to CPython's adaptive interpreter.
_MAX_CODE = 2304
_LOOP_OPCODES = frozenset((70, 75, 76))  # FOR_ITER, JUMP_BACKWARD, JUMP_BACKWARD_NO_INTERRUPT
_STREAM_NAMES = frozenset(("sum", "max", "min", "any", "all", "map", "filter", "zip", "enumerate"))
_UNSET = object()
_POLY = object()


def _may_have_stencil_loop(code):
    raw = code.co_code
    for op in raw[::2]:
        if op in _LOOP_OPCODES:
            return True
    for c in code.co_consts:
        if type(c) is CodeType:
            return True
    for nm in code.co_names:
        if nm in _STREAM_NAMES or (nm and nm == code.co_name):
            return True
    return False


def _sources(code):
    yield code
    for value in code.co_consts:
        if type(value) is CodeType and not (value.co_flags & 0x180):
            yield from _sources(value)


def _build_in_progress(directory):
    return _build_lease(directory, create=False) is False


def _build_lease(directory, *, create):
    """Return a held lease, None for a missing lease, or False on contention."""
    try:
        lease = open(os.path.join(directory, "building.lease"), "a+b" if create else "r+b")
    except FileNotFoundError:
        return None
    except OSError:
        return False

    from msvcrt import LK_NBLCK, locking

    # The kernel releases the byte-range lock when this descriptor closes or
    # its process dies. Never unlink the lease file: contenders must share it.
    try:
        lease.seek(0)
        locking(lease.fileno(), LK_NBLCK, 1)
    except OSError:
        lease.close()
        return False
    if create:
        return lease
    lease.close()
    return None


def _functions(namespace):
    for value in tuple(namespace.values()):
        if issubclass(type(value), type):
            yield from type.__dict__["__dict__"].__get__(value).values()
        else:
            yield value


_METHOD_DESCR_TYPE = type(str.lower)
_BUILTIN_CMETHOD_BY_PTR = {
    id(descr): (tp.__name__, aname)
    for tp in (str, bytes, int, float)
    for aname, descr in tp.__dict__.items()
    if type(descr) is _METHOD_DESCR_TYPE and aname not in ("format", "format_map", "translate")
}


def _snapshot(counts, limit, script, synth_feedback=None, call_targets=None):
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
        if type(module) is not ModuleType or _is_internal_module(name):
            continue
        namespace = vars(module)
        source = script if name == "__main__" else namespace.get("__file__")
        if type(source) is not str or _is_internal_file(source) or (
                name != "__main__" and source not in filenames):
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
        if method_owners or _BUILTIN_CMETHOD_BY_PTR:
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
                        if op in (181, 182, 183):  # LOAD_ATTR_METHOD_LAZY_DICT / NO_DICT / WITH_VALUES
                            ptr = _ct.c_void_p.from_address(base + off + 12).value
                            owner = method_owners.get(ptr)
                            if owner is not None:
                                cls_name, attr_name, mfn = owner
                                hints.append((off, ptr))
                                class_methods.setdefault(cls_name, {})[attr_name] = ptr
                                pending.append(mfn)
                            else:
                                cm = _BUILTIN_CMETHOD_BY_PTR.get(ptr)
                                if cm is not None:
                                    hints.append((off, ("cmethod", cm[0], cm[1])))
                if locs or child is code:
                    sfb = synth_feedback.get(id(child), ()) if synth_feedback else ()
                    chints = []
                    if call_targets:
                        cmap = call_targets.get(id(child))
                        if cmap:
                            for coff, cobj in cmap.items():
                                if type(cobj) is FunctionType and cobj.__globals__ is namespace:
                                    qn = getattr(cobj, "__qualname__", "")
                                    if ("<locals>" not in qn and "<lambda>" not in qn
                                            and len(cobj.__code__.co_code) <= _MAX_CODE):
                                        chints.append((coff, 1, id(cobj)))
                                        pending.append(cobj)
                                        if namespace.get(cobj.__name__) is cobj and cobj.__name__ not in bindings:
                                            bindings[cobj.__name__] = True, id(cobj)
                                elif (type(cobj).__name__ == "builtin_function_or_method"
                                      and getattr(cobj, "__module__", None) in ("math", "builtins")
                                      and (getattr(cobj, "__self__", None) is None
                                           or type(getattr(cobj, "__self__", None)) is ModuleType)):
                                    chints.append((coff, 2, (cobj.__module__, cobj.__name__)))
                    observed.append((child, locs, adaptive, tuple(hints), sfb, tuple(chints)))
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
                    elif type(value) is ModuleType and getattr(value, "__name__", None) == "math":
                        bindings[global_name] = 4, "math"
                    elif (isinstance(value, type) and getattr(value, "__module__", None) == name
                          and getattr(value, "__dictoffset__", 1) == 0
                          and getattr(value, "__weakrefoffset__", 1) == 0
                          and "__new__" not in value.__dict__
                          and type(value.__dict__.get("__init__")) is FunctionType
                          and len(value.__dict__["__init__"].__code__.co_code) <= _MAX_CODE):
                        init_fn = value.__dict__["__init__"]
                        pending.append(init_fn)
                        slots = tuple(k for k, v in value.__dict__.items()
                                      if type(v).__name__ == "member_descriptor")
                        bindings[global_name] = 5, ({"__init__": id(init_fn)}, slots)
                    else:
                        # Preserve shadowing without persisting application data.
                        bindings[global_name] = False, None
        for cls_name, methods_map in class_methods.items():
            cls_obj = namespace.get(cls_name)
            if (isinstance(cls_obj, type) and getattr(cls_obj, "__dictoffset__", 1) == 0
                    and getattr(cls_obj, "__weakrefoffset__", 1) == 0):
                slots = tuple(k for k, v in cls_obj.__dict__.items()
                              if type(v).__name__ == "member_descriptor")
                bindings[cls_name] = 5, (methods_map, slots)
            else:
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
        if type(module) is not ModuleType or _is_internal_module(name):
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


def _run_directory(adapter, script, cache_dir):
    build = adapter.run_cache_build()
    if build is None:  # Keep the implicit cache invisible to audit hooks.
        return None
    image = adapter.python_image()
    if image is None:
        return None
    cache = cache_dir or os.environ.get("RECOMPYLER_LIBRARY_CACHE") or os.path.join(
        os.environ.get("RECOMPYLER_CACHE") or os.environ["LOCALAPPDATA"], "recompyler", "typed-run",
    )
    identity = marshal.dumps((os.path.normcase(script), image[0], adapter.COMPILER_DIGEST, build))
    return os.path.abspath(os.path.join(cache, "run", sha256(identity).hexdigest()))


def _tune_marker(pack, arguments):
    fields = (os.path.normcase(os.getcwd()), tuple(arguments), os.environ.get("PYTHONPATH"),
              os.environ.get("RECOMPYLER_FAST"), os.environ.get("RECOMPYLER_STRICT_NP_REDUCE"),
              os.environ.get("RECOMPYLER_THREADS"))
    # Hash values independently of marshal's object-sharing references.
    key = sha256(repr(fields).encode("utf-8", "surrogatepass")).hexdigest()
    return os.path.join(pack, "bypass-" + key)


def arm(adapter, script, cache_dir, paths, *, jit="auto", stats=False):
    """Set up warm delivery, Tier-0 C kernels, auto Tier-1 JIT, and exit training."""
    if sys._jit.is_enabled():
        return
    show_stats = bool(stats or os.environ.get("RECOMPYLER_STATS") == "1")
    t_start_ns = time_ns()
    env_jit = os.environ.get("RECOMPYLER_JIT")
    if jit is True or env_jit == "1":
        jit_mode = "eager"
    elif jit is False or jit == "off" or env_jit == "0":
        jit_mode = "off"
    elif jit == "eager":
        jit_mode = "eager"
    else:
        jit_mode = "auto"
    try:
        directory = _run_directory(adapter, script, cache_dir)
        if directory is None:
            return
        source_stamp = file_stamp(script)
    except (KeyError, OSError, ValueError):
        return

    ready = _ready(directory, source_stamp)
    tier0_only = False
    if ready is not None:
        names, pack = ready
        if names:
            if jit_mode == "auto":
                marker = _tune_marker(pack, sys.argv[1:])
                trial = os.environ.pop("_RECOMPYLER_TUNE_TRIAL", None)
                if trial == "bypass:" + marker or (trial != "native:" + marker and os.path.isfile(marker)):
                    if show_stats:
                        from atexit import register
                        def _print_tuned_stats():
                            ms = (time_ns() - t_start_ns) / 1e6
                            print(f"[recompyler] mode=tuned-passthrough accelerated=0 wall={ms:.1f}ms",
                                  file=sys.stderr)
                        register(_print_tuned_stats)
                    return
            session = adapter.open_warm_cache(names, pack)
            if "__main__" in names:
                session.watch_main()
            if show_stats:
                from atexit import register as _reg
                def _print_warm_stats():
                    ms = (time_ns() - t_start_ns) / 1e6
                    mods = ", ".join(names)
                    extra = ""
                    get_rt = getattr(adapter, "runtime_stats", None)
                    if get_rt is not None:
                        try:
                            rs = get_rt()
                            extra = f" hits={rs['completions']}"
                            if rs["deopts"]:
                                extra += f" deopts={rs['deopts']}"
                            if rs["retired"]:
                                extra += f" retired={rs['retired']}"
                        except Exception:
                            pass
                    print(f"[recompyler] mode=warm-cache modules=[{mods}]{extra} wall={ms:.1f}ms", file=sys.stderr)
                _reg(_print_warm_stats)
            return
        # Empty Tier-2 pack: only arm zero-LLVM Tier-0/NumPy hooks if Cold #1 actually
        # used Tier-0 stencils or NumPy fusion; otherwise return immediately with ZERO
        # sys.monitoring overhead on uncompilable scripts (e.g. regex/OOP libraries)!
        use_tier0_marker = os.path.join(directory, "use-tier0")
        if (not os.path.isfile(use_tier0_marker)
                or not (hasattr(adapter, "install_tier0") or hasattr(adapter, "install_stencil")
                        or hasattr(adapter, "install_fused_np"))):
            if show_stats:
                from atexit import register as _reg
                def _print_pass_stats():
                    ms = (time_ns() - t_start_ns) / 1e6
                    print(f"[recompyler] mode=warm-passthrough accelerated=0 wall={ms:.1f}ms", file=sys.stderr)
                _reg(_print_pass_stats)
            return
        tier0_only = True
        jit_mode = "off"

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
    limit = 16
    jit_backedges = 1024
    jit_starts = 64
    disable = monitor.DISABLE
    events = monitor.events
    root = None
    has_tier0 = hasattr(adapter, "install_tier0")
    has_stencil = hasattr(adapter, "install_stencil")
    has_fused_np = hasattr(adapter, "install_fused_np")
    has_fast_tier0 = has_tier0 or has_stencil or has_fused_np
    tier0_checked = set()
    tier0_live_retried = set()
    np_checked = set()
    tier0_handles = []
    object_bound = set()
    bg_spawn_started = False
    bg_spawn_done = False
    bg_spawn_lock = allocate_lock()
    tier0_names = []
    stencil_names = []
    np_fused_names = []
    jit_names = []
    tier0_feedback = {}
    tier0_obs = []  # (code_id, obs_buf, seq_subscrs)
    caller_scanned = set()
    jit_attempted = set()
    jit_handles = []
    fn_cache = {}
    jit_active_callers = set()
    caller_call_counts = {}
    call_targets = {}
    call_probed = set()
    hot_loop_codes = []
    hot_loop_seen = set()
    compile_ns = 0
    jit_compile_ns = 0
    # Keep PY_UNWIND local to root only — putting it in global_events fires on every
    # caught StopIteration/KeyError/AttributeError across stdlib and libraries!
    global_events = events.PY_START | events.PY_RESUME | events.JUMP
    compiling = False
    auto_armed = (jit_mode == "eager")
    has_training_candidates = False
    finished = False
    done_lock = allocate_lock()
    done_lock.acquire()

    skip_cache = {}

    def _skip_code(code):
        cid = id(code)
        res = skip_cache.get(cid)
        if res is not None:
            return res
        res = code.co_name in _IMPORT_HOOK_NAMES or _is_internal_file(code.co_filename)
        skip_cache[cid] = res
        return res

    def _watch_code_for_rearm(ccode):
        cid = id(ccode)
        if cid not in jit_active_callers and caller_call_counts.get(cid, 0) < 64:
            jit_active_callers.add(cid)
            local_ev = events.CALL
            if ccode is root:
                local_ev |= events.PY_RETURN
            monitor.set_local_events(tool, ccode, local_ev)

    def _watch_caller_for_rearm(code, skip_frames):
        try:
            caller = sys._getframe(skip_frames)
            while caller is not None:
                ccode = caller.f_code
                if (ccode is not code and ccode.co_filename != __file__
                        and not _skip_code(ccode) and id(ccode) not in jit_attempted):
                    _watch_code_for_rearm(ccode)
                if ccode is root:
                    break
                caller = caller.f_back
        except ValueError:
            pass

    def _try_tier0_fn(fn, *, frame=None, caller_code=None, allow_retry=False, arg0=None):
        nonlocal compiling, compile_ns, has_training_candidates
        if not has_fast_tier0 or compiling or finished:
            return False
        code = getattr(fn, "__code__", None)
        if code is None or len(code.co_code) > 2048 or _skip_code(code):
            return False
        key = id(code)
        if key in jit_attempted:
            return False
        if not allow_retry and key in tier0_checked:
            return False
        if allow_retry and key in tier0_live_retried:
            return False
        mod = getattr(fn, "__module__", None)
        if _is_internal_module(mod):
            tier0_checked.add(key)
            return False
        tier0_checked.add(key)
        if allow_retry:
            tier0_live_retried.add(key)
        compiling = True
        t0_c = time_ns()
        try:
            handle = None
            sfb = ()
            backedges = ()
            extra_fbs = {}
            # Fixed Tier-0 patterns take 1–3 arguments and use range(len(...)).
            if (has_tier0 and len(code.co_code) <= 256 and 1 <= code.co_argcount <= 3
                    and "range" in code.co_names and "len" in code.co_names):
                from recompyler._tier0_match import match_tier0_with_feedback
                res = match_tier0_with_feedback(fn)
                if res is not None:
                    spec, sfb, backedges = res
                    handle = adapter.install_tier0(fn, *spec)
                    if handle is not None:
                        tier0_names.append(code.co_name)
            if handle is None and has_stencil and _may_have_stencil_loop(code):
                from recompyler._stencil_compile import compile_stencil_with_feedback
                sres = compile_stencil_with_feedback(fn, frame=frame, require_loop=True, arg0=arg0)
                if sres is not None:
                    sspec, sfb, backedges, extra_fbs, obs_buf, seq_subscrs, synth_calls = sres
                    handle = adapter.install_stencil(fn, *sspec)
                    if handle is not None:
                        stencil_names.append(code.co_name)
                        # Object-bound stencils (dict/list/set C-API helpers) already run at C-API
                        # speed; Tier-2 cannot beat them, so keep them out of the warm pack.
                        if any(ins[0] == 68 and (ins[4] in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 17, 27, 28, 29)
                                                  or 45 <= ins[4] <= 56 or 64 <= ins[4] <= 77)
                               for ins in sspec[2]):
                            object_bound.add(key)
                        if seq_subscrs:
                            tier0_obs.append((key, obs_buf, seq_subscrs))
                        if synth_calls:
                            call_targets.setdefault(key, {}).update(synth_calls)
            if handle is None and has_stencil and _may_have_stencil_loop(code) and hasattr(adapter, "install_listcomp_loops"):
                from recompyler._stencil_compile import compile_listcomp_loops
                lloops = compile_listcomp_loops(fn)
                if lloops:
                    lc_handle = adapter.install_listcomp_loops(fn, lloops)
                    if lc_handle is not None:
                        tier0_handles.append(lc_handle)
                        jit_attempted.add(key)
                        object_bound.add(key)
                        stencil_names.append(f"{code.co_name}[lc]")
                        # Pre-compile any global function callees so we can turn off
                        # sys.monitoring (required for _PyRP_Dispatch observed()==0).
                        _fg = getattr(fn, "__globals__", None)
                        if _fg:
                            compiling = False
                            for _gnm in code.co_names:
                                _gfn = _fg.get(_gnm)
                                if (type(_gfn) is FunctionType
                                        and not _is_internal_module(getattr(_gfn, "__module__", None))
                                        and id(_gfn.__code__) not in jit_attempted):
                                    _try_tier0_fn(_gfn, caller_code=None)
                            compiling = True
                        monitor.set_events(tool, 0)
                        if caller_code is not None and caller_code is not code and not _skip_code(caller_code):
                            _watch_code_for_rearm(caller_code)
                        return True
            if handle is not None:
                tier0_handles.append(handle)
                jit_attempted.add(key)
                if sfb:
                    tier0_feedback[key] = sfb
                for cid, cfb in extra_fbs.items():
                    if cid not in tier0_feedback:
                        tier0_feedback[cid] = cfb
                if key not in object_bound:
                    # Ensure Tier-2 exit trainer publishes an -O3 warm entry for Run #2.
                    titem = counts.get(key)
                    if titem is None or titem[0]() is not code:
                        counts[key] = titem = ref(code), {}
                    if titem[1].get((1, None), 0) < limit:
                        titem[1][(1, None)] = limit
                    has_training_candidates = True
                    if backedges:
                        outer_boff = max(backedges)
                        if titem[1].get((4, outer_boff), 0) < limit:
                            titem[1][(4, outer_boff)] = limit
                    if not tier0_only and not bg_spawn_started:
                        _kick_bg_spawn()
                monitor.set_events(tool, 0)
                if caller_code is not None and caller_code is not code and not _skip_code(caller_code):
                    _watch_code_for_rearm(caller_code)
                _watch_caller_for_rearm(code, 3)
                return True
        except Exception:
            pass
        finally:
            compile_ns += time_ns() - t0_c
            compiling = False
        return False

    def _try_tier0(code, *, frame=None, allow_retry=False):
        if not has_fast_tier0 or compiling or len(code.co_code) > 2048:
            return False
        key = id(code)
        if key in jit_attempted:
            return False
        if not allow_retry and key in tier0_checked:
            return False
        fn = _find_function(code, fn_cache)
        if fn is None:
            tier0_checked.add(key)
            return False
        return _try_tier0_fn(fn, frame=frame, allow_retry=allow_retry)

    def _try_fused_np(code, frame, *, min_size):
        nonlocal compiling, compile_ns
        if not has_fused_np or compiling or finished or "numpy" not in sys.modules:
            return False
        if len(code.co_code) > 1024 or _skip_code(code) or _is_inside_import():
            return False
        key = id(code)
        if key in jit_attempted:
            return False
        if min_size > 256 and key in np_checked:
            return False
        fn = _find_function(code, fn_cache)
        if fn is None:
            np_checked.add(key)
            return False
        mod = getattr(fn, "__module__", None)
        if _is_internal_module(mod):
            np_checked.add(key)
            return False
        compiling = True
        t0_c = time_ns()
        try:
            from recompyler._numpy_fusion import compile_fused_np
            nres = compile_fused_np(fn, frame=frame, min_size=min_size)
            if nres is not None:
                nspec, _ = nres
                handle = adapter.install_fused_np(fn, *nspec)
                if handle is not None:
                    tier0_handles.append(handle)
                    np_fused_names.append(code.co_name)
                    jit_attempted.add(key)
                    np_checked.add(key)
                    monitor.set_events(tool, 0)
                    _watch_caller_for_rearm(code, 3)
                    return True
            if min_size <= 256:
                np_checked.add(key)
        except Exception:
            np_checked.add(key)
        finally:
            compile_ns += time_ns() - t0_c
            compiling = False
        return False

    def _precompile_callees(caller_code):
        if not has_fast_tier0 or compiling or finished or _skip_code(caller_code):
            return
        ckey = id(caller_code)
        if ckey in caller_scanned:
            return
        caller_scanned.add(ckey)
        caller_fn = _find_function(caller_code, fn_cache)
        if caller_fn is None:
            return
        mod = getattr(caller_fn, "__module__", None)
        if _is_internal_module(mod):
            return
        g = caller_fn.__globals__
        if type(g) is not dict:
            return
        for nm in caller_code.co_names:
            callee = g.get(nm)
            if type(callee) is FunctionType and callee.__code__ is not caller_code:
                _try_tier0_fn(callee, caller_code=caller_code)

    def _try_jit_compile(code, trigger_entry):
        nonlocal compiling, compile_ns, jit_compile_ns
        key = id(code)
        # Bound foreground Tier-1 JIT budget (<= 250ms total compile time, <= 4 functions)
        # so cold runs never spend >1s compiling low-ROI functions.
        if (compiling or finished or key in jit_attempted or len(code.co_code) > _MAX_CODE
                or _skip_code(code) or len(jit_handles) >= 4 or jit_compile_ns >= 250_000_000
                or _is_inside_import()):
            return
        jit_attempted.add(key)
        compiling = True
        installed = False
        t0_c = time_ns()
        try:
            # Pause global monitoring while compiling on the main thread so native code runs unobserved.
            monitor.set_events(tool, 0)
            fn = _find_function(code, fn_cache)
            if fn is not None and not _is_internal_module(getattr(fn, "__module__", None)):
                from recompyler.ir import typed
                item = counts.get(key)
                # Compile ONLY the single outermost observed loop (or function start) at
                # Tier-1 opt_level=0 for low cold-run latency; Tier-2 -O3 publishes at exit.
                chosen = trigger_entry
                if trigger_entry[0] == 4 and item is not None:
                    bks = [off for (ev, off), c in item[1].items() if ev == 4 and c >= 1]
                    if bks:
                        chosen = (4, max(bks))
                fb_hints = {}
                cmap = call_targets.get(key)
                if cmap:
                    for coff, cobj in cmap.items():
                        if cobj is not _POLY:
                            fb_hints[("call", key, coff)] = cobj
                typed.compile_typed(fn, _observed={key: {chosen}}, opt_level=0,
                                    _feedback=(fb_hints or None))
                handle = typed._HANDLES.get(fn)
                if handle is not None:
                    jit_handles.append(fn)
                    jit_names.append(code.co_name)
                    installed = True
            _watch_caller_for_rearm(code, 3)
        except Exception:
            pass
        finally:
            dt_c = time_ns() - t0_c
            compile_ns += dt_c
            jit_compile_ns += dt_c
            compiling = False
            if not finished and not installed:
                monitor.set_events(tool, global_events)

    def _auto_watcher():
        nonlocal auto_armed
        # Dormant for 250 ms: short scripts finish before wakeup and never import llvmlite.
        # On long scripts, arm auto-JIT and ONLY re-enable local JUMP monitoring on the
        # bounded set of already-observed hot loop codes — never call restart_events()
        # globally across thousands of cold library/regex functions!
        if not done_lock.acquire(True, 0.25):
            if not finished:
                auto_armed = True
                try:
                    if monitor.get_events(tool) != 0 and hot_loop_codes:
                        for c_ref in tuple(hot_loop_codes):
                            lc = c_ref()
                            if lc is not None and id(lc) not in jit_attempted:
                                cur_ev = monitor.get_local_events(tool, lc)
                                monitor.set_local_events(tool, lc, cur_ev | events.JUMP)
                except Exception:
                    pass
        else:
            done_lock.release()

    def on_call(code, offset, callable_obj, arg0):
        if compiling or finished:
            return disable
        cid = id(code)
        if cid in call_probed:
            cmap = call_targets.setdefault(cid, {})
            prev = cmap.get(offset, _UNSET)
            if prev is _UNSET:
                if (type(callable_obj) is FunctionType and not callable_obj.__code__.co_freevars
                        and len(callable_obj.__code__.co_code) <= 512
                        and not _is_internal_file(callable_obj.__code__.co_filename)):
                    cmap[offset] = callable_obj
                elif (type(callable_obj).__name__ == "builtin_function_or_method"
                      and getattr(callable_obj, "__module__", None) in ("math", "builtins")
                      and (getattr(callable_obj, "__self__", None) is None
                           or type(getattr(callable_obj, "__self__", None)) is ModuleType)):
                    cmap[offset] = callable_obj
                else:
                    cmap[offset] = _POLY
            elif prev is not callable_obj:
                cmap[offset] = _POLY
            if cid not in jit_active_callers:
                return disable
        c_cnt = caller_call_counts.get(cid, 0) + 1
        caller_call_counts[cid] = c_cnt
        if c_cnt > 64:
            # Cap per-caller CALL callbacks so hot/polymorphic callers never cause a callback storm.
            try:
                cur = monitor.get_local_events(tool, code)
                if cur & events.CALL:
                    monitor.set_local_events(tool, code, cur & ~events.CALL)
            except Exception:
                pass
            jit_active_callers.discard(cid)
            return disable
        target = getattr(callable_obj, "__code__", None)
        if target is None or _skip_code(target) or len(target.co_code) > _MAX_CODE:
            return disable
        tid = id(target)
        if tid in jit_attempted:
            monitor.set_events(tool, 0)
            return None
        mod = getattr(callable_obj, "__module__", None)
        if _is_internal_module(mod):
            return disable
        if (has_fast_tier0 and type(callable_obj) is FunctionType
                and len(target.co_code) <= 2048):
            live_arg0 = None if arg0 is monitor.MISSING else arg0
            can_try = (tid not in tier0_checked) or (
                live_arg0 is not None and tid not in tier0_live_retried
                and (type(live_arg0) is FunctionType or type(live_arg0).__name__ == "builtin_function_or_method")
            )
            if can_try and _try_tier0_fn(callable_obj, caller_code=code, allow_retry=(tid in tier0_checked), arg0=live_arg0):
                return None
        if tid in tier0_checked and tid in counts:
            # Already checked and observed — disable this call site permanently!
            return disable
        monitor.set_events(tool, global_events)
        return disable

    def record(code, event, offset):
        nonlocal has_training_candidates
        if _skip_code(code):
            return disable
        key = id(code)
        item = counts.get(key)
        if item is None or item[0]() is not code:
            counts[key] = item = ref(code), {}
        locations = item[1]
        entry = event, offset
        locations[entry] = count = locations.get(entry, 0) + 1
        if count == limit and len(code.co_code) <= _MAX_CODE:
            has_training_candidates = True
        if count == limit and has_fast_tier0 and key not in jit_attempted and len(code.co_code) <= 2048:
            if key not in tier0_checked or key not in tier0_live_retried:
                try:
                    live_frame = sys._getframe(2)
                except ValueError:
                    live_frame = None
                if _try_tier0(code, frame=live_frame, allow_retry=(key in tier0_checked)):
                    return disable
            if has_fused_np and event == 1 and key not in jit_attempted and "numpy" in sys.modules:
                try:
                    live_frame = sys._getframe(2)
                except ValueError:
                    live_frame = None
                if live_frame is not None and _try_fused_np(code, live_frame, min_size=256):
                    return disable
        if event == 4 and count == limit and key not in hot_loop_seen and len(hot_loop_codes) < 16:
            hot_loop_seen.add(key)
            hot_loop_codes.append(ref(code))
            if key not in call_probed and len(call_probed) < 16:
                call_probed.add(key)
                try:
                    cur_ev = monitor.get_local_events(tool, code)
                    monitor.set_local_events(tool, code, cur_ev | events.CALL)
                except Exception:
                    pass
        if auto_armed and key not in jit_attempted:
            # In automatic mode, only spend synchronous LLVM compile time on hot LOOPS
            # (event == 4, backedge >= 1024), never on loop-free methods called 32 times!
            if event == 4:
                threshold = jit_backedges if jit_mode == "eager" else 1024
                if count >= threshold:
                    _try_jit_compile(code, entry)
                    return disable
                return None
            if jit_mode == "eager" and count >= jit_starts:
                _try_jit_compile(code, entry)
                return disable
            return disable if count >= limit else None
        return disable if count >= limit else None

    def start(code, offset):
        nonlocal root
        if root is None:
            if code.co_name == "<module>" and code.co_filename == script:
                root = code
                use_call = jit_mode != "off" or has_fast_tier0
                local_ev = events.PY_RETURN | (events.CALL if use_call else 0)
                monitor.set_local_events(tool, code, local_ev)
                if use_call:
                    jit_active_callers.add(id(code))
            return disable
        if _skip_code(code):
            return disable
        if has_fast_tier0 and code.co_filename == script and id(code) not in caller_scanned and code.co_names:
            _precompile_callees(code)
        if has_fused_np and "numpy" in sys.modules and id(code) not in jit_attempted and id(code) not in np_checked:
            try:
                live_frame = sys._getframe(1)
            except ValueError:
                live_frame = None
            if live_frame is not None and _try_fused_np(code, live_frame, min_size=65536):
                return disable
        return record(code, 1, offset if code.co_flags & 0x20 else None)

    def end(code, *_):
        if code is root:
            monitor.set_events(tool, 0)
            return None
        return disable

    def resume(code, offset):
        return disable if _skip_code(code) else record(code, 2, offset)

    def jump(code, offset, destination):
        if _skip_code(code):
            return disable
        return record(code, 4, offset) if destination < offset else disable

    generation = f"{time_ns()}{os.getpid():010}"
    staging = os.path.join(directory, generation)
    task = os.path.join(staging, "feedback")
    pending = task + ".tmp"

    def _run_bg_spawn():
        nonlocal bg_spawn_done
        try:
            if adapter.run_cache_build() is None or file_stamp(script) != source_stamp:
                return
            job = _snapshot(counts, limit, script, tier0_feedback, call_targets)
            if not job:
                return
            if _build_in_progress(directory) or _ready(directory, source_stamp) is not None:
                return
            os.makedirs(staging, exist_ok=True)
            if tier0_names or stencil_names or np_fused_names:
                try:
                    open(os.path.join(directory, "use-tier0"), "wb").close()
                except OSError:
                    pass
            with open(pending, "wb") as stream:
                marshal.dump((source_stamp, paths, job), stream)
            os.replace(pending, task)
            if not adapter.spawn_run_compiler(_WORKER, task):
                os.unlink(task)
            bg_spawn_done = True
        except Exception:
            pass
        finally:
            try:
                bg_spawn_lock.release()
            except RuntimeError:
                pass

    def _kick_bg_spawn():
        nonlocal bg_spawn_started
        if bg_spawn_started or tier0_only or _build_in_progress(directory):
            return
        bg_spawn_started = True
        bg_spawn_lock.acquire()
        try:
            start_new_thread(_run_bg_spawn, ())
        except Exception:
            bg_spawn_started = False
            bg_spawn_lock.release()

    def finish():
        nonlocal finished
        finished = True
        try:
            done_lock.release()
        except RuntimeError:
            pass
        if monitor.get_tool(tool) != "recompyler run":
            return
        monitor.clear_tool_id(tool)
        monitor.free_tool_id(tool)
        while tier0_handles:
            try:
                tier0_handles.pop().close()
            except Exception:
                pass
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
        if show_stats:
            ms = (time_ns() - t_start_ns) / 1e6
            parts = [f"mode={'tier0' if tier0_only else 'cold'}"]
            if os.environ.get("RECOMPYLER_FAST") == "1":
                parts.append("fast=on")
            if tier0_names:
                parts.append(f"tier0_c={len(tier0_names)}({','.join(tier0_names)})")
            if stencil_names:
                parts.append(f"stencils={len(stencil_names)}({','.join(stencil_names)})")
            if np_fused_names:
                parts.append(f"numpy_fused={len(np_fused_names)}({','.join(np_fused_names)})")
            if jit_names:
                parts.append(f"tier1_jit={len(jit_names)}({','.join(jit_names)})")
            if not (tier0_names or stencil_names or np_fused_names or jit_names):
                parts.append("accelerated=0")
            if compile_ns:
                parts.append(f"compile={compile_ns / 1e6:.1f}ms")
            get_rt = getattr(adapter, "runtime_stats", None)
            if get_rt is not None:
                try:
                    rs = get_rt()
                    if rs["completions"] or rs["deopts"] or rs["retired"]:
                        parts.append(f"hits={rs['completions']}")
                    if rs["deopts"]:
                        parts.append(f"deopts={rs['deopts']}")
                    if rs["retired"]:
                        parts.append(f"retired={rs['retired']}")
                except Exception:
                    pass
            parts.append(f"wall={ms:.1f}ms")
            print("[recompyler] " + " ".join(parts), file=sys.stderr)
        if bg_spawn_started:
            bg_spawn_lock.acquire()
            bg_spawn_lock.release()
        if tier0_only or not has_training_candidates or bg_spawn_done:
            return
        if _build_in_progress(directory):
            return
        for cid, obs_buf, seq_subscrs in tier0_obs:
            if obs_buf[0]:
                lmask = int.from_bytes(obs_buf[4:8], "little")
                if lmask:
                    extra_list_fb = [
                        (off, "STORE_SUBSCR_LIST_INT" if is_store else "BINARY_OP_SUBSCR_LIST_INT")
                        for off, py_slot, is_store in seq_subscrs
                        if lmask & (1 << py_slot)
                    ]
                    if extra_list_fb:
                        tier0_feedback[cid] = tuple(tier0_feedback.get(cid, ())) + tuple(extra_list_fb)
        try:
            if adapter.run_cache_build() is None or file_stamp(script) != source_stamp:
                return
            job = _snapshot(counts, limit, script, tier0_feedback, call_targets)
            if not job:
                return
            if _build_in_progress(directory) or _ready(directory, source_stamp) is not None:
                return
            os.makedirs(staging)
            if tier0_names or stencil_names or np_fused_names:
                try:
                    open(os.path.join(directory, "use-tier0"), "wb").close()
                except OSError:
                    pass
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
    monitor.register_callback(tool, events.CALL, on_call)
    register(finish)
    monitor.set_events(tool, global_events)
    if jit_mode == "auto":
        try:
            start_new_thread(_auto_watcher, ())
        except RuntimeError:
            pass


def arm_console(adapter, script):
    arm(adapter, os.path.abspath(script), None, sys.path)


def run(adapter, script, arguments, cache_dir=None, *, jit="auto", stats=False):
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
        arm(adapter, script, cache_dir, paths, jit=jit, stats=stats)
    except _MISS:
        pass
    skip_first_line = module is not None and "-x" in original[1:module]
    return adapter.run_file(script, skip_first_line)
