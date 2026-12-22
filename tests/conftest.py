from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from signal_deepseek.config import Config

BOT_NUMBER = "+8613900000000"
BOT_UUID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
USER_NUMBER = "+8613800000000"
USER_UUID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def make_config(tmp_path: Path, **overrides: str) -> Config:
    env = {
        "DEEPSEEK_API_KEY": "sk-test-key",
        "DEEPSEEK_BASE_URL": "https://api.deepseek.test/v1",
        "DEEPSEEK_MODEL": "deepseek-flash",
        "DEEPSEEK_THINKING": "disabled",
        "SIGNAL_ACCOUNT": BOT_NUMBER,
        "SIGNAL_RECIPIENT": USER_NUMBER,
        "SIGNAL_SEND_MODE": "recipient",
        "SIGNAL_ALLOWED_SENDERS": f"{USER_NUMBER},{USER_UUID}",
        "SIGNAL_RPC_PORT": "18765",
        "SIGNAL_DATA_DIR": str(tmp_path / "signal-data"),
        "SIGNAL_STATE_DB": str(tmp_path / "bridge.sqlite3"),
        "LOG_LEVEL": "INFO",
    }
    env.update(overrides)
    return Config.load(root=tmp_path, env=env)


def receive_event(
    text: str = "你好",
    *,
    timestamp: int = 1700000000000,
    account: str = BOT_UUID,
    source_uuid: str | None = USER_UUID,
    source_number: str | None = USER_NUMBER,
    source: str | None = USER_NUMBER,
    **data_extra: Any,
) -> dict[str, Any]:
    envelope: dict[str, Any] = {
        "source": source,
        "sourceNumber": source_number,
        "sourceUuid": source_uuid,
        "sourceName": "Test User",
        "sourceDevice": 1,
        "timestamp": timestamp,
        "dataMessage": {
            "timestamp": timestamp,
            "message": text,
            "expiresInSeconds": 0,
            "viewOnce": False,
            "mentions": [],
            "attachments": [],
            **data_extra,
        },
    }
    return {"account": account, "envelope": envelope}


def self_chat_event(
    text: str = "今晚吃什么好？",
    *,
    timestamp: int = 1797841365153,
    received_timestamp: int | None = None,
    account: str = BOT_NUMBER,
    source_uuid: str = BOT_UUID,
    source_number: str = BOT_NUMBER,
    destination: str | None = BOT_NUMBER,
    destination_number: str | None = BOT_NUMBER,
    destination_uuid: str | None = BOT_UUID,
    **sent_extra: Any,
) -> dict[str, Any]:
    """Mimic the real signal-cli 0.14.11 shape captured from a phone Note to Self."""

    sent: dict[str, Any] = {
        "destination": destination,
        "destinationNumber": destination_number,
        "destinationUuid": destination_uuid,
        "timestamp": timestamp,
        "message": text,
        "expiresInSeconds": 0,
        "hasProfileKey": False,
        "isEndSession": False,
        "isExpirationUpdate": False,
        "isProfileKeyUpdate": False,
        "viewOnce": False,
        **sent_extra,
    }
    envelope: dict[str, Any] = {
        "source": source_number,
        "sourceNumber": source_number,
        "sourceUuid": source_uuid,
        "sourceName": "Me",
        "sourceDevice": 1,
        "timestamp": timestamp,
        "serverReceivedTimestamp": received_timestamp if received_timestamp is not None else timestamp,
        "serverDeliveredTimestamp": timestamp,
        "isUnidentifiedSender": False,
        "syncMessage": {"sentMessage": sent},
    }
    return {"account": account, "envelope": envelope}


class FakeDeepSeek:
    def __init__(self, answers: list[str] | None = None, error: Exception | None = None):
        self.answers = list(answers or ["这是 DeepSeek 的测试回复。"])
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def ask(self, text: str, history: list[dict[str, str]] | None = None) -> str:
        self.calls.append({"text": text, "history": list(history or [])})
        if self.error is not None:
            raise self.error
        if len(self.answers) > 1:
            return self.answers.pop(0)
        return self.answers[0]


class FakeSignal:
    def __init__(self, errors: list[Exception | None] | None = None):
        self.sent: list[dict[str, Any]] = []
        self.errors = list(errors or [])

    def send_message(
        self,
        text: str,
        *,
        recipient: str | None = None,
        note_to_self: bool = False,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                raise error
        self.sent.append({"text": text, "recipient": recipient, "note_to_self": note_to_self})
        return {"timestamp": 1, "results": [{"type": "SUCCESS"}]}


@pytest.fixture
def config(tmp_path: Path) -> Config:
    return make_config(tmp_path)
