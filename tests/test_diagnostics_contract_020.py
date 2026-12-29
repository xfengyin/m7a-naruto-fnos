"""0.1.20 诊断入口与门禁引导契约：接口形状、顺序引导、二维码帧不落盘红线。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from engine.game_login import ManualLoginRuntime, probe_game_login


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Driver:
    """假驱动：按序列返回观测；记录任何点击（两条零点击路径必须始终为空）。"""

    def __init__(self, observations: list[dict], frame: bytes | None = b"png-frame") -> None:
        self.observations = list(observations)
        self.clicks: list[tuple[float, float]] = []
        self.last_frame = frame
        self.index = 0

    def observe(self) -> dict:
        item = self.observations[min(self.index, len(self.observations) - 1)]
        self.index += 1
        return item

    def click_rel(self, x_rel: float, y_rel: float) -> bool:
        self.clicks.append((x_rel, y_rel))
        return True


def _private_files(data_dir: Path) -> list[Path]:
    directory = Path(data_dir) / "private"
    return sorted(p for p in directory.iterdir() if p.is_file()) if directory.is_dir() else []


def _load_panel(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_PROFILE_DIR", raising=False)
    spec = importlib.util.spec_from_file_location(
        "panel_diag_contract_020",
        str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py"),
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


# ---- 门禁原因 → 可执行下一步 ----


def test_next_action_maps_fixed_gate_reasons(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    expected = {
        "mfa_blocked_game_login": "game_manual",
        "mfa_blocked_start_login": "login",
        "mfa_blocked_main_screen_unstable": "game_manual",
    }
    for reason, task in expected.items():
        action = panel.next_action(reason)
        assert action is not None, reason
        assert action["task"] == task, reason
        assert action["label"] and action["hint"], reason
    # mfa_gate 真实会返回的全部阻断枚举都必须有引导；漏一个面板就退回只甩枚举。
    for reason in ("mfa_task_pending_real_device", "security_check",
                   "mfa_blocked_security_check", "mfa_legacy_anchor_mixed"):
        action = panel.next_action(reason)
        assert action is not None, reason
        assert action["task"] is None, reason
        assert action["hint"], reason
    unknown_screen = panel.next_action("mfa_blocked_screen_unknown")
    assert unknown_screen is not None
    assert unknown_screen["task"] == "game_manual"
    for reason in ("", None, "not_a_real_reason", "game_login_not_authorized"):
        assert panel.next_action(reason) is None, reason


def test_run_blocked_reason_reads_first_blocked_task(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    run = {"tasks": [
        {"task": "mail", "status": "succeeded"},
        {"task": "chest", "status": "blocked", "reason": "mfa_blocked_game_login"},
        {"task": "sign", "status": "blocked", "reason": "mfa_task_pending_real_device"},
    ]}
    assert panel.run_blocked_reason(run) == "mfa_blocked_game_login"
    assert panel.run_blocked_reason({}) is None
    assert panel.run_blocked_reason({"tasks": [{"status": "blocked"}]}) is None
    assert panel.run_blocked_reason(None) is None


def test_account_state_exposes_manual_login_order(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    monkeypatch.setattr(panel, "task_snapshot", lambda: {"status": "finished", "task": "main"})
    monkeypatch.setattr(panel, "latest_run", lambda: {
        "id": "20261224-113936", "state": "blocked",
        "tasks": [{"task": "mail", "status": "blocked", "reason": "mfa_blocked_game_login"}],
    })

    state = panel.account_state()

    assert state["game"]["needs_manual_login"] is True
    assert state["game"]["next_task"] == "game_manual"
    assert state["run"]["blocked_reason"] == "mfa_blocked_game_login"
    assert state["run"]["next_action"]["task"] == "game_manual"
    assert "半自动游戏登录" in state["run"]["manual_hint"]


def test_account_state_clears_manual_login_after_confirmation(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    saved = panel.load_game_state()
    saved.update({"authenticated": True, "main_screen_confirmed_by": "ocr_stable"})
    panel._write_game_state(saved)
    monkeypatch.setattr(panel, "task_snapshot", lambda: {"status": "finished"})
    monkeypatch.setattr(panel, "latest_run", lambda: {})

    state = panel.account_state()

    assert state["game"]["needs_manual_login"] is False
    assert state["game"]["next_task"] is None
    assert state["run"]["next_action"] is None


def test_diagnostics_endpoint_is_separate_and_zero_click(tmp_path: Path, monkeypatch) -> None:
    """诊断任务必须与 /api/tasks 分开暴露，且标注零点击、不进调度。"""
    panel = _load_panel(tmp_path, monkeypatch)
    # 阶段 3b：分发表随 HTTP 层搬到 `panel_kit/http.py`，路由字面量不再只在 `panel.py`；
    # 按 §91(B6) 的口径拼整棵面板树（`panel.py` 优先 + 其余按路径排序），只做「存在性」判定。
    panel_file = Path(panel.__file__).resolve()
    source = "\n".join([panel_file.read_text(encoding="utf-8")] +
                        [py.read_text(encoding="utf-8") for py in sorted((panel_file.parent / "panel_kit").rglob("*.py"))])
    assert "/api/tasks/diagnostics" in source
    assert '"zero_click": True' in source
    assert '"schedulable": False' in source

    ids = [tid for tid, _name, _desc in panel.DIAGNOSTIC_TASKS]
    assert ids == ["game_probe", "game_manual"]
    assert set(panel.DIAGNOSTIC_NAME) == set(ids)
    # 正式任务表不得被诊断任务污染，否则会进调度、被「完整运行」带上。
    assert not (set(ids) & set(panel.TASK_NAME))
    assert set(panel.RUN_NAME) == set(panel.TASK_NAME) | set(ids)
    assert panel.TASK_RUNNER_FLAGS == {
        "game_probe": ("game", ("--probe-game-login",)),
        "game_manual": ("game", ("--manual-login",)),
    }


def test_every_mfa_gate_reason_has_guidance(tmp_path: Path, monkeypatch) -> None:
    """对账 mfa_gate 源码里的全部阻断枚举，缺一个就红。"""
    panel = _load_panel(tmp_path, monkeypatch)
    gate = Path(panel.__file__).resolve().parents[1] / "engine" / "mfa_gate.py"
    text = gate.read_text(encoding="utf-8")
    reasons = {r for r in __import__("re").findall(r"mfa_[a-z_]+", text)
               if r.startswith("mfa_blocked_") or r == "mfa_legacy_anchor_mixed"
               or r == "mfa_task_pending_real_device"}
    assert reasons, "mfa_gate 枚举解析失败"
    missing = sorted(r for r in reasons if panel.next_action(r) is None)
    assert missing == [], "缺少引导的门禁原因：%s" % missing


# ---- 红线：二维码帧绝不落盘 ----


def test_probe_refuses_qr_visible_frame(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "qr_wait"}])
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["ok"] is False
    assert outcome["reason"] == "game_login_qr_visible"
    assert outcome["saved"] is False
    assert outcome["clicks"] == 0
    assert _private_files(tmp_path) == [], "二维码可见时不得把该帧落盘"


def test_probe_saves_on_platform_screen_only(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "platform_select"}])
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["ok"] is True and outcome["saved"] is True
    assert outcome["clicks"] == 0 and driver.clicks == []
    files = _private_files(tmp_path)
    assert len(files) == 1 and files[0].name.startswith("game_login_probe_")


# ---- 半自动登录：顺带取一帧，但只存一次且二维码页不存 ----


def test_manual_login_saves_single_frame_and_skips_qr(tmp_path: Path) -> None:
    clock = _Clock()
    driver = _Driver([{"screen": "platform_select"}, {"screen": "qr_wait"},
                      {"screen": "main_screen"}])
    outcome = ManualLoginRuntime(driver, data_dir=tmp_path, clock=clock,
                                 sleep=clock.sleep, max_steps=20).run()
    assert outcome["ok"] is True and outcome["reason"] == "game_main_screen_stable"
    assert driver.clicks == [] and outcome["clicks"] == []
    files = _private_files(tmp_path)
    assert len(files) == 1, "同一轮只允许存一帧"
    assert outcome["probe_path"] == str(files[0])


def test_manual_login_never_saves_qr_frames(tmp_path: Path) -> None:
    clock = _Clock()
    driver = _Driver([{"screen": "qr_wait"}])
    outcome = ManualLoginRuntime(driver, data_dir=tmp_path, clock=clock,
                                 sleep=clock.sleep, max_steps=3).run()
    assert outcome["ok"] is False
    assert _private_files(tmp_path) == [], "二维码页不得落盘"
    assert outcome["probe_path"] is None


def test_manual_login_without_data_dir_does_not_write(tmp_path: Path) -> None:
    clock = _Clock()
    driver = _Driver([{"screen": "platform_select"}, {"screen": "main_screen"}])
    outcome = ManualLoginRuntime(driver, clock=clock, sleep=clock.sleep, max_steps=20).run()
    assert outcome["ok"] is True
    assert outcome["probe_path"] is None
    assert _private_files(tmp_path) == []


# ---- 运行记录必须带 login_mode 与 probe_path ----


def test_surface_run_records_login_mode_and_probe_path(tmp_path: Path) -> None:
    import engine.task.runner as runner

    probe = tmp_path / "private" / "game_login_probe_x.png"
    runner.surface_run(tmp_path, {
        "date": "2026-12-24", "round": runner.ROUND_SUCCEEDED, "clicks": 0,
        "login_mode": "manual", "probe_path": str(probe),
        "tasks": [{"task": "game", "status": "succeeded"}],
    })
    records = [json.loads(p.read_text(encoding="utf-8"))
               for p in (tmp_path / "logs" / "runs").glob("*.json") if p.stem != "active"]
    assert len(records) == 1
    record = records[0]
    assert record["login_mode"] == "manual"
    assert record["probe_path"] == str(probe)
    assert record["clicks"] == 0


def test_next_action_covers_new_mfa_runner_reasons(tmp_path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    for reason in ("mfa_runtime_unavailable", "mfa_assets_missing",
                   "mfa_geometry_unverified", "mfa_task_security_check",
                   "mfa_task_security_probe_failed", "mfa_swipe_sink_unavailable",
                   "mfa_task_timeout", "mfa_task_pipeline_failed"):
        action = panel.next_action(reason)
        assert action is not None, reason
        assert action["label"] and action["hint"], reason
    assert panel.next_action("mfa_geometry_unverified")["task"] is None
    assert panel.next_action("mfa_task_timeout")["task"] == "main"
    assert panel.next_action("mfa_task_pipeline_failed")["task"] == "main"
