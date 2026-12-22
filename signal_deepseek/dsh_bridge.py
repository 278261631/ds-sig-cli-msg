"""Selection and client for talking through live DSH workspace sessions."""

from __future__ import annotations

import json
import os
import time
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


def default_chat_target(root: Path) -> ChatTarget:
    """Default to the current project's DSH workspace, following its active session."""

    return ChatTarget(
        backend="dsh_session",
        workspace_path=str(root.resolve()),
        session_id="auto",
    )


def load_chat_target(root: Path) -> ChatTarget:
    path = _target_file(root)
    if not path.is_file():
        return default_chat_target(root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        backend = str(raw.get("backend", "deepseek"))
        if backend not in {"deepseek", "dsh_session"}:
            backend = "deepseek"
        workspace = str(raw.get("workspace_path", "")).strip()
        session = str(raw.get("session_id", "auto")).strip() or "auto"
        if backend == "dsh_session" and not workspace:
            return default_chat_target(root)
        return ChatTarget(
            backend=backend,
            workspace_path=workspace,
            workspace_id=str(raw.get("workspace_id", "")),
            session_id=session,
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return default_chat_target(root)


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


@dataclass(frozen=True)
class CommandResult:
    reply: str
    reload_backend: bool = False


class DshCommandProcessor:
    """Bridge-level control commands entered in the Signal conversation as ``dsh:...``."""

    PREFIX = "dsh:"

    MENU_TTL_SECONDS = 300

    def __init__(self, config: Config, store: Any = None):
        self.config = config
        self.store = store

    def handles(self, text: str, conversation_id: str = "") -> bool:
        lowered = text.strip().lower()
        if lowered == "dsh" or lowered.startswith(self.PREFIX):
            return True
        return bool(conversation_id and self._load_menu(conversation_id) is not None)

    def _menu_key(self, conversation_id: str) -> str:
        return "dsh_menu|" + conversation_id

    def _clear_menu(self, conversation_id: str) -> None:
        if self.store is not None and conversation_id:
            self.store.set_meta(self._menu_key(conversation_id), "")

    def _set_menu(self, conversation_id: str, state: str, payload: dict[str, Any]) -> None:
        if self.store is None or not conversation_id:
            return
        value = json.dumps({"state": state, "payload": payload, "expires_at": time.time() + self.MENU_TTL_SECONDS}, ensure_ascii=False)
        self.store.set_meta(self._menu_key(conversation_id), value)

    def _load_menu(self, conversation_id: str) -> dict[str, Any] | None:
        if self.store is None or not conversation_id:
            return None
        raw = self.store.get_meta(self._menu_key(conversation_id))
        if not raw:
            return None
        try:
            menu = json.loads(raw)
        except (ValueError, TypeError):
            self._clear_menu(conversation_id)
            return None
        if not isinstance(menu, dict) or menu.get("expires_at", 0) <= time.time():
            self._clear_menu(conversation_id)
            return None
        return menu

    def _client(self) -> DshAdapterClient:
        return DshAdapterClient(self.config)

    @staticmethod
    def _workspace_display(workspace: dict[str, Any]) -> str:
        title = workspace.get("title") or Path(str(workspace.get("path") or "")).name
        return f"{title} — {workspace.get('path')}"

    @staticmethod
    def _match_workspace(workspaces: list[dict[str, Any]], query: str) -> tuple[list[dict[str, Any]], str]:
        raw = query.strip().strip("`\"'")
        if not raw:
            return [], ""
        low = raw.lower()
        exact = [
            w for w in workspaces
            if low in {
                str(w.get("workspaceId", "")).lower(),
                str(w.get("title", "")).lower(),
                str(w.get("path", "")).lower().rstrip("\\/"),
            }
        ]
        if exact:
            return exact, "exact"
        partial = [
            w for w in workspaces
            if low in str(w.get("title", "")).lower() or low in str(w.get("path", "")).lower()
        ]
        return partial, "partial"

    def _resolve_current_workspace(self, targets: dict[str, Any], target: ChatTarget) -> dict[str, Any] | None:
        wanted = target.workspace_path.lower().rstrip("\\/")
        return next(
            (w for w in targets.get("workspaces", []) if str(w.get("path", "")).lower().rstrip("\\/") == wanted),
            None,
        )

    @staticmethod
    def _session_title(session: dict[str, Any]) -> str:
        if session.get("title"):
            return str(session["title"])
        return "空白会话" if session.get("blank") else "未命名会话"

    def _workspaces_reply(self, targets: dict[str, Any]) -> str:
        workspaces = targets.get("workspaces", [])
        lines = ["可用的 DSH 工作区（用 dsh:use <标题或路径> 切换）："]
        for index, workspace in enumerate(workspaces, 1):
            lines.append(f"{index}. {self._workspace_display(workspace)}")
        return "\n".join(lines)

    def _status_reply(self, target: ChatTarget) -> str:
        if not target.is_dsh:
            return "当前对话目标：独立 DeepSeek 对话（直接调用 DeepSeek API）。\n发送 dsh:workspaces 查看 DSH 工作区；dsh:help 查看全部控制命令。"
        client = self._client()
        try:
            targets = client.list_targets()
        finally:
            client.close()
        workspace = self._resolve_current_workspace(targets, target)
        if workspace is None:
            return f"当前保存的目标工作区已不存在：{target.workspace_path}\n请用 dsh:use 重新选择。"
        auto = target.session_id == "auto"
        sid = workspace.get("activeSessionId") if auto else target.session_id
        session = next((s for s in workspace.get("sessions", []) if s.get("sessionId") == sid), None)
        lines = [
            "当前对话目标：DSH 工作区 Session",
            f"工作区：{workspace.get('title')} — {workspace.get('path')}",
            f"Session：{'自动跟随最后活跃' if auto else '固定'}",
        ]
        if session:
            lines.append(f"实际目标：{self._session_title(session)} [{str(sid).removeprefix('session-')[:8]}]" + (" · 运行中" if session.get("running") else ""))
        else:
            lines.append("实际目标：暂无可用 Session（可先 dsh:sessions 查看）")
        lines.append("发送 dsh:sessions 可切换或固定；dsh:auto 恢复自动跟随；dsh:off 回到独立 DeepSeek。")
        return "\n".join(lines)

    def _sessions_reply(self, targets: dict[str, Any], workspace: dict[str, Any], target: ChatTarget) -> str:
        lines = [f"工作区 {workspace.get('title')} 的 Session（dsh:session <短ID或完整ID> 固定）："]
        active = workspace.get("activeSessionId")
        lines.append("[auto] 自动 · 最后一个活跃 Session" + (f"（当前：{str(active).removeprefix('session-')[:8]}）" if active else "（当前无可用）"))
        sessions = [s for s in workspace.get("sessions", []) if not s.get("archived")]
        sessions.sort(key=lambda s: s.get("updatedAt") or 0, reverse=True)
        if not sessions:
            lines.append("（该工作区还没有 Session）")
        for session in sessions[:20]:
            sid = str(session.get("sessionId") or "")
            short = sid.removeprefix("session-")[:8]
            marks = []
            if session.get("running"):
                marks.append("运行中")
            if session.get("blank"):
                marks.append("空白")
            if target.is_dsh and target.session_id == sid:
                marks.append("已固定")
            elif target.session_id == "auto" and sid == active:
                marks.append("自动目标")
            suffix = " · " + " / ".join(marks) if marks else ""
            lines.append(f"[{short}] {self._session_title(session)}{suffix}")
        if len(sessions) > 20:
            lines.append(f"……共 {len(sessions)} 条，仅显示最近 20 条。")
        return "\n".join(lines)

    def _help_text(self) -> str:
        return "\n".join([
            "dsh: 控制命令（不会发送给模型）",
            "dsh:status — 查看当前后端、工作区与目标 Session",
            "dsh:workspaces — 列出 DSH 工作区",
            "dsh:use <标题或路径> — 切换工作区，Session 重置为自动最后活跃",
            "dsh:sessions — 列出当前工作区的 Session",
            "dsh:session <短ID或完整ID> — 固定到某条 Session",
            "dsh:auto — 恢复自动跟随最后活跃 Session",
            "dsh:off — 回到独立 DeepSeek 对话",
            "dsh:help — 显示本帮助",
            "普通消息不加前缀，直接进入当前对话目标。",
        ])

    def _menu_text(self) -> str:
        target = load_chat_target(self.config.root)
        current = target.label if target.is_dsh else "独立 DeepSeek 对话"
        return "\n".join([
            "DSH 对话控制台（请直接回复序号选择）",
            f"当前对话目标：{current}",
            "",
            "1. 查看当前目标和实际 Session",
            "2. 切换工作区（会恢复自动跟随最后活跃 Session）",
            "3. 选择并固定一条具体 Session",
            "4. 恢复自动跟随最后活跃 Session",
            "5. 切回独立 DeepSeek 对话",
            "0. 退出菜单，继续正常聊天",
            "",
            "菜单 5 分钟内有效；回复 0 可随时退出。",
        ])

    def _workspace_picker_text(self, workspaces: list[dict[str, Any]], purpose: str) -> str:
        title = "选择要切换到的 DSH 工作区" if purpose == "use" else "先选择 Session 所属的 DSH 工作区"
        lines = [f"{title}（请回复序号）："]
        for index, workspace in enumerate(workspaces, 1):
            lines.append(f"{index}. {self._workspace_display(workspace)}")
        lines.extend(["", "0. 取消并退出菜单"])
        return "\n".join(lines)

    def _session_picker_payload(self, workspace: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        sessions = [s for s in workspace.get("sessions", []) if not s.get("archived")]
        sessions.sort(key=lambda s: s.get("updatedAt") or 0, reverse=True)
        return (
            {
                "workspaceId": workspace.get("workspaceId"),
                "title": workspace.get("title"),
                "path": workspace.get("path"),
            },
            sessions[:20],
        )

    def _session_picker_text(self, workspace: dict[str, Any], sessions: list[dict[str, Any]]) -> str:
        lines = [f"工作区 {workspace.get('title')}：请回复要固定的 Session 序号（最近的在前）："]
        if not sessions:
            lines.append("（这个工作区还没有可作为目标的 Session）")
        for index, session in enumerate(sessions, 1):
            short = str(session.get("sessionId") or "").removeprefix("session-")[:8]
            marks = []
            if session.get("running"):
                marks.append("运行中")
            if session.get("blank"):
                marks.append("空白")
            suffix = " · " + " / ".join(marks) if marks else ""
            lines.append(f"{index}. {self._session_title(session)} [{short}]{suffix}")
        lines.extend(["", "0. 取消并退出菜单"])
        return "\n".join(lines)

    def _start_workspace_picker(self, conversation_id: str, purpose: str) -> str:
        client = self._client()
        try:
            targets = client.list_targets()
        except DshAdapterError as exc:
            self._clear_menu(conversation_id)
            return f"无法读取 DSH 工作区：{exc}"
        finally:
            client.close()
        workspaces = targets.get("workspaces", [])
        if not workspaces:
            self._clear_menu(conversation_id)
            return "DSH 当前没有可用工作区。"
        self._set_menu(conversation_id, "pick_workspace", {"purpose": purpose, "workspaces": workspaces})
        return self._workspace_picker_text(workspaces, purpose)

    def _start_session_picker(self, conversation_id: str, target: ChatTarget) -> str:
        client = self._client()
        try:
            targets = client.list_targets()
        except DshAdapterError as exc:
            self._clear_menu(conversation_id)
            return f"无法读取 DSH Session：{exc}"
        finally:
            client.close()
        workspace = self._resolve_current_workspace(targets, target)
        if workspace is None:
            self._clear_menu(conversation_id)
            return "当前保存的工作区已不存在。请发送 dsh 后选择 2 重新切换工作区。"
        info, sessions = self._session_picker_payload(workspace)
        self._set_menu(conversation_id, "pick_session", {"workspace": info, "sessions": sessions})
        return self._session_picker_text(info, sessions)

    def _handle_menu_number(self, choice: int, menu: dict[str, Any], conversation_id: str) -> CommandResult:
        state = str(menu.get("state", "main"))
        payload = menu.get("payload") if isinstance(menu.get("payload"), dict) else {}
        if choice == 0:
            self._clear_menu(conversation_id)
            return CommandResult("已退出 DSH 控制菜单，继续正常聊天。")
        if state == "main":
            if choice == 1:
                self._clear_menu(conversation_id)
                return self.handle("dsh:status", conversation_id) or CommandResult(self._help_text())
            if choice == 2:
                return CommandResult(self._start_workspace_picker(conversation_id, "use"))
            if choice == 3:
                target = load_chat_target(self.config.root)
                if target.is_dsh:
                    return CommandResult(self._start_session_picker(conversation_id, target))
                return CommandResult(self._start_workspace_picker(conversation_id, "session"))
            if choice == 4:
                self._clear_menu(conversation_id)
                return self.handle("dsh:auto", conversation_id) or CommandResult(self._help_text())
            if choice == 5:
                self._clear_menu(conversation_id)
                return self.handle("dsh:off", conversation_id) or CommandResult(self._help_text())
            self._set_menu(conversation_id, state, payload)
            return CommandResult("没有这个选项，请回复菜单中的序号（1–5），或回复 0 退出。\n\n" + self._menu_text())
        if state == "pick_workspace":
            workspaces = payload.get("workspaces", [])
            purpose = str(payload.get("purpose", "use"))
            if not 1 <= choice <= len(workspaces):
                self._set_menu(conversation_id, state, payload)
                return CommandResult(f"序号无效，请回复 1–{len(workspaces)}，或回复 0 退出。\n\n" + self._workspace_picker_text(workspaces, purpose))
            workspace = workspaces[choice - 1]
            if purpose == "use":
                self._clear_menu(conversation_id)
                new_target = ChatTarget(
                    backend="dsh_session",
                    workspace_path=str(workspace.get("path") or ""),
                    workspace_id=str(workspace.get("workspaceId") or ""),
                    session_id="auto",
                )
                save_chat_target(self.config.root, new_target)
                return CommandResult(
                    f"已切换到 DSH 工作区：{workspace.get('title')} — {workspace.get('path')}\n"
                    "Session 模式：自动跟随最后一个活跃的非空未归档 Session。\n"
                    "已退出菜单；现在直接发普通消息即可。",
                    True,
                )
            info, sessions = self._session_picker_payload(workspace)
            self._set_menu(conversation_id, "pick_session", {"workspace": info, "sessions": sessions})
            return CommandResult(self._session_picker_text(info, sessions))
        if state == "pick_session":
            workspace = payload.get("workspace", {})
            sessions = payload.get("sessions", [])
            if not 1 <= choice <= len(sessions):
                self._set_menu(conversation_id, state, payload)
                return CommandResult(f"序号无效，请回复 1–{len(sessions) if sessions else 0}，或回复 0 退出。\n\n" + self._session_picker_text(workspace, sessions))
            session = sessions[choice - 1]
            sid = str(session.get("sessionId") or "")
            self._clear_menu(conversation_id)
            save_chat_target(self.config.root, ChatTarget(
                backend="dsh_session",
                workspace_path=str(workspace.get("path") or ""),
                workspace_id=str(workspace.get("workspaceId") or ""),
                session_id=sid,
            ))
            return CommandResult(
                f"已切换到工作区：{workspace.get('title')} — {workspace.get('path')}\n"
                f"已固定 Session：{self._session_title(session)} [{sid.removeprefix('session-')[:8]}]。\n"
                "已退出菜单；之后普通消息都会进入这条会话。",
                True,
            )
        self._clear_menu(conversation_id)
        return CommandResult(self._help_text())

    def handle(self, text: str, conversation_id: str = "") -> CommandResult | None:
        stripped = text.strip()
        if conversation_id and self._load_menu(conversation_id) is not None and stripped.isdigit():
            menu = self._load_menu(conversation_id)
            if menu is not None:
                return self._handle_menu_number(int(stripped), menu, conversation_id)
        if stripped.lower() == "dsh":
            if conversation_id:
                self._set_menu(conversation_id, "main", {})
            return CommandResult(self._menu_text())
        if conversation_id and self._load_menu(conversation_id) is not None:
            # Any non-numeric message cancels the pending menu. It is then handled
            # normally (or as an explicit legacy dsh: shortcut below).
            self._clear_menu(conversation_id)
        if not stripped.lower().startswith(self.PREFIX):
            return None
        body = stripped[len(self.PREFIX):].strip()
        if not body:
            return CommandResult(self._help_text())
        parts = body.split(maxsplit=1)
        command = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""
        target = load_chat_target(self.config.root)
        if command in {"help", "?"}:
            return CommandResult(self._help_text())
        if command == "status":
            try:
                return CommandResult(self._status_reply(target))
            except DshAdapterError as exc:
                return CommandResult(f"无法读取 DSH 状态：{exc}")
        if command == "off":
            save_chat_target(self.config.root, ChatTarget())
            return CommandResult("已切回独立 DeepSeek 对话。DSH Session 及其历史未被修改。", True)
        if command in {"workspaces", "workspace"}:
            client = self._client()
            try:
                targets = client.list_targets()
            except DshAdapterError as exc:
                return CommandResult(f"无法读取 DSH 工作区：{exc}")
            finally:
                client.close()
            return CommandResult(self._workspaces_reply(targets))
        if command == "use":
            if not argument:
                return CommandResult("用法：dsh:use <工作区标题或路径>。可先发送 dsh:workspaces 查看。")
            client = self._client()
            try:
                targets = client.list_targets()
            except DshAdapterError as exc:
                return CommandResult(f"无法读取 DSH 工作区：{exc}")
            finally:
                client.close()
            workspaces = targets.get("workspaces", [])
            matches, _kind = self._match_workspace(workspaces, argument)
            if not matches:
                return CommandResult(f"没有找到匹配“{argument}”的工作区。发送 dsh:workspaces 查看完整列表。")
            if len(matches) > 1:
                names = "\n".join(f"- {w.get('title')} — {w.get('path')}" for w in matches[:8])
                return CommandResult(f"“{argument}”匹配多个工作区，请用更完整的标题或路径：\n{names}")
            workspace = matches[0]
            new_target = ChatTarget(
                backend="dsh_session",
                workspace_path=str(workspace.get("path") or ""),
                workspace_id=str(workspace.get("workspaceId") or ""),
                session_id="auto",
            )
            save_chat_target(self.config.root, new_target)
            return CommandResult(
                f"已切换到 DSH 工作区：{workspace.get('title')} — {workspace.get('path')}\n"
                "Session 模式：自动跟随最后一个活跃的非空未归档 Session。\n"
                "现在可以直接发普通消息；回复仍带 deepseek-harness-work: 前缀。",
                True,
            )
        if command == "sessions":
            client = self._client()
            try:
                targets = client.list_targets()
            except DshAdapterError as exc:
                return CommandResult(f"无法读取 DSH Session：{exc}")
            finally:
                client.close()
            workspace = None
            if argument:
                matches, _kind = self._match_workspace(targets.get("workspaces", []), argument)
                if len(matches) != 1:
                    return CommandResult(f"无法唯一确定工作区“{argument}”。请用更完整的标题或路径。")
                workspace = matches[0]
            elif target.is_dsh:
                workspace = self._resolve_current_workspace(targets, target)
            if workspace is None:
                return CommandResult("尚未选择工作区。请先 dsh:use <工作区>，或发送 dsh:sessions <工作区>。")
            return CommandResult(self._sessions_reply(targets, workspace, target))
        if command in {"session", "auto"}:
            if not target.is_dsh:
                return CommandResult("当前是独立 DeepSeek 对话。请先用 dsh:use <工作区> 选择 DSH 工作区。")
            wanted = "auto" if command == "auto" else argument.strip().strip("`\"'")
            if not wanted:
                return CommandResult("用法：dsh:session <短ID或完整ID>，或 dsh:auto。")
            client = self._client()
            try:
                targets = client.list_targets()
            except DshAdapterError as exc:
                return CommandResult(f"无法读取 DSH Session：{exc}")
            finally:
                client.close()
            workspace = self._resolve_current_workspace(targets, target)
            if workspace is None:
                return CommandResult("当前保存的工作区已不存在，请用 dsh:use 重新选择。")
            sessions = [s for s in workspace.get("sessions", []) if not s.get("archived")]
            if wanted == "auto":
                selected_id = "auto"
                message = f"已恢复自动跟随：每次选择工作区 {workspace.get('title')} 中最近更新的非空未归档 Session。"
            else:
                low = wanted.lower()
                exact = [s for s in sessions if str(s.get("sessionId", "")).lower() == low]
                matches = exact or [s for s in sessions if str(s.get("sessionId", "")).lower().removeprefix("session-").startswith(low)]
                if not matches:
                    return CommandResult(f"当前工作区没有 ID 以“{wanted}”开头的未归档 Session。发送 dsh:sessions 查看。")
                if len(matches) > 1:
                    listing = "\n".join(f"[{str(s.get('sessionId')).removeprefix('session-')[:8]}] {self._session_title(s)}" for s in matches[:8])
                    return CommandResult(f"短 ID“{wanted}”匹配多条 Session，请提供更长 ID：\n{listing}")
                session = matches[0]
                selected_id = str(session["sessionId"])
                message = f"已固定到 Session：{self._session_title(session)} [{selected_id.removeprefix('session-')[:8]}]。\n之后的普通消息都会进入这条会话。"
            save_chat_target(self.config.root, ChatTarget(
                backend="dsh_session",
                workspace_path=target.workspace_path,
                workspace_id=target.workspace_id,
                session_id=selected_id,
            ))
            return CommandResult(message, True)
        return CommandResult(f"未知控制命令 dsh:{command}。\n\n{self._help_text()}")


def create_chat_backend(config: Config, target: ChatTarget | None = None) -> tuple[Any, ChatTarget]:
    resolved = target or load_chat_target(config.root)
    if resolved.is_dsh:
        return DshSessionChat(config, resolved), resolved
    return DeepSeekClient(config), resolved
