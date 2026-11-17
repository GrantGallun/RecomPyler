"""Experimental copy-and-patch T1: strict read-only borrowed return plans.

Classification, IR construction, copying and patching are all runtime work.
Unsupported functions stay in CPython. This module never imports an LLVM API.
It does not participate in default admission until whole-program gates pass.
"""
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import struct
import sys
from types import FunctionType, MappingProxyType
import weakref

from .copy_patch import Hole, Stencil, Symbol, _Record


# CPython 3.14.4 opcode_ids.h. Public opcode/dis tables are mutable and cannot
# authenticate machine semantics. Packs and this decoder fail closed by build.
_LOAD_OPS = MappingProxyType({84: 'arg', 86: 'arg', 82: 'const', 94: 'small_int'})
_CACHED_INTEGER_OPS = MappingProxyType({0:'cached_add',10:'cached_sub',5:'cached_mul'})
_CACHED_INTEGER_NAMES = frozenset(_CACHED_INTEGER_OPS.values())


class Unsupported(ValueError):
    """The small initial T1 proof does not cover this source shape."""


class Step(_Record):
    __slots__ = ('name', 'operand', 'label', 'target')
    _fields = __slots__
    __match_args__ = _fields
    name: str
    operand: int
    label: int | None
    target: int | None

    def __init__(self, name, operand=0, label=None, target=None):
        object.__setattr__(self, 'name', name)
        object.__setattr__(self, 'operand', operand)
        object.__setattr__(self, 'label', label)
        object.__setattr__(self, 'target', target)


class Plan(_Record):
    __slots__ = ('source', 'operations', 'bytecodes')
    _fields = __slots__
    __match_args__ = _fields
    source: weakref.ReferenceType
    operations: tuple[Step, ...]
    bytecodes: int

    def __init__(self, source, operations, bytecodes):
        object.__setattr__(self, 'source', source)
        object.__setattr__(self, 'operations', operations)
        object.__setattr__(self, 'bytecodes', bytecodes)


def _classify_linear(function):
    """Linear complete classification; never calls the target or user protocols."""
    if type(function) is not FunctionType:
        raise Unsupported('exact Python function required')
    code = function.__code__
    if (code.co_flags & (0x04 | 0x08 | 0x20 | 0x80 | 0x200) or
        code.co_flags & 3 != 3 or code.co_kwonlyargcount or code.co_cellvars or
        code.co_freevars or code.co_exceptiontable or code.co_nlocals != code.co_argcount):
        raise Unsupported('unproved call/local shape')
    # Numeric opcodes belong to the exact 3.14 runtime to which packs are bound.
    if sys.version_info[:3] != (3, 14, 4):
        raise Unsupported('CPython 3.14.4 required')
    resume, nop, extended = 128, 27, 69
    loads = _LOAD_OPS
    ret, attr, binary, paired_args, global_load = 35, 80, 44, 87, 92
    body = code.co_code
    operations = [Step('entry', code.co_argcount)]
    value_loaded = returned = started = False
    argument = extra_words = logical_bytecodes = position = 0
    cache_body = None
    pending_index = None
    while position < len(body):
        if cache_body is not None:
            end = position + len(cache_body)
            if body[position:end] != cache_body: raise Unsupported('noncanonical inline cache')
            position = end
            cache_body = None
            continue
        opcode, low = body[position], body[position+1]
        position += 2
        logical_bytecodes += 1
        if returned:
            raise Unsupported('instructions after return')
        argument = (argument << 8) | low
        if opcode == extended:
            extra_words += 1
            if extra_words > 3: raise Unsupported('oversized operand')
            continue
        if not started:
            if opcode != resume or argument or position != 2:
                raise Unsupported('initial RESUME 0 required')
            started = True
        elif opcode == nop and not argument:
            pass
        elif opcode == global_load and not value_loaded:
            index = argument >> 1
            if argument & 1 or index >= len(code.co_names) or type(code.co_names[index]) is not str:
                raise Unsupported('unproved global name or call marker')
            operations.append(Step('global', index))
            value_loaded = True
            cache_body = b'\0' * 8
        elif opcode == paired_args and not value_loaded:
            first, second = argument >> 4, argument & 15
            if argument > 255 or first >= code.co_argcount or second >= code.co_argcount:
                raise Unsupported('paired argument outside source')
            operations.extend((Step('arg', first), Step('arg', second)))
            value_loaded = True
            pending_index = True
        elif opcode in loads and not value_loaded:
            name = loads[opcode]
            bound = code.co_argcount if name == 'arg' else 256 if name == 'small_int' else len(code.co_consts)
            if not 0 <= argument < bound: raise Unsupported('operand outside source')
            operations.append(Step(name, argument))
            value_loaded = True
        elif opcode in loads and value_loaded and pending_index is None:
            name = loads[opcode]
            if name == 'arg':
                if argument >= code.co_argcount: raise Unsupported('argument outside source')
                operations.append(Step('arg', argument))
                pending_index = True
                argument = extra_words = 0
                continue
            if name == 'small_int' and 0 <= argument < 256:
                key = argument
            elif name == 'const' and argument < len(code.co_consts):
                key = code.co_consts[argument]
            else:
                raise Unsupported('constant integer index required')
            if type(key) is not int or not -sys.maxsize-1 <= key <= sys.maxsize:
                raise Unsupported('exact ssize_t index required')
            # Copy bits: a compilation must not extend the source constant's life.
            pending_load_name, pending_load_argument = name, argument
            pending_index = struct.unpack('<Q', struct.pack('<q', key))[0]
        elif opcode == binary and argument in _CACHED_INTEGER_OPS and pending_index is not None:
            if pending_index is not True:
                operations.append(Step(pending_load_name, pending_load_argument))
            operations.append(Step(_CACHED_INTEGER_OPS[argument]))
            pending_index = None
            cache_body = b'\0' * 10
        elif opcode == binary and argument == 26 and pending_index is not None:
            operations.append(Step('index') if pending_index is True else Step('index_const', pending_index))
            pending_index = None
            cache_body = b'\0' * 10
        elif opcode == attr and value_loaded and pending_index is None:
            index = argument >> 1
            if argument & 1 or index >= len(code.co_names) or type(code.co_names[index]) is not str:
                raise Unsupported('unproved attribute name or method')
            operations.append(Step('attr', index))
            cache_body = b'\0' * 18
        elif opcode == ret and not argument and value_loaded and pending_index is None:
            operations.append(Step('return'))
            returned = True
        else:
            raise Unsupported('unproved opcode or stack state')
        argument = extra_words = 0
    if not returned or extra_words or cache_body is not None:
        raise Unsupported('complete return required')
    return Plan(weakref.ref(code), tuple(operations), logical_bytecodes)


def classify(function):
    """Classify the complete straight-line or forward-branch source body."""
    try:return _classify_linear(function)
    except Unsupported:pass
    from .copy_patch_branches import classify as classify_branches
    return classify_branches(function)


class Pack(_Record):
    __slots__ = ('path', 'digest', 'stencils', 'fixed_bindings', 'operand_masks', 'global_layout', 'integer_layout')
    _fields = __slots__
    __match_args__ = _fields
    path: Path
    digest: str
    stencils: dict
    fixed_bindings: dict
    operand_masks: dict
    global_layout: tuple
    integer_layout: tuple

    def __init__(self, path, digest, stencils, fixed_bindings, operand_masks, global_layout, integer_layout):
        object.__setattr__(self, 'path', path)
        object.__setattr__(self, 'digest', digest)
        object.__setattr__(self, 'stencils', stencils)
        object.__setattr__(self, 'fixed_bindings', fixed_bindings)
        object.__setattr__(self, 'operand_masks', operand_masks)
        object.__setattr__(self, 'global_layout', global_layout)
        object.__setattr__(self, 'integer_layout', integer_layout)


def load_pack(path=None):
    """Fail closed on build, platform, pointer-width or content mismatch."""
    if path is None:
        name = hashlib.sha256(sys.version.encode()).hexdigest()[:16]+'.json'
        path = Path(__file__).with_name('stencils')/name
    path = Path(path)
    document = json.loads(path.read_text(encoding='utf-8'))
    if (document['runtime'] != sys.version or document['platform'] != sys.platform or
        document['pointer_bits'] != struct.calcsize('P')*8 or document['schema'] != 1):
        raise ValueError('stencil runtime ABI mismatch')
    digest = document.pop('digest')
    body = json.dumps(document, sort_keys=True, separators=(',', ':')).encode()
    if hashlib.sha256(body).hexdigest() != digest:
        raise ValueError('stencil digest mismatch')
    stencils = {}
    if set(document['stencils']) != {'entry', 'entry_arg', 'arg', 'const', 'small_int', 'cached_add', 'cached_sub', 'cached_mul', 'attr', 'global', 'index_const', 'index', 'return', 'counted_return', 'pass', 'compare', 'is', 'truth', 'jump', 'jump_false', 'jump_true', 'jump_none', 'jump_not_none', 'copy', 'pop', 'pop_keep', 'unary_not', 'jump_false_keep', 'jump_true_keep'}:
        raise ValueError('stencil operation set mismatch')
    for name, record in document['stencils'].items():
        stencils[name] = Stencil(bytes.fromhex(record['code']), bytes.fromhex(record['data']),
            tuple(Hole(**hole) for hole in record['holes']))
    fixed = {}; masks = {}
    for name, stencil in stencils.items():
        bindings = {}; mask = 0
        for hole in stencil.holes:
            source = hole.source
            if source == 'operand0': mask |= 1
            elif source == 'operand1': mask |= 2
            elif source == 'zero': bindings[source] = 0
            elif source.startswith('external:'):
                bindings[source] = Symbol(source.removeprefix('external:'))
            elif not source.startswith('$'):
                raise ValueError('unknown stencil binding: ' + source)
        fixed[name] = MappingProxyType(bindings); masks[name] = mask
    return Pack(path, digest, MappingProxyType(stencils),
                MappingProxyType(fixed), MappingProxyType(masks), tuple(document['global_layout']), tuple(document['integer_layout']))

from .native_image import ExecutableImage as _Executable


class Compilation(_Record):
    __slots__ = ('plan', 'executable', 'stencil_digest', 'resources', '_counter')
    _fields = __slots__
    __match_args__ = _fields
    plan: Plan
    executable: _Executable
    stencil_digest: str
    resources: tuple
    _counter: object

    def __init__(self, plan, executable, stencil_digest, resources=(), _counter=None):
        object.__setattr__(self, 'plan', plan)
        object.__setattr__(self, 'executable', executable)
        object.__setattr__(self, 'stencil_digest', stencil_digest)
        object.__setattr__(self, 'resources', resources)
        object.__setattr__(self, '_counter', _counter)
    recompyler_tier = 'T1'
    backend = 'copy-patch'
    abi = 'callback-free-vectorcall'
    cold_address = 0

    @property
    def address(self):
        return self.executable.address

    @property
    def body_address(self):
        return self.address

    @property
    def counted(self):
        return self._counter is not None

    @property
    def native_calls(self):
        return self._counter.value if self._counter is not None else None

    @property
    def native_ranges(self):
        return ((self.address, self.executable.image.code_size),)

    def install(self, function):
        from .ir import _entry_native
        expected_code = self.plan.source()
        if expected_code is None or type(function) is not FunctionType or function.__code__ is not expected_code:
            raise Unsupported('source changed before installation')
        return _entry_native._install_callback_free_entry(function, self.address, self, expected_code)


def compile_function(function, *, pack=None, counted=False):
    """Compile a complete supported function, including classification and lift.

    This explicit experimental API never executes the function and never admits
    it to the default runtime policy. The canonical C entry owns all installation,
    invalidation and observer handling. No per-function optimizer is invoked.
    """
    from .copy_patch import Operation, Target, prepare
    from .ir import _entry_native
    if type(counted) is not bool: raise TypeError('counted must be a bool')
    plan = classify(function)
    if sys.platform != 'win32' or struct.calcsize('P') != 8:
        raise Unsupported('Windows x64 T1 pack required')
    pack = _default_pack() if pack is None else pack
    if type(pack) is not Pack: raise TypeError('validated stencil pack required')
    addresses = _entry_addresses()
    symbols = {'rc_ir_callback_free_guard': addresses['guard'],
               'rc_ir_saved_vectorcall': addresses['saved']}
    counter = None
    if counted:
        import ctypes
        counter = ctypes.c_uint64()
    integer_operations = any(step.name in _CACHED_INTEGER_NAMES for step in plan.operations)
    if integer_operations or any(step.name == 'small_int' for step in plan.operations):
        symbols['rc_cached_integer_base'] = _integer_support(pack.integer_layout)
    if integer_operations:
        symbols['PyLong_Type'] = _python_address('PyLong_Type')
    if any(step.name in ('index_const', 'index') for step in plan.operations):
        for name in ('PyList_Type', 'PyTuple_Type') + (('PyLong_Type',) if any(step.name == 'index' for step in plan.operations) else ()):
            symbols[name] = _python_address(name)
    branch_operations = any(step.name in ('compare','is','truth','unary_not','jump_false','jump_true','jump_none','jump_not_none','jump_false_keep','jump_true_keep') for step in plan.operations)
    if branch_operations:
        for name in ('PyLong_Type','_Py_NoneStruct','_Py_TrueStruct','_Py_FalseStruct'):
            symbols[name] = _python_address(name)
    resources = []; operations = []
    support = _structure_support() if any(step.name == 'attr' for step in plan.operations) else None
    if support is not None:
        provider, library, address = support
        source_code = plan.source()
        if source_code is None: raise Unsupported('source changed during compilation')
        resources.extend((provider, library))
        symbols['rc_structure_try_load_attr'] = address
    steps = plan.operations
    if len(steps) > 1 and steps[1].name == 'arg' and steps[1].label is None:
        # A local emission fusion, after complete classification and lift.
        steps = (Step('entry_arg', steps[1].operand),) + steps[2:]
    globals_support = _preload_support(pack.global_layout) if any(step.name == 'global' for step in plan.operations) else None
    if globals_support is not None:
        globals_provider, globals_library, globals_address = globals_support
        resources.extend((globals_provider, globals_library))
        symbols['rc_preload_try_global'] = globals_address
        symbols['PyDict_Type'] = _python_address('PyDict_Type')
        source_code = plan.source()
        if source_code is None: raise Unsupported('source changed during compilation')
    for step in steps:
        name = 'counted_return' if counted and step.name == 'return' else step.name
        stencil = pack.stencils[name]
        bindings = pack.fixed_bindings[name].copy()
        if pack.operand_masks[name] & 1: bindings['operand0'] = step.operand
        if name == 'entry_arg':
            bindings['operand0'] = plan.operations[0].operand
            bindings['operand1'] = step.operand
        if name == 'counted_return':
            bindings['operand0'] = ctypes.addressof(counter)
        if step.name == 'attr':
            capsule = provider.new_cache(); resources.append(capsule)
            bindings['operand0'] = id(source_code.co_names[step.operand])
            bindings['operand1'] = provider.address(capsule)
        if step.name == 'global':
            capsule = globals_provider.new_global_cache(); resources.append(capsule)
            bindings['operand0'] = id(source_code.co_names[step.operand])
            bindings['operand1'] = globals_provider.global_cache_address(capsule)
        if step.target is not None: bindings['operand0'] = Target(step.target)
        operations.append(Operation(stencil, bindings, step.label))
    executable = _Executable(prepare(operations), symbols)
    return Compilation(plan, executable, pack.digest, tuple(resources), counter)


@lru_cache(maxsize=8)
def _python_address(name):
    import ctypes
    if name == 'PyLong_FromLong':
        return ctypes.cast(ctypes.pythonapi.PyLong_FromLong, ctypes.c_void_p).value
    if name not in ('PyList_Type', 'PyTuple_Type', 'PyLong_Type', 'PyDict_Type', '_Py_NoneStruct', '_Py_TrueStruct', '_Py_FalseStruct'):
        raise ValueError('unknown T1 interpreter symbol')
    return ctypes.addressof(ctypes.c_char.in_dll(ctypes.pythonapi, name))


@lru_cache(maxsize=1)
def _entry_addresses():
    from .ir import _entry_native
    return MappingProxyType(_entry_native._callback_free_addresses())


@lru_cache(maxsize=1)
def _structure_support():
    import ctypes
    from . import _structure_ops_native as provider
    library = ctypes.PyDLL(provider.__file__)
    address = ctypes.cast(library.rc_structure_try_load_attr, ctypes.c_void_p).value
    return provider, library, address


@lru_cache(maxsize=1)
def _preload_support(layout):
    import ctypes
    from .ir import _preload_native as provider
    if provider.global_cache_layout() != layout:
        raise ValueError('global cache ABI mismatch')
    library = ctypes.PyDLL(provider.__file__)
    address = ctypes.cast(library.rc_preload_try_global, ctypes.c_void_p).value
    return provider, library, address


@lru_cache(maxsize=1)
def _integer_support(layout):
    from .ir import _entry_native
    facts = _entry_native._cached_integer_addresses()
    actual = (facts['stride'], facts['minimum'], facts['maximum'])
    if layout != actual: raise ValueError('integer cache ABI mismatch')
    return facts['base']


_default_pack = lru_cache(maxsize=1)(load_pack)
compile_function.recompyler_tier = 'T1'
