"""Build-time Copy-and-Patch typed x86-64 stencil generator.

Runs LLVM (via llvmlite) ONCE at build time to compile ~38 primitive typed
operations into raw x86-64 machine-code byte templates with patch hole metadata,
writing src/recompyler/ir/_typed_stencils_gen.h. At runtime, _recompyler_fork
stitches and patches these templates in <0.2 ms with ZERO llvmlite dependency.
"""
from pathlib import Path
import struct
from llvmlite import binding

OFF_A_MAGIC   = 0x11220000
OFF_A8_MAGIC  = 0x11220008
OFF_B_MAGIC   = 0x22330000
OFF_C_MAGIC   = 0x44550000
OFF_MASK_MAGIC = 0x55660000
OFF_DST_MAGIC = 0x33440000
IMM64_MAGIC   = 0x1122334455667788

STENCIL_NAMES = [
    "ST_CONST_I64",
    "ST_CONST_F64",
    "ST_MOV",
    "ST_I64_TO_F64",
    "ST_I64_TO_F64_EXACT",
    "ST_IADD",
    "ST_ISUB",
    "ST_IMUL",
    "ST_IFLOORDIV",
    "ST_IMOD",
    "ST_IAND",
    "ST_IOR",
    "ST_IXOR",
    "ST_ILSHIFT",
    "ST_IRSHIFT",
    "ST_INEG",
    "ST_IABS",
    "ST_FADD",
    "ST_FSUB",
    "ST_FMUL",
    "ST_FDIV",
    "ST_FNEG",
    "ST_FABS",
    "ST_FSQRT",
    "ST_BR_ILT",
    "ST_BR_ILE",
    "ST_BR_IEQ",
    "ST_BR_INE",
    "ST_BR_IGT",
    "ST_BR_IGE",
    "ST_BR_FLT",
    "ST_BR_FLE",
    "ST_BR_FEQ",
    "ST_BR_FNE",
    "ST_BR_FGT",
    "ST_BR_FGE",
    "ST_JMP",
    "ST_POLL_BREAKER",
    "ST_RANGE_NEXT",
    "ST_STR_NEXT",
    "ST_SEQ_NEXT",
    "ST_ARR_LOAD",
    "ST_ARR_STORE",
    "ST_INIT_RANGE",
    "ST_INIT_FILL",
    "ST_OBJ_ELEM",
    "ST_FIELD_LOAD",
    "ST_FIELD_STORE",
    "ST_CALL_F64_1",
    "ST_FSUM_ACC",
    "ST_FSUM_FIN",
    "ST_FMAX_ACC",
    "ST_FMIN_ACC",
    "ST_IMAX_ACC",
    "ST_IMIN_ACC",
    "ST_RET_I64",
    "ST_RET_F64",
    "ST_RET_NONE",
    "ST_RET_I64_PAIR",
    "ST_RET_BOOL",
    "ST_DEOPT",
    "ST_FISINT",
    "ST_FPOW_HALF",
    "ST_FPOW_SQ",
    "ST_ISQRT",
    "ST_RANGE_STEP_NEXT",
    "ST_SET_HAS_I64",
    "ST_ISINSTANCE_EXACT",
    "ST_CALL_HELPER",
    "ST_PYOBJ_LEN16",
    "ST_PYOBJ_SUBSCR_I64",
    "ST_SET_OSR_ID",
    "ST_RET_PYOBJ",
    "ST_IMUL_ADD_MASK",
    "ST_IMUL_SUB_MASK",
    "ST_IADD_MASK",
    "ST_ISUB_MASK",
    "ST_IMUL_MASK",
    "ST_ILSHIFT_MASK",
    "ST_RET_ARG",
]


def _build_ir():
    A, B, D, IMM = OFF_A_MAGIC, OFF_B_MAGIC, OFF_DST_MAGIC, IMM64_MAGIC
    parts = [f'''\
target triple = "x86_64-pc-windows-msvc"

declare ghccc i64 @__next(ptr, ptr)
declare ghccc i64 @__branch(ptr, ptr)
declare {{i64, i1}} @llvm.sadd.with.overflow.i64(i64, i64)
declare {{i64, i1}} @llvm.ssub.with.overflow.i64(i64, i64)
declare {{i64, i1}} @llvm.smul.with.overflow.i64(i64, i64)
declare double @llvm.sqrt.f64(double)
declare double @llvm.trunc.f64(double)

define i64 @stencil_trampoline(ptr %entry_fn, ptr %slots, ptr %brk) {{
entry:
  %res = call ghccc i64 %entry_fn(ptr %slots, ptr %brk)
  ret i64 %res
}}

define ghccc i64 @ST_CONST_I64(ptr %slots, ptr %brk) {{
  %pd = getelementptr i8, ptr %slots, i64 {D}
  store i64 {IMM}, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_CONST_F64(ptr %slots, ptr %brk) {{
  %pd = getelementptr i8, ptr %slots, i64 {D}
  store i64 {IMM}, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_MOV(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %v = load i64, ptr %pa, align 8
  store i64 %v, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_I64_TO_F64(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %v = load i64, ptr %pa, align 8
  %f = sitofp i64 %v to double
  store double %f, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_I64_TO_F64_EXACT(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %v = load i64, ptr %pa, align 8
  %shifted = add i64 %v, 9007199254740992
  %oob = icmp ugt i64 %shifted, 18014398509481984
  br i1 %oob, label %bad, label %ok
ok:
  %f = sitofp i64 %v to double
  store double %f, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}
''']

    for name, intr in (("ST_IADD", "sadd"), ("ST_ISUB", "ssub"), ("ST_IMUL", "smul")):
        parts.append(f'''\
define ghccc i64 @{name}(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  %res = call {{i64, i1}} @llvm.{intr}.with.overflow.i64(i64 %va, i64 %vb)
  %ovf = extractvalue {{i64, i1}} %res, 1
  br i1 %ovf, label %bad, label %ok
ok:
  %val = extractvalue {{i64, i1}} %res, 0
  store i64 %val, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}
''')

    # A nonnegative signed-i64 mask discards every bit lost to intermediate wrap.
    for name, op, has_product in (
        ("ST_IMUL_ADD_MASK", "add", True), ("ST_IMUL_SUB_MASK", "sub", True),
        ("ST_IADD_MASK", "add", False), ("ST_ISUB_MASK", "sub", False), ("ST_IMUL_MASK", "mul", False),
        ("ST_ILSHIFT_MASK", "shl", False),
    ):
        arithmetic = f"%combined = {op} i64 %a, %b"
        if has_product:
            arithmetic = f'''%pc = getelementptr i8, ptr %slots, i64 {OFF_C_MAGIC}
  %c = load i64, ptr %pc, align 8
  %product = mul i64 %a, %b
  %combined = {op} i64 %product, %c'''
        parts.append(f'''
define ghccc i64 @{name}(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pm = getelementptr i8, ptr %slots, i64 {OFF_MASK_MAGIC}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %a = load i64, ptr %pa, align 8
  %b = load i64, ptr %pb, align 8
  %mask = load i64, ptr %pm, align 8
  {arithmetic}
  %val = and i64 %combined, %mask
  store i64 %val, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}
''')

    # Python floor division and modulo (exact sign adjustment when remainder != 0 and signs differ)
    parts.append(f'''\
define ghccc i64 @ST_IFLOORDIV(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  %z = icmp eq i64 %vb, 0
  %m1 = icmp eq i64 %vb, -1
  %minv = icmp eq i64 %va, -9223372036854775808
  %ovf = and i1 %m1, %minv
  %badc = or i1 %z, %ovf
  br i1 %badc, label %bad, label %ok
ok:
  %q = sdiv i64 %va, %vb
  %rem = srem i64 %va, %vb
  %nz = icmp ne i64 %rem, 0
  %xor = xor i64 %rem, %vb
  %neg = icmp slt i64 %xor, 0
  %adj = and i1 %nz, %neg
  %q1 = sub i64 %q, 1
  %res = select i1 %adj, i64 %q1, i64 %q
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_IMOD(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  %z = icmp eq i64 %vb, 0
  %m1 = icmp eq i64 %vb, -1
  %minv = icmp eq i64 %va, -9223372036854775808
  %ovf = and i1 %m1, %minv
  %badc = or i1 %z, %ovf
  br i1 %badc, label %bad, label %ok
ok:
  %rem = srem i64 %va, %vb
  %nz = icmp ne i64 %rem, 0
  %xor = xor i64 %rem, %vb
  %neg = icmp slt i64 %xor, 0
  %adj = and i1 %nz, %neg
  %r1 = add i64 %rem, %vb
  %res = select i1 %adj, i64 %r1, i64 %rem
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}
''')

    for name, op in (("ST_IAND", "and"), ("ST_IOR", "or"), ("ST_IXOR", "xor")):
        parts.append(f'''\
define ghccc i64 @{name}(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  %res = {op} i64 %va, %vb
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}
''')

    parts.append(f'''\
define ghccc i64 @ST_ILSHIFT(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  %in_rng = icmp ult i64 %vb, 63
  br i1 %in_rng, label %chk, label %bad
chk:
  %sh = shl i64 %va, %vb
  %back = ashr i64 %sh, %vb
  %exact = icmp eq i64 %back, %va
  br i1 %exact, label %ok, label %bad
ok:
  store i64 %sh, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_IRSHIFT(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  %neg = icmp slt i64 %vb, 0
  br i1 %neg, label %bad, label %ok
ok:
  %big = icmp uge i64 %vb, 63
  %clamped = select i1 %big, i64 63, i64 %vb
  %res = ashr i64 %va, %clamped
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_INEG(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %ismin = icmp eq i64 %va, -9223372036854775808
  br i1 %ismin, label %bad, label %ok
ok:
  %res = sub i64 0, %va
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_IABS(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %ismin = icmp eq i64 %va, -9223372036854775808
  br i1 %ismin, label %bad, label %ok
ok:
  %neg = icmp slt i64 %va, 0
  %nv = sub i64 0, %va
  %res = select i1 %neg, i64 %nv, i64 %va
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}
''')

    for name, op in (("ST_FADD", "fadd"), ("ST_FSUB", "fsub"), ("ST_FMUL", "fmul")):
        parts.append(f'''\
define ghccc i64 @{name}(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load double, ptr %pa, align 8
  %vb = load double, ptr %pb, align 8
  %res = {op} double %va, %vb
  store double %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}
''')

    parts.append(f'''\
define ghccc i64 @ST_FDIV(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load double, ptr %pa, align 8
  %vb = load double, ptr %pb, align 8
  %z = fcmp oeq double %vb, 0.0
  br i1 %z, label %bad, label %ok
ok:
  %res = fdiv double %va, %vb
  store double %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_FNEG(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %res = xor i64 %va, -9223372036854775808
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_FABS(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load i64, ptr %pa, align 8
  %res = and i64 %va, 9223372036854775807
  store i64 %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_FSQRT(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load double, ptr %pa, align 8
  %neg = fcmp olt double %va, 0.0
  br i1 %neg, label %bad, label %ok
ok:
  %res = call double @llvm.sqrt.f64(double %va)
  store double %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}
''')

    for name, pred in (("ST_BR_ILT", "slt"), ("ST_BR_ILE", "sle"), ("ST_BR_IEQ", "eq"),
                       ("ST_BR_INE", "ne"),  ("ST_BR_IGT", "sgt"), ("ST_BR_IGE", "sge")):
        parts.append(f'''\
define ghccc i64 @{name}(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  %c = icmp {pred} i64 %va, %vb
  br i1 %c, label %taken, label %fall
taken:
  %r1 = musttail call ghccc i64 @__branch(ptr %slots, ptr %brk)
  ret i64 %r1
fall:
  %r2 = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r2
}}
''')

    for name, pred in (("ST_BR_FLT", "olt"), ("ST_BR_FLE", "ole"), ("ST_BR_FEQ", "oeq"),
                       ("ST_BR_FNE", "une"), ("ST_BR_FGT", "ogt"), ("ST_BR_FGE", "oge")):
        parts.append(f'''\
define ghccc i64 @{name}(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %va = load double, ptr %pa, align 8
  %vb = load double, ptr %pb, align 8
  %c = fcmp {pred} double %va, %vb
  br i1 %c, label %taken, label %fall
taken:
  %r1 = musttail call ghccc i64 @__branch(ptr %slots, ptr %brk)
  ret i64 %r1
fall:
  %r2 = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r2
}}
''')

    parts.append(f'''\
define ghccc i64 @ST_JMP(ptr %slots, ptr %brk) {{
  %r = musttail call ghccc i64 @__branch(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_POLL_BREAKER(ptr %slots, ptr %brk) {{
  %fl = load atomic i64, ptr %brk monotonic, align 8
  %hit = and i64 %fl, {IMM}
  %nz = icmp ne i64 %hit, 0
  br i1 %nz, label %bad, label %ok
ok:
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_RANGE_NEXT(ptr %slots, ptr %brk) {{
  %pcur = getelementptr i8, ptr %slots, i64 {A}
  %pstop = getelementptr i8, ptr %slots, i64 {B}
  %pvar = getelementptr i8, ptr %slots, i64 {D}
  %cur = load i64, ptr %pcur, align 8
  %stop = load i64, ptr %pstop, align 8
  %done = icmp sge i64 %cur, %stop
  br i1 %done, label %exit, label %step
step:
  store i64 %cur, ptr %pvar, align 8
  %nxt = add i64 %cur, 1
  store i64 %nxt, ptr %pcur, align 8
  %r1 = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r1
exit:
  %r2 = musttail call ghccc i64 @__branch(ptr %slots, ptr %brk)
  ret i64 %r2
}}

define ghccc i64 @ST_STR_NEXT(ptr %slots, ptr %brk) {{
  ; slots[A] = char* data, slots[A+8] = i64 idx, slots[B] = i64 len, slots[D] = i64 ord(c)
  %pptr = getelementptr i8, ptr %slots, i64 {A}
  %pidx = getelementptr i8, ptr %pptr, i64 8
  %plen = getelementptr i8, ptr %slots, i64 {B}
  %pdst = getelementptr i8, ptr %slots, i64 {D}
  %idx = load i64, ptr %pidx, align 8
  %len = load i64, ptr %plen, align 8
  %done = icmp sge i64 %idx, %len
  br i1 %done, label %exit, label %step
step:
  %base = load ptr, ptr %pptr, align 8
  %chp = getelementptr i8, ptr %base, i64 %idx
  %ch = load i8, ptr %chp, align 1
  %ext = zext i8 %ch to i64
  store i64 %ext, ptr %pdst, align 8
  %nxt = add i64 %idx, 1
  store i64 %nxt, ptr %pidx, align 8
  %r1 = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r1
exit:
  %r2 = musttail call ghccc i64 @__branch(ptr %slots, ptr %brk)
  ret i64 %r2
}}

define ghccc i64 @ST_SEQ_NEXT(ptr %slots, ptr %brk) {{
  ; slots[A] = i64*/f64* data, slots[A+8] = i64 len, slots[B] = i64 cursor, slots[D] = elem_out
  %pptr = getelementptr i8, ptr %slots, i64 {A}
  %plen = getelementptr i8, ptr %pptr, i64 8
  %pcur = getelementptr i8, ptr %slots, i64 {B}
  %pdst = getelementptr i8, ptr %slots, i64 {D}
  %cur = load i64, ptr %pcur, align 8
  %len = load i64, ptr %plen, align 8
  %done = icmp sge i64 %cur, %len
  br i1 %done, label %exit, label %step
step:
  %base = load ptr, ptr %pptr, align 8
  %ep = getelementptr i64, ptr %base, i64 %cur
  %val = load i64, ptr %ep, align 8
  store i64 %val, ptr %pdst, align 8
  %nxt = add i64 %cur, 1
  store i64 %nxt, ptr %pcur, align 8
  %r1 = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r1
exit:
  %r2 = musttail call ghccc i64 @__branch(ptr %slots, ptr %brk)
  ret i64 %r2
}}

define ghccc i64 @ST_ARR_LOAD(ptr %slots, ptr %brk) {{
  ; slots[A] = int64_t*/double* data, slots[A+8] = i64 len, slots[B] = i64 idx, slots[D] = out
  %pptr = getelementptr i8, ptr %slots, i64 {A}
  %plen = getelementptr i8, ptr %pptr, i64 8
  %pidx = getelementptr i8, ptr %slots, i64 {B}
  %pdst = getelementptr i8, ptr %slots, i64 {D}
  %len = load i64, ptr %plen, align 8
  %raw = load i64, ptr %pidx, align 8
  %neg = icmp slt i64 %raw, 0
  %adj = add i64 %raw, %len
  %idx = select i1 %neg, i64 %adj, i64 %raw
  %oob = icmp uge i64 %idx, %len
  br i1 %oob, label %bad, label %ok
ok:
  %base = load ptr, ptr %pptr, align 8
  %ep = getelementptr i64, ptr %base, i64 %idx
  %val = load i64, ptr %ep, align 8
  store i64 %val, ptr %pdst, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_ARR_STORE(ptr %slots, ptr %brk) {{
  ; slots[A] = int64_t*/double* data, slots[A+8] = i64 len, slots[B] = i64 idx, slots[D] = val
  %pptr = getelementptr i8, ptr %slots, i64 {A}
  %plen = getelementptr i8, ptr %pptr, i64 8
  %pidx = getelementptr i8, ptr %slots, i64 {B}
  %pval = getelementptr i8, ptr %slots, i64 {D}
  %len = load i64, ptr %plen, align 8
  %raw = load i64, ptr %pidx, align 8
  %neg = icmp slt i64 %raw, 0
  %adj = add i64 %raw, %len
  %idx = select i1 %neg, i64 %adj, i64 %raw
  %oob = icmp uge i64 %idx, %len
  br i1 %oob, label %bad, label %ok
ok:
  %base = load ptr, ptr %pptr, align 8
  %ep = getelementptr i64, ptr %base, i64 %idx
  %val = load i64, ptr %pval, align 8
  store i64 %val, ptr %ep, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_INIT_RANGE(ptr %slots, ptr %brk) {{
  ; slots[A] = int64_t* local_buf, slots[A+8] = len (out), slots[B] = n, IMM = cap
  %pptr = getelementptr i8, ptr %slots, i64 {A}
  %plen = getelementptr i8, ptr %pptr, i64 8
  %pn = getelementptr i8, ptr %slots, i64 {B}
  %n = load i64, ptr %pn, align 8
  %neg = icmp slt i64 %n, 0
  %clamped = select i1 %neg, i64 0, i64 %n
  %big = icmp ugt i64 %clamped, {IMM}
  br i1 %big, label %bad, label %ok
ok:
  store i64 %clamped, ptr %plen, align 8
  %base = load ptr, ptr %pptr, align 8
  br label %hdr
hdr:
  %i = phi i64 [ 0, %ok ], [ %inext, %body ]
  %cont = icmp slt i64 %i, %clamped
  br i1 %cont, label %body, label %done, !llvm.loop !0
body:
  %ep = getelementptr i64, ptr %base, i64 %i
  store i64 %i, ptr %ep, align 8
  %inext = add nuw nsw i64 %i, 1
  br label %hdr
done:
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_INIT_FILL(ptr %slots, ptr %brk) {{
  ; slots[A] = int64_t* local_buf, slots[A+8] = len (out), slots[B] = n, slots[D] = fill_val, IMM = cap
  %pptr = getelementptr i8, ptr %slots, i64 {A}
  %plen = getelementptr i8, ptr %pptr, i64 8
  %pn = getelementptr i8, ptr %slots, i64 {B}
  %pval = getelementptr i8, ptr %slots, i64 {D}
  %n = load i64, ptr %pn, align 8
  %neg = icmp slt i64 %n, 0
  %clamped = select i1 %neg, i64 0, i64 %n
  %big = icmp ugt i64 %clamped, {IMM}
  br i1 %big, label %bad, label %ok
ok:
  store i64 %clamped, ptr %plen, align 8
  %base = load ptr, ptr %pptr, align 8
  %val = load i64, ptr %pval, align 8
  br label %hdr
hdr:
  %i = phi i64 [ 0, %ok ], [ %inext, %body ]
  %cont = icmp slt i64 %i, %clamped
  br i1 %cont, label %body, label %done, !llvm.loop !0
body:
  %ep = getelementptr i64, ptr %base, i64 %i
  store i64 %val, ptr %ep, align 8
  %inext = add nuw nsw i64 %i, 1
  br label %hdr
done:
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_OBJ_ELEM(ptr %slots, ptr %brk) {{
  ; slots[A] = char* mat_base, slots[A+8] = i64 len, slots[B] = i64 idx, slots[D] = char* elem_ptr, IMM = stride_bytes
  %pptr = getelementptr i8, ptr %slots, i64 {A}
  %plen = getelementptr i8, ptr %pptr, i64 8
  %pidx = getelementptr i8, ptr %slots, i64 {B}
  %pdst = getelementptr i8, ptr %slots, i64 {D}
  %len = load i64, ptr %plen, align 8
  %raw = load i64, ptr %pidx, align 8
  %neg = icmp slt i64 %raw, 0
  %adj = add i64 %raw, %len
  %idx = select i1 %neg, i64 %adj, i64 %raw
  %oob = icmp uge i64 %idx, %len
  br i1 %oob, label %bad, label %ok
ok:
  %base = load ptr, ptr %pptr, align 8
  %off = mul i64 %idx, {IMM}
  %ep = getelementptr i8, ptr %base, i64 %off
  store ptr %ep, ptr %pdst, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_FIELD_LOAD(ptr %slots, ptr %brk) {{
  ; slots[A] = char* obj_ptr, slots[D] = dst, IMM = field_byte_off
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %obj = load ptr, ptr %pa, align 8
  %pf = getelementptr i8, ptr %obj, i64 {IMM}
  %val = load i64, ptr %pf, align 8
  store i64 %val, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_FIELD_STORE(ptr %slots, ptr %brk) {{
  ; slots[A] = char* obj_ptr, slots[B] = val_slot, IMM = field_byte_off
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %obj = load ptr, ptr %pa, align 8
  %val = load i64, ptr %pb, align 8
  %pf = getelementptr i8, ptr %obj, i64 {IMM}
  store i64 %val, ptr %pf, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_CALL_F64_1(ptr %slots, ptr %brk) {{
  ; slots[A] = f64 arg, slots[D] = f64 dst, IMM = win64 double(*)(double)
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load double, ptr %pa, align 8
  %fn = inttoptr i64 {IMM} to ptr
  %res = call double %fn(double %va)
  %bits = bitcast double %res to i64
  %exp = and i64 %bits, 9218868437227405312
  %nonfin = icmp eq i64 %exp, 9218868437227405312
  br i1 %nonfin, label %bad, label %ok
ok:
  store double %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_FSUM_ACC(ptr %slots, ptr %brk) {{
  ; Exact CPython 3.14 Neumaier cs_add: slots[A] = hi, slots[A+8] = lo, slots[B] = x
  %phi = getelementptr i8, ptr %slots, i64 {A}
  %plo = getelementptr i8, ptr %phi, i64 8
  %px  = getelementptr i8, ptr %slots, i64 {B}
  %hi = load double, ptr %phi, align 8
  %lo = load double, ptr %plo, align 8
  %x  = load double, ptr %px, align 8
  %t  = fadd double %hi, %x
  %hi_i = bitcast double %hi to i64
  %x_i  = bitcast double %x to i64
  %ahi_i = shl i64 %hi_i, 1
  %ax_i  = shl i64 %x_i, 1
  %ge  = icmp uge i64 %ahi_i, %ax_i
  %d1  = fsub double %hi, %t
  %c1  = fadd double %d1, %x
  %d2  = fsub double %x, %t
  %c2  = fadd double %d2, %hi
  %corr = select i1 %ge, double %c1, double %c2
  %nlo = fadd double %lo, %corr
  store double %t, ptr %phi, align 8
  store double %nlo, ptr %plo, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_FSUM_FIN(ptr %slots, ptr %brk) {{
  ; Exact CPython 3.14 cs_to_double: slots[A] = hi, slots[A+8] = lo, slots[D] = dst
  %phi = getelementptr i8, ptr %slots, i64 {A}
  %plo = getelementptr i8, ptr %phi, i64 8
  %pd  = getelementptr i8, ptr %slots, i64 {D}
  %hi = load double, ptr %phi, align 8
  %lo = load double, ptr %plo, align 8
  %lo_i = bitcast double %lo to i64
  %lo_abs = and i64 %lo_i, 9223372036854775807
  %nz = icmp ne i64 %lo_abs, 0
  %exp = and i64 %lo_i, 9218868437227405312
  %fin = icmp ne i64 %exp, 9218868437227405312
  %use = and i1 %nz, %fin
  %sum = fadd double %hi, %lo
  %res = select i1 %use, double %sum, double %hi
  store double %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_FMAX_ACC(ptr %slots, ptr %brk) {{
  ; slots[A] = best (f64), slots[A+8] = has_item (i64), slots[B] = val (f64)
  %pbest = getelementptr i8, ptr %slots, i64 {A}
  %phas  = getelementptr i8, ptr %pbest, i64 8
  %pval  = getelementptr i8, ptr %slots, i64 {B}
  %v = load double, ptr %pval, align 8
  %isnan = fcmp uno double %v, %v
  br i1 %isnan, label %bad, label %chk
chk:
  %has = load i64, ptr %phas, align 8
  %first = icmp eq i64 %has, 0
  br i1 %first, label %take, label %cmp
cmp:
  %best = load double, ptr %pbest, align 8
  %gt = fcmp ogt double %v, %best
  br i1 %gt, label %take, label %done
take:
  store double %v, ptr %pbest, align 8
  store i64 1, ptr %phas, align 8
  br label %done
done:
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_FMIN_ACC(ptr %slots, ptr %brk) {{
  ; slots[A] = best (f64), slots[A+8] = has_item (i64), slots[B] = val (f64)
  %pbest = getelementptr i8, ptr %slots, i64 {A}
  %phas  = getelementptr i8, ptr %pbest, i64 8
  %pval  = getelementptr i8, ptr %slots, i64 {B}
  %v = load double, ptr %pval, align 8
  %isnan = fcmp uno double %v, %v
  br i1 %isnan, label %bad, label %chk
chk:
  %has = load i64, ptr %phas, align 8
  %first = icmp eq i64 %has, 0
  br i1 %first, label %take, label %cmp
cmp:
  %best = load double, ptr %pbest, align 8
  %lt = fcmp olt double %v, %best
  br i1 %lt, label %take, label %done
take:
  store double %v, ptr %pbest, align 8
  store i64 1, ptr %phas, align 8
  br label %done
done:
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_IMAX_ACC(ptr %slots, ptr %brk) {{
  %pbest = getelementptr i8, ptr %slots, i64 {A}
  %phas  = getelementptr i8, ptr %pbest, i64 8
  %pval  = getelementptr i8, ptr %slots, i64 {B}
  %v = load i64, ptr %pval, align 8
  %has = load i64, ptr %phas, align 8
  %best = load i64, ptr %pbest, align 8
  %first = icmp eq i64 %has, 0
  %gt = icmp sgt i64 %v, %best
  %take = or i1 %first, %gt
  %nbest = select i1 %take, i64 %v, i64 %best
  store i64 %nbest, ptr %pbest, align 8
  store i64 1, ptr %phas, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_IMIN_ACC(ptr %slots, ptr %brk) {{
  %pbest = getelementptr i8, ptr %slots, i64 {A}
  %phas  = getelementptr i8, ptr %pbest, i64 8
  %pval  = getelementptr i8, ptr %slots, i64 {B}
  %v = load i64, ptr %pval, align 8
  %has = load i64, ptr %phas, align 8
  %best = load i64, ptr %pbest, align 8
  %first = icmp eq i64 %has, 0
  %lt = icmp slt i64 %v, %best
  %take = or i1 %first, %lt
  %nbest = select i1 %take, i64 %v, i64 %best
  store i64 %nbest, ptr %pbest, align 8
  store i64 1, ptr %phas, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_RET_I64(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %v = load i64, ptr %pa, align 8
  store i64 %v, ptr %slots, align 8
  ret i64 1
}}

define ghccc i64 @ST_RET_F64(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %v = load i64, ptr %pa, align 8
  store i64 %v, ptr %slots, align 8
  ret i64 2
}}

define ghccc i64 @ST_RET_NONE(ptr %slots, ptr %brk) {{
  ret i64 3
}}

define ghccc i64 @ST_RET_I64_PAIR(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %va = load i64, ptr %pa, align 8
  %vb = load i64, ptr %pb, align 8
  store i64 %va, ptr %slots, align 8
  %p1 = getelementptr i8, ptr %slots, i64 8
  store i64 %vb, ptr %p1, align 8
  ret i64 4
}}

define ghccc i64 @ST_RET_BOOL(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %v = load i64, ptr %pa, align 8
  %nz = icmp ne i64 %v, 0
  %b = zext i1 %nz to i64
  store i64 %b, ptr %slots, align 8
  ret i64 5
}}

define ghccc i64 @ST_DEOPT(ptr %slots, ptr %brk) {{
  ret i64 -1
}}

define ghccc i64 @ST_FISINT(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load double, ptr %pa, align 8
  %bits = bitcast double %va to i64
  %sh = shl i64 %bits, 1
  %fin = icmp ult i64 %sh, -9007199254740992
  %tr = call double @llvm.trunc.f64(double %va)
  %eq = fcmp oeq double %tr, %va
  %ok = and i1 %fin, %eq
  %b = zext i1 %ok to i64
  store i64 %b, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_FPOW_HALF(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load double, ptr %pa, align 8
  %bits = bitcast double %va to i64
  %sh = shl i64 %bits, 1
  %fin = icmp ult i64 %sh, -9007199254740992
  %ge0 = fcmp oge double %va, 0.0
  %ok = and i1 %fin, %ge0
  br i1 %ok, label %good, label %bad
good:
  %sq = call double @llvm.sqrt.f64(double %va)
  %res = fadd double %sq, 0.0
  store double %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_FPOW_SQ(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %va = load double, ptr %pa, align 8
  %abits = bitcast double %va to i64
  %ash = shl i64 %abits, 1
  %afin = icmp ult i64 %ash, -9007199254740992
  br i1 %afin, label %comp, label %bad
comp:
  %res = fmul double %va, %va
  %rbits = bitcast double %res to i64
  %rsh = shl i64 %rbits, 1
  %rfin = icmp ult i64 %rsh, -9007199254740992
  br i1 %rfin, label %good, label %bad
good:
  store double %res, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_ISQRT(ptr %slots, ptr %brk) {{
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %n = load i64, ptr %pa, align 8
  %ok = icmp ult i64 %n, 4503599627370496
  br i1 %ok, label %good, label %bad
good:
  %nf = sitofp i64 %n to double
  %sq = call double @llvm.sqrt.f64(double %nf)
  %r0 = fptosi double %sq to i64
  %r0sq = mul i64 %r0, %r0
  %hi = icmp sgt i64 %r0sq, %n
  %r0m = sub i64 %r0, 1
  %r1 = select i1 %hi, i64 %r0m, i64 %r0
  %r1p = add i64 %r1, 1
  %r1psq = mul i64 %r1p, %r1p
  %lo = icmp sle i64 %r1psq, %n
  %r2 = select i1 %lo, i64 %r1p, i64 %r1
  store i64 %r2, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_RANGE_STEP_NEXT(ptr %slots, ptr %brk) {{
  ; slots[A] = cur (i64), slots[A+8] = stop (i64), slots[B] = step (i64), slots[D] = item (i64)
  %pcur  = getelementptr i8, ptr %slots, i64 {A}
  %pstop = getelementptr i8, ptr %pcur, i64 8
  %pstep = getelementptr i8, ptr %slots, i64 {B}
  %pdst  = getelementptr i8, ptr %slots, i64 {D}
  %cur  = load i64, ptr %pcur, align 8
  %stop = load i64, ptr %pstop, align 8
  %step = load i64, ptr %pstep, align 8
  %is0 = icmp eq i64 %step, 0
  br i1 %is0, label %bad, label %chk
chk:
  %pos = icmp sgt i64 %step, 0
  %ge = icmp sge i64 %cur, %stop
  %le = icmp sle i64 %cur, %stop
  %done = select i1 %pos, i1 %ge, i1 %le
  br i1 %done, label %exit, label %cont
cont:
  %ov = call {{i64, i1}} @llvm.sadd.with.overflow.i64(i64 %cur, i64 %step)
  %ovf = extractvalue {{i64, i1}} %ov, 1
  br i1 %ovf, label %bad, label %ok
ok:
  %nxt = extractvalue {{i64, i1}} %ov, 0
  store i64 %cur, ptr %pdst, align 8
  store i64 %nxt, ptr %pcur, align 8
  %r1 = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r1
exit:
  %r2 = musttail call ghccc i64 @__branch(ptr %slots, ptr %brk)
  ret i64 %r2
bad:
  ret i64 -1
}}

define ghccc i64 @ST_SET_HAS_I64(ptr %slots, ptr %brk) {{
  ; slots[A] = PySetObject.table, slots[A+8] = mask, slots[B] = key (i64), slots[D] = 0|1, IMM = &PyLong_Type
  %ptbl  = getelementptr i8, ptr %slots, i64 {A}
  %pmask = getelementptr i8, ptr %ptbl, i64 8
  %pkey  = getelementptr i8, ptr %slots, i64 {B}
  %pdst  = getelementptr i8, ptr %slots, i64 {D}
  %key = load i64, ptr %pkey, align 8
  %k_ok = icmp ult i64 %key, 1152921504606846976
  br i1 %k_ok, label %start, label %bad
start:
  %tbl  = load ptr, ptr %ptbl, align 8
  %mask = load i64, ptr %pmask, align 8
  %idx0 = and i64 %key, %mask
  %idx9 = add i64 %idx0, 9
  %can_lin = icmp ule i64 %idx9, %mask
  %rem0 = select i1 %can_lin, i64 10, i64 1
  %long_tp = inttoptr i64 {IMM} to ptr
  br label %probe
probe:
  %cur_i = phi i64 [ %idx0, %start ], [ %next_i, %step ]
  %rem   = phi i64 [ %rem0, %start ], [ %next_rem, %step ]
  %eoff  = shl i64 %cur_i, 4
  %ep    = getelementptr i8, ptr %tbl, i64 %eoff
  %ekey  = load ptr, ptr %ep, align 8
  %isnull = icmp eq ptr %ekey, null
  br i1 %isnull, label %done, label %chk_h
chk_h:
  %ehp   = getelementptr i8, ptr %ep, i64 8
  %ehash = load i64, ptr %ehp, align 8
  %heq   = icmp eq i64 %ehash, %key
  br i1 %heq, label %chk_tp, label %step
chk_tp:
  %etpp = getelementptr i8, ptr %ekey, i64 8
  %etp  = load ptr, ptr %etpp, align 8
  %isint = icmp eq ptr %etp, %long_tp
  br i1 %isint, label %unbox, label %bad
unbox:
  %tagp = getelementptr i8, ptr %ekey, i64 16
  %tag  = load i64, ptr %tagp, align 8
  %compact = icmp ult i64 %tag, 24
  br i1 %compact, label %read_d, label %bad
read_d:
  %d0p = getelementptr i8, ptr %ekey, i64 24
  %d0_32 = load i32, ptr %d0p, align 4
  %d0 = zext i32 %d0_32 to i64
  %one_d = icmp ult i64 %tag, 16
  br i1 %one_d, label %chk_val, label %two_d
two_d:
  %d1p = getelementptr i8, ptr %ekey, i64 28
  %d1_32 = load i32, ptr %d1p, align 4
  %d1 = zext i32 %d1_32 to i64
  %d1s = shl i64 %d1, 30
  %mag2 = or i64 %d0, %d1s
  br label %chk_val
chk_val:
  %mag = phi i64 [ %d0, %read_d ], [ %mag2, %two_d ]
  %negb = and i64 %tag, 2
  %isneg = icmp ne i64 %negb, 0
  %nmag = sub i64 0, %mag
  %ev = select i1 %isneg, i64 %nmag, i64 %mag
  %veq = icmp eq i64 %ev, %key
  br i1 %veq, label %done, label %step
step:
  %next_rem = sub i64 %rem, 1
  %more = icmp sgt i64 %next_rem, 0
  %next_i = add i64 %cur_i, 1
  br i1 %more, label %probe, label %bad, !llvm.loop !0
done:
  %found = phi i64 [ 0, %probe ], [ 1, %chk_val ]
  store i64 %found, ptr %pdst, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_ISINSTANCE_EXACT(ptr %slots, ptr %brk) {{
entry:
  ; slots[A] = PyObject*, slots[B] = PyTypeObject* (exact type), slots[D] = 0|1, IMM = &PyType_IsSubtype
  %pobj = getelementptr i8, ptr %slots, i64 {A}
  %pcls = getelementptr i8, ptr %slots, i64 {B}
  %pdst = getelementptr i8, ptr %slots, i64 {D}
  %obj = load ptr, ptr %pobj, align 8
  %cls = load ptr, ptr %pcls, align 8
  %tpp = getelementptr i8, ptr %obj, i64 8
  %tp  = load ptr, ptr %tpp, align 8
  %eq  = icmp eq ptr %tp, %cls
  br i1 %eq, label %done, label %sub
sub:
  %fn = inttoptr i64 {IMM} to ptr
  %rc = call i32 %fn(ptr %tp, ptr %cls)
  %nz = icmp ne i32 %rc, 0
  %sub_res = zext i1 %nz to i64
  br label %done
done:
  %ans = phi i64 [ 1, %entry ], [ %sub_res, %sub ]
  store i64 %ans, ptr %pdst, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_CALL_HELPER(ptr %slots, ptr %brk) {{
entry:
  %fn = inttoptr i64 {IMM} to ptr
  %rc = call i64 %fn(ptr %slots, i64 {A}, i64 {B}, i64 {D})
  %bad = icmp slt i64 %rc, 0
  br i1 %bad, label %fail, label %ok
ok:
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
fail:
  ret i64 %rc
}}

define ghccc i64 @ST_PYOBJ_LEN16(ptr %slots, ptr %brk) {{
entry:
  ; Load Py_ssize_t at offset +16 (PyVarObject.ob_size for list, PyDictObject.ma_used for dict).
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %obj = load ptr, ptr %pa, align 8
  %lp = getelementptr i8, ptr %obj, i64 16
  %ln = load i64, ptr %lp, align 8
  store i64 %ln, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_PYOBJ_SUBSCR_I64(ptr %slots, ptr %brk) {{
entry:
  ; slots[A] = ob_item (PyObject**), slots[A+8] = len, slots[B] = index -> slots[D] = PyObject* (borrowed)
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %plen = getelementptr i8, ptr %slots, i64 {OFF_A8_MAGIC}
  %pb = getelementptr i8, ptr %slots, i64 {B}
  %pd = getelementptr i8, ptr %slots, i64 {D}
  %base = load ptr, ptr %pa, align 8
  %len = load i64, ptr %plen, align 8
  %idx0 = load i64, ptr %pb, align 8
  %isneg = icmp slt i64 %idx0, 0
  %adj = add i64 %idx0, %len
  %idx = select i1 %isneg, i64 %adj, i64 %idx0
  %oob = icmp uge i64 %idx, %len
  br i1 %oob, label %bad, label %ok
ok:
  %ep = getelementptr ptr, ptr %base, i64 %idx
  %elem = load ptr, ptr %ep, align 8
  store ptr %elem, ptr %pd, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
bad:
  ret i64 -1
}}

define ghccc i64 @ST_SET_OSR_ID(ptr %slots, ptr %brk) {{
entry:
  ; Store active OSR deopt checkpoint ID into slots[130] (offset 1040).
  %posr = getelementptr i8, ptr %slots, i64 1040
  store i64 {IMM}, ptr %posr, align 8
  %r = musttail call ghccc i64 @__next(ptr %slots, ptr %brk)
  ret i64 %r
}}

define ghccc i64 @ST_RET_PYOBJ(ptr %slots, ptr %brk) {{
entry:
  ; Move PyObject* slots[A] -> slots[0], record source offset A in slots[130] for ownership transfer, return tag 6.
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %val = load i64, ptr %pa, align 8
  store i64 %val, ptr %slots, align 8
  %psrc = getelementptr i8, ptr %slots, i64 1040
  store i64 {A}, ptr %psrc, align 8
  ret i64 6
}}

define ghccc i64 @ST_RET_ARG(ptr %slots, ptr %brk) {{
  ; Native callers consume the scalar, the Python boundary retains its identity.
  %pa = getelementptr i8, ptr %slots, i64 {A}
  %v = load i64, ptr %pa, align 8
  store i64 %v, ptr %slots, align 8
  %idx = getelementptr i64, ptr %slots, i64 1
  store i64 {IMM}, ptr %idx, align 8
  ret i64 7
}}

!0 = distinct !{{!0, !1, !2}}
!1 = !{{!"llvm.loop.vectorize.enable", i1 false}}
!2 = !{{!"llvm.loop.unroll.disable"}}
''')
    return "\n".join(parts)


def _parse_coff(obj_bytes):
    """Parse Windows x64 COFF object file and return per-function (code_bytes, relocs)."""
    machine, nsec, _, sym_off, nsym, opt_sz, _ = struct.unpack_from("<HHIIIHH", obj_bytes, 0)
    assert machine == 0x8664, f"expected AMD64 COFF, got {hex(machine)}"
    str_off = sym_off + nsym * 18

    def read_name(raw8):
        if raw8[:4] == b"\x00\x00\x00\x00":
            off = struct.unpack_from("<I", raw8, 4)[0]
            end = obj_bytes.index(b"\x00", str_off + off)
            return obj_bytes[str_off + off:end].decode("ascii")
        return raw8.rstrip(b"\x00").decode("ascii")

    # Parse sections
    sec_off = 20 + opt_sz
    sections = []
    for i in range(nsec):
        name_raw, vsize, vaddr, raw_sz, raw_ptr, rel_ptr, _, nrel, _, flags = struct.unpack_from(
            "<8sIIIIIIHHI", obj_bytes, sec_off + i * 40
        )
        data = obj_bytes[raw_ptr:raw_ptr + raw_sz]
        relocs = []
        for r in range(nrel):
            r_vaddr, r_sym, r_type = struct.unpack_from("<IIH", obj_bytes, rel_ptr + r * 10)
            relocs.append((r_vaddr, r_sym, r_type))
        sections.append((read_name(name_raw), data, relocs))

    # Parse symbol table (skip aux symbols)
    symbols = {}
    i = 0
    while i < nsym:
        raw8, val, sec_num, typ, sclass, naux = struct.unpack_from("<8sIhHBB", obj_bytes, sym_off + i * 18)
        symbols[i] = (read_name(raw8), val, sec_num, sclass)
        i += 1 + naux

    # Find text section (section 1-based)
    text_idx = next(idx for idx, (nm, _, _) in enumerate(sections) if nm == ".text")
    text_data, text_relocs = sections[text_idx][1], sections[text_idx][2]

    # Collect defined external functions in .text sorted by offset
    funcs = sorted(
        (val, nm) for nm, val, sec_num, sclass in symbols.values()
        if sec_num == text_idx + 1 and sclass == 2 and (nm in STENCIL_NAMES or nm == "stencil_trampoline")
    )
    out = {}
    for fi, (start, nm) in enumerate(funcs):
        end = funcs[fi + 1][0] if fi + 1 < len(funcs) else len(text_data)
        code = bytearray(text_data[start:end])
        # Trim trailing 0xCC / 0x90 alignment padding emitted between functions
        while code and code[-1] in (0xCC, 0x90):
            # Ensure we don't trim inside a relocation!
            if any(start + len(code) - 1 in range(rv, rv + 4) for rv, _, _ in text_relocs):
                break
            code.pop()
        frelocs = []
        for rv, rsym, rtype in text_relocs:
            if start <= rv < start + len(code):
                target_name = symbols[rsym][0]
                frelocs.append((rv - start, target_name, rtype))
        out[nm] = (bytes(code), frelocs)
    return out


def _is_x64_nop_padding(buf):
    """Return True if buf consists solely of x86-64 alignment NOP / INT3 padding."""
    i, n = 0, len(buf)
    while i < n:
        b = buf[i]
        if b in (0x90, 0xCC):
            i += 1
            continue
        # Multi-byte NOP: (0x66)* (0x2E)? 0x0F 0x1F <ModRM> ...
        j = i
        while j < n and buf[j] == 0x66:
            j += 1
        if j < n and buf[j] == 0x2E:
            j += 1
        if j + 2 < n and buf[j] == 0x0F and buf[j + 1] == 0x1F:
            modrm = buf[j + 2]
            mod = (modrm >> 6) & 3
            rm = modrm & 7
            k = j + 3
            if mod != 3 and rm == 4:
                k += 1  # SIB byte
            if mod == 1:
                k += 1  # disp8
            elif mod == 2:
                k += 4  # disp32
            if k <= n:
                i = k
                continue
        return False
    return True


def _trim_nop_padding(code, relocs):
    """Strip trailing x86-64 alignment NOP padding emitted by LLVM between functions."""
    # Find the end of the last relocation or non-padding instruction.
    min_end = max((rv + 4 for rv, _, _ in relocs), default=0)
    # Try cutting at every position >= min_end from smallest to largest; pick earliest where suffix is pure NOPs.
    # Specifically check right after a 5-byte E9 jump or 1-byte C3 ret if suffix is NOP padding.
    for pos in range(min_end, len(code)):
        if _is_x64_nop_padding(code[pos:]):
            return code[:pos]
    return code


def _find_all(buf, needle):
    res, pos = [], 0
    while True:
        idx = buf.find(needle, pos)
        if idx < 0:
            return res
        res.append(idx)
        pos = idx + 1


def generate(output_path: Path):
    binding.initialize_native_target()
    binding.initialize_native_asmprinter()
    ir_text = _build_ir()
    tm = binding.Target.from_default_triple().create_target_machine(
        cpu="x86-64-v3", features="-fma", opt=3, codemodel="small"
    )
    mod = binding.parse_assembly(ir_text)
    mod.verify()
    with binding.create_pipeline_tuning_options(speed_level=3) as tuning:
        with binding.create_pass_builder(tm, tuning) as pb:
            with pb.getModulePassManager() as pm:
                pm.run(mod, pb)
    obj = tm.emit_object(mod)
    parsed = _parse_coff(obj)

    lines = [
        "/* AUTO-GENERATED by tools/gen_stencils.py -- DO NOT EDIT BY HAND. */",
        "/* Build-time LLVM -O3 (-fma) x86-64 Copy-and-Patch typed stencils. */",
        "#pragma once",
        "#include <stdint.h>",
        "",
        "enum {",
    ]
    for idx, nm in enumerate(STENCIL_NAMES):
        lines.append(f"    {nm} = {idx},")
    lines.append(f"    STENCIL_COUNT = {len(STENCIL_NAMES)},")
    lines.append("};")
    lines.append("")

    # Emit trampoline bytes
    tramp_code, tramp_relocs = parsed["stencil_trampoline"]
    tramp_code = _trim_nop_padding(tramp_code, tramp_relocs)
    assert not tramp_relocs, f"unexpected relocs in stencil_trampoline: {tramp_relocs}"
    tramp_hex = ", ".join(f"0x{b:02x}" for b in tramp_code)
    lines.append(f"static const unsigned char STENCIL_TRAMPOLINE_CODE[{len(tramp_code)}] = {{ {tramp_hex} }};")
    lines.append("")

    # Pack all stencil code bytes into one flat blob + descriptor table
    blob = bytearray()
    descs = []
    p_a = struct.pack("<I", OFF_A_MAGIC)
    p_a8 = struct.pack("<I", OFF_A8_MAGIC)
    p_b = struct.pack("<I", OFF_B_MAGIC)
    p_c = struct.pack("<I", OFF_C_MAGIC)
    p_d = struct.pack("<I", OFF_DST_MAGIC)
    p_imm = struct.pack("<Q", IMM64_MAGIC)

    for nm in STENCIL_NAMES:
        code, relocs = parsed[nm]
        code = bytearray(_trim_nop_padding(code, relocs))
        next_rels = []
        branch_rel = -1
        tail_next = 0
        for roff, rname, rtype in relocs:
            assert rtype == 4, f"expected IMAGE_REL_AMD64_REL32 (4) in {nm}, got {rtype} for {rname}"
            if rname == "__next":
                next_rels.append(roff)
            elif rname == "__branch":
                assert branch_rel == -1, f"multiple __branch in {nm}"
                branch_rel = roff
            else:
                raise RuntimeError(f"unexpected external reloc {rname} in {nm}")
        # If the stencil ends with `e9 <rel32 to __next>`, strip the 5-byte fallthrough jump!
        if next_rels and next_rels[-1] == len(code) - 4 and code[next_rels[-1] - 1] == 0xE9:
            code = code[:-5]
            next_rels.pop()
            tail_next = 1
        assert len(next_rels) <= 2, f"too many __next in {nm}: {next_rels}"
        oa = _find_all(code, p_a)
        oa8 = _find_all(code, p_a8)
        ob = _find_all(code, p_b)
        oc = _find_all(code, p_c)
        om = _find_all(code, struct.pack("<I", OFF_MASK_MAGIC))
        assert len(om) == int(nm.endswith("_MASK")), (nm, om)
        assert len(oc) == int(nm in ("ST_IMUL_ADD_MASK", "ST_IMUL_SUB_MASK")), (nm, oc)
        od = _find_all(code, p_d)
        oimm = _find_all(code, p_imm)
        assert len(oa) <= 4 and len(oa8) <= 4 and len(ob) <= 2 and len(od) <= 2 and len(oimm) <= 1, (
            f"unexpected holes in {nm}: a={oa} a8={oa8} b={ob} d={od} imm={oimm}"
        )
        start = len(blob)
        blob.extend(code)
        oa_pad = (oa + [-1, -1, -1, -1])[:4]
        oa8_pad = (oa8 + [-1, -1, -1, -1])[:4]
        ob_pad = (ob + [-1, -1])[:2]
        od_pad = (od + [-1, -1])[:2]
        descs.append((
            nm, start, len(code),
            oa_pad, oa8_pad, ob_pad, od_pad,
            oimm[0] if len(oimm) > 0 else -1,
            next_rels[0] if len(next_rels) > 0 else -1,
            next_rels[1] if len(next_rels) > 1 else -1,
            branch_rel, tail_next, oc[0] if oc else -1, om[0] if om else -1,
        ))

    lines.append("typedef struct {")
    lines.append("    uint16_t code_off, code_len;")
    lines.append("    int16_t off_a[4], off_a8[4], off_b[2], off_d[2], off_imm;")
    lines.append("    int16_t rel_next0, rel_next1, rel_branch;")
    lines.append("    uint8_t tail_next;")
    lines.append("    int16_t off_c, off_mask;")
    lines.append("} StencilDesc;")
    lines.append("")
    lines.append(f"static const unsigned char STENCIL_CODE_BLOB[{len(blob)}] = {{")
    for i in range(0, len(blob), 16):
        chunk = ", ".join(f"0x{b:02x}" for b in blob[i:i + 16])
        lines.append(f"    {chunk},")
    lines.append("};")
    lines.append("")
    lines.append(f"static const StencilDesc STENCIL_DESCS[STENCIL_COUNT] = {{")
    for d in descs:
        nm, st, ln, oa_p, oa8_p, ob_p, od_p, im, rn0, rn1, rb, tn, oc, om = d
        sa = "{" + ", ".join(map(str, oa_p)) + "}"
        sa8 = "{" + ", ".join(map(str, oa8_p)) + "}"
        sb = "{" + ", ".join(map(str, ob_p)) + "}"
        sd = "{" + ", ".join(map(str, od_p)) + "}"
        lines.append(f"    /* {nm:19s} */ {{ {st}, {ln}, {sa}, {sa8}, {sb}, {sd}, {im}, {rn0}, {rn1}, {rb}, {tn}, {oc}, {om} }},")
    lines.append("};")
    lines.append("")
    output_path.write_text("\n".join(lines), encoding="ascii")
    print(f"Generated {output_path}: {len(STENCIL_NAMES)} stencils, {len(blob)} bytes total code, trampoline {len(tramp_code)} bytes.")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    generate(root / "src" / "recompyler" / "ir" / "_typed_stencils_gen.h")
