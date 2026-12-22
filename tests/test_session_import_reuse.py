"""Prove in-memory code reuse as well as the resulting import semantics."""
import importlib
import importlib.util
from importlib.machinery import SourceFileLoader
import os
from pathlib import Path
import subprocess
import sys
import warnings

import pytest

from recompyler._session_policy import SessionPolicy


@pytest.fixture
def session(tmp_path, monkeypatch):
    if sys.flags.safe_path:
        pytest.skip("project path disabled")
    monkeypatch.delenv("RECOMPYLER_JIT", raising=False)
    main = tmp_path / "main.py"
    main.write_bytes(b"import rp_cost\nprint(rp_cost.cost(2))\n")
    helper = tmp_path / "rp_cost.py"
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setattr(sys, "pycache_prefix", str(tmp_path / "private"))

    def make(body=b"value = 1\ndef cost(x): return value + x\n"):
        from recompyler._session_imports import SessionImports
        helper.write_bytes(body)
        raw, guard = SessionPolicy.read_source(str(main), native=True)
        policy = SessionPolicy(raw, str(main), guard=guard)
        assert policy.choose([])[0] == "local"
        if not policy.analysis.imports.watch or not policy.analysis.helpers["rp_cost"][1].watch:
            pytest.skip("needs native file and directory subscriptions")
        return policy, SessionImports(policy)

    yield make, helper
    sys.modules.pop("rp_cost", None)


def _import(cache):
    with cache:
        module = importlib.import_module("rp_cost")
    assert sys.modules.pop(module.__name__) is module
    assert type(module.__loader__) is SourceFileLoader
    assert "get_code" not in vars(module.__loader__)
    return module


def test_only_code_reused_and_events_rechecked_at_import(session):
    make, helper = session
    policy, cache = make()
    first = _import(cache)
    assert (cache.compiled, cache.hits) == (1, 0)
    first.value = 40
    assert policy.choose([])[0] == "local"
    second = _import(cache)
    assert (cache.compiled, cache.hits) == (0, 1)
    assert first is not second and first.__spec__ is not second.__spec__
    assert first.cost is not second.cost and first.cost.__code__ is second.cost.__code__
    assert first.cost(2) == 42 and second.cost(2) == 3
    # A save after routing must invalidate the entry before IMPORT_NAME.
    assert policy.choose([])[0] == "local"
    helper.write_bytes(helper.read_bytes().replace(b"1", b"9"))
    assert _import(cache).cost(2) == 11
    assert cache.hits == 0
    assert policy.choose([]) == ("process", "changed-helper")


def test_late_loader_patch_keeps_control(session, monkeypatch):
    make, _ = session
    policy, cache = make()
    _import(cache)
    original = SourceFileLoader.get_code

    def custom(loader, name):
        if name == "rp_cost":
            return compile("value = 53", loader.path, "exec")
        return original(loader, name)

    monkeypatch.setattr(SourceFileLoader, "get_code", custom)
    assert policy.choose([])[0] == "local"
    assert _import(cache).value == 53
    assert cache.hits == 0


def test_explicit_encoding_uses_normal_loader(session):
    make, _ = session
    policy, cache = make(b"# coding: latin-1\nvalue = '\xe9'\n")
    assert not policy.analysis.sources
    assert _import(cache).value == "\xe9"
    assert not cache.hits and not cache.compiled


def test_recompilation_diagnostics_are_not_suppressed(session):
    make, _ = session
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SyntaxWarning)
        policy, cache = make(b"value = 1 is 2\n")
    for _ in range(2):
        assert policy.choose([])[0] == "local"
        with pytest.warns(SyntaxWarning):
            assert _import(cache).value is False
        assert not cache.compiled and not cache.hits


def test_event_after_resolution_disables_cached_loader(session):
    make, helper = session
    policy, cache = make()
    _import(cache)
    assert policy.choose([])[0] == "local"
    with cache:
        spec = importlib.util.find_spec("rp_cost")
        helper.write_bytes(b"value = 99\n")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.value == 99
        assert not cache.hits


def test_audit_hook_registered_between_jobs_sees_real_import(session):
    # Audit hooks cannot be removed. Exercise the transition in a child
    # interpreter so subsequent tests retain normal native eligibility.
    make, helper = session
    make()
    probe = """
import importlib, os, sys
from recompyler._session_policy import SessionPolicy
from recompyler._session_imports import SessionImports
path = sys.argv[1]
sys.path.insert(0, os.path.dirname(path))
raw, guard = SessionPolicy.read_source(path, native=True)
policy = SessionPolicy(raw, path, guard=guard)
cache = SessionImports(policy)
def job():
    assert policy.choose([])[0] == 'local'
    with cache:
        importlib.import_module('rp_cost')
    sys.modules.pop('rp_cost')
job()
assert cache.compiled == 1
reads = []
def observe(event, args):
    if event == 'open' and args[0] == sys.argv[2]:
        reads.append(event)
sys.addaudithook(observe)
job()
assert not cache.hits and not cache.compiled
assert len(reads) >= 2  # policy validation and source loading
"""
    env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
               PYTHON_JIT="0")
    subprocess.run([sys.executable, "-B", "-c", probe, str(helper.with_name("main.py")),
                    str(helper)], cwd=helper.parent, env=env, check=True, timeout=15)
