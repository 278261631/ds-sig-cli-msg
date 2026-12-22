"""Locate and launch the bundled Java 25 + signal-cli distribution."""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .errors import RuntimeNotReady

_MIN_JAVA_MAJOR = 25
_MAIN_CLASS = "org.asamk.signal.Main"
_PROXY_ENV_ORDER = (
    "SIGNAL_PROXY_URL",
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)


def java_proxy_options(proxy_url: str | None) -> list[str]:
    """Translate an environment proxy URL into JVM system properties.

    signal-cli runs on the JVM and does not automatically honour curl-style
    ``HTTPS_PROXY`` variables. Without these properties its Signal connections
    bypass a local proxy, which is especially common in managed Windows
    environments. Never put proxy credentials on a command line: they would be
    visible to other processes in the process list.
    """

    if not proxy_url or not proxy_url.strip():
        return []
    raw = proxy_url.strip()
    parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
    if parsed.username is not None or parsed.password is not None:
        raise RuntimeNotReady(
            "代理地址包含用户名或密码。为避免把凭据暴露在 Java 进程命令行中，"
            "当前运行时不会自动使用带认证的代理；请配置无认证的本机代理，"
            "或通过 SIGNAL_PROXY_URL 指向无认证代理。"
        )
    scheme = parsed.scheme.lower()
    host = parsed.hostname
    if not host:
        raise RuntimeNotReady("代理地址缺少主机名，请检查 HTTPS_PROXY 或 SIGNAL_PROXY_URL。")
    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise RuntimeNotReady("代理地址端口无效，请检查 HTTPS_PROXY 或 SIGNAL_PROXY_URL。") from exc
    if scheme in {"http", "https"}:
        port = explicit_port or (443 if scheme == "https" else 80)
        return [
            f"-Dhttp.proxyHost={host}",
            f"-Dhttp.proxyPort={port}",
            f"-Dhttps.proxyHost={host}",
            f"-Dhttps.proxyPort={port}",
            "-Dhttp.nonProxyHosts=localhost|127.0.0.1|[::1]",
        ]
    if scheme.startswith("socks"):
        port = explicit_port or 1080
        options = [f"-DsocksProxyHost={host}", f"-DsocksProxyPort={port}"]
        if scheme in {"socks5", "socks5h"}:
            options.append("-DsocksProxyVersion=5")
        return options
    raise RuntimeNotReady(
        f"不支持的代理协议 {scheme!r}；请使用 http://、https:// 或 socks5:// 代理。"
    )


@dataclass(frozen=True)
class Runtime:
    root: Path
    java_home: Path
    signal_home: Path
    proxy: str | None = None

    @property
    def java_exe(self) -> Path:
        return self.java_home / "bin" / "java.exe"

    @property
    def lib_dir(self) -> Path:
        return self.signal_home / "lib"

    def command_prefix(self) -> list[str]:
        """Arguments that launch signal-cli in-process in a directly killable JVM."""

        return [
            str(self.java_exe),
            "-Dfile.encoding=UTF-8",
            "-Dstdout.encoding=UTF-8",
            "-Dstderr.encoding=UTF-8",
            *java_proxy_options(self.proxy),
            "--enable-native-access=ALL-UNNAMED",
            "-cp",
            str(self.lib_dir / "*"),
            _MAIN_CLASS,
        ]

    def env(self, base: Mapping[str, str] | None = None) -> dict[str, str]:
        result = dict(os.environ if base is None else base)
        result["JAVA_HOME"] = str(self.java_home)
        java_bin = str(self.java_home / "bin")
        result["PATH"] = java_bin + os.pathsep + result.get("PATH", "")
        result["PYTHONUTF8"] = "1"
        return result


def locate_runtime(root: Path, env: Mapping[str, str] | None = None) -> Runtime:
    values = os.environ if env is None else env
    java_home = Path(values.get("SIGNAL_JAVA_HOME") or root / "runtime" / "jre-25").expanduser().resolve()
    signal_home = Path(values.get("SIGNAL_CLI_HOME") or root / "runtime" / "signal-cli").expanduser().resolve()
    proxy = next((values[name].strip() for name in _PROXY_ENV_ORDER if values.get(name, "").strip()), None)
    runtime = Runtime(root=root, java_home=java_home, signal_home=signal_home, proxy=proxy)
    problems: list[str] = []
    if not runtime.java_exe.is_file():
        problems.append(f"未找到 Java：{runtime.java_exe}")
    if not runtime.lib_dir.is_dir() or not any(runtime.lib_dir.glob("signal-cli-*.jar")):
        problems.append(f"未找到 signal-cli 的 lib 目录：{runtime.lib_dir}")
    if problems:
        raise RuntimeNotReady(
            "；".join(problems)
            + "。请先在项目目录运行 .\\setup.ps1（或 .\\scripts\\install-runtime.ps1）安装固定版本运行时。"
        )
    return runtime


def require_java_25(java_exe: Path, env: Mapping[str, str] | None = None) -> str:
    """Return the Java version banner or raise RuntimeNotReady if below Java 25."""

    try:
        completed = subprocess.run(
            [str(java_exe), "-version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=dict(os.environ if env is None else env),
            timeout=20,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeNotReady(f"无法运行 Java（{java_exe}）：{exc}") from exc
    output = completed.stdout.decode("utf-8", errors="replace").strip()
    match = re.search(r'version\s+"(\d+)', output)
    if completed.returncode != 0 or not match:
        raise RuntimeNotReady(f"无法识别 Java 版本（{java_exe}）：{output[:200] or '无输出'}")
    major = int(match.group(1))
    if major < _MIN_JAVA_MAJOR:
        raise RuntimeNotReady(
            f"signal-cli 0.14.x 需要 JRE {_MIN_JAVA_MAJOR} 或更高版本，当前是 Java {major}（{java_exe}）。"
        )
    first_line = output.splitlines()[0] if output else f"Java {major}"
    return first_line


def run_signal_cli(
    runtime: Runtime,
    args: Sequence[str],
    *,
    timeout: float = 30,
    input_bytes: bytes | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run a short signal-cli command and capture raw UTF-8 output."""

    command = [*runtime.command_prefix(), *args]
    return subprocess.run(
        command,
        input=input_bytes,
        stdin=subprocess.DEVNULL if input_bytes is None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=runtime.env(env),
        timeout=timeout,
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
