"""Optional signed-62 integer and strict float arithmetic for the LLVM lowerer.

The single numeric_ops protocol borrows object operands and returns an owned
object. Optional binary_opargs opts into more canonical operations; omitted
providers retain ADD/SUB/MUL. Tags exist only in SSA. The lowerer owns original-PC error,
stack and retirement policy. Wave17 can extend this protocol for float/regions.
Layout source: CPython 3.14.4 Include/cpython/longintrepr.h. No borrowed code.
"""
import ctypes
import sys
from llvmlite import ir
from .symbols import CPythonSymbols, require_runtime


class _LongHead(ctypes.Structure):
    _fields_ = [('refcount', ctypes.c_ssize_t), ('type', ctypes.c_void_p),
                ('tag', ctypes.c_size_t), ('digit', ctypes.c_uint32)]


class TaggedIntOps:
    """Exact-int guards, signed62 SSA arithmetic, same-site generic miss.

    No source objects or frame pointers are retained. All generated loads run
    under the required GIL and cannot invoke Python. Bool/subclasses are misses.
    """
    def __init__(self):
        require_runtime()
        if sys.int_info.bits_per_digit != 30 or sys.int_info.sizeof_digit != 4:
            raise RuntimeError('tagged integers require CPython 30-bit digits')
        self.symbols = CPythonSymbols()

    @property
    def keepalive(self):
        return (self.symbols.library,)

    def emit_binary(self, builder, oparg, left, right, generic):
        if oparg not in (0, 10, 5):
            return generic()
        word = ir.IntType(64)
        digit = ir.IntType(32)
        pointer = left.type
        number = lambda value: ir.Constant(word, value)
        body = builder.function
        miss = body.append_basic_block('numeric.generic')
        exact = body.append_basic_block('numeric.exact')
        done = body.append_basic_block('numeric.done')

        def field(obj, offset, kind):
            return builder.load(builder.bitcast(builder.gep(obj, [number(offset)]), kind.as_pointer()))

        int_type = number(ctypes.addressof(ctypes.c_byte.in_dll(ctypes.pythonapi,'PyLong_Type'))).inttoptr(pointer)
        types_match = builder.and_(
            builder.icmp_unsigned('==', field(left, _LongHead.type.offset, pointer), int_type),
            builder.icmp_unsigned('==', field(right, _LongHead.type.offset, pointer), int_type))
        builder.cbranch(types_match, exact, miss)
        builder.position_at_end(exact)

        def unbox(obj):
            tag = field(obj, _LongHead.tag.offset, word)
            size = builder.lshr(tag, number(3))
            digits_ok = body.append_basic_block('numeric.digits')
            builder.cbranch(builder.icmp_unsigned('<=', size, number(3)), digits_ok, miss)
            builder.position_at_end(digits_ok)
            # Zero's allocated digit may be uninitialized; its numeric value is
            # determined by size. Never read digit 1/2 unless allocated.
            first = builder.zext(field(obj, _LongHead.digit.offset, digit), word)
            magnitude = builder.select(builder.icmp_unsigned('==', size, number(0)), number(0), first)
            for index in (1, 2):
                more = body.append_basic_block('numeric.more')
                join = body.append_basic_block('numeric.digit.done')
                prior_block = builder.block
                builder.cbranch(builder.icmp_unsigned('>', size, number(index)), more, join)
                builder.position_at_end(more)
                part = builder.zext(field(obj, _LongHead.digit.offset + 4 * index, digit), word)
                if index == 2:
                    fits = body.append_basic_block('numeric.high.fits')
                    # Signed62 magnitude is at most 2**61. Reject before shift
                    # so larger three-digit integers cannot wrap into range.
                    builder.cbranch(builder.icmp_unsigned('<=', part, number(2)), fits, miss)
                    builder.position_at_end(fits)
                combined = builder.or_(magnitude, builder.shl(part, number(30 * index)))
                end = builder.block
                builder.branch(join)
                builder.position_at_end(join)
                merged = builder.phi(word)
                merged.add_incoming(magnitude, prior_block)
                merged.add_incoming(combined, end)
                magnitude = merged
            value = builder.select(builder.icmp_unsigned('==', builder.and_(tag, number(3)), number(2)),
                                   builder.neg(magnitude), magnitude)
            in_range = builder.and_(builder.icmp_signed('>=', value, number(-(1 << 61))),
                                    builder.icmp_signed('<=', value, number((1 << 61) - 1)))
            fits = body.append_basic_block('numeric.signed62')
            builder.cbranch(in_range, fits, miss)
            builder.position_at_end(fits)
            return builder.or_(builder.shl(value, number(2)), number(3))

        left_tag, right_tag = unbox(left), unbox(right)
        a, b = builder.ashr(left_tag, number(2)), builder.ashr(right_tag, number(2))
        if oparg == 0:
            value = builder.add(a, b)
            overflow = ir.Constant(ir.IntType(1), 0)
        elif oparg == 10:
            value = builder.sub(a, b)
            overflow = ir.Constant(ir.IntType(1), 0)
        else:
            product = builder.smul_with_overflow(a, b)
            value, overflow = builder.extract_value(product, 0), builder.extract_value(product, 1)
        fits = builder.and_(builder.not_(overflow), builder.and_(
            builder.icmp_signed('>=', value, number(-(1 << 61))),
            builder.icmp_signed('<=', value, number((1 << 61) - 1))))
        box = body.append_basic_block('numeric.box')
        builder.cbranch(fits, box, miss)
        builder.position_at_end(box)
        result_tag = builder.or_(builder.shl(value, number(2)), number(3))
        function = self.symbols.declare(builder.module, 'PyLong_FromLongLong', pointer, [word])
        fast = builder.call(function, [builder.ashr(result_tag, number(2))])
        fast_end = builder.block
        builder.branch(done)
        builder.position_at_end(miss)
        slow = generic()
        slow_end = builder.block
        builder.branch(done)
        builder.position_at_end(done)
        result = builder.phi(pointer)
        result.add_incoming(fast, fast_end)
        result.add_incoming(slow, slow_end)
        return result


class _FloatHead(ctypes.Structure):
    _fields_ = [("refcount", ctypes.c_ssize_t), ("type", ctypes.c_void_p),
                ("value", ctypes.c_double)]


class FloatOps(TaggedIntOps):
    """Exact finite doubles, plus the accepted signed62 lane, on numeric_ops.

    Box at this same operation boundary. Nonfinite/mixed/subclass operands take
    the canonical original operation once; inspect exponent bits without an FP
    comparison so the guard cannot alter floating-point exception flags.
    Division additionally sends zero/subnormal divisors to CPython under the
    caller's floating-point mode. LLVM has no fast-math/contraction/reassociation.
    """
    # Additive opt-in: providers without this capability retain ADD/SUB/MUL.
    binary_opargs = (0, 10, 5, 11)

    def emit_binary(self, builder, oparg, left, right, generic):
        if oparg not in self.binary_opargs:
            return super().emit_binary(builder, oparg, left, right, generic)
        double = ir.DoubleType()
        pointer = left.type
        body = builder.function
        miss = body.append_basic_block('numeric.float.generic')
        done = body.append_basic_block('numeric.float.done')
        a = self.emit_unbox(builder, left, miss)
        b = self.emit_unbox(builder, right, miss)
        value = self.emit_unboxed_binary(builder, oparg, a, b, miss)
        box = self.symbols.declare(builder.module, 'PyFloat_FromDouble', pointer, [double])
        fast = builder.call(box, [value])
        fast_end = builder.block
        builder.branch(done)
        builder.position_at_end(miss)
        slow = super().emit_binary(builder, oparg, left, right, generic)
        slow_end = builder.block
        builder.branch(done)
        builder.position_at_end(done)
        result = builder.phi(pointer)
        result.add_incoming(fast, fast_end)
        result.add_incoming(slow, slow_end)
        return result


    def emit_unbox(self, builder, value, miss):
        """Borrow an exact float; the caller owns its source-PC miss snapshot."""
        if value.type != ir.IntType(8).as_pointer():
            raise TypeError('float unboxing requires an object pointer')
        if not isinstance(miss, ir.Block) or miss.parent is not builder.function or miss is builder.block:
            raise ValueError('float unbox miss block must be separate in the same function')
        word = ir.IntType(64)
        number = lambda value: ir.Constant(word, value)
        def field(offset, kind):
            return builder.load(builder.bitcast(builder.gep(value, [number(offset)]), kind.as_pointer()))
        float_type = number(ctypes.addressof(ctypes.c_byte.in_dll(ctypes.pythonapi,'PyFloat_Type'))).inttoptr(value.type)
        exact = builder.function.append_basic_block('numeric.float.exact')
        builder.cbranch(builder.icmp_unsigned('==', field(_FloatHead.type.offset, value.type), float_type), exact, miss)
        builder.position_at_end(exact)
        return field(_FloatHead.value.offset, ir.DoubleType())


    def emit_unboxed_binary(self, builder, oparg, left, right, miss, *, _domain_proved=False):
        """Emit the same strict binary64 lane for a certified native region.

        The caller proves exact-float origins and owns the source-PC snapshot.
        On miss it must materialize CURRENT operands/locals, never replay prior
        operations. This emitter creates no Python object, callback or frame.
        A later operation rechecks an overflowed nonfinite intermediate value.
        The private proof flag requires finite operands and, for division, a
        normal nonzero divisor at EVERY invocation. It changes no arithmetic.
        """
        if type(oparg) is not int or oparg not in (0, 10, 5, 11):
            raise ValueError('unsupported raw binary operation')
        double = ir.DoubleType()
        if left.type != double or right.type != double:
            raise TypeError('raw float operands require binary64 SSA values')
        if not isinstance(miss, ir.Block) or miss.parent is not builder.function or miss is builder.block:
            raise ValueError('raw float miss block must be separate in the same function')
        if type(_domain_proved) is not bool:raise TypeError('literal float-domain proof flag required')
        if not _domain_proved:
            word = ir.IntType(64)
            number = lambda value: ir.Constant(word, value)
            exponent = number(0x7ff0000000000000)
            left_exponent = builder.and_(builder.bitcast(left, word), exponent)
            right_exponent = builder.and_(builder.bitcast(right, word), exponent)
            is_finite = builder.and_(builder.icmp_unsigned('!=', left_exponent, exponent),
                                     builder.icmp_unsigned('!=', right_exponent, exponent))
            if oparg == 11:
                # CPython compares under the caller's FP mode. LLVM may fold an
                # ordinary fcmp into mode-independent fpclass, so zero/subnormal
                # divisors go to CPython instead of admitting a DAZ zero divisor.
                is_finite = builder.and_(is_finite,
                    builder.icmp_unsigned('!=', right_exponent, number(0)))
            finite = builder.function.append_basic_block('numeric.float.finite')
            builder.cbranch(is_finite, finite, miss)
            builder.position_at_end(finite)
        # Ordinary LLVM FP operations assume round-to-nearest and an inert
        # environment even without fast-math. Keep constant-neutral operations
        # too: CPython executes them under the caller's rounding/denormal mode.
        name = {0: 'fadd', 10: 'fsub', 5: 'fmul', 11: 'fdiv'}[oparg]
        name = 'llvm.experimental.constrained.' + name + '.f64'
        intrinsic = builder.module.globals.get(name)
        if intrinsic is None:
            intrinsic = ir.Function(builder.module, ir.FunctionType(double,
                [double, double, ir.MetaDataType(), ir.MetaDataType()]), name)
        return builder.call(intrinsic, [left, right,
            ir.MetaDataString(builder.module, 'round.dynamic'),
            ir.MetaDataString(builder.module, 'fpexcept.strict')])


    def emit_unboxed_compare(self, builder, operation, left, right, miss):
        """Compare exact binary64 origins under the caller's FP environment.

        The raw-region caller owns origins, current-PC and lifetime proofs. Subnormal
        operands decline before comparison: LLVM's IEEE constant folding does
        not model DAZ, including for constrained comparisons. The pinned
        MSVC CPython build uses quiet equality and signalling ordered relations;
        retain both qNaN and sNaN exception effects on the accepted domain.
        """
        predicates={'==':'oeq','!=':'une','<':'olt','<=':'ole','>':'ogt','>=':'oge'}
        if type(operation) is not str or operation not in predicates:
            raise ValueError('unsupported raw float comparison')
        double=ir.DoubleType()
        if left.type!=double or right.type!=double:
            raise TypeError('raw float comparison requires binary64 operands')
        if not isinstance(miss,ir.Block) or miss.parent is not builder.function or miss is builder.block:
            raise ValueError('raw comparison miss block must be separate in the same function')
        word=ir.IntType(64)
        def safe(value):
            bits=builder.bitcast(value,word)
            exponent=builder.and_(bits,ir.Constant(word,0x7ff0000000000000))
            magnitude=builder.and_(bits,ir.Constant(word,0x7fffffffffffffff))
            return builder.or_(builder.icmp_unsigned('!=',exponent,ir.Constant(word,0)),
                               builder.icmp_unsigned('==',magnitude,ir.Constant(word,0)))
        ready=builder.function.append_basic_block('numeric.float.compare')
        builder.cbranch(builder.and_(safe(left),safe(right)),ready,miss)
        builder.position_at_end(ready)
        operation_kind='fcmp' if operation in ('==','!=') else 'fcmps'
        return self._constrained_float(builder,operation_kind,ir.IntType(1),[left,right,
            ir.MetaDataString(builder.module,predicates[operation]),
            ir.MetaDataString(builder.module,'fpexcept.strict')])

    @staticmethod
    def _constrained_float(builder,operation,result,operands):
        name='llvm.experimental.constrained.'+operation+'.f64'
        signature=ir.FunctionType(result,[value.type for value in operands])
        intrinsic=builder.module.globals.get(name)
        if intrinsic is None:intrinsic=ir.Function(builder.module,signature,name)
        if not isinstance(intrinsic,ir.Function) or not intrinsic.is_declaration or intrinsic.function_type!=signature:
            raise TypeError('conflicting constrained float declaration')
        return builder.call(intrinsic,operands)
