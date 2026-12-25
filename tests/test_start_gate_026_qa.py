"""0.1.26 QA 负控：START 会话过期时登录入口识别 + 登录闸拦截路径的 login_mode。

真机 0.1.25 首跑暴露（runs/20261225-134654.json，blocked/pre_click/qr_probe_failed）：
- 会话过期时 START 详情页**没有 `#start-login-box`**，只有顶部 `div.login-btn`（文本「登录」）；
  旧 `entry()` 要求 `visible('#start-login-box').length===1` → 永远 null，登录闸死循环；
- 该轮用 `--manual-login` 发起，运行记录却写 `login_mode: "auto"`——登录闸拦截路径
  未按实际模式写。

本文件：① Chrome 离线 DOM 夹具（无 #start-login-box，仅 header .login-btn）下
LOGIN_BUTTON_JS 必须返回按钮矩形、LOGIN_CLICK_JS 必须点击成功；② 登录闸未放行时
runner 必须按 `--manual-login` / `--probe-game-login` / 无标志 写 manual/probe/auto。
旧实现（0.1.25）上这两条必红。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController as Controller


def _dom_result(tmp_path: Path) -> dict:
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("需要 Chrome 才能跑离线 DOM 夹具")
    scripts = {"button": Controller.LOGIN_BUTTON_JS, "click": Controller.LOGIN_CLICK_JS}
    page = tmp_path / "dom.html"
    page.write_text(
        """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'">
<div id="root"></div><script>
const scripts = """
        + json.dumps(scripts)
        + r""";
const loc = new URL('https://start.qq.com/webgame/gamedetail/700724');
window.addEventListener('load', () => {
  const fn = (name) => new Function('location', 'return function(){' + scripts[name] + '}')(loc);
  const root = document.getElementById('root');
  let clicks = 0;
  // 真机实测的未登录页：无 #start-login-box，只有 header 里 div.login-btn（文本「登录」）
  root.innerHTML = '<header class="t-header-main"><div class="right"><div class="user-info">' +
    '<div class="login-btn" style="position:absolute;left:0;top:0;width:72px;height:36px">登录</div>' +
    '</div></div></header>';
  const btn = root.querySelector('.login-btn');
  btn.addEventListener('click', () => { clicks++; });
  const rect = fn('button')();
  let clicked = null;
  if (Array.isArray(rect)) clicked = fn('click')(rect[0] + 36, rect[1] + 18);
  document.body.textContent = JSON.stringify({rect, clicked, clicks});
});
</script>""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [chrome, "--headless", "--disable-background-networking", "--disable-sync",
         "--no-first-run", "--host-resolver-rules=MAP * ~NOTFOUND",
         f"--user-data-dir={tmp_path / 'profile'}", "--dump-dom", page.as_uri()],
        check=True, capture_output=True, text=True, timeout=30,
    )
    return json.loads(proc.stdout.split("<body>", 1)[1].split("</body>", 1)[0])


def test_header_login_btn_without_start_login_box_is_recognized(tmp_path: Path) -> None:
    """无 #start-login-box、仅 header .login-btn 的登录页：入口矩形 + 点击都必须成立。"""
    data = _dom_result(tmp_path)
    rect = data["rect"]
    assert isinstance(rect, list) and len(rect) == 4, f"入口未识别: {data}"
    assert rect[2] > 0 and rect[3] > 0, rect
    assert data["clicked"] is True, data
    assert data["clicks"] == 1, data


# ------------------------------------------------ login_mode 按实际模式记录


def _drive_gate_block(monkeypatch, tmp_path: Path, argv: list[str]) -> int:
    import engine.task.runner as runner_mod
    from engine.task.executor import NoopExecutor

    class StubExecutor(NoopExecutor):
        login_failure = "qr_probe_failed"

        def ensure_start_login(self, *, scan_timeout: int = 300) -> bool:  # type: ignore[override]
            return False  # 模拟 START 会话过期 / 登录闸未放行

        def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:  # type: ignore[override]
            return True

    monkeypatch.setattr(runner_mod, "resolve_executor", lambda **kw: StubExecutor())
    monkeypatch.setattr(sys, "argv", argv)
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_EXECUTOR", "1")
    return runner_mod.main()


def _record(data_dir: Path) -> dict:
    active = data_dir / "logs" / "runs" / "active.json"
    run_id = json.loads(active.read_text(encoding="utf-8"))["id"]
    return json.loads(
        (data_dir / "logs" / "runs" / (run_id + ".json")).read_text(encoding="utf-8")
    )


def test_manual_login_gate_block_records_login_mode_manual(monkeypatch, tmp_path: Path) -> None:
    rc = _drive_gate_block(monkeypatch, tmp_path,
                          ["runner.py", "game", "--manual-login"])
    assert rc == 3
    rec = _record(tmp_path)
    assert rec["round"] == "blocked"
    assert rec["tasks"][0]["phase"] == "pre_click"
    assert rec["tasks"][0]["reason"] == "qr_probe_failed"
    assert rec["login_mode"] == "manual", f"manual 模式被记成 {rec.get('login_mode')!r}"


def test_probe_gate_block_records_login_mode_probe(monkeypatch, tmp_path: Path) -> None:
    rc = _drive_gate_block(monkeypatch, tmp_path,
                          ["runner.py", "game", "--probe-game-login"])
    assert rc == 3
    rec = _record(tmp_path)
    assert rec["login_mode"] == "probe", f"probe 模式被记成 {rec.get('login_mode')!r}"


def test_plain_run_gate_block_records_login_mode_auto(monkeypatch, tmp_path: Path) -> None:
    rc = _drive_gate_block(monkeypatch, tmp_path, ["runner.py", "game"])
    assert rc == 3
    rec = _record(tmp_path)
    assert rec["login_mode"] == "auto"


# ------------------------------------------------ ② OAuth iframe 刚出现：有界等待


def _qr_race_controller(tmp_path: Path, sequence: list):
    """返回 (controller, clock)：QR_ELEMENT_JS 依次返回 sequence，用完后停在最后一项。"""
    from engine.start_cloud import StartCloudController

    clock = [0.0]
    state = {"i": 0, "depth": 0}

    class Driver:
        @property
        def switch_to(self):
            return self

        def frame(self, f):
            state["depth"] += 1

        def parent_frame(self):
            state["depth"] -= 1

        def default_content(self):
            state["depth"] = 0

        def execute_script(self, js, *args):
            if js == ctl.QR_FRAME_JS:
                if state["depth"] == 0:
                    return ["outer", 285, 142, 715, 400]
                return "pending"
            if js == ctl.QR_ELEMENT_JS:
                i = min(state["i"], len(sequence) - 1)
                state["i"] += 1
                return sequence[i]
            if js == ctl.QR_CLIP_JS:
                return list(args[1:5])
            if js in (ctl.SECURITY_JS, ctl.OAUTH_SECURITY_JS, ctl.OAUTH_SECURITY_JS):
                return "clear"
            if js == ctl.DIALOG_ROOT_JS:
                return None
            return None

    ctl = StartCloudController(
        data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png",
        log=lambda m: None, browser="/usr/bin/chromium",
    )
    ctl.driver = Driver()
    return ctl, clock


def test_oauth_iframe_just_appeared_waits_then_succeeds(monkeypatch, tmp_path: Path) -> None:
    """iframe 刚出现时 QR 元素先 pending/ambiguous，等到码图就绪必须出码且不 block。"""
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    ctl, _ = _qr_race_controller(tmp_path, ["pending", "ambiguous", [84, 98, 87, 87]])
    clip = ctl._qr_clip()
    assert clip == [369, 240, 87, 87], clip
    assert ctl.login_block is None, f"竞态窗口内不得硬 block: {ctl.login_block!r}"
    assert clock[0] >= 2 * ctl.QR_READY_POLL, f"必须发生有界等待: clock={clock[0]}"


def test_oauth_qr_element_pending_forever_is_not_hard_block(monkeypatch, tmp_path: Path) -> None:
    """一直 pending：有界等待后返回 None 交外层继续等，不得写 qr_probe_failed。"""
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    ctl, _ = _qr_race_controller(tmp_path, ["pending"])
    assert ctl._qr_clip() is None
    assert ctl.login_block is None, f"pending 不是阻断: {ctl.login_block!r}"
    assert clock[0] >= ctl.QR_READY_TIMEOUT - 1e-6


def test_oauth_qr_element_ambiguous_forever_blocks_after_bounded_wait(
    monkeypatch, tmp_path: Path
) -> None:
    """一直 ambiguous：有界等待到超时后才允许 qr_probe_failed（不得 0 秒就 block）。"""
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    ctl, _ = _qr_race_controller(tmp_path, ["ambiguous"])
    assert ctl._qr_clip() is None
    assert ctl.login_block == "qr_probe_failed", ctl.login_block
    assert clock[0] >= ctl.QR_READY_TIMEOUT - 1e-6, f"未等待就阻断: clock={clock[0]}"


def test_oauth_security_check_blocks_immediately(monkeypatch, tmp_path: Path) -> None:
    """安全验证仍优先：立刻 security_check，不进入有界等待。"""
    clock = [0.0]
    monkeypatch.setattr("time.monotonic", lambda: clock[0])
    monkeypatch.setattr("time.sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    ctl, _ = _qr_race_controller(tmp_path, ["security_check"])
    assert ctl._qr_clip() is None
    assert ctl.login_block == "security_check", ctl.login_block
    assert clock[0] == 0.0, f"安全验证不得等待: clock={clock[0]}"
