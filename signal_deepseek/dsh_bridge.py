"""Selection and client for talking through live DSH workspace sessions."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

from .config import Config
from .deepseek import DeepSeekClient
from .errors import ConfigError, DeepSeekError


class DshAdapterError(DeepSeekError):
    """The local DSH adapter is unavailable or rejected a request."""


@dataclass(frozen=True)
class ChatTarget:
    """Persisted conversation target. ``auto`` follows the workspace's active session."""

    backend: str = "deepseek"
    workspace_path: str = ""
    workspace_id: str = ""
    session_id: str = "auto"

    @property
    def is_dsh(self) -> bool:
        return self.backend == "dsh_session" and bool(self.workspace_path)

    @property
    def workspace_name(self) -> str:
        return Path(self.workspace_path).name if self.workspace_path else "未选择工作区"

    @property
    def label(self) -> str:
        if not self.is_dsh:
            return "独立 DeepSeek 对话"
        session = "自动 · 最后活跃" if self.session_id == "auto" else self.session_id[:14]
        return f"DSH · {self.workspace_name} · {session}"


def _target_file(root: Path) -> Path:
    return root / "state" / "chat-target.json"


def load_chat_target(root: Path) -> ChatTarget:
    path = _target_file(root)
    if not path.is_file():
        return ChatTarget()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        backend = str(raw.get("backend", "deepseek"))
        if backend not in {"deepseek", "dsh_session"}:
            backend = "deepseek"
        workspace = str(raw.get("workspace_path", "")).strip()
        session = str(raw.get("session_id", "auto")).strip() or "auto"
        if backend == "dsh_session" and not workspace:
            return ChatTarget()
        return ChatTarget(
            backend=backend,
            workspace_path=workspace,
            workspace_id=str(raw.get("workspace_id", "")),
            session_id=session,
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return ChatTarget()


def save_chat_target(root: Path, target: ChatTarget) -> None:
    path = _target_file(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "backend": target.backend,
        "workspace_path": target.workspace_path,
        "workspace_id": target.workspace_id,
        "session_id": target.session_id or "auto",
    }
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


class DshAdapterClient:
    """Authenticated requests to the loopback-only DSH Host adapter plugin."""

    def __init__(self, config: Config, session: requests.Session | None = None):
        self.base_url = config.dsh_adapter_url.rstrip("/")
        self.token_file = config.dsh_adapter_token_file
        self.timeout = config.dsh_request_timeout_seconds
        self._session = session or requests.Session()
        self._owns_session = session is None

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def _headers(self) -> dict[str, str]:
        try:
            token = self.token_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise DshAdapterError(
                "DSH 适配器令牌文件不存在；请确认 DSH 的 Signal bridge adapter 插件已加载。"
            ) from exc
        if not token:
            raise DshAdapterError("DSH 适配器令牌为空；请重新加载适配器插件。")
        return {"Authorization": f"Bearer {token}", "Accept": "application/json"}

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None, *, timeout: float | None = None
    ) -> dict[str, Any]:
        try:
            response = self._session.request(
                method,
                self.base_url + path,
                headers=self._headers(),
                json=payload,
                timeout=(3, timeout or self.timeout),
            )
        except requests.Timeout as exc:
            raise DshAdapterError("等待 DSH 会话响应超时；任务可能仍在该会话中运行。") from exc
        except requests.RequestException as exc:
            raise DshAdapterError(f"无法连接 DSH 桥接适配器：{type(exc).__name__}") from exc
        try:
            body = response.json()
        except ValueError as exc:
            raise DshAdapterError(f"DSH 适配器返回 HTTP {response.status_code}，不是有效 JSON。") from exc
        if not isinstance(body, dict):
            raise DshAdapterError("DSH 适配器返回格式异常。")
        if not response.ok:
            error = body.get("error")
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise DshAdapterError(f"DSH 适配器错误（HTTP {response.status_code}）：{message}")
        return body

    def health(self) -> dict[str, Any]:
        return self._request("GET", "/v1/health", timeout=3)

    def list_targets(self) -> dict[str, Any]:
        # Listing wakes durable summaries and title snapshots; on a busy DSH
        # host this can take several seconds even though the adapter is local.
        body = self._request("GET", "/v1/targets", timeout=25)
        if not isinstance(body.get("workspaces"), list):
            raise DshAdapterError("DSH 适配器没有返回工作区列表。")
        return body

    def prompt(self, workspace_path: str, session_id: str, text: str, *, timeout: float | None = None) -> dict[str, Any]:
        effective_timeout = timeout or self.timeout
        body = self._request(
            "POST",
            "/v1/prompt",
            {
                "workspacePath": workspace_path,
                "sessionId": session_id or "auto",
                "text": text,
                "mode": "queue",
                "timeoutMs": max(1000, int(effective_timeout * 1000) - 5000),
            },
            timeout=effective_timeout,
        )
        if not isinstance(body.get("ok"), bool):
            raise DshAdapterError("DSH 适配器返回了无法识别的结果。")
        return body


class DshSessionChat:
    """Bridge backend that injects into an existing DSH session instead of calling DeepSeek directly."""

    uses_dsh_session = True

    def __init__(self, config: Config, target: ChatTarget):
        if not target.is_dsh:
            raise ConfigError("尚未选择 DSH 工作区。")
        self.config = config
        self.target = target
        self.client = DshAdapterClient(config)
        self.label = target.label

    def close(self) -> None:
        self.client.close()

    def ask(self, user_text: str, history: Any = None) -> str:
        try:
            result = self.client.prompt(self.target.workspace_path, self.target.session_id, user_text)
        except DshAdapterError as exc:
            raise DshAdapterError(str(exc)) from exc
        if result.get("ok") and isinstance(result.get("reply"), str) and result["reply"].strip():
            return result["reply"].strip()
        status = result.get("status")
        if status == "input-required":
            return "这条 DSH 会话正在等待你在桌面端确认或回答问题；请在 DSH 界面处理后，再给我发消息。"
        if status == "timeout":
            return "这条 DSH 会话仍在处理中，等待时间内还没有最终回答。请稍后在桌面 DSH 查看结果。"
        if status == "empty-reply":
            return "DSH 会话本轮已经结束，但没有可发送的最终文本回答。"
        raise DshAdapterError(f"DSH 会话未返回可用回答（status={status}）。")


def create_chat_backend(config: Config, target: ChatTarget | None = None) -> tuple[Any, ChatTarget]:
    resolved = target or load_chat_target(config.root)
    if resolved.is_dsh:
        return DshSessionChat(config, resolved), resolved
    return DeepSeekClient(config), resolved
