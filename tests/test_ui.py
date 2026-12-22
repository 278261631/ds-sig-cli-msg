from __future__ import annotations

import time
from pathlib import Path

from PIL import Image

from signal_deepseek.gui import AssistantApp, SingleInstance, _parse_args, _read_counts
from signal_deepseek.service import ServiceSnapshot, ServiceState
from signal_deepseek.store import Store
from signal_deepseek.ui_icon import ensure_app_assets, make_app_icon
from tests.conftest import make_config


def test_tray_argument_defaults_are_hidden_and_autostart() -> None:
    args = _parse_args([])
    assert args.show is False  # default launch must not show the control window
    assert args.no_autostart is False  # default launch starts the assistant service
    assert _parse_args(["--show"]).show is True
    assert _parse_args(["--no-autostart"]).no_autostart is True


def test_generated_icons_have_expected_shapes_and_status_colors() -> None:
    base = make_app_icon(256)
    assert base.mode == "RGBA" and base.size == (256, 256)
    # Speech bubble body is white; center dot is blue.
    assert base.getpixel((128, 70))[:3] == (255, 255, 255)
    assert base.getpixel((128, 115))[:3] == (37, 99, 235)
    for status in ("running", "stopped", "starting", "stopping", "error"):
        image = make_app_icon(64, status=status)
        assert image.size == (64, 64)
    bytes_by_status = {
        status: make_app_icon(64, status=status).tobytes()
        for status in ("running", "stopped", "starting", "error", None)
    }
    assert len(set(bytes_by_status.values())) == len(bytes_by_status)


def test_ensure_app_assets_creates_valid_ico_and_png(tmp_path: Path) -> None:
    ico, png = ensure_app_assets(tmp_path)
    assert ico.is_file() and ico.stat().st_size > 1000
    assert png.is_file() and png.stat().st_size > 1000
    with Image.open(png) as image:
        assert image.size == (256, 256) and image.format == "PNG"
    with Image.open(ico) as image:
        assert image.format == "ICO"
        assert (16, 16) in image.info.get("sizes", set())
    # Repeated calls reuse existing files.
    first_mtime = png.stat().st_mtime_ns
    ensure_app_assets(tmp_path)
    assert png.stat().st_mtime_ns == first_mtime


def test_read_counts_uses_sqlite_without_mutating_history(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    assert _read_counts(None) == (0, 0)
    assert _read_counts(config) == (0, 0)
    store = Store(config.state_db)
    store.append_turn("conversation", "question", "answer")
    store.mark_processed("one")
    store.mark_processed("two")
    store.close()
    assert _read_counts(config) == (2, 2)
    # Read-only counters do not change the stored conversation.
    assert _read_counts(config) == (2, 2)


def test_single_instance_mutex_rejects_second_tray_process() -> None:
    import os

    name = "Local\\SignalDeepSeekTray_Test_6b47a6e8"
    first = SingleInstance(name)
    second = SingleInstance(name)
    try:
        if os.name == "nt":
            assert first.already_exists is False
            assert second.already_exists is True
        else:
            assert first.already_exists is False and second.already_exists is False
    finally:
        second.close()
        first.close()
    # After releasing the first handle a fresh instance can acquire it again.
    third = SingleInstance(name)
    try:
        if os.name == "nt":
            assert third.already_exists is False
    finally:
        third.close()


class _StrictTray:
    """Real pystray exposes ``icon`` (not ``image``); reject accidental attributes."""

    __slots__ = ("icon", "title", "menu_updates")

    def __init__(self) -> None:
        self.icon = object()
        self.title = ""
        self.menu_updates = 0

    def update_menu(self) -> None:
        self.menu_updates += 1


class _DummyWidget:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    def configure(self, **kwargs: object) -> None:
        self.calls.append(kwargs)

    def itemconfigure(self, _id: int, **kwargs: object) -> None:
        self.calls.append(kwargs)

    def set_style(self, style: str) -> None:
        self.style = style

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled


def test_render_updates_pystray_icon_badge_to_running_state() -> None:
    app = AssistantApp.__new__(AssistantApp)
    app._latest = ServiceSnapshot(ServiceState.RUNNING, "Note to Self 全部接管 · 前缀 demo:", time.time())
    app._tray_images = {state: object() for state in ServiceState}
    app.tray = _StrictTray()
    app._rendered_state = ServiceState.STOPPED
    app._rendered_detail = ""
    app._restart_pending = False
    app._dot_ids = [1]
    app._display_config = None
    app._last_counts = None
    app.status_title = _DummyWidget()
    app.status_detail = _DummyWidget()
    app.status_dot = _DummyWidget()
    app.header_status = _DummyWidget()
    app.processed_value = _DummyWidget()
    app.history_value = _DummyWidget()
    app.toggle_button = _DummyWidget()
    app.restart_button = _DummyWidget()
    app._render(force=True)
    # This catches the pystray API mistake where ``image`` is a silent plain
    # Python attribute and the actual tray ``icon`` stays grey forever.
    assert app.tray.icon is app._tray_images[ServiceState.RUNNING]
    assert "运行中" in app.tray.title
    assert app.tray.menu_updates == 1
    assert app._dot_ids and app.status_dot.calls[-1]["fill"] == "#16A34A"
    assert app.toggle_button.style == "danger"
    assert app.restart_button.enabled is True
    assert app.processed_value.calls == [{"text": "0"}]


def test_refresh_schedules_bounded_automatic_retry_after_service_error() -> None:
    class DummyRoot:
        def __init__(self) -> None:
            self.after_calls: list[tuple[int, object]] = []

        def after(self, delay: int, callback: object) -> str:
            self.after_calls.append((delay, callback))
            return f"job-{len(self.after_calls)}"

    app = AssistantApp.__new__(AssistantApp)
    app._quitting = False
    app._retry_eligible = True
    app._restart_pending = False
    app._auto_retry_remaining = 2
    app._latest = ServiceSnapshot(ServiceState.ERROR, "connection closed", time.time())
    app.root = DummyRoot()
    app._render = lambda **_kwargs: None  # type: ignore[method-assign]
    app._refresh()
    assert app._auto_retry_remaining == 1
    assert app._restart_pending is True
    assert len(app.root.after_calls) == 2
    assert app.root.after_calls[0] == (2500, app._auto_retry_now)
    assert app.root.after_calls[1][0] == 180
    # While a retry is already pending, subsequent refresh ticks do not stack more retries.
    app._refresh()
    assert app._auto_retry_remaining == 1
    assert len(app.root.after_calls) == 3
