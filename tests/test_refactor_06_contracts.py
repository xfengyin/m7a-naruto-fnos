"""阶段 0 · 切片 0.6 面板特征：C32 运行记录写入契约、C33 驱动构造与 mfa 原因枚举、C34 证据校验出口。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

import fake_clock
import freeze_kit as fk
from engine import game_login
from engine.mfa_gate import can_start_mfa
from engine.task import runner as runner_mod
from app.panel import panel as panel_mod

RUN_ID = "20261228-090000"


def test_c32_surface_run_write_order_keys_and_time_formats(tmp_path: Path,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """C32：先写 active.json 再写 <run_id>.json；键名、id/时间格式、中间态 queue_* 字段。"""
    clock = fake_clock.install(monkeypatch)
    events: list[tuple[str, str]] = []
    real_write = (Path.write_text)

    def spy_write(self: Path, data: str, *args: Any, **kwargs: Any) -> int:
        if self.parent.name == "runs":
            events.append((self.name, data))
        return real_write(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", spy_write)
    runner_mod.surface_run(tmp_path, {
        "date": clock.strftime("%Y-%m-%d"),
        "round": "running",
        "clicks": 0,
        "login_mode": "auto",
        "phase": "queue",
        "stage": "game_window",
        "substage": "queue_waiting",
        "queue_position": 17,
        "queue_waited_s": 300,
        "queue_requeues": 0,
        "queue_stalled": True,
        "queue_requeue_failures": 0,
        "queue_session_expired": False,
    }, run_id=RUN_ID)
    assert [name for name, _ in events] == ["active.json", f"{RUN_ID}.json"]
    assert json.loads(events[0][1]) == {"id": RUN_ID, "state": "running"}
    record = json.loads(events[1][1])
    for key in ("id", "date", "state", "round", "clicks", "login_mode", "phase", "stage",
                "substage", "queue_position", "queue_waited_s", "queue_requeues", "queue_stalled",
                "queue_requeue_failures", "queue_session_expired", "started_at", "finished_at"):
        assert key in record, f"运行记录缺少键 {key}"
    assert record["id"] == RUN_ID
    assert datetime.strptime(RUN_ID, "%Y%m%d-%H%M%S")
    assert record["date"] == clock.strftime("%Y-%m-%d")
    assert (record["queue_position"], record["queue_waited_s"], record["queue_stalled"]) == (17, 300, True)
    # 同一 run_id 就地更新，文件数不增
    runner_mod.surface_run(tmp_path, {"round": "blocked", "tasks": [{"status": "blocked"}]}, run_id=RUN_ID)
    assert len(list((tmp_path / "logs" / "runs").glob("*.json"))) == 2  # active + <id>
    updated = json.loads((tmp_path / "logs" / "runs" / f"{RUN_ID}.json").read_text(encoding="utf-8"))
    assert updated["round"] == "blocked" and updated["state"] == "blocked"


def test_c33_mfa_reason_enum_and_next_action_mapping() -> None:
    """C33：mfa_* 原因枚举与 NEXT_ACTION 对应，安全优先、零点击、不放宽。"""
    cases = [
        ({"security": True, "screen": "main_screen"}, "mfa_blocked_security_check"),
        ({"screen": "unknown"}, "mfa_blocked_screen_unknown"),
        ({"start_login_ok": False}, "mfa_blocked_start_login"),
        ({"game_login_ok": False}, "mfa_blocked_game_login"),
        ({"main_screen_stable": False}, "mfa_blocked_main_screen_unstable"),
    ]
    for override, expected in cases:
        kwargs: dict[str, Any] = dict(start_login_ok=True, game_login_ok=True,
                                      main_screen_stable=True, security=False,
                                      screen="main_screen", task="main")
        kwargs.update(override)
        assert can_start_mfa(**kwargs) == (False, expected)
        assert expected in panel_mod.NEXT_ACTION
    assert can_start_mfa(start_login_ok=True, game_login_ok=True, main_screen_stable=True,
                         security=False, screen="main_screen", task="mail")[0] is True


def _valid_evidence() -> dict[str, Any]:
    return {
        "verified": True, "version": game_login.EVIDENCE_VERSION,
        "source": "qa", "sha256": "0" * 64,
        "platform_options": {
            name: {"click_rel": [0.2, 0.7], "selected_check": "selected-" + name,
                   "selected_check_rel": [0.2, 0.6]}
            for name in game_login.PLATFORMS
        },
        "agreement": {"click_rel": [0.16, 0.86], "checked_check": "agreement-checked",
                      "checked_check_rel": [0.18, 0.84]},
        "qr": {"visible_check": "qr-visible", "visible_check_rel": [0.5, 0.4]},
        "main_screen": {"features": ["邮箱", "宝箱", "签到"]},
        "pixel_checks": {
            "0.2000,0.6000": {"rgb": [255, 255, 255], "tolerance": 10},
            "0.1800,0.8400": {"rgb": [0, 0, 0], "tolerance": 10},
            "0.5000,0.4000": {"rgb": [255, 255, 255], "tolerance": 10},
        },
    }


def test_c34_validate_evidence_rejects_every_required_field() -> None:
    """C34：_validate_evidence 每个必需字段/出口均返回 None，合法证据原样返回。"""
    base = _valid_evidence()
    assert game_login._validate_evidence(base) == base
    assert game_login._validate_evidence(None) is None
    assert game_login._validate_evidence([]) is None
    mutations = [
        ("verified", lambda d: d.update(verified=False)),
        ("version", lambda d: d.update(version="wrong")),
        ("platform_options", lambda d: d.update(platform_options=[])),
        ("agreement", lambda d: d.update(agreement=[])),
        ("missing_platform", lambda d: d["platform_options"].pop(game_login.PLATFORMS[0])),
        ("bad_click_rel", lambda d: d["platform_options"][game_login.PLATFORMS[0]].update(click_rel=[-1, 2])),
        ("empty_selected_check", lambda d: d["platform_options"][game_login.PLATFORMS[0]].update(selected_check="")),
        ("bad_selected_check_rel", lambda d: d["platform_options"][game_login.PLATFORMS[0]].update(selected_check_rel=[1.5, 0.5])),
        ("bad_agreement_click_rel", lambda d: d["agreement"].update(click_rel="bad")),
        ("empty_checked_check", lambda d: d["agreement"].update(checked_check="  ")),
        ("bad_checked_check_rel", lambda d: d["agreement"].update(checked_check_rel=[0.2, 0.2, 0.2])),
        ("missing_qr", lambda d: d.pop("qr")),
        ("empty_visible_check", lambda d: d["qr"].update(visible_check="")),
        ("bad_visible_check_rel", lambda d: d["qr"].update(visible_check_rel=[0.5, 1.2])),
        ("missing_main_screen", lambda d: d.pop("main_screen")),
        ("few_features", lambda d: d["main_screen"].update(features=["邮箱"])),
        ("empty_pixel_checks", lambda d: d.update(pixel_checks={})),
        ("missing_pixel_key", lambda d: d["pixel_checks"].pop("0.2000,0.6000")),
        ("empty_source", lambda d: d.update(source="")),
        ("empty_sha256", lambda d: d.update(sha256="")),
    ]
    for label, mutate in mutations:
        data = json.loads(json.dumps(base))
        mutate(data)
        assert game_login._validate_evidence(data) is None, f"拒绝出口未生效：{label}"
