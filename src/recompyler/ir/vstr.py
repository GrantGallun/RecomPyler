"""Virtual ASCII String Views (VSTR): zero-allocation byte-level string operations.

Represents a non-escaping compact ASCII string slice as a 3-tuple of LLVM values:
    (ptr: i8*, length: i64, case_mode: i8)
where case_mode is 0 (raw), 1 (virtual .lower()), or 2 (virtual .upper()).

All operations (strip/lstrip/rstrip, lower/upper, startswith/endswith, find, count,
len, to_bool) compile to pure byte arithmetic with zero heap allocations. Any non-ASCII
string deoptimizes to CPython; any cold deopt materializes live VSTR locals back into
exact PyUnicodeObject instances via PyUnicode_New.
"""
from llvmlite import ir

# Verified CPython 3.14 x64 PyASCIIObject offsets & state bitmask.
ASCII_LENGTH_OFFSET = 16
ASCII_STATE_OFFSET = 32
ASCII_DATA_OFFSET = 40
ASCII_COMPACT_MASK = 0x60  # compact (1<<5) | ascii (1<<6)

VSTR_PRODUCERS = frozenset(('strip', 'lstrip', 'rstrip', 'lower', 'upper'))
VSTR_PREDICATES = frozenset(('startswith', 'endswith'))
VSTR_SCANS = frozenset(('find', 'count'))
VSTR_ALL_METHODS = VSTR_PRODUCERS | VSTR_PREDICATES | VSTR_SCANS


def _i8(v):
    return ir.Constant(ir.IntType(8), v)


def _fold_byte(b, ch, mode):
    """Branchless ASCII case fold: mode 0=raw, 1=lower, 2=upper."""
    is_upper = b.icmp_unsigned('<=', b.sub(ch, _i8(65)), _i8(25))
    is_lower = b.icmp_unsigned('<=', b.sub(ch, _i8(97)), _i8(25))
    lowered = b.select(is_upper, b.or_(ch, _i8(32)), ch)
    uppered = b.select(is_lower, b.and_(ch, _i8(0xDF)), ch)
    is_m1 = b.icmp_unsigned('==', mode, _i8(1))
    is_m2 = b.icmp_unsigned('==', mode, _i8(2))
    return b.select(is_m1, lowered, b.select(is_m2, uppered, ch))


def _is_ascii_space(b, ch):
    """Exact match for Python str.isspace() on ASCII bytes: [9..13, 28..31, 32]."""
    return b.or_(
        b.icmp_unsigned('==', ch, _i8(32)),
        b.or_(
            b.icmp_unsigned('<=', b.sub(ch, _i8(9)), _i8(4)),
            b.icmp_unsigned('<=', b.sub(ch, _i8(28)), _i8(3)),
        ),
    )


def guard_compact_ascii(body, obj, pc, before):
    """Guard that obj is an exact compact ASCII str and return (ptr, length, mode=0)."""
    root, b = body.root, body.root.b
    body.guard(root.type_is(obj, str), pc, before)
    state = root.load(obj, ASCII_STATE_OFFSET, root.i32)
    is_ca = b.icmp_unsigned('==', b.and_(state, ir.Constant(root.i32, ASCII_COMPACT_MASK)),
                            ir.Constant(root.i32, ASCII_COMPACT_MASK))
    body.guard(is_ca, pc, before)
    length = root.load(obj, ASCII_LENGTH_OFFSET)
    ptr = b.gep(obj, [root.const(ASCII_DATA_OFFSET)])
    return (ptr, length, _i8(0))


def as_vstr(body, val_id, pc, before, vstr_kind):
    """Return (ptr, length, mode) for a VSTR or compact ASCII OBJ value."""
    kind, val = body.get(val_id)
    if kind == vstr_kind:
        return val
    return guard_compact_ascii(body, val, pc, before)


def emit_vstr_strip(body, vstr_val, method_name, pc):
    """Zero-allocation ASCII strip / lstrip / rstrip returning (new_ptr, new_len, mode)."""
    root, b = body.root, body.root.b
    ptr, length, mode = vstr_val
    zero = root.const(0)
    one = root.const(1)

    lo = zero
    hi = length

    if method_name in ('strip', 'lstrip'):
        entry_bb = b.block
        hdr = b.append_basic_block('vstrip_lh_%d' % pc)
        chk = b.append_basic_block('vstrip_lc_%d' % pc)
        step = b.append_basic_block('vstrip_ls_%d' % pc)
        done = b.append_basic_block('vstrip_ld_%d' % pc)
        b.branch(hdr)

        b.position_at_end(hdr)
        lo_phi = b.phi(root.word)
        lo_phi.add_incoming(zero, entry_bb)
        b.cbranch(b.icmp_signed('<', lo_phi, hi), chk, done)

        b.position_at_end(chk)
        ch = b.load(b.gep(ptr, [lo_phi]))
        b.cbranch(_is_ascii_space(b, ch), step, done)

        b.position_at_end(step)
        lo_next = b.add(lo_phi, one)
        lo_phi.add_incoming(lo_next, step)
        b.branch(hdr)

        b.position_at_end(done)
        lo = lo_phi

    if method_name in ('strip', 'rstrip'):
        entry_bb = b.block
        hdr = b.append_basic_block('vstrip_rh_%d' % pc)
        chk = b.append_basic_block('vstrip_rc_%d' % pc)
        step = b.append_basic_block('vstrip_rs_%d' % pc)
        done = b.append_basic_block('vstrip_rd_%d' % pc)
        b.branch(hdr)

        b.position_at_end(hdr)
        hi_phi = b.phi(root.word)
        hi_phi.add_incoming(hi, entry_bb)
        b.cbranch(b.icmp_signed('>', hi_phi, lo), chk, done)

        b.position_at_end(chk)
        prev = b.sub(hi_phi, one)
        ch = b.load(b.gep(ptr, [prev]))
        b.cbranch(_is_ascii_space(b, ch), step, done)

        b.position_at_end(step)
        hi_phi.add_incoming(prev, step)
        b.branch(hdr)

        b.position_at_end(done)
        hi = hi_phi

    new_ptr = b.gep(ptr, [lo])
    new_len = b.sub(hi, lo)
    return (new_ptr, new_len, mode)


def emit_vstr_case(vstr_val, method_name):
    """Zero-allocation virtual .lower() / .upper()."""
    ptr, length, _ = vstr_val
    return (ptr, length, _i8(1 if method_name == 'lower' else 2))


def emit_vstr_starts_ends(body, vstr_val, pat_val_id, is_end, pc, before, vstr_kind):
    """Zero-allocation ASCII startswith / endswith returning i1."""
    root, b = body.root, body.root.b
    s_ptr, s_len, s_mode = vstr_val
    p_ptr, p_len, p_mode = as_vstr(body, pat_val_id, pc, before, vstr_kind)
    zero = root.const(0)
    one = root.const(1)

    origin = b.block
    loop_init = b.append_basic_block('vse_init_%d' % pc)
    hdr = b.append_basic_block('vse_hdr_%d' % pc)
    cmp_bb = b.append_basic_block('vse_cmp_%d' % pc)
    step = b.append_basic_block('vse_step_%d' % pc)
    ret_true = b.append_basic_block('vse_true_%d' % pc)
    ret_false = b.append_basic_block('vse_false_%d' % pc)
    done = b.append_basic_block('vse_done_%d' % pc)

    b.cbranch(b.icmp_signed('<', s_len, p_len), ret_false, loop_init)

    b.position_at_end(loop_init)
    base = b.gep(s_ptr, [b.sub(s_len, p_len)]) if is_end else s_ptr
    b.branch(hdr)

    b.position_at_end(hdr)
    idx = b.phi(root.word)
    idx.add_incoming(zero, loop_init)
    b.cbranch(b.icmp_signed('<', idx, p_len), cmp_bb, ret_true)

    b.position_at_end(cmp_bb)
    sc = _fold_byte(b, b.load(b.gep(base, [idx])), s_mode)
    pc_b = _fold_byte(b, b.load(b.gep(p_ptr, [idx])), p_mode)
    b.cbranch(b.icmp_unsigned('==', sc, pc_b), step, ret_false)

    b.position_at_end(step)
    idx_next = b.add(idx, one)
    idx.add_incoming(idx_next, step)
    b.branch(hdr)

    b.position_at_end(ret_true)
    b.branch(done)

    b.position_at_end(ret_false)
    b.branch(done)

    b.position_at_end(done)
    res = b.phi(ir.IntType(1))
    res.add_incoming(ir.Constant(ir.IntType(1), 1), ret_true)
    res.add_incoming(ir.Constant(ir.IntType(1), 0), ret_false)
    return res


def emit_vstr_find(body, vstr_val, pat_val_id, pc, before, vstr_kind):
    """Zero-allocation ASCII find(sub) returning i64 index or -1."""
    root, b = body.root, body.root.b
    s_ptr, s_len, s_mode = vstr_val
    p_ptr, p_len, p_mode = as_vstr(body, pat_val_id, pc, before, vstr_kind)
    zero = root.const(0)
    one = root.const(1)
    neg1 = root.const(-1)

    chk_len = b.append_basic_block('vf_len_%d' % pc)
    outer_init = b.append_basic_block('vf_oi_%d' % pc)
    outer_hdr = b.append_basic_block('vf_oh_%d' % pc)
    inner_hdr = b.append_basic_block('vf_ih_%d' % pc)
    inner_cmp = b.append_basic_block('vf_ic_%d' % pc)
    inner_step = b.append_basic_block('vf_is_%d' % pc)
    outer_step = b.append_basic_block('vf_os_%d' % pc)
    found_bb = b.append_basic_block('vf_fnd_%d' % pc)
    miss_bb = b.append_basic_block('vf_miss_%d' % pc)
    empty_bb = b.append_basic_block('vf_emp_%d' % pc)
    done = b.append_basic_block('vf_done_%d' % pc)

    b.cbranch(b.icmp_signed('==', p_len, zero), empty_bb, chk_len)

    b.position_at_end(empty_bb)
    b.branch(done)

    b.position_at_end(chk_len)
    b.cbranch(b.icmp_signed('>', p_len, s_len), miss_bb, outer_init)

    b.position_at_end(outer_init)
    limit = b.sub(s_len, p_len)
    b.branch(outer_hdr)

    b.position_at_end(outer_hdr)
    i_phi = b.phi(root.word)
    i_phi.add_incoming(zero, outer_init)
    b.cbranch(b.icmp_signed('<=', i_phi, limit), inner_hdr, miss_bb)

    b.position_at_end(inner_hdr)
    j_phi = b.phi(root.word)
    j_phi.add_incoming(zero, outer_hdr)
    b.cbranch(b.icmp_signed('<', j_phi, p_len), inner_cmp, found_bb)

    b.position_at_end(inner_cmp)
    sc = _fold_byte(b, b.load(b.gep(s_ptr, [b.add(i_phi, j_phi)])), s_mode)
    pc_b = _fold_byte(b, b.load(b.gep(p_ptr, [j_phi])), p_mode)
    b.cbranch(b.icmp_unsigned('==', sc, pc_b), inner_step, outer_step)

    b.position_at_end(inner_step)
    j_next = b.add(j_phi, one)
    j_phi.add_incoming(j_next, inner_step)
    b.branch(inner_hdr)

    b.position_at_end(outer_step)
    i_next = b.add(i_phi, one)
    i_phi.add_incoming(i_next, outer_step)
    b.branch(outer_hdr)

    b.position_at_end(found_bb)
    b.branch(done)

    b.position_at_end(miss_bb)
    b.branch(done)

    b.position_at_end(done)
    res = b.phi(root.word)
    res.add_incoming(zero, empty_bb)
    res.add_incoming(i_phi, found_bb)
    res.add_incoming(neg1, miss_bb)
    return res


def emit_vstr_count(body, vstr_val, pat_val_id, pc, before, vstr_kind):
    """Zero-allocation non-overlapping ASCII count(sub) returning i64."""
    root, b = body.root, body.root.b
    s_ptr, s_len, s_mode = vstr_val
    p_ptr, p_len, p_mode = as_vstr(body, pat_val_id, pc, before, vstr_kind)
    zero = root.const(0)
    one = root.const(1)

    empty_bb = b.append_basic_block('vc_emp_%d' % pc)
    chk_len = b.append_basic_block('vc_len_%d' % pc)
    zero_bb = b.append_basic_block('vc_zero_%d' % pc)
    outer_init = b.append_basic_block('vc_oi_%d' % pc)
    outer_hdr = b.append_basic_block('vc_oh_%d' % pc)
    inner_hdr = b.append_basic_block('vc_ih_%d' % pc)
    inner_cmp = b.append_basic_block('vc_ic_%d' % pc)
    inner_step = b.append_basic_block('vc_is_%d' % pc)
    hit_bb = b.append_basic_block('vc_hit_%d' % pc)
    miss_step = b.append_basic_block('vc_ms_%d' % pc)
    loop_done = b.append_basic_block('vc_ld_%d' % pc)
    done = b.append_basic_block('vc_done_%d' % pc)

    b.cbranch(b.icmp_signed('==', p_len, zero), empty_bb, chk_len)

    b.position_at_end(empty_bb)
    emp_res = b.add(s_len, one)
    b.branch(done)

    b.position_at_end(chk_len)
    b.cbranch(b.icmp_signed('>', p_len, s_len), zero_bb, outer_init)

    b.position_at_end(zero_bb)
    b.branch(done)

    b.position_at_end(outer_init)
    limit = b.sub(s_len, p_len)
    b.branch(outer_hdr)

    b.position_at_end(outer_hdr)
    i_phi = b.phi(root.word)
    c_phi = b.phi(root.word)
    i_phi.add_incoming(zero, outer_init)
    c_phi.add_incoming(zero, outer_init)
    b.cbranch(b.icmp_signed('<=', i_phi, limit), inner_hdr, loop_done)

    b.position_at_end(inner_hdr)
    j_phi = b.phi(root.word)
    j_phi.add_incoming(zero, outer_hdr)
    b.cbranch(b.icmp_signed('<', j_phi, p_len), inner_cmp, hit_bb)

    b.position_at_end(inner_cmp)
    sc = _fold_byte(b, b.load(b.gep(s_ptr, [b.add(i_phi, j_phi)])), s_mode)
    pc_b = _fold_byte(b, b.load(b.gep(p_ptr, [j_phi])), p_mode)
    b.cbranch(b.icmp_unsigned('==', sc, pc_b), inner_step, miss_step)

    b.position_at_end(inner_step)
    j_next = b.add(j_phi, one)
    j_phi.add_incoming(j_next, inner_step)
    b.branch(inner_hdr)

    b.position_at_end(hit_bb)
    i_hit = b.add(i_phi, p_len)
    c_hit = b.add(c_phi, one)
    i_phi.add_incoming(i_hit, hit_bb)
    c_phi.add_incoming(c_hit, hit_bb)
    b.branch(outer_hdr)

    b.position_at_end(miss_step)
    i_miss = b.add(i_phi, one)
    i_phi.add_incoming(i_miss, miss_step)
    c_phi.add_incoming(c_phi, miss_step)
    b.branch(outer_hdr)

    b.position_at_end(loop_done)
    b.branch(done)

    b.position_at_end(done)
    res = b.phi(root.word)
    res.add_incoming(emp_res, empty_bb)
    res.add_incoming(zero, zero_bb)
    res.add_incoming(c_phi, loop_done)
    return res


def emit_box_vstr(root, vstr_val):
    """Materialize a VSTR (ptr, length, mode) into an exact compact ASCII PyUnicodeObject."""
    b = root.b
    ptr, length, mode = vstr_val
    obj = root.call('PyUnicode_New', root.p, [length, ir.Constant(root.i32, 127)])
    root.check_alloc(obj)
    dst = b.gep(obj, [root.const(ASCII_DATA_OFFSET)])
    zero = root.const(0)
    one = root.const(1)

    entry_bb = b.block
    hdr = b.append_basic_block('box_vstr_h')
    body_bb = b.append_basic_block('box_vstr_b')
    done = b.append_basic_block('box_vstr_d')
    b.branch(hdr)

    b.position_at_end(hdr)
    idx = b.phi(root.word)
    idx.add_incoming(zero, entry_bb)
    b.cbranch(b.icmp_signed('<', idx, length), body_bb, done)

    b.position_at_end(body_bb)
    ch = _fold_byte(b, b.load(b.gep(ptr, [idx])), mode)
    b.store(ch, b.gep(dst, [idx]))
    idx_next = b.add(idx, one)
    idx.add_incoming(idx_next, body_bb)
    b.branch(hdr)

    b.position_at_end(done)
    return obj
