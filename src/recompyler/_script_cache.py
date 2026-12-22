"""Share a protected CPython compilation across sessions and script launches."""
import _imp
import marshal
import os
import sys
import zlib
from _sha2 import sha256
from time import perf_counter_ns

from . import _cache_root, _plain_source
from ._stencil_cache import _publish_recipe, _read_blob, _verified_payload


_MAX_CODE = 4 * 1024 * 1024


def _identity(adapter, raw, columns):
    # A source compilation depends on the interpreter, not LLVM or the
    # application's location. Use the actual position-table setting, even
    # when configured by the environment instead of -X.
    image = adapter.python_image()
    if not image:
        return None
    config = (b"script-code-v1-zlib", image[0], _imp.pyc_magic_number_token,
              sys.flags.optimize, sys.get_int_max_str_digits(), columns)
    digest = sha256(marshal.dumps(config, 2, allow_code=False))
    digest.update(raw)
    return digest.digest()


def _restore(adapter, path, key, filename):
    try:
        body = _verified_payload(adapter, _read_blob(path), key)
        if body is None:
            return None
        # Never unmarshal an executable object before authenticating the
        # entire record with this source's key and checking its contents.
        reader = zlib.decompressobj()
        data = reader.decompress(body, _MAX_CODE + 1)
        if len(data) > _MAX_CODE or not reader.eof or reader.unused_data:
            return None
        code = marshal.loads(data)
        if type(code) is type(_restore.__code__) and code.co_name == "<module>":
            _imp._fix_co_filename(code, filename)
            return code
    except (OSError, EOFError, ValueError, TypeError, OverflowError, zlib.error):
        pass


def prepare(adapter, filename, directory=None, raw=None):
    """Return code and reuse status, or leave the normal source path in charge."""
    if os.environ.get("RECOMPYLER_STENCIL_CACHE") == "0" or sys.gettrace() or sys.getprofile():
        return None
    columns = adapter.script_config()
    if columns is None:
        return None
    if raw is None:
        with open(filename, "rb") as stream:
            raw = stream.read()
    if not _plain_source(raw):
        return None
    key = _identity(adapter, raw, columns)
    if key is None:
        return None
    path = os.path.join(_cache_root(directory), "script-code-v1", key.hex() + ".rbc")
    code = _restore(adapter, path, key, filename)
    if code is not None:
        return code, True

    # Never suppress a compile-time warning on a later launch. If the
    # compiler emits one, retry through the ordinary warning/error path.
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        start = perf_counter_ns()
        code = compile(raw, filename, "exec", dont_inherit=True)
        elapsed = perf_counter_ns() - start
    # A large comment or literal can be cheap to parse. Don't publish a
    # record when the protected read itself could cost more than the parse.
    if elapsed >= 1_000_000 and adapter.script_config() == columns:
        try:
            payload = marshal.dumps(code)
            if len(payload) <= _MAX_CODE:
                packed = zlib.compress(payload, 1)
                if len(packed) <= 1024 * 1024 - 1024:
                    _publish_recipe(adapter, path, key, packed)
        except (OSError, OverflowError, TypeError, ValueError):
            pass
    return code, False
