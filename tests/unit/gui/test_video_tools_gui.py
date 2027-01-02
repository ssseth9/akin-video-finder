"""GUI behavior for missing FFmpeg/FFprobe notices and repair actions."""

from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtCore import QPoint  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,  # noqa: E402
    QLabel,
)

import akin_video_finder.gui.app as gui_app  # noqa: E402
from akin_video_finder.configuration.models import (  # noqa: E402
    Config,
    FFprobeConfig,
    MatchingConfig,
    RootConfig,
)
from akin_video_finder.gui import (
    tool_setup,  # noqa: E402
    tools_page,  # noqa: E402
)
from akin_video_finder.gui.sheet_loader import SheetLoader  # noqa: E402
from akin_video_finder.gui.tool_setup import VideoToolSetupDialog  # noqa: E402
from akin_video_finder.infrastructure import video_tools  # noqa: E402
from akin_video_finder.infrastructure.video_tools import (  # noqa: E402
    ToolStatus,
    VideoToolHealth,
)
from akin_video_finder.persistence.repository import DatabaseRepository  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def _missing_health(tmp_path: Path) -> VideoToolHealth:
    return VideoToolHealth(
        ffmpeg=ToolStatus("ffmpeg", str(tmp_path / "missing-ffmpeg.exe"), None),
        ffprobe=ToolStatus("ffprobe", str(tmp_path / "missing-ffprobe.exe"), None),
    )


def _found_health(tmp_path: Path) -> VideoToolHealth:
    ffmpeg = tmp_path / "tools" / "ffmpeg.exe"
    ffprobe = tmp_path / "tools" / "ffprobe.exe"
    ffmpeg.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg.write_bytes(b"fake")
    ffprobe.write_bytes(b"fake")
    return VideoToolHealth(
        ffmpeg=ToolStatus("ffmpeg", str(ffmpeg), str(ffmpeg)),
        ffprobe=ToolStatus("ffprobe", str(ffprobe), str(ffprobe)),
    )


def _config(tmp_path: Path, *, missing_tools: bool = True) -> Config:
    ffmpeg = tmp_path / ("missing-ffmpeg.exe" if missing_tools else "ffmpeg.exe")
    ffprobe = tmp_path / ("missing-ffprobe.exe" if missing_tools else "ffprobe.exe")
    cfg = Config(
        roots=[RootConfig(path=str(tmp_path))],
        ffprobe=FFprobeConfig(executable_path=str(ffprobe)),
        matching=MatchingConfig(ffmpeg_path=str(ffmpeg)),
    )
    return replace(
        cfg,
        reporting=replace(cfg.reporting, output_directory=str(tmp_path / "reports")),
    )


@pytest.fixture()
def window_factory(tmp_path: Path, qapp):
    created: list[tuple[gui_app.MainWindow, DatabaseRepository]] = []

    def _make(
        *,
        health: VideoToolHealth | None = None,
        config: Config | None = None,
        checker=None,
        monkeypatch=None,
    ) -> gui_app.MainWindow:
        cfg = config or _config(tmp_path)
        if checker is not None:
            assert monkeypatch is not None
            monkeypatch.setattr(tools_page, "check_video_tools", checker)
        elif health is not None:
            assert monkeypatch is not None
            monkeypatch.setattr(tools_page, "check_video_tools", lambda config=None: health)
        repo = DatabaseRepository(tmp_path / f"v{len(created)}.db")
        win = gui_app.MainWindow(cfg, repo, tmp_path / f"config{len(created)}.toml")
        created.append((win, repo))
        return win

    yield _make

    for win, repo in created:
        if win._tool_dialog is not None:
            win._tool_dialog.reject()
        win._sheet_sweep.stop()
        win._sheet_sweep_idle.stop()
        win.sheet_loader.watchdog.stop()
        win.close()
        win.deleteLater()
        repo.close()


class TestNotice:
    def test_missing_tools_show_banner_and_tools_card(self, tmp_path, window_factory, monkeypatch):
        health = _missing_health(tmp_path)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: health)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: "winget")
        win = window_factory(health=health, monkeypatch=monkeypatch)

        win._refresh_video_tools(adopt=True)

        assert not win.tool_banner.isHidden()
        assert "FFmpeg and FFprobe are missing" in win._tool_banner_text.text()
        assert "Scanning is paused" in win._tool_banner_text.text()
        assert win._tools_video_badge.text() == "Missing"
        assert "FFmpeg and FFprobe are missing" in win._tools_video_capture["description"].text()
        assert "missing" in win.scan_now_button.toolTip().lower()

    def test_found_tools_hide_banner_and_update_card(self, tmp_path, window_factory, monkeypatch):
        health = _found_health(tmp_path)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: health)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: "winget")
        win = window_factory(health=health, monkeypatch=monkeypatch)

        win._refresh_video_tools(adopt=False)

        assert win.tool_banner.isHidden()
        assert win._tools_video_badge.text() == "Ready"
        assert win._tools_video_capture["description"].text() == "FFmpeg and FFprobe are ready."
        assert win.scan_now_button.toolTip() == ""

    def test_banner_install_disabled_when_winget_is_absent(
        self, tmp_path, window_factory, monkeypatch
    ):
        health = _missing_health(tmp_path)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: health)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: None)
        win = window_factory(health=health, monkeypatch=monkeypatch)

        win._refresh_video_tools(adopt=False)

        assert not win._tool_banner_install.isEnabled()
        assert "winget" in win._tool_banner_install.toolTip()

    def test_matching_disabled_only_ffmpeg_missing_does_not_block_scan(
        self, tmp_path, window_factory, monkeypatch
    ):
        ffprobe = tmp_path / "ffprobe.exe"
        ffprobe.write_bytes(b"fake")
        health = VideoToolHealth(
            ffmpeg=ToolStatus("ffmpeg", str(tmp_path / "missing-ffmpeg.exe"), None),
            ffprobe=ToolStatus("ffprobe", str(ffprobe), str(ffprobe)),
        )
        cfg = replace(_config(tmp_path), matching=MatchingConfig(enabled=False))
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: health)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: "winget")
        win = window_factory(health=health, config=cfg, monkeypatch=monkeypatch)

        win._refresh_video_tools(adopt=False)

        assert not win.tool_banner.isHidden()
        assert "FFmpeg is missing" in win._tool_banner_text.text()
        assert "Scanning is paused" not in win._tool_banner_text.text()
        assert win._video_tool_health is not None
        assert not win._video_tool_health.blocks_scan(False)


class TestAutoAdoption:
    def test_discovered_tools_are_adopted_and_saved(self, tmp_path, window_factory, monkeypatch):
        healthy = _found_health(tmp_path)
        cfg = _config(tmp_path)
        cfg_path = tmp_path / "config0.toml"
        saved: list[tuple[str | None, str | None]] = []
        monkeypatch.setattr(
            tools_page,
            "save_tool_paths",
            lambda path, *, ffmpeg_path=None, ffprobe_path=None: saved.append(
                (ffmpeg_path, ffprobe_path)
            ),
        )
        monkeypatch.setattr(tools_page, "check_video_tools", video_tools.check_video_tools)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: healthy)
        monkeypatch.setattr(
            tools_page, "validate_tool", lambda path, kind, timeout_seconds=5.0: True
        )
        win = window_factory(config=cfg)

        win._refresh_video_tools(adopt=True)

        assert win.config.matching.ffmpeg_path == healthy.ffmpeg.resolved
        assert win.config.ffprobe.executable_path == healthy.ffprobe.resolved
        assert win.sheet_loader.ffmpeg_path == healthy.ffmpeg.resolved
        assert saved == [(healthy.ffmpeg.resolved, healthy.ffprobe.resolved)]
        assert win.tool_banner.isHidden()
        assert cfg_path.exists() is False  # save helper was stubbed, config object changed

    def test_unvalidated_discovery_is_not_adopted(self, tmp_path, window_factory, monkeypatch):
        healthy = _found_health(tmp_path)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: healthy)
        monkeypatch.setattr(
            tools_page, "validate_tool", lambda path, kind, timeout_seconds=5.0: False
        )
        win = window_factory(health=_missing_health(tmp_path), monkeypatch=monkeypatch)

        seen: list[VideoToolHealth] = []
        monkeypatch.setattr(
            tools_page,
            "check_video_tools",
            lambda config=None: seen[-1] if seen else _missing_health(tmp_path),
        )
        win._refresh_video_tools(adopt=True)

        assert win.config.matching.ffmpeg_path == str(tmp_path / "missing-ffmpeg.exe")
        assert win.sheet_loader.ffmpeg_path == str(tmp_path / "missing-ffmpeg.exe")


class TestScanGate:
    def test_scan_with_missing_tools_opens_dialog_and_starts_nothing(
        self, tmp_path, window_factory, monkeypatch
    ):
        health = _missing_health(tmp_path)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: health)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: None)
        shown: list[VideoToolSetupDialog] = []
        monkeypatch.setattr(
            VideoToolSetupDialog,
            "exec",
            lambda self: shown.append(self) or 0,
        )
        win = window_factory(health=health, monkeypatch=monkeypatch)

        win._start_scan()

        assert win.scan_worker is None
        assert win._scan_active is False
        assert len(shown) == 1
        assert shown[0]._health.blocks_scan(True)
        shown[0].reject()

    def test_banner_install_button_opens_dialog_and_starts_install(
        self, tmp_path, window_factory, monkeypatch
    ):
        health = _missing_health(tmp_path)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: health)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: "winget")
        started: list[bool] = []
        monkeypatch.setattr(
            VideoToolSetupDialog,
            "start_install",
            lambda self: started.append(True),
        )
        monkeypatch.setattr(VideoToolSetupDialog, "exec", lambda self: 0)
        win = window_factory(health=health, monkeypatch=monkeypatch)

        win._show_tool_setup_dialog(auto_install=True)

        assert started == [True]


class TestLocateHelper:
    def test_cancelled_folder_picker_returns_no_error(self, qapp, monkeypatch):
        monkeypatch.setattr(
            tool_setup.QFileDialog,
            "getExistingDirectory",
            lambda *args, **kwargs: "",
        )

        pair, error = tool_setup.locate_tool_pair(None)

        assert pair is None
        assert error == ""

    def test_missing_binary_is_reported(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(
            tool_setup.QFileDialog,
            "getExistingDirectory",
            lambda *args, **kwargs: str(tmp_path),
        )
        monkeypatch.setattr(
            tool_setup,
            "find_tool_in_folder",
            lambda folder, kind: str(tmp_path / "ffmpeg.exe") if kind == "ffmpeg" else None,
        )

        pair, error = tool_setup.locate_tool_pair(None)

        assert pair is None
        assert "missing ffprobe.exe" in error

    def test_binary_that_does_not_run_is_reported(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(
            tool_setup.QFileDialog,
            "getExistingDirectory",
            lambda *args, **kwargs: str(tmp_path),
        )
        monkeypatch.setattr(
            tool_setup,
            "find_tool_in_folder",
            lambda folder, kind: str(tmp_path / f"{kind}.exe"),
        )
        monkeypatch.setattr(
            tool_setup, "validate_tool", lambda path, kind, timeout_seconds=5.0: False
        )

        pair, error = tool_setup.locate_tool_pair(None)

        assert pair is None
        assert "did not run" in error

    def test_valid_folder_returns_pair(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(
            tool_setup.QFileDialog,
            "getExistingDirectory",
            lambda *args, **kwargs: str(tmp_path),
        )
        monkeypatch.setattr(
            tool_setup,
            "find_tool_in_folder",
            lambda folder, kind: str(tmp_path / f"{kind}.exe"),
        )
        monkeypatch.setattr(
            tool_setup, "validate_tool", lambda path, kind, timeout_seconds=5.0: True
        )

        pair, error = tool_setup.locate_tool_pair(None)

        assert error == ""
        assert pair == (str(tmp_path / "ffmpeg.exe"), str(tmp_path / "ffprobe.exe"))


class TestRepairDialog:
    def test_actions_share_one_row_with_close_and_heading_matches_other_dialogs(
        self, tmp_path, qapp
    ):
        dialog = VideoToolSetupDialog(None, _found_health(tmp_path))
        dialog.show()
        QApplication.processEvents()

        heading = next(
            label for label in dialog.findChildren(QLabel) if label.text() == "FFmpeg setup"
        )
        assert heading.font().pixelSize() == 20
        buttons = (
            dialog.install_button,
            dialog.locate_button,
            dialog.download_button,
            dialog.recheck_button,
            dialog.close_button,
        )
        assert len({button.mapTo(dialog, QPoint(0, 0)).y() for button in buttons}) == 1
        right = dialog.close_button.mapTo(dialog, QPoint(0, 0)).x() + dialog.close_button.width()
        assert right <= dialog.width() - 20
        dialog.close()

    def test_install_success_discovers_validates_and_emits(self, tmp_path, qapp, monkeypatch):
        found = _found_health(tmp_path)
        monkeypatch.setattr(tool_setup, "winget_executable", lambda: "winget")
        monkeypatch.setattr(tool_setup, "discover_video_tools", lambda **kwargs: found)
        monkeypatch.setattr(
            tool_setup, "validate_tool", lambda path, kind, timeout_seconds=5.0: True
        )
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))
        applied: list[tuple[str, str]] = []
        dialog.paths_applied.connect(lambda ffmpeg, ffprobe: applied.append((ffmpeg, ffprobe)))

        dialog._on_install_result(True, "done")

        assert applied == [(found.ffmpeg.resolved, found.ffprobe.resolved)]
        assert dialog._message_label.text() == "FFmpeg is ready."

    def test_install_failure_shows_output_without_emitting(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(tool_setup, "winget_executable", lambda: "winget")
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))
        applied: list[tuple[str, str]] = []
        dialog.paths_applied.connect(lambda ffmpeg, ffprobe: applied.append((ffmpeg, ffprobe)))

        dialog._on_install_result(False, "first line\nsecond line")

        assert applied == []
        assert "first line second line" in dialog._message_label.text()

    def test_install_button_disabled_without_winget(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(tool_setup, "winget_executable", lambda: None)
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))

        assert not dialog.install_button.isEnabled()
        assert "winget" in dialog._hint_label.text()

    def test_locate_invalid_folder_reports_and_emits_nothing(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(tool_setup, "winget_executable", lambda: "winget")
        monkeypatch.setattr(
            tool_setup,
            "locate_tool_pair",
            lambda parent: (None, "That folder is missing ffprobe.exe."),
        )
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))
        applied: list[tuple[str, str]] = []
        dialog.paths_applied.connect(lambda ffmpeg, ffprobe: applied.append((ffmpeg, ffprobe)))

        dialog._on_locate_clicked()

        assert applied == []
        assert "missing ffprobe.exe" in dialog._message_label.text()

    def test_locate_valid_folder_emits_paths(self, tmp_path, qapp, monkeypatch):
        found = _found_health(tmp_path)
        monkeypatch.setattr(tool_setup, "winget_executable", lambda: "winget")
        monkeypatch.setattr(
            tool_setup,
            "locate_tool_pair",
            lambda parent: ((found.ffmpeg.resolved, found.ffprobe.resolved), ""),
        )
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))
        applied: list[tuple[str, str]] = []
        dialog.paths_applied.connect(lambda ffmpeg, ffprobe: applied.append((ffmpeg, ffprobe)))

        dialog._on_locate_clicked()

        assert applied == [(found.ffmpeg.resolved, found.ffprobe.resolved)]

    def test_dialog_cancel_during_install_closes_after_result(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(tool_setup, "winget_executable", lambda: "winget")
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))

        class FakeThread:
            def __init__(self):
                self.cancelled = False

            def cancel(self):
                self.cancelled = True

        thread = FakeThread()
        dialog._busy = True
        dialog._install_thread = thread
        dialog._on_close_clicked()
        assert thread.cancelled
        assert dialog._close_after_install

        dialog._on_install_result(False, "Installation cancelled.")
        assert not dialog.isVisible()


class TestDownloadLink:
    def test_download_opens_the_direct_zip(self, tmp_path, qapp, monkeypatch):
        opened: list[str] = []
        monkeypatch.setattr(
            tool_setup.QDesktopServices,
            "openUrl",
            lambda url: opened.append(url.toString()) or True,
        )
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))

        dialog._on_download_clicked()

        assert opened == [tool_setup.DOWNLOAD_URL]
        assert "Unzip it" in dialog._message_label.text()

    def test_download_falls_back_to_build_page(self, tmp_path, qapp, monkeypatch):
        opened: list[str] = []

        def open_url(url):
            opened.append(url.toString())
            return len(opened) > 1

        monkeypatch.setattr(tool_setup.QDesktopServices, "openUrl", open_url)
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))

        dialog._on_download_clicked()

        assert opened == [tool_setup.DOWNLOAD_URL, tool_setup.DOWNLOAD_FALLBACK_URL]
        assert "build page" in dialog._message_label.text().lower()

    def test_download_reports_failure_when_both_fail(self, tmp_path, qapp, monkeypatch):
        monkeypatch.setattr(tool_setup.QDesktopServices, "openUrl", lambda url: False)
        dialog = VideoToolSetupDialog(None, _missing_health(tmp_path))

        dialog._on_download_clicked()

        assert tool_setup.DOWNLOAD_FALLBACK_URL in dialog._message_label.text()
        assert "could not open" in dialog._message_label.text().lower()

    def test_banner_download_uses_the_same_helper(self, window_factory, monkeypatch):
        opened: list[str] = []
        monkeypatch.setattr(
            tools_page,
            "open_ffmpeg_download",
            lambda: opened.append(tool_setup.DOWNLOAD_URL) or tool_setup.DOWNLOAD_URL,
        )
        win = window_factory()

        win._open_ffmpeg_download_page()

        assert opened == [tool_setup.DOWNLOAD_URL]
        assert "Unzip it" in win.status_message_label.text()


class TestToolPathApplication:
    def test_save_failure_keeps_paths_in_memory_and_reports(
        self, tmp_path, window_factory, monkeypatch
    ):
        healthy = _found_health(tmp_path)
        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: healthy)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: "winget")
        monkeypatch.setattr(tools_page, "check_video_tools", lambda config=None: healthy)
        monkeypatch.setattr(
            tools_page,
            "save_tool_paths",
            lambda *args, **kwargs: (_ for _ in ()).throw(OSError("disk full")),
        )
        win = window_factory(health=_missing_health(tmp_path), monkeypatch=monkeypatch)

        win._on_tool_paths_applied(healthy.ffmpeg.resolved, healthy.ffprobe.resolved)

        assert win.config.matching.ffmpeg_path == healthy.ffmpeg.resolved
        assert win.sheet_loader.ffmpeg_path == healthy.ffmpeg.resolved
        assert "could not be saved" in win.status_message_label.text()
        assert "disk full" in win.status_message_label.text()

    def test_applying_new_ffmpeg_retries_failed_sheets(self, tmp_path, window_factory, monkeypatch):
        healthy = _found_health(tmp_path)
        retried: list[bool] = []

        class FakeCard:
            def retry_sheet(self):
                retried.append(True)

        monkeypatch.setattr(tools_page, "discover_video_tools", lambda **kwargs: healthy)
        monkeypatch.setattr(tools_page, "winget_executable", lambda: "winget")
        monkeypatch.setattr(tools_page, "check_video_tools", lambda config=None: healthy)
        monkeypatch.setattr(tools_page, "save_tool_paths", lambda *args, **kwargs: None)
        win = window_factory(health=_missing_health(tmp_path), monkeypatch=monkeypatch)
        win.cards = {1: [FakeCard()]}
        path = win.sheet_loader.sheets_dir / "x.jpg"
        win.sheet_loader.failed[path] = (3, 1.0)

        win._on_tool_paths_applied(healthy.ffmpeg.resolved, healthy.ffprobe.resolved)

        assert retried == [True]
        assert win.sheet_loader.failed == {}

    def test_sheet_loader_set_ffmpeg_path_clears_failures(self, tmp_path, qapp):
        loader = SheetLoader(tmp_path / "sheets", "old-ffmpeg", workers=0)
        failed = tmp_path / "sheets" / "a.jpg"
        loader.failed[failed] = (2, 1.0)

        loader.set_ffmpeg_path("new-ffmpeg")

        assert loader.ffmpeg_path == "new-ffmpeg"
        assert loader.failed == {}
