"""Conservative facts for the pinned, GIL-held CPython object ABI.

Unknown calls keep full effects. A successful guard is a fact only after its
failure edge. Mutable version tags are deliberately NOT invariant loads.
TBAA labels describe physical fields, never the Python variable's inferred type.
"""
from llvmlite import binding, ir


# Only exports inspected in CPython 3.14.4 Objects/{type,object}.c and Include/refcount.h.
# No generic protocol, allocation, decref, error or watcher helper is pure.
API_ATTRIBUTES={
    # Subtype walks indirect MRO/base objects, not just its direct arguments.
    'PyType_IsSubtype': ('readonly','nounwind'),
    'Py_NewRef': ('nounwind',),
    'Py_XNewRef': ('nounwind',),
    'Py_IncRef': ('nounwind',),
    'Py_Is': ('readnone','nounwind'),
    'Py_IsNone': ('readnone','nounwind'),
    'Py_IsTrue': ('readnone','nounwind'),
    'Py_IsFalse': ('readnone','nounwind'),
}
# These implementations normalize all success/error exits in the pinned ABI:
# Objects/typeobject.c PyType_IsSubtype; Objects/object.c Py_Is*;
# Objects/dictobject.c PyDict_GetItemRef/PyDict_Contains; Objects/setobject.c
# PySet_Contains. Do not infer this from an API's documented error sentinel:
# PyObject_IsTrue/Not and generic protocols can pass through other slot values.
API_RESULT_RANGES={
    'PyType_IsSubtype': (0,2),
    'Py_Is': (0,2),
    'Py_IsNone': (0,2),
    'Py_IsTrue': (0,2),
    'Py_IsFalse': (0,2),
    'PyDict_GetItemRef': (-1,2),
    'PyDict_Contains': (-1,2),
    'PySet_Contains': (-1,2),
}
IMMUTABLE_FIELDS=frozenset({'type.basicsize'})


def annotate_api(function):
    for attribute in API_ATTRIBUTES.get(function.name,()):
        function.attributes.add(attribute)
    # Both helpers return the same pointer after their reference-count effect.
    # Only Py_NewRef requires/returns non-NULL; Py_XNewRef(NULL) stays NULL.
    if function.name in ('Py_NewRef','Py_XNewRef'):
        function.args[0].attributes.add('returned')
        if function.name=='Py_NewRef':
            function.args[0].attributes.add('nonnull')
            function.return_value.attributes.add('nonnull')
    return function


def annotate_call(instruction):
    """Describe normalized C-int results without changing call memory effects."""
    callee=instruction.callee
    if not isinstance(callee,ir.Function) or not callee.is_declaration:return instruction
    bounds=API_RESULT_RANGES.get(callee.name)
    if bounds is not None and instruction.type==ir.IntType(32):
        module=instruction.parent.function.module
        instruction.set_metadata('range',module.add_metadata([
            ir.Constant(instruction.type,value) for value in bounds]))
    return instruction


def annotate_access(instruction,semantic,*,nonnull=False,value_range=None,immutable=False):
    """Attach only facts justified by this particular physical access site.

    The scalar tags are siblings under one conservative root; untagged accesses
    and unknown calls may alias everything. Do not label generic object payloads
    with mutually exclusive tags unless their representation was guarded.
    """
    if immutable and semantic not in IMMUTABLE_FIELDS:
        raise ValueError('mutable field cannot be invariant: '+semantic)
    module=instruction.parent.function.module
    root=module.add_metadata(['RecomPyler CPython 3.14.4 fields'])
    any_field=module.add_metadata(['any field',root,ir.Constant(ir.IntType(64),0)])
    field=module.add_metadata([semantic,any_field,ir.Constant(ir.IntType(64),0)])
    instruction.set_metadata('tbaa',module.add_metadata([field,field,ir.Constant(ir.IntType(64),0)]))
    if nonnull:instruction.set_metadata('nonnull',module.add_metadata([]))
    if immutable:instruction.set_metadata('invariant.load',module.add_metadata([]))
    if value_range is not None:
        kind=instruction.type
        if not isinstance(kind,ir.IntType):raise TypeError('range requires an integer load')
        instruction.set_metadata('range',module.add_metadata([ir.Constant(kind,item) for item in value_range]))
    return instruction


def assume(builder,condition):
    """A caller must place this after the guard's failing edge has exited."""
    function=builder.module.declare_intrinsic('llvm.assume')
    return builder.call(function,[condition])


def _frame_passes():
    """Promote local slots and simplify the guards around opaque callbacks."""
    manager = binding.create_new_module_pass_manager()
    manager.add_simplify_cfg_pass()
    manager.add_sroa_pass()
    manager.add_instruction_combine_pass()
    manager.add_simplify_cfg_pass()
    manager.add_dead_store_elimination_pass()
    manager.add_instruction_combine_pass()
    manager.add_simplify_cfg_pass()
    manager.add_global_dead_code_eliminate_pass()
    return manager


def optimize_module(module,target,*,speed_level=3,shared_frame=False):
    """Share validation and strict FP rules across JIT and offline emission."""
    module.verify()
    # llvmlite 0.50's IR attribute table lacks willreturn and strictfp, although
    # its bundled LLVM supports it through the public binding API.
    # Constrained operations require a declaration. Avoid printing every
    # definition just to search for uses when no such intrinsic exists.
    constrained = any(f.is_declaration and f.name.startswith('llvm.experimental.constrained.')
                      for f in module.functions)
    for function in module.functions:
        if function.is_declaration and function.name in API_ATTRIBUTES:
            function.add_function_attribute('willreturn')
        if constrained and not function.is_declaration and 'llvm.experimental.constrained.' in str(function):
            function.add_function_attribute('strictfp')
    if speed_level > 0:
        with binding.create_pipeline_tuning_options(speed_level=speed_level) as tuning:
            with binding.create_pass_builder(target,tuning) as passes:
                with (_frame_passes() if shared_frame else passes.getModulePassManager()) as manager:
                    manager.run(module,passes)
        module.verify()
    return module
