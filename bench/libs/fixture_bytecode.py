"""Clone-local content-addressed fixture bytecode, prepared outside timing."""
import hashlib
import json
import marshal
import os
from pathlib import Path
import sys
import tempfile
import types
from .runner import ROOT


def prepared_code(data,label):
    stamp=repr((sys.version,sys.implementation.cache_tag,sys.flags.optimize)).encode()
    key=hashlib.sha256(data+stamp).hexdigest()
    directory=ROOT/'.cache/fixture-bytecode';directory.mkdir(parents=True,exist_ok=True)
    path=directory/(label+'-'+key+'.marshal');receipt=path.with_suffix('.json')
    source=path.with_suffix('.py')
    try:
        if path.exists() and receipt.exists() and source.exists():
            raw=path.read_bytes();metadata=json.loads(receipt.read_text())
            if (metadata.get('sha256')==hashlib.sha256(raw).hexdigest() and source.read_bytes()==data):
                code=marshal.loads(raw)
                if type(code) is types.CodeType and code.co_filename==str(source):return code
    except (OSError,ValueError,EOFError,TypeError):pass
    if os.environ.get('RECOMPYLER_BENCH_LOAD_ONLY')=='1':raise ModuleNotFoundError('offline fixture bytecode required: '+label)
    source.write_bytes(data);code=compile(data,str(source),'exec');raw=marshal.dumps(code)
    with tempfile.NamedTemporaryFile(dir=directory,delete=False) as temporary:
        temporary.write(raw);name=temporary.name
    Path(name).replace(path)
    receipt.write_text(json.dumps({'sha256':hashlib.sha256(raw).hexdigest()}))
    return code
