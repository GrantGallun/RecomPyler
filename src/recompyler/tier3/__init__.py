"""RecomPyler Tier 3 Verified Superoptimizer (Lemma-inspired generate-and-verify).

Public API:
- Spec extraction: ``KernelSpec``, ``ParamSpec``, ``DomainConstraint``, ``extract_kernel_spec``
- Trusted Admission Gate: ``check_kernel``, ``compile_c_kernel``, ``verify_smt_equivalence``,
  ``run_differential_tests``, ``benchmark_kernel``, ``VERIFICATION_BOUNDARY``
- Persistent verified cache: ``Tier3Cache``, ``submit_kernel``, ``load_verified_kernel``
- Superoptimization loop: ``SuperoptSession``, ``SuperoptAttempt``, ``SuperoptOutcome``
"""
from .cache import (
    CACHE_SCHEMA_VERSION,
    AdmissionError,
    CacheEntry,
    Tier3Cache,
    VerifiedKernelHandle,
    compute_cache_key,
    default_cache_dir,
    load_verified_kernel,
    submit_kernel,
)
from .loop import (
    ProposerFn,
    SuperoptAttempt,
    SuperoptOutcome,
    SuperoptSession,
)
from .spec import (
    ALL_PARAM_TYPES,
    BUFFER_TYPES,
    SCALAR_TYPES,
    DomainConstraint,
    KernelSpec,
    ParamSpec,
    compute_bytecode_digest,
    extract_kernel_spec,
)
from .verifier import (
    VERIFICATION_BOUNDARY,
    Z3_AVAILABLE,
    Z3_VERSION,
    BenchmarkResult,
    CompiledKernel,
    CompilerInfo,
    DifferentialFailure,
    ProofStatus,
    SMTProofResult,
    VerificationResult,
    VerificationStatus,
    benchmark_kernel,
    check_kernel,
    compile_c_kernel,
    discover_compiler,
    run_differential_tests,
    verify_smt_equivalence,
)

__all__ = [
    'ALL_PARAM_TYPES',
    'AdmissionError',
    'BUFFER_TYPES',
    'BenchmarkResult',
    'CACHE_SCHEMA_VERSION',
    'CacheEntry',
    'CompiledKernel',
    'CompilerInfo',
    'DifferentialFailure',
    'DomainConstraint',
    'KernelSpec',
    'ParamSpec',
    'ProofStatus',
    'ProposerFn',
    'SCALAR_TYPES',
    'SMTProofResult',
    'SuperoptAttempt',
    'SuperoptOutcome',
    'SuperoptSession',
    'Tier3Cache',
    'VERIFICATION_BOUNDARY',
    'VerificationResult',
    'VerificationStatus',
    'VerifiedKernelHandle',
    'Z3_AVAILABLE',
    'Z3_VERSION',
    'benchmark_kernel',
    'check_kernel',
    'compile_c_kernel',
    'compute_bytecode_digest',
    'compute_cache_key',
    'default_cache_dir',
    'discover_compiler',
    'extract_kernel_spec',
    'load_verified_kernel',
    'run_differential_tests',
    'submit_kernel',
    'verify_smt_equivalence',
]
