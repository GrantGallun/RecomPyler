"""Automatic Eager NumPy Expression-Chain DAG Fusion.

Statically analyzes arbitrary non-escaping NumPy ndarray expression chains directly
from CPython 3.14 bytecode (zero llvmlite import unless a multi-op NumPy DAG
actually matches), eliminates all intermediate DRAM array allocations, and
compiles a single-pass AVX2 (-fma, strict IEEE-754) LLVM -O3 kernel installed
via `_fork_entry_native.install_fused_np`.

Supported DAG operations:
- Inputs: 1..8 same-shape C-contiguous float64 ndarrays + 0..8 float/int scalars
- Elementwise arithmetic: +, -, *, /, **2, **0.5, -x, abs/np.abs/np.fabs,
  np.square, np.negative, np.add/subtract/multiply/divide
- Transcendentals: np.sqrt, np.exp, np.sin, np.cos, np.log
- Elementwise select/minmax: np.where(mask, a, b), np.maximum(a, b), np.minimum(a, b)
- Comparisons & boolean masks: <, <=, ==, !=, >, >=, &, |, ~
- Masked filtering: expr[mask] fed into .sum()/.mean()/.max()/.min()/.any()/.all()
- Terminal consumers:
  - return expr                -> single output np.empty(shape, float64) (bit-exact!)
  - .sum() / np.sum()          -> fused 4-lane AVX2 block-chunked reduction
  - .mean() / np.mean()        -> fused 4-lane AVX2 reduction / count (bails on empty)
  - .max() / np.max() / amax   -> fused reduction (bails on empty or NaN)
  - .min() / np.min() / amin   -> fused reduction (bails on empty or NaN)
  - .any() / np.any()          -> short-circuiting reduction returning np.bool_
  - .all() / np.all()          -> short-circuiting reduction returning np.bool_
  - np.dot(e1, e2)             -> fused 1D inner product (guards ndim == 1)
"""
import ctypes
import dis
import math
import os
import sys
from types import ModuleType

NP_RET_ARRAY = 0
NP_RET_F64 = 1
NP_RET_BOOL = 2
NP_RET_F64_1D = 3
NP_RET_EXACT_SUM = 4
NP_RET_EXACT_MEAN = 5
NP_RET_BASE_MASK = 15
NP_FLAG_F32 = 16
NP_FLAG_PAR_OK = 32

_F32_MAX = 3.4028234663852886e+38

FUSED_NP_MAX_ARRS = 8
FUSED_NP_MAX_SCALARS = 8
FUSED_NP_MAX_CODE = 1024
FUSED_NP_MAX_GGUARDS = 8

_BINOP_MAP = {
    0: "add",
    10: "sub",
    5: "mul",
    11: "div",
    8: "pow",
    1: "and",
    7: "or",
}
_INPLACE_BINOP_MAP = {
    13: "add",
    23: "sub",
    18: "mul",
    24: "div",
    21: "pow",
    14: "and",
    20: "or",
}
_CMP_OPS = {"<", "<=", "==", "!=", ">", ">="}

_NP_UNARY = {
    "sqrt": "sqrt",
    "exp": "exp",
    "sin": "sin",
    "cos": "cos",
    "log": "log",
    "abs": "abs",
    "absolute": "abs",
    "fabs": "abs",
    "square": "square",
    "negative": "neg",
}
_NP_BINARY = {
    "add": "add",
    "subtract": "sub",
    "multiply": "mul",
    "divide": "div",
    "true_divide": "div",
    "maximum": "maximum",
    "minimum": "minimum",
}
_NP_REDUCE = {
    "sum": "sum",
    "mean": "mean",
    "max": "max",
    "amax": "max",
    "min": "min",
    "amin": "min",
    "any": "any",
    "all": "all",
}


class _Node:
    """DAG node with value kind ('f64', 'bool', 'masked') and identity CSE."""
    __slots__ = ("kind", "op", "args", "val", "is_arr")

    def __init__(self, kind, op, args=(), val=None, is_arr=False):
        self.kind = kind
        self.op = op
        self.args = args
        self.val = val
        self.is_arr = is_arr


def _expand_np_bytecode(code):
    ops = []
    ret_pc = None
    for ins in dis.get_instructions(code):
        op = ins.opname
        off = ins.offset
        if op == "CACHE":
            continue
        if op == "EXTENDED_ARG":
            continue
        if op in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
            n1, n2 = ins.argval
            ops.append((off, "LOAD_FAST", 0, n1))
            ops.append((off, "LOAD_FAST", 0, n2))
        elif op == "STORE_FAST_LOAD_FAST":
            s, l = ins.argval
            ops.append((off, "STORE_FAST", 0, s))
            ops.append((off, "LOAD_FAST", 0, l))
        elif op == "STORE_FAST_STORE_FAST":
            s1, s2 = ins.argval
            ops.append((off, "STORE_FAST", 0, s1))
            ops.append((off, "STORE_FAST", 0, s2))
        elif op in ("LOAD_FAST", "LOAD_FAST_BORROW", "LOAD_FAST_CHECK"):
            ops.append((off, "LOAD_FAST", 0, ins.argval))
        elif op == "LOAD_SMALL_INT":
            ops.append((off, "LOAD_CONST", 0, ins.argval))
        elif op in ("RESUME", "NOP", "NOT_TAKEN", "PUSH_NULL", "MAKE_CELL"):
            continue
        else:
            if op == "RETURN_VALUE":
                if ret_pc is not None:
                    # Only straight-line single-return DAGs.
                    return None, None
                ret_pc = off
            ops.append((off, op, ins.arg or 0, ins.argval))
    return ops, ret_pc


def _has_trapping_op(node):
    """Return True if evaluating node can trigger an IEEE-754 warning / np.errstate trap."""
    if node is None:
        return False
    seen = set()

    def walk(n):
        nid = id(n)
        if nid in seen:
            return False
        seen.add(nid)
        if n.op == "binary" and n.val in ("add", "sub", "mul", "div"):
            return True
        if n.op == "unary" and n.val in ("square", "sqrt", "exp", "sin", "cos", "log"):
            return True
        for a in n.args:
            if isinstance(a, _Node) and walk(a):
                return True
        return False

    return walk(node)


def _count_dag_ops(root):
    seen = set()
    compute = 0

    def walk(node):
        nonlocal compute
        nid = id(node)
        if nid in seen:
            return
        seen.add(nid)
        if node.op in ("unary", "binary", "cmp", "where", "masked"):
            compute += 1
        for a in node.args:
            if isinstance(a, _Node):
                walk(a)

    walk(root)
    return compute


def _has_transcendental_op(node):
    """Return True if node uses exp/sin/cos/log (which have 1-2 ULP SIMD approx diffs in float32 NumPy)."""
    if node is None:
        return False
    seen = set()

    def walk(n):
        nid = id(n)
        if nid in seen:
            return False
        seen.add(nid)
        if n.op == "unary" and n.val in ("exp", "sin", "cos", "log"):
            return True
        for a in n.args:
            if isinstance(a, _Node) and walk(a):
                return True
        return False

    return walk(node)


def extract_numpy_dag(fn, *, frame=None, min_size=0, fast_math=None, strict_reduce=None, dtype=None):
    """Pure-Python bytecode DAG extractor (ZERO llvmlite import).

    Supports both float64 (4-wide AVX2) and float32 (8-wide AVX2).
    Default (fast_math=False): 100% bit-exact to NumPy! Elementwise ops,
    .max()/.min()/.any()/.all() fuse completely, and .sum()/.mean() (masked
    or multi-op) fuse all compute + compaction in AVX2 then run NumPy's exact
    final reduction.
    With fast_math=True (`--fast` / RECOMPYLER_FAST=1): also register-fuses
    .sum()/.mean()/np.dot() with AVX2 SIMD reduction and enables float32
    exp/sin/cos/log via UCRT.
    """
    np = sys.modules.get("numpy")
    if np is None:
        return None
    if strict_reduce is True or os.environ.get("RECOMPYLER_STRICT_NP_REDUCE") == "1":
        fast_math = False
    elif fast_math is None:
        fast_math = (os.environ.get("RECOMPYLER_FAST") == "1")
    code = getattr(fn, "__code__", None)
    if code is None or len(code.co_code) > FUSED_NP_MAX_CODE:
        return None
    if code.co_flags & 0x2AC:
        return None
    if code.co_kwonlyargcount or code.co_freevars or code.co_exceptiontable:
        return None
    nargs = code.co_argcount
    if nargs < 1 or nargs > (FUSED_NP_MAX_ARRS + FUSED_NP_MAX_SCALARS):
        return None

    ops, ret_pc = _expand_np_bytecode(code)
    if not ops or ret_pc is None:
        return None
    # Straight-line NumPy DAGs have no Python control-flow jumps.
    for _, op, _, _ in ops:
        if "JUMP" in op or op == "FOR_ITER":
            return None

    fn_globals = getattr(fn, "__globals__", None) or {}
    ndarray_type = np.ndarray
    np_float64 = np.float64
    np_float32 = np.float32

    # Map known numpy callable objects -> canonical name for direct `from numpy import ...`
    np_fn_by_id = {}
    for nm in list(_NP_UNARY) + list(_NP_BINARY) + list(_NP_REDUCE) + ["where", "dot"]:
        obj = getattr(np, nm, None)
        if obj is not None:
            np_fn_by_id[id(obj)] = (nm, obj)

    # Determine which arguments are arrays vs scalars, and whether dtype is float32 or float64.
    arg_names = code.co_varnames[:nargs]
    arr_slots = []
    scalar_slots = []
    param_nodes = {}
    is_f32 = (dtype is np_float32)

    if frame is not None:
        f_locals = frame.f_locals
        first_shape = None
        first_dtype = None
        scalar_vals = []
        for i, nm in enumerate(arg_names):
            if nm not in f_locals:
                return None
            v = f_locals[nm]
            tv = type(v)
            if tv is ndarray_type:
                if (v.dtype != np_float64 and v.dtype != np_float32) or not v.flags.c_contiguous or v.ndim < 1:
                    return None
                if first_shape is None:
                    first_shape = v.shape
                    first_dtype = v.dtype
                    if min_size and v.size < min_size:
                        return None
                elif v.shape != first_shape or v.dtype != first_dtype:
                    return None
                aidx = len(arr_slots)
                if aidx >= FUSED_NP_MAX_ARRS:
                    return None
                arr_slots.append(i)
                param_nodes[nm] = _Node("f64", "arr", val=aidx, is_arr=True)
            elif tv is float or tv is int or tv is np_float64 or tv is np_float32:
                sidx = len(scalar_slots)
                if sidx >= FUSED_NP_MAX_SCALARS:
                    return None
                scalar_slots.append(i)
                scalar_vals.append((tv, v))
                param_nodes[nm] = _Node("f64", "scalar", val=sidx, is_arr=False)
            else:
                return None
        if not arr_slots:
            return None
        is_f32 = (first_dtype == np_float32)
        for tv, v in scalar_vals:
            if is_f32:
                # NEP 50: np.float64 scalar promotes float32 array -> float64!
                if tv is np_float64:
                    return None
                fv = float(v)
                if math.isfinite(fv) and abs(fv) > _F32_MAX:
                    return None
            else:
                if tv is np_float32:
                    return None
    else:
        # Static classification: require explicit `np`/numpy usage in globals so we never
        # misclassify pure-Python scalar functions on Call #0 before observing live args.
        has_np_ref = False
        for _, op, _, argval in ops:
            if op == "LOAD_GLOBAL":
                gobj = fn_globals.get(argval)
                if gobj is np or id(gobj) in np_fn_by_id:
                    has_np_ref = True
                    break
            elif op == "LOAD_ATTR" and argval in _NP_REDUCE:
                has_np_ref = True
                break
        if not has_np_ref:
            return None
        # Heuristically mark params that ONLY appear as RHS of COMPARE_OP (e.g. `y > t`)
        # and never as arithmetic operand with another param or method receiver as scalar.
        scalar_guess = set()
        used_as_arr = set()
        for idx, (_, op, arg, argval) in enumerate(ops):
            if op == "LOAD_FAST" and argval in arg_names:
                nxt = ops[idx + 1][1] if idx + 1 < len(ops) else ""
                if nxt == "COMPARE_OP" and idx > 0 and ops[idx - 1][1] == "LOAD_FAST" and ops[idx - 1][3] != argval:
                    scalar_guess.add(argval)
                else:
                    used_as_arr.add(argval)
        scalar_guess -= used_as_arr
        for i, nm in enumerate(arg_names):
            if nm in scalar_guess:
                sidx = len(scalar_slots)
                if sidx >= FUSED_NP_MAX_SCALARS:
                    return None
                scalar_slots.append(i)
                param_nodes[nm] = _Node("f64", "scalar", val=sidx, is_arr=False)
            else:
                aidx = len(arr_slots)
                if aidx >= FUSED_NP_MAX_ARRS:
                    return None
                arr_slots.append(i)
                param_nodes[nm] = _Node("f64", "arr", val=aidx, is_arr=True)
        if not arr_slots:
            return None

    gguards = {}

    def add_gguard(name, obj):
        prev = gguards.get(name)
        if prev is not None:
            return prev is obj
        if len(gguards) >= FUSED_NP_MAX_GGUARDS:
            return False
        gguards[name] = obj
        return True

    env = dict(param_nodes)
    stack = []
    terminal = None

    for _, op, arg, argval in ops:
        if op == "LOAD_FAST":
            if argval not in env:
                return None
            stack.append(env[argval])

        elif op == "STORE_FAST":
            if not stack:
                return None
            val = stack.pop()
            if not isinstance(val, _Node):
                return None
            env[argval] = val

        elif op == "LOAD_CONST":
            tv = type(argval)
            if tv is float or tv is int:
                fv = float(argval)
                if is_f32 and math.isfinite(fv) and abs(fv) > _F32_MAX:
                    return None
                stack.append(_Node("f64", "const_f64", val=fv, is_arr=False))
            elif tv is bool:
                stack.append(_Node("bool", "const_bool", val=bool(argval), is_arr=False))
            else:
                return None

        elif op == "LOAD_GLOBAL":
            gobj = fn_globals.get(argval)
            if gobj is np:
                if not add_gguard(argval, np):
                    return None
                stack.append(("NP_MOD", None))
            elif id(gobj) in np_fn_by_id:
                cname, cobj = np_fn_by_id[id(gobj)]
                if not add_gguard(argval, cobj):
                    return None
                stack.append(("NP_FN", cname))
            else:
                return None

        elif op == "LOAD_ATTR":
            if not stack:
                return None
            obj = stack.pop()
            if isinstance(obj, tuple) and obj[0] == "NP_MOD":
                if argval in _NP_UNARY or argval in _NP_BINARY or argval in _NP_REDUCE or argval in ("where", "dot"):
                    stack.append(("NP_FN", argval))
                else:
                    return None
            elif isinstance(obj, _Node) and argval in _NP_REDUCE:
                stack.append(("NP_METHOD", (argval, obj)))
            else:
                return None

        elif op == "COPY":
            d = argval
            if d < 1 or d > len(stack):
                return None
            stack.append(stack[-d])

        elif op == "SWAP":
            d = argval
            if d < 2 or d > len(stack):
                return None
            stack[-1], stack[-d] = stack[-d], stack[-1]

        elif op == "POP_TOP":
            if not stack:
                return None
            stack.pop()

        elif op == "UNARY_NEGATIVE":
            if not stack or not isinstance(stack[-1], _Node) or stack[-1].kind != "f64":
                return None
            x = stack.pop()
            stack.append(_Node("f64", "unary", args=(x,), val="neg", is_arr=x.is_arr))

        elif op == "UNARY_INVERT":
            if not stack or not isinstance(stack[-1], _Node) or stack[-1].kind != "bool":
                return None
            x = stack.pop()
            stack.append(_Node("bool", "unary", args=(x,), val="not", is_arr=x.is_arr))

        elif op == "BINARY_OP":
            if len(stack) < 2:
                return None
            rhs = stack.pop()
            lhs = stack.pop()
            if not isinstance(lhs, _Node) or not isinstance(rhs, _Node):
                return None
            if arg == 26:  # y[mask]
                if lhs.kind != "f64" or rhs.kind != "bool" or not (lhs.is_arr and rhs.is_arr):
                    return None
                stack.append(_Node("masked", "masked", args=(lhs, rhs), is_arr=True))
                continue
            bname = _BINOP_MAP.get(arg)
            if bname is None:
                # In-place ops (+=, -=, *=, /=, ...) mutate ndarray buffers in caller memory!
                # Allow only on pure scalars; reject immediately on arrays so mutations are never dropped.
                if lhs.is_arr:
                    return None
                bname = _INPLACE_BINOP_MAP.get(arg)
                if bname is None:
                    return None
            if bname in ("and", "or"):
                if lhs.kind != "bool" or rhs.kind != "bool":
                    return None
                stack.append(_Node("bool", "binary", args=(lhs, rhs), val=bname, is_arr=(lhs.is_arr or rhs.is_arr)))
            elif bname == "pow":
                if lhs.kind != "f64" or rhs.op != "const_f64":
                    return None
                if rhs.val == 2.0:
                    stack.append(_Node("f64", "unary", args=(lhs,), val="square", is_arr=lhs.is_arr))
                elif rhs.val == 0.5:
                    stack.append(_Node("f64", "unary", args=(lhs,), val="sqrt", is_arr=lhs.is_arr))
                else:
                    return None
            else:
                if lhs.kind != "f64" or rhs.kind != "f64":
                    return None
                stack.append(_Node("f64", "binary", args=(lhs, rhs), val=bname, is_arr=(lhs.is_arr or rhs.is_arr)))

        elif op == "COMPARE_OP":
            if len(stack) < 2 or argval not in _CMP_OPS:
                return None
            rhs = stack.pop()
            lhs = stack.pop()
            if not isinstance(lhs, _Node) or not isinstance(rhs, _Node):
                return None
            if lhs.kind != "f64" or rhs.kind != "f64":
                return None
            stack.append(_Node("bool", "cmp", args=(lhs, rhs), val=argval, is_arr=(lhs.is_arr or rhs.is_arr)))

        elif op == "CALL":
            argc = argval
            if len(stack) < argc + 1:
                return None
            cargs = [stack.pop() for _ in range(argc)]
            cargs.reverse()
            callee = stack.pop()
            if not isinstance(callee, tuple):
                return None
            ctag, cval = callee
            if ctag == "NP_METHOD":
                if argc != 0:
                    return None
                mname, recv = cval
                rkind = _NP_REDUCE[mname]
                if not recv.is_arr:
                    return None
                if rkind in ("any", "all"):
                    if recv.kind not in ("bool", "f64", "masked"):
                        return None
                    stack.append(_Node("term_bool", "reduce", args=(recv,), val=rkind, is_arr=False))
                else:
                    if recv.kind not in ("f64", "masked"):
                        return None
                    stack.append(_Node("term_f64", "reduce", args=(recv,), val=rkind, is_arr=False))
            elif ctag == "NP_FN":
                fname = cval
                if fname in _NP_UNARY and argc == 1:
                    x = cargs[0]
                    if not isinstance(x, _Node) or x.kind != "f64":
                        return None
                    stack.append(_Node("f64", "unary", args=(x,), val=_NP_UNARY[fname], is_arr=x.is_arr))
                elif fname in _NP_BINARY and argc == 2:
                    a, b = cargs
                    if not isinstance(a, _Node) or not isinstance(b, _Node) or a.kind != "f64" or b.kind != "f64":
                        return None
                    stack.append(_Node("f64", "binary", args=(a, b), val=_NP_BINARY[fname], is_arr=(a.is_arr or b.is_arr)))
                elif fname == "where" and argc == 3:
                    c, a, b = cargs
                    if (not isinstance(c, _Node) or not isinstance(a, _Node) or not isinstance(b, _Node)
                            or c.kind != "bool" or a.kind != "f64" or b.kind != "f64"):
                        return None
                    stack.append(_Node("f64", "where", args=(c, a, b), is_arr=(c.is_arr or a.is_arr or b.is_arr)))
                elif fname in _NP_REDUCE and argc == 1:
                    x = cargs[0]
                    if not isinstance(x, _Node) or not x.is_arr:
                        return None
                    rkind = _NP_REDUCE[fname]
                    if rkind in ("any", "all"):
                        if x.kind not in ("bool", "f64", "masked"):
                            return None
                        stack.append(_Node("term_bool", "reduce", args=(x,), val=rkind, is_arr=False))
                    else:
                        if x.kind not in ("f64", "masked"):
                            return None
                        stack.append(_Node("term_f64", "reduce", args=(x,), val=rkind, is_arr=False))
                elif fname == "dot" and argc == 2:
                    a, b = cargs
                    if (not isinstance(a, _Node) or not isinstance(b, _Node)
                            or a.kind != "f64" or b.kind != "f64" or not (a.is_arr and b.is_arr)):
                        return None
                    stack.append(_Node("term_dot", "dot", args=(a, b), is_arr=False))
                else:
                    return None
            else:
                return None

        elif op == "RETURN_VALUE":
            if len(stack) != 1 or not isinstance(stack[0], _Node):
                return None
            terminal = stack.pop()
            break

        else:
            return None

    if terminal is None:
        return None

    # Require genuine fusion (at least 1 intermediate array eliminated!).
    if terminal.kind == "f64":
        if not terminal.is_arr:
            return None
        n_ops = _count_dag_ops(terminal)
        if n_ops < 2:
            return None
        ret_kind = NP_RET_ARRAY
    elif terminal.kind == "term_f64":
        recv = terminal.args[0]
        n_ops = _count_dag_ops(recv)
        if n_ops < 1:
            return None
        if terminal.val in ("sum", "mean") and not fast_math:
            # Bit-exact default: fuse all upstream compute + masked compaction into one buffer,
            # then run NumPy's exact sum()/mean(). Require >=2 ops (or masked filter) so we save DRAM!
            if recv.op != "masked" and n_ops < 2:
                return None
            ret_kind = NP_RET_EXACT_SUM if terminal.val == "sum" else NP_RET_EXACT_MEAN
        else:
            ret_kind = NP_RET_F64
    elif terminal.kind == "term_bool":
        recv = terminal.args[0]
        n_ops = _count_dag_ops(recv)
        if n_ops < 1:
            return None
        ret_kind = NP_RET_BOOL
    elif terminal.kind == "term_dot":
        if not fast_math:
            return None
        n_ops = _count_dag_ops(terminal.args[0]) + _count_dag_ops(terminal.args[1])
        if n_ops < 1:
            return None
        ret_kind = NP_RET_F64_1D
    else:
        return None

    if is_f32 and not fast_math and _has_transcendental_op(terminal):
        return None

    return {
        "arr_slots": tuple(arr_slots),
        "scalar_slots": tuple(scalar_slots),
        "gguards": tuple(gguards.items()),
        "ret_kind": ret_kind,
        "ret_pc": ret_pc,
        "terminal": terminal,
        "is_f32": is_f32,
    }


_LLVM_READY = False
_UCRT_SYMS = None


def _ensure_llvm():
    global _LLVM_READY, _UCRT_SYMS
    from llvmlite import binding, ir
    if not _LLVM_READY:
        binding.initialize_native_target()
        binding.initialize_native_asmprinter()
        ucrt = ctypes.CDLL("ucrtbase")
        ntdll = ctypes.WinDLL("ntdll")
        _UCRT_SYMS = {
            "rc_np_exp": ctypes.cast(ucrt.exp, ctypes.c_void_p).value,
            "rc_np_sin": ctypes.cast(ucrt.sin, ctypes.c_void_p).value,
            "rc_np_cos": ctypes.cast(ucrt.cos, ctypes.c_void_p).value,
            "rc_np_log": ctypes.cast(ucrt.log, ctypes.c_void_p).value,
            "rc_np_expf": ctypes.cast(ucrt.expf, ctypes.c_void_p).value,
            "rc_np_sinf": ctypes.cast(ucrt.sinf, ctypes.c_void_p).value,
            "rc_np_cosf": ctypes.cast(ucrt.cosf, ctypes.c_void_p).value,
            "rc_np_logf": ctypes.cast(ucrt.logf, ctypes.c_void_p).value,
            "__chkstk": ctypes.cast(ntdll.__chkstk, ctypes.c_void_p).value,
        }
        for sym, addr in _UCRT_SYMS.items():
            binding.add_symbol(sym, addr)
        _LLVM_READY = True
    return binding, ir


_CMP_LLVM = {
    "<": "olt",
    "<=": "ole",
    "==": "oeq",
    "!=": "une",
    ">": "ogt",
    ">=": "oge",
}


def compile_fused_np(fn, *, frame=None, min_size=0, fast_math=None, strict_reduce=None, dtype=None):
    """Analyze & compile a NumPy expression-chain function into an AVX2 LLVM kernel.

    Returns (args_tuple_for_install_fused_np, obs_buf) or None.
    """
    dag = extract_numpy_dag(
        fn, frame=frame, min_size=min_size, fast_math=fast_math, strict_reduce=strict_reduce, dtype=dtype
    )
    if dag is None:
        return None

    np = sys.modules.get("numpy")
    if np is None:
        return None

    binding, ir = _ensure_llvm()
    tm = binding.Target.from_default_triple().create_target_machine(
        cpu="x86-64-v3", features="-fma", opt=3
    )
    return _build_llvm_kernel(dag, np, binding, ir, tm)


def _build_llvm_kernel(dag, np, binding, ir, tm):
    is_f32 = bool(dag.get("is_f32", False))
    W = 8 if is_f32 else 4
    align_bytes = 4 if is_f32 else 8

    i1 = ir.IntType(1)
    i32 = ir.IntType(32)
    i64 = ir.IntType(64)
    f64 = ir.DoubleType()
    fp = ir.FloatType() if is_f32 else f64
    ibits = i32 if is_f32 else i64
    vWfp = ir.VectorType(fp, W)
    vWi1 = ir.VectorType(i1, W)
    vWibits = ir.VectorType(ibits, W)
    vWi64 = ir.VectorType(i64, W)
    p_fp = ir.PointerType(fp)
    pp_fp = ir.PointerType(p_fp)
    p_vWfp = ir.PointerType(vWfp)
    p_f64 = ir.PointerType(f64)
    p_i64 = ir.PointerType(i64)

    mod = ir.Module(name="recompyler_fused_np")
    mod.triple = tm.triple
    mod.data_layout = str(tm.target_data)

    fp_tag = "f32" if is_f32 else "f64"
    vfp_tag = f"v{W}{fp_tag}"
    sqrt_s = ir.Function(mod, ir.FunctionType(fp, [fp]), name=f"llvm.sqrt.{fp_tag}")
    sqrt_v = ir.Function(mod, ir.FunctionType(vWfp, [vWfp]), name=f"llvm.sqrt.{vfp_tag}")
    fabs_s = ir.Function(mod, ir.FunctionType(fp, [fp]), name=f"llvm.fabs.{fp_tag}")
    fabs_v = ir.Function(mod, ir.FunctionType(vWfp, [vWfp]), name=f"llvm.fabs.{vfp_tag}")
    ucrt_fns = {}
    ucrt_sfx = "f" if is_f32 else ""
    for mname in ("exp", "sin", "cos", "log"):
        fdecl = ir.Function(mod, ir.FunctionType(fp, [fp]), name=f"rc_np_{mname}{ucrt_sfx}")
        fdecl.attributes.add("nounwind")
        fdecl.attributes.add("readnone")
        ucrt_fns[mname] = fdecl

    fn_ty = ir.FunctionType(i64, [pp_fp, p_f64, p_fp, i64, p_f64, p_i64])
    kfn = ir.Function(mod, fn_ty, name="fused_np_kernel")
    kfn.args[2].add_attribute("noalias")
    kfn.args[4].add_attribute("noalias")
    kfn.args[5].add_attribute("noalias")
    in_ptrs_arg, scalars_arg, out_ptr_arg, n_arg, ret_val_arg, breaker_arg = kfn.args

    entry_bb = kfn.append_basic_block("entry")
    b = ir.IRBuilder(entry_bb)

    n_arrs = len(dag["arr_slots"])
    n_scalars = len(dag["scalar_slots"])
    ret_kind = dag["ret_kind"]
    term = dag["terminal"]

    c0_i64 = ir.Constant(i64, 0)
    c1_i64 = ir.Constant(i64, 1)
    cW_i64 = ir.Constant(i64, W)
    cWm1_i64 = ir.Constant(i64, W - 1)
    c_chunk = ir.Constant(i64, 4096)
    c_neg1 = ir.Constant(i64, -1)
    c0_f64 = ir.Constant(f64, 0.0)
    c1_f64 = ir.Constant(f64, 1.0)
    c0_fp = ir.Constant(fp, 0.0)
    inf_bits_val = 0x7F800000 if is_f32 else 0x7FF0000000000000
    abs_mask_val = 0x7FFFFFFF if is_f32 else 0x7FFFFFFFFFFFFFFF
    min_norm_val = 0x00800000 if is_f32 else 0x0010000000000000
    exp_max_val = 88.72283935546875 if is_f32 else 709.782712893384
    exp_min_val = -87.3365447505531 if is_f32 else -708.3964185322641
    c_inf_bits = ir.Constant(ibits, inf_bits_val)
    c_abs_mask = ir.Constant(ibits, abs_mask_val)
    c_min_norm = ir.Constant(ibits, min_norm_val)
    c_exp_max = ir.Constant(fp, exp_max_val)
    c_exp_min = ir.Constant(fp, exp_min_val)
    v0_fp = ir.Constant(vWfp, [0.0] * W)
    v0_i64 = ir.Constant(vWi64, [0] * W)
    v1_i64 = ir.Constant(vWi64, [1] * W)
    v_inf_bits = ir.Constant(vWibits, [inf_bits_val] * W)
    v_abs_mask = ir.Constant(vWibits, [abs_mask_val] * W)
    v_min_norm = ir.Constant(vWibits, [min_norm_val] * W)
    v_exp_max = ir.Constant(vWfp, [exp_max_val] * W)
    v_exp_min = ir.Constant(vWfp, [exp_min_val] * W)
    v0_i1 = ir.Constant(vWi1, [0] * W)
    v1_i1 = ir.Constant(vWi1, [1] * W)
    c0_i1 = ir.Constant(i1, 0)
    c1_i1 = ir.Constant(i1, 1)

    fp_err_v_ptr = b.alloca(vWi1, name="fp_err_v")
    fp_err_s_ptr = b.alloca(i1, name="fp_err_s")
    b.store(v0_i1, fp_err_v_ptr)
    b.store(c0_i1, fp_err_s_ptr)

    arr_bases = [b.load(b.gep(in_ptrs_arg, [ir.Constant(i64, k)], inbounds=True)) for k in range(n_arrs)]
    sc_vals_s = []
    for k in range(n_scalars):
        sv64 = b.load(b.gep(scalars_arg, [ir.Constant(i64, k)], inbounds=True))
        sc_vals_s.append(b.fptrunc(sv64, fp) if is_f32 else sv64)

    def splat_fp(builder, s_val):
        u = ir.Constant(vWfp, ir.Undefined)
        u = builder.insert_element(u, s_val, ir.Constant(i32, 0))
        return builder.shuffle_vector(u, ir.Constant(vWfp, ir.Undefined),
                                      ir.Constant(ir.VectorType(i32, W), [0] * W))

    sc_vals_v = [splat_fp(b, sv) for sv in sc_vals_s]

    def flag_fp_err(builder, cond, vec):
        if vec:
            builder.store(builder.or_(builder.load(fp_err_v_ptr), cond), fp_err_v_ptr)
        else:
            builder.store(builder.or_(builder.load(fp_err_s_ptr), cond), fp_err_s_ptr)

    def check_arith_overflow(builder, res, a, c, vec, *, underflow_mode=None):
        # Replay possible overflow, invalid operations, and underflow in NumPy
        # so it applies the current floating-point error policy.
        ri = builder.bitcast(res, vWibits if vec else ibits)
        am = v_abs_mask if vec else c_abs_mask
        ib = v_inf_bits if vec else c_inf_bits
        res_abs = builder.and_(ri, am)
        is_inf = builder.icmp_unsigned("==", res_abs, ib)
        res_nan = builder.fcmp_unordered("uno", res, res)
        in_nan = builder.or_(builder.fcmp_unordered("uno", a, a),
                             builder.fcmp_unordered("uno", c, c))
        new_nan = builder.and_(res_nan, builder.xor(in_nan, v1_i1 if vec else c1_i1))
        err = builder.or_(is_inf, new_nan)
        if underflow_mode is not None:
            z = v0_fp if vec else c0_fp
            mn = v_min_norm if vec else c_min_norm
            # An inexact tiny result can round to the smallest normal and
            # still raise underflow in NumPy's ufunc loop.
            possibly_tiny = builder.icmp_unsigned("<=", res_abs, mn)
            a_nz = builder.fcmp_ordered("!=", a, z)
            if underflow_mode == "mul":
                c_ok = builder.fcmp_ordered("!=", c, z)
            else:
                # A finite dividend divided by infinity yields zero exactly.
                c_abs = builder.and_(builder.bitcast(c, vWibits if vec else ibits), am)
                c_ok = builder.icmp_unsigned("<", c_abs, ib)
            err = builder.or_(err, builder.and_(possibly_tiny, builder.and_(a_nz, c_ok)))
        flag_fp_err(builder, err, vec)

    def eval_node(builder, node, idx_val, vec, memo):
        nid = id(node)
        if nid in memo:
            return memo[nid]

        if node.op == "arr":
            p = builder.gep(arr_bases[node.val], [idx_val], inbounds=True)
            if vec:
                vp = builder.bitcast(p, p_vWfp)
                res = builder.load(vp, align=align_bytes)
            else:
                res = builder.load(p, align=align_bytes)

        elif node.op == "scalar":
            res = sc_vals_v[node.val] if vec else sc_vals_s[node.val]

        elif node.op == "const_f64":
            res = ir.Constant(vWfp, [node.val] * W) if vec else ir.Constant(fp, node.val)

        elif node.op == "const_bool":
            bv = 1 if node.val else 0
            res = ir.Constant(vWi1, [bv] * W) if vec else ir.Constant(i1, bv)

        elif node.op == "unary":
            x = eval_node(builder, node.args[0], idx_val, vec, memo)
            uop = node.val
            if uop == "neg":
                res = builder.fneg(x)
            elif uop == "square":
                res = builder.fmul(x, x)
                check_arith_overflow(builder, res, x, x, vec, underflow_mode="mul")
            elif uop == "abs":
                res = builder.call(fabs_v if vec else fabs_s, [x])
            elif uop == "sqrt":
                flag_fp_err(builder, builder.fcmp_ordered("<", x, v0_fp if vec else c0_fp), vec)
                res = builder.call(sqrt_v if vec else sqrt_s, [x])
            elif uop == "not":
                res = builder.xor(x, v1_i1 if vec else c1_i1)
            elif uop in ucrt_fns:
                if uop == "log":
                    flag_fp_err(builder, builder.fcmp_ordered("<=", x, v0_fp if vec else c0_fp), vec)
                elif uop == "exp":
                    ov = builder.fcmp_ordered(">", x, v_exp_max if vec else c_exp_max)
                    un = builder.fcmp_ordered("<", x, v_exp_min if vec else c_exp_min)
                    flag_fp_err(builder, builder.or_(ov, un), vec)
                elif uop in ("sin", "cos"):
                    # sin/cos of +/-inf yields invalid NaN warning in NumPy
                    xi = builder.bitcast(x, vWibits if vec else ibits)
                    flag_fp_err(builder, builder.icmp_unsigned("==", builder.and_(xi, v_abs_mask if vec else c_abs_mask),
                                                               v_inf_bits if vec else c_inf_bits), vec)
                cf = ucrt_fns[uop]
                if vec:
                    res = ir.Constant(vWfp, ir.Undefined)
                    for lane in range(W):
                        c_l = ir.Constant(i32, lane)
                        lv = builder.extract_element(x, c_l)
                        rv = builder.call(cf, [lv])
                        res = builder.insert_element(res, rv, c_l)
                else:
                    res = builder.call(cf, [x])
            else:
                raise RuntimeError(f"unsupported unary op {uop}")

        elif node.op == "binary":
            a = eval_node(builder, node.args[0], idx_val, vec, memo)
            c = eval_node(builder, node.args[1], idx_val, vec, memo)
            bop = node.val
            if bop == "add":
                res = builder.fadd(a, c)
                check_arith_overflow(builder, res, a, c, vec)
            elif bop == "sub":
                res = builder.fsub(a, c)
                check_arith_overflow(builder, res, a, c, vec)
            elif bop == "mul":
                res = builder.fmul(a, c)
                check_arith_overflow(builder, res, a, c, vec, underflow_mode="mul")
            elif bop == "div":
                # Guard divide-by-zero (both x/0 and 0/0) plus overflow/underflow so np.errstate/warnings match
                flag_fp_err(builder, builder.fcmp_ordered("==", c, v0_fp if vec else c0_fp), vec)
                res = builder.fdiv(a, c)
                check_arith_overflow(builder, res, a, c, vec, underflow_mode="div")
            elif bop == "and":
                res = builder.and_(a, c)
            elif bop == "or":
                res = builder.or_(a, c)
            elif bop == "maximum":
                # Exact NaN-propagating & x86 vmaxpd/vmaxps signed-zero semantics matching NumPy 2.4 AVX2
                gt = builder.fcmp_ordered(">", a, c)
                a_nan = builder.fcmp_unordered("uno", a, a)
                res = builder.select(builder.or_(gt, a_nan), a, c)
            elif bop == "minimum":
                # Exact NaN-propagating & x86 vminpd/vminps signed-zero semantics matching NumPy 2.4 AVX2
                lt = builder.fcmp_ordered("<", a, c)
                a_nan = builder.fcmp_unordered("uno", a, a)
                res = builder.select(builder.or_(lt, a_nan), a, c)
            else:
                raise RuntimeError(f"unsupported binary op {bop}")

        elif node.op == "cmp":
            a = eval_node(builder, node.args[0], idx_val, vec, memo)
            c = eval_node(builder, node.args[1], idx_val, vec, memo)
            pred = _CMP_LLVM[node.val]
            if pred == "une":
                res = builder.fcmp_unordered("!=", a, c)
            else:
                res = builder.fcmp_ordered(node.val, a, c)

        elif node.op == "where":
            cond = eval_node(builder, node.args[0], idx_val, vec, memo)
            a = eval_node(builder, node.args[1], idx_val, vec, memo)
            c = eval_node(builder, node.args[2], idx_val, vec, memo)
            res = builder.select(cond, a, c)

        else:
            raise RuntimeError(f"unsupported node {node.op}")

        memo[nid] = res
        return res

    # Determine reduction mode & unwrap masked node if present.
    red_kind = None
    val_node = None
    mask_node = None
    is_exact_compact = ret_kind in (NP_RET_EXACT_SUM, NP_RET_EXACT_MEAN)
    if ret_kind == NP_RET_ARRAY:
        val_node = term
    elif term.op == "dot":
        red_kind = "sum"
        val_node = _Node("f64", "binary", args=(term.args[0], term.args[1]), val="mul", is_arr=True)
    else:
        red_kind = "compact" if is_exact_compact else term.val
        recv = term.args[0]
        if recv.op == "masked":
            val_node, mask_node = recv.args
        else:
            val_node = recv

    bail_bb = kfn.append_basic_block("bail")
    b_bail = ir.IRBuilder(bail_bb)
    b_bail.ret(c_neg1)

    iW = ir.IntType(W)
    c0_iW = ir.Constant(iW, 0)
    c_all_iW = ir.Constant(iW, (1 << W) - 1)
    v_neginf = ir.Constant(vWfp, [float("-inf")] * W)
    v_posinf = ir.Constant(vWfp, [float("inf")] * W)

    # Accumulator allocas for reductions (promoted to registers by mem2reg/O3!)
    if red_kind == "compact":
        out_k_ptr = b.alloca(i64, name="out_k")
        b.store(c0_i64, out_k_ptr)
    elif red_kind in ("sum", "mean"):
        acc_v_ptr = b.alloca(vWfp, name="acc_v")
        acc_s_ptr = b.alloca(fp, name="acc_s")
        b.store(v0_fp, acc_v_ptr)
        b.store(c0_fp, acc_s_ptr)
        cnt_ptr = b.alloca(i64, name="cnt")
        b.store(c0_i64, cnt_ptr)
    elif red_kind in ("max", "min"):
        best_v_ptr = b.alloca(vWfp, name="best_v")
        best_s_ptr = b.alloca(fp, name="best_s")
        has_v_ptr = b.alloca(vWi1, name="has_v")
        has_s_ptr = b.alloca(i64, name="has_s")
        b.store(v_neginf if red_kind == "max" else v_posinf, best_v_ptr)
        b.store(c0_fp, best_s_ptr)
        b.store(v0_i1, has_v_ptr)
        b.store(c0_i64, has_s_ptr)
    elif red_kind in ("any", "all"):
        # Only short-circuit early when neither value nor mask can trigger an FP trap later in the array!
        # Otherwise eager NumPy evaluates the entire array first (e.g. `((a / b) > 0).any()` with b[-1]==0).
        can_short_circuit = not (_has_trapping_op(val_node) or _has_trapping_op(mask_node))
        if can_short_circuit:
            hit_bb = kfn.append_basic_block("bool_hit")
            hit_ok_bb = kfn.append_basic_block("bool_hit_ok")
            b_hit = ir.IRBuilder(hit_bb)
            hv_err = b_hit.icmp_unsigned("!=", b_hit.bitcast(b_hit.load(fp_err_v_ptr), iW), c0_iW)
            hs_err = b_hit.load(fp_err_s_ptr)
            b_hit.cbranch(b_hit.or_(hv_err, hs_err), bail_bb, hit_ok_bb)
            b_hit.position_at_end(hit_ok_bb)
            b_hit.store(c1_f64 if red_kind == "any" else c0_f64, ret_val_arg)
            b_hit.ret(c0_i64)
        else:
            bool_hit_ptr = b.alloca(i1, name="bool_hit_flag")
            b.store(c0_i1, bool_hit_ptr)

    # Chunked outer loop: i0 = 0; while i0 < n: poll breaker; chunk_end = min(i0 + 4096, n); ...
    i0_ptr = b.alloca(i64, name="i0")
    b.store(c0_i64, i0_ptr)

    outer_cond = kfn.append_basic_block("outer_cond")
    outer_body = kfn.append_basic_block("outer_body")
    outer_done = kfn.append_basic_block("outer_done")
    b.branch(outer_cond)

    b.position_at_end(outer_cond)
    i0_val = b.load(i0_ptr)
    has_more = b.icmp_signed("<", i0_val, n_arg)
    b.cbranch(has_more, outer_body, outer_done)

    b.position_at_end(outer_body)
    # Poll eval_breaker once per 4096 elements (bits 1..5: SIGNALS/CALLS/ASYNC/GC/STOP_WORLD)
    brk_v = b.load_atomic(breaker_arg, ordering="monotonic", align=8)
    brk_hit = b.icmp_unsigned("!=", b.and_(brk_v, ir.Constant(i64, 0x3E)), c0_i64)
    chunk_go = kfn.append_basic_block("chunk_go")
    b.cbranch(brk_hit, bail_bb, chunk_go)

    b.position_at_end(chunk_go)
    i0_plus = b.add(i0_val, c_chunk)
    c_lt = b.icmp_signed("<", i0_plus, n_arg)
    chunk_end = b.select(c_lt, i0_plus, n_arg)

    # Vector loop: i = i0; while i + W <= chunk_end: ... (4-wide f64 or 8-wide f32 AVX2!)
    vec_limit = b.sub(chunk_end, cWm1_i64)
    idx_ptr = b.alloca(i64, name="idx")
    b.store(i0_val, idx_ptr)

    if red_kind in ("sum", "mean"):
        chk_acc_ptr = b.alloca(vWfp, name="chk_acc")
        b.store(v0_fp, chk_acc_ptr)
        chk_cnt_ptr = b.alloca(vWi64, name="chk_cnt")
        b.store(v0_i64, chk_cnt_ptr)

    v_cond = kfn.append_basic_block("v_cond")
    v_body = kfn.append_basic_block("v_body")
    v_done = kfn.append_basic_block("v_done")
    b.branch(v_cond)

    b.position_at_end(v_cond)
    iv = b.load(idx_ptr)
    b.cbranch(b.icmp_signed("<", iv, vec_limit), v_body, v_done)

    b.position_at_end(v_body)
    memo_v = {}
    val_v = eval_node(b, val_node, iv, True, memo_v)
    if ret_kind == NP_RET_ARRAY:
        op_ptr = b.bitcast(b.gep(out_ptr_arg, [iv], inbounds=True), p_vWfp)
        b.store(val_v, op_ptr, align=align_bytes)
    elif red_kind == "compact":
        if mask_node is None:
            op_ptr = b.bitcast(b.gep(out_ptr_arg, [iv], inbounds=True), p_vWfp)
            b.store(val_v, op_ptr, align=align_bytes)
        else:
            # Fast-path skip/full-store + branchless W-lane masked compaction into (n+8) buffer!
            m_v = eval_node(b, mask_node, iv, True, memo_v)
            mbits = b.bitcast(m_v, iW)
            cmp_skip = b.icmp_unsigned("==", mbits, c0_iW)
            c_nonzero = kfn.append_basic_block("cmp_nz")
            c_done = kfn.append_basic_block("cmp_done")
            b.cbranch(cmp_skip, c_done, c_nonzero)

            b.position_at_end(c_nonzero)
            cmp_all = b.icmp_unsigned("==", mbits, c_all_iW)
            c_full = kfn.append_basic_block("cmp_full")
            c_part = kfn.append_basic_block("cmp_part")
            b.cbranch(cmp_all, c_full, c_part)

            b.position_at_end(c_full)
            k0 = b.load(out_k_ptr)
            b.store(val_v, b.bitcast(b.gep(out_ptr_arg, [k0], inbounds=True), p_vWfp), align=align_bytes)
            b.store(b.add(k0, cW_i64), out_k_ptr)
            b.branch(c_done)

            b.position_at_end(c_part)
            kp = b.load(out_k_ptr)
            for lane in range(W):
                c_l = ir.Constant(i32, lane)
                lv = b.extract_element(val_v, c_l)
                lm = b.extract_element(m_v, c_l)
                b.store(lv, b.gep(out_ptr_arg, [kp], inbounds=True), align=align_bytes)
                kp = b.add(kp, b.zext(lm, i64))
            b.store(kp, out_k_ptr)
            b.branch(c_done)

            b.position_at_end(c_done)
    elif red_kind in ("sum", "mean"):
        if mask_node is not None:
            m_v = eval_node(b, mask_node, iv, True, memo_v)
            add_v = b.select(m_v, val_v, v0_fp)
            b.store(b.fadd(b.load(chk_acc_ptr), add_v), chk_acc_ptr)
            if red_kind == "mean":
                inc_v = b.select(m_v, v1_i64, v0_i64)
                b.store(b.add(b.load(chk_cnt_ptr), inc_v), chk_cnt_ptr)
        else:
            b.store(b.fadd(b.load(chk_acc_ptr), val_v), chk_acc_ptr)
    elif red_kind in ("max", "min"):
        nan_v = b.fcmp_unordered("uno", val_v, val_v)
        if mask_node is not None:
            m_v = eval_node(b, mask_node, iv, True, memo_v)
            nan_v = b.and_(nan_v, m_v)
        else:
            m_v = v1_i1
        any_nan = b.icmp_unsigned("!=", b.bitcast(nan_v, iW), c0_iW)
        mm_v_ok = kfn.append_basic_block("mm_v_ok")
        b.cbranch(any_nan, bail_bb, mm_v_ok)
        b.position_at_end(mm_v_ok)
        cur_bv = b.load(best_v_ptr)
        cur_hv = b.load(has_v_ptr)
        better_v = b.fcmp_ordered(">" if red_kind == "max" else "<", val_v, cur_bv)
        first_v = b.xor(cur_hv, v1_i1)
        take_v = b.and_(m_v, b.or_(first_v, better_v))
        b.store(b.select(take_v, val_v, cur_bv), best_v_ptr)
        b.store(b.or_(cur_hv, m_v), has_v_ptr)
    elif red_kind in ("any", "all"):
        if val_node.kind == "bool":
            tv = val_v
        else:
            tv = b.fcmp_unordered("!=", val_v, v0_fp)
        if mask_node is not None:
            m_v = eval_node(b, mask_node, iv, True, memo_v)
            if red_kind == "any":
                # any active lane is truthy
                trig = b.icmp_unsigned("!=", b.bitcast(b.and_(m_v, tv), iW), c0_iW)
            else:
                # any active lane is falsy
                not_tv = b.xor(tv, v1_i1)
                trig = b.icmp_unsigned("!=", b.bitcast(b.and_(m_v, not_tv), iW), c0_iW)
        else:
            bits = b.bitcast(tv, iW)
            trig = b.icmp_unsigned("!=", bits, c0_iW) if red_kind == "any" else b.icmp_unsigned("!=", bits, c_all_iW)
        if can_short_circuit:
            v_cont = kfn.append_basic_block("v_bool_cont")
            b.cbranch(trig, hit_bb, v_cont)
            b.position_at_end(v_cont)
        else:
            b.store(b.or_(b.load(bool_hit_ptr), trig), bool_hit_ptr)
    b.store(b.add(iv, cW_i64), idx_ptr)
    b.branch(v_cond)

    b.position_at_end(v_done)
    if red_kind in ("sum", "mean"):
        # Pairwise fold chunk vector accumulator into outer accumulator (O(log N) error!)
        b.store(b.fadd(b.load(acc_v_ptr), b.load(chk_acc_ptr)), acc_v_ptr)
        if red_kind == "mean" and mask_node is not None:
            cv = b.load(chk_cnt_ptr)
            csum = b.extract_element(cv, ir.Constant(i32, 0))
            for lane in range(1, W):
                csum = b.add(csum, b.extract_element(cv, ir.Constant(i32, lane)))
            b.store(b.add(b.load(cnt_ptr), csum), cnt_ptr)

    # Scalar tail for remaining 0..(W-1) elements of chunk
    s_cond = kfn.append_basic_block("s_cond")
    s_body = kfn.append_basic_block("s_body")
    s_next = kfn.append_basic_block("s_next")
    s_done = kfn.append_basic_block("s_done")
    b.branch(s_cond)

    b.position_at_end(s_cond)
    is_v = b.load(idx_ptr)
    b.cbranch(b.icmp_signed("<", is_v, chunk_end), s_body, s_done)

    b.position_at_end(s_body)
    memo_s = {}
    if ret_kind == NP_RET_ARRAY:
        val_s = eval_node(b, val_node, is_v, False, memo_s)
        b.store(val_s, b.gep(out_ptr_arg, [is_v], inbounds=True), align=align_bytes)
        b.branch(s_next)
    elif red_kind == "compact":
        val_s = eval_node(b, val_node, is_v, False, memo_s)
        if mask_node is None:
            b.store(val_s, b.gep(out_ptr_arg, [is_v], inbounds=True), align=align_bytes)
        else:
            m_s = eval_node(b, mask_node, is_v, False, memo_s)
            kp = b.load(out_k_ptr)
            b.store(val_s, b.gep(out_ptr_arg, [kp], inbounds=True), align=align_bytes)
            b.store(b.add(kp, b.zext(m_s, i64)), out_k_ptr)
        b.branch(s_next)
    elif red_kind in ("sum", "mean"):
        val_s = eval_node(b, val_node, is_v, False, memo_s)
        if mask_node is not None:
            m_s = eval_node(b, mask_node, is_v, False, memo_s)
            add_s = b.select(m_s, val_s, c0_fp)
            b.store(b.fadd(b.load(acc_s_ptr), add_s), acc_s_ptr)
            if red_kind == "mean":
                b.store(b.add(b.load(cnt_ptr), b.select(m_s, c1_i64, c0_i64)), cnt_ptr)
        else:
            b.store(b.fadd(b.load(acc_s_ptr), val_s), acc_s_ptr)
        b.branch(s_next)
    else:
        # Always evaluate val_s BEFORE masking so FP traps on masked-out tail elements match eager NumPy!
        val_s = eval_node(b, val_node, is_v, False, memo_s)
        if mask_node is not None:
            m_s = eval_node(b, mask_node, is_v, False, memo_s)
            active_bb = kfn.append_basic_block("m_active")
            b.cbranch(m_s, active_bb, s_next)
            b.position_at_end(active_bb)
        if red_kind in ("max", "min"):
            is_nan = b.fcmp_unordered("uno", val_s, val_s)
            not_nan_bb = kfn.append_basic_block("not_nan")
            b.cbranch(is_nan, bail_bb, not_nan_bb)
            b.position_at_end(not_nan_bb)
            has_v = b.load(has_s_ptr)
            first = b.icmp_unsigned("==", has_v, c0_i64)
            cur_best = b.load(best_s_ptr)
            better = b.fcmp_ordered(">" if red_kind == "max" else "<", val_s, cur_best)
            take = b.or_(first, better)
            b.store(b.select(take, val_s, cur_best), best_s_ptr)
            b.store(c1_i64, has_s_ptr)
            b.branch(s_next)
        elif red_kind in ("any", "all"):
            truthy = val_s if val_node.kind == "bool" else b.fcmp_unordered("!=", val_s, c0_fp)
            trig_s = truthy if red_kind == "any" else b.xor(truthy, c1_i1)
            if can_short_circuit:
                b.cbranch(trig_s, hit_bb, s_next)
            else:
                b.store(b.or_(b.load(bool_hit_ptr), trig_s), bool_hit_ptr)
                b.branch(s_next)

    b.position_at_end(s_next)
    b.store(b.add(is_v, c1_i64), idx_ptr)
    b.branch(s_cond)

    b.position_at_end(s_done)
    # Check accumulated FP domain/overflow/div-by-zero traps once per 4096-element chunk.
    chk_fp_v = b.icmp_unsigned("!=", b.bitcast(b.load(fp_err_v_ptr), iW), c0_iW)
    chk_fp_s = b.load(fp_err_s_ptr)
    chunk_ok = kfn.append_basic_block("chunk_ok")
    b.cbranch(b.or_(chk_fp_v, chk_fp_s), bail_bb, chunk_ok)
    b.position_at_end(chunk_ok)

    b.store(chunk_end, i0_ptr)
    b.branch(outer_cond)

    # Finalize return value in outer_done
    b.position_at_end(outer_done)
    if ret_kind == NP_RET_ARRAY:
        b.ret(c0_i64)
    elif red_kind == "compact":
        final_k = b.load(out_k_ptr) if mask_node is not None else n_arg
        b.store(b.sitofp(final_k, f64), ret_val_arg)
        b.ret(c0_i64)
    elif red_kind in ("sum", "mean"):
        av = b.load(acc_v_ptr)
        lanes = [b.extract_element(av, ir.Constant(i32, lane)) for lane in range(W)]
        while len(lanes) > 1:
            lanes = [b.fadd(lanes[j], lanes[j + 1]) for j in range(0, len(lanes), 2)]
        total = b.fadd(lanes[0], b.load(acc_s_ptr))
        if red_kind == "mean":
            cnt = b.load(cnt_ptr) if mask_node is not None else n_arg
            zero_cnt = b.icmp_signed("<=", cnt, c0_i64)
            mean_ok = kfn.append_basic_block("mean_ok")
            b.cbranch(zero_cnt, bail_bb, mean_ok)
            b.position_at_end(mean_ok)
            total = b.fdiv(total, b.sitofp(cnt, fp))
        # Decline non-finite reduction totals (overflow/NaN) so NumPy errstate/warnings match exactly.
        tot_exp = b.and_(b.bitcast(total, ibits), c_inf_bits)
        tot_bad = b.icmp_unsigned("==", tot_exp, c_inf_bits)
        tot_ok = kfn.append_basic_block("tot_ok")
        b.cbranch(tot_bad, bail_bb, tot_ok)
        b.position_at_end(tot_ok)
        b.store(b.fpext(total, f64) if is_f32 else total, ret_val_arg)
        b.ret(c0_i64)
    elif red_kind in ("max", "min"):
        # Merge W vector lanes + scalar tail respecting per-lane has_item mask
        bv = b.load(best_v_ptr)
        hv = b.load(has_v_ptr)
        cur_best = b.load(best_s_ptr)
        cur_has = b.icmp_unsigned("!=", b.load(has_s_ptr), c0_i64)
        for lane in range(W):
            c_l = ir.Constant(i32, lane)
            lh = b.extract_element(hv, c_l)
            lv = b.extract_element(bv, c_l)
            better = b.fcmp_ordered(">" if red_kind == "max" else "<", lv, cur_best)
            first = b.xor(cur_has, c1_i1)
            take = b.and_(lh, b.or_(first, better))
            cur_best = b.select(take, lv, cur_best)
            cur_has = b.or_(cur_has, lh)
        mm_ok = kfn.append_basic_block("mm_ok")
        b.cbranch(cur_has, mm_ok, bail_bb)
        b.position_at_end(mm_ok)
        # If final min/max is +/-0.0, bail to NumPy so exact signed-zero lane tie-breaking matches bit-for-bit!
        mm_nz = kfn.append_basic_block("mm_nz")
        b.cbranch(b.fcmp_ordered("==", cur_best, c0_fp), bail_bb, mm_nz)
        b.position_at_end(mm_nz)
        b.store(b.fpext(cur_best, f64) if is_f32 else cur_best, ret_val_arg)
        b.ret(c0_i64)
    elif red_kind in ("any", "all"):
        if can_short_circuit:
            b.store(c0_f64 if red_kind == "any" else c1_f64, ret_val_arg)
        else:
            hit_any = b.load(bool_hit_ptr)
            out_b = b.select(hit_any, c1_f64, c0_f64) if red_kind == "any" else b.select(hit_any, c0_f64, c1_f64)
            b.store(out_b, ret_val_arg)
        b.ret(c0_i64)

    ir_str = str(mod)
    llvm_mod = binding.parse_assembly(ir_str)
    llvm_mod.verify()
    try:
        pmb = binding.create_pass_manager_builder()
        pmb.opt_level = 3
        pmb.loop_vectorize = True
        pmb.slp_vectorize = True
        pm = binding.create_module_pass_manager()
        pmb.populate(pm)
        pm.run(llvm_mod)
    except AttributeError:
        # Newer llvmlite new-PM API
        pto = binding.create_pipeline_tuning_options(speed_level=3)
        pto.loop_vectorization = True
        pto.slp_vectorization = True
        pb = binding.create_pass_builder(tm, pto)
        mpm = pb.getModulePassManager()
        mpm.run(llvm_mod, pb)

    ee = binding.create_mcjit_compiler(llvm_mod, tm)
    ee.finalize_object()
    addr = ee.get_function_address("fused_np_kernel")
    if not addr:
        return None

    obs_buf = bytearray(8)
    par_ok = (ret_kind == NP_RET_ARRAY) or (is_exact_compact and mask_node is None)
    full_ret_kind = ret_kind | (NP_FLAG_F32 if is_f32 else 0) | (NP_FLAG_PAR_OK if par_ok else 0)
    scalar_ctor = np.bool_ if ret_kind == NP_RET_BOOL else (np.float32 if is_f32 else np.float64)
    spec = (
        dag["arr_slots"],
        dag["scalar_slots"],
        full_ret_kind,
        addr,
        ee,
        dag["gguards"],
        dag["ret_pc"],
        np.ndarray,
        np.empty,
        scalar_ctor,
        obs_buf,
    )
    return spec, obs_buf
