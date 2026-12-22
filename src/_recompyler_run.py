
"""Foreground side of the fork's automatic script cache."""
import marshal
import os
import sys
from _sha2 import sha256
from time import time_ns

# Keep the warm launcher independent of the Python-level types module.
ModuleType = type(sys)
FunctionType = type(lambda: None)
BuiltinFunctionType = type(len)
MethodType = type((lambda: None).__get__(0))
CodeType = type((lambda: None).__code__)
MemberDescriptorType = type(CodeType.co_argcount)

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


def _starts_import(code, offset):
    raw = code.co_code
    # A module docstring is a constant assignment before the import
    # prologue. Match only this pair so other first statements still run
    # under monitoring. Both the entry and first LINE callback see it.
    if offset == 2 and code.co_names[:1] == ("__doc__",) and raw[2:6] == b"\x52\x00\x74\x00":
        offset = 6
    # CPython 3.14 emits LOAD_SMALL_INT level, LOAD_CONST fromlist, IMPORT_NAME.
    return raw[offset:offset + 6:2] == b"\x5e\x52\x49"


_SLICE_CONSUMERS = frozenset(("sum", "min", "max", "len", "any", "all", "tuple", "list", "zip", "append"))


def _slice_candidate(code, ops):
    # BINARY_SLICE and BUILD_SLICE in CPython 3.14.
    return ((not _SLICE_CONSUMERS.isdisjoint(code.co_names) or ops.count(70) > 1)
            and (1 in ops or 49 in ops or any(type(x) is slice for x in code.co_consts)))


def _indexed_candidate(code):
    # CPython 3.14 STORE_SLICE / STORE_SUBSCR inside a FOR_ITER loop.
    ops = code.co_code[::2]
    if 70 in ops and (37 in ops or (38 in ops and "range" in code.co_names) or _slice_candidate(code, ops)):
        return True
    # Inlined list comprehensions have cleanup handlers instead of a closure.
    return bool((code.co_cellvars or code.co_freevars or code.co_exceptiontable) and
                ("tuple" in code.co_names or "sum" in code.co_names
                 or ("len" in code.co_names and "set" in code.co_names)))


def _indexed_region(adapter, fn):
    code = fn.__code__
    if not _indexed_candidate(code):
        return None
    if (("sum" in code.co_names or "set" in code.co_names or code.co_exceptiontable
         or _slice_candidate(code, code.co_code[::2]))
            and hasattr(adapter, "install_indexed_reduction")):
        handle = adapter.install_indexed_reduction(fn)
        if handle is not None:
            return handle
    if hasattr(adapter, "install_indexed_gather"):
        return adapter.install_indexed_gather(fn)


def _indexed_producers(fn):
    # An installed consumer cannot monitor CALL without blocking native
    # entry. Inspect direct module-local generator bindings once instead.
    namespace = fn.__globals__
    if type(namespace) is not dict or any(type(name) is not str for name in namespace):
        return
    for name in fn.__code__.co_names[:32]:
        producer = namespace.get(name)
        if type(producer) is not FunctionType or producer is fn:
            continue
        code = producer.__code__
        if (code.co_flags & _GENERATOR and code.co_filename == fn.__code__.co_filename
                and _indexed_candidate(code)):
            yield producer


def _may_have_stencil_loop(code):
    ops = code.co_code[::2]
    if (code.co_flags & 0x2AC or code.co_kwonlyargcount or code.co_freevars
            or code.co_argcount > 16 or code.co_exceptiontable):
        # The range backend starts on a backedge with bound locals. Its
        # prologue and epilogue stay in Python, so the whole-call ABI and
        # exception table cannot rule it out. 3.14 FOR_ITER and BINARY_OP.
        reduction = (70 in ops and 44 in ops and "range" in code.co_names
                     and not code.co_flags & 0x2a0)
        return reduction or 78 in ops or _indexed_candidate(code)
    if any(op in ops for op in _LOOP_OPCODES):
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


def _snapshot(counts, limit, script, synth_feedback=None, call_targets=None, loop_starts=None):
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
        for value in _functions(namespace):
            if type(value) is staticmethod or type(value) is classmethod:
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
                    observed.append((child, locs, adaptive, tuple(hints), sfb, tuple(chints), short_loop))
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


def _publish_tier0_only(directory, source_stamp, generation):
    """No LLVM inputs or generation files. Publish just the empty manifest."""
    os.makedirs(directory, exist_ok=True)
    lease = _build_lease(directory, create=True)
    if not lease:
        return
    with lease:
        if _ready(directory, source_stamp) is not None:
            return
        open(os.path.join(directory, "use-tier0"), "wb").close()
        tmp = os.path.join(directory, f"ready.{generation}.tmp")
        with open(tmp, "xb") as stream:
            marshal.dump((source_stamp, generation, (), (), 0), stream)
        try:
            os.replace(tmp, os.path.join(directory, "ready"))
        except OSError:
            os.unlink(tmp)


def _find_function(code, cache, frame):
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


def _dependency_policy():
    return "full" if os.environ.get("RECOMPYLER_DEPENDENCIES") == "full" else "auto"


def _run_directory(adapter, script, cache_dir, policy=None):
    build = adapter.run_cache_build()
    if build is None:  # Keep the implicit cache invisible to audit hooks.
        return None
    image = adapter.python_image()
    if image is None:
        return None
    cache = cache_dir or os.environ.get("RECOMPYLER_LIBRARY_CACHE") or os.path.join(
        os.environ.get("RECOMPYLER_CACHE") or os.environ["LOCALAPPDATA"], "recompyler", "typed-run",
    )
    # Identical compiler sources in a checkout and a portable install can
    # produce packs whose bindings refer to different runtime locations.
    identity = marshal.dumps((os.path.normcase(script), image[0], adapter.COMPILER_DIGEST, build,
                              policy or _dependency_policy(), os.path.normcase(_ROOT),
                              os.environ.get("PYTHONPATH")))
    return os.path.abspath(os.path.join(cache, "run", sha256(identity).hexdigest()))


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
    if len(raw) >= 65 * 32:
        return ()
    digests = raw.split(",")
    if any(len(s) != 64 or not all(c in "0123456789abcdef" for c in s)
           for s in digests):
        return ()
    return frozenset(digests)


def _defer_dependency(code, entry, script, jit_mode, policy):
    """Screen installed code before paying the synchronous LLVM setup cost."""
    if jit_mode != "auto" or policy != "auto" or code.co_filename == script:
        return False
    parts = os.path.normcase(code.co_filename).split(os.sep)
    if "site-packages" not in parts and "dist-packages" not in parts:
        return False
    from recompyler._run_cache_worker import _dependency_candidate
    return not _dependency_candidate((code, (entry,), code._co_code_adaptive))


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


def _portable_stencil(spec):
    # No borrowed objects, class layouts, Python helpers or process pointers.
    # Range and len retain the adapter's normal per-entry guards.
    extra = spec[5]
    allowed_guards = 1 | 8  # ST_GUARD_RANGE | ST_GUARD_LEN
    return (len(extra) == 8 and not spec[3] & ~allowed_guards and extra[4][1] == 1
            and not any(extra[i] for i in (0, 1, 2, 5, 6)))


def _record_bindings(adapter, fn, names, methods):
    """Resolve a recipe using this interpreter's objects and type versions."""
    namespace = fn.__globals__
    if type(namespace) is not dict:
        return None
    globals_now = tuple((name, namespace.get(name)) for name in names)
    guards = []
    identity = []
    versions = {}

    def helper(obj):
        if (type(obj) is not FunctionType or obj.__globals__ is not namespace
                or obj.__builtins__ is not fn.__builtins__ or obj.__closure__ is not None):
            return False
        defaults = obj.__defaults__
        if defaults is not None and (type(defaults) is not tuple or any(
                type(v) is not int and type(v) is not float and type(v) is not bool for v in defaults)):
            return False
        identity.append((obj.__code__, defaults))
        return True

    for name, obj in globals_now:
        if type(obj) is type:
            version = adapter.stencil_type_version(obj)
            # The constructor code fingerprint covers the assignments. Check
            # the class-level assumptions of _inspect_vobj_class_stencil too.
            attrs = obj.__dict__
            if (not version or obj.__base__ is not object or len(obj.__bases__) != 1
                    or obj in versions or any(attr in attrs for attr in (
                        "__slots__", "__new__", "__getattribute__", "__getattr__",
                        "__setattr__", "__del__", "__abstractmethods__"))):
                return None
            versions[obj] = version
            identity.append("record")
        elif type(obj) is BuiltinFunctionType:
            # Direct math imports only. A rebound math.sqrt could itself
            # be a different builtin, so checking the global is insufficient.
            mod = sys.modules.get("math")
            if (type(mod) is not ModuleType or obj.__self__ is not mod
                    or obj.__name__ != name or vars(mod).get(name) is not obj):
                return None
            identity.append(("math", name))
        elif not helper(obj):
            return None

    for index, name in methods:
        cls = globals_now[index][1]
        if type(cls) is not type:
            return None
        method = cls.__dict__.get(name)
        if not helper(method):
            return None
        if name == "__init__":
            code = method.__code__
            # Eligible constructors use co_names only for field stores.
            if any(field in cls.__dict__ for field in code.co_names):
                return None
            guards.append((cls, name, method, versions.pop(cls), code))
        else:
            guards.append((cls, name, method))
    if versions:
        return None
    return globals_now, tuple(guards), sha256(marshal.dumps(identity, 2)).digest()


def _record_recipe(adapter, fn, spec):
    args, _, _, flags, _, extra = spec
    if len(extra) == 12 and extra[11] is not None:
        # A guarded buffer plan can carry the current code object. Persist
        # only its numerical schedule and rebind after verifying the recipe.
        from recompyler._stencil_compile import ST_GUARD_DISJOINT, ST_GUARD_RANGE, ST_GUARD_LEN, ST_GUARD_ABS
        required = ST_GUARD_RANGE | ST_GUARD_LEN | ST_GUARD_DISJOINT
        if ((flags & ~ST_GUARD_ABS) != required or extra[4][1] != 1
                or any(extra[i] for i in (0, 1, 2, 3, 5, 6, 7, 8, 9))
                or extra[10] is None or extra[10][0] is not fn.__code__ or extra[10][1] is not None):
            return None
        return "buffer-plan", extra[11]
    if flags & getattr(adapter, "STENCIL_PRIVATE_LISTS", 0):
        # Persist fingerprints only. Live code references are reconstructed
        # after verifying the helper definitions in the new interpreter.
        names = tuple(name for name, _ in extra[0])
        bindings = _record_bindings(adapter, fn, names, ())
        if bindings is None or fn.__code__ is not extra[10][0]:
            return None
        current, _, digest = bindings
        for (_, obj), (_, original), code in zip(current, extra[0], extra[10][1:], strict=True):
            if obj is not original or obj.__code__ is not code:
                return None
        return names, (), digest, ()
    allowed = 1 | 8 | getattr(adapter, "STENCIL_RESUME_PAIR", 0)  # range, len, pair continuation
    if (len(extra) not in (8, 10) or flags & ~allowed or extra[4][1] != 1
            or not extra[6] or any(extra[i] for i in (1, 2, 5, 7))
            or any(kind not in (0, 1) for _, kind, _ in args)  # scalar i64 or f64
            or (len(extra) == 10 and extra[8])):
        return None
    # Snapshot dependencies at installation. User code may replace a
    # method or its defaults before the exit hook publishes this recipe.
    names = tuple(name for name, _ in extra[0])
    classes = {obj: i for i, (_, obj) in enumerate(extra[0]) if type(obj) is type}
    if not classes or any(type(g[0]) is not type or g[0] not in classes for g in extra[6]):
        return None
    methods = tuple((classes[g[0]], g[1]) for g in extra[6])
    bindings = _record_bindings(adapter, fn, names, methods)
    if bindings is None:
        return None
    globals_now, guards, digest = bindings
    if (any(a[1] is not b[1] for a, b in zip(globals_now, extra[0]))
            or any(a[2] is not b[2] or a[3:] != b[3:] for a, b in zip(guards, extra[6]))):
        return None
    return names, methods, digest, extra[8:]


def _publish_stencil(adapter, directory, code, spec, record):
    path = _recipe_path(directory, code)
    key = _recipe_key(adapter, directory, code)
    extra = spec[5]
    # Feedback is local to an installation. Only store relocatable operands.
    payload = marshal.dumps((*spec[:5], extra[3], extra[7], record))
    _publish_recipe(adapter, path, key, payload)


def _publish_recipe(adapter, path, key, payload):
    """Seal and atomically publish either kind of relocatable stencil."""
    blob = adapter.stencil_recipe(sha256(payload).digest() + payload, key, True)
    if blob is None:
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{time_ns()}"
    stream = open(tmp, "xb")
    try:
        with stream:
            stream.write(blob)
        os.replace(tmp, path)
    except OSError:
        os.unlink(tmp)
        return False
    return True


def _load_stencil(adapter, directory, fn):
    try:
        code = fn.__code__
        with open(_recipe_path(directory, code), "rb") as stream:
            blob = stream.read(1024 * 1024 + 1)
        key = _recipe_key(adapter, directory, code)
        payload = adapter.stencil_recipe(blob, key, False)
        if payload is None or sha256(payload[32:]).digest() != payload[:32]:
            return None
        args, slots, rows, flags, pc, arrays, exits, record = marshal.loads(payload[32:], allow_code=False)
        globals_now = guards = tail = ()
        if record is not None and record[0] == "buffer-plan":
            if (os.environ.get("RECOMPYLER_STENCIL_SIMD") == "0"
                    or getattr(adapter, "STENCIL_SIMD_PLAN", None) != 2):
                return None
            tail = ((), 0, (code, None), record[1])
        elif record is not None:
            names, methods, digest, tail = record
            private_lists = flags & getattr(adapter, "STENCIL_PRIVATE_LISTS", 0)
            if private_lists:
                helpers = tuple(fn.__globals__.get(name) for name in names)
                if any(type(h) is not FunctionType for h in helpers):
                    return None
                codes = (code, *(h.__code__ for h in helpers))
            bindings = _record_bindings(adapter, fn, names, methods)
            if bindings is None or bindings[2] != digest:
                return None
            globals_now, guards, _ = bindings
            if private_lists:
                if any(obj is not helper for (_, obj), helper in zip(globals_now, helpers)):
                    return None
                tail = ((), 0, codes)
        if fn.__code__ is not code:
            return None
        extra = (globals_now, (), 0, arrays, bytearray(8), (), guards, exits, *tail)
        return adapter.install_stencil(fn, args, slots, rows, flags, pc, extra)
    except Exception:
        # Cache availability never changes the result of the Python call.
        return None


def _restore_layouts(adapter, pack, script, *, use_recipes=True):
    """Restore portable stencils or recompile using this process's classes."""
    try:
        with open(os.path.join(pack, "layouts"), "rb") as stream:
            sites = marshal.load(stream, allow_code=False)
            callers = {caller for caller, target in sites}
            targets = {target for caller, target in sites}
    except _MISS:
        return
    monitor = sys.monitoring
    tool = next((i for i in (4, 3) if monitor.get_tool(i) is None), None)
    if not targets or tool is None:
        return
    from atexit import register
    handles = []
    watched = []
    polymorphic = {}

    def start(code, offset):
        if id(code) in polymorphic:
            # A repeated wrapper may dispatch a different callback at the
            # same bytecode offset. Reset its local one-shot decisions.
            remaining, children = polymorphic[id(code)]
            if not remaining or targets.isdisjoint(children):
                monitor.set_local_events(tool, code, 0)
                return
            polymorphic[id(code)] = remaining - 1, children
            monitor.set_local_events(tool, code, monitor.events.PY_START)
            monitor.set_local_events(tool, code, monitor.events.PY_START | monitor.events.CALL)
            return
        if code.co_filename == script and code.co_name == "<module>":
            monitor.set_events(tool, 0)
            # Global CALL monitoring would also inhibit warm native entries
            # in unrelated code, including the input preparation loops.
            for caller in _sources(code):
                key = _layout_key(caller)
                if key in callers:
                    events = monitor.events.CALL
                    children = {target for site, target in sites if site == key}
                    if len(children) > 1:
                        # Bound probes even if this run takes only one branch.
                        polymorphic[id(caller)] = 64, children
                        events |= monitor.events.PY_START
                    monitor.set_local_events(tool, caller, events)
                    watched.append(caller)
        return monitor.DISABLE

    def restore(code, offset, fn, arg0):
        if type(fn) is not FunctionType:
            return monitor.DISABLE
        key = _layout_key(fn.__code__)
        if key not in targets:
            return monitor.DISABLE
        targets.remove(key)
        if not targets:
            for caller in watched:
                monitor.set_local_events(tool, caller, 0)
        try:
            handle = _load_stencil(adapter, os.path.dirname(pack), fn) if use_recipes else None
            if handle is not None:
                handles.append((handle, True))
                return
            handle = _indexed_region(adapter, fn)
            if handle is not None:
                handles.append((handle, False))
                for producer in _indexed_producers(fn):
                    child = _indexed_region(adapter, producer)
                    if child is not None:
                        handles.append((child, False))
                return
            from recompyler._stencil_compile import compile_stencil, install_numeric_variants
            spec = compile_stencil(fn, require_loop=True, arg0=None if arg0 is monitor.MISSING else arg0)
            if spec is not None:
                handle = install_numeric_variants(adapter, fn, spec)
                if handle is not None:
                    handles.append((handle, False))
        except Exception:
            pass

    def close():
        if monitor.get_tool(tool) == "recompyler layouts":
            monitor.clear_tool_id(tool)
            monitor.free_tool_id(tool)
        for handle, _ in handles:
            handle.close()

    monitor.use_tool_id(tool, "recompyler layouts")
    monitor.register_callback(tool, monitor.events.PY_START, start)
    monitor.register_callback(tool, monitor.events.CALL, restore)
    register(close)
    monitor.set_events(tool, monitor.events.PY_START)
    return handles


def arm(adapter, script, cache_dir, paths, *, jit="auto", stats=False, module=None):
    """Set up warm delivery, Tier-0 C kernels, auto Tier-1 JIT, and exit training."""
    if sys._jit.is_enabled():
        return
    show_entries = os.environ.get("RECOMPYLER_ENTRY_STATS") == "1"
    show_stats = bool(stats or show_entries or os.environ.get("RECOMPYLER_STATS") == "1")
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
        policy = _dependency_policy()
        # The same source can see different imports and globals under -m.
        identity = policy if module is None else (policy, module)
        directory = _run_directory(adapter, script, cache_dir, identity)
        if directory is None:
            return
        source_stamp = file_stamp(script)
    except (KeyError, OSError, ValueError):
        return

    array_hits = None
    if jit_mode != "off" and os.environ.get("RECOMPYLER_ARRAY_LOOPS") == "1":
        try:
            from recompyler._array_loops import arm_script
            array_hits = arm_script(script, show_stats)
        except Exception:
            pass
    use_recipes = (hasattr(adapter, "stencil_recipe")
                   and os.environ.get("RECOMPYLER_STENCIL_CACHE") != "0")
    ready = _ready(directory, source_stamp)
    tier0_only = False
    if ready is not None:
        names, pack = ready
        if names:
            excluded = ()
            if jit_mode == "auto":
                marker = _tune_marker(pack, sys.argv[1:])
                trial = os.environ.pop("_RECOMPYLER_TUNE_TRIAL", None)
                excluded = _tuned_exclusions(marker, trial)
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
            session = (adapter.open_warm_cache(names, pack, excluded) if excluded
                       else adapter.open_warm_cache(names, pack))
            if "__main__" in names:
                session.watch_main()
            restored = _restore_layouts(adapter, pack, script, use_recipes=use_recipes)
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
                        events = {1: "start", 2: "resume", 4: "backedge"}
                        for path, name, line, event, pc, calls, deopts, retired in session.entry_stats():
                            print(f"[recompyler] entry={name!a} source={path!a} line={line} "
                                  f"event={events[event]} pc={pc} attempts={calls} "
                                  f"deopts={deopts} retired={retired}", file=sys.stderr)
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
                    count = array_hits[0] if array_hits else 0
                    print(f"[recompyler] mode=warm-passthrough accelerated={count} wall={ms:.1f}ms", file=sys.stderr)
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
    loop_starts = {}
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
    pending_stencils = {}
    np_checked = set()
    tier0_handles = []
    object_bound = set()
    layout_stencils = {}
    vector_candidates = {}
    numeric_candidates = {}
    recipes = []
    recipe_hits = 0
    recipe_dir = use_recipes and os.path.isdir(os.path.join(directory, "stencils"))
    tier0_names = []
    stencil_names = []
    np_fused_names = []
    jit_names = []
    jit_deferred = []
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

    def _remember_layout(code, handle, caller_code, frame):
        caller = caller_code or (frame.f_back.f_code if frame and frame.f_back else None)
        if caller is not None and caller.co_filename == script and not caller.co_flags & 0x180:
            layout_stencils[id(code)] = handle, (_layout_key(caller), _layout_key(code))

    def _try_tier0_fn(fn, *, frame=None, caller_code=None, allow_retry=False, arg0=None,
                      loop_candidate=False):
        nonlocal compiling, compile_ns, has_training_candidates, recipe_hits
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
            try_stencil = handle is None and has_stencil and (loop_candidate or _may_have_stencil_loop(code))
            if try_stencil and _indexed_candidate(code):
                handle = _indexed_region(adapter, fn)
                if handle is not None:
                    stencil_names.append(f"{code.co_name}[indexed]")
                    has_training_candidates = True
                    object_bound.add(key)
                    _remember_layout(code, handle, caller_code, frame)
                    try_stencil = False
                    for producer in _indexed_producers(fn):
                        child_key = id(producer.__code__)
                        if child_key in jit_attempted:
                            continue
                        child = _indexed_region(adapter, producer)
                        if child is not None:
                            tier0_handles.append(child)
                            jit_attempted.add(child_key)
                            object_bound.add(child_key)
                            stencil_names.append(f"{producer.__code__.co_name}[indexed]")
            if try_stencil and recipe_dir and code.co_filename == script:
                handle = _load_stencil(adapter, directory, fn)
                if handle is not None:
                    object_bound.add(key)
                    # A changed caller can train a new warm pack around
                    # the same cached loop. Keep its restoration site.
                    _remember_layout(code, handle, caller_code, frame)
                    stencil_names.append(code.co_name)
                    recipe_hits += 1
                    try_stencil = False
                elif (not allow_retry and not code.co_argcount and not code.co_kwonlyargcount
                      and _has_cached_callee(directory, fn)):
                    # Let start() probe the known callee before paying for
                    # speculative wrapper analysis. Hot retries still run.
                    return False
            if try_stencil:
                from recompyler._stencil_compile import (_StencilPlan, install_numeric_variants,
                                                         ST_ARG_I64_ROWS, ST_HELPER_CHECK_SIZE, ST_CALL_HELPER,
                                                         ST_BR_ILT, ST_DEOPT, ST_SEQ_NEXT, ST_RANGE_NEXT,
                                                         ST_HELPER_CHECK_WINDOW,
                                                         ST_GUARD_DISJOINT)
                plan = _StencilPlan.for_attempt(code, pending_stencils, retry=allow_retry)
                check_closed = (type(arg0) is int and arg0 >= 65536 and "range" in code.co_names
                                and hasattr(adapter, "install_listcomp_loops"))
                sres, _ = plan.entry(fn, arg0, frame=frame, check_closed_form=check_closed)
                if sres is not None:
                    sspec, sfb, backedges, extra_fbs, obs_buf, seq_subscrs, synth_calls = sres
                    handle = install_numeric_variants(adapter, fn, sspec, plan)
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
                        if (vector or scratch_plan or private_lists
                                or any(type(source) is tuple or kind == ST_ARG_I64_ROWS
                                       for source, kind, _ in sspec[0])
                                or (sspec[5][3] and any(g[1] == "__init__" for g in sspec[5][6]))
                                or (len(sspec[-1]) == 10 and len(sspec[-1][8]) > 1)):
                            _remember_layout(code, handle, caller_code, frame)
                        if getattr(handle.owner, "alternate_hits", None) is not None:
                            numeric_candidates[key] = handle, key in layout_stencils
                            _remember_layout(code, handle, caller_code, frame)
                        if use_recipes and code.co_filename == script and len(recipes) < 16:
                            record = None
                            if vector or sspec[5][6] or private_lists:
                                try:
                                    record = _record_recipe(adapter, fn, sspec)
                                except Exception:
                                    # An optional recipe cannot invalidate an installed handle.
                                    pass
                            if record is not None:
                                _remember_layout(code, handle, caller_code, frame)
                                recipes.append((code, sspec, record))
                            elif (key in object_bound or key in layout_stencils) and _portable_stencil(sspec):
                                recipes.append((code, sspec, None))
                        if seq_subscrs:
                            tier0_obs.append((key, obs_buf, seq_subscrs))
                        if synth_calls:
                            call_targets.setdefault(key, {}).update(synth_calls)
            if try_stencil and handle is None and hasattr(adapter, "install_listcomp_loops"):
                lloops = plan.regions(fn)
                if lloops:
                    lc_handle = adapter.install_listcomp_loops(fn, lloops)
                    if lc_handle is not None:
                        tier0_handles.append(lc_handle)
                        jit_attempted.add(key)
                        object_bound.add(key)
                        kind = "region" if any(len(loop) >= 9 for loop in lloops) else "lc"
                        stencil_names.append(f"{code.co_name}[{kind}]")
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
            if try_stencil and handle is None and not allow_retry:
                plan.remember(pending_stencils)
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
        if key in tier0_live_retried or (not allow_retry and key in tier0_checked):
            return False
        # All fixed patterns require a loop too. Rule out structural
        # misses before looking through every class in the module.
        if not _may_have_stencil_loop(code):
            tier0_checked.add(key)
            tier0_live_retried.add(key)
            return False
        fn = _find_function(code, fn_cache, frame)
        if fn is None:
            tier0_checked.add(key)
            return False
        return _try_tier0_fn(fn, frame=frame, allow_retry=allow_retry, loop_candidate=True)

    def _try_fused_np(code, frame, *, min_size):
        nonlocal compiling, compile_ns
        if not has_fused_np or compiling or finished or "numpy" not in sys.modules:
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
        fn = _find_function(code, fn_cache, frame)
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
        return (plan is not None and plan.code_ref() is code and code.co_argcount
                and ((plan.usage and code.co_varnames[0] in plan.usage[5])
                     or (plan.decoded and len(plan.decoded[0]) > 2
                         and plan.decoded[0][2][1] == "UNPACK_SEQUENCE")))

    def _precompile_callees(caller_code):
        if not has_fast_tier0 or compiling or finished or _skip_code(caller_code):
            return
        ckey = id(caller_code)
        if ckey in caller_scanned:
            return
        caller_scanned.add(ckey)
        caller_fn = _find_function(caller_code, fn_cache, sys._getframe(2))
        if caller_fn is None:
            # Generators and local wrappers often have no module binding.
            # With warm recipes available, inspect the actual callee at
            # CALL, before its first frame starts. The caller budget still
            # applies and untaken paths never trigger an installation.
            if recipe_dir:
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
                _try_tier0_fn(callee, caller_code=caller_code)
                if _needs_layout_sample(callee.__code__):
                    _watch_code_for_rearm(caller_code)

    def _try_jit_compile(code, trigger_entry):
        nonlocal compiling, compile_ns, jit_compile_ns
        key = id(code)
        # The budget limits admission. An individual compile can overshoot it.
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
            if _defer_dependency(code, trigger_entry, script, jit_mode, policy):
                jit_deferred.append(code.co_name)
                return
            # Called via record() and the monitoring event callback.
            fn = _find_function(code, fn_cache, sys._getframe(3))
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
        # Start the delay at the first hot application loop. Time spent
        # importing dependencies before it says nothing about loop duration.
        # On long scripts, arm auto-JIT and ONLY re-enable local JUMP monitoring on the
        # bounded set of already-observed hot loop codes — never call restart_events()
        # globally across thousands of cold library/regex functions!
        if not done_lock.acquire(True, 0.25):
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
                    monitor.set_local_events(tool, code, cur & ~events.CALL)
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
            monitor.set_events(tool, 0)
            return disable if tid in layout_stencils else None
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
                    current = monitor.get_local_events(tool, target)
                    monitor.set_local_events(tool, target, current & ~events.CALL)
                    monitor.set_local_events(tool, target, current | events.CALL)
                else:
                    _watch_code_for_rearm(target)
            can_try = (tid not in tier0_checked) or (
                live_arg0 is not None and tid not in tier0_live_retried
                and (type(live_arg0) is FunctionType or type(live_arg0) is BuiltinFunctionType
                     or ((type(live_arg0) is list or type(live_arg0) is tuple)
                         and live_arg0 and _needs_layout_sample(target)))
            )
            if can_try and _try_tier0_fn(callable_obj, caller_code=code, allow_retry=(tid in tier0_checked), arg0=live_arg0):
                return None
            # Imported wrappers bypass start()'s script-local callee scan.
            # Watch their actual calls so a one-shot kernel can enter native
            # code on the first call, without compiling untaken branches.
            if (code is root and target.co_filename != script and target.co_names
                    and tid not in caller_scanned and tid not in call_probed):
                _watch_code_for_rearm(target)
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
            loop_starts.pop(key, None)
        locations = item[1]
        entry = event, offset
        locations[entry] = count = locations.get(entry, 0) + 1
        if count == limit and len(code.co_code) <= _MAX_CODE:
            has_training_candidates = True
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
                try:
                    start_new_thread(_auto_watcher, ())
                except RuntimeError:
                    pass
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
        nonlocal root, in_imports
        if root is None:
            if code.co_name == "<module>" and code.co_filename == script:
                root = code
                use_call = jit_mode != "off" or has_fast_tier0
                local_ev = events.PY_RETURN | (events.CALL if use_call else 0)
                if jit_mode == "auto" and policy == "auto" and _starts_import(code, offset + 2):
                    in_imports = True
                    monitor.register_callback(tool, events.LINE, script_line)
                    monitor.set_events(tool, 0)
                    local_ev |= events.LINE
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

    def finish():
        nonlocal finished
        finished = True
        pending_stencils.clear()
        try:
            done_lock.release()
        except RuntimeError:
            pass
        if monitor.get_tool(tool) != "recompyler run":
            return
        monitor.clear_tool_id(tool)
        monitor.free_tool_id(tool)
        fusion_groups = fused_ops = loads_saved = stores_saved = 0
        carried_loops = simd_hits = 0
        # A start entry trained from bytecode feedback cannot recover the
        # packed layout. Keep real completions, not speculative installs.
        layouts = []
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
        for cid, (handle, key) in layout_stencils.items():
            if getattr(getattr(handle, "owner", None), "hits", 0):
                counts.pop(cid, None)
                layouts.append(key)
        layout_stencils.clear()
        for code, spec, record in recipes:
            numeric = numeric_candidates.get(id(code))
            if numeric and (not numeric[1] or numeric[0].owner.alternate_hits):
                continue
            candidate = vector_candidates.get(id(code))
            if spec[5][4][0] and (candidate is None or candidate.owner.simd_hits):
                try:
                    _publish_stencil(adapter, directory, code, spec, record)
                except Exception:
                    pass
        recipes.clear()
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
        if tier0_only or not has_training_candidates:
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
            job = _snapshot(counts, limit, script, tier0_feedback, call_targets, loop_starts)
            # A whole-function stencil may consume the last training
            # candidate. Publish the empty pack with its Tier-0 marker.
            if not job:
                if layouts:
                    _publish_tier0_only(directory, source_stamp, generation)
                return
            if _build_in_progress(directory) or _ready(directory, source_stamp) is not None:
                return
            os.makedirs(staging)
            if layouts:
                with open(os.path.join(staging, "layouts"), "wb") as stream:
                    marshal.dump(tuple(layouts), stream)
            if tier0_names or stencil_names or np_fused_names:
                try:
                    open(os.path.join(directory, "use-tier0"), "wb").close()
                except OSError:
                    pass
            with open(pending, "wb") as stream:
                marshal.dump((source_stamp, paths, job, policy), stream)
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


def run(adapter, script, arguments, cache_dir=None, *, jit="auto", stats=False):
    prefix = _interpreter_prefix()
    paths = sys.path[not sys.flags.safe_path:]
    sys.orig_argv = [*prefix, script, *arguments]
    sys.argv = [script, *arguments]
    script = os.path.abspath(script)
    if not sys.flags.safe_path:
        sys.path[:1] = [os.path.dirname(script)]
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
    skip_first_line = "-x" in prefix[1:]
    return adapter.run_file(script, skip_first_line)
