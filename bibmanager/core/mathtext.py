"""LaTeX mathematics in Markdown notes: finding the formulas (pure Python, no Qt).

Notes and Ask AI answers are Markdown with LaTeX mathematics. Qt's Markdown renderer knows nothing of
mathematics: it reads ``\\,`` or ``\\{`` as escaped punctuation, ``a_i b_j`` as emphasis, and shows
fenced ``latex`` blocks as code. :func:`substitute` finds the formulas *before* the Markdown is parsed and
replaces each by a placeholder of the caller's choice (the GUI uses an image reference and typesets the
formula, see ``gui/mathview.py``).

Recognised, outside code spans and code blocks:

* inline ``$...$`` (Pandoc's rule: no space after the opening or before the closing dollar, no digit
  right after the closing one, so "$5 and $10" stays text) and ``\\(...\\)``;
* displayed ``$$...$$``, ``\\[...\\]`` and the environments ``equation``, ``align``, ``gather``,
  ``multline``, ``eqnarray`` (starred or not);
* fenced code blocks tagged ``math``, ``latex``, ``tex`` or ``katex`` that contain only mathematics
  (a block with ``\\documentclass``, ``\\section``, ``\\cite``, ``$``... is real LaTeX source and stays code).

``\\$`` is a literal dollar. A formula never runs across a blank line (Markdown paragraph), so an
unmatched delimiter is left as written.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

__all__ = ["Formula", "clean_tex", "fence_equations", "substitute"]

MATH_FENCES = frozenset({"math", "latex", "tex", "katex"})
DISPLAY_ENVIRONMENTS = ("equation", "align", "gather", "multline", "eqnarray", "flalign", "alignat", "displaymath")


@dataclass(frozen=True)
class Formula:
    """One formula found in the text."""

    tex: str  # LaTeX without delimiters, cleaned for the typesetter (:func:`clean_tex`)
    display: bool  # displayed (own line, centred) or inline
    source: str  # as written, with its delimiters: shown when it cannot be typeset, and copied


Placeholder = Callable[[int, Formula], str]

# A fence line: optional block-quote markers and indentation, then ``` or ~~~ and an info string.
_FENCE = re.compile(r"^(?P<prefix>(?:[ \t]*>)*[ \t]*)(?P<fence>`{3,}|~{3,})[ \t]*(?P<info>[^\s`{]*)[^`\n]*$")
_QUOTES = re.compile(r"^(?:[ \t]*>)*")
# What a line contributes to the prefix of a paragraph continuing it (block quotes, list item indentation).
_LINE_PREFIX = re.compile(r"^(?P<quotes>(?:[ \t]*>)*[ \t]*)(?P<marker>(?:[-*+]|\d{1,9}[.)])[ \t]+)?")
_BEGIN_ENV = re.compile(r"\\begin\{(" + "|".join(DISPLAY_ENVIRONMENTS) + r")(\*?)\}")
_BLANK_LINE = re.compile(r"\n[ \t>]*\n")
# A line continuing the equation of the line above (starts with an operator, a relation or an alignment).
_CONTINUATION = re.compile(
    r"[-+=<>&*/]|\\(?:quad|qquad|cdot|times|le|ge|leq|geq|approx|equiv|Rightarrow|implies)(?![A-Za-z])"
)
# LaTeX source rather than mathematics (a fenced ``latex`` block of a paper excerpt, a preamble, a table...).
_NOT_MATH = re.compile(
    r"\\(?:documentclass|usepackage|section|subsection|chapter|paragraph|begin\{(?:document|figure|table|"
    r"itemize|enumerate|description|tabular|tikzpicture|abstract|thebibliography)\}|cite[tp]?|citep|citet|"
    r"includegraphics|item|newcommand|renewcommand|def|input|include|bibliography|bibliographystyle|caption|"
    r"maketitle|author|title|footnote)(?![A-Za-z])"
)


def substitute(text: str, placeholder: Placeholder) -> tuple[str, list[Formula]]:
    """Replace every formula of the Markdown ``text`` by ``placeholder(index, formula)``.

    Returns the new text and the formulas in order (``index`` counts from 0). A displayed formula is put in
    a paragraph of its own (blank lines around it), keeping the block-quote markers and list indentation of
    the line where it starts, so it stays inside its quote or list item.
    """
    formulas: list[Formula] = []
    out: list[str] = []
    chunk: list[str] = []
    lines = text.split("\n")

    def flush() -> None:
        if chunk:
            out.append(_scan("\n".join(chunk), formulas, placeholder))
            chunk.clear()

    i = 0
    while i < len(lines):
        m = _FENCE.match(lines[i])
        if not m:
            chunk.append(lines[i])
            i += 1
            continue
        fence = m["fence"]
        closing = re.compile(rf"^(?:[ \t]*>)*[ \t]*{re.escape(fence[0])}{{{len(fence)},}}[ \t]*$")
        j = i + 1
        while j < len(lines) and not closing.match(lines[j]):
            j += 1
        flush()
        if j < len(lines) and m["info"].lower() in MATH_FENCES:
            quotes = m["prefix"].count(">")
            body = "\n".join(_strip_quotes(line, quotes) for line in lines[i + 1 : j])
            equations = fence_equations(body)
            if equations:
                prefix = _continuation_prefix(lines[i])
                block = []
                for tex in equations:
                    formula = Formula(clean_tex(tex), True, f"$${tex.strip()}$$")
                    formulas.append(formula)
                    block += [prefix.rstrip(), prefix + placeholder(len(formulas) - 1, formula)]
                block.append(prefix.rstrip())
                out.append("\n".join(block))
                i = j + 1
                continue
        out.append("\n".join(lines[i : j + 1]))
        i = j + 1
    flush()
    return "\n".join(out), formulas


def fence_equations(body: str) -> list[str] | None:
    """The equations of a fenced ``math``/``latex`` block, or None if it is LaTeX source, not mathematics.

    Equations are separated by blank lines; a group of lines that are each a complete relation (an ``=``,
    no line starting with an operator, no ``\\\\`` line breaks, no environment) is one equation per line,
    as language models often write them.
    """
    text = re.sub(r"(?<!\\)%[^\n]*", "", body).strip()
    if not text or _NOT_MATH.search(text):
        return None
    text = _strip_delimiters(text)
    equations: list[str] = []
    for group in re.split(r"\n[ \t]*\n", text):
        group = _strip_delimiters(group.strip())
        if not group:
            continue
        if "$" in group.replace("\\$", ""):
            return None  # text with inline mathematics: LaTeX source
        rows = [row.strip() for row in group.split("\n") if row.strip()]
        separate = (
            len(rows) > 1
            and "\\\\" not in group
            and "\\begin" not in group
            and all("=" in row and not _CONTINUATION.match(row) for row in rows)
        )
        equations += [_strip_delimiters(row) for row in rows] if separate else [group]
    return equations or None


def clean_tex(tex: str) -> str:
    """LaTeX of one formula, made digestible for the typesetter (labels, numbering, sizing removed)."""
    t = _strip_delimiters(tex.strip())
    t = re.sub(r"(?<!\\)%[^\n]*", "", t)
    t = re.sub(r"\\(?:label|tag\*?)\s*\{[^{}]*\}", "", t)
    t = re.sub(r"\\(?:eq)?ref\s*\{[^{}]*\}", "(?)", t)
    t = re.sub(r"\\(?:nonumber|notag|displaystyle|textstyle|limits|nolimits|allowbreak)(?![A-Za-z])", "", t)
    # display environments -> the inline-able forms ziamath knows
    t = re.sub(r"\\(begin|end)\{(?:equation|displaymath|math)\*?\}", "", t)
    t = re.sub(r"\\begin\{alignat\*?\}\{\d+\}", r"\\begin{aligned}", t)
    t = re.sub(r"\\(begin|end)\{(?:align|eqnarray|flalign|alignat|split)\*?\}", r"\\\1{aligned}", t)
    t = re.sub(r"\\(begin|end)\{(?:gather|multline)\*?\}", r"\\\1{gathered}", t)
    # \big( and friends: keep the delimiter, drop the sizing (the typesetter misreads \bigg\{)
    t = re.sub(r"\\(?:big|Big|bigg|Bigg)[lrm]?(?![A-Za-z])", "", t)
    t = re.sub(r"\\bm(?![A-Za-z])", r"\\boldsymbol", t)
    t = re.sub(r"\\mbox(?![A-Za-z])", r"\\text", t)
    t = re.sub(r"\\operatorname\*", r"\\operatorname", t)
    # a thin space after \det and \operatorname{..} before a letter, as LaTeX sets it (the typesetter does not)
    t = re.sub(
        r"(\\det|\\operatorname\s*\{[^{}]*\})(?=\s*(?:[A-Za-z0-9]|\\(?!left|right|[,;:!]|quad|qquad)[A-Za-z]))",
        r"\1\\,",
        t,
    )
    return t.strip()


# --------------------------------------------------------------------------- scanning outside code
def _scan(text: str, formulas: list[Formula], placeholder: Placeholder) -> str:
    """Replace the formulas of ``text`` (no fenced code inside it) and keep everything else as written."""
    out: list[str] = []
    n = len(text)
    i = 0
    start = 0  # text[start:i] not copied yet
    special = re.compile(r"[`\\$]")
    while True:
        m = special.search(text, i)
        if m is None:
            break
        i = m.start()
        c = text[i]
        if c == "`":  # a code span: copied as is (an unmatched run of backticks is literal text)
            run = len(re.match(r"`+", text[i:]).group())  # type: ignore[union-attr]
            end = _code_span_end(text, i + run, run)
            i = end if end is not None else i + run
            continue
        found: tuple[int, int, bool] | None = None  # (start of the formula's text, end, display)
        skip = 1
        if c == "\\":
            nxt = text[i + 1 : i + 2]
            if nxt in ("(", "["):
                close = "\\)" if nxt == "(" else "\\]"
                end = _find_closing(text, i + 2, close)
                if end is not None and text[i + 2 : end].strip():
                    found = (i, end + 2, nxt == "[")
            elif text.startswith("\\begin{", i):
                env = _BEGIN_ENV.match(text, i)
                if env:
                    end_tag = f"\\end{{{env[1]}{env[2]}}}"
                    end = text.find(end_tag, env.end())
                    if end != -1 and not _BLANK_LINE.search(text, env.end(), end):
                        found = (i, end + len(end_tag), True)
            skip = 2  # an escaped character (\$, \\, \*) is never a delimiter
        else:  # "$"
            if text.startswith("$$", i):
                end = _find_closing(text, i + 2, "$$")
                if end is not None and text[i + 2 : end].strip():
                    found = (i, end + 2, True)
                skip = 2
            elif i + 1 < n and not text[i + 1].isspace():
                end = _inline_dollar_end(text, i + 1)
                if end is not None:
                    found = (i, end + 1, False)
        if found is None:
            i += skip
            continue
        begin, finish, display = found
        source = text[begin:finish]
        formula = Formula(clean_tex(source), display, source)
        formulas.append(formula)
        token = placeholder(len(formulas) - 1, formula)
        out.append(text[start:begin])
        if display:
            prefix = _continuation_prefix(text[text.rfind("\n", 0, begin) + 1 :])
            blank = prefix.rstrip()
            out.append(f"\n{blank}\n{prefix}{token}\n{blank}\n{prefix}")
            # what followed the formula on its line starts a new paragraph; drop the spaces in between
            while finish < n and text[finish] in " \t":
                finish += 1
        else:
            out.append(token)
        i = start = finish
    out.append(text[start:])
    return "".join(out)


def _find_closing(text: str, i: int, close: str) -> int | None:
    """Index of ``close`` from ``i`` (not escaped), or None if a blank line or the end comes first."""
    n = len(text)
    while i < n:
        if text.startswith(close, i):
            return i
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "\n" and _BLANK_LINE.match(text, i):
            return None
        i += 1
    return None


def _inline_dollar_end(text: str, i: int) -> int | None:
    """Index of the ``$`` closing an inline formula opened just before ``i``, or None."""
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "\n" and _BLANK_LINE.match(text, i):
            return None
        if c == "$":
            if not text[i - 1].isspace() and not (i + 1 < n and text[i + 1].isdigit()):
                return i
            if i + 1 < n and not text[i + 1].isspace():
                return None  # "$5 and $x$": this dollar opens the formula, the first one was text
        i += 1
    return None


def _code_span_end(text: str, i: int, run: int) -> int | None:
    """End of a code span opened by ``run`` backticks before ``i``: just after the closing run."""
    for m in re.finditer(r"`+", text[i:]):
        if _BLANK_LINE.search(text, i, i + m.start()):
            return None
        if len(m.group()) == run:
            return i + m.end()
    return None


def _strip_delimiters(t: str) -> str:
    for left, right in (("$$", "$$"), ("\\[", "\\]"), ("\\(", "\\)"), ("$", "$")):
        if len(t) > len(left) + len(right) and t.startswith(left) and t.endswith(right):
            return t[len(left) : -len(right)].strip()
    return t


def _strip_quotes(line: str, quotes: int) -> str:
    for _ in range(quotes):
        line = re.sub(r"^[ \t]*>", "", line, count=1)
    return line.strip()


def _continuation_prefix(line: str) -> str:
    """What a paragraph continuing ``line`` starts with: its quote markers, then list-item indentation."""
    m = _LINE_PREFIX.match(line)
    assert m is not None
    quotes = m["quotes"]
    return quotes + (" " * len(m["marker"]) if m["marker"] else "")
