"""FFmpeg setup dialog and repair actions for the review GUI."""

from __future__ import annotations

import threading
from pathlib import Path

from PySide6.QtCore import QThread, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from akin_video_finder.gui.theme import apply_button_role, font_px, token
from akin_video_finder.gui.widgets import Card, WrappedLabel
from akin_video_finder.infrastructure.video_tools import (
    VideoToolHealth,
    discover_video_tools,
    find_tool_in_folder,
    install_ffmpeg_with_winget,
    validate_tool,
    winget_executable,
)

DOWNLOAD_URL = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
DOWNLOAD_FALLBACK_URL = "https://www.gyan.dev/ffmpeg/builds/"
_WINGET_MISSING_HINT = "winget is not available. Use Locate FFmpeg… or Download FFmpeg."


def open_ffmpeg_download() -> str | None:
    """Open the direct FFmpeg ZIP, falling back to the build page if needed.

    The fallback runs only when Windows or the browser refuses to open the
    ZIP URL. A server-side error or an offline state stays in the browser.
    Returns the URL that opened, or None when neither URL could open.
    """
    if QDesktopServices.openUrl(QUrl(DOWNLOAD_URL)):
        return DOWNLOAD_URL
    if QDesktopServices.openUrl(QUrl(DOWNLOAD_FALLBACK_URL)):
        return DOWNLOAD_FALLBACK_URL
    return None


def ffmpeg_download_status(opened: str | None) -> tuple[str, bool]:
    """Return the status message and error flag for ``open_ffmpeg_download``."""
    if opened == DOWNLOAD_URL:
        return (
            "Opened the FFmpeg download in your browser. Unzip it, then click Locate FFmpeg….",
            False,
        )
    if opened == DOWNLOAD_FALLBACK_URL:
        return (
            "Opened the FFmpeg build page in your browser. Download the release essentials "
            "build, unzip it, then click Locate FFmpeg….",
            False,
        )
    return (
        "Could not open the FFmpeg download. Open "
        + DOWNLOAD_FALLBACK_URL
        + " in your browser, then click Locate FFmpeg….",
        True,
    )


def locate_tool_pair(parent: QWidget) -> tuple[tuple[str, str] | None, str]:
    """Ask for a folder holding ffmpeg.exe and ffprobe.exe.

    Returns ``((ffmpeg_path, ffprobe_path), "")`` on success, ``(None, "")``
    when the user cancelled, or ``(None, message)`` when the folder is not a
    valid tool folder.
    """
    folder = QFileDialog.getExistingDirectory(
        parent,
        "Choose the FFmpeg bin folder",
    )
    if not folder:
        return None, ""
    folder_path = Path(folder)
    ffmpeg_path = find_tool_in_folder(folder_path, "ffmpeg")
    ffprobe_path = find_tool_in_folder(folder_path, "ffprobe")
    missing = [
        name
        for name, path in (("ffmpeg.exe", ffmpeg_path), ("ffprobe.exe", ffprobe_path))
        if not path
    ]
    if missing:
        return None, (
            "That folder is missing " + " and ".join(missing) + ". "
            "Choose the folder that holds both ffmpeg.exe and ffprobe.exe."
        )
    if not ffmpeg_path or not ffprobe_path:
        return None, ""
    if not (validate_tool(ffmpeg_path, "ffmpeg") and validate_tool(ffprobe_path, "ffprobe")):
        return None, (
            "One of the selected files did not run as FFmpeg or FFprobe. "
            "Choose a folder with working ffmpeg.exe and ffprobe.exe."
        )
    return (ffmpeg_path, ffprobe_path), ""


class WingetInstallThread(QThread):
    """Run the winget FFmpeg install without blocking the GUI thread."""

    result = Signal(bool, str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def run(self) -> None:
        ok, message = install_ffmpeg_with_winget(cancel_event=self._cancel)
        self.result.emit(ok, message)


class VideoToolSetupDialog(QDialog):
    """Explain which video tool is missing and offer repair actions."""

    paths_applied = Signal(str, str)
    recheck_requested = Signal()

    def __init__(
        self,
        parent: QWidget | None,
        health: VideoToolHealth,
    ) -> None:
        super().__init__(parent)
        self._health = health
        self._busy = False
        self._close_after_install = False
        self._install_thread: WingetInstallThread | None = None
        self.setWindowTitle("FFmpeg setup")
        self.setModal(True)
        self.setMinimumWidth(560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(10)

        title = QLabel("FFmpeg setup")
        title.setFont(font_px(15, 600))
        title.setStyleSheet(f"color:{token('text')}")
        layout.addWidget(title)

        explanation = WrappedLabel(
            "Previews, video details, and perceptual matching need FFmpeg and FFprobe. "
            "Install FFmpeg with winget, choose the folder that contains both binaries, "
            "or download FFmpeg."
        )
        explanation.setFont(font_px(12, 400))
        explanation.setStyleSheet(f"color:{token('text_muted')}")
        layout.addWidget(explanation)

        status_card = Card(padding=12, spacing=6)
        self._ffmpeg_label = WrappedLabel("")
        self._ffprobe_label = WrappedLabel("")
        for label in (self._ffmpeg_label, self._ffprobe_label):
            label.setFont(font_px(12, 400))
            label.setStyleSheet(f"color:{token('text')}")
            status_card.body.addWidget(label)
        layout.addWidget(status_card)

        self._message_label = WrappedLabel("")
        self._message_label.setFont(font_px(12, 400))
        self._message_label.setStyleSheet(f"color:{token('text_muted')}")
        layout.addWidget(self._message_label)

        self._hint_label = WrappedLabel("")
        self._hint_label.setFont(font_px(11, 400))
        self._hint_label.setStyleSheet(f"color:{token('text_muted')}")
        layout.addWidget(self._hint_label)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.install_button = QPushButton("Install FFmpeg")
        apply_button_role(self.install_button, "primary")
        self.install_button.setAccessibleName("Install FFmpeg")
        self.install_button.clicked.connect(self._on_install_clicked)
        actions.addWidget(self.install_button)

        self.locate_button = QPushButton("Locate FFmpeg…")
        apply_button_role(self.locate_button, "secondary")
        self.locate_button.setAccessibleName("Locate FFmpeg folder")
        self.locate_button.clicked.connect(self._on_locate_clicked)
        actions.addWidget(self.locate_button)

        self.download_button = QPushButton("Download FFmpeg")
        apply_button_role(self.download_button, "secondary")
        self.download_button.setAccessibleName("Download FFmpeg")
        self.download_button.clicked.connect(self._on_download_clicked)
        actions.addWidget(self.download_button)

        self.recheck_button = QPushButton("Recheck")
        apply_button_role(self.recheck_button, "ghost")
        self.recheck_button.setAccessibleName("Recheck FFmpeg and FFprobe")
        self.recheck_button.clicked.connect(self.recheck_requested.emit)
        actions.addWidget(self.recheck_button)
        actions.addStretch(1)
        layout.addLayout(actions)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        self.close_button = QPushButton("Close")
        apply_button_role(self.close_button, "secondary")
        self.close_button.setAccessibleName("Close FFmpeg setup")
        self.close_button.clicked.connect(self._on_close_clicked)
        bottom.addWidget(self.close_button)
        layout.addLayout(bottom)

        self.set_health(health)

    def set_health(self, health: VideoToolHealth) -> None:
        """Show the current status and enable the relevant actions."""
        self._health = health
        for label, status in (
            (self._ffmpeg_label, health.ffmpeg),
            (self._ffprobe_label, health.ffprobe),
        ):
            if status.found:
                label.setText(f"{status.display_name}: found at {status.resolved}")
                label.setStyleSheet(f"color:{token('success_text')}")
            else:
                label.setText(f"{status.display_name}: not found (looked for {status.configured})")
                label.setStyleSheet(f"color:{token('warning')}")
        if health.all_found:
            self._set_message("FFmpeg and FFprobe are ready.")
        self._update_buttons()

    def set_message(self, text: str, *, error: bool = False) -> None:
        """Set a short status or error message shown in the dialog."""
        self._set_message(text, error=error)

    def start_install(self) -> None:
        """Start the winget install after the dialog is visible."""
        self._on_install_clicked()

    def _set_message(self, text: str, *, error: bool = False) -> None:
        self._message_label.setText(text)
        color = token("danger") if error else token("text_muted")
        self._message_label.setStyleSheet(f"color:{color}")

    def _fail(self, text: str) -> None:
        self._set_message(text, error=True)
        self._update_buttons()

    def _update_buttons(self) -> None:
        winget_present = winget_executable() is not None
        can_install = bool(winget_present and self._health.any_missing and not self._busy)
        self.install_button.setEnabled(can_install)
        if self._health.all_found:
            self._hint_label.setText("")
            self.install_button.setToolTip("")
        elif not winget_present:
            self.install_button.setToolTip("winget is not available on this computer.")
            self._hint_label.setText(_WINGET_MISSING_HINT)
        else:
            self.install_button.setToolTip(
                "Install FFmpeg and FFprobe with winget (downloads the package)."
            )
            self._hint_label.setText("")
        for button in (self.locate_button, self.download_button, self.recheck_button):
            button.setEnabled(not self._busy)
        self.install_button.setText("Installing…" if self._busy else "Install FFmpeg")
        self.close_button.setText("Cancel install" if self._busy else "Close")

    def _on_install_clicked(self) -> None:
        if self._busy:
            return
        if winget_executable() is None:
            self._fail(_WINGET_MISSING_HINT)
            return
        self._busy = True
        self._update_buttons()
        self._set_message("Installing FFmpeg with winget. This can take a few minutes.")
        thread = WingetInstallThread(self)
        thread.result.connect(self._on_install_result)
        thread.finished.connect(thread.deleteLater)
        self._install_thread = thread
        thread.start()

    def _on_install_result(self, ok: bool, message: str) -> None:
        self._install_thread = None
        self._busy = False
        if self._close_after_install:
            self._close_after_install = False
            self.reject()
            return
        if not ok:
            text = " ".join(message.split())
            if len(text) > 500:
                text = text[:497].rstrip() + "..."
            self._fail(text or "FFmpeg installation failed.")
            return
        found = discover_video_tools()
        ffmpeg_path = found.ffmpeg.resolved
        ffprobe_path = found.ffprobe.resolved
        if not (ffmpeg_path and ffprobe_path):
            self._fail(
                "winget finished, but FFmpeg and FFprobe were not found in the usual "
                "locations. Use Locate FFmpeg… or Download FFmpeg."
            )
            return
        if not (validate_tool(ffmpeg_path, "ffmpeg") and validate_tool(ffprobe_path, "ffprobe")):
            self._fail(
                "FFmpeg was installed, but the new binaries did not run. Use Locate "
                "FFmpeg… or Download FFmpeg."
            )
            return
        self._set_message("FFmpeg is ready.")
        self._update_buttons()
        self.paths_applied.emit(ffmpeg_path, ffprobe_path)

    def _on_locate_clicked(self) -> None:
        pair, error = locate_tool_pair(self)
        if error:
            self._set_message(error, error=True)
            return
        if pair is None:
            return
        ffmpeg_path, ffprobe_path = pair
        self._set_message("FFmpeg and FFprobe found.")
        self.paths_applied.emit(ffmpeg_path, ffprobe_path)

    def _on_download_clicked(self) -> None:
        message, is_error = ffmpeg_download_status(open_ffmpeg_download())
        if is_error:
            self._fail(message)
        else:
            self._set_message(message)

    def _begin_cancel_install(self) -> bool:
        """Cancel a running install and keep the dialog alive until it ends."""
        if not (self._busy and self._install_thread is not None):
            return False
        self._close_after_install = True
        self._install_thread.cancel()
        self.close_button.setEnabled(False)
        self._set_message("Cancelling the FFmpeg installation…")
        return True

    def _on_close_clicked(self) -> None:
        if self._begin_cancel_install():
            return
        self.reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._begin_cancel_install():
            # Never destroy a QThread that is still running. Cancel and keep
            # the dialog alive until the result signal arrives.
            event.ignore()
            return
        super().closeEvent(event)
