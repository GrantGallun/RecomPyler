"""Lemma-style iterative generate-and-verify superoptimization harness.

``SuperoptSession`` wraps the Trusted Admission Gate (``check_kernel``) and the
persistent Tier 3 cache (``submit_kernel``) into a clean tool surface that any
LLM agent or deterministic search strategy can drive via a pluggable ``proposer``
callback.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .cache import CacheEntry, Tier3Cache
from .spec import KernelSpec
from .verifier import (
    CompilerInfo,
    VerificationResult,
    check_kernel,
)


@dataclass(frozen=True)
class SuperoptAttempt:
    """Record of one propose -> verify iteration."""

    index: int
    c_source: str
    result: VerificationResult
    feedback: str

    @property
    def passed(self) -> bool:
        return self.result.passed

    @property
    def speedup(self) -> float:
        if self.result.benchmark is None:
            return 0.0
        return self.result.benchmark.speedup


@dataclass(frozen=True)
class SuperoptOutcome:
    """Final outcome of a ``SuperoptSession.run(...)`` invocation."""

    accepted: bool
    best_attempt: SuperoptAttempt | None
    cache_entry: CacheEntry | None
    attempts: tuple[SuperoptAttempt, ...]


ProposerFn = Callable[[KernelSpec, tuple[SuperoptAttempt, ...]], str | None]


class SuperoptSession:
    """Iterative propose -> check -> revise -> submit harness for a ``KernelSpec``."""

    def __init__(
        self,
        spec: KernelSpec,
        *,
        cache: Tier3Cache | None = None,
        cache_dir: str | Path | None = None,
        min_speedup: float = 1.05,
        target_speedup: float | None = None,
        max_attempts: int = 8,
        random_cases: int = 200,
        seed: int = 0x5EED_71E3,
        baseline: Callable[..., Any] | None = None,
        compiler: CompilerInfo | None = None,
    ) -> None:
        self.spec = spec
        self.cache = cache or Tier3Cache(cache_dir, compiler=compiler)
        self.min_speedup = min_speedup
        self.target_speedup = target_speedup
        self.max_attempts = max_attempts
        self.random_cases = random_cases
        self.seed = seed
        self.baseline = baseline
        self.history: list[SuperoptAttempt] = []
        self._best: SuperoptAttempt | None = None
        self._last_verified: dict[str, VerificationResult] = {}

    def check_kernel(self, candidate_c_source: str) -> VerificationResult:
        """Tool: compile, formally/differentially verify, and benchmark a candidate."""
        vr = check_kernel(
            self.spec,
            candidate_c_source,
            min_speedup=self.min_speedup,
            random_cases=self.random_cases,
            seed=self.seed,
            baseline=self.baseline,
            compiler=self.cache.compiler,
            keep_compiled=False,
        )
        attempt = SuperoptAttempt(
            index=len(self.history) + 1,
            c_source=candidate_c_source,
            result=vr,
            feedback=vr.feedback_summary(),
        )
        self.history.append(attempt)
        if vr.passed:
            self._last_verified[candidate_c_source] = vr
            if self._best is None or attempt.speedup > self._best.speedup:
                self._best = attempt
        return vr

    def submit_kernel(self, candidate_c_source: str) -> CacheEntry:
        """Tool: admit a verified candidate into the persistent Tier 3 cache."""
        vr = self._last_verified.get(candidate_c_source)
        return self.cache.submit_kernel(
            self.spec,
            candidate_c_source,
            verification_result=vr,
            min_speedup=self.min_speedup,
            random_cases=self.random_cases,
            seed=self.seed,
            baseline=self.baseline,
        )

    def build_prompt_context(self) -> str:
        """Format the spec, C ABI, IR summary, and attempt history for an LLM proposer."""
        lines = [
            f'Kernel: {self.spec.name}',
            f'Required C prototype: {self.spec.c_prototype}',
            f'Target min_speedup: {self.min_speedup:.2f}x',
        ]
        if self.spec.description:
            lines.append(f'Description: {self.spec.description}')
        if self.spec.source_code:
            lines.append('Python reference:\n' + self.spec.source_code.strip())
        if self.spec.ir_summary:
            lines.append('IR summary:\n' + self.spec.ir_summary.strip())
        if self.history:
            lines.append('Previous attempts:')
            for att in self.history:
                lines.append(f'  Attempt {att.index}: {att.feedback}')
        return '\n\n'.join(lines)

    def run(
        self,
        proposer: ProposerFn,
        *,
        auto_submit: bool = True,
    ) -> SuperoptOutcome:
        """Drive the propose -> check -> revise loop and optionally submit the best kernel."""
        for _ in range(self.max_attempts):
            candidate = proposer(self.spec, tuple(self.history))
            if candidate is None:
                break
            vr = self.check_kernel(candidate)
            if (
                vr.passed
                and self.target_speedup is not None
                and vr.benchmark is not None
                and vr.benchmark.speedup >= self.target_speedup
            ):
                break

        entry: CacheEntry | None = None
        if auto_submit and self._best is not None:
            entry = self.submit_kernel(self._best.c_source)

        return SuperoptOutcome(
            accepted=self._best is not None,
            best_attempt=self._best,
            cache_entry=entry,
            attempts=tuple(self.history),
        )
