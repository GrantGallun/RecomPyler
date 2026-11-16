"""Shared CPython-bytecode SSA IR; existing frontends remain independent."""
from .builder import build, build_code, UnsupportedBytecode
from .verifier import verify, VerificationError
from .passes import PassManager

__all__ = ['build','build_code','verify','PassManager','UnsupportedBytecode','VerificationError']

from .compiler import compile_function, compilation_info
__all__ += ["compile_function", "compilation_info"]
