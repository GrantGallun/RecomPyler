"""Scalar stencil emission shared by guarded loops and return paths.

The front end resolves Python values with number(). Hosted regions reserve
slots 0..4 for their entry ABI. Standalone parameters start at slot zero.
"""
from . import _stencil_ops as st


class Decline(Exception):
    pass


def require(ok):
    if not ok:
        raise Decline


I, F = st.T_I64, st.T_F64


class ScalarBuilder:
    def __init__(self, code, *, first_slot=5):
        self.code = code
        self.rows = []
        self.constants = {}
        self.next = first_slot
        self.locals = {}
        self.fresh = set()

    def number(self, value):
        require(value[0] in (I, F))
        return value

    def slot(self, width=1):
        self.next += width
        require(self.next <= st.STENCIL_MAX_SLOTS)
        return self.next - width

    def emit(self, op, sa=0, sb=0, sd=0, imm=0, tgt=-1):
        self.rows.append([op, sa*8, sb*8, sd*8, imm, tgt])
        return self.rows[-1]

    def constant(self, value):
        if type(value) is int and -(1 << 63) <= value < 1 << 63:
            kind, bits = I, st._i64_bits(value)
        elif type(value) is float and st.math.isfinite(value):
            kind, bits = F, st._f64_bits(value)
        else:
            raise Decline
        key = kind, bits
        if key not in self.constants:
            self.constants[key] = self.slot()
        return kind, self.constants[key]

    def convert(self, item, exact=False):
        kind, src = self.number(item)
        if kind == F:
            return src
        dst = self.slot()
        self.emit(st.ST_I64_TO_F64_EXACT if exact else st.ST_I64_TO_F64, sa=src, sd=dst)
        return dst

    def binary(self, op, x, y, *, dst=None, integers=None, standalone=False):
        lt, a = self.number(x)
        rt, b = self.number(y)
        if dst is None:
            dst = self.slot()
        if lt == rt == I and op not in st._TRUEDIV_OPS:
            # Hosted partial paths have no helper bindings.
            require(standalone or op in st._I_BINOPS)
            require(st._emit_integer_binary(op, a, b, dst, self.emit, integers,
                                            lambda _, operand: self.constant(operand)[1]))
            return I, dst
        require(st._emit_float_binary(op, lt, a, rt, b, dst, self.emit, lambda _: self.slot(),
                                      standalone=standalone))
        return F, dst

    def branch_zero(self, src, truth):
        return self.emit(st.ST_BR_INE if truth else st.ST_BR_IEQ, src, self.constant(0)[1])

    def branch(self, cond, truth):
        require(cond[0] == "compare")
        _, cmp, x, y = cond
        if x[0] == y[0] == I:
            return self.emit((st._I_CMP if truth else st._I_CMP_NEG)[cmp], x[1], y[1])
        a, b = self.convert(x, True), self.convert(y, True)
        br = self.emit(st._F_CMP[cmp], a, b)
        if truth:
            return br
        br[5] = len(self.rows)+1
        return self.emit(st.ST_JMP)

    def join(self, incoming, stack, defined, reachable):
        # Each incoming edge needs an empty stack. Only definitions shared
        # by all reachable predecessors survive the join.
        for jump, inputs in incoming:
            require(not stack)
            jump[5] = len(self.rows)
            defined = defined & inputs if reachable else inputs.copy()
            reachable = True
        return defined, reachable

    def finish(self):
        prologue = [(st.ST_CONST_I64 if k == I else st.ST_CONST_F64, 0, 0, slot*8, bits, 0)
                    for (k, bits), slot in self.constants.items()]
        instrs = st._relocate(prologue, self.rows)
        require(instrs is not None)
        return instrs


def _compile_scalar_entry(code, kinds, ops):
    """Lower a closed straight-line entry with exact numeric wire arguments."""
    build = ScalarBuilder(code, first_slot=0)
    stack, integers, params = [], {}, []
    try:
        for index, kind in enumerate(kinds):
            slot = build.slot()
            params.append((index, kind, slot))
            build.locals[code.co_varnames[index]] = (I if kind == st.ST_ARG_I64 else F, slot)
        for _, op, arg, value in ops:
            if op == "NOP":
                continue
            if op == "LOAD_FAST":
                stack.append(build.locals[value])
            elif op == "STORE_FAST":
                item = build.locals[value] = stack.pop()
                # Published values can have several local and stack aliases.
                # Only an unpublished stack result may be overwritten.
                build.fresh.discard(item[1])
            elif op == "LOAD_CONST":
                item = build.constant(value)
                if item[0] == I:
                    integers[item[1]] = value
                stack.append(item)
            elif op == "BINARY_OP":
                right, left = stack.pop(), stack.pop()
                dst = left[1] if left[1] in build.fresh else None
                result = build.binary(arg, left, right, dst=dst, integers=integers, standalone=True)
                build.fresh.add(result[1])
                stack.append(result)
            elif op == "UNARY_NEGATIVE":
                kind, src = stack.pop()
                dst = src if src in build.fresh else build.slot()
                build.emit(st.ST_INEG if kind == I else st.ST_FNEG, sa=src, sd=dst)
                build.fresh.add(dst)
                stack.append((kind, dst))
            elif op == "RETURN_VALUE":
                require(len(stack) == 1)
                kind, src = stack.pop()
                build.emit(st.ST_RET_I64 if kind == I else st.ST_RET_F64, sa=src)
                if len(build.rows) >= 3:
                    from ._stencil_graph import optimize
                    masks = {slot * 8: bits for (tag, bits), slot in build.constants.items()
                             if tag == I and bits < 1 << 63}
                    optimize(build.rows, constants=masks)
                return tuple(params), build.next, build.finish(), ()
            else:
                return
    except (Decline, KeyError, IndexError):
        return
