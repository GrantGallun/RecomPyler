"""Object identity resolution shared by the typed compiler cache and warm loader."""
from _sha2 import sha256
import marshal
import sys
from types import BuiltinFunctionType, CodeType, FunctionType, ModuleType


_CONSTANT_TYPES = (str, bytes, int, float, complex, tuple, frozenset, type(None),
                   type(Ellipsis), bool, slice)
_CONSTANT_TYPE_IDS = frozenset(map(id, _CONSTANT_TYPES))
_REFERENCE_TYPES = {'function': FunctionType, 'builtin': BuiltinFunctionType, 'type': type,
                    'method_descriptor': type(str.lower)}



class UncacheableConstant(ValueError):
    pass


def _marshal_version(value):
    """Admit immutable exact constants before marshal can try a buffer hook."""
    version = 2
    todo = [value]
    seen = set()
    while todo:
        value = todo.pop()
        kind = type(value)
        if kind is CodeType:
            todo.append(value.co_consts)
        elif kind is not slice and kind is not tuple and kind is not frozenset:
            if id(kind) not in _CONSTANT_TYPE_IDS:
                raise UncacheableConstant(type.__dict__['__name__'].__get__(kind))
            continue
        if id(value) in seen:
            continue
        seen.add(id(value))
        if kind is slice:
            version = 5
            todo.extend((value.start, value.stop, value.step))
        elif kind is tuple or kind is frozenset:
            todo.extend(value)
    return version


def _code_digest(code):
    # Marshal includes CPython's private locals-plus layout. Version 2 omits
    # refcount-dependent reference flags. Slices require version 5, where a
    # change in reference flags can conservatively cause a miss.
    return sha256(marshal.dumps(code, _marshal_version(code))).hexdigest()


def _resolve_qualified(module, name, kind):
    obj = sys.modules[module]
    if type(obj) is not ModuleType:
        raise ValueError('invalid module')
    for part in name.split('.'):
        if type(obj) not in (ModuleType, type):
            raise ValueError('invalid qualified name')
        obj = vars(obj)[part]
        if type(obj) in (staticmethod, classmethod):
            obj = obj.__func__
    if type(obj) is not _REFERENCE_TYPES[kind]:
        raise ValueError('qualified symbol kind changed')
    return obj


# A native warm body and a freshly compiled body must recognize the same
# sentinel marking a list whose items are temporarily unboxed.
try:
    from ._fork_entry_native import _ShadowFloatList, _ShadowIntList
except ImportError:
    class _ShadowFloatList:
        """Sentinel for a list temporarily holding raw doubles."""

    class _ShadowIntList:
        """Sentinel for a list temporarily holding raw int64 values."""


class Bindings:
    def __init__(self, function, code, image, runtime_objects):
        self.function = function
        self.code = code
        self.image = image
        self.runtime_objects = runtime_objects
        self.bindings = {}

    def _resolve(self, descriptor):
        role, *details = descriptor
        if role == 'code':
            return self.code, False
        if role == 'globals':
            return self.function.__globals__, False
        if role == 'builtins':
            return self.function.__builtins__, False
        if role == 'runtime':
            return self.runtime_objects[details[0]], True
        if role in ('qualified', 'module-dict', 'function-code'):
            return self._resolve_binding(role, details), True
        if role == 'name':
            owner, keep = self._resolve(details[0])
            return owner.co_names[details[1]], keep
        if role == 'constant':
            owner, keep = self._resolve(details[0])
            value = owner.co_consts
            for index in details[1]:
                value = value[index]
            return value, keep
        if role == 'value':
            value = marshal.loads(bytes.fromhex(details[0]), allow_code=False)
            if id(type(value)) not in _CONSTANT_TYPE_IDS:
                raise ValueError('invalid by-value relocation')
            return value, True
        raise ValueError('unknown relocation')

    def _resolve_binding(self, role, details):
        # All entries and constants use the same bindings even if a different
        # thread changes a module name or function code during this cache read.
        key = (role, tuple(details[0]), details[1]) if role == 'function-code' else (role, *details)
        if key in self.bindings:
            return self.bindings[key]
        if role == 'qualified':
            value = _resolve_qualified(*details)
        elif role == 'module-dict':
            module = sys.modules[details[0]]
            if type(module) is not ModuleType:
                raise ValueError('invalid module dictionary')
            value = vars(module)
        else:
            owner, _ = self._resolve(details[0])
            value = owner.__code__
            if _code_digest(value) != details[1]:
                raise ValueError('inlined code changed')
        self.bindings[key] = value
        return value

    def resolve_objects(self, descriptor_table, static_anchors):
        addresses, keepalive, seen = {}, [], set()
        low, high = self.image
        for offset, descriptors in static_anchors.items():
            address = low + int(offset)
            if not low <= address < high or any(id(self._resolve(d)[0]) != address for d in descriptors):
                raise ValueError('static constant identity changed')
        for name, descriptors in descriptor_table.items():
            obj, keep = self._resolve(descriptors[0])
            if any(self._resolve(alias)[0] is not obj for alias in descriptors[1:]):
                raise ValueError('constant identity changed')
            address = id(obj)
            if address in seen or low <= address < high:
                raise ValueError('relocation identities changed')
            seen.add(address)
            addresses[name] = address
            if keep:
                keepalive.append(obj)
        return addresses, tuple(keepalive)
