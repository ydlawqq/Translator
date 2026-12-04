"""Preamble injection so translated LaTeX compiles with non-ASCII scripts.

Source papers are English LaTeX: their preambles carry no babel/fontenc setup
for the target script, so pdflatex dies on the first translated character
("Unicode character ... not set up for use with LaTeX") and the task falls
back to plain-text PDF mode, losing figures and math. This module patches
the translated main file with the matching fontenc/babel before compiling.
"""
from __future__ import annotations

import re
from pathlib import Path

_CYRILLIC_BABEL = {
    "ru": "russian", "uk": "ukrainian", "bg": "bulgarian",
    "sr": "serbian", "be": "belarusian", "mk": "macedonian",
}
_LATIN_BABEL = {
    "de": "ngerman", "fr": "french", "es": "spanish", "it": "italian",
    "pt": "portuguese", "nl": "dutch", "pl": "polish", "sv": "swedish",
    "no": "norsk", "da": "danish", "fi": "finnish", "cs": "czech",
}

_BABEL_RE = re.compile(r"^.*\\usepackage(?:\[([^\]]*)\])?\{babel\}", re.MULTILINE)
_FONTENC_RE = re.compile(r"^.*\\usepackage\[([^\]]*)\]\{fontenc\}", re.MULTILINE)
_DOCCLASS_RE = re.compile(r"^[ \t]*\\documentclass.*$", re.MULTILINE)


def ensure_babel_support(
    main_tex: Path, language_code: str, *, with_babel: bool = True
) -> bool:
    """Patch `main_tex` in place for non-English output; returns True if changed.

    Babel options are order-sensitive: the last option is the document's
    primary language, so the target language is appended last. Babel we
    inject ourselves carries `safe=ref`: its default redefinitions of the
    citation and reference macros break packages that read citation labels
    as numbers (citesort and the like). `with_babel=False` sets up only the
    font encoding, for documents that will not compile with babel at all.
    """
    babel = _CYRILLIC_BABEL.get(language_code) or _LATIN_BABEL.get(language_code)
    if language_code == "en" or babel is None:
        return False
    fontenc = "T2A" if language_code in _CYRILLIC_BABEL else "T1"
    src = main_tex.read_text(encoding="utf-8", errors="replace")
    original = src

    if with_babel:
        m = _BABEL_RE.search(src)
        if m is None:
            _inject(src, main_tex, [f"\\usepackage[{babel},safe=ref]{{babel}}"])
            src = main_tex.read_text(encoding="utf-8")
        else:
            options = [o.strip() for o in (m.group(1) or "").split(",") if o.strip()]
            if babel not in options:
                options.append(babel)
                _replace_option_line(src, main_tex, _BABEL_RE, options)

    src = main_tex.read_text(encoding="utf-8")
    m = _FONTENC_RE.search(src)
    if m is None:
        _inject(src, main_tex, [f"\\usepackage[{fontenc}]{{fontenc}}"])
    else:
        options = [o.strip() for o in (m.group(1) or "").split(",") if o.strip()]
        if fontenc not in options:
            options.append(fontenc)
            _replace_option_line(src, main_tex, _FONTENC_RE, options)

    return main_tex.read_text(encoding="utf-8") != original


def _inject(src: str, main_tex: Path, lines: list[str]) -> None:
    m = _DOCCLASS_RE.search(src)
    if m is None:
        patched = "\n".join(lines) + "\n" + src
    else:
        patched = src[: m.end()] + "\n" + "\n".join(lines) + src[m.end() :]
    main_tex.write_text(patched, encoding="utf-8")


def _replace_option_line(
    src: str, main_tex: Path, pattern: re.Pattern[str], options: list[str]
) -> None:
    m = pattern.search(src)
    line = m.group(0)
    package = "babel" if pattern is _BABEL_RE else "fontenc"
    patched = src.replace(
        line, f"\\usepackage[{','.join(options)}]{{{package}}}", 1
    )
    main_tex.write_text(patched, encoding="utf-8")
