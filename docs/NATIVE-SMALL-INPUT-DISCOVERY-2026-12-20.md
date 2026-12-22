# Late generator discovery after a small first input

December 20, 2026. Isolated candidate following [generation routes](NATIVE-GENERATION-ROUTES-2026-12-20.md). [TrainReach](NATIVE-TRAINING-ENTRIES-2026-12-20.md) remains the verified release.

## Failure

The [previous watch mechanism](NATIVE-FOREGROUND-WATCHES-2026-12-20.md) could retain a generator with a hot jump and cold resumes. A generator entered on a short input can finish before **any** location reaches 16 visits. The snapshot discarded it. When another function caused publication, warm launches could keep that decision indefinitely, even for much larger inputs.

The [process probe](../.cache/publishcost/smallprobe.py) ran the same source with sizes 3, 3, 128 and 128 in separate processes. The parent recorded zero watches and never staged feedback for either [a nested factory](../.cache/publishcost/small-factory-stack-668332.log) or [a restored reduction](../.cache/publishcost/small-layout-stack-668332.log). All outputs were correct.

## Candidate

* During the existing snapshot traversal, identify entered main-script generator code with no hot locations. Use the same module functions, methods and nested code roots that a future snapshot can train. Deduplicate by identity. An unentered body or a generator expression rooted only at module level gets no new watch.
* Keep advisory code separate from the job's training locations and bindings. Both publishers apply the same generator eligibility rule and key function. The foreground charges the candidate bytecode against the same bounded scan as ordinary entries. An unavailable decoder, uncertainty or a larger scan retains scheduler screening. The optional seventh **feedback** field carries the advisory bodies to that scheduler. The ready manifest format is unchanged.
* A script without a peer or layout still leaves discovery open. On a valid warm pack the existing monitor counts starts and resumes per location and launch. On the first qualifying run it signals rediscovery while preserving the peer. The next launch can stage real training observations.
* The first revision required a resume or jump. An [empty first input](../.cache/publishcost/zero-factory-stack-651036.log) reproduced the failure because only the generator start executed. The [revised probe](../.cache/publishcost/zero-factory-stack-665804.log) now stages resume feedback after growth. Constructing a generator without entering it still leaves no watch.

## Evidence

The final [factory](../.cache/publishcost/small-factory-stack-665804.log) and [layout](../.cache/publishcost/small-layout-stack-665804.log) cases both published one watch with no initial worker. The reduction retained 35 layout hits on the first dense launch. The following launch in both cases staged a real resume site. Each launch matched stock and bundled Python. The [short step](../.cache/publishcost/small-short-stack-665804.log) and [unused function](../.cache/publishcost/small-unused-stack-665804.log) controls remained in passthrough with no watch. The [unaccompanied generator](../.cache/publishcost/small-empty-stack-665804.log) published nothing on the first launch and could stage feedback immediately on growth.

Elapsed process milliseconds include startup and exit. Each row is a single sequence. The last column represents a different action in the candidate because it collects feedback.

| Peer | Version | First small | Repeat small | First dense | Second dense |
| --- | --- | ---: | ---: | ---: | ---: |
| Factory | Parent | 72.486 | 36.505 | 49.310 | 35.395 |
| Factory | Candidate | 90.609 | 40.740 | 43.336 | 73.751 |
| Reduction | Parent | 91.168 | 53.775 | 41.346 | 52.512 |
| Reduction | Candidate | 107.210 | 53.065 | 50.495 | 78.150 |

Both first launches were slower in the candidate samples. Stock and bundled controls for the final sequences were approximately 24–31 ms. There is no demonstrated speedup. The value of later trained execution must cover the extra monitoring, rediscovery and worker costs.

The [independent recovery variant](../.cache/publishcost/smallrecover.py) used a generator function with four initial loop iterations, a 37-call reduction and a deliberately truncated scratch layout. Restoration reused a stencil without the decoder. [The serial scheduler](../.cache/publishcost/smallrecover-stack-665804.log) received one advisory body outside the training job. The task was about 370 bytes larger than reserializing the original six fields. The repeat and the first 160-iteration launch both restored 37 hits. The next launch staged 2,213 feedback bytes.

The probes used private Python overlays on the existing bundled fork, JIT off, one idle-priority core and no overlapping jobs. The adapter intercepted detached launches. Only the empty recovery scheduler ran, serially after foreground exit. Dense handoffs were inspected without starting a compiler. No typed performance, concurrent drain or residency result follows from these probes.

## Checkpoint and outstanding costs

[Patch](../.cache/publishcost/smallinput.patch) SHA-256 `899c14d0dec0c85da865b52dac62bb1468ad3a664c31f3b043abce0df223b406`. The [manifest](../.cache/publishcost/smallinput.json) pins route.patch. [Disposable replay](../.cache/publishcost/smallinputstack.py) verified fifteen patches, 34 final hashes and Python syntax at stack-665804. [76 focused tests passed and five skipped](../.cache/publishcost/smallinput-stack-665804-tests.log). The in-process promotion tests simulated successful typed publication. The real fork CLI and competing publisher gates remain deferred.

Check the incremental snapshot traversal, cold-code serialization, sizeable constants and repeated worker reads before integration. A layout-only job with cold generators may now request a scheduler when the foreground cannot classify them. Test whether this is profitable. Verify the full automatic-mode lifecycle and count how often trained resumes repay the extra launch. Imported generators, previously unentered bodies and other cold entry sites remain open. Recheck claims and hashes, retain the Whole 46 correctness review and compare matched releases under quiet conditions after gaming limits lift.
