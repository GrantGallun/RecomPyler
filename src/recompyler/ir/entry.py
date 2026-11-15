"""Native vectorcall entry for direct LLVM bodies (no Numba or Python bridge).

body(original, args, nargsf, kwnames) receives borrowed original/vectorcall input,
GIL held, and returns a NEW reference or NULL with the current Python error.
keepalive must retain every machine-code module used by body and guards. Guards
have int(PyObject* original) ABI: 1 = enter, 0 = original call, -1 = pending error.
An optional runner has PyObject*(void* body, original, args, nargsf, kwnames)
ABI and supplies the canonical native source-frame barrier. An optional owned
runner receives a sixth borrowed argument, the actual entry callable, for shared
provider ownership validation. The hooks are mutually exclusive. Passing this
hook alone does not transfer argument ownership or establish admission. Binding, source
frames and operation cleanup belong to the shared IR lowering.
This low-level constructor does not establish semantic admission of a body.
"""
from .symbols import require_runtime


def create_callable(original_function,body_address,keepalive,guards=(),*,runner_address=0,owned_runner_address=0):
    require_runtime()
    from . import _entry_native
    return _entry_native.create_callable(original_function,body_address,keepalive,tuple(guards),runner_address,owned_runner_address)
