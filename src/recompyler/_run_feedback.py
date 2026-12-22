"""Snapshot, validate and stage training observations without installing monitors."""
import marshal
import os
import sys
from time import time_ns

from recompyler import _sources as _code_sources
from _recompyler_run import (
    CodeType, FunctionType, _ROOT, _TRAINING_LIMIT, _build_in_progress,
    _generator_key, _read_manifest, _ready, file_stamp,
)

ModuleType = type(sys)
BuiltinFunctionType = type(len)
MemberDescriptorType = type(CodeType.co_argcount)
_WORKER = os.path.join(_ROOT, "recompyler", "_run_cache_worker.py")
_STDLIB_DIR = os.path.normcase(os.path.dirname(os.path.abspath(os.__file__))) + os.sep
_STDLIB_SITE_DIR = os.path.join(_STDLIB_DIR, "site-packages") + os.sep
_INTERNAL_MOD_PREFIXES = frozenset((
    "recompyler", "_recompyler", "importlib", "_frozen_importlib",
    "encodings", "pkgutil", "zipimport", "numpy", "llvmlite", "numba",
    "ctypes", "typing", "inspect", "warnings", "logging", "json", "re",
    "_distutils_hack", "setuptools", "pkg_resources", "packaging", "pip",
    "wheel", "importlib_metadata", "zipp", "site", "sysconfig", "six",
    "pytest", "_pytest", "pluggy",
))
_INTERNAL_SITE_SEGMENTS = tuple(
    os.sep + p + os.sep for p in (
        "recompyler", "numpy", "llvmlite", "numba", "setuptools",
        "pkg_resources", "_distutils_hack", "packaging", "pip",
        "wheel", "importlib_metadata", "zipp", "pytest", "_pytest", "pluggy",
    )
)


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


def _is_internal_module(name):
    return type(name) is not str or name.partition(".")[0] in _INTERNAL_MOD_PREFIXES


# Larger control-flow graphs can dominate background compilation on code that
# ran briefly during import. Leave these to CPython's adaptive interpreter.
_MAX_CODE = 2304


def _functions(namespace):
    for value in tuple(namespace.values()):
        if issubclass(type(value), type):
            yield from type.__dict__["__dict__"].__get__(value).values()
        else:
            yield value


def _snapshot(counts, limit, script, synth_feedback=None, call_targets=None, loop_starts=None,
              *, _sources=_code_sources, modules=None, wide_locals=None, cold_generators=None):
    if _sources is None:
        _sources = _code_sources

    hot, cold = {}, {}
    for weak, entries in counts.values():
        code = weak()
        if code is None or len(code.co_code) > _MAX_CODE:
            continue
        sites = tuple(entry for entry, count in entries.items() if count >= limit)
        if sites:
            hot[id(code)] = code, sites
        elif (cold_generators is not None and entries and code.co_flags & 0x20
              and code.co_filename == script):
            # Even an empty input can enter the generator once. Never use
            # a cold observation to synthesize a training location.
            cold[id(code)] = code
    if not hot and not cold:
        return {}

    # Descriptor hints are only needed when publishing a training snapshot.
    descriptor_type = type(str.lower)
    builtin_methods = {
        id(descr): (tp.__name__, aname)
        for tp in (str, bytes, int, float)
        for aname, descr in tp.__dict__.items()
        if type(descr) is descriptor_type and aname not in ("format", "format_map", "translate")
    }
    filenames = {code.co_filename for code, _ in hot.values()}
    result = {}
    for name, module in tuple((sys.modules if modules is None else modules).items()):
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
        for value in _functions(namespace):
            if type(value) is staticmethod or type(value) is classmethod:
                value = value.__func__
            candidates = (value.fget, value.fset, value.fdel) if type(value) is property else (value,)
            for function in candidates:
                if (type(function) is not FunctionType or function.__globals__ is not namespace
                        or type(function.__module__) is not str or function.__module__ != name):
                    continue
                if cold and name == "__main__":
                    # Use exactly the roots available to a later snapshot.
                    # In particular a module-level expression cannot train.
                    active = False
                    for child in _sources(function.__code__):
                        cid = id(child)
                        if cid in cold:
                            cold_generators.append(cold.pop(cid))
                        if cid in hot:
                            active = True
                else:
                    active = any(id(code) in hot for code in _sources(function.__code__))
                if active:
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
                if locs:
                    # CPython 3.14 x64 stores _PyLoadMethodCache.descr in
                    # bytes 12..19 of LOAD_ATTR. Read the existing snapshot,
                    # matching only known identities, never dereferencing it.
                    raw = child.co_code
                    for off in range(0, len(adaptive) - 19, 2):
                        op = adaptive[off]
                        if raw[off] == 80 and op in (181, 182, 183):  # LAZY_DICT / NO_DICT / WITH_VALUES
                            ptr = int.from_bytes(adaptive[off + 12:off + 20], "little")
                            owner = method_owners.get(ptr)
                            if owner is not None:
                                cls_name, attr_name, mfn = owner
                                hints.append((off, ptr))
                                class_methods.setdefault(cls_name, {})[attr_name] = ptr
                                pending.append(mfn)
                            else:
                                cm = builtin_methods.get(ptr)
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
                                elif (type(cobj) is BuiltinFunctionType
                                      and getattr(cobj, "__module__", None) in ("math", "builtins")
                                      and (getattr(cobj, "__self__", None) is None
                                           or type(getattr(cobj, "__self__", None)) is ModuleType)):
                                    chints.append((coff, 2, (cobj.__module__, cobj.__name__)))
                    short_loop = loop_starts is not None and loop_starts.get(id(child), 0) * 2 > limit
                    record = (child, locs, adaptive, tuple(hints), sfb, tuple(chints), short_loop)
                    mask = wide_locals.get(id(child)) if wide_locals and locs else None
                    observed.append((*record, mask) if mask else record)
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
                    elif (type(value) is BuiltinFunctionType
                          and getattr(value, "__module__", None) in ("math", "builtins")
                          and (getattr(value, "__self__", None) is None
                               or type(getattr(value, "__self__", None)) is ModuleType)):
                        bindings[global_name] = 2, (value.__module__, value.__name__)
                    elif type(value) is ModuleType and getattr(value, "__name__", None) == "math":
                        bindings[global_name] = 4, "math"
                    elif (type(value) is type and getattr(value, "__module__", None) == name
                          and getattr(value, "__dictoffset__", 1) == 0
                          and getattr(value, "__weakrefoffset__", 1) == 0
                          and "__new__" not in value.__dict__
                          and type(value.__dict__.get("__init__")) is FunctionType
                          and len(value.__dict__["__init__"].__code__.co_code) <= _MAX_CODE):
                        init_fn = value.__dict__["__init__"]
                        pending.append(init_fn)
                        slots = tuple(k for k, v in value.__dict__.items()
                                      if type(v) is MemberDescriptorType)
                        bindings[global_name] = 5, ({"__init__": id(init_fn)}, slots)
                    else:
                        # Preserve shadowing without persisting application data.
                        bindings[global_name] = False, None
        for cls_name, methods_map in class_methods.items():
            cls_obj = namespace.get(cls_name)
            if (isinstance(cls_obj, type) and getattr(cls_obj, "__dictoffset__", 1) == 0
                    and getattr(cls_obj, "__weakrefoffset__", 1) == 0):
                slots = tuple(k for k, v in cls_obj.__dict__.items()
                              if type(v) is MemberDescriptorType)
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


def _write_feedback(stream, record, cold_generators):
    """Keep advisory code outside the record consumed by every compiler."""
    if not cold_generators:
        marshal.dump(record, stream)
    elif sys.implementation.name == "cpython" and sys.version_info[:2] == (3, 14):
        # The scheduler only needs the identity, flags and loop boundaries.
        # Do not load the instruction decoder through the app's exit hooks.
        advisory = tuple((_generator_key(code), code.co_flags, code.co_code)
                         for code in cold_generators)
        marshal.dump(record + ("watch-v1",), stream)
        marshal.dump(advisory, stream, allow_code=False)
    else:
        # The portable disassembler still needs the original code objects.
        marshal.dump(record + (tuple(cold_generators),), stream)


def _write_layouts(staging, layouts, inputs):
    """Stamp the closed artifact before handing the generation to either publisher."""
    path = os.path.join(staging, "layouts")
    with open(path, "xb") as stream:
        if type(layouts) is bytes:
            stream.write(layouts)
        else:
            marshal.dump(tuple(layouts), stream)
    return (("layouts", file_stamp(path)), *inputs)


def _stage_feedback(adapter, directory, generation, source_stamp, paths, job, policy,
                    layouts, layout_inputs, monitor_tier0, cold_generators):
    if _build_in_progress(directory) or _ready(directory, source_stamp) is not None:
        return
    staging = os.path.join(directory, generation)
    task = os.path.join(staging, "feedback")
    pending = task + ".tmp"
    os.makedirs(staging)
    if layouts:
        layout_inputs = _write_layouts(staging, layouts, layout_inputs)
    # Only the winning publisher may select the warm route.
    with open(pending, "wb") as stream:
        record = source_stamp, paths, job, policy, layout_inputs, monitor_tier0
        _write_feedback(stream, record, cold_generators)
    os.replace(pending, task)
    if not adapter.spawn_run_compiler(_WORKER, task):
        os.unlink(task)


def _promote_generators(adapter, script, pack, manifest, paths, policy, main, counts):
    """Reuse a completed watch profile only while its empty generation still owns the cache."""
    directory = os.path.dirname(pack)
    stamp, _, names, inputs, retry, keys, route = manifest
    if (names or retry or route not in ("layouts", "passthrough") or len(counts) != len(keys)
            or main is not sys.modules.get("__main__") or file_stamp(script) != stamp
            or _read_manifest(directory) != manifest or _build_in_progress(directory)):
        return
    layouts = ()
    if route == "layouts":
        path = os.path.join(pack, "layouts")
        saved = inputs[0][1]
        if file_stamp(path) != saved:
            return
        with open(path, "rb") as stream:
            layouts = stream.read(saved[1] + 1)
        if not layouts or len(layouts) != saved[1] or file_stamp(path) != saved:
            return
        inputs = inputs[1:]
    if any(not os.path.isabs(path) or file_stamp(path) != saved for path, saved in inputs):
        return
    hot, pending = set(), []
    for cid, (weak, locations) in counts.items():
        code = weak()
        if code is None:
            return
        if any(n >= _TRAINING_LIMIT for n in locations.values()):
            hot.add(cid)
        else:
            pending.append(code)
    job = _snapshot(counts, _TRAINING_LIMIT, script, modules={"__main__": main})
    if not hot or "__main__" not in job or job["__main__"][1] != stamp:
        return
    # A rebound or deleted root must not silently lose a hot site.
    functions = job["__main__"][2]
    if hot != {id(item[0]) for _, obs in functions.values() for item in obs if item[1]}:
        return
    generation = f"{time_ns()}{os.getpid():010}"
    _stage_feedback(adapter, directory, generation, stamp, paths, job, policy,
                    layouts, inputs, False, pending)
