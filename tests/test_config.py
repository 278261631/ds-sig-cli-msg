from __future__ import annotations

from pathlib import Path

import pytest

from signal_deepseek.config import (
    DEFAULT_SELF_CHAT_PREFIX,
    Config,
    normalize_identifier,
)
from signal_deepseek.errors import ConfigError
from tests.conftest import make_config


def test_defaults_and_relative_paths(tmp_path: Path) -> None:
    config = Config.load(root=tmp_path, env={"DEEPSEEK_API_KEY": "sk-test", "SIGNAL_ACCOUNT": "+8613900000000"})
    assert config.deepseek_base_url == "https://api.deepseek.com"
    assert config.deepseek_model == "deepseek-flash"
    assert config.deepseek_thinking == "disabled"
    assert config.signal_send_mode == "note_to_self"
    assert config.signal_allowed_senders == ()
    assert config.signal_port == 18765
    assert config.rpc_base_url == "http://127.0.0.1:18765"
    assert config.signal_data_dir == (tmp_path / "state" / "signal-cli").resolve()
    assert config.state_db == (tmp_path / "state" / "bridge.sqlite3").resolve()
    assert config.signal_max_reply_chars == 1500
    assert config.signal_history_messages == 12
    assert config.signal_self_chat_enabled is False
    assert config.signal_self_chat_prefix == DEFAULT_SELF_CHAT_PREFIX
    assert "Signal" in config.signal_system_prompt
    assert config.deepseek_configured


def test_env_overrides_and_allowlist_normalization(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        DEEPSEEK_MODEL="deepseek-v4-pro",
        DEEPSEEK_THINKING="enabled",
        DEEPSEEK_REASONING_EFFORT="max",
        SIGNAL_ALLOWED_SENDERS=" +86 138-0000-0000 , AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA ",
        SIGNAL_MAX_REPLY_CHARS="500",
        SIGNAL_HISTORY_MESSAGES="4",
    )
    assert config.deepseek_model == "deepseek-v4-pro"
    assert config.deepseek_thinking == "enabled"
    assert config.deepseek_reasoning_effort == "max"
    assert config.signal_allowed_senders == (
        "+8613800000000",
        "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    )
    assert normalize_identifier(" +86 (138) 0000-0000 ") == "+8613800000000"
    assert normalize_identifier("ABC-DEF") == "abc-def"


def test_dotenv_is_loaded_and_process_env_wins(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text(
        "DEEPSEEK_API_KEY=sk-from-dotenv\nDEEPSEEK_MODEL=deepseek-flash\nSIGNAL_ACCOUNT=+8613900000000\n",
        encoding="utf-8",
    )
    config = Config.load(root=tmp_path, env={"DEEPSEEK_MODEL": "deepseek-v4-pro"})
    assert config.deepseek_api_key == "sk-from-dotenv"
    assert config.deepseek_model == "deepseek-v4-pro"
    assert config.signal_account == "+8613900000000"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SIGNAL_SEND_MODE", "email"),
        ("DEEPSEEK_THINKING", "maybe"),
        ("DEEPSEEK_REASONING_EFFORT", "extreme"),
        ("SIGNAL_RPC_PORT", "not-a-port"),
        ("SIGNAL_RPC_PORT", "80"),
        ("SIGNAL_RPC_PORT", "70000"),
        ("DEEPSEEK_TIMEOUT_SECONDS", "0"),
        ("DEEPSEEK_MAX_TOKENS", "10"),
        ("SIGNAL_MAX_REPLY_CHARS", "20"),
        ("SIGNAL_HISTORY_MESSAGES", "101"),
        ("LOG_LEVEL", "TRACE"),
        ("DEEPSEEK_BASE_URL", "ftp://example.test"),
        ("SIGNAL_SEND_ERROR_REPLIES", "sometimes"),
    ],
)
def test_invalid_values_raise_config_error(tmp_path: Path, name: str, value: str) -> None:
    with pytest.raises(ConfigError):
        make_config(tmp_path, **{name: value})


def test_placeholder_or_empty_key_is_not_configured(tmp_path: Path) -> None:
    for key in ("", "sk-your-api-key-here", "replace-me"):
        config = make_config(tmp_path, DEEPSEEK_API_KEY=key)
        assert not config.deepseek_configured
        with pytest.raises(ConfigError, match="DEEPSEEK_API_KEY"):
            config.require_deepseek()


def test_push_requirements(tmp_path: Path) -> None:
    note = make_config(tmp_path, SIGNAL_SEND_MODE="note_to_self", SIGNAL_RECIPIENT="")
    note.require_push_ready()  # own account + key is enough for Note to Self
    with pytest.raises(ConfigError, match="SIGNAL_RECIPIENT"):
        make_config(tmp_path, SIGNAL_RECIPIENT="").require_push_ready()
    with pytest.raises(ConfigError, match="SIGNAL_ACCOUNT"):
        make_config(tmp_path, SIGNAL_ACCOUNT="").require_push_ready()


def test_serve_requires_dedicated_account_mode_recipient_and_allowlist(tmp_path: Path) -> None:
    make_config(tmp_path).require_serve_ready()
    with pytest.raises(ConfigError, match="独立的机器人"):
        make_config(tmp_path, SIGNAL_SEND_MODE="note_to_self").require_serve_ready()
    with pytest.raises(ConfigError, match="SIGNAL_ALLOWED_SENDERS"):
        make_config(tmp_path, SIGNAL_ALLOWED_SENDERS="").require_serve_ready()
    with pytest.raises(ConfigError, match="SIGNAL_RECIPIENT"):
        make_config(tmp_path, SIGNAL_RECIPIENT="").require_serve_ready()
    with pytest.raises(ConfigError, match="DEEPSEEK_API_KEY"):
        make_config(tmp_path, DEEPSEEK_API_KEY="").require_serve_ready()


def test_self_chat_allows_note_to_self_without_allowlist_or_second_account(tmp_path: Path) -> None:
    config = make_config(
        tmp_path,
        SIGNAL_SEND_MODE="note_to_self",
        SIGNAL_RECIPIENT="",
        SIGNAL_ALLOWED_SENDERS="",
        SIGNAL_SELF_CHAT_ENABLED="true",
        SIGNAL_SELF_CHAT_PREFIX="deepseek-harness-work:",
    )
    assert config.signal_self_chat_enabled
    assert config.signal_self_chat_prefix == "deepseek-harness-work:"
    config.require_serve_ready()
    # DeepSeek remains mandatory even though no external whitelist is used.
    with pytest.raises(ConfigError, match="DEEPSEEK_API_KEY"):
        make_config(
            tmp_path, SIGNAL_SELF_CHAT_ENABLED="true", DEEPSEEK_API_KEY=""
        ).require_serve_ready()


def test_self_chat_prefix_is_configurable(tmp_path: Path) -> None:
    config = make_config(tmp_path, SIGNAL_SELF_CHAT_ENABLED="true", SIGNAL_SELF_CHAT_PREFIX="DSH>")
    assert config.signal_self_chat_prefix == "DSH>"


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("SIGNAL_SELF_CHAT_ENABLED", "sometimes"),
        ("SIGNAL_SELF_CHAT_PREFIX", "   "),
        ("SIGNAL_SELF_CHAT_PREFIX", "line1\nline2"),
        ("SIGNAL_SELF_CHAT_PREFIX", "x" * 200),
    ],
)
def test_invalid_self_chat_options(tmp_path: Path, name: str, value: str) -> None:
    overrides = {"SIGNAL_SELF_CHAT_ENABLED": "true"}
    overrides[name] = value
    with pytest.raises(ConfigError):
        make_config(tmp_path, **overrides)


def test_longest_allowed_prefix_still_fits_reply_budget(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="不能超过 64 个字符"):
        make_config(
            tmp_path,
            SIGNAL_SELF_CHAT_ENABLED="true",
            SIGNAL_MAX_REPLY_CHARS="100",
            SIGNAL_SELF_CHAT_PREFIX="x" * 98,
        )
    config = make_config(
        tmp_path,
        SIGNAL_SELF_CHAT_ENABLED="true",
        SIGNAL_MAX_REPLY_CHARS="100",
        SIGNAL_SELF_CHAT_PREFIX="x" * 64,
    )
    budget = config.signal_max_reply_chars - len(config.signal_self_chat_prefix) - 1
    assert budget == 35
