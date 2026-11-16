# Scoped implementation audit; independent review requested

Audited the fork-owned diff locally after the affected tests. This is not
an independent review; the single peer review is requested from the merging
owner through REQUESTS.md. No additional
canonical lowerer or stock installer changes. Structure selection, exact
same-site generic misses and owned readonly loop admission use the previously
reviewed canonical passes. No duplicate op semantics or replay path.

Borrowed guards are confined to a GIL-held callback-free sequence. Dead weakref
sentinels become NULL before function macros. The active real frame supports its
function/code; the validity check also requires this exact current frame/function.
No borrowed guard is used after the native body call. Existing in-tree dispatch
pins the handle/executable owner across the body, including reentrant close.
Original-code mutation, source death and shared code/function identity remain
checked. Direct provider installation keeps the old arity usable; facade flags
are exact bool without truthiness. Counters and both options default off.

No concrete wrong result or crash found in the local audit.79affected tests pass.
One new lifetime test initially compared different pytest assertion temporary
scopes; equal call statements match CPython and native destruction order.
This is a test-harness correction, not an exemption or runtime fix. The final
additional cache/source-death regression and bounded fuzz run follow separately.
S91 flag owner review remains wave17's on merge, as steering explicitly directs.
