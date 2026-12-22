"""Foreground monitoring and feedback, loaded only when training or Tier 0 runs."""
import marshal
import os
import sys
from time import monotonic, time_ns

from _recompyler_run import (
    CodeType, FunctionType, _MISS, _build_in_progress, _build_lease, _layout_key,
    _arm_script_sites, _generator_key, _generator_probes, _load_stencil, _manifest_record,
    _publish_manifest, _read_manifest, _ready, _recipe_key, _recipe_path, _release_monitor,
    _call_events, _rearm_calls, _register_call_edges,
    _LateCalls, _large_sequence, _JIT_BACKEDGES,
    file_stamp, _TRAINING_LIMIT,
)

from recompyler._run_feedback import (
    BuiltinFunctionType, ModuleType, _MAX_CODE, _WORKER, _functions, _is_internal_file,
    _is_internal_module, _snapshot, _stage_feedback, _write_feedback, _write_layouts,
)

MethodType = type((lambda: None).__get__(0))
_IMPORT_HOOK_NAMES = frozenset(("find_spec", "find_module", "exec_module", "create_module", "load_module"))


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


_UNSET = object()
_POLY = object()


def _starts_import(code, offset):
    raw = code.co_code
    # A module docstring is a constant assignment before the import
    # prologue. Match only this pair so other first statements still run
    # under monitoring. Both the entry and first LINE callback see it.
    if offset == 2 and code.co_names[:1] == ("__doc__",) and raw[2:6] == b"\x52\x00\x74\x00":
        offset = 6
    # CPython 3.14 emits LOAD_SMALL_INT level, LOAD_CONST fromlist, IMPORT_NAME.
    return raw[offset:offset + 6:2] == b"\x5e\x52\x49"


def _dominant_misses(owner, python_starts=0):
    """Count uncovered calls only when they outnumber completions."""
    hits = getattr(owner, "hits", 0)
    # Monitoring can bypass dispatch or observe a declined call. Use the
    # larger lower bound before synthetic counts overwrite real starts.
    misses = max(python_starts, getattr(owner, "dispatches", 0) - hits)
    return misses if misses > hits else 0


def _hot_misses(owner, limit, python_starts=0):
    return _dominant_misses(owner, python_starts) >= limit


def _unproven_dispatch(owner, hits):
    """No completion and at most one dispatch cannot establish heat."""
    return hits == 0 and getattr(owner, "dispatches", None) in (0, 1)


def _completed_feedback(observations, uncovered):
    """Publish type hints only from a layout that completed a call.

    Stencil owner hits include alternate layouts. The observation buffer
    belongs to the primary body that produced these hints. Fixed kernels
    have one layout and report their own completion count.
    """
    result = {}
    for key, owner, obs, hints, callees, subscripts in observations:
        completed = obs[0] if obs is not None else getattr(owner, "hits", 0)
        if not completed or key in uncovered:
            continue
        if hints:
            result[key] = hints
        for cid, nested in callees.items():
            if cid not in uncovered:
                result.setdefault(cid, nested)
        if subscripts:
            mask = int.from_bytes(obs[4:8], "little")
            extra = tuple((off, "STORE_SUBSCR_LIST_INT" if store else "BINARY_OP_SUBSCR_LIST_INT")
                          for off, slot, store in subscripts if mask & (1 << slot))
            if extra:
                result[key] = result.get(key, ()) + extra
    return result


_DEFER_FEEDBACK = object()


def _foreground_watches(job, cold_generators=(), *, defer_untyped=False):
    """Return watch keys, None to train, or _DEFER_FEEDBACK to observe again."""
    # Never load a decoder through an application's import hooks at exit.
    # Stencil planning often loaded it already. Otherwise retain the worker.
    stream = sys.modules.get("recompyler._instruction_stream")
    if type(stream) is not ModuleType:
        return None
    try:
        check = vars(stream)["has_training_entry"]
        collect = vars(stream)["pending_generators"]
        if not vars(stream).get("_FAST"):
            return None
        evidence = vars(stream)["has_adaptive_evidence"]
        for fn in (check, collect, evidence):
            if type(fn) is not FunctionType or fn.__globals__ is not vars(stream):
                return None
        # Keep foreground screening within one function's bytecode budget.
        remaining = _MAX_CODE
        untyped = False
        for code in cold_generators:
            remaining -= len(code.co_code)
            if remaining < 0:
                return None
        for _, _, functions, _ in job.values():
            for _, observations in functions.values():
                for item in observations:
                    code, locations = item[:2]
                    remaining -= len(code.co_code)
                    if remaining < 0:
                        return None
                    if not locations or not check(code, locations):
                        continue
                    # A region can finish after only one Python iteration.
                    # Preserve whole-job training for starts, hints and any
                    # useful peer. Unknown snapshots belong to the worker.
                    if (not defer_untyped or any(event != 4 for event, _ in locations)
                            or (len(item) > 4 and item[4]) or evidence(code, item[2])):
                        return None
                    untyped = True
        if untyped:
            return _DEFER_FEEDBACK
        # Defer key construction until every current entry has declined.
        return collect(job, _generator_key, cold_generators)
    except Exception:
        return None


def _preview_runs(job, elapsed, delay):
    """Bound temporary foreground reuse for large, briefly active snapshots."""
    if elapsed >= delay:
        return 0
    size = 0
    for _, _, functions, _ in job.values():
        for _, observations in functions.values():
            for code, locations, *_ in observations:
                if locations:
                    if code.co_flags & (0x20 | 0x80 | 0x200):
                        return 0
                    # A local expression with two live operands can do
                    # substantial scalar work independently of the layout.
                    # Keep the entire snapshot eligible for such a peer.
                    if not code.co_names and code.co_stacksize >= 2:
                        return 0
                    size += len(code.co_code)
    if size <= _MAX_CODE:
        return 0
    # Allow one automatic JIT interval per full bytecode budget. Always
    # sample again within the existing training observation limit.
    return min(_TRAINING_LIMIT, int(delay * size / (_MAX_CODE * max(elapsed, 1e-6))))


def _publish_untrained(directory, source_stamp, generation, layouts, inputs, *, monitor, watch=(),
                       preview=None):
    """Publish a validated empty pack, optionally retaining Tier-0 discovery."""
    os.makedirs(directory, exist_ok=True)
    lease = _build_lease(directory, create=True)
    if not lease:
        return
    with lease:
        if preview and _read_manifest(directory) is not None:
            return
        if _ready(directory, source_stamp) is not None:
            return
        if any(file_stamp(path) != stamp for path, stamp in inputs):
            return
        direct = layouts and not monitor
        # A later hot resume needs somewhere to put its rediscovery marker,
        # even for a generation with no layout or typed artifact.
        if direct or watch:
            staging = os.path.join(directory, generation)
            os.makedirs(staging)
        if direct:
            inputs = _write_layouts(staging, layouts, inputs)
        record = _manifest_record(source_stamp, generation, (), inputs, 0, watch, monitor)
        _publish_manifest(directory, record + (preview,) if preview else record)


def _find_function(code, cache, frame, ref=None):
    # A hot callback already has the executing frame. Looking through every
    # loaded module on misses is expensive for closures and can select another
    # function with the same code object but different global bindings.
    if frame is None or frame.f_code is not code:
        return None
    namespace = frame.f_globals
    if type(namespace) is not dict:
        return None
    fn_ref = cache.get(id(code))
    if fn_ref is not None:
        fn = fn_ref()
        if fn is not None and fn.__code__ is code and fn.__globals__ is namespace:
            return fn
    if ref is None:
        from _weakref import ref
    direct = namespace.get(code.co_name)
    if type(direct) is FunctionType and direct.__code__ is code and direct.__globals__ is namespace:
        cache[id(code)] = ref(direct)
        return direct
    for value in _functions(namespace):
        if type(value) is staticmethod or type(value) is classmethod:
            value = value.__func__
        candidates = (value.fget, value.fset, value.fdel) if type(value) is property else (value,)
        for fn in candidates:
            if type(fn) is FunctionType and fn.__globals__ is namespace:
                cache[id(fn.__code__)] = ref(fn)
                if fn.__code__ is code:
                    return fn
    return None


def _defer_dependency(code, entry, script, jit_mode, policy):
    """Screen installed code before paying the synchronous LLVM setup cost."""
    if jit_mode != "auto" or policy != "auto" or code.co_filename == script:
        return False
    parts = os.path.normcase(code.co_filename).split(os.sep)
    if "site-packages" not in parts and "dist-packages" not in parts:
        return False
    from recompyler._run_cache_worker import _dependency_candidate
    return not _dependency_candidate((code, (entry,), code._co_code_adaptive))


def _has_cached_callee(directory, fn):
    code = fn.__code__
    if type(fn.__globals__) is dict:
        for name in code.co_names:
            other = fn.__globals__.get(name)
            if (type(other) is FunctionType and other.__code__ is not code
                    and other.__code__.co_filename == code.co_filename
                    and os.path.isfile(_recipe_path(directory, other.__code__))):
                return True
    return False


def _publish_stencil(adapter, directory, code, spec, record, publish_recipe, shared=None):
    path = _recipe_path(directory, code)
    key = _recipe_key(adapter, directory, code)
    extra = spec[5]
    # Feedback is local to an installation. Only store relocatable operands.
    row = (*spec[:5], extra[3], extra[7], record)
    if shared and shared.stage_script(path, key, row):
        return
    publish_recipe(adapter, path, key, marshal.dumps(row))


def arm_training(adapter, script, paths, directory, source_stamp, *, cache_dir, jit_mode,
                 policy, use_recipes, tier0_only, retrain, show_stats, array_hits, t_start_ns,
                 background=True, generator_watch=None, preview_key=None):
    from atexit import register
    from _thread import allocate_lock, start_new_thread
    from _weakref import ref

    # Application import hooks can observe even an already loaded module.
    # Keep recipe hits available but defer new imports until restoration.
    builtin_namespace = vars(sys.modules["builtins"])
    initial_import = builtin_namespace.get("__import__")
    deferred_imports = {}

    def imports_changed():
        return builtin_namespace.get("__import__") is not initial_import

    train = background and not tier0_only
    if train:
        paths = tuple(os.path.abspath(path) for path in paths if type(path) is str)

    monitor = sys.monitoring
    # Leave the named debugger, coverage, profiler, and optimizer IDs free.
    tool = next((slot for slot in (4, 3) if monitor.get_tool(slot) is None), None)
    if tool is None:
        return
    # Bind before entering application code. Monitoring callbacks and exit
    # training must not resolve these helpers through user import hooks.
    from recompyler._native_discovery import (
        _FunctionAnalysis, _direct_calls_only, _indexed_producers, _indexed_region, _local_wrapper,
        _may_have_stencil_loop, _short_traversal,
    )
    if use_recipes:
        from recompyler._stencil_cache import (
            _open_recipe, _portable_stencil, _publish_recipe, _record_recipe, _restore_spec, open_cache,
        )
    shared = open_cache(adapter, cache_dir) if use_recipes else None
    counts = {}
    loop_starts = {} if train else None
    wide_locals = {} if train else None
    sample_width = getattr(adapter, "wide_locals", None) if train else None
    width_returns = {}
    width_edges = {}
    nested_entries = {}
    nested_regions = {}
    limit = _TRAINING_LIMIT
    jit_backedges = _JIT_BACKEDGES
    jit_starts = 64
    disable = monitor.DISABLE
    events = monitor.events
    call_mask = events.CALL | events.BRANCH_LEFT | events.BRANCH_RIGHT
    watched_sites = ()
    if generator_watch:
        pack, keys = generator_watch
        consider, enable, observe, finish_watch, watched_sites = _generator_probes(
            adapter, script, pack, keys, None, tool)
        retired = set()

        def observe_site(code, event, offset):
            # Local events survive suspension of global sampling. The two
            # consumers retire independently at each instruction.
            decision = observe(code, offset, event)
            site = id(code), event, offset
            if site in retired or not monitor.get_events(tool) or _skip_code(code):
                return None, decision
            return site, decision

        def combine(site, decision, sample):
            if sample is disable:
                if decision is None:
                    retired.add(site)
                return decision
            return sample
    root = None
    has_tier0 = hasattr(adapter, "install_tier0")
    has_stencil = hasattr(adapter, "install_stencil")
    has_fused_np = hasattr(adapter, "install_fused_np")
    has_fast_tier0 = has_tier0 or has_stencil or has_fused_np
    tier0_checked = set()
    tier0_live_retried = set()
    pending_stencils = {}
    np_checked = set()
    tier0_handles = []
    object_bound = set()
    layout_stencils = {}
    wrapper_sources = {}
    vector_candidates = {}
    row_candidates = {}
    list_candidates = {}
    numeric_candidates = {}
    recipes = []
    recipe_hits = 0
    recipe_dir = use_recipes and os.path.isdir(os.path.join(directory, "stencils"))
    tier0_names = []
    stencil_names = []
    np_fused_names = []
    jit_names = []
    jit_deferred = []
    synthetic = {} if train else None
    tier0_obs = [] if train else None
    caller_scanned = {}  # code id -> probes cover all direct global calls
    cold_generator_callers = set()
    late = _LateCalls(monitor, tool, _may_have_stencil_loop)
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
    auto_delay = 0.25
    started = monotonic() if preview_key else None
    root_edges = auto_deadline = None
    foreground = not train and not auto_armed
    # Defer before installation can synthesize hot counts for exit training.
    # Actual calls and backedges still promote the same way in both runners.
    defer_first = jit_mode == "auto"
    has_training_candidates = False
    # A pack closes discovery for the entire script. On an initial automatic
    # run, brief calls alone can otherwise hide a loop on a later input.
    watch_starts = train and defer_first and policy == "auto" and not retrain and not generator_watch
    brief_starts = 0
    finished = False
    done_lock = allocate_lock()
    done_lock.acquire()

    skip_cache = {}
    internal_files = {}

    def _skip_code(code):
        cid = id(code)
        res = skip_cache.get(cid)
        if res is not None:
            return res
        filename = code.co_filename
        internal = internal_files.get(filename)
        if internal is None:
            internal = internal_files[filename] = _is_internal_file(filename)
        res = internal or code.co_name in _IMPORT_HOOK_NAMES
        skip_cache[cid] = res
        return res

    def _watch_code_for_rearm(ccode):
        cid = id(ccode)
        if cid not in jit_active_callers and caller_call_counts.get(cid, 0) < 64:
            jit_active_callers.add(cid)
            local_ev = _call_events(ccode, events)
            if ccode is root:
                local_ev |= events.PY_RETURN
            if generator_watch and ccode.co_flags & 0x20:
                local_ev |= monitor.get_local_events(tool, ccode) & (events.PY_START | events.PY_RESUME)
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

    def _remember_layout(code, handle, caller_code, frame, *, minimum=1, restored=False):
        caller = caller_code or (frame.f_back.f_code if frame and frame.f_back else None)
        if caller is None or caller.co_flags & 0x180:
            return
        if caller.co_filename == script:
            prefix = ()
            if defer_first:
                late.watch(root, caller, tier0_checked)
        else:
            # Follow only a wrapper observed at a script CALL. Its definitions
            # are unavailable when the next process starts the main module.
            origin = wrapper_sources.get(id(caller))
            if (not origin or origin[0]() is not caller or
                    not (restored or shared and shared.has_staged(handle))):
                return
            prefix = (origin[1],)
        # The foreground CALL probe needs membership even without a pack.
        layout_stencils[id(code)] = (
            handle, (*prefix, _layout_key(caller), _layout_key(code)), minimum, restored
        ) if train else None

    def _try_regions(fn, code, plan, caller_code, *, nested=False, retiring=None):
        nonlocal compiling
        key = id(code)
        lloops = plan.regions(fn)
        if nested and (len(lloops) != 1 or len(lloops[0]) < 9):
            return False
        if not lloops:
            return False
        if retiring is not None:
            # The fork reserves a single native slot per code. Release
            # only the dead function's sampled entry after proving the
            # replacement. Keep its completed hints for exit training.
            old = retiring[2]
            if shared:
                shared.finish(old, old.owner.hits, training=retiring[4])
            old.close()
            synthetic.pop(key)
        lc_handle = adapter.install_listcomp_loops(fn, lloops)
        if lc_handle is None:
            return False
        tier0_handles.append(lc_handle)
        jit_attempted.add(key)
        object_bound.add(key)
        kind = "region" if any(len(loop) >= 9 for loop in lloops) else "lc"
        stencil_names.append(f"{code.co_name}[{kind}]")
        if nested and train:
            nested_entries.pop(key, None)
            nested_regions[key] = ref(code), lloops[0][0], lc_handle.owner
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
                    _try_tier0_fn(_gfn, caller_code=code)
            compiling = True
        monitor.set_events(tool, 0)
        if caller_code is not None and caller_code is not code and not _skip_code(caller_code):
            _watch_code_for_rearm(caller_code)
        return True

    def _try_tier0_fn(fn, *, frame=None, caller_code=None, allow_retry=False, arg0=None,
                      facts=None, first_call=False):
        nonlocal compiling, compile_ns, has_training_candidates, recipe_hits
        if not has_fast_tier0 or compiling or finished:
            return False
        code = getattr(fn, "__code__", None)
        if code is None or len(code.co_code) > 2048 or _skip_code(code):
            return False
        key = id(code)
        if key in jit_attempted:
            return False
        if late.armed:
            late.cancel(code)
        if not allow_retry and key in tier0_checked:
            return False
        if allow_retry and key in tier0_live_retried:
            return False
        if deferred_imports and key in deferred_imports:
            if deferred_imports[key]() is fn and imports_changed():
                return False
            del deferred_imports[key]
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
            sample = None
            provisional = None
            sfb = ()
            obs_buf = None
            seq_subscrs = ()
            backedges = ()
            extra_fbs = {}
            # Fixed Tier-0 patterns take 1–3 arguments and use range(len(...)).
            defer_imports = imports_changed()
            if (not defer_imports and has_tier0 and len(code.co_code) <= 256 and 1 <= code.co_argcount <= 3
                    and "range" in code.co_names and "len" in code.co_names):
                from recompyler._tier0_match import match_tier0_with_feedback
                res = match_tier0_with_feedback(fn)
                if res is not None:
                    spec, sfb, backedges = res
                    handle = adapter.install_tier0(fn, *spec)
                    if handle is not None:
                        tier0_names.append(code.co_name)
            if handle is None and has_stencil and (facts is None or facts.code is not code):
                facts = _FunctionAnalysis(code, pending_stencils)
            try_stencil = handle is None and has_stencil and facts.candidate
            if try_stencil and not defer_imports:
                handle = _indexed_region(adapter, fn, facts=facts)
                if handle is not None:
                    stencil_names.append(f"{code.co_name}[indexed]")
                    has_training_candidates = True
                    object_bound.add(key)
                    _remember_layout(code, handle, caller_code, frame)
                    try_stencil = False
                    for producer, child_facts in _indexed_producers(fn):
                        child_key = id(producer.__code__)
                        if child_key in jit_attempted:
                            continue
                        child = _indexed_region(adapter, producer, child_facts)
                        if child is not None:
                            tier0_handles.append(child)
                            jit_attempted.add(child_key)
                            object_bound.add(child_key)
                            stencil_names.append(f"{producer.__code__.co_name}[indexed]")
            if (try_stencil and (shared or recipe_dir and code.co_filename == script)
                    and not (retrain and type(mod) is str and mod in retrain)):
                if recipe_dir and code.co_filename == script:
                    handle = _load_stencil(adapter, directory, fn, shared, _open_recipe, _restore_spec)
                else:
                    handle = shared.restore(fn)
                if handle is not None:
                    object_bound.add(key)
                    # A changed caller can train a new warm pack around
                    # the same cached loop. Keep its restoration site.
                    _remember_layout(code, handle, caller_code, frame, restored=True)
                    stencil_names.append(code.co_name)
                    recipe_hits += 1
                    try_stencil = False
                elif (train and defer_first and shared and shared.sample is not None
                      and type(arg0) is int and code.co_names == ("range",)):
                    restored = shared.restore_sample(fn, facts, arg0, jit_backedges)
                    if restored is not None:
                        handle, sample, backedges, sfb = restored
                        obs_buf = sample[2]
                        stencil_names.append(code.co_name)
                        recipe_hits += 1
                        try_stencil = False
                elif (recipe_dir and code.co_filename == script and not allow_retry
                      and not code.co_argcount and not code.co_kwonlyargcount
                      and _has_cached_callee(directory, fn)):
                    # Let start() probe the known callee before paying for
                    # speculative wrapper analysis. Hot retries still run.
                    return False
            if try_stencil:
                if defer_imports:
                    # A cold miss while the hook is installed establishes
                    # nothing about the code or the next live arguments.
                    deferred_imports[key] = ref(fn)
                    if allow_retry:
                        tier0_live_retried.discard(key)
                    else:
                        tier0_checked.discard(key)
                    return False
                if type(code.co_names) is tuple and not code.co_names and _local_wrapper(code, facts.ops):
                    # No global names for the script callee scan. Observe the
                    # actual call, including a branch taken only on a later run.
                    if facts.has_calls:
                        _watch_code_for_rearm(code)
                    return False
                if first_call and facts.defer_range(arg0, limit, pending_stencils):
                    # Restore existing work first. Keep the CALL site live
                    # until there is evidence this small loop will recur.
                    tier0_checked.discard(key)
                    return False
                plan = facts.plan()
                if (type(code.co_names) is tuple and code.co_names and code.co_names != ("range",)
                        and plan.wrapper_only(fn, arg0)):
                    # Keep only the structural decode. A retry may see new
                    # globals or a different receiver.
                    if not allow_retry:
                        plan.remember(pending_stencils)
                    return False
                # A new nested function can be created on every invocation.
                # A backedge region belongs to the code and guards the live
                # iterator each time. Keep existing short-call sampling.
                if (code.co_flags & 0x10 and defer_first and not code.co_exceptiontable
                        and hasattr(adapter, "install_listcomp_loops")
                        and plan.long_range(fn, arg0, jit_backedges)
                        and _try_regions(fn, code, plan, caller_code, nested=True)):
                    return True
                from recompyler._stencil_compile import (install_numeric_variants, ST_ARG_I64,
                                                         ST_ARG_I64_ROWS, ST_HELPER_CHECK_SIZE, ST_CALL_HELPER,
                                                         ST_BR_ILT, ST_DEOPT, ST_SEQ_NEXT, ST_RANGE_NEXT,
                                                         ST_HELPER_CHECK_WINDOW,
                                                         ST_GUARD_DISJOINT)
                check_closed = (type(arg0) is int and arg0 >= 65536 and "range" in code.co_names
                                and hasattr(adapter, "install_listcomp_loops"))
                sres, _ = plan.entry(fn, arg0, frame=frame, check_closed_form=check_closed)
                if sres is not None:
                    sspec, sfb, backedges, extra_fbs, obs_buf, seq_subscrs, synth_calls = sres
                    if (train and defer_first and backedges and len(sspec[0]) == 1
                            and sspec[0][0][:2] == (0, ST_ARG_I64)):
                        sample = plan.training_sample(code, arg0, jit_backedges, obs_buf)
                    handle = install_numeric_variants(adapter, fn, sspec, plan, cache=shared)
                    if handle is not None:
                        stencil_names.append(code.co_name)
                        # Object-bound stencils (dict/list/set C-API helpers) already run at C-API
                        # speed; Tier-2 cannot beat them, so keep them out of the warm pack.
                        if any(ins[0] == 68 and (ins[4] in (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 17, 27, 28, 29)
                                                  or 45 <= ins[4] <= 56 or 64 <= ins[4] <= 78)
                               for ins in sspec[2]):
                            object_bound.add(key)
                        # Packed constructors depend on live classes, even when
                        # their producer takes no object arguments. Replan them
                        # alongside other warm entries using this process's types.
                        private_lists = sspec[3] & getattr(adapter, "STENCIL_PRIVATE_LISTS", 0)
                        vector = (len(sspec[5]) == 12 and sspec[5][11] is not None
                                  and sspec[3] & ST_GUARD_DISJOINT)
                        if vector:
                            vector_candidates[key] = handle
                        # Circular storage retains its descriptor for the small
                        # input path. Both versions share the checked recipe.
                        scratch_plan = any(
                            ins[0] == ST_CALL_HELPER and ins[4] in (ST_HELPER_CHECK_SIZE, ST_HELPER_CHECK_WINDOW)
                            for ins in sspec[2])
                        # Preserve observed reduction types across warm launches.
                        if any(ins[0] == ST_DEOPT and i and i + 1 < len(sspec[2])
                               and sspec[2][i - 1][0] == ST_BR_ILT
                               and sspec[2][i + 1][0] in (ST_SEQ_NEXT, ST_RANGE_NEXT)
                               for i, ins in enumerate(sspec[2])):
                            scratch_plan = True
                        # Direct numeric iteration has no list/tuple feedback
                        # for a synthetic FOR_ITER. Retain its guarded layout.
                        if (vector or scratch_plan or private_lists or plan.numeric_iteration(sspec)
                                or any(type(source) is tuple for source, _, _ in sspec[0])
                                or (sspec[5][3] and any(g[1] == "__init__" for g in sspec[5][6]))
                                or (len(sspec[-1]) == 10 and len(sspec[-1][8]) > 1)):
                            _remember_layout(code, handle, caller_code, frame)
                        elif any(kind == ST_ARG_I64_ROWS for _, kind, _ in sspec[0]):
                            _remember_layout(code, handle, caller_code, frame)
                            # Plain row traversals can train both subscripts.
                            # Retain scratch arrays and partial resume layouts.
                            if (train and use_recipes and key not in object_bound and backedges and seq_subscrs
                                    and not sspec[5][3] and not sspec[5][7]
                                    and _portable_stencil(sspec)):
                                mask = sum(1 << source for source, kind, _ in sspec[0]
                                           if kind == ST_ARG_I64_ROWS)
                                row_candidates[key] = handle, obs_buf, mask
                        if getattr(handle.owner, "alternate_hits", None) is not None:
                            numeric_candidates[key] = handle, key in layout_stencils
                            _remember_layout(code, handle, caller_code, frame)
                        if use_recipes and code.co_filename == script and len(recipes) < 16:
                            record = None
                            if vector or sspec[5][1] or sspec[5][6] or private_lists:
                                try:
                                    record = _record_recipe(adapter, fn, sspec)
                                except Exception:
                                    # An optional recipe cannot invalidate an installed handle.
                                    pass
                            if record is not None:
                                _remember_layout(code, handle, caller_code, frame)
                            # A private child has no warm pack to point at a
                            # second copy. Keep existing local paths repairable
                            # and fall back when shared serialization declined.
                            if ((background or recipe_dir or not shared or not shared.has_staged(handle))
                                    and (record is not None or (key in object_bound or key in layout_stencils)
                                         and _portable_stencil(sspec))):
                                recipes.append((code, sspec, record))
                        # A few calls can process large containers. Observe
                        # input lengths only for reusable object loops that
                        # have no synthetic training entry.
                        if (train and key not in layout_stencils and (key in object_bound or not backedges)
                                and shared and shared.has_staged(handle)):
                            _remember_layout(code, handle, caller_code, frame, minimum=limit)
                            if backedges and key in layout_stencils and plan.list_sample(sspec, obs_buf):
                                list_candidates[key] = obs_buf
                        if synth_calls:
                            call_targets.setdefault(key, {}).update(synth_calls)
                        if (sample and shared and not (extra_fbs or seq_subscrs or synth_calls)
                                and key not in numeric_candidates and _portable_stencil(sspec)):
                            # Only code-relative offsets and scalar type hints
                            # survive. Recreate the observation buffer on use.
                            provisional = sample[1], backedges, sfb
            if (try_stencil and handle is None and hasattr(adapter, "install_listcomp_loops")
                    and _try_regions(fn, code, plan, caller_code)):
                return True
            if try_stencil and handle is None and not allow_retry:
                plan.remember(pending_stencils)
            if handle is not None:
                tier0_handles.append(handle)
                late.protect(handle)
                jit_attempted.add(key)
                # The caller may already have run under observation. Its
                # local CALL probe blocks native entry even with globals off.
                if key in jit_active_callers or key in call_probed:
                    local = monitor.get_local_events(tool, code)
                    if local & events.CALL:
                        monitor.set_local_events(tool, code, local & ~call_mask)
                    jit_active_callers.discard(key)
                if train:
                    if code.co_flags & 0x10 and type(fn) is FunctionType:  # CO_NESTED
                        nested_entries[key] = ref(fn)
                    if sfb or extra_fbs or seq_subscrs:
                        tier0_obs.append((key, handle.owner, obs_buf, sfb, extra_fbs, seq_subscrs))
                    if key not in object_bound:
                        # Keep installation hints separate from real starts and
                        # jumps until every completed invocation is known.
                        synthetic[key] = ref(code), backedges, handle, sample, provisional
                monitor.set_events(tool, 0)
                if (caller_code is not None and caller_code is not code
                        and id(caller_code) not in jit_attempted and not _skip_code(caller_code)):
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
        if key in tier0_live_retried or (not allow_retry and key in tier0_checked):
            return False
        # All fixed patterns require a loop too. Rule out structural
        # misses before looking through every class in the module.
        try:
            facts = _FunctionAnalysis(code, pending_stencils)
        except Exception:
            # A script may have changed builtins used by the scanner.
            return False
        if not facts.candidate:
            tier0_checked.add(key)
            tier0_live_retried.add(key)
            return False
        fn = _find_function(code, fn_cache, frame, ref)
        if fn is None:
            tier0_checked.add(key)
            return False
        return _try_tier0_fn(fn, frame=frame, allow_retry=allow_retry, facts=facts)

    def _try_fused_np(code, frame, *, min_size):
        nonlocal compiling, compile_ns
        if not has_fused_np or compiling or finished or "numpy" not in sys.modules or imports_changed():
            return False
        if len(code.co_code) > 1024 or _skip_code(code):
            return False
        key = id(code)
        if key in jit_attempted:
            return False
        if min_size > 256 and key in np_checked:
            return False
        # Only exact array arguments can enter a fused kernel. Avoid scans
        # of module dictionaries and bytecode for unrelated scalar calls.
        # A later call can change from scalars to arrays, so only cache
        # structural failures here.
        np = sys.modules.get("numpy")
        if (type(np) is not ModuleType or code.co_argcount == 0 or code.co_flags & 0x2AC
                or code.co_kwonlyargcount or code.co_freevars or code.co_exceptiontable):
            np_checked.add(key)
            return False
        ndarray = vars(np).get("ndarray")
        local = frame.f_locals
        for name in code.co_varnames[:code.co_argcount]:
            if type(local.get(name)) is ndarray:
                break
        else:
            return False
        if _is_inside_import():
            return False
        fn = _find_function(code, fn_cache, frame, ref)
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

    def _needs_layout_sample(code):
        plan = pending_stencils.get(id(code))
        if plan is None or plan.code_ref() is not code or not code.co_argcount:
            return False
        # A live wrapper refusal can precede argument analysis. Retain
        # CALL for a possible field read or write until the live retry.
        if plan.body is None and (80 in plan.raw or 110 in plan.raw):
            return True
        usage = plan.body.usage if plan.body is not None else None
        return ((usage and code.co_varnames[0] in usage[5])
                or (plan.decoded and len(plan.decoded[0]) > 2
                    and plan.decoded[0][2][1] == "UNPACK_SEQUENCE"))

    def _precompile_callees(caller_code):
        if not has_fast_tier0 or compiling or finished:
            return
        ckey = id(caller_code)
        if ckey in caller_scanned:
            return
        caller_scanned[ckey] = False
        caller_fn = _find_function(caller_code, fn_cache, sys._getframe(2), ref)
        if caller_fn is None:
            # A generator expression has no module binding. Observe its
            # reached targets before the first frame even on a cold run,
            # so a reduction need not train its inner generator first.
            # Reuse the bounded warm-recipe probe (3.14 CALL = 52).
            if recipe_dir:
                _watch_code_for_rearm(caller_code)
            elif defer_first and caller_code.co_flags & 0x20 and 52 in caller_code.co_code[::2]:
                cold_generator_callers.add(ckey)
                _watch_code_for_rearm(caller_code)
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
                # Reserve a second event at each site for a deferred first
                # call. Resolved sites retire independently of other arms.
                if defer_first and _direct_calls_only(caller_code, (64 - caller_call_counts.get(ckey, 0)) // 2):
                    # Observe the selected target before its first frame,
                    # including its live argument. Untaken branches cost no
                    # handle, snapshot, or installation.
                    caller_scanned[ckey] = True
                    _watch_code_for_rearm(caller_code)
                    return
                _try_tier0_fn(callee, caller_code=caller_code)
                if _needs_layout_sample(callee.__code__):
                    _watch_code_for_rearm(caller_code)

    def _try_jit_compile(code, trigger_entry):
        nonlocal compiling, compile_ns, jit_compile_ns
        key = id(code)
        # The budget limits admission. An individual compile can overshoot it.
        if (compiling or finished or key in jit_attempted or len(code.co_code) > _MAX_CODE
                or _skip_code(code) or len(jit_handles) >= 4 or jit_compile_ns >= 250_000_000
                or imports_changed() or _is_inside_import()):
            return
        jit_attempted.add(key)
        compiling = True
        installed = False
        t0_c = time_ns()
        try:
            # Pause global monitoring while compiling on the main thread so native code runs unobserved.
            monitor.set_events(tool, 0)
            if _defer_dependency(code, trigger_entry, script, jit_mode, policy):
                jit_deferred.append(code.co_name)
                return
            # Called via record() and the monitoring event callback.
            fn = _find_function(code, fn_cache, sys._getframe(3), ref)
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

    def _auto_watcher(delay):
        nonlocal auto_armed
        # Start the delay at the first hot application loop. Time spent
        # importing dependencies before it says nothing about loop duration.
        # On long scripts, arm auto-JIT and ONLY re-enable local JUMP monitoring on the
        # bounded set of already-observed hot loop codes — never call restart_events()
        # globally across thousands of cold library/regex functions!
        if not done_lock.acquire(True, delay):
            if not finished:
                auto_armed = True
                try:
                    if monitor.get_events(tool) == global_events and hot_loop_codes:
                        # CPython unions the global and local event masks. Adding
                        # a local JUMP while it is global leaves DISABLE intact.
                        # Force only our sampled codes through an actual off/on
                        # transition and preserve their original local events.
                        monitor.set_events(tool, global_events & ~events.JUMP)
                        try:
                            for c_ref in tuple(hot_loop_codes):
                                lc = c_ref()
                                if lc is not None and id(lc) not in jit_attempted:
                                    cur_ev = monitor.get_local_events(tool, lc)
                                    monitor.set_local_events(tool, lc, cur_ev | events.JUMP)
                                    monitor.set_local_events(tool, lc, cur_ev)
                        finally:
                            if not finished and monitor.get_events(tool) == global_events & ~events.JUMP:
                                monitor.set_events(tool, global_events)
                except Exception:
                    pass
        else:
            done_lock.release()

    # During a leading block of imports watch only the script itself.
    # Resume global sampling before its first ordinary statement, including
    # code with no CALL (e.g. a while loop). A same-line CALL also resumes it.
    in_imports = False

    def resume_sampling(code):
        nonlocal in_imports
        in_imports = False
        monitor.set_local_events(tool, code, monitor.get_local_events(tool, code) & ~events.LINE)
        monitor.set_events(tool, global_events)

    def script_line(code, line):
        if in_imports and code is root:
            offset = sys._getframe(1).f_lasti
            if not _starts_import(code, offset):
                resume_sampling(code)

    def watch_width(target, tid):
        # Installing a stencil turns off global jump observations. Keep the
        # existing bounded caller probe only while failed dispatches dominate.
        record = synthetic.get(tid)
        if not record or tid in width_returns or tid in wide_locals:
            return False
        weak, edges, handle, _, _ = record
        if not edges or weak() is not target or target.co_nlocals > 64:
            return False
        misses = _dominant_misses(handle.owner)
        if not misses:
            return False
        if misses < limit:
            return True
        # A large accumulator can cancel before return. Keep the first
        # sample at each taken latch until the normal return observation.
        current = monitor.get_local_events(tool, target)
        observe = events.PY_RETURN | events.JUMP
        if not current & observe:
            monitor.set_local_events(tool, target, current | observe)
            width_returns[tid] = weak, {}
        return False

    def _promote_nested(fn, target, tid, arg, caller):
        nonlocal compiling, compile_ns
        record = synthetic.get(tid)
        if (not record or record[0]() is not target or type(arg) is not int
                or not defer_first or target.co_exceptiontable or imports_changed()
                or not hasattr(adapter, "install_listcomp_loops")):
            return False
        compiling = True
        start_ns = time_ns()
        try:
            if record[3]:
                if _short_traversal(record[3][1], arg, arg, jit_backedges):
                    return False
            elif record[2].owner.hits or target.co_names != ("range",):
                return False
            plan = _FunctionAnalysis(target).plan()
            return (plan.long_range(fn, arg, jit_backedges)
                    and _try_regions(fn, target, plan, caller, nested=True, retiring=record))
        except Exception:
            return False
        finally:
            compile_ns += time_ns() - start_ns
            compiling = False

    def _generator_work(target, arg):
        # CALL exposes only the first argument. A second input can truncate
        # traversal immediately, so never extrapolate its peer's length.
        # A size hint is only for scheduling, never for native entry guards.
        if _large_sequence(target, arg, jit_backedges):
            return True
        # Reuse actual nested loop observations for short or unknown
        # inputs. The enclosing function may still be well below limit.
        for child in target.co_consts:
            if type(child) is CodeType and child.co_flags & 0x20:
                item = counts.get(id(child))
                if item is not None and item[0]() is child:
                    for (event, _), n in item[1].items():
                        if event == 4 and n >= limit:
                            return True
        return False

    def on_call(code, offset, callable_obj, arg0):
        if in_imports and code is root:
            resume_sampling(code)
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
                elif (type(callable_obj) is BuiltinFunctionType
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
                    monitor.set_local_events(tool, code, cur & ~call_mask)
            except Exception:
                pass
            jit_active_callers.discard(cid)
            return disable
        # Looking up __code__ on an arbitrary callable can execute user code.
        fn = callable_obj.__func__ if type(callable_obj) is MethodType else callable_obj
        if type(fn) is not FunctionType:
            return disable
        target = fn.__code__
        if _skip_code(target) or len(target.co_code) > _MAX_CODE:
            return disable
        tid = id(target)
        if tid in jit_attempted:
            anchor = nested_entries.get(tid) if nested_entries else None
            if anchor is not None and anchor() is not fn:
                # A new function can share code with an installed entry.
                # One restored hit cannot cover this other function's work.
                layout_stencils.pop(tid, None)
                if anchor() is None and _promote_nested(fn, target, tid, arg0, code):
                    return None
                monitor.set_events(tool, global_events)
                return None
            if (nested_regions and tid in nested_regions and not nested_regions[tid][2].hits
                    and tid not in counts):
                # A guard miss gives no evidence of native work. Restore
                # Python sampling for one invocation, then allow a retry.
                monitor.set_events(tool, global_events)
                return None
            monitor.set_events(tool, 0)
            if sample_width is not None and watch_width(target, tid):
                return None
            if anchor is not None:
                return None
            return disable if tid in layout_stencils or caller_scanned.get(cid) else None
        mod = fn.__module__
        if _is_internal_module(mod):
            return disable
        if (has_fast_tier0 and type(callable_obj) is FunctionType
                and len(target.co_code) <= 2048):
            live_arg0 = None if arg0 is monitor.MISSING else arg0
            if (type(live_arg0) is FunctionType and target.co_filename == script
                    and live_arg0.__code__.co_filename == script
                    and id(live_arg0.__code__) not in jit_attempted
                    and caller_call_counts.get(tid, 0) < 64):
                # Probe the actual call inside a higher-order wrapper. A
                # previous callback may have disabled the same CALL offset.
                if tid in jit_active_callers:
                    _rearm_calls(monitor, tool, target)
                else:
                    _watch_code_for_rearm(target)
            can_try = (tid not in tier0_checked) or (
                live_arg0 is not None and tid not in tier0_live_retried
                and (type(live_arg0) is FunctionType or type(live_arg0) is BuiltinFunctionType
                     or ((type(live_arg0) is list or type(live_arg0) is tuple)
                         and live_arg0 and _needs_layout_sample(target)))
            )
            if can_try:
                if cid in cold_generator_callers and not _generator_work(target, live_arg0):
                    # Leave both the bounded site and ordinary discovery
                    # active for a later large input or a different target.
                    monitor.set_events(tool, global_events)
                    return None
                first = defer_first and tid not in counts and tid not in pending_stencils and tid not in tier0_checked
                if _try_tier0_fn(callable_obj, caller_code=code, allow_retry=(tid in tier0_checked),
                                 arg0=live_arg0, first_call=first):
                    return disable if caller_scanned.get(cid) else None
                if ((first and tid not in tier0_checked and tid in pending_stencils)
                        or tid in deferred_imports):
                    monitor.set_events(tool, global_events)
                    return None
            # Imported wrappers bypass start()'s script-local callee scan.
            # Watch their actual calls so a one-shot kernel can enter native
            # code on the first call, without compiling untaken branches.
            if (code.co_filename == script and not code.co_flags & 0x180
                    and target.co_filename != script and target.co_names
                    and tid not in caller_scanned and tid not in call_probed):
                if train:
                    wrapper_sources[tid] = ref(target), _layout_key(code)
                _watch_code_for_rearm(target)
        if tid in tier0_checked and tid in counts:
            # Already checked and observed — disable this call site permanently!
            return disable
        monitor.set_events(tool, global_events)
        return disable

    def needs_more_starts(code, key):
        # Live values may change, but structural admission cannot. The
        # backedge and per-caller CALL probes remain independent.
        if key in jit_attempted or len(code.co_code) > 2048:
            return False
        plan = pending_stencils.get(key)
        if plan is not None and plan.code_ref() is code:
            return True  # Already screened. Leave the plan for the live retry.
        ops = code.co_code[::2]
        if has_fast_tier0 and key not in tier0_live_retried and _may_have_stencil_loop(code, ops):
            return True
        # NumPy can be imported later. Its smallest fused DAG needs two
        # operations, including the terminal call for a reduction. CPython
        # 3.14 UNARY_INVERT, UNARY_NEGATIVE, BINARY_OP, CALL, COMPARE_OP.
        return (has_fused_np and len(ops) <= 512 and code.co_argcount
                and not (code.co_flags & 0x2AC or code.co_kwonlyargcount
                         or code.co_freevars or code.co_exceptiontable)
                and len(ops) - len(ops.translate(None, b"\x28\x29\x2c\x34\x38")) >= 2)

    def merge_width(key, mask):
        if mask:
            wide_locals[key] = wide_locals.get(key, 0) | mask

    def record(code, event, offset):
        nonlocal has_training_candidates, auto_armed, brief_starts
        key = id(code)
        item = counts.get(key)
        if item is None or item[0]() is not code:
            counts[key] = item = ref(code), {}
            if train:
                loop_starts.pop(key, None)
                wide_locals.pop(key, None)
        locations = item[1]
        entry = event, offset
        locations[entry] = count = locations.get(entry, 0) + 1
        # Leave one-shot calls cheap. The second visit pays for screening
        # only when neither exit training nor eager JIT needs counts.
        if foreground and count == 2 and event in (1, 2):
            try:
                if not needs_more_starts(code, key):
                    return disable
            except Exception:
                # Modified builtins can make structural screening uncertain.
                # Keep observing rather than raising inside application code.
                pass
        if train and count == limit and len(code.co_code) <= _MAX_CODE:
            # Generator frames install only at start and resume. Retain
            # jump counts for discovery, but a sparse generator alone must
            # not close training before a later input yields often enough.
            if (watch_starts and event == 1 and not has_training_candidates
                    and not code.co_flags & (0x20 | 0x80 | 0x200)):
                brief_starts += 1
            elif event != 4 or not code.co_flags & 0x20:
                has_training_candidates = True
            if sample_width is not None and event in (1, 4):
                # Sample here. The adapter looks through the callback and
                # record to reach the live frame, at most three frames deep.
                merge_width(key, sample_width(code))
            if event == 4:
                # Both counters saturate at the threshold. Capture starts now,
                # before further calls erase the difference between one long
                # loop and a short loop repeated once per function invocation.
                starts = locations.get((1, None), 0)
                loop_starts[key] = min(loop_starts.get(key, limit), starts)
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
        if (event == 4 and count == limit and key not in hot_loop_seen
                and len(hot_loop_codes) < 16 and not _is_inside_import()):
            hot_loop_seen.add(key)
            hot_loop_codes.append(ref(code))
            if jit_mode == "auto" and len(hot_loop_codes) == 1:
                delay = auto_delay if auto_deadline is None else auto_deadline - monotonic()
                if delay <= 0:
                    auto_armed = True
                else:
                    try:
                        start_new_thread(_auto_watcher, (delay,))
                    except RuntimeError:
                        pass
            if key not in call_probed and len(call_probed) < 16:
                call_probed.add(key)
                try:
                    cur_ev = monitor.get_local_events(tool, code)
                    monitor.set_local_events(tool, code, cur_ev | events.CALL)
                except Exception:
                    pass
        # Keep all sites in the snapshot at the normal threshold. Only
        # observe additional starts until one function reaches the existing
        # start heat threshold or another entry establishes useful work.
        if (event == 1 and count >= limit and brief_starts and not has_training_candidates
                and len(code.co_code) <= _MAX_CODE):
            if count < jit_starts:
                return None
            has_training_candidates = True
        if auto_armed and key not in jit_attempted:
            # In automatic mode, only spend synchronous LLVM compile time on hot LOOPS
            # (event == 4, backedge >= 1024), never on loop-free methods called 32 times!
            if event == 4:
                if count >= jit_backedges:
                    _try_jit_compile(code, entry)
                    return disable
                return None
            if jit_mode == "eager" and count >= jit_starts:
                _try_jit_compile(code, entry)
                return disable
            return disable if count >= limit else None
        return disable if count >= limit else None

    def start(code, offset):
        nonlocal root, in_imports
        if root is None:
            if code.co_name == "<module>" and code.co_filename == script:
                root = code
                use_call = jit_mode != "off" or has_fast_tier0
                local_ev = events.PY_RETURN | (_call_events(code, events) if use_call else 0)
                if jit_mode == "auto" and policy == "auto" and _starts_import(code, offset + 2):
                    in_imports = True
                    monitor.register_callback(tool, events.LINE, script_line)
                    monitor.set_events(tool, 0)
                    local_ev |= events.LINE
                monitor.set_local_events(tool, code, local_ev)
                if generator_watch:
                    _arm_script_sites(code, consider=consider, enable=enable)
                if use_call:
                    jit_active_callers.add(id(code))
            return disable
        if late.armed:
            late.observe(code)
        watched = (generator_watch and code.co_flags & 0x20
                   and monitor.get_local_events(tool, code) & events.PY_RESUME)
        if watched:
            site, decision = observe_site(code, 1, offset)
            if site is None:
                return decision
        elif _skip_code(code):
            return disable
        if has_fast_tier0 and code.co_filename == script and id(code) not in caller_scanned and code.co_names:
            _precompile_callees(code)
        if has_fused_np and "numpy" in sys.modules and id(code) not in jit_attempted and id(code) not in np_checked:
            try:
                live_frame = sys._getframe(1)
            except ValueError:
                live_frame = None
            if live_frame is not None and _try_fused_np(code, live_frame, min_size=65536):
                return combine(site, decision, disable) if watched else disable
        sample = record(code, 1, offset if code.co_flags & 0x20 else None)
        return combine(site, decision, sample) if watched else sample

    def end(code, *_):
        if code is root:
            monitor.set_events(tool, 0)
            return None
        key = id(code)
        watched = width_returns.get(key)
        if watched is not None and watched[0]() is code:
            width_returns[key] = None
            current = monitor.get_local_events(tool, code)
            monitor.set_local_events(tool, code, current & ~(events.PY_RETURN | events.JUMP))
            # An early return before the first latch says nothing about
            # values on a future iteration. Keep those loop entries narrow.
            samples = watched[1]
            if samples:
                for mask in samples.values():
                    merge_width(key, mask)
                merge_width(key, sample_width(code))
                if key in wide_locals:
                    width_edges[key] = set(samples)
            return None
        return disable

    def resume(code, offset):
        if generator_watch and monitor.get_local_events(tool, code) & events.PY_RESUME:
            site, decision = observe_site(code, 2, offset)
            if site is None:
                return decision
            return combine(site, decision, record(code, 2, offset))
        return disable if _skip_code(code) else record(code, 2, offset)

    def jump(code, offset, destination):
        nonlocal root_edges, auto_deadline
        if destination >= offset or _skip_code(code):
            return disable
        watched = width_returns.get(id(code))
        if watched is not None and watched[0]() is code:
            # Sample in this callback to keep the live frame within the
            # adapter's search depth. DISABLE bounds the cost per jump site.
            watched[1][offset] = sample_width(code)
            return disable
        if code is root:
            # The script has no function entry. Keep the first hot loop's
            # deadline and start the timer only when another loop needs it.
            # Local CALL and return events remain independent of this site.
            if jit_mode != "auto" or auto_deadline is not None or hot_loop_codes:
                return disable
            if root_edges is None:
                root_edges = {}
            root_edges[offset] = n = root_edges.get(offset, 0) + 1
            if n < limit:
                return None
            auto_deadline = monotonic() + auto_delay
            root_edges = None
            return disable
        return record(code, 4, offset)

    if train:
        generation = f"{time_ns()}{os.getpid():010}"

    def _defer_training():
        # A warm pack replaces discovery for the entire script. If even one
        # entry needs training, keep all entries available for later inputs.
        if not defer_first or has_training_candidates or not synthetic:
            return False
        for cid, (_, _, handle, sample, _) in synthetic.items():
            # A speculative install and a single rejected call cannot
            # establish heat. Repeated misses still merit training even
            # when the installed entry disabled Python event counting.
            owner = getattr(handle, "owner", None)
            hits = getattr(owner, "hits", None)
            if _unproven_dispatch(owner, hits):
                continue
            if _hot_misses(owner, limit):
                return False
            if cid in layout_stencils or not sample or hits is None or hits >= limit:
                return False
            short, bounds, obs = sample
            if not short(bounds, obs, hits, jit_backedges):
                return False
        return True

    def finish():
        nonlocal finished, has_training_candidates
        finished = True
        pending_stencils.clear()
        try:
            done_lock.release()
        except RuntimeError:
            pass
        if monitor.get_tool(tool) != "recompyler run":
            return
        _release_monitor(monitor, tool, watched_sites)
        if generator_watch:
            finish_watch()
        fusion_groups = fused_ops = loads_saved = stores_saved = 0
        carried_loops = simd_hits = 0
        # A start entry trained from bytecode feedback cannot recover the
        # packed layout. Keep real completions, not speculative installs.
        layouts = []
        hot_layout = False
        direct = False
        deferred = 0
        if train:
            for cid, (weak, edge, owner) in nested_regions.items():
                code = weak()
                if code is not None and owner.hits:
                    # The region requires at least 16 remaining iterations
                    # after the first Python iteration. Only the latch is hot.
                    item = counts.get(cid)
                    locations = item[1] if item and item[0]() is code else {}
                    locations[4, edge] = max(16, locations.get((4, edge), 0))
                    counts[cid] = weak, locations
                    has_training_candidates = True
            nested_regions.clear()
            if brief_starts and not has_training_candidates:
                if synthetic or tier0_handles or jit_attempted:
                    has_training_candidates = True
                else:
                    deferred = brief_starts
            if _defer_training():
                # Only recipes that can reproduce training evidence may
                # survive deferral. Ordinary restoration closes discovery.
                deferred = len(synthetic)
                if shared:
                    for _, _, handle, _, provisional in synthetic.values():
                        if provisional is not None:
                            shared.finish(handle, handle.owner.hits, training=provisional)
                        else:
                            shared.finish(handle, 0)
                synthetic.clear()
            uncovered = set()
            for cid, (weak, edges, handle, _, _) in synthetic.items():
                code = weak()
                if code is None:
                    continue
                # A hot peer can keep this generation open. Don't seed a
                # job for a layout that only raised or declined once.
                # Real starts and backedges remain in counts for snapshot.
                if cid in layout_stencils and _unproven_dispatch(
                        handle.owner, getattr(handle.owner, "hits", None)):
                    continue
                item = counts.get(cid)
                locations = item[1] if item and item[0]() is code else {}
                # A successful seed call (e.g. an empty sequence) must not
                # erase a hot training opportunity on later input shapes.
                if _hot_misses(handle.owner, limit, locations.get((1, None), 0)):
                    uncovered.add(cid)
                    layout_stencils.pop(cid, None)
                counts[cid] = weak, locations
                locations[1, None] = limit
                if edges:
                    locations[4, max(edges)] = limit
                    # A later run of small values can make the stencil
                    # profitable again. Keep its hints and layout eligibility
                    # independent of the observed wide recovery sites.
                    if cid in width_edges:
                        for edge in width_edges[cid].intersection(edges):
                            locations[4, edge] = limit
                has_training_candidates = True
            synthetic.clear()
            tier0_feedback = _completed_feedback(tier0_obs, uncovered)
            tier0_obs.clear()
            for cid, (handle, obs, mask) in row_candidates.items():
                if handle.owner.hits >= limit and int.from_bytes(obs[4:8], "little") & mask == mask:
                    layout_stencils.pop(cid, None)
            row_candidates.clear()
            # A short input may complete on the scalar path without exercising
            # the vector schedule. Keep its ordinary training opportunity.
            for cid, handle in vector_candidates.items():
                if not handle.owner.simd_hits:
                    layout_stencils.pop(cid, None)
            # Keep existing training for single-type workloads. A single
            # portable recipe cannot describe both numeric signatures.
            for cid, (handle, already) in numeric_candidates.items():
                if not already and not handle.owner.alternate_hits:
                    layout_stencils.pop(cid, None)
            covered = set()
            for cid, (handle, key, minimum, restored) in layout_stencils.items():
                hits = getattr(getattr(handle, "owner", None), "hits", 0)
                obs = list_candidates.get(cid)
                if (obs and obs[2] and hits > 1
                        and int.from_bytes(obs[8:16], "little", signed=True) >= jit_backedges):
                    minimum = 2
                if hits >= minimum:
                    counts.pop(cid, None)
                    layouts.append(key)
                    if hits >= limit:
                        hot_layout = True
                    if hits >= limit and (restored or shared and shared.has_staged(handle)):
                        covered.add(id(handle))
            # Unexecuted speculative regions need no restoration. Keep full
            # discovery if any completed entry lacks a reusable call site.
            direct = bool(covered) and not (tier0_names or np_fused_names) and all(
                id(h) in covered or getattr(getattr(h, "owner", None), "hits", None) == 0
                for h in tier0_handles)
        layout_stencils.clear()
        for code, spec, record in recipes:
            numeric = numeric_candidates.get(id(code))
            if numeric and (not numeric[1] or numeric[0].owner.alternate_hits):
                continue
            candidate = vector_candidates.get(id(code))
            if spec[5][4][0] and (candidate is None or candidate.owner.simd_hits):
                try:
                    _publish_stencil(adapter, directory, code, spec, record, _publish_recipe, shared)
                except Exception:
                    pass
        recipes.clear()
        if shared:
            for handle in tier0_handles:
                shared.finish(handle, getattr(getattr(handle, "owner", None), "hits", 0))
            shared.flush()
        vector_candidates.clear()
        while tier0_handles:
            handle = tier0_handles.pop()
            try:
                if show_stats:
                    owner = getattr(handle, "owner", None)
                    carried_loops += getattr(owner, "carried_loops", 0)
                    simd_hits += getattr(owner, "simd_hits", 0)
                    fusion = getattr(owner, "fusion", None)
                    if fusion:
                        fusion_groups += fusion[0]
                        fused_ops += fusion[1]
                        loads_saved += fusion[2]
                        stores_saved += fusion[3]
            finally:
                try:
                    handle.close()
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
            if recipe_hits:
                parts.append(f"stencil_reused={recipe_hits}")
            if deferred:
                parts.append(f"training_deferred={deferred}")
            if np_fused_names:
                parts.append(f"numpy_fused={len(np_fused_names)}({','.join(np_fused_names)})")
            if jit_names:
                parts.append(f"tier1_jit={len(jit_names)}({','.join(jit_names)})")
            if jit_deferred:
                parts.append(f"jit_deferred={len(jit_deferred)}({','.join(jit_deferred)})")
            if array_hits and array_hits[0]:
                parts.append(f"array_loops={array_hits[0]}")
            elif not (tier0_names or stencil_names or np_fused_names or jit_names):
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
            if simd_hits:
                parts.append(f"simd_hits={simd_hits}")
            if fusion_groups:
                parts.append(f"fusion_groups={fusion_groups} fused_ops={fused_ops}"
                             f" slot_loads_saved={loads_saved} slot_stores_saved={stores_saved}"
                             f" carried_loops={carried_loops}")
            print("[recompyler] " + " ".join(parts), file=sys.stderr)
        # One snapshot per generation. Earlier stencils can run before later
        # hot functions are even called. Merge all list observations first,
        # then let the detached compiler build the pack after script exit.
        # A private engine child and its descendants end together. Retain
        # foreground optimization but never orphan a partial feedback job.
        if not train or not (has_training_candidates or direct):
            return
        if _build_in_progress(directory):
            return
        try:
            if adapter.run_cache_build() is None or file_stamp(script) != source_stamp:
                return
            cold_generators = []
            job = _snapshot(counts, limit, script, tier0_feedback, call_targets, loop_starts,
                            wide_locals=wide_locals, cold_generators=cold_generators)
            # A layout can consume the last hot location in an imported file.
            # Keep that source in the manifest even without an LLVM object.
            layout_inputs = tuple((path, file_stamp(path)) for path in {
                key[0] for site in layouts for key in site
                if key[0] != script and os.path.isabs(key[0])
            })
            # Without a peer there is no generation to hide later heat.
            if not job and not layouts:
                return
            monitor_tier0 = (bool(tier0_names or len(stencil_names) > len(layouts) or np_fused_names)
                             if job else not direct)
            watch = (_foreground_watches(job, cold_generators, defer_untyped=monitor_tier0)
                     if job or cold_generators else ())
            if watch is _DEFER_FEEDBACK:
                # An empty generation would close later training.
                return
            preview = None
            if (watch is None and preview_key and watch_starts and hot_layout and not monitor_tier0
                    and not cold_generators and not imports_changed()):
                uses = _preview_runs(job, monotonic() - started, auto_delay)
                if uses:
                    preview = preview_key, uses
                    watch = ()
            if watch is not None:
                inputs = dict(layout_inputs)
                inputs.update((source, stamp) for source, stamp, _, _ in job.values())
                _publish_untrained(directory, source_stamp, generation, layouts, tuple(inputs.items()),
                                   monitor=monitor_tier0, watch=watch, preview=preview)
                return
            _stage_feedback(adapter, directory, generation, source_stamp, paths, job, policy,
                            layouts, layout_inputs, monitor_tier0, cold_generators)
        except _MISS:
            pass  # Private cache failures never change the application's exit.

    monitor.use_tool_id(tool, "recompyler run")
    monitor.register_callback(tool, events.PY_START, start)
    monitor.register_callback(tool, events.PY_RETURN, end)
    monitor.register_callback(tool, events.PY_UNWIND, end)
    monitor.register_callback(tool, events.PY_RESUME, resume)
    monitor.register_callback(tool, events.JUMP, jump)
    monitor.register_callback(tool, events.CALL, on_call)
    _register_call_edges(monitor, tool)
    register(finish)
    monitor.set_events(tool, global_events)
