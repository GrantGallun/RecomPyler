"""Direct LLVM CPython exports resolve for native calls and AOT relocation."""
import ctypes
from pathlib import Path
import pytest
from llvmlite import ir,binding


def test_resolved_python_export_executes_from_direct_llvm():
    from recompyler.ir.symbols import CPythonSymbols
    symbols=CPythonSymbols()
    module=ir.Module(name='test_capi_length')
    pointer=ir.IntType(8).as_pointer()
    integer=ir.IntType(ctypes.sizeof(ctypes.c_void_p)*8)
    length=symbols.declare(module,'PyObject_Length',integer,[pointer])
    function=ir.Function(module,ir.FunctionType(integer,[pointer]),'compiled_length')
    block=function.append_basic_block('entry');builder=ir.IRBuilder(block)
    builder.ret(builder.call(length,list(function.args)))
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    target=binding.Target.from_default_triple().create_target_machine()
    parsed=binding.parse_assembly(str(module));parsed.verify()
    engine=binding.create_mcjit_compiler(parsed,target);engine.finalize_object()
    call=ctypes.PYFUNCTYPE(ctypes.c_ssize_t,ctypes.py_object)(engine.get_function_address('compiled_length'))
    assert call([object(),object(),object()])==3
    obj=target.emit_object(parsed)
    assert len(obj)>100 and b'PyObject_Length' in obj
    linkage=symbols.aot_linkage()
    assert Path(linkage.library_dir,linkage.library_name).is_file()
    assert Path(linkage.include_dir,'Python.h').is_file()


def test_unresolved_symbol_and_conflicting_prototype_fail_before_native_call():
    from recompyler.ir.symbols import CPythonSymbols
    symbols=CPythonSymbols()
    with pytest.raises(LookupError,match='not exported'):
        symbols.resolve('PyThisSymbolDoesNotExist_71818')
    with pytest.raises(ValueError,match='symbol name'):
        symbols.resolve('PyObject_Length;bad')
    module=ir.Module()
    symbols.declare(module,'PyObject_Length',ir.IntType(64),[ir.IntType(8).as_pointer()])
    with pytest.raises(TypeError,match='prototype'):
        symbols.declare(module,'PyObject_Length',ir.IntType(32),[])


def test_runtime_guard_rejects_another_patch_before_export_registration(monkeypatch):
    from recompyler.ir import symbols
    monkeypatch.setattr(symbols.sys,'version_info',(3,14,5,'final',0))
    with pytest.raises(RuntimeError,match='3.14.4'):
        symbols.CPythonSymbols()

def test_external_native_helper_uses_shared_declaration_and_retains_library():
    import gc,weakref
    from recompyler.ir.symbols import CPythonSymbols
    class Library:pass
    library=Library();ref=weakref.ref(library)
    symbols=CPythonSymbols()
    address=symbols.resolve('PyObject_Length')
    symbols.register_external('RP_TestLength71818',address,library)
    del library;gc.collect();assert ref() is not None
    module=ir.Module()
    value=symbols.declare(module,'RP_TestLength71818',ir.IntType(64),[ir.IntType(8).as_pointer()])
    assert value.name=='RP_TestLength71818'
    assert symbols.resolve(value.name)==address
    with pytest.raises(RuntimeError,match='AOT linkage'):
        symbols.aot_libraries([value.name])
    with pytest.raises(ValueError,match='different address'):
        symbols.register_external(value.name,address+1,ref())


def test_aot_object_links_to_python_import_library_and_executes(tmp_path):
    from recompyler.ir.symbols import CPythonSymbols
    import setuptools
    new_compiler=setuptools.distutils.ccompiler.new_compiler
    symbols=CPythonSymbols();linkage=symbols.aot_linkage()
    module=ir.Module(name='aot_capi_fixture');pointer=ir.IntType(8).as_pointer();integer=ir.IntType(64)
    callee=symbols.declare(module,'PyObject_Length',integer,[pointer])
    exception=symbols.declare_global(module,'PyExc_ValueError',pointer)
    error_type=ir.Function(module,ir.FunctionType(pointer,[]),'RP_AOT_ErrorType')
    eb=ir.IRBuilder(error_type.append_basic_block('entry'));value=eb.load(exception)
    inc=symbols.declare(module,'Py_IncRef',ir.VoidType(),[pointer]);eb.call(inc,[value]);eb.ret(value)
    function=ir.Function(module,ir.FunctionType(integer,[pointer]),'RP_AOT_Length')
    builder=ir.IRBuilder(function.append_basic_block('entry'));builder.ret(builder.call(callee,list(function.args)))
    binding.initialize_native_target();binding.initialize_native_asmprinter()
    target=binding.Target.from_default_triple().create_target_machine()
    native=binding.parse_assembly(str(module));native.verify()
    objectfile=tmp_path/'length.obj';objectfile.write_bytes(symbols.emit_object(module))
    output=tmp_path/'length.dll'
    compiler=new_compiler(compiler='msvc')
    compiler.link_shared_object([str(objectfile)],str(output),libraries=[Path(linkage.library_name).stem],library_dirs=[linkage.library_dir],export_symbols=['RP_AOT_Length','RP_AOT_ErrorType'],extra_postargs=['/NOENTRY'])
    library=ctypes.PyDLL(str(output));call=library.RP_AOT_Length
    call.restype=ctypes.c_ssize_t;call.argtypes=[ctypes.py_object]
    assert call([object(),object()])==2
    error_type=library.RP_AOT_ErrorType;error_type.restype=ctypes.py_object;error_type.argtypes=[]
    assert error_type() is ValueError



@pytest.mark.parametrize('name',['Py_NewRef','Py_Is','PyObject_Length','PyExc_TypeError'])
def test_external_helpers_cannot_shadow_canonical_cpython_exports(name):
    import os
    import subprocess
    import sys
    script=r"""
import ctypes,sys,weakref
sys.path.insert(0,sys.argv[1])
from llvmlite import binding
from recompyler.ir import symbols as subject
symbols=subject.CPythonSymbols()
name=sys.argv[2]
original=symbols.install([name])[name]
assert binding.address_of_symbol(name)==original
class Owner:pass
owner=Owner();ref=weakref.ref(owner)
callback=ctypes.CFUNCTYPE(ctypes.c_void_p,ctypes.c_void_p)(lambda value:value)
other=ctypes.cast(callback,ctypes.c_void_p).value
for address in (other,original):
    try:symbols.register_external(name,address,owner)
    except ValueError as error:assert 'CPython export' in str(error)
    else:raise AssertionError('canonical export accepted as an external helper: '+name)
    assert name not in subject._external_symbols
    assert binding.address_of_symbol(name)==original
    assert symbols.resolve(name)==original
del owner
assert ref() is None
print('canonical-export-namespace-preserved')
"""
    result=subprocess.run([sys.executable,'-c',script,str(Path(__file__).resolve().parents[1]/'src'),name],
        capture_output=True,text=True,timeout=20,
        creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'canonical-export-namespace-preserved' in result.stdout


def test_external_helper_name_can_match_library_metadata_without_shadowing_an_export():
    from recompyler.ir.symbols import CPythonSymbols
    symbols=CPythonSymbols();address=symbols.resolve('PyObject_Length')
    # _handle is a Python attribute of ctypes.PyDLL, not a CPython DLL export.
    symbols.register_external('_handle',address,symbols.library)
    assert symbols.resolve('_handle')==address
    module=ir.Module();pointer=ir.IntType(8).as_pointer()
    function=symbols.declare(module,'_handle',ir.IntType(64),[pointer])
    assert not function.attributes



def test_external_cpython_namespace_is_rejected_before_audit_or_string_subclass_callbacks():
    import os
    import subprocess
    import sys
    script=r"""
import ctypes,sys
sys.path.insert(0,sys.argv[1])
from recompyler.ir.symbols import CPythonSymbols
symbols=CPythonSymbols()
callback=ctypes.CFUNCTYPE(ctypes.c_void_p,ctypes.c_void_p)(lambda value:value)
address=ctypes.cast(callback,ctypes.c_void_p).value
events=[]
def audit(event,args):
    if event=='ctypes.dlsym' and args[1]=='Py_NewRef':
        events.append(event);raise AttributeError('literal audit lookup refusal')
sys.addaudithook(audit)
class Name(str):
    def startswith(self,*args):raise AssertionError('user startswith called')
for name in (Name('Py_NewRef'),Name('_Py_NewRef'),'Py_Future_UnknownExport'):
    try:symbols.register_external(name,address,callback)
    except ValueError as error:assert 'CPython export' in str(error)
    else:raise AssertionError('CPython namespace accepted: '+name)
symbols.register_external('_namespace_warm',address,callback)
import builtins
original_str=builtins.str
class Replacement(original_str):
    def startswith(self,*args):
        events.append('rebound-str-startswith');return False
try:
    builtins.str=Replacement
    try:symbols.register_external(Replacement('Py_NewRef'),address,callback)
    except ValueError:pass
    else:raise AssertionError('rebound builtin str bypassed the namespace')
finally:builtins.str=original_str
assert events==[],events
print('canonical-namespace-no-audit-callback')
"""
    result=subprocess.run([sys.executable,'-c',script,str(Path(__file__).resolve().parents[1]/'src')],
        capture_output=True,text=True,timeout=20,
        creationflags=0x08004000 if os.name=='nt' else 0)
    assert result.returncode==0,result.stdout+result.stderr
    assert 'canonical-namespace-no-audit-callback' in result.stdout
