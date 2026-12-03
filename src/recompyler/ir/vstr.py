"""Virtual ASCII String & Bytes Views (VSTR): zero-allocation byte-level operations.

Represents a non-escaping compact ASCII str or bytes slice as a 3-tuple of LLVM values:
    (ptr: i8*, length: i64, flags: i8)
where:
    flags & 0x03 = case_mode: 0 (raw), 1 (virtual .lower()), 2 (virtual .upper())
    flags & 0x04 = is_bytes:  0 (compact ASCII str), 4 (exact bytes)

All operations (strip/lstrip/rstrip, lower/upper, startswith/endswith, find, count,
s[a:b] slicing, ==/!= equality, `in`/`not in`, len, to_bool) compile to pure byte
arithmetic with zero heap allocations. Non-ASCII str deopts cleanly to CPython;
cold deopt materializes live VSTR locals into exact PyUnicodeObject / PyBytesObject.
"""
from llvmlite import ir

# Verified CPython 3.14 x64 struct offsets.
ASCII_LENGTH_OFFSET = 16
ASCII_STATE_OFFSET = 32
ASCII_DATA_OFFSET = 40
ASCII_COMPACT_MASK = 0x60  # compact (1<<5) | ascii (1<<6)

BYTES_LENGTH_OFFSET = 16
BYTES_DATA_OFFSET = 32

FLAG_CASE_MASK = 0x03
FLAG_BYTES_BIT = 0x04

VSTR_PRODUCERS = frozenset(('strip', 'lstrip', 'rstrip', 'lower', 'upper'))
VSTR_PREDICATES = frozenset(('startswith', 'endswith'))
VSTR_SCANS = frozenset(('find', 'count'))
VSTR_ALL_METHODS = VSTR_PRODUCERS | VSTR_PREDICATES | VSTR_SCANS


def _i8(v):
    return ir.Constant(ir.IntType(8), v)


def _fold_byte(b, ch, flags):
    """Branchless ASCII case fold: mode 0=raw, 1=lower, 2=upper."""
    mode = b.and_(flags, _i8(FLAG_CASE_MASK))
    is_upper = b.icmp_unsigned('<=', b.sub(ch, _i8(65)), _i8(25))
    is_lower = b.icmp_unsigned('<=', b.sub(ch, _i8(97)), _i8(25))
    lowered = b.select(is_upper, b.or_(ch, _i8(32)), ch)
    uppered = b.select(is_lower, b.and_(ch, _i8(0xDF)), ch)
    is_m1 = b.icmp_unsigned('==', mode, _i8(1))
    is_m2 = b.icmp_unsigned('==', mode, _i8(2))
    return b.select(is_m1, lowered, b.select(is_m2, uppered, ch))


def _is_space(b, ch, flags):
    """Exact whitespace match: str=[9..13, 28..31, 32], bytes=[9..13, 32]."""
    common = b.or_(
        b.icmp_unsigned('==', ch, _i8(32)),
        b.icmp_unsigned('<=', b.sub(ch, _i8(9)), _i8(4)),
    )
    is_bytes = b.icmp_unsigned('!=', b.and_(flags, _i8(FLAG_BYTES_BIT)), _i8(0))
    str_extra = b.and_(b.not_(is_bytes), b.icmp_unsigned('<=', b.sub(ch, _i8(28)), _i8(3)))
    return b.or_(common, str_extra)


def guard_compact_ascii(body, obj, pc, before):
    """Guard that obj is an exact compact ASCII str and return (ptr, length, flags=0)."""
    root, b = body.root, body.root.b
    body.guard(root.type_is(obj, str), pc, before)
    state = root.load(obj, ASCII_STATE_OFFSET, root.i32)
    is_ca = b.icmp_unsigned('==', b.and_(state, ir.Constant(root.i32, ASCII_COMPACT_MASK)),
                            ir.Constant(root.i32, ASCII_COMPACT_MASK))
    body.guard(is_ca, pc, before)
    length = root.load(obj, ASCII_LENGTH_OFFSET)
    ptr = b.gep(obj, [root.const(ASCII_DATA_OFFSET)])
    return (ptr, length, _i8(0))


def guard_bytes(body, obj, pc, before):
    """Guard that obj is exact bytes and return (ptr, length, flags=4)."""
    root, b = body.root, body.root.b
    body.guard(root.type_is(obj, bytes), pc, before)
    length = root.load(obj, BYTES_LENGTH_OFFSET)
    ptr = b.gep(obj, [root.const(BYTES_DATA_OFFSET)])
    return (ptr, length, _i8(FLAG_BYTES_BIT))


def as_vstr(body, val_id, pc, before, vstr_kind, *, expect_bytes=False):
    """Return (ptr, length, flags) for a VSTR or compact ASCII str / exact bytes OBJ."""
    kind, val = body.get(val_id)
    if kind == vstr_kind:
        if expect_bytes:
            body.guard(body.root.b.icmp_unsigned('!=', body.root.b.and_(val[2], _i8(FLAG_BYTES_BIT)), _i8(0)), pc, before)
        else:
            body.guard(body.root.b.icmp_unsigned('==', body.root.b.and_(val[2], _i8(FLAG_BYTES_BIT)), _i8(0)), pc, before)
        return val
    if expect_bytes:
        return guard_bytes(body, val, pc, before)
    return guard_compact_ascii(body, val, pc, before)


def as_vstr_matching(body, val_id, ref_flags, pc, before, vstr_kind):
    """Return (ptr, length, flags) for val_id matching ref_flags's str-vs-bytes kind."""
    kind, val = body.get(val_id)
    root, b = body.root, body.root.b
    if kind == vstr_kind:
        same_kind = b.icmp_unsigned(
            '==',
            b.and_(val[2], _i8(FLAG_BYTES_BIT)),
            b.and_(ref_flags, _i8(FLAG_BYTES_BIT)),
        )
        body.guard(same_kind, pc, before)
        return val
    is_bytes_ref = b.icmp_unsigned('!=', b.and_(ref_flags, _i8(FLAG_BYTES_BIT)), _i8(0))
    b_bb = b.append_basic_block('vm_bytes_%d' % pc)
    s_bb = b.append_basic_block('vm_str_%d' % pc)
    done = b.append_basic_block('vm_done_%d' % pc)
    b.cbranch(is_bytes_ref, b_bb, s_bb)

    b.position_at_end(b_bb)
    bp, bl, bf = guard_bytes(body, val, pc, before)
    b_end = b.block
    b.branch(done)

    b.position_at_end(s_bb)
    sp, sl, sf = guard_compact_ascii(body, val, pc, before)
    s_end = b.block
    b.branch(done)

    b.position_at_end(done)
    p = b.phi(root.p); p.add_incoming(bp, b_end); p.add_incoming(sp, s_end)
    l = b.phi(root.word); l.add_incoming(bl, b_end); l.add_incoming(sl, s_end)
    f = b.phi(ir.IntType(8)); f.add_incoming(bf, b_end); f.add_incoming(sf, s_end)
    return (p, l, f)


def emit_vstr_strip(body, vstr_val, method_name, pc):
    """Zero-allocation ASCII str / bytes strip / lstrip / rstrip."""
    root, b = body.root, body.root.b
    ptr, length, flags = vstr_val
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
        b.cbranch(_is_space(b, ch, flags), step, done)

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
        b.cbranch(_is_space(b, ch, flags), step, done)

        b.position_at_end(step)
        hi_phi.add_incoming(prev, step)
        b.branch(hdr)

        b.position_at_end(done)
        hi = hi_phi

    return (b.gep(ptr, [lo]), b.sub(hi, lo), flags)


def emit_vstr_case(body, vstr_val, method_name):
    """Zero-allocation virtual .lower() / .upper() preserving is_bytes bit."""
    b = body.root.b
    ptr, length, flags = vstr_val
    new_case = _i8(1 if method_name == 'lower' else 2)
    new_flags = b.or_(b.and_(flags, _i8(FLAG_BYTES_BIT)), new_case)
    return (ptr, length, new_flags)


def emit_vstr_slice(body, vstr_val, start_id, stop_id, pc, before, kinds):
    """Zero-allocation s[start:stop] on a VSTR returning (ptr + lo, hi - lo, flags)."""
    I64, OBJ, OWN = kinds['I64'], kinds['OBJ'], kinds['OWN']
    root, b = body.root, body.root.b
    ptr, length, flags = vstr_val
    zero = root.const(0)

    def _bound(bid, default_val, tag):
        bk, bv = body.get(bid)
        if bk == I64:
            v = b.select(b.icmp_signed('<', bv, zero), b.add(bv, length), bv)
        elif bk in (OBJ, OWN):
            is_none = b.icmp_unsigned('==', bv, root.addr(None))
            n_bb = b.append_basic_block('vsl_%s_n_%d' % (tag, pc))
            i_bb = b.append_basic_block('vsl_%s_i_%d' % (tag, pc))
            d_bb = b.append_basic_block('vsl_%s_d_%d' % (tag, pc))
            b.cbranch(is_none, n_bb, i_bb)
            b.position_at_end(n_bb)
            b.branch(d_bb)
            b.position_at_end(i_bb)
            iv = body.unbox_int_guarded(bv, pc, before)
            adj = b.select(b.icmp_signed('<', iv, zero), b.add(iv, length), iv)
            i_end = b.block
            b.branch(d_bb)
            b.position_at_end(d_bb)
            v = b.phi(root.word)
            v.add_incoming(default_val, n_bb)
            v.add_incoming(adj, i_end)
        else:
            raise ValueError('unsupported vstr slice bound kind: %s' % bk)
        v = b.select(b.icmp_signed('<', v, zero), zero, v)
        return b.select(b.icmp_signed('>', v, length), length, v)

    lo = _bound(start_id, zero, 'lo')
    hi = _bound(stop_id, length, 'hi')
    new_len = b.select(b.icmp_signed('>', hi, lo), b.sub(hi, lo), zero)
    return (b.gep(ptr, [lo]), new_len, flags)


def emit_vstr_eq(body, left_id, right_id, pc, before, vstr_kind):
    """Zero-allocation byte equality (==) when at least one operand is VSTR."""
    root, b = body.root, body.root.b
    lk, _ = body.get(left_id)
    if lk == vstr_kind:
        lp, ll, lf = body.get(left_id)[1]
        rp, rl, rf = as_vstr_matching(body, right_id, lf, pc, before, vstr_kind)
    else:
        rp, rl, rf = body.get(right_id)[1]
        lp, ll, lf = as_vstr_matching(body, left_id, rf, pc, before, vstr_kind)

    zero = root.const(0)
    one = root.const(1)
    hdr = b.append_basic_block('veq_hdr_%d' % pc)
    cmp_bb = b.append_basic_block('veq_cmp_%d' % pc)
    step = b.append_basic_block('veq_step_%d' % pc)
    ret_t = b.append_basic_block('veq_t_%d' % pc)
    ret_f = b.append_basic_block('veq_f_%d' % pc)
    done = b.append_basic_block('veq_d_%d' % pc)

    origin = b.block
    b.cbranch(b.icmp_signed('==', ll, rl), hdr, ret_f)

    b.position_at_end(hdr)
    idx = b.phi(root.word)
    idx.add_incoming(zero, origin)
    b.cbranch(b.icmp_signed('<', idx, ll), cmp_bb, ret_t)

    b.position_at_end(cmp_bb)
    lc = _fold_byte(b, b.load(b.gep(lp, [idx])), lf)
    rc = _fold_byte(b, b.load(b.gep(rp, [idx])), rf)
    b.cbranch(b.icmp_unsigned('==', lc, rc), step, ret_f)

    b.position_at_end(step)
    idx_next = b.add(idx, one)
    idx.add_incoming(idx_next, step)
    b.branch(hdr)

    b.position_at_end(ret_t)
    b.branch(done)

    b.position_at_end(ret_f)
    b.branch(done)

    b.position_at_end(done)
    res = b.phi(ir.IntType(1))
    res.add_incoming(ir.Constant(ir.IntType(1), 1), ret_t)
    res.add_incoming(ir.Constant(ir.IntType(1), 0), ret_f)
    return res


def emit_vstr_starts_ends(body, vstr_val, pat_val_id, is_end, pc, before, vstr_kind):
    """Zero-allocation ASCII str / bytes startswith / endswith returning i1."""
    root, b = body.root, body.root.b
    s_ptr, s_len, s_flags = vstr_val
    p_ptr, p_len, p_flags = as_vstr_matching(body, pat_val_id, s_flags, pc, before, vstr_kind)
    zero = root.const(0)
    one = root.const(1)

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
    sc = _fold_byte(b, b.load(b.gep(base, [idx])), s_flags)
    pc_b = _fold_byte(b, b.load(b.gep(p_ptr, [idx])), p_flags)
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
    """Zero-allocation ASCII str / bytes find(sub) returning i64 index or -1."""
    root, b = body.root, body.root.b
    s_ptr, s_len, s_flags = vstr_val
    p_ptr, p_len, p_flags = as_vstr_matching(body, pat_val_id, s_flags, pc, before, vstr_kind)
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
    sc = _fold_byte(b, b.load(b.gep(s_ptr, [b.add(i_phi, j_phi)])), s_flags)
    pc_b = _fold_byte(b, b.load(b.gep(p_ptr, [j_phi])), p_flags)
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
    """Zero-allocation non-overlapping ASCII str / bytes count(sub) returning i64."""
    root, b = body.root, body.root.b
    s_ptr, s_len, s_flags = vstr_val
    p_ptr, p_len, p_flags = as_vstr_matching(body, pat_val_id, s_flags, pc, before, vstr_kind)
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
    sc = _fold_byte(b, b.load(b.gep(s_ptr, [b.add(i_phi, j_phi)])), s_flags)
    pc_b = _fold_byte(b, b.load(b.gep(p_ptr, [j_phi])), p_flags)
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
    """Materialize a VSTR (ptr, length, flags) into an exact PyUnicodeObject or PyBytesObject."""
    b = root.b
    ptr, length, flags = vstr_val
    zero = root.const(0)
    one = root.const(1)
    is_bytes = b.icmp_unsigned('!=', b.and_(flags, _i8(FLAG_BYTES_BIT)), _i8(0))

    b_alloc = b.append_basic_block('box_vbytes')
    s_alloc = b.append_basic_block('box_vuni')
    fill_init = b.append_basic_block('box_vstr_init')
    hdr = b.append_basic_block('box_vstr_h')
    body_bb = b.append_basic_block('box_vstr_b')
    done = b.append_basic_block('box_vstr_d')
    b.cbranch(is_bytes, b_alloc, s_alloc)

    b.position_at_end(b_alloc)
    b_obj = root.call('PyBytes_FromStringAndSize', root.p, [ir.Constant(root.p, None), length])
    root.check_alloc(b_obj)
    b_dst = b.gep(b_obj, [root.const(BYTES_DATA_OFFSET)])
    b_end = b.block
    b.branch(fill_init)

    b.position_at_end(s_alloc)
    s_obj = root.call('PyUnicode_New', root.p, [length, ir.Constant(root.i32, 127)])
    root.check_alloc(s_obj)
    s_dst = b.gep(s_obj, [root.const(ASCII_DATA_OFFSET)])
    s_end = b.block
    b.branch(fill_init)

    b.position_at_end(fill_init)
    obj = b.phi(root.p); obj.add_incoming(b_obj, b_end); obj.add_incoming(s_obj, s_end)
    dst = b.phi(root.p); dst.add_incoming(b_dst, b_end); dst.add_incoming(s_dst, s_end)
    b.branch(hdr)

    b.position_at_end(hdr)
    idx = b.phi(root.word)
    idx.add_incoming(zero, fill_init)
    b.cbranch(b.icmp_signed('<', idx, length), body_bb, done)

    b.position_at_end(body_bb)
    ch = _fold_byte(b, b.load(b.gep(ptr, [idx])), flags)
    b.store(ch, b.gep(dst, [idx]))
    idx_next = b.add(idx, one)
    idx.add_incoming(idx_next, body_bb)
    b.branch(hdr)

    b.position_at_end(done)
    return obj
