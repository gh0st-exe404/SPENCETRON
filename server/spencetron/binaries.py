"""Windows programs (.exe / .dll) the user attaches to a chat message for binary analysis.

A PE file is never run or loaded here: its header is parsed with bounds checks to build a
static summary for the model (format, machine, subsystem, compile timestamp, sections, imported
DLLs, SHA-256, printable strings), and the original bytes are saved in the bot's inbox so its
tools (``file``, ``strings``, Python, a disassembler) can go deeper.

    looks_like_pe(data) -> True when the bytes start with the DOS "MZ" signature
    is_pe(data)         -> True when that header points at a valid PE signature
    inspect(data)       -> PeInfo(mime, ext, text)   raises PeError with a readable reason
"""

from __future__ import annotations

import hashlib
import re
import struct
from dataclasses import dataclass
from datetime import datetime, timezone

from spencetron_common.images import human_size

PE_MIME = "application/vnd.microsoft.portable-executable"
ACCEPTED = "Windows (.exe/.dll)"
EXTENSIONS = ("exe", "dll")
MAX_EXE_BYTES = 1024 * 1024 * 1024         # one program, as uploaded: 1 GB (same cap as a document)
MAX_SECTIONS = 96
MAX_IMPORT_DLLS = 64
MAX_STRINGS = 120
MAX_STRINGS_CHARS = 6000
_STRINGS_SCAN_BYTES = 32 * 1024 * 1024     # printable strings are sampled from the first and last 32 MB
_MIN_STRING = 6

_MACHINES = {
    0x014C: "x86 (32-bit)",
    0x0166: "MIPS R4000",
    0x01C0: "ARM",
    0x01C4: "ARMv7 (Thumb-2)",
    0x0200: "Itanium",
    0x8664: "x64 (AMD64)",
    0xAA64: "ARM64",
}
_SUBSYSTEMS = {
    1: "native (driver)",
    2: "Windows GUI",
    3: "Windows console",
    7: "POSIX console",
    9: "Windows CE",
    10: "EFI application",
    11: "EFI boot service driver",
    12: "EFI runtime driver",
    13: "EFI ROM",
    14: "Xbox",
    16: "Windows boot application",
}
_SECTION_FLAGS = (
    (0x20000000, "executable"),
    (0x40000000, "readable"),
    (0x80000000, "writable"),
    (0x00000020, "code"),
    (0x00000040, "initialized data"),
    (0x00000080, "uninitialized data"),
)


class PeError(ValueError):
    """Not an acceptable Windows program; the message can be shown to a user or a model."""


@dataclass(frozen=True)
class PeInfo:
    mime: str
    ext: str          # "exe" or "dll"
    text: str         # static summary given to the model


def looks_like_pe(data: bytes) -> bool:
    return len(data) >= 2 and data[:2] == b"MZ"


def _pe_offset(data: bytes) -> int | None:
    if len(data) < 0x40 or data[:2] != b"MZ":
        return None
    offset = int.from_bytes(data[0x3C:0x40], "little")
    if offset < 4 or offset + 24 > len(data) or data[offset:offset + 4] != b"PE\x00\x00":
        return None
    return offset


def is_pe(data: bytes) -> bool:
    return _pe_offset(data) is not None


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]], size_of_headers: int) -> int | None:
    """File offset of a relative virtual address, or None when it is not backed by the file."""
    for va, vsize, raw_ptr, raw_size in sections:
        span = max(vsize, raw_size)
        if va <= rva < va + span:
            delta = rva - va
            return raw_ptr + delta if delta < raw_size else None
    if rva < size_of_headers:
        return rva
    return None


def _cstring(data: bytes, offset: int | None, limit: int = 256) -> str:
    if offset is None or offset < 0 or offset >= len(data):
        return ""
    end = data.find(b"\x00", offset, min(len(data), offset + limit))
    if end < 0:
        end = min(len(data), offset + limit)
    return data[offset:end].decode("latin-1", "replace")


def _imports(data: bytes, import_rva: int, sections: list[tuple[int, int, int, int]], size_of_headers: int) -> list[str]:
    """DLL names from the import directory table (bounded; bad tables just give fewer names)."""
    if not import_rva:
        return []
    start = _rva_to_offset(import_rva, sections, size_of_headers)
    if start is None:
        return []
    names: list[str] = []
    for index in range(256):
        offset = start + index * 20
        if offset + 20 > len(data):
            break
        oft, _stamp, _forwarder, name_rva, first_thunk = struct.unpack_from("<IIIII", data, offset)
        if oft == 0 and name_rva == 0 and first_thunk == 0:
            break
        if name_rva == 0:
            continue
        name = _cstring(data, _rva_to_offset(name_rva, sections, size_of_headers))
        if name and name not in names:
            names.append(name)
            if len(names) >= MAX_IMPORT_DLLS:
                break
    return names


def _strings(data: bytes) -> list[str]:
    """A bounded sample of printable ASCII strings (length >= 6), for quick triage. On a very
    large file only the first and last 32 MB are scanned, so the summary stays fast."""
    if len(data) > 2 * _STRINGS_SCAN_BYTES:
        windows = (data[:_STRINGS_SCAN_BYTES], data[-_STRINGS_SCAN_BYTES:])
    else:
        windows = (data,)
    found: list[str] = []
    seen: set[str] = set()
    used = 0
    for window in windows:
        for match in re.finditer(rb"[\x20-\x7e]{%d,}" % _MIN_STRING, window):
            text = match.group(0).decode("ascii", "ignore")
            if len(text) > 200:
                text = text[:200] + "..."
            if text in seen:
                continue
            seen.add(text)
            found.append(text)
            used += len(text) + 1
            if len(found) >= MAX_STRINGS or used >= MAX_STRINGS_CHARS:
                return found
    return found


def _section_flags(value: int) -> str:
    flags = [label for bit, label in _SECTION_FLAGS if value & bit]
    return ", ".join(flags) or "none"


def inspect(data: bytes, max_bytes: int = MAX_EXE_BYTES) -> PeInfo:
    """Parse the PE headers and return a static analysis summary. Never executes anything."""
    if not data:
        raise PeError("it is empty")
    if len(data) > max_bytes:
        raise PeError("it is %s; the limit is %s" % (human_size(len(data)), human_size(max_bytes)))
    pe = _pe_offset(data)
    if pe is None:
        if looks_like_pe(data):
            raise PeError("it is damaged or incomplete (its PE header is missing or cut off)")
        raise PeError("it is not a Windows (.exe/.dll) program (judged by its content, not its name)")

    try:
        machine, nsections, timestamp, _sym_ptr, _nsym, opt_size, characteristics = struct.unpack_from(
            "<HHIIIHH", data, pe + 4)
    except struct.error:
        raise PeError("its PE header is damaged or incomplete")
    opt = pe + 24
    if opt_size < 112 or opt + opt_size > len(data):
        raise PeError("its optional header is damaged or incomplete")
    magic = int.from_bytes(data[opt:opt + 2], "little")
    if magic == 0x10B:
        bits, image_base, directory_base = 32, int.from_bytes(data[opt + 28:opt + 32], "little"), 96
    elif magic == 0x20B:
        bits, image_base, directory_base = 64, int.from_bytes(data[opt + 24:opt + 32], "little"), 112
    else:
        raise PeError("its optional header format is not recognised (not PE32 or PE32+)")

    entry_rva = int.from_bytes(data[opt + 16:opt + 20], "little")
    size_of_headers = int.from_bytes(data[opt + 60:opt + 64], "little")
    subsystem = int.from_bytes(data[opt + 68:opt + 70], "little")

    import_rva = 0
    directories = opt + directory_base
    count_offset = opt + (92 if bits == 32 else 108)
    if count_offset + 4 <= opt + opt_size:
        directory_count = int.from_bytes(data[count_offset:count_offset + 4], "little")
        if directory_count > 1 and directories + 16 <= opt + opt_size and directories + 16 <= len(data):
            import_rva = int.from_bytes(data[directories + 8:directories + 12], "little")

    section_table = opt + opt_size
    raw_sections: list[tuple[int, int, int, int]] = []
    lines_sections: list[str] = []
    sections_to_read = min(nsections, MAX_SECTIONS)
    if sections_to_read and section_table + 40 * sections_to_read > len(data):
        raise PeError("its section table is damaged or incomplete")
    for index in range(sections_to_read):
        offset = section_table + index * 40
        raw_name = data[offset:offset + 8].split(b"\x00", 1)[0]
        name = raw_name.decode("latin-1", "replace").strip() or "(unnamed)"
        virtual_size, virtual_address, raw_size, raw_pointer = struct.unpack_from("<IIII", data, offset + 8)
        section_characteristics = int.from_bytes(data[offset + 36:offset + 40], "little")
        raw_sections.append((virtual_address, virtual_size, raw_pointer, raw_size))
        lines_sections.append("  %-8s virtual=0x%X raw=0x%X  %s" % (
            name, virtual_size, raw_size, _section_flags(section_characteristics)))

    imports = _imports(data, import_rva, raw_sections, size_of_headers)
    strings = _strings(data)

    is_dll = bool(characteristics & 0x2000)
    kind_bits = []
    if characteristics & 0x0002:
        kind_bits.append("executable")
    if is_dll:
        kind_bits.append("DLL")
    if characteristics & 0x0001:
        kind_bits.append("relocatable")
    if characteristics & 0x0020:
        kind_bits.append("large address aware")
    stamp = "not set"
    if 0 < timestamp < 4102444800:
        stamp = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    lines = [
        "PE format: PE32%s (%d-bit)" % ("+" if bits == 64 else "", bits),
        "Machine: " + _MACHINES.get(machine, "unknown (0x%04X)" % machine),
        "Kind: " + (", ".join(kind_bits) or "none"),
        "Subsystem: " + _SUBSYSTEMS.get(subsystem, "unknown (%d)" % subsystem),
        "Compile timestamp: %s (%d)" % (stamp, timestamp),
        "Entry point RVA: 0x%X   Image base: 0x%X" % (entry_rva, image_base),
        "File size: %s (%d bytes)" % (human_size(len(data)), len(data)),
        "SHA-256: " + hashlib.sha256(data).hexdigest(),
        "Sections (%d):" % len(lines_sections),
        *(lines_sections or ["  (none)"]),
        "Imported DLLs (%d): %s" % (len(imports), ", ".join(imports) if imports else "(none listed)"),
        "Printable strings (first %d, length >= %d):" % (len(strings), _MIN_STRING),
        *(["  " + item for item in strings] or ["  (none)"]),
    ]
    return PeInfo(PE_MIME, "dll" if is_dll else "exe", "\n".join(lines))
