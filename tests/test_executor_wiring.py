"""真实执行器接线单测：env 门控、登录闸状态机、RUNS surfacing、红线不变。"""

from __future__ import annotations

import json
from pathlib import Path

from engine.task.executor import NoopExecutor, StartCloudExecutor, resolve_executor
from engine.task.runner import surface_run


class FakeController:
    """假 START 控制器：登录闸状态可编排（CI 无浏览器）。"""

    def __init__(self, *, login_ok_first: int = 0, qr_png: bytes | None = b"\x89PNG") -> None:
        self.calls = {"login_ok": 0, "dialog": 0, "extract": 0, "save": 0}
        self._ok_after = login_ok_first
        self._ok_count = 0
        self.qr_png = qr_png
        self.driver = None

    def login_ok(self) -> bool:
        self.calls["login_ok"] += 1
        self._ok_count += 1
        return self._ok_count > self._ok_after

    def driver_alive(self) -> bool:
        return True

    def relaunch(self, *, headless: bool = True) -> bool:
        return True

    def ensure_login_dialog(self) -> bool:
        self.calls["dialog"] += 1
        return True

    def extract_qr(self) -> bytes | None:
        self.calls["extract"] += 1
        return self.qr_png

    def save_qr(self, png: bytes) -> None:
        self.calls["save"] += 1

    def close_login_dialog(self) -> bool:
        self.calls["close"] = self.calls.get("close", 0) + 1
        return True

    def launch(self, headless: bool = True) -> None:
        pass


def test_resolve_executor_env_gated(monkeypatch, tmp_path: Path) -> None:
    """NARUTO_EXECUTOR 缺省/关 -> 占位（红线安全）；=1 -> 真实执行器。"""
    monkeypatch.delenv("NARUTO_EXECUTOR", raising=False)
    ex = resolve_executor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    assert isinstance(ex, NoopExecutor), "缺省必须占位（CI/未接线，不拉浏览器）"
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    ex = resolve_executor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    assert isinstance(ex, StartCloudExecutor)


def test_login_gate_produces_qr_and_waits_scan(monkeypatch, tmp_path: Path) -> None:
    ctl = FakeController(login_ok_first=2)  # 第 3 次轮询才登录成功
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    ok = ex.ensure_start_login(scan_timeout=6)
    assert ok is True
    assert ctl.calls["extract"] >= 1, "必须提取过二维码"
    assert ctl.calls["save"] >= 1, "二维码必须写 private（面板 /api/qrcode.png 出图）"
    assert ctl.calls["login_ok"] >= 3
    assert ex._login_done is True


def test_login_gate_timeout_returns_false(monkeypatch, tmp_path: Path) -> None:
    ctl = FakeController(login_ok_first=10**6)  # 永不登录
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    ex._controller = ctl
    ex._ensure_controller = lambda: ctl  # type: ignore[method-assign]
    ok = ex.ensure_start_login(scan_timeout=1)
    assert ok is False, "扫码超时 -> 登录闸失败"


def test_surface_run_writes_runs_format(tmp_path: Path) -> None:
    result = {
        "date": "2026-12-17", "round": "blocked", "clicks": 0,
        "tasks": [{"task": "mail", "status": "blocked", "reason": "anchor_unverified"}],
        "started_at": "2026-12-17T13:00:00+08:00", "finished_at": "2026-12-17T13:00:01+08:00",
    }
    surface_run(tmp_path, result)
    runs = tmp_path / "logs" / "runs"
    active = json.loads((runs / "active.json").read_text(encoding="utf-8"))
    run_id = active["id"]
    record = json.loads((runs / f"{run_id}.json").read_text(encoding="utf-8"))
    assert record["state"] == "blocked"
    assert record["tasks"][0]["reason"] == "anchor_unverified"
    assert record["round"] == "blocked"


def test_start_task_env_activates_executor() -> None:
    """0.1.8 回归：start_task 生产 env 必须设 NARUTO_EXECUTOR=1（真机激活真实执行器）。"""
    import re
    from pathlib import Path as _P

    # 阶段 3b：`start_task` 已搬到 services/tasks.py，源码断言跟到新位置
    source = _P(__file__).resolve().parents[1] / "app" / "panel" / "panel_kit" / "services" / "tasks.py"
    text = source.read_text(encoding="utf-8")
    assert re.search(r'env\[\"NARUTO_EXECUTOR\"\]\s*=\s*\"1\"', text), (
        "start_task env 必须设 NARUTO_EXECUTOR=1（否则真机走占位执行器，0.1.7 事故）"
    )


def test_runner_login_gate_runs_when_executor_active(monkeypatch, tmp_path: Path) -> None:
    """NARUTO_EXECUTOR=1 且执行器带 ensure_start_login -> runner 先过登录闸再跑任务。"""
    import engine.task.runner as runner
    from engine.task.executor import NoopExecutor

    calls = {"gate": 0}

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            calls["gate"] += 1
            return True  # 桩：登录成功（CI 不真拉浏览器）

    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    monkeypatch.setattr(runner, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(runner, "sys", None)  # 不触发
    import sys as _sys
    monkeypatch.setattr(runner, "sys", _sys)
    monkeypatch.setattr(_sys, "argv", ["runner.py", "mail"])
    rc = runner.main()
    assert calls["gate"] >= 1, "真实执行器激活时必须先过登录闸（出码等扫码）"
    assert rc in (0, 1, 3)


def test_real_executor_red_line_unverified(tmp_path: Path) -> None:
    """真实执行器下未验证锚点仍 0 点击：pipeline 入口 click 经 click_anchor 必 blocked。"""
    from engine.task.anchors import AnchorRegistry
    from engine.task.pipeline import ACT_CLICK, REC_WAIT, Pipeline, Step

    class Recorder:
        def __init__(self) -> None:
            self.clicks: list[tuple[int, int]] = []

        def ready(self) -> bool:
            return True

        def click(self, x: int, y: int) -> None:
            self.clicks.append((x, y))

        def content_rect(self) -> tuple[int, int, int, int]:
            return (0, 0, 1280, 520)

    reg = AnchorRegistry()  # 未验证
    recorder = Recorder()
    pipe = Pipeline(
        task="mail",
        steps={"mail_entry": Step(id="mail_entry", recognition=REC_WAIT, action=ACT_CLICK, anchor="mail_entry", next=[])},
        start="mail_entry", registry=reg, executor=recorder,
        detector=object(), audit_path=tmp_path / "anchor-audit.log",
    )
    status, reason = pipe.run(content_rect=(0, 0, 1280, 520))
    assert status == "blocked"
    assert "anchor_unverified" in (reason or "")
    assert recorder.clicks == [], "未验证锚点零点击（红线）"
    audit = (tmp_path / "anchor-audit.log").read_text(encoding="utf-8")
    assert '"clicks": 0' in audit


def test_browser_args_have_no_sandbox_and_scale1(monkeypatch, tmp_path: Path) -> None:
    """0.1.11：FNOS 无头必需 --no-sandbox + --force-device-scale-factor=1（DPR 错位→裁剪落空）。"""
    monkeypatch.delenv("NARUTO_NO_SANDBOX", raising=False)
    ctl = StartCloudExecutor(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png")
    from engine.start_cloud import StartCloudController as _C

    argv = _C(data_dir=tmp_path, qr_file=tmp_path / "q.png").browser_args()
    assert "--no-sandbox" in argv, "FNOS 无 SUID sandbox/userns，必须带 --no-sandbox"
    assert "--force-device-scale-factor=1" in argv, "DPR 必须固定 1（截图裁剪依赖 CSS px=设备 px）"
    monkeypatch.setenv("NARUTO_NO_SANDBOX", "0")
    assert "--no-sandbox" not in _C(data_dir=tmp_path, qr_file=tmp_path / "q.png").browser_args()


def test_qr_iframe_js_covers_qq_oauth_hosts() -> None:
    """QR 判定 host 候选必须覆盖 QQ OAuth 全家（graph/xui/ssl.ptlogin2/qr）。"""
    from engine.start_cloud import StartCloudController as _C

    js = _C.QR_IFRAME_JS
    for host in ("graph.qq.com", "xui.ptlogin2.qq.com", "ssl.ptlogin2.qq.com", "qr.qq.com"):
        assert host in js, f"QR iframe 判定缺 {host}"


def test_start_task_runner_uses_unbuffered_python() -> None:
    """runner 必须 -u 运行（stdout 行缓冲，task.log 实时可见——0.1.10「无日志输出」根因）。"""
    import re
    from pathlib import Path as _P

    # 阶段 3b：`start_task` 已搬到 services/tasks.py，源码断言跟到新位置
    source = _P(__file__).resolve().parents[1] / "app" / "panel" / "panel_kit" / "services" / "tasks.py"
    text = source.read_text(encoding="utf-8")
    assert re.search(r'py_exe\(\)\)\s*,\s*"-u"', text), "start_task 必须 -u 启动 runner"


def test_qr_logs_are_existence_only() -> None:
    """出码日志只记存在性 + private 路径；绝不打印二维码 URL/token（三月七格式红线）。"""
    from pathlib import Path as _P

    for rel in ("app/engine/task/runner.py", "app/engine/task/executor.py", "app/engine/start_cloud.py"):
        text = (_P(__file__).resolve().parents[1] / rel).read_text(encoding="utf-8")
        assert "login-platform/mobile.html" not in text
        assert "二维码图像" not in text
        assert "?tk=" not in text
