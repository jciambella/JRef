"""Markdown with typeset LaTeX formulas, for the notes preview and the Ask AI transcript.

:class:`MarkdownView` is a ``QTextBrowser`` whose :meth:`MarkdownView.show_markdown` finds the formulas
(``core/mathtext.py``), typesets each one with ziamath (pure Python: LaTeX -> MathML -> SVG in the STIX Two
Math font, no TeX installation and no web engine), and shows it as a picture in the text:

* inline formulas sit on the text baseline: a picture's depth below its baseline is matched by giving the
  picture's character a font with that descent, since ``AlignBaseline`` puts an inline object's bottom at the
  font's descent below the baseline (measured, Qt 6.9; ``tests/test_mathview.py`` checks it);
* displayed formulas get a centred paragraph of their own;
* pictures follow the text colour and size of the view and are re-made when the theme changes; they are
  cached (same formula, size, colour and pixel ratio -> same picture);
* copying a selection gives the LaTeX of the formulas in it, and the tooltip of a formula shows its source;
* a formula the typesetter cannot read is shown as written, as code.

Without ziamath (a source install without the ``gui`` extra) the text is shown as plain Markdown.
"""

from __future__ import annotations

import logging
import math
import re
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QByteArray, QEvent, QMimeData, QRectF, Qt, QUrl
from PySide6.QtGui import (
    QFont,
    QFontInfo,
    QFontMetrics,
    QImage,
    QPainter,
    QPalette,
    QTextBlockFormat,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextImageFormat,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QTextBrowser, QWidget

from ..core.mathtext import Formula, substitute

log = logging.getLogger(__name__)

SCHEME = "jrefmath"
DISPLAY_SCALE = 1.1  # displayed formulas a little larger than the text, as most readers find them clearer
OBJECT_REPLACEMENT = "￼"


@dataclass(frozen=True)
class Picture:
    """A typeset formula: ``image`` (with its device pixel ratio) of ``width`` x ``height`` logical pixels,
    ``descent`` of them below the baseline."""

    image: QImage
    width: int
    height: int
    descent: int

    def with_descent(self, descent: int) -> Picture:
        """The same picture with transparent space added below, so that it reaches ``descent`` px down."""
        extra = descent - self.descent
        if extra <= 0:
            return self
        dpr = self.image.devicePixelRatio()
        size = (self.image.width(), math.ceil((self.height + extra) * dpr))
        image = QImage(*size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.drawImage(0, 0, self.image)
        painter.end()
        image.setDevicePixelRatio(dpr)
        return Picture(image, self.width, self.height + extra, descent)


class Typesetter:
    """LaTeX -> :class:`Picture` with ziamath, cached. ziamath is imported on first use (about 0.2 s)."""

    CACHE_SIZE = 600

    def __init__(self) -> None:
        self._zm: Any = None
        self._available: bool | None = None
        self._cache: OrderedDict[tuple[Any, ...], Picture | None] = OrderedDict()

    @property
    def available(self) -> bool:
        if self._available is None:
            try:
                import ziafont
                import ziamath

                # glyphs as plain paths: QtSvg does not draw SVG 2 <symbol>/<use> with sizes
                ziamath.config.svg2 = False
                ziafont.config.svg2 = False
                self._zm = ziamath
                self._available = True
            except Exception:  # noqa: BLE001 - not installed or broken: notes stay plain Markdown
                log.info("ziamath is not available: formulas in notes are shown as written")
                self._available = False
        return self._available

    def picture(self, tex: str, *, display: bool, size: float, color: str, dpr: float) -> Picture | None:
        """The typeset formula, or None if it cannot be typeset (unbalanced braces, unknown environment...)."""
        key = (tex, display, round(size, 2), color, round(dpr, 3))
        if key in self._cache:
            self._cache.move_to_end(key)
            return self._cache[key]
        picture = self._render(tex, display, size, color, dpr) if self.available and tex.strip() else None
        self._cache[key] = picture
        if len(self._cache) > self.CACHE_SIZE:
            self._cache.popitem(last=False)
        return picture

    def _render(self, tex: str, display: bool, size: float, color: str, dpr: float) -> Picture | None:
        try:
            svg = self._zm.Latex(tex, size=size, color=color, inline=not display, margin=0).svg()
        except Exception as exc:  # noqa: BLE001 - the typesetter raises many kinds of errors on bad input
            log.debug("cannot typeset %r: %s", tex, exc)
            return None
        box = re.search(r'viewBox="([-\d.e]+) ([-\d.e]+) ([-\d.e]+) ([-\d.e]+)"', svg)
        if box is None:
            return None
        _x, y, w, h = (float(v) for v in box.groups())
        if w <= 0 or h <= 0:
            return None
        renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
        if not renderer.isValid():
            return None
        # SVG units are pixels; the baseline is y = 0, so the formula reaches -y above it and h + y below
        ascent, descent = math.ceil(-y - 1e-6), max(0, math.ceil(h + y - 1e-6))
        width, height = math.ceil(w), ascent + descent
        image = QImage(math.ceil(width * dpr), math.ceil(height * dpr), QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(0)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(dpr, dpr)
        renderer.render(painter, QRectF(0, ascent + y, w, h))
        painter.end()
        image.setDevicePixelRatio(dpr)
        return Picture(image, width, height, descent)


_typesetter = Typesetter()


def typesetter() -> Typesetter:
    return _typesetter


_descent_fonts: dict[tuple[str, int], tuple[QFont, int]] = {}


def descent_font(base: QFont, descent: int) -> tuple[QFont, int]:
    """A font of ``base``'s family whose descent is at least ``descent`` px, and that descent.

    An inline picture aligned with ``AlignBaseline`` reaches the font descent of its character below the
    baseline; this is the font to give that character.
    """
    key = (base.family(), descent)
    if key not in _descent_fonts:
        font = QFont(base)
        found = None
        for px in range(1, 4 * descent + 40):
            font.setPixelSize(px)
            if QFontMetrics(font).descent() >= descent:
                found = (QFont(font), QFontMetrics(font).descent())
                break
        _descent_fonts[key] = found or (QFont(font), QFontMetrics(font).descent())
    return _descent_fonts[key]


def code_span(text: str) -> str:
    """``text`` as a Markdown code span (a fence longer than any run of backticks inside it)."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * (longest + 1)
    return f"{fence} {' '.join(text.split())} {fence}"


class MarkdownView(QTextBrowser):
    """A ``QTextBrowser`` that shows Markdown with typeset formulas (see the module docstring)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._markdown: str | None = None
        self._pictures: dict[str, Picture] = {}
        self._fonts: dict[str, QFont] = {}
        self._formulas: list[Formula] = []
        self._rendering = False

    @property
    def formulas(self) -> list[Formula]:
        """The formulas of the text shown (typeset or not), in order."""
        return list(self._formulas)

    def show_markdown(self, text: str) -> None:
        self._markdown = text
        self._render()

    def setHtml(self, text: str) -> None:  # noqa: N802 - Qt API
        self._markdown = None
        self._formulas = []
        super().setHtml(text)

    def setMarkdown(self, markdown: str) -> None:  # noqa: N802 - Qt API: the same as show_markdown
        self.show_markdown(markdown)

    # ------------------------------------------------------------------ rendering
    def _render(self) -> None:
        text = self._markdown or ""
        engine = typesetter()
        self._pictures, self._fonts = {}, {}
        if not engine.available or not any(c in text for c in "$\\`~"):
            self._formulas = []
            self._set_markdown(text)
            return
        font = self.document().defaultFont()
        size = float(QFontInfo(font).pixelSize())
        color = self.palette().color(QPalette.ColorRole.Text).name()
        dpr = self.devicePixelRatioF()

        def placeholder(index: int, formula: Formula) -> str:
            picture = engine.picture(
                formula.tex, display=formula.display, size=size * (DISPLAY_SCALE if formula.display else 1.0),
                color=color, dpr=dpr,
            )  # fmt: skip
            if picture is None:
                return code_span(formula.source)
            char_font, descent = descent_font(font, picture.descent)
            name = f"{SCHEME}:{index}"
            self._pictures[name] = picture.with_descent(descent)
            self._fonts[name] = char_font
            return f"![formula]({name})"

        markdown, self._formulas = substitute(text, placeholder)
        self._set_markdown(markdown)
        if self._pictures:
            self._place_pictures()

    def _set_markdown(self, markdown: str) -> None:
        self._rendering = True
        try:
            super().setMarkdown(markdown)
        finally:
            self._rendering = False

    def _place_pictures(self) -> None:
        """Size, baseline, tooltip of every picture; displayed formulas centred in their paragraph."""
        doc = self.document()
        for name, picture in self._pictures.items():
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(name), picture.image)
        targets: list[tuple[int, int, str]] = []
        block = doc.begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                fmt = fragment.charFormat()
                if fmt.isImageFormat() and fmt.toImageFormat().name() in self._pictures:
                    targets.append((fragment.position(), fragment.length(), fmt.toImageFormat().name()))
                it += 1
            block = block.next()
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        for position, length, name in targets:
            picture = self._pictures[name]
            formula = self._formulas[int(name.split(":", 1)[1])]
            fmt = QTextImageFormat()
            fmt.setName(name)
            fmt.setWidth(picture.width)
            fmt.setHeight(picture.height)
            fmt.setFont(self._fonts[name])
            fmt.setVerticalAlignment(QTextCharFormat.VerticalAlignment.AlignBaseline)
            fmt.setToolTip(formula.source)
            cursor.setPosition(position)
            cursor.setPosition(position + length, QTextCursor.MoveMode.KeepAnchor)
            cursor.setCharFormat(fmt)
            if formula.display:
                block_format = QTextBlockFormat()
                block_format.setAlignment(Qt.AlignmentFlag.AlignHCenter)
                cursor.mergeBlockFormat(block_format)
        cursor.endEditBlock()

    def loadResource(self, kind: int, url: QUrl | str) -> Any:  # noqa: N802 - Qt API
        name = url.toString() if isinstance(url, QUrl) else str(url)
        if name.startswith(f"{SCHEME}:"):
            picture = self._pictures.get(name)
            return picture.image if picture is not None else QImage()
        return super().loadResource(kind, url)

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        super().changeEvent(event)
        if (
            event.type() in (QEvent.Type.PaletteChange, QEvent.Type.StyleChange, QEvent.Type.FontChange)
            and self._markdown is not None
            and not self._rendering
        ):
            bar = self.verticalScrollBar()
            value = bar.value()
            self._render()
            bar.setValue(value)

    # ------------------------------------------------------------------ copying
    def createMimeDataFromSelection(self) -> QMimeData:  # noqa: N802 - Qt API
        """Plain text of the selection with each typeset formula replaced by its LaTeX source."""
        data = super().createMimeDataFromSelection()
        cursor = self.textCursor()
        if not self._formulas or not cursor.hasSelection():
            return data
        start, end = cursor.selectionStart(), cursor.selectionEnd()
        sources: list[str] = []
        block = self.document().findBlock(start)
        while block.isValid() and block.position() < end:
            it = block.begin()
            while not it.atEnd():
                fragment = it.fragment()
                if start <= fragment.position() < end and fragment.charFormat().isImageFormat():
                    name = fragment.charFormat().toImageFormat().name()
                    if name.startswith(f"{SCHEME}:"):
                        sources.append(self._formulas[int(name.split(":", 1)[1])].source)
                it += 1
            block = block.next()
        text = cursor.selection().toPlainText()
        if sources and text.count(OBJECT_REPLACEMENT) == len(sources):
            for source in sources:
                text = text.replace(OBJECT_REPLACEMENT, source, 1)
            result = QMimeData()
            result.setText(text)
            return result
        return data
