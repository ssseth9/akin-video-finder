"""Appearance choices reach the palette that the tokens read."""

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


from PySide6.QtGui import (
    QPalette,  # noqa: E402
)
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,  # noqa: E402
)

from akin_video_finder.configuration.models import (  # noqa: E402
    AppearanceConfig,
    Config,
    RootConfig,
)
from akin_video_finder.gui import (
    startup,  # noqa: E402
)
from akin_video_finder.gui.theme import token  # noqa: E402


@pytest.fixture()
def qapp():
    return QApplication.instance() or QApplication([])


def test_light_theme_changes_the_palette_the_tokens_read(qapp):
    config = Config(
        roots=[RootConfig(path="C:/videos")],
        appearance=AppearanceConfig(theme="light"),
    )
    startup._apply_appearance(qapp, config)

    assert qapp.palette().color(QPalette.ColorRole.Window).name() == "#f3f3f3"
    assert token("page") == "#f3f3f3"
    assert token("text") == "#1f2328"


def test_high_contrast_replaces_readable_surfaces(qapp):
    config = Config(
        roots=[RootConfig(path="C:/videos")],
        appearance=AppearanceConfig(theme="light", high_contrast=True),
    )
    startup._apply_appearance(qapp, config)

    assert token("page") == "#ffffff"
    assert token("text") == "#000000"

    startup._apply_appearance(qapp, Config(roots=[RootConfig(path="C:/videos")]))
