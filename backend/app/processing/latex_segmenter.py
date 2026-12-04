# noqa: SIZE_OK — single-pass state-machine tokenizer; scanner, primitives and
# the placeholder mask share the same scanning logic and exact-tiling invariant.
"""LaTeX segmentation: split a .tex source into translatable and protected
segments so translations can be rebuilt into a compilable document.

Core properties (tested):
- `segment_latex` + `rebuild_latex` roundtrip exactly on identity.
- Protected: comments, math ($..$, $$..$$, \\(..\\), \\[..\\], math environments),
  the bibliography (thebibliography), verbatim/listings/minted environments, \\verb, non-text commands with their
  arguments (\\ref, \\cite, \\label, \\url, \\usepackage, ...), URLs/DOIs.
- Translatable: prose, sectioning/formatting command arguments (the command
  stays inline in the segment; the LLM prompt demands preserving commands).

`mask_translatable` replaces inline protected fragments ($math$, \\cite{...},
URLs) with unique placeholder tokens like \u27e6M17\u27e7 before an LLM call;
`restore_placeholders` puts the originals back.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

PLACEHOLDER_OPEN = "\u27e6"  # ⟦
PLACEHOLDER_CLOSE = "\u27e7"  # ⟧
PLACEHOLDER_RE = re.compile("\u27e6([A-Z]\\d+)\u27e7")

_MATH_ENVS = frozenset(
    {
        "equation", "equation*", "align", "align*", "alignat", "alignat*",
        "gather", "gather*", "eqnarray", "eqnarray*", "multline", "multline*",
        "math", "displaymath", "split", "aligned", "alignedat", "gathered",
        "cases", "array", "subarray", "matrix", "pmatrix", "bmatrix",
        "Bmatrix", "vmatrix", "Vmatrix", "smallmatrix", "cases*",
    }
)
_VERBATIM_ENVS = frozenset(
    {"verbatim", "verbatim*", "lstlisting", "minted", "alltt", "filecontents", "filecontents*"}
)
# Passed through verbatim like math: references keep their original language,
# and class-specific bibliography macros (revtex \bibfield) break when translated.
_UNTRANSLATED_ENVS = frozenset({"thebibliography"})

# name -> number of mandatory brace-group arguments that stay untranslated.
# Formatting/text commands (\textbf, \section, \caption, \footnote, ...) are
# deliberately absent: their arguments are translatable prose.
_NON_TEXT_ARGS: dict[str, int] = {
    "ref": 1, "eqref": 1, "autoref": 1, "pageref": 1, "label": 1,
    "cite": 1, "citep": 1, "citet": 1, "citealp": 1, "citealt": 1,
    "citeauthor": 1, "citeyear": 1, "citeyearpar": 1, "nocite": 1,
    "url": 1, "href": 2, "input": 1, "include": 1, "includegraphics": 1,
    "graphicspath": 1, "bibliography": 1, "bibliographystyle": 1, "bibitem": 1,
    "usepackage": 1, "RequirePackage": 1, "documentclass": 1,
    "newcommand": 2, "renewcommand": 2, "providecommand": 2,
    "newenvironment": 2, "renewenvironment": 2, "newtheorem": 2,
    "DeclareMathOperator": 2, "setlength": 2, "addtolength": 2,
    "settowidth": 2, "hspace": 1, "vspace": 1, "rule": 2,
    "title": 1, "author": 1, "date": 1, "thanks": 0,
    "setcounter": 2, "addtocounter": 2, "numberwithin": 2,
    "pagestyle": 1, "thispagestyle": 1, "nocite": 1,
    "maketitle": 0, "newpage": 0, "clearpage": 0, "appendix": 0,
    "tableofcontents": 0, "listoffigures": 0, "listoftables": 0,
}

_URL_RE = re.compile(r"(?<![\w.])(?:https?://|www\.)[^\s<>\"')\]]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"(?<![\w.])[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_DOI_RE = re.compile(r"(?<![\w.])(10\.\d{4,9}/[^\s\"']+)")
_ARXIV_RE = re.compile(r"(?<![\w.])(\d{4}\.\d{4,5}(?:v\d+)?)(?![\d.])")
_TRAILING_PUNCT = ".,;:!?)"


@dataclass
class Segment:
    """One contiguous slice of the source document."""

    text: str
    translatable: bool
    kind: str  # "text" | "protected"


def rebuild_latex(segments: list[Segment]) -> str:
    """Concatenate segments back into a document (exact on identity)."""
    return "".join(s.text for s in segments)


def _skip_ws(source: str, i: int, end: int) -> int:
    while i < end and source[i] in " \t\n\r":
        i += 1
    return i


def _read_group(source: str, i: int, end: int) -> int:
    """i points at '{'; return index after the matching '}', or -1."""
    if i >= end or source[i] != "{":
        return -1
    depth = 1
    i += 1
    while i < end:
        c = source[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _read_optional(source: str, i: int, end: int) -> int:
    """i points at '['; return index after the matching ']', or -1."""
    if i >= end or source[i] != "[":
        return -1
    depth = 1
    i += 1
    while i < end:
        c = source[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def _read_control_token(source: str, i: int, end: int) -> int:
    """Read \\word or \\singlechar starting at i; return index after it."""
    i += 1
    if i < end and source[i].isalpha():
        while i < end and source[i].isalpha():
            i += 1
        return i
    return min(i + 1, end)


def _read_command_args(source: str, i: int, end: int, count: int) -> int:
    """After a command name, consume up to `count` mandatory groups with
    interleaved/trailing optional [..] args. Returns the new index."""
    for _ in range(count):
        i = _skip_ws(source, i, end)
        while i < end and source[i] == "[":
            nxt = _read_optional(source, i, end)
            if nxt < 0:
                break
            i = nxt
            i = _skip_ws(source, i, end)
        nxt = _read_group(source, i, end)
        if nxt < 0:
            break
        i = nxt
    i = _skip_ws(source, i, end)
    while i < end and source[i] == "[":
        nxt = _read_optional(source, i, end)
        if nxt < 0:
            break
        i = nxt
    return i


def _read_def_let(source: str, i: int, end: int, name: str) -> int:
    """Consume arguments of \\def / \\let (unbraced control sequences)."""
    i = _skip_ws(source, i, end)
    if i < end and source[i] == "\\":
        i = _read_control_token(source, i, end)
    if name == "let":
        i = _skip_ws(source, i, end)
        if i < end and source[i] == "=":
            i += 1
        i = _skip_ws(source, i, end)
        if i < end and source[i] == "\\":
            i = _read_control_token(source, i, end)
        return i
    # def: optional parameter text (#1#2) then one body group.
    while i < end and source[i] == "#":
        i = _read_control_token(source, i, end)
    i = _skip_ws(source, i, end)
    nxt = _read_group(source, i, end)
    return nxt if nxt >= 0 else i


def _find_string(source: str, needle: str, i: int, end: int) -> int:
    """Index of the first unescaped `needle` at/after i, or -1."""
    while True:
        pos = source.find(needle, i, end)
        if pos < 0:
            return -1
        back = pos - 1
        slashes = 0
        while back >= 0 and source[back] == "\\":
            slashes += 1
            back -= 1
        if slashes % 2 == 0:
            return pos
        i = pos + 1


def _find_math_close(source: str, i: int, end: int, closer: str) -> int:
    """Index AFTER the closer ($, $$, \\), \\]) accounting for escapes."""
    pos = _find_string(source, closer, i, end)
    return pos + len(closer) if pos >= 0 else -1


def _find_env_end(source: str, i: int, env: str, nest: bool) -> int:
    """Index AFTER the matching \\end{env}, or -1."""
    end_pat = "\\end{" + env + "}"
    if not nest:
        pos = _find_string(source, end_pat, i, len(source))
        return pos + len(end_pat) if pos >= 0 else -1
    begin_pat = "\\begin{" + env + "}"
    depth = 1
    j = i
    while j <= len(source):
        b = _find_string(source, begin_pat, j, len(source))
        e = _find_string(source, end_pat, j, len(source))
        if e < 0:
            return -1
        if 0 <= b < e:
            depth += 1
            j = b + len(begin_pat)
        else:
            depth -= 1
            if depth == 0:
                return e + len(end_pat)
            j = e + len(end_pat)
    return -1  # pragma: no cover - loop returns earlier


class _Scanner:
    """Single-pass tokenizer producing an exact tiling of the source.

    Block-level constructs are carved out as protected segments (comments,
    display math, math/verbatim environments, environment tags, preamble
    commands). Inline fragments (single-$ math, \\cite, URLs, ...) stay INSIDE
    translatable paragraphs — `mask_translatable` replaces them with
    placeholder tokens before an LLM call. Translatable blocks are flushed at
    blank lines (LaTeX paragraph boundaries).
    """

    def __init__(self, source: str, segments: list[Segment], start: int, end: int) -> None:
        self.source = source
        self.segments = segments
        self.i = start
        self.buf = start
        self.end = end
        self.in_document = False

    def flush(self) -> None:
        if self.i > self.buf:
            text = self.source[self.buf : self.i]
            content = text.strip()
            if not content:
                self._emit(text, translatable=False)
            else:
                # Boundary whitespace is owned by the engine, never by the
                # translation: an LLM answer must not move newlines adjacent
                # to protected structure (e.g. "\begin{document}[RU]" glue).
                lead_len = len(text) - len(text.lstrip())
                trail_len = len(text) - len(text.rstrip())
                if lead_len:
                    self._emit(text[:lead_len], translatable=False)
                self._emit(content, translatable=True)
                if trail_len:
                    self._emit(text[len(text) - trail_len :], translatable=False)
        self.buf = self.i

    def _emit(self, text: str, translatable: bool) -> None:
        self.segments.append(
            Segment(
                text,
                translatable=translatable,
                kind="text" if translatable else "protected",
            )
        )

    def emit_protected(self, upto: int) -> None:
        self.flush()
        self.i = upto
        self.segments.append(
            Segment(self.source[self.buf : upto], translatable=False, kind="protected")
        )
        self.buf = upto

    def run(self) -> int:
        s, end = self.source, self.end
        while self.i < end:
            c = s[self.i]
            if c == "%":
                nl = s.find("\n", self.i, end)
                self.emit_protected(end if nl < 0 else nl + 1)
            elif s.startswith("$$", self.i):
                upto = _find_math_close(s, self.i + 2, end, "$$")
                self.emit_protected(end if upto < 0 else upto)
            elif s.startswith("\\[", self.i):
                upto = _find_math_close(s, self.i + 2, end, "\\]")
                self.emit_protected(end if upto < 0 else upto)
            elif c == "\n":
                self.i += 1
                j = self.i
                while j < end and s[j] in " \t":
                    j += 1
                if j < end and s[j] == "\n":
                    self.flush()  # blank line: paragraph boundary
            elif c == "\\":
                nxt = s[self.i + 1] if self.i + 1 < end else ""
                if nxt.isalpha():
                    self._command()
                else:
                    self.i = _read_control_token(s, self.i, end)
            else:
                self.i += 1
        self.flush()
        return self.i

    def _command(self) -> None:
        s, end = self.source, self.end
        name_end = self.i + 1
        while name_end < end and s[name_end].isalpha():
            name_end += 1
        name = s[self.i + 1 : name_end]
        if s.startswith("*", name_end):
            name += "*"
            name_end += 1
        if name == "begin":
            self._begin(name_end)
            return
        if name in ("verb", "verb*"):
            # Consume here so %, $ and \ inside the verb body cannot confuse
            # the surrounding scan; the fragment is protected verbatim.
            delim = s[name_end] if name_end < end else ""
            if delim and delim != "\n":
                close = s.find(delim, name_end + 1, end)
                self.emit_protected(end if close < 0 else close + 1)
            else:  # malformed \verb: keep the command token literal
                self.i = name_end
            return
        if name in _NON_TEXT_ARGS or name in ("def", "let"):
            upto = self._non_text_upto(name, name_end)
            if self.in_document:
                self.i = upto  # placeholder mask protects inline occurrences
            else:
                self.emit_protected(upto)
            return
        self.i = name_end  # formatting/text commands stay translatable

    def _non_text_upto(self, name: str, name_end: int) -> int:
        if name in ("def", "let"):
            return _read_def_let(self.source, name_end, self.end, name)
        return _read_command_args(
            self.source, name_end, self.end, _NON_TEXT_ARGS.get(name, 0)
        )

    def _begin(self, after_name: int) -> None:
        s, end = self.source, self.end
        group_end = _read_group(s, after_name, end)
        if group_end < 0:  # malformed: keep literal
            self.i = after_name
            return
        env = s[after_name + 1 : group_end - 1].strip()
        if not env:
            self.i = group_end
            return
        if env == "document":
            self.in_document = True
        if env in _MATH_ENVS or env in _UNTRANSLATED_ENVS:
            upto = _find_env_end(s, group_end, env, nest=True)
            if upto < 0:
                upto = end
            self.emit_protected(upto)
            return
        if env in _VERBATIM_ENVS:
            upto = _find_env_end(s, group_end, env, nest=False)
            if upto < 0:
                upto = end
            self.emit_protected(upto)
            return
        # Translatable environment: protect the structural \begin{env}{args},
        # scan the inner content recursively, protect the closing tag.
        j = group_end
        while True:
            j2 = _read_optional(s, _skip_ws(s, j, end), end)
            if j2 < 0:
                break
            j = j2
        j2 = _read_group(s, _skip_ws(s, j, end), end)
        if j2 >= 0:
            j = j2
        self.emit_protected(j)
        content_end = _find_env_end(s, j, env, nest=True)
        if content_end < 0:
            self.buf = self.i = j
            self.end = end
            return
        closing = "\\end{" + env + "}"
        inner_end = content_end - len(closing)
        self.buf = self.i = j
        inner = _Scanner(s, self.segments, j, inner_end)
        inner.in_document = self.in_document or env == "document"
        inner.run()
        self.i = self.buf = inner_end
        self.segments.append(
            Segment(s[inner_end:content_end], translatable=False, kind="protected")
        )
        self.buf = content_end
        self.end = end


def segment_latex(source: str) -> list[Segment]:
    """Split `source` into an exact-tiling list of text/protected segments."""
    segments: list[Segment] = []
    _Scanner(source, segments, 0, len(source)).run()
    return segments


def mask_translatable(text: str, start: int = 1) -> tuple[str, dict[str, str]]:
    """Replace inline protected fragments with unique \u27e6X<n>\u27e7 tokens.

    Handles inline math, \\verb, non-text commands and raw URLs/emails/DOIs/
    arXiv ids. `start` offsets the counter so a multi-segment chunk gets
    collision-free ids. Returns (masked_text, {token: original}).
    """
    counter = start
    mapping: dict[str, str] = {}

    def take(kind: str, original: str) -> str:
        nonlocal counter
        token = f"{PLACEHOLDER_OPEN}{kind}{counter}{PLACEHOLDER_CLOSE}"
        counter += 1
        mapping[token] = original
        return token

    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "$":
            closer = "$$" if text.startswith("$$", i) else "$"
            upto = _find_math_close(text, i + len(closer), n, closer)
            j = n if upto < 0 else upto
            out.append(take("M", text[i:j]))
            i = j
        elif c == "\\":
            nxt = text[i + 1] if i + 1 < n else ""
            if nxt in "([":
                closer = "\\)" if nxt == "(" else "\\]"
                upto = _find_math_close(text, i + 2, n, closer)
                j = n if upto < 0 else upto
                out.append(take("M", text[i:j]))
                i = j
                continue
            if not nxt.isalpha():
                out.append(text[i : min(i + 2, n)])
                i = min(i + 2, n)
                continue
            name_end = i + 1
            while name_end < n and text[name_end].isalpha():
                name_end += 1
            name = text[i + 1 : name_end]
            if text.startswith("*", name_end):
                name += "*"
                name_end += 1
            if name in ("verb", "verb*"):
                delim = text[name_end] if name_end < n else ""
                if delim and delim != "\n":
                    close = text.find(delim, name_end + 1, n)
                    j = n if close < 0 else close + 1
                else:
                    j = name_end
                out.append(take("C", text[i:j]))
                i = j
                continue
            if name in _NON_TEXT_ARGS:
                j = _read_command_args(text, name_end, n, _NON_TEXT_ARGS[name])
                out.append(take("C", text[i:j]))
                i = j
                continue
            if name in ("def", "let"):
                j = _read_def_let(text, name_end, n, name)
                out.append(take("C", text[i:j]))
                i = j
                continue
            out.append(text[i:name_end])
            i = name_end
        else:
            out.append(c)
            i += 1

    masked = "".join(out)
    # URLs first: DOIs/arXiv ids inside a URL are part of the URL placeholder.
    for regex, kind in (
        (_URL_RE, "U"), (_EMAIL_RE, "U"), (_DOI_RE, "U"), (_ARXIV_RE, "U"),
    ):
        def _sub(match: re.Match[str]) -> str:
            original = match.group(0)
            trimmed = original.rstrip(_TRAILING_PUNCT)
            tail = original[len(trimmed):]
            return take(kind, trimmed) + tail

        masked = regex.sub(_sub, masked)
    return masked, mapping


def restore_placeholders(text: str, mapping: dict[str, str]) -> str:
    """Replace \u27e6X<n>\u27e7 tokens back with their original fragments."""
    for token, original in mapping.items():
        text = text.replace(token, original)
    return text


def missing_tokens(text: str, tokens: list[str]) -> list[str]:
    """Return the placeholder tokens absent from `text`: the engine's
    completeness check on every translated block.

    Order is deliberately not checked: `restore_placeholders` maps each token
    to its own original, so a translation may reorder placeholders (target
    language syntax), and `mask_translatable` creates URL/DOI/email tokens in
    a second pass, which makes mapping order differ from text order.
    """
    return [token for token in tokens if token not in text]
