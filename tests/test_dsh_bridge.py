from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from signal_deepseek.bridge import Bridge
from signal_deepseek.deepseek import DeepSeekClient
from signal_deepseek.dsh_bridge import (
    ChatTarget,
    CommandResult,
    DshAdapterError,
    DshCommandProcessor,
    DshSessionChat,
    create_chat_backend,
    default_chat_target,
    load_chat_target,
    save_chat_target,
)
from signal_deepseek.store import Store
from tests.conftest import (
    FakeDeepSeek,
    FakeSignal,
    make_config,
    receive_event,
    self_chat_event,
)


def test_chat_target_defaults_to_workspace_session_and_roundtrips(tmp_path: Path) -> None:
    default = default_chat_target(tmp_path)
    assert load_chat_target(tmp_path) == default
    assert default.backend == "dsh_session" and default.session_id == "auto"
    assert default.workspace_path == str(tmp_path.resolve())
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
    assert load_chat_target(tmp_path) == default


def test_create_chat_backend_defaults_to_dsh_and_honours_explicit_independent(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    dsh, selected = create_chat_backend(config)
    try:
        assert isinstance(dsh, DshSessionChat)
        assert dsh.uses_dsh_session and selected.is_dsh and selected.session_id == "auto"
    finally:
        dsh.close()
    save_chat_target(tmp_path, ChatTarget())  # explicit choice via UI / dsh:off
    direct, target = create_chat_backend(config)
    try:
        assert isinstance(direct, DeepSeekClient) and not target.is_dsh
    finally:
        direct.close()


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


def _targets() -> dict:
    return {
        "ok": True,
        "workspaces": [
            {
                "workspaceId": "ws-a", "title": "alpha-project", "path": r"D:\work\alpha-project",
                "activeSessionId": "session-aaaa1111-0000",
                "sessions": [
                    {"sessionId": "session-aaaa1111-0000", "title": "修复登录测试", "updatedAt": 20, "running": False, "blank": False, "archived": False},
                    {"sessionId": "session-aaaa2222-0000", "title": "旧任务", "updatedAt": 10, "running": False, "blank": False, "archived": False},
                    {"sessionId": "session-aaaa3333-0000", "title": "已归档", "updatedAt": 30, "running": False, "blank": False, "archived": True},
                ],
            },
            {
                "workspaceId": "ws-b", "title": "beta", "path": r"E:\beta",
                "activeSessionId": None,
                "sessions": [{"sessionId": "session-bbbb1111-0000", "title": "另一个项目", "updatedAt": 5, "running": True, "blank": False, "archived": False}],
            },
        ],
    }


class _FakeAdapter:
    def __init__(self, targets: dict | None = None) -> None:
        self.targets = targets or _targets()
        self.closed = False

    def list_targets(self) -> dict:
        return self.targets

    def close(self) -> None:
        self.closed = True


def _processor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[DshCommandProcessor, _FakeAdapter]:
    config = make_config(tmp_path)
    save_chat_target(tmp_path, ChatTarget())  # legacy explicit-independent scenarios
    processor = DshCommandProcessor(config)
    adapter = _FakeAdapter()
    monkeypatch.setattr(processor, "_client", lambda: adapter)
    return processor, adapter


def test_dsh_commands_use_dsh_colon_prefix_and_ignore_normal_text(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    processor, _ = _processor(tmp_path, monkeypatch)
    assert processor.handles("dsh:status") and processor.handles("DSH:status")
    assert not processor.handles("请问 dsh:status 怎么用")
    assert processor.handle("普通问题") is None
    assert "dsh:status" in processor.handle("dsh:help").reply
    assert "未知控制命令" in processor.handle("dsh:mystery").reply
    assert "独立 DeepSeek" in processor.handle("dsh:status").reply


def test_dsh_use_workspace_by_unique_title_or_path_and_full_listing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    processor, _ = _processor(tmp_path, monkeypatch)
    listing = processor.handle("dsh:workspaces")
    assert "alpha-project" in listing.reply and r"E:\beta" in listing.reply
    result = processor.handle("dsh:use alpha-project")
    assert result is not None and result.reload_backend
    assert "已切换到 DSH 工作区" in result.reply and "自动跟随" in result.reply
    saved = load_chat_target(tmp_path)
    assert saved.is_dsh and saved.workspace_path == r"D:\work\alpha-project" and saved.session_id == "auto"
    result2 = processor.handle(r"dsh:use E:\beta")
    assert result2 is not None and result2.reload_backend
    assert load_chat_target(tmp_path).workspace_path == r"E:\beta"
    assert "没有找到" in processor.handle("dsh:use nonexistent-xyz").reply


def test_dsh_sessions_status_pin_auto_and_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    processor, _ = _processor(tmp_path, monkeypatch)
    processor.handle("dsh:use alpha-project")
    status = processor.handle("dsh:status").reply
    assert "自动跟随" in status and "修复登录测试" in status and "aaaa1111" in status
    sessions = processor.handle("dsh:sessions").reply
    assert "[aaaa1111]" in sessions and "旧任务" in sessions and "已归档" not in sessions and "[auto]" in sessions
    pinned = processor.handle("dsh:session aaaa2222")
    assert pinned is not None and pinned.reload_backend and "已固定到 Session" in pinned.reply
    assert load_chat_target(tmp_path).session_id == "session-aaaa2222-0000"
    auto = processor.handle("dsh:auto")
    assert auto is not None and auto.reload_backend
    assert load_chat_target(tmp_path).session_id == "auto"
    off = processor.handle("dsh:off")
    assert off is not None and off.reload_backend and "已切回独立 DeepSeek" in off.reply
    assert load_chat_target(tmp_path) == ChatTarget()
    assert "请先用 dsh:use" in processor.handle("dsh:session abc").reply


def test_bridge_intercepts_dsh_command_without_calling_model_and_applies_backend(tmp_path: Path) -> None:
    config = make_config(tmp_path, SIGNAL_SELF_CHAT_ENABLED="true")
    model = FakeDeepSeek(["不应调用"])
    signal = FakeSignal()
    with Store(tmp_path / "bridge.sqlite3") as store:
        bridge = Bridge(config, model, signal, store)
        bridge.commands.handle = lambda _text, _cid="": CommandResult("已切换到测试工作区", True)  # type: ignore[method-assign]
        bridge.ensure_self_chat_since(now_ms=0)
        reloads: list[bool] = []
        bridge._reload_backend = lambda: reloads.append(True)  # type: ignore[method-assign]
        result = bridge.handle_event(self_chat_event("dsh:use test", timestamp=99, received_timestamp=100))
        assert result.outcome.value == "replied" and result.detail == "control command"
        assert model.calls == []
        assert reloads == [True]
        assert signal.sent[0]["text"] == "deepseek-harness-work: 已切换到测试工作区"
        assert store.count_history() == 0


def _menu_processor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[DshCommandProcessor, _FakeAdapter, Store]:
    config = make_config(tmp_path)
    save_chat_target(tmp_path, ChatTarget())  # start menu tests from independent mode
    store = Store(tmp_path / "bridge.sqlite3")
    processor = DshCommandProcessor(config, store)
    adapter = _FakeAdapter()
    monkeypatch.setattr(processor, "_client", lambda: adapter)
    return processor, adapter, store


def test_plain_dsh_opens_numbered_menu_and_numbers_choose_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    processor, _adapter, store = _menu_processor(tmp_path, monkeypatch)
    cid = "self-chat|me"
    assert processor.handles("dsh", cid)
    menu = processor.handle("dsh", cid)
    assert menu is not None and "请直接回复序号" in menu.reply
    for line in ("1. 查看当前目标", "2. 切换工作区", "3. 选择并固定", "4. 恢复自动跟随", "5. 切回独立", "0. 退出菜单"):
        assert line in menu.reply
    # Outside an active menu a bare number is ordinary model input.
    assert processor.handle("1", cid) is not None  # active: option 1 status
    assert processor.handle("1", cid) is None      # menu cleared: no interception
    assert not processor.handles("2", cid)
    processor.handle("dsh", cid)
    picker = processor.handle("2", cid)
    assert picker is not None and "选择要切换到的 DSH 工作区" in picker.reply
    assert "1. alpha-project" in picker.reply and "2. beta" in picker.reply and "0. 取消" in picker.reply
    result = processor.handle("1", cid)
    assert result is not None and result.reload_backend and "已切换到 DSH 工作区" in result.reply
    saved = load_chat_target(tmp_path)
    assert saved.workspace_path == r"D:\work\alpha-project" and saved.session_id == "auto"
    assert processor.handle("1", cid) is None
    store.close()


def test_menu_option_three_picks_workspace_then_fixed_session_and_auto_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    processor, _adapter, store = _menu_processor(tmp_path, monkeypatch)
    cid = "self-chat|me"
    processor.handle("dsh", cid)
    first = processor.handle("3", cid)
    assert first is not None and "先选择 Session 所属的 DSH 工作区" in first.reply
    sessions = processor.handle("1", cid)
    assert sessions is not None and "请回复要固定的 Session 序号" in sessions.reply
    assert "1. 修复登录测试 [aaaa1111]" in sessions.reply and "2. 旧任务 [aaaa2222]" in sessions.reply
    assert "已归档" not in sessions.reply and "运行中" not in sessions.reply
    pinned = processor.handle("2", cid)
    assert pinned is not None and pinned.reload_backend and "已固定 Session：旧任务" in pinned.reply
    saved = load_chat_target(tmp_path)
    assert saved.workspace_path == r"D:\work\alpha-project" and saved.session_id == "session-aaaa2222-0000"
    # Reopen the menu: option 4 restores automatic following.
    processor.handle("dsh", cid)
    auto = processor.handle("4", cid)
    assert auto is not None and auto.reload_backend and load_chat_target(tmp_path).session_id == "auto"
    processor.handle("dsh", cid)
    off = processor.handle("5", cid)
    assert off is not None and off.reload_backend and load_chat_target(tmp_path) == ChatTarget()
    store.close()


def test_menu_invalid_zero_cancel_non_numeric_and_expiry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    processor, _adapter, store = _menu_processor(tmp_path, monkeypatch)
    cid = "self-chat|me"
    processor.handle("dsh", cid)
    invalid = processor.handle("99", cid)
    assert invalid is not None and "没有这个选项" in invalid.reply and "DSH 对话控制台" in invalid.reply
    # Still active after an invalid choice; 0 exits.
    exited = processor.handle("0", cid)
    assert exited is not None and "已退出" in exited.reply
    assert processor.handle("1", cid) is None
    # A non-numeric message cancels the menu and falls through as ordinary input.
    processor.handle("dsh", cid)
    assert processor.handle("今天天气怎么样", cid) is None
    assert processor.handle("1", cid) is None
    # Expired state is cleared and numeric text is no longer intercepted.
    processor.handle("dsh", cid)
    key = "dsh_menu|" + cid
    store.set_meta(key, json.dumps({"state": "main", "payload": {}, "expires_at": time.time() - 1}))
    assert processor.handle("1", cid) is None
    assert store.get_meta(key) == ""
    store.close()
