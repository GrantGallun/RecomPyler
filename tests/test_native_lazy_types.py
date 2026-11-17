"""Unused loader features do not initialize types; first use remains exact."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import sysconfig

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def counted_loader(tmp_path_factory):
    from recompyler import _rploader
    from setuptools import Distribution, Extension
    from setuptools.command.build_ext import build_ext

    folder = tmp_path_factory.mktemp("counted-native-types")
    source = folder / "counted_loader.c"
    source.write_text(r"""#define Py_BUILD_CORE_MODULE
#include <Python.h>
static unsigned ready_calls;
static int fail_ready;
static int counted_ready(PyTypeObject *type) {
    ++ready_calls;
    if (fail_ready) {fail_ready=0;PyErr_NoMemory();return -1;}
    return PyType_Ready(type);
}
static int fail_backing_after=-1;
static void *counted_calloc(size_t count,size_t size) {
    if (fail_backing_after==0) {fail_backing_after=-1;return NULL;}
    if (fail_backing_after>0) --fail_backing_after;
    return PyMem_Calloc(count,size);
}
#define PyMem_Calloc counted_calloc
#define PyType_Ready counted_ready
#include "_rploader.c"
#undef PyType_Ready
#undef PyMem_Calloc
static PyObject *count(PyObject *self,PyObject *unused) {
    return PyLong_FromUnsignedLong(ready_calls);
}
static PyObject *fail_next(PyObject *self,PyObject *unused) {
    fail_ready=1;Py_RETURN_NONE;
}
static PyObject *identity_body(PyObject *fn,PyObject *const *args,size_t n,
                               PyObject *names,vectorcallfunc saved) {
    if (PyVectorcall_NARGS(n)!=1 || names) return saved(fn,args,n,names);
    return Py_NewRef(args[0]);
}
static RecompylerEntryV1 entry={sizeof(RecompylerEntryV1),5,"identity",{0},
                              (void *)identity_body,NULL,NULL};
static RecompylerArtifactV1 manifest={sizeof(RecompylerArtifactV1),1,
                                    RECOMPYLER_RUNTIME_STAMP,1,&entry};
__declspec(dllexport) const RecompylerArtifactV1 *Recompyler_ArtifactV1(void) {
    return &manifest;
}
static PyObject *prepare(PyObject *self,PyObject *function) {
    if (!PyFunction_Check(function)) {PyErr_SetString(PyExc_TypeError,"function required");return NULL;}
    PyObject *digest=rploader_code_digest((PyCodeObject *)PyFunction_GetCode(function));
    if (!digest) return NULL;
    memcpy(entry.code_digest,PyBytes_AS_STRING(digest),32);
    Py_DECREF(digest);Py_RETURN_NONE;
}
static PyObject *fail_backing(PyObject *self,PyObject *after) {
    long value=PyLong_AsLong(after);
    if (value<0 || value>2) {
        if (!PyErr_Occurred()) PyErr_SetString(PyExc_ValueError,"failure position must be 0, 1 or 2");
        return NULL;
    }
    fail_backing_after=(int)value;Py_RETURN_NONE;
}
static PyMethodDef diagnostics[]={
    {"ready_count",count,METH_NOARGS,NULL},{"fail_next_ready",fail_next,METH_NOARGS,NULL},
    {"fail_backing",fail_backing,METH_O,NULL},
    {"prepare_entry",prepare,METH_O,NULL},{NULL}
};
PyMODINIT_FUNC PyInit_rp_lazy_fixture(void) {
    PyObject *module=rploader_new_module(&definition);
    if (module && PyModule_AddFunctions(module,diagnostics)<0) Py_CLEAR(module);
    return module;
}
""")
    suffix = sysconfig.get_config_var("EXT_SUFFIX")
    extension = Extension("rp_lazy_fixture", [str(source)],
        include_dirs=[str(ROOT / "src/recompyler")], libraries=["bcrypt"],
        define_macros=[("RECOMPYLER_RUNTIME_STAMP", '"' + _rploader.build_stamp() + '"'),
                       ("RECOMPYLER_EXTENSION_SUFFIX", '"' + suffix + '"')])
    command = build_ext(Distribution({"ext_modules": [extension]}))
    command.build_lib = str(folder)
    command.build_temp = str(folder / "obj")
    command.ensure_finalized()
    command.run()
    runtime = folder / "ir"
    runtime.mkdir()
    shutil.copy2(ROOT / "src/recompyler/ir" / ("_entry_native" + suffix), runtime)
    return folder


@pytest.mark.parametrize("fail_first", [False, True])
def test_native_features_ready_types_only_on_first_valid_use(counted_loader, fail_first):
    script = r"""
import sys
sys.path.insert(0,sys.argv[3])
sys.path.insert(0,sys.argv[1])
import rp_lazy_fixture as loader
fail_first=sys.argv[2]=='True'
assert loader.ready_count()==0,('empty-import',loader.ready_count())
assert loader.approved_modules(sys.argv[1]+'/missing.rpi')==()
assert loader.ready_count()==0

def rejected(call,error):
    try:call()
    except error:pass
    else:raise AssertionError('expected '+error.__name__)

rejected(lambda:loader.heap_buffers(0),ValueError)
rejected(lambda:loader.heap_buffers(1<<100),OverflowError)
rejected(lambda:loader.heap_buffers(sys.maxsize),OverflowError)
rejected(lambda:loader.heap_buffers(True),TypeError)
rejected(lambda:loader.module_filter(('invalid.',),lambda *args:None),ValueError)
def identity(value):return value
assert loader.attach(identity,sys.argv[1]+'/missing.pyd','identity') is None
assert loader.ready_count()==0,('rejected-feature',loader.ready_count())
expected=0

def first_use(call):
    global expected
    if fail_first:
        loader.fail_next_ready()
        rejected(call,MemoryError)
        expected+=1
        assert loader.ready_count()==expected
    result=call()
    expected+=1
    assert loader.ready_count()==expected
    return result

finder=first_use(lambda:loader.module_filter(('approved',),lambda *args:43))
assert finder.find_spec('unrelated') is None
assert finder.find_spec('approved')==43
loader.module_filter(('another',),lambda *args:None)
assert loader.ready_count()==expected

floats,ints,top,status=first_use(lambda:loader.heap_buffers(8))
assert (floats.format,ints.format,top.format,status.format)==('d','q','q','B')
assert (floats.tolist(),ints.tolist(),top.tolist(),status.tolist())==([0.0]*8,[0]*8,[0]*4,[0])
floats[0]=-0.0
assert ints[0]==-(1<<63)
loader.heap_buffers(1)
assert loader.ready_count()==expected

loader.prepare_entry(identity)
handle=first_use(lambda:loader.attach(identity,loader.__file__,'identity'))
assert handle is not None and handle.active
marker=object()
assert identity(marker) is marker and identity(value=marker) is marker
handle.close()
assert not handle.active
handle=loader.attach(identity,loader.__file__,'identity')
assert handle is not None and handle.active
assert identity(marker) is marker
handle.close()
assert loader.ready_count()==expected
print('lazy-types-exact',expected)
"""
    result = subprocess.run([sys.executable, "-I", "-S", "-c", script,
                             str(counted_loader), str(fail_first), str(ROOT / "src")],
        capture_output=True, text=True, timeout=20,
        creationflags=0x08004000 if os.name == "nt" else 0)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "lazy-types-exact " + ("6" if fail_first else "3") in result.stdout



def test_loader_snapshot_records_partial_arena_failure_and_retry(counted_loader):
    script = r"""
import sys,gc
sys.path.insert(0,sys.argv[1])
import rp_lazy_fixture as loader
for position in (0,1,2):
    before=loader.loader_snapshot()
    loader.fail_backing(position)
    try:loader.heap_buffers(8)
    except MemoryError:pass
    else:raise AssertionError('injected allocation failure ignored')
    failed=loader.loader_snapshot()
    assert failed['arena_backing_allocations']-before['arena_backing_allocations']==position
    assert failed['arena_backing_frees']-before['arena_backing_frees']==position
    assert failed['arena_backing_bytes_live']==0
    views=loader.heap_buffers(8)
    retained=loader.loader_snapshot()
    assert retained['arena_backing_allocations']-failed['arena_backing_allocations']==3
    assert retained['arena_backing_bytes_live']==97
    del views;gc.collect()
    released=loader.loader_snapshot()
    assert released['arena_backing_frees']-failed['arena_backing_frees']==3
    assert released['arena_backing_bytes_live']==0
print('partial-arena-counter-unwind-exact')
"""
    result=subprocess.run([sys.executable,"-I","-S","-c",script,str(counted_loader)],
        capture_output=True,text=True,timeout=20,
        creationflags=0x08004000 if os.name=="nt" else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert "partial-arena-counter-unwind-exact" in result.stdout
