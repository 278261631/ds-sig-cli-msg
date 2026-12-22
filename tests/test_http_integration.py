"""Real loopback HTTP tests for the DeepSeek client, RPC client and SSE parser."""

from __future__ import annotations

import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator

from signal_deepseek.bridge import Bridge, Outcome
from signal_deepseek.deepseek import DeepSeekClient
from signal_deepseek.signal_cli import SignalEventStream, SignalRpcClient
from signal_deepseek.store import Store
from tests.conftest import USER_UUID, make_config, receive_event


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, handler: type[BaseHTTPRequestHandler]):
        super().__init__(("127.0.0.1", 0), handler)
        self.requests: list[dict[str, Any]] = []
        self.response_override: Any = None


@contextmanager
def running_server(handler: type[BaseHTTPRequestHandler]) -> Iterator[_Server]:
    server = _Server(handler)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _read_json(handler: BaseHTTPRequestHandler) -> Any:
    length = int(handler.headers.get("Content-Length", "0"))
    return json.loads(handler.rfile.read(length).decode("utf-8"))


class QuietHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass

    def _send_json(self, status: int, body: Any) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FakeDeepSeekHandler(QuietHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.server.requests.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
        if self.path == "/models":
            self._send_json(200, {"data": [{"id": "deepseek-flash"}, {"id": "deepseek-v4-pro"}]})
        else:
            self._send_json(404, {"error": {"message": "not found"}})

    def do_POST(self) -> None:  # noqa: N802
        body = _read_json(self)
        self.server.requests.append({"method": "POST", "path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if self.path != "/chat/completions":
            self._send_json(404, {"error": {"message": "not found"}})
            return
        if self.server.response_override is not None:
            status, payload = self.server.response_override
            self._send_json(status, payload)
            return
        user = body["messages"][-1]["content"]
        answer = f"本地假模型收到：{user}；历史 {len(body['messages']) - 2} 条"
        self._send_json(
            200,
            {
                "id": "cmpl-test",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": answer, "reasoning_content": "隐藏思考"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )


class FakeSignalHandler(QuietHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.server.requests.append(
            {"method": "GET", "path": self.path, "last_event_id": self.headers.get("Last-Event-ID")}
        )
        if self.path == "/api/v1/check":
            self.send_response(200)
            self.end_headers()
        elif self.path == "/api/v1/events":
            data_lines = [
                ": keepalive\n\n",
                "id:1770000000000-1\n",
                "event: receive\n",
                'data:' + json.dumps(receive_event("来自真实本地 HTTP 的中文消息", timestamp=101), ensure_ascii=False) + "\n\n",
                ": keepalive\n\n",
                "id:1770000000000-2\n",
                "event: typing\n",
                "data:{}\n\n",
                "id:1770000000000-3\n",
                "event: receive\n",
                'data:' + json.dumps(receive_event("第二条", timestamp=102), ensure_ascii=False) + "\n\n",
            ]
            payload = "".join(data_lines).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            self.wfile.flush()
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self) -> None:  # noqa: N802
        body = _read_json(self)
        self.server.requests.append({"method": "POST", "path": self.path, "body": body})
        if self.path != "/api/v1/rpc":
            self._send_json(404, {"error": "not found"})
            return
        if body.get("method") == "send":
            params = body.get("params", {})
            # Mimic signal-cli 0.14.11's successful send result shape.
            result = {"timestamp": 123456789, "results": [{"recipientAddress": {"number": params.get("recipient", [None])[0]}, "type": "SUCCESS"}]}
            self._send_json(200, {"jsonrpc": "2.0", "result": result, "id": body.get("id")})
        else:
            self._send_json(200, {"jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not implemented"}, "id": body.get("id")})


def test_real_http_deepseek_and_signal_rpc_bridge(tmp_path: Path) -> None:
    with running_server(FakeDeepSeekHandler) as ds, running_server(FakeSignalHandler) as sig:
        ds_url = f"http://127.0.0.1:{ds.server_port}"
        sig_url = f"http://127.0.0.1:{sig.server_port}"
        config = make_config(tmp_path, DEEPSEEK_BASE_URL=ds_url)
        store = Store(tmp_path / "bridge.sqlite3")
        try:
            with DeepSeekClient(config) as deepseek, SignalRpcClient(sig_url) as rpc, SignalRpcClient(sig_url) as bridge_rpc:
                assert rpc.check_health()
                assert deepseek.check_connection() == 2
                bridge = Bridge(config, deepseek, bridge_rpc, store)
                result = bridge.handle_event(receive_event("请用中文回答", timestamp=500))
                assert result.outcome is Outcome.REPLIED
                # Second turn proves the real HTTP body carries the persisted history.
                result2 = bridge.handle_event(receive_event("继续", timestamp=501))
                assert result2.outcome is Outcome.REPLIED
        finally:
            store.close()
        ds_posts = [r for r in ds.requests if r["method"] == "POST"]
        assert len(ds_posts) == 2
        assert all(r["path"] == "/chat/completions" for r in ds_posts)
        assert all(r["auth"] == "Bearer sk-test-key" for r in ds_posts)
        assert ds_posts[0]["body"]["messages"][-1]["content"] == "请用中文回答"
        assert ds_posts[1]["body"]["messages"][-3:] == [
            {"role": "user", "content": "请用中文回答"},
            {"role": "assistant", "content": "本地假模型收到：请用中文回答；历史 0 条"},
            {"role": "user", "content": "继续"},
        ]
        assert ds_posts[0]["body"]["thinking"] == {"type": "disabled"}
        sig_posts = [r for r in sig.requests if r["method"] == "POST"]
        assert len(sig_posts) == 2
        first_send = sig_posts[0]
        assert first_send["path"] == "/api/v1/rpc"
        assert first_send["body"]["method"] == "send"
        assert first_send["body"]["params"] == {
            "message": "本地假模型收到：请用中文回答；历史 0 条",
            "recipient": [USER_UUID],
        }
        assert sig_posts[1]["body"]["params"]["message"] == "本地假模型收到：继续；历史 2 条"


def test_real_http_deepseek_error_is_classified(tmp_path: Path) -> None:
    with running_server(FakeDeepSeekHandler) as ds:
        ds.response_override = (401, {"error": {"message": "Authentication Fails"}})
        config = make_config(tmp_path, DEEPSEEK_BASE_URL=f"http://127.0.0.1:{ds.server_port}")
        with DeepSeekClient(config) as client:
            try:
                client.ask("hi")
                raise AssertionError("expected error")
            except Exception as exc:
                assert "HTTP 401" in str(exc)
                assert "Authentication Fails" in str(exc)
                assert "sk-test-key" not in str(exc)


def test_real_http_sse_stream_decodes_utf8_and_tracks_event_id() -> None:
    with running_server(FakeSignalHandler) as sig:
        stream = SignalEventStream(f"http://127.0.0.1:{sig.server_port}")
        events = list(stream._connect_once())
        assert [event.event for event in events] == ["receive", "receive"]
        assert events[0].id == "1770000000000-1"
        assert events[0].json()["envelope"]["dataMessage"]["message"] == "来自真实本地 HTTP 的中文消息"
        assert events[1].id == "1770000000000-3"
        assert stream.last_event_id == "1770000000000-3"
        # The first request must use an unknown id so signal-cli replays buffered events.
        first_headers = sig.requests[0]
        assert first_headers["path"] == "/api/v1/events"
        assert first_headers["last_event_id"] == "0"
        # Second connection carries the id from the last dispatched event.
        second = list(stream._connect_once())
        assert len(second) == 2
        assert sig.requests[1]["last_event_id"] == "1770000000000-3"


def test_real_http_rpc_error_shape(tmp_path: Path) -> None:
    with running_server(FakeSignalHandler) as sig:
        rpc = SignalRpcClient(f"http://127.0.0.1:{sig.server_port}")
        try:
            rpc._post("doesNotExist")
            raise AssertionError("expected rpc error")
        except Exception as exc:
            assert "Method not implemented" in str(exc)
