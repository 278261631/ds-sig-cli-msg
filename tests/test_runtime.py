from __future__ import annotations

from pathlib import Path

import pytest

from signal_deepseek.errors import RuntimeNotReady
from signal_deepseek.runtime import Runtime, java_proxy_options, locate_runtime


def test_no_proxy_produces_no_jvm_options() -> None:
    assert java_proxy_options(None) == []
    assert java_proxy_options("   ") == []


def test_http_proxy_is_mapped_to_both_jvm_protocols() -> None:
    options = java_proxy_options("http://127.0.0.1:10551")
    assert options[:4] == [
        "-Dhttp.proxyHost=127.0.0.1",
        "-Dhttp.proxyPort=10551",
        "-Dhttps.proxyHost=127.0.0.1",
        "-Dhttps.proxyPort=10551",
    ]
    assert "-Dhttp.nonProxyHosts=localhost|127.0.0.1|[::1]" in options


def test_proxy_without_scheme_defaults_to_http_port_80() -> None:
    options = java_proxy_options("proxy.corp.example")
    assert "-Dhttps.proxyHost=proxy.corp.example" in options
    assert "-Dhttps.proxyPort=80" in options


def test_socks5_proxy_options() -> None:
    options = java_proxy_options("socks5h://127.0.0.1:1080")
    assert options == [
        "-DsocksProxyHost=127.0.0.1",
        "-DsocksProxyPort=1080",
        "-DsocksProxyVersion=5",
    ]


def test_proxy_credentials_are_rejected_without_echoing_them() -> None:
    with pytest.raises(RuntimeNotReady, match="凭据|用户名或密码") as caught:
        java_proxy_options("http://alice:super-secret-password@127.0.0.1:8080")
    assert "super-secret-password" not in str(caught.value)
    assert "alice" not in str(caught.value)


@pytest.mark.parametrize("value", ["ftp://127.0.0.1:21", "http://127.0.0.1:notaport", "http://:8080"])
def test_invalid_proxy_values_raise_clear_error(value: str) -> None:
    with pytest.raises(RuntimeNotReady):
        java_proxy_options(value)


def _fake_runtime_tree(tmp_path: Path) -> None:
    (tmp_path / "runtime" / "jre-25" / "bin").mkdir(parents=True)
    (tmp_path / "runtime" / "jre-25" / "bin" / "java.exe").write_bytes(b"fake")
    (tmp_path / "runtime" / "signal-cli" / "lib").mkdir(parents=True)
    (tmp_path / "runtime" / "signal-cli" / "lib" / "signal-cli-0.14.11.jar").write_bytes(b"fake")


def test_locate_runtime_picks_up_ambient_provisioning_proxy(tmp_path: Path) -> None:
    _fake_runtime_tree(tmp_path)
    runtime = locate_runtime(tmp_path, env={"HTTPS_PROXY": "http://127.0.0.1:10551"})
    prefix = runtime.command_prefix()
    assert "-Dhttps.proxyHost=127.0.0.1" in prefix
    assert "-Dhttps.proxyPort=10551" in prefix
    assert prefix.index("-Dhttps.proxyPort=10551") < prefix.index("--enable-native-access=ALL-UNNAMED")
    assert prefix[-3:] == [
        "-cp",
        str(tmp_path / "runtime" / "signal-cli" / "lib" / "*"),
        "org.asamk.signal.Main",
    ]


def test_locate_runtime_no_proxy_keeps_direct_jvm(tmp_path: Path) -> None:
    _fake_runtime_tree(tmp_path)
    runtime = locate_runtime(tmp_path, env={})
    assert runtime.proxy is None
    assert not any("-Dhttps.proxyHost" in arg for arg in runtime.command_prefix())
    assert isinstance(runtime, Runtime)


def test_locate_runtime_missing_files_explains_setup(tmp_path: Path) -> None:
    with pytest.raises(RuntimeNotReady, match="setup.ps1"):
        locate_runtime(tmp_path, env={})
