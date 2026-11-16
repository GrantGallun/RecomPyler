# S94 measured default selection

Use the canonical `recompyler.ir.frameless.prepare_frameless` candidate; no
private emitter, frame binder, argument capture, owner heuristic or saved-slot
fallback. The benchmark driver supplies a deterministic replayable workload.
General application calls are not replayed by import-time delivery.

1. Profile the TRAIN manifest through the shared actual-function collector.
   Retain weak function/code identities and call counts only. Minimum hotness is
   the delivery policy's 100 calls. Never profile or tune on held-out programs.
2. Compile each hot candidate with counting enabled; compare the complete typed
   workload digest and require an actual native hit. Close that handle.
3. Prepare the ordinary candidate. Its function/code must remain the exact
   profiled identity. Alternate full-workload Python/native measurements under
   this run's TIMING.lock. Reject inactive handles, invalid times, changed code,
   digest mismatches, ties and slower candidates. Counting is disabled in timing.
4. Retain winning ordinary candidates only, install the complete set, compare
   the complete workload digest again and report actual live installations.
   A failed check closes every handle and fails selection; it never emits a
   successful receipt. Each candidate and the final set are restorable.
5. Keep S82 self-host and all21 S84 groups green before accepting installation.
   The shared fresh-process harness includes startup/imports/preparation/exit in
   the headline; training/component time cannot replace that whole-set result.
   Record CPython JIT-off/on and available PyPy on the fixed19-program manifest.

Receipt scope is the current candidate machine-code owner in this process.
Never transplant its measured times to newly generated bodies or expose a raw
address as persistent evidence. Persistent frameless artifact delivery requires
canonical relocatable-object provenance before it can reuse measurements.
