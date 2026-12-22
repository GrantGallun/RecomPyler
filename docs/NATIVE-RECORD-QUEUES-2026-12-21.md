# Ordered removal and inherited methods in private record programs

December 21, 2026 · Windows x64 · Queue65 from [Admit64](NATIVE-ADMISSION-2026-12-21.md)

## Mechanism

[Source planning](../tools/_native_run.py) uses the existing syntax walk to spot potential zero-argument list construction and removal sites. The [record graph compiler](../src/recompyler/_native_graphs.py) keeps the two-word descriptor for append-only lists. When removal is possible it stores a mask and head alongside the length and base. Subscripts, indexed stores, iteration, appends and removals use the same logical position mapping.

A zero-capacity list starts with mask −1. The first append allocates one word. On growth the compiler copies the live references in logical order and resets the head. Each alias still addresses the original descriptor. A drained block keeps its capacity. Removing the first element advances the head in constant time. Other removals shift the suffix forward, including across the wrap. The search and shift loops consume the existing execution budget. List iteration reloads the descriptor at each step, so mutations affect subsequent visits as in Python.

Only private records and None are elements here. The record proof excludes custom equality, finalizers and arbitrary base classes, so matching by identity implements the first equal item rule. A missing match, out-of-range index, wrong receiver or exhausted budget exits before output. The original program can then produce its own result or exception. Subclasses of list in this path have a single direct base, a pass-only body, no decoration, no type parameters and no class keywords. Overridden behavior stays outside the proof.

Two-argument super calls use the existing single-inheritance lookup after checking that the receiver belongs to the declared class hierarchy. An empty root initializer is allowed. Calls on a parent still use the original receiver. There are no new bytecodes or native helpers. The ordinary execution policy and training eligibility are unchanged.

## Verification

The [42 queue tests](../tests/test_native_record_queues.py) cover wrapped growth, duplicate and null entries, aliases, mutation during iteration, inherited initialization, a user method named pop, failing operations, subclass limits and more than one million drain/refill cycles. The [160 generated programs](../.cache/queue65/cases.py) matched stock output on fresh and isolated native launches. These include 64 mixed-operation variants with wrapped indices, mid-queue removal, duplicates and polymorphic method calls. [Plan comparisons](../.cache/queue65/payloads.log) found no changed payload or refusal among pinned sources containing classes and attribute accesses.

The [Queue65 archive](../.cache/queue65/final/recompyler-0.2.0-win-amd64.zip) SHA-256 is `dacd9a31a39e7c7a9ca4f708caec4bd2796287a5b57cd68cffbe8982814ebdea`. The archive matched its extraction, [311 shared inputs and the test](../.cache/queue65/applied.log) matched the verified stage, and the three generated files retained the Admit64 hashes. Both the [isolated suite](../.cache/queue65/stage.log) and the [shared suite](../.cache/queue65/shared.log) passed 1,579 tests.

## Whole-process results

The [four new programs](../.cache/queue65/examples.py) used a Python child in every Admit64 worker round. On Queue65 each had one child, one native compilation and three resident reuses. The [process comparison](../.cache/queue65/timing.json) used explicit native execution on both releases, fresh cache roots and a second launch from each root. It rotated stock Python, bundled Python and both release launchers. In all 32 pairs Queue65 beat Admit64 on both foreground phases. The table shows medians in milliseconds over eight rounds. The last column sums both launches and their descendant work before taking the median.

| Program | Stock fresh / repeat | Bundled | Admit64 | Queue65 | Both including drain, Admit64 → Queue65 |
|---|---:|---:|---:|---:|---:|
| Front rotation and inherited method | 23.21 / 22.91 | 21.18 / 21.19 | 32.40 / 28.24 | 21.22 / 5.67 | 355.11 → 26.91 |
| Indexed selection and removal | 15.09 / 14.69 | 13.38 / 13.12 | 25.59 / 16.93 | 20.22 / 5.04 | 250.62 → 25.31 |
| Duplicates and nulls | 14.70 / 14.35 | 12.90 / 12.71 | 26.24 / 15.60 | 19.84 / 4.54 | 216.14 → 24.49 |
| Growth and iteration | 15.71 / 15.33 | 14.34 / 13.85 | 26.14 / 20.42 | 19.74 / 4.91 | 319.06 → 24.68 |

Stock won cold on the last three. The large reduction in drain occurs because the explicit native runs avoid the ordinary training path. In a separate [ordinary comparison](../.cache/queue65/ordinary.json) with two rounds, Queue65 still spent 175–299 ms draining. Foreground repeat medians were slower on three programs and close on the fourth. These few observations do not support a benefit on ordinary launches. Controls also varied. In the eight-round comparison Richards repeated in 7.48 ms against 7.26 ms previously. Its plan bytes are unchanged.

The [post-integration comparison](../.cache/queue65/summarize.log) repeated the same nine programs for four rounds. The four new cases won all 16 pairs against Admit64 in each foreground phase. Queue65 repeated in 5.73, 5.11, 4.60 and 4.97 ms in table order.

## Remaining coverage

The [serial audit](../.cache/queue65/audit.log) matched 477 outputs, 168 function records and 114 checks. All [37 opcode controls](../.cache/queue65/opcodes.log) retained reuse. The pinned worker total remains **156/159**. The four queue programs are independent of this panel.

[DeltaBlue profiles](../.cache/queue65/trace.json) at sizes 5, 20, 100 and 155 matched separate stock executions. In the original size 100 run the collection received 11,715 appends, 6,105 front pops and 20 removals by value. Of 257,125 Python calls within the fixture, 156,925 had a self receiver whose class differed from the declaring class. BinaryConstraint.output had 68,585 calls from ten source lines. Plan.execute called three implementations of execute a total of 60,800 times. The profile recorded no reentry into an active function on any of the four inputs. Counts measure frequency. They cannot establish time spent or exclude recursion on other paths.

The staged [first-refusal trace](../.cache/queue65/initial.log) reaches Strength class attributes. The planner also rejects classmethod decorations before expansion. Further requirements include ordered class constants, global rebinding, mixed integer and floating fields, string formatting and indexed lookup. Preserve guards on every unresolved operation. Meteor and Widgets still need import proofs and additional collection semantics.

## Next experiment

[Repeated-site compilation](../.cache/queue65/expansion.log) on independent sources showed 52 additional instructions per polymorphic call and reduction, and 82 per pop and append pair. Scalar storage stayed flat at 40 and 42 slots respectively. At 96 and 48 sites the examples exceeded the 4,096 instruction limit. The next experiment should share a method body across non-overlapping call sites with the same argument kinds and binding environment. Verify argument order, nested calls, missing locals, return shape, changes to global bindings and replay before output. Compare code size and whole-process time with ordinary inlining. Dynamic frequency alone cannot justify added call overhead.
