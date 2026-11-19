"""Local, trusted-directory object cache for the typed fork tier.

Only machine code and relocation metadata are persisted. Specialization is
speculative, so the original typed guards still check live inputs on a hit.
"""
from collections import Counter
import ctypes
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from inspect import CO_GENERATOR
import json
import marshal
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from threading import RLock
from types import BuiltinFunctionType, CodeType, FunctionType, ModuleType

import llvmlite
from llvmlite import binding

from .lower_llvm import ExecutionOwner, provider
from .symbols import CPythonSymbols


CACHE_STATS = Counter()
UNCACHEABLE = Counter()
_LINK_LOCK = RLock()
_OPTIONS = (('typed_tier', 2),)
_CONSTANT_TYPES = (str, bytes, int, float, complex, tuple, frozenset, type(None),
                   type(Ellipsis), bool, slice)
_CONSTANT_TYPE_IDS = frozenset(map(id, _CONSTANT_TYPES))
_REFERENCE_TYPES = {'function': FunctionType, 'builtin': BuiltinFunctionType, 'type': type}


def _encode(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=True).encode('ascii')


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


@lru_cache(maxsize=1)
def _build_id():
    filename = ctypes.WinDLL('kernel32', use_last_error=True).GetModuleFileNameW
    filename.argtypes = (ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint)
    filename.restype = ctypes.c_uint
    buffer = ctypes.create_unicode_buffer(32768)
    size = filename(ctypes.pythonapi._handle, buffer, len(buffer))
    if not 0 < size < len(buffer):
        raise OSError('loaded Python DLL path is unavailable')
    digest = sha256()
    for path in (Path(buffer.value), Path(provider.__file__),
                 *(Path(__file__).with_name(name) for name in (
                     'typed.py', 'typed_cache.py', 'lower_llvm.py', 'llvm_semantics.py',
                     'builder.py', 'bytecode.py', 'semantics.py', 'symbols.py'))):
        digest.update(sha256(path.read_bytes()).digest())
    digest.update(_encode((sys.version, llvmlite.__version__, binding.llvm_version_info,
                           binding.get_default_triple(), binding.get_process_triple())))
    return digest.hexdigest()


def _qualified(obj):
    kind = next((kind for kind, typ in _REFERENCE_TYPES.items() if type(obj) is typ), None)
    if kind is None:
        raise ValueError('unqualified object')
    module, name = obj.__module__, obj.__qualname__
    if type(module) is not str or type(name) is not str or '<locals>' in name.split('.'):
        raise ValueError('unqualified object')
    descriptor = ('qualified', module, name, kind)
    if _resolve_qualified(module, name, kind) is not obj:
        raise ValueError('qualified name does not bind original object')
    return descriptor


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


def _source_paths(code, descriptor):
    for index, value in enumerate(code.co_names):
        yield value, ('name', descriptor, index)
    todo = [(code.co_consts, ())]
    while todo:
        constants, prefix = todo.pop()
        for index, value in enumerate(constants):
            path = (*prefix, index)
            anchor = ('constant', descriptor, path)
            yield value, anchor
            if type(value) is tuple:
                todo.append((value, path))
            elif type(value) is CodeType:
                yield from _source_paths(value, anchor)


def _symbol(descriptor):
    return 'rpo_' + sha256(_encode(descriptor)).hexdigest()[:32]


class Relocations:
    """Collect bindings per object so concurrent compiles can use local mappings."""

    def __init__(self, plan, runtime_objects):
        self.names = {}
        self.objects = {}
        self.addresses = {}
        self.uncacheable = set()
        self.static_anchors = {}
        self.roles = {id(obj): role for role, obj in runtime_objects.items()}
        self._anchors = {}
        self._seen_plans = set()
        self._add_plan(plan, ('code',))
        self._anchors[id(plan.function.__globals__)] = [('globals',)]
        self._anchors.setdefault(id(plan.function.__builtins__), []).append(('builtins',))

    def _add_plan(self, plan, descriptor):
        if id(plan) in self._seen_plans:
            return
        self._seen_plans.add(id(plan))
        self._anchors.setdefault(id(plan.code), []).append(descriptor)
        for value, anchor in _source_paths(plan.code, descriptor):
            self._anchors.setdefault(id(value), []).append(anchor)
        for detail in plan.calls.values():
            if detail[0] != 'inline':
                continue
            _, _, sub, function = detail
            try:
                owner = _qualified(function)
                code = ('function-code', owner, _code_digest(sub.code))
            except (AttributeError, KeyError, TypeError, ValueError):
                continue
            self._add_plan(sub, code)

    def _describe(self, obj):
        if id(obj) in self.roles:
            return (('runtime', self.roles[id(obj)]),)
        if id(obj) in self._anchors:
            # All source paths that aliased this value during lowering must
            # still alias. In particular, equal constants may have different ids.
            return tuple(self._anchors[id(obj)])
        if type(obj) is CodeType:
            raise ValueError('code without a verified owner')
        if type(obj) is dict:
            for module, value in sys.modules.copy().items():
                if type(module) is str and type(value) is ModuleType and vars(value) is obj:
                    return (('module-dict', module),)
            raise ValueError('dict without a module')
        if id(type(obj)) in _CONSTANT_TYPE_IDS:
            return (('value', marshal.dumps(obj, _marshal_version(obj)).hex()),)
        return (_qualified(obj),)

    def static_anchor(self, obj, offset):
        descriptors = self._anchors.get(id(obj))
        if descriptors:
            self.static_anchors[offset] = descriptors

    def symbol(self, obj):
        address = id(obj)
        name = self.names.get(address)
        if name is not None:
            return name
        try:
            descriptors = self._describe(obj)
        except (AttributeError, KeyError, TypeError, ValueError):
            self.uncacheable.add(type(obj).__name__)
            name = 'rpotmp_%x' % address
        else:
            name = _symbol(descriptors[0])
            # Two equal synthetic constants can still be distinct objects.
            if name in self.addresses:
                self.uncacheable.add('ambiguous ' + type(obj).__name__)
                name = 'rpotmp_%x' % address
            else:
                self.objects[name] = descriptors
        self.names[address] = name
        self.addresses[name] = address
        return name


@dataclass(frozen=True)
class CachedEntry:
    execution_owner: ExecutionOwner

    @property
    def engine(self):
        return self.execution_owner.engine

    @property
    def body_address(self):
        return self.execution_owner.body_address

    @property
    def entry_offset(self):
        return self.execution_owner.entry_offset

    @property
    def abi(self):
        return self.execution_owner.abi


class NativeCache:
    def __init__(self, directory, function, code, options, image, runtime_objects, external_symbols):
        self.function = function
        self.code = code
        self.image = image
        self.runtime_objects = runtime_objects
        self.external_symbols = external_symbols
        module = function.__module__
        if module is not None and type(module) is not str:
            raise ValueError('invalid function module')
        self.key = sha256(_encode((_build_id(), module, code.co_qualname,
                                   code.co_firstlineno, _code_digest(code), options))).hexdigest()
        self.path = Path(directory) / (self.key + '.native')
        self.emissions = {}
        self.bindings = {}

    def capture(self, lowered, relocations, module, data):
        externals = sorted(value.name for value in module.global_values
                           if value.name not in relocations.addresses
                           and not value.name.startswith('llvm.')
                           and ((hasattr(value, 'is_declaration') and value.is_declaration)
                                or (hasattr(value, 'initializer') and value.initializer is None)))
        self.emissions[id(lowered)] = (relocations, externals, data)

    def write(self, entries):
        records, objects, reasons = [], [], set()
        for event, pc, lowered in entries:
            relocations, externals, data = self.emissions[id(lowered)]
            reasons.update(relocations.uncacheable)
            if not data:
                reasons.add('MCJIT object unavailable')
            records.append((event, pc, lowered.entry_offset, relocations.objects,
                            relocations.static_anchors, externals, len(data)))
            objects.append(data)
        if reasons:
            UNCACHEABLE.update(reasons)
            return
        header = _encode((self.key, records))
        payload = b'\n'.join((header, b''.join(objects)))
        temporary = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=self.path.parent, suffix='.tmp', delete=False) as file:
                temporary = Path(file.name)
                file.write(sha256(payload).digest())
                file.write(payload)
            temporary.replace(self.path)
            CACHE_STATS['written'] += 1
        except OSError:
            CACHE_STATS['write_error'] += 1
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    CACHE_STATS['cleanup_error'] += 1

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

    def _resolve_entry(self, symbols, descriptor_table, static_anchors, externals):
        addresses = {name: (self.external_symbols[name] if name in self.external_symbols
                            else symbols.resolve(name)) for name in externals}
        keepalive = []
        seen = set()
        low, high = self.image
        for offset, descriptors in static_anchors.items():
            address = low + int(offset)
            if not low <= address < high or any(id(self._resolve(d)[0]) != address for d in descriptors):
                raise ValueError('static constant identity changed')
        for name, descriptors in descriptor_table.items():
            if name != _symbol(descriptors[0]) or name in addresses:
                raise ValueError('invalid relocation symbol')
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

    def read(self):
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            CACHE_STATS['miss'] += 1
            return None
        except OSError:
            CACHE_STATS['read_error'] += 1
            return None
        try:
            entries = self._read(data)
        except (AttributeError, EOFError, LookupError, OSError, OverflowError,
                RuntimeError, TypeError, ValueError):
            CACHE_STATS['rejected'] += 1
            return None
        CACHE_STATS['hit'] += 1
        return entries

    def _read(self, data):
        payload = data[32:]
        if sha256(payload).digest() != data[:32]:
            raise ValueError('native cache checksum mismatch')
        header, objects = payload.split(b'\n', 1)
        key, entries = json.loads(header)
        if key != self.key or not entries:
            raise ValueError('native cache identity mismatch')
        symbols = CPythonSymbols()
        resolved, offsets, cursor = [], set(), 0
        generator = bool(self.code.co_flags & CO_GENERATOR)
        for event, pc, offset, descriptor_table, static_anchors, externals, size in entries:
            if (event not in ((1, 2) if generator else (1, 4))
                    or (pc is None) != (event == 1 and not generator)
                    or (event, pc) in offsets
                    or not self._valid_offset(offset)
                    or pc is not None and not self._valid_offset(pc)
                    or type(size) is not int or size <= 0 or cursor + size > len(objects)):
                raise ValueError('invalid typed entry metadata')
            offsets.add((event, pc))
            addresses, keepalive = self._resolve_entry(symbols, descriptor_table, static_anchors, externals)
            resolved.append((event, pc, offset, objects[cursor:cursor + size], addresses, keepalive))
            cursor += size
        if cursor != len(objects):
            raise ValueError('unexpected typed object data')
        return [(event, pc, _link(data, offset, addresses, keepalive))
                for event, pc, offset, data, addresses, keepalive in resolved]

    def _valid_offset(self, offset):
        return type(offset) is int and 0 <= offset < len(self.code.co_code) and offset % 2 == 0


@lru_cache(maxsize=1)
def _initialize_llvm():
    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    return binding.Target.from_default_triple()


def _link(data, offset, addresses, keepalive):
    target = _initialize_llvm().create_target_machine(opt=0)
    engine = binding.create_mcjit_compiler(binding.parse_assembly(''), target)
    obj = binding.ObjectFileRef.from_data(data)
    # The process-wide LLVM symbol map is consulted while linking the object.
    # Resolve everything first and hold the lock across publication and linking.
    with _LINK_LOCK:
        for name, address in addresses.items():
            binding.add_symbol(name, address)
        engine.add_object_file(obj)
        engine.finalize_object()
        address = engine.get_function_address('body')
    if not address:
        raise ValueError('cached typed body missing')
    owner = ExecutionOwner(None, None, engine, address, (provider, obj, data, *keepalive),
                           'frame', offset, compile_options=_OPTIONS)
    return CachedEntry(owner)
