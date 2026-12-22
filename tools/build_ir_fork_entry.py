"""Build the optional fork adapter in this checkout without installing it."""
import argparse
import ctypes
from filecmp import cmp
from pathlib import Path
import runpy
from shutil import copy2
import sys

from setuptools import setup
from setuptools.command.build_ext import build_ext


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--portable-guards', action='store_true',
                        help='build runtime-specific heap and flat guards in the staging directory')
    parser.add_argument('-b', '--build-lib', default='.cache/ir-fork-entry/lib')
    parser.add_argument('-t', '--build-temp', default='.cache/ir-fork-entry/obj')
    parser.add_argument('--builtin-header', metavar='DIRECTORY',
                        help='write the build stamp for the fork console executable')
    args = parser.parse_args()
    if not getattr(ctypes.pythonapi, 'PyUnstable_RPCode_SetNative', None):
        raise RuntimeError('build with the RecomPyler CPython fork')
    if sys.platform == 'win32':
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x4000)

    source = Path('src').resolve()
    fork_build = runpy.run_path(str(source / 'recompyler/ir/_fork_entry_build.py'))
    windows = sys.platform == 'win32'
    if args.builtin_header and not windows:
        parser.error('--builtin-header requires Windows')
    extensions = [fork_build['frame_extension']()] if windows else []
    if not args.builtin_header:
        adapter = fork_build['fork_extension']()
        adapter.optional = False
        extensions.append(adapter)
    staged = fork_build['guard_extensions']() if args.portable_guards else []
    for extension in staged:
        extension.include_dirs.insert(0, str(Path(sys.base_prefix) / 'PC'))
        extension.library_dirs.insert(0, str(Path(sys.executable).parent))
    distribution = setup(
        name='recompyler-ir-fork-entry-local',
        ext_modules=extensions + staged,
        cmdclass={'build_ext': fork_build['fork_build_class'](build_ext)},
        script_args=['build_ext', '--build-lib', args.build_lib, '--build-temp', args.build_temp]
                    + (['--force'] if staged else []),
    )
    command = distribution.get_command_obj('build_ext')
    for extension in extensions:
        name = command.get_ext_filename(extension.name)
        built, installed = Path(args.build_lib) / name, source / name
        if not installed.is_file() or not cmp(built, installed, shallow=False):
            copy2(built, installed)
        stamp = Path(str(built) + '.stamp')
        if stamp.is_file():
            copy2(stamp, str(installed) + '.stamp')
    if args.builtin_header:
        provider = source / command.get_ext_filename(extensions[0].name)
        print(fork_build['write_build_header'](args.builtin_header, provider))
    elif windows:
        fork_build['archive_legacy_adapter'](command, source)


if __name__ == '__main__':
    main()
