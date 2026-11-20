"""Shared build stamp and compiler input list for the Windows fork adapter."""
from hashlib import sha256
from pathlib import Path
import sys
import sysconfig


_COMPILER_FILES = (
    'typed.py', 'typed_cache.py', '_typed_cache_bindings.py', '_typed_image.py',
    'typed_loader.py', 'lower_llvm.py', 'llvm_semantics.py', 'builder.py',
    'bytecode.py', 'semantics.py', 'symbols.py', '_fork_entry_build.py',
)
_FRAME_MODULE = 'recompyler._source_frames_native'
_WINDOWS_ADAPTER = '_recompyler_fork'


def compiler_digest(directory, provider):
    directory = Path(directory)
    digest = sha256()
    for path in (*(directory / name for name in _COMPILER_FILES), Path(provider)):
        digest.update(sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def frame_inputs():
    source = Path(__file__).resolve().parent
    return tuple(sha256(path.read_bytes()).digest() for path in
                 (source.parent / '_source_frames_native.c', source / 'generator_ops.h'))


def frame_extension():
    from setuptools import Extension

    return Extension(_FRAME_MODULE, ['src/recompyler/_source_frames_native.c'])


def archive_legacy_adapter(command, root):
    old = Path(root) / command.get_ext_filename('recompyler.ir._fork_entry_native')
    if old.is_file():
        destination = Path(command.build_temp) / 'legacy'
        destination.mkdir(parents=True, exist_ok=True)
        old.replace(destination / old.name)


def fork_extension():
    from setuptools import Extension

    base = 'src/recompyler/'
    windows = sys.platform == 'win32'
    sources = [base + 'ir/_fork_entry_native.c']
    if windows:
        sources.append(base + '_source_frames_native.c')
    return Extension(
        _WINDOWS_ADAPTER if windows else 'recompyler.ir._fork_entry_native',
        sources,
        depends=[base + 'ir/' + name for name in
                 ('_typed_warm.h', '_typed_warm_inputs.h', '_typed_warm_bindings.h', 'generator_ops.h')],
        define_macros=[('RECOMPYLER_WARM_FRAMES', None)] if windows else [],
        libraries=['bcrypt'] if windows else [],
        optional=True,
    )


def write_build_header(directory, provider):
    from uuid import uuid4

    source = Path(__file__).resolve().parent
    digest = compiler_digest(source, provider) if provider.is_file() else ''
    name = '_source_frames_native' + sysconfig.get_config_var('EXT_SUFFIX')
    header = Path(directory).resolve() / 'recompyler_warm_build.h'
    header.parent.mkdir(parents=True, exist_ok=True)
    names = ', '.join(f'L"{filename}"' for filename in _COMPILER_FILES)
    inputs = frame_inputs()
    abi = sha256(b''.join(inputs)).hexdigest()
    header.with_suffix('.sha256').write_text(
        '\n'.join(value.hex().upper() for value in inputs) + '\n', encoding='ascii')
    header.write_text(
        f'#define RC_WARM_COMPILER_FILES {{{names}}}\n'
        f'#define RC_WARM_FRAME_FILE L"{name}"\n'
        f'#define RC_WARM_COMPILER_DIGEST "{digest}"\n'
        f'#define RC_WARM_FRAME_ABI "{abi}"\n'
        f'#define RC_WARM_ADAPTER_BUILD "{uuid4().hex}"\n',
        encoding='ascii',
    )
    return header


def fork_build_class(base):
    class ForkBuildExt(base):
        def build_extensions(self):
            extensions = self.extensions
            provider_extension = next((ext for ext in extensions if ext.name == _FRAME_MODULE), None)
            if provider_extension is not None and sys.platform == 'win32':
                inputs = ['src/recompyler/ir/generator_ops.h', 'src/recompyler/ir/_fork_entry_build.py']
                provider_extension.depends.extend(inputs)
                abi = sha256(b''.join(frame_inputs())).hexdigest()
                provider_extension.define_macros.append(('RECOMPYLER_FRAME_ABI', f'"{abi}"'))
            adapter = next((ext for ext in extensions if ext.name == _WINDOWS_ADAPTER), None)
            if adapter is None:
                return super().build_extensions()

            # The package build must fingerprint the newly built provider.
            # The adapter-only build uses the provider already in its source tree.
            builds_provider = provider_extension is not None
            self.extensions = [ext for ext in extensions if ext is not adapter]
            try:
                super().build_extensions()
                source = Path(__file__).resolve().parent
                provider_name = '_source_frames_native' + sysconfig.get_config_var('EXT_SUFFIX')
                provider = (Path(self.get_ext_fullpath(_FRAME_MODULE)) if builds_provider
                            else source.parent / provider_name)
                header = write_build_header(self.build_temp, provider)
                adapter.include_dirs.append(str(header.parent))
                adapter.depends.append(str(header))
                self.extensions = [adapter]
                super().build_extensions()
            finally:
                self.extensions = extensions
        def run(self):
            super().run()
            if self.dry_run or not any(ext.name == _WINDOWS_ADAPTER for ext in self.extensions):
                return
            root = Path(__file__).resolve().parents[2] if self.inplace else Path(self.build_lib)
            if (root / self.get_ext_filename(_WINDOWS_ADAPTER)).is_file():
                archive_legacy_adapter(self, root)

    return ForkBuildExt
