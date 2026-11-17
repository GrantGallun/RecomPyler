"""Offline S120 x86 assembly instruction account. Never compiles or runs targets."""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench.libs.instruction_account import analyze_assembly, check_budget


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file',type=Path)
    parser.add_argument('--function',required=True,help='exact assembly symbol; prevents cross-function counts')
    parser.add_argument('--max-loop-calls',type=int,help='fall-through CFG calls; unresolved paths fail, static cold sites excluded')
    parser.add_argument('--max-inner-instructions',type=int,help='static listed instruction upper bound')
    parser.add_argument('--output',type=Path,help='JSON account; use .cache or workspace evidence')
    args=parser.parse_args(argv)
    raw=args.file.read_bytes()
    row=analyze_assembly(raw.decode('utf-8-sig'),args.function)
    row['assembly_sha256']=hashlib.sha256(raw).hexdigest()
    row['budget']=check_budget(row,max_loop_calls=args.max_loop_calls,max_inner_instructions=args.max_inner_instructions)
    text=json.dumps(row,indent=2)
    if args.output:args.output.write_text(text,encoding='utf-8')
    print(text)
    return int(not row['budget']['passed'])


if __name__=='__main__':raise SystemExit(main())
