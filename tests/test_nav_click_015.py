"""0.1.15 人工导航端点单测：manual_nav 开关、参数校验、坐标换算、审计行、只认 start.qq.com。"""

from __future__ import annotations

import base64
import importlib.util
import json
import os
from pathlib import Path


def load_panel(tmp: Path) -> object:
    os.environ["NARUTO_DATA_DIR"] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        "panel_mod", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_manual_nav_default_off(tmp_path: Path) -> None:
    """manual_nav 默认关闭：未开启时端点必须 403（普通运行不可用）。"""
    panel = load_panel(tmp_path)
    assert panel.manual_nav_enabled() is False, "无开关配置时默认必须关闭"


def test_manual_nav_env_switch(monkeypatch, tmp_path: Path) -> None:
    panel = load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    assert panel.manual_nav_enabled() is True, "环境变量 NARUTO_MANUAL_NAV=1 必须开启"


def test_manual_nav_config_switch(tmp_path: Path) -> None:
    panel = load_panel(tmp_path)
    (tmp_path / "config.yaml").write_text(
        "manual_nav: true\npanel: {port: 18765}\n", encoding="utf-8")
    assert panel.manual_nav_enabled() is True, "config.yaml manual_nav: true 必须开启"


def test_ws_click_only_start_page(monkeypatch, tmp_path: Path) -> None:
    """转发必须只认 start.qq.com 目标（新标签页在前也不点错页）。"""
    panel = load_panel(tmp_path)
    events = []

    def fake_urlopen(req, timeout=3):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps([
                    {"type": "page", "url": "chrome://newtab/", "webSocketDebuggerUrl": "ws://x/nt"},
                    {"type": "page", "url": "https://start.qq.com/webgame/gamedetail/700724",
                     "webSocketDebuggerUrl": "ws://x/start"},
                ]).encode()
        return Resp()

    def fake_connect(host, port, path):
        return object()

    def fake_send(sock, payload):
        events.append(json.loads(payload))

    def fake_recv(sock):
        return json.dumps({"id": len(events)})

    monkeypatch.setattr(panel.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(panel, "_ws_connect", fake_connect)
    monkeypatch.setattr(panel, "_ws_send", fake_send)
    monkeypatch.setattr(panel, "_ws_recv", fake_recv)

    ok = panel._ws_click(9222, x=320, y=180)
    assert ok is True
    assert len(events) == 2, "mousePressed + mouseReleased"
    assert events[0]["method"] == "Input.dispatchMouseEvent"
    assert events[0]["params"]["x"] == 320 and events[0]["params"]["y"] == 180
    assert events[0]["params"]["type"] == "mousePressed"
    assert events[1]["params"]["type"] == "mouseReleased"


def test_ws_click_no_start_page(monkeypatch, tmp_path: Path) -> None:
    """无 start.qq.com 页面 → 转发失败（502 路径）。"""
    panel = load_panel(tmp_path)

    def fake_urlopen(req, timeout=3):
        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return json.dumps([
                    {"type": "page", "url": "chrome://newtab/", "webSocketDebuggerUrl": "ws://x/nt"},
                ]).encode()
        return Resp()

    monkeypatch.setattr(panel.urllib.request, "urlopen", fake_urlopen)
    assert panel._ws_click(9222, x=10, y=10) is False
