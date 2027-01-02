"""Protected folders in the Tools page and the Actions safety path."""

import os
from dataclasses import replace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QDialog,
    QFileDialog,
    QLabel,
    QPushButton,
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.loader import load_config  # noqa: E402
from akin_video_finder.configuration.models import Config, RootConfig  # noqa: E402
from akin_video_finder.gui import (
    tools_page,  # noqa: E402
)
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture()
def window(tmp_path, qapp):
    cfg = Config(roots=[RootConfig(path=str(tmp_path))])
    cfg = replace(cfg, reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports")))
    repo = DatabaseRepository(tmp_path / "v.db")
    win = gui_app.MainWindow(cfg, repo, tmp_path / "config.toml")
    win.reload_data()
    yield win
    win._sheet_sweep.stop()
    win._sheet_sweep_idle.stop()
    win.sheet_loader.watchdog.stop()
    win.close()
    win.deleteLater()
    repo.close()


def test_dialog_adds_and_removes_folders(window, tmp_path, monkeypatch) -> None:
    folder = tmp_path / "Masters"
    folder.mkdir()
    monkeypatch.setattr(
        QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *args, **kwargs: str(folder)),
    )

    dialog = tools_page.ProtectedFoldersDialog(window)
    assert dialog._remove_button.isEnabled() is False
    assert dialog._empty_state.isHidden() is False
    assert dialog.list_widget.isHidden() is True
    dialog._add_folder()
    dialog._add_folder()

    assert dialog.paths == [str(folder)]
    assert dialog.list_widget.count() == 1
    assert dialog._empty_state.isHidden() is True
    assert dialog.list_widget.isHidden() is False
    assert dialog._remove_button.isEnabled() is False

    dialog.list_widget.setCurrentRow(0)
    assert dialog._remove_button.isEnabled() is True
    dialog._remove_selected()

    assert dialog.paths == []
    assert dialog.list_widget.count() == 0
    assert dialog._remove_button.isEnabled() is False
    assert dialog._empty_state.isHidden() is False


def test_footer_buttons_share_one_row_and_empty_body_uses_full_width(window) -> None:
    dialog = tools_page.ProtectedFoldersDialog(window)
    dialog.show()
    QApplication.processEvents()

    heading = next(
        label for label in dialog.findChildren(QLabel) if label.text() == "Protected folders"
    )
    assert heading.font().pixelSize() == 20
    buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
    footer = [buttons[text] for text in ("Add folder…", "Remove selected", "Cancel", "Save")]
    assert len({button.mapTo(dialog, QPoint(0, 0)).y() for button in footer}) == 1
    body = dialog._empty_state.body_label
    assert body.width() == dialog._empty_state.width() - 48
    assert body.height() == body.heightForWidth(body.width())
    dialog.close()


def test_folder_picker_title_and_start_directory(window, tmp_path, monkeypatch) -> None:
    folder = tmp_path / "Masters"
    folder.mkdir()
    calls = []

    def fake_picker(*args, **kwargs):
        calls.append(args)
        return str(folder)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", staticmethod(fake_picker))
    dialog = tools_page.ProtectedFoldersDialog(window)
    dialog._add_folder()

    assert calls[0][1] == "Choose folder to protect"
    assert calls[0][2]
    assert window._last_picker_dir == str(folder)


def test_save_writes_protected_paths(window, tmp_path, monkeypatch) -> None:
    folder = tmp_path / "Masters"
    folder.mkdir()

    class AcceptedDialog:
        def __init__(self, parent):
            self.paths = [str(folder)]

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr(tools_page, "ProtectedFoldersDialog", AcceptedDialog)
    window._edit_protected_folders()

    assert window.config.actions.protected_paths == [str(folder)]
    reloaded = load_config(window.config_path)
    assert reloaded.actions.protected_paths == [str(folder)]


def test_cancel_leaves_protected_paths_unchanged(window, monkeypatch) -> None:
    class RejectedDialog:
        def __init__(self, parent):
            self.paths = ["C:\\Masters"]

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr(tools_page, "ProtectedFoldersDialog", RejectedDialog)
    before = list(window.config.actions.protected_paths)
    window._edit_protected_folders()

    assert window.config.actions.protected_paths == before
