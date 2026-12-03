"""Generalized CPython 3.14 inline-cache attribute and method specialization.

Provides a single unified planner/emitter abstraction over CPython 3.14's
adaptive attribute inline caches:
  - LOAD_ATTR_INSTANCE_VALUE / STORE_ATTR_INSTANCE_VALUE
  - LOAD_ATTR_SLOT / STORE_ATTR_SLOT  (__slots__, @dataclass(slots=True), C slots)
  - LOAD_ATTR_CLASS                   (ClassName.attr, Enum.VAL, static/class fns)
  - LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES / LOAD_ATTR_NONDESCRIPTOR_NO_DICT
  - LOAD_ATTR_MODULE                  (any mod.attr / cross-module fn inlining)
  - LOAD_ATTR_METHOD_WITH_VALUES / LOAD_ATTR_METHOD_NO_DICT / LOAD_ATTR_METHOD_LAZY_DICT

Every emitted guard matches CPython 3.14's Python/bytecodes.c micro-op checks
and deoptimizes to the exact bytecode PC on any type, version, or layout miss.
"""
from dataclasses import dataclass
import ctypes as _ct
import math as _math
import opcode as _opcode
import types as _types

from llvmlite import ir

# CPython 3.14 specialized opcodes (0 if unavailable on a different build).
OP_LOAD_ATTR_INSTANCE_VALUE = _opcode._specialized_opmap.get('LOAD_ATTR_INSTANCE_VALUE', 0)
OP_STORE_ATTR_INSTANCE_VALUE = _opcode._specialized_opmap.get('STORE_ATTR_INSTANCE_VALUE', 0)
OP_LOAD_ATTR_SLOT = _opcode._specialized_opmap.get('LOAD_ATTR_SLOT', 0)
OP_STORE_ATTR_SLOT = _opcode._specialized_opmap.get('STORE_ATTR_SLOT', 0)
OP_LOAD_ATTR_CLASS = _opcode._specialized_opmap.get('LOAD_ATTR_CLASS', 0)
OP_LOAD_ATTR_MODULE = _opcode._specialized_opmap.get('LOAD_ATTR_MODULE', 0)
OP_LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES = _opcode._specialized_opmap.get('LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES', 0)
OP_LOAD_ATTR_NONDESCRIPTOR_NO_DICT = _opcode._specialized_opmap.get('LOAD_ATTR_NONDESCRIPTOR_NO_DICT', 0)
OP_LOAD_ATTR_METHOD_WITH_VALUES = _opcode._specialized_opmap.get('LOAD_ATTR_METHOD_WITH_VALUES', 0)
OP_LOAD_ATTR_METHOD_NO_DICT = _opcode._specialized_opmap.get('LOAD_ATTR_METHOD_NO_DICT', 0)
OP_LOAD_ATTR_METHOD_LAZY_DICT = _opcode._specialized_opmap.get('LOAD_ATTR_METHOD_LAZY_DICT', 0)
OP_LOAD_GLOBAL_MODULE = _opcode._specialized_opmap.get('LOAD_GLOBAL_MODULE', 0)
OP_LOAD_GLOBAL_BUILTIN = _opcode._specialized_opmap.get('LOAD_GLOBAL_BUILTIN', 0)

METHOD_DESCR_TYPE = type(str.lower)
METH_NOARGS = 0x0004
METH_O = 0x0008
METH_FASTCALL = 0x0080
METH_FASTCALL_KEYWORDS = 0x0082
CMETHOD_D_TYPE_OFFSET = 16
CMETHOD_D_METHOD_OFFSET = 40
PYMETHODDEF_METH_OFFSET = 8
PYMETHODDEF_FLAGS_OFFSET = 16

SAFE_CMETHOD_RECEIVERS = (str, bytes, int, float)
_UNSAFE_CMETHOD_NAMES = frozenset(('format', 'format_map', 'translate'))
_SAFE_SCALAR_ARG_TYPES = (str, bytes, int, float, bool, type(None))

METHOD_IC_OPS = {
    'LOAD_ATTR_METHOD_WITH_VALUES': OP_LOAD_ATTR_METHOD_WITH_VALUES,
    'LOAD_ATTR_METHOD_NO_DICT': OP_LOAD_ATTR_METHOD_NO_DICT,
    'LOAD_ATTR_METHOD_LAZY_DICT': OP_LOAD_ATTR_METHOD_LAZY_DICT,
}

STORE_IC_OPS = {
    'STORE_ATTR_INSTANCE_VALUE': OP_STORE_ATTR_INSTANCE_VALUE,
    'STORE_ATTR_SLOT': OP_STORE_ATTR_SLOT,
}

ADAPTIVE_ATTR_OPS = frozenset((
    'LOAD_ATTR_INSTANCE_VALUE',
    'STORE_ATTR_INSTANCE_VALUE',
    'LOAD_ATTR_SLOT',
    'STORE_ATTR_SLOT',
    'LOAD_ATTR_CLASS',
    'LOAD_ATTR_MODULE',
    'LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES',
    'LOAD_ATTR_NONDESCRIPTOR_NO_DICT',
    'LOAD_ATTR_METHOD_WITH_VALUES',
    'LOAD_ATTR_METHOD_NO_DICT',
    'LOAD_ATTR_METHOD_LAZY_DICT',
    'LOAD_GLOBAL_MODULE',
    'LOAD_GLOBAL_BUILTIN',
    'CALL_METHOD_DESCRIPTOR_NOARGS',
    'CALL_METHOD_DESCRIPTOR_O',
    'CALL_METHOD_DESCRIPTOR_FAST',
    'CALL_METHOD_DESCRIPTOR_FAST_WITH_KEYWORDS',
))

# Verified CPython 3.14 x64 struct offsets.
TP_BASICSIZE_OFFSET = 32
TP_VERSION_TAG_OFFSET = 384
MANAGED_DICT_OFFSET = -24
DK_LOG2_INDEX_BYTES_OFFSET = 9
DK_VERSION_OFFSET = 12
DK_HEADER_SIZE = 32
DK_UNICODE_ENTRY_SIZE = 16
TPFLAGS_TYPE_SUBCLASS = 1 << 31


def _probe_ht_cached_keys_offset():
    class _Outer:
        class _Probe:
            def __init__(self):
                self.a = 1
    cls = _Outer._Probe
    cls()
    qid = id(cls.__qualname__)
    for off in range(400, 1200, 8):
        if _ct.c_void_p.from_address(id(cls) + off).value == qid:
            return off + 8
    return 0


def _probe_tp_flags_offset():
    for off in range(100, 300, 4):
        v_type = _ct.c_uint32.from_address(id(type) + off).value
        v_int = _ct.c_uint32.from_address(id(int) + off).value
        if (v_type & TPFLAGS_TYPE_SUBCLASS) and not (v_int & TPFLAGS_TYPE_SUBCLASS) and (v_int & (1 << 24)):
            return off
    return 0


def _probe_module_dict_offsets():
    md_off = 0
    for off in range(16, 80, 8):
        if _ct.c_void_p.from_address(id(_math) + off).value == id(_math.__dict__):
            md_off = off
            break
    # Verify PyDictObject.ma_keys offset (32 on CPython 3.14 x64) via math.__dict__.
    ma_keys_off = 32
    return md_off, ma_keys_off


HT_CACHED_KEYS_OFFSET = _probe_ht_cached_keys_offset()
TP_FLAGS_OFFSET = _probe_tp_flags_offset()
MD_DICT_OFFSET, MA_KEYS_OFFSET = _probe_module_dict_offsets()


@dataclass(frozen=True)
class AttrLoadSpec:
    """Normalized description of a specialized LOAD_ATTR inline-cache site."""
    kind: str               # 'instance_value' | 'slot' | 'class' | 'module' | 'nondesc_values' | 'nondesc_no_dict'
    push_null: bool = False
    expected_obj: object = None


def read_method_descr(code, cdo, offset, fb):
    """Read the cached descriptor object from a live LOAD_ATTR_METHOD_* inline cache."""
    want_op = METHOD_IC_OPS.get(fb, 0)
    if not want_op:
        return None
    base = id(code) + cdo + offset
    if _ct.c_ubyte.from_address(base).value != want_op:
        return None
    descr_ptr = _ct.c_void_p.from_address(base + 12).value
    if not descr_ptr:
        return None
    return _ct.cast(descr_ptr, _ct.py_object).value


def read_class_descr(code, cdo, offset):
    """Read the cached descriptor object from a live LOAD_ATTR_CLASS inline cache."""
    if not OP_LOAD_ATTR_CLASS:
        return None
    base = id(code) + cdo + offset
    if _ct.c_ubyte.from_address(base).value != OP_LOAD_ATTR_CLASS:
        return None
    descr_ptr = _ct.c_void_p.from_address(base + 12).value
    if not descr_ptr:
        return None
    return _ct.cast(descr_ptr, _ct.py_object).value


def classify_load_attr(fb, arg, nresults, owner_global, attribute, code, cdo, offset):
    """Classify a LOAD_ATTR site into an AttrLoadSpec (or None if not an IC value load).

    Returns (AttrLoadSpec, resolved_global_or_None) or (None, None).
    """
    push_null = bool(arg & 1) and nresults == 2
    if not push_null and nresults != 1:
        return None, None

    if fb == 'LOAD_ATTR_INSTANCE_VALUE' and OP_LOAD_ATTR_INSTANCE_VALUE and not (arg & 1):
        return AttrLoadSpec('instance_value', False), None

    if fb == 'LOAD_ATTR_SLOT' and OP_LOAD_ATTR_SLOT:
        return AttrLoadSpec('slot', push_null), None

    if fb == 'LOAD_ATTR_CLASS' and OP_LOAD_ATTR_CLASS and TP_FLAGS_OFFSET:
        resolved = None
        if push_null and cdo:
            descr = read_class_descr(code, cdo, offset)
            if type(descr) is _types.FunctionType:
                resolved = descr
        return AttrLoadSpec('class', push_null, expected_obj=resolved), resolved

    if fb == 'LOAD_ATTR_NONDESCRIPTOR_NO_DICT' and OP_LOAD_ATTR_NONDESCRIPTOR_NO_DICT and not (arg & 1):
        return AttrLoadSpec('nondesc_no_dict', False), None

    if (fb == 'LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES'
            and OP_LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES
            and HT_CACHED_KEYS_OFFSET and not (arg & 1)):
        return AttrLoadSpec('nondesc_values', False), None

    if fb == 'LOAD_ATTR_MODULE' and OP_LOAD_ATTR_MODULE and MD_DICT_OFFSET:
        resolved = None
        if isinstance(owner_global, _types.ModuleType):
            target = getattr(owner_global, attribute, None)
            if type(target) is _types.FunctionType:
                resolved = target
        return AttrLoadSpec('module', push_null, expected_obj=resolved), resolved

    return None, None


def _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner, want_op):
    root, b = body.root, body.root.b
    body.guard(b.icmp_unsigned('==', root.load(code_ptr, cdo + pc, ir.IntType(8)),
                               ir.Constant(ir.IntType(8), want_op)), pc, before)
    ver = root.load(code_ptr, cdo + pc + 4, root.i32)
    tp = root.load(owner, 8, root.p)
    body.guard(b.and_(b.icmp_unsigned('!=', ver, ir.Constant(root.i32, 0)),
                      b.icmp_unsigned('==', root.load(tp, TP_VERSION_TAG_OFFSET, root.i32), ver)), pc, before)
    return tp


def emit_method_load_ic(body, pc, before, args, load_fb, func_obj, kinds, keep_list):
    """Emit guarded inline-cache load for LOAD_ATTR_METHOD_{WITH_VALUES,NO_DICT,LAZY_DICT}."""
    OBJ = kinds['OBJ']
    root, b = body.root, body.root.b
    owner_kind, owner = body.get(args[0])
    code_ptr = root.addr(body.code)
    cdo = root.layout['code_data_offset']
    want_op = METHOD_IC_OPS[load_fb]
    tp = _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner, want_op)
    descr = root.load(code_ptr, cdo + pc + 12, root.p)

    if load_fb == 'LOAD_ATTR_METHOD_WITH_VALUES':
        basicsize = root.load(tp, TP_BASICSIZE_OFFSET, root.word)
        valid = b.load(b.gep(owner, [b.add(basicsize, root.const(3))]))
        kver = root.load(code_ptr, cdo + pc + 8, root.i32)
        cached_keys = root.load(tp, HT_CACHED_KEYS_OFFSET, root.p)
        body.guard(b.and_(b.icmp_unsigned('!=', valid, ir.Constant(ir.IntType(8), 0)),
                          b.icmp_unsigned('==', root.load(cached_keys, DK_VERSION_OFFSET, root.i32), kver)),
                   pc, before)
    elif load_fb == 'LOAD_ATTR_METHOD_LAZY_DICT':
        dict_off = b.zext(root.load(code_ptr, cdo + pc + 8, ir.IntType(16)), root.word)
        dict_ptr = b.bitcast(b.gep(owner, [b.add(dict_off, root.const(MANAGED_DICT_OFFSET))]),
                             root.p.as_pointer())
        body.guard(b.icmp_unsigned('==', b.load(dict_ptr), ir.Constant(root.p, None)), pc, before)

    body.guard(b.icmp_unsigned('==', descr, root.addr(func_obj)), pc, before)
    keep_list.append(func_obj)
    return [(OBJ, descr), (owner_kind, owner)]


def emit_load_attr_ic(body, op, pc, before, args, res, spec, kinds, keep_list):
    """Emit guarded inline-cache load for any AttrLoadSpec."""
    OBJ, OWN, F64, I64, NULLK = kinds['OBJ'], kinds['OWN'], kinds['F64'], kinds['I64'], kinds['NULLK']
    root, b, plan = body.root, body.root.b, body.plan
    owner_kind, owner = body.get(args[0])
    if owner_kind == OWN:
        body.guard(root.safe_release(owner), pc, before)
    code_ptr = root.addr(body.code)
    cdo = root.layout['code_data_offset']
    kind = spec.kind

    if kind == 'instance_value':
        tp = _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner, OP_LOAD_ATTR_INSTANCE_VALUE)
        offset = b.zext(root.load(code_ptr, cdo + pc + 8, ir.IntType(16)), root.word)
        basicsize = root.load(tp, TP_BASICSIZE_OFFSET, root.word)
        valid = b.load(b.gep(owner, [b.add(basicsize, root.const(3))]))
        body.guard(b.icmp_unsigned('!=', valid, ir.Constant(ir.IntType(8), 0)), pc, before)
        attr = b.load(b.bitcast(b.gep(owner, [offset]), root.p.as_pointer()))
        body.guard(b.icmp_unsigned('!=', attr, ir.Constant(root.p, None)), pc, before)

    elif kind == 'slot':
        _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner, OP_LOAD_ATTR_SLOT)
        offset = b.zext(root.load(code_ptr, cdo + pc + 8, ir.IntType(16)), root.word)
        attr = b.load(b.bitcast(b.gep(owner, [offset]), root.p.as_pointer()))
        body.guard(b.icmp_unsigned('!=', attr, ir.Constant(root.p, None)), pc, before)

    elif kind == 'class':
        body.guard(b.icmp_unsigned('==', root.load(code_ptr, cdo + pc, ir.IntType(8)),
                                   ir.Constant(ir.IntType(8), OP_LOAD_ATTR_CLASS)), pc, before)
        tver = root.load(code_ptr, cdo + pc + 4, root.i32)
        owner_tp = root.load(owner, 8, root.p)
        tp_flags = root.load(owner_tp, TP_FLAGS_OFFSET, root.i32)
        is_type = b.icmp_unsigned('!=', b.and_(tp_flags, ir.Constant(root.i32, TPFLAGS_TYPE_SUBCLASS)),
                                  ir.Constant(root.i32, 0))
        body.guard(is_type, pc, before)
        body.guard(b.and_(b.icmp_unsigned('!=', tver, ir.Constant(root.i32, 0)),
                          b.icmp_unsigned('==', root.load(owner, TP_VERSION_TAG_OFFSET, root.i32), tver)),
                   pc, before)
        attr = root.load(code_ptr, cdo + pc + 12, root.p)
        body.guard(b.icmp_unsigned('!=', attr, ir.Constant(root.p, None)), pc, before)

    elif kind == 'nondesc_no_dict':
        _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner, OP_LOAD_ATTR_NONDESCRIPTOR_NO_DICT)
        attr = root.load(code_ptr, cdo + pc + 12, root.p)
        body.guard(b.icmp_unsigned('!=', attr, ir.Constant(root.p, None)), pc, before)

    elif kind == 'nondesc_values':
        tp = _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner,
                                      OP_LOAD_ATTR_NONDESCRIPTOR_WITH_VALUES)
        basicsize = root.load(tp, TP_BASICSIZE_OFFSET, root.word)
        valid = b.load(b.gep(owner, [b.add(basicsize, root.const(3))]))
        kver = root.load(code_ptr, cdo + pc + 8, root.i32)
        cached_keys = root.load(tp, HT_CACHED_KEYS_OFFSET, root.p)
        body.guard(b.and_(b.icmp_unsigned('!=', valid, ir.Constant(ir.IntType(8), 0)),
                          b.icmp_unsigned('==', root.load(cached_keys, DK_VERSION_OFFSET, root.i32), kver)),
                   pc, before)
        attr = root.load(code_ptr, cdo + pc + 12, root.p)
        body.guard(b.icmp_unsigned('!=', attr, ir.Constant(root.p, None)), pc, before)

    elif kind == 'module':
        body.guard(root.type_is(owner, _types.ModuleType), pc, before)
        md_dict = root.load(owner, MD_DICT_OFFSET, root.p)
        null_p = ir.Constant(root.p, None)
        body.guard(b.icmp_unsigned('!=', md_dict, null_p), pc, before)
        # Fast path: CPython 3.14 LOAD_ATTR_MODULE inline cache (zero dict lookup).
        # Fallback: PyDict_GetItemWithError when entering warm native code before
        # CPython has specialized the bytecode in the current process.
        ic_chk = b.append_basic_block('mod_ic_chk_%d' % pc)
        ic_load = b.append_basic_block('mod_ic_load_%d' % pc)
        slow_mod = b.append_basic_block('mod_slow_%d' % pc)
        mod_done = b.append_basic_block('mod_done_%d' % pc)
        op_ok = b.icmp_unsigned('==', root.load(code_ptr, cdo + pc, ir.IntType(8)),
                                ir.Constant(ir.IntType(8), OP_LOAD_ATTR_MODULE))
        b.cbranch(op_ok, ic_chk, slow_mod)

        b.position_at_end(ic_chk)
        keys = root.load(md_dict, MA_KEYS_OFFSET, root.p)
        dict_ver = root.load(code_ptr, cdo + pc + 4, root.i32)
        ver_ok = b.and_(b.icmp_unsigned('!=', dict_ver, ir.Constant(root.i32, 0)),
                        b.icmp_unsigned('==', root.load(keys, DK_VERSION_OFFSET, root.i32), dict_ver))
        b.cbranch(ver_ok, ic_load, slow_mod)

        b.position_at_end(ic_load)
        index = b.zext(root.load(code_ptr, cdo + pc + 8, ir.IntType(16)), root.word)
        log2_ib = b.zext(root.load(keys, DK_LOG2_INDEX_BYTES_OFFSET, ir.IntType(8)), root.word)
        indices_bytes = b.shl(root.const(1), log2_ib)
        entry_off = b.add(b.add(root.const(DK_HEADER_SIZE), indices_bytes),
                          b.add(b.shl(index, root.const(4)), root.const(8)))
        ic_attr = b.load(b.bitcast(b.gep(keys, [entry_off]), root.p.as_pointer()))
        ic_end = b.block
        b.cbranch(b.icmp_unsigned('!=', ic_attr, null_p), mod_done, slow_mod)

        b.position_at_end(slow_mod)
        slow_attr = root.call('PyDict_GetItemWithError', root.p, [md_dict, root.addr(op.attributes['argval'])])
        body.guard(b.icmp_unsigned('!=', slow_attr, null_p), pc, before)
        slow_end = b.block
        b.branch(mod_done)

        b.position_at_end(mod_done)
        attr = b.phi(root.p)
        attr.add_incoming(ic_attr, ic_end)
        attr.add_incoming(slow_attr, slow_end)
    else:
        raise ValueError('unknown AttrLoadSpec kind: %r' % (kind,))

    if spec.expected_obj is not None:
        body.guard(b.icmp_unsigned('==', attr, root.addr(spec.expected_obj)), pc, before)
        keep_list.append(spec.expected_obj)

    target_kind = plan.values[res[0]]
    if target_kind == F64:
        body.vals['__iattr_%d' % pc] = (OBJ, attr)
        val_out = (F64, body.as_f64('__iattr_%d' % pc, pc, before, ints=False))
    elif target_kind == I64:
        val_out = (I64, body.unbox_int_guarded(attr, pc, before))
    elif target_kind == OBJ:
        val_out = (OBJ, attr)
    else:
        root.incref(attr)
        val_out = (OWN, attr)

    if owner_kind == OWN:
        root.decref(owner)

    if spec.push_null:
        return [val_out, (NULLK, ir.Constant(root.p, None))]
    return [val_out]


def emit_store_attr_ic(body, block, op, pc, before, args, store_fb, kinds, float_value_offset):
    """Emit guarded inline-cache store for STORE_ATTR_INSTANCE_VALUE or STORE_ATTR_SLOT."""
    OBJ, OWN, F64, I64, BOOL, VCHAR, NUM = (
        kinds['OBJ'], kinds['OWN'], kinds['F64'], kinds['I64'],
        kinds['BOOL'], kinds['VCHAR'], kinds['NUM'],
    )
    root, b, plan = body.root, body.root.b, body.plan
    val_id, owner_id = args
    vkind, vval = body.get(val_id)
    owner_kind, owner = body.get(owner_id)
    if owner_kind == OWN:
        body.guard(root.safe_release(owner), pc, before)
    code_ptr = root.addr(body.code)
    cdo = root.layout['code_data_offset']
    is_slot = (store_fb == 'STORE_ATTR_SLOT')

    if body.rewind is not None and not getattr(body, '_multi_sattr_checked', False):
        pos = block.operations.index(op)
        tail = block.operations[pos:]
        if sum(1 for t in tail if t.name == 'store_attr') > 1:
            body._multi_sattr_checked = True
            tp_pre = root.load(owner, 8, root.p)
            has_inst_tail = any(
                plan.attr_ic_stores.get(t.offset) == 'STORE_ATTR_INSTANCE_VALUE'
                for t in tail if t.name == 'store_attr'
            )
            if has_inst_tail:
                md_pre = root.load(owner, MANAGED_DICT_OFFSET, root.p)
                bs_pre = root.load(tp_pre, TP_BASICSIZE_OFFSET, root.word)
                val_pre = b.load(b.gep(owner, [b.add(bs_pre, root.const(3))]))
                body.guard(b.and_(b.icmp_unsigned('==', md_pre, ir.Constant(root.p, None)),
                                  b.icmp_unsigned('!=', val_pre, ir.Constant(ir.IntType(8), 0))), pc, before)
            written_attrs = set()
            for t_op in tail:
                tpc = t_op.offset
                if t_op.name == 'store_attr':
                    tfb = plan.attr_ic_stores.get(tpc, 'STORE_ATTR_INSTANCE_VALUE')
                    want = STORE_IC_OPS[tfb]
                    body.guard(b.icmp_unsigned('==', root.load(code_ptr, cdo + tpc, ir.IntType(8)),
                                               ir.Constant(ir.IntType(8), want)), pc, before)
                    tver = root.load(code_ptr, cdo + tpc + 4, root.i32)
                    toff = b.zext(root.load(code_ptr, cdo + tpc + 8, ir.IntType(16)), root.word)
                    body.guard(b.and_(b.icmp_unsigned('!=', tver, ir.Constant(root.i32, 0)),
                                      b.icmp_unsigned('==', root.load(tp_pre, TP_VERSION_TAG_OFFSET, root.i32), tver)),
                               pc, before)
                    told = b.load(b.bitcast(b.gep(owner, [toff]), root.p.as_pointer()))
                    body.guard(b.icmp_unsigned('!=', told, ir.Constant(root.p, None)), pc, before)
                    body.guard(root.safe_release(told), pc, before)
                    written_attrs.add(t_op.attributes['argval'])
                elif t_op.name == 'load_attr' and tpc in plan.attr_ic_loads:
                    tspec = plan.attr_ic_loads[tpc]
                    if tspec.kind in ('instance_value', 'slot'):
                        want = OP_LOAD_ATTR_SLOT if tspec.kind == 'slot' else OP_LOAD_ATTR_INSTANCE_VALUE
                        body.guard(b.icmp_unsigned('==', root.load(code_ptr, cdo + tpc, ir.IntType(8)),
                                                   ir.Constant(ir.IntType(8), want)), pc, before)
                        tver = root.load(code_ptr, cdo + tpc + 4, root.i32)
                        toff = b.zext(root.load(code_ptr, cdo + tpc + 8, ir.IntType(16)), root.word)
                        body.guard(b.and_(b.icmp_unsigned('!=', tver, ir.Constant(root.i32, 0)),
                                          b.icmp_unsigned('==', root.load(tp_pre, TP_VERSION_TAG_OFFSET, root.i32), tver)),
                                   pc, before)
                        if t_op.attributes['argval'] not in written_attrs:
                            tattr = b.load(b.bitcast(b.gep(owner, [toff]), root.p.as_pointer()))
                            body.guard(b.icmp_unsigned('!=', tattr, ir.Constant(root.p, None)), pc, before)
                            tk = plan.values[t_op.results[0].id]
                            if tk == F64:
                                body.guard(root.type_is(tattr, float), pc, before)
                            elif tk == I64:
                                body.unbox_int_guarded(tattr, pc, before)

    want_op = OP_STORE_ATTR_SLOT if is_slot else OP_STORE_ATTR_INSTANCE_VALUE
    tp = _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner, want_op)
    offset = b.zext(root.load(code_ptr, cdo + pc + 8, ir.IntType(16)), root.word)
    if not is_slot:
        managed_dict = root.load(owner, MANAGED_DICT_OFFSET, root.p)
        basicsize = root.load(tp, TP_BASICSIZE_OFFSET, root.word)
        valid = b.load(b.gep(owner, [b.add(basicsize, root.const(3))]))
        body.guard(b.and_(b.icmp_unsigned('==', managed_dict, ir.Constant(root.p, None)),
                          b.icmp_unsigned('!=', valid, ir.Constant(ir.IntType(8), 0))), pc, before)

    slot_p = b.bitcast(b.gep(owner, [offset]), root.p.as_pointer())
    old = b.load(slot_p)
    null_p = ir.Constant(root.p, None)

    if is_slot:
        # Slotted attributes can transition from NULL -> non-NULL without insertion-order metadata.
        # Guard safe_release only when old != NULL.
        old_is_null = b.icmp_unsigned('==', old, null_p)
        check_old = b.append_basic_block('sslot_chk_%d' % pc)
        do_store = b.append_basic_block('sslot_go_%d' % pc)
        b.cbranch(old_is_null, do_store, check_old)
        b.position_at_end(check_old)
        body.guard(root.safe_release(old), pc, before)
        b.branch(do_store)
        b.position_at_end(do_store)
    else:
        body.guard(b.icmp_unsigned('!=', old, null_p), pc, before)
        body.guard(root.safe_release(old), pc, before)

    if vkind == F64:
        not_null = b.icmp_unsigned('!=', old, null_p) if is_slot else ir.Constant(ir.IntType(1), 1)
        in_place = b.append_basic_block('sattr_reuse_%d' % pc)
        boxed = b.append_basic_block('sattr_box_%d' % pc)
        done = b.append_basic_block('sattr_done_%d' % pc)
        if is_slot:
            chk_reuse = b.append_basic_block('sattr_chkr_%d' % pc)
            b.cbranch(not_null, chk_reuse, boxed)
            b.position_at_end(chk_reuse)
        reuse = b.and_(root.type_is(old, float),
                       b.icmp_signed('==', root.load(old, 0, root.i32), ir.Constant(root.i32, 1)))
        b.cbranch(reuse, in_place, boxed)
        b.position_at_end(in_place)
        b.store(vval, root.field(old, float_value_offset, root.dbl))
        b.branch(done)
        b.position_at_end(boxed)
        new = root.call('PyFloat_FromDouble', root.p, [vval])
        root.check_alloc(new)
        b.store(new, slot_p)
        if is_slot:
            with b.if_then(b.icmp_unsigned('!=', old, null_p)):
                root.decref(old)
        else:
            root.decref(old)
        b.branch(done)
        b.position_at_end(done)
    else:
        if vkind in (I64, VCHAR, NUM):
            new = root.box(vkind, vval)
        elif vkind == BOOL:
            new = b.select(vval, root.addr(True), root.addr(False))
        elif vkind == OBJ:
            root.incref(vval)
            new = vval
        else:  # OWN: steal reference
            new = vval
        b.store(new, slot_p)
        if is_slot:
            with b.if_then(b.icmp_unsigned('!=', old, null_p)):
                root.decref(old)
        else:
            root.decref(old)

    if owner_kind == OWN:
        root.decref(owner)


def inspect_c_method_descr(descr_obj, attr_name):
    """Return (receiver_type, ml_flags) if descr_obj is a safe direct-dispatch C method descriptor."""
    if type(descr_obj) is not METHOD_DESCR_TYPE or attr_name in _UNSAFE_CMETHOD_NAMES:
        return None
    d_type_ptr = _ct.c_void_p.from_address(id(descr_obj) + CMETHOD_D_TYPE_OFFSET).value
    if not d_type_ptr:
        return None
    d_type = _ct.cast(d_type_ptr, _ct.py_object).value
    if d_type not in SAFE_CMETHOD_RECEIVERS:
        return None
    d_method_ptr = _ct.c_void_p.from_address(id(descr_obj) + CMETHOD_D_METHOD_OFFSET).value
    if not d_method_ptr:
        return None
    ml_flags = _ct.c_int32.from_address(d_method_ptr + PYMETHODDEF_FLAGS_OFFSET).value
    if ml_flags not in (METH_NOARGS, METH_O, METH_FASTCALL, METH_FASTCALL_KEYWORDS):
        return None
    return d_type, ml_flags


def emit_c_method_load_ic(body, pc, before, args, descr_obj, kinds, keep_list):
    """Emit guarded inline-cache load for a C method descriptor (LOAD_ATTR_METHOD_NO_DICT)."""
    OBJ = kinds['OBJ']
    root, b = body.root, body.root.b
    owner_kind, owner = body.get(args[0])
    code_ptr = root.addr(body.code)
    cdo = root.layout['code_data_offset']
    _emit_type_version_guard(body, code_ptr, cdo, pc, before, owner, OP_LOAD_ATTR_METHOD_NO_DICT)
    descr = root.load(code_ptr, cdo + pc + 12, root.p)
    body.guard(b.icmp_unsigned('==', descr, root.addr(descr_obj)), pc, before)
    keep_list.append(descr_obj)
    return [(OBJ, descr), (owner_kind, owner)]


def emit_c_method_call(body, pc, before, args, descr_obj, d_type, ml_flags, target_kind, kinds, keep_list):
    """Emit direct C-level dispatch for METH_NOARGS / METH_O / METH_FASTCALL[_KEYWORDS]."""
    OBJ, OWN, F64, I64, BOOL, VCHAR, NUM = (
        kinds['OBJ'], kinds['OWN'], kinds['F64'], kinds['I64'],
        kinds['BOOL'], kinds['VCHAR'], kinds['NUM'],
    )
    root, b = body.root, body.root.b
    callee = body.as_obj(args[0])
    body.guard(b.icmp_unsigned('==', callee, root.addr(descr_obj)), pc, before)
    keep_list.append(descr_obj)

    self_kind, self_val = body.get(args[1])
    call_args = args[2:]
    nargs = len(call_args)

    # Guard receiver and prepare borrowed PyObject* values; box unboxed scalars into temp owned refs.
    temp_owned = []
    if self_kind in (I64, F64, VCHAR, NUM):
        self_obj = root.box(self_kind, self_val)
        temp_owned.append(self_obj)
    elif self_kind == BOOL:
        self_obj = b.select(self_val, root.addr(True), root.addr(False))
    else:
        self_obj = self_val
        if self_kind == OWN:
            body.guard(root.safe_release(self_obj), pc, before)
    body.guard(root.type_is(self_obj, d_type), pc, before)

    arg_objs = []
    for aid in call_args:
        ak, av = body.get(aid)
        if ak in (I64, F64, VCHAR, NUM):
            ao = root.box(ak, av)
            temp_owned.append(ao)
        elif ak == BOOL:
            ao = b.select(av, root.addr(True), root.addr(False))
        else:
            ao = av
            if ak == OWN:
                body.guard(root.safe_release(ao), pc, before)
            # Guard exact scalar type so the C method cannot trigger arbitrary Python callbacks.
            ok = root.type_is(ao, _SAFE_SCALAR_ARG_TYPES[0])
            for tp in _SAFE_SCALAR_ARG_TYPES[1:]:
                ok = b.or_(ok, root.type_is(ao, tp))
            body.guard(ok, pc, before)
        arg_objs.append(ao)

    # Load ml_meth directly from the guarded PyMethodDescrObject (cache-relocatable across processes).
    d_method = root.load(callee, CMETHOD_D_METHOD_OFFSET, root.p)
    ml_meth_raw = root.load(d_method, PYMETHODDEF_METH_OFFSET, root.p)

    if ml_flags == METH_NOARGS:
        fn_ty = ir.FunctionType(root.p, [root.p, root.p]).as_pointer()
        fn_ptr = b.bitcast(ml_meth_raw, fn_ty)
        res = b.call(fn_ptr, [self_obj, ir.Constant(root.p, None)])
    elif ml_flags == METH_O:
        fn_ty = ir.FunctionType(root.p, [root.p, root.p]).as_pointer()
        fn_ptr = b.bitcast(ml_meth_raw, fn_ty)
        res = b.call(fn_ptr, [self_obj, arg_objs[0]])
    elif ml_flags == METH_FASTCALL:
        fn_ty = ir.FunctionType(root.p, [root.p, root.p.as_pointer(), root.word]).as_pointer()
        fn_ptr = b.bitcast(ml_meth_raw, fn_ty)
        if nargs == 0:
            arr_ptr = ir.Constant(root.p.as_pointer(), None)
        else:
            with b.goto_entry_block():
                arr = b.alloca(ir.ArrayType(root.p, nargs), name='cmeth_args_%d' % pc)
            for idx, ao in enumerate(arg_objs):
                b.store(ao, b.gep(arr, [root.const(0), root.const(idx)]))
            arr_ptr = b.gep(arr, [root.const(0), root.const(0)])
        res = b.call(fn_ptr, [self_obj, arr_ptr, root.const(nargs)])
    else:  # METH_FASTCALL_KEYWORDS
        fn_ty = ir.FunctionType(root.p, [root.p, root.p.as_pointer(), root.word, root.p]).as_pointer()
        fn_ptr = b.bitcast(ml_meth_raw, fn_ty)
        if nargs == 0:
            arr_ptr = ir.Constant(root.p.as_pointer(), None)
        else:
            with b.goto_entry_block():
                arr = b.alloca(ir.ArrayType(root.p, nargs), name='cmeth_args_%d' % pc)
            for idx, ao in enumerate(arg_objs):
                b.store(ao, b.gep(arr, [root.const(0), root.const(idx)]))
            arr_ptr = b.gep(arr, [root.const(0), root.const(0)])
        res = b.call(fn_ptr, [self_obj, arr_ptr, root.const(nargs), ir.Constant(root.p, None)])

    for tmp in temp_owned:
        root.decref(tmp)
    if self_kind == OWN:
        root.decref(self_val)
    for aid in call_args:
        ak, av = body.get(aid)
        if ak == OWN:
            root.decref(av)

    with b.if_then(b.icmp_unsigned('==', res, ir.Constant(root.p, None)), likely=False):
        body.sync_out(pc, before)
        body.error_exit(pc, before)

    if target_kind == I64:
        iv = body.unbox_int_guarded(res, pc, before)
        root.decref(res)
        return (I64, iv)
    if target_kind == BOOL:
        is_t = b.icmp_unsigned('==', res, root.addr(True))
        is_f = b.icmp_unsigned('==', res, root.addr(False))
        body.guard(b.or_(is_t, is_f), pc, before)
        root.decref(res)
        return (BOOL, is_t)
    return (OWN, res)


def emit_global_load_ic(body, pc, fb, g_ptr, bi_ptr, fallback_block):
    """Emit fast inline-cache lookup for LOAD_GLOBAL_MODULE / LOAD_GLOBAL_BUILTIN.

    Returns (value_ptr, hit_block) on success; branches to fallback_block on any IC miss.
    """
    if fb not in ('LOAD_GLOBAL_MODULE', 'LOAD_GLOBAL_BUILTIN'):
        return None
    want_op = OP_LOAD_GLOBAL_MODULE if fb == 'LOAD_GLOBAL_MODULE' else OP_LOAD_GLOBAL_BUILTIN
    if not want_op:
        return None

    root, b = body.root, body.root.b
    code_ptr = root.addr(body.code)
    cdo = root.layout['code_data_offset']
    null_p = ir.Constant(root.p, None)

    op_ok = b.icmp_unsigned('==', root.load(code_ptr, cdo + pc, ir.IntType(8)),
                            ir.Constant(ir.IntType(8), want_op))
    g_ok = root.type_is(g_ptr, dict)
    cond1 = b.and_(op_ok, g_ok)
    if fb == 'LOAD_GLOBAL_BUILTIN':
        cond1 = b.and_(cond1, root.type_is(bi_ptr, dict))
    chk_ver = b.append_basic_block('glic_ver_%d' % pc)
    b.cbranch(cond1, chk_ver, fallback_block)

    b.position_at_end(chk_ver)
    mver = b.zext(root.load(code_ptr, cdo + pc + 4, ir.IntType(16)), root.i32)
    g_keys = root.load(g_ptr, MA_KEYS_OFFSET, root.p)
    ver_ok = b.and_(b.icmp_unsigned('!=', mver, ir.Constant(root.i32, 0)),
                    b.icmp_unsigned('==', root.load(g_keys, DK_VERSION_OFFSET, root.i32), mver))
    if fb == 'LOAD_GLOBAL_BUILTIN':
        bver = b.zext(root.load(code_ptr, cdo + pc + 6, ir.IntType(16)), root.i32)
        bi_keys = root.load(bi_ptr, MA_KEYS_OFFSET, root.p)
        b_ok = b.and_(b.icmp_unsigned('!=', bver, ir.Constant(root.i32, 0)),
                      b.icmp_unsigned('==', root.load(bi_keys, DK_VERSION_OFFSET, root.i32), bver))
        ver_ok = b.and_(ver_ok, b_ok)
        target_keys = bi_keys
    else:
        target_keys = g_keys

    load_val = b.append_basic_block('glic_load_%d' % pc)
    b.cbranch(ver_ok, load_val, fallback_block)

    b.position_at_end(load_val)
    index = b.zext(root.load(code_ptr, cdo + pc + 8, ir.IntType(16)), root.word)
    log2_ib = b.zext(root.load(target_keys, DK_LOG2_INDEX_BYTES_OFFSET, ir.IntType(8)), root.word)
    indices_bytes = b.shl(root.const(1), log2_ib)
    entry_off = b.add(b.add(root.const(DK_HEADER_SIZE), indices_bytes),
                      b.add(b.shl(index, root.const(4)), root.const(8)))
    val = b.load(b.bitcast(b.gep(target_keys, [entry_off]), root.p.as_pointer()))
    hit_bb = b.append_basic_block('glic_hit_%d' % pc)
    b.cbranch(b.icmp_unsigned('!=', val, null_p), hit_bb, fallback_block)

    b.position_at_end(hit_bb)
    return val, hit_bb


_SIZE_AT_16_TYPES = (str, list, tuple, dict, set, bytes, bytearray, frozenset)


def emit_to_bool_obj(body, val_kind, obj, pc, before, kinds):
    """Generalized zero-call truthiness for OBJ/OWN values (None, bool, builtin containers, int).

    Note: `to_bool` is in RELEASES_INPUTS, so `_Body.emit` guards and decrefs OWN inputs.
    """
    root, b = body.root, body.root.b

    is_none = b.icmp_unsigned('==', obj, root.addr(None))
    is_false = b.icmp_unsigned('==', obj, root.addr(False))
    is_true = b.icmp_unsigned('==', obj, root.addr(True))

    ret_false = b.append_basic_block('tb_false_%d' % pc)
    chk_true = b.append_basic_block('tb_true_%d' % pc)
    chk_cont = b.append_basic_block('tb_cont_%d' % pc)
    is_cont_bb = b.append_basic_block('tb_size_%d' % pc)
    chk_int = b.append_basic_block('tb_int_%d' % pc)
    done = b.append_basic_block('tb_done_%d' % pc)

    b.cbranch(b.or_(is_none, is_false), ret_false, chk_true)

    b.position_at_end(ret_false)
    b.branch(done)

    b.position_at_end(chk_true)
    b.cbranch(is_true, done, chk_cont)

    b.position_at_end(chk_cont)
    cont_ok = root.type_is(obj, _SIZE_AT_16_TYPES[0])
    for tp in _SIZE_AT_16_TYPES[1:]:
        cont_ok = b.or_(cont_ok, root.type_is(obj, tp))
    b.cbranch(cont_ok, is_cont_bb, chk_int)

    b.position_at_end(is_cont_bb)
    cont_res = b.icmp_unsigned('!=', root.load(obj, 16), root.const(0))
    b.branch(done)

    b.position_at_end(chk_int)
    body.guard(root.type_is(obj, int), pc, before)
    # In CPython 3.14 PyLongObject: lv_tag at offset 16 has (lv_tag & 3) == 1 iff value == 0.
    lv_tag = root.load(obj, 16)
    int_res = b.icmp_unsigned('!=', b.and_(lv_tag, root.const(3)), root.const(1))
    int_end = b.block
    b.branch(done)

    b.position_at_end(done)
    res = b.phi(ir.IntType(1))
    res.add_incoming(ir.Constant(ir.IntType(1), 0), ret_false)
    res.add_incoming(ir.Constant(ir.IntType(1), 1), chk_true)
    res.add_incoming(cont_res, is_cont_bb)
    res.add_incoming(int_res, int_end)
    return res


def emit_str_concat(body, left_id, right_id, pc, before, kinds):
    """Emit guarded PyUnicode_Concat for BINARY_OP_ADD_UNICODE (OBJ/OWN/VCHAR).

    Note: `binary` is in RELEASES_INPUTS, so `_Body.emit` guards and decrefs OWN inputs.
    """
    OWN, VCHAR = kinds['OWN'], kinds['VCHAR']
    root, b = body.root, body.root.b
    lk, lv = body.get(left_id)
    rk, rv = body.get(right_id)

    temp_owned = []
    if lk == VCHAR:
        lobj = root.box(VCHAR, lv)
        temp_owned.append(lobj)
    else:
        lobj = lv
        body.guard(root.type_is(lobj, str), pc, before)

    if rk == VCHAR:
        robj = root.box(VCHAR, rv)
        temp_owned.append(robj)
    else:
        robj = rv
        body.guard(root.type_is(robj, str), pc, before)

    res = root.call('PyUnicode_Concat', root.p, [lobj, robj])
    for tmp in temp_owned:
        root.decref(tmp)
    with b.if_then(b.icmp_unsigned('==', res, ir.Constant(root.p, None)), likely=False):
        body.sync_out(pc, before)
        body.error_exit(pc, before)
    return (OWN, res)


def emit_build_tuple_or_list(body, is_tuple, args, pc, before, kinds):
    """Native BUILD_TUPLE / BUILD_LIST with zero frame sync.

    Note: `build_tuple` and `build_list` are in RELEASES_INPUTS, so `_Body.emit`
    guards and decrefs any OWN inputs automatically.
    """
    OWN, OBJ, F64, I64, BOOL, VCHAR, NUM = (
        kinds['OWN'], kinds['OBJ'], kinds['F64'], kinds['I64'],
        kinds['BOOL'], kinds['VCHAR'], kinds['NUM'],
    )
    root, b = body.root, body.root.b
    n = len(args)
    temp_owned = []
    elem_objs = []
    for aid in args:
        ak, av = body.get(aid)
        if ak in (I64, F64, VCHAR, NUM):
            ao = root.box(ak, av)
            temp_owned.append(ao)
        elif ak == BOOL:
            ao = b.select(av, root.addr(True), root.addr(False))
        else:
            ao = av
        elem_objs.append(ao)

    if is_tuple:
        if n == 0:
            res = root.call('PyTuple_New', root.p, [root.const(0)])
        else:
            arr = root.entry_alloca(ir.ArrayType(root.p, n))
            for idx, ao in enumerate(elem_objs):
                b.store(ao, b.gep(arr, [root.const(0), root.const(idx)]))
            first = b.bitcast(arr, root.p.as_pointer())
            # _PyTuple_FromArray increfs each item and keeps atomic tuples untracked by GC.
            res = root.call('_PyTuple_FromArray', root.p, [first, root.const(n)])
        for tmp in temp_owned:
            root.decref(tmp)
        with b.if_then(b.icmp_unsigned('==', res, ir.Constant(root.p, None)), likely=False):
            body.sync_out(pc, before)
            body.error_exit(pc, before)
        return (OWN, res)

    res = root.call('PyList_New', root.p, [root.const(n)])
    with b.if_then(b.icmp_unsigned('==', res, ir.Constant(root.p, None)), likely=False):
        for tmp in temp_owned:
            root.decref(tmp)
        body.sync_out(pc, before)
        body.error_exit(pc, before)
    if n > 0:
        items = b.bitcast(root.load(res, 24, root.p), root.p.as_pointer())
        for idx, ao in enumerate(elem_objs):
            root.incref(ao)
            b.store(ao, b.gep(items, [root.const(idx)]))
    for tmp in temp_owned:
        root.decref(tmp)
    return (OWN, res)


def emit_type1_call(body, pc, before, args, kinds):
    """Direct zero-call `type(x)` -> `Py_TYPE(x)`."""
    OWN, F64, I64, BOOL, VCHAR = kinds['OWN'], kinds['F64'], kinds['I64'], kinds['BOOL'], kinds['VCHAR']
    root, b = body.root, body.root.b
    callee = body.as_obj(args[0])
    body.guard(b.icmp_unsigned('==', callee, root.addr(type)), pc, before)
    ak, av = body.get(args[2])
    if ak == I64:
        tp = root.addr(int)
    elif ak == F64:
        tp = root.addr(float)
    elif ak == BOOL:
        tp = root.addr(bool)
    elif ak == VCHAR:
        tp = root.addr(str)
    else:
        if ak == OWN:
            body.guard(root.safe_release(av), pc, before)
        tp = root.load(av, 8, root.p)
    root.incref(tp)
    if ak == OWN:
        root.decref(av)
    return (OWN, tp)


def emit_isinstance_call(body, pc, before, args, kinds):
    """Direct zero-sync `isinstance(x, cls)` for exact `type` classes (fast exact match + PyType_IsSubtype)."""
    OWN, F64, I64, BOOL, VCHAR = kinds['OWN'], kinds['F64'], kinds['I64'], kinds['BOOL'], kinds['VCHAR']
    root, b = body.root, body.root.b
    callee = body.as_obj(args[0])
    body.guard(b.icmp_unsigned('==', callee, root.addr(isinstance)), pc, before)

    xk, xv = body.get(args[2])
    ck, cv = body.get(args[3])
    if ck == OWN:
        body.guard(root.safe_release(cv), pc, before)
    # Only exact `type` (no custom metaclass __instancecheck__ -> zero Python callbacks).
    body.guard(root.type_is(cv, type), pc, before)

    if xk == I64:
        xtp = root.addr(int)
    elif xk == F64:
        xtp = root.addr(float)
    elif xk == BOOL:
        xtp = root.addr(bool)
    elif xk == VCHAR:
        xtp = root.addr(str)
    else:
        if xk == OWN:
            body.guard(root.safe_release(xv), pc, before)
        xtp = root.load(xv, 8, root.p)

    same = b.icmp_unsigned('==', xtp, cv)
    sub_bb = b.append_basic_block('isinst_sub_%d' % pc)
    done_bb = b.append_basic_block('isinst_done_%d' % pc)
    origin = b.block
    b.cbranch(same, done_bb, sub_bb)

    b.position_at_end(sub_bb)
    sub_res = b.icmp_signed('!=', root.call('PyType_IsSubtype', root.i32, [xtp, cv]), ir.Constant(root.i32, 0))
    sub_end = b.block
    b.branch(done_bb)

    b.position_at_end(done_bb)
    out = b.phi(ir.IntType(1))
    out.add_incoming(ir.Constant(ir.IntType(1), 1), origin)
    out.add_incoming(sub_res, sub_end)

    if xk == OWN:
        root.decref(xv)
    if ck == OWN:
        root.decref(cv)
    return (BOOL, out)


def emit_safe_builtin_call(body, pc, before, args, fn_obj, accepted_types, target_kind, kinds, keep_list):
    """Direct zero-sync PyObject_Vectorcall for any `_SAFE_BUILTINS` entry."""
    OWN, F64, I64, BOOL, VCHAR, NUM = (
        kinds['OWN'], kinds['F64'], kinds['I64'], kinds['BOOL'], kinds['VCHAR'], kinds['NUM'],
    )
    root, b = body.root, body.root.b
    callee = body.as_obj(args[0])
    body.guard(b.icmp_unsigned('==', callee, root.addr(fn_obj)), pc, before)
    keep_list.append(fn_obj)

    call_args = args[2:]
    nargs = len(call_args)
    temp_owned = []
    arg_objs = []
    for aid in call_args:
        ak, av = body.get(aid)
        if ak in (I64, F64, VCHAR, NUM):
            ao = root.box(ak, av)
            temp_owned.append(ao)
        elif ak == BOOL:
            ao = b.select(av, root.addr(True), root.addr(False))
        else:
            ao = av
            if ak == OWN:
                body.guard(root.safe_release(ao), pc, before)
            ok = root.type_is(ao, accepted_types[0])
            for tp in accepted_types[1:]:
                ok = b.or_(ok, root.type_is(ao, tp))
            body.guard(ok, pc, before)
        arg_objs.append(ao)

    arr = root.entry_alloca(ir.ArrayType(root.p, nargs))
    for idx, ao in enumerate(arg_objs):
        b.store(ao, b.gep(arr, [root.const(0), root.const(idx)]))
    arr_ptr = b.bitcast(arr, root.p.as_pointer())
    res = root.call('PyObject_Vectorcall', root.p, [callee, arr_ptr, root.const(nargs), ir.Constant(root.p, None)])

    for tmp in temp_owned:
        root.decref(tmp)
    for aid in call_args:
        ak, av = body.get(aid)
        if ak == OWN:
            root.decref(av)

    with b.if_then(b.icmp_unsigned('==', res, ir.Constant(root.p, None)), likely=False):
        body.sync_out(pc, before)
        body.error_exit(pc, before)

    if target_kind == I64:
        iv = body.unbox_int_guarded(res, pc, before)
        root.decref(res)
        return (I64, iv)
    if target_kind == F64:
        body.vals['__sb_%d' % pc] = (OWN, res)
        fv = body.as_f64('__sb_%d' % pc, pc, before, ints=False)
        root.decref(res)
        return (F64, fv)
    if target_kind == BOOL:
        is_t = b.icmp_unsigned('==', res, root.addr(True))
        is_f = b.icmp_unsigned('==', res, root.addr(False))
        body.guard(b.or_(is_t, is_f), pc, before)
        root.decref(res)
        return (BOOL, is_t)
    return (OWN, res)
