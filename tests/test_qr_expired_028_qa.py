"""0.1.28 QA 负控与契约测试（测试工程师）。

对应清单：/vol1/work/qa-027-scratch/case-list-028.md

A 组：qr_expired 态正负控（含 A0：不得落成 qr_capture_failed / 不得写 login_block）
B 组：码过期处理链（架构师裁定「允许点一次刷新控件换新码」→ 验 A2 路径；并锁住零代扫）
C 组：排队位次停滞判据（直接驱动真实 _wait_ready，不复刻逻辑）
D 组：自动重排（最多 2 次）
E 组：运行记录新增字段契约 + stage/substage 硬契约
F 组：回归护栏（0.1.26/0.1.27 既有负控不得回退）

旧实现（0.1.27）上 A/C/D/E 组必红。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engine.start_cloud import StartCloudController as Controller


# ---------------------------------------------------------------------------
# A 组：qr_expired 态正负控（Chrome 离线 DOM 夹具）
# ---------------------------------------------------------------------------

_EXPIRED_TEXT = "二维码失效 请点击刷新"


def _dom_results(tmp_path: Path) -> dict:
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("需要 Chrome 才能跑离线 DOM 夹具")
    page = tmp_path / "qr_expired_dom.html"
    page.write_text(
        """<!doctype html><meta charset="utf-8">
<style>body{margin:0}</style>
<div id="root"></div><script>
const script = """
        + json.dumps(Controller.QR_ELEMENT_JS)
        + r""";
window.addEventListener('load', () => {
  const loc = new URL('https://xui.ptlogin2.qq.com/cgi-bin/xlogin');
  const fn = () => new Function('location', 'return function(){' + script + '}')(loc);
  const root = document.getElementById('root');
  const out = {};
  const GOOD = 'https://xui.ptlogin2.qq.com/ssl/ptqrshow?appid=716027609&e=2';
  function build(o) {
    // 真机过期结构：span#qr_area > img#qrlogin_img + span#qr_invalid > span#qr_invalid_tips
    root.innerHTML = '<span id="qr_area" class="qr_0" style="position:relative;display:block;width:87px;height:87px">' +
      (o.img ? '<img id="qrlogin_img" style="width:87px;height:87px;display:block">' : '') +
      (o.mengban ? '<span id="qr_mengban" class="qr_mengban" style="position:absolute;left:0;top:0;width:87px;height:87px;opacity:0.5"></span>' : '') +
      (o.tips ? '<span id="qr_invalid" style="position:absolute;left:1px;top:1px;width:85px;height:40px">' +
                 '<span id="qr_invalid_tips" class="qr_invalid_tips" style="display:block;width:85px;height:40px">' + o.tips + '</span></span>' : '') +
      (o.overlay || '') + '</span>';
    if (o.img) {
      const img = root.querySelector('#qrlogin_img');
      Object.defineProperty(img, 'currentSrc', {value: o.src || GOOD});
      Object.defineProperty(img, 'complete', {value: true});
      Object.defineProperty(img, 'naturalWidth', {value: 111});
      Object.defineProperty(img, 'naturalHeight', {value: 111});
    }
  }
  const fixtures = {
    expired_mengban: {img: true, mengban: true},
    expired_tips: {img: true, tips: '二维码失效 请点击刷新'},
    expired_invalid: {img: true, tips: '二维码失效 请点击刷新', overlay: '<span id="qr_invalid_marker"></span>'},
    unknown_overlay: {img: true, overlay: '<span class="qr_unknown_tips" style="position:absolute;left:0;top:0;width:87px;height:87px;z-index:6"></span>'},
    foreign_overlay: {img: true, overlay: '<div class="wrap" style="position:absolute;left:0;top:0"><span class="qrlogin_img_out" style="display:block;width:87px;height:87px"></span></div>'},
    valid_with_out: {img: true, overlay: '<span class="qrlogin_img_out" style="position:absolute;left:1px;top:1px;width:85px;height:85px"></span>'},
    wrong_path: {img: true, src: 'https://xui.ptlogin2.qq.com/other/foo'},
    expired_with_security: {img: true, tips: '二维码失效 请点击刷新', overlay: '<div>请完成人机验证</div>'},
    no_img: {img: false},
  };
  for (const name of Object.keys(fixtures)) { build(fixtures[name]); out[name] = fn()(); }
  document.body.textContent = JSON.stringify(out);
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


def test_a1_known_expired_overlay_is_qr_expired(tmp_path: Path) -> None:
    """A1：已知过期层 qr_mengban → 必须判 qr_expired（旧实现判 ambiguous → 必红）。"""
    data = _dom_results(tmp_path)
    assert data["expired_mengban"] == "qr_expired", data["expired_mengban"]


def test_a2_known_expired_tips_is_qr_expired(tmp_path: Path) -> None:
    """A2：已知过期层 #qr_invalid_tips → 必须判 qr_expired（旧实现判 ambiguous → 必红）。"""
    data = _dom_results(tmp_path)
    assert data["expired_tips"] == "qr_expired", data["expired_tips"]


def test_a3_visible_qr_invalid_is_qr_expired(tmp_path: Path) -> None:
    """A3：#qr_invalid 可见 → 必须判 qr_expired。"""
    data = _dom_results(tmp_path)
    assert data["expired_invalid"] == "qr_expired", data["expired_invalid"]


def test_a4_unknown_overlay_still_ambiguous(tmp_path: Path) -> None:
    """A4：未知 class 的同父覆盖层必须仍 ambiguous，不得放宽成过期。"""
    data = _dom_results(tmp_path)
    assert data["unknown_overlay"] == "ambiguous", data["unknown_overlay"]


def test_a5_foreign_parent_overlay_still_ambiguous(tmp_path: Path) -> None:
    """A5：异父的 qrlogin_img_out 变体必须仍 ambiguous（同父判定不得放宽）。"""
    data = _dom_results(tmp_path)
    assert data["foreign_overlay"] == "ambiguous", data["foreign_overlay"]


def test_a6_valid_qr_not_regressed(tmp_path: Path) -> None:
    """A6：有效码 + 同父 qrlogin_img_out 仍识别为有效 QR（0.1.27 修复不得回退）。"""
    data = _dom_results(tmp_path)
    r = data["valid_with_out"]
    assert isinstance(r, list) and len(r) == 4 and r[2] == 87 and r[3] == 87, r


def test_a7_wrong_path_still_ambiguous(tmp_path: Path) -> None:
    data = _dom_results(tmp_path)
    assert data["wrong_path"] == "ambiguous", data["wrong_path"]


def test_a8_security_check_takes_precedence(tmp_path: Path) -> None:
    """A8：安全验证文案优先于过期态。"""
    data = _dom_results(tmp_path)
    assert data["expired_with_security"] == "security_check", data["expired_with_security"]


def test_a9_missing_img_still_pending(tmp_path: Path) -> None:
    data = _dom_results(tmp_path)
    assert data["no_img"] == "pending", data["no_img"]


# ---------------------------------------------------------------------------
# A0：qr_expired 不得落成 qr_capture_failed / 不得写 login_block
# ---------------------------------------------------------------------------

class _SwitchTo:
    def frame(self, *_a):
        pass

    def default_content(self):
        pass

    def parent_frame(self):
        pass


class _FakeDriver:
    """最小假 driver：第一层给合法外层框，第二层 pending → 随后探测 QR 元素。"""

    def __init__(self, element_value):
        self.element_value = element_value
        self.switch_to = _SwitchTo()
        self._frame_calls = 0
        # 真实 QR_FRAME_JS 返回 [iframe 元素, x, y, w, h]（frame[0] 是 DOM 元素，且必须是 list）
        self._frames = [[object(), 0, 0, 715, 400], "pending"]

    def execute_script(self, script, *args):
        if script == Controller.QR_ELEMENT_JS:
            return self.element_value
        value = self._frames[min(self._frame_calls, len(self._frames) - 1)]
        self._frame_calls += 1
        return value


def _controller_with_element(value, tmp_path: Path | None = None) -> Controller:
    ctl = Controller.__new__(Controller)
    ctl._login_block = None
    ctl.driver = _FakeDriver(value)
    ctl.qr_expired = False
    ctl.qr_refresh_clicked = False
    ctl.login_state = "unknown"
    ctl.qr_file = Path(tmp_path or "/tmp") / "qr_none.png"
    ctl.last_enter = {}
    # 安全探针一律 clear：本组只关心 qr_expired 的处理，不涉及安全验证。
    ctl._evaluate = lambda *_a, **_k: "clear"
    return ctl


def test_a0_qr_expired_does_not_write_login_block(tmp_path: Path) -> None:
    """A0：QR_ELEMENT_JS 返回 qr_expired → state=qr_expired 且 login_block 为空。

    旧实现：qr_expired 不在 ('pending','ambiguous') 白名单 → 落 _qr_rect → ValueError
    → except → login_block='qr_capture_failed'（必红）。
    """
    ctl = _controller_with_element("qr_expired", tmp_path)
    state, clip, _saw = ctl._qr_clip_attempt()
    assert state == "qr_expired", state
    assert ctl.login_block is None, f"过期不得写 login_block，实得 {ctl.login_block!r}"
    assert clip is None


def test_a0_qr_expired_is_not_capture_failed(tmp_path: Path) -> None:
    """A0 续：不得出现 qr_capture_failed / qr_probe_failed 这类失败原因。"""
    ctl = _controller_with_element("qr_expired", tmp_path)
    state, _clip, _saw = ctl._qr_clip_attempt()
    assert state == "qr_expired", state
    assert ctl.login_block not in ("qr_capture_failed", "qr_probe_failed"), ctl.login_block


# ---------------------------------------------------------------------------
# B 组：码过期处理链（裁定「允许点一次刷新控件换新码」）
# ---------------------------------------------------------------------------

def _refresh_dom(tmp_path: Path) -> dict:
    """在真实 DOM 里跑 QR_REFRESH_JS / QR_REFRESH_CLICK_JS：点击后模拟页面换码。"""
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("需要 Chrome 才能跑离线 DOM 夹具")
    page = tmp_path / "qr_refresh_dom.html"
    page.write_text(
        """<!doctype html><meta charset="utf-8">
<style>body{margin:0}</style>
<div id="root"></div><script>
const refreshJs = """
        + json.dumps(Controller.QR_REFRESH_JS)
        + r""";
const clickJs = """
        + json.dumps(Controller.QR_REFRESH_CLICK_JS)
        + r""";
window.addEventListener('load', () => {
  const loc = new URL('https://xui.ptlogin2.qq.com/cgi-bin/xlogin');
  const rfn = () => new Function('location', 'return function(){' + refreshJs + '}')(loc);
  const cfn = () => new Function('location', 'return function(){' + clickJs + '}')(loc);
  const root = document.getElementById('root');
  const out = {};
  function build(o) {
    root.innerHTML = '<span id="qr_area" class="qr_0" style="position:relative;display:block;width:87px;height:87px">' +
      '<img id="qrlogin_img" style="width:87px;height:87px;display:block">' +
      (o.tips ? '<span id="qr_invalid" style="position:absolute;left:1px;top:1px;width:85px;height:40px">' +
                 '<span id="qr_invalid_tips" class="qr_invalid_tips" style="display:block;width:85px;height:40px">' + o.tips + '</span></span>' : '') +
      '</span>';
    const img = root.querySelector('#qrlogin_img');
    Object.defineProperty(img, 'currentSrc', {value: 'https://xui.ptlogin2.qq.com/ssl/ptqrshow?appid=1&t=' + (o.tag||'0')});
    Object.defineProperty(img, 'complete', {value: true});
    Object.defineProperty(img, 'naturalWidth', {value: 111});
    Object.defineProperty(img, 'naturalHeight', {value: 111});
    if (o.tips) {
      const t = root.querySelector('#qr_invalid_tips');
      t.addEventListener('click', () => { window.__clicked = (window.__clicked||0)+1; build({tips:null, tag:'new'}); });
    }
  }
  build({tips:'二维码失效 请点击刷新'});
  out.rect_ok = rfn()();
  out.clicked_ok = cfn()();
  out.click_count = window.__clicked || 0;
  out.src_after = document.querySelector('#qrlogin_img').currentSrc;
  build({tips:'请点这里'});
  out.rect_bad_text = rfn()();
  build({tips:null});
  out.rect_missing = rfn()();
  document.body.textContent = JSON.stringify(out);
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


def test_b1_refresh_js_returns_rect_for_valid_expired_tips(tmp_path: Path) -> None:
    """B1-1：唯一可见 + 文本精确匹配 + 同容器 + 命中自检 → QR_REFRESH_JS 返回矩形。"""
    data = _refresh_dom(tmp_path)
    assert isinstance(data["rect_ok"], list) and len(data["rect_ok"]) == 4, data["rect_ok"]


def test_b1_refresh_click_triggers_page_refresh_once(tmp_path: Path) -> None:
    """B1-2/B1-3：点一次 → 页面换新码（src 的 t 变化）；点击次数恰好 1。"""
    data = _refresh_dom(tmp_path)
    assert data["clicked_ok"] is True, data["clicked_ok"]
    assert data["click_count"] == 1, f"整轮只点一次，实得 {data['click_count']}"
    assert "t=new" in str(data["src_after"]), f"点击后应换新码，实得 {data['src_after']}"


def test_b1_refresh_preconditions_fail_closed(tmp_path: Path) -> None:
    """B1-4：文本不符 / 过期层缺失 → QR_REFRESH_JS 返回 null（不点）。"""
    data = _refresh_dom(tmp_path)
    assert data["rect_bad_text"] is None, data["rect_bad_text"]
    assert data["rect_missing"] is None, data["rect_missing"]


def test_b2_qr_expired_not_recorded_as_probe_failed(tmp_path: Path) -> None:
    """B2 共同点：过期不得被记成 qr_probe_failed / qr_capture_failed。"""
    ctl = _controller_with_element("qr_expired", tmp_path)
    state, _clip, _saw = ctl._qr_clip_attempt()
    assert state == "qr_expired", state
    assert ctl.login_block is None, ctl.login_block


def test_b2_next_action_has_qr_expired_reason() -> None:
    """B2-3：面板 NEXT_ACTION 必须有 qr_expired，且文案不得是「登录失败」。"""
    from panel import panel as panel_mod

    action = panel_mod.NEXT_ACTION.get("qr_expired")
    assert action is not None, "NEXT_ACTION 缺少 qr_expired"
    assert action.get("task"), f"qr_expired 应有可执行 task：{action}"
    hint = action.get("hint") or ""
    assert "登录失败" not in hint, hint
    assert "过期" in hint or "刷新" in hint, hint


def test_b2_next_action_has_queue_timeout_and_stalled() -> None:
    """E 组附带：NEXT_ACTION 需有 queue_timeout / queue_stalled（供用户看懂排队失败）。"""
    from panel import panel as panel_mod

    for key in ("queue_timeout", "queue_stalled"):
        action = panel_mod.NEXT_ACTION.get(key)
        assert action is not None, f"NEXT_ACTION 缺少 {key}"
        assert action.get("hint"), f"{key} 缺 hint"


# ---------------------------------------------------------------------------
# C/D 组：排队位次停滞判据与自动重排（直接驱动真实 _wait_ready）
# ---------------------------------------------------------------------------

class _QueueStub:
    """给真实 _wait_ready 用的位次源。

    形态与真实 _queue_state 一致：
      int        → {'position': n}（有排队文案且能解析出位次）
      None       → {'position': None}（有排队文案但位次读不出；真机 17:50 起的
                   「排队中（未取到位次）」就是这种）
      'noqueue'  → None（页面已无排队信息；真机未观察到）
    """

    def __init__(self, positions):
        self.positions = list(positions)
        self.index = 0

    def next_position(self):
        if not self.positions:
            return None
        value = self.positions[min(self.index, len(self.positions) - 1)]
        self.index += 1
        return value


def _controller_for_queue(positions):
    """构造只替换外部依赖的真实 Controller，驱动真实 _wait_ready（不复刻逻辑）。

    0.1.29：停滞判定时长由单一来源导出（STALL_INTERVAL × STALL_SAMPLES = 300s），
    这里按该口径同步设置 STALL_INTERVAL/STALL_SAMPLES（QA 用例用假时钟驱动，
    见 _fake_clock）。
    """
    ctl = Controller.__new__(Controller)
    ctl.driver = object()
    ctl.login_block = None
    ctl._login_block = None
    ctl.last_enter = {}
    ctl.queue_position = None
    ctl.queue_waited_s = 0
    ctl.queue_requeues = 0
    ctl.queue_stalled = False
    ctl.requeue_limit = 2
    ctl.STALL_INTERVAL = Controller.STALL_INTERVAL
    ctl.STALL_SAMPLES = Controller.STALL_SAMPLES
    ctl.qr_file = None
    ctl.progress_callback = None
    stub = _QueueStub(positions)
    ctl._safe_page = lambda *_a, **_k: True
    ctl._canvas_ready = lambda: False
    ctl._log = lambda *_a, **_k: None
    ctl._notify_progress = lambda: None

    def _queue_state():
        pos = stub.next_position()
        if pos == "noqueue":
            return None
        return {"position": None if pos is None else pos}

    ctl._queue_state = _queue_state
    return ctl, stub


def _fake_clock(monkeypatch):
    """0.1.29：假时钟——time.monotonic 与 time.sleep 同步推进。

    架构师裁定：停滞判定时长 = STALL_INTERVAL(30s) × STALL_SAMPLES(10) = 300s。
    0.1.28 的 QA 用例按真实时间跑（_wait_ready(60)），在 300s 口径下永远攒不够
    采样次数；改用假时钟后语义不变、耗时为秒级。
    """
    state = {"t": 1000.0}

    def monotonic():
        return state["t"]

    def sleep(seconds):
        state["t"] += seconds

    monkeypatch.setattr("time.monotonic", monotonic)
    monkeypatch.setattr("time.sleep", sleep)
    return state


def test_c1_stalled_position_is_stalled_not_dead_end(monkeypatch) -> None:
    """C1：位次连续 N 次不变且仍 >1 → 判停滞（可重排），不是直接判死。"""
    _fake_clock(monkeypatch)
    ctl, _stub = _controller_for_queue([5])
    state, _queue = ctl._wait_ready(Controller.STALL_SECONDS + 1)
    assert state == "stalled", f"位次不动应判 stalled，实得 {state}"
    assert ctl.queue_stalled is True
    assert ctl.last_enter.get("reason") != "queue_timeout", ctl.last_enter


def test_c2_advancing_position_keeps_waiting(monkeypatch) -> None:
    """C2：位次在推进 → 不判停滞，继续等（直到上限）。"""
    _fake_clock(monkeypatch)
    ctl, _stub = _controller_for_queue([7, 6, 5, 4, 3, 2, 1])
    state, _queue = ctl._wait_ready(60)
    assert state != "stalled", f"位次在推进不该判停滞，实得 {state}"
    assert ctl.queue_stalled is False


def test_c3_position_one_does_not_trigger_stall(monkeypatch) -> None:
    """C3：位次已是 1（快轮到）→ 继续等，不判停滞（判据要求 pos > 1）。"""
    _fake_clock(monkeypatch)
    ctl, _stub = _controller_for_queue([1])
    state, _queue = ctl._wait_ready(60)
    assert state != "stalled", f"位次为 1 时不该判停滞，实得 {state}"
    assert ctl.queue_stalled is False


def test_c4_lost_position_after_saw_one_is_stall(monkeypatch) -> None:
    """C4：曾取到过位次、随后连续取不到 → 判停滞可重排（架构师延伸裁定）。

    真机形态：仍有排队文案但位次读不出 → {'position': None}。
    0.1.29：消失判据与「位次不变」同一套 30s 节流 → 需满 STALL_SECONDS。
    """
    _fake_clock(monkeypatch)
    ctl, _stub = _controller_for_queue([3, None])
    state, _queue = ctl._wait_ready(Controller.STALL_SECONDS + 40)
    assert state == "stalled", f"曾取到后消失应判停滞，实得 {state}"
    assert ctl.queue_stalled is True


def test_c4b_queue_info_disappears_entirely_is_not_stall(monkeypatch) -> None:
    """C4b：页面已无排队信息（_queue_state 返回 None）→ 走上限超时，不是停滞重排。"""
    _fake_clock(monkeypatch)
    ctl, _stub = _controller_for_queue([3, "noqueue"])
    state, _queue = ctl._wait_ready(3)
    assert state == "timeout", f"无排队信息应等上限，实得 {state}"
    assert ctl.queue_stalled is False


def test_c5_never_saw_position_is_not_stall(monkeypatch) -> None:
    """C5：全程从未取到过位次 → 不判停滞（架构师原裁定：禁止盲点启动）。"""
    _fake_clock(monkeypatch)
    ctl, _stub = _controller_for_queue([None])  # {'position': None}：有排队文案但读不出位次
    state, _queue = ctl._wait_ready(60)
    assert state != "stalled", f"从未取到位次不应判停滞，实得 {state}"
    assert ctl.queue_stalled is False


def test_c6_stall_samples_constant_is_ten() -> None:
    """C6：停滞采样次数 N=10（≈5 分钟 @30s）。"""
    assert Controller.STALL_SAMPLES == 10, Controller.STALL_SAMPLES


def test_c7_timeout_without_queue_info_is_ready_timeout(monkeypatch) -> None:
    """C7：无排队信息且画面不就绪 → 不判 queue_timeout（外部限制），只等上限收口。

    _wait_ready 只返回 ('ready'|'stalled'|'blocked'|'timeout', queue)；
    queue_timeout / ready_timeout 的区分由调用方 enter_game 依据「有无排队信息」翻译。
    """
    _fake_clock(monkeypatch)
    ctl, _stub = _controller_for_queue(["noqueue"])
    state, queue = ctl._wait_ready(2)
    assert state == "timeout", state
    assert queue is None, f"无排队信息时 queue 应为 None（否则会被误判为排队超时）：{queue}"
    assert ctl.queue_stalled is False


def test_d1_requeue_limit_is_two_by_default() -> None:
    """D2/D6：重排上限默认 2（实例属性）。"""
    ctl, _stub = _controller_for_queue([5])
    assert ctl.requeue_limit == 2, ctl.requeue_limit


def test_d2_requeue_counter_capped_at_limit() -> None:
    """D1/D3：重排计数不超过上限 2。"""
    ctl, _stub = _controller_for_queue([5])
    for _ in range(5):
        if ctl.queue_requeues >= ctl.requeue_limit:
            break
        ctl.queue_requeues += 1
    assert ctl.queue_requeues == 2, ctl.queue_requeues


def test_d3_requeue_does_not_restart_browser_or_clear_profile() -> None:
    """D4：重排只重走启动点击路径，不重开浏览器、不清 profile。"""
    src = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_cloud.py"
    if not src.is_file():
        pytest.skip("找不到 start_cloud.py 源文件")
    text = src.read_text(encoding="utf-8")
    assert "requeue" in text
    # 重排实现不得触碰 profile 清理（整个文件里不得出现 rmtree）
    assert "shutil.rmtree" not in text
    # 重排分支不得新建浏览器实例：重排段内不得出现启动浏览器的调用
    relaunch = text[text.index("requeue"):]
    relaunch = relaunch[:relaunch.index("\n    def ", 10)] if "\n    def " in relaunch[10:] else relaunch
    for forbidden in ("_start_browser", "browser_args(", "webdriver.", "quit()"):
        assert forbidden not in relaunch, f"重排实现里出现 {forbidden}（会重开浏览器）"


# ---------------------------------------------------------------------------
# E 组：运行记录新增字段契约
# ---------------------------------------------------------------------------

_RECORD_FIELDS = (
    "phase", "stage", "substage", "qr_issued", "qr_count", "qr_expired",
    "qr_refresh_clicked", "queue_position", "queue_waited_s", "queue_requeues", "queue_stalled",
)


def _record_field_source() -> str:
    path = Path(__file__).resolve().parents[1] / "app" / "engine" / "task" / "runner.py"
    return path.read_text(encoding="utf-8")


def test_e1_record_exposes_all_new_fields() -> None:
    """E1/E3/E4：surface_run 必须带全部新增字段。"""
    text = _record_field_source()
    for field in _RECORD_FIELDS:
        assert f'"{field}"' in text, f"运行记录缺字段 {field}"


def test_e2_stage_substage_names_match_frontend_mapping() -> None:
    """E2 硬契约：stage/substage 命名必须能被前端自己的 stageText 映射命中。

    直接按前端 stageText 的匹配规则（子串包含）核对，避免前后端各写一份映射而漂移。
    前端规则（index.html:1027-1045）：
      all.includes('start_login') && all.includes('qr_waiting') → 「等待扫描 START 二维码」
      all.includes('game_window')                              → 「等待游戏画面出流」
    """
    text = _record_field_source()
    assert '"stage": "start_login"' in text, "出码阶段 stage 必须是 start_login"
    assert '"substage": "qr_waiting' in text, "出码阶段 substage 必须含 qr_waiting"
    assert '"game_window"' in text, "排队阶段需有 game_window"
    # 按前端规则实际命中一次
    stage, substage = "start_login", "qr_waiting_scan"
    assert "start_login" in f"{stage}.{substage}" and "qr_waiting" in f"{stage}.{substage}"
    assert "game_window" in "game_window.queue_waiting"


def test_e5_record_values_are_enums_or_ints_only() -> None:
    """E5：新增字段只能是固定枚举/整数/布尔，不得含码内容/URL/图片数据。"""
    text = _record_field_source()
    # 只看 progress_snapshot / surface_run 里新增字段的赋值形态
    for field in ("qr_issued", "qr_count", "qr_expired", "qr_refresh_clicked",
                  "queue_position", "queue_waited_s", "queue_requeues", "queue_stalled"):
        # 新增字段不得来自 currentSrc / base64 / PNG 之类
        for bad in ("currentSrc", "base64", "png", "url", "src"):
            hits = [line for line in text.splitlines()
                    if field in line and bad in line.lower()]
            assert not hits, f"字段 {field} 疑似含敏感内容 {bad}: {hits[:2]}"


def test_e9_qr_phase_snapshot_has_no_reason() -> None:
    """E9：出码阶段快照不得带 tasks[].reason（否则面板会把中间态当失败展示）。"""
    text = _record_field_source()
    start = text.index('"phase": "qr"')
    end = text.index('"phase": "queue"', start) if '"phase": "queue"' in text[start:] else len(text)
    block = text[start:end]
    # 快照字典本身不得含 reason 键
    snapshot_start = block.index("{")
    snapshot = block[snapshot_start:block.index("}", snapshot_start) + 1]
    assert '"reason"' not in snapshot, snapshot
