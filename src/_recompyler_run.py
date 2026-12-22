
"""Foreground side of the fork's automatic script cache."""
import marshal
import os
import sys
from _sha2 import sha256
from time import time_ns

from recompyler import _cache_root as cache_root, _script_code, _sources


def __getattr__(name):
    # Keep the discovery helpers importable without loading their bytecode
    # scanner on warm launches that only install a native function pack.
    if name in ("_FunctionAnalysis", "_indexed_producers", "_indexed_region",
                "_may_have_stencil_loop"):
        from recompyler import _native_discovery
        return getattr(_native_discovery, name)
    if name in ("_open_recipe", "_portable_stencil", "_publish_recipe", "_record_recipe",
                "_restore_spec", "open_cache"):
        from recompyler import _stencil_cache
        return getattr(_stencil_cache, name)
    if name in ("_WORKER", "_defer_dependency", "_find_function", "_functions",
                "_is_internal_module", "_snapshot"):
        from recompyler import _run_training
        return getattr(_run_training, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Keep the warm launcher independent of the Python-level types module.
FunctionType = type(lambda: None)
CodeType = type((lambda: None).__code__)

_MISS = (EOFError, OSError, TypeError, ValueError)
_ROOT = os.path.dirname(os.path.abspath(__file__))
_TRAINING_LIMIT = 16
_JIT_BACKEDGES = 1024


def file_stamp(path):
    info = os.stat(path)
    return info.st_mtime_ns, info.st_size, info.st_ino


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


def _read_manifest(directory):
    try:
        with open(os.path.join(directory, "ready"), "rb", buffering=0) as stream:
            # A sized FileIO read avoids probing file size and reading EOF
            # for small, atomically published manifests. Larger packs are
            # still read in full.
            data = stream.read(4096)
            if len(data) == 4096:
                data += stream.read()
            return marshal.loads(data, allow_code=False)
    except _MISS:
        return None


def _ready(directory, source_stamp, *, retrain=None):
    return _validate_manifest(directory, _read_manifest(directory), source_stamp, retrain=retrain)


def _required_layout(inputs):
    # Both current publishers put a required layout first. Validation
    # already checked that file. Older packs can have an unstamped hint.
    return (type(inputs) is tuple and len(inputs) > 0
            and type(inputs[0]) is tuple and len(inputs[0]) == 2 and inputs[0][0] == "layouts")


def _has_layouts(pack, inputs):
    return _required_layout(inputs) or os.path.isfile(os.path.join(pack, "layouts"))


def _empty_route(directory, pack, manifest):
    if len(manifest) == 7:
        return manifest[6]
    # Older generations kept their monitor decision outside the manifest.
    if os.path.isfile(os.path.join(directory, "use-tier0")):
        return "monitor"
    return "layouts" if _has_layouts(pack, manifest[3]) else "passthrough"


def _validate_manifest(directory, manifest, source_stamp, *, script=None, retrain=None):
    if manifest is None:
        return None
    try:
        watch = ()
        if len(manifest) in (6, 7):
            source, generation, names, inputs, retry_at, watch = manifest[:6]
            if (type(watch) is not tuple or (len(manifest) == 6 and not watch)
                    or any(type(key) is not bytes or len(key) != 32 for key in watch)):
                return None
            if len(manifest) == 7:
                route = manifest[6]
                if (names != () or route not in ("monitor", "layouts", "passthrough")
                        or type(inputs) is not tuple
                        or (route == "layouts") != _required_layout(inputs)):
                    return None
        else:
            source, generation, names, inputs, retry_at = manifest
        if (source != source_stamp or type(generation) is not str or not generation.isdecimal()
                or retry_at and time_ns() >= retry_at):
            return None
        pack = os.path.join(directory, generation)
        if type(names) is tuple and all(type(name) is str for name in names):
            try:
                # Only the foreground reader has a fresh stamp taken after
                # reading this manifest. Workers and tuners pass older stamps.
                for path, stamp in inputs:
                    if type(path) is str and os.path.isabs(path):
                        current = source_stamp if path == script else file_stamp(path)
                    else:
                        current = file_stamp(os.path.join(pack, path))
                    if current != stamp:
                        break
                else:
                    if not watch:
                        return names, pack
                    # A watch can be the only reason the directory exists.
                    # If it vanished, a later hot resume cannot leave a marker.
                    if ((names or _required_layout(inputs) or os.path.isdir(pack))
                            and not os.path.isfile(os.path.join(pack, "rediscover"))):
                        return names, pack
            except OSError:
                pass
            # A replacement generation must collect feedback for the previous
            # trained modules even when a foreground recipe still works.
            if retrain is not None:
                retrain.update(names)
    except _MISS:
        pass
    return None


def _manifest_record(source, generation, names, inputs, retry_at, watch, monitor=None):
    record = source, generation, names, inputs, retry_at
    if not names and monitor is not None:
        # Publish the route atomically with this generation's dependencies.
        route = "monitor" if monitor else "layouts" if _required_layout(inputs) else "passthrough"
        return record + (watch, route)
    return record + (watch,) if watch else record


def _publish_manifest(directory, record):
    """Atomically replace a manifest under the caller's build lease."""
    tmp = os.path.join(directory, f"ready.{time_ns()}{os.getpid():010}.tmp")
    with open(tmp, "xb") as stream:
        marshal.dump(record, stream, allow_code=False)
    try:
        os.replace(tmp, os.path.join(directory, "ready"))
    except OSError:
        os.unlink(tmp)
        raise


def _take_preview(directory, manifest, key, script, source_stamp):
    """Spend one use of an input-specific layout before fresh discovery."""
    try:
        preview = manifest[7]
        if (type(preview) is not tuple or len(preview) != 2 or preview[0] != key
                or type(preview[1]) is not int or not 0 < preview[1] <= _TRAINING_LIMIT
                or manifest[2] != () or manifest[4:6] != (0, ())
                or manifest[6] != "layouts"):
            return None
        record = manifest[:7]
        ready = _validate_manifest(directory, record, source_stamp, script=script)
        if ready is None:
            return None
        lease = _build_lease(directory, create=True)
        if not lease:
            return None
        with lease:
            if _read_manifest(directory) != manifest:
                return None
            _publish_manifest(directory, record + ((key, preview[1] - 1),))
        return ready
    except _MISS:
        return None


def _generator_key(code):
    # Advisory only. A match can request new observations, never install code.
    return sha256(marshal.dumps((code.co_qualname, code.co_firstlineno, code.co_code), 2)).digest()


def _watch_generators(adapter, script, pack, keys, promotion=None):
    """Leave the active warm pack alone until a real entry becomes hot."""
    return _warm_probes(adapter, script, pack, keys, promotion)


def _generator_probes(adapter, script, pack, keys, promotion, tool):
    from _weakref import ref

    monitor = sys.monitoring
    events, disable = monitor.events, monitor.DISABLE
    wanted, counts = frozenset(keys), {}
    hot = False
    marker = os.path.join(pack, "rediscover")
    if promotion is not None:
        # Resolve the snapshot machinery before user code installs import hooks.
        from recompyler._run_feedback import _promote_generators
        manifest, paths, policy = promotion
        main = sys.modules.get("__main__")
        paths = tuple(os.path.abspath(path) for path in paths if type(path) is str)

    def record(code, offset, event=2):
        nonlocal hot
        observed = counts.get(id(code))
        if observed is None or observed[0]() is not code:
            return disable
        locations = observed[1]
        key = event, offset
        locations[key] = count = locations.get(key, 0) + 1
        if count >= _TRAINING_LIMIT:
            hot = True
            return disable

    def consider(child, matches):
        if child.co_flags & 0x20 and child.co_filename == script:
            key = _generator_key(child)
            if key in wanted:
                # Two expressions can share a line and bytecode.
                # Never instrument an ambiguous, possibly warm peer.
                matches[key] = child if key not in matches else None

    def enable(matches):
        for child in matches.values():
            if child is not None:
                flags = monitor.get_local_events(tool, child)
                monitor.set_local_events(tool, child, flags | events.PY_START | events.PY_RESUME)
                counts[id(child)] = ref(child), {}

    def finish():
        if hot:
            try:
                # Never invalidate a newer generation published concurrently.
                if adapter.run_cache_build() is not None:
                    open(marker, "xb").close()
                    # The marker remains the fallback for any staging failure.
                    if promotion is not None:
                        _promote_generators(adapter, script, pack, manifest, paths, policy,
                                            main, counts)
            except Exception:
                pass

    return consider, enable, record, finish, counts.values()


def _release_monitor(monitor, tool, watched):
    # Disabled local resumes can survive tool release on reused code. Clear
    # only this owner's local events. Restarting all tools affects debuggers.
    try:
        for weak, _ in watched:
            code = weak()
            if code is not None:
                monitor.set_local_events(tool, code, 0)
    finally:
        monitor.clear_tool_id(tool)
        monitor.free_tool_id(tool)


def _arm_script_sites(code, watch=None, consider=None, enable=None, *, sources=_sources):
    """Select layout callers and unique generator keys before script execution."""
    skipped = [] if watch and consider else None
    matches = {} if consider else None
    for caller in sources(code, all_scopes=not watch, pruned=skipped):
        if watch:
            watch(caller, _layout_key(caller))
        if matches is not None and caller.co_flags & 0x20:
            try:
                consider(caller, matches)
            except Exception:
                # An incomplete collision check invalidates every match.
                matches = None
    if matches is not None:
        try:
            # Inspect excluded branches for collisions without installing
            # layout probes under scopes normal discovery would prune.
            for branch in skipped or ():
                for child in sources(branch, all_scopes=True):
                    consider(child, matches)
            enable(matches)
        except Exception:
            pass


def _call_events(code, events):
    # In 3.14 a conditional expression can join at JUMP_FORWARD
    # before a common CALL. Only watch callers with a possible join.
    if len(code.co_code) <= 2048:
        ops = code.co_code[::2]
        join = ops.find(77)
        if join >= 0 and ops.find(52, join + 1) >= 0:
            return events.CALL | events.BRANCH_LEFT | events.BRANCH_RIGHT
    return events.CALL


def _rearm_calls(monitor, tool, code):
    # Only reset our own CALL sites. Preserve e.g. generator resume and
    # width sampling and never restart events owned by a debugger.
    flags = monitor.get_local_events(tool, code)
    if flags & monitor.events.CALL:
        monitor.set_local_events(tool, code, flags & ~monitor.events.CALL)
        monitor.set_local_events(tool, code, flags)


def _large_sequence(target, arg, budget):
    # Size is only a scheduling hint. Never invoke a user length hook.
    if target.co_argcount == 1 and (type(arg) is range or type(arg) is list or type(arg) is tuple):
        try:
            return len(arg) >= budget
        except OverflowError:
            pass
    return False


class _LateCalls:
    """Reopen a retired CALL once when a different script function starts."""

    def __init__(self, monitor, tool, candidate):
        self.monitor, self.tool = monitor, tool
        self.candidate = candidate
        self.callers = {}
        self.armed = {}
        self.reached = {}
        self.protected = set()

    def protect(self, handle):
        # A local start event on a guarded helper blocks the enclosing
        # native entry. Use the recorded dependencies, not global names.
        for code in getattr(getattr(handle, "owner", None), "helper_codes", ()):
            self.protected.add(id(code))
            self.cancel(code)
            self.reached.pop(id(code), None)

    def watch(self, root, caller, skip):
        if (root is None or caller is not root and not caller.co_flags & 0x20
                or len(caller.co_code) > 2048):
            return
        # A conditional join or a computed subscript before a CALL. The
        # former may take a previously untrained arm on a later launch.
        raw = caller.co_code
        ops = raw[::2]
        if caller is root and 75 not in ops and 76 not in ops:
            return
        end = ops.rfind(52)
        if end < 0 or (77 not in raw[:2*end:2] and b"\x2c\x1a" not in raw[:2*end]):
            return
        scan = not self.callers
        self.callers[id(caller)] = caller
        if not scan:
            return
        m = self.monitor
        # Bound the scan and number of event registrations independently.
        # Use the same eligibility screen as foreground loop discovery.
        for code in root.co_consts[:128]:
            if (type(code) is CodeType and code.co_argcount == 1 and not code.co_flags & 0x2bc
                    and not code.co_freevars and not code.co_exceptiontable
                    and len(code.co_code) <= 2048 and id(code) not in skip and id(code) not in self.protected
                    and self.candidate(code)
                    and not m.get_local_events(self.tool, code)):
                self.armed[id(code)] = code
                m.set_local_events(self.tool, code, m.events.PY_START)
                if len(self.armed) == 16:
                    break

    def cancel(self, code):
        if self.armed.pop(id(code), None) is not code:
            return False
        m = self.monitor
        flags = m.get_local_events(self.tool, code)
        m.set_local_events(self.tool, code, flags & ~m.events.PY_START)
        return True

    def observe(self, code, *, warm=False):
        if not self.cancel(code):
            return
        # Only look at code identity. Do not retain frames, function
        # objects or arguments. The next CALL supplies the actual binding.
        try:
            caller = sys._getframe(4 if warm else 3).f_code
        except Exception:
            return
        if self.callers.get(id(caller)) is not caller:
            return
        m = self.monitor
        flags = m.get_local_events(self.tool, caller)
        if flags & m.events.CALL:
            _rearm_calls(m, self.tool, caller)
        elif warm:
            m.set_local_events(self.tool, caller, flags | m.events.CALL)
        if warm:
            self.reached[id(code)] = caller


def _register_call_edges(monitor, tool):
    def edge(code, offset, destination):
        # A new direction can change the callable at a retired offset.
        # Ignore FOR_ITER and SEND. Each direction disables independently.
        if 100 <= code.co_code[offset] <= 103:  # 3.14 POP_JUMP_IF_*
            _rearm_calls(monitor, tool, code)
        return monitor.DISABLE

    monitor.register_callback(tool, monitor.events.BRANCH_LEFT, edge)
    monitor.register_callback(tool, monitor.events.BRANCH_RIGHT, edge)


def _warm_probes(adapter, script, pack, keys, promotion, layout=None):
    """One global start event, then only local events on selected script code."""
    if not layout and not keys:
        return
    from atexit import register

    monitor = sys.monitoring
    tool = next((i for i in (4, 3) if monitor.get_tool(i) is None), None)
    if tool is None:
        return
    label = "recompyler layouts" if layout else "recompyler generator discovery"
    arm_sites = _arm_script_sites
    handles = watch = consider = enable = None
    watched = ()
    armed = closed = False
    if layout:
        handles, watch, rearm, restore, release = _layout_probes(adapter, script, pack, tool, bool(keys), *layout)
    if keys:
        consider, enable, record, finish, watched = _generator_probes(
            adapter, script, pack, keys, promotion, tool)

    def start(code, offset):
        nonlocal armed
        if armed:
            repeat = layout and rearm(code)
            decision = record(code, offset, 1) if keys else monitor.DISABLE
            # A polymorphic caller still needs starts after a generator gets hot.
            return None if repeat else decision
        if code.co_filename != script or code.co_name != "<module>":
            return monitor.DISABLE
        monitor.set_events(tool, 0)
        armed = True
        arm_sites(code, watch, consider, enable)

    def close():
        nonlocal closed
        if closed:
            return
        closed = True
        if monitor.get_tool(tool) == label:
            _release_monitor(monitor, tool, watched)
            if keys:
                finish()
        if layout:
            release()

    try:
        monitor.use_tool_id(tool, label)
    except ValueError:
        if layout:
            release()
        return
    try:
        monitor.register_callback(tool, monitor.events.PY_START, start)
        if layout:
            monitor.register_callback(tool, monitor.events.CALL, restore)
            _register_call_edges(monitor, tool)
        if keys:
            monitor.register_callback(tool, monitor.events.PY_RESUME, record)
        register(close)
        monitor.set_events(tool, monitor.events.PY_START)
    except Exception:
        close()
    return handles


def _dependency_policy():
    return "full" if os.environ.get("RECOMPYLER_DEPENDENCIES") == "full" else "auto"


def _run_directory(adapter, script, cache_dir, policy=None):
    build = adapter.run_cache_build()
    if build is None:  # Keep the implicit cache invisible to audit hooks.
        return None
    image = adapter.python_image()
    if image is None:
        return None
    cache = cache_root(cache_dir)
    # Identical compiler sources in a checkout and a portable install can
    # produce packs whose bindings refer to different runtime locations.
    identity = marshal.dumps(("layout-paths-1", os.path.normcase(script), image[0], adapter.COMPILER_DIGEST, build,
                              policy or _dependency_policy(), os.path.normcase(_ROOT),
                              os.environ.get("PYTHONPATH")))
    return os.path.join(cache, "run", sha256(identity).hexdigest())


def _tune_marker(pack, arguments):
    fields = (os.path.normcase(os.getcwd()), tuple(arguments), os.environ.get("PYTHONPATH"),
              os.environ.get("RECOMPYLER_FAST"), os.environ.get("RECOMPYLER_STRICT_NP_REDUCE"),
              os.environ.get("RECOMPYLER_THREADS"))
    # Hash values independently of marshal's object-sharing references.
    key = sha256(repr(fields).encode("utf-8", "surrogatepass")).hexdigest()
    return os.path.join(pack, "bypass-" + key)


def _tuned_exclusions(marker, trial):
    # None means complete bypass, an empty set means the original native pack.
    if trial == "bypass:" + marker:
        return None
    if trial == "layouts:" + marker:
        return "layouts"
    if trial == "native:" + marker:
        return ()
    if trial and trial.startswith("exclude:") and trial.endswith(":" + marker):
        raw = trial.split(":", 2)[1]
    elif os.path.isfile(marker):
        try:
            with open(marker, "rb") as file:
                data = file.read(65 * 32 + 1)
            if not data:  # Original whole-script bypass marker.
                return None
            raw = data.decode("ascii")
        except (OSError, UnicodeError):
            return ()
    else:
        return ()
    if raw == "layouts":
        return raw
    if len(raw) >= 65 * 32:
        return ()
    digests = raw.split(",")
    if any(len(s) != 64 or not all(c in "0123456789abcdef" for c in s)
           for s in digests):
        return ()
    return frozenset(digests)


def _layout_key(code):
    return code.co_filename, code.co_qualname, code.co_firstlineno


def _recipe_path(directory, code):
    name = sha256(marshal.dumps((code.co_qualname, code.co_firstlineno), 2)).hexdigest()
    return os.path.join(directory, "stencils", name)


def _recipe_key(adapter, directory, code):
    # The filename is stable across edits. The protected record is bound
    # to the actual bytecode (including literals), ABI and compiler inputs.
    return sha256(marshal.dumps(("stencil-2", adapter.COMPILER_DIGEST,
                                 sys.implementation.cache_tag, directory, code), 2)).digest()


def _load_stencil(adapter, directory, fn, shared, open_recipe, restore_spec):
    try:
        code = fn.__code__
        path = _recipe_path(directory, code)
        if shared and not os.path.isfile(path):
            return shared.restore(fn)
        key = _recipe_key(adapter, directory, code)
        packed = shared.open_script(path, key) if shared else open_recipe(adapter, path, key)
        spec = restore_spec(adapter, fn, packed) if packed else None
        if spec is not None and fn.__code__ is code:
            return adapter.install_stencil(fn, *spec)
    except Exception:
        # Cache availability never changes the result of the Python call.
        return None


def _layout_index(sites):
    # A script can reach the target through an imported wrapper. Index
    # every caller by its final targets so probes share a retirement test.
    callers = {}
    targets = set()
    for caller, *wrappers, target in sites:
        for key in (caller, *wrappers):
            callers.setdefault(key, set()).add(target)
        targets.add(target)
    return callers, targets


def _restore_layouts(adapter, pack, script, *, use_recipes=True, cache_dir=None, trained=(),
                     keys=(), promotion=None):
    """Restore portable stencils or recompile using this process's classes."""
    layout = None
    try:
        with open(os.path.join(pack, "layouts"), "rb") as stream:
            callers, targets = _layout_index(marshal.load(stream, allow_code=False))
        if targets:
            layout = callers, targets, use_recipes, cache_dir, trained
    except _MISS:
        pass
    return _warm_probes(adapter, script, pack, keys, promotion, layout)


def _layout_probes(adapter, script, pack, tool, combined, callers, targets, use_recipes, cache_dir, trained):
    monitor = sys.monitoring
    from recompyler._native_discovery import _indexed_producers, _indexed_region, _may_have_stencil_loop
    if use_recipes:
        from recompyler._stencil_cache import _namespace, _open_recipe, _restore_spec, open_cache
    shared = open_cache(adapter, cache_dir) if use_recipes else None
    handles = []
    watched = {}
    polymorphic = {}
    late = _LateCalls(monitor, tool, _may_have_stencil_loop) if shared and not trained else None
    root = None
    builtins = vars(sys.modules["builtins"])
    initial_import = builtins.get("__import__")

    def set_calls(code, flags):
        # PY_RESUME belongs exclusively to the generator observer. Preserve
        # both of its events when retiring or resetting the layout calls.
        if combined and code.co_flags & 0x20 and monitor.get_local_events(tool, code) & monitor.events.PY_RESUME:
            flags |= monitor.events.PY_START | monitor.events.PY_RESUME
        monitor.set_local_events(tool, code, flags)

    def watch(caller, key):
        nonlocal root
        if root is None and caller.co_name == "<module>":
            root = caller
        children = callers.get(key)
        if not children or id(caller) in watched or targets.isdisjoint(children):
            return
        # Even a single trained target may follow a builtin or an opaque
        # callable at the same offset. Keep its unseen directions armed.
        events = _call_events(caller, monitor.events)
        if len(children) > 1:
            # Bound probes even if this run takes only one branch.
            polymorphic[id(caller)] = 64, children
            events |= monitor.events.PY_START
        set_calls(caller, events)
        watched[id(caller)] = caller
        if late and caller.co_filename == script:
            late.watch(root, caller, watched)

    def rearm(code):
        if late and late.armed:
            late.observe(code, warm=True)
        if id(code) in polymorphic:
            # A repeated wrapper may dispatch a different callback at the
            # same bytecode offset. Reset its local one-shot decisions.
            remaining, children = polymorphic[id(code)]
            if not remaining or targets.isdisjoint(children):
                del polymorphic[id(code)]
                set_calls(code, 0)
                return
            polymorphic[id(code)] = remaining - 1, children
            _rearm_calls(monitor, tool, code)
            return True

    def retire(key):
        targets.remove(key)
        if not targets:
            polymorphic.clear()
            for caller in watched.values():
                set_calls(caller, 0)

    def bind_global(fn, children):
        # Local CALL probes inhibit a trained caller's earlier backedges.
        # Try only an unambiguous same-module recipe, never speculative
        # compilation. A miss leaves ordinary live CALL resolution intact.
        if not shared or len(children) != 1 or type(fn.__module__) is not str or fn.__module__ not in trained:
            return
        target, = children
        if target not in targets or target[0] != fn.__code__.co_filename:
            return
        name = target[1]
        if type(name) is not str or name not in fn.__code__.co_names:
            return
        try:
            child = _namespace(fn.__globals__).get(name)
            if (type(child) is not FunctionType or child.__globals__ is not fn.__globals__
                    or _layout_key(child.__code__) != target):
                return
            handle = shared.restore(child)
        except Exception:
            return
        if handle is not None:
            handles.append((handle, True))
            retire(target)

    def restore(code, offset, fn, arg0):
        if type(fn) is not FunctionType:
            return monitor.DISABLE
        key = _layout_key(fn.__code__)
        if key in callers:
            bind_global(fn, callers[key])
            watch(fn.__code__, key)
        if key in targets:
            if late:
                late.cancel(fn.__code__)
            retire(key)
        elif (not late or late.reached.pop(id(fn.__code__), None) is not code
              or not _large_sequence(fn.__code__, arg0, _JIT_BACKEDGES)
              or builtins.get("__import__") is not initial_import):
            return monitor.DISABLE
        try:
            handle = None
            if use_recipes and fn.__code__.co_filename == script:
                handle = _load_stencil(adapter, os.path.dirname(pack), fn, shared, _open_recipe, _restore_spec)
            elif shared:
                handle = shared.restore(fn)
            if handle is not None:
                if late:
                    late.protect(handle)
                handles.append((handle, True))
                return
            handle = _indexed_region(adapter, fn)
            if handle is not None:
                handles.append((handle, False))
                for producer, child_facts in _indexed_producers(fn):
                    child = _indexed_region(adapter, producer, child_facts)
                    if child is not None:
                        handles.append((child, False))
                return
            from recompyler._stencil_compile import compile_stencil, install_numeric_variants
            spec = compile_stencil(fn, require_loop=True, arg0=None if arg0 is monitor.MISSING else arg0)
            if spec is not None:
                handle = install_numeric_variants(adapter, fn, spec, cache=shared)
                if handle is not None:
                    if late:
                        late.protect(handle)
                    handles.append((handle, False))
        except Exception:
            pass

    def release():
        for handle, _ in handles:
            if shared:
                shared.finish(handle, getattr(handle.owner, "hits", 0))
            handle.close()
        if shared:
            shared.flush()

    return handles, watch, rearm, restore, release


def arm(adapter, script, cache_dir, paths, *, jit="auto", stats=False, module=None, background=True):
    """Set up warm delivery, Tier-0 C kernels, auto Tier-1 JIT, and exit training."""
    # Explicit tuning needs a complete generation for its paired samples.
    # Consume the setup request before the script or its children can see it.
    calibrating = os.environ.pop("_RECOMPYLER_TUNE_SETUP", None) == "1"
    if sys._jit.is_enabled():
        return
    show_entries = os.environ.get("RECOMPYLER_ENTRY_STATS") == "1"
    show_stats = bool(stats or show_entries or os.environ.get("RECOMPYLER_STATS") == "1")
    t_start_ns = time_ns()
    env_jit = os.environ.get("RECOMPYLER_JIT")
    if jit == "async" or (jit == "auto" and env_jit == "async"):
        from recompyler._async_jit import arm_async
        return arm_async(adapter, script, show_stats)
    if jit is True or env_jit == "1":
        jit_mode = "eager"
    elif jit is False or jit == "off" or env_jit == "0":
        jit_mode = "off"
    elif jit == "eager":
        jit_mode = "eager"
    else:
        jit_mode = "auto"
    try:
        policy = _dependency_policy()
        # The same source can see different imports and globals under -m.
        identity = policy if module is None else (policy, module)
        directory = _run_directory(adapter, script, cache_dir, identity)
        if directory is None:
            return
        use_arrays = jit_mode != "off" and os.environ.get("RECOMPYLER_ARRAY_LOOPS") == "1"
        if not use_arrays:
            manifest = _read_manifest(directory)
        source_stamp = file_stamp(script)
    except (KeyError, OSError, ValueError):
        return

    array_hits = None
    if use_arrays:
        try:
            from recompyler._array_loops import arm_script
            array_hits = arm_script(script, show_stats)
        except Exception:
            pass
    use_recipes = (hasattr(adapter, "stencil_recipe")
                   and os.environ.get("RECOMPYLER_STENCIL_CACHE") != "0")
    retrain = set()
    # Array setup can execute Python between the stamp and manifest lookup.
    # Keep its independent input checks, including a second main-file stat.
    if use_arrays:
        manifest = _read_manifest(directory)
    # Temporary layouts have one extra field. Only the ordinary automatic
    # reader may consume them. Workers, tuning and explicit modes ignore them.
    preview = type(manifest) is tuple and len(manifest) == 8
    automatic = background and jit_mode == policy == "auto" and not use_arrays
    preview_key = None
    if automatic and use_recipes and not calibrating and (preview or manifest is None):
        try:
            preview_key = _tune_marker("", sys.argv[1:])
        except _MISS:
            pass
    if preview:
        ready = (_take_preview(directory, manifest, preview_key, script, source_stamp)
                 if preview_key is not None else None)
        # An exhausted or mismatched trial must leave full discovery open.
        preview_key = None
        manifest = manifest[:7]
    else:
        ready = _validate_manifest(directory, manifest, source_stamp,
                                   script=None if use_arrays else script, retrain=retrain)
    tier0_only = False
    if ready is not None:
        names, pack = ready
        watch = manifest[5] if background and len(manifest) >= 6 else ()
        route = None if names else _empty_route(directory, pack, manifest)
        # Trained peers and monitored packs need complete rediscovery.
        promotion = ((manifest, paths, policy) if watch and len(manifest) == 7
                     and not manifest[4] and route in ("layouts", "passthrough") else None)
        if names or route == "layouts":
            excluded = ()
            if names and jit_mode == "auto":
                marker = _tune_marker(pack, sys.argv[1:])
                trial = os.environ.pop("_RECOMPYLER_TUNE_TRIAL", None)
                excluded = _tuned_exclusions(marker, trial)
                if excluded == "layouts":
                    # Keep stencils, skip the trained function pack. A lost
                    # layout file falls back to the normal warm route.
                    if os.path.isfile(os.path.join(pack, "layouts")):
                        names = ()
                    excluded = ()
                if excluded is None:
                    if show_stats:
                        from atexit import register
                        def _print_tuned_stats():
                            ms = (time_ns() - t_start_ns) / 1e6
                            count = array_hits[0] if array_hits else 0
                            print(f"[recompyler] mode=tuned-passthrough accelerated={count} wall={ms:.1f}ms",
                                  file=sys.stderr)
                        register(_print_tuned_stats)
                    return
            session = None
            if names:
                from atexit import register
                session = (adapter.open_warm_cache(names, pack, excluded) if excluded
                           else adapter.open_warm_cache(names, pack))
                # Release watched globals and native handles before interpreter
                # teardown. Later registrations (app, stats, layouts) run first.
                register(session.close)
                if "__main__" in names:
                    session.watch_main()
            restored = _restore_layouts(adapter, pack, script, use_recipes=use_recipes,
                                        cache_dir=cache_dir, trained=names, keys=watch, promotion=promotion)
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
                    if excluded:
                        extra += f" excluded={len(excluded)}"
                    if restored:
                        extra += f" layout_hits={sum(h.owner.hits for h, _ in restored)}"
                        vector_hits = sum(getattr(h.owner, "simd_hits", 0) for h, _ in restored)
                        if vector_hits:
                            extra += f" simd_hits={vector_hits}"
                        reused = sum(cached for _, cached in restored)
                        if reused:
                            extra += f" stencil_reused={reused}"
                    if show_entries and hasattr(session, "entry_stats"):
                        # These are cumulative counters. First binding is lazy
                        # and checksum time is already included in payload time.
                        phases = getattr(session, "stats", None)
                        if phases:
                            print("[recompyler] warm_phases",
                                  *(f"{key}={value}" for key, value in phases.items()), file=sys.stderr)
                        events = {1: "start", 2: "resume", 4: "backedge"}
                        for path, name, line, event, pc, calls, deopts, retired in session.entry_stats():
                            print(f"[recompyler] entry={name!a} source={path!a} line={line} "
                                  f"event={events[event]} pc={pc} attempts={calls} "
                                  f"deopts={deopts} retired={retired}", file=sys.stderr)
                    mode = "warm-cache" if names else "tier0"
                    print(f"[recompyler] mode={mode} modules=[{mods}]{extra} wall={ms:.1f}ms", file=sys.stderr)
                _reg(_print_warm_stats)
            return
        # Empty Tier-2 pack: only arm zero-LLVM Tier-0/NumPy hooks if Cold #1 actually
        # used Tier-0 stencils or NumPy fusion; otherwise return immediately with ZERO
        # sys.monitoring overhead on uncompilable scripts (e.g. regex/OOP libraries)!
        if (route != "monitor"
                or not (hasattr(adapter, "install_tier0") or hasattr(adapter, "install_stencil")
                        or hasattr(adapter, "install_fused_np"))):
            if watch:
                _watch_generators(adapter, script, pack, watch, promotion)
            if show_stats:
                from atexit import register as _reg
                def _print_pass_stats():
                    ms = (time_ns() - t_start_ns) / 1e6
                    count = array_hits[0] if array_hits else 0
                    print(f"[recompyler] mode=warm-passthrough accelerated={count} wall={ms:.1f}ms", file=sys.stderr)
                _reg(_print_pass_stats)
            return
        tier0_only = True
        jit_mode = "off"

    # Resolve helpers before user code, but only after the warm routes exit.
    from recompyler._run_training import arm_training
    arm_training(adapter, script, paths, directory, source_stamp, cache_dir=cache_dir,
                 jit_mode=jit_mode, policy=policy, use_recipes=use_recipes, tier0_only=tier0_only,
                 retrain=retrain, show_stats=show_stats, array_hits=array_hits, t_start_ns=t_start_ns,
                 background=background, generator_watch=(pack, watch) if tier0_only and watch else None,
                 preview_key=preview_key)


def arm_console(adapter, script):
    arm(adapter, os.path.abspath(script), None, sys.path)


def _interpreter_prefix():
    # Only the part before argv[1:] can contain the launcher. In particular,
    # a driver can take "-m recompyler" as arguments for a child process.
    original = sys.orig_argv
    at = len(original) - len(sys.argv)
    if at >= 2 and original[at - 1:at + 1] == ["-m", "recompyler"]:
        at -= 1
    return original[:max(1, at)]


def run_module(name, arguments, *, jit="auto", stats=False):
    """Run a package or module in the real __main__, using -m lookup semantics."""
    import runpy
    try:
        from _recompyler_adapter import adapter
    except ImportError:
        adapter = None

    sys.orig_argv = [*_interpreter_prefix(), "-m", name, *arguments]
    sys.argv = ["-m", *arguments]
    if not sys.flags.safe_path:
        sys.path[:1] = [os.getcwd()]
    # Package initialization can inspect __main__ and retain its identity.
    # Clear launcher state before resolution, then execute the loader's code
    # exactly once, including relative imports and SystemExit.
    namespace = vars(sys.modules["__main__"])
    namespace.clear()
    namespace.update(__name__="__main__", __doc__=None, __package__=None,
                     __loader__=None, __spec__=None, __builtins__=sys.modules["builtins"])
    sys.audit("cpython.run_module", name)
    try:
        fullname, spec, code = runpy._get_module_details(name, runpy._Error)
    except runpy._Error as exc:
        raise SystemExit(f"{sys.executable}: {exc}") from None
    sys.argv[0] = spec.origin
    # Never bind file-based feedback to an archive member, synthetic code,
    # or an unrelated source file selected by a custom loader.
    from _frozen_importlib_external import SourceFileLoader
    file_entry = (type(spec.loader) is SourceFileLoader and type(spec.origin) is str
                  and type(code) is CodeType and code.co_filename == spec.origin
                  and spec.origin.endswith(".py") and os.path.isfile(spec.origin))
    if file_entry and adapter is not None and hasattr(adapter, "run_file"):
        try:
            arm(adapter, spec.origin, None, sys.path, jit=jit, stats=stats, module=fullname)
        except _MISS:
            pass
    elif stats or os.environ.get("RECOMPYLER_STATS") == "1":
        print("[recompyler] mode=module-passthrough accelerated=0", file=sys.stderr)
    runpy._run_code(code, namespace, None, "__main__", spec)
    return 0


def _validated_script(adapter, script, fallback):
    """Consume a cold validation result only while it still describes this file."""
    raw, code, columns, digits = fallback.pop()
    if (code.co_filename != script or adapter.script_config() != columns
            or sys.get_int_max_str_digits() != digits or sys.gettrace() or sys.getprofile()):
        return None
    try:
        with open(script, "rb") as stream:
            if stream.read(len(raw) + 1) == raw:
                return code
    except OSError:
        pass
    return None


def run(adapter, script, arguments, cache_dir=None, *, jit="auto", stats=False, script_size=None,
        background=True, fallback=None):
    prefix = _interpreter_prefix()
    paths = sys.path[not sys.flags.safe_path:]
    sys.orig_argv = [*prefix, script, *arguments]
    sys.argv = [script, *arguments]
    script = os.path.abspath(script)
    skip_first_line = "-x" in prefix[1:]
    code = None
    use_code = not skip_first_line and jit not in (False, "off") and os.environ.get("RECOMPYLER_JIT") != "0"
    if use_code and not fallback:
        if script_size is None:
            try:
                script_size = os.path.getsize(script)
            except OSError:
                script_size = 0
        code = _script_code(script, script_size, adapter=adapter, directory=cache_dir, stats=stats)
    if not sys.flags.safe_path:
        sys.path[:1] = [os.path.dirname(script)]
    # runpy executed the CLI in the same module site initialization can
    # already have referenced. Remove CLI globals while keeping its identity.
    namespace = vars(sys.modules["__main__"])
    namespace.clear()
    namespace.update(__name__="__main__", __doc__=None, __package__=None,
                     __loader__=None, __spec__=None, __builtins__=sys.modules["builtins"])
    try:
        arm(adapter, script, cache_dir, paths, jit=jit, stats=stats, background=background)
    except _MISS:
        pass
    if use_code and fallback:
        code = _validated_script(adapter, script, fallback)
    if code is not None and adapter.script_config() is not None:
        from _frozen_importlib_external import SourceFileLoader
        return adapter.run_code(code, SourceFileLoader("__main__", script))
    return adapter.run_file(script, skip_first_line)
