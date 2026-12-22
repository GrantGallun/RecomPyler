# Live source invalidation on Windows

December 17, 2026

## What gets reused

An automatic session checks the main script, active project helpers and the import decisions used for that job. A clean Windows notification lets the [shared source guard](../src/recompyler/_source_guard.py) answer from a pending request. It can skip source reads, source hashing, per-file journal queries and directory enumeration. This saves work before dispatch. It does not remove the cost of executing a job or importing a helper.

The [native adapter](../src/recompyler/ir/_source_watch.h) opens a local NTFS object for a one-shot read and handle caching oplock. The open reserves the request atomically to avoid an ordinary handle blocking an editor's replacement. Conflicting operations signal the event. A thread-pool callback closes the handle without entering Python, including while the session waits for input. The consumer checks the request directly, so delayed callbacks cannot extend validity. Teardown drains the callback and waits for any pending I/O before releasing its storage.

- Subscribe before the first read and check again afterward. The journal version, when available, also brackets that read. An event discards the old version. A session can rearm only around a fresh comparison with the analyzed bytes. A changed script or helper takes the existing child-process route. Restoring the analyzed bytes permits reuse.
- A separate directory subscription covers both present and absent local imports. A directory change rechecks the chosen loader, origin and package status. A same-named subdirectory can gain an initializer without changing its parent, so that case repeats resolution. Unrelated directory entries need no new digest of unchanged sources.
- [Offline tuning](../src/recompyler/_run_tuning.py) covers the main script from training onward and distinct absolute source inputs from the selected manifest before comparisons. A broken active subscription invalidates the timing interval, even after an edit and undo. Unmonitored sources get endpoint checks, which cannot detect every transient edit. The original manifest, generated packs, stdout and generation checks still apply.
- Each consumer limits file subscriptions to 32. The session can hold one additional directory subscription. Other inputs still get content checks. Unsupported paths, unavailable notifications and audit hooks use the existing version or byte checks as applicable. The native path declines reparse traversal. No watcher, trust bit or OS version authorizes a future process. Fresh launches retain their existing source, ABI and protected cache validation.

This is a job-boundary check. It does not freeze the filesystem during execution, hot-reload arbitrary modules, or supervise writes after the process exits. Explicit session modes keep their existing semantics. Suspending the whole process can delay a conflicting operation until the native callback runs.

## Results

The median time to select a route for an unchanged one-file job fell from 54.681 to 0.585 microseconds on D (content fallback) and from 33.092 to 0.577 microseconds on C (journal available). Both won 20 of 20 alternating process pairs. Each process used the median of seven batches of 500 decisions. These timings exclude subscription setup.

Full `session --state auto` measurements include process startup, registration, output and shutdown. Each cell gives the median of 12 runs in milliseconds after an untimed route check. Old and new ran in alternating order. Every stdout matched the reference interpreter.

| Drive | Script | Jobs | Previous | Events | Faster pairs |
| --- | --- | ---: | ---: | ---: | ---: |
| D | Small arithmetic | 1 | 31.605 | 31.251 | 4/12 |
| D | Small arithmetic | 300 | 61.704 | 38.641 | 12/12 |
| D | Local helper | 1 | 56.976 | 55.427 | 7/12 |
| D | Local helper | 300 | 235.114 | 200.940 | 12/12 |
| D | 70 KiB of comments and a print | 300 | 137.539 | 42.134 | 12/12 |
| C | Small arithmetic | 1 | 31.813 | 31.241 | 6/12 |
| C | Small arithmetic | 300 | 53.926 | 39.779 | 12/12 |
| C | Local helper | 1 | 56.500 | 58.377 | 4/12 |
| C | Local helper | 300 | 236.681 | 213.019 | 12/12 |
| C | 70 KiB of comments and a print | 300 | 60.183 | 43.062 | 12/12 |

The comment-heavy case isolates sensitivity to the number of bytes rehashed. The larger savings on D are consistent with replacing a full read. Single jobs showed no consistent improvement. The helper still has to execute on each job.

Controls outside automatic routing were mixed. In 12 later process launches without statistics, the package workload went from 29.824 to 30.644 ms for 4,000 calls and from 75.047 to 72.516 ms for 400,000. Main-module equivalents went from 27.679 to 27.006 and 72.541 to 74.394 ms. The 24-function package went from 43.252 to 42.616 ms. In the 20-pair call probe, indexing a 16,384-element tuple moved from 218.8 to 216.8 ns while a list rose from 1,812.2 to 1,887.2 ns. Native hit counts matched. These controls do not establish a general change in execution speed.

## Reproduction and checks

The portable comparison uses the prior build in `.cache/osreuse/final` and the new one in `.cache/events/final`. Evidence and probe drivers are in `.cache/events`. Run `steady.py`, `e2e.py` and `compare.py 2 quiet 12` sequentially with Python. These are local measurements. They include filesystem and host load, and do not count hardware instructions.

- The debug allocator run passed 1,272 tests and 20 subtests with one existing deprecation warning. The seven optional skips passed in a separate 317-test tracking run. The CLI group passed 106 and the typed tier passed 108. These groups overlap. The D drive subset passed 65 with two journal-specific skips.
- The [live tests](../tests/test_session_file_events.py) exercise parent replacement, hard links, edit bursts, concurrent registration and replacement, deletion, writes before close, writable mappings, package shadowing and new local imports. The [guard tests](../tests/test_source_guard.py) force breaks during the initial read and rearm, including a stale version. [Calibration tests](../tests/test_tuning_source_events.py) exercise changes to the manifest, application, imported source and generated pack.
- On each drive the packaged runtime detected 100 of 100 same-length edits with original timestamps. Live jobs returned 5 then 8 for both script and helper changes with normal bytecode caching. The adapter stress probe created 1,800 subscriptions per drive, returned to 116 process handles and completed another 500 concurrent atomic replacements per drive.
- All 159 output hashes matched, with no difference from the prior build in 168 recorded function results or 114 focused checks. Two isolated compilation probes each lowered and emitted 6 functions initially, 0 after relocation, 2 after a dependency edit and 0 after reverting. The portable archive passed CRC checks for all 1,668 entries. The adapter and relevant Python files matched the working sources.
