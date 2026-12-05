"""End-to-end tests for RecomPyler Tier 3 Verified Superoptimizer."""
from __future__ import annotations

import time
from pathlib import Path
import pytest

from recompyler.tier3 import (
    AdmissionError,
    DomainConstraint,
    ParamSpec,
    ProofStatus,
    SuperoptSession,
    Tier3Cache,
    VERIFICATION_BOUNDARY,
    VerificationStatus,
    Z3_AVAILABLE,
    check_kernel,
    extract_kernel_spec,
    load_verified_kernel,
    submit_kernel,
    verify_smt_equivalence,
)


# ---------------------------------------------------------------------------
# Reference Python kernels used across tests
# ---------------------------------------------------------------------------

def poly_quad(x: int) -> int:
    """Quadratic polynomial x^2 + 3x + 2."""
    return (x * x) + (3 * x) + 2


def sum_triangular_slow(n: int) -> int:
    """Naive O(N^2) sum of triangular numbers: sum_{i=1..n} sum_{j=1..i} j."""
    total = 0
    for i in range(1, n + 1):
        for j in range(1, i + 1):
            total += j
    return total


def count_newlines_py(data: bytes) -> int:
    """Pure-Python byte-by-byte newline counter."""
    total = 0
    for b in data:
        if b == 10:
            total += 1
    return total


def mandelbrot_iter(cr: float, ci: float, max_iter: int) -> int:
    """Classic Mandelbrot escape-time inner loop."""
    zr = 0.0
    zi = 0.0
    i = 0
    while i < max_iter:
        zr2 = zr * zr
        zi2 = zi * zi
        if zr2 + zi2 > 4.0:
            return i
        zi = 2.0 * zr * zi + ci
        zr = zr2 - zi2 + cr
        i += 1
    return max_iter


# ---------------------------------------------------------------------------
# 1. Spec extraction
# ---------------------------------------------------------------------------

def test_extract_kernel_spec_and_boundary_doc():
    spec = extract_kernel_spec(
        count_newlines_py,
        benchmark_inputs=[(b'hello\nworld\n' * 100,)],
    )
    assert spec.name == 'count_newlines_py'
    assert spec.entry_symbol == 'rc_t3_count_newlines_py'
    assert len(spec.params) == 1
    assert spec.params[0].kind == 'bytes'
    assert spec.return_type == 'i64'
    assert 'const uint8_t* data_ptr, int64_t data_len' in spec.c_prototype
    assert len(spec.bytecode_digest) == 64
    assert spec.ir_summary is not None and len(spec.ir_summary) > 0
    assert 'smt_proved_fragment' in VERIFICATION_BOUNDARY
    assert 'differential_tested_fragment' in VERIFICATION_BOUNDARY


# ---------------------------------------------------------------------------
# 2. Formal SMT proof & rejection of subtly buggy scalar kernels
# ---------------------------------------------------------------------------

@pytest.mark.skipif(not Z3_AVAILABLE, reason='z3 not installed')
def test_smt_proves_equivalent_and_rejects_buggy_and_overflow():
    safe_domain = {'x': DomainConstraint(min_val=-1_000_000, max_val=1_000_000)}
    spec = extract_kernel_spec(poly_quad, domains=safe_domain)

    # Equivalent factored form: (x + 1) * (x + 2)
    c_good = """
    int64_t rc_t3_poly_quad(int64_t x) {
        return (x + 1) * (x + 2);
    }
    """
    smt_ok = verify_smt_equivalence(spec, c_good)
    assert smt_ok.status is ProofStatus.PROVED
    assert smt_ok.counterexample is None

    # Subtly wrong formula: (x + 1) * (x + 3)
    c_wrong = """
    int64_t rc_t3_poly_quad(int64_t x) {
        return (x + 1) * (x + 3);
    }
    """
    vr_wrong = check_kernel(spec, c_wrong, min_speedup=0.0)
    assert not vr_wrong.passed
    assert vr_wrong.status is VerificationStatus.FAILED_SMT
    assert vr_wrong.smt.status is ProofStatus.COUNTEREXAMPLE
    assert vr_wrong.smt.counterexample is not None
    cex_x = vr_wrong.smt.counterexample['x']
    assert poly_quad(cex_x) != (cex_x + 1) * (cex_x + 3)

    # Signed int64 overflow UB caught by Z3 when domain allows large x
    wide_spec = extract_kernel_spec(
        poly_quad,
        domains={'x': DomainConstraint(min_val=-5_000_000_000, max_val=5_000_000_000)},
    )
    # Candidate computes (x * x) + (3 * x) + 2 directly, which overflows int64 for |x| > 3.03e9,
    # whereas if we test a shift/overflow bug like (x << 1) on negative x:
    def double_val(x: int) -> int:
        return x + x

    dbl_spec = extract_kernel_spec(
        double_val,
        domains={'x': DomainConstraint(min_val=-1000, max_val=1000)},
    )
    c_ub_shift = """
    int64_t rc_t3_double_val(int64_t x) {
        return x << 1;
    }
    """
    smt_ub = verify_smt_equivalence(dbl_spec, c_ub_shift)
    assert smt_ub.status is ProofStatus.COUNTEREXAMPLE
    assert smt_ub.counterexample is not None
    assert smt_ub.counterexample['x'] < 0
    assert 'overflow/UB' in smt_ub.reason


def test_rejects_compile_error_and_off_by_one_and_simd_tail_bug():
    spec = extract_kernel_spec(
        count_newlines_py,
        benchmark_inputs=[(b'abc\ndef\n' * 500,)],
    )

    # 1. Syntax / compile error
    c_syntax = """
    int64_t rc_t3_count_newlines_py(const uint8_t* data_ptr, int64_t data_len) {
        return missing_symbol_xyz
    }
    """
    vr_comp = check_kernel(spec, c_syntax)
    assert not vr_comp.passed
    assert vr_comp.status is VerificationStatus.COMPILE_ERROR
    assert len(vr_comp.diagnostics) > 0

    # 2. Off-by-one bug: skips the last byte
    c_off_by_one = """
    int64_t rc_t3_count_newlines_py(const uint8_t* data_ptr, int64_t data_len) {
        int64_t c = 0;
        for (int64_t i = 0; i + 1 < data_len; ++i) {
            if (data_ptr[i] == 10) c++;
        }
        return c;
    }
    """
    vr_obo = check_kernel(spec, c_off_by_one)
    assert not vr_obo.passed
    assert vr_obo.status is VerificationStatus.FAILED_DIFFERENTIAL
    assert vr_obo.diff_failure is not None
    assert vr_obo.diff_failure.case_kind == 'boundary'

    # 3. Missing SIMD tail: only processes full 32-byte chunks
    c_missing_tail = """
    int64_t rc_t3_count_newlines_py(const uint8_t* data_ptr, int64_t data_len) {
        int64_t c = 0;
        int64_t chunks = data_len & ~((int64_t)31);
        for (int64_t i = 0; i < chunks; ++i) {
            if (data_ptr[i] == 10) c++;
        }
        return c;
    }
    """
    vr_tail = check_kernel(spec, c_missing_tail)
    assert not vr_tail.passed
    assert vr_tail.status is VerificationStatus.FAILED_DIFFERENTIAL


def test_rejects_slow_kernel_below_speedup_gate():
    spec = extract_kernel_spec(
        poly_quad,
        domains={'x': DomainConstraint(min_val=-1000, max_val=1000)},
        benchmark_inputs=[(42,), (-17,)],
    )
    # Semantically correct but intentionally wastes time in a volatile loop
    c_slow = """
    int64_t rc_t3_poly_quad(int64_t x) {
        volatile int64_t sink = 0;
        for (int i = 0; i < 50000; ++i) { sink += i; }
        return (x * x) + (3 * x) + 2;
    }
    """
    vr = check_kernel(spec, c_slow, min_speedup=1.2)
    assert not vr.passed
    assert vr.status is VerificationStatus.FAILED_SPEEDUP
    assert vr.benchmark is not None
    assert vr.benchmark.speedup < 1.2


# ---------------------------------------------------------------------------
# 3. Accepting & caching genuinely faster C/SIMD kernels
# ---------------------------------------------------------------------------

def test_algorithmic_rewrite_triangular_and_persistent_cache(tmp_path: Path):
    spec = extract_kernel_spec(
        sum_triangular_slow,
        domains={'n': DomainConstraint(min_val=0, max_val=300)},
        benchmark_inputs=[(200,), (250,)],
    )

    # O(N^2) -> O(1) closed-form rewrite: n*(n+1)*(n+2)/6
    c_closed_form = """
    int64_t rc_t3_sum_triangular_slow(int64_t n) {
        if (n <= 0) return 0;
        return (n * (n + 1) * (n + 2)) / 6;
    }
    """
    vr = check_kernel(spec, c_closed_form, min_speedup=10.0)
    assert vr.passed, vr.feedback_summary()
    assert vr.benchmark is not None
    assert vr.benchmark.speedup >= 10.0

    # Submit to persistent cache & verify reload latency + integrity
    cache_dir = tmp_path / 'tier3_cache'
    entry = submit_kernel(spec, c_closed_form, cache_dir=cache_dir, verification_result=vr)
    assert entry.dll_path.is_file()
    assert entry.c_path.is_file()
    assert entry.certificate_path.is_file()

    # Refuses unverified / failing submission
    with pytest.raises(AdmissionError):
        submit_kernel(
            spec,
            'int64_t rc_t3_sum_triangular_slow(int64_t n) { return n; }',
            cache_dir=cache_dir,
        )

    # Cold disk load
    t0 = time.perf_counter()
    handle = load_verified_kernel(spec, cache_dir=cache_dir)
    cold_load_ms = (time.perf_counter() - t0) * 1000.0
    assert handle is not None
    try:
        for n in (0, 1, 2, 10, 100, 250):
            assert handle(n) == sum_triangular_slow(n)
        assert handle.certificate['verification']['status'] == 'passed'
    finally:
        handle.close()

    # Warm in-process cache lookup (<1 ms)
    cache = Tier3Cache(cache_dir)
    try:
        h1 = cache.load_verified_kernel(spec)
        assert h1 is not None
        t1 = time.perf_counter()
        h2 = cache.load_verified_kernel(spec)
        warm_load_ms = (time.perf_counter() - t1) * 1000.0
        assert h2 is h1
        assert warm_load_ms < 1.0
    finally:
        cache.close_all()

    # Tamper detection: corrupt a byte in the cached DLL
    raw = bytearray(entry.dll_path.read_bytes())
    raw[-1] ^= 0xFF
    entry.dll_path.write_bytes(bytes(raw))
    assert load_verified_kernel(spec, cache_dir=cache_dir) is None


def test_simd_avx2_ascii_newline_scanner_speedup(tmp_path: Path):
    big_buf = (b'the quick brown fox\njumps over the lazy dog\n1234567890\n') * 300
    spec = extract_kernel_spec(
        count_newlines_py,
        benchmark_inputs=[(big_buf,)],
    )

    # AVX2 SIMD scanner with exact scalar tail for unaligned lengths
    c_avx2 = """
    #include <immintrin.h>
    #ifdef _MSC_VER
    #include <intrin.h>
    static inline int64_t popcnt32(uint32_t x) { return (int64_t)__popcnt(x); }
    #else
    static inline int64_t popcnt32(uint32_t x) { return (int64_t)__builtin_popcount(x); }
    #endif

    int64_t rc_t3_count_newlines_py(const uint8_t* data_ptr, int64_t data_len) {
        int64_t count = 0;
        int64_t i = 0;
        if (data_len >= 32) {
            __m256i target = _mm256_set1_epi8(10);
            for (; i + 32 <= data_len; i += 32) {
                __m256i chunk = _mm256_loadu_si256((const __m256i*)(data_ptr + i));
                __m256i cmp = _mm256_cmpeq_epi8(chunk, target);
                uint32_t mask = (uint32_t)_mm256_movemask_epi8(cmp);
                count += popcnt32(mask);
            }
        }
        for (; i < data_len; ++i) {
            if (data_ptr[i] == 10) count++;
        }
        return count;
    }
    """
    vr = check_kernel(spec, c_avx2, min_speedup=10.0)
    assert vr.passed, vr.feedback_summary()
    assert vr.benchmark is not None
    assert vr.benchmark.speedup >= 10.0

    cache = Tier3Cache(tmp_path / 'simd_cache')
    try:
        cache.submit_kernel(spec, c_avx2, verification_result=vr)
        handle = cache.load_verified_kernel(spec)
        assert handle is not None
        assert handle(big_buf) == count_newlines_py(big_buf)
        assert handle(b'') == 0
        assert handle(b'\n') == 1
        assert handle(b'x' * 31 + b'\n' + b'\n') == 2
    finally:
        cache.close_all()


def test_mandelbrot_inner_loop_fp_speedup():
    spec = extract_kernel_spec(
        mandelbrot_iter,
        domains={
            'cr': DomainConstraint(min_val=-2.5, max_val=1.5),
            'ci': DomainConstraint(min_val=-2.0, max_val=2.0),
            'max_iter': DomainConstraint(min_val=0, max_val=500),
        },
        benchmark_inputs=[
            (-0.743643887037151, 0.13182590420533, 400),
            (-0.1, 0.65, 400),
            (0.0, 0.0, 400),
        ],
    )

    c_mandel = """
    int64_t rc_t3_mandelbrot_iter(double cr, double ci, int64_t max_iter) {
        double zr = 0.0, zi = 0.0;
        for (int64_t i = 0; i < max_iter; ++i) {
            double zr2 = zr * zr;
            double zi2 = zi * zi;
            if (zr2 + zi2 > 4.0) return i;
            zi = 2.0 * zr * zi + ci;
            zr = zr2 - zi2 + cr;
        }
        return max_iter;
    }
    """
    vr = check_kernel(spec, c_mandel, min_speedup=5.0)
    assert vr.passed, vr.feedback_summary()
    assert vr.benchmark is not None
    assert vr.benchmark.speedup >= 5.0


# ---------------------------------------------------------------------------
# 4. Full SuperoptSession propose -> check -> revise -> submit -> reload
# ---------------------------------------------------------------------------

def test_superopt_session_propose_check_revise_submit_reload(tmp_path: Path):
    spec = extract_kernel_spec(
        sum_triangular_slow,
        domains={'n': DomainConstraint(min_val=0, max_val=300)},
        benchmark_inputs=[(200,)],
    )

    candidates = [
        # Attempt 1: compile error
        'int64_t rc_t3_sum_triangular_slow(int64_t n) { return oops_undef; }',
        # Attempt 2: off-by-one bug
        'int64_t rc_t3_sum_triangular_slow(int64_t n) { return (n * (n + 1) * (n + 1)) / 6; }',
        # Attempt 3: correct O(1) closed form
        'int64_t rc_t3_sum_triangular_slow(int64_t n) { return n <= 0 ? 0 : (n * (n + 1) * (n + 2)) / 6; }',
    ]

    seen_feedback: list[str] = []

    def mock_proposer(_spec, history):
        if history:
            seen_feedback.append(history[-1].feedback)
        idx = len(history)
        return candidates[idx] if idx < len(candidates) else None

    cache_dir = tmp_path / 'session_cache'
    session = SuperoptSession(
        spec,
        cache_dir=cache_dir,
        min_speedup=5.0,
        target_speedup=10.0,
        max_attempts=5,
    )
    outcome = session.run(mock_proposer)

    assert outcome.accepted
    assert len(outcome.attempts) == 3
    assert outcome.attempts[0].result.status is VerificationStatus.COMPILE_ERROR
    assert outcome.attempts[1].result.status is VerificationStatus.FAILED_DIFFERENTIAL
    assert outcome.attempts[2].result.status is VerificationStatus.PASSED
    assert outcome.best_attempt is outcome.attempts[2]
    assert outcome.cache_entry is not None
    assert 'COMPILE_ERROR' in seen_feedback[0]
    assert 'FAILED_DIFFERENTIAL' in seen_feedback[1]

    # Prompt context formatter works for LLM integration
    ctx = session.build_prompt_context()
    assert 'rc_t3_sum_triangular_slow' in ctx
    assert 'Attempt 1:' in ctx

    # Reload from persistent cache with zero verification cost
    handle = load_verified_kernel(spec, cache_dir=cache_dir)
    assert handle is not None
    try:
        assert handle(200) == sum_triangular_slow(200)
        assert handle(0) == 0
    finally:
        handle.close()
        session.cache.close_all()
