"""C-port-matched Python fixtures using existing read-only source and drivers.

No C code is generated. The static DRIVERS literal is read without executing
run_baseline.py, which would write to its origin. Original C/Python parameters
are retained. Earlier CPU presets are unchanged.
"""
import ast
from contextlib import redirect_stdout
from functools import partial
import hashlib
import io
import json
import os
from pathlib import Path
from .cpu_programs import NAMES,LONG_REPEATS,load_fixture,prepare as prepare_cpu
from .workloads import Workload
from .runner import ROOT

PORTS={'nbody':'nbody','spectral_norm':'spectral_norm','richards':'richards','raytrace':'raytrace','float':'float_bench','fannkuch':'fannkuch','scimark':'scimark'}
PARAMETERS={'nbody':{'bodies':5,'steps':20000,'dt':.01},'spectral_norm':{'n':130,'AtA_iterations':10},'float':{'points':100000},'fannkuch':{'n':9},'raytrace':{'width':100,'height':100},'richards':{'iterations':1,'idle_count':10000},'scimark':{'SOR':[100,100,10],'sparse':[1000,50000,1],'SOR_sparse_inputs':'zero initialized','MonteCarlo':100000,'LU':[100,100,7],'FFT_real_values':2048,'FFT_forward_inverse_pairs':50}}
REPETITIONS={'nbody':256,'spectral_norm':64,'richards':128,'raytrace':8,'float':256,'fannkuch':32,'scimark':32}


def c_root():return Path(os.environ.get('RECOMPYLER_C_BASELINE','D:/Code/Datathon/recompyler-coverage/c-baseline'))


def drivers():
    data=(c_root()/'run_baseline.py').read_bytes();key=hashlib.sha256(data).hexdigest()
    directory=ROOT/'.cache/c-driver-text';directory.mkdir(parents=True,exist_ok=True)
    path=directory/(key+'.json')
    try:
        cached=json.loads(path.read_text());values=cached['drivers']
        serialized=json.dumps(values,sort_keys=True).encode()
        if (cached['sha256']==hashlib.sha256(serialized).hexdigest()
                and type(values) is dict and all(type(name) is str and type(value) is str for name,value in values.items())):return values
    except (OSError,ValueError,KeyError,TypeError):pass
    if os.environ.get('RECOMPYLER_BENCH_LOAD_ONLY')=='1':raise ModuleNotFoundError('offline C driver text required')
    tree=ast.parse(data)
    for node in tree.body:
        if isinstance(node,ast.Assign) and any(isinstance(target,ast.Name) and target.id=='DRIVERS' for target in node.targets):
            values=ast.literal_eval(node.value)
            path.write_text(json.dumps(dict(drivers=values,sha256=hashlib.sha256(json.dumps(values,sort_keys=True).encode()).hexdigest())))
            return values
    raise ValueError('existing DRIVERS literal missing')


def identity():
    digest=hashlib.sha256()
    for path in [c_root()/'run_baseline.py',c_root()/'common.h',*(c_root()/(port+suffix) for port in PORTS.values() for suffix in ('.c','.exe'))]:
        digest.update(str(path.resolve()).encode());digest.update(path.read_bytes() if path.is_file() else b'unavailable')
    return digest.hexdigest()


def prepare(name):
    if name not in PORTS:return prepare_cpu(name)
    from .cpu_scoreboard import parse_checks
    corpus=c_root().parent/'corpus/pyperformance-1.14.0/benchmarks'
    module=load_fixture(name,corpus=corpus)
    # The original driver's helper functions print only exact checks plus times.
    # Times are discarded; all languages expose precisely these check values.
    source='def _scoreboard_run(_REPS):\n'+''.join('    '+line+'\n' for line in drivers()[name].splitlines())
    namespace=module.__dict__
    import time
    namespace.update(_time=time,
        _hex=lambda key,value:print('check',key,float(value).hex()),_best=min)
    from .fixture_bytecode import prepared_code
    exec(prepared_code(source.encode(),name+'-c-driver'),namespace)
    function=namespace['_scoreboard_run']
    saved=[(list(position),list(velocity)) for position,velocity,mass in module.SYSTEM] if name=='nbody' else None
    def run():
        if saved is not None:
            for (position,velocity,mass),(old_position,old_velocity) in zip(module.SYSTEM,saved):
                position[:]=old_position;velocity[:]=old_velocity
        if name=='richards':
            # Keep the same work-area identity for a warmed JIT, but release the
            # preceding batch's task chain just as a fresh process does.
            module.taskWorkArea.taskList=None
            module.taskWorkArea.taskTab[:]=[None]*len(module.taskWorkArea.taskTab)
            module.taskWorkArea.holdCount=module.taskWorkArea.qpktCount=0
        output=io.StringIO()
        with redirect_stdout(output):function(REPETITIONS[name])
        return parse_checks(output.getvalue())
    run.__module__=module.__name__;module._cpu_work=run
    return run


def workloads():
    return {name:Workload(name,'benchmark' if name=='poker' else '_recompyler_cpu_'+name,partial(prepare,name),1 if name in PORTS else LONG_REPEATS[name]) for name in NAMES}
