"""0.1.20 账号/profile 与游戏登录授权持久化单测（不启动浏览器）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path


def _load_panel(tmp_path: Path, monkeypatch) -> object:
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("NARUTO_PROFILE_DIR", raising=False)
    spec = importlib.util.spec_from_file_location(
        "panel_account_auth_020",
        str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py"),
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_active_profile_default_and_env_override(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    assert panel.active_start_profile_dir() == tmp_path / "private" / "profiles" / "s2-webpc-6"
    target = tmp_path / "custom-profile"
    monkeypatch.setenv("NARUTO_PROFILE_DIR", str(target))
    assert panel.active_start_profile_dir() == target


def test_account_clear_removes_actual_profile_not_legacy_dir(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    profile = panel.active_start_profile_dir()
    profile.mkdir(parents=True)
    (profile / "Cookies").write_text("session", encoding="utf-8")
    legacy = panel.BROWSER
    legacy.mkdir(parents=True)
    (legacy / "legacy-marker").write_text("keep", encoding="utf-8")
    monkeypatch.setattr(panel, "stop_task", lambda: (False, "mock"))

    ok, error = panel.account_clear()

    assert ok is True and error is None
    assert profile.is_dir() and not (profile / "Cookies").exists()
    assert profile.stat().st_mode & 0o777 == 0o700
    assert (legacy / "legacy-marker").exists(), "不得只清旧 DATA/browser 而漏掉实际 profile"


def test_account_relogin_backs_up_actual_profile_and_starts_login_task(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    profile = panel.active_start_profile_dir()
    profile.mkdir(parents=True)
    (profile / "Cookies").write_text("session", encoding="utf-8")
    started = []
    monkeypatch.setattr(panel, "installed", lambda: True)
    monkeypatch.setattr(panel, "stop_task", lambda: (False, "mock"))
    monkeypatch.setattr(panel, "start_task", lambda task: started.append(task) or (True, None))

    ok, error = panel.account_relogin()

    assert ok is True and error is None
    assert started == ["login"]
    assert profile.is_dir() and not (profile / "Cookies").exists()
    backups = list(tmp_path.glob("profile.bak.*"))
    assert len(backups) == 1 and (backups[0] / "Cookies").exists()


def test_game_authorization_persist_revoke_and_platform_change(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    assert panel.game_login_can_click("android_qq") is False
    assert panel.authorize_game_click("android_qq", False)[0] is False
    assert panel.authorize_game_click("unknown", True)[0] is False

    assert panel.authorize_game_click("android_qq", True) == (True, None)
    path = tmp_path / "game_login_auth.json"
    assert path.is_file() and path.stat().st_mode & 0o777 == 0o600
    assert panel.game_login_can_click("android_qq") is True
    assert panel.game_login_can_click("ios_qq") is False

    assert panel.set_preferred_platform("ios_qq") == (True, None)
    assert panel.game_login_can_click("android_qq") is False
    assert panel.load_game_auth()["click_authorized"] is False
    assert panel.authorize_game_click("ios_qq", True) == (True, None)
    assert panel.game_login_can_click("ios_qq") is True
    assert panel.revoke_game_click() == (True, None)
    assert panel.game_login_can_click("ios_qq") is False
    data = panel.load_game_auth()
    assert data["preferred_platform"] == "ios_qq"
    assert data["authorized_platform"] is None


def test_account_state_exposes_double_layer_and_authorization(tmp_path: Path, monkeypatch) -> None:
    panel = _load_panel(tmp_path, monkeypatch)
    panel.authorize_game_click("android_qq", True)
    monkeypatch.setattr(panel, "task_snapshot", lambda: {"status": "finished", "task": "main"})
    monkeypatch.setattr(panel, "latest_run", lambda: {
        "id": "20261222-210000", "state": "blocked", "stage": "start_login",
        "substage": "qr_waiting", "tasks": [],
    })

    state = panel.account_state()

    assert state["mode"] == "single"
    assert state["start"]["status"] == "unknown"
    assert state["start"]["can_login"] is True
    assert state["game"]["last_platform"] == "android_qq"
    assert state["game"]["authorization"]["click_authorized"] is True
    assert state["game"]["authorization"]["authorized_platform"] == "android_qq"
    assert state["run"]["run_id"] == "20261222-210000"
    assert state["run"]["stage"] == "start_login"
