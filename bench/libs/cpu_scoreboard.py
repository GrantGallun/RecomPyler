"""S107 exact-check comparisons and gap-to-C opportunity ranking.

Ratios here are runtime(us)/runtime(opponent), so smaller is faster. Warm PyPy
work excludes its process startup and disclosed warmup; cold includes startup.
"""
import math
from .workloads import output_digest


def parse_checks(stdout):
    checks={}
    for line in stdout.splitlines():
        if not line.startswith('check '):continue
        fields=line.split()
        if len(fields)!=3 or fields[1] in checks:raise ValueError('invalid or duplicate check')
        value=fields[2]
        checks[fields[1]]=float.fromhex(value) if '0x' in value.lower() else int(value)
    if not checks:raise ValueError('no output checks')
    return dict(sorted(checks.items()))


def checks_digest(checks):return output_digest(dict(sorted(checks.items())))


def comparison(*,default,pypy_warm,c):
    result={}
    for name,opponent in [('pypy_warm',pypy_warm),('c',c)]:
        result['us_over_'+name]=None
        if opponent is None:continue
        if default['digest']!=opponent['digest']:raise ValueError('output differs from opponent')
        values=(default['seconds'],opponent['seconds'])
        if any(not math.isfinite(value) or value<=0 for value in values):raise ValueError('positive finite whole/work times required')
        result['us_over_'+name]=values[0]/values[1]
    return result


def rank_opportunities(rows):
    total=math.fsum(row['us_seconds'] for row in rows)
    if not total or any(not math.isfinite(row['us_seconds']) or row['us_seconds']<=0 for row in rows):raise ValueError('positive finite us times required')
    ranked=[]
    for row in rows:
        c=row['c_seconds']
        if c is not None and (not math.isfinite(c) or c<=0):raise ValueError('positive finite C time required')
        share=row['us_seconds']/total;gap=row['us_seconds']/c if c is not None else None
        ranked.append(dict(row,time_share=share,gap_to_c=gap,gap_times_share=gap*share if gap is not None else None))
    ranked.sort(key=lambda row:row['gap_times_share'] if row['gap_times_share'] is not None else -1,reverse=True)
    for index,row in enumerate(ranked,1):row['rank']=index
    return ranked


def typed_cython_reference(name):
    """S116 inventory only: no matched CPU-scoreboard typed ports are supplied.

    The steering nbody reference is a different kernel and output contract;
    its timings cannot be scaled or inserted into these measured columns.
    """
    if name=='nbody':
        from .cpu_c_fixtures import PARAMETERS,REPETITIONS
        return dict(status='unavailable',reasons=['typed-Cython workload mismatch: S116 12-body kernel differs from S107 C-matched driver'],
            reference='evidence/claude-cython/nb_cyt.pyx and RESULT.md (S116)',
            available_workload=dict(bodies=12,steps=120,calls=64),
            required_workload=dict(PARAMETERS[name],repetitions=REPETITIONS[name]))
    return dict(status='unavailable',reasons=['no existing matched typed-Cython port supplied; no new port, build or download'])
