"""Scan tab setup, folder and matching controls."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder.configuration.loader import save_config
from akin_video_finder.configuration.models import RootConfig
from akin_video_finder.core.path_utils import get_path_key
from akin_video_finder.gui.cards import DropZone, ElidedLabel
from akin_video_finder.gui.delegates import (
    BadgeDelegate,
    CheckDelegate,
    DeleteCellDelegate,
    PatternPathDelegate,
)
from akin_video_finder.gui.formatting import _count, _strictness_fields
from akin_video_finder.gui.icons import icon as ui_icon
from akin_video_finder.gui.layouts import TwoRowBar
from akin_video_finder.gui.scan_log import (
    _LOG_EMPTY_TEXT,
    _SCAN_LOG_MAX_ROWS,
    _log_header_text,
    _ScanLogView,
)
from akin_video_finder.gui.theme import apply_button_role, font_px, tabular_font, token
from akin_video_finder.gui.ui_utils import _picker_start_directory
from akin_video_finder.gui.widgets import Badge, Card, PageHeader, WrappedLabel
from akin_video_finder.gui.window_state import WindowStateMixin


class _ScanPageMixin(WindowStateMixin):
    """Scan tab setup, folder and matching controls."""

    # ----- scan tab --------------------------------------------------------

    def _build_scan_tab(self: Any) -> None:
        tab = QWidget()
        self._scan_tab = tab
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        scroll = QScrollArea()
        self._scan_scroll = scroll
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(24, 18, 24, 18)
        page_layout.setSpacing(16)
        content = QWidget()
        content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(16)

        self.scan_now_button = QPushButton("Scan now")
        self.scan_now_button.setIcon(ui_icon("magnifier", token("accent_fg"), 16))
        self.scan_now_button.setIconSize(QSize(16, 16))
        apply_button_role(self.scan_now_button, "primary")
        self.scan_now_button.clicked.connect(self._on_scan_toggle)
        layout.addWidget(
            PageHeader(
                "Find duplicate videos",
                "Choose what to scan and how closely to match.",
                self.scan_now_button,
            )
        )

        self.tool_banner = Card(padding=12, spacing=8)
        banner_head = QHBoxLayout()
        banner_head.setSpacing(10)
        self._tool_banner_badge = Badge("FFmpeg missing", "warning")
        banner_head.addWidget(self._tool_banner_badge, 0, Qt.AlignmentFlag.AlignTop)
        self._tool_banner_text = WrappedLabel("")
        self._tool_banner_text.setFont(font_px(12, 500))
        self._tool_banner_text.setStyleSheet(f"color:{token('text')}")
        banner_head.addWidget(self._tool_banner_text, 1)
        self.tool_banner.body.addLayout(banner_head)
        banner_actions = QHBoxLayout()
        banner_actions.setSpacing(8)
        self._tool_banner_install = QPushButton("Install FFmpeg")
        apply_button_role(self._tool_banner_install, "primary")
        self._tool_banner_install.setAccessibleName("Install FFmpeg")
        self._tool_banner_install.clicked.connect(
            lambda: self._show_tool_setup_dialog(auto_install=True)
        )
        banner_actions.addWidget(self._tool_banner_install)
        self._tool_banner_locate = QPushButton("Locate FFmpeg…")
        apply_button_role(self._tool_banner_locate, "secondary")
        self._tool_banner_locate.setAccessibleName("Locate FFmpeg folder")
        self._tool_banner_locate.clicked.connect(self._locate_tools_from_notice)
        banner_actions.addWidget(self._tool_banner_locate)
        self._tool_banner_download = QPushButton("Download FFmpeg")
        apply_button_role(self._tool_banner_download, "secondary")
        self._tool_banner_download.setAccessibleName("Download FFmpeg")
        self._tool_banner_download.clicked.connect(self._open_ffmpeg_download_page)
        banner_actions.addWidget(self._tool_banner_download)
        banner_actions.addStretch(1)
        self.tool_banner.body.addLayout(banner_actions)
        self.tool_banner.hide()
        layout.addWidget(self.tool_banner)

        home = QGridLayout()
        home.setSpacing(16)

        left_card = Card(padding=14, spacing=10)
        left = left_card.body
        where_label = QLabel("Folders to scan")
        where_label.setFont(font_px(13, 600))
        where_label.setStyleSheet(f"color:{token('text')}")
        left.addWidget(where_label)
        # The drop target absorbs the spare height so the folder card's bottom
        # sits level with the matching card; its contents stay centred.
        drop = DropZone()
        drop.paths_dropped.connect(self._add_root_paths)
        drop.excludes_dropped.connect(self._add_exclude_paths)
        drop.browse_requested.connect(self._add_root_row)
        left.addWidget(drop, 1)
        self._loading_settings = True
        # Excluded folders live in exclude_patterns as "dir/*"; other
        # (file-glob) patterns in the TOML stay untouched
        self._non_dir_patterns = [p for p in self.config.exclude_patterns if not p.endswith("/*")]
        dir_excludes = [p[:-2] for p in self.config.exclude_patterns if p.endswith("/*")]
        self.folders_table = QTableWidget(
            len(self.config.roots) + len(dir_excludes) + len(self._non_dir_patterns), 5
        )
        self.folders_table.setHorizontalHeaderLabels(
            ["Type", "Folder or pattern", "Subfolders", "Skip", ""]
        )
        header = self.folders_table.horizontalHeader()
        header.setSectionResizeMode(self._COL_KIND, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self._COL_PATH, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(self._COL_SUB, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self._COL_EXCL, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self._COL_DEL, QHeaderView.ResizeMode.Fixed)
        self.folders_table.setColumnWidth(self._COL_DEL, 32)
        # The default header was nearly as tall as a row; a slimmer strip
        # keeps the titles without pushing the list down
        header.setFixedHeight(20)
        self.folders_table.setItemDelegateForColumn(self._COL_KIND, BadgeDelegate())
        self.folders_table.setItemDelegateForColumn(self._COL_PATH, PatternPathDelegate())
        self.folders_table.setItemDelegateForColumn(self._COL_SUB, CheckDelegate())
        self.folders_table.setItemDelegateForColumn(self._COL_EXCL, CheckDelegate())
        self.folders_table.setItemDelegateForColumn(self._COL_DEL, DeleteCellDelegate())
        # Checkbox headers should sit over their boxes, not float left of them
        for col in (self._COL_SUB, self._COL_EXCL):
            header_item = self.folders_table.horizontalHeaderItem(col)
            if header_item is not None:
                header_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        # The row-number gutter carried no information and stole width from
        # the path; the Type column says what each row actually is
        self.folders_table.verticalHeader().setVisible(False)
        # Elide in the middle: the leaf folder is what identifies the row,
        # and right-elision cut exactly that part first. Word wrap has to be
        # off for elision to win at narrow widths — with it on, the column
        # wrapped instead and every cell read "C:…" (checked at 900 px)
        self.folders_table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.folders_table.setWordWrap(False)
        row = 0
        for root in self.config.roots:
            self._set_folder_row(row, root.path, recursive=root.recursive, excluded=False)
            row += 1
        for path in dir_excludes:
            self._set_folder_row(row, path, recursive=True, excluded=True)
            row += 1
        for pattern in self._non_dir_patterns:
            self._set_pattern_row(row, pattern)
            row += 1
        self.folders_table.itemChanged.connect(self._on_folder_item_changed)
        self.folders_table.cellClicked.connect(self._on_folder_cell_clicked)
        self.folders_table.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        # The table is driven by its checkboxes, not a row selection: a
        # selected row painted a lighter band behind its controls, and even a
        # card-coloured highlight tinted the Type label. Nothing is
        # selectable, so a click never recolours a cell; the Delete key acts
        # on the row clicked last (see _on_folder_cell_clicked).
        self.folders_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._last_folder_row = -1
        self.folders_table.setShowGrid(False)
        # The delete cross washes red under the pointer; hover needs the
        # view's mouse tracking before the delegate sees State_MouseOver
        self.folders_table.setMouseTracking(True)
        # Delete removes the selected rows, the keyboard twin of the row's X
        self._folders_delete_shortcut = QShortcut(
            QKeySequence(Qt.Key.Key_Delete), self.folders_table
        )
        self._folders_delete_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self._folders_delete_shortcut.activated.connect(self._remove_selected_folder_rows)
        self.folders_table.setStyleSheet(
            f"QTableWidget{{background:transparent;border:1px solid {token('border')};"
            "border-radius:6px;}"
            # Windows 11's style paints a blue hover panel behind any cell
            # whose delegate falls through to the base paint — the path and
            # the blank check cells. The table is click-driven, so a cell
            # must not light up under the pointer.
            "QTableWidget::item,QTableWidget::item:hover,"
            "QTableWidget::item:selected{background:transparent;}"
            f"QHeaderView::section{{background:{token('surface_raised')};"
            f"color:{token('text_muted')};border:none;border-bottom:1px solid "
            f"{token('border')};padding:2px 6px;font-weight:600;}}"
            f"QTableCornerButton::section{{background:{token('surface_raised')};border:none;}}"
        )
        left.addWidget(self.folders_table)
        self._resize_folders_table()
        # Two empty boxes with no explanation read as a broken screen
        self._folders_hint = QLabel("No folders yet — drop one above, or use Add scan folder.")
        self._folders_hint.setFont(font_px(11, 400))
        self._folders_hint.setStyleSheet(f"color:{token('text_muted')};padding:4px 2px")
        left.addWidget(self._folders_hint)
        self._refresh_folders_hint()
        folder_buttons = QGridLayout()
        folder_buttons.setContentsMargins(0, 0, 0, 0)
        folder_buttons.setSpacing(6)
        add = QPushButton("Add scan folder")
        apply_button_role(add, "secondary")
        add.clicked.connect(self._add_root_row)
        add_excl = QPushButton("Add exclude folder")
        apply_button_role(add_excl, "secondary")
        add_excl.clicked.connect(self._add_exclude_row)
        add_pat = QPushButton("Add exclude pattern")
        apply_button_role(add_pat, "secondary")
        add_pat.setToolTip(
            "Exclude files or folders by name pattern — e.g. *.tmp skips "
            "files, a folder name skips that folder and its contents"
        )
        add_pat.clicked.connect(self._add_pattern_row)
        self._folder_buttons = (add, add_excl, add_pat)
        self._folder_button_grid = folder_buttons
        self._layout_folder_buttons(wrapped=False)
        left.addLayout(folder_buttons)
        # Library and next-scan scope belong with the folder list, not with
        # the last run: this is the row the selection is made in.
        self.db_status = QLabel()
        self.db_status.setFont(tabular_font(font_px(11, 400)))
        self.db_status.setStyleSheet(f"color:{token('text_muted')};padding:2px 2px 0")
        self.db_status.setWordWrap(True)
        left.addWidget(self.db_status)
        self._loading_settings = False
        self._scan_home = home
        self._scan_left_card = left_card
        home.addWidget(left_card, 0, 0)
        home.setColumnStretch(0, 3)
        left_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)

        right_card = Card(padding=14, spacing=10)
        right = right_card.body
        what_label = QLabel("How closely to match")
        what_label.setFont(font_px(13, 600))
        what_label.setStyleSheet(f"color:{token('text')}")
        right.addWidget(what_label)
        # A preset sets the strictness slider only. The duration difference
        # limit is a separate gate that applies whatever preset is chosen, so
        # it lives outside the custom block and never dims with it.
        self._profile_radios: dict[int, QRadioButton] = {}
        # Clicking a preset writes its value into the slider; that write must
        # not be mistaken for the user moving the slider, which selects Custom.
        self._selecting_preset = False
        # Each option lives in its own row widget, so Qt's parent-scoped
        # auto-exclusivity cannot see them as one set; an explicit group keeps
        # the four options behaving as radios instead of check boxes.
        self._profile_group = QButtonGroup(self)
        self._profile_group.setExclusive(True)
        for value, title, desc, recommended in (
            (75, "Only near-identical videos", "Fewest results, highest confidence", False),
            (50, "Similar copies", "Balanced preset for most libraries", True),
            (25, "Anything similar", "Most results, more false positives", False),
        ):
            option_row = QWidget()
            row_layout = QVBoxLayout(option_row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(0)
            top = QHBoxLayout()
            top.setContentsMargins(0, 0, 0, 0)
            top.setSpacing(6)
            radio = QRadioButton(title)
            radio.setFont(font_px(12, 400))
            self._profile_group.addButton(radio)
            radio.toggled.connect(
                lambda checked, v=value: self._apply_preset(v) if checked else None
            )
            top.addWidget(radio)
            if recommended:
                top.addWidget(Badge("★ Recommended", "recommended"))
            top.addStretch(1)
            row_layout.addLayout(top)
            hint = QLabel(desc)
            hint.setContentsMargins(20, 0, 0, 0)
            hint.setFont(font_px(11, 400))
            hint.setStyleSheet(f"color:{token('text_muted')}")
            row_layout.addWidget(hint)
            self._profile_radios[value] = radio
            right.addWidget(option_row)
        custom_row = QWidget()
        custom_layout = QVBoxLayout(custom_row)
        custom_layout.setContentsMargins(0, 0, 0, 0)
        custom_layout.setSpacing(0)
        self._custom_radio = QRadioButton("Custom")
        self._custom_radio.setFont(font_px(12, 400))
        self._profile_group.addButton(self._custom_radio)
        custom_layout.addWidget(self._custom_radio)
        custom_hint = QLabel("Set strictness yourself.")
        custom_hint.setContentsMargins(20, 0, 0, 0)
        custom_hint.setFont(font_px(11, 400))
        custom_hint.setStyleSheet(f"color:{token('text_muted')}")
        custom_layout.addWidget(custom_hint)
        right.addWidget(custom_row)
        self._custom_panel = QFrame()
        self._custom_panel.setObjectName("customPanel")
        # The indentation ties this control to the Custom radio above it: it
        # is that option's detail, not a sibling card.
        panel_layout = QVBoxLayout(self._custom_panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(6)
        custom_wrap = QWidget()
        custom_wrap_layout = QHBoxLayout(custom_wrap)
        custom_wrap_layout.setContentsMargins(20, 0, 0, 0)
        custom_wrap_layout.setSpacing(0)
        custom_wrap_layout.addWidget(self._custom_panel)
        right.addWidget(custom_wrap)
        # The duration difference limit is a section of its own: it applies
        # to the next scan whatever strictness is selected. The rule and the
        # card-title heading below set it apart from the radio group's block.
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background:{token('border')};border:none")
        self._duration_panel = QWidget()
        duration_layout = QVBoxLayout(self._duration_panel)
        duration_layout.setContentsMargins(0, 0, 0, 0)
        duration_layout.setSpacing(6)
        # One section owns the rule and the block, so the rule's gap above,
        # the heading's gap below it and the card's bottom padding all come
        # out the same: the layout's 10 px plus 8 above the rule, 14 under
        # it, and 4 under the block on top of the card's 14 px padding.
        length_section = QWidget()
        length_layout = QVBoxLayout(length_section)
        length_layout.setContentsMargins(0, 8, 0, 4)
        length_layout.setSpacing(14)
        length_layout.addWidget(divider)
        length_layout.addWidget(self._duration_panel)
        right.addWidget(length_section)
        # Disabling the frame stops its controls, but the labels keep the
        # explicit colours set on them and still read as live. The effect
        # dims the whole area so a preset visibly owns the values.
        self._custom_veil = QGraphicsOpacityEffect(self._custom_panel)
        self._custom_panel.setGraphicsEffect(self._custom_veil)
        self._custom_radio.toggled.connect(self._set_custom_area_active)
        self._set_custom_area_active(self._custom_radio.isChecked())
        muted_small = f"color:{token('text_muted')};font-size:11px"

        def _end_label(text: str) -> QLabel:
            label = QLabel(text)
            label.setFont(font_px(10, 400))
            label.setStyleSheet(muted_small)
            return label

        def _value_label() -> QLabel:
            label = QLabel()
            label.setFont(tabular_font(font_px(11, 600)))
            label.setStyleSheet(f"color:{token('text')}")
            return label

        def _header_row(name: str, value: QLabel, control: QWidget) -> QHBoxLayout:
            """The control's name, then what it is set to right beside it."""
            row = QHBoxLayout()
            row.setContentsMargins(0, 4, 0, 0)
            row.setSpacing(8)
            label = QLabel(name)
            label.setFont(font_px(11, 600))
            label.setStyleSheet(f"color:{token('text')}")
            # A slider has no text of its own; the pairing names it for a
            # screen reader instead of leaving it as "slider, 50".
            label.setBuddy(control)
            row.addWidget(label)
            row.addWidget(value)
            row.addStretch(1)
            return row

        def _slider_row(slider: QSlider, left_text: str, right_text: str) -> QHBoxLayout:
            """loose ———●——— strict, or loose ———●——— equal."""
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(_end_label(left_text))
            row.addWidget(slider)
            row.addWidget(_end_label(right_text))
            return row

        self.strictness_slider = QSlider(Qt.Orientation.Horizontal)
        self.strictness_slider.setRange(0, 100)
        self.strictness_slider.setValue(self.config.matching.strictness)
        self.strictness_slider.setToolTip(
            "How alike two videos must be to count as duplicates.\n"
            "Lower reports more variants (and more false positives); higher "
            "reports only near-identical copies."
        )
        self.strictness_slider.setAccessibleName("Strictness")
        self.strictness_slider.setAccessibleDescription(
            "How alike two videos must be to count as duplicates"
        )
        self.strictness_value = _value_label()
        self.strictness_value.setToolTip("Where the slider sits between loose and strict")
        self.strictness_slider.valueChanged.connect(
            lambda v: self.strictness_value.setText(f"{v}%")
        )
        self.strictness_slider.valueChanged.connect(lambda _v: self._autosave_settings())
        panel_layout.addLayout(
            _header_row("Strictness", self.strictness_value, self.strictness_slider)
        )
        panel_layout.addLayout(_slider_row(self.strictness_slider, "Loose", "Strict"))

        # The track is the share of the duration that must survive, not the
        # difference. Equal fills the whole track (100% duration); the left
        # end is 75% duration, which leaves the 25% difference empty on the
        # right. This makes the fill itself say what the label says.
        self.duration_slider = QSlider(Qt.Orientation.Horizontal)
        self.duration_slider.setRange(75, 100)
        self.duration_slider.setSingleStep(1)
        self.duration_slider.setInvertedAppearance(False)
        ratio = max(self.config.matching.min_duration_ratio, 0.75)
        # A stored tolerance under 75% (over 25% difference) is outside the
        # slider now. Clamping keeps the gate the label shows and the gate
        # the scan uses the same; the next save writes the new floor.
        if ratio != self.config.matching.min_duration_ratio:
            self.config = replace(
                self.config,
                matching=replace(self.config.matching, min_duration_ratio=ratio),
            )
        self.duration_slider.setValue(round(ratio * 100))
        self.duration_slider.setToolTip("The most the two durations may differ.")
        self.duration_slider.setAccessibleName("Duration difference limit")
        self.duration_slider.setAccessibleDescription("The most the two durations may differ")
        self.duration_value = _value_label()
        self.duration_value.setFont(font_px(12, 400))
        self.duration_value.setStyleSheet(f"color:{token('text')}")
        self.duration_value.setToolTip("The most the two durations may differ")

        def _show_duration(value: int) -> None:
            difference = max(0, 100 - value)
            self.duration_value.setText("Equal" if difference == 0 else f"Up to {difference}%")

        self.duration_slider.valueChanged.connect(_show_duration)
        self.duration_slider.valueChanged.connect(
            lambda _v: (self._autosave_settings(), self._update_last_scan_summary())
        )
        _show_duration(self.duration_slider.value())
        duration_title = QLabel("Duration difference limit")
        duration_title.setFont(font_px(13, 600))
        duration_title.setStyleSheet(f"color:{token('text')}")
        duration_title.setBuddy(self.duration_slider)
        duration_layout.addWidget(duration_title)
        # The value sits above the track again. The track itself now fills by
        # surviving duration, so Equal is full and 25% difference leaves a
        # quarter of the track empty on the right.
        duration_body = QVBoxLayout()
        duration_body.setContentsMargins(20, 0, 0, 0)
        duration_body.setSpacing(6)
        duration_body.addWidget(self.duration_value)
        duration_body.addLayout(_slider_row(self.duration_slider, "25%", "Equal"))
        duration_layout.addLayout(duration_body)
        self._sync_profile_radio()
        # Moving the slider is a custom setting by definition — even when it
        # lands exactly on a preset's value. Selecting a preset is what applies
        # one; a slider-driven radio switch would disable the panel mid-drag.
        self.strictness_slider.valueChanged.connect(self._on_strictness_changed)

        right.addStretch(1)
        self._scan_right_card = right_card
        right_card.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        home.addWidget(right_card, 0, 1)
        home.setColumnStretch(1, 2)
        home.setRowStretch(0, 1)
        layout.addLayout(home)
        home.setRowStretch(0, 1)
        self._update_db_status()

        page_layout.addWidget(content, 1)
        scroll.setWidget(page)
        outer.addWidget(scroll)

        # The scan controls live in the global strip, not on the Scan page:
        # primary Scan in the page header, Stop in the running panel.
        self._build_bottom_bar()

        # Scan is the landing tab — home screen first, settings second
        self.tabs.insertTab(0, tab, "Scan")
        # The scan log and Results are top-level tabs so review gets full
        # height; the log sits before Results because a running scan is
        # watched there long before there is anything to review
        self._result_container: QWidget = QWidget()
        self._result_layout = QVBoxLayout(self._result_container)
        self._result_layout.setContentsMargins(0, 0, 0, 0)
        self._log_tab = QWidget()
        log_layout = QVBoxLayout(self._log_tab)
        log_layout.setContentsMargins(12, 12, 12, 12)
        log_layout.addLayout(self._build_log_toolbar())
        self.scan_log = _ScanLogView()
        self.scan_log.setReadOnly(True)
        # A fixed-width font is what makes the timestamp and event columns
        # line up — the platform's own fixed font, not a hardcoded family
        # that may not be installed
        log_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        log_font.setPixelSize(12)
        self.scan_log.setFont(log_font)
        # Qt's rich-text engine honours line-height in the document style on
        # platforms that support it; where it does not, the fixed font's own
        # leading is the fallback and the rows stay readable.
        self.scan_log.document().setDefaultStyleSheet("p { line-height: 160%; }")
        # Qt drops the oldest blocks past this — together with the record
        # list this bounds a session-long log without losing the milestones
        self.scan_log.setMaximumBlockCount(_SCAN_LOG_MAX_ROWS)
        self.scan_log.setPlaceholderText(_LOG_EMPTY_TEXT)
        self.scan_log.setAccessibleName("Scan log")
        self.scan_log.setAccessibleDescription(
            "Click a row that names a file, or press Enter on it, to show it in Explorer"
        )
        # No widget tooltip here: a tooltip on the log is anchored to the whole
        # viewport, so it opened anywhere over the log — blank space included —
        # and stayed put while the pointer rested, covering the rows it was
        # meant to explain. The hand cursor over a clickable row is the
        # affordance.
        self.scan_log.row_activated.connect(self._on_log_row_activated)
        self.scan_log.row_clickable = self._log_row_has_target
        self.scan_log.setFrameShape(QFrame.Shape.NoFrame)
        # The column header lives outside the editor, not in it: a header
        # block inside would make block 0 a row that maps to no record, and
        # every lookup — the click, the cursor shape, the copy — would have
        # to skip it. Outside, block n is still record n.
        border = token("divider")
        self._log_header = QLabel()
        self._log_header.setTextFormat(Qt.TextFormat.RichText)
        self._log_header.setText(_log_header_text().replace(" ", "&nbsp;"))
        self._log_header.setFont(log_font)
        self._log_header.setStyleSheet(
            f"color:{token('text_muted')};border-bottom:1px solid {border};padding-bottom:4px"
        )
        self._log_table = QFrame()
        self._log_table.setObjectName("logTable")
        self._log_table.setStyleSheet(
            f"QFrame#logTable{{border:1px solid {border};border-radius:6px}}"
        )
        table_layout = QVBoxLayout(self._log_table)
        table_layout.setContentsMargins(10, 8, 10, 8)
        table_layout.setSpacing(6)
        table_layout.addWidget(self._log_header)
        table_layout.addWidget(self.scan_log, 1)
        log_layout.addWidget(self._log_table, 1)
        self._log_footer = QLabel()
        self._log_footer.setFont(font_px(11, 400))
        self._log_footer.setStyleSheet(f"color:{token('text_muted')}")
        log_layout.addWidget(self._log_footer)
        self.tabs.insertTab(1, self._log_tab, "Scan log")
        self.tabs.insertTab(2, self._result_container, "Results")

    def _on_tab_changed(self: Any, _index: int | None = None) -> None:
        self._sheet_sweep.start()
        if self.tabs.currentWidget() is getattr(self, "_result_container", None):
            self._ensure_review_built()

    def _set_results_tab_enabled(self: Any, enabled: bool) -> None:
        """Block Results while its first page is still being drawn.

        A disabled tab cannot be opened, so no card is ever built for a sheet
        that is still rendering. The bottom progress panel carries the preview
        progress, so the open tab stays put.
        """
        container = getattr(self, "_result_container", None)
        if container is None:
            return
        index = self.tabs.indexOf(container)
        if index >= 0:
            self.tabs.setTabEnabled(index, enabled)

    def _build_bottom_bar(self: Any) -> None:
        """The one status line: last run when idle, progress while scanning.

        The strip always says something useful. Idle it carries the last-scan
        summary and, when the saved settings no longer match that scan, the
        freshness note. A running scan swaps in the three-column panel —
        phase and file on the left, thin bar and percent in the middle, Stop
        on the right. Transient messages take the strip's right side and the
        freshness note returns when they clear.
        """
        self._bottom_rule = QFrame()
        self._bottom_rule.setFixedHeight(1)
        self._bottom_rule.setStyleSheet(f"background:{token('divider')};border:none")
        self._bottom_layout.addWidget(self._bottom_rule)

        self._status_strip = QWidget()
        strip = QHBoxLayout(self._status_strip)
        strip.setContentsMargins(0, 2, 0, 0)
        strip.setSpacing(12)
        self._last_scan_label = QLabel()
        self._last_scan_label.setFont(tabular_font(font_px(12, 400)))
        self._last_scan_label.setStyleSheet(f"color:{token('text_secondary')}")
        strip.addWidget(self._last_scan_label)
        strip.addStretch(1)
        self.status_message_label = QLabel("")
        self.status_message_label.setFont(font_px(11, 400))
        self.status_message_label.setStyleSheet(f"color:{token('text_muted')}")
        strip.addWidget(self.status_message_label)
        self._last_scan_dot = QLabel()
        self._last_scan_dot.setFixedSize(6, 6)
        self._last_scan_dot.setStyleSheet(
            f"background:{token('info')};border-radius:3px;border:none"
        )
        self._last_scan_dot.hide()
        strip.addWidget(self._last_scan_dot, 0, Qt.AlignmentFlag.AlignVCenter)
        self._last_scan_notice = QLabel("Settings changed since this scan")
        self._last_scan_notice.setFont(font_px(11, 400))
        self._last_scan_notice.setStyleSheet(f"color:{token('info')}")
        self._last_scan_notice.hide()
        strip.addWidget(self._last_scan_notice, 0, Qt.AlignmentFlag.AlignVCenter)

        self._progress_panel = QWidget()
        panel = QHBoxLayout(self._progress_panel)
        panel.setContentsMargins(0, 2, 0, 0)
        panel.setSpacing(14)
        left = QVBoxLayout()
        left.setSpacing(0)
        self.progress_phase_label = QLabel("")
        self.progress_phase_label.setFont(font_px(12, 600))
        self.progress_phase_label.setStyleSheet(f"color:{token('text')}")
        left.addWidget(self.progress_phase_label)
        self.current_file_label = ElidedLabel()
        self.current_file_label.setFont(font_px(11, 400))
        self.current_file_label.setStyleSheet(f"color:{token('text_muted')}")
        self.current_file_label.setVisible(False)
        left.addWidget(self.current_file_label)
        panel.addLayout(left, 2)

        centre = QVBoxLayout()
        centre.setSpacing(2)
        bar_row = QHBoxLayout()
        bar_row.setSpacing(8)
        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(6)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setStyleSheet(
            f"QProgressBar{{background:{token('progress_track')};"
            "border:none;border-radius:3px;}"
            f"QProgressBar::chunk{{background:{token('progress_chunk')};"
            "border-radius:3px;}"
        )
        bar_row.addWidget(self.progress_bar, 1)
        self.progress_percent_label = QLabel("")
        self.progress_percent_label.setFont(tabular_font(font_px(11, 600)))
        self.progress_percent_label.setStyleSheet(f"color:{token('text')}")
        bar_row.addWidget(self.progress_percent_label)
        centre.addLayout(bar_row)
        self.progress_meta_label = QLabel("")
        self.progress_meta_label.setFont(font_px(11, 400))
        self.progress_meta_label.setStyleSheet(f"color:{token('text_muted')}")
        centre.addWidget(self.progress_meta_label)
        panel.addLayout(centre, 5)

        self.pause_button = QPushButton("❚❚ Pause")
        self.pause_button.setFixedSize(104, 36)
        self.pause_button.setToolTip(
            "Pause now — the extraction in progress is cancelled; completed work is kept"
        )
        apply_button_role(self.pause_button, "secondary")
        self.pause_button.clicked.connect(self._toggle_pause)
        panel.addWidget(self.pause_button, 0, Qt.AlignmentFlag.AlignVCenter)
        self.scan_button = QPushButton("■ Stop")
        self.scan_button.setFixedSize(104, 36)
        apply_button_role(self.scan_button, "danger")
        self.scan_button.setToolTip("Stops the scan — everything scanned so far stays cached")
        self.scan_button.clicked.connect(self._on_scan_toggle)
        panel.addWidget(self.scan_button, 0, Qt.AlignmentFlag.AlignVCenter)

        self._bottom_layout.addWidget(self._status_strip)
        self._bottom_layout.addWidget(self._progress_panel)
        self._status_timer = QTimer(self)
        self._status_timer.setSingleShot(True)
        self._status_timer.timeout.connect(self._reset_status_message)
        self._progress_panel.hide()
        self._set_progress_idle()
        self._update_last_scan_summary()
        self._apply_bottom_taskbar_margin()

    def _show_status_message(self: Any, text: str, timeout_ms: int = 5000) -> None:
        """Show a transient message in the bottom strip instead of QStatusBar."""
        label = getattr(self, "status_message_label", None)
        if label is None:
            return
        label.setText(text)
        self._set_stale_note_visible(False)
        self._status_timer.start(timeout_ms)

    def _reset_status_message(self: Any) -> None:
        label = getattr(self, "status_message_label", None)
        if label is not None:
            label.setText("")
        # The freshness note belongs to the right side when no message holds
        # it: re-read the latest scan so it comes back if the run is stale.
        self._update_last_scan_summary()

    def _set_stale_note_visible(self: Any, visible: bool) -> None:
        dot = getattr(self, "_last_scan_dot", None)
        if dot is not None:
            dot.setVisible(visible)
        notice = getattr(self, "_last_scan_notice", None)
        if notice is not None:
            notice.setVisible(visible)

    def _resize_folders_table(self: Any) -> None:
        """Size the folder table to its rows, capped so a long list scrolls."""
        table = getattr(self, "folders_table", None)
        if table is None:
            return
        header = table.horizontalHeader().height()
        rows_height = sum(table.rowHeight(row) for row in range(table.rowCount()))
        frame = table.frameWidth() * 2
        # The fitted height is the rows and nothing else: a few spare pixels
        # under the last row left the check cells floating above the body's
        # bottom edge, so their top and bottom margins read unequal.
        height = header + rows_height + frame
        table.setFixedHeight(min(max(height, header + 28), 260))

    def _build_log_toolbar(self: Any) -> QHBoxLayout:
        """Filters and export for the scan log."""
        leading = QWidget()
        row = QHBoxLayout(leading)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self._log_files_box = QCheckBox("File rows")
        self._log_files_box.setToolTip(
            "Show every file and pair as it is processed. Off keeps the "
            "phases, their timings and the totals — a full scan logs tens "
            "of thousands of file lines."
        )
        # On by default. The per-file rows used to be hidden because they
        # were an undifferentiated wall of paths; the rail gives each one
        # the highlighted path of the row above, so they read as that
        # phase's detail. Untick it for the phases and totals alone.
        self._log_files_box.setChecked(True)
        self._log_files_box.toggled.connect(self._render_log)
        row.addWidget(self._log_files_box)
        self._log_errors_box = QCheckBox("Errors only")
        self._log_errors_box.setToolTip("Show warnings and errors only")
        self._log_errors_box.toggled.connect(self._render_log)
        row.addWidget(self._log_errors_box)
        self._log_filter = QLineEdit()
        placeholder = "Filter by path, phase, or message"
        self._log_filter.setPlaceholderText(placeholder)
        # Cap the box at its placeholder width so it reads as the legend for
        # what it matches, but let it shrink on a narrow window.
        advance = self._log_filter.fontMetrics().horizontalAdvance(placeholder)
        self._log_filter.setMinimumWidth(advance + 24)
        self._log_filter.setMaximumWidth(advance + 44)
        self._log_filter.setAccessibleName("Filter scan log")
        self._log_filter.setAccessibleDescription("Narrows the log by path, phase, or message")
        self._log_filter.setClearButtonEnabled(True)
        self._log_filter.textChanged.connect(self._render_log)
        row.addWidget(self._log_filter)
        # The field ends where its legend does; the stretch keeps the actions
        # at the right end of the row, where they sat before the field stretched.
        row.addStretch(1)
        trailing = QWidget()
        actions = QHBoxLayout(trailing)
        actions.setContentsMargins(0, 0, 0, 0)
        actions.setSpacing(8)
        actions.addStretch(1)
        self._copy_log_button = QPushButton("Copy log")
        apply_button_role(self._copy_log_button, "secondary")
        self._copy_log_button.setToolTip("Copy the lines shown here to the clipboard")
        self._copy_log_button.setEnabled(False)
        self._copy_log_button.clicked.connect(self._copy_log)
        actions.addWidget(self._copy_log_button)
        self._save_log_button = QPushButton("Save log…")
        apply_button_role(self._save_log_button, "secondary")
        self._save_log_button.setToolTip(
            "Save the whole log to a text file — including the lines the filters are hiding"
        )
        self._save_log_button.setEnabled(False)
        self._save_log_button.clicked.connect(self._save_log)
        actions.addWidget(self._save_log_button)
        bar = TwoRowBar(leading, trailing, spacing=8)
        bar.set_compact(self._review_compact)
        self._log_toolbar_bar = bar
        holder = QHBoxLayout()
        holder.setContentsMargins(0, 0, 0, 0)
        holder.addWidget(bar)
        return holder

    def _apply_preset(self: Any, value: int) -> None:
        """Write a preset's strictness into the slider without selecting Custom."""
        self._selecting_preset = True
        try:
            self.strictness_slider.setValue(value)
        finally:
            self._selecting_preset = False

    def _on_strictness_changed(self: Any, _value: int) -> None:
        """A moved slider is a custom setting, not a preset selection."""
        if self._selecting_preset:
            return
        self._custom_radio.setChecked(True)

    def _sync_profile_radio(self: Any) -> None:
        """Check the profile radio matching the strictness slider value."""
        value = self.strictness_slider.value()
        radio = self._profile_radios.get(value)
        (radio or self._custom_radio).setChecked(True)
        self.strictness_value.setText(f"{value}%")

    def _set_custom_area_active(self: Any, active: bool) -> None:
        """Hand the custom strictness area to the user only while Custom is picked.

        A preset owns the strictness value, so the area reads as a preview:
        its controls stop responding and the whole panel dims. Length
        difference limit sits in its own section and is never dimmed by this.
        Disabling the frame alone greyed only the slider, whose style reacts
        to the disabled state, while the labels kept their own colours.
        """
        self._custom_panel.setEnabled(active)
        self._custom_veil.setOpacity(1.0 if active else 0.45)

    def _set_folder_row(self: Any, row: int, path: str, *, recursive: bool, excluded: bool) -> None:
        kind = QTableWidgetItem("Excluded" if excluded else "Scan folder")
        kind.setFlags(kind.flags() & ~Qt.ItemFlag.ItemIsEditable)
        kind.setToolTip(
            "Excluded folder — skipped while scanning"
            if excluded
            else "Scan folder — files here are indexed and reviewed"
        )
        folder = QTableWidgetItem(str(Path(path)))
        # The column elides; without the tooltip a truncated path is
        # unrecoverable — the user cannot tell which folder a row is
        folder.setToolTip(str(Path(path)))
        shown = str(Path(path))
        if excluded:
            sub = QTableWidgetItem()
            sub.setFlags(
                sub.flags() & ~Qt.ItemFlag.ItemIsEditable & ~Qt.ItemFlag.ItemIsUserCheckable
            )
            sub.setData(Qt.ItemDataRole.AccessibleTextRole, "Subfolders not applicable")
            sub.setData(
                Qt.ItemDataRole.UserRole,
                Qt.CheckState.Checked.value if recursive else Qt.CheckState.Unchecked.value,
            )
        else:
            sub = QTableWidgetItem()
            sub.setFlags(sub.flags() & ~Qt.ItemFlag.ItemIsEditable)
            state = Qt.CheckState.Checked if recursive else Qt.CheckState.Unchecked
            sub.setCheckState(state)
            sub.setData(Qt.ItemDataRole.UserRole, state.value)
            sub.setData(Qt.ItemDataRole.AccessibleTextRole, "Include subfolders")
        # A check cell has no text to announce; its name says what is
        # checked and the row's folder says which row.
        sub.setData(Qt.ItemDataRole.AccessibleDescriptionRole, shown)
        excl = QTableWidgetItem()
        excl.setFlags(excl.flags() & ~Qt.ItemFlag.ItemIsEditable)
        excl.setCheckState(Qt.CheckState.Checked if excluded else Qt.CheckState.Unchecked)
        excl.setData(Qt.ItemDataRole.AccessibleTextRole, "Skip this folder")
        excl.setData(Qt.ItemDataRole.AccessibleDescriptionRole, shown)
        self.folders_table.setItem(row, self._COL_KIND, kind)
        self.folders_table.setItem(row, self._COL_PATH, folder)
        self.folders_table.setItem(row, self._COL_SUB, sub)
        self.folders_table.setItem(row, self._COL_EXCL, excl)
        self._set_delete_cell(row, shown)
        self.folders_table.setRowHeight(row, 26)
        self._style_folder_row(row)

    def _set_delete_cell(self: Any, row: int, what: str) -> None:
        """The row's own remove action, painted by DeleteCellDelegate."""
        cell = QTableWidgetItem()
        cell.setFlags(cell.flags() & ~Qt.ItemFlag.ItemIsEditable)
        cell.setToolTip(f"Remove {what} from the list")
        # A drawn cross has no text; the roles name it for a screen reader
        cell.setData(Qt.ItemDataRole.AccessibleTextRole, "Remove from list")
        cell.setData(Qt.ItemDataRole.AccessibleDescriptionRole, what)
        self.folders_table.setItem(row, self._COL_DEL, cell)

    def _set_pattern_row(self: Any, row: int, pattern: str) -> None:
        """Name-pattern row — the chip and the kind, nothing else to toggle."""
        kind = QTableWidgetItem("Pattern")
        kind.setFlags(kind.flags() & ~Qt.ItemFlag.ItemIsEditable)
        kind.setToolTip("Name pattern — matching files and folders are skipped")
        item = QTableWidgetItem(pattern)
        item.setData(Qt.ItemDataRole.UserRole, "pattern")
        # The chip elides a long pattern; the tooltip carries the whole one
        item.setToolTip(f"{pattern}\nName pattern — matching files and folders are skipped.")
        # Empty placeholders: the toggles do not apply to a pattern (it
        # excludes by definition), and a dash or "Always" said it twice more
        sub = QTableWidgetItem()
        sub.setFlags(sub.flags() & ~Qt.ItemFlag.ItemIsEditable & ~Qt.ItemFlag.ItemIsUserCheckable)
        excl = QTableWidgetItem()
        excl.setFlags(excl.flags() & ~Qt.ItemFlag.ItemIsEditable & ~Qt.ItemFlag.ItemIsUserCheckable)
        self.folders_table.setItem(row, self._COL_KIND, kind)
        self.folders_table.setItem(row, self._COL_PATH, item)
        self.folders_table.setItem(row, self._COL_SUB, sub)
        self.folders_table.setItem(row, self._COL_EXCL, excl)
        self._set_delete_cell(row, pattern)
        self.folders_table.setRowHeight(row, 26)
        self._style_folder_row(row)

    def _row_is_pattern(self: Any, row: int) -> bool:
        item = self.folders_table.item(row, self._COL_PATH)
        return bool(item and item.data(Qt.ItemDataRole.UserRole) == "pattern")

    def _style_folder_row(self: Any, row: int) -> None:
        """Grey excluded rows, disable their subfolder checkbox, sync the kind."""
        if self._row_is_pattern(row):
            # Pattern rows carry no toggles — restyling would turn the
            # "not applicable" dash back into a checkbox
            return
        excl = self.folders_table.item(row, self._COL_EXCL)
        excluded = bool(excl and excl.checkState() == Qt.CheckState.Checked)
        # Skip is what makes a row an exclusion, so the kind follows it live:
        # the label used to keep whatever the row was born as
        kind = self.folders_table.item(row, self._COL_KIND)
        if kind is not None:
            text = "Excluded" if excluded else "Scan folder"
            if kind.text() != text:
                kind.setText(text)
            kind.setToolTip(
                "Excluded folder — skipped while scanning"
                if excluded
                else "Scan folder — files here are indexed and reviewed"
            )
        folder = self.folders_table.item(row, self._COL_PATH)
        sub = self.folders_table.item(row, self._COL_SUB)
        if folder:
            font = folder.font()
            font.setItalic(excluded)
            folder.setFont(font)
            folder.setForeground(QColor(token("text_muted")) if excluded else QColor(token("text")))
        if sub:
            if excluded:
                saved = sub.data(Qt.ItemDataRole.UserRole)
                if saved is None:
                    current = sub.data(Qt.ItemDataRole.CheckStateRole)
                    sub.setData(
                        Qt.ItemDataRole.UserRole,
                        Qt.CheckState.Checked.value
                        if current in (Qt.CheckState.Checked, Qt.CheckState.Checked.value)
                        else Qt.CheckState.Unchecked.value,
                    )
                sub.setFlags(sub.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
                # Clear the role, not just the state: a leftover check state
                # makes the platform delegate paint a checkbox in the cell.
                # The cell stays blank — a dash was an "inactive control"
                # that still read as something to click.
                sub.setData(Qt.ItemDataRole.CheckStateRole, None)
                sub.setText("")
                sub.setData(Qt.ItemDataRole.AccessibleTextRole, "Subfolders not applicable")
            else:
                sub.setText("")
                sub.setData(Qt.ItemDataRole.ForegroundRole, None)
                sub.setFlags(sub.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                saved = sub.data(Qt.ItemDataRole.UserRole)
                restored = (
                    saved
                    if saved in (Qt.CheckState.Checked.value, Qt.CheckState.Unchecked.value)
                    else Qt.CheckState.Checked.value
                )
                sub.setCheckState(Qt.CheckState(restored))
                sub.setData(Qt.ItemDataRole.AccessibleTextRole, "Include subfolders")

    def _on_folder_item_changed(self: Any, item: QTableWidgetItem) -> None:
        if item.column() == self._COL_KIND:
            # The kind mirrors the Skip cell; its repaint is not a setting
            return
        if item.column() == self._COL_SUB:
            item.setData(Qt.ItemDataRole.UserRole, item.checkState().value)
        if item.column() == self._COL_EXCL:
            self._style_folder_row(item.row())
        self._autosave_settings()

    def _on_folder_cell_clicked(self: Any, row: int, column: int) -> None:
        # Selection is off, so Delete needs its own memory of where the user
        # was: the row clicked last is the row the key removes.
        self._last_folder_row = row
        if column == self._COL_DEL:
            self._remove_folder_row(row)

    def _append_folder_row(self: Any, path: str, *, excluded: bool) -> bool:
        # Compare and show the native form so a dropped row and a browsed
        # row of the same folder do not read as two different paths
        shown = str(Path(path))
        existing = {
            item.text()
            for r in range(self.folders_table.rowCount())
            if (item := self.folders_table.item(r, self._COL_PATH)) is not None
        }
        if shown in existing:
            return False
        row = self.folders_table.rowCount()
        self.folders_table.insertRow(row)
        self._set_folder_row(row, shown, recursive=True, excluded=excluded)
        self._resize_folders_table()
        self._refresh_folders_hint()
        return True

    def _refresh_folders_hint(self: Any) -> None:
        """Show the empty-list hint only while there is nothing to list."""
        hint = getattr(self, "_folders_hint", None)
        if hint is not None:
            hint.setVisible(self.folders_table.rowCount() == 0)

    def _add_root_paths(self: Any, paths: list[str]) -> None:
        """Add dropped folders as scan roots, skipping duplicates."""
        self._loading_settings = True
        added = False
        duplicates: list[str] = []
        for path in paths:
            if self._append_folder_row(path, excluded=False):
                added = True
            else:
                duplicates.append(path)
        self._loading_settings = False
        if added:
            self._save_settings(quiet=True)
        if duplicates:
            self._show_duplicate_message(duplicates)

    def _add_root_row(self: Any) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Choose folder to scan", _picker_start_directory(self._last_picker_dir)
        )
        if not path:
            return
        self._last_picker_dir = path
        self._loading_settings = True
        added = self._append_folder_row(path, excluded=False)
        self._loading_settings = False
        if not added:
            self._show_duplicate_message([path])
            return
        self._save_settings(quiet=True)

    def _remove_folder_row(self: Any, row: int) -> None:
        """Remove one row from its own X; the save follows the list."""
        if not 0 <= row < self.folders_table.rowCount():
            return
        self._last_folder_row = -1
        self.folders_table.removeRow(row)
        self._resize_folders_table()
        self._refresh_folders_hint()
        self._save_settings(quiet=True)

    def _remove_selected_folder_rows(self: Any) -> None:
        """Delete-key path: remove the row clicked last.

        The table no longer selects rows, so ``selectedIndexes`` and
        ``currentRow`` normally come back empty; the click handler keeps
        the row for this key.
        """
        rows = sorted({i.row() for i in self.folders_table.selectedIndexes()}, reverse=True)
        if not rows and self.folders_table.currentRow() >= 0:
            rows = [self.folders_table.currentRow()]
        if not rows and 0 <= self._last_folder_row < self.folders_table.rowCount():
            rows = [self._last_folder_row]
        if not rows:
            return
        self._last_folder_row = -1
        for row in rows:
            self.folders_table.removeRow(row)
        self._resize_folders_table()
        self._refresh_folders_hint()
        self._save_settings(quiet=True)

    def _add_exclude_row(self: Any) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Choose folder to exclude", _picker_start_directory(self._last_picker_dir)
        )
        if path:
            self._last_picker_dir = path
            self._add_exclude_paths([path])

    def _add_exclude_paths(self: Any, paths: list[str]) -> None:
        """Add excluded folders — stored as 'dir/*' exclude_patterns."""
        self._loading_settings = True
        added = False
        duplicates: list[str] = []
        for path in paths:
            if self._append_folder_row(path, excluded=True):
                added = True
            else:
                duplicates.append(path)
        self._loading_settings = False
        if added:
            self._save_settings(quiet=True)
        if duplicates:
            self._show_duplicate_message(duplicates)

    def _add_pattern_row(self: Any) -> None:
        pattern, ok = QInputDialog.getText(
            self,
            "Exclude pattern",
            "Pattern matching file or folder names to skip\n(e.g. *.tmp, *_sample.*):",
        )
        pattern = pattern.strip()
        if not ok or not pattern:
            return
        existing = {
            item.text()
            for r in range(self.folders_table.rowCount())
            if (item := self.folders_table.item(r, self._COL_PATH)) is not None
        }
        if pattern in existing:
            # A duplicate used to be dropped without a word, so the dialog
            # closed and nothing in the list changed
            self._show_duplicate_message([pattern])
            return
        self._loading_settings = True
        row = self.folders_table.rowCount()
        self.folders_table.insertRow(row)
        self._set_pattern_row(row, pattern)
        self._resize_folders_table()
        self._loading_settings = False
        self._save_settings(quiet=True)

    def _show_duplicate_message(self: Any, paths: list[str]) -> None:
        """Say that an add did nothing because the entry is already listed."""
        shown = ", ".join(Path(p).name or p for p in paths)
        message = (
            f"Already listed: {shown}"
            if len(paths) == 1
            else f"{_count(len(paths), 'folder')} already listed: {shown}"
        )
        self._show_status_message(message, 5000)

    def _autosave_settings(self: Any) -> None:
        if self._loading_settings:
            return
        self._save_settings(quiet=True)

    def _save_settings(self: Any, quiet: bool = False) -> None:
        roots = []
        folder_patterns = []
        name_patterns = []
        for row in range(self.folders_table.rowCount()):
            path_item = self.folders_table.item(row, self._COL_PATH)
            excl_item = self.folders_table.item(row, self._COL_EXCL)
            path = path_item.text().strip() if path_item else ""
            if not path:
                continue
            if self._row_is_pattern(row):
                name_patterns.append(path)
                continue
            if excl_item and excl_item.checkState() == Qt.CheckState.Checked:
                # Stored in the config's forward-slash form regardless of
                # the native display form the row uses
                folder_patterns.append(f"{Path(path).as_posix().rstrip('/')}/*")
                continue
            chk_item = self.folders_table.item(row, self._COL_SUB)
            recursive = chk_item.checkState() == Qt.CheckState.Checked if chk_item else True
            # The root is stored exactly as the row shows it, so the list
            # and the config cannot disagree about the same folder
            roots.append(RootConfig(path=path, recursive=recursive))
        self._non_dir_patterns = name_patterns
        exclude_patterns = name_patterns + folder_patterns
        strictness = self.strictness_slider.value()
        matching = self.config.matching
        if strictness != matching.strictness:
            # Slider moved: derive all thresholds from it. When untouched,
            # leave hand-tuned [matching] values alone
            matching = replace(matching, strictness=strictness, **_strictness_fields(strictness))
        # The duration slider is a setting for the next scan: the matcher
        # skips pairs beyond it instead of comparing them. [reporting] keeps
        # a mirror because the loader mirrors them on read (see loader.py).
        min_duration_ratio = self.duration_slider.value() / 100.0
        matching = replace(matching, min_duration_ratio=min_duration_ratio)
        min_spin = getattr(self, "_min_size_spin", None)
        max_spin = getattr(self, "_max_size_spin", None)
        include_edit = getattr(self, "_include_path_edit", None)
        min_size_bytes = (
            min_spin.value() * 1024 * 1024 if min_spin is not None else self.config.min_size_bytes
        )
        max_size_bytes = (
            max_spin.value() * 1024 * 1024 if max_spin is not None else self.config.max_size_bytes
        )
        include_path_contains = (
            include_edit.text().strip()
            if include_edit is not None
            else self.config.include_path_contains
        )
        try:
            new_config = replace(
                self.config,
                roots=roots,
                exclude_patterns=exclude_patterns,
                min_size_bytes=min_size_bytes,
                max_size_bytes=max_size_bytes,
                include_path_contains=include_path_contains,
                matching=matching,
                reporting=replace(
                    self.config.reporting,
                    review_min_duration_ratio=min_duration_ratio,
                ),
                logging=self.config.logging,
            )
            save_config(new_config, self.config_path)
        except (OSError, ValueError) as e:
            if quiet:
                self._show_status_message(f"Settings not saved: {e}", 5000)
            else:
                QMessageBox.warning(self, "Save failed", str(e))
            return
        old_keys = {get_path_key(r.path) for r in self.config.roots}
        new_keys = {get_path_key(r.path) for r in roots}
        self.config = new_config
        if old_keys != new_keys:
            # Root changes affect which files appear in the review tabs
            self.reload_data()
        self._sync_scan_controls()
        if quiet:
            self._show_status_message("Settings saved.", 3000)
        else:
            QMessageBox.information(
                self,
                "Saved",
                f"Settings saved to {self.config_path}\nThey take effect on the next scan.",
            )

    def _folder_buttons_width(self: Any, *, wrapped: bool) -> int:
        widths: list[int] = [button.minimumSizeHint().width() for button in self._folder_buttons]
        spacing: int = self._folder_button_grid.horizontalSpacing()
        if wrapped:
            return max(widths[0] + spacing + widths[1], widths[2])
        return sum(widths) + spacing * (len(widths) - 1)

    def _layout_folder_buttons(self: Any, *, wrapped: bool) -> None:
        grid = self._folder_button_grid
        add, add_excl, add_pat = self._folder_buttons
        for button in self._folder_buttons:
            grid.removeWidget(button)
        if wrapped:
            grid.addWidget(add, 0, 0)
            grid.addWidget(add_excl, 0, 1)
            grid.addWidget(add_pat, 1, 0, 1, 2, Qt.AlignmentFlag.AlignLeft)
        else:
            grid.addWidget(add, 0, 0)
            grid.addWidget(add_excl, 0, 1)
            grid.addWidget(add_pat, 0, 2)
        for column in range(3):
            grid.setColumnStretch(column, 0)
        grid.setColumnStretch(3, 1)
        self._folder_buttons_wrapped = wrapped

    def _update_folder_button_wrap(self: Any, compact: bool, home: QGridLayout, left: Card) -> None:
        scroll = getattr(self, "_scan_scroll", None)
        if scroll is None or not hasattr(self, "_folder_buttons"):
            return
        page = scroll.widget()
        page_layout = page.layout() if page is not None else None
        page_margins = page_layout.contentsMargins() if page_layout is not None else None
        horizontal = page_margins.left() + page_margins.right() if page_margins is not None else 0
        content_width = max(scroll.viewport().width() - horizontal, 0)
        if compact:
            card_width = content_width
        else:
            spacing = max(home.horizontalSpacing(), 0)
            card_width = (content_width - spacing) * 3 // 5
        body_margins = left.body.contentsMargins()
        available = card_width - body_margins.left() - body_margins.right() - 2
        wrapped = self._folder_buttons_width(wrapped=False) > available
        if wrapped != getattr(self, "_folder_buttons_wrapped", False):
            self._layout_folder_buttons(wrapped=wrapped)

    def _update_scan_layout(self: Any) -> None:
        """Stack the Scan cards only when they cannot share one row."""
        home = getattr(self, "_scan_home", None)
        left = getattr(self, "_scan_left_card", None)
        right = getattr(self, "_scan_right_card", None)
        tab = getattr(self, "_scan_tab", None)
        if home is None or left is None or right is None or tab is None:
            return
        margins = home.contentsMargins()
        left_min = left.minimumSizeHint().width()
        if getattr(self, "_folder_buttons_wrapped", False):
            left_min += self._folder_buttons_width(wrapped=False) - self._folder_buttons_width(
                wrapped=True
            )
        needed = (
            left_min
            + right.minimumSizeHint().width()
            + max(home.horizontalSpacing(), 0)
            + margins.left()
            + margins.right()
        )
        compact = tab.width() < needed
        self._update_folder_button_wrap(compact, home, left)
        if compact == getattr(self, "_scan_compact", None):
            return
        self._scan_compact = compact
        home.removeWidget(left)
        home.removeWidget(right)
        if compact:
            home.addWidget(left, 0, 0, 1, 2)
            home.addWidget(right, 1, 0, 1, 2)
            home.setColumnStretch(0, 1)
            home.setColumnStretch(1, 0)
            home.setRowStretch(0, 1)
            home.setRowStretch(1, 1)
        else:
            home.addWidget(left, 0, 0)
            home.addWidget(right, 0, 1)
            home.setColumnStretch(0, 3)
            home.setColumnStretch(1, 2)
            home.setRowStretch(0, 1)
            home.setRowStretch(1, 0)
