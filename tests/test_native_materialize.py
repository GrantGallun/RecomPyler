"""Native numeric/list graph results need no Python heap/compiler runtime."""
import gc
import struct
import pytest


def materialize(F,I,handle,shape):
    from recompyler import _rploader
    return _rploader.materialize_heap(F,I,handle,shape)


def graph(loader=None):
    if loader is None:
        from recompyler import _rploader as loader
    F,I,top,st=loader.heap_buffers(32)
    # Outer list at 0, repeated child at 8, float data at 16.
    I[0:3]=__import__('array').array('q',[2,2,4])
    I[4]=I[5]=8
    I[8:11]=__import__('array').array('q',[3,3,16])
    for index,bits in enumerate([0x8000000000000000,0x7ff8000000000042,0x3ff4000000000000]):
        I[16+index]=bits if bits<1<<63 else bits-(1<<64)
    return F,I,top,st


def test_nested_float_graph_preserves_container_aliases_payloads_and_detaches_buffers():
    F,I,top,st=graph()
    result=materialize(F,I,0,('list',('list','f')))
    assert type(result) is list and result[0] is result[1]
    assert all(type(v) is float for v in result[0])
    assert [struct.pack('=d',v).hex() for v in result[0]]==[
        struct.pack('=Q',v).hex() for v in [0x8000000000000000,0x7ff8000000000042,0x3ff4000000000000]]
    F.release();I.release();del F,I,top,st;gc.collect()
    assert result[0][2]==1.25


@pytest.mark.parametrize('shape,values,expected', [('i',[-(1<<63),0,(1<<63)-1],[-(1<<63),0,(1<<63)-1]),('b',[0,1,1],[False,True,True])])
def test_exact_integer_and_bool_list_results(shape,values,expected):
    F,I,_,_=graph()
    for index,value in enumerate(values):I[16+index]=value
    result=materialize(F,I,8,('list',shape))
    assert result==expected and all(type(a) is type(b) for a,b in zip(result,expected))


@pytest.mark.parametrize('change', ['negative_handle','negative_length','length_over_capacity','data_overrun','data_negative','typed_cycle','bad_bool'])
def test_malformed_graphs_raise_before_publishing_a_result(change):
    F,I,_,_=graph();handle=0;shape=('list',('list','f'))
    if change=='negative_handle':handle=-1
    elif change=='negative_length':I[0]=-1
    elif change=='length_over_capacity':I[0]=3
    elif change=='data_overrun':I[2]=32
    elif change=='data_negative':I[2]=-1
    elif change=='typed_cycle':I[4]=0
    else:shape=('list','b');handle=8;I[16]=2
    with pytest.raises(ValueError):materialize(F,I,handle,shape)


@pytest.mark.parametrize('shape',[None,'object','m',('list',),['list','f'],('tuple','f'),('list','f','extra')])
def test_closed_schema_rejects_unsupported_shapes(shape):
    F,I,_,_=graph()
    with pytest.raises((TypeError,ValueError)):materialize(F,I,0,shape)


def test_schema_depth_is_bounded():
    F,I,_,_=graph();shape='f'
    for _ in range(40):shape=('list',shape)
    with pytest.raises(ValueError):materialize(F,I,0,shape)


@pytest.mark.parametrize('case',['released','foreign','different_arenas','sliced','wrong_format','strided'])
def test_only_matching_full_native_views_are_accepted(case):
    from recompyler import _rploader
    F,I,_,_=graph()
    if case=='released':F.release()
    elif case=='foreign':F=memoryview(__import__('array').array('d',[0.0]*32))
    elif case=='different_arenas':I=_rploader.heap_buffers(32)[1]
    elif case=='sliced':I=I[1:]
    elif case=='wrong_format':I=I.cast('B')
    else:I=I[::2]
    with pytest.raises((TypeError,ValueError,BufferError)):materialize(F,I,0,('list',('list','f')))


def test_unsupported_arguments_invoke_no_user_conversion_hooks():
    F,I,_,_=graph();events=[]
    class Index:
        def __index__(self):events.append('index');return 0
    class Text(str):
        def __eq__(self,other):events.append('eq');return True
    for handle,shape in [(Index(),'f'),(True,'f'),(0,Text('f')),(0,(Text('list'),'f'))]:
        with pytest.raises(TypeError):materialize(F,I,handle,shape)
    assert not events

@pytest.fixture(scope='module')
def fault_loader(tmp_path_factory):
    import importlib.util,json
    from pathlib import Path
    import sysconfig
    from recompyler import _rploader
    from setuptools import Distribution,Extension
    from setuptools.command.build_ext import build_ext
    folder=tmp_path_factory.mktemp('materializer-fault-loader')
    source=folder/'fault.c'
    source.write_text(r'''#define Py_BUILD_CORE_MODULE
#include <Python.h>
static int kind=0;
static Py_ssize_t countdown=0;
static int fail(int wanted){
    if(kind!=wanted)return 0;
    if(countdown--!=0)return 0;
    kind=0;PyErr_NoMemory();return 1;
}
static void *fault_malloc(size_t n){if(fail(1))return NULL;return PyMem_Malloc(n);}
static void *fault_realloc(void *p,size_t n){if(fail(2))return NULL;return PyMem_Realloc(p,n);}
static void *fault_calloc(size_t n,size_t s){if(fail(3))return NULL;return PyMem_Calloc(n,s);}
static PyObject *fault_list(Py_ssize_t n){
    if(fail(4))return NULL;
    if(kind==6 && countdown--==0){kind=0;PyGC_Collect();}
    return PyList_New(n);
}
static PyObject *fault_float(double n){if(fail(5))return NULL;return PyFloat_FromDouble(n);}
#define PyMem_Malloc fault_malloc
#define PyMem_Realloc fault_realloc
#define PyMem_Calloc fault_calloc
#define PyList_New fault_list
#define PyFloat_FromDouble fault_float
#include "_rploader.c"
#undef PyMem_Malloc
#undef PyMem_Realloc
#undef PyMem_Calloc
#undef PyList_New
#undef PyFloat_FromDouble
static PyObject *arm(PyObject *self,PyObject *args){
    int wanted;Py_ssize_t after;
    if(!PyArg_ParseTuple(args,"in",&wanted,&after))return NULL;
    if(wanted<0 || wanted>6 || after<0){PyErr_SetString(PyExc_ValueError,"invalid fault");return NULL;}
    kind=wanted;countdown=after;Py_RETURN_NONE;
}
static PyMethodDef probes[]={{"arm",arm,METH_VARARGS,NULL},{NULL}};
PyMODINIT_FUNC PyInit_rp_materialize_fixture(void){
    PyObject *module=rploader_new_module(&definition);
    if(module && PyModule_AddFunctions(module,probes)<0)Py_CLEAR(module);
    return module;
}
''')
    root=Path(__file__).resolve().parents[1]
    extension=Extension('rp_materialize_fixture',[str(source)],include_dirs=[str(root/'src/recompyler')],libraries=['bcrypt'],
                        define_macros=[('RECOMPYLER_RUNTIME_STAMP',json.dumps(_rploader.build_stamp())),
                                       ('RECOMPYLER_EXTENSION_SUFFIX',json.dumps(sysconfig.get_config_var('EXT_SUFFIX')))])
    build=build_ext(Distribution({'ext_modules':[extension]}));build.build_lib=str(folder);build.build_temp=str(folder/'obj');build.ensure_finalized();build.run()
    path=Path(build.get_ext_fullpath('rp_materialize_fixture')).resolve()
    spec=importlib.util.spec_from_file_location('rp_materialize_fixture',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('kind,after',[(1,0),(2,0),(3,0),(4,0),(4,1),(5,0),(5,1),(5,2)])
def test_every_partial_allocation_failure_cleans_up_and_allows_retry(fault_loader,kind,after):
    F,I,_,_=graph(fault_loader)
    before=fault_loader.loader_snapshot()
    fault_loader.arm(kind,after)
    with pytest.raises(MemoryError):fault_loader.materialize_heap(F,I,0,('list',('list','f')))
    result=fault_loader.materialize_heap(F,I,0,('list',('list','f')))
    assert result[0] is result[1] and result[0][2]==1.25
    assert fault_loader.loader_snapshot()==before


def test_gc_callback_can_mutate_and_release_original_views_after_snapshot(fault_loader):
    F,I,_,_=graph(fault_loader);seen=[]
    def callback(phase,info):
        if phase=='start' and not seen:
            seen.append(True)
            F[18]=99.0
            F.release();I.release()
    gc.callbacks.append(callback)
    try:
        fault_loader.arm(6,1)
        result=fault_loader.materialize_heap(F,I,0,('list',('list','f')))
        assert seen==[True] and result[0] is result[1] and result[0][2]==1.25
    finally:
        gc.callbacks.remove(callback);fault_loader.arm(0,0)

def test_wide_graph_reallocates_memo_without_losing_root_or_aliases():
    from recompyler import _rploader
    F,I,_,_=_rploader.heap_buffers(512)
    count=80;I[0]=I[1]=count;I[2]=3
    for index in range(count):
        handle=83+4*index;I[3+index]=handle
        I[handle]=I[handle+1]=1;I[handle+2]=handle+3;F[handle+3]=index+.25
    result=materialize(F,I,0,('list',('list','f')))
    assert result==[[index+.25] for index in range(count)]
    assert len({id(row) for row in result})==count


def test_readonly_native_views_can_be_snapshotted():
    F,I,_,_=graph()
    result=materialize(F.toreadonly(),I.toreadonly(),0,('list',('list','f')))
    assert result[0] is result[1] and result[0][2]==1.25
