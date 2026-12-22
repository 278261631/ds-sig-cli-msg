"""Small DeepSeek Chat Completions client (OpenAI-compatible HTTP API)."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

import requests

from .config import Config
from .errors import DeepSeekError

logger = logging.getLogger(__name__)


def build_messages(
    system_prompt: str,
    user_text: str,
    history: Sequence[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    for item in history or ():
        role = item.get("role")
        content = item.get("content")
        if role in {"user", "assistant"} and isinstance(content, str) and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_text})
    return messages


class DeepSeekClient:
    uses_dsh_session = False

    def __init__(self, config: Config, session: requests.Session | None = None):
        self.config = config
        self._session = session or requests.Session()
        self._owns_session = session is None

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.config.deepseek_api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def close(self) -> None:
        if self._owns_session:
            self._session.close()

    def __enter__(self) -> DeepSeekClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _error_detail(self, response: requests.Response) -> str:
        """Extract a short API error without ever including request headers."""

        detail = ""
        try:
            body = response.json()
            if isinstance(body, dict):
                error = body.get("error")
                if isinstance(error, dict):
                    detail = str(error.get("message") or "")
                elif error:
                    detail = str(error)
                elif body.get("message"):
                    detail = str(body["message"])
        except ValueError:
            detail = response.text
        detail = " ".join(detail.split())
        return detail[:300]

    def build_payload(
        self, user_text: str, history: Sequence[dict[str, str]] | None = None
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self.config.deepseek_model,
            "messages": build_messages(self.config.signal_system_prompt, user_text, history),
            "stream": False,
            "max_tokens": self.config.deepseek_max_tokens,
            "thinking": {"type": self.config.deepseek_thinking},
        }
        if self.config.deepseek_thinking == "enabled":
            payload["reasoning_effort"] = self.config.deepseek_reasoning_effort
        return payload

    def ask(self, user_text: str, history: Sequence[dict[str, str]] | None = None) -> str:
        """Return only the final assistant answer, never the reasoning trace."""

        self.config.require_deepseek()
        if not user_text.strip():
            raise DeepSeekError("不能向 DeepSeek 发送空消息。")
        url = f"{self.config.deepseek_base_url}/chat/completions"
        try:
            response = self._session.post(
                url,
                headers=self._headers,
                json=self.build_payload(user_text, history),
                timeout=(10, self.config.deepseek_timeout_seconds),
            )
        except requests.Timeout as exc:
            raise DeepSeekError("DeepSeek 请求超时，请稍后再试或调大 DEEPSEEK_TIMEOUT_SECONDS。") from exc
        except requests.RequestException as exc:
            raise DeepSeekError(f"无法连接 DeepSeek API：{type(exc).__name__}") from exc

        if not response.ok:
            detail = self._error_detail(response)
            suffix = f"：{detail}" if detail else ""
            raise DeepSeekError(f"DeepSeek API 返回 HTTP {response.status_code}{suffix}")
        try:
            body = response.json()
        except ValueError as exc:
            raise DeepSeekError("DeepSeek API 返回的不是有效 JSON。") from exc
        if not isinstance(body, dict):
            raise DeepSeekError("DeepSeek API 返回格式异常。")
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise DeepSeekError("DeepSeek API 没有返回任何候选回复。")
        first = choices[0]
        message = first.get("message") if isinstance(first, dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            finish = first.get("finish_reason", "unknown") if isinstance(first, dict) else "unknown"
            raise DeepSeekError(f"DeepSeek 返回了空回复（finish_reason={finish}）。")
        usage = body.get("usage")
        if isinstance(usage, dict):
            logger.info(
                "DeepSeek 回复完成：total_tokens=%s",
                usage.get("total_tokens", "?"),
            )
        return content.strip()

    def check_connection(self) -> int:
        """Verify base URL, credentials and network with GET /models."""

        self.config.require_deepseek()
        url = f"{self.config.deepseek_base_url}/models"
        try:
            response = self._session.get(
                url,
                headers=self._headers,
                timeout=(10, min(self.config.deepseek_timeout_seconds, 30)),
            )
        except requests.Timeout as exc:
            raise DeepSeekError("检查 DeepSeek 连接超时。") from exc
        except requests.RequestException as exc:
            raise DeepSeekError(f"无法连接 DeepSeek API：{type(exc).__name__}") from exc
        if not response.ok:
            detail = self._error_detail(response)
            suffix = f"：{detail}" if detail else ""
            raise DeepSeekError(f"DeepSeek API 返回 HTTP {response.status_code}{suffix}")
        try:
            body = response.json()
        except ValueError as exc:
            raise DeepSeekError("DeepSeek /models 返回的不是有效 JSON。") from exc
        data = body.get("data") if isinstance(body, dict) else None
        return len(data) if isinstance(data, list) else 0
