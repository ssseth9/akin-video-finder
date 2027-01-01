"""Responsive grids and flow layouts for the GUI."""

from typing import Any, override

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QGridLayout, QLayout, QSizePolicy, QWidget


class _ResponsiveGrid(QWidget):
    """Grid that fits as many cards per row as the width allows."""

    MIN_CARD_WIDTH = 520
    MAX_COLUMNS: int | None = None
    SPACING = 0
    EQUAL_COLUMNS = False

    def __init__(self) -> None:
        super().__init__()
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(self.SPACING)
        self._cards: list[QWidget] = []
        self._cols = -1

    def add_card(self, card: QWidget) -> None:
        self._cards.append(card)
        self._relayout()

    def _column_count(self) -> int:
        cols = self.width() // self.MIN_CARD_WIDTH
        cols = min(cols, len(self._cards) or 1)
        if self.MAX_COLUMNS is not None:
            cols = min(cols, self.MAX_COLUMNS)
        return max(1, cols)

    def _relayout(self) -> None:
        cols = self._column_count()
        if cols == self._cols and self.grid.count() == len(self._cards):
            return
        self._cols = cols
        if self.EQUAL_COLUMNS:
            # Equal columns read as a grid; left to their own size hints the
            # titles and fixed-width buttons made each column a different width.
            widest = max(
                (card.minimumSizeHint().width() for card in self._cards),
                default=0,
            )
            for i in range(self.MAX_COLUMNS or cols):
                self.grid.setColumnMinimumWidth(i, widest if i < cols else 0)
        for i, card in enumerate(self._cards):
            self.grid.addWidget(card, i // cols, i % cols)
        for i in range(self.grid.columnCount()):
            self.grid.setColumnStretch(i, 1 if i < cols else 0)
        if self.EQUAL_COLUMNS:
            self.grid.invalidate()

    @override
    def resizeEvent(self, event: Any) -> None:
        super().resizeEvent(event)
        self._relayout()


class CardGrid(_ResponsiveGrid):
    """Grid that fits as many card columns as the width allows.

    Cards keep pair-card size (~half the viewport); extra members wrap
    to the next row instead of shrinking. Columns are recomputed on
    resize, so cards stay usable at any window width.
    """

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

    @override
    def minimumSizeHint(self) -> QSize:
        # A two-column grid must still shrink to one column when the window
        # narrows. Its layout minimum is the width of every column in use, so
        # reporting it here would freeze the grid at two columns and let the
        # right card clip instead of restacking.
        hint = super().minimumSizeHint()
        return QSize(self.MIN_CARD_WIDTH, hint.height())


class TwoRowBar(QWidget):
    """One row for a leading and a trailing group, or two rows when narrow.

    The two groups are own widgets, so moving them between grid cells keeps
    their children and signals intact. The leading group expands; the trailing
    group keeps its size and sits at the right while there is one row.
    """

    def __init__(self, leading: QWidget, trailing: QWidget, *, spacing: int = 8) -> None:
        super().__init__()
        self._leading = leading
        self._trailing = trailing
        self._compact: bool | None = None
        self.grid = QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(spacing)
        self.set_compact(False)

    @property
    def compact(self) -> bool:
        return bool(self._compact)

    def set_compact(self, compact: bool) -> None:
        if compact == self._compact:
            return
        self._compact = compact
        self.grid.removeWidget(self._leading)
        self.grid.removeWidget(self._trailing)
        if compact:
            self.grid.addWidget(self._leading, 0, 0, 1, 2)
            self.grid.addWidget(self._trailing, 1, 0, 1, 2)
        else:
            self.grid.addWidget(self._leading, 0, 0, 1, 1)
            self.grid.addWidget(self._trailing, 0, 1, 1, 1)
        self.grid.setColumnStretch(0, 1)
        self.grid.setColumnStretch(1, 0)


class FlowLayout(QLayout):
    """Lay items left to right, wrapping to the next line when they do not fit.

    The Qt flow layout with the project's 8 px spacing. The minimum width is
    the widest single item, so a toolbar or pair-header group can shrink below
    the sum of its controls and wrap instead of pushing the window wider.
    """

    def __init__(self, parent: QWidget | None = None, spacing: int = 8) -> None:
        super().__init__(parent)
        self._items: list[Any] = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item: Any) -> None:
        self._items.append(item)

    def addWidget(
        self,
        widget: QWidget,
        _stretch: int = 0,
        _alignment: Any = None,
    ) -> None:
        super().addWidget(widget)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> Any:
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> Any:
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Any:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, False)

    @staticmethod
    def _item_hint(item: Any) -> QSize:
        hint: QSize = item.sizeHint().expandedTo(item.minimumSize())
        return hint

    def sizeHint(self) -> QSize:
        width = 0
        height = 0
        for item in self._items:
            hint = self._item_hint(item)
            width += hint.width()
            height = max(height, hint.height())
        if self._items:
            width += self._spacing * (len(self._items) - 1)
        margins = self.contentsMargins()
        return QSize(
            width + margins.left() + margins.right(),
            height + margins.top() + margins.bottom(),
        )

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        size += QSize(
            margins.left() + margins.right(),
            margins.top() + margins.bottom(),
        )
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        x = rect.x()
        right = rect.x() + rect.width()
        lines: list[tuple[int, int, list[tuple[Any, QSize, int]]]] = []
        y = 0
        line_height = 0
        line: list[tuple[Any, QSize, int]] = []
        for item in self._items:
            hint = self._item_hint(item)
            next_x = x + hint.width() + self._spacing
            if next_x - self._spacing > right and line_height > 0:
                lines.append((y, line_height, line))
                line = []
                x = rect.x()
                y = y + line_height + self._spacing
                next_x = x + hint.width() + self._spacing
                line_height = 0
            line.append((item, hint, x))
            x = next_x
            line_height = max(line_height, hint.height())
        if line:
            lines.append((y, line_height, line))
        total = y + line_height
        if not test_only:
            top = rect.y() + max(0, (rect.height() - total) // 2)
            for line_y, height, items in lines:
                for item, hint, item_x in items:
                    offset = max(0, (height - hint.height()) // 2)
                    item.setGeometry(QRect(QPoint(item_x, top + line_y + offset), hint))
        return total


class ToolsActionGrid(_ResponsiveGrid):
    """The Tools action cards in rows, not one tall column.

    Six cards in a single 900 px column left two thirds of a wide window
    empty and pushed the last card below the fold. The grid uses up to
    three columns (two rows for six cards) when the page is wide and falls
    back to two or one so a card never gets narrower than its icon, text and
    fixed-width action button need.
    """

    MIN_CARD_WIDTH = 430
    MAX_COLUMNS = 3
    SPACING = 12
    EQUAL_COLUMNS = True


class FitWidthWidget(QWidget):
    """Scroll-area container reporting width 0 from sizeHint().

    Without this, a wide child (long group title, many cards) inflates
    the container past the viewport and the area scrolls horizontally —
    or worse, the layout never settles. Review views scroll vertically
    only; children wrap/shrink to fit the viewport width.
    """

    @override
    def sizeHint(self) -> QSize:
        lay = self.layout()
        height = lay.sizeHint().height() if lay else 0
        return QSize(0, max(0, height))
