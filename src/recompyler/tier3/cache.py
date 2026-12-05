"""Persistent content-addressed verified-kernel cache for RecomPyler Tier 3.

Each admitted kernel is stored under ``<cache_dir>/<key>/`` with:
- ``kernel.dll`` (or ``.so``/``.dylib``): compiled native shared library,
- ``kernel.c``: the verified C source code, and
- ``certificate.json``: verification certificate (spec metadata, bytecode
  digest, signature, compiler/arch identity, SMT proof status, differential
  test count/seed, benchmark speedup, verification boundary, and SHA-256
  digests of both ``kernel.dll`` and ``kernel.c``).

On subsequent runs, ``load_verified_kernel`` verifies the certificate and DLL
digest and loads the native library directly with zero verification or LLM cost.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import struct
import sys
import tempfile
import threading
from typing import Any

from .spec import KernelSpec
from .verifier import (
    VERIFICATION_BOUNDARY,
    CompiledKernel,
    CompilerInfo,
    VerificationResult,
    _shared_lib_suffix,
    check_kernel,
    compile_c_kernel,
    discover_compiler,
)

CACHE_SCHEMA_VERSION = 1


class AdmissionError(RuntimeError):
    """Raised when ``submit_kernel`` rejects an unverified or failing candidate."""


@dataclass(frozen=True)
class CacheEntry:
    key: str
    entry_dir: Path
    dll_path: Path
    c_path: Path
    certificate_path: Path
    certificate: dict[str, Any]


class VerifiedKernelHandle:
    """Callable handle to a verified Tier 3 kernel loaded from disk."""

    def __init__(
        self,
        spec: KernelSpec,
        entry: CacheEntry,
        compiled: CompiledKernel,
    ) -> None:
        self.spec = spec
        self.entry = entry
        self.certificate = entry.certificate
        self.dll_path = entry.dll_path
        self.c_path = entry.c_path
        self._compiled = compiled

    def __call__(self, *args: Any) -> Any:
        return self._compiled(*args)

    def close(self) -> None:
        self._compiled.close()

    def __enter__(self) -> VerifiedKernelHandle:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()


def _arch_tag() -> str:
    bits = struct.calcsize('P') * 8
    return f'{sys.platform}-{platform.machine().lower()}-{bits}bit'


def default_cache_dir() -> Path:
    env = os.environ.get('RECOMPYLER_TIER3_CACHE')
    if env:
        return Path(env)
    return Path.home() / '.cache' / 'recompyler' / 'tier3'


def compute_cache_key(
    spec: KernelSpec,
    *,
    compiler: CompilerInfo | None = None,
) -> str:
    """Content-addressed cache key: (bytecode_digest, signature, compiler, arch)."""
    comp = compiler or discover_compiler()
    payload = {
        'schema': CACHE_SCHEMA_VERSION,
        'bytecode_digest': spec.bytecode_digest,
        'signature_key': spec.signature_key,
        'compiler_id': comp.cache_id,
        'arch': _arch_tag(),
    }
    raw = json.dumps(payload, separators=(',', ':'), sort_keys=True).encode('ascii')
    return sha256(raw).hexdigest()


def _file_sha256(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix='.tmp')
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        tmp_path.replace(path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


class Tier3Cache:
    """Content-addressed persistent store + in-process handle table."""

    def __init__(
        self,
        cache_dir: str | Path | None = None,
        *,
        compiler: CompilerInfo | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir) if cache_dir is not None else default_cache_dir()
        self._compiler = compiler
        self._lock = threading.RLock()
        self._handles: dict[str, VerifiedKernelHandle] = {}

    @property
    def compiler(self) -> CompilerInfo:
        if self._compiler is None:
            self._compiler = discover_compiler()
        return self._compiler

    def key_for(self, spec: KernelSpec) -> str:
        return compute_cache_key(spec, compiler=self.compiler)

    def entry_dir(self, key: str) -> Path:
        return self.cache_dir / key

    def submit_kernel(
        self,
        spec: KernelSpec,
        candidate_c_source: str,
        *,
        verification_result: VerificationResult | None = None,
        min_speedup: float = 1.05,
        random_cases: int = 200,
        seed: int = 0x5EED_71E3,
        baseline: Any = None,
    ) -> CacheEntry:
        """Verify (if needed) and persist a Tier 3 kernel + verification certificate.

        Refuses to admit any candidate that fails the Trusted Admission Gate.
        """
        owned_result = False
        vr = verification_result
        if vr is None:
            vr = check_kernel(
                spec,
                candidate_c_source,
                min_speedup=min_speedup,
                random_cases=random_cases,
                seed=seed,
                baseline=baseline,
                compiler=self.compiler,
                keep_compiled=True,
            )
            owned_result = True

        if not vr.passed:
            if owned_result and vr.kernel is not None:
                vr.kernel.close()
            raise AdmissionError(
                f'Refusing to admit unverified/failing kernel {spec.name!r}: '
                f'{vr.feedback_summary()}'
            )

        if vr.c_source and vr.c_source != candidate_c_source:
            if owned_result and vr.kernel is not None:
                vr.kernel.close()
            raise AdmissionError(
                'VerificationResult source does not match candidate_c_source'
            )

        key = self.key_for(spec)
        target_dir = self.entry_dir(key)
        dll_name = f'kernel{_shared_lib_suffix()}'
        dll_dest = target_dir / dll_name
        c_dest = target_dir / 'kernel.c'
        cert_dest = target_dir / 'certificate.json'

        # Close any currently loaded handle for this key before replacing on Windows
        with self._lock:
            existing = self._handles.pop(key, None)
            if existing is not None:
                existing.close()

            recompiled_dir: Path | None = None
            try:
                if vr.dll_path is not None and vr.dll_path.is_file():
                    src_dll = vr.dll_path
                else:
                    src_dll, _, diag, _, recompiled_dir = compile_c_kernel(
                        spec, candidate_c_source, compiler=self.compiler
                    )
                    if src_dll is None:
                        raise AdmissionError(f'Recompilation failed during submit: {diag}')

                dll_bytes = src_dll.read_bytes()
            finally:
                if owned_result and vr.kernel is not None:
                    vr.kernel.close()
                if recompiled_dir is not None:
                    shutil.rmtree(recompiled_dir, ignore_errors=True)

            c_bytes = candidate_c_source.encode('utf-8')
            dll_hash = sha256(dll_bytes).hexdigest()
            c_hash = sha256(c_bytes).hexdigest()

            certificate = {
                'schema_version': CACHE_SCHEMA_VERSION,
                'key': key,
                'created_at_utc': datetime.now(timezone.utc).isoformat(),
                'arch': _arch_tag(),
                'compiler_id': self.compiler.cache_id,
                'dll_filename': dll_name,
                'dll_sha256': dll_hash,
                'c_sha256': c_hash,
                'spec': spec.to_metadata(),
                'verification': {
                    'status': vr.status.value,
                    'smt': vr.smt.to_dict(),
                    'diff_cases_run': vr.diff_cases_run,
                    'diff_seed': vr.diff_seed,
                    'benchmark': vr.benchmark.to_dict() if vr.benchmark else None,
                    'compile_ms': round(vr.compile_ms, 3),
                },
                'verification_boundary': VERIFICATION_BOUNDARY,
            }

            target_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_bytes(dll_dest, dll_bytes)
            _atomic_write_bytes(c_dest, c_bytes)
            _atomic_write_bytes(
                cert_dest,
                (json.dumps(certificate, indent=2, sort_keys=True) + '\n').encode('utf-8'),
            )

        return CacheEntry(
            key=key,
            entry_dir=target_dir,
            dll_path=dll_dest,
            c_path=c_dest,
            certificate_path=cert_dest,
            certificate=certificate,
        )

    def load_verified_kernel(
        self,
        spec: KernelSpec,
        *,
        use_memory_cache: bool = True,
        verify_integrity: bool = True,
    ) -> VerifiedKernelHandle | None:
        """Load a verified kernel from the cache, returning ``None`` on miss or corruption."""
        key = self.key_for(spec)
        with self._lock:
            if use_memory_cache and key in self._handles:
                return self._handles[key]

            target_dir = self.entry_dir(key)
            cert_path = target_dir / 'certificate.json'
            if not cert_path.is_file():
                return None

            try:
                cert = json.loads(cert_path.read_text(encoding='utf-8'))
            except (OSError, ValueError):
                return None

            if (
                cert.get('schema_version') != CACHE_SCHEMA_VERSION
                or cert.get('key') != key
                or cert.get('compiler_id') != self.compiler.cache_id
                or cert.get('arch') != _arch_tag()
                or cert.get('spec', {}).get('bytecode_digest') != spec.bytecode_digest
                or cert.get('spec', {}).get('signature_key') != spec.signature_key
                or cert.get('verification', {}).get('status') != 'passed'
            ):
                return None

            dll_name = cert.get('dll_filename', f'kernel{_shared_lib_suffix()}')
            dll_path = target_dir / dll_name
            c_path = target_dir / 'kernel.c'
            if not dll_path.is_file():
                return None

            if verify_integrity:
                try:
                    if _file_sha256(dll_path) != cert.get('dll_sha256'):
                        return None
                    if c_path.is_file() and _file_sha256(c_path) != cert.get('c_sha256'):
                        return None
                except OSError:
                    return None

            try:
                compiled = CompiledKernel(spec, dll_path)
            except OSError:
                return None

            entry = CacheEntry(
                key=key,
                entry_dir=target_dir,
                dll_path=dll_path,
                c_path=c_path,
                certificate_path=cert_path,
                certificate=cert,
            )
            handle = VerifiedKernelHandle(spec, entry, compiled)
            if use_memory_cache:
                self._handles[key] = handle
            return handle

    def close_all(self) -> None:
        """Unload all in-process DLL handles (important on Windows before temp cleanup)."""
        with self._lock:
            for handle in self._handles.values():
                handle.close()
            self._handles.clear()


def submit_kernel(
    spec: KernelSpec,
    candidate_c_source: str,
    *,
    cache_dir: str | Path | None = None,
    verification_result: VerificationResult | None = None,
    min_speedup: float = 1.05,
    random_cases: int = 200,
    seed: int = 0x5EED_71E3,
    baseline: Any = None,
) -> CacheEntry:
    """Convenience wrapper around ``Tier3Cache(cache_dir).submit_kernel(...)``."""
    cache = Tier3Cache(cache_dir)
    return cache.submit_kernel(
        spec,
        candidate_c_source,
        verification_result=verification_result,
        min_speedup=min_speedup,
        random_cases=random_cases,
        seed=seed,
        baseline=baseline,
    )


def load_verified_kernel(
    spec: KernelSpec,
    *,
    cache_dir: str | Path | None = None,
    verify_integrity: bool = True,
) -> VerifiedKernelHandle | None:
    """Convenience wrapper around ``Tier3Cache(cache_dir).load_verified_kernel(...)``."""
    cache = Tier3Cache(cache_dir)
    return cache.load_verified_kernel(
        spec,
        use_memory_cache=False,
        verify_integrity=verify_integrity,
    )
