"""`_qr_clip_attempt` 行为等价守卫（PR-5-3 / 阶段 5）。

**为什么要有这个文件**：`_qr_clip_attempt` 有 **16 个 return + 1 个 break**，阶段 5 把它按出口
逐条拆成 5 个模块级段（`_qr_probe_frames` / `_qr_probe_element` / `_qr_clip_in_frames` /
`_qr_release_frames` / `_qr_confirm_clip`）。拆得对不对，靠「每个出口的 (state, clip, saw, login_block)
是不是跟拆之前一模一样」判 —— 这个文件把**24 个出口**固化成行为表金样（`tests/fixtures/qr_clip_behavior.json`）。

**判据**：同一组替身输入下，24 个案例的输出与金样**逐字段相同**（含 `login_block` 取值与
异常路径的 `raised` 类型）。用例是**纯离线**的（假 driver 按脚本名应答，不需要浏览器）。
**负控**：把任意一条出口的语义改掉（例如把 `qr_expired` 的 return 改成 `ambiguous`）→ 必红。

**与现有测试的关系**：`tests/test_qr_expired_028*.py` 只钉了几个点（qr_expired / 点一次刷新），
本文件补的是**全出口等价**——24 个分支的行为表，防止拆分时漏掉某个 return。
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "qr_clip_behavior.json"

FR = lambda h, x=0, y=0, w=400, hh=400: [h, x, y, w, hh]
RECT = [10, 20, 87, 87]


class _Driver:
    """最小 driver 替身：按探针脚本身份应答（不依赖 selenium / 浏览器）。"""

    def __init__(self, frames=(), element=None, clips=(), switch_exc=None):
        self.frames = list(frames)
        self.element = element
        self.clips = list(clips)
        self.switch_exc = switch_exc
        self.switch_to = self

    def frame(self, _h):
        return None

    def parent_frame(self):
        return None

    def default_content(self):
        if self.switch_exc:
            raise RuntimeError("switch boom")

    def execute_script(self, js, *args):
        from engine.start_cloud import StartCloudController as C

        if js == C.QR_FRAME_JS:
            return self.frames.pop(0) if self.frames else "pending"
        if js == C.QR_ELEMENT_JS:
            return self.element
        if js == C.QR_CLIP_JS:
            return self.clips.pop(0) if self.clips else "ambiguous"
        return None


def _ctl(driver, *, safe=(), security_only=False):
    from engine.start_cloud import StartCloudController as C

    ctl = C(data_dir=Path(tempfile.mkdtemp()), qr_file=Path(tempfile.mkdtemp()) / "q.png",
            log=lambda m: None, browser="/usr/bin/chromium")
    ctl.driver = driver
    safe_q = list(safe)
    ctl._safe_page = lambda failure, oauth=False: (safe_q.pop(0) if safe_q else True)
    ctl._remember_dialog_root = lambda frame: None
    return ctl


CASES = [
    ("frame_security", dict(frames=["security_check"]), {}),
    ("frame_pending_d0", dict(frames=["pending"]), {}),
    ("frame_pending_d1", dict(frames=[FR("outer"), "pending"], element=RECT, clips=[RECT]), {}),
    ("frame_ambiguous", dict(frames=["ambiguous"]), {}),
    ("frame_malformed", dict(frames=[[None, 0, 0, 1, 1]]), {}),
    ("frame_short", dict(frames=[["outer", 0, 0, 1]]), {}),
    ("frame_not_list", dict(frames=["weird"]), {}),
    ("frame_safe_fail", dict(frames=[FR("outer")]), dict(safe=[False])),
    ("element_security", dict(frames=[FR("outer")], element="security_check"), {}),
    ("element_expired", dict(frames=[FR("outer")], element="qr_expired"), {}),
    ("element_pending", dict(frames=[FR("outer")], element="pending"), {}),
    ("element_ambiguous", dict(frames=[FR("outer")], element="ambiguous"), {}),
    ("post_rect_safe_fail", dict(frames=[FR("outer")], element=RECT), dict(safe=[True, False])),
    ("security_only", dict(frames=[FR("outer")], element=RECT), dict(security_only=True)),
    ("rect_bad", dict(frames=[FR("outer")], element="not-a-rect"), {}),
    ("two_frames_offset_fail", dict(frames=[FR("outer", 0, 0, 400, 400), FR("inner", 0, 0, 20, 20)], element=RECT), {}),
    ("two_frames_hit_security",
     dict(frames=[FR("outer"), FR("inner", 50, 50, 300, 300)], element=RECT, clips=["security_check"]), {}),
    ("two_frames_hit_mismatch",
     dict(frames=[FR("outer"), FR("inner", 50, 50, 300, 300)], element=RECT, clips=[[1, 2, 3, 4]]), {}),
    ("clip_security", dict(frames=[FR("outer")], element=RECT, clips=["security_check"]), {}),
    ("clip_invalid", dict(frames=[FR("outer")], element=RECT, clips=[[1, 2, 3, 4]]), {}),
    ("clip_ok", dict(frames=[FR("outer")], element=RECT, clips=[RECT]), {}),
    ("switch_raises", dict(frames=[FR("outer")], switch_exc=True), {}),
    ("login_probe_fail", dict(frames=[FR("outer")], element=RECT, clips=[RECT]), dict(safe=[True, True, False])),
    ("no_frames", dict(frames=[]), {}),
]


def _run_all():
    rows = []
    for name, dkw, ckw in CASES:
        drv = _Driver(**dkw)
        ctl = _ctl(drv, **ckw)
        try:
            state, clip, saw = ctl._qr_clip_attempt(security_only=ckw.get("security_only", False))
            row = {"case": name, "state": state, "clip": clip, "saw": saw,
                   "block": getattr(ctl, "login_block", None)}
        except Exception as e:  # noqa: BLE001 - 记录异常类型即可
            row = {"case": name, "raised": type(e).__name__, "block": getattr(ctl, "login_block", None)}
        rows.append(row)
    return rows


def test_qr_clip_attempt_behavior_matches_golden() -> None:
    """24 个出口的行为表必须与金样逐字段相同（拆前后等价）。"""
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    got = _run_all()
    assert len(got) == len(want) == 24, (len(got), len(want))
    for g, w in zip(got, want):
        assert g == w, "出口 %s 行为变了：\n  got  %r\n  want %r" % (w["case"], g, w)


def test_golden_is_sensitive_to_exit_semantics(monkeypatch) -> None:
    """负控：改一条出口语义（qr_expired→ambiguous）→ 行为表必与金样不同（比较有牙齿）。"""
    from engine.start_auth import controller as ctrl_mod

    orig = ctrl_mod._qr_probe_element

    def mutated(ctl, probe, security_only):
        state, coords = orig(ctl, probe, security_only)
        return ("ambiguous", coords) if state == "qr_expired" else (state, coords)

    monkeypatch.setattr(ctrl_mod, "_qr_probe_element", mutated)
    got = _run_all()
    want = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert got != want, "改了出口语义，行为表却与金样一致（判据没有牙齿）"
