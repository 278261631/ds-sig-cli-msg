from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import requests

from signal_deepseek.errors import SignalError, SignalRpcError, SignalStreamError
from signal_deepseek.runtime import Runtime
from signal_deepseek.signal_cli import (
    SendTarget,
    SignalCliRunner,
    SignalEventStream,
    SignalRpcClient,
    parse_sse_lines,
)
from tests.conftest import BOT_NUMBER, USER_NUMBER, USER_UUID, make_config


class FakeResponse:
    def __init__(
        self,
        status_code: int = 200,
        body: Any = None,
        *,
        text: str | None = None,
        lines: list[bytes] | None = None,
    ):
        self.status_code = status_code
        self._body = body
        self.text = text if text is not None else (json.dumps(body) if body is not None else "")
        self.content = self.text.encode("utf-8")
        self._lines = lines or []
        self.closed = False

    def json(self) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    def iter_lines(self, **_: Any) -> Any:
        yield from self._lines

    def close(self) -> None:
        self.closed = True


class FakeSession:
    def __init__(self, response: Any = None, responses: list[Any] | None = None, get_error: Exception | None = None, post_error: Exception | None = None):
        self.response = response
        self.responses = list(responses or [])
        self.get_error = get_error
        self.post_error = post_error
        self.calls: list[dict[str, Any]] = []

    def post(self, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "POST", "url": url, **kwargs})
        if self.post_error:
            raise self.post_error
        return self.response

    def get(self, url: str, **kwargs: Any) -> Any:
        self.calls.append({"method": "GET", "url": url, **kwargs})
        if self.get_error:
            raise self.get_error
        if self.responses:
            return self.responses.pop(0)
        return self.response

    def close(self) -> None:
        pass


def test_rpc_send_to_recipient(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(body={"jsonrpc": "2.0", "result": {"timestamp": 123, "results": [{"type": "SUCCESS"}]}, "id": "ignored"}))
    result = SignalRpcClient("http://127.0.0.1:18765", session=session).send_message("你好 Signal", recipient=USER_UUID)
    assert result["timestamp"] == 123
    call = session.calls[0]
    assert call["method"] == "POST"
    assert call["url"] == "http://127.0.0.1:18765/api/v1/rpc"
    assert call["timeout"] == 60.0
    rpc = call["json"]
    assert rpc["jsonrpc"] == "2.0"
    assert rpc["method"] == "send"
    assert rpc["id"].startswith("bridge-")
    assert rpc["params"] == {"message": "你好 Signal", "recipient": [USER_UUID]}


def test_rpc_send_note_to_self(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(body={"jsonrpc": "2.0", "result": {"timestamp": 123}, "id": "x"}))
    SignalRpcClient("http://127.0.0.1:18765", session=session).send_message("hello", note_to_self=True)
    assert session.calls[0]["json"]["params"] == {"message": "hello", "noteToSelf": True}


def test_rpc_error_object_raises(tmp_path: Path) -> None:
    session = FakeSession(FakeResponse(200, {"jsonrpc": "2.0", "error": {"code": -32602, "message": "Method requires valid account parameter"}, "id": "x"}))
    with pytest.raises(SignalRpcError, match="valid account") as caught:
        SignalRpcClient("http://127.0.0.1:18765", session=session).send_message("hello", recipient=USER_NUMBER)
    assert caught.value.code == -32602


@pytest.mark.parametrize(
    ("response", "needle"),
    [
        (FakeResponse(500, text="oops"), "HTTP 500"),
        (FakeResponse(200, ValueError("bad"), text="not json"), "不是有效 JSON"),
        (FakeResponse(200, ["not-object"]), "格式异常"),
    ],
)
def test_rpc_bad_http_or_json_raises(response: FakeResponse, needle: str) -> None:
    with pytest.raises(SignalRpcError, match=needle):
        SignalRpcClient("http://127.0.0.1:18765", session=FakeSession(response=response)).send_message("x", recipient=USER_NUMBER)


def test_rpc_network_timeout_raises() -> None:
    with pytest.raises(SignalRpcError, match="超时"):
        SignalRpcClient("http://127.0.0.1:18765", session=FakeSession(post_error=requests.Timeout())).send_message("x", recipient=USER_NUMBER)
    with pytest.raises(SignalRpcError, match="ConnectionError"):
        SignalRpcClient("http://127.0.0.1:18765", session=FakeSession(post_error=requests.ConnectionError())).send_message("x", recipient=USER_NUMBER)


def test_rpc_partial_delivery_failure_is_detected(tmp_path: Path) -> None:
    body = {"jsonrpc": "2.0", "result": {"timestamp": 1, "results": [{"type": "SUCCESS"}, {"type": "RATE_LIMIT_FAILURE"}]}, "id": "x"}
    with pytest.raises(SignalRpcError, match="RATE_LIMIT_FAILURE"):
        SignalRpcClient("http://127.0.0.1:18765", session=FakeSession(FakeResponse(body=body))).send_message("x", recipient=USER_NUMBER)
    assert SignalRpcClient.validate_send_result({"timestamp": 1}) is None


def test_rpc_refuses_empty_target_or_text() -> None:
    client = SignalRpcClient("http://127.0.0.1:18765", session=FakeSession())
    with pytest.raises(SignalRpcError, match="空消息"):
        client.send_message("", recipient=USER_NUMBER)
    with pytest.raises(SignalRpcError, match="目标为空"):
        client.send_message("hello")


def test_rpc_health_check() -> None:
    session = FakeSession(FakeResponse(status_code=200, body={}, text=""))
    assert SignalRpcClient("http://127.0.0.1:18765", session=session).check_health()
    assert session.calls[0]["url"] == "http://127.0.0.1:18765/api/v1/check"
    assert not SignalRpcClient("http://127.0.0.1:18765", session=FakeSession(get_error=requests.ConnectionError())).check_health()
    assert not SignalRpcClient("http://127.0.0.1:18765", session=FakeSession(response=FakeResponse(status_code=503))).check_health()


def test_parse_sse_lines_fields_keepalive_multiline_and_unicode() -> None:
    lines = [
        ": keepalive\r\n",
        "\r\n",
        "id:1700-1\r\n",
        "event: receive\r\n",
        'data:{"account":"bot","envelope":{"dataMessage":{"message":"你好"}}}\r\n',
        "\r\n",
        ": keepalive\n",
        "id:1700-2\n",
        "event: receive\n",
        "data:first\n",
        "data: second\n",
        "\n",
        "event: receive\n",
        "data:{\"no\":\"id\"}\n",
        "\n",
        "event: ignored-without-data\n",
        "\n",
    ]
    events = list(parse_sse_lines(lines))
    assert len(events) == 3
    assert events[0].id == "1700-1"
    assert events[0].event == "receive"
    assert json.loads(events[0].data)["envelope"]["dataMessage"]["message"] == "你好"
    assert events[1].id == "1700-2"  # id persists until a new id field
    assert events[1].data == "first\nsecond"  # one optional leading space is removed per line
    assert events[2].id == "1700-2"


def _sse_response(lines: list[str], status: int = 200) -> FakeResponse:
    return FakeResponse(status_code=status, body={}, lines=[line.encode("utf-8") for line in lines])


def test_event_stream_initial_unknown_last_event_id_and_utf8() -> None:
    response = _sse_response(
        [
            "id:1770000000000-1\n",
            "event: receive\n",
            'data:{"account":"bot","envelope":{"dataMessage":{"message":"中文正常"}}}\n',
            "\n",
            ": keepalive\n",
            "id:1770000000000-2\n",
            "event: typing\n",
            "data:{}\n",
            "\n",
        ]
    )
    session = FakeSession(responses=[response])
    stream = SignalEventStream("http://127.0.0.1:18765", session=session)
    events = list(stream._connect_once())
    assert len(events) == 1
    assert events[0].event == "receive"
    assert events[0].json()["envelope"]["dataMessage"]["message"] == "中文正常"
    assert stream.last_event_id == "1770000000000-2"
    call = session.calls[0]
    assert call["url"] == "http://127.0.0.1:18765/api/v1/events"
    assert call["headers"]["Last-Event-ID"] == "0"
    assert call["stream"] is True
    assert call["timeout"] == (5.0, 45.0)
    assert response.closed


def test_event_stream_reconnect_resumes_from_last_id() -> None:
    first = _sse_response(["id:prefix-1\n", "event: receive\n", 'data:{"n":1}\n', "\n"])
    second = _sse_response(["id:prefix-2\n", "event: receive\n", 'data:{"n":2}\n', "\n"])
    session = FakeSession(responses=[first, second])
    stream = SignalEventStream("http://127.0.0.1:18765", session=session)
    assert [e.id for e in stream._connect_once()] == ["prefix-1"]
    assert [e.id for e in stream._connect_once()] == ["prefix-2"]
    assert session.calls[0]["headers"]["Last-Event-ID"] == "0"
    assert session.calls[1]["headers"]["Last-Event-ID"] == "prefix-1"
    assert stream.last_event_id == "prefix-2"


def test_event_stream_http_or_network_failure() -> None:
    stream = SignalEventStream("http://127.0.0.1:18765", session=FakeSession(response=_sse_response([], status=503)))
    with pytest.raises(SignalStreamError, match="HTTP 503"):
        list(stream._connect_once())
    stream = SignalEventStream("http://127.0.0.1:18765", session=FakeSession(get_error=requests.ConnectionError()))
    with pytest.raises(SignalStreamError, match="ConnectionError"):
        list(stream._connect_once())


def test_event_stream_events_reconnects_then_stops() -> None:
    import threading

    stop = threading.Event()
    first = _sse_response(["id:p-1\n", "event: receive\n", 'data:{"n":1}\n', "\n"])
    session = FakeSession(responses=[first])
    stream = SignalEventStream("http://127.0.0.1:18765", session=session, reconnect_delay=0.01, max_reconnect_delay=0.02, stop_event=stop)
    got = []
    for event in stream.events():
        got.append(event.json()["n"])
        stop.set()
    assert got == [1]
    assert len(session.calls) == 1


def test_split_message_short_and_empty() -> None:
    from signal_deepseek.bridge import split_message

    assert split_message("  你好  ", 100) == ["你好"]
    assert split_message("   ", 100) == []
    with pytest.raises(ValueError):
        split_message("x", 0)


def test_split_message_bounds_and_preferred_boundaries() -> None:
    from signal_deepseek.bridge import split_message

    text = ("第一段内容。" * 12) + "\n\n" + ("Second paragraph words " * 15) + ("超长无空格" * 40)
    chunks = split_message(text, 100)
    assert len(chunks) > 2
    assert all(0 < len(chunk) <= 100 for chunk in chunks)
    assert "".join(chunks).replace("\n", "").replace(" ", "") == text.replace("\n", "").replace(" ", "")
    # The first cut is at the word boundary nearest the limit, not in mid-word.
    assert chunks[0].endswith("words")
    # A long token with no boundary is hard-cut rather than dropped.
    hard = split_message("x" * 250, 100)
    assert [len(c) for c in hard] == [100, 100, 50]


def test_split_message_prefers_paragraph_boundary() -> None:
    from signal_deepseek.bridge import split_message

    text = ("甲" * 60) + "\n\n" + ("乙" * 60)
    assert split_message(text, 100) == ["甲" * 60, "乙" * 60]


def test_runner_uses_stdin_utf8_and_recipient_or_note_to_self(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = Runtime(root=tmp_path, java_home=tmp_path / "jre", signal_home=tmp_path / "signal")
    config = make_config(tmp_path)
    captured: list[dict[str, Any]] = []

    class Completed:
        returncode = 0
        stdout = "123\n".encode("utf-8")
        stderr = b""

    def fake_run(rt: Runtime, args: list[str], **kwargs: Any) -> Completed:
        captured.append({"rt": rt, "args": list(args), **kwargs})
        return Completed()

    monkeypatch.setattr("signal_deepseek.signal_cli.run_signal_cli", fake_run)
    runner = SignalCliRunner(runtime, config)
    assert runner.send("中文消息", SendTarget(note_to_self=False, recipient=USER_NUMBER)) == "123"
    runner.send("给自己", SendTarget(note_to_self=True))
    first = captured[0]
    assert first["input_bytes"] == "中文消息".encode("utf-8")
    assert first["args"] == [
        "--data-dir", str(config.signal_data_dir), "-a", BOT_NUMBER,
        "send", "--message-from-stdin", USER_NUMBER,
    ]
    assert captured[1]["args"][-2:] == ["--message-from-stdin", "--note-to-self"]

    class Failed:
        returncode = 5
        stdout = b""
        stderr = "Rate limit failure for +86...\n".encode("utf-8")

    monkeypatch.setattr("signal_deepseek.signal_cli.run_signal_cli", lambda *a, **k: Failed())
    with pytest.raises(SignalError, match="限流") as caught:
        runner.send("x", SendTarget(note_to_self=True))
    assert "退出码 5" in str(caught.value)


def test_runner_missing_target_and_invalid_config(tmp_path: Path) -> None:
    runtime = Runtime(root=tmp_path, java_home=tmp_path / "jre", signal_home=tmp_path / "signal")
    config = make_config(tmp_path)
    with pytest.raises(SignalError, match="目标为空"):
        SignalCliRunner(runtime, config).send("x", SendTarget(note_to_self=False))
    with pytest.raises(SignalError, match="空消息"):
        SignalCliRunner(runtime, config).send("", SendTarget(note_to_self=True))
