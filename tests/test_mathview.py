"""Typeset formulas in the notes preview and the Ask AI transcript (gui/mathview.py, offscreen Qt)."""

from __future__ import annotations

import os
from typing import Any

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets", exc_type=ImportError)

from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPalette, QTextCursor  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from bibmanager.gui import mathview  # noqa: E402
from bibmanager.gui.mathview import MarkdownView, Picture, Typesetter  # noqa: E402

needs_ziamath = pytest.mark.skipif(not Typesetter().available, reason="ziamath is not installed")


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    app = QApplication.instance() or QApplication([])
    assert isinstance(app, QApplication)
    return app


@pytest.fixture
def view(qapp: QApplication) -> MarkdownView:
    v = MarkdownView()
    font = QFont("DejaVu Sans")
    font.setPixelSize(20)
    v.setFont(font)
    v.resize(700, 400)
    return v


def _pictures(view: MarkdownView) -> list[tuple[str, int, int]]:
    """(name, width, height) of the picture fragments of the document, in order."""
    found = []
    block = view.document().begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            fmt = it.fragment().charFormat()
            if fmt.isImageFormat():
                image = fmt.toImageFormat()
                found.append((image.name(), round(image.width()), round(image.height())))
            it += 1
        block = block.next()
    return found


@needs_ziamath
def test_formulas_are_typeset_as_pictures_and_displayed_ones_centred(view: MarkdownView) -> None:
    view.show_markdown("The stress $\\sigma = E\\varepsilon$ and\n\n$$W = \\frac{\\mu}{2}(I_1 - 3)$$\n\nend")
    pictures = _pictures(view)
    assert [name for name, _, _ in pictures] == ["jrefmath:0", "jrefmath:1"]
    assert all(w > 10 and h > 10 for _, w, h in pictures)
    assert pictures[1][2] > pictures[0][2]  # the fraction is taller
    plain = view.toPlainText()
    assert "The stress" in plain and "\\sigma" not in plain and "end" in plain
    display_block = next(b for b in _blocks(view) if "￼" in b.text() and "stress" not in b.text())
    from PySide6.QtCore import Qt

    assert display_block.blockFormat().alignment() & Qt.AlignmentFlag.AlignHCenter
    assert [f.display for f in view.formulas] == [False, True]


def _blocks(view: MarkdownView) -> list[Any]:
    blocks, block = [], view.document().begin()
    while block.isValid():
        blocks.append(block)
        block = block.next()
    return blocks


class _MarkerTypesetter:
    """Pictures with a red row on their baseline: ``ascent`` px above it, ``descent`` px below."""

    available = True

    def __init__(self, ascent: int, descent: int) -> None:
        self.ascent, self.descent = ascent, descent

    def picture(self, tex: str, *, display: bool, size: float, color: str, dpr: float) -> Picture:
        image = QImage(8, self.ascent + self.descent, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(QColor(0, 0, 255))
        for x in range(8):
            image.setPixelColor(x, self.ascent - 1, QColor(255, 0, 0))  # the last row above the baseline
        return Picture(image, 8, self.ascent + self.descent, self.descent)


@pytest.mark.parametrize(("ascent", "descent"), [(12, 0), (14, 3), (16, 7), (30, 14)])
def test_inline_pictures_sit_on_the_text_baseline(
    view: MarkdownView, monkeypatch: pytest.MonkeyPatch, ascent: int, descent: int
) -> None:
    """``AlignBaseline`` + a character font with the picture's descent: picture and text share the baseline."""
    monkeypatch.setattr(mathview, "_typesetter", _MarkerTypesetter(ascent, descent))
    view.document().setDocumentMargin(0)
    view.show_markdown("HHHH $x$ HHHH")
    doc = view.document()
    doc.setTextWidth(600)
    layout = doc.documentLayout()
    block = doc.begin()
    top = layout.blockBoundingRect(block).top()
    line = block.layout().lineAt(0)
    baseline = top + block.layout().position().y() + line.y() + line.ascent()
    out = QImage(600, 200, QImage.Format.Format_ARGB32)
    out.fill(QColor("white"))
    painter = QPainter(out)
    doc.drawContents(painter)
    painter.end()
    red = [
        y
        for y in range(200)
        for x in range(0, 600, 2)
        if (c := QColor(out.pixel(x, y))).red() > 200 and c.green() < 60 and c.blue() < 60
    ]
    assert red, "picture not drawn"
    assert abs(min(red) + 1 - baseline) <= 1.0  # the red row ends on the text baseline


@needs_ziamath
def test_a_formula_that_cannot_be_typeset_is_shown_as_written(view: MarkdownView) -> None:
    view.show_markdown("Broken $\\frac{1}{$ here and fine $x$.")
    assert "\\frac{1}{" in view.toPlainText()
    assert [name for name, _, _ in _pictures(view)] == ["jrefmath:1"]


@needs_ziamath
def test_copying_a_selection_gives_the_latex_of_its_formulas(view: MarkdownView) -> None:
    view.show_markdown("Energy $W = \\frac{\\mu}{2}(I_1-3)$ and\n\n$$\\sigma = E\\varepsilon$$")
    cursor = view.textCursor()
    cursor.select(QTextCursor.SelectionType.Document)
    view.setTextCursor(cursor)
    text = view.createMimeDataFromSelection().text()
    assert "$W = \\frac{\\mu}{2}(I_1-3)$" in text and "$$\\sigma = E\\varepsilon$$" in text
    assert "￼" not in text


@needs_ziamath
def test_pictures_follow_the_text_colour(view: MarkdownView) -> None:
    view.show_markdown("Colour $\\blacksquare$")
    palette = view.palette()
    palette.setColor(QPalette.ColorRole.Text, QColor(200, 30, 30))
    view.setPalette(palette)  # a theme change: the formulas are typeset again in the new colour
    image = view._pictures["jrefmath:0"].image
    colours = {
        (c.red(), c.green(), c.blue())
        for x in range(image.width())
        for y in range(image.height())
        if (c := image.pixelColor(x, y)).alpha() > 250
    }
    assert colours and all(r > 150 and g < 80 for r, g, _ in colours)


def test_without_the_typesetter_the_markdown_is_shown_unchanged(
    view: MarkdownView, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Missing:
        available = False

    monkeypatch.setattr(mathview, "_typesetter", Missing())
    view.show_markdown("Plain **bold** $x$")
    assert view.toPlainText() == "Plain bold $x$"
    assert _pictures(view) == [] and view.formulas == []


def test_code_span_fallback_survives_backticks() -> None:
    assert mathview.code_span("$a$") == "` $a$ `"
    assert mathview.code_span("x `y`") == "`` x `y` ``"
