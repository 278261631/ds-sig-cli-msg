"""signal-cli transport: one-shot sends, local RPC, SSE and managed daemon."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from queue import Empty, Queue
from typing import Any
from uuid import uuid4

import requests

from .config import Config
from .errors import SignalError, SignalRpcError, SignalStreamError
from .runtime import Runtime, run_signal_cli

logger = logging.getLogger(__name__)

_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_LINK_URI_RE = re.compile(r"sgnl://linkdevice\?[^\s\"']+")
_MAX_DAEMON_LOG_BYTES = 5 * 1024 * 1024
_EXIT_HINTS = {
    4: "收件人身份密钥不受信任，请先在手机 Signal 核对安全号码",
    5: "Signal 服务器限流",
    6: "Signal 拒绝了 CAPTCHA 验证",
}


@dataclass(frozen=True)
class SendTarget:
    note_to_self: bool
    recipient: str | None = None


@dataclass(frozen=True)
class SseEvent:
    id: str | None
    event: str
    data: str

    def json(self) -> Any:
        return json.loads(self.data)


def _clip(text: str, limit: int = 600) -> str:
    clean = _ANSI_RE.sub("", text).strip()
    return clean if len(clean) <= limit else clean[:limit] + "…"


class SignalRpcClient:
    """JSON-RPC over signal-cli's loopback-only HTTP endpoint."""

    def __init__(
        self,
        base_url: str,
        session: requests.Session | None = None,
        timeout: float = 15.0,
    ):
        self.base_url = base_url.rstrip("/")
        self._session = session or requests.Session()
        self._owns_session = session is None
        self.timeout = timeout

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> SignalRpcClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _post(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> Any:
        request_id = f"bridge-{uuid4().hex}"
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            payload["params"] = dict(params)
        try:
            response = self._session.post(
                f"{self.base_url}/api/v1/rpc",
                json=payload,
                timeout=timeout or self.timeout,
            )
        except requests.Timeout as exc:
            raise SignalRpcError(f"调用 signal-cli {method} 超时。") from exc
        except requests.RequestException as exc:
            raise SignalRpcError(f"无法连接本机 signal-cli 的 RPC 端口：{type(exc).__name__}") from exc

        if response.status_code == 201 and not response.content:
            return None
        if response.status_code != 200:
            raise SignalRpcError(f"signal-cli RPC 返回 HTTP {response.status_code}。")
        try:
            body = response.json()
        except ValueError as exc:
            raise SignalRpcError("signal-cli RPC 返回的不是有效 JSON。") from exc
        if not isinstance(body, dict):
            raise SignalRpcError("signal-cli RPC 返回格式异常。")
        error = body.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            message = str(error.get("message") or "未知 JSON-RPC 错误")
            raise SignalRpcError(f"signal-cli 返回错误（{code}）：{_clip(message)}", code)
        if error is not None:
            raise SignalRpcError(f"signal-cli 返回错误：{_clip(str(error))}")
        return body.get("result")

    def send_message(
        self,
        text: str,
        *,
        recipient: str | None = None,
        note_to_self: bool = False,
        timeout: float | None = None,
    ) -> Any:
        if not text:
            raise SignalRpcError("拒绝通过 Signal 发送空消息。")
        params: dict[str, Any] = {"message": text}
        if note_to_self:
            params["noteToSelf"] = True
        elif recipient:
            params["recipient"] = [recipient]
        else:
            raise SignalRpcError("发送目标为空：必须提供 recipient 或 note_to_self。")
        result = self._post("send", params, timeout=timeout or max(self.timeout, 60))
        self.validate_send_result(result)
        return result

    @staticmethod
    def validate_send_result(result: Any) -> None:
        if not isinstance(result, dict):
            return
        items = result.get("results")
        if not isinstance(items, list):
            return
        failures = [
            str(item.get("type") or "UNKNOWN")
            for item in items
            if not isinstance(item, dict) or item.get("type") != "SUCCESS"
        ]
        if failures:
            raise SignalRpcError("Signal 消息投递失败：" + ", ".join(failures))

    def check_health(self, timeout: float = 1.0) -> bool:
        try:
            response = self._session.get(f"{self.base_url}/api/v1/check", timeout=timeout)
        except requests.RequestException:
            return False
        return response.status_code == 200


def parse_sse_lines(lines: Iterable[str]) -> Iterator[SseEvent]:
    """Parse a Server-Sent Events byte stream already decoded as UTF-8 lines."""

    event_type: str | None = None
    data_lines: list[str] = []
    last_event_id: str | None = None
    for raw_line in lines:
        line = raw_line.rstrip("\r\n")
        if line == "":
            if data_lines:
                yield SseEvent(
                    id=last_event_id,
                    event=event_type or "message",
                    data="\n".join(data_lines),
                )
            event_type = None
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        field, separator, value = line.partition(":")
        if separator and value.startswith(" "):
            value = value[1:]
        if field == "data":
            data_lines.append(value)
        elif field == "event":
            event_type = value
        elif field == "id" and "\x00" not in value:
            last_event_id = value


class SignalEventStream:
    """Reconnecting client for GET /api/v1/events (SSE, UTF-8)."""

    def __init__(
        self,
        base_url: str,
        *,
        session: requests.Session | None = None,
        connect_timeout: float = 5.0,
        read_timeout: float = 45.0,
        reconnect_delay: float = 1.0,
        max_reconnect_delay: float = 30.0,
        stop_event: threading.Event | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self._session = session or requests.Session()
        self._owns_session = session is None
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.reconnect_delay = reconnect_delay
        self.max_reconnect_delay = max_reconnect_delay
        self.stop_event = stop_event or threading.Event()
        # "0" is deliberately unknown to signal-cli. Its SSE implementation
        # then replays all buffered events; the SQLite dedupe table prevents
        # duplicate replies after a bridge or daemon restart.
        self.last_event_id: str | None = "0"

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def _connect_once(self) -> Iterator[SseEvent]:
        headers = {
            "Accept": "text/event-stream",
            "Cache-Control": "no-cache",
            "Last-Event-ID": self.last_event_id or "0",
        }
        response = None
        try:
            response = self._session.get(
                f"{self.base_url}/api/v1/events",
                headers=headers,
                stream=True,
                timeout=(self.connect_timeout, self.read_timeout),
            )
            if response.status_code != 200:
                raise SignalStreamError(f"signal-cli 事件接口返回 HTTP {response.status_code}。")
            byte_lines = response.iter_lines(chunk_size=512, decode_unicode=False)
            text_lines = (
                raw.decode("utf-8", errors="replace") for raw in byte_lines if raw is not None
            )
            for event in parse_sse_lines(text_lines):
                if event.id is not None:
                    self.last_event_id = event.id
                if event.event == "receive":
                    yield event
        except SignalStreamError:
            raise
        except requests.RequestException as exc:
            raise SignalStreamError(f"signal-cli 事件流连接异常：{type(exc).__name__}") from exc
        finally:
            if response is not None:
                response.close()

    def events(self) -> Iterator[SseEvent]:
        delay = self.reconnect_delay
        while not self.stop_event.is_set():
            disconnected = False
            try:
                for event in self._connect_once():
                    delay = self.reconnect_delay
                    yield event
                logger.warning("signal-cli 事件流已关闭，准备重连。")
                disconnected = True
            except SignalStreamError as exc:
                logger.warning("signal-cli 事件流中断：%s；准备重连。", exc)
                disconnected = True
            if self.stop_event.is_set():
                break
            # A clean EOF usually means the daemon went away too. Back off in
            # both cases so a broken endpoint cannot cause a busy loop.
            if disconnected and self.stop_event.wait(delay):
                break
            delay = min(delay * 2, self.max_reconnect_delay)


class SignalCliRunner:
    """One-shot CLI sends through a captured, killable JVM subprocess."""

    def __init__(self, runtime: Runtime, config: Config):
        self.runtime = runtime
        self.config = config

    def send(self, text: str, target: SendTarget, *, timeout: float = 120.0) -> str:
        self.config.require_account()
        if not text:
            raise SignalError("拒绝发送空消息。")
        args = [
            "--data-dir",
            str(self.config.signal_data_dir),
            "-a",
            self.config.signal_account,
            "send",
            "--message-from-stdin",
        ]
        if target.note_to_self:
            args.append("--note-to-self")
        elif target.recipient:
            args.append(target.recipient)
        else:
            raise SignalError("发送目标为空。")
        try:
            completed = run_signal_cli(
                self.runtime,
                args,
                timeout=timeout,
                input_bytes=text.encode("utf-8"),
            )
        except subprocess.TimeoutExpired as exc:
            raise SignalError("signal-cli 发送超时。") from exc
        except OSError as exc:
            raise SignalError(f"无法启动 signal-cli：{exc}") from exc
        stdout = completed.stdout.decode("utf-8", errors="replace")
        stderr = completed.stderr.decode("utf-8", errors="replace")
        if completed.returncode != 0:
            hint = _EXIT_HINTS.get(completed.returncode)
            detail = _clip(stderr or stdout)
            message = f"signal-cli 发送失败（退出码 {completed.returncode}）"
            if hint:
                message += f"：{hint}"
            if detail:
                message += f"。{detail}"
            raise SignalError(message)
        return stdout.strip()

    def list_accounts(self) -> str:
        completed = run_signal_cli(
            self.runtime,
            ["--data-dir", str(self.config.signal_data_dir), "listAccounts"],
            timeout=30,
        )
        output = completed.stdout.decode("utf-8", errors="replace").strip()
        error = completed.stderr.decode("utf-8", errors="replace").strip()
        if completed.returncode != 0:
            raise SignalError(f"读取本地 Signal 账号失败：{_clip(error or output)}")
        return output


class ManagedSignalDaemon:
    """Start signal-cli daemon on loopback, wait for health, and stop its JVM."""

    def __init__(
        self,
        runtime: Runtime,
        config: Config,
        *,
        rpc_client: SignalRpcClient | None = None,
    ):
        self.runtime = runtime
        self.config = config
        self.process: subprocess.Popen[bytes] | None = None
        self._log_file: Any = None
        self._rpc_client = rpc_client
        self._owns_rpc_client = rpc_client is None
        self.log_path = config.root / "logs" / "signal-cli.log"

    def _log_tail(self, limit: int = 1400) -> str:
        try:
            text = self.log_path.read_bytes().decode("utf-8", errors="replace")
        except OSError:
            return ""
        return _clip(text[-2800:], limit)

    def _prepare_log(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.log_path.stat().st_size > _MAX_DAEMON_LOG_BYTES:
                rotated = self.log_path.with_suffix(".log.1")
                rotated.unlink(missing_ok=True)
                self.log_path.replace(rotated)
        except OSError:
            pass
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        self._log_file = open(self.log_path, "ab", buffering=0)
        self._log_file.write(f"\n--- bridge daemon start {stamp} ---\n".encode("utf-8"))

    def start(self) -> None:
        if self.process is not None:
            return
        self.config.require_account()
        if self._rpc_client is None:
            self._rpc_client = SignalRpcClient(self.config.rpc_base_url)
        rpc = self._rpc_client
        self._prepare_log()
        args = [
            "--data-dir",
            str(self.config.signal_data_dir),
            "-a",
            self.config.signal_account,
            "daemon",
            f"--http=127.0.0.1:{self.config.signal_port}",
            "--receive-mode=on-start",
            "--no-receive-stdout",
        ]
        try:
            self.process = subprocess.Popen(
                [*self.runtime.command_prefix(), *args],
                stdin=subprocess.DEVNULL,
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                env=self.runtime.env(),
                cwd=str(self.config.root),
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            self._close_log()
            raise SignalError(f"无法启动 signal-cli daemon：{exc}") from exc

        deadline = time.monotonic() + self.config.signal_daemon_start_timeout
        while time.monotonic() < deadline:
            exit_code = self.process.poll()
            if exit_code is not None:
                tail = self._log_tail()
                self._cleanup_after_start_failure()
                raise SignalError(
                    f"signal-cli daemon 启动失败（退出码 {exit_code}）。{tail or '详见 logs/signal-cli.log'}"
                )
            if rpc.check_health(timeout=0.75):
                logger.info("signal-cli daemon 已就绪：%s", self.config.rpc_base_url)
                return
            time.sleep(0.25)

        self.stop()
        raise SignalError(
            f"等待 signal-cli daemon 就绪超时（{self.config.signal_daemon_start_timeout:g} 秒）。"
            f"日志：{self._log_tail() or '无输出'}"
        )

    def _close_log(self) -> None:
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    def _cleanup_after_start_failure(self) -> None:
        self.process = None
        self._close_log()
        if self._owns_rpc_client and self._rpc_client is not None:
            self._rpc_client.close()
            self._rpc_client = None

    def terminate_process(self) -> None:
        """Ask the JVM to exit without closing resources another thread is using.

        Called from the GUI stop action while the service thread may be blocked
        in SSE reading or daemon startup. The service thread still performs the
        full ``stop()`` cleanup and wait in its ``finally`` block.
        """

        process = self.process
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
        except OSError:
            pass

    def stop(self) -> None:
        process = self.process
        if process is not None:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    process.kill()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        logger.error("signal-cli daemon 未能在超时内退出。")
            self.process = None
        self._close_log()
        if self._owns_rpc_client and self._rpc_client is not None:
            self._rpc_client.close()
            self._rpc_client = None

    def __enter__(self) -> ManagedSignalDaemon:
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stop()


def _render_link_qr(uri: str, qr_path: Path) -> bool:
    try:
        import qrcode

        qr_path.parent.mkdir(parents=True, exist_ok=True)
        image = qrcode.make(uri)
        image.save(qr_path)
        return True
    except Exception as exc:  # optional convenience; signal-cli may already print a QR
        logger.warning("生成关联二维码 PNG 失败：%s", exc)
        return False


def _open_link_qr(qr_path: Path) -> bool:
    """Open the local PNG in the default Windows image viewer, if possible."""

    if os.name != "nt":
        return False
    startfile = getattr(os, "startfile", None)
    if startfile is None:
        return False
    try:
        startfile(str(qr_path))
        return True
    except OSError as exc:
        logger.warning("自动打开二维码图片失败：%s", exc)
        return False


def link_account(
    runtime: Runtime,
    config: Config,
    *,
    name: str = "deepseek-bridge",
    wait_seconds: float | None = None,
    open_image: bool = True,
    echo: Any = print,
) -> int:
    """Run signal-cli link, render its URI as a local PNG, wait for the phone."""

    config.signal_data_dir.mkdir(parents=True, exist_ok=True)
    qr_path = config.root / "state" / "signal-link.qr.png"
    args = [
        *runtime.command_prefix(),
        "--data-dir",
        str(config.signal_data_dir),
        "link",
        "-n",
        name,
    ]
    try:
        process = subprocess.Popen(
            args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=runtime.env(),
            cwd=str(config.root),
        )
    except OSError as exc:
        raise SignalError(f"无法启动 signal-cli link：{exc}") from exc

    uri: str | None = None
    output_lines: Queue[bytes | None] = Queue()

    def _pump_output() -> None:
        assert process.stdout is not None
        try:
            for raw in iter(process.stdout.readline, b""):
                output_lines.put(raw)
        finally:
            output_lines.put(None)

    threading.Thread(target=_pump_output, name="signal-link-output", daemon=True).start()
    deadline = time.monotonic() + wait_seconds if wait_seconds is not None else None
    tail: list[str] = []
    timed_out = False
    return_code: int | None = None
    try:
        while True:
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                break
            try:
                raw_line = output_lines.get(timeout=0.2)
            except Empty:
                continue
            if raw_line is None:
                break
            line = raw_line.decode("utf-8", errors="replace")
            clean = _ANSI_RE.sub("", line).rstrip("\r\n")
            match = _LINK_URI_RE.search(clean)
            if match and uri is None:
                uri = match.group(0)
                if _render_link_qr(uri, qr_path):
                    echo("")
                    echo("请立即用手机上的 Signal 扫描下面的二维码：")
                    echo(f"  {qr_path}")
                    if open_image and _open_link_qr(qr_path):
                        echo("二维码图片已在默认图片查看器中打开；若窗口没有弹出，请手动打开上面的路径。")
                    else:
                        echo("请打开上面的图片路径，用手机扫描其中的二维码。")
                    echo("二维码有时效，请勿分享给他人。")
                    echo("等待手机确认关联……（按 Ctrl+C 可取消）")
                    echo("")
                else:
                    # PNG rendering is only a convenience. Never swallow the
                    # provisioning URI if Pillow/qrcode is unavailable.
                    echo("请在手机 Signal 中打开“关联新设备”，并使用以下链接：")
                    echo(clean)
                continue
            if clean.strip():
                tail.append(clean.strip())
                tail = tail[-5:]
                echo(clean)
        if not timed_out:
            return_code = process.wait(timeout=5)
    except KeyboardInterrupt:
        echo("\n已取消关联。")
        return 130
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
        try:
            qr_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("未能删除临时关联二维码：%s", qr_path)

    if timed_out:
        echo(f"等待扫码超过 {wait_seconds:g} 秒，已取消关联。请重新运行 link。")
        return 1
    if return_code != 0:
        detail = f"：{tail[-1]}" if tail else ""
        raise SignalError(
            f"signal-cli link 未成功（退出码 {return_code}）{detail}。请检查网络后重试。"
        )
    echo("Signal 账号关联成功。")
    return 0
