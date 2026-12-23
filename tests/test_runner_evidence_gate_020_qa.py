"""QA 离线负控：runner 的 game 分支证据门（不启动浏览器、不连真机、不点击）。

无论生产适配器是否已接入，没有合法 verified 证据时 runner 必须先
返回 blocked / game_login_evidence_unavailable 且 clicks=0。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from engine.game_login import EVIDENCE_VERSION, PLATFORMS
from engine.task import runner as runner_mod
from engine.task.flow import ROUND_BLOCKED

# runner 只在 game 分支拦截进流水线；给空 anchor 让后续流水线不会因缺锚点就提前返回，
# 从而真正跑到 game 分支的证据门。
EMPTY_ANCHORS = {"version": 1, "anchors": {}}


class _FakeExecutor:
    """假装 START 登录已过、进入游戏画面成功；不含任何点击能力。"""

    def __init__(self) -> None:
        self.enter_calls = 0
        self.login_checks = 0

    def ensure_start_login(self) -> bool:
        self.login_checks += 1
        return True

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:
        self.enter_calls += 1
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
        "main_screen": {"features": ["邮箱", "宝箱"]},
        "pixel_checks": {
            "0.1600,0.8600": {"rgb": [255, 255, 255]},
            "0.2000,0.6800": {"rgb": [1, 2, 3]},
            "0.1600,0.8400": {"rgb": [1, 2, 3]},
            "0.5000,0.5000": {"rgb": [1, 2, 3]},
        },
        "source": {
            "captured_at": "2026-12-23T00:00:00Z",
            "frame_sha256": "c" * 64,
            "frame_size": [1280, 577],
            "operator": "qa",
            "safety_confirmed": True,
        },
        "sha256": "c" * 64,
    }


def _run_game(tmp_path: Path, monkeypatch, *, authorized: bool = False,
              driver_none: bool = False) -> tuple[int, dict]:
    ex = _FakeExecutor()
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_EXECUTOR", raising=False)
    (tmp_path / "anchors.json").write_text(json.dumps(EMPTY_ANCHORS), encoding="utf-8")
    if authorized:
        (tmp_path / "game_login_auth.json").write_text(
            json.dumps({"preferred_platform": "android_qq", "click_authorized": True,
                        "authorized_platform": "android_qq"}),
            encoding="utf-8",
        )
    monkeypatch.setattr(runner_mod, "resolve_executor", lambda *a, **k: ex)
    if driver_none:
        # 生产适配器依赖缺失（CDP/OCR 不可用）：必须返回 driver_unavailable，不得盲点
        monkeypatch.setattr(runner_mod, "_build_game_login_driver", lambda ev: None)
    monkeypatch.setattr(
        runner_mod,
        "build_pipeline",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("证据不合法时不得进入任务流水线")),
    )
    monkeypatch.setattr(runner_mod.sys, "argv", ["runner.py", "game"])
    code = runner_mod.main()
    active = tmp_path / "logs" / "runs" / "active.json"
    run_id = json.loads(active.read_text(encoding="utf-8"))["id"]
    record = json.loads(
        (tmp_path / "logs" / "runs" / (run_id + ".json")).read_text(encoding="utf-8")
    )
    # 证据门必须给出 blocked + 固定 reason；若流水线先返回 failed 则此处直接判红
    assert record["round"] == ROUND_BLOCKED, (
        "证据不合法时必须 round=blocked，实际 round=%r tasks=%r"
        % (record.get("round"), record.get("tasks"))
    )
    return code, record


def test_missing_evidence_blocks_game_task_with_zero_clicks(
    tmp_path: Path, monkeypatch
) -> None:
    code, record = _run_game(tmp_path, monkeypatch)
    assert code == 3
    assert record["state"] == "blocked"
    assert record["clicks"] == 0
    task = record["tasks"][0]
    assert task["status"] == "blocked"
    assert task["reason"] == "game_login_evidence_unavailable"


@pytest.mark.parametrize("mutate,label", [
    (lambda e: e.update({"verified": "candidate"}), "verified_not_true"),
    (lambda e: e.update({"version": "v0"}), "version_mismatch"),
    (lambda e: e["platform_options"].pop("ios_qq"), "platform_missing"),
    (lambda e: e["agreement"].update({"checked_check": " "}), "agreement_check_missing"),
    (lambda e: e["main_screen"].update({"features": ["邮箱"]}), "main_features_insufficient"),
    (lambda e: e["platform_options"]["android_qq"].update({"click_rel": [1.4, 0.7]}), "rel_out_of_range"),
])
def test_invalid_evidence_still_blocks_with_zero_clicks(
    tmp_path: Path, monkeypatch, mutate, label: str
) -> None:
    evidence = _evidence()
    mutate(evidence)
    (tmp_path / "game_login_evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False), encoding="utf-8"
    )
    code, record = _run_game(tmp_path, monkeypatch)
    assert code == 3, label
    assert record["clicks"] == 0, label
    assert record["tasks"][0]["reason"] == "game_login_evidence_unavailable", label


def test_valid_evidence_without_authorization_is_not_authorized(
    tmp_path: Path, monkeypatch
) -> None:
    """第二级门：证据合法但无有效授权 → 固定 game_login_not_authorized 且零点击。"""
    (tmp_path / "game_login_evidence.json").write_text(
        json.dumps(_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    code, record = _run_game(tmp_path, monkeypatch)
    assert code == 3
    assert record["clicks"] == 0
    assert record["tasks"][0]["reason"] == "game_login_not_authorized"


def test_authorized_but_driver_missing_is_driver_unavailable(
    tmp_path: Path, monkeypatch
) -> None:
    """第三级门：已授权但生产适配器不可用 → 固定 game_login_driver_unavailable 且零点击。"""
    (tmp_path / "game_login_evidence.json").write_text(
        json.dumps(_evidence(), ensure_ascii=False), encoding="utf-8"
    )
    code, record = _run_game(tmp_path, monkeypatch, authorized=True, driver_none=True)
    assert code == 3
    assert record["clicks"] == 0
    assert record["tasks"][0]["reason"] == "game_login_driver_unavailable"
