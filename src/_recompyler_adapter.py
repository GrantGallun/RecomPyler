"""Pick the warm-cache adapter that matches the compiler sources on sys.path.

A console can carry the adapter as a built-in module, stamped with the
compiler sources it was built from. Built-in modules win every import, so
after a compiler edit, or in another checkout, the built-in would quietly
turn the cache off. When the source tree has its own built adapter, use the
built-in only if both were stamped from the same sources; otherwise load the
tree's adapter file. Kept free of package imports: it runs on the warm path.
"""
import sys

_NAME = '_recompyler_fork'


def _root():
    # Same rule as the adapter's stamp lookup: the first path entry that
    # has a recompyler package (or co-located adapter) directory, ignoring bare folders.
    from os.path import isdir, isfile, join
    for entry in sys.path:
        if type(entry) is not str:
            continue
        base = entry or '.'
        if isdir(join(base, 'recompyler')) and (
                isfile(join(base, 'recompyler', '__init__.py'))
                or isfile(join(base, '_recompyler_adapter.py'))):
            return base
    return None


def _builtin_stamp(builtin, root):
    digest = getattr(builtin, 'COMPILER_DIGEST', None)
    if digest is None:
        signature = builtin.cache_signature(root)
        digest = signature[3] if signature else None
    return f'{digest} {builtin.FRAME_CACHE_ABI}'


class _Spec:
    def __init__(self, name, origin):
        self.name, self.origin = name, origin


def _load_file(path):
    import _imp
    from os.path import abspath

    path = abspath(path)  # LoadLibraryEx rejects relative paths
    module = _imp.create_dynamic(_Spec(_NAME, path))
    _imp.exec_dynamic(module)
    module.__file__ = path
    return module


def _select():
    module = sys.modules.get(_NAME)
    if module is not None:
        return module
    if _NAME in sys.builtin_module_names:
        import _imp
        from os.path import isfile, join

        root = _root()
        if root is not None:
            path = join(root, _NAME + _imp.extension_suffixes()[0])
            if isfile(path):
                try:
                    with open(path + '.stamp', 'rb') as file:  # text mode costs ~0.3 ms
                        stamp = file.read().strip().decode('ascii')
                except OSError:
                    stamp = None
                builtin = _imp.create_builtin(_Spec(_NAME, 'built-in'))
                if stamp is None or stamp != _builtin_stamp(builtin, root):
                    module = _load_file(path)
                else:
                    module = builtin
                sys.modules[_NAME] = module
                return module
    import ctypes
    if not hasattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative'):
        raise ImportError('_recompyler_fork requires the RecomPyler CPython fork')
    import _recompyler_fork as module
    return module


adapter = _select()
