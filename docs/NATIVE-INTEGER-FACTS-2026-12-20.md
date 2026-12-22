# Checked integer results in closed frames

December 20, 2026. Isolated experiment on TrainReach with the [Whole 46 review](NATIVE-PUBLICATION-REVIEW-2026-12-20.md) and [closed output order](NATIVE-CLOSED-OUTPUT-ORDER-2026-12-20.md). TrainReach remains the verified release. There are no new launch timings.

## Evidence for the review

The [27-case control](../.cache/publishcost/fieldcheck.py) reproduced eight incorrect results on the [original Whole 46 files](../.cache/publishcost/fields-before.log). A value loaded from a dictionary could appear to be zero to a subsequent index, deletion or range. An unused invalid range could also disappear, skipping a TypeError or its handler. The [reviewed version](../.cache/publishcost/fields-reviewed.log) had 22 exact completions, three guard exits and two declines. No completed result differed. This keeps the review a prerequisite even when a pinned recipe does not change.

## Shared result rule

The frame compiler already emitted checked machine arithmetic. It recorded known results for addition, subtraction and multiplication. The program compiler repeated part of that logic for remainder. The [candidate patch](../.cache/publishcost/integer.patch) puts the decision in the common closed frame compiler. It handles the ten existing integer operations including their augmented forms through the same opcode map used for emission.

Only exact integer operands and proven immutable words in straight-line code supply facts. The original arithmetic stays in the trace. A computed comparison retains its branch and deoptimization guard. Division and remainder by zero, shift counts outside 0 through 63 and results outside signed 64 bits supply no fact. Checking the shift count before computing the result bounds planning work. An unknown operand remains unknown even when a mask could hide it. Loops retain their prior behavior. A checked operation can still exit even if the mathematical result fits, as with the minimum signed integer modulo minus one.

For example, when x is 7, x // -3 selects key -3. A closed dictionary can now supply the exact value of that key to a subsequent string index. A provably absent key declines the whole trace, including earlier output. The conditional writes of an unresolved dictionary lookup still produce an unknown word.

## Verification

| Focus | Reviewed parent with driver | Integer candidate |
| --- | --- | --- |
| [57 field cases](../.cache/publishcost/integercheck.py) | [29 exact, 7 exits, 21 declines](../.cache/publishcost/ifields-driver.log) | [47 exact, 7 exits, 3 declines](../.cache/publishcost/ifields-integer.log) |
| [16 direct branch cases](../.cache/publishcost/branchcheck.py) | [2 native, 14 declines](../.cache/publishcost/branch-driver.log) | [16 native](../.cache/publishcost/branch-integer.log) |

The 57 include the initial 27. Signed division, remainder, shifts, bitwise operations, conditional output, set rendering and computed indices were checked against ordinary execution on bundled Python. The known missing key moved from guard exit to decline. Remainder by zero moved from decline to guarded exit. The other exits covered division by zero, negative shift count, multiplication and shift overflow, and the two minimum-integer cases.

The [field harness](../.cache/publishcost/fields.py) installed the generated scalar rows through TrainReach's hosted stencil adapter. It substituted one scalar return per distinct output word for the final rendering instruction, leaving the preceding computation and guards intact. Literal-only output checked completion via a void return. Python assembled the resulting fields. The two runs required 61 and 81 hosted calls respectively. The direct branch checks executed the unmodified integer-return rows for true and false conditions. All completed checks matched Python and the adapter recorded each hit. Guard exits reached a sentinel. Standalone formatting, actual child replay and exactly-once output still require the packaged launcher.

[50 planner cases](../.cache/publishcost/integer-guards.log) passed. Five previously declined computed indices were accepted. [41 focused tests](../.cache/publishcost/integer-tests.log) passed, including 31 integer and 10 dispatch checks. The [release parser control](../.cache/publishcost/private-integer.log) preserved 24 pinned and 80 earlier recipes byte for byte. These are targeted diagnostics, with no estimate of application coverage or performance.

## Integration checkpoint

The [manifest](../.cache/publishcost/integer.json) records SHA-256 `870edc27c1e81ae4695c7008643536ed58c56ce9081866810998716fbfe976c5`. The files are src/recompyler/_native_closed_frames.py, src/recompyler/_native_programs.py, tests/test_whole46.py and tests/test_closed_integer_facts.py. The [disposable replay](../.cache/publishcost/integerstack.py) checked all seven patches, 23 normalized file hashes and Python syntax in stack-663712. No changes were applied to the shared compiler.

Apply after Whole 46 and review. Isolate this change against the same parent with the same driver ordering. Check the new worker cases, output before failure, both signs of the divisor, repeated shifts and fallback after an earlier successful operation. Measure first and repeat processes against stock, bundled Python and prior releases. Include already accepted arithmetic and failed planning because the additional integer work has a cost. Keep worker reuse, standalone native execution and background drain separate.
