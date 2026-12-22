"""Runtime requirements of a compiled stencil, independent of the source frontend.

Only a closed set of scalar instructions can be linked without CPython. Keep
unknown instructions, guards and spec extensions on the hosted path.
"""
from . import _stencil_compile as st


_SCALAR_OPS = frozenset(getattr(st, 'ST_' + name) for name in """
    CONST_I64 CONST_F64 MOV I64_TO_F64 I64_TO_F64_EXACT
    IADD ISUB IMUL IFLOORDIV IMOD IAND IOR IXOR ILSHIFT IRSHIFT INEG IABS
    IMUL_ADD_MASK IMUL_SUB_MASK IADD_MASK ISUB_MASK IMUL_MASK ILSHIFT_MASK
    FADD FSUB FMUL FDIV FNEG FABS
    BR_ILT BR_ILE BR_IEQ BR_INE BR_IGT BR_IGE
    BR_FLT BR_FLE BR_FEQ BR_FNE BR_FGT BR_FGE
    JMP POLL_BREAKER RANGE_NEXT RET_I64 RET_F64 RET_BOOL RET_NONE RET_ARG DEOPT
""".split())

_NAMES = {value: name for name, value in vars(st).items()
          if name.startswith('ST_') and isinstance(value, int)
          and not name.startswith(('ST_ARG_', 'ST_GUARD_', 'ST_HELPER_', 'ST_OSR_'))}


def runtime_dependencies(spec):
    """Return blockers for a scalar executable using fixed builtins and checked exits.

    A DEOPT becomes a nonzero process exit. A poll of the Python eval breaker
    disappears in an executable with OS signal handling. This examines the
    compiler's own spec, never a serialized or untrusted instruction stream.
    """
    args, _, instructions, flags, _, extra = spec
    needs = set()
    if any(kind not in (st.ST_ARG_I64, st.ST_ARG_F64) for _, kind, _ in args):
        needs.add('object or buffer arguments')
    if flags & ~(st.ST_GUARD_RANGE | st.ST_GUARD_ABS):
        needs.add('runtime guards')
    if len(extra) != 8:
        needs.add('extended runtime metadata')
    for label, value in zip(('global bindings', 'field layout', 'field writes',
                             'local arrays', None, 'callable bindings',
                             'method bindings', 'Python frame resumption'), extra):
        if label and value:
            needs.add(label)
    for op, *_ in instructions:
        if op not in _SCALAR_OPS:
            needs.add(_NAMES.get(op, f'unknown operation {op}'))
    return tuple(sorted(needs))
