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
from types import BuiltinFunctionType, CodeType, FunctionType, MethodDescriptorType, ModuleType
from weakref import ref

from .._instruction_stream import has_defaults
from ._adaptive import _GENERATOR_MIN_STEP, _generator_step, has_training_entry, has_type_evidence
from ._typed_cache_bindings import (
    Bindings, UncacheableConstant, _CONSTANT_TYPE_IDS, _REFERENCE_TYPES,
    _code_digest, _marshal_version, _resolve_qualified,
)

try:
    from ._fork_entry_native import lowering_digest as _lowering_digest
except ImportError:
    _lowering_digest = _code_digest


CACHE_STATS = Counter()
UNCACHEABLE = Counter()
_LINK_LOCK = RLock()
_OPTIONS = (('typed_tier', 2),)


def _encode(value):
    return json.dumps(value, separators=(',', ':'), ensure_ascii=True).encode('ascii')


@lru_cache(maxsize=1)
def _build_id():
    import llvmlite
    from llvmlite import binding
    from .. import _source_frames_native as provider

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
                     '_adaptive.py', '_typed_config.py',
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


def _rebase_descriptor(descriptor, source, destination):
    # None denotes the owning module in a portable record. Only rewrite
    # owner slots, never a matching attribute, literal or foreign binding.
    role = descriptor[0]
    if role in ('qualified', 'module-dict') and descriptor[1] == source:
        return [role, destination, *descriptor[2:]]
    if role in ('function-code', 'name', 'constant'):
        return [role, _rebase_descriptor(descriptor[1], source, destination), *descriptor[2:]]
    return descriptor


def _rebase_table(table, source, destination):
    return {name: [_rebase_descriptor(d, source, destination) for d in aliases]
            for name, aliases in table.items()}


def _symbol(descriptor, module=None):
    if type(module) is str:
        descriptor = _rebase_descriptor(descriptor, module, None)
    return 'rpo_' + sha256(_encode(descriptor)).hexdigest()[:32]


class Relocations:
    """Collect bindings per object so concurrent compiles can use local mappings."""

    def __init__(self, plan, runtime_objects, *, local_module=None):
        self.local_module = local_module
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
            name = _symbol(descriptors[0], self.local_module)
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
    execution_owner: object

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
    object_only = False

    def __init__(self, directory, function, code, options, image, runtime_objects, external_symbols):
        super().__init__(function, code, image, runtime_objects)
        self.external_symbols = external_symbols
        module = function.__module__
        if module is not None and type(module) is not str:
            raise ValueError('invalid function module')
        self.training = directory if isinstance(directory, _TrainingObjects) else None
        self.local_module = module if self.training else None
        # Trusted JIT caches retain absolute ownership. Only the trainer
        # emits relative labels and can validate a new owning namespace.
        if self.training:
            identity = (None, None, _lowering_digest(code))
        else:
            identity = (module, code.co_qualname, _code_digest(code))
        self.key = sha256(_encode((_build_id(), *identity, options))).hexdigest()
        self.path = None if self.training else Path(directory) / (self.key + '.native')
        self.emissions = {}

    def capture(self, lowered, relocations, module, data):
        externals = sorted(value.name for value in module.global_values
                           if value.name not in relocations.addresses
                           and not value.name.startswith('llvm.')
                           and ((hasattr(value, 'is_declaration') and value.is_declaration)
                                or (hasattr(value, 'initializer') and value.initializer is None)))
        self.emissions[id(lowered)] = (relocations, externals, data)

    def loop_entry(self, lowered, offset):
        """Give a shared offline body its own header in the entry table."""
        if lowered.entry_offset == offset:
            return lowered
        from dataclasses import replace
        entry = replace(lowered, entry_offset=offset)
        self.emissions[id(entry)] = self.emissions[id(lowered)]
        return entry

    def write(self, entries):
        records, objects, reasons = [], [], set()
        for event, pc, lowered in entries:
            relocations, externals, data = self.emissions[id(lowered)]
            reasons.update(relocations.uncacheable)
            if not data:
                reasons.add('MCJIT object unavailable')
            descriptors, static = relocations.objects, relocations.static_anchors
            if self.local_module is not None:
                descriptors = _rebase_table(descriptors, self.local_module, None)
                static = _rebase_table(static, self.local_module, None)
            records.append((event, pc, lowered.entry_offset, descriptors, static, externals, len(data)))
            objects.append(data)
        if reasons:
            UNCACHEABLE.update(reasons)
            return
        header = _encode((self.key, records))
        if self.training is not None:
            # Keep the objects separate. The protected metadata authenticates
            # their ordered digests, so there is no intermediate .native file.
            self.emissions.clear()
            self.training.capture(self, header, objects)
            return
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
        return self.entry_records(header, objects)

    def entry_records(self, header, objects):
        """Validate either a packed JIT payload or individually verified objects."""
        key, entries = json.loads(header)
        if key != self.key or not entries:
            raise ValueError('native cache identity mismatch')
        packed = type(objects) is bytes
        records, offsets, cursor = [], set(), 0
        generator = bool(self.code.co_flags & CO_GENERATOR)
        for event, pc, offset, descriptor_table, static_anchors, externals, size in entries:
            if (event not in ((1, 2) if generator else (1, 4))
                    or (pc is None) != (event == 1 and not generator)
                    or (event, pc) in offsets
                    or not self._valid_offset(offset)
                    or pc is not None and not self._valid_offset(pc)
                    or type(size) is not int or size <= 0):
                raise ValueError('invalid typed entry metadata')
            offsets.add((event, pc))
            obj = objects[cursor:cursor + size] if packed else objects[cursor]
            if type(obj) is not bytes or len(obj) != size:
                raise ValueError('invalid typed object length')
            if self.local_module is not None:
                descriptor_table = _rebase_table(descriptor_table, None, self.local_module)
                static_anchors = _rebase_table(static_anchors, None, self.local_module)
            if (descriptor_table.keys() & set(externals)
                    or any(name != _symbol(aliases[0], self.local_module)
                           for name, aliases in descriptor_table.items())):
                raise ValueError('invalid typed cache relocation symbol')
            records.append((event, pc, offset, obj, descriptor_table, static_anchors, externals))
            cursor += size if packed else 1
        if cursor != len(objects):
            raise ValueError('unexpected typed object data')
        return records

    def _read(self, data):
        from .symbols import CPythonSymbols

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
    from llvmlite import binding

    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    return binding.Target.from_default_triple()


def _link(data, offset, addresses, keepalive):
    from llvmlite import binding
    from .lower_llvm import ExecutionOwner, provider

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


class _TrainingProfiles:
    """Describe the worker's reachable specialization inputs without process addresses."""

    def __init__(self, feedback):
        self.feedback = feedback
        self.hints = {}
        self.nodes = {}
        for key, value in feedback.items():
            if type(key) is tuple:
                kind, owner, offset = key
                self.hints.setdefault(owner, []).append((kind, offset, value))

    def _node(self, function, code, root):
        from .._instruction_stream import instructions

        scope = function.__globals__
        key = id(scope), id(code), root
        if key not in self.nodes:
            # co_names also includes attribute names. Only actual global reads
            # can make a same-named module binding a dependency.
            names = dict.fromkeys(value for _, op, _, value in instructions(code)
                                  if op == 'LOAD_GLOBAL')
            edges = [('global', name, scope[name]) for name in names if name in scope]
            edges.extend(sorted(self.hints.get(id(code), ()), key=lambda item: item[:2]))
            observations = tuple(sorted(self.feedback[id(code)].items()))
            digest = _lowering_digest(code) if root else _code_digest(code)
            self.nodes[key] = digest, observations, edges
        return self.nodes[key]

    def describe(self, function, code):
        # Number targets in traversal order, so recursion terminates and two
        # references to the same callable stay distinguishable from two copies.
        queue = [(function, code)]
        indices = {(id(function), id(code)): 0}
        nodes = []
        for owner, body in queue:
            digest, observations, edges = self._node(owner, body, not nodes)
            targets = []
            for kind, site, target in edges:
                if type(target) is FunctionType:
                    if (target.__globals__ is not function.__globals__
                            or type(target.__module__) not in (str, type(None))
                            or target.__module__ != function.__module__ or has_defaults(target)
                            or target.__closure__):
                        raise ValueError('unsupported training scope')
                    pair = id(target), id(target.__code__)
                    if pair not in indices:
                        indices[pair] = len(queue)
                        queue.append((target, target.__code__))
                    identity = ('function', target.__qualname__, indices[pair])
                elif target is None and kind == 'global':
                    # The snapshot substitutes None for opaque globals. The
                    # emitted global load reads the current value on each call.
                    identity = ('live',)
                elif type(target) is ModuleType and target is sys.modules.get('math'):
                    identity = ('module', 'math')
                elif (type(target) is BuiltinFunctionType or type(target) is MethodDescriptorType
                      or type(target) is type and target.__module__ == 'builtins'):
                    identity = _qualified(target)
                else:
                    raise ValueError('unsupported training binding')
                targets.append((kind, site, identity))
            nodes.append((digest, observations, tuple(targets)))
        return tuple(nodes)


class _LLVMObjects:
    """Reuse an offline backend result only for the exact LLVM input.

    Different feedback can miss the profile cache yet emit identical IR.
    The caller still captures its own relocation descriptors and entry PCs.
    """

    def __init__(self, cache):
        self.recent = {}
        self.verified = {}
        self.store = None
        if cache is not None:
            from .._stencil_cache import ProtectedRecords
            self.root = Path(cache.root).parent / "llvm-objects-v2"
            stamp = sha256(b'llvm-objects-v2' + cache.entropy).digest()
            self.store = ProtectedRecords(cache.adapter, stamp)
            self.inputs = ProtectedRecords(cache.adapter, sha256(b'ir-inputs' + stamp).digest())

    def key(self, source, cpu, features, level):
        digest = sha256(_encode((_build_id(), cpu, features, level)))
        digest.update(source.encode('utf-8'))
        return digest.digest()

    def _remember(self, key, obj):
        if len(self.recent) >= 64:
            del self.recent[next(iter(self.recent))]
        self.recent[key] = obj

    def object_bytes(self, digest):
        """Resolve an authenticated reference from either lookup index."""
        if type(digest) is not bytes or len(digest) != 32:
            raise ValueError('invalid object reference')
        if digest in self.verified:
            return self.verified[digest]
        obj, = self.store.read(self.root / (digest.hex() + '.rpi'), digest)
        if type(obj) is not bytes or not obj or sha256(obj).digest() != digest:
            raise ValueError('LLVM object checksum mismatch')
        # Share the immutable bytes already held by the module's entries.
        self.verified[digest] = obj
        return obj

    def lookup(self, key):
        from . import typed_loader

        obj = self.recent.get(key)
        if obj is not None:
            CACHE_STATS['llvm_local_hit'] += 1
            return obj
        if self.store is not None:
            try:
                digest, = self.inputs.read(self.root / (key.hex() + '.rpk'), key)
                obj = self.object_bytes(digest)
            except typed_loader._REJECT:
                return None
            self._remember(key, obj)
            CACHE_STATS['llvm_shared_hit'] += 1
            return obj

    def save(self, key, obj):
        from . import typed_loader

        CACHE_STATS['llvm_emitted'] += 1
        self._remember(key, obj)
        if self.store is not None:
            # Different LLVM inputs can optimize to identical bytes. Reuse a
            # verified payload even when the exact input key is new.
            digest = sha256(obj).digest()
            try:
                self.object_bytes(digest)
            except typed_loader._REJECT:
                self.store.stage(self.root / (digest.hex() + '.rpi'), digest, (obj,))
                self.verified[digest] = obj
            self.inputs.stage(self.root / (key.hex() + '.rpk'), key, (digest,))

    def flush(self):
        # Publish bytes before references. A concurrent reader or a failed
        # write can only observe a miss, which goes back through lowering.
        self.verified.clear()
        CACHE_STATS['llvm_written'] += self.store.flush()
        CACHE_STATS['llvm_indexed'] += self.inputs.flush()


def _host_cpu():
    from llvmlite import binding

    return binding.get_host_cpu_name()


def _native_cache(directory, function, code, generators, settings, image, externals):
    from ._typed_config import _runtime_objects

    options = (settings['LOOP_ENTRIES'], settings['START_MIN_OPS'], settings['ENTRY_BUDGET'],
               generators, settings['SHADOW_MAX_LISTS'], settings['SHADOW_MAX_ITEMS'],
               settings['SHADOW_ARENA'], _host_cpu())
    try:
        return NativeCache(directory, function, code, options, image, _runtime_objects(), externals)
    except UncacheableConstant as error:
        UNCACHEABLE['code constant: ' + str(error)] += 1
        CACHE_STATS['unavailable'] += 1
        return None
    except (OSError, TypeError, ValueError) as error:
        UNCACHEABLE['cache identity: ' + type(error).__name__] += 1
        CACHE_STATS['unavailable'] += 1
        return None


def _training_cache(directory, function, code, generators, image):
    # A live compiler may have tracing enabled or non-default entry limits.
    # Use its normal eligibility checks and settings whenever it is present.
    if __package__ + '.typed' in sys.modules:
        from . import typed
        return typed._cache_for(directory, function, code, generators)

    from . import _typed_config as config
    if not config._on_fork() or not image[0]:
        return None
    # A training hit only validates object identities and builds a lazy image.
    # No process symbol addresses are consumed until JIT linking.
    return _native_cache(directory, function, code, generators, vars(config), image, {})


class _TrainingObjects:
    """Module-local objects, optionally backed by a shared profile store."""

    def __init__(self, cache, feedback):
        self.llvm = _LLVMObjects(cache)
        # Verified graphs are shared only during this publication. They
        # retain function identities and must never enter the object store.
        self.graphs = {}
        self.prepared = {}
        self.snapshots = {}
        self.pending = {}
        self.store = None
        if cache is None:
            return
        from .._stencil_cache import ProtectedRecords

        self.root = Path(cache.root).parent / "trained-objects-v2"
        self.stamp = sha256(b'trained-objects-v2' + cache.entropy).digest()
        self.store = ProtectedRecords(cache.adapter, self.stamp)
        self.profiles = _TrainingProfiles(feedback)

    def prepare(self, function, codes, observed, generators, selection, image):
        from . import typed_loader

        self.pending.clear()
        name = function.__module__
        owner = sys.modules.get(name) if type(name) is str else None
        if type(owner) is not ModuleType or vars(owner) is not function.__globals__:
            return
        for path, code in codes:
            key = id(code)
            if key not in observed:
                continue
            try:
                profile = self.profiles.describe(function, code)
            except typed_loader._REJECT:
                continue
            gen = bool(code.co_flags & CO_GENERATOR) if path else generators
            native = _training_cache(self, function, code, gen, image)
            if native is None:
                continue
            facts = (self.stamp, native.key, sorted(observed[key]), profile)
            token = sha256(marshal.dumps(facts, 2, allow_code=False)).digest()
            try:
                # A token can serve many functions. Reuse only the wire data,
                # then validate the entries and bindings for this exact owner.
                snapshot = self.snapshots.get(token)
                if snapshot is None:
                    source = self.root / (token.hex() + ".rpo")
                    header, *refs = self.store.read(source, token)
                    if not refs or len(refs) > len(observed[key]):
                        raise ValueError('invalid trained object count')
                    snapshot = header, tuple(self.llvm.object_bytes(digest) for digest in refs)
                header, objects = snapshot
                records = native.entry_records(header, objects)
                for event, pc, _, _, descriptors, static, _ in records:
                    if (event, pc) not in observed[key]:
                        raise ValueError("unobserved trained entry")
                    native.resolve_objects(descriptors, static)
            except typed_loader._REJECT:
                self.pending[id(function), key] = native.key, token
            else:
                self.snapshots[token] = snapshot
                self.prepared[id(function), key] = native, records
                selection[key] = observed.pop(key)
                CACHE_STATS['trained_hit'] += 1

    def capture(self, native, header, objects):
        from . import typed_loader

        key = id(native.function), id(native.code)
        try:
            records = native.entry_records(header, objects)
        except typed_loader._REJECT:
            return
        self.prepared[key] = native, records
        pending = self.pending.pop(key, None)
        if pending is not None and native.key == pending[0]:
            _, token = pending
            refs = tuple(sha256(obj).digest() for obj in objects)
            self.store.stage(self.root / (token.hex() + ".rpo"), token, (header, *refs))
            self.snapshots[token] = header, tuple(objects)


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

    def publish(self, names, directory, *, modules=None, feedback=None, shared=None, sink=None):
        """Compile and publish feedback observed during the completed run."""
        from .._instruction_stream import instructions
        from . import typed_loader as loader

        if self._tool is not None:
            raise RuntimeError('stop cache training before publishing')
        result = dict(compiled=0, declined=0, published=0)
        runtime = loader._runtime()
        if runtime is None:
            return result

        def hot_entries(code):
            record = self._counts.get(id(code))
            if record is None or record[0]() is not code:
                return set()
            hot = {entry for entry, count in record[1].items() if count >= self._HOT}
            if not has_training_entry(code, hot):
                return set()
            if feedback is None:
                from dis import get_instructions
                names = (op.opname for op in get_instructions(code, adaptive=True))
            else:
                specialization = feedback.get(id(code), {})
                names = (specialization.get(offset, op) for offset, op, _, _ in instructions(code))
            return hot if has_type_evidence(names) else set()

        # Keep untrained and profile-specific objects in separate namespaces.
        cache = None
        if shared and feedback is not None:
            from .._stencil_cache import open_cache
            cache = open_cache(runtime[0], shared)
        objects = _TrainingObjects(cache, feedback)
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
                if not observed:
                    continue
                generators = any(id(code) in observed and code.co_flags & CO_GENERATOR
                                 for _, code in codes)
                if objects.store:
                    objects.prepare(function, codes, observed, generators, selection, runtime[3])
                    if not observed:
                        continue
                from . import typed
                try:
                    typed.compile_typed(function, install=False, generators=generators,
                                        cache=objects, _observed=observed, _feedback=feedback,
                                        _objects_only=True)
                except typed.UnsupportedBytecode:
                    result['declined'] += 1
                else:
                    selection.update(observed)
                    result['compiled'] += 1
            result['published'] += publish_module(
                module, directory, generators=True, entries=selection, object_directory=objects, sink=sink)
            objects.prepared.clear()
            objects.snapshots.clear()
            if objects.store:
                objects.llvm.flush()
                CACHE_STATS['trained_written'] += objects.store.flush()
        return result


def publish_module(module, directory, *, generators=False, entries=None,
                   object_directory=None, sink=None):
    """Publish lazy entries from the module's previously compiled cache objects.

    Call compile_typed(..., cache=directory) first, with install=False for
    offline preparation. An unsupported object is left with its ordinary
    interpreter behavior. The module file replaces the previous index and
    payload together, so a reader sees one complete artifact.
    """
    from struct import error as StructError
    from . import typed_loader as loader
    from ._typed_config import _on_fork
    from ._typed_image import prepare_image

    if type(module) is not ModuleType or type(module.__name__) is not str:
        raise TypeError('a Python module is required')
    runtime = loader._runtime()
    if runtime is None or not _on_fork():
        return 0

    objects = directory if object_directory is None else object_directory
    index, payloads, position = {}, [], 0
    # Entries link independently against their own frames. Only their
    # immutable wire image may be shared across functions in this module.
    payload_records = {}
    # The ELF reader depends only on the object and its declared external
    # symbols. Binding validation and entry selection still run per owner.
    prepare_once = lru_cache(maxsize=32)(prepare_image)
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
            # The trainer already validated the relocations. Pass those exact
            # records to the image builder without writing another object file.
            if isinstance(objects, _TrainingObjects):
                prepared = objects.prepared.get((id(function), id(code)))
                if prepared is None:
                    continue
                native, records = prepared
            else:
                from . import typed
                for enable_generators in options:
                    native = typed._cache_for(objects, function, code, enable_generators)
                    if native is None:
                        continue
                    try:
                        records = native.object_records(native.path.read_bytes())
                    except loader._REJECT:
                        continue
                    break
                else:
                    continue

            image_entries = []
            direct = False
            for event, pc, offset, obj, descriptors, static, externals in records:
                if selected is not None and (event, pc) not in selected:
                    continue
                try:
                    functions, image = prepare_once(obj, frozenset(descriptors).union(externals))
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
    prefix = len(header).to_bytes(4, 'little') + sha256(header).digest() + header
    count = sum(len(groups) for _, groups in index.values())
    if sink is not None:
        if count:
            sink(b''.join([prefix, *payloads]))
        return count
    output = Path(loader._module_path(directory, module.__name__))
    temporary = None
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=output.parent, suffix='.tmp', delete=False) as file:
            temporary = Path(file.name)
            file.write(prefix)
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
    return count
