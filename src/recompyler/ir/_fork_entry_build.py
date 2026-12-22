"""Shared build stamp and compiler input list for the Windows fork adapter."""
from hashlib import sha256
from pathlib import Path
import sys
import sysconfig


_REGION_HEADERS = (
    '_data_dependencies.h', '_indexed_dependencies.h', '_indexed_reduction.h', '_projection_fold.h', '_pair_stream.h', '_return_demand.h', '_pair_count.h', '_indexed_gather.h', '_indexed_scan.h', '_indexed_view.h',
    '_view_consumers.h', '_view_reuse.h', '_call_fold.h', '_view_flow.h', '_sequence_entry.h', '_method_fold.h',
    '_record_access.h', '_stateful_region.h', '_indexed_effects.h', '_indexed_init.h', '_indexed_filter.h', '_window_tail.h', '_field_transfer.h', '_predicate_walk.h', '_split_entry.h',
    '_recurrence.h', '_numeric_leaf.h',
)
_COMPILER_FILES = (
    '_adaptive.py', '_typed_config.py',
    'typed.py', 'attr_ic.py', 'vstr.py', 'vcomplex.py', 'typed_cache.py', '_typed_cache_bindings.py', '_typed_image.py',
    'typed_loader.py', 'lower_llvm.py', 'llvm_semantics.py', 'builder.py',
    'bytecode.py', 'semantics.py', 'symbols.py', '_fork_entry_build.py',
    '_fork_entry_native.c', '_typed_warm.h', '_typed_warm_inputs.h',
    '_typed_warm_bindings.h', '_typed_run.h', '_source_watch.h', '_typed_tier0.h',
    *_REGION_HEADERS, '_typed_stencils_gen.h', '_typed_stencil_rt.h', '_typed_stencil_core.h', '_typed_stencil_lists.h',
    '_typed_stencil_recipe.h', '_typed_stencil_maps.h', '_typed_stencil_fusion.h', '_typed_array_simd.h', '_typed_stencil_vector.h',
    '../_stencil_compile.py', '../_stencil_cache.py', '../_stencil_ops.py', '../_stencil_analysis.py', '../_stencil_ranges.py',
    '../_scalar_region.py', '../_stateful.py', '../_numeric_leaf.py', '../_stencil_dependencies.py', '../_stencil_graph.py',
    '../_stencil_ir.py', '../_element_graph.py', '../_storage.py',
    '../_stencil_batch.py', '../_stencil_interchange.py', '../_instruction_stream.py',
)
_FRAME_MODULE = 'recompyler._source_frames_native'
_WINDOWS_ADAPTER = '_recompyler_fork'


def _source_bytes(path):
    # Line endings depend on the checkout (core.autocrlf), not on the source.
    return path.read_bytes().replace(b'\r\n', b'\n')


def compiler_digest(directory, provider):
    directory = Path(directory)
    digest = sha256()
    for path in (directory / name for name in _COMPILER_FILES):
        digest.update(sha256(_source_bytes(path)).digest())
    digest.update(sha256(Path(provider).read_bytes()).digest())
    return digest.hexdigest()


def _frame_files():
    source = Path(__file__).resolve().parent
    return source.parent / '_source_frames_native.c', source / 'generator_ops.h'


def frame_inputs():
    return tuple(sha256(_source_bytes(path)).digest() for path in _frame_files())


def frame_file_hashes():
    """Raw file hashes, compared by the console build against the files on disk."""
    return tuple(sha256(path.read_bytes()).digest() for path in _frame_files())


def adapter_stamp_path(extension):
    return Path(str(extension) + '.stamp')


def guard_extensions():
    """These extensions read interpreter internals only on a matching build."""
    import json
    from setuptools import Extension

    return [Extension(
        'recompyler.' + name, ['src/recompyler/' + name + '.c'],
        depends=['src/recompyler/_guards.h', 'src/recompyler/ir/passive_audit.h'],
        define_macros=[('RECOMPYLER_GUARD_BUILD_SIGNATURE', json.dumps(sys.version))],
    ) for name in ('_flat_native', '_heap')]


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
                 ('_typed_warm.h', '_typed_warm_inputs.h', '_typed_warm_bindings.h', '_typed_run.h',
                  '_typed_tier0.h', '_typed_stencils_gen.h', '_typed_stencil_rt.h',
                  *_REGION_HEADERS, '_typed_stencil_core.h', '_typed_stencil_lists.h',
                  '_typed_stencil_recipe.h', '_typed_stencil_maps.h', '_typed_stencil_fusion.h', '_typed_array_simd.h', '_typed_stencil_vector.h', 'generator_ops.h')],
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
    # warm_directory_stamps compares basenames in one directory at a time.
    # Group the planner inputs with the package-level frame extension.
    ir_files, package_files = [], [name]
    for filename in _COMPILER_FILES:
        path = Path(filename)
        if path.parent == Path('..'):
            package_files.append(path.name)
        elif path.parent == Path('.'):
            ir_files.append(path.name)
        else:
            raise ValueError(f'Unsupported warm input directory: {path.parent}')
    names = ', '.join(f'L"{filename}"' for filename in ir_files)
    package_names = ', '.join(f'L"{filename}"' for filename in package_files)
    abi = sha256(b''.join(frame_inputs())).hexdigest()
    header.with_suffix('.sha256').write_text(
        '\n'.join(value.hex().upper() for value in frame_file_hashes()) + '\n', encoding='ascii')
    header.with_suffix('.stamp').write_text(f'{digest} {abi}\n', encoding='ascii')
    header.write_text(
        f'#define RC_WARM_COMPILER_FILES {{{names}}}\n'
        f'#define RC_WARM_PACKAGE_FILES {{{package_names}}}\n'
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
                # Lets _recompyler_adapter tell whether a console built-in
                # adapter was built from the same sources as this file.
                stamp = header.with_suffix('.stamp').read_text(encoding='ascii')
                adapter_stamp_path(self.get_ext_fullpath(_WINDOWS_ADAPTER)).write_text(
                    stamp, encoding='ascii')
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
