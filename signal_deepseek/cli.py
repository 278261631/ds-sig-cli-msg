"""Command line entry point for the Windows-local Signal + DeepSeek bridge."""

from __future__ import annotations

import argparse
import logging
import platform
import subprocess
import sys
import time
from collections.abc import Sequence

from . import SIGNAL_CLI_VERSION, __version__
from .config import Config
from .deepseek import DeepSeekClient
from .errors import BridgeError, DeepSeekError
from .runtime import Runtime, locate_runtime, require_java_25, run_signal_cli
from .service import BridgeService, ServiceState
from .signal_cli import (
    SendTarget,
    SignalCliRunner,
    link_account,
)

logger = logging.getLogger("signal_deepseek")


def _positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是秒数，例如 120") from exc
    if seconds <= 0 or seconds > 3600:
        raise argparse.ArgumentTypeError("等待秒数必须在 0 到 3600 之间")
    return seconds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="signal-deepseek",
        description="在本机把 DeepSeek 的回复通过 Signal 发送到你的手机，并可选地双向自动回复。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    ask = subparsers.add_parser("ask", help="让 DeepSeek 生成内容并发送到 Signal（单向推送）")
    ask.add_argument("prompt", nargs="?", help="提示词；省略或使用 - 时从标准输入读取")
    target = ask.add_mutually_exclusive_group()
    target.add_argument("--self", dest="to_self", action="store_true", help="发到你自己的 Note to Self")
    target.add_argument("--to", dest="recipient", metavar="RECIPIENT", help="发给指定的 Signal 手机号或 ACI")
    ask.add_argument("--dry-run", action="store_true", help="只调用 DeepSeek 并打印回复，不发送 Signal")

    send = subparsers.add_parser("send", help="不经过 DeepSeek，直接发送一条 Signal 测试消息")
    send.add_argument("text", nargs="?", help="消息正文；省略或使用 - 时从标准输入读取")
    raw_target = send.add_mutually_exclusive_group()
    raw_target.add_argument("--self", dest="to_self", action="store_true", help="发到 Note to Self")
    raw_target.add_argument("--to", dest="recipient", metavar="RECIPIENT", help="发给指定手机号或 ACI")

    serve = subparsers.add_parser("serve", help="启动双向助手：接收白名单消息并用 DeepSeek 回复")
    serve.set_defaults(_serve=True)

    link = subparsers.add_parser("link", help="把 signal-cli 关联为手机 Signal 的从设备（扫码）")
    link.add_argument("--name", default="deepseek-bridge", help="从设备显示名，默认 deepseek-bridge")
    link.add_argument(
        "--wait",
        type=_positive_seconds,
        default=None,
        metavar="SECONDS",
        help="等待扫码的最多秒数（默认一直等待，1–3600）",
    )
    link.add_argument(
        "--no-open",
        dest="open_image",
        action="store_false",
        help="只保存二维码 PNG，不自动用默认图片查看器打开（适合无桌面环境）",
    )

    doctor = subparsers.add_parser("doctor", help="检查运行时、配置、账号和 DeepSeek 连接")
    doctor.add_argument("--online", action="store_true", help="额外请求 DeepSeek /models 验证 Key 与网络")

    subparsers.add_parser("accounts", help="列出 signal-cli 数据目录里已关联的本地账号")
    return parser


def _configure_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stderr,
        force=True,
    )


def _read_content(value: str | None, *, label: str = "消息") -> str:
    if value is None or value == "-":
        value = sys.stdin.read()
    text = value.strip()
    if not text:
        raise BridgeError(f"{label}内容为空。")
    return text


def _resolve_target(config: Config, args: argparse.Namespace) -> SendTarget:
    recipient = getattr(args, "recipient", None)
    if recipient:
        return SendTarget(note_to_self=False, recipient=recipient.strip())
    if getattr(args, "to_self", False):
        return SendTarget(note_to_self=True)
    if config.signal_send_mode == "note_to_self":
        return SendTarget(note_to_self=True)
    config.require_recipient()
    return SendTarget(note_to_self=False, recipient=config.signal_recipient)


def _cmd_send(config: Config, args: argparse.Namespace) -> int:
    text = _read_content(args.text, label="消息")
    config.require_account()
    target = _resolve_target(config, args)
    runtime = locate_runtime(config.root)
    SignalCliRunner(runtime, config).send(text, target)
    if target.note_to_self:
        print("已提交到 Signal：Note to Self。")
    else:
        print(f"已提交到 Signal：{target.recipient}。请在手机上查看是否收到。")
    return 0


def _cmd_ask(config: Config, args: argparse.Namespace) -> int:
    prompt = _read_content(args.prompt, label="提示词")
    if args.dry_run:
        config.require_deepseek()
        with DeepSeekClient(config) as client:
            answer = client.ask(prompt)
        print(answer)
        return 0

    config.require_push_ready()
    target = _resolve_target(config, args)
    runtime = locate_runtime(config.root)
    with DeepSeekClient(config) as client:
        answer = client.ask(prompt)
    SignalCliRunner(runtime, config).send(answer, target)
    destination = "Note to Self" if target.note_to_self else str(target.recipient)
    print(f"DeepSeek 回复已发送到 Signal（{destination}）。")
    return 0


def _cmd_serve(config: Config, _args: argparse.Namespace) -> int:
    config.require_serve_ready()
    try:
        snapshot = BridgeService(config).run()
    except KeyboardInterrupt:
        logger.info("收到停止信号，正在关闭。")
        return 130
    return 2 if snapshot.state is ServiceState.ERROR else 0


def _cmd_accounts(config: Config, _args: argparse.Namespace) -> int:
    runtime = locate_runtime(config.root)
    output = SignalCliRunner(runtime, config).list_accounts()
    if output:
        print(output)
    else:
        print("尚未发现本地 Signal 账号。请先运行 link 并用手机扫码。")
    return 0


def _cmd_doctor(config: Config, args: argparse.Namespace) -> int:
    failures = 0
    warnings = 0

    def report(ok: bool, label: str, detail: str = "", *, warning: bool = False) -> None:
        nonlocal failures, warnings
        if ok:
            tag = " OK "
        elif warning:
            tag = "WARN"
            warnings += 1
        else:
            tag = "FAIL"
            failures += 1
        suffix = f" — {detail}" if detail else ""
        print(f"[{tag}] {label}{suffix}")

    print(f"signal-deepseek {__version__} · 配置目录 {config.root}")
    print(f"Windows 本机诊断 · Python {platform.python_version()} · {time.strftime('%Y-%m-%d %H:%M:%S')}")
    print()

    py_ok = sys.version_info >= (3, 10)
    report(py_ok, "Python 版本", platform.python_version())
    runtime: Runtime | None = None
    try:
        runtime = locate_runtime(config.root)
        report(True, "运行时文件", str(config.root / "runtime"))
        banner = require_java_25(runtime.java_exe, runtime.env())
        report(True, "JRE", banner)
        try:
            completed = run_signal_cli(runtime, ["--version"], timeout=25)
            version_text = completed.stdout.decode("utf-8", errors="replace").strip()
            signal_ok = completed.returncode == 0 and SIGNAL_CLI_VERSION in version_text
            report(signal_ok, "signal-cli", version_text or "无法读取版本")
        except (OSError, subprocess.SubprocessError) as exc:
            report(False, "signal-cli", str(exc))
    except BridgeError as exc:
        report(False, "运行时", str(exc))

    print()
    report(
        config.deepseek_configured,
        "DeepSeek API Key",
        "已配置（不显示内容）" if config.deepseek_configured else "缺失：请在 .env 设置 DEEPSEEK_API_KEY",
    )
    report(True, "DeepSeek 模型配置", f"{config.deepseek_model} @ {config.deepseek_base_url}")
    report(
        True,
        "思考模式",
        config.deepseek_thinking
        + (f" (effort={config.deepseek_reasoning_effort})" if config.deepseek_thinking == "enabled" else ""),
    )

    account_ok = bool(config.signal_account)
    report(
        account_ok,
        "Signal 账号配置",
        config.signal_account if account_ok else "缺失：关联后把 SIGNAL_ACCOUNT 写入 .env",
    )
    print(f"       Signal 数据目录：{config.signal_data_dir}")
    print(f"       Signal RPC：{config.rpc_base_url}（仅本机回环）")
    if runtime is not None:
        try:
            accounts = SignalCliRunner(runtime, config).list_accounts()
            if accounts:
                first = accounts.splitlines()[0]
                report(True, "Signal 本地账号", f"发现已关联/注册账号：{first}")
            else:
                report(False, "Signal 本地账号", "没有找到本地账号；请运行 link 并用手机扫码", warning=True)
        except (BridgeError, OSError, subprocess.SubprocessError) as exc:
            report(False, "Signal 本地账号", f"尚未关联或读取失败：{exc}", warning=True)

    if config.signal_send_mode == "note_to_self":
        report(True, "单向推送目标", "Note to Self（自己的账号作为从设备）")
    else:
        report(
            bool(config.signal_recipient),
            "单向推送目标",
            config.signal_recipient or "recipient 模式需要 SIGNAL_RECIPIENT",
        )
        if not config.signal_self_chat_enabled:
            report(True, "双向 serve 账号前提", "recipient 模式：机器人给白名单发件人回信")

    if config.signal_self_chat_enabled:
        report(
            True,
            "双向 serve 模式",
            "self-chat 全部接管：手机 Note to Self 的每一条无前缀文本都会发送给 DeepSeek",
        )
        report(True, "机器人回复前缀", repr(config.signal_self_chat_prefix))
        report(
            True,
            "防环与旧笔记",
            "带前缀的同步消息不再提问；首次启用前的旧笔记不会补发给模型",
        )
    elif not config.signal_allowed_senders:
        report(
            True,
            "双向白名单",
            "未配置（只影响 serve；未配置时 serve 会拒绝启动）",
            warning=True,
        )
    else:
        report(True, "双向白名单", f"{len(config.signal_allowed_senders)} 个发件人")

    if args.online:
        if not config.deepseek_configured:
            report(False, "DeepSeek 在线检查", "缺少 API Key，未请求")
        else:
            try:
                with DeepSeekClient(config) as client:
                    count = client.check_connection()
                report(True, "DeepSeek 在线检查", f"鉴权与网络正常，/models 返回 {count} 个模型")
            except DeepSeekError as exc:
                report(False, "DeepSeek 在线检查", str(exc))

    print()
    if failures:
        print(f"诊断完成：{failures} 项未通过，{warnings} 项提醒。")
    else:
        print(f"诊断完成：必需项均已就绪，{warnings} 项提醒。")
    return 1 if failures else 0


def main(argv: Sequence[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        config = Config.load()
        _configure_logging(config.log_level)
        if args.command == "ask":
            return _cmd_ask(config, args)
        if args.command == "send":
            return _cmd_send(config, args)
        if args.command == "serve":
            return _cmd_serve(config, args)
        if args.command == "link":
            runtime = locate_runtime(config.root)
            return link_account(
                runtime,
                config,
                name=args.name,
                wait_seconds=args.wait,
                open_image=args.open_image,
            )
        if args.command == "accounts":
            return _cmd_accounts(config, args)
        if args.command == "doctor":
            return _cmd_doctor(config, args)
        parser.error(f"未知命令：{args.command}")
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130
    except BridgeError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2
    except subprocess.TimeoutExpired as exc:
        print(f"错误：子进程超时（{exc.cmd}）。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
