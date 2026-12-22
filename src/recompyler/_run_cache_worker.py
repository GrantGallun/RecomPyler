
"""Compile one private feedback snapshot without executing application code."""
import marshal
import os
import sys


_MODULE_LIMIT = 8
_ROOT = os.path.dirname(os.path.dirname(__file__))
if not __package__:
    # The isolated worker needs the runner's lease and stamp helpers before
    # it can decide whether to open a snapshot or install its search paths.
    sys.path.insert(0, _ROOT)


def _dependency_candidate(observation):
    """Estimate work that can stay native before starting an LLVM worker."""
    from recompyler._instruction_stream import instructions, opcode

    code, locations, adaptive = observation[:3]
    if not locations:
        return False
    # Feedback synthesized by a successful first-tier kernel is stronger
    # evidence than a static estimate of what a dependency might do.
    if len(observation) > 4 and observation[4]:
        return True
    # If even the busiest loop averaged fewer than two backedges per
    # invocation when it became hot, entry and exit costs tend to dominate.
    if len(observation) > 6 and observation[6]:
        return False
    loop = any(event == 4 for event, _ in locations)
    arithmetic = calls = branches = 0
    indexed = False
    for offset, name, _, _ in instructions(code):
        kind = opcode.opname[adaptive[offset]]
        if kind.startswith("BINARY_OP_SUBSCR_") or kind.startswith("STORE_SUBSCR_"):
            indexed = True
        elif kind.startswith("BINARY_OP_") and kind.endswith(("_INT", "_FLOAT")):
            arithmetic += 1
        if name in ("CALL", "CALL_KW", "CALL_FUNCTION_EX"):
            calls += 1
        elif name.startswith(("POP_JUMP", "JUMP")):
            branches += 1
    # Hot starts alone include a great many short wrappers. Favor straight
    # arithmetic or an observed loop with specialized operations. Many calls
    # and branches increase guard/exit costs and duplicate large LLVM regions.
    if not loop and arithmetic < 2:
        return False
    if not (arithmetic or indexed):
        return False
    # Charge twice for a call (leave and re-enter native code). Allow an
    # extra split for every two specialized arithmetic operations.
    return branches + 2 * calls <= 12 + arithmetic // 2


def _select_dependencies(job, only=None):
    """Keep callee bindings and feedback, prune only independent entry points."""
    dependencies = []
    hot = 0
    for name, (source, _, functions, _) in job.items():
        if name == "__main__" or not {"site-packages", "dist-packages"}.intersection(
                os.path.normcase(source).split(os.sep)):
            continue
        dependencies.append(name)
        hot += sum(bool(item[1]) for _, obs in functions.values() for item in obs)
    # Narrow profiles can afford the usual typed planner. With more hot
    # functions than worker slots, screen dependencies before launching LLVM.
    if hot <= _MODULE_LIMIT:
        return
    for name in dependencies:
        if only is not None and only != name:
            continue
        functions = job[name][2]
        for key, (code, observations) in functions.items():
            functions[key] = code, tuple(
                item if not item[1] or _dependency_candidate(item)
                else (item[0], (), *item[2:])
                for item in observations
            )


def _read(task, *, compiler=False):
    with open(task, "rb") as stream:
        source_stamp, paths, job, *options = marshal.load(stream)
        cold_generators = ()
        if not compiler and len(options) > 3:
            cold_generators = options[3]
            if cold_generators == "watch-v1":
                cold_generators = marshal.load(stream, allow_code=False)
            if type(cold_generators) is not tuple:
                raise ValueError("invalid generator observations")
    auto = bool(options) and options[0] == "auto"
    layout_inputs = options[1] if len(options) > 1 else ()
    monitor = options[2] if len(options) > 2 else None
    if monitor is not None and type(monitor) is not bool:
        raise ValueError("invalid monitoring policy")
    return source_stamp, paths, job, auto, layout_inputs, monitor, cold_generators


def compile_module(task, name):
    from _recompyler_run import file_stamp

    _, paths, job, auto, *_ = _read(task, compiler=True)
    source, stamp, functions, bindings = job[name]
    if file_stamp(source) != stamp:
        return False
    if auto:
        _select_dependencies(job, only=name)
    sys.path[:] = [_ROOT, *paths]
    directory = os.path.dirname(task)
    # Each generation lives below <cache>/run/<script>/<generation>.
    runs = os.path.dirname(os.path.dirname(directory))
    shared = os.path.dirname(runs) if os.path.basename(runs) == "run" else None
    return _compile_snapshot(name, functions, bindings, directory=directory, shared=shared)


def _has_training_input(functions):
    """Screen whole modules only. Cold callees can still be inlined by a hot caller."""
    from recompyler.ir._adaptive import (
        has_adaptive_evidence, has_training_entry, has_type_evidence, snapshot_feedback,
    )

    for _, observations in functions.values():
        for item in observations:
            code, locations, adaptive = item[:3]
            if has_training_entry(code, locations):
                hints = item[4] if len(item) > 4 else ()
                if not hints:
                    if has_adaptive_evidence(code, adaptive):
                        return True
                elif has_type_evidence(snapshot_feedback(code, adaptive, hints).values()):
                    return True
    return False


def _compile_snapshot(name, functions, bindings, *, directory=None, shared=None, sink=None):
    from recompyler.ir._adaptive import snapshot_feedback

    # Live delivery bypasses the process scheduler. The disk worker was
    # already admitted using this same snapshot before the child started.
    if sink is not None and not _has_training_input(functions):
        return False
    from types import CellType, FunctionType, ModuleType
    from recompyler.ir.typed_cache import TrainingRun

    training = TrainingRun()
    module = ModuleType(name)
    namespace = vars(module)
    entries, feedback, method_hints, call_hints = {}, {}, [], []
    for key, (code, observations) in functions.items():
        cells = tuple(CellType() for _ in code.co_freevars)
        function = entries[key] = FunctionType(code, namespace, closure=cells or None)
        namespace[f"__recompyler_{key}"] = function
        for item in observations:
            if len(item) >= 6:
                child, locations, adaptive, hints, synth, chints = item[:6]
            elif len(item) == 5:
                child, locations, adaptive, hints, synth = item
                chints = ()
            elif len(item) == 4:
                child, locations, adaptive, hints = item
                synth = ()
                chints = ()
            else:
                child, locations, adaptive = item
                hints = ()
                synth = ()
                chints = ()
            if locations:
                training._counts[id(child)] = lambda value=child: value, dict.fromkeys(locations, training._HOT)
            feedback[id(child)] = snapshot_feedback(child, adaptive, synth)
            if len(item) > 7:
                # Bytecode offsets are nonnegative. Include local width in
                # the same specialization profile used by the object cache.
                mask = item[7]
                if type(mask) is int and 0 < mask < 1 << 64:
                    feedback[id(child)].update((~i, 'WIDE_INT') for i in range(child.co_nlocals)
                                               if mask & (1 << i))
            for off, fid in hints:
                method_hints.append((id(child), off, fid))
            for off, ckind, cval in chints:
                call_hints.append((id(child), off, ckind, cval))
    for child_id, off, fid in method_hints:
        if isinstance(fid, tuple) and len(fid) == 3 and fid[0] == "cmethod":
            tp = getattr(__import__("builtins"), fid[1], None)
            target = getattr(tp, fid[2], None) if tp is not None else None
        else:
            target = entries.get(fid)
        if target is not None:
            feedback[("method", child_id, off)] = target
    for child_id, off, ckind, cval in call_hints:
        if ckind == 1:
            target = entries.get(cval)
            if target is not None:
                feedback[("call", child_id, off)] = target
        elif ckind == 2:
            mod_name, attr_name = cval
            feedback[("call", child_id, off)] = getattr(__import__(mod_name), attr_name)
    for key, (reference, value) in bindings.items():
        if key in namespace:
            continue
        if reference is True:
            namespace[key] = entries[value]
        elif reference == 2:
            mod_name, attr_name = value
            namespace[key] = getattr(__import__(mod_name), attr_name)
        elif reference == 3:
            cls = type(key, (), {mname: entries[fid] for mname, fid in value.items() if fid in entries})
            cls.__module__ = name
            namespace[key] = cls
        elif reference == 4:
            namespace[key] = __import__(value)
        elif reference == 5:
            methods_map, slots = value
            ns = {mname: entries[fid] for mname, fid in methods_map.items() if fid in entries}
            ns["__slots__"] = slots
            cls = type(key, (), ns)
            cls.__module__ = name
            namespace[key] = cls
        else:
            namespace[key] = value
    previous = sys.modules.get(name)
    sys.modules[name] = module
    try:
        result = training.publish([name], directory, modules={name: module}, feedback=feedback,
                                  shared=shared, sink=sink)
    finally:
        if previous is None:
            del sys.modules[name]
        else:
            sys.modules[name] = previous
    return bool(result["published"])


def publish(task, source_stamp, job, layout_inputs=(), monitor=None, cold_generators=()):
    from _sha2 import sha256
    from time import monotonic, time_ns

    from _recompyler_run import _generator_key, _manifest_record, file_stamp

    directory = os.path.dirname(task)
    parent, generation = os.path.split(directory)
    names, inputs, retry_at = [], dict(layout_inputs), 0
    # Prioritize __main__ and modules with the most hot observations; bound total
    # background build wall time so large libraries publish promptly instead of
    # building dozens of cold submodules for minutes.
    ranked = []
    for name, (source, stamp, functions, _) in job.items():
        count = sum(bool(item[1]) for _, obs in functions.values() for item in obs)
        if count:
            try:
                if not _has_training_input(functions):
                    inputs[source] = stamp
                    continue
            except Exception:
                # Leave undecodable input to the isolated compiler and its
                # existing retry policy. Other modules can still publish.
                pass
            ranked.append((name, source, stamp, count))
        else:
            # An empty pack still needs invalidation when a dependency changes.
            inputs[source] = stamp
    ranked.sort(key=lambda row: (row[0] == "__main__", row[3]), reverse=True)
    if ranked:
        from subprocess import DEVNULL, TimeoutExpired, run

    deadline = monotonic() + 20.0
    for name, source, stamp, _ in ranked[:_MODULE_LIMIT]:
        if file_stamp(source) != stamp:
            return
        inputs[source] = stamp
        remaining = deadline - monotonic()
        if remaining <= 1.0:
            break
        # A pathological compiler input must not prevent other observed modules
        # from publishing. The timeout and any cleanup happen off the app's path.
        try:
            result = run([sys.executable, "-I", "-S", __file__, task, name],
                         timeout=min(12.0, remaining),
                         stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL)
        except TimeoutExpired:
            retry_at = time_ns() + 86_400_000_000_000
            continue
        if result.returncode not in (0, 2):
            retry_at = time_ns() + 3_600_000_000_000
        if result.returncode == 0:
            names.append(name)
            pack = sha256(name.encode("utf-8")).hexdigest() + ".typed-module"
            inputs[pack] = file_stamp(os.path.join(directory, pack))
    # An empty direct pack depends on its layouts. Losing them would leave
    # permanent passthrough. Trained packs and live monitoring have their
    # own entry points and must tolerate a missing optional hint.
    if "layouts" in inputs and (names or monitor or (
            monitor is None and os.path.isfile(os.path.join(parent, "use-tier0")))):
        del inputs["layouts"]
    manifest = os.path.join(directory, "manifest")
    pending = ()
    try:
        if "__main__" in job or cold_generators:
            from recompyler._instruction_stream import pending_generators
            pending = pending_generators(job, _generator_key, cold_generators)
    except Exception:
        # Optional discovery must not prevent publication of valid entries.
        pass
    record = _manifest_record(source_stamp, generation, tuple(names), tuple(inputs.items()),
                              retry_at, pending, monitor)
    data = marshal.dumps(record, allow_code=False)
    with open(manifest, "wb") as stream:
        stream.write(data)
    # Check the closed file before replacing the previous generation. This
    # also puts the first read of a newly written manifest on the worker.
    with open(manifest, "rb") as stream:
        if stream.read(len(data) + 1) != data:
            return
    try:
        if any(file_stamp(os.path.join(directory, path)) != stamp for path, stamp in inputs.items()):
            return
    except FileNotFoundError:
        # A staged dependency disappeared while this generation was built.
        return
    for attempt in range(5):
        try:
            os.replace(manifest, os.path.join(parent, "ready"))
            break
        except OSError as error:
            if error.winerror not in (5, 32) or attempt == 4:
                raise
            from time import sleep

            sleep(.01)
    _prune(parent, generation)


def _publish_once(task):
    from _recompyler_run import _build_lease, _ready

    parent = os.path.dirname(os.path.dirname(task))
    lease = _build_lease(parent, create=True)
    if not lease:
        return
    with lease:
        source_stamp, paths, job, auto, layout_inputs, monitor, cold_generators = _read(task)
        # Another worker might have completed between staging and startup.
        if _ready(parent, source_stamp) is not None:
            return
        if auto:
            _select_dependencies(job)
        sys.path[:] = [_ROOT, *paths]
        publish(task, source_stamp, job, layout_inputs, monitor, cold_generators)


def _prune(parent, generation):
    from shutil import rmtree
    from stat import FILE_ATTRIBUTE_REPARSE_POINT
    from time import time

    # Keep recent generations for readers that still hold an older manifest.
    # Older readers can interpret an import if its pack has been pruned.
    cutoff = time() - 86400
    with os.scandir(parent) as entries:
        for entry in entries:
            try:
                if entry.name == generation or not entry.name.isdecimal():
                    continue
                info = entry.stat(follow_symlinks=False)
                if (entry.is_dir(follow_symlinks=False)
                        and not info.st_file_attributes & FILE_ATTRIBUTE_REPARSE_POINT
                        and info.st_mtime < cutoff):
                    rmtree(entry.path, ignore_errors=True)
            except OSError:
                pass


def _wait_for_feedback(task):
    if os.path.isfile(task):
        return True
    import _winapi

    generation = os.path.basename(os.path.dirname(task))
    parent = int(generation[-10:])
    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, parent)
    except OSError:
        return os.path.isfile(task)
    try:
        while not os.path.isfile(task):
            if _winapi.WaitForSingleObject(handle, 50) != _winapi.WAIT_TIMEOUT:
                return os.path.isfile(task)
        return True
    finally:
        _winapi.CloseHandle(handle)


if __name__ == "__main__":
    task = sys.argv[1]
    if len(sys.argv) == 3:
        sys.exit(0 if compile_module(task, sys.argv[2]) else 2)
    if _wait_for_feedback(task):
        try:
            _publish_once(task)
        finally:
            try:
                os.unlink(task)
            except OSError:
                pass
