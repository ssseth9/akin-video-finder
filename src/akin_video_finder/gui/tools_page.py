"""Tools tab and FFmpeg repair actions."""

from __future__ import annotations

import contextlib
import logging
from dataclasses import replace
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder.application.maintenance import CleanupService
from akin_video_finder.configuration.loader import save_config, save_tool_paths
from akin_video_finder.configuration.models import ActionsConfig, AppearanceConfig
from akin_video_finder.gui.dialogs import AppearanceDialog, ProtectedFoldersDialog
from akin_video_finder.gui.formatting import _count
from akin_video_finder.gui.icons import icon as ui_icon
from akin_video_finder.gui.layouts import ToolsActionGrid
from akin_video_finder.gui.startup import _apply_appearance
from akin_video_finder.gui.theme import apply_button_role, font_px, token
from akin_video_finder.gui.tool_setup import (
    VideoToolSetupDialog,
    ffmpeg_download_status,
    locate_tool_pair,
    open_ffmpeg_download,
)
from akin_video_finder.gui.ui_utils import _release_dialog
from akin_video_finder.gui.widgets import (
    Badge,
    Card,
    CountChip,
    PageHeader,
    WrappedLabel,
)
from akin_video_finder.gui.window_state import WindowStateMixin
from akin_video_finder.infrastructure.video_tools import (
    VideoToolHealth,
    check_video_tools,
    discover_video_tools,
    validate_tool,
    winget_executable,
)

logger = logging.getLogger(__name__)


class _ToolsPageMixin(WindowStateMixin):
    """Tools tab and FFmpeg repair actions."""

    def _build_settings_tab(self: Any) -> QWidget:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        # The Tools page is a scroll area like the Scan page. Its six action
        # cards can be taller than a short window; as a plain widget they
        # claimed that height and pushed the global bottom strip down under
        # the taskbar. The strip now keeps its place and Tools scrolls.
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        page = QWidget()
        page_layout = QVBoxLayout(page)
        page_layout.setContentsMargins(24, 18, 24, 18)
        page_layout.setSpacing(16)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(
            PageHeader(
                "Tools",
                "Reports, hidden matches, and database maintenance.",
            )
        )

        buttons: list[QPushButton] = []

        def action_card(
            icon_name: str,
            title: str,
            description: str,
            button_text: str,
            role: str,
            callback: Any,
            title_extra: QWidget | None = None,
            capture: dict[str, Any] | None = None,
        ) -> Card:
            card = Card(padding=14, spacing=8)
            head = QHBoxLayout()
            head.setSpacing(12)
            icon_label = QLabel()
            icon_label.setPixmap(ui_icon(icon_name, token("text_muted"), 24).pixmap(24, 24))
            icon_label.setAlignment(Qt.AlignmentFlag.AlignTop)
            head.addWidget(icon_label)
            text = QVBoxLayout()
            text.setSpacing(2)
            title_row = QHBoxLayout()
            title_row.setSpacing(8)
            title_label = QLabel(title)
            title_label.setFont(font_px(13, 600))
            title_label.setStyleSheet(f"color:{token('text')}")
            title_row.addWidget(title_label)
            if title_extra is not None:
                title_row.addWidget(title_extra)
            title_row.addStretch(1)
            text.addLayout(title_row)
            description_label = WrappedLabel(description)
            description_label.setFont(font_px(11, 400))
            description_label.setStyleSheet(f"color:{token('text_muted')}")
            text.addWidget(description_label)
            head.addLayout(text, 1)
            card.body.addLayout(head)
            # The action goes under the text: side by side, three columns
            # cannot fit the icon, a wrapped description and the button.
            # The stretch is what lines the buttons up across a row.
            card.body.addStretch(1)
            actions = QHBoxLayout()
            actions.addStretch(1)
            button = QPushButton(button_text)
            apply_button_role(button, role)
            buttons.append(button)
            button.clicked.connect(callback)
            actions.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
            card.body.addLayout(actions)
            if capture is not None:
                capture["description"] = description_label
                capture["button"] = button
            return card

        cards: list[QWidget] = []
        self._tools_video_capture: dict[str, Any] = {}
        self._tools_video_badge = Badge("Checking", "neutral")
        cards.append(
            action_card(
                "play",
                "Video tools",
                "Checking FFmpeg and FFprobe…",
                "Manage…",
                "secondary",
                lambda: self._show_tool_setup_dialog(),
                title_extra=self._tools_video_badge,
                capture=self._tools_video_capture,
            )
        )
        cards.append(
            action_card(
                "export",
                "Export report",
                "Save the latest scan as JSON or CSV for a spreadsheet or archive.",
                "Export report…",
                "secondary",
                self._export_report,
            )
        )
        self._hidden_count_chip = CountChip(len(getattr(self, "dismissed", ())))
        cards.append(
            action_card(
                "eye",
                "Hidden matches",
                "Review matches you've hidden and show them again — kept "
                "duplicates and false positives are named. Nothing is deleted "
                "from disk.",
                "Review matches…",
                "secondary",
                self._show_hidden_pairs_dialog,
                title_extra=self._hidden_count_chip,
            )
        )
        self._protected_count_chip = CountChip(len(self.config.actions.protected_paths))
        cards.append(
            action_card(
                "shield",
                "Protected folders",
                "Folders that may be scanned but never moved or deleted by actions.",
                "Edit…",
                "secondary",
                self._edit_protected_folders,
                title_extra=self._protected_count_chip,
            )
        )
        self._removed_count_chip = CountChip(self.repository.get_deleted_content_count())
        self._tools_removed_capture: dict[str, Any] = {}
        cards.append(
            action_card(
                "trash",
                "Removed-content memory",
                "Remember the content of files you removed, so a re-download is "
                "recognised even under a new name. Clearing this forgets the memory; "
                "no files are touched.",
                "Clear…",
                "secondary",
                self._clear_deleted_content,
                title_extra=self._removed_count_chip,
                capture=self._tools_removed_capture,
            )
        )
        cards.append(
            action_card(
                "eye",
                "Appearance",
                "Theme, contrast, and reduced motion apply immediately. "
                "Interface scale applies on the next start.",
                "Edit…",
                "secondary",
                self._edit_appearance,
            )
        )
        cards.append(
            action_card(
                "trash",
                "Clean up records",
                "Remove database entries for files that no longer exist. No files are touched.",
                "Clean up…",
                "danger",
                self._cleanup_records,
            )
        )
        self._tools_grid = ToolsActionGrid()
        for card in cards:
            self._tools_grid.add_card(card)
        layout.addWidget(self._tools_grid)
        # One width for every action: the cards are identical, so a narrow
        # button on one card read as a different weight of action. The
        # longest label decides it, and every label fits.
        button_width = max(button.sizeHint().width() for button in buttons)
        for button in buttons:
            button.setFixedWidth(button_width)
        layout.addStretch(1)
        page_layout.addWidget(content, 1)
        page_layout.addStretch(1)
        scroll.setWidget(page)
        outer.addWidget(scroll)
        return tab

    def _update_tools_counts(self: Any) -> None:
        chip = getattr(self, "_hidden_count_chip", None)
        if chip is not None:
            chip.set_count(len(getattr(self, "dismissed", ())))
        protected_chip = getattr(self, "_protected_count_chip", None)
        if protected_chip is not None:
            protected_chip.set_count(len(self.config.actions.protected_paths))
        removed_count = self.repository.get_deleted_content_count()
        removed_chip = getattr(self, "_removed_count_chip", None)
        if removed_chip is not None:
            removed_chip.set_count(removed_count)
        clear_button = getattr(self, "_tools_removed_capture", {}).get("button")
        if clear_button is not None:
            clear_button.setEnabled(removed_count > 0)

    def _clear_deleted_content(self: Any) -> None:
        """Forget which contents were removed; no file action is involved."""
        answer = QMessageBox.question(
            self,
            "Forget removed-content memory",
            "Stop recognising re-downloads of previously removed files?\n\n"
            "This only clears the memory. It does not touch any file on disk.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.repository.clear_deleted_content()
        self.repository.commit()
        self._update_tools_counts()
        self.reload_data()
        self._show_status_message("Removed-content memory cleared.", 3000)

    def _edit_appearance(self: Any) -> None:
        dialog = AppearanceDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            _release_dialog(dialog)
            return
        old = self.config.appearance
        new_appearance = AppearanceConfig(**dialog.values)
        _release_dialog(dialog)
        theme_changed = new_appearance.theme != old.theme
        contrast_changed = new_appearance.high_contrast != old.high_contrast
        scale_changed = new_appearance.scale != old.scale
        try:
            new_config = replace(self.config, appearance=new_appearance)
            save_config(new_config, self.config_path)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Save failed", str(e))
            return
        self.config = new_config
        if theme_changed or contrast_changed:
            if self._is_busy():
                self._pending_appearance = (new_config, scale_changed)
                self._show_status_message(
                    "Appearance saved. It will apply when this scan finishes.", 6000
                )
            else:
                self._apply_new_appearance(new_config, scale_changed)
            return
        # Only motion and/or scale changed. Motion is a QApplication
        # attribute, so it can follow the same path; scale cannot, because
        # QT_SCALE_FACTOR is read before QApplication exists.
        app_instance = QApplication.instance()
        if isinstance(app_instance, QApplication):
            _apply_appearance(app_instance, new_config)
        if scale_changed:
            self._show_status_message(
                "Appearance saved. Interface scale applies on the next start.", 5000
            )
        else:
            self._show_status_message("Appearance updated.", 3000)

    def _edit_protected_folders(self: Any) -> None:
        dialog = ProtectedFoldersDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            _release_dialog(dialog)
            return
        new_config = replace(
            self.config,
            actions=ActionsConfig(protected_paths=dialog.paths),
        )
        _release_dialog(dialog)
        try:
            save_config(new_config, self.config_path)
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Save failed", str(e))
            return
        self.config = new_config
        self._update_tools_counts()
        self._show_status_message("Protected folders saved.", 3000)

    def _cleanup_records(self: Any) -> None:
        """Offer to delete rows whose file is no longer on disk.

        The inventory is keyed by path, so a file deleted outside the app
        leaves a row behind that no scan ever revisits. Whether a row is
        dead is a question only the filesystem can answer — a scan's
        "missing" flag also covers files an exclude pattern hides — so the
        check runs here, when the user asks, and a root that is not
        available is skipped instead of emptied.
        """
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            plan = CleanupService(self.repository).plan()
        except Exception as e:
            QApplication.restoreOverrideCursor()
            QMessageBox.critical(self, "Clean up failed", str(e))
            return
        QApplication.restoreOverrideCursor()

        lines = [
            f"Checked {_count(plan.examined, 'stored path')} against the disk.",
            f"Still on disk: {plan.on_disk:,}.",
        ]
        if plan.app_action:
            lines.append(f"Kept, the app moved or deleted them: {plan.app_action:,}.")
        if plan.unavailable_roots:
            lines.append("Skipped, not available: " + ", ".join(plan.unavailable_roots))
        if not plan.candidates:
            QMessageBox.information(self, "Nothing to clean up", "\n".join(lines))
            return
        lines.append(f"Rows to remove: {plan.deletable:,} — their files are not there any more.")
        lines.append(
            "Removing them drops their cached probes, hashes, signatures and pair "
            "history. No file is touched."
        )
        answer = QMessageBox.question(
            self,
            "Clean up records",
            "\n\n".join(lines),
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            deleted = CleanupService(self.repository).apply(plan)
        except Exception as e:
            QMessageBox.critical(self, "Clean up failed", str(e))
            return
        self._log(
            f"Cleaned up {_count(deleted, 'record')}: their files are not on disk any more",
            level="summary",
        )
        self.reload_data()

    def _initial_video_tool_check(self: Any) -> None:
        if self._closing:
            return
        self._refresh_video_tools(adopt=True)

    def _missing_tool_sentence(self: Any, health: VideoToolHealth) -> str:
        missing = health.missing_kinds
        if "ffprobe" in missing and "ffmpeg" in missing:
            return (
                "FFmpeg and FFprobe are missing. Previews, video details, and scans "
                "need both tools."
            )
        if "ffprobe" in missing:
            return "FFprobe is missing. Video details and scans need FFprobe."
        if self.config.matching.enabled:
            return "FFmpeg is missing. Previews and perceptual matching need FFmpeg."
        return "FFmpeg is missing. Previews need FFmpeg."

    def _update_video_tool_ui(self: Any, health: VideoToolHealth) -> None:
        banner = getattr(self, "tool_banner", None)
        if banner is not None:
            if health.any_missing:
                text = self._missing_tool_sentence(health)
                if health.blocks_scan(self.config.matching.enabled):
                    text += " Scanning is paused until it is available."
                self._tool_banner_text.setText(text)
                badge = getattr(self, "_tool_banner_badge", None)
                if badge is not None:
                    badge.setText("Setup needed")
                    badge.set_kind("warning")
                winget_ok = winget_executable() is not None
                install = getattr(self, "_tool_banner_install", None)
                if install is not None:
                    install.setEnabled(winget_ok)
                    install.setToolTip(
                        ""
                        if winget_ok
                        else "winget is not available. Use Locate FFmpeg… or the download page."
                    )
                banner.show()
            else:
                banner.hide()
        refs = getattr(self, "_tools_video_capture", {})
        description = refs.get("description")
        if description is not None:
            description.setText(
                "FFmpeg and FFprobe are ready."
                if health.all_found
                else self._missing_tool_sentence(health)
            )
        badge = getattr(self, "_tools_video_badge", None)
        if badge is not None:
            badge.setText("Ready" if health.all_found else "Missing")
            badge.set_kind("neutral" if health.all_found else "warning")

    def _refresh_video_tools(self: Any, *, adopt: bool = False) -> VideoToolHealth:
        health = check_video_tools(self.config)
        if adopt and health.any_missing:
            discovered = discover_video_tools()
            ffmpeg_path = self.config.matching.ffmpeg_path
            ffprobe_path = self.config.ffprobe.executable_path
            changed = False
            for kind in health.missing_kinds:
                found = discovered.status_for(kind)
                if found.found and found.resolved and validate_tool(found.resolved, kind):
                    if kind == "ffmpeg":
                        ffmpeg_path = found.resolved
                    else:
                        ffprobe_path = found.resolved
                    changed = True
            if changed:
                save_error = self._set_tool_paths(ffmpeg_path, ffprobe_path)
                if save_error:
                    logger.warning("Could not save discovered tool paths: %s", save_error)
                health = check_video_tools(self.config)
        self._video_tool_health = health
        self._update_video_tool_ui(health)
        self._sync_scan_controls()
        return health

    def _set_tool_paths(self: Any, ffmpeg_path: str, ffprobe_path: str) -> str | None:
        old_ffmpeg = self.sheet_loader.ffmpeg_path
        old_ffmpeg_config = self.config.matching.ffmpeg_path
        old_ffprobe_config = self.config.ffprobe.executable_path
        self.config = replace(
            self.config,
            matching=replace(self.config.matching, ffmpeg_path=ffmpeg_path),
            ffprobe=replace(self.config.ffprobe, executable_path=ffprobe_path),
        )
        save_ffmpeg = ffmpeg_path if ffmpeg_path != old_ffmpeg_config else None
        save_ffprobe = ffprobe_path if ffprobe_path != old_ffprobe_config else None
        save_error: str | None = None
        if save_ffmpeg is not None or save_ffprobe is not None:
            try:
                save_tool_paths(
                    self.config_path,
                    ffmpeg_path=save_ffmpeg,
                    ffprobe_path=save_ffprobe,
                )
            except OSError as exc:
                save_error = str(exc)
        if ffmpeg_path != old_ffmpeg:
            self.sheet_loader.set_ffmpeg_path(ffmpeg_path)
            self._retry_previews_after_tool_fix()
        return save_error

    def _retry_previews_after_tool_fix(self: Any) -> None:
        self.sheet_loader.failed.clear()
        for cards in self.cards.values():
            for card in cards:
                with contextlib.suppress(RuntimeError):
                    card.retry_sheet()

    def _on_tool_paths_applied(self: Any, ffmpeg_path: str, ffprobe_path: str) -> None:
        save_error = self._set_tool_paths(ffmpeg_path, ffprobe_path)
        health = self._refresh_video_tools(adopt=False)
        dialog = self._tool_dialog
        if dialog is not None:
            dialog.set_health(health)
        if save_error:
            message = f"FFmpeg is ready, but the configuration could not be saved: {save_error}"
            if dialog is not None:
                dialog.set_message(message, error=True)
            self._show_status_message(message, 8000)
        elif health.all_found:
            if dialog is not None:
                dialog.set_message("FFmpeg is ready.")
            self._show_status_message("FFmpeg is ready.", 4000)

    def _show_tool_setup_dialog(self: Any, *, auto_install: bool = False) -> None:
        if self._closing:
            return
        health = self._refresh_video_tools(adopt=True)
        dialog = VideoToolSetupDialog(self, health)
        dialog.paths_applied.connect(self._on_tool_paths_applied)
        dialog.recheck_requested.connect(lambda: self._recheck_tools_from_dialog(dialog))
        self._tool_dialog = dialog
        if auto_install and health.any_missing and winget_executable() is not None:
            dialog.start_install()
        try:
            dialog.exec()
        finally:
            self._tool_dialog = None
            _release_dialog(dialog)

    def _recheck_tools_from_dialog(self: Any, dialog: VideoToolSetupDialog) -> None:
        if self._closing:
            return
        health = self._refresh_video_tools(adopt=True)
        dialog.set_health(health)
        if health.all_found:
            self._show_status_message("FFmpeg is ready.", 4000)

    def _locate_tools_from_notice(self: Any) -> None:
        if self._closing:
            return
        pair, error = locate_tool_pair(self)
        if error:
            QMessageBox.warning(self, "FFmpeg folder", error)
            return
        if pair is None:
            return
        self._on_tool_paths_applied(*pair)

    def _open_ffmpeg_download_page(self: Any) -> None:
        message, _is_error = ffmpeg_download_status(open_ffmpeg_download())
        self._show_status_message(message, 10000)
