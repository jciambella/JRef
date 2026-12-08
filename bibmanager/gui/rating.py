"""Ratings from 0 to 5 stars: the star bar of the reference sheet, the stars of the table column, the menu.

A rating is stored with ``Library.update_flags(rating=n)`` (0 clears it). Clicking the star of the current
rating clears it, as in most programs that rate with stars. In the list, the keys 0-5 rate the selection.
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QAction, QActionGroup, QKeyEvent, QMouseEvent, QPainter, QPaintEvent
from PySide6.QtWidgets import QMenu, QWidget

from ..core.models import MAX_RATING
from . import icons

STAR_GAP = 2


def rating_text(stars: int) -> str:
    """``★★★☆☆`` for 3."""
    return "★" * stars + "☆" * (MAX_RATING - stars)


def rating_tooltip(stars: int) -> str:
    if not stars:
        return "Not rated: click a star to rate (or press 1-5 in the list)"
    return f"Rated {stars} of {MAX_RATING}: click a star to change, the same star again to clear"


def paint_stars(painter: QPainter, origin: QPoint, size: int, stars: int, *, hover: int = 0) -> None:
    """Five stars from ``origin`` (top left): ``stars`` filled, or up to ``hover`` while the mouse is on one."""
    shown = hover or stars
    for i in range(MAX_RATING):
        icons.star(i < shown).paint(painter, QRect(origin.x() + i * (size + STAR_GAP), origin.y(), size, size))


def stars_width(size: int) -> int:
    return MAX_RATING * size + (MAX_RATING - 1) * STAR_GAP


def star_at(x: int, left: int, size: int) -> int:
    """Number of the star (1-5) under ``x`` for stars drawn from ``left``, or 0 outside them."""
    offset = x - left
    if offset < 0 or offset >= stars_width(size) + STAR_GAP:
        return 0
    return min(MAX_RATING, offset // (size + STAR_GAP) + 1)


def next_rating(current: int, clicked: int) -> int:
    """Clicking the star of the current rating clears it."""
    return 0 if clicked == current else clicked


def fill_rating_menu(menu: QMenu, current: int | None, choose: Callable[[int], None]) -> None:
    """One entry per rating, best first, then "No Rating"; ``current`` (None if mixed) is checked."""
    group = QActionGroup(menu)
    for stars in range(MAX_RATING, -1, -1):
        label = rating_text(stars) if stars else "No Rating"
        action = QAction(f"{label}\t{stars}", menu)  # the key that does the same in the list
        action.setCheckable(True)
        action.setChecked(current == stars)
        action.triggered.connect(lambda _checked=False, n=stars: choose(n))
        group.addAction(action)
        if not stars:
            menu.addSeparator()
        menu.addAction(action)


class RatingBar(QWidget):
    """Five clickable stars (reference sheet). Emits ``ratingChosen`` with the new rating (0 = cleared)."""

    ratingChosen = Signal(int)

    def __init__(self, star_size: int = 16, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ratingBar")
        self._size = star_size
        self._stars = 0
        self._hover = 0
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        self.setFixedSize(stars_width(star_size) + 4, star_size + 4)
        self.setAccessibleName("Rating")
        self._update_tooltip()

    @property
    def stars(self) -> int:
        return self._stars

    def set_stars(self, stars: int) -> None:
        self._stars = max(0, min(MAX_RATING, stars))
        self._update_tooltip()
        self.update()

    def _update_tooltip(self) -> None:
        self.setToolTip(rating_tooltip(self._stars))
        self.setAccessibleDescription(f"{self._stars} of {MAX_RATING} stars")

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        return QSize(stars_width(self._size) + 4, self._size + 4)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_stars(painter, QPoint(2, 2), self._size, self._stars, hover=self._hover)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        hover = star_at(event.position().toPoint().x(), 2, self._size)
        if hover != self._hover:
            self._hover = hover
            self.update()

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        self._hover = 0
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802 - Qt API
        if event.button() != Qt.MouseButton.LeftButton:
            return
        clicked = star_at(event.position().toPoint().x(), 2, self._size)
        if clicked:
            self.choose(next_rating(self._stars, clicked))

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if Qt.Key.Key_0 <= key <= Qt.Key.Key_5:
            self.choose(key - Qt.Key.Key_0)
        elif key in (Qt.Key.Key_Right, Qt.Key.Key_Plus):
            self.choose(min(MAX_RATING, self._stars + 1))
        elif key in (Qt.Key.Key_Left, Qt.Key.Key_Minus):
            self.choose(max(0, self._stars - 1))
        else:
            super().keyPressEvent(event)

    def choose(self, stars: int) -> None:
        self.set_stars(stars)
        self.ratingChosen.emit(self._stars)
