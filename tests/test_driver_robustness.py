"""0.1.10 健壮性单测：运行前自动补装 chromedriver、悬死状态清理、缺失时清晰报错。"""

from __future__ import annotations

import importlib.util
from pathlib import Path


def load_panel(tmp: Path) -> object:
    import os

    os.environ["NARUTO_DATA_DIR"] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        "panel_mod", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_ensure_chromedriver_missing_triggers_download(monkeypatch, tmp_path: Path) -> None:
    """NARUTO_DRIVER 缺失 → 运行前自动补装（npmmirror 下载 + 写 browser_env.json）。"""
    panel = load_panel(tmp_path)
    fake_driver = tmp_path / "browser" / "chromedriver" / "chromedriver"
    fake_driver.parent.mkdir(parents=True, exist_ok=True)
    fake_driver.write_text("#!/bin/sh\n", encoding="utf-8")
    fake_driver.chmod(0o755)

    calls: list[str] = []

    def fake_download(version: str, dest: Path, *, timeout: int = 180) -> Path:
        calls.append(version)
        return fake_driver

    monkeypatch.setattr(panel, "download_chromedriver", fake_download)
    monkeypatch.setattr(panel, "detect_chromium_version", lambda b: "156.0.8078.79")
    monkeypatch.setattr(panel, "write_json", lambda path, data: None)
    monkeypatch.setattr(panel, "append_log", lambda *a, **k: None)

    driver, error = panel.ensure_chromedriver("/usr/bin/chromium", "")
    assert error is None
    assert driver == str(fake_driver)
    assert calls == ["156.0.8078.79"], "缺失时必须触发下载"


def test_ensure_chromedriver_present_no_download(monkeypatch, tmp_path: Path) -> None:
    panel = load_panel(tmp_path)
    existing = tmp_path / "browser" / "cd"
    existing.mkdir(parents=True)
    exe = existing / "chromedriver"
    exe.write_text("#!/bin/sh\n", encoding="utf-8")
    exe.chmod(0o755)

    called = {"n": 0}

    def fake_download(version, dest, *, timeout=180):
        called["n"] += 1
        raise AssertionError("不应下载")

    monkeypatch.setattr(panel, "download_chromedriver", fake_download)
    driver, error = panel.ensure_chromedriver("/usr/bin/chromium", str(exe))
    assert error is None and driver == str(exe)
    assert called["n"] == 0


def test_ensure_chromedriver_failure_returns_clear_error(monkeypatch, tmp_path: Path) -> None:
    panel = load_panel(tmp_path)

    def boom(version, dest, *, timeout=180):
        raise RuntimeError("npmmirror 不可达")

    monkeypatch.setattr(panel, "download_chromedriver", boom)
    monkeypatch.setattr(panel, "detect_chromium_version", lambda b: "156.0.8078.79")
    driver, error = panel.ensure_chromedriver("/usr/bin/chromium", "")
    assert error is not None and "chromedriver 获取失败" in error
    assert driver == ""


def test_task_snapshot_clears_dead_running(monkeypatch, tmp_path: Path) -> None:
    """基座 task_snapshot：进程已死但状态 running → 自动置 finished（防「已有任务在运行」卡死）。"""
    import json

    panel = load_panel(tmp_path)
    state_path = panel.DATA / "task_state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps({"task": "mail", "status": "running", "pid": 99999999}), encoding="utf-8"
    )
    monkeypatch.setattr(panel, "process_alive", lambda pid: False)
    state = panel.task_snapshot()
    assert state["status"] == "finished", "死进程 running 状态必须自动清理"
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    assert saved["status"] == "finished"
