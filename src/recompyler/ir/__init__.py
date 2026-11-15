"""Shared CPython-bytecode SSA IR; existing frontends remain independent."""
from .builder import build, UnsupportedBytecode
from .verifier import verify, VerificationError
from .passes import PassManager

__all__ = ['build','verify','PassManager','UnsupportedBytecode','VerificationError']

from .compiler import compile_function, compilation_info
__all__ += ["compile_function", "compilation_info"]
