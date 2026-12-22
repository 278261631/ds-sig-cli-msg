"""Native Windows tray application and hidden-by-default control window."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import queue
import sqlite3
import sys
import threading
import time
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable

import pystray
from PIL import ImageTk

from . import __version__
from .config import Config
from .dsh_bridge import ChatTarget, DshAdapterClient, load_chat_target, save_chat_target
from .errors import BridgeError
from .service import BridgeService, ServiceSnapshot, ServiceState
from .ui_icon import ensure_app_assets, make_app_icon

logger = logging.getLogger(__name__)

# Light, compact control panel palette.
BG = "#F1F5F9"
CARD = "#FFFFFF"
BORDER = "#E2E8F0"
NAVY = "#0F172A"
HEADER = "#111827"
TEXT = "#0F172A"
MUTED = "#64748B"
BLUE = "#2563EB"
BLUE_HOVER = "#1D4ED8"
GREEN = "#16A34A"
AMBER = "#D97706"
RED = "#DC2626"
RED_HOVER = "#B91C1C"
SLATE_BTN = "#E2E8F0"
SLATE_BTN_HOVER = "#CBD5E1"

FONT = "Microsoft YaHei UI"
STATE_LABELS = {
    ServiceState.STOPPED: "已停止",
    ServiceState.STARTING: "正在启动…",
    ServiceState.RUNNING: "运行中",
    ServiceState.STOPPING: "正在停止…",
    ServiceState.ERROR: "服务异常",
}
STATE_COLORS = {
    ServiceState.STOPPED: "#94A3B8",
    ServiceState.STARTING: AMBER,
    ServiceState.RUNNING: GREEN,
    ServiceState.STOPPING: AMBER,
    ServiceState.ERROR: RED,
}
ICON_STATUS = {
    ServiceState.STOPPED: "stopped",
    ServiceState.STARTING: "starting",
    ServiceState.RUNNING: "running",
    ServiceState.STOPPING: "stopping",
    ServiceState.ERROR: "error",
}


def _enable_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _message_box(text: str, title: str = "Signal × DeepSeek 助手") -> None:
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(None, text, title, 0x40)
            return
        except Exception:
            pass
    print(text, file=sys.stderr)


class SingleInstance:
    """Windows named mutex preventing two tray icons/services from colliding."""

    def __init__(self, name: str = "Local\\SignalDeepSeekTray_2f8c1a39"):
        self.already_exists = False
        self._handle: int | None = None
        if os.name != "nt":
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        create = kernel32.CreateMutexW
        create.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        create.restype = ctypes.c_void_p
        handle = create(None, False, name)
        error = ctypes.get_last_error()
        self._handle = int(handle) if handle else None
        self.already_exists = error == 183  # ERROR_ALREADY_EXISTS

    def close(self) -> None:
        if os.name == "nt" and self._handle:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            close = kernel32.CloseHandle
            close.argtypes = [ctypes.c_void_p]
            close.restype = ctypes.c_bool
            close(self._handle)
            self._handle = None


def _configure_logging(root: Path) -> None:
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        logs / "app.log", maxBytes=1_500_000, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler], force=True)


def _read_counts(config: Config | None) -> tuple[int, int]:
    """Return (processed_messages, history_messages) without touching the live store."""

    if config is None or not config.state_db.is_file():
        return 0, 0
    try:
        connection = sqlite3.connect(f"file:{config.state_db.as_posix()}?mode=ro", uri=True, timeout=0.3)
        try:
            processed = connection.execute("SELECT COUNT(*) FROM processed_messages").fetchone()[0]
            history = connection.execute("SELECT COUNT(*) FROM history").fetchone()[0]
            return int(processed), int(history)
        finally:
            connection.close()
    except sqlite3.Error:
        return 0, 0


class FlatButton(tk.Button):
    """Flat, hoverable button that keeps a named style while its state changes."""

    _STYLES: dict[str, dict[str, str]] = {
        "primary": {"bg": BLUE, "fg": "#FFFFFF", "hover": BLUE_HOVER, "disabled": "#93C5FD"},
        "danger": {"bg": RED, "fg": "#FFFFFF", "hover": RED_HOVER, "disabled": "#FCA5A5"},
        "secondary": {"bg": SLATE_BTN, "fg": NAVY, "hover": SLATE_BTN_HOVER, "disabled": "#CBD5E1"},
        "ghost": {"bg": CARD, "fg": NAVY, "hover": "#EFF6FF", "disabled": "#CBD5E1"},
    }

    def __init__(
        self,
        parent: tk.Misc,
        text: str,
        command: Callable[[], None],
        *,
        style: str = "primary",
        width: int | None = None,
    ):
        self._style_name = style
        self._hovered = False
        self._width_chars = width
        super().__init__(
            parent,
            text=text,
            command=command,
            font=(FONT, 10, "bold"),
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            cursor="hand2",
            padx=16,
            pady=9,
            width=width or 0,
        )
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self._apply()

    def _on_enter(self, _event: Any = None) -> None:
        self._hovered = True
        self._apply()

    def _on_leave(self, _event: Any = None) -> None:
        self._hovered = False
        self._apply()

    def _apply(self) -> None:
        palette = self._STYLES[self._style_name]
        active = str(self.cget("state")) == "normal"
        background = palette["hover"] if self._hovered and active else palette["bg"]
        foreground = palette["fg"] if active else "#F8FAFC"
        if not active and self._style_name == "secondary":
            background = palette["disabled"]
            foreground = MUTED
        self.configure(
            bg=background,
            fg=foreground,
            activebackground=palette["hover"],
            activeforeground=palette["fg"],
            disabledforeground=foreground if not active else palette["fg"],
        )

    def set_style(self, style: str) -> None:
        if style != self._style_name:
            self._style_name = style
            self._apply()

    def set_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        if str(self.cget("state")) != state:
            self.configure(state=state)
            self.configure(cursor="hand2" if enabled else "arrow")
            self._apply()


class AssistantApp:
    def __init__(self, root: tk.Tk, *, show_on_start: bool = False, auto_start: bool = True):
        self.root = root
        self.root_dir = Path(__file__).resolve().parent.parent
        self.auto_start = auto_start
        self._callback_queue: queue.Queue[Callable[[], None]] = queue.Queue()
        self._lock = threading.Lock()
        self._quitting = False
        self._restart_pending = False
        self._auto_retry_remaining = 2
        self._retry_eligible = False
        self.worker_thread: threading.Thread | None = None
        self.service: BridgeService | None = None
        self._latest = ServiceSnapshot(ServiceState.STOPPED, "助手已停止", time.time())
        self._display_config: Config | None = None
        self._chat_target = load_chat_target(self.root_dir)
        self._target_file_mtime = self._read_target_mtime()
        self._targets: dict[str, Any] | None = None
        self._targets_loading = False
        self._targets_error = ""
        self._workspaces: list[dict[str, Any]] = []
        self._workspace_by_display: dict[str, dict[str, Any]] = {}
        self._session_by_display: dict[str, str] = {}
        try:
            self._display_config = Config.load()
        except BridgeError as exc:
            self._latest = ServiceSnapshot(ServiceState.ERROR, str(exc), time.time())
        self._rendered_state: ServiceState | None = None
        self._rendered_detail = ""
        self._last_counts: tuple[int, int] | None = None
        self._ico_path, self._png_path = ensure_app_assets(self.root_dir)
        self._tray_images = {
            state: make_app_icon(64, status=status) for state, status in ICON_STATUS.items()
        }
        self._dot_ids: list[int] = []

        self._configure_root()
        self.root.withdraw()
        self._build_ui()
        self._apply_display_config()
        self._setup_tray()
        self._poll_job = self.root.after(80, self._poll_callbacks)
        self._refresh_job = self.root.after(100, self._refresh)
        self.root.after(250, self._refresh_targets_async)
        if show_on_start:
            self.root.after(150, self.show_window)
        if auto_start:
            self.root.after(350, self._start_service)
        logger.info("UI 已创建；默认窗口隐藏，仅显示通知区域图标。")

    # ------------------------------------------------------------------ layout
    def _configure_root(self) -> None:
        self.root.withdraw()
        self.root.title("Signal × DeepSeek 助手")
        self.root.configure(bg=BG)
        self.root.geometry("680x990+100+16")
        self.root.resizable(False, False)
        try:
            self.root.iconbitmap(default=str(self._ico_path))
        except tk.TclError:
            pass
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        self.root.bind("<Escape>", lambda _event: self.hide_window())
        self.root.report_callback_exception = self._report_tk_error
        header_icon = make_app_icon(64)
        self._header_photo = ImageTk.PhotoImage(header_icon)

    def _build_ui(self) -> None:
        header = tk.Frame(self.root, bg=HEADER, height=112)
        header.pack(fill="x")
        header.pack_propagate(False)
        tk.Label(header, image=self._header_photo, bg=HEADER, bd=0).pack(
            side="left", padx=(26, 14), pady=20
        )
        titles = tk.Frame(header, bg=HEADER)
        titles.pack(side="left", pady=24)
        tk.Label(
            titles, text="Signal × DeepSeek 助手", bg=HEADER, fg="#FFFFFF",
            font=(FONT, 18, "bold"),
        ).pack(anchor="w")
        tk.Label(
            titles, text=f"Windows 本机桥接  ·  v{__version__}", bg=HEADER, fg="#94A3B8",
            font=(FONT, 9),
        ).pack(anchor="w", pady=(5, 0))
        self.header_status = tk.Label(
            header, text="已停止", bg="#334155", fg="#FFFFFF",
            font=(FONT, 9, "bold"), padx=12, pady=5,
        )
        self.header_status.pack(side="right", padx=24)

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True)

        # ---- live status card
        status_card = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        status_card.pack(fill="x", padx=24, pady=(20, 10))
        status_inner = tk.Frame(status_card, bg=CARD)
        status_inner.pack(fill="x", padx=20, pady=(15, 15))
        top_row = tk.Frame(status_inner, bg=CARD)
        top_row.pack(fill="x")
        dot = tk.Canvas(top_row, width=18, height=18, bg=CARD, highlightthickness=0)
        self.status_dot = dot
        self._dot_ids.append(dot.create_oval(3, 3, 15, 15, fill="#94A3B8", outline=""))
        dot.pack(side="left", padx=(0, 8))
        self.status_title = tk.Label(top_row, text="已停止", bg=CARD, fg=TEXT, font=(FONT, 14, "bold"))
        self.status_title.pack(side="left")
        self.status_detail = tk.Label(
            status_inner, text="助手已停止", bg=CARD, fg=MUTED, font=(FONT, 9),
            justify="left", anchor="w", wraplength=548,
        )
        self.status_detail.pack(fill="x", padx=(26, 0), pady=(5, 0))

        # ---- counters
        stats = tk.Frame(body, bg=BG)
        stats.pack(fill="x", padx=24, pady=4)
        stats.columnconfigure(0, weight=1, uniform="stat")
        stats.columnconfigure(1, weight=1, uniform="stat")
        self.processed_value = self._stat_card(stats, 0, "已处理消息", BLUE)
        self.history_value = self._stat_card(stats, 1, "对话历史（条）", "#7C3AED")

        # ---- configuration card
        details = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        details.pack(fill="x", padx=24, pady=12)
        details.columnconfigure(1, weight=1)
        self.detail_labels: dict[str, tk.Label] = {}
        rows = [
            ("account", "Signal 账号"),
            ("model", "DeepSeek 模型"),
            ("mode", "工作模式"),
            ("prefix", "机器人回复前缀"),
        ]
        for index, (key, caption) in enumerate(rows):
            tk.Label(details, text=caption, bg=CARD, fg=MUTED, font=(FONT, 9)).grid(
                row=index, column=0, sticky="w", padx=(20, 18), pady=(13 if index == 0 else 7, 13 if index == 3 else 7)
            )
            value = tk.Label(
                details, text="—", bg=CARD, fg=TEXT,
                font=("Consolas", 10, "bold") if key == "prefix" else (FONT, 10),
                anchor="e", justify="right",
            )
            value.grid(row=index, column=1, sticky="e", padx=(0, 20), pady=(13 if index == 0 else 7, 13 if index == 3 else 7))
            self.detail_labels[key] = value

        # ---- conversation target: independent DeepSeek or a live DSH workspace/session
        target_card = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        target_card.pack(fill="x", padx=24, pady=(0, 12))
        target_card.columnconfigure(1, weight=1)
        tk.Label(target_card, text="对话目标", bg=CARD, fg=TEXT, font=(FONT, 10, "bold")).grid(
            row=0, column=0, sticky="w", padx=(20, 16), pady=(12, 4)
        )
        self.target_hint = tk.Label(target_card, text="正在读取 DSH 工作区…", bg=CARD, fg=MUTED, font=(FONT, 8), anchor="w")
        self.target_hint.grid(row=0, column=1, sticky="w", pady=(12, 4))
        self.refresh_targets_button = FlatButton(target_card, "刷新列表", self._refresh_targets_async, style="ghost")
        self.refresh_targets_button.configure(font=(FONT, 8, "bold"), padx=8, pady=2)
        self.refresh_targets_button.grid(row=0, column=2, sticky="e", padx=(4, 14), pady=(8, 2))

        self.backend_var = tk.StringVar(value="DSH 工作区会话" if self._chat_target.is_dsh else "独立 DeepSeek 对话")
        self.workspace_var = tk.StringVar()
        self.session_var = tk.StringVar()
        self.backend_combo = self._target_combo(target_card, 1, "对话后端", self.backend_var, ["独立 DeepSeek 对话", "DSH 工作区会话"], self._on_backend_changed)
        self.backend_combo.configure(state="readonly")
        self.workspace_combo = self._target_combo(target_card, 2, "工作区", self.workspace_var, [], self._on_workspace_changed)
        self.session_combo = self._target_combo(target_card, 3, "Session", self.session_var, [], self._on_session_changed)
        self.workspace_combo.configure(state="disabled", foreground=MUTED)
        self.session_combo.configure(state="disabled", foreground=MUTED)
        target_footer = tk.Frame(target_card, bg=CARD)
        target_footer.grid(row=4, column=0, columnspan=3, sticky="ew", padx=20, pady=(6, 12))
        tk.Label(
            target_footer, text="DSH：消息进入现有会话；自动 = 该工作区最近更新的非空 Session。",
            bg=CARD, fg=MUTED, font=(FONT, 8), anchor="w", wraplength=470, justify="left",
        ).pack(side="left")
        self.apply_target_button = FlatButton(target_footer, "应用并重启", self._apply_chat_target, style="primary")
        self.apply_target_button.configure(font=(FONT, 9, "bold"), padx=10, pady=4)
        self.apply_target_button.pack(side="right")

        # ---- privacy reminder
        self.banner = tk.Frame(body, bg="#FFF7ED", highlightbackground="#FED7AA", highlightthickness=1)
        self.banner.pack(fill="x", padx=24, pady=(0, 12))
        self.banner_title = tk.Label(self.banner, text="全部接管模式提醒", bg="#FFF7ED", fg="#C2410C", font=(FONT, 9, "bold"))
        self.banner_title.pack(anchor="w", padx=16, pady=(10, 1))
        self.banner_text = tk.Label(
            self.banner,
            text="Note to Self 中每条新的无前缀文本都会发送给 DeepSeek，请不要写密码等敏感内容。",
            bg="#FFF7ED", fg="#9A3412", font=(FONT, 9), justify="left", anchor="w", wraplength=548,
        )
        self.banner_text.pack(anchor="w", padx=16, pady=(0, 10))

        # ---- actions
        actions = tk.Frame(body, bg=BG)
        actions.pack(fill="x", padx=24, pady=(0, 4))
        self.toggle_button = FlatButton(actions, "启动助手", self._toggle_service, style="primary")
        self.toggle_button.pack(side="left")
        self.restart_button = FlatButton(actions, "重启助手", self._restart_service, style="secondary")
        self.restart_button.pack(side="left", padx=(10, 0))
        logs_button = FlatButton(actions, "日志", self.open_logs, style="ghost")
        logs_button.pack(side="right")
        config_button = FlatButton(actions, "打开配置", self.open_config, style="ghost")
        config_button.pack(side="right", padx=(0, 4))

        tk.Label(
            body, text="关闭窗口只会隐藏到右下角系统托盘  ·  右键托盘图标可退出",
            bg=BG, fg="#94A3B8", font=(FONT, 8),
        ).pack(side="bottom", pady=(0, 12))

    def _stat_card(self, parent: tk.Misc, column: int, caption: str, color: str) -> tk.Label:
        card = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        card.grid(row=0, column=column, sticky="ew", padx=(0, 5) if column == 0 else (5, 0))
        tk.Label(card, text=caption, bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w", padx=18, pady=(12, 0))
        value = tk.Label(card, text="0", bg=CARD, fg=color, font=("Segoe UI", 22, "bold"))
        value.pack(anchor="w", padx=17, pady=(0, 9))
        return value

    def _apply_display_config(self) -> None:
        config = self._display_config
        if config is None:
            return
        self.detail_labels["account"].configure(text=config.signal_account or "未配置")
        self.detail_labels["model"].configure(text=config.deepseek_model)
        if config.signal_self_chat_enabled:
            self.detail_labels["mode"].configure(text="Note to Self · 全部接管")
            self.detail_labels["prefix"].configure(text=config.signal_self_chat_prefix, fg=BLUE)
            self.banner.configure(bg="#FFF7ED", highlightbackground="#FED7AA")
            self.banner_title.configure(text="全部接管模式提醒", bg="#FFF7ED", fg="#C2410C")
            self.banner_text.configure(
                text="Note to Self 中每条新的无前缀文本都会发送给 DeepSeek，请不要写密码等敏感内容。",
                bg="#FFF7ED", fg="#9A3412",
            )
        else:
            self.detail_labels["mode"].configure(text="独立机器人 · 白名单回复")
            self.detail_labels["prefix"].configure(text="（不适用）", fg=MUTED)
            self.banner.configure(bg="#EFF6FF", highlightbackground="#BFDBFE")
            self.banner_title.configure(text="独立机器人白名单模式", bg="#EFF6FF", fg="#1D4ED8")
            self.banner_text.configure(
                text="只处理白名单内发件人的一对一文字消息；其他消息不会发送给 DeepSeek。",
                bg="#EFF6FF", fg="#1E40AF",
            )

    # --------------------------------------------------------- target selection
    def _read_target_mtime(self) -> int | None:
        try:
            return (self.root_dir / "state" / "chat-target.json").stat().st_mtime_ns
        except OSError:
            return None

    def _sync_target_from_file(self) -> None:
        mtime = self._read_target_mtime()
        if mtime == self._target_file_mtime:
            return
        self._target_file_mtime = mtime
        target = load_chat_target(self.root_dir)
        if target == self._chat_target:
            return
        self._chat_target = target
        logger.info("检测到对话目标已由聊天命令切换：%s", target.label)
        if self._targets is not None:
            self._targets_loaded(self._targets)

    def _target_combo(
        self, parent: tk.Misc, row: int, caption: str, variable: tk.StringVar,
        values: list[str], handler: Callable[[], None],
    ) -> ttk.Combobox:
        tk.Label(parent, text=caption, bg=CARD, fg=MUTED, font=(FONT, 9)).grid(
            row=row, column=0, sticky="w", padx=(20, 16), pady=4
        )
        combo = ttk.Combobox(parent, textvariable=variable, values=values, state="readonly", font=(FONT, 9))
        combo.grid(row=row, column=1, columnspan=2, sticky="ew", padx=(0, 16), pady=4, ipady=2)
        combo.bind("<<ComboboxSelected>>", lambda _event: handler())
        return combo

    def _dsh_client(self) -> DshAdapterClient:
        config = self._display_config
        if config is None:
            config = Config.load()
            self._display_config = config
        return DshAdapterClient(config)

    def _refresh_targets_async(self) -> None:
        if self._targets_loading or self._quitting:
            return
        self._targets_loading = True
        self._targets_error = ""
        try:
            self.target_hint.configure(text="正在读取 DSH 工作区…", fg=MUTED)
        except (AttributeError, tk.TclError):
            pass

        def worker() -> None:
            try:
                client = self._dsh_client()
                try:
                    payload = client.list_targets()
                finally:
                    client.close()
            except Exception as exc:
                self._post(lambda error=exc: self._targets_failed(str(error)))
            else:
                self._post(lambda data=payload: self._targets_loaded(data))

        threading.Thread(target=worker, name="dsh-targets", daemon=True).start()

    def _targets_failed(self, message: str) -> None:
        self._targets_loading = False
        self._targets_error = message
        self._targets = None
        try:
            self.target_hint.configure(text="DSH 适配器不可用，仍可使用独立 DeepSeek 对话。", fg=AMBER)
        except (AttributeError, tk.TclError):
            return
        self._update_target_controls()

    def _targets_loaded(self, payload: dict[str, Any]) -> None:
        self._targets_loading = False
        self._targets_error = ""
        self._targets = payload
        self._workspaces = list(payload.get("workspaces") or [])
        self._workspace_by_display = {}
        displays: list[str] = []
        for workspace in self._workspaces:
            name = str(workspace.get("title") or Path(str(workspace.get("path") or "")).name)
            display = f"{name} — {workspace.get('path')}"
            displays.append(display)
            self._workspace_by_display[display] = workspace
        self.workspace_combo.configure(values=displays)
        selected_display = ""
        if self._chat_target.is_dsh:
            selected_display = next(
                (d for d, w in self._workspace_by_display.items() if str(w.get("path", "")).lower() == self._chat_target.workspace_path.lower()),
                "",
            )
        if not selected_display:
            selected_display = next(
                (d for d, w in self._workspace_by_display.items() if str(w.get("path", "")).lower() == str(self.root_dir).lower()),
                displays[0] if displays else "",
            )
        self.workspace_var.set(selected_display)
        self._populate_sessions(preferred_session=self._chat_target.session_id)
        try:
            self.target_hint.configure(text=f"DSH 适配器已连接 · {len(self._workspaces)} 个工作区", fg=GREEN)
        except tk.TclError:
            pass
        self._update_target_controls()

    def _populate_sessions(self, preferred_session: str = "auto") -> None:
        workspace = self._workspace_by_display.get(self.workspace_var.get())
        displays = ["自动 · 最后一个活跃 Session"]
        self._session_by_display = {displays[0]: "auto"}
        if workspace:
            for session in workspace.get("sessions") or []:
                if session.get("archived"):
                    continue
                sid = str(session.get("sessionId") or "")
                if not sid:
                    continue
                title = str(session.get("title") or ("空白会话" if session.get("blank") else "未命名会话"))
                suffix = " · 运行中" if session.get("running") else ""
                short = sid.removeprefix("session-")[:8]
                display = f"{title} · {short}{suffix}"
                # Keep display keys unique even if two untitled sessions share a prefix.
                while display in self._session_by_display:
                    display += " "
                displays.append(display)
                self._session_by_display[display] = sid
        self.session_combo.configure(values=displays)
        if preferred_session != "auto" and preferred_session in self._session_by_display.values():
            self.session_var.set(next(d for d, sid in self._session_by_display.items() if sid == preferred_session))
        else:
            self.session_var.set(displays[0])

    def _update_target_controls(self) -> None:
        dsh_selected = self.backend_var.get() == "DSH 工作区会话"
        available = self._targets is not None and bool(self._workspaces)
        self.workspace_combo.configure(state="readonly" if dsh_selected and available else "disabled")
        self.session_combo.configure(state="readonly" if dsh_selected and available else "disabled")
        self.refresh_targets_button.set_enabled(not self._targets_loading)

    def _on_backend_changed(self) -> None:
        if self.backend_var.get() == "DSH 工作区会话" and self._targets is None and not self._targets_loading:
            self._refresh_targets_async()
        self._update_target_controls()

    def _on_workspace_changed(self) -> None:
        self._populate_sessions(preferred_session="auto")
        self._update_target_controls()

    def _on_session_changed(self) -> None:
        pass

    def _apply_chat_target(self) -> None:
        if self.backend_var.get() == "独立 DeepSeek 对话":
            target = ChatTarget()
        else:
            workspace = self._workspace_by_display.get(self.workspace_var.get())
            if workspace is None:
                self.target_hint.configure(text="请先刷新列表并选择一个可用的 DSH 工作区。", fg=RED)
                return
            target = ChatTarget(
                backend="dsh_session",
                workspace_path=str(workspace.get("path") or ""),
                workspace_id=str(workspace.get("workspaceId") or ""),
                session_id=self._session_by_display.get(self.session_var.get(), "auto"),
            )
        try:
            save_chat_target(self.root_dir, target)
            self._target_file_mtime = self._read_target_mtime()
        except OSError as exc:
            self.target_hint.configure(text=f"保存对话目标失败：{exc}", fg=RED)
            return
        self._chat_target = target
        logger.info("对话目标已保存：%s", target.label)
        self.target_hint.configure(text=f"已选择：{target.label}；正在应用…", fg=BLUE)
        # Re-read the saved target and restart. If stopped/error, restart starts it.
        self._restart_service()

    # -------------------------------------------------------------------- tray
    def _setup_tray(self) -> None:
        menu = pystray.Menu(
            pystray.MenuItem("打开控制面板", self._tray_open, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _item: f"状态：{self._tray_state_label()}", None, enabled=False),
            pystray.MenuItem(lambda _item: self._tray_toggle_label(), self._tray_toggle),
            pystray.MenuItem("重启助手", self._tray_restart, enabled=lambda _item: self._is_active() and not self._restart_pending),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("打开配置文件 (.env)", self._tray_open_config),
            pystray.MenuItem("打开日志文件夹", self._tray_open_logs),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._tray_quit),
        )
        self.tray = pystray.Icon(
            "signal-deepseek-assistant",
            self._tray_images[self._latest.state],
            "Signal × DeepSeek 助手",
            menu,
        )
        self.tray_thread = threading.Thread(target=self._run_tray, name="signal-deepseek-tray", daemon=True)
        self.tray_thread.start()

    def _run_tray(self) -> None:
        try:
            self.tray.run()
        except Exception as exc:
            logger.exception("系统托盘图标运行失败。")
            self._post(lambda error=exc: self._tray_failure(error))

    def _tray_failure(self, exc: Exception) -> None:
        # Never leave a running application with neither a window nor an icon.
        self._latest = ServiceSnapshot(ServiceState.ERROR, f"系统托盘初始化失败：{exc}", time.time())
        self.show_window()

    def _tray_state_label(self) -> str:
        return STATE_LABELS.get(self._latest.state, "未知")

    def _is_active(self) -> bool:
        return self._latest.state in {ServiceState.STARTING, ServiceState.RUNNING}

    def _tray_toggle_label(self) -> str:
        if self._is_active():
            return "停止助手"
        if self._latest.state is ServiceState.ERROR:
            return "重新启动助手"
        if self._latest.state is ServiceState.STOPPING:
            return "正在停止…"
        return "启动助手"

    def _tray_open(self, _icon: Any = None, _item: Any = None) -> None:
        self._post(self.show_window)

    def _tray_toggle(self, _icon: Any = None, _item: Any = None) -> None:
        self._post(self._toggle_service)

    def _tray_restart(self, _icon: Any = None, _item: Any = None) -> None:
        self._post(self._restart_service)

    def _tray_open_config(self, _icon: Any = None, _item: Any = None) -> None:
        self._post(self.open_config)

    def _tray_open_logs(self, _icon: Any = None, _item: Any = None) -> None:
        self._post(self.open_logs)

    def _tray_quit(self, _icon: Any = None, _item: Any = None) -> None:
        self._post(self._quit_app)

    # --------------------------------------------------------- service control
    def _on_service_change(self, snapshot: ServiceSnapshot) -> None:
        self._latest = snapshot
        if snapshot.state is ServiceState.RUNNING:
            self._auto_retry_remaining = 2

    def _start_service(self) -> None:
        if self._quitting:
            return
        with self._lock:
            if self.worker_thread is not None and self.worker_thread.is_alive():
                return
            try:
                config = Config.load()
                config.require_serve_ready()
            except BridgeError as exc:
                logger.error("无法启动助手：%s", exc)
                self._retry_eligible = False
                self._latest = ServiceSnapshot(ServiceState.ERROR, str(exc), time.time())
                self._render(force=True)
                return
            self._display_config = config
            self._apply_display_config()
            service = BridgeService(config, on_change=self._on_service_change)
            self.service = service
            self._latest = ServiceSnapshot(ServiceState.STARTING, "正在启动 Signal 与 DeepSeek…", time.time())
            thread = threading.Thread(
                target=self._run_service, args=(service,), name="signal-deepseek-service", daemon=True
            )
            self.worker_thread = thread
            thread.start()
            self._retry_eligible = True
        self._render(force=True)

    def _run_service(self, service: BridgeService) -> None:
        try:
            service.run()
        except Exception:
            logger.exception("助手后台线程异常退出。")

    def _stop_service(self) -> None:
        service = self.service
        if service is not None and self.worker_thread is not None and self.worker_thread.is_alive():
            service.request_stop()
            self._latest = service.snapshot
            self._render(force=True)

    def _toggle_service(self) -> None:
        if self._restart_pending:
            return
        if self._is_active():
            self._stop_service()
        elif self._latest.state in {ServiceState.STOPPED, ServiceState.ERROR}:
            self._auto_retry_remaining = 2
            self._start_service()

    def _restart_service(self) -> None:
        if self._restart_pending:
            return
        self._auto_retry_remaining = 2
        thread = self.worker_thread
        if thread is not None and thread.is_alive():
            self._restart_pending = True
            self._stop_service()
            self._render(force=True)

            def wait_then_start() -> None:
                thread.join(timeout=12)
                self._post(self._finish_restart)

            threading.Thread(target=wait_then_start, name="signal-deepseek-restart", daemon=True).start()
        else:
            self._start_service()

    def _finish_restart(self) -> None:
        self._restart_pending = False
        if not self._quitting:
            self._start_service()

    def _auto_retry_now(self) -> None:
        if self._quitting:
            return
        self._restart_pending = False
        self._start_service()

    # ------------------------------------------------------------- UI commands
    def show_window(self) -> None:
        if self._quitting:
            return
        try:
            self.root.deiconify()
            self.root.state("normal")
            self.root.lift()
            self.root.attributes("-topmost", True)
            self.root.after(120, lambda: self.root.attributes("-topmost", False))
            self.root.focus_force()
        except tk.TclError:
            pass

    def hide_window(self) -> None:
        if not self._quitting:
            self.root.withdraw()

    def open_config(self) -> None:
        path = self.root_dir / ".env"
        if not path.exists():
            path = self.root_dir / ".env.example"
        self._open_local(path)

    def open_logs(self) -> None:
        self._open_local(self.root_dir / "logs")

    def _open_local(self, path: Path) -> None:
        if not path.exists():
            logger.warning("要打开的本地路径不存在：%s", path)
            return
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]
        except OSError:
            logger.exception("无法打开本地路径：%s", path)

    def _post(self, callback: Callable[[], None]) -> None:
        self._callback_queue.put(callback)

    def _poll_callbacks(self) -> None:
        if self._quitting:
            return
        try:
            while True:
                callback = self._callback_queue.get_nowait()
                try:
                    callback()
                except Exception:
                    logger.exception("执行界面回调失败。")
        except queue.Empty:
            pass
        self._poll_job = self.root.after(80, self._poll_callbacks)

    def _report_tk_error(self, exc_type: Any, exc_value: Any, exc_traceback: Any) -> None:
        logger.error("Tk 界面回调异常。", exc_info=(exc_type, exc_value, exc_traceback))
        self._latest = ServiceSnapshot(ServiceState.ERROR, f"界面错误：{exc_value}", time.time())
        self._render(force=True)

    # ------------------------------------------------------------- live render
    def _refresh(self) -> None:
        if self._quitting:
            return
        try:
            self._sync_target_from_file()
        except Exception:
            logger.exception("同步对话目标失败。")
        if (
            self._retry_eligible
            and self._latest.state is ServiceState.ERROR
            and self._auto_retry_remaining > 0
            and not self._restart_pending
        ):
            self._auto_retry_remaining -= 1
            self._restart_pending = True
            logger.warning(
                "助手异常，2.5 秒后自动重试（还可自动重试 %d 次）：%s",
                self._auto_retry_remaining,
                self._latest.detail,
            )
            self.root.after(2500, self._auto_retry_now)
        try:
            self._render()
        except Exception:
            logger.exception("刷新界面状态失败。")
        self._refresh_job = self.root.after(180, self._refresh)

    def _render(self, *, force: bool = False) -> None:
        snapshot = self._latest
        state = snapshot.state
        display_detail = snapshot.detail
        if state is ServiceState.RUNNING and self._display_config is not None and self._display_config.signal_self_chat_enabled:
            if self._chat_target.is_dsh:
                display_detail = f"Note to Self → {self._chat_target.label}"
            else:
                display_detail = f"Note to Self 全部接管 · 前缀 {self._display_config.signal_self_chat_prefix}"
        label = STATE_LABELS.get(state, "未知")
        color = STATE_COLORS.get(state, MUTED)
        header_color = {
            ServiceState.RUNNING: "#166534",
            ServiceState.STARTING: "#92400E",
            ServiceState.STOPPING: "#92400E",
            ServiceState.ERROR: "#991B1B",
        }.get(state, "#334155")

        if force or self._rendered_state is not state or self._rendered_detail != display_detail:
            self.status_title.configure(text=label, fg=color if state is not ServiceState.STOPPED else TEXT)
            self.status_detail.configure(text=display_detail or " ")
            for canvas_id in self._dot_ids:
                self.status_dot.itemconfigure(canvas_id, fill=color)
            self.header_status.configure(text=label, bg=header_color)
            self._rendered_state = state
            self._rendered_detail = display_detail
            try:
                # pystray's property is ``icon``; setting an arbitrary
                # ``image`` attribute would leave the tray badge stuck on its
                # initial grey state even while the service is running.
                self.tray.icon = self._tray_images[state]
                self.tray.title = f"Signal × DeepSeek 助手 — {label}"
                self.tray.update_menu()
            except Exception:
                # A tray menu refresh race must not break the control panel refresh loop.
                logger.debug("更新托盘状态失败。", exc_info=True)

        if state in {ServiceState.RUNNING, ServiceState.STARTING}:
            self.toggle_button.set_style("danger")
            self.toggle_button.configure(text="停止助手")
            self.toggle_button.set_enabled(state is ServiceState.RUNNING or state is ServiceState.STARTING)
        elif state is ServiceState.STOPPING:
            self.toggle_button.set_style("secondary")
            self.toggle_button.configure(text="正在停止…")
            self.toggle_button.set_enabled(False)
        else:
            self.toggle_button.set_style("primary")
            self.toggle_button.configure(text="重新启动助手" if state is ServiceState.ERROR else "启动助手")
            self.toggle_button.set_enabled(not self._restart_pending)
        self.restart_button.set_enabled(self._is_active() and not self._restart_pending)
        if self._restart_pending:
            self.toggle_button.set_enabled(False)

        counts = _read_counts(self._display_config)
        if counts != self._last_counts:
            self.processed_value.configure(text=str(counts[0]))
            self.history_value.configure(text=str(counts[1]))
            self._last_counts = counts

    def _quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        logger.info("用户退出托盘助手。")
        for job in (getattr(self, "_poll_job", None), getattr(self, "_refresh_job", None)):
            if job is not None:
                try:
                    self.root.after_cancel(job)
                except tk.TclError:
                    pass
        service = self.service
        thread = self.worker_thread
        if service is not None:
            service.request_stop()
        try:
            self.tray.visible = False
            self.tray.stop()
        except Exception:
            logger.debug("停止托盘图标时出现异常。", exc_info=True)
        if thread is not None and thread.is_alive():
            thread.join(timeout=12)
        try:
            self.root.destroy()
        except tk.TclError:
            pass


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="signal-deepseek-gui", description="Signal × DeepSeek 系统托盘助手")
    parser.add_argument("--show", action="store_true", help="启动后立即显示控制窗口（默认只显示托盘图标）")
    parser.add_argument("--no-autostart", action="store_true", help="不自动启动助手服务，仅显示托盘/窗口")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    root_dir = Path(__file__).resolve().parent.parent
    _enable_dpi_awareness()
    instance = SingleInstance()
    if instance.already_exists:
        _message_box("Signal × DeepSeek 助手已经在右下角系统托盘中运行。\n右键点击托盘图标可以打开控制面板或退出。")
        return 0
    _configure_logging(root_dir)
    try:
        root = tk.Tk()
    except tk.TclError:
        logger.exception("无法创建图形界面。")
        instance.close()
        return 1
    app: AssistantApp | None = None
    try:
        app = AssistantApp(root, show_on_start=args.show, auto_start=not args.no_autostart)
        root.mainloop()
    finally:
        if app is not None and not app._quitting:
            app._quit_app()
        instance.close()
    logger.info("GUI 进程退出。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
