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
from types import BuiltinFunctionType, CodeType, ModuleType
from weakref import ref

import llvmlite
from llvmlite import binding

from .lower_llvm import ExecutionOwner, provider
from .symbols import CPythonSymbols
from ._typed_cache_bindings import (
    Bindings, UncacheableConstant, _CONSTANT_TYPE_IDS, _REFERENCE_TYPES,
    _code_digest, _marshal_version, _resolve_qualified,
)


CACHE_STATS = Counter()
UNCACHEABLE = Counter()
_LINK_LOCK = RLock()
_OPTIONS = (('typed_tier', 2),)


def _encode(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=True).encode('ascii')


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
                     'typed.py', 'attr_ic.py', 'vstr.py', 'vcomplex.py', 'typed_cache.py', '_typed_cache_bindings.py', 'lower_llvm.py', 'llvm_semantics.py',
                     'builder.py', 'bytecode.py', 'semantics.py', 'symbols.py'))):
        digest.update(sha256(path.read_bytes()).digest())
    digest.update(_encode((sys.version, llvmlite.__version__, binding.llvm_version_info,
                           binding.get_default_triple(), binding.get_process_triple())))
    return digest.hexdigest()


def _qualified(obj):
    kind = next((kind for kind, typ in _REFERENCE_TYPES.items() if type(obj) is typ), None)
    if kind is None:
        raise ValueError('unqualified object')
    module = obj.__objclass__.__module__ if kind == 'method_descriptor' else obj.__module__
    name = obj.__qualname__
    if type(module) is not str or type(name) is not str or '<locals>' in name.split('.'):
        raise ValueError('unqualified object')
    descriptor = ('qualified', module, name, kind)
    if _resolve_qualified(module, name, kind) is not obj:
        raise ValueError('qualified name does not bind original object')
    return descriptor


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
        self.roles = {id(obj): role for role, obj in runtime_objects.items()
                      if role != 'collections.defaultdict'}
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
            if detail[0] not in ('inline', 'inline_method'):
                continue
            sub, function = detail[2], detail[3]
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

    def runtime_symbol(self, role, obj):
        descriptor = ('runtime', role)
        name = _symbol(descriptor)
        self.objects[name] = (descriptor,)
        self.addresses[name] = id(obj)
        return name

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


class NativeCache(Bindings):
    def __init__(self, directory, function, code, options, image, runtime_objects, external_symbols):
        super().__init__(function, code, image, runtime_objects)
        self.external_symbols = external_symbols
        module = function.__module__
        if module is not None and type(module) is not str:
            raise ValueError('invalid function module')
        self.key = sha256(_encode((_build_id(), module, code.co_qualname,
                                   code.co_firstlineno, _code_digest(code), options))).hexdigest()
        self.path = Path(directory) / (self.key + '.native')
        self.emissions = {}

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

    def _resolve_entry(self, symbols, descriptor_table, static_anchors, externals):
        addresses = {name: (self.external_symbols[name] if name in self.external_symbols
                            else symbols.resolve(name)) for name in externals}
        if any(name != _symbol(descriptors[0]) or name in addresses
               for name, descriptors in descriptor_table.items()):
            raise ValueError('invalid relocation symbol')
        objects, keepalive = self.resolve_objects(descriptor_table, static_anchors)
        addresses.update(objects)
        return addresses, keepalive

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

    def object_records(self, data):
        payload = data[32:]
        if sha256(payload).digest() != data[:32]:
            raise ValueError('native cache checksum mismatch')
        header, objects = payload.split(b'\n', 1)
        key, entries = json.loads(header)
        if key != self.key or not entries:
            raise ValueError('native cache identity mismatch')
        records, offsets, cursor = [], set(), 0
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
            records.append((event, pc, offset, objects[cursor:cursor + size],
                            descriptor_table, static_anchors, externals))
            cursor += size
        if cursor != len(objects):
            raise ValueError('unexpected typed object data')
        return records

    def _read(self, data):
        symbols = CPythonSymbols()
        resolved = []
        for event, pc, offset, obj, descriptors, static, externals in self.object_records(data):
            addresses, keepalive = self._resolve_entry(symbols, descriptors, static, externals)
            resolved.append((event, pc, offset, obj, addresses, keepalive))
        return [(event, pc, _link(obj, offset, addresses, keepalive))
                for event, pc, offset, obj, addresses, keepalive in resolved]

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


# A native generator pays an entry and an exit on every resume. A step of
# 10 instructions (a generator expression feeding max) measured about 31 ns
# slower per resume than the interpreter, so shorter steps stay interpreted.
_GENERATOR_MIN_STEP = 16


def _generator_step(code):
    """Instructions executed per resume: the innermost loop around each yield."""
    from dis import get_instructions

    ops = tuple(get_instructions(code))
    loops = tuple((op.argval, op.offset) for op in ops if op.opname.startswith('JUMP_BACKWARD'))
    steps = []
    for op in ops:
        if op.opname != 'YIELD_VALUE':
            continue
        around = [loop for loop in loops if loop[0] <= op.offset < loop[1]]
        if not around:
            return None
        start, end = max(around)
        steps.append(sum(1 for other in ops if start <= other.offset <= end))
    return min(steps) if steps else None


class TrainingRun:
    """Observe repeated starts, generator resumes and backward jumps."""

    _HOT = 8

    def __init__(self):
        self._counts = {}
        self._tool = None

    def __enter__(self):
        if self._tool is not None:
            raise RuntimeError('typed cache training is already active')
        monitor = sys.monitoring
        self._tool = next((tool for tool in range(5, -1, -1)
                           if monitor.get_tool(tool) is None), None)
        if self._tool is None:
            raise RuntimeError('typed cache training needs a free sys.monitoring tool')
        monitor.use_tool_id(self._tool, 'typed cache training')
        events = monitor.events
        try:
            monitor.register_callback(self._tool, events.PY_START, self._start)
            monitor.register_callback(self._tool, events.PY_RESUME, self._resume)
            monitor.register_callback(self._tool, events.JUMP, self._jump)
            monitor.set_events(self._tool, events.PY_START | events.PY_RESUME | events.JUMP)
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        monitor = sys.monitoring
        monitor.clear_tool_id(self._tool)
        monitor.free_tool_id(self._tool)
        self._tool = None

    def _record(self, code, event, offset):
        identity = id(code)
        record = self._counts.get(identity)
        if record is None or record[0]() is not code:
            record = self._counts[identity] = (ref(code), {})
        entries = record[1]
        key = event, offset
        count = entries.get(key, 0) + 1
        entries[key] = count
        if count >= self._HOT:
            return sys.monitoring.DISABLE

    def _start(self, code, offset):
        return self._record(code, 1, offset if code.co_flags & CO_GENERATOR else None)

    def _resume(self, code, offset):
        return self._record(code, 2, offset)

    def _jump(self, code, offset, destination):
        if destination < offset:
            return self._record(code, 4, offset)
        return sys.monitoring.DISABLE

    def publish(self, names, directory, *, modules=None, feedback=None):
        """Compile and publish feedback observed during the completed run."""
        from dis import get_instructions
        from tempfile import TemporaryDirectory
        from . import typed, typed_loader as loader

        if self._tool is not None:
            raise RuntimeError('stop cache training before publishing')
        result = dict(compiled=0, declined=0, published=0)
        if loader._runtime() is None:
            return result

        def hot_entries(code):
            record = self._counts.get(id(code))
            if record is None or record[0]() is not code:
                return set()
            hot = {entry for entry, count in record[1].items() if count >= self._HOT}
            # The direct guarded ratio leaf is selected by source shape in
            # the emitter. A specialized method lookup marks it as trained.
            if not hot:
                return hot
            specialization = feedback.get(id(code), {}) if feedback is not None else {}
            for op in get_instructions(code, adaptive=feedback is None):
                opname = specialization.get(op.offset, op.opname)
                if (typed._uses_adaptive_type(opname)
                        or (opname == 'LOAD_ATTR_METHOD_NO_DICT' and op.argval == 'as_integer_ratio')):
                    return hot
            return set()

        # Never read an object from an earlier, potentially cold, compile.
        with TemporaryDirectory(prefix='typed-training-') as objects:
            for name in dict.fromkeys(names):
                module = (sys.modules if modules is None else modules).get(name)
                if type(module) is not ModuleType:
                    # Replace stale output without importing an unused target.
                    module = ModuleType(name)
                selection = {}
                for function in loader._functions(module):
                    root = function.__code__
                    codes = [((), root), *loader._nested_codes(root)]
                    observed = {id(code): hot_entries(code) for _, code in codes}
                    observed = {key: hot for key, hot in observed.items() if hot}
                    for _, code in codes:
                        step = _generator_step(code) if code.co_flags & CO_GENERATOR else None
                        if id(code) in observed and step is not None and step < _GENERATOR_MIN_STEP:
                            del observed[id(code)]
                    if not observed:
                        continue
                    generators = any(id(code) in observed and code.co_flags & CO_GENERATOR
                                     for _, code in codes)
                    try:
                        typed.compile_typed(function, install=False, generators=generators,
                                            cache=objects, _observed=observed, _feedback=feedback)
                    except typed.UnsupportedBytecode:
                        result['declined'] += 1
                    else:
                        selection.update(observed)
                        result['compiled'] += 1
                result['published'] += publish_module(module, directory, generators=True,
                                                      entries=selection, object_directory=objects)
        return result


def publish_module(module, directory, *, generators=False, entries=None,
                   object_directory=None):
    """Publish lazy entries from the module's previously compiled cache objects.

    Call compile_typed(..., cache=directory) first, with install=False for
    offline preparation. An unsupported object is left with its ordinary
    interpreter behavior. The module file replaces the previous index and
    payload together, so a reader sees one complete artifact.
    """
    from struct import error as StructError
    from . import typed, typed_loader as loader
    from ._typed_image import prepare_image

    if type(module) is not ModuleType or type(module.__name__) is not str:
        raise TypeError('a Python module is required')
    runtime = loader._runtime()
    if runtime is None or not typed._on_fork():
        return 0

    objects = directory if object_directory is None else object_directory
    index, payloads, position = {}, [], 0
    for function in loader._functions(module):
        root = function.__code__
        codes = [((), root)]
        codes.extend((p, c) for p, c in loader._nested_codes(root)
                     if generators or not (c.co_flags & CO_GENERATOR))
        groups = []
        for code_path, code in codes:
            selected = None if entries is None else entries.get(id(code))
            if entries is not None and not selected:
                continue
            options = (True,) if code.co_flags & CO_GENERATOR else ((False, True) if generators else (False,))
            if options == (True,) and not generators:
                continue
            records = None
            for enable_generators in options:
                native = typed._cache_for(objects, function, code, enable_generators)
                if native is None:
                    continue
                try:
                    records = native.object_records(native.path.read_bytes())
                except loader._REJECT:
                    continue
                break
            if records is None:
                continue

            image_entries = []
            payload_records = {}
            direct = False
            for event, pc, offset, obj, descriptors, static, externals in records:
                if selected is not None and (event, pc) not in selected:
                    continue
                try:
                    if (set(descriptors).intersection(externals)
                            or any(name != _symbol(aliases[0]) for name, aliases in descriptors.items())):
                        raise ValueError('invalid typed cache relocation symbol')
                    functions, image = prepare_image(obj, set(descriptors).union(externals))
                except (LookupError, OverflowError, StructError, ValueError):
                    UNCACHEABLE['unsupported lazy image'] += 1
                    continue
                direct = (not code_path and len(records) == 1 and event == 1 and pc is None
                          and 'typed_leaf_entry' in functions)
                address = functions['typed_leaf_entry' if direct else 'body']
                # Validate only bindings actually referenced by the normalized object.
                used = image[-1]
                bindings = {name: descriptors[name] for name in used if name in descriptors}
                builtins = {}
                try:
                    for aliases in bindings.values():
                        for descriptor in aliases:
                            if descriptor[0] == 'runtime':
                                role = descriptor[1]
                                obj = native.runtime_objects[role]
                                if type(obj) is BuiltinFunctionType:
                                    builtins[role] = runtime[0].cache_builtin_identity(obj)
                except (KeyError, OSError, ValueError):
                    UNCACHEABLE['unavailable builtin implementation'] += 1
                    continue
                data = marshal.dumps((address, *image, bindings, static, builtins))
                # Reuse the bytes only when the full image and all bindings
                # match. Each jump still has independent lazy dispatch state.
                record = payload_records.get(data)
                if record is None:
                    record = position, len(data), runtime[0].cache_payload_digest(data)
                    payload_records[data] = record
                    payloads.append(data)
                    position += len(data)
                image_entries.append((event, offset if pc is None else pc, record))
            if image_entries:
                groups.append((code_path, _code_digest(code), tuple(image_entries), direct))
        if groups:
            index[loader._selector(root)] = (_code_digest(root), tuple(groups))

    signature = runtime[2] if entries is None else (*runtime[2], loader._TRAINED)
    header = marshal.dumps((signature, module.__name__, position, index))
    output = Path(loader._module_path(directory, module.__name__))
    temporary = None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=output.parent, suffix='.tmp', delete=False) as file:
            temporary = Path(file.name)
            file.write(len(header).to_bytes(4, 'little'))
            file.write(sha256(header).digest())
            file.write(header)
            file.writelines(payloads)
        for attempt in range(5):
            try:
                temporary.replace(output)
            except OSError as error:
                if getattr(error, 'winerror', None) not in (5, 32) or attempt == 4:
                    raise
                # A Windows reader may still be taking its short snapshot.
                from time import sleep
                sleep(0.01)
            else:
                break
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return sum(len(groups) for _, groups in index.values())
