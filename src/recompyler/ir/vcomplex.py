"""Unboxed Complex Numbers (VCOMPLEX): two-register (real: f64, imag: f64) representation.

Eliminates PyComplexObject heap allocations for complex arithmetic (+, -, *, unary -),
.real/.imag attribute loads, ==/!= comparisons, truthiness, and complex(r, i) construction.
"""
from llvmlite import ir

COMPLEX_REAL_OFFSET = 16
COMPLEX_IMAG_OFFSET = 24


def as_vcomplex(body, val_id, pc, before, kinds):
    """Return (re: f64, im: f64) for VCOMPLEX, F64, I64, or boxed exact complex OBJ."""
    VCOMPLEX, F64, I64 = kinds['VCOMPLEX'], kinds['F64'], kinds['I64']
    root, b = body.root, body.root.b
    kind, val = body.get(val_id)
    if kind == VCOMPLEX:
        return val
    if kind == F64:
        return (val, ir.Constant(root.dbl, 0.0))
    if kind == I64:
        return (body.as_f64(val_id, pc, before), ir.Constant(root.dbl, 0.0))
    body.guard(root.type_is(val, complex), pc, before)
    re = root.load(val, COMPLEX_REAL_OFFSET, root.dbl)
    im = root.load(val, COMPLEX_IMAG_OFFSET, root.dbl)
    return (re, im)


def emit_complex_binary(body, symbol, left_id, right_id, pc, before, kinds):
    """Exact IEEE-754 complex +, -, * in two f64 registers."""
    b = body.root.b
    r1, i1 = as_vcomplex(body, left_id, pc, before, kinds)
    r2, i2 = as_vcomplex(body, right_id, pc, before, kinds)
    if symbol == '+':
        return (b.fadd(r1, r2), b.fadd(i1, i2))
    if symbol == '-':
        return (b.fsub(r1, r2), b.fsub(i1, i2))
    if symbol == '*':
        # Exact CPython _Py_c_prod: (r1*r2 - i1*i2, r1*i2 + i1*r2)
        re = b.fsub(b.fmul(r1, r2), b.fmul(i1, i2))
        im = b.fadd(b.fmul(r1, i2), b.fmul(i1, r2))
        return (re, im)
    raise ValueError('unsupported complex binary op: %s' % symbol)


def emit_complex_eq(body, left_id, right_id, is_ne, pc, before, kinds):
    """Exact complex == / != comparison (handles NaN via ordered == / unordered !=)."""
    b = body.root.b
    r1, i1 = as_vcomplex(body, left_id, pc, before, kinds)
    r2, i2 = as_vcomplex(body, right_id, pc, before, kinds)
    eq = b.and_(b.fcmp_ordered('==', r1, r2), b.fcmp_ordered('==', i1, i2))
    return b.not_(eq) if is_ne else eq


def emit_complex_to_bool(root, val):
    """Exact complex truthiness: real != 0.0 or imag != 0.0."""
    b = root.b
    z = ir.Constant(root.dbl, 0.0)
    re, im = val
    return b.or_(b.fcmp_unordered('!=', re, z), b.fcmp_unordered('!=', im, z))


def emit_box_vcomplex(root, val):
    """Materialize (re, im) into an exact PyComplexObject via PyComplex_FromDoubles."""
    re, im = val
    obj = root.call('PyComplex_FromDoubles', root.p, [re, im])
    root.check_alloc(obj)
    return obj
