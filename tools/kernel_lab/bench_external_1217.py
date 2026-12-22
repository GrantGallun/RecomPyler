"""Exercise unmodified external library code. See docs/EXTERNAL-2026-12-17.md."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import site
import statistics as st
import subprocess as sp
import sys
import time

# Public entry points and fixed deterministic input generators. No compiler hints.
CASES = {
'chain': '''from chain import Chain
rows = [[(r * 17 + i**2) % 127 for i in range(21)] for r in range(5400)]
model = Chain(rows, 2).compile()
print(model.to_json())
''',
'engine': '''from engine import Value
results = []
for k in range(110):
    x = Value((k - 50) / 64)
    y = x
    for i in range(72):
        y = (y * 0.5 + x + 0.25).relu()
    y.backward()
    results.append((y.data, x.grad))
print(results)
''',
'merge_sort': '''from merge_sort import merge_sort
data = [(i * 3767) % 65537 for i in range(30000)]
print(merge_sort(data))
''',
'huffman': '''from huffman import HuffmanEncoder
from huffman_constants import REQUEST_CODES, REQUEST_CODES_LENGTH
encoder = HuffmanEncoder(REQUEST_CODES, REQUEST_CODES_LENGTH)
headers = [b"accept-encoding: gzip, deflate, br; example.org/data/" + str(i).encode() for i in range(5500)]
print(b"".join(encoder.encode(h) for h in headers).hex())
''',
'sudoku': '''import sudoku
for grid in (sudoku.grid1, sudoku.grid2) * 12:
    answer = sudoku.solve(grid)
    assert sudoku.solved(answer)
    print("".join(answer[s] for s in sudoku.squares))
''',
'qrcodegen': '''from qrcodegen import QrCode
for i in range(4):
    qr = QrCode.encode_text("shipment " + str(i) + " transit" * 18, QrCode.Ecc.MEDIUM)
    print(bytes(qr.get_module(x, y) for y in range(qr.get_size()) for x in range(qr.get_size())).hex())
''',
'sortedlist': '''from sortedlist import SortedList
index = SortedList()
for i in range(55000):
    index.add((i * 7919) % 65537)
print([index.pop(len(index) // 2) for _ in range(8000)])
print(list(index))
''',
'sunfish': '''import sunfish
searcher = sunfish.Searcher()
for depth, gamma, score, move in searcher.search(sunfish.hist):
    print((depth, gamma, score, move))
    if depth == 5:
        break
''',
'packaging': '''from packaging.version import Version
items = [Version(f"{i % 312}.{i % 23}.0rc{i % 31}") for i in range(9500)]
print([str(x) for x in sorted(items)])
''',
'openpyxl': '''from openpyxl import Workbook
ws = Workbook().active
for r in range(2200):
    ws.append([r * c for c in range(14)])
print(list(ws.values))
''',
'jinja2': '''from jinja2 import Template
tpl = Template("{% for x in data %}{{ x.label|upper|e }}:{{ x.cost|round(2) }};{% endfor %}")
print(tpl.render(data=[dict(label="A & B", cost=i/7) for i in range(18000)]))
''',
'dateutil': '''from dateutil.parser import parse
print([parse(f"Dec {i%28+1}, 2025 12:{i%60:02d}:00 UTC").isoformat() for i in range(1800)])
''',
'markdown': '''from markdown import markdown
doc = "\\n\\n".join(f"## Item {i}\\n\\n**bold** and [label](https://example.org/{i}) with \x60code\x60" for i in range(480))
print(markdown(doc))
''',
'pygments': '''from pygments import highlight
from pygments.lexers.python import PythonLexer
from pygments.formatters.html import HtmlFormatter
src = "".join(f"def f{i}(x):\\n    return x * {i} + 3\\n" for i in range(620))
print(highlight(src, PythonLexer(), HtmlFormatter()))
''',
'pypdf': '''from pypdf import PdfWriter, PdfReader
from io import BytesIO
doc = PdfWriter()
for i in range(460):
    doc.add_blank_page(width=600+i, height=800)
buf = BytesIO()
doc.write(buf)
buf.seek(0)
print([tuple(p.mediabox) for p in PdfReader(buf).pages])
''',
'networkx': '''import networkx as nx
graph = nx.grid_2d_graph(80, 80)
for start in [(0, 0), (21, 35), (79, 79), (47, 1)]:
    print(list(nx.single_source_dijkstra_path_length(graph, start).items()))
''',
}

SOURCES = [
  {
    "repo": "jsvine/markovify",
    "path": "markovify/chain.py",
    "sha": "b19e8e2ca8b0ddd2b62f02a12c1fa0b9a4eadac1",
    "id": "chain"
  },
  {
    "repo": "karpathy/micrograd",
    "path": "micrograd/engine.py",
    "sha": "afd82cc573777421cfec2437a402539a82b70203",
    "id": "engine"
  },
  {
    "repo": "TheAlgorithms/Python",
    "path": "sorts/merge_sort.py",
    "sha": "d960c8d7c20bcce79867ac528c1116021a0b3d52",
    "id": "merge_sort"
  },
  {
    "repo": "python-hyper/hpack",
    "path": "src/hpack/huffman.py",
    "sha": "1c55de02a76f3662dea15ec7461f4af2a466964d",
    "id": "huffman"
  },
  {
    "repo": "norvig/pytudes",
    "path": "py/sudoku.py",
    "sha": "2b887647fcbd086215f68cf5c7f7f0b540cdb1d9",
    "id": "sudoku"
  },
  {
    "repo": "nayuki/QR-Code-generator",
    "path": "python/qrcodegen.py",
    "sha": "f480934353d5aebaf4a09fc67fe68aa7cf89a21a",
    "id": "qrcodegen"
  },
  {
    "repo": "grantjenks/python-sortedcontainers",
    "path": "src/sortedcontainers/sortedlist.py",
    "sha": "aecf7871c9e39fc07881f624e921f849fdaf91bf",
    "id": "sortedlist"
  },
  {
    "repo": "thomasahle/sunfish",
    "path": "sunfish.py",
    "sha": "2157636c9512cedf13543b4045e542d68295f297",
    "id": "sunfish"
  },
  {
    "repo": "python-hyper/hpack",
    "path": "src/hpack/huffman_constants.py",
    "id": "huffman",
    "sha": "146ee7911125b36975a64757e5cd05b74886d78c"
  }
]

STANDALONE = [
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p043.py",
    "sha": "f3b3b9034e3ceaa1f2745acc24ec58a8abece3bb",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p051.py",
    "sha": "00b076e904a3670a88a0ef7ed0f03370546accca",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p049.py",
    "sha": "c7c6827760572e26a8763f127f9483e81cc26bfd",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p063.py",
    "sha": "3d38d1d4a49ae350749c132e21cac8dd3c2761b5",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p015.py",
    "sha": "5b3ac31a1cd0a829c0e3388e5a072ca57bac4b4d",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p071.py",
    "sha": "641562b8d1a5e7f0776984054c0ea0985ff0d5aa",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p076.py",
    "sha": "fea4ee27a3ec21ccb95dc5b4569a3cc046abf0ab",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/p001.py",
    "sha": "d922116d7d529391467f2447228f51ea22294934",
    "id": "standalone"
  },
  {
    "repo": "nayuki/Project-Euler-solutions",
    "path": "python/eulerlib.py",
    "sha": "f2551db732ae63ef7d6d4ac30671ed69c459d0d8",
    "id": "standalone"
  }
]
FILES = {Path(r['path']).stem: Path(r['path']).name for r in STANDALONE if Path(r['path']).stem.startswith('p')}

def setup(home):
    for src in SOURCES + STANDALONE:
        path = home/'apps'/src['id']/Path(src['path']).name
        b = path.read_bytes()
        if hashlib.sha1(b'blob %d\0' % len(b) + b).hexdigest() != src['sha']:
            raise ValueError(f"Unexpected upstream source: {path}")
    for name, body in CASES.items():
        folder = home/'apps'/name
        folder.mkdir(parents=True,exist_ok=True)
        pre = ''
        if not any(r['id']==name for r in SOURCES):
            pre = f"import sys\nsys.path.append({site.getusersitepackages()!r})\n"
        target = folder/'runme.py'
        if not target.exists() or target.read_text(encoding='utf-8') != pre+body:
            target.write_text(pre+body,encoding='utf-8')

def env_for(cache):
    env = {k:v for k,v in os.environ.items() if not k.startswith(('PYTHON','RECOMPYLER_', '_RECOMPYLER_'))}
    env.update(PYTHONNOUSERSITE='1', PYTHONHASHSEED='0', PYTHON_JIT='0', PYTHONDONTWRITEBYTECODE='1',
               RECOMPYLER_LIBRARY_CACHE=str(cache), OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1')
    return env

def launch(cmd, env, path):
    t = time.perf_counter_ns()
    result = sp.run(cmd+[path],env=env,cwd=path.parent,capture_output=True,timeout=30,stdin=sp.DEVNULL)
    ms = (time.perf_counter_ns()-t)/1e6
    if result.returncode:
        raise RuntimeError((result.returncode,result.stderr.decode(errors='replace')[-1200:]))
    return dict(ms=ms,sha=hashlib.sha256(result.stdout).hexdigest(),
                stats=result.stderr.decode(errors='replace').strip())


def rank_hotspots(profile, details):
    """Join a separate baseline profile with the warm runner's active entry sites.

    A match is not a measurement of native time. In particular, backedges,
    generator resumes and calls do not count equivalent amounts of work.
    """
    import ast
    import pstats

    stats = pstats.Stats(str(profile))
    locations = {}
    for line in details['stats'].splitlines():
        if ' entry=' not in line:
            continue
        fields = re.search(
            r"entry=('.*?') source=('.*?') line=(\d+) event=(\w+) pc=(\d+) "
            r"attempts=(\d+) deopts=(\d+) retired=(\d+)", line)
        if not fields:
            raise ValueError(line)
        func, path, lineno, event, pc, attempts, deopts, retired = fields.groups()
        key = (os.path.normcase(ast.literal_eval(path)), int(lineno),
               ast.literal_eval(func).split('.')[-1])
        locations.setdefault(key, []).append(dict(
            event=event, pc=int(pc), attempts=int(attempts), deopts=int(deopts),
            retired=int(retired)))
    ranked = []
    for (filename, line, name), (_, calls, own, _, _) in stats.stats.items():
        key = os.path.normcase(filename), line, name
        ranked.append(dict(file=Path(filename).name, line=line, name=name,
                           baseline_calls=calls, self_pct=round(100 * own / stats.total_tt, 3),
                           sites=locations.get(key, [])))
    return sorted(ranked, key=lambda r: -r['self_pct'])

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('home',type=Path)
    parser.add_argument('release',type=Path)
    parser.add_argument('phase',choices=['check','bench','sessions','profile','steady','details','scripts','ablate','bytecode'])
    parser.add_argument('--rounds',type=int,default=6)
    parser.add_argument('--trained',type=Path)
    parser.add_argument('--profiles',type=Path)
    parser.add_argument('--exclude-main',action='store_true',
                        help="In ablate, keep cache hooks but exclude all main-module roots")
    parser.add_argument('--only',nargs='+',choices=list(CASES)+list(FILES))
    parser.add_argument('--cpu',type=int,help="Optional logical processor to bind the driver and children (requires psutil)")
    args=parser.parse_args()
    if args.cpu is not None:
        import psutil
        psutil.Process().cpu_affinity([args.cpu])
    home=args.home.resolve()
    exe=next(args.release.resolve().glob('*/recompyler.exe'))
    py=exe.parent/'runtime'/'python.exe'
    setup(home)
    dest=home/(args.phase+'-'+str(time.time_ns()))
    dest.mkdir()
    print(dest,flush=True)
    names=args.only or (FILES if args.phase=='scripts' else CASES)
    for idx,name in enumerate(names):
        path=home/'apps'/name/'runme.py' if name in CASES else home/'apps'/'standalone'/FILES[name]
        try:
            ref=launch([sys.executable],env_for(dest/'ref'),path)
            def one(mode,cmd):
                cache=(args.trained.resolve() if args.trained else dest)/name/mode
                env=env_for(cache)
                if args.phase=='details':
                    env['RECOMPYLER_ENTRY_STATS']='1'
                row=launch(cmd,env,path)
                if row['sha']!=ref['sha']:
                    raise RuntimeError((mode,'wrong stdout',row))
                return row
            rows={'ref':ref}
            if args.phase=='check':
                for flag in ['--no-jit','--native']:
                    rows[flag]=one(flag,[exe,'session',flag,'--stats','--repeat','1'])
                print(name,round(ref['ms']),rows['--native']['stats'][-490:],flush=True)
            elif args.phase=='details':
                rows['entries']=one('default',[exe,'run','--stats'])
                if args.profiles:
                    rows['ranked']=rank_hotspots(args.profiles/(name+'.prof'),rows['entries'])[:50]
                print(name,rows['entries']['stats'].splitlines()[-1][:200],flush=True)
            elif args.phase=='bytecode':
                # Isolate .pyc files. Prime them using the matching interpreter, then
                # keep both sides read-only. Do not touch source directories.
                cache=args.trained.resolve()/name/'default'
                env=env_for(cache)
                primed=dict(env,PYTHONPYCACHEPREFIX=str(dest/'pyc'/name))
                priming=primed.copy()
                del priming['PYTHONDONTWRITEBYTECODE']
                rows['prime']=launch([py],priming,path)
                configs={'plain':([py],env), 'plain_pyc':([py],primed),
                         'default':([exe],env), 'default_pyc':([exe],primed)}
                for k in configs:
                    rows[k]=[]
                for r in range(args.rounds):
                    order=list(configs)
                    off=(idx+r//2)%len(order)
                    order=order[off:]+order[:off]
                    if r%2: order.reverse()
                    for k in order:
                        cmd,runenv=configs[k]
                        rows[k].append(launch(cmd,runenv,path))
                rows['verify']=launch([exe,'run','--stats'],primed,path)
                for k in configs:
                    if any(x['sha']!=ref['sha'] for x in rows[k]+[rows['prime'],rows['verify']]):
                        raise RuntimeError((k,'wrong stdout'))
                print(name,{k:round(st.median(x['ms'] for x in rows[k]),1) for k in configs},rows['verify']['stats'][:95],flush=True)
            elif args.phase=='ablate':
                cache=args.trained.resolve()/name/'default'
                packs=[f for f in (cache/'run').glob('*/*') if f.name.isdigit() and f.is_dir()]
                if len(packs)!=1:
                    raise ValueError('Expected a single trained cache generation')
                marker=sp.check_output([py,'-I','-B','-c',
                    "import sys,_recompyler_run as r;print(r._tune_marker(sys.argv[1],[]))",packs[0]],
                    env=env_for(cache),cwd=path.parent,text=True).strip()
                routes={'native':'native','bypass':'bypass'}
                if args.exclude_main:
                    keys=sp.check_output([py,'-I','-B','-c',
                        "import sys;from pathlib import Path;from recompyler._run_tuning import _candidates;"
                        "print(','.join(k for k,_ in _candidates(['__main__'],Path(sys.argv[1]))))",
                        packs[0]],env=env_for(cache),cwd=path.parent,text=True).strip()
                    if not keys:
                        raise ValueError('No main module entries to exclude')
                    routes['excluded']='exclude:'+keys
                for k in routes:
                    rows[k]=[]
                for r in range(-1,args.rounds):
                    order=list(routes)
                    if len(order)>2:
                        off=(idx+r//2)%len(order)
                        order=order[off:]+order[:off]
                    for k in order[::(1 if (idx+r)%2==0 else -1)]:
                        env=env_for(cache)
                        env['_RECOMPYLER_TUNE_TRIAL']=routes[k]+':'+marker
                        if r<0: env['RECOMPYLER_ENTRY_STATS']='1'
                        row=launch([exe,'run']+(['--stats'] if r<0 else []),env,path)
                        if row['sha']!=ref['sha']:
                            raise RuntimeError((k,'wrong stdout',row))
                        if r<0 and ('mode='+('warm-cache' if k!='bypass' else 'tuned-passthrough')) not in row['stats']:
                            raise RuntimeError((k,row))
                        if r<0 and k=='excluded' and ' excluded=' not in row['stats']:
                            raise ValueError(row)
                        rows[k].append(row)
                print(name,{k:round(st.median(x['ms'] for x in rows[k][1:]),2) for k in routes},flush=True)
            elif args.phase=='steady':
                if not args.trained:
                    raise ValueError('Use --trained with the output of bench')
                modes={'stock':[sys.executable], 'bundled':[py], 'default':[exe]}
                # Obtain the mode separately, time ordinary command lines without statistics.
                rows['before']=one('default',[exe,'run','--stats'])
                for k in modes:
                    rows[k]=[]
                for r in range(args.rounds):
                    order=list(modes)
                    off=(idx+r//2)%len(order)
                    order=order[off:]+order[:off]
                    if r%2: order.reverse()
                    for mode in order:
                        rows[mode].append(one(mode,modes[mode]))
                rows['after']=one('default',[exe,'run','--stats'])
                print(name,{k:round(st.median(x['ms'] for x in rows[k]),1) for k in modes},rows['after']['stats'][:130],flush=True)
            elif args.phase=='scripts':
                modes={'stock':[sys.executable], 'default':[exe,'run','--stats'], 'native':[exe,'run','--native','--stats']}
                for mode,cmd in modes.items():
                    rows[mode]=[one(mode,cmd)]
                for mode in ('default','native'):
                    start=time.monotonic()
                    root=dest/name/mode/'run'
                    while time.monotonic()-start<15 and list(root.glob('*/feedback')) and not list(root.glob('*/ready')):
                        time.sleep(.1)
                for r in range(args.rounds):
                    order=list(modes)
                    off=(idx+r//2)%len(order)
                    order=order[off:]+order[:off]
                    if r%2: order.reverse()
                    for mode in order:
                        rows[mode].append(one(mode,modes[mode]))
                print(name, {k:round(st.median(x['ms'] for x in rows[k][1:]),2) for k in modes},rows['native'][-1]['stats'][:140],flush=True)
            elif args.phase=='bench':
                modes={'stock':[sys.executable], 'bundled':[py], 'default':[exe,'run','--stats'],
                       'native':[exe,'run','--native','--stats']}
                for mode,cmd in modes.items():
                    rows[mode]=[one(mode,cmd)]
                time.sleep(.65)
                for r in range(args.rounds):
                    order=list(modes)
                    off=(idx+r//2)%len(order)
                    order=order[off:]+order[:off]
                    if r%2: order.reverse()
                    for mode in order:
                        rows[mode].append(one(mode,modes[mode]))
                print(name, {k:round(st.median(x['ms'] for x in rows[k][1:]),2) for k in modes},flush=True)
            elif args.phase=='sessions':
                for k in ['plain','accelerated']:
                    rows[k]=[]
                for r in range(args.rounds):
                    for k,flag in [('plain','--no-jit'),('accelerated','--native')][::(1 if (idx+r)%2==0 else -1)]:
                        rows[k].append(one(k,[exe,'session',flag,'--stats','--repeat','1']))
                print(name,rows['accelerated'][0]['stats'][-540:],flush=True)
            else:
                import pstats
                prof=dest/(name+'.prof')
                one('profile',[py,'-m','cProfile','-o',prof])
                stats=pstats.Stats(str(prof))
                def fmt(pair):
                    (f,line,fn),(cc,n,own,total,_) = pair
                    return [Path(f).name,line,fn,n,round(1000*own,3),round(1000*total,3)]
                rows['hot']=list(map(fmt,sorted(stats.stats.items(),key=lambda kv:-kv[1][2])[:40]))
                print(name,rows['hot'][:3],flush=True)
            (dest/(name+'.json')).write_text(json.dumps(rows,indent=2))
        except Exception as err:
            print('FAILED',name,repr(err),flush=True)
            (dest/(name+'.error')).write_text(repr(err))
    if list(dest.glob('*.error')):
        raise SystemExit(1)

if __name__=='__main__':
    main()
