"""Trusted Admission Gate for RecomPyler Tier 3 Verified Superoptimizer.

Inspired by Lemma's generate-and-verify architecture, this module is the
non-negotiable verification gate between untrusted candidate C/SIMD kernels
(proposed by an LLM or search loop) and the persistent Tier 3 native cache.

A candidate is admitted ONLY if it passes all four stages:
1. Native compilation into a shared library (MSVC ``cl.exe`` or ``clang``).
2. Formal SMT equivalence proof (Z3 ``BitVec(64)`` with signed-overflow UB
   checking) whenever the kernel falls inside the decidable scalar fragment.
3. Deterministic boundary-case + seeded randomized differential testing against
   the reference CPython function (catching off-by-one errors, SIMD tail bugs,
   signed overflow, NaN/Inf/-0.0 mismatches, and crashes).
4. Latency benchmarking against the baseline, rejecting kernels that do not
   achieve at least ``min_speedup``.
"""
from __future__ import annotations

import array
import ast
import ctypes
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
import hashlib
import itertools
import math
import os
from pathlib import Path
import platform
import random
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import textwrap
import time
from typing import Any, Callable

from .spec import DomainConstraint, KernelSpec, ParamSpec

try:
    import z3 as _z3
    Z3_AVAILABLE = True
    Z3_VERSION = _z3.get_version_string()
except Exception:
    _z3 = None
    Z3_AVAILABLE = False
    Z3_VERSION = None


# Explicit verification boundary documentation (modeled after Lemma's
# verification-boundaries.md). Included in verification certificates so every
# cached kernel records exactly what was formally proved vs differentially tested.
VERIFICATION_BOUNDARY: dict[str, Any] = {
    'smt_proved_fragment': (
        'Pure straight-line scalar i64/bool kernels using +, -, *, &, |, ^, ~, '
        '<<, >>, comparisons, ternary/if-return branches, and local variables. '
        'Verified over all 64-bit signed inputs satisfying DomainConstraint via '
        'Z3 BitVec(64), including signed-overflow UB checks on C int64_t arithmetic.'
    ),
    'differential_tested_fragment': (
        'Loops, SIMD intrinsics (SSE2/AVX2), IEEE-754 f64 arithmetic, and '
        'contiguous read-only buffers (bytes, ascii, i64_array, f64_array). '
        'Verified via deterministic boundary vectors (0, +/-1, int64 extremes, '
        'NaN/Inf/-0.0, empty/single/odd/16/32/64-byte SIMD-unaligned lengths) '
        'plus seeded randomized differential testing against CPython.'
    ),
    'out_of_scope': (
        'Arbitrary heap mutation, CPython C-API object manipulation, I/O or '
        'non-deterministic side effects, and inputs outside DomainConstraint.'
    ),
}


class VerificationStatus(str, Enum):
    PASSED = 'passed'
    COMPILE_ERROR = 'compile_error'
    LOAD_ERROR = 'load_error'
    FAILED_SMT = 'failed_smt'
    FAILED_DIFFERENTIAL = 'failed_differential'
    FAILED_SPEEDUP = 'failed_speedup'


class ProofStatus(str, Enum):
    PROVED = 'proved'
    COUNTEREXAMPLE = 'counterexample'
    OUT_OF_FRAGMENT = 'out_of_fragment'
    TIMEOUT = 'timeout'
    UNAVAILABLE = 'unavailable'


@dataclass(frozen=True)
class CompilerInfo:
    kind: str  # 'msvc' | 'clang'
    executable: str
    linker: str | None
    version: str
    flags: tuple[str, ...]
    env: dict[str, str] | None = field(default=None, repr=False, compare=False)

    @property
    def cache_id(self) -> str:
        return f'{self.kind}:{self.version}:{" ".join(self.flags)}'


@dataclass(frozen=True)
class SMTProofResult:
    status: ProofStatus
    solver_version: str | None = None
    counterexample: dict[str, Any] | None = None
    reason: str = ''
    elapsed_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            'status': self.status.value,
            'solver_version': self.solver_version,
            'counterexample': self.counterexample,
            'reason': self.reason,
            'elapsed_ms': round(self.elapsed_ms, 3),
        }


@dataclass(frozen=True)
class DifferentialFailure:
    case_kind: str  # 'boundary' | 'random'
    inputs: tuple[Any, ...]
    expected: Any
    actual: Any
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            'case_kind': self.case_kind,
            'inputs': [_safe_repr(x) for x in self.inputs],
            'expected': _safe_repr(self.expected),
            'actual': _safe_repr(self.actual),
            'reason': self.reason,
        }


@dataclass(frozen=True)
class BenchmarkResult:
    ref_median_ns: float
    cand_median_ns: float
    speedup: float
    rounds: int
    calls_per_round: int

    def to_dict(self) -> dict[str, Any]:
        return {
            'ref_median_ns': round(self.ref_median_ns, 2),
            'cand_median_ns': round(self.cand_median_ns, 2),
            'speedup': round(self.speedup, 3),
            'rounds': self.rounds,
            'calls_per_round': self.calls_per_round,
        }


@dataclass
class VerificationResult:
    status: VerificationStatus
    passed: bool
    smt: SMTProofResult
    diff_cases_run: int = 0
    diff_seed: int = 0
    diff_failure: DifferentialFailure | None = None
    benchmark: BenchmarkResult | None = None
    compiler_id: str = ''
    compile_ms: float = 0.0
    diagnostics: str = ''
    dll_path: Path | None = None
    c_source: str = ''
    kernel: CompiledKernel | None = field(default=None, repr=False)

    def feedback_summary(self) -> str:
        """Concise, structured feedback string for an LLM or search proposer."""
        if self.passed:
            sp = f'{self.benchmark.speedup:.2f}x' if self.benchmark else 'n/a'
            return (
                f'PASSED: smt={self.smt.status.value}, '
                f'diff_cases={self.diff_cases_run}, speedup={sp}'
            )
        if self.status is VerificationStatus.COMPILE_ERROR:
            return f'COMPILE_ERROR:\n{self.diagnostics}'
        if self.status is VerificationStatus.LOAD_ERROR:
            return f'LOAD_ERROR: {self.diagnostics}'
        if self.status is VerificationStatus.FAILED_SMT:
            return (
                f'FAILED_SMT ({self.smt.reason}): '
                f'counterexample={self.smt.counterexample}'
            )
        if self.status is VerificationStatus.FAILED_DIFFERENTIAL and self.diff_failure:
            f = self.diff_failure
            return (
                f'FAILED_DIFFERENTIAL ({f.case_kind}): {f.reason}; '
                f'inputs={tuple(_safe_repr(x) for x in f.inputs)}, '
                f'expected={_safe_repr(f.expected)}, actual={_safe_repr(f.actual)}'
            )
        if self.status is VerificationStatus.FAILED_SPEEDUP and self.benchmark:
            return (
                f'FAILED_SPEEDUP: candidate speedup {self.benchmark.speedup:.3f}x '
                f'(cand={self.benchmark.cand_median_ns:.1f}ns vs '
                f'ref={self.benchmark.ref_median_ns:.1f}ns) below threshold. '
                f'{self.diagnostics}'
            )
        return f'{self.status.value}: {self.diagnostics}'


def _safe_repr(val: Any, max_len: int = 80) -> str:
    r = repr(val)
    if len(r) > max_len:
        return r[: max_len - 3] + '...'
    return r


# ---------------------------------------------------------------------------
# Compiler discovery and native DLL compilation
# ---------------------------------------------------------------------------

def _shared_lib_suffix() -> str:
    if sys.platform == 'win32':
        return '.dll'
    if sys.platform == 'darwin':
        return '.dylib'
    return '.so'


@lru_cache(maxsize=4)
def discover_compiler(preferred: str | None = None) -> CompilerInfo:
    """Discover a working local C compiler (MSVC ``cl.exe`` or ``clang``)."""
    order = ['msvc', 'clang'] if preferred is None else [preferred]
    if sys.platform != 'win32' and preferred is None:
        order = ['clang', 'gcc']

    errors: list[str] = []
    for kind in order:
        if kind == 'msvc' and sys.platform == 'win32':
            try:
                from setuptools._distutils.ccompiler import new_compiler
                from setuptools._distutils._msvccompiler import _get_vc_env
                comp = new_compiler(compiler='msvc')
                comp.initialize()
                cc = comp.cc
                linker = comp.linker
                vc_env = _get_vc_env('x64')
                env = dict(os.environ)
                for key in ('include', 'lib', 'libpath', 'path'):
                    if key in vc_env:
                        env[key.upper()] = vc_env[key]
                proc = subprocess.run(
                    [cc],
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=10,
                )
                banner = (proc.stderr or proc.stdout).splitlines()
                version = banner[0].strip() if banner else 'msvc'
                flags = ('/O2', '/arch:AVX2', '/nologo', '/W3')
                return CompilerInfo(
                    kind='msvc',
                    executable=cc,
                    linker=linker,
                    version=version,
                    flags=flags,
                    env=env,
                )
            except Exception as exc:
                errors.append(f'msvc: {exc}')

        if kind in ('clang', 'gcc'):
            exe = shutil.which(kind)
            if exe:
                try:
                    proc = subprocess.run(
                        [exe, '--version'],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    version = (proc.stdout or proc.stderr).splitlines()[0].strip()
                    flags = ('-O3', '-march=native', '-shared')
                    if sys.platform != 'win32':
                        flags = ('-O3', '-march=native', '-shared', '-fPIC')
                    return CompilerInfo(
                        kind=kind,
                        executable=exe,
                        linker=None,
                        version=version,
                        flags=flags,
                        env=None,
                    )
                except Exception as exc:
                    errors.append(f'{kind}: {exc}')
            else:
                errors.append(f'{kind}: not found in PATH')

    raise RuntimeError(f'No working C compiler found ({"; ".join(errors)})')


def _prepare_c_source(c_source: str) -> str:
    """Ensure standard fixed-width integer/bool/math headers are available."""
    preamble_lines: list[str] = []
    for hdr in ('<stdint.h>', '<stdbool.h>', '<stddef.h>', '<math.h>'):
        if hdr not in c_source:
            preamble_lines.append(f'#include {hdr}')
    if not preamble_lines:
        return c_source
    return '\n'.join(preamble_lines) + '\n\n' + c_source


class CompiledKernel:
    """Thin, fast ctypes wrapper around a compiled Tier 3 shared library."""

    def __init__(
        self,
        spec: KernelSpec,
        dll_path: Path,
        *,
        owns_tempdir: Path | None = None,
    ) -> None:
        self.spec = spec
        self.dll_path = Path(dll_path)
        self._owns_tempdir = owns_tempdir
        self._closed = False
        self._dll = ctypes.CDLL(str(self.dll_path))
        self._fn = getattr(self._dll, spec.entry_symbol)
        self._configure_ctypes()

    def _configure_ctypes(self) -> None:
        argtypes: list[Any] = []
        for p in self.spec.params:
            if p.kind == 'i64':
                argtypes.append(ctypes.c_int64)
            elif p.kind == 'f64':
                argtypes.append(ctypes.c_double)
            elif p.kind == 'bool':
                argtypes.append(ctypes.c_bool)
            elif p.kind in ('bytes', 'ascii'):
                argtypes.append(ctypes.c_void_p)
                argtypes.append(ctypes.c_int64)
            elif p.kind == 'i64_array':
                argtypes.append(ctypes.POINTER(ctypes.c_int64))
                argtypes.append(ctypes.c_int64)
            elif p.kind == 'f64_array':
                argtypes.append(ctypes.POINTER(ctypes.c_double))
                argtypes.append(ctypes.c_int64)
            else:
                raise ValueError(f'Unsupported parameter kind: {p.kind}')

        self._fn.argtypes = argtypes
        if self.spec.return_type == 'i64':
            self._fn.restype = ctypes.c_int64
        elif self.spec.return_type == 'f64':
            self._fn.restype = ctypes.c_double
        elif self.spec.return_type == 'bool':
            self._fn.restype = ctypes.c_bool
        else:
            raise ValueError(f'Unsupported return type: {self.spec.return_type}')

        # Fast path for all-scalar kernels (zero per-call marshaling overhead)
        self._all_scalar = not any(p.is_buffer for p in self.spec.params)

    def _marshal_args(self, args: tuple[Any, ...]) -> tuple[list[Any], list[Any]]:
        c_args: list[Any] = []
        keepalive: list[Any] = []
        for p, val in zip(self.spec.params, args):
            if p.kind == 'i64':
                c_args.append(int(val))
            elif p.kind == 'f64':
                c_args.append(float(val))
            elif p.kind == 'bool':
                c_args.append(bool(val))
            elif p.kind == 'bytes':
                if isinstance(val, (bytes, bytearray)):
                    buf = val if isinstance(val, bytes) else bytes(val)
                    keepalive.append(buf)
                    ptr = ctypes.cast(ctypes.c_char_p(buf), ctypes.c_void_p) if buf else ctypes.c_void_p(0)
                    c_args.append(ptr)
                    c_args.append(len(buf))
                else:
                    raise TypeError(f'Expected bytes for {p.name}, got {type(val).__name__}')
            elif p.kind == 'ascii':
                if isinstance(val, str):
                    buf = val.encode('ascii')
                elif isinstance(val, (bytes, bytearray)):
                    buf = bytes(val)
                else:
                    raise TypeError(f'Expected str/bytes for {p.name}, got {type(val).__name__}')
                keepalive.append(buf)
                ptr = ctypes.cast(ctypes.c_char_p(buf), ctypes.c_void_p) if buf else ctypes.c_void_p(0)
                c_args.append(ptr)
                c_args.append(len(buf))
            elif p.kind == 'i64_array':
                if isinstance(val, array.array) and val.typecode == 'q':
                    addr, length = val.buffer_info()
                    c_args.append(ctypes.cast(addr, ctypes.POINTER(ctypes.c_int64)) if length else None)
                    c_args.append(length)
                else:
                    arr = array.array('q', val)
                    keepalive.append(arr)
                    addr, length = arr.buffer_info()
                    c_args.append(ctypes.cast(addr, ctypes.POINTER(ctypes.c_int64)) if length else None)
                    c_args.append(length)
            elif p.kind == 'f64_array':
                if isinstance(val, array.array) and val.typecode == 'd':
                    addr, length = val.buffer_info()
                    c_args.append(ctypes.cast(addr, ctypes.POINTER(ctypes.c_double)) if length else None)
                    c_args.append(length)
                else:
                    arr = array.array('d', val)
                    keepalive.append(arr)
                    addr, length = arr.buffer_info()
                    c_args.append(ctypes.cast(addr, ctypes.POINTER(ctypes.c_double)) if length else None)
                    c_args.append(length)
        return c_args, keepalive

    def __call__(self, *args: Any) -> Any:
        if self._closed:
            raise RuntimeError('CompiledKernel has been closed')
        if self._all_scalar:
            res = self._fn(*args)
        else:
            c_args, _keepalive = self._marshal_args(args)
            res = self._fn(*c_args)
        if self.spec.return_type == 'bool':
            return bool(res)
        return res

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        handle = getattr(self._dll, '_handle', None)
        self._fn = None
        self._dll = None
        if handle is not None and sys.platform == 'win32':
            try:
                k32 = ctypes.WinDLL('kernel32', use_last_error=True)
                k32.FreeLibrary.argtypes = (ctypes.c_void_p,)
                k32.FreeLibrary.restype = ctypes.c_int
                k32.FreeLibrary(ctypes.c_void_p(handle))
            except Exception:
                pass
        if self._owns_tempdir is not None:
            shutil.rmtree(self._owns_tempdir, ignore_errors=True)
            self._owns_tempdir = None

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def compile_c_kernel(
    spec: KernelSpec,
    c_source: str,
    *,
    output_dir: Path | None = None,
    compiler: CompilerInfo | None = None,
) -> tuple[Path | None, float, str, CompilerInfo, Path | None]:
    """Compile ``c_source`` into a shared library exporting ``spec.entry_symbol``.

    Returns ``(dll_path, compile_ms, diagnostics, compiler_info, owned_tempdir)``.
    """
    comp = compiler or discover_compiler()
    owned_tempdir: Path | None = None
    if output_dir is None:
        owned_tempdir = Path(tempfile.mkdtemp(prefix='rc_t3_build_'))
        work_dir = owned_tempdir
    else:
        work_dir = Path(output_dir)
        work_dir.mkdir(parents=True, exist_ok=True)

    full_source = _prepare_c_source(c_source)
    c_path = work_dir / f'{spec.entry_symbol}.c'
    dll_path = work_dir / f'{spec.entry_symbol}{_shared_lib_suffix()}'
    c_path.write_text(full_source, encoding='utf-8')

    t0 = time.perf_counter()
    if comp.kind == 'msvc':
        obj_path = work_dir / f'{spec.entry_symbol}.obj'
        cmd = [
            comp.executable,
            *comp.flags,
            '/LD',
            str(c_path),
            f'/Fo:{obj_path}',
            f'/Fe:{dll_path}',
            '/link',
            f'/EXPORT:{spec.entry_symbol}',
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            env=comp.env,
            timeout=30,
        )
    else:
        cmd = [
            comp.executable,
            *comp.flags,
            str(c_path),
            '-o',
            str(dll_path),
        ]
        if sys.platform != 'win32':
            cmd.append('-lm')
        proc = subprocess.run(
            cmd,
            cwd=str(work_dir),
            capture_output=True,
            text=True,
            timeout=30,
        )
    compile_ms = (time.perf_counter() - t0) * 1000.0
    diagnostics = ((proc.stdout or '') + '\n' + (proc.stderr or '')).strip()

    if proc.returncode != 0 or not dll_path.is_file():
        if owned_tempdir is not None:
            shutil.rmtree(owned_tempdir, ignore_errors=True)
            owned_tempdir = None
        return None, compile_ms, diagnostics, comp, None

    return dll_path, compile_ms, diagnostics, comp, owned_tempdir


# ---------------------------------------------------------------------------
# Formal SMT Equivalence Prover (Z3 BitVec(64) + signed-overflow UB check)
# ---------------------------------------------------------------------------

class _OutOfFragment(Exception):
    """Raised when an expression/statement falls outside the decidable SMT fragment."""


def _bv64_checked_add(a: Any, b: Any) -> tuple[Any, Any]:
    wide = _z3.SignExt(64, a) + _z3.SignExt(64, b)
    res = _z3.Extract(63, 0, wide)
    return res, wide == _z3.SignExt(64, res)


def _bv64_checked_sub(a: Any, b: Any) -> tuple[Any, Any]:
    wide = _z3.SignExt(64, a) - _z3.SignExt(64, b)
    res = _z3.Extract(63, 0, wide)
    return res, wide == _z3.SignExt(64, res)


def _bv64_checked_mul(a: Any, b: Any) -> tuple[Any, Any]:
    wide = _z3.SignExt(64, a) * _z3.SignExt(64, b)
    res = _z3.Extract(63, 0, wide)
    return res, wide == _z3.SignExt(64, res)


def _bv64_checked_neg(a: Any) -> tuple[Any, Any]:
    wide = -_z3.SignExt(64, a)
    res = _z3.Extract(63, 0, wide)
    return res, wide == _z3.SignExt(64, res)


def _int64_in_range(expr: Any) -> Any:
    return _z3.And(expr >= -(1 << 63), expr <= (1 << 63) - 1)


def _uses_bitwise_ops(fn_source: str, c_body: str) -> bool:
    tree = ast.parse(textwrap.dedent(fn_source))
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(
            node.op, (ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift)
        ):
            return True
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Invert):
            return True
    # Single &, |, ^, ~, <<, >> (excluding && and ||)
    stripped = c_body.replace('&&', ' ').replace('||', ' ')
    return bool(re.search(r'(<<|>>|[&|^~])', stripped))


def _lift_python_ast_to_z3(
    fn_source: str,
    param_vars: dict[str, Any],
    *,
    use_int_theory: bool = False,
) -> tuple[Any, Any]:
    """Lift a pure straight-line Python scalar function to Z3 (expr, no_overflow)."""
    tree = ast.parse(textwrap.dedent(fn_source))
    func_defs = [n for n in tree.body if isinstance(n, ast.FunctionDef)]
    if len(func_defs) != 1:
        raise _OutOfFragment('expected single FunctionDef')
    fdef = func_defs[0]
    env: dict[str, tuple[Any, Any]] = {
        name: (var, _z3.BoolVal(True)) for name, var in param_vars.items()
    }

    def const_val(n: int) -> Any:
        return _z3.IntVal(n) if use_int_theory else _z3.BitVecVal(n, 64)

    def eval_expr(node: ast.AST) -> tuple[Any, Any]:
        if isinstance(node, ast.Name):
            if node.id in env:
                return env[node.id]
            raise _OutOfFragment(f'unknown identifier {node.id!r}')
        if isinstance(node, ast.Constant):
            if type(node.value) is bool:
                return const_val(1 if node.value else 0), _z3.BoolVal(True)
            if type(node.value) is int:
                if -(1 << 63) <= node.value < (1 << 63):
                    return const_val(node.value), _z3.BoolVal(True)
                raise _OutOfFragment('integer constant outside int64')
            raise _OutOfFragment(f'unsupported constant {type(node.value).__name__}')
        if isinstance(node, ast.UnaryOp):
            v, ok = eval_expr(node.operand)
            if isinstance(node.op, ast.UAdd):
                return v, ok
            if isinstance(node.op, ast.USub):
                if isinstance(node.operand, ast.Constant) and type(node.operand.value) is int:
                    val = -node.operand.value
                    if -(1 << 63) <= val < (1 << 63):
                        return const_val(val), _z3.BoolVal(True)
                if use_int_theory:
                    return -v, ok
                res, nok = _bv64_checked_neg(v)
                return res, _z3.And(ok, nok)
            if isinstance(node.op, ast.Invert):
                if use_int_theory:
                    raise _OutOfFragment('bitwise invert requires BitVec theory')
                return ~v, ok
            if isinstance(node.op, ast.Not):
                return _z3.If(v == 0, const_val(1), const_val(0)), ok
            raise _OutOfFragment(f'unsupported unary op {type(node.op).__name__}')
        if isinstance(node, ast.BinOp):
            l, lok = eval_expr(node.left)
            r, rok = eval_expr(node.right)
            if use_int_theory:
                if isinstance(node.op, ast.Add):
                    return l + r, _z3.And(lok, rok)
                if isinstance(node.op, ast.Sub):
                    return l - r, _z3.And(lok, rok)
                if isinstance(node.op, ast.Mult):
                    return l * r, _z3.And(lok, rok)
                if isinstance(node.op, ast.FloorDiv):
                    if isinstance(node.right, ast.Constant) and type(node.right.value) is int and node.right.value > 0:
                        return l / _z3.IntVal(node.right.value), _z3.And(lok, rok)
                    raise _OutOfFragment('non-constant floor division')
                raise _OutOfFragment(f'unsupported binary op {type(node.op).__name__}')
            if isinstance(node.op, ast.Add):
                res, ok = _bv64_checked_add(l, r)
                return res, _z3.And(lok, rok, ok)
            if isinstance(node.op, ast.Sub):
                res, ok = _bv64_checked_sub(l, r)
                return res, _z3.And(lok, rok, ok)
            if isinstance(node.op, ast.Mult):
                res, ok = _bv64_checked_mul(l, r)
                return res, _z3.And(lok, rok, ok)
            if isinstance(node.op, ast.BitAnd):
                return l & r, _z3.And(lok, rok)
            if isinstance(node.op, ast.BitOr):
                return l | r, _z3.And(lok, rok)
            if isinstance(node.op, ast.BitXor):
                return l ^ r, _z3.And(lok, rok)
            if isinstance(node.op, ast.LShift):
                in_range = _z3.And(r >= 0, r < 64)
                res = l << r
                no_ov = _z3.And(in_range, (res >> r) == l)
                return res, _z3.And(lok, rok, no_ov)
            if isinstance(node.op, ast.RShift):
                in_range = _z3.And(r >= 0, r < 64)
                return l >> r, _z3.And(lok, rok, in_range)
            if isinstance(node.op, ast.FloorDiv):
                if isinstance(node.right, ast.Constant) and type(node.right.value) is int and node.right.value > 0:
                    d = _z3.BitVecVal(node.right.value, 64)
                    q = l / d
                    rem = _z3.SRem(l, d)
                    adj = _z3.If(_z3.And(rem != 0, l < 0), _z3.BitVecVal(1, 64), _z3.BitVecVal(0, 64))
                    return q - adj, _z3.And(lok, rok)
                raise _OutOfFragment('non-constant floor division')
            raise _OutOfFragment(f'unsupported binary op {type(node.op).__name__}')
        if isinstance(node, ast.Compare):
            if len(node.ops) != 1 or len(node.comparators) != 1:
                raise _OutOfFragment('chained comparison')
            l, lok = eval_expr(node.left)
            r, rok = eval_expr(node.comparators[0])
            op = node.ops[0]
            if isinstance(op, ast.Eq):
                cond = l == r
            elif isinstance(op, ast.NotEq):
                cond = l != r
            elif isinstance(op, ast.Lt):
                cond = l < r
            elif isinstance(op, ast.LtE):
                cond = l <= r
            elif isinstance(op, ast.Gt):
                cond = l > r
            elif isinstance(op, ast.GtE):
                cond = l >= r
            else:
                raise _OutOfFragment(f'unsupported compare op {type(op).__name__}')
            return _z3.If(cond, const_val(1), const_val(0)), _z3.And(lok, rok)
        if isinstance(node, ast.IfExp):
            c, cok = eval_expr(node.test)
            t, tok = eval_expr(node.body)
            e, eok = eval_expr(node.orelse)
            cond = c != 0
            return _z3.If(cond, t, e), _z3.And(cok, _z3.If(cond, tok, eok))
        raise _OutOfFragment(f'unsupported Python AST node {type(node).__name__}')

    def eval_block(stmts: list[ast.stmt]) -> tuple[Any, Any] | None:
        for i, stmt in enumerate(stmts):
            if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant) and isinstance(stmt.value.value, str):
                continue  # docstring
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                env[stmt.targets[0].id] = eval_expr(stmt.value)
            elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name):
                cur = ast.Name(id=stmt.target.id, ctx=ast.Load())
                env[stmt.target.id] = eval_expr(ast.BinOp(left=cur, op=stmt.op, right=stmt.value))
            elif isinstance(stmt, ast.Return):
                if stmt.value is None:
                    raise _OutOfFragment('bare return')
                return eval_expr(stmt.value)
            elif isinstance(stmt, ast.If):
                c, cok = eval_expr(stmt.test)
                cond = c != 0
                saved = dict(env)
                t_ret = eval_block(stmt.body)
                env.clear()
                env.update(saved)
                e_body = stmt.orelse if stmt.orelse else stmts[i + 1 :]
                e_ret = eval_block(e_body)
                if t_ret is None or e_ret is None:
                    raise _OutOfFragment('if without return in both branches')
                return (
                    _z3.If(cond, t_ret[0], e_ret[0]),
                    _z3.And(cok, _z3.If(cond, t_ret[1], e_ret[1])),
                )
            else:
                raise _OutOfFragment(f'unsupported Python statement {type(stmt).__name__}')
        return None

    res = eval_block(fdef.body)
    if res is None:
        raise _OutOfFragment('no return statement')
    return res


def _strip_c_comments(src: str) -> str:
    src = re.sub(r'/\*.*?\*/', '', src, flags=re.S)
    src = re.sub(r'//[^\n]*', '', src)
    return src


def _extract_c_function_body(c_source: str, symbol: str) -> str:
    clean = _strip_c_comments(c_source)
    m = re.search(rf'\b{re.escape(symbol)}\s*\([^)]*\)\s*\{{', clean)
    if not m:
        raise _OutOfFragment(f'could not locate C function body for {symbol}')
    depth = 1
    idx = m.end()
    while idx < len(clean) and depth > 0:
        ch = clean[idx]
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
        idx += 1
    if depth != 0:
        raise _OutOfFragment('unbalanced braces in C function')
    return clean[m.end() : idx - 1].strip()


# Minimal recursive-descent parser for pure straight-line C scalar expressions
_C_TOKEN_RE = re.compile(
    r'\s*(?:(0[xX][0-9a-fA-F]+|[0-9]+)(?:[uUlL]*)|([A-Za-z_][A-Za-z0-9_]*)'
    r'|(<<|>>|<=|>=|==|!=|&&|\|\||[+\-*&|^~!?():<>]))'
)


class _CExprLifter:
    def __init__(
        self,
        expr_str: str,
        env: dict[str, tuple[Any, Any]],
        *,
        use_int_theory: bool = False,
    ) -> None:
        self.tokens: list[tuple[str, str]] = []
        self.use_int_theory = use_int_theory
        pos = 0
        s = expr_str.strip()
        while pos < len(s):
            m = _C_TOKEN_RE.match(s, pos)
            if not m:
                raise _OutOfFragment(f'unsupported C token near {s[pos:pos + 20]!r}')
            if m.group(1) is not None:
                self.tokens.append(('NUM', m.group(1)))
            elif m.group(2) is not None:
                self.tokens.append(('ID', m.group(2)))
            else:
                self.tokens.append(('OP', m.group(3)))
            pos = m.end()
        self.pos = 0
        self.env = env

    def _const(self, n: int) -> Any:
        return _z3.IntVal(n) if self.use_int_theory else _z3.BitVecVal(n, 64)

    def _peek(self) -> tuple[str, str] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _consume(self, expected: str | None = None) -> tuple[str, str]:
        tok = self._peek()
        if tok is None or (expected is not None and tok[1] != expected):
            raise _OutOfFragment(f'expected {expected!r}, got {tok!r}')
        self.pos += 1
        return tok

    def parse(self) -> tuple[Any, Any]:
        val = self._parse_ternary()
        if self._peek() is not None:
            raise _OutOfFragment(f'trailing C tokens: {self.tokens[self.pos:]}')
        return val

    def _parse_ternary(self) -> tuple[Any, Any]:
        c, cok = self._parse_or()
        if self._peek() == ('OP', '?'):
            self._consume('?')
            t, tok = self._parse_ternary()
            self._consume(':')
            e, eok = self._parse_ternary()
            cond = c != 0
            return _z3.If(cond, t, e), _z3.And(cok, _z3.If(cond, tok, eok))
        return c, cok

    def _parse_or(self) -> tuple[Any, Any]:
        l, lok = self._parse_and()
        while self._peek() == ('OP', '||'):
            self._consume('||')
            r, rok = self._parse_and()
            l = _z3.If(_z3.Or(l != 0, r != 0), self._const(1), self._const(0))
            lok = _z3.And(lok, rok)
        return l, lok

    def _parse_and(self) -> tuple[Any, Any]:
        l, lok = self._parse_bitor()
        while self._peek() == ('OP', '&&'):
            self._consume('&&')
            r, rok = self._parse_bitor()
            l = _z3.If(_z3.And(l != 0, r != 0), self._const(1), self._const(0))
            lok = _z3.And(lok, rok)
        return l, lok

    def _parse_bitor(self) -> tuple[Any, Any]:
        l, lok = self._parse_bitxor()
        while self._peek() == ('OP', '|'):
            self._consume('|')
            r, rok = self._parse_bitxor()
            l, lok = l | r, _z3.And(lok, rok)
        return l, lok

    def _parse_bitxor(self) -> tuple[Any, Any]:
        l, lok = self._parse_bitand()
        while self._peek() == ('OP', '^'):
            self._consume('^')
            r, rok = self._parse_bitand()
            l, lok = l ^ r, _z3.And(lok, rok)
        return l, lok

    def _parse_bitand(self) -> tuple[Any, Any]:
        l, lok = self._parse_eq()
        while self._peek() == ('OP', '&'):
            self._consume('&')
            r, rok = self._parse_eq()
            l, lok = l & r, _z3.And(lok, rok)
        return l, lok

    def _parse_eq(self) -> tuple[Any, Any]:
        l, lok = self._parse_rel()
        while self._peek() in (('OP', '=='), ('OP', '!=')):
            op = self._consume()[1]
            r, rok = self._parse_rel()
            cond = (l == r) if op == '==' else (l != r)
            l = _z3.If(cond, self._const(1), self._const(0))
            lok = _z3.And(lok, rok)
        return l, lok

    def _parse_rel(self) -> tuple[Any, Any]:
        l, lok = self._parse_shift()
        while self._peek() in (('OP', '<'), ('OP', '<='), ('OP', '>'), ('OP', '>=')):
            op = self._consume()[1]
            r, rok = self._parse_shift()
            if op == '<':
                cond = l < r
            elif op == '<=':
                cond = l <= r
            elif op == '>':
                cond = l > r
            else:
                cond = l >= r
            l = _z3.If(cond, self._const(1), self._const(0))
            lok = _z3.And(lok, rok)
        return l, lok

    def _parse_shift(self) -> tuple[Any, Any]:
        l, lok = self._parse_add()
        while self._peek() in (('OP', '<<'), ('OP', '>>')):
            op = self._consume()[1]
            r, rok = self._parse_add()
            in_range = _z3.And(r >= 0, r < 64)
            if op == '<<':
                res = l << r
                # C signed left shift UB if negative lhs or overflow
                no_ub = _z3.And(in_range, l >= 0, (res >> r) == l)
                l, lok = res, _z3.And(lok, rok, no_ub)
            else:
                l, lok = l >> r, _z3.And(lok, rok, in_range)
        return l, lok

    def _parse_add(self) -> tuple[Any, Any]:
        l, lok = self._parse_mul()
        while self._peek() in (('OP', '+'), ('OP', '-')):
            op = self._consume()[1]
            r, rok = self._parse_mul()
            if self.use_int_theory:
                res = (l + r) if op == '+' else (l - r)
                l, lok = res, _z3.And(lok, rok, _int64_in_range(res))
            else:
                if op == '+':
                    res, ok = _bv64_checked_add(l, r)
                else:
                    res, ok = _bv64_checked_sub(l, r)
                l, lok = res, _z3.And(lok, rok, ok)
        return l, lok

    def _parse_mul(self) -> tuple[Any, Any]:
        l, lok = self._parse_unary()
        while self._peek() == ('OP', '*'):
            self._consume('*')
            r, rok = self._parse_unary()
            if self.use_int_theory:
                res = l * r
                l, lok = res, _z3.And(lok, rok, _int64_in_range(res))
            else:
                res, ok = _bv64_checked_mul(l, r)
                l, lok = res, _z3.And(lok, rok, ok)
        return l, lok

    def _parse_unary(self) -> tuple[Any, Any]:
        tok = self._peek()
        if tok == ('OP', '+'):
            self._consume('+')
            return self._parse_unary()
        if tok == ('OP', '-'):
            self._consume('-')
            v, ok = self._parse_unary()
            if self.use_int_theory:
                res = -v
                return res, _z3.And(ok, _int64_in_range(res))
            res, nok = _bv64_checked_neg(v)
            return res, _z3.And(ok, nok)
        if tok == ('OP', '~'):
            self._consume('~')
            v, ok = self._parse_unary()
            return ~v, ok
        if tok == ('OP', '!'):
            self._consume('!')
            v, ok = self._parse_unary()
            return _z3.If(v == 0, self._const(1), self._const(0)), ok
        return self._parse_primary()

    def _parse_primary(self) -> tuple[Any, Any]:
        tok = self._peek()
        if tok is None:
            raise _OutOfFragment('unexpected end of C expression')
        if tok == ('OP', '('):
            self._consume('(')
            # Ignore simple (int64_t) cast
            if self._peek() in (('ID', 'int64_t'), ('ID', 'long')):
                self._consume()
                self._consume(')')
                return self._parse_unary()
            val = self._parse_ternary()
            self._consume(')')
            return val
        if tok[0] == 'NUM':
            self._consume()
            ival = int(tok[1], 0)
            if -(1 << 63) <= ival < (1 << 63):
                return self._const(ival), _z3.BoolVal(True)
            raise _OutOfFragment('C literal outside int64')
        if tok[0] == 'ID':
            self._consume()
            name = tok[1]
            if name == 'true':
                return self._const(1), _z3.BoolVal(True)
            if name == 'false':
                return self._const(0), _z3.BoolVal(True)
            if name in self.env:
                return self.env[name]
            raise _OutOfFragment(f'unknown C identifier {name!r}')
        raise _OutOfFragment(f'unexpected C token {tok!r}')


def _lift_c_body_to_z3(
    c_source: str,
    symbol: str,
    param_vars: dict[str, Any],
    *,
    use_int_theory: bool = False,
) -> tuple[Any, Any]:
    body = _extract_c_function_body(c_source, symbol)
    if re.search(r'\b(for|while|do|switch|goto)\b', body):
        raise _OutOfFragment('C kernel contains control-flow loops')
    if '{' in body or '}' in body:
        raise _OutOfFragment('C kernel contains nested blocks')

    env: dict[str, tuple[Any, Any]] = {
        name: (var, _z3.BoolVal(True)) for name, var in param_vars.items()
    }
    stmts = [s.strip() for s in body.split(';') if s.strip()]
    for stmt in stmts:
        if stmt.startswith('return '):
            expr = stmt[len('return ') :].strip()
            return _CExprLifter(expr, env, use_int_theory=use_int_theory).parse()
        m_decl = re.match(r'^(?:const\s+)?(?:int64_t|long\s+long|bool)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$', stmt)
        if m_decl:
            env[m_decl.group(1)] = _CExprLifter(m_decl.group(2), env, use_int_theory=use_int_theory).parse()
            continue
        m_assign = re.match(r'^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.+)$', stmt)
        if m_assign and m_assign.group(1) in env:
            env[m_assign.group(1)] = _CExprLifter(m_assign.group(2), env, use_int_theory=use_int_theory).parse()
            continue
        raise _OutOfFragment(f'unsupported C statement: {stmt[:40]!r}')
    raise _OutOfFragment('C function missing return statement')


def verify_smt_equivalence(
    spec: KernelSpec,
    c_source: str,
    *,
    timeout_ms: int = 2000,
) -> SMTProofResult:
    """Attempt formal SMT equivalence proof via Z3.

    Uses Z3 ``Int`` theory (with exact 64-bit signed range checks on every C
    intermediate op) for pure arithmetic/polynomial kernels, and Z3 ``BitVec(64)``
    whenever bitwise/shift operations are present. Verifies BOTH value
    equivalence AND absence of C signed-64-bit overflow UB across the entire
    declared ``DomainConstraint`` input space.
    """
    t0 = time.perf_counter()
    if not Z3_AVAILABLE:
        return SMTProofResult(
            status=ProofStatus.UNAVAILABLE,
            reason='z3 not installed',
        )
    if not spec.is_pure_scalar_int:
        return SMTProofResult(
            status=ProofStatus.OUT_OF_FRAGMENT,
            solver_version=Z3_VERSION,
            reason='kernel uses buffers or floating-point types',
        )
    if not spec.source_code:
        return SMTProofResult(
            status=ProofStatus.OUT_OF_FRAGMENT,
            solver_version=Z3_VERSION,
            reason='Python source unavailable for AST lifting',
        )

    try:
        c_body = _extract_c_function_body(c_source, spec.entry_symbol)
        use_int = not _uses_bitwise_ops(spec.source_code, c_body)
    except _OutOfFragment as exc:
        return SMTProofResult(
            status=ProofStatus.OUT_OF_FRAGMENT,
            solver_version=Z3_VERSION,
            reason=str(exc),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    param_vars: dict[str, Any] = {}
    domain_preds: list[Any] = []
    for p in spec.params:
        v = _z3.Int(p.name) if use_int else _z3.BitVec(p.name, 64)
        param_vars[p.name] = v
        if p.kind == 'bool':
            domain_preds.append(_z3.Or(v == 0, v == 1))
        else:
            if use_int:
                domain_preds.append(_int64_in_range(v))
            if p.domain.min_val is not None:
                bound = _z3.IntVal(int(p.domain.min_val)) if use_int else _z3.BitVecVal(int(p.domain.min_val), 64)
                domain_preds.append(v >= bound)
            if p.domain.max_val is not None:
                bound = _z3.IntVal(int(p.domain.max_val)) if use_int else _z3.BitVecVal(int(p.domain.max_val), 64)
                domain_preds.append(v <= bound)

    try:
        ref_val, ref_ok = _lift_python_ast_to_z3(spec.source_code, param_vars, use_int_theory=use_int)
        cand_val, cand_ok = _lift_c_body_to_z3(c_source, spec.entry_symbol, param_vars, use_int_theory=use_int)
    except _OutOfFragment as exc:
        return SMTProofResult(
            status=ProofStatus.OUT_OF_FRAGMENT,
            solver_version=Z3_VERSION,
            reason=str(exc),
            elapsed_ms=(time.perf_counter() - t0) * 1000.0,
        )

    solver = _z3.Solver()
    solver.set('timeout', timeout_ms)
    for pred in domain_preds:
        solver.add(pred)
    if use_int:
        # Only require equivalence on inputs where reference output fits in int64
        ref_ok = _z3.And(ref_ok, _int64_in_range(ref_val))
    mismatch = _z3.Or(_z3.Not(cand_ok), ref_val != cand_val)
    solver.add(ref_ok)
    solver.add(mismatch)

    check = solver.check()
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if check == _z3.unsat:
        return SMTProofResult(
            status=ProofStatus.PROVED,
            solver_version=Z3_VERSION,
            reason='proved equivalent & overflow-free for all inputs in domain',
            elapsed_ms=elapsed_ms,
        )
    if check == _z3.sat:
        model = solver.model()
        cex: dict[str, Any] = {}
        for p in spec.params:
            mv = model.eval(param_vars[p.name], model_completion=True)
            val = mv.as_long() if use_int else mv.as_signed_long()
            cex[p.name] = bool(val) if p.kind == 'bool' else val
        cand_ub = not _z3.is_true(model.eval(cand_ok, model_completion=True))
        reason = 'C signed int64 overflow/UB detected' if cand_ub else 'output value mismatch'
        return SMTProofResult(
            status=ProofStatus.COUNTEREXAMPLE,
            solver_version=Z3_VERSION,
            counterexample=cex,
            reason=reason,
            elapsed_ms=elapsed_ms,
        )
    return SMTProofResult(
        status=ProofStatus.TIMEOUT,
        solver_version=Z3_VERSION,
        reason=f'z3 returned {check}',
        elapsed_ms=elapsed_ms,
    )


# ---------------------------------------------------------------------------
# Deterministic boundary + randomized differential testing
# ---------------------------------------------------------------------------

_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1

_I64_BOUNDARIES = (
    0, 1, -1, 2, -2, 3, 7, 8, 15, 16, 31, 32, 63, 64, 127, 128, 255, 256,
    1000, -1000, (1 << 16) - 1, (1 << 31) - 1, -(1 << 31),
    (1 << 32) - 1, (1 << 53) - 1, -(1 << 53), (1 << 62) - 1, -(1 << 62),
    _I64_MAX, _I64_MIN,
)

_F64_BOUNDARIES = (
    0.0, -0.0, 1.0, -1.0, 0.5, -0.5, 2.0, -2.0, 1e-12, -1e-12,
    1e6, -1e6, 1e-308, 1e308, float('inf'), float('-inf'), float('nan'),
)

# Lengths chosen specifically to stress empty, single, odd, SSE (16B),
# AVX2 (32B), and AVX-512 (64B) unaligned tail loops.
_BUF_BOUNDARY_LENGTHS = (0, 1, 2, 3, 7, 8, 15, 16, 17, 31, 32, 33, 63, 64, 65, 127, 128, 257)


def _in_int_domain(v: int, d: DomainConstraint) -> bool:
    if d.min_val is not None and v < d.min_val:
        return False
    if d.max_val is not None and v > d.max_val:
        return False
    return _I64_MIN <= v <= _I64_MAX


def _in_float_domain(v: float, d: DomainConstraint) -> bool:
    if math.isnan(v):
        return d.allow_nan
    if math.isinf(v):
        return d.allow_inf
    if d.min_val is not None and v < d.min_val:
        return False
    if d.max_val is not None and v > d.max_val:
        return False
    return True


def _boundary_values_for_param(p: ParamSpec) -> list[Any]:
    d = p.domain
    if p.kind == 'bool':
        return [False, True]
    if p.kind == 'i64':
        vals = [v for v in _I64_BOUNDARIES if _in_int_domain(v, d)]
        if d.min_val is not None:
            for cand in (int(d.min_val), int(d.min_val) + 1):
                if _in_int_domain(cand, d) and cand not in vals:
                    vals.append(cand)
        if d.max_val is not None:
            for cand in (int(d.max_val), int(d.max_val) - 1):
                if _in_int_domain(cand, d) and cand not in vals:
                    vals.append(cand)
        return vals or [0]
    if p.kind == 'f64':
        vals = [v for v in _F64_BOUNDARIES if _in_float_domain(v, d)]
        if d.min_val is not None:
            vals.append(float(d.min_val))
        if d.max_val is not None:
            vals.append(float(d.max_val))
        return vals or [0.0]
    if p.kind in ('bytes', 'ascii'):
        out: list[Any] = []
        lengths = [n for n in _BUF_BOUNDARY_LENGTHS if d.min_len <= n <= d.max_len]
        for n in lengths:
            if p.kind == 'ascii':
                out.append('a' * n)
                if n > 0:
                    out.append('\n' + 'x' * (n - 1))
                    out.append('x' * (n - 1) + '\n')
                    out.append(('a\nb,' * ((n // 4) + 1))[:n])
            else:
                out.append(b'\x00' * n)
                if n > 0:
                    out.append(b'\n' + b'x' * (n - 1))
                    out.append(b'x' * (n - 1) + b'\n')
                    out.append(bytes((i * 37 + 10) & 0x7F for i in range(n)))
        return out or ([''] if p.kind == 'ascii' else [b''])
    if p.kind == 'i64_array':
        out = []
        for n in [k for k in (0, 1, 2, 3, 4, 7, 8, 9, 15, 16, 17, 32, 33, 65) if d.min_len <= k <= d.max_len]:
            lo = int(d.min_val) if d.min_val is not None else -1000
            hi = int(d.max_val) if d.max_val is not None else 1000
            out.append(array.array('q', [0] * n))
            if n > 0:
                out.append(array.array('q', [lo + ((i * 17) % max(1, hi - lo + 1)) for i in range(n)]))
        return out or [array.array('q')]
    if p.kind == 'f64_array':
        out = []
        for n in [k for k in (0, 1, 2, 3, 4, 7, 8, 9, 15, 16, 17, 32, 33, 65) if d.min_len <= k <= d.max_len]:
            out.append(array.array('d', [0.0] * n))
            if n > 0:
                out.append(array.array('d', [(-1.0) ** i * (i * 0.25 + 0.5) for i in range(n)]))
        return out or [array.array('d')]
    return [0]


def _random_value_for_param(p: ParamSpec, rng: random.Random) -> Any:
    d = p.domain
    if p.kind == 'bool':
        return rng.choice((False, True))
    if p.kind == 'i64':
        lo = int(d.min_val) if d.min_val is not None else -(1 << 30)
        hi = int(d.max_val) if d.max_val is not None else (1 << 30)
        return rng.randint(lo, hi)
    if p.kind == 'f64':
        lo = float(d.min_val) if d.min_val is not None else -100.0
        hi = float(d.max_val) if d.max_val is not None else 100.0
        return rng.uniform(lo, hi)
    if p.kind == 'ascii':
        hi_len = min(d.max_len, 512)
        n = rng.randint(d.min_len, max(d.min_len, hi_len))
        alphabet = 'abcdef0123456789 \t\n,;:!?'
        return ''.join(rng.choices(alphabet, k=n))
    if p.kind == 'bytes':
        hi_len = min(d.max_len, 512)
        n = rng.randint(d.min_len, max(d.min_len, hi_len))
        if d.ascii_only:
            return bytes(rng.randint(0, 127) for _ in range(n))
        return bytes(rng.randint(0, 255) for _ in range(n))
    if p.kind == 'i64_array':
        hi_len = min(d.max_len, 256)
        n = rng.randint(d.min_len, max(d.min_len, hi_len))
        lo = int(d.min_val) if d.min_val is not None else -10000
        hi = int(d.max_val) if d.max_val is not None else 10000
        return array.array('q', (rng.randint(lo, hi) for _ in range(n)))
    if p.kind == 'f64_array':
        hi_len = min(d.max_len, 256)
        n = rng.randint(d.min_len, max(d.min_len, hi_len))
        lo = float(d.min_val) if d.min_val is not None else -100.0
        hi = float(d.max_val) if d.max_val is not None else 100.0
        return array.array('d', (rng.uniform(lo, hi) for _ in range(n)))
    return 0


def _outputs_match(expected: Any, actual: Any, spec: KernelSpec) -> tuple[bool, str]:
    if spec.return_type == 'bool':
        return (bool(expected) is bool(actual)), 'bool mismatch'
    if spec.return_type == 'i64':
        if expected != actual:
            return False, f'int64 mismatch (diff={expected - actual})'
        return True, ''
    if spec.return_type == 'f64':
        ef, af = float(expected), float(actual)
        if math.isnan(ef) and math.isnan(af):
            return True, ''
        if math.isnan(ef) != math.isnan(af):
            return False, 'NaN mismatch'
        if math.isinf(ef) or math.isinf(af):
            return (ef == af), 'Inf mismatch'
        if spec.float_rtol == 0.0 and spec.float_atol == 0.0:
            if ef == af:
                return True, ''
            return False, f'exact float mismatch (diff={abs(ef - af):.3e})'
        if math.isclose(ef, af, rel_tol=spec.float_rtol, abs_tol=spec.float_atol):
            return True, ''
        return False, f'float mismatch beyond tol (diff={abs(ef - af):.3e})'
    return (expected == actual), 'value mismatch'


def run_differential_tests(
    spec: KernelSpec,
    kernel: CompiledKernel,
    *,
    random_cases: int = 200,
    max_boundary_cases: int = 256,
    seed: int = 0x5EED_71E3,
) -> tuple[int, DifferentialFailure | None]:
    """Run deterministic boundary + seeded random differential tests."""
    per_param = [_boundary_values_for_param(p) for p in spec.params]
    boundary_tuples: list[tuple[Any, ...]] = []
    if not per_param:
        boundary_tuples = [()]
    else:
        # Take Cartesian product if small; otherwise take zip-aligned + all-first combos
        total_prod = 1
        for vals in per_param:
            total_prod *= len(vals)
        if total_prod <= max_boundary_cases:
            boundary_tuples = list(itertools.product(*per_param))
        else:
            # Sweep each parameter across all its boundaries while holding others at representative values
            for idx, vals in enumerate(per_param):
                for v in vals:
                    tup = [per_param[j][0] for j in range(len(per_param))]
                    tup[idx] = v
                    boundary_tuples.append(tuple(tup))
                    if len(per_param[0]) > 1:
                        tup2 = [per_param[j][min(1, len(per_param[j]) - 1)] for j in range(len(per_param))]
                        tup2[idx] = v
                        boundary_tuples.append(tuple(tup2))
            boundary_tuples = boundary_tuples[:max_boundary_cases]

    # Also include any explicit benchmark inputs in differential testing
    for inp in spec.benchmark_inputs:
        boundary_tuples.append(inp)

    cases_run = 0
    for inp in boundary_tuples:
        cases_run += 1
        try:
            expected = spec.reference(*inp)
        except Exception:
            # Reference itself raised on this boundary (e.g. ZeroDivisionError) — skip
            continue
        if spec.return_type == 'i64' and not (_I64_MIN <= expected <= _I64_MAX):
            # Reference overflowed int64 (outside C int64_t return range)
            continue
        try:
            actual = kernel(*inp)
        except Exception as exc:
            return cases_run, DifferentialFailure(
                case_kind='boundary',
                inputs=inp,
                expected=expected,
                actual=None,
                reason=f'candidate raised {type(exc).__name__}: {exc}',
            )
        ok, reason = _outputs_match(expected, actual, spec)
        if not ok:
            return cases_run, DifferentialFailure(
                case_kind='boundary',
                inputs=inp,
                expected=expected,
                actual=actual,
                reason=reason,
            )

    rng = random.Random(seed)
    for _ in range(random_cases):
        inp = tuple(_random_value_for_param(p, rng) for p in spec.params)
        cases_run += 1
        try:
            expected = spec.reference(*inp)
        except Exception:
            continue
        if spec.return_type == 'i64' and not (_I64_MIN <= expected <= _I64_MAX):
            continue
        try:
            actual = kernel(*inp)
        except Exception as exc:
            return cases_run, DifferentialFailure(
                case_kind='random',
                inputs=inp,
                expected=expected,
                actual=None,
                reason=f'candidate raised {type(exc).__name__}: {exc}',
            )
        ok, reason = _outputs_match(expected, actual, spec)
        if not ok:
            return cases_run, DifferentialFailure(
                case_kind='random',
                inputs=inp,
                expected=expected,
                actual=actual,
                reason=reason,
            )

    return cases_run, None


# ---------------------------------------------------------------------------
# Benchmarking
# ---------------------------------------------------------------------------

def _default_benchmark_inputs(spec: KernelSpec) -> tuple[tuple[Any, ...], ...]:
    rng = random.Random(0xBEEF_71E3)
    return tuple(
        tuple(_random_value_for_param(p, rng) for p in spec.params)
        for _ in range(4)
    )


def benchmark_kernel(
    spec: KernelSpec,
    kernel: CompiledKernel,
    *,
    baseline: Callable[..., Any] | None = None,
    rounds: int = 7,
    target_round_ms: float = 12.0,
) -> BenchmarkResult:
    """Measure median per-call latency of ``baseline`` (default: reference) vs ``kernel``."""
    ref_fn = baseline or spec.reference
    inputs = spec.benchmark_inputs or _default_benchmark_inputs(spec)

    # Warmup & calibrate calls_per_round so each round takes ~target_round_ms
    for inp in inputs:
        ref_fn(*inp)
        kernel(*inp)

    t0 = time.perf_counter_ns()
    for inp in inputs:
        ref_fn(*inp)
    single_ns = max(1, time.perf_counter_ns() - t0)
    target_ns = int(target_round_ms * 1_000_000)
    calls_per_round = max(1, min(5000, target_ns // single_ns))

    ref_times: list[float] = []
    cand_times: list[float] = []
    total_calls = calls_per_round * len(inputs)

    for _ in range(rounds):
        t0 = time.perf_counter_ns()
        for _ in range(calls_per_round):
            for inp in inputs:
                ref_fn(*inp)
        ref_times.append((time.perf_counter_ns() - t0) / total_calls)

        t0 = time.perf_counter_ns()
        for _ in range(calls_per_round):
            for inp in inputs:
                kernel(*inp)
        cand_times.append((time.perf_counter_ns() - t0) / total_calls)

    ref_med = statistics.median(ref_times)
    cand_med = max(1e-3, statistics.median(cand_times))
    return BenchmarkResult(
        ref_median_ns=ref_med,
        cand_median_ns=cand_med,
        speedup=ref_med / cand_med,
        rounds=rounds,
        calls_per_round=calls_per_round,
    )


# ---------------------------------------------------------------------------
# Top-level Trusted Admission Gate: check_kernel
# ---------------------------------------------------------------------------

def check_kernel(
    spec: KernelSpec,
    candidate_c_source: str,
    *,
    min_speedup: float = 1.05,
    random_cases: int = 200,
    seed: int = 0x5EED_71E3,
    smt_timeout_ms: int = 2000,
    baseline: Callable[..., Any] | None = None,
    compiler: CompilerInfo | None = None,
    keep_compiled: bool = False,
) -> VerificationResult:
    """Compile, formally/differentially verify, and benchmark a candidate C kernel.

    If ``keep_compiled=False`` (the default), temporary build artifacts are
    unloaded and cleaned up before returning. Pass ``keep_compiled=True`` when
    the caller intends to inspect or immediately persist the compiled ``.dll``
    (in which case the caller should call ``result.kernel.close()`` when done).
    """
    # Stage 1: Compile
    try:
        dll_path, compile_ms, diagnostics, comp_info, owned_dir = compile_c_kernel(
            spec, candidate_c_source, compiler=compiler
        )
    except Exception as exc:
        return VerificationResult(
            status=VerificationStatus.COMPILE_ERROR,
            passed=False,
            smt=SMTProofResult(status=ProofStatus.UNAVAILABLE),
            diagnostics=str(exc),
            c_source=candidate_c_source,
        )

    if dll_path is None:
        return VerificationResult(
            status=VerificationStatus.COMPILE_ERROR,
            passed=False,
            smt=SMTProofResult(status=ProofStatus.UNAVAILABLE),
            compiler_id=comp_info.cache_id,
            compile_ms=compile_ms,
            diagnostics=diagnostics,
            c_source=candidate_c_source,
        )

    # Stage 2: Load shared library
    try:
        kernel = CompiledKernel(spec, dll_path, owns_tempdir=owned_dir)
    except Exception as exc:
        if owned_dir is not None:
            shutil.rmtree(owned_dir, ignore_errors=True)
        return VerificationResult(
            status=VerificationStatus.LOAD_ERROR,
            passed=False,
            smt=SMTProofResult(status=ProofStatus.UNAVAILABLE),
            compiler_id=comp_info.cache_id,
            compile_ms=compile_ms,
            diagnostics=f'{type(exc).__name__}: {exc}',
            c_source=candidate_c_source,
        )

    try:
        # Stage 3: Formal SMT proof (when inside the decidable scalar fragment)
        smt_res = verify_smt_equivalence(spec, candidate_c_source, timeout_ms=smt_timeout_ms)
        if smt_res.status is ProofStatus.COUNTEREXAMPLE:
            kernel.close()
            return VerificationResult(
                status=VerificationStatus.FAILED_SMT,
                passed=False,
                smt=smt_res,
                compiler_id=comp_info.cache_id,
                compile_ms=compile_ms,
                diagnostics=diagnostics,
                c_source=candidate_c_source,
            )

        # Stage 4: Boundary + randomized differential testing
        cases_run, diff_fail = run_differential_tests(
            spec, kernel, random_cases=random_cases, seed=seed
        )
        if diff_fail is not None:
            kernel.close()
            return VerificationResult(
                status=VerificationStatus.FAILED_DIFFERENTIAL,
                passed=False,
                smt=smt_res,
                diff_cases_run=cases_run,
                diff_seed=seed,
                diff_failure=diff_fail,
                compiler_id=comp_info.cache_id,
                compile_ms=compile_ms,
                diagnostics=diagnostics,
                c_source=candidate_c_source,
            )

        # Stage 5: Benchmark & speedup admission gate
        bench = benchmark_kernel(spec, kernel, baseline=baseline)
        if bench.speedup < min_speedup:
            kernel.close()
            return VerificationResult(
                status=VerificationStatus.FAILED_SPEEDUP,
                passed=False,
                smt=smt_res,
                diff_cases_run=cases_run,
                diff_seed=seed,
                benchmark=bench,
                compiler_id=comp_info.cache_id,
                compile_ms=compile_ms,
                diagnostics=f'required >= {min_speedup:.2f}x, got {bench.speedup:.3f}x',
                c_source=candidate_c_source,
            )

        result = VerificationResult(
            status=VerificationStatus.PASSED,
            passed=True,
            smt=smt_res,
            diff_cases_run=cases_run,
            diff_seed=seed,
            benchmark=bench,
            compiler_id=comp_info.cache_id,
            compile_ms=compile_ms,
            diagnostics=diagnostics,
            dll_path=dll_path if keep_compiled else None,
            c_source=candidate_c_source,
            kernel=kernel if keep_compiled else None,
        )
        if not keep_compiled:
            kernel.close()
        return result
    except Exception:
        kernel.close()
        raise
