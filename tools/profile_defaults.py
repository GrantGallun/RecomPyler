"""Count TRAIN workload function identities without recording arguments/times."""
import argparse
import ctypes
import json
import os
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT));sys.path.insert(0,str(ROOT/'src'))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--only',nargs='+')
    parser.add_argument('--repeats',type=int,default=64)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    if args.repeats<1:parser.error('positive repeat count required')
    if os.name=='nt':ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(),0x4000)
    from bench.libs.workloads import workloads,output_digest
    from bench.libs.diagnose import collect_calls,public_row
    cases=workloads();rows=[]
    for name in args.only or cases:
        case=cases[name]
        try:
            run=case.prepare();expected=output_digest(run())
            def repeated():
                result=None
                for _ in range(args.repeats):
                    result=run()
                    if output_digest(result)!=expected:raise AssertionError('profile workload output changed')
                return result
            value,observed=collect_calls(repeated,case.package,include_driver=name=='numpy_loop')
            if output_digest(value)!=expected:raise AssertionError('profile digest changed')
            functions=[]
            for row in sorted(observed,key=lambda row:-row['calls']):
                function=row['function']();code=row['code']()
                detail=public_row(row)
                detail['still_live']=function is not None and code is not None and function.__code__ is code
                detail['hot']=row['calls']>=100
                functions.append(detail)
            row=dict(name=name,status='ok',repeats=args.repeats,digest=expected,functions=functions,
                     hot=sum(f['hot'] and f['still_live'] for f in functions))
        except ModuleNotFoundError as error:
            row=dict(name=name,status='unavailable',reason=str(error))
        rows.append(row)
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(rows,indent=2))
        print(name,row['status'],'hot='+str(row.get('hot',0)),flush=True)
    return int(any(row['status']!='ok' for row in rows))


if __name__=='__main__':raise SystemExit(main())
