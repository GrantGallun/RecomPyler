"""Convert the typed tier's AMD64 MCJIT ELF objects to native cache images."""
from struct import Struct

_ELF = Struct('<16sHHIQQQIHHHHHH')
_SECTION = Struct('<IIQQQQIIQQ')
_SYMBOL = Struct('<IBBHQQ')
_RELA = Struct('<QQq')
_U64 = Struct('<Q')
_LOCAL = Struct('<I')
_EXTERNAL = Struct('<II')
_PAGE = 4096
_MASK = (1 << 64) - 1


def _align(value, alignment):
    if alignment < 1 or alignment > _PAGE or alignment & (alignment - 1):
        raise ValueError('unsupported ELF alignment')
    return (value + alignment - 1) & -alignment


def _string(table, offset):
    return table[offset:table.index(b'\0', offset)].decode('ascii')


def prepare_image(obj, externals):
    """Return entry points and an image with virtual offsets and unpadded storage."""
    ident, kind, machine, version, _, _, shoff, _, _, _, _, shsize, shnum, shstr = _ELF.unpack_from(obj)
    if (ident[:7] != b'\x7fELF\x02\x01\x01' or (kind, machine, version) != (1, 62, 1)
            or shsize != _SECTION.size or not 0 < shstr < shnum):
        raise ValueError('unsupported native object format')
    sections = [_SECTION.unpack_from(obj, shoff + i * shsize) for i in range(shnum)]

    def section_data(index):
        _, _, _, _, offset, size, *_ = sections[index]
        if offset + size > len(obj):
            raise ValueError('truncated ELF section')
        return obj[offset:offset + size]

    names = section_data(shstr)
    text, data = bytearray(), bytearray()
    layout = {}
    # VirtualAlloc supplies the zero-filled gap between RX text and RW data.
    # Both buffers start at page-aligned virtual offsets, so ELF alignment
    # within a buffer also satisfies alignment in the final address space.
    text_size = 0
    for executable in (True, False):
        image = text if executable else data
        for index, (name, typ, flags, _, _, size, _, _, align, _) in enumerate(sections):
            if not size or not flags & 2 or bool(flags & 4) != executable:
                continue
            if _string(names, name) == '.eh_frame':
                # MCJIT's ELF unwind table uses DWARF, which Windows x64 does
                # not consume. Native frame exits use CPython's return protocol.
                continue
            if (typ not in (1, 8) or flags & ~(0x10000000 | 0x37)
                    or executable and flags & 1):
                raise ValueError('unsupported allocated ELF section')
            start = _align(len(image), align)
            image.extend(bytes(start - len(image)))
            image.extend(bytes(size) if typ == 8 else section_data(index))
            layout[index] = text_size + start
        if executable:
            text_size = _align(len(text), _PAGE)

    tables = {}
    functions = {}
    for index, (_, typ, _, _, _, size, link, _, _, stride) in enumerate(sections):
        if typ != 2:
            continue
        if stride != _SYMBOL.size or size % stride:
            raise ValueError('invalid ELF symbol table')
        strings = section_data(link)
        table = []
        for name, info, _, section, value, _ in _SYMBOL.iter_unpack(section_data(index)):
            name = _string(strings, name)
            if section in layout and value > sections[section][5]:
                raise ValueError('symbol outside ELF section')
            if name in ('body', 'typed_leaf_entry') and section in layout and info & 15 == 2:
                functions[name] = layout[section] + value
            table.append((name, section, value))
        tables[index] = table
    if 'body' not in functions or any(offset >= len(text) for offset in functions.values()):
        raise ValueError('native frame body missing')

    local, external, used = bytearray(), bytearray(), {}
    relocated = set()
    for _, typ, _, _, offset, size, link, target, _, stride in sections:
        if target not in layout:
            continue
        if typ != 4:
            if typ == 9:
                raise ValueError('ELF REL relocations unsupported')
            continue
        if stride != _RELA.size or size % stride or offset + size > len(obj):
            raise ValueError('invalid ELF relocation table')
        for place, packed, addend in _RELA.iter_unpack(obj[offset:offset + size]):
            name, section, value = tables[link][packed >> 32]
            kind = packed & 0xffffffff
            if place + 8 > sections[target][5]:
                raise ValueError('relocation outside ELF section')
            place += layout[target]
            if any(position in relocated for position in range(place, place + 8)):
                raise ValueError('overlapping ELF relocations')
            relocated.update(range(place, place + 8))
            # There are no GOT slots in these objects. Use the image base as
            # the virtual GOT anchor so internal GOTOFF64 is position independent.
            if kind == 29 and section == 0 and name == '_GLOBAL_OFFSET_TABLE_':
                value = addend - place                         # GOT + A - P
            elif kind in (1, 25) and section in layout:
                value = layout[section] + value + addend
                if kind == 1:                                  # S + A
                    local.extend(_LOCAL.pack(place))
            elif kind in (1, 25) and section == 0 and (name in externals or name == '__chkstk'):
                value = addend
                index = used.setdefault(name, len(used))
                external.extend(_EXTERNAL.pack(place, 2 * index + (kind == 25)))
            else:
                raise ValueError(f'unsupported ELF relocation {kind}: {name}')
            if place < text_size:
                _U64.pack_into(text, place, value & _MASK)
            else:
                _U64.pack_into(data, place - text_size, value & _MASK)
    return functions, (text_size, (bytes(text), bytes(data)), bytes(local), bytes(external), tuple(used))
