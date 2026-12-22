from __future__ import annotations

from pathlib import Path

import pytest

from signal_deepseek.bridge import Bridge
from signal_deepseek.deepseek import DeepSeekClient
from signal_deepseek.dsh_bridge import (
    ChatTarget,
    DshAdapterError,
    DshSessionChat,
    create_chat_backend,
    load_chat_target,
    save_chat_target,
)
from signal_deepseek.store import Store
from tests.conftest import FakeDeepSeek, FakeSignal, make_config, receive_event


def test_chat_target_defaults_to_independent_deepseek_and_roundtrips(tmp_path: Path) -> None:
    assert load_chat_target(tmp_path) == ChatTarget()
    target = ChatTarget(
        backend="dsh_session",
        workspace_path=r"D:\work\demo",
        workspace_id="ws-1",
        session_id="auto",
    )
    save_chat_target(tmp_path, target)
    assert load_chat_target(tmp_path) == target
    assert target.is_dsh
    assert "demo" in target.label and "最后活跃" in target.label
    fixed = ChatTarget(backend="dsh_session", workspace_path=r"D:\work\demo", session_id="session-1234567890")
    assert "session-123456" in fixed.label
    (tmp_path / "state" / "chat-target.json").write_text("{bad json", encoding="utf-8")
    assert load_chat_target(tmp_path) == ChatTarget()


def test_create_chat_backend_selects_dsh_only_when_target_saved(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    direct, target = create_chat_backend(config)
    try:
        assert isinstance(direct, DeepSeekClient) and not target.is_dsh
    finally:
        direct.close()
    save_chat_target(
        tmp_path,
        ChatTarget(backend="dsh_session", workspace_path=r"D:\work\demo", session_id="auto"),
    )
    dsh, selected = create_chat_backend(config)
    try:
        assert isinstance(dsh, DshSessionChat)
        assert dsh.uses_dsh_session and selected.is_dsh
        assert "demo" in dsh.label
    finally:
        dsh.close()


class _FakeClient:
    def __init__(self, result: dict) -> None:
        self.result = result
        self.calls: list[tuple] = []

    def prompt(self, workspace: str, session: str, text: str) -> dict:
        self.calls.append((workspace, session, text))
        return self.result


def _chat(result: dict) -> DshSessionChat:
    chat = DshSessionChat.__new__(DshSessionChat)
    chat.uses_dsh_session = True
    chat.label = "DSH"
    chat.client = _FakeClient(result)
    chat.target = ChatTarget(backend="dsh_session", workspace_path=r"D:\work\demo", session_id="auto")
    return chat


def test_dsh_chat_returns_final_reply_and_explains_non_ok_outcomes() -> None:
    chat = _chat({"ok": True, "status": "ok", "reply": "  最终回答  "})
    assert chat.ask("问题", history=[{"role": "user", "content": "ignored"}]) == "最终回答"
    assert chat.client.calls == [(r"D:\work\demo", "auto", "问题")]
    assert "桌面端" in _chat({"ok": False, "status": "input-required"}).ask("问题")
    assert "仍在处理中" in _chat({"ok": False, "status": "timeout"}).ask("问题")
    assert "没有可发送" in _chat({"ok": False, "status": "empty-reply"}).ask("问题")
    with pytest.raises(DshAdapterError):
        _chat({"ok": False, "status": "mystery"}).ask("问题")
    with pytest.raises(DshAdapterError):
        _chat({"ok": True, "status": "ok", "reply": "   "}).ask("问题")


def test_dsh_backend_does_not_duplicate_history_in_bridge_sqlite(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    model = FakeDeepSeek(["答一", "答二"])
    model.uses_dsh_session = True  # type: ignore[attr-defined]
    signal = FakeSignal()
    with Store(tmp_path / "bridge.sqlite3") as store:
        bridge = Bridge(config, model, signal, store)
        assert bridge.external_session
        for timestamp in (1, 2):
            assert bridge.handle_event(receive_event(f"问{timestamp}", timestamp=timestamp)).outcome.value == "replied"
        assert [call["history"] for call in model.calls] == [[], []]
        assert store.count_history() == 0
        assert store.processed_count() == 2
        assert [item["text"] for item in signal.sent] == ["答一", "答二"]
