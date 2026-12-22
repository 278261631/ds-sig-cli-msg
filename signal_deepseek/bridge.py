"""Message filtering, DeepSeek replies, chunking and deduplication."""

from __future__ import annotations

import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .config import Config, normalize_identifier
from .dsh_bridge import CommandResult, DshCommandProcessor, create_chat_backend
from .errors import BridgeError, DeepSeekError, SignalError
from .signal_cli import SignalRpcClient
from .store import Store

logger = logging.getLogger(__name__)


class Outcome(str, Enum):
    IGNORED = "ignored"
    UNAUTHORIZED = "unauthorized"
    DUPLICATE = "duplicate"
    REPLIED = "replied"
    ERROR_REPLIED = "error_replied"
    FAILED = "failed"


@dataclass(frozen=True)
class HandleResult:
    outcome: Outcome
    detail: str = ""


@dataclass(frozen=True)
class IncomingMessage:
    account: str
    reply_to: str
    timestamp: int
    text: str
    sender_uuid: str | None = None
    sender_number: str | None = None
    is_self_chat: bool = False
    received_timestamp: int = 0

    @property
    def identities(self) -> set[str]:
        return {
            normalize_identifier(value)
            for value in (self.sender_uuid, self.sender_number, self.reply_to)
            if value
        }

    @property
    def dedupe_key(self) -> str:
        return f"{self.account}|{self.reply_to}|{self.timestamp}"

    @property
    def conversation_id(self) -> str:
        if self.is_self_chat:
            return f"self-chat|{self.account}|{self.reply_to}"
        return f"{self.account}|{self.reply_to}"


def split_message(text: str, limit: int) -> list[str]:
    """Split long replies below Signal's practical size while preferring boundaries."""

    if limit <= 0:
        raise ValueError("limit must be positive")
    remaining = text.strip()
    if not remaining:
        return []
    chunks: list[str] = []
    boundary_tokens = ("\n\n", "\n", "。", "！", "？", "；", " ", "，")
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = -1
        minimum_cut = limit // 2
        for token in boundary_tokens:
            index = window.rfind(token)
            if index >= 0:
                candidate = index + len(token)
                if candidate >= minimum_cut:
                    cut = max(cut, candidate)
        if cut <= 0:
            cut = limit
        chunk = remaining[:cut].rstrip()
        if not chunk:
            chunk = remaining[:limit]
            cut = limit
        chunks.append(chunk)
        remaining = remaining[cut:].lstrip()
    if remaining:
        chunks.append(remaining)
    return chunks


def extract_incoming(payload: Any) -> IncomingMessage | None:
    """Extract a direct 1:1 text message from a signal-cli receive event."""

    if not isinstance(payload, Mapping):
        return None
    envelope = payload.get("envelope")
    if not isinstance(envelope, Mapping):
        return None
    data = envelope.get("dataMessage")
    if not isinstance(data, Mapping):
        # Outgoing sync messages, receipts, typing, edits and calls are ignored.
        return None
    if data.get("groupInfo"):
        return None
    if data.get("reaction") or data.get("remoteDelete"):
        # These are control messages, not a new chat turn. Real reaction
        # envelopes usually have no body, but do not rely on that.
        return None
    text = data.get("message")
    if not isinstance(text, str) or not text.strip():
        return None
    sender_uuid = envelope.get("sourceUuid") if isinstance(envelope.get("sourceUuid"), str) else None
    sender_number = (
        envelope.get("sourceNumber") if isinstance(envelope.get("sourceNumber"), str) else None
    )
    legacy_source = envelope.get("source") if isinstance(envelope.get("source"), str) else None
    reply_to = sender_uuid or sender_number or legacy_source
    if not reply_to:
        return None
    timestamp = envelope.get("timestamp")
    if not isinstance(timestamp, int) or isinstance(timestamp, bool):
        timestamp = data.get("timestamp")
    if not isinstance(timestamp, int) or isinstance(timestamp, bool):
        return None
    account = payload.get("account")
    return IncomingMessage(
        account=account if isinstance(account, str) else "",
        reply_to=reply_to,
        timestamp=timestamp,
        text=text.strip(),
        sender_uuid=sender_uuid,
        sender_number=sender_number,
        received_timestamp=(
            envelope.get("serverReceivedTimestamp")
            if isinstance(envelope.get("serverReceivedTimestamp"), int)
            and not isinstance(envelope.get("serverReceivedTimestamp"), bool)
            else timestamp
        ),
    )


def extract_self_chat(payload: Any, own_identifiers: set[str]) -> IncomingMessage | None:
    """Extract a text note synced from another device to the account's Note to Self.

    The linked signal-cli receives outgoing phone messages as sync transcripts.
    Only sync ``sentMessage`` entries whose destination is this account and that
    carry text belong here. Sync transcripts sent to other contacts, groups,
    edits and reactions are deliberately ignored.
    """

    if not isinstance(payload, Mapping):
        return None
    envelope = payload.get("envelope")
    if not isinstance(envelope, Mapping) or envelope.get("dataMessage") is not None:
        return None
    sync = envelope.get("syncMessage")
    if not isinstance(sync, Mapping):
        return None
    sent = sync.get("sentMessage")
    if not isinstance(sent, Mapping):
        return None
    if any(
        sent.get(field)
        for field in ("groupInfo", "editMessage", "reaction", "remoteDelete", "sticker")
    ):
        return None
    destination_identifiers = {
        normalize_identifier(value)
        for value in (sent.get("destination"), sent.get("destinationNumber"), sent.get("destinationUuid"))
        if isinstance(value, str) and value.strip()
    }
    if not own_identifiers or not (destination_identifiers & own_identifiers):
        # This is a sync copy of a message sent to somebody else, not a self-note.
        return None
    text = sent.get("message")
    if not isinstance(text, str) or not text.strip():
        return None
    timestamp = sent.get("timestamp")
    if not isinstance(timestamp, int) or isinstance(timestamp, bool):
        timestamp = envelope.get("timestamp")
    if not isinstance(timestamp, int) or isinstance(timestamp, bool):
        return None
    source_uuid = envelope.get("sourceUuid") if isinstance(envelope.get("sourceUuid"), str) else None
    source_number = (
        envelope.get("sourceNumber") if isinstance(envelope.get("sourceNumber"), str) else None
    )
    account = payload.get("account") if isinstance(payload.get("account"), str) else ""
    reply_to = source_uuid or source_number or account
    if not reply_to:
        return None
    received = envelope.get("serverReceivedTimestamp")
    if not isinstance(received, int) or isinstance(received, bool):
        received = timestamp
    return IncomingMessage(
        account=account,
        reply_to=reply_to,
        timestamp=timestamp,
        text=text.strip(),
        sender_uuid=source_uuid,
        sender_number=source_number,
        is_self_chat=True,
        received_timestamp=received,
    )


class Bridge:
    """A deliberately tool-less chat loop: DeepSeek output can only become a reply
    to the already-authenticated sender, never a send to an arbitrary recipient.
    """

    def __init__(
        self,
        config: Config,
        deepseek: Any,
        signal: SignalRpcClient,
        store: Store,
    ):
        self.config = config
        self.deepseek = deepseek
        self.signal = signal
        self.store = store
        self.allowed = {normalize_identifier(item) for item in config.signal_allowed_senders}
        self.external_session = bool(getattr(deepseek, "uses_dsh_session", False))
        self.commands = DshCommandProcessor(config, store)

    def close(self) -> None:
        closer = getattr(self.deepseek, "close", None)
        if callable(closer):
            closer()

    def _reload_backend(self) -> None:
        new_backend, _target = create_chat_backend(self.config)
        old = self.deepseek
        self.deepseek = new_backend
        self.external_session = bool(getattr(new_backend, "uses_dsh_session", False))
        closer = getattr(old, "close", None)
        if callable(closer):
            closer()

    def _is_self(self, message: IncomingMessage) -> bool:
        own_identifiers = {
            normalize_identifier(value)
            for value in (self.config.signal_account, message.account)
            if value
        }
        return bool(message.identities & own_identifiers)

    def ensure_self_chat_since(self, now_ms: int | None = None) -> int:
        """Return the persistent activation watermark (milliseconds).

        The first call records it. Older queued sync transcripts are not
        replayed into DeepSeek; only notes received after opt-in are prompts.
        """

        key = f"self_chat_since|{normalize_identifier(self.config.signal_account)}"
        stored = self.store.get_meta(key)
        if stored is not None:
            try:
                return int(stored)
            except ValueError:
                logger.warning("self-chat 启用时间记录损坏，将重新初始化。")
        value = int(time.time() * 1000) if now_ms is None else int(now_ms)
        self.store.set_meta(key, str(value))
        return value

    def _own_identifiers(self, payload: Any) -> set[str]:
        values = [self.config.signal_account]
        if isinstance(payload, Mapping):
            if isinstance(payload.get("account"), str):
                values.append(payload["account"])
            envelope = payload.get("envelope")
            if isinstance(envelope, Mapping):
                # Sync transcripts are sent by our own account/device. Knowing
                # our own ACI here lets UUID-only destinations match even when
                # the phone number is not included.
                for field in ("source", "sourceNumber", "sourceUuid"):
                    if isinstance(envelope.get(field), str):
                        values.append(envelope[field])
        return {normalize_identifier(value) for value in values if value}

    def handle_event(self, payload: Any) -> HandleResult:
        if self.config.signal_self_chat_enabled:
            message = extract_self_chat(payload, self._own_identifiers(payload))
            if message is None:
                return HandleResult(Outcome.IGNORED, "not a Note to Self sync message")
            prefix = self.config.signal_self_chat_prefix
            if message.text.startswith(prefix):
                # Bot replies always start with this marker. Even if Signal
                # syncs our own outgoing reply back, it can never form a loop.
                return HandleResult(Outcome.IGNORED, "reserved self-chat reply prefix")
            since = self.ensure_self_chat_since()
            if message.received_timestamp < since:
                logger.info(
                    "忽略启用前收到的 Note to Self 旧消息：timestamp=%s", message.timestamp
                )
                return HandleResult(Outcome.IGNORED, "older than self-chat activation")
            return self._process_message(message)

        message = extract_incoming(payload)
        if message is None:
            return HandleResult(Outcome.IGNORED, "not a direct text message")
        if self._is_self(message):
            return HandleResult(Outcome.IGNORED, "message originated from the bot account")
        if not (message.identities & self.allowed):
            logger.warning("忽略白名单外的 Signal 发件人：%s", message.reply_to)
            return HandleResult(Outcome.UNAUTHORIZED)
        return self._process_message(message)

    def _outgoing_chunks(self, message: IncomingMessage, text: str) -> list[str]:
        if not message.is_self_chat:
            return split_message(text, self.config.signal_max_reply_chars)
        lead = f"{self.config.signal_self_chat_prefix} "
        budget = self.config.signal_max_reply_chars - len(lead)
        return [lead + part for part in split_message(text, budget)]

    def _deliver(self, message: IncomingMessage, chunks: list[str]) -> None:
        for chunk in chunks:
            if message.is_self_chat:
                self.signal.send_message(chunk, note_to_self=True)
            else:
                self.signal.send_message(chunk, recipient=message.reply_to)

    def _process_message(self, message: IncomingMessage) -> HandleResult:
        if self.store.is_processed(message.dedupe_key):
            logger.info("忽略重复事件：sender=%s timestamp=%s", message.reply_to, message.timestamp)
            return HandleResult(Outcome.DUPLICATE)

        # At-most-once: mark before any network I/O so an SSE replay or restart
        # cannot send the same answer twice. A crash between here and send may
        # lose one reply; it will never spam the phone.
        self.store.mark_processed(message.dedupe_key)
        if self.commands.handles(message.text, message.conversation_id):
            result: CommandResult | None = self.commands.handle(message.text, message.conversation_id)
        else:
            result = None
        if result is not None:
            if result.reload_backend:
                try:
                    self._reload_backend()
                    logger.info("控制命令已切换对话后端：%s", result.reply.splitlines()[0])
                except BridgeError as exc:
                    logger.error("控制命令切换后端失败：%s", exc)
                    return self._reply_with_error(message, f"切换后端失败：{exc}")
            chunks = self._outgoing_chunks(message, result.reply)
            try:
                self._deliver(message, chunks)
            except SignalError as exc:
                logger.error("发送控制命令回复失败：%s", exc)
                return HandleResult(Outcome.FAILED, str(exc))
            logger.info("已执行对话控制命令：sender=%s chars=%d", message.reply_to, len(message.text))
            return HandleResult(Outcome.REPLIED, "control command")
        history = (
            []
            if self.external_session
            else self.store.recent_history(message.conversation_id, self.config.signal_history_messages)
        )
        logger.info(
            "处理%s消息：sender=%s chars=%d history=%d",
            " Note to Self " if message.is_self_chat else "白名单",
            message.reply_to,
            len(message.text),
            len(history),
        )
        try:
            answer = self.deepseek.ask(message.text, history=history)
        except DeepSeekError as exc:
            logger.error("DeepSeek 生成回复失败：%s", exc)
            return self._reply_with_error(message, str(exc))

        chunks = self._outgoing_chunks(message, answer)
        if not chunks:
            logger.error("DeepSeek 返回了空回复，不发送。")
            return self._reply_with_error(message, "DeepSeek 返回了空回复")
        try:
            self._deliver(message, chunks)
        except SignalError as exc:
            logger.error("通过 signal-cli 发送回复失败：%s", exc)
            return HandleResult(Outcome.FAILED, str(exc))

        if not self.external_session:
            # DSH owns the full conversation; the bridge stores only routing/dedupe state.
            self.store.append_turn(message.conversation_id, message.text, answer)
        logger.info(
            "已回复：sender=%s chars=%d chunks=%d",
            message.reply_to,
            len(answer),
            len(chunks),
        )
        return HandleResult(Outcome.REPLIED, f"{len(chunks)} chunk(s)")

    def _reply_with_error(self, message: IncomingMessage, detail: str) -> HandleResult:
        if not self.config.signal_send_error_replies or not self.config.signal_error_reply.strip():
            return HandleResult(Outcome.FAILED, detail)
        chunks = self._outgoing_chunks(message, self.config.signal_error_reply)
        if not chunks:
            return HandleResult(Outcome.FAILED, detail)
        try:
            self._deliver(message, chunks)
        except SignalError as exc:
            logger.error("发送错误提示也失败了：%s", exc)
            return HandleResult(Outcome.FAILED, detail)
        return HandleResult(Outcome.ERROR_REPLIED, detail)


def payload_from_event(event: Any) -> Any:
    """Return the message payload from an SSE event or raise a readable error."""

    try:
        return event.json()
    except (ValueError, AttributeError) as exc:
        raise ValueError("SSE 事件不是有效 JSON") from exc
