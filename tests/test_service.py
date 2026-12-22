from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from signal_deepseek import service as service_module
from signal_deepseek.errors import SignalError
from signal_deepseek.service import BridgeService, ServiceSnapshot, ServiceState
from tests.conftest import make_config


class FakeDaemon:
    last: "FakeDaemon | None" = None
    start_error: Exception | None = None

    def __init__(self, runtime: Any, config: Any):
        self.runtime = runtime
        self.config = config
        self.started = False
        self.terminated = False
        self.stopped = False
        self.events: list[str] = []
        FakeDaemon.last = self

    def start(self) -> None:
        self.events.append("start")
        if FakeDaemon.start_error is not None:
            raise FakeDaemon.start_error
        self.started = True

    def terminate_process(self) -> None:
        self.terminated = True
        self.events.append("terminate")

    def stop(self) -> None:
        self.stopped = True
        self.events.append("stop")


class FakeStream:
    last: "FakeStream | None" = None

    def __init__(self, base_url: str, stop_event: threading.Event):
        self.base_url = base_url
        self.stop_event = stop_event
        self.started = threading.Event()
        self.closed = False
        self.events_exited = False
        FakeStream.last = self

    def events(self) -> Any:
        self.started.set()
        while not self.stop_event.wait(0.005):
            pass
        self.events_exited = True
        if False:  # pragma: no cover - makes this method a generator
            yield None

    def close(self) -> None:
        self.closed = True


class FakeRpc:
    def __init__(self, base_url: str):
        self.base_url = base_url
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeDeepSeekClient:
    def __init__(self, config: Any):
        self.config = config
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeBridge:
    def __init__(self, config: Any, deepseek: Any, rpc: Any, store: Any):
        self.config = config
        self.store = store
        self.self_chat_since_calls = 0

    def ensure_self_chat_since(self, now_ms: int | None = None) -> int:
        self.self_chat_since_calls += 1
        return 1797840000000


def install_fakes(monkeypatch: Any) -> None:
    FakeDaemon.last = None
    FakeDaemon.start_error = None
    FakeStream.last = None
    monkeypatch.setattr(service_module, "locate_runtime", lambda root: "fake-runtime")
    monkeypatch.setattr(service_module, "ManagedSignalDaemon", FakeDaemon)
    monkeypatch.setattr(service_module, "SignalRpcClient", FakeRpc)
    monkeypatch.setattr(
        service_module,
        "create_chat_backend",
        lambda config: (FakeDeepSeekClient(config), None),
    )
    monkeypatch.setattr(service_module, "SignalEventStream", FakeStream)
    monkeypatch.setattr(service_module, "Bridge", FakeBridge)


def wait_for(predicate: Any, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


def test_service_runs_then_stops_cleanly_with_snapshot_transitions(tmp_path: Path, monkeypatch: Any) -> None:
    install_fakes(monkeypatch)
    config = make_config(tmp_path, SIGNAL_SELF_CHAT_ENABLED="true", SIGNAL_SELF_CHAT_PREFIX="deepseek-harness-work:")
    snapshots: list[ServiceSnapshot] = []
    service = BridgeService(config, on_change=snapshots.append)
    result_holder: list[ServiceSnapshot] = []
    worker = threading.Thread(target=lambda: result_holder.append(service.run()), daemon=True)
    worker.start()
    assert wait_for(lambda: FakeStream.last is not None)
    assert FakeStream.last is not None
    assert FakeStream.last.started.wait(2)
    assert wait_for(lambda: service.snapshot.state is ServiceState.RUNNING)
    running = service.snapshot
    assert "Note to Self 全部接管" in running.detail
    assert "deepseek-harness-work:" in running.detail
    daemon = FakeDaemon.last
    assert daemon is not None and daemon.started
    # Give the worker a moment to enter stream iteration, then stop from this thread.
    time.sleep(0.03)
    service.request_stop()
    worker.join(timeout=3)
    assert not worker.is_alive()
    assert result_holder and result_holder[0].state is ServiceState.STOPPED
    assert service.snapshot.state is ServiceState.STOPPED
    assert daemon.terminated and daemon.stopped
    assert FakeStream.last.closed and FakeStream.last.events_exited
    states = [item.state for item in snapshots]
    assert states[:3] == [ServiceState.STARTING, ServiceState.RUNNING, ServiceState.STOPPING]
    assert states[-1] is ServiceState.STOPPED
    assert service.runtime is None  # no runtime was injected; fake locate supplied it


def test_stop_on_already_stopped_service_does_not_bounce_to_stopping(tmp_path: Path, monkeypatch: Any) -> None:
    install_fakes(monkeypatch)
    service = BridgeService(make_config(tmp_path))
    snapshots: list[ServiceSnapshot] = []
    service.on_change = snapshots.append
    service.request_stop()
    assert service.snapshot.state is ServiceState.STOPPED
    assert snapshots == []


def test_daemon_start_failure_becomes_error_snapshot_and_cleans_up(tmp_path: Path, monkeypatch: Any) -> None:
    install_fakes(monkeypatch)
    FakeDaemon.start_error = SignalError("signal-cli 启动失败（测试）")
    config = make_config(tmp_path, SIGNAL_SELF_CHAT_ENABLED="true")
    snapshots: list[ServiceSnapshot] = []
    service = BridgeService(config, on_change=snapshots.append)
    result = service.run()
    assert result.state is ServiceState.ERROR
    assert "signal-cli 启动失败" in result.detail
    assert [item.state for item in snapshots] == [ServiceState.STARTING, ServiceState.ERROR]
    daemon = FakeDaemon.last
    assert daemon is not None and daemon.stopped
    assert FakeStream.last is not None and FakeStream.last.closed


def test_second_service_bot_mode_detail_and_runtime_injection(tmp_path: Path, monkeypatch: Any) -> None:
    install_fakes(monkeypatch)
    config = make_config(tmp_path)
    service = BridgeService(config, runtime="injected-runtime", on_change=lambda snapshot: (_ for _ in ()).throw(RuntimeError("UI callback exploded")))
    worker = threading.Thread(target=service.run, daemon=True)
    worker.start()
    assert wait_for(lambda: FakeStream.last is not None)
    assert FakeStream.last is not None and FakeStream.last.started.wait(2)
    assert wait_for(lambda: service.snapshot.state is ServiceState.RUNNING)
    assert "独立机器人白名单模式" in service.snapshot.detail
    assert FakeDaemon.last is not None and FakeDaemon.last.runtime == "injected-runtime"
    service.request_stop()
    worker.join(timeout=3)
    assert not worker.is_alive()
    assert service.snapshot.state is ServiceState.STOPPED


def test_request_stop_before_run_skips_daemon_launch(tmp_path: Path, monkeypatch: Any) -> None:
    install_fakes(monkeypatch)
    service = BridgeService(make_config(tmp_path, SIGNAL_SELF_CHAT_ENABLED="true"))
    service.stop_event.set()
    result = service.run()
    assert result.state is ServiceState.STOPPED
    daemon = FakeDaemon.last
    assert daemon is not None and not daemon.started and daemon.stopped
