"""Small Qt helpers shared by the GUI dialogs and cards."""

import subprocess
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import QStandardPaths, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QLayout, QMessageBox, QWidget

from akin_video_finder.gui.theme import apply_button_role


def _release_dialog(widget: Any) -> None:
    """Schedule a dialog for deletion when it supports it (test doubles may not)."""
    delete_later = getattr(widget, "deleteLater", None)
    if delete_later is not None:
        delete_later()


def _destructive_confirm(
    parent: QWidget | None,
    title: str,
    text: str,
    accept_label: str,
    informative: str | None = None,
) -> bool:
    """Ask before a destructive action with a named danger button."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setWindowTitle(title)
    box.setText(text)
    if informative:
        box.setInformativeText(informative)
    accept = box.addButton(accept_label, QMessageBox.ButtonRole.AcceptRole)
    apply_button_role(accept, "danger")
    cancel = box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(cancel)
    box.setEscapeButton(cancel)
    box.exec()
    return box.clickedButton() is accept


def _completion_message(
    parent: QWidget | None,
    title: str,
    summary: str,
    informative: str = "",
    details: str = "",
) -> None:
    """Report a finished file action without clipping its title or context."""
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Information)
    box.setWindowTitle(title)
    box.setText(summary)
    if informative:
        box.setInformativeText(informative)
    if details:
        box.setDetailedText(details)
    box.setMinimumWidth(440)
    box.addButton(QMessageBox.StandardButton.Ok)
    box.exec()


def _picker_start_directory(remembered: str | None) -> str:
    """Start a folder picker at the last folder, Videos, or the home folder."""
    if remembered and Path(remembered).is_dir():
        return remembered
    videos = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.MoviesLocation)
    if videos and Path(videos).is_dir():
        return videos
    return str(Path.home())


def _clear_layout(layout: QLayout) -> None:
    """Remove every item from a layout, nested layouts included.

    ``takeAt`` hands back a layout item, and for a nested row it wraps another
    layout rather than a widget — ``item.widget()`` is None there, so a
    one-level loop left the header row and the note cards parented to the
    dialog and still painting after the body was rebuilt. Detaching the widget
    immediately (rather than only calling ``deleteLater``) is what stops it
    from being drawn until the event loop catches up.
    """
    while (item := layout.takeAt(0)) is not None:
        widget = item.widget()
        if widget is not None:
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            _clear_layout(child)
            child.deleteLater()


def _reveal_in_explorer(path: Path) -> bool:
    """Reveal a file in Explorer (its folder when it is gone); True if opened.

    The command line is built by hand on Windows because explorer parses its
    own: ``explorer /select,"C:\\dir\\a b.mp4"`` is one switch glued to one
    quoted path, while the argv form ``["explorer", "/select,", "C:\\dir\\a
    b.mp4"]`` gets quoted *around the switch too* — explorer then reads a
    quoted file name, fails to find it, and opens Documents. The log-row
    reveal used the argv form, so a double-click on a per-file failure did
    nothing; both callers share this helper now.
    """
    if sys.platform == "win32":
        if path.is_file():
            subprocess.Popen(f'explorer /select,"{path}"')
            return True
        folder = path if path.is_dir() else path.parent
        if folder.is_dir():
            subprocess.Popen(["explorer", str(folder)])
            return True
        return False
    folder = path.parent if path.is_file() else (path if path.is_dir() else path.parent)
    if folder.is_dir():
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))
        return True
    return False
