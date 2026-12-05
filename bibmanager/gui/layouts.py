"""Layouts shared by the panes, so that the window also works on a narrow (portrait) screen: a left-to-right
layout that wraps its items onto more lines, and a splitter that puts its panes one above the other."""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import QResizeEvent
from PySide6.QtWidgets import QLayout, QLayoutItem, QSplitter, QWidget


class FlowLayout(QLayout):
    """Left-to-right layout that wraps its items (project chips of the sheet, filter chips of the list).

    Hidden widgets take no room. Items added with ``trailing=True`` are pushed to the right edge of the line
    they end up on (sort menu and Rows / Table switch of the filter bar), so a wide window shows one line laid out
    like a box layout with a stretch, and a narrow one (portrait screen) wraps instead of forcing a wide window.
    """

    def __init__(self, parent: QWidget | None = None, spacing: int = 6) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._trailing: set[int] = set()  # ids of trailing items
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def addTrailingWidget(self, widget: QWidget) -> None:
        self.addWidget(widget)
        self._trailing.add(id(self._items[-1]))

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        if not 0 <= index < len(self._items):
            return None
        item = self._items.pop(index)
        self._trailing.discard(id(item))
        return item

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        margins = self.contentsMargins()
        inner = QRect(0, 0, width - margins.left() - margins.right(), 0)
        return self._arrange(inner, apply=False) + margins.top() + margins.bottom()

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect.marginsRemoved(self.contentsMargins()), apply=True)

    def sizeHint(self) -> QSize:
        return self.minimumSize()  # the width comes from the parent; the height from heightForWidth

    def minimumSize(self) -> QSize:
        size = QSize(0, 0)
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def _lines(self, width: int) -> list[list[tuple[QLayoutItem, QSize]]]:
        lines: list[list[tuple[QLayoutItem, QSize]]] = [[]]
        used = 0
        for item in self._items:
            if item.isEmpty():
                continue
            hint = item.sizeHint()
            needed = hint.width() if not lines[-1] else used + self.spacing() + hint.width()
            if lines[-1] and needed > width:
                lines.append([])
                needed = hint.width()
            lines[-1].append((item, hint))
            used = needed
        return [line for line in lines if line]

    def _arrange(self, rect: QRect, *, apply: bool) -> int:
        y = rect.y()
        for index, line in enumerate(self._lines(rect.width())):
            if index:
                y += self.spacing()
            height = max(hint.height() for _item, hint in line)
            positions: list[int] = []
            x = rect.x()
            for _item, hint in line:
                positions.append(x)
                x += hint.width() + self.spacing()
            trailing = [i for i, (item, _h) in enumerate(line) if id(item) in self._trailing]
            if trailing:  # push the trailing group (from its first item on) to the right edge
                shift = max(0, rect.right() + 1 - (x - self.spacing()))
                positions = [p + (shift if i >= trailing[0] else 0) for i, p in enumerate(positions)]
            if apply:
                for (item, hint), left in zip(line, positions, strict=True):
                    top = y + (height - hint.height()) // 2  # vertically centred on the line
                    item.setGeometry(QRect(QPoint(left, top), hint))
            y += height
        return y - rect.y()


class AdaptiveSplitter(QSplitter):
    """Two panes side by side when there is room, one above the other in a narrow window (portrait screen).

    The panes go side by side when the splitter is at least ``side_by_side`` pixels wide (never less than what
    the two panes need next to each other). Its minimum width is the one of the stacked arrangement, so the
    panes never force a wide window. The proportions chosen by the user are kept per orientation for the session.
    """

    arrangementChanged = Signal(bool)  # True: one above the other

    def __init__(self, side_by_side: int = 0, stacked_share: float = 0.5, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.side_by_side = side_by_side
        self.stacked_share = stacked_share
        self._sizes: dict[Qt.Orientation, list[int]] = {}

    def _visible(self) -> list[QWidget]:
        return [w for w in (self.widget(i) for i in range(self.count())) if w is not None and not w.isHidden()]

    def side_by_side_width(self) -> int:
        panes = self._visible()
        needed = sum(w.minimumSizeHint().expandedTo(w.minimumSize()).width() for w in panes)
        return max(self.side_by_side, needed + self.handleWidth() * max(0, len(panes) - 1))

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        if self.orientation() == Qt.Orientation.Horizontal and len(self._visible()) > 1:
            widest = max(w.minimumSizeHint().expandedTo(w.minimumSize()).width() for w in self._visible())
            hint.setWidth(widest)
        return hint

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.update_orientation()

    def update_orientation(self) -> None:
        wanted = Qt.Orientation.Horizontal if self.width() >= self.side_by_side_width() else Qt.Orientation.Vertical
        if wanted == self.orientation() or len(self._visible()) < 2:
            return
        self._sizes[self.orientation()] = self.sizes()
        self.setOrientation(wanted)
        saved = self._sizes.get(wanted)
        if saved is not None and len(saved) == self.count():
            self.setSizes(saved)
        elif wanted == Qt.Orientation.Vertical:
            first = int(self.height() * self.stacked_share)
            self.setSizes([first, max(1, self.height() - first)] + [1] * (self.count() - 2))
        self.updateGeometry()
        self.arrangementChanged.emit(wanted == Qt.Orientation.Vertical)
