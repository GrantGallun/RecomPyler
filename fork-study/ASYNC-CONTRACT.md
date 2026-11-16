# Fork-only async resume opt-in

Approved by steering S91; the narrow opt-in is applied in this clone.
Owner17 reviews this flag on merge; no further shared lowerer changes are authorized.

Add allow_async_resume=False to canonical lower(). Require an exact bool.
True requires the fork native-frame API and frame_entry=True. Keep the current
first-RESUME-only async guard when False. No opcode/CFG/body logic is duplicated
or altered. The fork-only prepare_function() passes True only for coroutine or
async-generator original code objects. Stock callers keep their current default.

The literal coroutine-await and asyncgen-send REDs already fail specifically at
the current first-prefix guard. The proposed shared change is a keyword plus
guard conditions; actual protocol tests must then establish whether any further
canonical body correction is necessary, and any such shared correction stays
with its owner. Throw/close/finally tests are prepared in test_async_resume.py.

Acceptance: later async RESUMEs execute counted native slices; exact send/return,
wrapped async yields, throw/close/finally and exception context; stock later-
RESUME lowering still declines by default; non-bool flags rejected without
truthiness callbacks; no fork observer/lifetime regression. One review round
for this new canonical flag, then the warm gate on the frozen final union.
