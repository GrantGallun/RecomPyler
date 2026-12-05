"""Kernel specification extraction for RecomPyler Tier 3 Verified Superoptimizer.

A ``KernelSpec`` is the single source of truth shared by the proposer (LLM or
search strategy), the Trusted Admission Gate (``verifier.py``), and the
content-addressed cache (``cache.py``).  It records:

- the Python reference callable and its bytecode digest,
- the exact C ABI signature (scalar ``i64``/``f64``/``bool`` and read-only
  contiguous buffer domains ``bytes``/``ascii``/``i64_array``/``f64_array``),
- explicit per-parameter ``DomainConstraint`` bounds,
- optional RecomPyler IR / bytecode summary to help proposers understand the
  hot kernel structure, and
- representative benchmark inputs.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import dis
from hashlib import sha256
import inspect
import json
import marshal
import re
from typing import Any, Callable, Sequence, get_type_hints


SCALAR_TYPES = frozenset({'i64', 'f64', 'bool'})
BUFFER_TYPES = frozenset({'bytes', 'ascii', 'i64_array', 'f64_array'})
ALL_PARAM_TYPES = SCALAR_TYPES | BUFFER_TYPES

_C_SCALAR_MAP = {
    'i64': 'int64_t',
    'f64': 'double',
    'bool': 'bool',
}

_C_BUFFER_PTR_MAP = {
    'bytes': 'const uint8_t*',
    'ascii': 'const uint8_t*',
    'i64_array': 'const int64_t*',
    'f64_array': 'const double*',
}

_PY_ANNOTATION_MAP = {
    int: 'i64',
    float: 'f64',
    bool: 'bool',
    bytes: 'bytes',
    bytearray: 'bytes',
    str: 'ascii',
}


@dataclass(frozen=True)
class DomainConstraint:
    """Explicit domain bounds for a kernel parameter.

    Constraints serve two purposes:
    1. SMT proofs assume these preconditions on symbolic inputs (e.g. restricting
       an ``i64`` parameter to ``[0, 10_000_000]`` so intermediate arithmetic
       cannot overflow 64-bit signed integers).
    2. Differential testing filters boundary cases and generates random inputs
       inside the declared domain.
    """

    min_val: int | float | None = None
    max_val: int | float | None = None
    allow_nan: bool = False
    allow_inf: bool = False
    min_len: int = 0
    max_len: int = 4096
    ascii_only: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            'min_val': self.min_val,
            'max_val': self.max_val,
            'allow_nan': self.allow_nan,
            'allow_inf': self.allow_inf,
            'min_len': self.min_len,
            'max_len': self.max_len,
            'ascii_only': self.ascii_only,
        }


@dataclass(frozen=True)
class ParamSpec:
    """Typed parameter description in a ``KernelSpec``."""

    name: str
    kind: str  # one of ALL_PARAM_TYPES
    domain: DomainConstraint = field(default_factory=DomainConstraint)

    def __post_init__(self) -> None:
        if self.kind not in ALL_PARAM_TYPES:
            raise ValueError(
                f'Unsupported Tier 3 parameter kind {self.kind!r}; '
                f'expected one of {sorted(ALL_PARAM_TYPES)}'
            )
        if self.kind == 'ascii' and not self.domain.ascii_only:
            object.__setattr__(
                self,
                'domain',
                DomainConstraint(
                    min_val=self.domain.min_val,
                    max_val=self.domain.max_val,
                    allow_nan=self.domain.allow_nan,
                    allow_inf=self.domain.allow_inf,
                    min_len=self.domain.min_len,
                    max_len=self.domain.max_len,
                    ascii_only=True,
                ),
            )

    @property
    def is_buffer(self) -> bool:
        return self.kind in BUFFER_TYPES

    def c_params(self) -> list[str]:
        if self.kind in SCALAR_TYPES:
            return [f'{_C_SCALAR_MAP[self.kind]} {self.name}']
        return [
            f'{_C_BUFFER_PTR_MAP[self.kind]} {self.name}_ptr',
            f'int64_t {self.name}_len',
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'kind': self.kind,
            'domain': self.domain.to_dict(),
        }


@dataclass(frozen=True)
class KernelSpec:
    """Self-contained specification of a pure Python kernel eligible for Tier 3."""

    name: str
    entry_symbol: str
    params: tuple[ParamSpec, ...]
    return_type: str
    reference: Callable[..., Any]
    bytecode_digest: str
    signature_key: str
    c_prototype: str
    ir_summary: str | None = None
    source_code: str | None = None
    float_rtol: float = 0.0
    float_atol: float = 0.0
    benchmark_inputs: tuple[tuple[Any, ...], ...] = ()
    description: str = ''

    def __post_init__(self) -> None:
        if self.return_type not in SCALAR_TYPES:
            raise ValueError(
                f'Unsupported Tier 3 return type {self.return_type!r}; '
                f'expected one of {sorted(SCALAR_TYPES)}'
            )

    @property
    def is_pure_scalar_int(self) -> bool:
        return (
            self.return_type in ('i64', 'bool')
            and all(p.kind in ('i64', 'bool') for p in self.params)
        )

    def to_metadata(self) -> dict[str, Any]:
        """JSON-serializable metadata for certificates and proposer prompts."""
        return {
            'name': self.name,
            'entry_symbol': self.entry_symbol,
            'params': [p.to_dict() for p in self.params],
            'return_type': self.return_type,
            'bytecode_digest': self.bytecode_digest,
            'signature_key': self.signature_key,
            'c_prototype': self.c_prototype,
            'float_rtol': self.float_rtol,
            'float_atol': self.float_atol,
            'description': self.description,
        }


def compute_bytecode_digest(fn: Callable[..., Any]) -> str:
    """Compute a deterministic digest of ``fn.__code__``.

    Reuses RecomPyler's ``_code_digest`` when available so Tier 3 cache keys
    stay aligned with Tier 2's warm-cache identity.
    """
    code = getattr(fn, '__code__', None)
    if code is None:
        raise TypeError(f'Expected a Python function with __code__, got {type(fn).__name__}')
    try:
        from ..ir._typed_cache_bindings import _code_digest
        return _code_digest(code)
    except Exception:
        return sha256(marshal.dumps(code, 2)).hexdigest()


def _sanitize_symbol(name: str) -> str:
    cleaned = re.sub(r'[^0-9A-Za-z_]', '_', name)
    if not cleaned or cleaned[0].isdigit():
        cleaned = '_' + cleaned
    return f'rc_t3_{cleaned}'


def _build_c_prototype(entry_symbol: str, params: Sequence[ParamSpec], return_type: str) -> str:
    c_ret = _C_SCALAR_MAP[return_type]
    c_args: list[str] = []
    for p in params:
        c_args.extend(p.c_params())
    args_str = ', '.join(c_args) if c_args else 'void'
    return f'{c_ret} {entry_symbol}({args_str})'


def _build_signature_key(
    params: Sequence[ParamSpec],
    return_type: str,
    float_rtol: float,
    float_atol: float,
) -> str:
    payload = {
        'params': [p.to_dict() for p in params],
        'return_type': return_type,
        'float_rtol': float_rtol,
        'float_atol': float_atol,
    }
    return json.dumps(payload, separators=(',', ':'), sort_keys=True)


def _summarize_ir(fn: Callable[..., Any]) -> str:
    """Extract a concise IR or bytecode summary without mutating Tier 2 state."""
    lines: list[str] = []
    try:
        from ..ir.builder import build
        ir_fn = build(fn)
        lines.append(f'RecomPyler IR: {ir_fn.name} ({len(ir_fn.blocks)} blocks)')
        for block in ir_fn.blocks[:8]:
            ops = [getattr(op, 'op', type(op).__name__) for op in getattr(block, 'ops', ())]
            lines.append(f'  block@{getattr(block, "offset", "?")}: {", ".join(ops[:16])}')
        return '\n'.join(lines)
    except Exception:
        pass

    try:
        bc = list(dis.Bytecode(fn))
        lines.append(f'CPython bytecode ({len(bc)} instructions):')
        for instr in bc[:24]:
            arg = f' {instr.argrepr}' if instr.argrepr else ''
            lines.append(f'  {instr.offset:4d} {instr.opname}{arg}')
        if len(bc) > 24:
            lines.append(f'  ... ({len(bc) - 24} more instructions)')
        return '\n'.join(lines)
    except Exception:
        return ''


def _resolve_annotation(ann: Any, param_name: str) -> str:
    if isinstance(ann, str) and ann in ALL_PARAM_TYPES:
        return ann
    if ann in _PY_ANNOTATION_MAP:
        return _PY_ANNOTATION_MAP[ann]
    raise TypeError(
        f'Cannot infer Tier 3 type for parameter {param_name!r} from annotation {ann!r}. '
        f'Pass explicit params=[ParamSpec(...)] or annotate with int/float/bool/bytes/str.'
    )


def extract_kernel_spec(
    fn: Callable[..., Any],
    *,
    params: Sequence[ParamSpec | tuple[str, str]] | None = None,
    return_type: str | None = None,
    domains: dict[str, DomainConstraint] | None = None,
    entry_symbol: str | None = None,
    float_rtol: float = 0.0,
    float_atol: float = 0.0,
    benchmark_inputs: Sequence[tuple[Any, ...]] = (),
    description: str = '',
    include_ir: bool = True,
) -> KernelSpec:
    """Build a ``KernelSpec`` from a Python function and optional overrides.

    If ``params`` or ``return_type`` are omitted, they are inferred from ``fn``'s
    Python type annotations.
    """
    sig = inspect.signature(fn)
    domains = domains or {}
    hints: dict[str, Any] = {}
    try:
        hints = get_type_hints(fn)
    except Exception:
        hints = getattr(fn, '__annotations__', {}) or {}

    resolved_params: list[ParamSpec] = []
    if params is not None:
        for item in params:
            if isinstance(item, ParamSpec):
                if item.name in domains:
                    resolved_params.append(ParamSpec(item.name, item.kind, domains[item.name]))
                else:
                    resolved_params.append(item)
            else:
                pname, pkind = item
                resolved_params.append(
                    ParamSpec(pname, pkind, domains.get(pname, DomainConstraint()))
                )
    else:
        for pname, param in sig.parameters.items():
            if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
                raise TypeError('Tier 3 kernels do not support *args or **kwargs')
            ann = hints.get(pname, param.annotation)
            if ann is inspect.Parameter.empty:
                raise TypeError(
                    f'Parameter {pname!r} of {fn.__name__} lacks a type annotation; '
                    f'annotate it or pass explicit params.'
                )
            pkind = _resolve_annotation(ann, pname)
            resolved_params.append(ParamSpec(pname, pkind, domains.get(pname, DomainConstraint())))

    if return_type is None:
        ret_ann = hints.get('return', sig.return_annotation)
        if ret_ann is inspect.Signature.empty:
            raise TypeError(
                f'Function {fn.__name__} lacks a return type annotation; '
                f'annotate it or pass return_type.'
            )
        return_type = _resolve_annotation(ret_ann, 'return')

    name = getattr(fn, '__name__', 'kernel')
    symbol = entry_symbol or _sanitize_symbol(name)
    param_tuple = tuple(resolved_params)
    c_proto = _build_c_prototype(symbol, param_tuple, return_type)
    sig_key = _build_signature_key(param_tuple, return_type, float_rtol, float_atol)
    digest = compute_bytecode_digest(fn)
    ir_summary = _summarize_ir(fn) if include_ir else None

    try:
        source_code = inspect.getsource(fn)
    except (OSError, TypeError):
        source_code = None

    return KernelSpec(
        name=name,
        entry_symbol=symbol,
        params=param_tuple,
        return_type=return_type,
        reference=fn,
        bytecode_digest=digest,
        signature_key=sig_key,
        c_prototype=c_proto,
        ir_summary=ir_summary,
        source_code=source_code,
        float_rtol=float_rtol,
        float_atol=float_atol,
        benchmark_inputs=tuple(tuple(x) for x in benchmark_inputs),
        description=description or (inspect.getdoc(fn) or ''),
    )
