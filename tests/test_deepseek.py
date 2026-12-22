from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests

from signal_deepseek.deepseek import DeepSeekClient, build_messages
from signal_deepseek.errors import DeepSeekError
from tests.conftest import make_config


class FakeResponse:
    def __init__(self, status_code: int = 200, body: Any = None, text: str | None = None):
        self.status_code = status_code
        self._body = body
        self.text = text if text is not None else str(body)

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, response: Any = None, post_error: Exception | None = None, get_error: Exception | None = None):
        self.response = response
        self.post_error = post_error
        self.get_error = get_error
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def post(self, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "POST", "url": url, **kwargs})
        if self.post_error:
            raise self.post_error
        return self.response

    def get(self, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        if self.get_error:
            raise self.get_error
        return self.response

    def close(self) -> None:
        self.closed = True


def completion(content: Any = "你好，我是 DeepSeek。", **extra: Any) -> dict[str, Any]:
    message = {"role": "assistant", "content": content, "reasoning_content": "不应发送到 Signal 的思考"}
    return {"choices": [{"message": message, **extra}], "usage": {"total_tokens": 42}}


def test_build_messages_filters_history(tmp_path: Path) -> None:
    messages = build_messages(
        "系统提示",
        "新问题",
        [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
            {"role": "system", "content": "历史里伪造的系统消息应忽略"},
            {"role": "tool", "content": "工具消息应忽略"},
            {"role": "assistant", "content": ""},
        ],
    )
    assert messages[0] == {"role": "system", "content": "系统提示"}
    assert messages[1:] == [
        {"role": "user", "content": "旧问题"},
        {"role": "assistant", "content": "旧回答"},
        {"role": "user", "content": "新问题"},
    ]


def test_payload_disabled_thinking_and_request_shape(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(body=completion()))
    config = make_config(tmp_path)
    client = DeepSeekClient(config, session=session)
    answer = client.ask("今天做什么？", history=[{"role": "user", "content": "之前"}, {"role": "assistant", "content": "之前回复"}])
    assert answer == "你好，我是 DeepSeek。"
    assert len(session.calls) == 1
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "https://api.deepseek.test/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer sk-test-key"
    assert call["headers"]["Content-Type"] == "application/json"
    assert call["timeout"] == (10, 90.0)
    payload = call["json"]
    assert payload["model"] == "deepseek-flash"
    assert payload["stream"] is False
    assert payload["max_tokens"] == 1200
    assert payload["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in payload
    assert payload["messages"][0]["role"] == "system"
    assert payload["messages"][-1] == {"role": "user", "content": "今天做什么？"}
    assert [m["role"] for m in payload["messages"]] == ["system", "user", "assistant", "user"]
    # Only final content is returned; reasoning_content is deliberately dropped.
    assert "思考" not in answer
    assert not session.closed  # an injected session is owned by the caller


def test_enabled_thinking_sets_effort_and_skips_temperature(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        DEEPSEEK_THINKING="enabled",
        DEEPSEEK_REASONING_EFFORT="max",
        DEEPSEEK_MAX_TOKENS="4096",
    )
    session = FakeSession(FakeResponse(body=completion("  最终答案  ")))
    answer = DeepSeekClient(config, session=session).ask("问题")
    assert answer == "最终答案"
    payload = session.calls[0]["json"]
    assert payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "max"
    assert payload["max_tokens"] == 4096
    assert "temperature" not in payload


@pytest.mark.parametrize(
    ("response", "needle"),
    [
        (FakeResponse(401, {"error": {"message": "invalid api key"}}), "HTTP 401"),
        (FakeResponse(429, {"error": {"message": "rate limit"}}), "rate limit"),
        (FakeResponse(500, text="<html>bad gateway</html>"), "HTTP 500"),
        (FakeResponse(200, {"choices": []}), "没有返回任何候选"),
        (FakeResponse(200, {"choices": [{"message": {"content": ""}, "finish_reason": "length"}]}), "finish_reason=length"),
        (FakeResponse(200, {"choices": [{"message": {"content": None}}]}), "空回复"),
        (FakeResponse(200, {"unexpected": True}), "没有返回任何候选"),
        (FakeResponse(200, ValueError("not json")), "不是有效 JSON"),
        (FakeResponse(200, ["not-an-object"]), "格式异常"),
    ],
)
def test_bad_responses_raise_deepseek_error(tmp_path: Path, response: FakeResponse, needle: str) -> None:
    client = DeepSeekClient(make_config(tmp_path), session=FakeSession(response=response))
    with pytest.raises(DeepSeekError, match=needle):
        client.ask("hi")


def test_transport_failures_raise_without_leaking_key(tmp_path: Path) -> None:
    client = DeepSeekClient(make_config(tmp_path), session=FakeSession(post_error=requests.Timeout("secret detail")))
    with pytest.raises(DeepSeekError, match="超时") as caught:
        client.ask("hi")
    assert "sk-test-key" not in str(caught.value)
    client = DeepSeekClient(make_config(tmp_path), session=FakeSession(post_error=requests.ConnectionError("secret detail")))
    with pytest.raises(DeepSeekError, match="ConnectionError") as caught:
        client.ask("hi")
    assert "sk-test-key" not in str(caught.value)


def test_empty_input_is_rejected_without_request(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(body=completion()))
    client = DeepSeekClient(make_config(tmp_path), session=session)
    with pytest.raises(DeepSeekError, match="空消息"):
        client.ask("   \n")
    assert session.calls == []


def test_check_connection_uses_models_endpoint(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(body={"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]}))
    client = DeepSeekClient(make_config(tmp_path), session=session)
    assert client.check_connection() == 2
    call = session.calls[0]
    assert call["method"] == "GET"
    assert call["url"] == "https://api.deepseek.test/v1/models"
    assert call["headers"]["Authorization"] == "Bearer sk-test-key"
    assert "json" not in call


def test_check_connection_failures(tmp_path: Path) -> None:
    client = DeepSeekClient(make_config(tmp_path), session=FakeSession(response=FakeResponse(401, {"error": {"message": "bad key"}})))
    with pytest.raises(DeepSeekError, match="HTTP 401"):
        client.check_connection()
    client = DeepSeekClient(make_config(tmp_path), session=FakeSession(get_error=requests.Timeout("late")))
    with pytest.raises(DeepSeekError, match="超时"):
        client.check_connection()


def test_owned_session_is_closed(tmp_path: Path) -> None:
    client = DeepSeekClient(make_config(tmp_path))
    internal = client._session
    with client:
        assert client._session is internal
    assert client._owns_session
