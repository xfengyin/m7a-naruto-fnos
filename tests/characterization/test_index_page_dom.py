"""阶段 0 · 切片 0.6 · DOM-1…DOM-6：加载真实 GET / 页面，经 HTTP 桩服务钉住前端可见行为。

测试计划 §2.6（裁定 1.8）：页面经 HTTP 加载（不 file://）；/api/* 一律 200 + 固定 JSON、不得 401；
桩记录调用次数与请求体；探针脚本在页面里跑断言并写回 <body data-dom-probe>。
DOM-6 的「端点 → 调用次数」金样存 tests/snapshots/golden/dom/<剧本>/api-calls.json，阶段 4 验收用；
金样只从「固定预算的首屏探针」取，轮询节奏另用短/长预算对照断言（见 dom_kit.run_probe）。

不改 app/、不改既有测试。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dom_kit import DomStubServer, base_account, base_status, base_tasks, load_index_html, png_bytes, run_probe  # noqa: E402

pytestmark = pytest.mark.dom

GOLDEN_DOM = Path(__file__).resolve().parents[1] / "snapshots" / "golden" / "dom"
LIVE_W, LIVE_H = 1920, 1080


def _api(**over) -> dict:
    api = {
        "/api/status": base_status(), "/api/account": base_account(), "/api/tasks": base_tasks(),
        "/api/tasks/diagnostics": [{"id": "game_manual", "name": "半自动游戏登录", "desc": "平台/协议/扫码由本人完成，程序零点击"},
                                   {"id": "game_probe", "name": "采集游戏登录页画面", "desc": "零点击：只截一帧存 private/"}],
        "/api/schedule": [], "/api/run": {"exists": False, "run": None}, "/api/settings": {},
        "/api/logs": "", "/api/install/log": "", "/api/qrcode": {"exists": False}, "/api/live": 404,
    }
    api.update(over)
    return api


def _server(tmp_path: Path, api: dict) -> DomStubServer:
    return DomStubServer(load_index_html(tmp_path), api)


def _calls_golden(server: DomStubServer) -> dict:
    """剧本结束时「端点 → 调用次数」，只记 /api/*（GET / 是页面本身）。"""
    return {p: server.count(p) for _, p, _ in server.calls if p.startswith("/api/")}


def _assert_golden(server: DomStubServer, scenario: str) -> None:
    """DOM-6：与金样逐键比对；NARUTO_SNAPSHOT_UPDATE=1 时重写（CI 中设置该变量直接失败，见 conftest）。"""
    path = GOLDEN_DOM / scenario / "api-calls.json"
    current = _calls_golden(server)
    if os.environ.get("NARUTO_SNAPSHOT_UPDATE") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(current, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
        return
    assert path.exists(), "缺 DOM 调用金样 %s（在基线上用 NARUTO_SNAPSHOT_UPDATE=1 生成一次）" % path
    golden = json.loads(path.read_text(encoding="utf-8"))
    assert current == golden, "端点调用次数与金样不一致\nnow=%s\ngolden=%s" % (
        json.dumps(current, sort_keys=True), json.dumps(golden, sort_keys=True))


# ---------------------------------------------------------------- DOM-1 页面骨架

def test_dom1_page_skeleton_nav_and_task_rows(tmp_path: Path) -> None:
    with _server(tmp_path, _api()) as srv:
        out = run_probe(srv, r"""
          result.nav = Array.from(document.querySelectorAll('.nav[data-page]')).map((el) => [el.dataset.page, el.textContent.trim()]);
          result.groups = Array.from(document.querySelectorAll('.nav-group')).map((el) => el.textContent.trim());
          result.navToggle = document.getElementById('nav-toggle');
          result.navManual = localStorage.getItem('nav_manual');
          result.taskRows = Array.from(document.querySelectorAll('#task-list .task-row')).map((row) => ({
            name: row.querySelector('.task-main b').textContent, desc: row.querySelector('.task-main span').textContent,
            order: row.querySelector('.task-check').textContent, badge: row.querySelector('.badge').textContent,
            runBtn: row.querySelector('button') ? row.querySelector('button').textContent : null}));
          result.ovRows = Array.from(document.querySelectorAll('#ov-tasks .task-row')).map((row) => ({
            name: row.querySelector('.task-main b').textContent, runBtn: row.querySelector('button') ? row.querySelector('button').textContent : null}));
          result.loginBtns = {prelogin: document.getElementById('acc-prelogin').textContent, relogin: document.getElementById('acc-relogin').textContent,
                              gameLogin: document.getElementById('game-acc-login').textContent};
          result.version = document.getElementById('side-version').textContent;
          result.theme = document.body.dataset.theme;
        """, ready="""
          document.querySelectorAll('#task-list .task-row').length >= 3 &&
          document.querySelectorAll('#ov-tasks .task-row').length >= 3""")
        assert out["nav"] == [["overview", "总览"], ["tasks", "任务"], ["running", "运行与画面"], ["capture", "采集辅助"],
                              ["account", "账号"], ["schedule", "调度计划"], ["logs", "日志"], ["settings", "设置与更新"]]
        assert out["groups"] == ["工作台", "账号与计划", "诊断与设置"]
        assert out["navToggle"] is None, "#nav-toggle 必须不存在"
        assert out["navManual"] is None, "localStorage.nav_manual 门禁必须不存在"
        assert [r["name"] for r in out["taskRows"]] == ["邮箱", "活跃宝箱", "月签到 / 一乐拉面"]
        assert [r["order"] for r in out["taskRows"]] == ["1", "2", "3"], "任务顺序锁 1/2/3"
        assert all(r["desc"].endswith("· 固定启用") for r in out["taskRows"]), out["taskRows"]
        assert [r["runBtn"] for r in out["taskRows"]] == ["立即运行"] * 3
        assert [r["name"] for r in out["ovRows"]] == ["邮箱", "活跃宝箱", "月签到 / 一乐拉面"]
        assert all(r["runBtn"] is None for r in out["ovRows"]), "总览的任务行不带运行按钮"
        assert out["loginBtns"] == {"prelogin": "仅登录（生成 START 二维码）", "relogin": "重新扫码", "gameLogin": "登录游戏账号"}
        assert out["version"] == "版本 0.1.30"
        assert out["theme"] == "light", "无存储时默认浅色主题"
        _assert_golden(srv, "dom1-skeleton")
        # 账号页由 loadPageData('account') → loadAccount() → renderAccount() 渲染 START 登录态（首屏不渲染）
        srv.reset()
        acc = run_probe(srv, r"""
          result.accBadge = document.getElementById('acc-badge').textContent;
          result.accState = document.getElementById('acc-state').textContent;
          result.accUid = document.getElementById('acc-uid').textContent;
          result.gameBadge = document.getElementById('game-acc-badge').textContent;
        """, hash_fragment="#account",
            ready="document.getElementById('acc-state').textContent !== '—'")
        assert acc["accBadge"] == "已登录", acc
        assert acc["accUid"] == "dom-stub", acc


# ---------------------------------------------------------------- DOM-2 collecting 开关

def test_dom2_collecting_shows_hint_and_keeps_polling(tmp_path: Path) -> None:
    """collecting 为真且任务已终态：采集提示与 overlay 可见，且运行页轮询不停（navPollDecision → 'poll'）。"""
    api = _api()
    api["/api/status"] = lambda m, b: base_status(collecting=True, task={"name": "main", "status": "finished"})
    with _server(tmp_path, api) as srv:
        out = run_probe(srv, r"""
          result.noteHidden = document.getElementById('ov-collect-note').hidden;
          result.noteText = document.getElementById('ov-collect-note').textContent;
          result.capState = document.getElementById('cap-state').textContent;
          result.overlayHidden = document.getElementById('nav-overlay').hidden;
          result.topTask = document.getElementById('top-task').textContent;
        """, hash_fragment="#running",
            ready="document.getElementById('cap-state').textContent !== '—'")
        assert out["noteHidden"] is False and "锚点采集进行中" in out["noteText"], out
        assert out["capState"].startswith("进行中"), out["capState"]
        assert out["overlayHidden"] is False, "采集期 overlay 必须显示"
        assert out["topTask"] == "采集中", out["topTask"]
        _assert_golden(srv, "dom2-collecting")
        # 首屏固定调用（init / loadRunning / loadRun 共 3 次）之外，2000ms 轮询必须继续追加 /api/run
        srv.reset()
        run_probe(srv, "result.x = 1;", hash_fragment="#running", virtual_time_ms=6000)
        long_calls = srv.count("/api/run")
        assert long_calls >= 3 + 2, "collecting 为真时必须持续轮询 /api/run（6s 内 ≥2 次），实际 %d 次" % long_calls


def test_dom2_not_collecting_stops_polling_on_terminal_task(tmp_path: Path) -> None:
    """collecting 为假且任务已终态：采集提示与 overlay 隐藏，运行页轮询在首屏后停止（navPollDecision → 'stop'）。"""
    api = _api()
    api["/api/status"] = lambda m, b: base_status(collecting=False, task={"name": "main", "status": "finished"})
    with _server(tmp_path, api) as srv:
        out = run_probe(srv, r"""
          result.noteHidden = document.getElementById('ov-collect-note').hidden;
          result.overlayHidden = document.getElementById('nav-overlay').hidden;
          result.capState = document.getElementById('cap-state').textContent;
        """, hash_fragment="#running",
            ready="document.getElementById('cap-state').textContent !== '—'")
        assert out["noteHidden"] is True, out
        assert out["overlayHidden"] is True, "未采集时 overlay 隐藏"
        assert not out["capState"].startswith("进行中"), out["capState"]
        _assert_golden(srv, "dom2-terminal")
        short_calls = srv.count("/api/run")
        srv.reset()
        run_probe(srv, "result.x = 1;", hash_fragment="#running", virtual_time_ms=12000)
        long_calls = srv.count("/api/run")
        assert long_calls == short_calls, (
            "未采集且任务终态时轮询必须停止：短预算 %d 次，12s 长预算后 %d 次" % (short_calls, long_calls))


# ---------------------------------------------------------------- DOM-3 手动导航点击

def test_dom3_live_img_click_forwards_letterbox_coordinates(tmp_path: Path) -> None:
    api = _api()
    api["/api/live"] = png_bytes(LIVE_W, LIVE_H)
    api["/api/nav/click"] = lambda m, b: {"ok": True}
    with _server(tmp_path, api) as srv:
        out = run_probe(srv, r"""
          const img = document.getElementById('live-img');
          await new Promise((r) => { if (img.complete && img.naturalWidth) r(); else img.onload = r; });
          const rect = img.getBoundingClientRect();
          result.rect = {left: rect.left, top: rect.top, width: rect.width, height: rect.height};
          result.natural = [img.naturalWidth, img.naturalHeight];
          const scale = Math.min(rect.width / img.naturalWidth, rect.height / img.naturalHeight);
          const drawW = img.naturalWidth * scale, offX = (rect.width - drawW) / 2;
          function fire(cx, cy) { img.dispatchEvent(new MouseEvent('click', {clientX: cx, clientY: cy, bubbles: true})); }
          // 先点黑边（同步 toast），再点绘制区（异步转发后会覆盖 toast）
          const drawH = img.naturalHeight * scale, offY = (rect.height - drawH) / 2;
          result.bar = offX > 0 ? 'left' : 'top';
          if (offX > 0) fire(rect.left + offX / 2, rect.top + rect.height / 2); else fire(rect.left + rect.width / 2, rect.top + offY / 2);
          await new Promise((r) => setTimeout(r, 100));
          result.barToast = document.getElementById('toast').textContent;
          result.barToastClass = document.getElementById('toast').className;
          fire(rect.left + offX + drawW / 2, rect.top + offY + drawH / 2);   // 绘制区中心 → 原图中心
          fire(rect.left + offX + 10, rect.top + offY + drawH / 2);          // 绘制区左缘内 10px
          await new Promise((r) => setTimeout(r, 300));
          result.toast = document.getElementById('toast').textContent;
        """, hash_fragment="#running",
            ready="!!document.getElementById('live-img').getAttribute('src')")
        assert out["natural"] == [LIVE_W, LIVE_H], out
        bodies = [json.loads(b) for b in srv.bodies("/api/nav/click")]
        assert len(bodies) == 2, "黑边点击不得转发；绘制区中心与左缘各转发一次，实际 %d 次" % len(bodies)
        assert all(m == "POST" for m, p, _ in srv.calls if p == "/api/nav/click")
        scale = min(out["rect"]["width"] / LIVE_W, out["rect"]["height"] / LIVE_H)
        # 中心 → 原图像素中心；左缘内 10px → x ≈ 10/scale（headless 下 rect 为亚像素，容差 ±3）。
        # 两次点击紧挨着发出，fetch 走不同连接，桩记录的到达顺序不保证与派发顺序一致 → 按坐标集合匹配。
        def near(body: dict, x: float, y: float) -> bool:
            return abs(body["x"] - x) <= 3 and abs(body["y"] - y) <= 3
        assert sum(near(b, LIVE_W / 2, LIVE_H / 2) for b in bodies) == 1, bodies
        assert sum(near(b, 10 / scale, LIVE_H / 2) for b in bodies) == 1, bodies
        assert "点在画面外（letterbox 黑边），未转发" in out["barToast"], out
        assert "err" in out["barToastClass"], out["barToastClass"]
        assert "人工导航" in out["toast"] and "已转发" in out["toast"], out["toast"]
        _assert_golden(srv, "dom3-click")


def test_dom3_click_403_toasts_backend_reason(tmp_path: Path) -> None:
    api = _api()
    api["/api/live"] = png_bytes(LIVE_W, LIVE_H)
    api["/api/nav/click"] = 403
    with _server(tmp_path, api) as srv:
        out = run_probe(srv, r"""
          const img = document.getElementById('live-img');
          await new Promise((r) => { if (img.complete && img.naturalWidth) r(); else img.onload = r; });
          const rect = img.getBoundingClientRect();
          img.dispatchEvent(new MouseEvent('click', {clientX: rect.left + rect.width / 2, clientY: rect.top + rect.height / 2, bubbles: true}));
          await new Promise((r) => setTimeout(r, 300));
          result.toast = document.getElementById('toast').textContent;
        """, hash_fragment="#running",
            ready="!!document.getElementById('live-img').getAttribute('src')")
        assert srv.count("/api/nav/click") == 1
        assert "转发失败" in out["toast"] and "stub_403" in out["toast"], out["toast"]


# ---------------------------------------------------------------- DOM-4 overlay 不拦截

def test_dom4_overlay_pointer_events_none_and_cursor_crosshair(tmp_path: Path) -> None:
    with _server(tmp_path, _api()) as srv:
        out = run_probe(srv, r"""
          result.overlay = getComputedStyle(document.getElementById('nav-overlay')).pointerEvents;
          result.cursor = getComputedStyle(document.getElementById('live-img')).cursor;
          result.overlayHiddenWhenIdle = document.getElementById('nav-overlay').hidden;
          result.livePanelHiddenWhenNoFrame = document.getElementById('live-panel').hidden;
        """, hash_fragment="#running",
            ready="document.getElementById('cap-state').textContent !== '—' && "
                   "(document.getElementById('live-panel').hidden || "
                   "!!document.getElementById('live-img').getAttribute('src'))")
        assert out["overlay"] == "none"
        assert out["cursor"] == "crosshair"
        assert out["overlayHiddenWhenIdle"] is True, "未采集时 overlay 隐藏"
        assert out["livePanelHiddenWhenNoFrame"] is True, "/api/live 404 时画面区隐藏"


# ---------------------------------------------------------------- DOM-5 安装日志轮询

def _install_status(status: str) -> dict:
    return base_status(installed=False, install={"status": status, "current": "下载浏览器" if status == "running" else "", "error": ""})


def test_dom5_install_running_polls_install_log_then_stops(tmp_path: Path) -> None:
    """install.status=running → 1.5s 轮询 /api/install/log；状态转非 running 后轮询停止。

    桩的 /api/status 在安装日志被拉满 3 次后改回 done：页面随后的 refreshStatus 看到 done 即 clearInterval。
    """
    api = _api()
    api["/api/status"] = lambda m, b: _install_status("done" if srv.count("/api/install/log") >= 3 else "running")
    with _server(tmp_path, api) as srv:
        out = run_probe(srv, r"""
          result.installState = document.getElementById('install-state').textContent;
          result.installCardHidden = document.getElementById('install-card').hidden;
          result.installBtnHidden = document.getElementById('install-btn').hidden;
        """, ready="document.getElementById('install-state').textContent !== ''")
        assert out["installState"] == "正在：下载浏览器", out["installState"]
        assert out["installCardHidden"] is False, "安装中进度卡可见"
        assert out["installBtnHidden"] is True, "安装中「安装引擎」按钮隐藏"
        _assert_golden(srv, "dom5-install")
        short_calls = srv.count("/api/install/log")
        assert short_calls >= 2, "running 时 1.5s 轮询 /api/install/log（首屏 1 次 + 1500ms 一次），实际 %d 次" % short_calls
        srv.reset()
        run_probe(srv, "result.x = 1;", virtual_time_ms=6000)
        mid_calls = srv.count("/api/install/log")
        assert mid_calls >= short_calls + 1, "running 期间轮询必须继续，%d → %d" % (short_calls, mid_calls)
        srv.reset()
        run_probe(srv, "result.x = 1;", virtual_time_ms=12000)
        long_calls = srv.count("/api/install/log")
        assert long_calls == mid_calls, "状态转非 running 后轮询必须停止：6s 预算 %d 次，12s 预算 %d 次" % (mid_calls, long_calls)


def test_dom5_install_done_does_not_poll_install_log(tmp_path: Path) -> None:
    """反面对照：install.status 非 running 时只在首屏拉一次安装日志（未安装时 init 调 refreshInstallLog），之后不轮询。"""
    api = _api()
    api["/api/status"] = lambda m, b: _install_status("done")
    with _server(tmp_path, api) as srv:
        out = run_probe(srv, r"""
          result.installState = document.getElementById('install-state').textContent;
          result.installBtnHidden = document.getElementById('install-btn').hidden;
        """, ready="document.getElementById('install-state').textContent !== ''")
        assert out["installState"] == "已完成", out["installState"]
        assert out["installBtnHidden"] is False, "未安装且非 running 时显示「安装引擎」"
        _assert_golden(srv, "dom5-install-done")
        short_calls = srv.count("/api/install/log")
        assert short_calls == 1, "非 running 时首屏只拉一次 /api/install/log，实际 %d 次" % short_calls
        srv.reset()
        run_probe(srv, "result.x = 1;", virtual_time_ms=12000)
        assert srv.count("/api/install/log") == short_calls, "非 running 时 12s 内不得轮询 /api/install/log"


# ---------------------------------------------------------------- DOM-6 金样集合自检

def test_dom6_golden_scenarios_present() -> None:
    files = sorted(p.parent.name for p in GOLDEN_DOM.glob("*/api-calls.json"))
    assert files == ["dom1-skeleton", "dom2-collecting", "dom2-terminal", "dom3-click", "dom5-install", "dom5-install-done"], files
    for p in GOLDEN_DOM.glob("*/api-calls.json"):
        data = json.loads(p.read_text(encoding="utf-8"))
        assert all(k.startswith("/api/") for k in data), p
        assert "/api/status" in data, "%s 必须含页面初始化必然触发的 /api/status" % p
        assert not any(k == "/login" or k == "/logout" for k in data), p
