"""Conditional S101 count-window plans; canonical refcount emission stays intact.

Backend effects certify GIL-held object-count deltas or observer-free inert work.
Unknown/calling/allocating/error/pending/deopt/owner-retirement operations flush.
A consumer must guard canonical mortal counts and flush at every recorded fence.
Different SSA words may alias: the envelope covers every alias partition and
any grouped flush order. No Python object, code or frame is retained here.
"""
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
import marshal
from .cfg_analysis import AnalysisBudget, AnalysisLimit
from .proof_checks import graph_digest
from .verifier import verify


@dataclass(frozen=True)
class CountSummary:
    net: int = 0
    low: int = 0
    high: int = 0

    def __post_init__(self):
        if (any(type(n) is not int for n in (self.net, self.low, self.high))
                or self.low>0 or self.high<0 or not self.low<=self.net<=self.high):
            raise ValueError('invalid count prefix summary')

    @classmethod
    def step(cls, delta):
        if type(delta) is not int or delta not in (-1, 1):
            raise ValueError('canonical unit count delta required')
        return cls(delta, delta if delta<0 else 0, delta if delta>0 else 0)

    def then(self, other):
        low,high=self.net+other.low,self.net+other.high
        return CountSummary(self.net+other.net, self.low if self.low<low else low,
                            self.high if self.high>high else high)


@dataclass(frozen=True)
class RefcountEffect:
    kind: str = 'barrier'
    deltas: tuple = ()  # ordered (operand SSA id, +/-1), decoded counted words only


@dataclass(frozen=True)
class CountWindow:
    graph_digest: str
    block: int
    events: tuple  # (operation index, original PC, operand SSA id, delta)
    end_before: tuple  # (block, operation index), block length means before edge
    summaries: tuple
    low: int
    high: int

    @property
    def digest(self):
        return _digest((self.graph_digest, self.block, self.events, self.end_before,
                        tuple((v, s.net, s.low, s.high) for v, s in self.summaries), self.low, self.high))


@dataclass(frozen=True)
class CountWindowPlan:
    windows: tuple
    limited: bool
    work: int

    def __iter__(self):return iter(self.windows)
    def __len__(self):return len(self.windows)
    def __getitem__(self, index):return self.windows[index]


def _totals(bounds):
    low=high=0
    for lower,upper in bounds:low+=lower;high+=upper
    return low,high


def _digest(payload):
    return sha256(marshal.dumps(payload)).hexdigest()


def plan_refcount_windows(graph, effects=None, *, max_words=8, work_limit=None):
    """O(N+E+actions) bounded planning, at most eight SSA words per window.

    Effects use (block, operation index), avoiding duplicate-PC ambiguity.
    Every block edge flushes; no speculative state is propagated through joins.
    Budget exhaustion returns no windows, never an optimistic partial plan.
    """
    if type(max_words) is not int or not 1 <= max_words <= 8:
        raise ValueError('window capacity must be between one and eight')
    verify(graph)
    digest = graph_digest(graph)
    budget = AnalysisBudget(graph, work_limit)
    effects = {} if effects is None else effects
    windows = []
    try:
        for block, body in graph.blocks.items():
            events, summaries = [], {}
            budget.charge(len(body.operations))
            terminator=-1
            for n,op in enumerate(body.operations):
                if op.name!='exception_state':terminator=n
            def flush(index):
                if events:
                    budget.charge(len(events) + len(summaries))
                    low,high=_totals((s.low,s.high) for s in summaries.values())
                    windows.append(CountWindow(digest, block, tuple(events), (block, index),
                                   tuple(summaries.items()), low, high))
                    events.clear();summaries.clear()
            for index, op in enumerate(body.operations):
                budget.charge(1 + len(op.arguments))
                effect = effects(op) if callable(effects) else effects.get((block, index), RefcountEffect())
                if (type(effect) is not RefcountEffect or effect.kind not in ('barrier', 'inert', 'counted')
                        or type(effect.deltas) is not tuple or effect.kind != 'counted' and effect.deltas):
                    raise ValueError('explicit valid reference-window effect required')
                if effect.kind == 'barrier' or index == terminator or op.handler is not None:
                    flush(index);continue
                if effect.kind == 'inert':
                    # Entry guards cannot read a word defined later in the window.
                    if any(v.type.kind == 'object' for v in op.results):flush(index)
                    continue
                if op.results:raise ValueError('counted actions cannot define new object words')
                budget.charge(len(effect.deltas))
                operands = {v.id for v in op.arguments if v.type.kind == 'object'}
                for item in effect.deltas:
                    if (type(item) is not tuple or len(item) != 2 or type(item[0]) is not int
                            or item[0] not in operands):
                        raise ValueError('count delta must name an object operand')
                    CountSummary.step(item[1])
                distinct = set(summaries) | {v for v, _ in effect.deltas}
                if len(distinct) > max_words:flush(index)
                if len({v for v, _ in effect.deltas}) > max_words:continue
                for value, delta in effect.deltas:
                    events.append((index, op.offset, value, delta))
                    summaries[value] = summaries.get(value, CountSummary()).then(CountSummary.step(delta))
            flush(len(body.operations))
    except AnalysisLimit:
        return CountWindowPlan((), True, budget.used)
    return CountWindowPlan(tuple(windows), False, budget.used)


@dataclass(frozen=True)
class CountWindowProof:
    window_digest: str
    count_low: int
    count_high: int
    immortal_at: int
    solver_version: str
    digest: str


@lru_cache(maxsize=256)
def _prove_envelope(bounds, immortal_at, timeout_ms):
    try:import z3
    except ImportError:return None
    low,high=_totals(bounds)
    start = z3.Int('rc_start')
    solver = z3.Solver();solver.set(timeout=timeout_ms)
    solver.add(start >= 1 - low, start <= immortal_at - 1 - high)
    prefix = z3.IntVal(0)
    # Every alias class is a subset of the SSA words. Zero also represents a
    # word not yet flushed, so this covers arbitrary grouped flush orders.
    for index, (lower, upper) in enumerate(bounds):
        part = z3.Int('rc_prefix_' + str(index))
        included = z3.Bool('rc_alias_' + str(index))
        solver.add(part >= lower, part <= upper)
        prefix = prefix + z3.If(included, part, 0)
    if solver.check() != z3.sat:return None
    solver.add(z3.Or(start + prefix <= 0, start + prefix >= immortal_at))
    return z3.get_version_string() if solver.check() == z3.unsat else None


def prove_count_window(window, *, immortal_at, timeout_ms=1000):
    """Prove a nonempty safe count interval; unknown/missing solver declines.

    Every actual object in the window must satisfy count_low <= canonical
    mortal refcount <= count_high at entry. Use checked/widened guard arithmetic.
    Immortal/tag-noop words must be filtered by the canonical backend predicate.
    The bound is sufficient for any alias partition: each object's prefix is
    the sum of a subset of per-word prefixes, each of which contains zero.
    The same envelope contains all partial grouped flush sums.
    """
    if (type(window) is not CountWindow or type(immortal_at) is not int or immortal_at < 2
            or not 1 <= len(window.summaries) <= 8 or immortal_at > 1 << 64 or type(timeout_ms) is not int or timeout_ms <= 0 or not window.events):return None
    summaries = {}
    for _, _, value, delta in window.events:
        try:summaries[value] = summaries.get(value, CountSummary()).then(CountSummary.step(delta))
        except (ValueError, TypeError):return None
    low,high=_totals((s.low,s.high) for s in summaries.values())
    if (tuple(summaries.items()) != window.summaries or (low, high) != (window.low, window.high)):
        return None
    version = _prove_envelope(tuple((s.low, s.high) for s in summaries.values()), immortal_at, timeout_ms)
    if version is None:return None
    payload = (window.digest, 1 - low, immortal_at - 1 - high, immortal_at, version, 'alias-envelope-v1')
    return CountWindowProof(*payload[:5], _digest(payload))
