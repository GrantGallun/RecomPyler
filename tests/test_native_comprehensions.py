"""Native private records, comprehensions and their import dependencies."""
import ast
import subprocess
import sys

import pytest

from recompyler import _native_comprehensions as comp
from test_native_engine import engine, settings
from test_native_run import launch


DECL = """from enum import Enum
from dataclasses import dataclass
from typing import List
class Mode(Enum):
    RED = 17
    BLUE = 0
    OTHER = 89
@dataclass
class Job:
    key: int
    weight: int
    flag: bool
    mode: Mode
    links: List[int]
"""


def schedule(repeats, groups, stride):
    return DECL + f"""
class Queue:
    def __init__(self, jobs: List[Job]):
        self.pending: List[Job] = []
        self.load(jobs)

    def load(self, jobs):
        todo = [x for x in jobs if not self.skip(x)]
        table = {{x.key: x for x in todo}}
        related = {{x.key: [table.get(k) for k in x.links] for x in todo}}
        order = [(self.ready(related[x.key]), x.weight, x.key) for x in todo]
        order.sort()
        self.pending = [table[p[-1]] for p in order]

    def skip(self, job):
        return job.mode == Mode.BLUE and job.flag

    def ready(self, others):
        return any(item.flag for item in others if item)

def create(n):
    rows = []
    nkey = -3
    for i in range(n):
        for mode in Mode:
            for flag in [False, True]:
                refs = [row.key for row in rows[::{stride}]]
                rows.append(Job(nkey, (nkey * 17) % 29 - 11, flag, mode, refs))
                nkey += 1
    return rows

jobs = create({groups})
print(hash(tuple(tuple(j.weight for j in Queue(jobs).pending) for repeat in range({repeats}))))
"""


def compare(launch, source, *, native=True):
    tree = ast.parse(source)
    before = ast.dump(tree)
    plan = comp.lower(tree)
    assert ast.dump(tree) == before
    if native:
        assert plan is not None and plan == comp.lower(ast.parse(source))
    ref = subprocess.run([sys.executable, '-I', '-c', source], capture_output=True, timeout=15)
    for fresh, mode in [(True, b'native-cold'), (False, b'native-run')]:
        r = launch(source if fresh else None, bare=native and not fresh)
        assert (r.returncode, r.stdout) == (ref.returncode, ref.stdout), r.stderr
        if native:
            assert not ref.returncode and b'mode=' + mode in r.stderr, r.stderr
        else:
            assert b'mode=native-' not in r.stderr
            if ref.returncode:
                assert ref.stderr.splitlines()[-1].split(b':')[0] in r.stderr


@pytest.mark.parametrize('repeat,groups,stride', [(0, 2, 1), (1, 0, 2), (1, 1, 3), (73, 5, 1), (234, 11, 4)])
def test_independent_nested_projection(launch, repeat, groups, stride):
    compare(launch, schedule(repeat, groups, stride))


TABLE = DECL + """
def workload():
    rows = [Job(4, 17, False, Mode.BLUE, []), Job(-2, -1, True, Mode.RED, []),
            Job(4, 39, True, Mode.OTHER, [])]
    index = {row.key: row for row in rows}
    row = 11
    keep = [row for row in rows if row.flag]
    return index[4].weight + index[-2].weight + row + len(keep)
print(workload())
"""


def test_last_write_and_comprehension_scope(launch):
    compare(launch, TABLE)


def test_missing_key_replays(launch):
    compare(launch, TABLE.replace('index[4]', 'index[71]'), native=False)


@pytest.mark.parametrize('n', [0, 1, 2, 31])
def test_guard_writes_to_preexisting_alias(launch, n):
    program = DECL + f"""
def charge(rows):
    rows[0].weight += 1
    return rows
items = [Job(1, 0, True, Mode.RED, [])]
print(hash(tuple(tuple(j.weight for j in charge(items)) for i in range({n}))), items[0].weight)
"""
    compare(launch, program, native=n == 0)


@pytest.mark.parametrize('first', [True, False])
def test_any_is_lazy(launch, first):
    source = DECL + f"""
def query():
    rows = [Job(0, 2, {first}, Mode.BLUE, []), Job(1, 3, False, Mode.RED, [])]
    lookup = {{job.key: job for job in rows if job.key == 0}}
    return any(lookup[job.key].flag for job in rows)
print(query())
"""
    compare(launch, source, native=first)


@pytest.mark.parametrize('old,new', [
    ('RED = 17', 'RED = 0'),
    ('weight: int', 'weight: int = 1'),
    ('@dataclass', '@dataclass(frozen=True)'),
    ('Job(4, 17', 'Job(4, True'),
    ('row.key: row', 'row.weight: row'),
    ('row.flag]', 'row == rows[0]]'),
])
def test_conservative_declaration_and_key_fallback(launch, old, new):
    compare(launch, TABLE.replace(old, new), native=False)


@pytest.mark.parametrize('module', ['dataclasses', 'typing', 'enum', 'inspect', 'copy', 're'])
def test_recheck_imports_even_when_resident(engine, tmp_path, module):
    path = tmp_path / 'schedule.py'
    path.write_text(schedule(17, 3, 2))
    expected = subprocess.check_output([sys.executable, '-I', path])
    for route in ('child', 'native', 'reused'):
        r = engine.run(path)
        assert r.route == route and r.stdout == expected, r
    alternate = tmp_path / (module + '.py')
    alternate.write_text("raise RuntimeError('observed local provider')\n")
    r = engine.run(path)
    assert r.route == 'child' and r.returncode and b'observed local provider' in r.stderr, r
    alternate.unlink()
    r = engine.run(path)
    assert r.route in ('native', 'reused') and r.stdout == expected, r


PLAIN = """class Ticket:
    def __init__(self, rank, serial):
        self.rank = rank
        self.serial = serial

def arrange(n):
    rows = []
    for i in range(n):
        rows.append(Ticket(i % 7 - 3, 1000 - i))
    pairs = [(row.rank, row.serial) for row in rows if row.serial % 3 != 0]
    pairs.sort()
    return pairs

print(hash(tuple(row[1] for row in arrange(LIMIT))))
"""


@pytest.mark.parametrize('n', [0, 1, 15, 86, 239])
def test_direct_class_without_imports(launch, n):
    compare(launch, PLAIN.replace('LIMIT', str(n)))


@pytest.mark.parametrize('bad', [
    TABLE.replace('class Mode', 'before = Mode.BLUE\nclass Mode'),
    TABLE.replace('Mode', 'hash'),
    TABLE.replace('RED = 17', 'mro = 17'),
    TABLE.replace('weight: int', 'weight: call()'),
    TABLE.replace('from enum import Enum', 'from local import Enum'),
    TABLE.replace('row.flag]', 'row.weight == row]'),
])
def test_unsupported_declaration_and_comparison(bad):
    assert comp.lower(ast.parse(bad)) is None


@pytest.mark.parametrize('kind', ['package', 'file'])
def test_shadow_before_first_plan(engine, tmp_path, kind):
    path = tmp_path / 'case.py'
    path.write_text(TABLE)
    provider = tmp_path / 'dataclasses.py'
    if kind == 'package':
        provider = tmp_path / 'dataclasses' / '__init__.py'
        provider.parent.mkdir()
    provider.write_text("raise RuntimeError('app provider')\n")
    r = engine.run(path)
    assert r.route == 'child' and r.returncode and b'app provider' in r.stderr
    provider.unlink()
    if kind == 'package':
        provider.parent.rename(tmp_path / 'saved_provider')
    for mode in ('child', 'native', 'reused'):
        r = engine.run(path)
        assert r.route == mode and not r.returncode and r.stdout.strip() == b'51', r
