"""0.1.24 证据红线负控：安全验证停手、二维码帧不落盘、clicks=0 路径、无 OCR 原文。

判据（MFA-2 设计 §6 停手规则 + §8 离线可上场）：
- 命中安全验证/安全词 → 立即停手，reason 固定，clicks=0，不落盘、不重试；
- probe 命中 qr_wait → game_login_qr_visible 且不保存（二维码帧红线）；
- private/ 之外不得出现帧；公共日志/运行记录不得含 OCR 原文；
- 门禁拦截运行 clicks=0 且 login_mode 不为 null。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from engine.game_login import ManualLoginRuntime, probe_game_login

SENTINEL = "邮箱宝箱签到-SENTINEL-OCR-TEXT"


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


class _Driver:
    def __init__(self, observations: list[dict], frame: bytes | None = b"png-frame") -> None:
        self.observations = observations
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


def _all_files(data_dir: Path) -> list[Path]:
    return sorted(p for p in data_dir.rglob("*") if p.is_file())


def test_probe_security_check_stops_without_saving_frame(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "security_check"}], frame=b"png-frame")
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["ok"] is False
    assert outcome["reason"] == "security_check"
    assert outcome["saved"] is False
    assert outcome["clicks"] == 0
    assert driver.clicks == []
    assert driver.index == 1, "只允许观测一帧，不得重试"
    assert _all_files(tmp_path) == [], "安全验证帧不得落盘"


def test_probe_qr_wait_never_saves_qr_frame(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "qr_wait"}], frame=b"png-frame-with-qr")
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["ok"] is False
    assert outcome["reason"] == "game_login_qr_visible"
    assert outcome["saved"] is False
    assert outcome["clicks"] == 0
    assert driver.clicks == []
    assert _all_files(tmp_path) == [], "二维码页帧绝不得落盘"


def test_probe_unknown_screen_never_saves(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "unknown"}])
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["ok"] is False and outcome["saved"] is False
    assert outcome["reason"] == "game_login_screen_unknown"
    assert _all_files(tmp_path) == []


def test_probe_saved_frame_only_in_private_0600(tmp_path: Path) -> None:
    driver = _Driver([{"screen": "game_login_screen"}])
    outcome = probe_game_login(tmp_path, driver)
    assert outcome["saved"] is True and outcome["clicks"] == 0
    files = _all_files(tmp_path)
    assert len(files) == 1
    assert files[0].parent.name == "private"
    assert files[0].name.startswith("game_login_probe_") and files[0].suffix == ".png"
    assert (files[0].stat().st_mode & 0o777) == 0o600
    assert "evidence" not in str(files[0])


def test_manual_runtime_stops_on_security_check_zero_clicks(tmp_path: Path) -> None:
    clk = _Clock()
    driver = _Driver([{"screen": "security_check"}])
    outcome = ManualLoginRuntime(
        driver, data_dir=tmp_path, clock=clk, sleep=clk.sleep, max_steps=10
    ).run()
    assert outcome["ok"] is False
    assert outcome["reason"] == "security_check"
    assert outcome["clicks"] == []
    assert driver.clicks == []
    assert _all_files(tmp_path) == []


def test_manual_runtime_never_writes_authenticated_without_stable_screen(tmp_path: Path) -> None:
    clk = _Clock()
    driver = _Driver([{"screen": "unknown"}])
    outcome = ManualLoginRuntime(
        driver, data_dir=tmp_path, clock=clk, sleep=clk.sleep, max_steps=5
    ).run()
    assert outcome["ok"] is False
    assert outcome["clicks"] == []
    assert not (tmp_path / "game_login_state.json").exists()


def test_gate_blocked_main_record_has_zero_clicks_and_no_ocr_text(
    monkeypatch, tmp_path: Path
) -> None:
    """门禁拦截路径：clicks=0、login_mode 非空；记录不得含 OCR 原文。"""
    import engine.game_login as game_login
    import engine.task.runner as runner_mod
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return True

        def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:  # type: ignore[override]
            return True

    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(sys, "argv", ["runner.py", "main"])
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    assert runner_mod.main() == 3
    active = tmp_path / "logs" / "runs" / "active.json"
    run_id = json.loads(active.read_text(encoding="utf-8"))["id"]
    rec = json.loads((tmp_path / "logs" / "runs" / (run_id + ".json")).read_text("utf-8"))
    assert rec["clicks"] == 0
    assert rec["login_mode"] == "auto"
    assert rec["tasks"][0]["reason"] == "mfa_blocked_game_login"
    blob = json.dumps(rec, ensure_ascii=False)
    assert SENTINEL not in blob
    assert game_login.SECURITY_WORDS  # 固定词表仍在，不输出原文
