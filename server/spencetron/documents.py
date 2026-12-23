"""Word documents the user attaches to a chat message (SPEC 4.7 "Documents").

Only ``.docx`` (Office Open XML) is accepted: a zip archive with ``word/document.xml``,
judged by its bytes and never by its file name or claimed type. The text is pulled out with the
standard library (no third-party package on the control server), bounded in size and time, so
the model can read the document even when it has no file tools; the original file is still
saved in the bot's inbox like an attached picture.

    is_docx(data)     -> True when the bytes start with a zip local-file header
    inspect(data)     -> DocInfo(mime, chars, text)   raises DocError with a readable reason
    human_size(n)     -> "532 KB" / "1.2 MB" (same wording as the picture rules)
"""

from __future__ import annotations

import io
import re
import xml.etree.ElementTree as ET
import zipfile
import zlib
from dataclasses import dataclass

from spencetron_common.images import human_size

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
ACCEPTED = "Word (.docx)"
EXTENSION = "docx"
MAX_DOC_BYTES = 1024 * 1024 * 1024         # one document, as uploaded: 1 GB (pictures keep their 10 MB cap)
MAX_XML_BYTES = 24 * 1024 * 1024           # decompressed word/document.xml
MAX_DOC_CHARS = 30_000                     # extracted text given to the model per document
MAX_TOTAL_DOC_CHARS = 48_000               # ...and for all documents of one message

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"      # the older Word 97-2003 .doc container
_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


class DocError(ValueError):
    """Not an acceptable document; the message can be shown to a user or a model."""


@dataclass(frozen=True)
class DocInfo:
    mime: str
    chars: int
    text: str


def is_docx(data: bytes) -> bool:
    """A .docx is a zip archive: the local-file header is the only signature it has."""
    return bytes(data[:4]) == _ZIP_MAGIC


def _read_part(archive: zipfile.ZipFile, name: str, limit: int) -> bytes:
    """One archive member read up to ``limit`` decompressed bytes (zip bombs are refused)."""
    try:
        member = archive.getinfo(name)
    except KeyError:
        raise DocError("it is not a Word (.docx) document (it has no %s)" % name)
    if member.file_size > limit:
        raise DocError("its %s is too large to read" % name)
    with archive.open(member) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise DocError("its %s is too large to read" % name)
    return data


def extract_text(xml: bytes) -> str:
    """Readable text of ``word/document.xml``: one line per paragraph, tabs and breaks kept.

    Text boxes, hyperlinks and table cells are nested runs like any other, so ``iter()`` over a
    paragraph picks them all up. A DOCTYPE/ENTITY declaration is refused outright: a document
    the user uploads has no reason to carry one, and refusing it keeps XML entity expansion out
    of the control server."""
    if b"<!ENTITY" in xml or b"<!DOCTYPE" in xml:
        raise DocError("its main document part has an XML document type declaration, which is not supported")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        raise DocError("its main document part is not valid XML")
    lines: list[str] = []
    for paragraph in root.iter(_W + "p"):
        parts: list[str] = []
        for node in paragraph.iter():
            tag = node.tag
            if tag == _W + "t":
                parts.append(node.text or "")
            elif tag == _W + "tab":
                parts.append("\t")
            elif tag in (_W + "br", _W + "cr"):
                parts.append("\n")
        lines.append("".join(parts).rstrip())
    text = "\n".join(lines)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def inspect(data: bytes, max_bytes: int = MAX_DOC_BYTES) -> DocInfo:
    """Identify and read ``data`` or say why it is not acceptable."""
    if not data:
        raise DocError("it is empty")
    if len(data) > max_bytes:
        raise DocError("it is %s; the limit is %s" % (human_size(len(data)), human_size(max_bytes)))
    if bytes(data[:8]) == _OLE_MAGIC:
        raise DocError("it is an older Word (.doc) file, not .docx (judged by its content, not its name)")
    if not is_docx(data):
        raise DocError("it is not a Word (.docx) document (judged by its content, not its name)")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set(archive.namelist())
            if "[Content_Types].xml" not in names:
                raise DocError("it is not a Word (.docx) document (it has no [Content_Types].xml)")
            xml = _read_part(archive, "word/document.xml", MAX_XML_BYTES)
    except DocError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, ValueError, RuntimeError, zlib.error):
        raise DocError("it is damaged or incomplete (not a readable .docx archive)")
    text = extract_text(xml)
    return DocInfo(DOCX_MIME, len(text), text)
