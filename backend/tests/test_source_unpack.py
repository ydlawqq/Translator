"""Source unpacking: format detection, safe extraction, main-tex detection."""
from __future__ import annotations

import gzip
import io
import tarfile

import pytest

from app.processing.source_unpack import (
    SourceUnpackError,
    find_main_tex,
    unpack_source,
)

TINY_TEX = b"""\\documentclass{article}
\\begin{document}
Hello
\\end{document}
"""

OTHER_TEX = b"\\documentclass{book}\n% no documentclass-free helper\n"


def _make_tar_gz(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _make_tar(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_unpack_tar_gz(tmp_path) -> None:
    data = _make_tar_gz({"paper/main.tex": TINY_TEX, "paper/figs/f.png": b"png"})
    dest = unpack_source(data, tmp_path / "src")
    assert (dest / "paper" / "main.tex").read_bytes() == TINY_TEX
    assert (dest / "paper" / "figs" / "f.png").exists()


def test_unpack_plain_tar(tmp_path) -> None:
    data = _make_tar({"a/b.tex": TINY_TEX})
    dest = unpack_source(data, tmp_path / "src")
    assert (dest / "a" / "b.tex").read_bytes() == TINY_TEX


def test_unpack_single_gzipped_tex(tmp_path) -> None:
    data = gzip.compress(TINY_TEX)
    dest = unpack_source(data, tmp_path / "src")
    files = list(dest.glob("*.tex"))
    assert len(files) == 1
    assert files[0].read_bytes() == TINY_TEX


def test_unpack_plain_tex(tmp_path) -> None:
    dest = unpack_source(TINY_TEX, tmp_path / "src")
    assert (dest / "main.tex").read_bytes() == TINY_TEX


def test_unpack_comment_starting_tex(tmp_path) -> None:
    data = b"% -*- latex -*-\n" + TINY_TEX
    dest = unpack_source(data, tmp_path / "src")
    assert (dest / "main.tex").read_bytes() == data


def test_unpack_unknown_format_rejected(tmp_path) -> None:
    with pytest.raises(SourceUnpackError):
        unpack_source(b"PK\x03\x04 zipfile-ish", tmp_path / "src")
    with pytest.raises(SourceUnpackError):
        unpack_source(b"<html>not latex</html>", tmp_path / "src")


def test_path_traversal_member_rejected(tmp_path) -> None:
    data = _make_tar({"../../evil.txt": b"boom"})
    with pytest.raises(SourceUnpackError, match="traversal"):
        unpack_source(data, tmp_path / "src")
    assert not (tmp_path / "evil.txt").exists()


def test_absolute_and_special_members_rejected(tmp_path) -> None:
    absolute = _make_tar({"/etc/passwd": b"x"})
    with pytest.raises(SourceUnpackError):
        unpack_source(absolute, tmp_path / "a")

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        info = tarfile.TarInfo("link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    with pytest.raises(SourceUnpackError, match="non-regular"):
        unpack_source(buf.getvalue(), tmp_path / "b")


def test_uncompressed_size_cap(tmp_path) -> None:
    big = b"x" * (1024 * 1024)  # 1 MB member
    data = _make_tar({f"f{i}.txt": big for i in range(120)})  # > 100 MB total
    with pytest.raises(SourceUnpackError, match="size"):
        unpack_source(data, tmp_path / "src")


def test_find_main_tex_prefers_documentclass_root(tmp_path) -> None:
    root = tmp_path / "src"
    (root / "sections").mkdir(parents=True)
    (root / "sections" / "intro.tex").write_bytes(b"% just a section\n")
    (root / "main.tex").write_bytes(TINY_TEX)
    (root / "macros.tex").write_bytes(OTHER_TEX)
    assert find_main_tex(root) == root / "main.tex"


def test_find_main_tex_prefers_main_name_among_ties(tmp_path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "paper.tex").write_bytes(TINY_TEX)
    (root / "article.tex").write_bytes(TINY_TEX)
    (root / "main.tex").write_bytes(TINY_TEX)
    assert find_main_tex(root) == root / "main.tex"


def test_find_main_tex_recursive_single_candidate(tmp_path) -> None:
    root = tmp_path / "src"
    (root / "deep" / "nested").mkdir(parents=True)
    (root / "deep" / "nested" / "only.tex").write_bytes(TINY_TEX)
    (root / "readme.txt").write_bytes(b"readme")
    assert find_main_tex(root) == root / "deep" / "nested" / "only.tex"


def test_find_main_tex_none_without_documentclass(tmp_path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    (root / "a.tex").write_bytes(b"% comment only\nplain text")
    assert find_main_tex(root) is None
    assert find_main_tex(tmp_path / "missing") is None
