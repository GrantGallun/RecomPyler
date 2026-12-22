# Membership and dictionary keys in closed frames

December 20, 2026. Isolated candidate following [checked integer results](NATIVE-INTEGER-FACTS-2026-12-20.md). TrainReach is still the verified release.

## Why the compiler declined

A dictionary lookup could reuse a known integer key in the program compiler. Testing membership of that same key always built a conditional runtime value. That form only works as an immediate branch in a dynamic loop. A closed program returning the boolean, printing it or branching without a dynamic loop could lose its entire plan.

The [candidate](../.cache/publishcost/membership.patch) shares one word resolver between arithmetic, comparisons, key construction and lookup. A slot is an integer subclass whose index identifies storage. An unresolved slot must never stand in for a Python integer. Dynamic loops keep their runtime lookup, conditional writes and branch instructions.

A straight-line trace can resolve an exact string, boolean or integer key against the collection at the current operation. Construction, subscription and membership use the same rule. Values in a dictionary may be false or mutable. Presence is independent of the stored value. A missing subscription can still decline the whole program. Recheck after mutation through any alias. Equal keys such as True and 1 preserve the first key and latest value.

The rule also covers closed sets and frozen literals, bounded string search, unit-step ranges and list or tuple membership. Range tests use signed bounds with no materialization. Each sequence comparison spends an instruction-budget unit and requires exact operands. Unknown comparisons, user hooks, unsupported keys and unproven arithmetic cannot establish a membership result. Original arithmetic guards still run even if membership short-circuits.

## Evidence

| Check | Observed result |
| --- | --- |
| [18 source controls](../.cache/publishcost/membercheck.py) | [Parent](../.cache/publishcost/member-before.log) had three plans overall and zero from the closed program path. [Candidate](../.cache/publishcost/member-after.log) planned all 18. All 18 matched Python in 24 hosted field calls. |
| [Bundled private parser](../.cache/publishcost/privatemember.py) | [104 unchanged recipes](../.cache/publishcost/private-member.log). All 15 newly planned cases selected the closed program payload. The three existing plans used other paths. |
| [15 direct branches](../.cache/publishcost/memberdirect.py) | The [parent](../.cache/publishcost/member-direct-parent.log) declined all 15. All [15 candidate rows](../.cache/publishcost/member-direct.log) returned the expected integer through the hosted adapter. |
| [24 exploratory cases](../.cache/publishcost/memberhold.py) | A boolean dictionary key [initially declined](../.cache/publishcost/member-hold.log), prompting the construction change. [Final results](../.cache/publishcost/member-hold-final.log) had 21 exact completions and three guard exits. A later list element overflowed, divided by zero or shifted by a negative count even when the first item matched. |
| [Fresh variations](../.cache/publishcost/memberextra.py) after freezing the patch | [15 of 15](../.cache/publishcost/member-extra.log) planned and matched across five signed inputs, alias removal, conditional subscription, list replacement and range endpoints. |
| [Focused tests](../.cache/publishcost/member-tests.log) | 70 passed including the previous 41 controls. The 18 packaged worker cases were explicitly excluded pending a build. |
| Integer regression controls | [57 cases](../.cache/publishcost/member-field-regression.log) kept 47 exact completions, seven exits and three declines. All [16 direct branches](../.cache/publishcost/member-branch-regression.log) stayed native in the hosted check. |

The [field harness](../.cache/publishcost/fields.py) uses TrainReach's bundled runtime, substitutes a scalar return for each output field and assembles the text in Python. A literal-only result uses a void return. The direct branch checks use unmodified integer-return rows. These checks do not verify standalone text rendering, child replay, worker residency or speed.

## Integration

[Manifest](../.cache/publishcost/membership.json) for SHA-256 `e94e8332bbc60304b0d0b28511d732c189867970f4d64632a888702020686c71`. The [disposable replay](../.cache/publishcost/memberstack.py) applied eight patches in stack-662848, checked 24 file hashes and verified Python syntax. The new patch changes src/recompyler/_stencil_frames.py, src/recompyler/_native_closed_frames.py and src/recompyler/_native_programs.py and adds tests/test_closed_membership.py. Its parent is integer.patch, which requires Whole 46 and its review. Keep driver ordering fixed across comparisons.

After resource limits lift, recheck the handoff and input hashes. Run the worker controls on a fresh package. Include a failed later operand after prior output and confirm exactly-once replay. Compare the same parent with and without membership, plus stock, bundled Python and previous releases. Measure fresh and populated launches separately. Include early misses, long scans, loop lookups and arithmetic with no collections to expose added planning overhead. Keep this rule open until reach and end-to-end benefit are measured.
