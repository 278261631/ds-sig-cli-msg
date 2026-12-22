"""Background Signal ↔ DeepSeek assistant service shared by the CLI and GUI."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

from .bridge import Bridge
from .config import Config
from .dsh_bridge import create_chat_backend
from .errors import BridgeError, SignalError
from .runtime import Runtime, locate_runtime
from .signal_cli import ManagedSignalDaemon, SignalEventStream, SignalRpcClient
from .store import Store

logger = logging.getLogger(__name__)


class ServiceState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


@dataclass(frozen=True)
class ServiceSnapshot:
    state: ServiceState
    detail: str
    updated_at: float


class BridgeService:
    """Run the bridge in the calling thread and expose a thread-safe snapshot.

    The GUI executes ``run`` in a worker thread, polls ``snapshot`` for status,
    and calls ``request_stop`` from the UI thread. ``request_stop`` terminates
    the JVM to unblock SSE/socket I/O; ``run`` still owns complete resource
    cleanup in its ``finally`` block.
    """

    def __init__(
        self,
        config: Config,
        *,
        runtime: Runtime | None = None,
        on_change: Callable[[ServiceSnapshot], None] | None = None,
    ):
        self.config = config
        self.runtime = runtime
        self.on_change = on_change
        self.stop_event = threading.Event()
        self._lock = threading.Lock()
        self._daemon: ManagedSignalDaemon | None = None
        self._snapshot = ServiceSnapshot(ServiceState.STOPPED, "助手已停止", time.time())

    @property
    def snapshot(self) -> ServiceSnapshot:
        with self._lock:
            return self._snapshot

    def _notify(self, snapshot: ServiceSnapshot) -> None:
        if self.on_change is None:
            return
        try:
            self.on_change(snapshot)
        except Exception:  # a UI callback must never kill the bridge worker
            logger.exception("服务状态回调失败。")

    def _set_state(self, state: ServiceState, detail: str) -> ServiceSnapshot:
        snapshot = ServiceSnapshot(state=state, detail=detail, updated_at=time.time())
        with self._lock:
            self._snapshot = snapshot
        self._notify(snapshot)
        return snapshot

    def request_stop(self) -> None:
        """Request a clean stop from any thread and unblock pending I/O."""

        self.stop_event.set()
        with self._lock:
            daemon = self._daemon
            active = self._snapshot.state in {ServiceState.STARTING, ServiceState.RUNNING}
            if active:
                self._snapshot = ServiceSnapshot(
                    ServiceState.STOPPING, "正在停止助手…", time.time()
                )
                pending = self._snapshot
            else:
                pending = None
        if pending is not None:
            self._notify(pending)
        if daemon is not None:
            daemon.terminate_process()

    def run(self) -> ServiceSnapshot:
        """Run until requested to stop or an error occurs. Never raises for expected failures."""

        store: Store | None = None
        daemon: ManagedSignalDaemon | None = None
        rpc: SignalRpcClient | None = None
        deepseek: Any = None
        bridge: Any = None
        stream: SignalEventStream | None = None
        final_state = ServiceState.STOPPED
        final_detail = "助手已停止"
        self._set_state(ServiceState.STARTING, "正在启动 Signal 与 DeepSeek…")
        try:
            runtime = self.runtime or locate_runtime(self.config.root)
            store = Store(self.config.state_db)
            daemon = ManagedSignalDaemon(runtime, self.config)
            rpc = SignalRpcClient(self.config.rpc_base_url)
            deepseek, _chat_target = create_chat_backend(self.config)
            stream = SignalEventStream(self.config.rpc_base_url, stop_event=self.stop_event)
            bridge = Bridge(self.config, deepseek, rpc, store)
            with self._lock:
                self._daemon = daemon
            if self.stop_event.is_set():
                return self.snapshot

            daemon.start()
            if self.stop_event.is_set():
                return self.snapshot

            if self.config.signal_self_chat_enabled:
                since = bridge.ensure_self_chat_since()
                if getattr(deepseek, "uses_dsh_session", False):
                    running_detail = f"Note to Self → {deepseek.label}"
                else:
                    running_detail = f"Note to Self 全部接管 · 前缀 {self.config.signal_self_chat_prefix}"
                logger.info(
                    "Note to Self 全部接管模式已启动；对话目标=%s；回复前缀=%r；"
                    "忽略启用前旧笔记（%s 之后才算新消息）；按 Ctrl+C 停止。",
                    getattr(deepseek, "label", "独立 DeepSeek API 对话"),
                    self.config.signal_self_chat_prefix,
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(since / 1000)),
                )
            else:
                running_detail = (
                    f"独立机器人白名单模式 · {len(self.config.signal_allowed_senders)} 个发件人"
                )
                logger.info(
                    "Signal ↔ DeepSeek 双向助手已启动；白名单 %d 个；按 Ctrl+C 停止。",
                    len(self.config.signal_allowed_senders),
                )
            self._set_state(ServiceState.RUNNING, running_detail)

            for event in stream.events():
                if self.stop_event.is_set():
                    break
                try:
                    payload = event.json()
                except ValueError:
                    logger.warning("忽略无法解析的 signal-cli 事件（id=%s）。", event.id)
                    continue
                try:
                    bridge.handle_event(payload)
                except Exception:
                    # One malformed/unexpected event must not stop the assistant.
                    logger.exception("处理 Signal 事件时出现未预期错误，服务继续运行。")
        except KeyboardInterrupt:
            logger.info("收到停止信号，正在关闭。")
        except SignalError as exc:
            if self.stop_event.is_set():
                logger.info("助手在启动/运行中被停止。")
            else:
                final_state = ServiceState.ERROR
                final_detail = str(exc)
                logger.error("%s", exc)
        except BridgeError as exc:
            if not self.stop_event.is_set():
                final_state = ServiceState.ERROR
                final_detail = str(exc)
                logger.error("%s", exc)
        except Exception as exc:
            if not self.stop_event.is_set():
                final_state = ServiceState.ERROR
                final_detail = f"{type(exc).__name__}: {exc}"
                logger.exception("助手服务发生未预期错误。")
        finally:
            self.stop_event.set()
            backend_closer = getattr(bridge, "close", None) if bridge is not None else None
            if not callable(backend_closer) and deepseek is not None:
                backend_closer = getattr(deepseek, "close", None)
            for closer in (
                stream.close if stream is not None else None,
                rpc.close if rpc is not None else None,
                backend_closer,
                daemon.stop if daemon is not None else None,
                store.close if store is not None else None,
            ):
                if closer is None:
                    continue
                try:
                    closer()
                except Exception:
                    logger.exception("关闭助手资源时发生错误。")
            with self._lock:
                self._daemon = None
            snapshot = self._set_state(final_state, final_detail)
            logger.info("Signal ↔ DeepSeek 双向助手已停止。")
            return snapshot
