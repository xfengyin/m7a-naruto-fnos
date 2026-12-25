"""0.1.24 字段契约负控：login_mode 全路径非 null、start_session_state.reused 真回写。

验收判据（来自 MFA-2 设计 §6 审计字段）：
- `logs/runs/<run_id>.json` 的顶层 `login_mode ∈ {auto, probe, manual}`，`main` / `game` /
  `probe` / `manual` 四条路径都不得为 null；
- `start_session_state.json` 的 `reused` 必须是「进闸即已登录」的真实标记，不得硬编码 false。

在旧实现（1f873f8）上这两条必红：`mfa_gate` 拦截块不写 `login_mode`、
`start_cloud.py` 硬编码 `'reused': False`。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from engine.game_login import EVIDENCE_VERSION, PLATFORMS


def _record(data_dir: Path) -> dict:
    active = data_dir / "logs" / "runs" / "active.json"
    run_id = json.loads(active.read_text(encoding="utf-8"))["id"]
    return json.loads(
        (data_dir / "logs" / "runs" / (run_id + ".json")).read_text(encoding="utf-8")
    )


class _Driver:
    def __init__(self, observations: list[dict]) -> None:
        self.observations = observations
        self.clicks: list[tuple[float, float]] = []
        self.last_frame = b"qa-frame"
        self.index = 0

    def observe(self) -> dict:
        item = self.observations[min(self.index, len(self.observations) - 1)]
        self.index += 1
        return item

    def click_rel(self, x_rel: float, y_rel: float) -> bool:
        self.clicks.append((x_rel, y_rel))
        return True


def _evidence() -> dict:
    return {
        "verified": True,
        "version": EVIDENCE_VERSION,
        "platform_options": {
            name: {"click_rel": [0.2, 0.7], "selected_check": "selected-" + name,
                   "selected_check_rel": [0.2, 0.68]}
            for name in PLATFORMS
        },
        "agreement": {"click_rel": [0.16, 0.86], "checked_check": "agreement-checked",
                      "checked_check_rel": [0.16, 0.84]},
        "qr": {"visible_check": "qr-visible", "visible_check_rel": [0.5, 0.5]},
        "main_screen": {"features": ["邮箱", "宝箱", "签到"]},
        "pixel_checks": {
            "0.2000,0.6800": {"rgb": [1, 2, 3]},
            "0.1600,0.8400": {"rgb": [1, 2, 3]},
            "0.5000,0.5000": {"rgb": [1, 2, 3]},
        },
        "source": "qa-offline-fixture",
        "sha256": "a" * 64,
    }


def _drive_runner(monkeypatch, data_dir: Path, argv: list[str], driver=None) -> int:
    import engine.game_login as game_login
    import engine.task.runner as runner_mod
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return True

        def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:  # type: ignore[override]
            return True

    class _VClock:
        def __init__(self) -> None:
            self.now = 0.0

        def __call__(self) -> float:
            return self.now

        def sleep(self, seconds: float) -> None:
            self.now += seconds

    class _FastManual(game_login.ManualLoginRuntime):
        """虚拟时钟 + 极小步数：不消耗真实时间，只驱动出运行记录。"""

        def __init__(self, drv, **kwargs):
            clk = _VClock()
            kwargs.setdefault("clock", clk)
            kwargs.setdefault("sleep", clk.sleep)
            kwargs.setdefault("scan_timeout", 1.0)
            kwargs.setdefault("max_steps", 3)
            super().__init__(drv, **kwargs)

    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(runner_mod, "_build_game_login_driver",
                        lambda evidence: driver or _Driver([{"screen": "game_login_screen"}]))
    monkeypatch.setattr(game_login, "ManualLoginRuntime", _FastManual)
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setenv("NARUTO_DATA_DIR", str(data_dir))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    return runner_mod.main()


def test_main_blocked_at_mfa_gate_has_login_mode(monkeypatch, tmp_path: Path) -> None:
    """main 在 mfa_gate 被拦：运行记录 login_mode 必须是 auto，不得 null。"""
    rc = _drive_runner(monkeypatch, tmp_path, ["runner.py", "main"])
    assert rc == 3
    rec = _record(tmp_path)
    assert rec["round"] == "blocked"
    assert rec["tasks"][0]["phase"] == "mfa_gate"
    assert rec["tasks"][0]["reason"] == "mfa_blocked_game_login"
    assert rec.get("login_mode") == "auto", f"mfa_gate 拦截路径缺 login_mode: {rec.get('login_mode')!r}"


def test_game_blocked_at_evidence_gate_has_login_mode(monkeypatch, tmp_path: Path) -> None:
    """game 无证据被拦：login_mode 必须是 auto。"""
    rc = _drive_runner(monkeypatch, tmp_path, ["runner.py", "game"])
    assert rc == 3
    rec = _record(tmp_path)
    assert rec["tasks"][0]["reason"] == "game_login_evidence_unavailable"
    assert rec.get("login_mode") == "auto"


def test_probe_run_has_login_mode_probe(monkeypatch, tmp_path: Path) -> None:
    rc = _drive_runner(monkeypatch, tmp_path, ["runner.py", "game", "--probe-game-login"])
    assert rc == 0
    rec = _record(tmp_path)
    assert rec["login_mode"] == "probe", rec.get("login_mode")
    assert rec["clicks"] == 0


def test_manual_run_has_login_mode_manual(monkeypatch, tmp_path: Path) -> None:
    rc = _drive_runner(monkeypatch, tmp_path, ["runner.py", "game", "--manual-login"])
    rec = _record(tmp_path)
    assert rec["login_mode"] == "manual", rec.get("login_mode")
    assert rec["clicks"] == 0


# ---------------------------------------------- reused 真实回写


def _controller(tmp_path: Path):
    from engine.start_cloud import StartCloudController

    return StartCloudController(
        data_dir=tmp_path, qr_file=tmp_path / "private" / "qrcode_login.png"
    )


def test_reused_snapshot_true_after_note_login_reused(monkeypatch, tmp_path: Path) -> None:
    """进闸即已登录（复用既有会话）→ 快照 reused 必须为 true、status logged_in。"""
    ctl = _controller(tmp_path)
    assert hasattr(ctl, "note_login_reused"), "新实现必须提供 note_login_reused（写回 reused）"
    monkeypatch.setattr(ctl, "_evaluate", lambda js, *a, **k: True)
    monkeypatch.setattr(ctl, "invalidate_qr", lambda: True)
    ctl.note_login_reused()
    assert ctl.login_ok() is True
    snap = json.loads((tmp_path / "start_session_state.json").read_text(encoding="utf-8"))
    assert snap["status"] == "logged_in"
    assert snap["reused"] is True, f"复用标记没写回快照: {snap}"


def test_reused_snapshot_false_when_not_reused(monkeypatch, tmp_path: Path) -> None:
    """没走复用（未置标记）时快照 reused 必须为 false。"""
    ctl = _controller(tmp_path)
    monkeypatch.setattr(ctl, "_evaluate", lambda js, *a, **k: True)
    monkeypatch.setattr(ctl, "invalidate_qr", lambda: True)
    assert ctl.login_ok() is True
    snap = json.loads((tmp_path / "start_session_state.json").read_text(encoding="utf-8"))
    assert snap["status"] == "logged_in"
    assert snap["reused"] is False


def test_panel_start_reused_reads_snapshot(tmp_path: Path, monkeypatch) -> None:
    """面板 start.reused 必须取自快照，快照为 true 时面板也为 true。"""
    import importlib.util

    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_PROFILE_DIR", raising=False)
    spec = importlib.util.spec_from_file_location(
        "panel_login_field_024", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    panel = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(panel)

    (tmp_path / "start_session_state.json").write_text(
        json.dumps({"status": "logged_in", "reused": True, "reason": None,
                    "checked_at": "2026-12-25T00:00:00Z"}),
        encoding="utf-8",
    )
    start = panel.account_state()["start"]
    assert start["status"] == "logged_in"
    assert start["reused"] is True
    assert "会话复用" in start["status_text"]
