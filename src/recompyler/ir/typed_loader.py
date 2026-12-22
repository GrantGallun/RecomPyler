"""Lazy delivery for trusted local typed-module caches on the Windows fork.

Keep the returned session alive to enable cached entries. Each original frame
and bytecode entry remains in use, including on a cache miss or with observers.
"""
from _sha2 import sha256
from _weakref import ref
from functools import cache, lru_cache, partial
import marshal
import os
import sys
from time import perf_counter_ns
from types import BuiltinFunctionType, CodeType, FunctionType, ModuleType


_LOADER_NAMESPACE = globals()
_BINDINGS_NAMESPACE = None
_ERROR_TRACE = BaseException.__traceback__

_TRAINED = 'trained'
_SUFFIX = '.typed-module'
_HEADER_PREFIX = 4 + 32
_REJECT = (AttributeError, EOFError, LookupError, OSError, OverflowError,
           RuntimeError, TypeError, ValueError)
@lru_cache(maxsize=1)
def _compiler_matches(signature, directory, provider):
    from ._fork_entry_build import compiler_digest

    return compiler_digest(directory, provider) == signature[3]


def _runtime():
    if sys.platform != 'win32' or not hasattr(sys, '_jit') or sys._jit.is_enabled():
        return None
    try:
        from . import _fork_entry_native as native
        from .. import _source_frames_native as frames

        if frames.FRAME_CACHE_ABI != native.FRAME_CACHE_ABI:
            return None
        directory = os.path.dirname(__file__)
        root = os.path.dirname(os.path.dirname(directory))
        signature = native.cache_signature(root)
        if signature is None or not _compiler_matches(signature, directory, frames.__file__):
            return None
        image = native.python_image()
        if image is not None and signature == native.cache_signature(root):
            return native, frames, signature, image[1:]
    except (ImportError, AttributeError, OSError):
        return None


@cache
def _bindings():
    from . import _typed_cache_bindings as bindings

    global _BINDINGS_NAMESPACE
    _BINDINGS_NAMESPACE = vars(bindings)
    return bindings


def _module_path(directory, name):
    key = sha256(name.encode('utf-8')).hexdigest()
    return os.path.join(directory, key + _SUFFIX)


def _selector(code):
    return code.co_qualname, code.co_firstlineno


def _functions(module):
    seen = set()
    namespace = vars(module)
    name = namespace['__name__']
    for value in tuple(namespace.values()):
        candidates = tuple(vars(value).values()) if type(value) is type else (value,)
        for function in candidates:
            if type(function) in (staticmethod, classmethod):
                function = function.__func__
            if (type(function) is FunctionType and type(function.__module__) is str
                    and function.__module__ == name and function not in seen):
                seen.add(function)
                yield function


def _nested_codes(code, path=()):
    for index, inner in enumerate(code.co_consts):
        if type(inner) is CodeType:
            child = (*path, index)
            if not (inner.co_flags & 0x180):  # ordinary nested helpers & generators (skip coroutines/async_gen)
                yield child, inner
            yield from _nested_codes(inner, child)


def _nested_code(code, path):
    for index in path:
        code = code.co_consts[index]
        if type(code) is not CodeType:
            raise ValueError('nested typed cache code changed')
    return code


class _NoArrayType:
    """Sentinel when the array module is not loaded in this process."""


class _RuntimeObjects:
    def __init__(self, expected, identity):
        self.expected = expected
        self.identity = identity

    def __getitem__(self, role):
        if role == 'shadow-float-list':
            return _bindings()._ShadowFloatList
        if role == 'shadow-int-list':
            return _bindings()._ShadowIntList
        if role == 'empty-range':
            return range(0)
        if role == 'array.array':
            source = sys.modules.get('array')
            if source is None:
                return _NoArrayType
            if type(source) is not ModuleType:
                raise ValueError('typed cache runtime module changed')
            result = vars(source).get('array')
            if (type(result) is not type or result.__module__ != 'array'
                    or result.__qualname__ != 'array'):
                raise ValueError('typed cache runtime binding changed')
            return result
        if role == 'itertools.count':
            source = sys.modules.get('itertools')
            if source is None:
                # A distinct, never-matching guard, as in warm_runtime_object.
                # Aliasing array.array would invalidate the whole entry.
                return object()
            if type(source) is not ModuleType:
                raise ValueError('typed cache runtime module changed')
            result = vars(source).get('count')
            if (type(result) is not type or result.__module__ != 'itertools'
                    or result.__qualname__ != 'count'):
                raise ValueError('typed cache runtime binding changed')
            return result
        if role == 'collections.defaultdict':
            source = sys.modules.get('_collections')
            if source is None:
                return object()
            if type(source) is not ModuleType:
                raise ValueError('typed cache runtime module changed')
            result = vars(source).get('defaultdict')
            immutable_type = 1 << 8  # Py_TPFLAGS_IMMUTABLETYPE
            if (type(result) is not type or result.__base__ is not dict
                    or result.__module__ != 'collections' or result.__qualname__ != 'defaultdict'
                    or not (result.__flags__ & immutable_type)):
                raise ValueError('typed cache runtime binding changed')
            return result
        module, name = role.split('.', 1)
        if module not in ('builtins', 'math'):
            raise ValueError('unsupported typed cache runtime binding')
        source = sys.modules.get(module)
        if source is None and module == 'math':
            return object()
        if type(source) is not ModuleType:
            raise ValueError('typed cache runtime module changed')
        result = vars(source)[name]
        if (type(result) is not BuiltinFunctionType or result.__module__ != module
                or result.__qualname__ != name or self.identity(result) != self.expected[role]):
            raise ValueError('typed cache runtime binding changed')
        return result


class _ModuleImage:
    def __init__(self, snapshot, payload_start, native, addresses, image, stats):
        self.snapshot = snapshot
        self.payload_start = payload_start
        self.native = native
        self.builtin_identity = cache(native.cache_builtin_identity)
        self.addresses = addresses
        self.image = image
        self.stats = stats

    def link(self, entry, function, code):
        offset, size, expected = entry
        start = self.payload_start + offset
        payload = self.snapshot[start:start + size]
        if len(payload) != size or type(expected) is not bytes:
            raise ValueError('typed image checksum mismatch')
        checksum = (sha256(payload).digest() if len(expected) == 32
                    else self.native.cache_payload_digest(payload))
        if checksum != expected:
            raise ValueError('typed image checksum mismatch')
        body, text_size, image, local, external, names, objects, static, builtins = marshal.loads(
            payload, allow_code=False)
        runtime = _RuntimeObjects(builtins, self.builtin_identity)
        bindings = _bindings().Bindings(function, code, self.image, runtime)
        resolved, keepalive = bindings.resolve_objects(objects, static)
        addresses = []
        for name in names:
            if name in resolved:
                address = resolved[name]
            else:
                address = self.addresses.get(name)
                if address is None:
                    address = self.native.cache_export(self.image[0], name)
                    self.addresses[name] = address
            addresses.append(address)
        address, owner = self.native.map_cache_image(
            text_size, body, image, local, external, tuple(addresses))
        return address, owner, keepalive


def _cache_failure(error):
    # A signal handler can run during the Python resolver. If it raised
    # through its own frame, deliver that exception to the application.
    traceback = _ERROR_TRACE.__get__(error)
    while traceback is not None:
        namespace = traceback.tb_frame.f_globals
        if namespace is not _LOADER_NAMESPACE and namespace is not _BINDINGS_NAMESPACE:
            return False
        traceback = traceback.tb_next
    return True


class _Entries:
    def __init__(self, function, root, code, expected_root, expected_code, image):
        self.function = ref(function)
        self.root = ref(root)
        self.code = ref(code)
        self.expected_root = expected_root
        self.expected_code = expected_code
        self.image = image
        self.valid = None
        self.loaded = False

    def load(self, entry):
        stats = self.image.stats
        start = perf_counter_ns()
        try:
            function, root, code = self.function(), self.root(), self.code()
            if function is None or code is None or function.__code__ is not root:
                raise ValueError('typed cache function changed after registration')
            if self.valid is None:
                digest = _bindings()._code_digest
                self.valid = (digest(root) == self.expected_root
                              and (code is root or digest(code) == self.expected_code))
            if not self.valid:
                raise ValueError('typed cache code changed')
            loaded = self.image.link(entry, function, code)
        except _REJECT as error:
            if not _cache_failure(error):
                raise
            stats['rejected'] += 1
            return None
        finally:
            stats['load_ns'] += perf_counter_ns() - start
        if not self.loaded:
            self.loaded = True
            stats['functions_loaded'] += 1
        stats['loaded'] += 1
        return loaded


class ModuleCache:
    """Own native registrations. Closing restores ordinary fork dispatch."""
    def __init__(self):
        self.stats = dict(registered=0, loaded=0, functions_loaded=0, rejected=0, load_ns=0)
        self._handles = []

    def close(self):
        while self._handles:
            self._handles.pop().close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


def _read_index(snapshot, signature, name, trained_only):
    header_end = _HEADER_PREFIX + int.from_bytes(snapshot[:4], 'little')
    if not _HEADER_PREFIX < header_end <= len(snapshot):
        raise ValueError('invalid typed module index size')
    header = snapshot[_HEADER_PREFIX:header_end]
    if sha256(header).digest() != snapshot[4:_HEADER_PREFIX]:
        raise ValueError('typed module index checksum mismatch')
    actual, module, payload_size, index = marshal.loads(header, allow_code=False)
    valid_build = actual == (*signature, _TRAINED) or (not trained_only and actual == signature)
    if (not valid_build or name != module or type(index) is not dict
            or payload_size != len(snapshot) - header_end):
        raise ValueError('typed module build mismatch')
    return header_end, index


def install_module(module, directory, *, trained_only=False):
    """Register indexed functions from a trusted cache produced by publish_module.

    An unavailable or incompatible cache yields an empty session and the module
    interprets normally. Executable mappings are created at first use.
    With trained_only=True, offline packs never register entries.
    """
    if type(module) is not ModuleType or type(module.__name__) is not str:
        raise TypeError('a Python module is required')
    session = ModuleCache()
    name = module.__name__
    if sys.platform != 'win32' or not hasattr(sys, '_jit') or sys._jit.is_enabled():
        return session
    try:
        # A pinned Windows file mapping prevents replacing the pack during
        # retraining. Keep an immutable snapshot and close the file promptly.
        with open(_module_path(directory, name), 'rb') as file:
            snapshot = file.read()
    except _REJECT:
        return session
    return _install_snapshot(module, snapshot, trained_only=trained_only)


def _install_snapshot(module, snapshot, *, trained_only=True, target=None):
    # Disk packs and live compiler replies use identical validation and linking.
    session = ModuleCache()
    name = module.__name__
    try:
        runtime = _runtime()
        if runtime is None:
            return session
        native, frames, signature, image = runtime
        header_end, index = _read_index(snapshot, signature, name, trained_only)
    except _REJECT:
        return session
    if not index:
        return session
    providers = {'rc_ir_frame_' + key: value for key, value in frames.addresses().items()}
    providers['rpdll_base'] = image[0]
    module_image = _ModuleImage(snapshot, header_end, native, providers, image, session.stats)
    observer = providers['rc_ir_frame_observers_active']

    for function in _functions(module):
        root = function.__code__
        if target is not None and (function is not target[0] or root is not target[1]):
            continue
        record = index.get(_selector(root))
        if record is None:
            continue
        try:
            expected_root, groups = record
            if type(groups) is not tuple:
                continue
        except (TypeError, ValueError):
            continue
        for recipe in groups:
            handle = None
            try:
                path, expected_code, entries, direct = recipe
                code = _nested_code(root, path)
                group = _Entries(function, root, code, expected_root, expected_code, module_image)
                table = tuple((pc, None, partial(group.load, payload), event)
                              for event, pc, payload in entries)
                handle = native.install(function, code, table, observer, frames, False, True,
                                        bool(path), True, direct)
                backedges = [pc for event, pc, _ in entries if event == 4]
                restrict = getattr(handle, 'restrict_backedge', None)
                if len(backedges) == 1 and restrict is not None:
                    restrict(backedges[0])
            except _REJECT:
                if handle is not None:
                    handle.close()
                continue
            session._handles.append(handle)
            session.stats['registered'] += 1
    return session
