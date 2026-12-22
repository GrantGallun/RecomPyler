"""Portable stencil instructions and validated bindings shared by run and session."""
import marshal
import os
import sys
from _weakref import ref
from _sha2 import sha256
from time import time_ns

from . import _cache_root as cache_root

ModuleType = type(sys)
FunctionType = type(lambda: None)
BuiltinFunctionType = type(len)


def _portable_stencil(spec):
    # No borrowed objects, class layouts, Python helpers or process pointers.
    # Range and len retain the adapter's normal per-entry guards.
    extra = spec[5]
    allowed_guards = 1 | 8  # ST_GUARD_RANGE | ST_GUARD_LEN
    return (len(extra) == 8 and not spec[3] & ~allowed_guards and extra[4][1] == 1
            and not any(extra[i] for i in (0, 1, 2, 5, 6)))


def _numeric_defaults(function):
    """Snapshot only inert positional values, without calling tuple overrides."""
    defaults = function.__defaults__
    if defaults is None:
        return None
    if type(defaults) is not tuple:
        # A tuple subclass is never hashed, compared or marshalled directly.
        if tuple.__len__(defaults) > function.__code__.co_argcount:
            return NotImplemented
        defaults = tuple.__getitem__(defaults, slice(None))
    if any(type(v) is not int and type(v) is not float and type(v) is not bool for v in defaults):
        return NotImplemented
    return defaults


def _record_bindings(adapter, fn, names, methods):
    """Resolve a recipe using this interpreter's objects and type versions."""
    namespace = _namespace(fn.__globals__)
    globals_now = tuple((name, namespace.get(name)) for name in names)
    guards = []
    identity = []
    versions = {}

    def helper(obj):
        if (type(obj) is not FunctionType or obj.__globals__ is not namespace
                or obj.__builtins__ is not fn.__builtins__ or obj.__closure__ is not None):
            return False
        defaults = _numeric_defaults(obj)
        if defaults is NotImplemented:
            return False
        identity.append((adapter.executable_digest(obj.__code__), defaults))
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


_REDUCERS = {"any": any, "all": all}


def _record_recipe(adapter, fn, spec):
    args, _, _, flags, _, extra = spec
    if len(extra) == 8 and extra[1]:
        # Read-only reference scans resolve fields on the live objects.
        # Persist only names, never receiver types, instances or offsets.
        from recompyler._stencil_compile import ST_GUARD_ANY, ST_GUARD_ALL, ST_ARG_PYOBJ, ST_ARG_REF_SEQ_RO
        if (flags not in (ST_GUARD_ANY, ST_GUARD_ALL) or extra[4][1] != 1
                or any(extra[i] for i in (0, 2, 3, 5, 6, 7))
                or any(type(name) is not str for name in extra[1])
                or any(kind not in (ST_ARG_PYOBJ, ST_ARG_REF_SEQ_RO) for _, kind, _ in args)
                or not any(kind == ST_ARG_REF_SEQ_RO for _, kind, _ in args)):
            return None
        return "reference-scan", extra[1], "any" if flags == ST_GUARD_ANY else "all"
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


def _retain_recipe(tmp, blob, handles):
    """Keep the file readable across atomic publication for the launcher's retry."""
    import _winapi
    try:
        handle = _winapi.CreateFile(tmp, _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                                    5, 0, 1, 0, 0)  # SHARE_READ | SHARE_DELETE, CREATE_NEW
    except OSError:
        return False
    try:
        try:
            if _winapi.WriteFile(handle, blob) != (len(blob), 0):
                return False
        except OSError:
            return False
        handles.append(handle)
        handle = None
        return True
    finally:
        if handle is not None:
            _winapi.CloseHandle(handle)
            os.unlink(tmp)


def _write_recipe_file(path, blob):
    stream = open(path, "xb")
    try:
        with stream:
            if stream.write(blob) != len(blob):
                raise OSError("incomplete recipe write")
    except OSError:
        os.unlink(path)
        raise


def _publish_recipe(adapter, path, key, payload, links=(), *, retain=None):
    """Seal once. Each lookup path can be replaced independently."""
    blob = adapter.stencil_recipe(sha256(payload).digest() + payload, key, True)
    if blob is None:
        return 0
    # A blocked script directory must not suppress shared copies, or vice
    # versa. Start in the first writable directory and reuse the sealed bytes.
    paths = (path, *links)
    for i, path in enumerate(paths):
        directory = os.path.dirname(path)
        tmp = f"{path}.{os.getpid()}.{time_ns()}"
        try:
            os.makedirs(directory, exist_ok=True)
            if retain is None or not _retain_recipe(tmp, blob, retain):
                _write_recipe_file(tmp, blob)
        except OSError:
            continue
        break
    else:
        return 0
    count = 0
    try:
        for link in paths[i + 1:]:
            alias = f"{link}.{os.getpid()}.{time_ns()}"
            try:
                parent = os.path.dirname(link)
                if parent != directory:
                    os.makedirs(parent, exist_ok=True)
                try:
                    os.link(tmp, alias)
                except OSError:
                    # Volumes without hard links can still share decryption.
                    _write_recipe_file(alias, blob)
                try:
                    os.replace(alias, link)
                    count += 1
                except OSError:
                    os.unlink(alias)
            except OSError:
                continue
        os.replace(tmp, path)
        count += 1
    except OSError:
        os.unlink(tmp)
    return count


def _read_blob(path):
    # The native unsealer accepts at most 1 MiB. A single maximum-size read
    # reserves that much memory even for a tiny group on every cache hit.
    chunk = 32 * 1024
    with open(path, "rb") as stream:
        first = stream.read(chunk)
        if len(first) < chunk:
            return first
        parts = [first]
        while len(parts) < 1024 * 1024 // chunk:
            part = stream.read(chunk)
            parts.append(part)
            if len(part) < chunk:
                break
        else:
            if stream.read(1):
                raise ValueError("oversized protected record")
        return b"".join(parts)


def _open_recipe(adapter, path, key):
    return _decode_recipe(adapter, _read_blob(path), key)


def _verified_payload(adapter, blob, key):
    record = adapter.stencil_recipe(blob, key, False)
    if not record or len(record) <= 32:
        return None
    # Hash and decode the same immutable buffer. Keep the unsealed bytes
    # alive through the view without copying the body at either step.
    body = memoryview(record)[32:]
    return body if sha256(body).digest() == record[:32] else None


def _decode_recipe(adapter, blob, key):
    body = _verified_payload(adapter, blob, key)
    return None if body is None else marshal.loads(body, allow_code=False)


def _restore_spec(adapter, fn, packed, validated=None):
    code = fn.__code__
    args, slots, rows, flags, pc, arrays, exits, record = packed
    builtins = flags & _BUILTIN_MASK
    if builtins and (validated is None or builtins not in validated):
        if not _valid_builtins(fn, flags):
            return None
        if validated is not None:
            validated[builtins] = True
    globals_now = fields = guards = tail = ()
    if record is not None and record[0] == "reference-scan":
        _, fields, reducer = record
        if reducer in fn.__globals__ or fn.__builtins__.get(reducer) is not _REDUCERS[reducer]:
            return None
    elif record is not None and record[0] == "buffer-plan":
        if (os.environ.get("RECOMPYLER_STENCIL_SIMD") == "0"
                or getattr(adapter, "STENCIL_SIMD_PLAN", None) != 2):
            return None
        tail = ((), 0, (code, None), record[1])
    elif record is not None and record[0] == "symbols":
        bindings = validated.get(record) if validated else None
        if bindings is None:
            bindings = _resolve_symbols(adapter, fn, record)
            if validated is not None:
                validated[record] = bindings
        if bindings is None:
            return None
        globals_now, guards, tail = bindings
    elif record is not None:
        names, methods, digest, tail = record
        private_lists = flags & getattr(adapter, "STENCIL_PRIVATE_LISTS", 0)
        if private_lists:
            namespace = _namespace(fn.__globals__)
            helpers = tuple(namespace.get(name) for name in names)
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
    extra = (globals_now, fields, 0, arrays, bytearray(b"\0\1" + bytes(6)), (), guards, exits, *tail)
    return args, slots, rows, flags, pc, extra


# Same bit order as the entry guards in _typed_stencil_rt.h. Check again
# before installation because the adapter takes its builtin snapshot there.
_BUILTINS = ("range", "ord", "abs", "len", "list", "sum", "max", "min", "any", "all",
             "zip", "enumerate", "map", "filter", "isinstance", "set", "dict")
_BUILTIN_MASK = (1 << len(_BUILTINS)) - 1
_BOUNDED_FLOAT = 2097152
_LINKED = 4194304
_FORMAT = "shared-stencils-v2"
_MAX_VERSIONS = 4


def _valid_builtins(fn, flags):
    bits = flags & _BUILTIN_MASK
    if not bits:
        return True
    namespace = _namespace(fn.__builtins__)
    while bits:
        name = _BUILTINS[(bits & -bits).bit_length() - 1]
        obj = namespace.get(name)
        # Only immutable builtin types can stand in for type constructors.
        if (type(obj) is not BuiltinFunctionType
                and not (type(obj) is type and obj.__flags__ & (1 << 8))):  # Py_TPFLAGS_IMMUTABLETYPE
            return False
        if obj.__name__ != name or obj.__module__ != "builtins":
            return False
        bits &= bits - 1
    return True


def _module(name):
    if type(name) is not str or type(sys.modules) is not dict:
        raise ValueError("unknown module")
    mod = sys.modules.get(name)
    if type(mod) is not ModuleType:
        raise ValueError("unsupported module")
    return mod


def _namespace(d):
    if type(d) is not dict or any(type(k) is not str for k in d):
        raise ValueError("dynamic namespace")
    return d


def _identity(adapter, fn, value):
    """Describe only operands the lowering actually guarded."""
    if type(value) is int or type(value) is float:
        return ("number", value)
    if type(value) is ModuleType:
        name = vars(value).get("__name__")
        if _module(name) is value:
            return ("module", name)
    if type(value) is FunctionType and not value.__closure__:
        # A repeat hit must validate without loading the compiler or invoking
        # application import hooks, including on a cache-only process.
        keywords = value.__kwdefaults__
        if keywords is not None and dict.__len__(keywords):
            raise ValueError("keyword defaults")
        defaults = _numeric_defaults(value)
        if defaults is NotImplemented:
            raise ValueError("mutable defaults")
        if value.__builtins__ is not fn.__builtins__:
            raise ValueError("foreign builtins")
        owner = None
        if value.__globals__ is not fn.__globals__:
            owner = value.__module__
            if vars(_module(owner)) is not value.__globals__:
                raise ValueError("unbound helper")
        return ("function", owner, adapter.executable_digest(value.__code__), defaults)
    raise ValueError("nonportable guard")


def _symbols(adapter, fn, globals_now, guards):
    values = tuple(obj for _, obj in globals_now) + tuple(obj for _, _, obj in guards)
    # Marshal binary numbers to distinguish integer/float, signed zero and NaN bits.
    digest = sha256(marshal.dumps(tuple(_identity(adapter, fn, obj) for obj in values), 2,
                                  allow_code=False)).digest()
    return values, digest


def _symbol_record(adapter, fn, extra, linked):
    names = tuple(name for name, _ in extra[0])
    attrs = []
    for mod, name, _ in extra[6]:
        if type(mod) is not ModuleType or _module(vars(mod).get("__name__")) is not mod:
            raise ValueError("unbound module")
        attrs.append((vars(mod)["__name__"], name))
    values, digest = _symbols(adapter, fn, extra[0], extra[6])
    indexes = ()
    if linked:
        if extra[10][0] is not fn.__code__:
            raise ValueError("stale caller")
        positions = {id(value): i for i, value in enumerate(values)}
        indexes = tuple(positions[id(helper)] for helper, _, _ in extra[10][1:])
        for helper, code, defaults in extra[10][1:]:
            if helper.__code__ is not code or helper.__defaults__ is not defaults:
                raise ValueError("stale helper")
    return "symbols", names, tuple(attrs), digest, indexes


def _resolve_symbols(adapter, fn, record):
    _, names, attrs, expected, indexes = record
    namespace = _namespace(fn.__globals__)
    globals_now = tuple((name, namespace[name]) for name in names)
    owners = {owner: _module(owner) for owner, _ in attrs}
    namespaces = {owner: _namespace(vars(mod)) for owner, mod in owners.items()}
    guards = tuple((owners[owner], name, namespaces[owner][name]) for owner, name in attrs)
    values, actual = _symbols(adapter, fn, globals_now, guards)
    if actual != expected:
        return None
    tail = ()
    if indexes:
        helpers = tuple((values[i], values[i].__code__, values[i].__defaults__) for i in indexes)
        tail = ((), 0, (fn.__code__, *helpers))
    return globals_now, guards, tail


def _pack(adapter, fn, spec):
    extra = spec[5]
    if not extra[4][1]:
        raise ValueError("process-local operands")
    record = None
    if not _portable_stencil(spec):
        linked = bool(spec[3] & _LINKED)
        if (len(extra) == (11 if linked else 8)
                and not spec[3] & ~(_LINKED | _BOUNDED_FLOAT | _BUILTIN_MASK)
                and not any(extra[i] for i in (1, 2, 5))
                and all(type(g[0]) is ModuleType for g in extra[6])
                and (not linked or not (extra[8] or extra[9]))):
            if linked or extra[0] or extra[6]:
                record = _symbol_record(adapter, fn, extra, linked)
        else:
            record = _record_recipe(adapter, fn, spec)
            if record is None:
                raise ValueError("unsupported stencil")
    return (*spec[:5], extra[3], extra[7], record)


def open_cache(adapter, directory=None):
    try:
        if (os.environ.get("RECOMPYLER_STENCIL_CACHE") == "0"
                or not hasattr(adapter, "stencil_recipe") or not hasattr(adapter, "executable_digest")):
            return None
        build = adapter.run_cache_build()
        if build and adapter.COMPILER_DIGEST:
            return StencilCache(adapter, cache_root(directory), build)
    except Exception:
        pass
    return None


class ProtectedRecords:
    """Share authenticated reads and writes across independently keyed files."""

    def __init__(self, adapter, entropy):
        self.adapter = adapter
        self.entropy = entropy
        self.groups = {}
        self.dirty = {}

    def read(self, path, key):
        pending = self.dirty.get(key)
        if pending is not None and pending[0] == path:
            return pending[1]
        group = self._group(_read_blob(path))
        if group is None:
            raise ValueError("invalid protected group")
        # A file name alone never establishes executable identity.
        return group[key]

    def _group(self, blob):
        fingerprint = sha256(blob).digest()
        group = self.groups.get(fingerprint)
        if group is None:
            group = _decode_recipe(self.adapter, blob, self.entropy)
            if type(group) is not dict or not group:
                return None
            if len(self.groups) >= 4:
                del self.groups[next(iter(self.groups))]
            self.groups[fingerprint] = group
        return group

    def stage(self, path, key, records):
        self.dirty[key] = path, records

    def flush(self):
        saved = 0
        group, paths, size = {}, [], 0
        try:
            for key, (path, records) in self.dirty.items():
                cost = sum(map(len, records)) + 128
                if group and (size + cost > 512 * 1024 or len(group) == 16):
                    saved += self._publish(group, paths)
                    group, paths, size = {}, [], 0
                group[key] = records
                paths.append(path)
                size += cost
            if group:
                saved += self._publish(group, paths)
        finally:
            self.dirty.clear()
        return saved

    def _publish(self, group, paths):
        try:
            # Share only equal serialized bytes, never decoded operands.
            # Python equality would collapse e.g. +0.0 and -0.0. Keep the
            # grouping budget based on the full size before sharing.
            if len(group) > 1:
                pool = {}
                for key, records in group.items():
                    group[key] = tuple(pool.setdefault(v, v) if type(v) is bytes else v
                                       for v in records)
            payload = marshal.dumps(group, 4, allow_code=False)
            return _publish_recipe(self.adapter, paths[0], self.entropy, payload, paths[1:])
        except Exception:
            return 0


def _encode_version(record):
    version = marshal.dumps(record, 2, allow_code=False)
    if len(version) <= 240 * 1024:
        return version


class StencilCache:
    """One protected file per executable body. Only data survives a job."""
    def __init__(self, adapter, root, build):
        self.adapter = adapter
        self.root = os.path.join(root, _FORMAT)
        self.lowering_digest = getattr(adapter, "lowering_digest", adapter.executable_digest)
        self.stamp = (_FORMAT, adapter.COMPILER_DIGEST, adapter.FRAME_CACHE_ABI,
                      build, sys.implementation.cache_tag)
        self.memory = {}
        self.keys = {}
        self.decoded = {}
        self.pending = {}
        self.sample = None
        self.entropy = sha256(marshal.dumps(self.stamp, 2, allow_code=False)).digest()
        self.store = ProtectedRecords(adapter, self.entropy)
        self.reused = self.saved = self.hits = 0

    def key(self, code):
        simd = os.environ.get("RECOMPYLER_STENCIL_SIMD") != "0"
        # Only a successful digest of a validated immutable constant tree
        # earns this shortcut. Never compare code objects by Python equality.
        identity = id(code)
        previous = self.keys.get(identity)
        if previous is not None and previous[0]() is code and previous[1] == simd:
            return previous[2]
        body = self.lowering_digest(code)
        key = sha256(marshal.dumps((self.stamp, body, simd), 2, allow_code=False)).digest()
        if len(self.keys) >= 64:
            del self.keys[next(iter(self.keys))]
        self.keys[identity] = ref(code), simd, key
        return key

    def _unpack(self, version):
        # The key is the entire authenticated record, independent of the
        # caller or package. Binding data and observation buffers stay local.
        cached = self.decoded.get(version)
        if cached is not None:
            return cached
        packed = marshal.loads(version, allow_code=False)
        if len(version) <= 32 * 1024:
            try:
                # marshal with allow_code=False produces only builtin data.
                # Skip recipes containing lists, dicts or other mutable fields.
                hash(packed)
            except TypeError:
                return packed
            if len(self.decoded) >= 64:
                del self.decoded[next(iter(self.decoded))]
            self.decoded[version] = packed
        return packed

    def path(self, key):
        name = key.hex()
        return os.path.join(self.root, name[:2], name[2:] + ".rps")

    def stage_script(self, path, key, row):
        # Keep the full script key separate from the shareable lowering key.
        # Oversize records keep the existing individual publisher.
        version = _encode_version((row,))
        if version is None:
            return False
        self.store.stage(path, ("script-layout", key), (version,))
        return True

    def open_script(self, path, key):
        blob = _read_blob(path)
        group = self.store._group(blob)
        if group is None:
            # A previous launcher may have written a standalone record.
            return _decode_recipe(self.adapter, blob, key)
        entry = group.get(("script-layout", key))
        if entry is not None:
            version, = entry
            row, = self._unpack(version)
            return row
        payload, = group["script", key]
        return marshal.loads(payload, allow_code=False)

    def versions(self, key):
        if key in self.memory:
            return self.memory[key]
        try:
            records = self.store.read(self.path(key), key)
        except Exception:
            records = ()
        if len(self.memory) >= 64:
            del self.memory[next(iter(self.memory))]
        self.memory[key] = records
        return records

    def restore(self, fn):
        self.sample = None
        try:
            code = fn.__code__
            key = self.key(code)
            versions = self.versions(key)
        except Exception:
            return None
        for version in versions:
            try:
                packed = self._unpack(version)
                if packed[0] == "range-sample-v1":
                    # A provisional recipe needs a live training consumer.
                    # Other clients must still try ordinary versions.
                    if self.sample is None:
                        self.sample = key, packed
                    continue
                # Numeric layouts commonly share their dependency record.
                # Share checks for this single installation, never across jobs.
                validated = {} if len(packed) > 1 else None
                specs = tuple(_restore_spec(self.adapter, fn, row, validated) for row in packed)
                if not all(specs) or fn.__code__ is not code:
                    continue
                if len(specs) == 1:
                    handle = self.adapter.install_stencil(fn, *specs[0])
                else:
                    handle = self.adapter.install_stencil_variants(*((fn, *s) for s in specs))
                if handle is not None:
                    self.reused += 1
                    self.pending[id(handle)] = None
                    return handle
            except Exception:
                continue
        return None

    def restore_sample(self, fn, facts, arg, budget):
        """Recheck the range proof and attach fresh local observations."""
        try:
            code = fn.__code__
            key, saved = self.sample
            self.sample = None
            if (facts.code is not code or key != self.key(code)
                    or "range" in _namespace(fn.__globals__)):
                return None
            # The lowering key binds constants, instructions and local slots.
            # Bounds contain only code literals and argument placeholders.
            _, version, bounds, edges, hints = saved
            if (type(bounds) is not tuple or len(bounds) != 3 or
                    any(v is not None and (type(v) is not int or v.bit_length() > 63) for v in bounds)):
                return None
            row, = self._unpack(version)
            spec = _restore_spec(self.adapter, fn, row)
            if spec is None or not _portable_stencil(spec):
                return None
            sample = facts.range_sample(bounds, arg, budget, spec[5][4])
            if sample is None or fn.__code__ is not code:
                return None
            handle = self.adapter.install_stencil(fn, *spec)
            if handle is not None:
                self.reused += 1
                self.pending[id(handle)] = None
                return handle, sample, edges, hints
        except Exception:
            pass
        return None

    def stage(self, fn, handle, specs):
        # Take the snapshot before user code can rebind helpers or defaults.
        try:
            packed = tuple(_pack(self.adapter, fn, spec) for spec in specs)
            version = _encode_version(packed)
            if version is not None:
                self.pending[id(handle)] = self.key(fn.__code__), version
        except Exception:
            pass

    def has_staged(self, handle):
        """Whether this exact installation has a serializable shared recipe."""
        return self.pending.get(id(handle)) is not None

    def finish(self, handle, hits, *, training=None):
        """Publish only a plan that executed. Failure never changes the job."""
        item = self.pending.pop(id(handle), ())
        if not hits or item == ():
            return
        if item is None:
            self.hits += hits
            return
        try:
            key, version = item
            if training is not None:
                version = _encode_version(("range-sample-v1", version, *training))
                if version is None:
                    return
            versions = self.versions(key)
            if version in versions:
                return
            records = (version, *versions[:_MAX_VERSIONS - 1])
            self.memory[key] = records
            self.store.stage(self.path(key), key, records)
        except Exception:
            pass

    def flush(self):
        self.saved += self.store.flush()
