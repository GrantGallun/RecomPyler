# Heap Index Optimization Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox syntax for tracking.

**Goal:** Safely remove internal heap negative-index adjustments and provide reproducible tools and measurements.

**Architecture:** Keep physical heap access proof separate from Python logical indexing. Develop the compiler change and developer tools on independent branches, review both, then freeze an integrated candidate for serialized correctness, assembly and matched C comparisons.

**Tech Stack:** Python, NumPy/Numba, pytest, LLVM disassembly, existing matched C ports.

**Spec:** `docs/superpowers/specs/2026-11-11-heap-index.md`

## Global Constraints

- Baseline integration `3f0370d` (product `0d2c3d3`); no silent baseline substitution.
- Preserve Python negative indices, nullable handles, failure/retry behavior, aliases and overflow safeguards.
- No global tool/package changes, pushes, or modification of the user's working checkout.
- Keep old evidence immutable; retain raw new measurements and output/mode checks.
- Serialize CPU-heavy tests, compilation and timing. Attribute instrumented results separately.

## Review Focus

- Negative user list/string indices and slices must normalize before physical indexing.
- Null/unbound handles and failed allocation must exit before any physical access.
- Heap growth/retry must not duplicate effects; alias identity and rollback must survive.
- Unsigned casts must not alter signed arithmetic, sentinel tests or intermediate offsets.
- Tools must handle missing binaries/tools, unsupported engines, ambiguous symbols and mixed provenance explicitly.

## Tasks

### 1. Compiler and regressions (integration_wave2)

**Files:** `src/recompyler/heap.py`, focused `tests/` additions as justified by existing conventions.

- [ ] Inspect all transformed access sites; record the invariant and scope.
- [ ] Write and run a failing structural regression and behavioral edge cases.
- [ ] Implement narrowly at physical accesses; run focused cases and complete compiler suite.
- [ ] Independently review safety and quality; commit the tested source.

### 2. Repository development tools (combined_review_wave2)

**Files:** a small repository `tools/` CLI, documentation and isolated tool tests, following existing layout.

- [ ] Add lossless differ, assembly inspection and C source/build provenance commands.
- [ ] Add explicit-path phase attribution and named regression case invocation.
- [ ] Test real CLI behavior and error cases; document portable example commands.
- [ ] Independently review and commit the tools.

### 3. Current-version and C comparison (study_wave2 + root)

**Files:** new external `wave5-study/` frozen harness/evidence and committed `docs/studies/` report.

- [ ] Freeze current baseline and protocol before timing; retain exact source/native dependency hashes.
- [ ] Integrate and freeze candidate after correctness and review; align actual source bytes.
- [ ] Inspect baseline and candidate actual AOT assembly and unchanged C assembly.
- [ ] Run paired workloads, verify checks and native modes, compare all samples and phase attribution.
- [ ] Report gains/regressions with timing boundaries and remaining C gap; archive compact evidence.

### 4. Final integration (root)

- [ ] Obtain whole-branch review and address actionable findings.
- [ ] Verify clean integration, source/evidence hashes and final recorded test results.
- [ ] Safely update only the original repository's local integration ref; assert user checkout/index unchanged.
- [ ] Deliver measured outcome and reusable tool/report links, with no unsupported optimality claims.
