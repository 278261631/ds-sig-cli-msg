"""Environment-based configuration.

Secrets and machine-specific values live in ``.env`` (ignored by git) or in
the process environment, which takes precedence over ``.env``.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from .errors import ConfigError

DEFAULT_SYSTEM_PROMPT = (
    "你是我的私人 AI 助理，正在通过 Signal 与我的手机沟通。"
    "请用简洁、清晰、准确的中文回答，优先给出可执行的结论。"
    "如果信息不足，请直接说明需要我补充什么。"
)
DEFAULT_ERROR_REPLY = "抱歉，我暂时无法生成回复，请稍后再发一次。"
DEFAULT_SELF_CHAT_PREFIX = "deepseek-harness-work:"

_LOOPBACK_HOST = "127.0.0.1"
_PLACEHOLDER_KEYS = {"", "sk-your-api-key-here", "your-api-key", "replace-me"}


def normalize_identifier(value: str) -> str:
    """Normalize a Signal phone number or UUID for allowlist comparison."""

    cleaned = value.strip()
    if cleaned.startswith("+"):
        digits = "".join(ch for ch in cleaned if ch.isdigit())
        return f"+{digits}"
    return cleaned.lower()


def _bool(value: str, name: str) -> bool:
    lowered = value.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(f"{name} 必须是 true/false，当前为 {value!r}")


def _int(value: str, name: str, *, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是整数，当前为 {value!r}") from exc
    if not minimum <= parsed <= maximum:
        raise ConfigError(f"{name} 必须在 {minimum} 到 {maximum} 之间，当前为 {parsed}")
    return parsed


def _float(value: str, name: str, *, minimum: float, maximum: float) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise ConfigError(f"{name} 必须是数字，当前为 {value!r}") from exc
    if not minimum <= parsed <= maximum:
        raise ConfigError(f"{name} 必须在 {minimum} 到 {maximum} 之间，当前为 {parsed}")
    return parsed


@dataclass(frozen=True)
class Config:
    root: Path
    deepseek_api_key: str
    deepseek_base_url: str
    deepseek_model: str
    deepseek_thinking: str
    deepseek_reasoning_effort: str
    deepseek_timeout_seconds: float
    deepseek_max_tokens: int
    signal_account: str
    signal_recipient: str
    signal_send_mode: str
    signal_self_chat_enabled: bool
    signal_self_chat_prefix: str
    signal_allowed_senders: tuple[str, ...]
    signal_data_dir: Path
    signal_port: int
    signal_daemon_start_timeout: float
    signal_max_reply_chars: int
    signal_history_messages: int
    signal_system_prompt: str
    signal_error_reply: str
    signal_send_error_replies: bool
    dsh_adapter_url: str
    dsh_adapter_token_file: Path
    dsh_request_timeout_seconds: float
    state_db: Path
    log_level: str

    @classmethod
    def load(
        cls,
        root: Path | str | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Config:
        root_path = Path(
            root or os.environ.get("SIGNAL_DEEPSEEK_HOME") or Path(__file__).resolve().parent.parent
        ).resolve()

        values: dict[str, str] = {}
        dotenv_path = root_path / ".env"
        if dotenv_path.is_file():
            for key, value in dotenv_values(dotenv_path, encoding="utf-8").items():
                if value is not None:
                    values[key] = value
        values.update(os.environ if env is None else env)

        def get(name: str, default: str = "") -> str:
            value = values.get(name, default)
            return default if value is None else str(value).strip()

        def path(name: str, default: str) -> Path:
            value = Path(get(name, default)).expanduser()
            return (value if value.is_absolute() else root_path / value).resolve()

        send_mode = get("SIGNAL_SEND_MODE", "note_to_self").lower()
        if send_mode not in {"note_to_self", "recipient"}:
            raise ConfigError("SIGNAL_SEND_MODE 只能是 note_to_self 或 recipient")

        thinking = get("DEEPSEEK_THINKING", "disabled").lower()
        if thinking not in {"enabled", "disabled"}:
            raise ConfigError("DEEPSEEK_THINKING 只能是 enabled 或 disabled")
        reasoning_effort = get("DEEPSEEK_REASONING_EFFORT", "high").lower()
        if reasoning_effort not in {"low", "high", "max"}:
            raise ConfigError("DEEPSEEK_REASONING_EFFORT 只能是 low、high 或 max")

        log_level = get("LOG_LEVEL", "INFO").upper()
        if log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
            raise ConfigError("LOG_LEVEL 只能是 DEBUG、INFO、WARNING 或 ERROR")

        base_url = get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
        if not base_url.startswith(("https://", "http://")):
            raise ConfigError("DEEPSEEK_BASE_URL 必须是以 https:// 或 http:// 开头的地址")
        dsh_adapter_url = get("DSH_ADAPTER_URL", "http://127.0.0.1:18766").rstrip("/")
        if not dsh_adapter_url.startswith(("http://127.0.0.1:", "http://localhost:")):
            raise ConfigError("DSH_ADAPTER_URL 必须是本机回环地址（127.0.0.1 或 localhost）。")

        allowed = tuple(
            normalize_identifier(item)
            for item in get("SIGNAL_ALLOWED_SENDERS").split(",")
            if item.strip()
        )
        self_chat_enabled = _bool(
            get("SIGNAL_SELF_CHAT_ENABLED", "false"), "SIGNAL_SELF_CHAT_ENABLED"
        )
        self_chat_prefix = get("SIGNAL_SELF_CHAT_PREFIX", DEFAULT_SELF_CHAT_PREFIX)
        max_reply_chars = _int(
            get("SIGNAL_MAX_REPLY_CHARS", "1500"),
            "SIGNAL_MAX_REPLY_CHARS",
            minimum=100,
            maximum=8000,
        )
        if self_chat_enabled:
            if not self_chat_prefix:
                raise ConfigError(
                    "SIGNAL_SELF_CHAT_ENABLED=true 时 SIGNAL_SELF_CHAT_PREFIX 不能为空。"
                )
            if any(ch in self_chat_prefix for ch in "\r\n\t"):
                raise ConfigError("SIGNAL_SELF_CHAT_PREFIX 必须是不含换行或制表符的单行文本。")
            if len(self_chat_prefix) > 64:
                raise ConfigError("SIGNAL_SELF_CHAT_PREFIX 不能超过 64 个字符。")
            if len(self_chat_prefix) + 2 >= max_reply_chars:
                raise ConfigError(
                    "SIGNAL_SELF_CHAT_PREFIX 太长：请小于 SIGNAL_MAX_REPLY_CHARS 至少 3 个字符，"
                    "以便保留正文空间。"
                )

        return cls(
            root=root_path,
            deepseek_api_key=get("DEEPSEEK_API_KEY"),
            deepseek_base_url=base_url,
            deepseek_model=get("DEEPSEEK_MODEL", "deepseek-flash"),
            deepseek_thinking=thinking,
            deepseek_reasoning_effort=reasoning_effort,
            deepseek_timeout_seconds=_float(
                get("DEEPSEEK_TIMEOUT_SECONDS", "90"),
                "DEEPSEEK_TIMEOUT_SECONDS",
                minimum=1,
                maximum=600,
            ),
            deepseek_max_tokens=_int(
                get("DEEPSEEK_MAX_TOKENS", "1200"),
                "DEEPSEEK_MAX_TOKENS",
                minimum=32,
                maximum=393216,
            ),
            signal_account=get("SIGNAL_ACCOUNT"),
            signal_recipient=get("SIGNAL_RECIPIENT"),
            signal_send_mode=send_mode,
            signal_self_chat_enabled=self_chat_enabled,
            signal_self_chat_prefix=self_chat_prefix,
            signal_allowed_senders=allowed,
            signal_data_dir=path("SIGNAL_DATA_DIR", "state/signal-cli"),
            signal_port=_int(get("SIGNAL_RPC_PORT", "18765"), "SIGNAL_RPC_PORT", minimum=1024, maximum=65535),
            signal_daemon_start_timeout=_float(
                get("SIGNAL_DAEMON_START_TIMEOUT", "45"),
                "SIGNAL_DAEMON_START_TIMEOUT",
                minimum=5,
                maximum=180,
            ),
            signal_max_reply_chars=max_reply_chars,
            signal_history_messages=_int(
                get("SIGNAL_HISTORY_MESSAGES", "12"),
                "SIGNAL_HISTORY_MESSAGES",
                minimum=0,
                maximum=100,
            ),
            signal_system_prompt=get("SIGNAL_SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
            signal_error_reply=get("SIGNAL_ERROR_REPLY", DEFAULT_ERROR_REPLY),
            signal_send_error_replies=_bool(
                get("SIGNAL_SEND_ERROR_REPLIES", "true"), "SIGNAL_SEND_ERROR_REPLIES"
            ),
            dsh_adapter_url=dsh_adapter_url,
            dsh_adapter_token_file=path("DSH_ADAPTER_TOKEN_FILE", "state/dsh-adapter.token"),
            dsh_request_timeout_seconds=_float(
                get("DSH_REQUEST_TIMEOUT_SECONDS", "900"),
                "DSH_REQUEST_TIMEOUT_SECONDS",
                minimum=5,
                maximum=3600,
            ),
            state_db=path("SIGNAL_STATE_DB", "state/bridge.sqlite3"),
            log_level=log_level,
        )

    @property
    def rpc_base_url(self) -> str:
        return f"http://{_LOOPBACK_HOST}:{self.signal_port}"

    @property
    def deepseek_configured(self) -> bool:
        return self.deepseek_api_key.strip().lower() not in _PLACEHOLDER_KEYS

    def require_deepseek(self) -> None:
        if not self.deepseek_configured:
            raise ConfigError(
                "尚未配置 DEEPSEEK_API_KEY。请复制 .env.example 为 .env，并填入你的 DeepSeek API Key。"
            )

    def require_account(self) -> None:
        if not self.signal_account:
            raise ConfigError("尚未配置 SIGNAL_ACCOUNT。请先关联 Signal 账号，再把账号写入 .env。")

    def require_recipient(self) -> None:
        if not self.signal_recipient:
            raise ConfigError(
                "当前是 recipient 发送模式，但尚未配置 SIGNAL_RECIPIENT（你的手机号，需带国家码）。"
            )

    def require_push_ready(self) -> None:
        self.require_deepseek()
        self.require_account()
        if self.signal_send_mode == "recipient":
            self.require_recipient()

    def require_serve_ready(self) -> None:
        self.require_deepseek()
        self.require_account()
        if self.signal_self_chat_enabled:
            # All-takeover Note to Self mode owns this personal account's
            # self-chat; no external sender allowlist or bot account is used.
            return
        if self.signal_send_mode != "recipient":
            raise ConfigError(
                "双向 serve 需要一个独立的机器人 Signal 账号：请设置 SIGNAL_SEND_MODE=recipient、"
                "SIGNAL_ACCOUNT=机器人账号、SIGNAL_RECIPIENT=你的手机号。"
            )
        self.require_recipient()
        if not self.signal_allowed_senders:
            raise ConfigError(
                "拒绝启动双向服务：SIGNAL_ALLOWED_SENDERS 为空。"
                "请至少填写你自己的 Signal 手机号或 ACI，只回复白名单内的发件人。"
            )
