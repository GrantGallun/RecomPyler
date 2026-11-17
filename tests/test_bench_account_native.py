"""Neutral harness counters use C audit hooks, not a Python per-event callback."""
import sys
import pytest
counter=pytest.importorskip('bench.libs._account_native',reason='optional benchmark helper; tools/build_bench_account.py')


def test_compile_audit_and_module_counts_are_exact_after_bootstrap():
    counter.start()
    before=counter.snapshot()
    compile('value=42','counter-fixture','exec')
    after=counter.snapshot()
    assert after['compile_calls_after_bootstrap']==before['compile_calls_after_bootstrap']+1
    ours=sum(type(name) is str and (name=='recompyler' or name.startswith('recompyler.')) for name in sys.modules)
    assert after['modules_total_ours']==ours
    assert after['modules_total_stock']+ours==sum(type(name) is str for name in sys.modules)


def test_start_is_idempotent_and_snapshot_never_imports_product_modules():
    counter.start();before=tuple(sys.modules)
    counter.start();counter.snapshot()
    assert tuple(sys.modules)==before


def test_source_file_compilation_is_separate_from_dynamic_compile():
    counter.start();before=counter.snapshot()
    compile('value=42','<dynamic fixture>','exec')
    middle=counter.snapshot()
    compile('value=42','cached-source-fixture.py','exec')
    after=counter.snapshot()
    assert after['compile_calls_after_bootstrap']==before['compile_calls_after_bootstrap']+2
    assert middle['compile_source_calls_after_bootstrap']==before['compile_source_calls_after_bootstrap']
    assert after['compile_source_calls_after_bootstrap']==before['compile_source_calls_after_bootstrap']+1
