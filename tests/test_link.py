from __future__ import annotations

from pathlib import Path

from signal_deepseek import signal_cli
from signal_deepseek.cli import build_parser
from signal_deepseek.signal_cli import _open_link_qr


def test_link_auto_opens_image_by_default_and_can_be_disabled() -> None:
    parser = build_parser()
    assert parser.parse_args(["link"]).open_image is True
    assert parser.parse_args(["link", "--no-open"]).open_image is False
    args = parser.parse_args(["link", "--wait", "30", "--name", "my-bridge"])
    assert args.wait == 30.0
    assert args.name == "my-bridge"


def test_open_link_qr_uses_windows_shell_viewer(tmp_path: Path, monkeypatch) -> None:
    qr = tmp_path / "signal-link.qr.png"
    qr.write_bytes(b"fake-png")
    opened: list[str] = []
    monkeypatch.setattr(signal_cli.os, "name", "nt")
    monkeypatch.setattr(signal_cli.os, "startfile", opened.append, raising=False)
    assert _open_link_qr(qr) is True
    assert opened == [str(qr)]


def test_open_link_qr_is_nonfatal_when_viewer_fails(tmp_path: Path, monkeypatch) -> None:
    def broken(_: str) -> None:
        raise OSError("no viewer")

    monkeypatch.setattr(signal_cli.os, "name", "nt")
    monkeypatch.setattr(signal_cli.os, "startfile", broken, raising=False)
    assert _open_link_qr(tmp_path / "missing.png") is False


def test_open_link_qr_is_noop_on_non_windows(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(signal_cli.os, "name", "posix")
    assert _open_link_qr(tmp_path / "x.png") is False
