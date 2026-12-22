from __future__ import annotations

from pathlib import Path
from typing import Any

from signal_deepseek.bridge import (
    Bridge,
    Outcome,
    extract_self_chat,
)
from signal_deepseek.config import DEFAULT_SELF_CHAT_PREFIX
from signal_deepseek.errors import DeepSeekError
from signal_deepseek.store import Store
from tests.conftest import (
    BOT_NUMBER,
    BOT_UUID,
    USER_NUMBER,
    USER_UUID,
    FakeDeepSeek,
    FakeSignal,
    make_config,
    receive_event,
    self_chat_event,
)

PREFIX = DEFAULT_SELF_CHAT_PREFIX
T0 = 1797843000000


def build_self_chat(
    tmp_path: Path,
    *,
    deepseek: FakeDeepSeek | None = None,
    signal: FakeSignal | None = None,
    since_ms: int = T0 - 1000,
    **overrides: str,
) -> tuple[Bridge, FakeDeepSeek, FakeSignal, Store]:
    options = {
        "SIGNAL_SEND_MODE": "note_to_self",
        "SIGNAL_RECIPIENT": "",
        "SIGNAL_ALLOWED_SENDERS": "",
        "SIGNAL_SELF_CHAT_ENABLED": "true",
        "SIGNAL_SELF_CHAT_PREFIX": PREFIX,
    }
    options.update(overrides)
    config = make_config(tmp_path, **options)
    model = deepseek or FakeDeepSeek()
    sender = signal or FakeSignal()
    store = Store(tmp_path / "bridge.sqlite3")
    bridge = Bridge(config, model, sender, store)
    assert bridge.ensure_self_chat_since(now_ms=since_ms) == since_ms
    return bridge, model, sender, store


def test_real_captured_shape_unprefixed_note_is_processed_and_reply_is_prefixed(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path)
    payload = self_chat_event("今晚吃什么好？", timestamp=T0, received_timestamp=T0 + 150)
    result = bridge.handle_event(payload)
    assert result.outcome is Outcome.REPLIED
    assert deepseek.calls == [{"text": "今晚吃什么好？", "history": []}]
    assert signal.sent == [
        {
            "text": f"{PREFIX} 这是 DeepSeek 的测试回复。",
            "recipient": None,
            "note_to_self": True,
        }
    ]
    # The conversation is keyed as self-chat; history contains raw body text
    # without the display prefix.
    conversation = f"self-chat|{BOT_NUMBER}|{BOT_UUID}"
    assert store.count_history("self-chat") == 0
    assert store.count_history(conversation) == 2
    assert store.recent_history(conversation, 10) == [
        {"role": "user", "content": "今晚吃什么好？"},
        {"role": "assistant", "content": "这是 DeepSeek 的测试回复。"},
    ]
    assert store.processed_count() == 1
    # SSE replay is deduplicated.
    assert bridge.handle_event(payload).outcome is Outcome.DUPLICATE
    assert len(deepseek.calls) == 1
    assert len(signal.sent) == 1
    store.close()


def test_every_unprefixed_plain_note_is_a_prompt_even_if_it_looks_like_a_personal_note(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path)
    for offset, text in enumerate(("买牛奶", "周五下午三点开会", "记住这个想法：做一个小工具")):
        result = bridge.handle_event(
            self_chat_event(text, timestamp=T0 + offset, received_timestamp=T0 + offset + 10)
        )
        assert result.outcome is Outcome.REPLIED
    assert [call["text"] for call in deepseek.calls] == [
        "买牛奶",
        "周五下午三点开会",
        "记住这个想法：做一个小工具",
    ]
    assert len(signal.sent) == 3
    assert all(item["note_to_self"] is True and item["text"].startswith(f"{PREFIX} ") for item in signal.sent)
    store.close()


def test_bot_reply_synced_back_is_ignored_by_prefix_and_cannot_loop(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path)
    for i, text in enumerate(
        (
            f"{PREFIX} 这是机器人上一条回复",
            f"{PREFIX}没有空格也算机器人输出",
            f"   {PREFIX} 前导空白会被 strip 后识别",
        )
    ):
        result = bridge.handle_event(
            self_chat_event(text, timestamp=T0 + i, received_timestamp=T0 + 100 + i)
        )
        assert result.outcome is Outcome.IGNORED
        assert result.detail == "reserved self-chat reply prefix"
    assert deepseek.calls == []
    assert signal.sent == []
    assert store.processed_count() == 0
    assert store.count_history() == 0
    store.close()


def test_custom_prefix_is_used_for_output_and_loop_filter(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path, SIGNAL_SELF_CHAT_PREFIX="DSH>")
    assert bridge.handle_event(
        self_chat_event("你好", timestamp=T0, received_timestamp=T0 + 10)
    ).outcome is Outcome.REPLIED
    assert signal.sent[0]["text"] == "DSH> 这是 DeepSeek 的测试回复。"
    # The default label is no longer special when a custom prefix is configured.
    result = bridge.handle_event(
        self_chat_event(f"{PREFIX} 普通文本", timestamp=T0 + 1, received_timestamp=T0 + 11)
    )
    assert result.outcome is Outcome.REPLIED
    # The configured marker is reserved.
    result = bridge.handle_event(
        self_chat_event("DSH> 机器人输出", timestamp=T0 + 2, received_timestamp=T0 + 12)
    )
    assert result.outcome is Outcome.IGNORED
    assert len(deepseek.calls) == 2
    store.close()


def test_watermark_ignores_queued_notes_from_before_enablement(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path, since_ms=T0 + 1000)
    old = self_chat_event("启用前的私人旧笔记", timestamp=T0 + 500, received_timestamp=T0 + 999)
    result = bridge.handle_event(old)
    assert result.outcome is Outcome.IGNORED
    assert result.detail == "older than self-chat activation"
    assert deepseek.calls == [] and signal.sent == []
    assert store.processed_count() == 0

    # Exactly at the watermark is a new message and is processed.
    new = self_chat_event("启用后的新提问", timestamp=T0 + 1001, received_timestamp=T0 + 1000)
    assert bridge.handle_event(new).outcome is Outcome.REPLIED
    assert deepseek.calls[0]["text"] == "启用后的新提问"
    store.close()


def test_watermark_is_persisted_per_account_across_restarts(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path, since_ms=5000)
    db_path = tmp_path / "bridge.sqlite3"
    store.close()
    store2 = Store(db_path)
    bridge2 = Bridge(bridge.config, deepseek, signal, store2)
    assert bridge2.ensure_self_chat_since(now_ms=999999) == 5000
    event = self_chat_event("重启后的新消息", timestamp=7001, received_timestamp=7000)
    assert bridge2.handle_event(event).outcome is Outcome.REPLIED
    store2.close()


def test_corrupt_watermark_is_reinitialized(tmp_path: Path) -> None:
    bridge, _, _, store = build_self_chat(tmp_path, since_ms=5000)
    key = f"self_chat_since|{BOT_NUMBER}"
    store.set_meta(key, "not-an-int")
    assert bridge.ensure_self_chat_since(now_ms=6000) == 6000
    assert store.get_meta(key) == "6000"
    store.close()


def test_sync_messages_sent_to_other_contacts_are_never_prompts(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path)
    to_other = self_chat_event(
        "发给朋友的私人消息",
        timestamp=T0,
        received_timestamp=T0 + 10,
        destination=USER_NUMBER,
        destination_number=USER_NUMBER,
        destination_uuid=USER_UUID,
    )
    result = bridge.handle_event(to_other)
    assert result.outcome is Outcome.IGNORED
    assert deepseek.calls == [] and signal.sent == []
    # A sync transcript for another contact can even start with our prefix;
    # destination filtering happens first, so it is still not a Note to Self.
    to_other_prefixed = self_chat_event(
        f"{PREFIX} 不应被匹配",
        timestamp=T0 + 1,
        received_timestamp=T0 + 11,
        destination=USER_NUMBER,
        destination_number=USER_NUMBER,
        destination_uuid=USER_UUID,
    )
    assert bridge.handle_event(to_other_prefixed).outcome is Outcome.IGNORED
    assert deepseek.calls == []
    store.close()


def test_own_destination_can_be_recognized_by_uuid_alone(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path)
    payload = self_chat_event(
        "UUID 目标",
        timestamp=T0,
        received_timestamp=T0 + 10,
        destination=BOT_UUID,
        destination_number=None,
        destination_uuid=BOT_UUID,
    )
    assert bridge.handle_event(payload).outcome is Outcome.REPLIED
    assert len(deepseek.calls) == 1
    store.close()


def test_group_edit_reaction_attachment_and_other_sync_events_are_ignored(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path)
    ignored: list[Any] = [
        self_chat_event("群聊发送", timestamp=T0, groupInfo={"groupId": "Z3JvdXA="}),
        self_chat_event("编辑后的文字", timestamp=T0 + 1, editMessage={"targetSentTimestamp": T0}),
        self_chat_event("👍", timestamp=T0 + 2, reaction={"emoji": "👍"}),
        self_chat_event("已删除", timestamp=T0 + 3, remoteDelete={"targetSentTimestamp": T0}),
        self_chat_event("贴纸", timestamp=T0 + 4, sticker={"packId": "x"}),
        {"account": BOT_NUMBER, "envelope": {"syncMessage": {"blockedNumbers": ["+1"], "blockedGroupIds": []}, "timestamp": T0}},
        {"account": BOT_NUMBER, "envelope": {"syncMessage": {"readMessages": [{"timestamp": T0}]}, "timestamp": T0}},
        {"account": BOT_NUMBER, "envelope": {"syncMessage": {"type": "CONTACTS_SYNC"}, "timestamp": T0}},
    ]
    attachment_only = self_chat_event("", timestamp=T0 + 5)
    attachment_only["envelope"]["syncMessage"]["sentMessage"]["attachments"] = [{"filename": "a.jpg"}]
    ignored.append(attachment_only)
    for payload in ignored:
        result = bridge.handle_event(payload)
        assert result.outcome is Outcome.IGNORED, payload
    assert deepseek.calls == [] and signal.sent == []
    assert store.processed_count() == 0
    store.close()


def test_direct_data_messages_are_ignored_when_self_chat_is_enabled(tmp_path: Path) -> None:
    bridge, deepseek, signal, store = build_self_chat(tmp_path)
    payload = receive_event("普通的一对一消息", timestamp=T0)
    assert bridge.handle_event(payload).outcome is Outcome.IGNORED
    assert deepseek.calls == [] and signal.sent == []
    store.close()


def test_long_reply_prefixes_every_chunk_and_reserves_prefix_width(tmp_path: Path) -> None:
    answer = ("第一段回答内容。" * 15) + "\n\n" + ("第二段继续详细解释。" * 15)
    deepseek = FakeDeepSeek([answer])
    bridge, _, signal, store = build_self_chat(
        tmp_path, deepseek=deepseek, SIGNAL_MAX_REPLY_CHARS="100"
    )
    result = bridge.handle_event(
        self_chat_event("请详细回答", timestamp=T0, received_timestamp=T0 + 10)
    )
    assert result.outcome is Outcome.REPLIED
    chunks = [item["text"] for item in signal.sent]
    lead = f"{PREFIX} "
    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert all(chunk.startswith(lead) for chunk in chunks)
    bodies = [chunk[len(lead):] for chunk in chunks]
    assert all(0 < len(body) <= 100 - len(lead) for body in bodies)
    assert "".join(bodies).replace("\n", "") == answer.replace("\n", "")
    # Stored assistant history is the plain answer, not prefixed chunks.
    conversation = f"self-chat|{BOT_NUMBER}|{BOT_UUID}"
    assert store.recent_history(conversation, 1)[0]["content"] == answer
    store.close()


def test_deepseek_error_reply_is_also_prefixed(tmp_path: Path) -> None:
    deepseek = FakeDeepSeek(error=DeepSeekError("HTTP 503 busy"))
    bridge, _, signal, store = build_self_chat(
        tmp_path, deepseek=deepseek, SIGNAL_ERROR_REPLY="暂时不可用，请稍后。"
    )
    result = bridge.handle_event(
        self_chat_event("会失败的问题", timestamp=T0, received_timestamp=T0 + 10)
    )
    assert result.outcome is Outcome.ERROR_REPLIED
    assert signal.sent == [
        {"text": f"{PREFIX} 暂时不可用，请稍后。", "recipient": None, "note_to_self": True}
    ]
    assert store.count_history() == 0
    store.close()


def test_multi_turn_history_uses_raw_bodies_and_excludes_prefix(tmp_path: Path) -> None:
    deepseek = FakeDeepSeek(["答一", "答二"])
    bridge, _, signal, store = build_self_chat(tmp_path, deepseek=deepseek)
    bridge.handle_event(self_chat_event("问一", timestamp=T0, received_timestamp=T0 + 10))
    bridge.handle_event(self_chat_event("问二", timestamp=T0 + 1, received_timestamp=T0 + 20))
    assert deepseek.calls[1]["history"] == [
        {"role": "user", "content": "问一"},
        {"role": "assistant", "content": "答一"},
    ]
    assert signal.sent[1]["text"] == f"{PREFIX} 答二"
    store.close()


def test_extract_self_chat_direct_edge_cases() -> None:
    own = {BOT_NUMBER.lower(), BOT_UUID.lower()}
    payload = self_chat_event(" 你好 ", timestamp=T0, received_timestamp=T0 + 1)
    message = extract_self_chat(payload, own)
    assert message is not None
    assert message.text == "你好"
    assert message.is_self_chat
    assert message.timestamp == T0
    assert message.received_timestamp == T0 + 1
    assert message.reply_to == BOT_UUID
    assert message.conversation_id == f"self-chat|{BOT_NUMBER}|{BOT_UUID}"
    assert extract_self_chat(payload, set()) is None
    assert extract_self_chat(None, own) is None
    no_sync = self_chat_event("x", timestamp=T0)
    no_sync["envelope"].pop("syncMessage")
    assert extract_self_chat(no_sync, own) is None
    data_present = self_chat_event("x", timestamp=T0)
    data_present["envelope"]["dataMessage"] = {"message": "duplicate"}
    assert extract_self_chat(data_present, own) is None
    # Missing sent timestamp falls back to the envelope timestamp.
    fallback = self_chat_event("x", timestamp=T0)
    fallback["envelope"]["syncMessage"]["sentMessage"].pop("timestamp")
    fallback_msg = extract_self_chat(fallback, own)
    assert fallback_msg is not None and fallback_msg.timestamp == T0
