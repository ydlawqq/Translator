"""Source archive unpacking: tar.gz / gzipped .tex / plain tar / plain .tex.

Documents from arXiv are UNTRUSTED data (instruction.md section 13): archive
members are validated against path traversal, special file types and a hard
total size cap before anything touches the disk.
"""
from __future__ import annotations

import gzip
import logging
import tarfile
from io import BytesIO
from pathlib import Path, PurePosixPath

logger = logging.getLogger(__name__)

MAX_TOTAL_UNCOMPRESSED = 100 * 1024 * 1024  # 100 MB
MAX_MEMBER_NAME_LEN = 512

_GZIP_MAGIC = b"\x1f\x8b"
_TAR_MAGIC_OFFSET = 257


class SourceUnpackError(Exception):
    """Raised for unknown formats or unsafe/oversized archives."""


def _is_tar(data: bytes) -> bool:
    """Detect plain (uncompressed) tar via the ustar magic at offset 257."""
    if len(data) < _TAR_MAGIC_OFFSET + 8:
        return False
    magic = data[_TAR_MAGIC_OFFSET : _TAR_MAGIC_OFFSET + 8]
    return magic.startswith(b"ustar") or magic.rstrip(b"\x00").startswith(b"ustar")


def _is_gzip(data: bytes) -> bool:
    return data[:2] == _GZIP_MAGIC


def _looks_like_tex(data: bytes) -> bool:
    head = data[:4096].lstrip()
    return head.startswith((b"\\documentclass", b"%"))


def _validate_member_name(name: str) -> None:
    """Reject absolute paths, '..' components, drive letters and backslash tricks."""
    if len(name) > MAX_MEMBER_NAME_LEN:
        raise SourceUnpackError(f"Archive member name too long: {name[:80]}...")
    if "\\" in name:
        raise SourceUnpackError(f"Unsafe archive member name: {name[:80]}")
    pure = PurePosixPath(name)
    if pure.is_absolute() or not name:
        raise SourceUnpackError(f"Absolute archive member path: {name[:80]}")
    for part in pure.parts:
        if part == "..":
            raise SourceUnpackError(f"Path traversal in archive member: {name[:80]}")
        if part in ("", "."):
            raise SourceUnpackError(f"Empty path component in archive member: {name[:80]}")


def _extract_tar(data: bytes, mode: str, dest: Path) -> None:
    """Extract regular files only; reject links/specials and enforce size cap."""
    with tarfile.open(fileobj=BytesIO(data), mode=mode) as tar:
        members = tar.getmembers()
        total = 0
        for member in members:
            if member.isdir():
                _validate_member_name(member.name)
                (dest / member.name).mkdir(parents=True, exist_ok=True)
                continue
            if not member.isreg():
                raise SourceUnpackError(
                    f"Refusing non-regular archive member: {member.name[:80]}"
                )
            _validate_member_name(member.name)
            total += member.size
            if total > MAX_TOTAL_UNCOMPRESSED:
                raise SourceUnpackError("Archive uncompressed size exceeds 100 MB limit")
            target = dest / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            extracted = tar.extractfile(member)
            if extracted is None:  # pragma: no cover - isreg() guarantees a file object
                raise SourceUnpackError(f"Cannot read archive member: {member.name[:80]}")
            with extracted, target.open("wb") as out:
                out.write(extracted.read(member.size))
    logger.info("Unpacked tar archive (%d members) into %s", len(members), dest)


def unpack_source(data: bytes, dest: Path) -> Path:
    """Unpack arXiv e-print `data` into `dest`; returns `dest`.

    Format is detected by magic bytes:
    - gzip (1f 8b): tar.gz archive, or a single gzipped .tex file
    - plain tar (ustar magic)
    - plain TeX (starts with \\documentclass or %)

    Raises SourceUnpackError for unknown formats and unsafe archives.
    """
    dest.mkdir(parents=True, exist_ok=True)

    if _is_gzip(data):
        try:
            _extract_tar(data, "r:gz", dest)
            return dest
        except tarfile.TarError:
            # Single gzipped file (usually one .tex).
            try:
                content = gzip.decompress(data)
            except (OSError, EOFError) as exc:
                raise SourceUnpackError("Corrupted gzip stream") from exc
            target = dest / "main.tex"
            target.write_bytes(content)
            logger.info("Unpacked single gzipped TeX file into %s", dest)
            return dest

    if _is_tar(data):
        _extract_tar(data, "r:", dest)
        return dest

    if _looks_like_tex(data):
        target = dest / "main.tex"
        target.write_bytes(data)
        logger.info("Stored plain TeX source into %s", dest)
        return dest

    raise SourceUnpackError("Unknown source format: not gzip, tar or TeX")


def _has_documentclass(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return "\\documentclass" in text


_PREFERRED_NAMES = ("main.tex", "paper.tex", "ms.tex", "article.tex", "document.tex")


def find_main_tex(root: Path) -> Path | None:
    """Locate the main .tex file of an unpacked source tree.

    Prefers files containing \\documentclass, shallowest first; among ties,
    conventional names (main.tex, paper.tex, <dirname>.tex, ...). Returns None
    when no file contains \\documentclass.
    """
    if not root.is_dir():
        return None
    candidates = sorted(p for p in root.rglob("*.tex") if _has_documentclass(p))
    if not candidates:
        return None
    depth = min(len(p.relative_to(root).parts) for p in candidates)
    shallowest = [p for p in candidates if len(p.relative_to(root).parts) == depth]
    if len(shallowest) == 1:
        return shallowest[0]
    for name in (*_PREFERRED_NAMES, f"{root.name}.tex"):
        for path in shallowest:
            if path.name == name:
                return path
    return sorted(shallowest)[0]
