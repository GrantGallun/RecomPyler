"""Typed tier: bit-exact against CPython, including every deopt path we can force."""
import sys
import pytest



NBODY = '''
def combinations(l):
    result = []
    for x in range(len(l) - 1):
        ls = l[x + 1:]
        for y in ls:
            result.append((l[x], y))
    return result

PI = 3.14159265358979323
SOLAR_MASS = 4 * PI * PI
DAYS_PER_YEAR = 365.24
BODIES = {
    'sun': ([0.0, 0.0, 0.0], [0.0, 0.0, 0.0], SOLAR_MASS),
    'jupiter': ([4.84143144246472090e+00, -1.16032004402742839e+00, -1.03622044471123109e-01],
                [1.66007664274403694e-03 * DAYS_PER_YEAR, 7.69901118419740425e-03 * DAYS_PER_YEAR,
                 -6.90460016972063023e-05 * DAYS_PER_YEAR], 9.54791938424326609e-04 * SOLAR_MASS),
    'saturn': ([8.34336671824457987e+00, 4.12479856412430479e+00, -4.03523417114321381e-01],
               [-2.76742510726862411e-03 * DAYS_PER_YEAR, 4.99852801234917238e-03 * DAYS_PER_YEAR,
                2.30417297573763929e-05 * DAYS_PER_YEAR], 2.85885980666130812e-04 * SOLAR_MASS),
}
SYSTEM = list(BODIES.values())
PAIRS = combinations(SYSTEM)

def advance(dt, n, bodies=SYSTEM, pairs=PAIRS):
    for i in range(n):
        for (([x1, y1, z1], v1, m1), ([x2, y2, z2], v2, m2)) in pairs:
            dx = x1 - x2
            dy = y1 - y2
            dz = z1 - z2
            mag = dt * ((dx * dx + dy * dy + dz * dz) ** (-1.5))
            b1m = m1 * mag
            b2m = m2 * mag
            v1[0] -= dx * b2m
            v1[1] -= dy * b2m
            v1[2] -= dz * b2m
            v2[0] += dx * b1m
            v2[1] += dy * b1m
            v2[2] += dz * b1m
        for (r, [vx, vy, vz], m) in bodies:
            r[0] += dt * vx
            r[1] += dt * vy
            r[2] += dt * vz
'''


def fresh():
    namespace = {}
    exec(compile(NBODY, '<nbody>', 'exec'), namespace)
    namespace['advance'](0.01, 50)     # CPython specializes: our type feedback
    return namespace


def run(mutate, compiled, dt=0.01, n=300):
    ns = fresh()
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['advance'])
    mutate(ns)
    try:
        outcome = ('ok', ns['advance'](dt, n))
    except Exception as error:
        outcome = ('raise', type(error).__name__, str(error))
    return outcome, repr(ns['SYSTEM'])


@pytest.mark.parametrize('name,mutate,dt,n', [
    ('plain', lambda ns: None, 0.01, 300),
    ('zero steps', lambda ns: None, 0.01, 0),
    ('int velocity (float guard deopt)', lambda ns: ns['SYSTEM'][1][1].__setitem__(0, 1), 0.01, 300),
    ('int position (unpack guard deopt)', lambda ns: ns['SYSTEM'][2][0].__setitem__(1, 4), 0.01, 300),
    ('shared float object', lambda ns: ns['SYSTEM'][1][1].__setitem__(1, ns['SYSTEM'][2][1][1]), 0.01, 300),
    ('int dt', lambda ns: None, 1, 30),
    ('float n raises', lambda ns: None, 0.01, 3.0),
    ('collision: 0.0 ** -1.5 raises', lambda ns: [ns['SYSTEM'][2].__setitem__(0, ns['SYSTEM'][1][0])], 0.01, 5),
    ('short list (unpack size deopt)', lambda ns: ns['SYSTEM'][1][0].pop(), 0.01, 5),
])
def test_matches_cpython(name, mutate, dt, n):
    if name == 'collision: 0.0 ** -1.5 raises':
        def mutate(ns):
            a, b = ns['SYSTEM'][1], ns['SYSTEM'][2]
            b[0][:] = a[0]
    assert run(mutate, True, dt, n) == run(mutate, False, dt, n)


SPECTRAL = '''
def eval_A(i, j):
    return 1.0 / ((i + j) * (i + j + 1) // 2 + i + 1)

def part_A_times_u(i_u):
    i, u = i_u
    partial_sum = 0
    for j, u_j in enumerate(u):
        partial_sum += eval_A(i, j) * u_j
    return partial_sum

def part_At_times_u(i_u):
    i, u = i_u
    partial_sum = 0
    for j, u_j in enumerate(u):
        partial_sum += eval_A(j, i) * u_j
    return partial_sum
'''


def spectral(compiled):
    ns = {}
    exec(compile(SPECTRAL, '<spectral>', 'exec'), ns)
    for _ in range(3):
        ns['part_A_times_u']((1, [1.0, 2, 3.5])); ns['part_At_times_u']((2, [1, 2.5]))
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['part_A_times_u']); compile_typed(ns['part_At_times_u'])
    return ns


def outcome(f, *args):
    try:
        value = f(*args)
        return ('ok', type(value).__name__, repr(value))
    except Exception as error:
        return ('raise', type(error).__name__, str(error))


@pytest.mark.parametrize('case', [
    lambda ns: [outcome(ns['part_A_times_u'], (i, [1.0] * 40)) for i in range(40)],
    lambda ns: [outcome(ns['part_At_times_u'], (i, [float(k) / 3 for k in range(25)])) for i in range(25)],
    lambda ns: outcome(ns['part_A_times_u'], (3, [])),                       # stays int 0
    lambda ns: outcome(ns['part_A_times_u'], (3, [1, 2, 3])),                # int elements
    lambda ns: outcome(ns['part_A_times_u'], (3, (1.0, 2.0))),               # tuple, not list
    lambda ns: outcome(ns['part_A_times_u'], (2 ** 40, [1.0, 2.0])),        # int overflow inside eval_A
    lambda ns: outcome(ns['part_A_times_u'], (2 ** 70, [1.0])),              # non-compact int
    lambda ns: outcome(ns['part_A_times_u'], (3, [1.0, 'x', 2.0])),          # TypeError from the interpreter
    lambda ns: outcome(ns['part_A_times_u'], (3, [float('nan'), 1.0])),
    lambda ns: outcome(ns['part_A_times_u'], (-1, [1.0, 2.0])),              # eval_A(-1, 0) divides by zero
    lambda ns: (ns.__setitem__('eval_A', lambda i, j: i - j), outcome(ns['part_A_times_u'], (3, [1.0, 2.0])))[1],
    lambda ns: (setattr(ns['eval_A'], '__code__', (lambda i, j: i * j).__code__), outcome(ns['part_A_times_u'], (3, [1.0, 2.0])))[1],
])
def test_spectral_matches_cpython(case):
    assert case(spectral(True)) == case(spectral(False))


FANNKUCH = '''
def fannkuch(n):
    count = list(range(1, n + 1))
    max_flips = 0
    m = n - 1
    r = n
    perm1 = list(range(n))
    perm = list(range(n))
    perm1_ins = perm1.insert
    perm1_pop = perm1.pop
    while 1:
        while r != 1:
            count[r - 1] = r
            r -= 1
        if perm1[0] != 0 and perm1[m] != m:
            perm = perm1[:]
            flips_count = 0
            k = perm[0]
            while k:
                perm[:k + 1] = perm[k::-1]
                flips_count += 1
                k = perm[0]
            if flips_count > max_flips:
                max_flips = flips_count
        while r != n:
            perm1_ins(r, perm1_pop(0))
            count[r] -= 1
            if count[r] > 0:
                break
            r += 1
        else:
            return max_flips
'''


def fannkuch_ns(compiled):
    ns = {}
    exec(compile(FANNKUCH, '<fannkuch>', 'exec'), ns)
    ns['fannkuch'](6)
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['fannkuch'])
    return ns


@pytest.mark.parametrize('arg', [1, 2, 3, 5, 7, 8, 0, -1, 2.0, 'x', True])
def test_fannkuch_matches_cpython(arg):
    assert outcome(fannkuch_ns(True)['fannkuch'], arg) == outcome(fannkuch_ns(False)['fannkuch'], arg)


def test_fannkuch_list_builtin_replaced():
    results = []
    for compiled in (True, False):
        ns = fannkuch_ns(compiled)
        ns['list'] = lambda it: [x for x in it]
        results.append(outcome(ns['fannkuch'], 6))
    assert results[0] == results[1]


SCALE = '''
def scale(xs, ys, k, n):
    for i in range(n):
        for j in range(3):
            xs[j] = xs[j] * k + ys[j]
'''


def scale_ns(compiled):
    ns = {}
    exec(compile(SCALE, '<scale>', 'exec'), ns)
    ns['scale']([1.0, 2.0, 3.0], [0.5, 0.25, 0.125], 1.5, 3)
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['scale'])
    return ns


def shared():
    a = 2.5
    return [a, a, a]


@pytest.mark.parametrize('make', [
    lambda: ([1.0, 2.0, 3.0], [0.5, 0.25, 0.125]),
    lambda: ([float('nan'), -0.0, 3.0], [0.0, -0.0, float('inf')]),
    lambda: (shared(), shared()),
    lambda: ([1.0, 2, 3.0], [0.5, 0.25, 0.125]),                 # int: boxed path / deopt
    lambda: ([1.0] * 40, [0.5] * 40),                            # too long to adopt
    lambda: ([1.0, 2.0], [0.5, 0.25, 0.125]),                     # IndexError from the interpreter
])
def test_adopted_lists_match_cpython(make):
    results = []
    for compiled in (True, False):
        xs, ys = make()
        same = make()
        if make is not None and len(xs) == 3 and xs[0] == 1.0 and xs[1] == 2.0:
            pass
        out = outcome(scale_ns(compiled)['scale'], xs, ys, 1.0000001, 50)
        results.append((out, repr(xs), repr(ys), [type(x) for x in xs]))
    assert results[0] == results[1]


def test_same_list_twice_matches_cpython():
    results = []
    for compiled in (True, False):
        xs = [1.0, 2.0, 3.0]
        out = outcome(scale_ns(compiled)['scale'], xs, xs, 0.5, 20)
        results.append((out, repr(xs)))
    assert results[0] == results[1]


ROTATE = '''
def rotate(xs, k, n):
    pop = xs.pop
    ins = xs.insert
    total = 0
    for i in range(n):
        ins(k, pop(0))
        xs[0] = xs[0] + 1
        total += xs[k]
        if xs[1] > 100:
            xs[1] = 0
    return total
'''


def rotate_ns(compiled):
    ns = {}
    exec(compile(ROTATE, '<rotate>', 'exec'), ns)
    ns['rotate']([1, 2, 3, 4], 2, 5)
    if compiled:
        from recompyler.ir.typed import compile_typed
        compile_typed(ns['rotate'])
    return ns


@pytest.mark.parametrize('make,k', [
    (lambda: [1, 2, 3, 4, 5], 3),
    (lambda: [1, 2, 3, 4, 5], -2),
    (lambda: [2 ** 40, -7, 3, 2 ** 61, 5], 2),       # big but compact-or-not ints
    (lambda: [2 ** 70, 1, 2, 3], 1),                  # non-compact: not adopted
    (lambda: [1, 2.5, 3, 4], 2),                      # float inside: not adopted
    (lambda: list(range(40)), 7),                     # capacity too large to adopt
    (lambda: [1, 2], 9),                              # insert past the end
    (lambda: [255, 256, 257, -5, -6], 2),             # around the small-int cache edges
])
def test_int_lists_match_cpython(make, k):
    results = []
    for compiled in (True, False):
        xs = make()
        out = outcome(rotate_ns(compiled)['rotate'], xs, k, 300)
        results.append((out, repr(xs), [type(x) for x in xs]))
    assert results[0] == results[1]


PARTIAL = '''
def p1(data, *, scale=1.0, **opts):
    cfg = {'k': 2, **opts}
    total = 0.0
    for x in data:
        total += x * scale
    label = 'sum=%r' % total
    return total, cfg['k'], label

def p2(xs):
    try:
        s = 0
        for x in xs:
            s += x * x
    except TypeError:
        return -1
    return s

def p3(xs):
    seen = {}
    s = 0.0
    for x in xs:
        s += x
        seen[x] = 1
    return s, len(seen)

def p4(xs, limit):
    out = []
    t = 0
    for x in xs:
        t += x
        if t > limit:
            out.append(t)       # rare branch through an unsupported call
            t = 0
    return t, out
'''


def partial_ns(compiled):
    ns = {}
    exec(compile(PARTIAL, '<partial>', 'exec'), ns)
    ns['p1']([1.0, 2.0], scale=0.5); ns['p2']([1, 2]); ns['p3']([1.0]); ns['p4']([1, 2, 3], 4)
    if compiled:
        from recompyler.ir.typed import compile_typed
        from recompyler.ir.builder import UnsupportedBytecode
        for name in ('p1', 'p2', 'p3', 'p4'):
            try:
                compile_typed(ns[name])
            except UnsupportedBytecode:
                pass
    return ns


@pytest.mark.parametrize('call', [
    lambda ns: outcome(lambda: ns['p1']([float(i) for i in range(5000)], scale=0.5, extra=1)),
    lambda ns: outcome(lambda: ns['p1']([1.0, 2, 3.5, -0.0])),
    lambda ns: outcome(lambda: ns['p1']([1.0, 'x'])),
    lambda ns: outcome(lambda: ns['p2'](list(range(5000)))),
    lambda ns: outcome(lambda: ns['p2']([1, 2, 'x'])),
    lambda ns: outcome(lambda: ns['p2']([2 ** 40, 2 ** 40])),
    lambda ns: outcome(lambda: ns['p3']([float(i % 7) for i in range(3000)])),
    lambda ns: outcome(lambda: ns['p4'](list(range(4000)), 1000)),
    lambda ns: outcome(lambda: ns['p4']([1, 2, 'x'], 1000)),
])
def test_partial_matches_cpython(call):
    assert call(partial_ns(True)) == call(partial_ns(False))


SYNC = '''
import sys
LOG = []

def poke(n):
    if n == 3:
        sys._getframe(1).f_locals['total'] = 100.0     # PEP 667 write-through into the caller
    return n

def s1(n):
    total = 0.0
    for i in range(n):
        total += poke(i)
    return total

def helper(x):
    return x * 2

def rebinder(x):
    global helper
    if x == 5:
        helper = lambda y: -y
    return 0

def s2(n):
    t = 0
    for i in range(n):
        t += helper(i) + rebinder(i)
    return t

def grow(xs, k):
    if k == 2:
        xs.append(9.0)
    return 0.0

def s3(xs, n):
    for k in range(n):
        xs[0] = xs[0] * 0.5 + grow(xs, k)
    return xs

def boom(i):
    if i == 7:
        raise ValueError('boom %d' % i)
    return i

def s4(n):
    acc = 0
    try:
        for i in range(n):
            acc += boom(i)
    except ValueError as error:
        return acc, str(error), error.__traceback__.tb_next.tb_frame.f_code.co_name, error.__traceback__.tb_lineno
    return acc

class Noisy:
    def __init__(self, tag): self.tag = tag
    def __del__(self): LOG.append(self.tag)

def s5(n):
    keep = None
    for i in range(n):
        keep = Noisy(i)
        LOG.append(('made', i))
    return len(LOG)

class P:
    def __init__(self, x): self.x = x; self.hits = 0

def s6(points, label):
    out = 0.0
    names = ()
    for p in points:
        p.hits += 1
        out += p.x * 2.0
        if p.x > 1.5:
            names = names + (label + str(p.x),)
        if label in ('a', 'b'):
            out += 1.0
    return out, names, [p.hits for p in points], sorted(points, key=lambda q: -q.x)[0].x

def s7(xs):
    total = 0
    for x in xs:
        total += int(x, base=16)
    return total
'''


def sync_ns(compiled):
    ns = {'__name__': 'syncmod'}
    exec(compile(SYNC, '<sync>', 'exec'), ns)
    for name, call in [('s1', lambda f: f(2)), ('s2', lambda f: f(2)), ('s3', lambda f: f([1.0, 2.0], 1)),
                       ('s4', lambda f: f(3)), ('s5', lambda f: f(2)), ('s6', lambda f: f([ns['P'](1.0)], 'a')),
                       ('s7', lambda f: f(['a', 'ff']))]:
        call(ns[name])
    del ns['LOG'][:]
    ns['helper'] = lambda x: x * 2 if False else x * 2
    if compiled:
        from recompyler.ir.typed import compile_typed
        from recompyler.ir.builder import UnsupportedBytecode
        for name in ('s1', 's2', 's3', 's4', 's5', 's6', 's7'):
            try:
                compile_typed(ns[name])
            except UnsupportedBytecode:
                pass
    return ns


@pytest.mark.parametrize('call', [
    lambda ns: outcome(ns['s1'], 10),
    lambda ns: outcome(ns['s2'], 10),
    lambda ns: outcome(ns['s3'], [1.0, 2.0, 3.0], 6),
    lambda ns: outcome(ns['s4'], 20),
    lambda ns: (outcome(ns['s5'], 5), list(ns['LOG'])),
    lambda ns: outcome(ns['s6'], [ns['P'](1.0), ns['P'](2.0), ns['P'](3.0)], 'a'),
    lambda ns: outcome(ns['s6'], [ns['P'](1.0), ns['P'](2.0)], 'z'),
    lambda ns: outcome(ns['s7'], ['1', 'a', 'ff', '10']),
    lambda ns: outcome(ns['s7'], ['1', 'zz']),
])
def test_sync_points_match_cpython(call):
    assert call(sync_ns(True)) == call(sync_ns(False))


COVER = '''
from fractions import Fraction

def c1(n):
    k = 3
    def add(x):
        return x + k
    total = 0
    for i in range(n):
        total += add(i)
        if i == 5:
            k = 10          # cell rebinding seen by the closure
    return total, k

def c2(items, width):
    out = []
    for name, value in items.items():
        out.append(f"{name!r:>{width}}={value:.3f}|{value}")
    return "".join(out)

def gen(n, bad):
    for i in range(n):
        if i == bad:
            raise KeyError(i)
        yield i * i

def c3(n, bad):
    s = 0
    try:
        for v in gen(n, bad):
            s += v
    except KeyError as e:
        return 'err', e.args, s
    return s

def pair(i):
    return i, -i

def c4(xs, ys):
    t = 0
    for a, b in zip(xs, ys):
        p, q = pair(a)
        t += p * b + q
    return t, -Fraction(t, 7)

def c5(*args, **kw):
    def inner(*a, **k):
        return len(a), sorted(k)
    r = inner(*args, **kw)
    first = args[0] if args else None
    return r, first
'''


def cover_ns(compiled):
    ns = {'__name__': 'covermod'}
    exec(compile(COVER, '<cover>', 'exec'), ns)
    ns['c1'](3); ns['c2']({'a': 1.0}, 3); ns['c3'](3, 99); ns['c4']([1], [2]); ns['c5'](1, x=2)
    if compiled:
        from recompyler.ir.typed import compile_typed
        from recompyler.ir.builder import UnsupportedBytecode
        for name in ('c1', 'c2', 'c3', 'c4', 'c5'):
            try:
                compile_typed(ns[name])
            except UnsupportedBytecode:
                pass
    return ns


@pytest.mark.parametrize('call', [
    lambda ns: outcome(ns['c1'], 12),
    lambda ns: outcome(ns['c2'], {'alpha': 1.5, 'b': -2.25, 'gamma': 1e300}, 8),
    lambda ns: outcome(ns['c2'], {'x': 'notnum'}, 3),
    lambda ns: outcome(ns['c3'], 50, 99),
    lambda ns: outcome(ns['c3'], 50, 17),
    lambda ns: outcome(ns['c4'], list(range(100)), list(range(100, 0, -1))),
    lambda ns: outcome(ns['c4'], [1, 2.5, 'x'], [1, 2, 3]),
    lambda ns: outcome(lambda: ns['c5'](1, 2, 3, z=1, a=2)),
    lambda ns: outcome(ns['c5']),
])
def test_coverage_matches_cpython(call):
    assert call(cover_ns(True)) == call(cover_ns(False))


def test_typed_generator_publishes_frame_and_resumes():
    import dis
    import sys
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def exchange(value):
        sent = yield value
        try:
            yield sent
        except LookupError:
            yield sys.exception()
        finally:
            closed.append('closed')

    closed = []
    marker = float('123.25')
    with pytest.raises(typed.UnsupportedBytecode, match='generator installation is opt-in'):
        typed.compile_typed(exchange)
    entries = typed.compile_typed(exchange, generators=True)
    assert {event for event, _, _ in entries} == {1, 2}
    gen = exchange(marker)
    assert next(gen) is marker
    expected = next(i.offset for i in dis.get_instructions(exchange) if i.opname == 'YIELD_VALUE')
    assert gen.gi_frame.f_lasti == expected + 2
    assert gen.gi_frame.f_locals['value'] is marker

    sent = object()
    assert gen.send(sent) is sent
    assert gen.gi_frame.f_locals['sent'] is sent
    thrown = LookupError('injected')
    assert gen.throw(thrown) is thrown
    gen.close()
    assert closed == ['closed']


def test_typed_generator_yield_from_preserves_delegate_and_return_value():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def delegate(source):
        return (yield from source)

    class Source:
        def __iter__(self):
            return self

        def __next__(self):
            return self.send(None)

        def send(self, value):
            if value is None:
                return 'ready'
            raise StopIteration(value)

    typed.compile_typed(delegate, generators=True)
    source = Source()
    gen = delegate(source)
    assert next(gen) == 'ready'
    assert gen.gi_yieldfrom is source
    value = object()
    with pytest.raises(StopIteration) as stopped:
        gen.send(value)
    assert stopped.value.value is value
    assert gen.gi_yieldfrom is None


def test_typed_generator_expression_uses_live_closure_and_matching_globals(monkeypatch):
    import types
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    from recompyler.ir import _fork_entry_native, fork_entry

    namespace = {'offset': 2.5}
    exec('def make(values, scale): return (x * scale + offset for x in values)', namespace)
    make = namespace['make']
    assert list(make([2.0, 4.0], 0.5)) == [3.5, 4.5]

    handles = []
    install = _fork_entry_native.install

    def count_entries(function, code, entries, observed, provider, count, *options):
        handle = install(function, code, entries, observed, provider, True, *options)
        handles.append((code, handle))
        return handle

    monkeypatch.setattr(_fork_entry_native, 'install', count_entries)
    typed.compile_typed(make, generators=True)
    nested = next(handle for code, handle in handles if code.co_name == '<genexpr>')
    other = types.FunctionType(make.__code__, {'offset': 100.0})
    assert list(other([2.0, 4.0], 0.5)) == [101.0, 102.0]
    assert fork_entry.stats(nested)['calls'] == 0
    assert list(make([2.0, 4.0], 0.5)) == [3.5, 4.5]
    assert list(make([2.0, 4.0], 1.5)) == [5.5, 8.5]
    stats = fork_entry.stats(nested)
    assert (stats['start'], stats['resume'], stats['yield']) == (2, 4, 4)


def test_typed_generator_tuple_delegation_suspends_natively(monkeypatch):
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    from recompyler.ir import _fork_entry_native, fork_entry

    def delegate(values):
        yield from values

    install = _fork_entry_native.install

    def count_entries(function, code, entries, observed, provider, count, *options):
        return install(function, code, entries, observed, provider, True, *options)

    monkeypatch.setattr(_fork_entry_native, 'install', count_entries)
    typed.compile_typed(delegate, generators=True)
    a, b = object(), object()
    gen = delegate((a, b))
    assert next(gen) is a
    assert type(gen.gi_yieldfrom) is type(iter(()))
    assert next(gen) is b
    assert list(gen) == []
    assert fork_entry.stats(typed._HANDLES[delegate])['yield'] == 2


def test_typed_generator_preserves_a_captured_argument_cell():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def capture(value):
        yield value
        value = yield value
        yield lambda: value

    typed.compile_typed(capture, generators=True)
    original, replacement = object(), object()
    gen = capture(original)
    assert next(gen) is original
    assert next(gen) is original
    read = gen.send(replacement)
    assert read() is replacement
    assert gen.gi_frame.f_locals['value'] is replacement


def test_typed_generator_releases_dynamic_code_and_globals():
    import gc
    import weakref
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    def compile_dynamic():
        namespace = {'marker': object()}
        exec('def selected(): yield marker', namespace)
        selected = namespace['selected']
        assert typed.compile_typed(selected, generators=True)
        assert next(selected()) is namespace['marker']
        return weakref.ref(selected), weakref.ref(selected.__code__)

    function_ref, code_ref = compile_dynamic()
    gc.collect()
    assert function_ref() is None
    assert code_ref() is None


def test_typed_generator_declines_an_interpreted_method_stack():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork native generator entries')

    class Box:
        def method(self, value):
            return value

    def selected(box):
        return box.method((yield 9))

    gen = selected(Box())
    assert next(gen) == 9
    typed.compile_typed(selected, generators=True)
    value = object()
    with pytest.raises(StopIteration) as done:
        gen.send(value)
    assert done.value.value is value


def test_typed_difflib_rebind_keeps_small_integer_dicts_native(monkeypatch):
    import difflib
    import dis
    import random
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip('requires fork loop entries')

    rng = random.Random(3)
    words = [''.join(rng.choice('abcdefgh') for _ in range(rng.randint(2, 9)))
             for _ in range(700)]

    def ratio():
        return difflib.SequenceMatcher(None, words[:600], words[100:700]).ratio()

    expected = ratio()
    for _ in range(30):
        assert ratio() == expected
    function = difflib.SequenceMatcher.find_longest_match
    rebind = next(i.offset for i in dis.get_instructions(function)
                  if i.opname == 'STORE_FAST' and i.argval == 'j2lenget')
    def with_colliding_key():
        calls = []

        class Collision:
            def __hash__(self):
                return hash('x')

            def __eq__(self, other):
                caller = sys._getframe(1)
                calls.append((other, caller.f_locals['i']))
                return False

        matcher = difflib.SequenceMatcher(None, ['x'] * 20, [Collision()])
        return matcher.find_longest_match(0, 20, 0, 1), calls

    expected_callbacks = with_colliding_key()
    monkeypatch.setattr(typed, '_DEOPT_TRACE', None)
    monkeypatch.setattr(typed, '_DEOPT_TRACE_ADDRESS', 0)
    trace = typed.trace_deopts()
    typed.compile_typed(function)
    try:
        assert ratio() == expected
        assert trace[rebind] == 0
        assert with_colliding_key() == expected_callbacks
    finally:
        typed._HANDLES.pop(function).close()


def test_typed_dict_item_loop_runs_without_frame_sync(monkeypatch):
    import dis
    from recompyler.ir import typed

    def total(mapping):
        result = 0
        for key, value in mapping.items():
            result += key + value
        return result

    mapping = dict(enumerate(range(40, 60)))
    del mapping[3]
    expected = total(mapping)
    for _ in range(30):
        assert total(mapping) == expected
    monkeypatch.setattr(typed, '_SYNC_TRACE', None)
    monkeypatch.setattr(typed, '_SYNC_TRACE_ADDRESS', 0)
    trace = typed.trace_syncs()
    typed.compile_typed(total)
    try:
        assert total(mapping) == expected
        iteration = next(i.offset for i in dis.get_instructions(total) if i.opname == 'FOR_ITER')
        assert iteration not in trace
    finally:
        typed._HANDLES.pop(total).close()


def test_typed_dict_item_loop_preserves_mutation_and_finalizer_order():
    from recompyler.ir import typed

    def visit(mapping, change):
        for key, value in mapping.items():
            change(key)
            value = None

    def exercise(mode):
        events = []

        class Value:
            def __del__(self):
                events.append('finalize')

        mapping = {1: Value(), 2: 0}

        def change(key):
            events.append(key)
            if key == 1:
                del mapping[key]
                if mode == 'same size':
                    mapping[3] = 0

        try:
            visit(mapping, change)
        except RuntimeError as error:
            events.append(str(error))
        return events

    for _ in range(30):
        visit({1: 2}, lambda key: None)
    expected = {mode: exercise(mode) for mode in ('same size', 'smaller')}
    typed.compile_typed(visit)
    try:
        assert {mode: exercise(mode) for mode in expected} == expected
    finally:
        typed._HANDLES.pop(visit).close()


def test_typed_method_rebind_exposes_new_local_to_weakref_callback():
    import sys
    import weakref
    from recompyler.ir import typed

    def replace(receiver, watch):
        method = receiver.get
        watch(method)
        method = None
        return method

    def exercise():
        events = []
        refs = []

        def watch(method):
            def released(ref):
                events.append(sys._getframe(1).f_locals['method'])

            refs.append(weakref.ref(method, released))

        assert replace({}, watch) is None
        assert refs[0]() is None
        return events

    for _ in range(30):
        replace({}, lambda method: None)
    assert exercise() == [None]
    typed.compile_typed(replace)
    try:
        assert exercise() == [None]
    finally:
        typed._HANDLES.pop(replace).close()


def test_typed_dict_lookup_handles_unbound_descriptor_and_sparse_table(monkeypatch):
    import dis
    from recompyler.ir import typed

    def invoke(descriptor, mapping):
        return descriptor(mapping, 3)

    def lookup(mapping):
        return mapping.get(3)

    dense = {3: 4}
    sparse = dict.fromkeys(range(100), 4)
    for key in range(100):
        if key != 3:
            del sparse[key]

    for _ in range(20):
        assert invoke(dict.get, dense) == lookup(dense) == 4
    typed.compile_typed(invoke)
    try:
        assert invoke(dict.get, dense) == 4
    finally:
        typed._HANDLES.pop(invoke).close()

    monkeypatch.setattr(typed, '_SYNC_TRACE', None)
    monkeypatch.setattr(typed, '_SYNC_TRACE_ADDRESS', 0)
    trace = typed.trace_syncs()
    typed.compile_typed(lookup)
    try:
        call = next(i.offset for i in dis.get_instructions(lookup) if i.opname == 'CALL')
        assert lookup(dense) == 4
        assert call not in trace
        assert lookup(sparse) == 4
        assert trace[call][0] == 1
    finally:
        typed._HANDLES.pop(lookup).close()



def test_typed_list_tail_move_preserves_order_and_fallbacks(monkeypatch):
    from recompyler.ir import typed

    def move(chunks, line, width):
        used = 0
        while chunks:
            length = len(chunks[-1])
            if used + length > width:
                break
            line.append(chunks.pop())
            used += length
        return used

    items = ['prefix', '長' * 300, 'a', 'bc', 'def', 'g']
    for _ in range(40):
        assert move(items.copy(), [], 310) == 307

    events = []

    class Source(list):
        def __getitem__(self, index):
            events.append(('get', index))
            return super().__getitem__(index)

        def pop(self):
            events.append('pop')
            return super().pop()

    class Target(list):
        def append(self, item):
            events.append(('append', item))
            super().append(item)

    def exercise(source, destination, width):
        events.clear()
        result = move(source, destination, width)
        return result, type(result), list(source), list(destination), events.copy()

    def scenarios():
        return [
            exercise(items.copy(), [], 310),
            exercise(['é', ''], [], 1),
            exercise(Source(['a', 'bc']), Target(), 2),
            exercise(['a', 'bc'], Target(), 3),
        ]

    expected = scenarios()
    entries = typed.compile_typed(move)
    try:
        assert scenarios() == expected
        line = []
        chunks = [None]
        with pytest.raises(TypeError):
            move(chunks, line, 5)
        assert chunks == [None] and not line
        with monkeypatch.context() as patch:
            def replace_len(value):
                events.append(('len', value))
                return 3

            patch.setitem(move.__globals__, 'len', replace_len)
            assert exercise(['a', 'bc'], [], 4) == (3, int, ['a'], ['bc'], [('len', 'bc'), ('len', 'a')])
        if typed._on_fork():
            assert any(event == 4 for event, _, _ in entries)
    finally:
        typed._HANDLES.pop(move).close()


def test_typed_side_exit_preserves_false_stack_word():
    from recompyler.ir import typed

    if not typed._on_fork():
        pytest.skip("requires fork native frames")

    def round_is_over(acted, bets):
        over = acted[0] and acted[1] and bets[0] == bets[1]
        return 17 if over else 23

    for _ in range(200):
        assert round_is_over([True, True], [1, 1]) == 17
        assert round_is_over([False, True], [1, 1]) == 23
    typed.compile_typed(round_is_over)
    assert round_is_over([False, True], [1, 1]) == 23
    assert round_is_over([True, True], [1, 1]) == 17
