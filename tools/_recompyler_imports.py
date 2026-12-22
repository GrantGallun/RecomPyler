"""Checked startup bytecode for the Windows 3.14 portable launcher."""
import _frozen_importlib_external as external
import _imp
import os
import sys


class _CheckedSource(external.SourceFileLoader):
    hits = 0
    numpy_hits = 0

    def get_code(self, fullname):
        from _recompyler_numpy_pack import entries
        entry = entries.get(fullname)
        if entry is not None and fullname == self.name:
            digest, data = entry
            try:
                source = self.get_data(self.path)
            except OSError:
                pass
            else:
                if _imp.source_hash(_imp.pyc_magic_number_token, source) == digest:
                    code = external._compile_bytecode(data, name=fullname, source_path=self.path)
                    _CheckedSource.hits += 1
                    if fullname.startswith("numpy."):
                        _CheckedSource.numpy_hits += 1
                    return code
        return super().get_code(fullname)


def _finder(path):
    details = [(_CheckedSource if loader is external.SourceFileLoader else loader, suffixes)
               for loader, suffixes in external._get_supported_file_loaders()]
    return external.FileFinder(path, *details)


def _hook(path):
    # Keep script directories, zip imports and unrelated packages untouched.
    if type(path) is str:
        _, marker, rest = path.partition(os.sep + "site-packages" + os.sep + "numpy")
        numpy = marker and (not rest or rest.startswith(os.sep))
        standard = (path == sys._stdlib_dir or (path.startswith(sys._stdlib_dir + os.sep)
                    and "site-packages" not in path.split(os.sep)))
        if (standard or numpy) and external._path_isdir(path):
            return _finder(path)
    raise ImportError


def report():
    if _CheckedSource.hits:
        print(f"[recompyler] import_pack={_CheckedSource.hits} numpy_imports={_CheckedSource.numpy_hits}",
              file=sys.stderr)


def install():
    if sys.flags.optimize or not _imp.is_frozen("_recompyler_numpy_pack"):
        return
    # importlib changes the bootstrap module's name during site startup.
    # Compare the factory code and closure to avoid preempting custom finders.
    default = external.FileFinder.path_hook(*external._get_supported_file_loaders())
    if any(h is _hook for h in sys.path_hooks):
        return
    for index, hook in enumerate(sys.path_hooks):
        if (type(hook) is type(_hook) and hook.__code__ is default.__code__
                and hook.__closure__ == default.__closure__):
            sys.path_hooks.insert(index, _hook)
            # Site startup usually populated this entry already. Preserve
            # custom loaders and the full ordering of sys.path and sys.meta_path.
            root = sys._stdlib_dir
            finder = sys.path_importer_cache.get(root)
            if (type(finder) is external.FileFinder and finder.path == root
                    and finder._loaders == default(root)._loaders):
                sys.path_importer_cache[root] = _finder(root)
            return
