"""契约（测试计划 1.4-3）：26 个被打桩的入口名字，每个至少有一个用例断言「桩被调用过」。

名单从 tests/ci-stub-names.json 读取（架构师脚本扫出）；脚本扫出新名字而这里没有对应场景时用例
明确失败提醒补齐。每个场景在空数据目录下加载一份 panel.py，给相关名字装记录型桩，经真实入口
（HTTP 路由或产品函数）触发，再断言该名字的桩 call_count >= 1。
"""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

NAMES = fk.stub_names()


class FakeResponse:
    def __init__(self, payload):
        self._payload = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeSock:
    def close(self):
        pass


# ------------------------------------------------------------------ 场景

def scenario_start_task_flow(tmp_path, monkeypatch):
    """POST /api/task/start 走真实 start_task：沿途读到的名字全部打桩记录。"""
    panel = fk.load_panel(tmp_path)
    (tmp_path / "browser_env.json").write_text(json.dumps({"NARUTO_BROWSER": "/fake/chromium"}), encoding="utf-8")
    stubs = fk.install(panel, monkeypatch, **{
        "installed": lambda: True,
        "task_snapshot": lambda: {"status": "running", "pid": 424242, "name": "完整运行"},
        "process_alive": lambda pid: False,
        "collecting_active": lambda: False,
        "cleanup_browser": lambda: None,
        "invalidate_qr": lambda: True,
        "build_env": lambda extra=None: {"PATH": "/usr/bin"},
        "ensure_chromedriver": lambda browser, driver, timeout=180: ("/fake/chromedriver", None),
        "py_exe": lambda: Path("/fake/venv/bin/python"),
        "now_text": lambda: "2026-12-28 09:00:00",
        "save_task": lambda state: None,
    })
    monkeypatch.setattr(panel.subprocess, "Popen", fk.Recorder("Popen", result=type("Proc", (), {"pid": 424242})()))
    with fk.PanelServer(panel) as server:
        assert server.post_json("/api/task/start", {"task": "main"}) == (200, {"ok": True})
    return stubs


def scenario_start_task_stub(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    stubs = fk.install(panel, monkeypatch, start_task=lambda task_id: (True, None))
    with fk.PanelServer(panel) as server:
        assert server.post_json("/api/task/start", {"task": "main"}) == (200, {"ok": True})
        assert server.post_json("/api/task/start", {"task": "bogus"}) == (200, {"ok": True})
    assert stubs["start_task"].last_args == ("bogus",)
    return stubs


def scenario_stop_task_stub(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    stubs = fk.install(panel, monkeypatch, stop_task=lambda: (True, None))
    with fk.PanelServer(panel) as server:
        assert server.post_json("/api/task/stop", {}) == (200, {"ok": True})
    return stubs


def scenario_api_status(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    stubs = fk.install(panel, monkeypatch, **{
        "installed": lambda: True,
        "task_snapshot": lambda: {"status": "idle"},
        "collecting_active": lambda: False,
        "latest_run": lambda: {"id": "20261228-010000", "version": "0.1.30"},
        "panel_version": lambda: "0.1.30-qa",
    })
    with fk.PanelServer(panel) as server:
        status, body = server.get_json("/api/status")
    assert status == 200
    assert body["panel_version"] == "0.1.30-qa"
    assert body["installed"] is True and body["collecting"] is False
    assert body["source_version"] == "0.1.30"
    return stubs


def scenario_post_schedule(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    stubs = fk.install(panel, monkeypatch, write_json=lambda path, payload: None)
    task_name = fk.TrackingDict({"main": "完整运行"}, name="TASK_NAME")
    monkeypatch.setattr(panel, "TASK_NAME", task_name)
    stubs["TASK_NAME"] = task_name
    jobs = [{"time": "01:00", "task": "main", "enabled": True}, {"time": "02:00", "task": "bogus"}]
    with fk.PanelServer(panel) as server:
        status, body = server.post_json("/api/schedule", jobs)
    assert status == 200
    assert body == {"ok": True, "schedule": [{"time": "01:00", "task": "main", "enabled": True}]}
    assert stubs["write_json"].last_args == (panel.SCHEDULE, body["schedule"])
    return stubs


def scenario_nav_click_no_cdp(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    stubs = fk.install(panel, monkeypatch, _debug_port=lambda: 0)
    with fk.PanelServer(panel) as server:
        status, body = server.post_json("/api/nav/click", {"x": 5, "y": 6})
    assert (status, body) == (503, {"ok": False, "error": "未找到引擎浏览器（CDP 端口）"})
    assert (panel.DATA / "logs" / "cdp-input.log").read_text(encoding="utf-8").strip().endswith("result=503_no_cdp")
    return stubs


def scenario_nav_click_forwarded(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    stubs = fk.install(panel, monkeypatch, _debug_port=lambda: 9222, _ws_click=lambda port, x, y: True)
    with fk.PanelServer(panel) as server:
        assert server.post_json("/api/nav/click", {"x": 5, "y": 6}) == (200, {"ok": True, "x": 5, "y": 6})
    assert stubs["_ws_click"].last_args == (9222, 5, 6)
    return stubs


def scenario_nav_click_websocket(tmp_path, monkeypatch):
    """真实 _ws_click：/json 列表桩出 start.qq.com 页面，记录 _ws_connect/_ws_send/_ws_recv 被调用。"""
    panel = fk.load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    page = [{"type": "page", "url": "https://start.qq.com/game", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/page/1"}]
    stubs = fk.install(panel, monkeypatch, **{
        "_debug_port": lambda: 9222,
        "_ws_connect": lambda host, port, path: FakeSock(),
        "_ws_send": lambda sock, text: None,
        "_ws_recv": lambda sock: b'{"id": 1}',
    })
    monkeypatch.setattr(panel.urllib.request, "urlopen", lambda url, timeout=3: FakeResponse(page))
    with fk.PanelServer(panel) as server:
        assert server.post_json("/api/nav/click", {"x": 5, "y": 6}) == (200, {"ok": True, "x": 5, "y": 6})
    assert stubs["_ws_connect"].last_args == ("127.0.0.1", 9222, "/devtools/page/1")
    sent = [call[0][1] for call in stubs["_ws_send"].calls]
    assert [json.loads(text)["params"]["type"] for text in sent] == ["mousePressed", "mouseReleased"]
    return stubs


def scenario_game_login(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    stubs = fk.install(panel, monkeypatch, **{
        "task_snapshot": lambda: {"status": "idle"},
        "_profile_has_login": lambda: False,
    })
    with fk.PanelServer(panel) as server:
        status, body = server.post_json("/api/account/game/login", {"request_id": "qa-freeze-1"})
    assert (status, body) == (409, {"ok": False, "error": "start_login_required"})
    return stubs


def scenario_ensure_chromedriver(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)
    stubs = fk.install(panel, monkeypatch, **{
        "detect_chromium_version": lambda browser: "156.0.8078.79",
        "download_chromedriver": lambda version, dest, timeout=180: Path("/fake/chromedriver"),
        "write_json": lambda path, payload: None,
        "append_log": lambda text: None,
    })
    assert panel.ensure_chromedriver("/fake/chromium", None) == ("/fake/chromedriver", None)
    assert stubs["detect_chromium_version"].last_args == ("/fake/chromium",)
    assert stubs["download_chromedriver"].last_args == ("156.0.8078.79", panel.BROWSER / "chromedriver")
    return stubs


def scenario_download_chromedriver(tmp_path, monkeypatch):
    panel = fk.load_panel(tmp_path)

    def fake_fetch(url, target, timeout=120):
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("chromedriver-linux64/chromedriver", "#!/bin/sh\n")

    stubs = fk.install(panel, monkeypatch, **{
        "_npmmirror_cf_versions": lambda: ["157.0.1.0", "156.0.8065.0", "155.0.0.1"],
        "fetch_file": fake_fetch,
        "append_log": lambda text: None,
    })
    dest = tmp_path / "driver"
    driver = panel.download_chromedriver("156.0.8078.79", dest)
    assert driver == dest / "chromedriver-linux64" / "chromedriver"
    assert stubs["fetch_file"].last_args[0].endswith("/156.0.8078.79/linux64/chromedriver-linux64.zip")
    assert stubs["append_log"].last_args[0].startswith("[install] x86_64 下载 chromedriver 156.0.8078.79")
    return stubs


SCENARIOS = {
    # start_task 正常流
    "installed": scenario_start_task_flow, "task_snapshot": scenario_start_task_flow,
    "process_alive": scenario_start_task_flow, "collecting_active": scenario_start_task_flow,
    "cleanup_browser": scenario_start_task_flow, "invalidate_qr": scenario_start_task_flow,
    "py_exe": scenario_start_task_flow, "now_text": scenario_start_task_flow, "save_task": scenario_start_task_flow,
    # 入口函数本身被别处读取
    "start_task": scenario_start_task_stub, "stop_task": scenario_stop_task_stub,
    # GET /api/status
    "latest_run": scenario_api_status, "panel_version": scenario_api_status,
    # POST /api/schedule
    "TASK_NAME": scenario_post_schedule, "write_json": scenario_post_schedule,
    # POST /api/nav/click
    "_debug_port": scenario_nav_click_no_cdp, "_ws_click": scenario_nav_click_forwarded,
    "_ws_connect": scenario_nav_click_websocket, "_ws_send": scenario_nav_click_websocket,
    "_ws_recv": scenario_nav_click_websocket,
    # POST /api/account/game/login
    "_profile_has_login": scenario_game_login,
    # chromedriver 补装链
    "detect_chromium_version": scenario_ensure_chromedriver, "download_chromedriver": scenario_ensure_chromedriver,
    "_npmmirror_cf_versions": scenario_download_chromedriver, "fetch_file": scenario_download_chromedriver,
    "append_log": scenario_download_chromedriver,
}


# ------------------------------------------------------------------ 用例

def test_stub_names_file_lists_26_names():
    assert len(NAMES) == 26


def test_every_scenario_targets_a_listed_name():
    unknown = sorted(set(SCENARIOS) - set(NAMES))
    assert unknown == [], "场景覆盖了名单之外的名字（名单变了？）: %r" % unknown


@pytest.mark.parametrize("name", NAMES)
def test_stub_is_called_by_product_code(name, tmp_path, monkeypatch):
    scenario = SCENARIOS.get(name)
    assert scenario is not None, "名单里的 %s 还没有契约场景，请在 SCENARIOS 补齐" % name
    stubs = scenario(tmp_path, monkeypatch)
    stub = stubs[name]
    assert stub.call_count >= 1, "产品代码没有读取 panel.%s（桩未生效）" % name
