"""S120 static instructions remain separate from runtime and default accounts."""
import hashlib
import json
import pytest

ASM = '''.globl body
.type body,@function
body:
.Lloop:
    testl %eax, %eax
    jne .Lslow
    addq $1, %rax
    jmp .Lloop
.Lslow:
    callq _Py_HandlePending
    jmp .Lloop
.size body, .-body
.type other,@function
other:
    vfmadd132sd %xmm1, %xmm2, %xmm3
    retq
.size other, .-other
'''


def test_static_cold_calls_are_upper_bounds_not_hot_calls():
    from bench.libs.instruction_account import analyze_assembly
    row = analyze_assembly(ASM, 'body')
    assert row['instructions'] == 6 and row['totals']['call'] == 1
    outer = max(row['loops'], key=lambda loop: loop['instructions'])
    assert outer['static_calls_upper_bound'] == 1
    assert outer['fallthrough_calls'] == 0
    assert outer['fallthrough_instructions'] == 4
    assert row['totals']['fma'] == 0
    assert row['dynamic_calls'] is None


def test_unconditional_calls_fail_zero_call_budget():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    text = ASM.replace('    jne .Lslow', '    callq helper')
    row = analyze_assembly(text, 'body')
    assert not check_budget(row, max_loop_calls=0)['passed']
    assert check_budget(analyze_assembly(ASM, 'body'), max_loop_calls=0)['passed']


def test_unresolved_fallthrough_path_cannot_pass_call_gate():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    text = '''body:
.Lloop:
    je .Lback
    jmp *%rax
.Lback:
    jmp .Lloop
'''
    row = analyze_assembly(text, 'body')
    assert row['loops'][0]['fallthrough_calls'] is None
    assert not check_budget(row, max_loop_calls=0)['passed']


def test_fma_and_instruction_budgets_fail_and_missing_function_refuses():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    assert not check_budget(analyze_assembly(ASM, 'other'))['passed']
    assert not check_budget(analyze_assembly(ASM, 'body'), max_inner_instructions=3)['passed']
    with pytest.raises(ValueError, match='function'):
        analyze_assembly(ASM, 'absent')


def test_msvc_scopes_functions_and_counts_signed_divides_atomics():
    from bench.libs.instruction_account import analyze_assembly
    text = '''body PROC
$LL1@body:
    lock inc DWORD PTR [rax]
    idiv rcx
    divsd xmm0, xmm1
    jne SHORT $LL1@body
    ret 0
body ENDP
other PROC
    call helper
other ENDP
'''
    row = analyze_assembly(text, 'body')
    assert row['instructions'] == 5
    assert row['totals']['call'] == 0
    assert row['totals']['atomic'] == row['totals']['int_div'] == row['totals']['fp_div'] == 1


def test_instruction_manifest_keeps_provenance_and_rejects_mismatch(tmp_path):
    from bench.libs.instruction_account import load_instruction_accounts
    (tmp_path/'body.asm').write_text(ASM)
    data = dict(source_sha256='a'*64, functions=[dict(workload='nbody', function='module:hot',
        symbol='body', assembly_file='body.asm', artifact_sha256='b'*64, body_address='0x1234')])
    path=tmp_path/'instructions.json';path.write_text(json.dumps(data))
    rows=load_instruction_accounts(path, 'a'*64, ['nbody'])
    row=rows['nbody'][0]
    assert row['function']=='module:hot' and row['source_sha256']=='a'*64
    assert row['assembly_sha256']==hashlib.sha256((tmp_path/'body.asm').read_bytes()).hexdigest()
    assert row['artifact_sha256']=='b'*64 and row['body_address']=='0x1234'
    assert row['provenance_verified'] is False
    with pytest.raises(ValueError, match='source'):
        load_instruction_accounts(path, 'c'*64, ['nbody'])
    with pytest.raises(ValueError, match='workload'):
        load_instruction_accounts(path, 'a'*64, ['other'])


def test_account_summary_exposes_instruction_accounts_and_unknown_inventory():
    from bench.libs.account import summary
    row=dict(name='nbody',samples=[],instruction_accounts=[dict(function='m:f',dynamic_calls=None)])
    report=summary([row,dict(name='other',samples=[])])
    assert report['instruction_accounts']=={'nbody':row['instruction_accounts']}
    assert report['instruction_accounts_unavailable']==['other']


def test_account_cli_attaches_offline_instructions_without_worker_options(tmp_path,monkeypatch):
    import sys
    from types import SimpleNamespace
    from bench.libs import account,programs
    (tmp_path/'body.asm').write_text(ASM)
    path=tmp_path/'instructions.json';path.write_text(json.dumps(dict(source_sha256='a'*64,
        functions=[dict(workload='nbody',function='m:f',symbol='body',assembly_file='body.asm')])))
    monkeypatch.setattr(account,'ensure_counter',lambda:None)
    monkeypatch.setattr(account,'source_fingerprint',lambda:'a'*64)
    monkeypatch.setattr(programs,'manifest',lambda split:{'nbody':SimpleNamespace(repeats=1)})
    calls=[]
    def run(*args,**options):
        calls.append(options);return dict(name='nbody',status='ok',samples=[])
    monkeypatch.setattr(account,'run_accounts',run)
    out=tmp_path/'result.json'
    monkeypatch.setattr(sys,'argv',['account','--only','nbody','--output',str(out),
        '--instruction-listings',str(path)])
    assert account.main()==0
    result=json.loads(out.read_text())
    assert result['rows'][0]['instruction_accounts'][0]['function']=='m:f'
    assert 'instruction_listings' not in calls[0] and calls[0]['worker_arguments']==()


def test_scoreboard_routes_instruction_option_without_measuring(tmp_path, monkeypatch):
    import sys
    from bench.libs import account, scoreboard_runner
    calls=[]
    monkeypatch.setattr(scoreboard_runner, 'main', lambda args:calls.append(args) or 0)
    path=tmp_path/'instructions.json'
    monkeypatch.setattr(sys,'argv',['account','--split','cpu_scoreboard','--only','nbody',
        '--pypy','existing.exe','--output',str(tmp_path/'out.json'),'--instruction-listings',str(path)])
    assert account.main()==0
    option=calls[0].index('--instruction-listings')
    assert calls[0][option+1]==str(path)


def test_instruction_listing_opaque_bytes_and_duplicate_inventory_refuse(tmp_path):
    from bench.libs.instruction_account import analyze_assembly, load_instruction_accounts
    with pytest.raises(ValueError, match='opaque'):
        analyze_assembly('body:\n.byte 232\nretq', 'body')
    (tmp_path/'body.asm').write_text(ASM)
    item=dict(workload='nbody',function='m:f',symbol='body',assembly_file='body.asm')
    path=tmp_path/'instructions.json'
    path.write_text(json.dumps(dict(source_sha256='a'*64,functions=[item,item])))
    with pytest.raises(ValueError,match='duplicate'):
        load_instruction_accounts(path,'a'*64,['nbody'])


def test_asmcheck_cli_returns_budget_failure_and_saved_json(tmp_path, capsys):
    import importlib.util
    from pathlib import Path
    spec=importlib.util.spec_from_file_location('product_asmcheck',Path(__file__).resolve().parents[1]/'tools/asmcheck.py')
    tool=importlib.util.module_from_spec(spec);spec.loader.exec_module(tool)
    path=tmp_path/'body.asm';path.write_text(ASM)
    output=tmp_path/'out.json'
    assert tool.main([str(path),'--function','body','--max-loop-calls','0','--output',str(output)])==0
    assert json.loads(output.read_text())['budget']['passed']
    assert tool.main([str(path),'--function','other'])==1
    assert json.loads(capsys.readouterr().out.split('\n}\n')[0]+'\n}')['symbol']=='body'


def test_scoreboard_renders_instruction_account_separately_from_default_count():
    from bench.libs.instruction_account import analyze_assembly
    from bench.libs.scoreboard_runner import summarize, render, ENGINES
    instructions=analyze_assembly(ASM,'body');instructions['function']='m:f'
    samples=[{engine:dict(status='ok',seconds=1,digest='same',installed=0,installed_ids=[]) for engine in ENGINES} for _ in range(3)]
    result=summarize([dict(name='nbody',samples=samples,instruction_accounts=[instructions])],['nbody'])
    assert result['headline']['installed_default']==0
    assert result['account_summary']['instruction_accounts']['nbody'][0]['totals']['call']==1
    text=render(dict(summary=result))
    assert 'Instruction accounts' in text and 'm:f' in text
    assert 'upper bound' in text and 'not measured branch hotness' in text


def test_predeclared_global_function_does_not_leak_into_selected_body():
    from bench.libs.instruction_account import analyze_assembly
    text='.globl body\n.globl other\nbody:\nretq\nother:\ncallq helper\nretq'
    row=analyze_assembly(text,'body')
    assert row['instructions']==1 and row['totals']['call']==0


def test_unlocked_rmw_and_register_exchange_are_not_atomic():
    from bench.libs.instruction_account import analyze_assembly
    row=analyze_assembly('body:\nxchgq %rax, %rax\ncmpxchgq %rcx, (%rax)\nxaddq %rax, (%rcx)\nretq','body')
    assert row['totals']['atomic']==0
    assert analyze_assembly('body:\nxchgq %rax, (%rcx)\nretq','body')['totals']['atomic']==1


def test_indirect_unresolved_branch_cannot_certify_absence_of_loops():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    row=analyze_assembly('body:\njmpq *%rax','body')
    assert not check_budget(row,max_loop_calls=0)['passed']


def test_render_preserves_existing_unicode_dash():
    from bench.libs.scoreboard_runner import summarize, render, ENGINES
    samples=[{engine:dict(status='ok',seconds=1,digest='same',installed=0,installed_ids=[]) for engine in ENGINES} for _ in range(3)]
    text=render(dict(summary=summarize([dict(name='nbody',samples=samples)],['nbody'])))
    assert chr(0x2014) in text and chr(0xe2)+chr(0x20ac)+chr(0x201d) not in text


def test_outlined_indirect_slow_exit_does_not_block_closed_loop_path():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    row=analyze_assembly('body:\n.Lloop:\ntestq %rax, %rax\nje .Lslow\njmp .Lloop\n.Lslow:\njmpq *%rax','body')
    assert row['unresolved_branches'] and row['loops'][0]['fallthrough_calls']==0
    assert check_budget(row,max_loop_calls=0)['passed']

def test_layout_backwards_transfer_does_not_hide_real_innermost_loop():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    text = '''body:
    jmp .Louter
.Lupdate:
    addq $1, %rcx
    je .Ldone
.Louter:
    movl $4, %eax
.Lpair:
    decl %eax
    jne .Lpair
    je .Lupdate
    jmp .Ldone
.Ldone:
    retq
'''
    row = analyze_assembly(text, 'body')
    assert [(loop['header'], loop['latches'], loop['inner']) for loop in row['loops']] == [
        (3, [2], False), (4, [5], True),
    ]
    inner = row['loops'][1]
    assert inner['instructions'] == inner['fallthrough_instructions'] == 2
    assert check_budget(row, max_loop_calls=0, max_inner_instructions=2)['passed']
    assert not check_budget(row, max_inner_instructions=1)['passed']


def test_irreducible_cycles_cannot_pass_aware_budgets():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    text = '''body:
    je .Lright
.Lleft:
    jmp .Lright
.Lright:
    jne .Lleft
.Lknown:
    decl %eax
    jne .Lknown
    retq
'''
    row = analyze_assembly(text, 'body')
    assert row['irreducible_branches']
    assert any(loop['header'] == 3 for loop in row['loops'])
    assert not check_budget(row, max_loop_calls=0)['passed']
    assert not check_budget(row, max_inner_instructions=20)['passed']


def test_unresolved_branch_cannot_certify_an_empty_instruction_budget():
    from bench.libs.instruction_account import analyze_assembly, check_budget
    row = analyze_assembly('body:\njmpq *%rax', 'body')
    assert not check_budget(row, max_inner_instructions=20)['passed']
