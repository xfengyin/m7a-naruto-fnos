"""CI only: execute the login/launch DOM scripts in an offline DOM.

Covers the new observable START login gate: official detail page + ready state +
no login entry/OAuth/dialog + no security challenge; launch control uniqueness and
hit-testing; blank/error/other-page negative controls.
"""

import json
import shutil
import subprocess
from pathlib import Path

from engine.start_cloud import StartCloudController as Controller
from engine.task.executor import StartCloudExecutor


def _dom_data(tmp_path: Path) -> dict:
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    assert chrome, "CI Test runner requires Chrome for the offline DOM gate"
    scripts = {
        "login": Controller.LOGIN_OK_JS,
        "pending": Controller.LOGIN_PENDING_JS,
        "enter": Controller.ENTER_BUTTON_JS,
        "hit": Controller.HIT_TEST_JS,
        "button": Controller.LOGIN_BUTTON_JS,
        "click": Controller.LOGIN_CLICK_JS,
        "frame": Controller.QR_IFRAME_JS,
        "close": Controller.CLOSE_DIALOG_BTN_JS,
        "security": Controller.SECURITY_JS,
        "queue": Controller.QUEUE_TEXT_JS,
        "ready": Controller.CANVAS_READY_JS,
        "dump": Controller.WINDOW_DUMP_JS,
        "oauth_security": Controller.OAUTH_SECURITY_JS,
        "qr_element": Controller.QR_ELEMENT_JS,
        "dialog_root": Controller.DIALOG_ROOT_JS,
    }
    page = tmp_path / "dom.html"
    page.write_text(
        """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'">
<main></main><script>
const scripts = """
        + json.dumps(scripts)
        + r""";
const main = document.querySelector('main');
const loc = new URL('https://start.qq.com/webgame/gamedetail/700724');
window.addEventListener('load', () => {
  const fn = (name, location = loc) => new Function('location', 'return function(){' + scripts[name] + '}')(location);
  const results = {};
  function base() {
    main.innerHTML = '<div class="page-content">火影忍者</div>' +
      '<div class="user-playing-launch-container"><div class="launch-box"><div class="launch-box-right-btn">' +
      '<div class="launch-btn-text" style="width:120px;height:40px">' +
      '<span style="display:block;width:120px;height:40px">启动游戏</span></div></div></div></div>';
  }
  function fixture(name) {
    base();
    let where = loc;
    if (name === 'entry') main.insertAdjacentHTML('afterbegin', '<div id="start-login-box"><button class="login-btn">登录</button></div>');
    if (name === 'header-entry') main.insertAdjacentHTML('afterbegin', '<div class="t-header-main"><div class="right"><div class="user-info"><div class="login-btn" style="width:72px;height:36px">登录</div></div></div></div>');
    if (name === 'outside') main.innerHTML = '<button class="login-btn">登录</button><div class="page-content">火影忍者</div>';
    if (name === 'oauth') main.insertAdjacentHTML('beforeend', '<iframe src="https://graph.qq.com/"></iframe>');
    if (name === 'overlay') main.insertAdjacentHTML('beforeend', '<div role="dialog" style="width:200px;height:100px">登录弹层</div>');
    if (name === 'challenge') main.insertAdjacentHTML('beforeend', '<div>安全验证</div>');
    if (name === 'blank') { main.innerHTML = ''; where = new URL('about:blank'); }
    if (name === 'empty') main.innerHTML = '<div></div>';
    if (name === 'home') where = new URL('https://start.qq.com/webgame/home');
    if (name === 'disabled') main.querySelector('.launch-btn-text').setAttribute('aria-disabled', 'true');
    if (name === 'duplicate') main.insertAdjacentHTML('beforeend', '<div class="launch-btn-text" style="width:120px;height:40px">启动游戏</div>');
    if (name === 'missing') main.innerHTML = '<div class="page-content">火影忍者</div>';
    if (name === 'hit-blocked') main.insertAdjacentHTML('beforeend', '<div style="position:fixed;inset:0;z-index:5"></div>');
    const lf = fn('login', where), pf = fn('pending', where), ef = fn('enter', where), hf = fn('hit', where);
    const rect = ef();
    const args = Array.isArray(rect) ? [rect[0] + 60, rect[1] + 20] : [10, 10];
    results[name] = {login: lf(), pending: pf(), enter: rect, hit: hf(...args)};
  }
  for (const n of ['ok', 'entry', 'header-entry', 'outside', 'oauth', 'overlay', 'challenge', 'blank',
                   'empty', 'home', 'disabled', 'duplicate', 'missing', 'hit-blocked']) fixture(n);

  // 登录入口 → OAuth 弹层 → iframe 消失但弹层残留 → 允许关闭 → 严格登录态
  main.innerHTML = '<div class="page-content">火影忍者</div>' +
    '<div id="start-login-box"><button class="login-btn">登录</button></div>';
  let opens = 0, closes = 0;
  const loginButton = main.querySelector('#start-login-box button');
  loginButton.onclick = () => {
    opens++;
    main.querySelector('#start-login-box').remove();
    const root = document.createElement('div');
    root.setAttribute('role', 'dialog');
    root.innerHTML = '<button aria-label="关闭">X</button><iframe src="https://graph.qq.com/"></iframe>';
    root.querySelector('button').onclick = () => { closes++; root.remove(); };
    main.appendChild(root);
  };
  const auth = {};
  auth.entryLogin = fn('login')();
  const br = fn('button')();
  auth.entryButton = br;
  auth.clicked = fn('click')(br[0] + Math.floor(br[2] / 2), br[1] + Math.floor(br[3] / 2));
  auth.opens = opens;
  auth.authorizing = fn('login')();
  auth.pendingWithOAuth = fn('pending')();
  main.querySelector('iframe').remove();
  const root = main.querySelector('[role="dialog"]');
  auth.overlayLogin = fn('login')();
  auth.overlayPending = fn('pending')();
  auth.rootDetected = fn('dialog_root')(root.querySelector('button')) === root;
  auth.closeDenied = fn('close')(root, false);
  auth.closeClosing = fn('close')(root, true);
  auth.closeClear = fn('close')(root, true);
  auth.closes = closes;
  auth.afterCloseLogin = fn('login')();
  // 0.1.26：当前详情页顶部 div.login-btn（无 #start-login-box）入口探针
  function probeHeader(html) {
    main.innerHTML = html;
    return {button: fn('button')(), login: fn('login')()};
  }
  const headerEntry = {
    ok: probeHeader('<div class="t-header-main"><div class="right"><div class="user-info"><div class="login-btn" style="width:72px;height:36px">登录</div></div></div></div>'),
    outside: probeHeader('<div class="login-btn" style="width:72px;height:36px">登录</div>'),
    wrongText: probeHeader('<div class="t-header-main"><div class="login-btn" style="width:72px;height:36px">注册</div></div>'),
    duplicate: probeHeader('<div class="t-header-main"><div class="login-btn" style="width:72px;height:36px">登录</div><div class="login-btn" style="width:72px;height:36px">登录</div></div>'),
    hidden: probeHeader('<div class="t-header-main"><div class="login-btn" style="display:none;width:72px;height:36px">登录</div></div>'),
  };
  main.innerHTML = '<div class="t-header-main"><div class="right"><div class="user-info"><div class="login-btn" style="width:72px;height:36px">登录</div></div></div></div>';
  let hdrClicks = 0;
  main.querySelector('.login-btn').onclick = () => { hdrClicks++; };
  const hb = fn('button')();
  headerEntry.click = {button: hb,
    clicked: hb ? fn('click')(hb[0] + Math.floor(hb[2] / 2), hb[1] + Math.floor(hb[3] / 2)) : null,
    clicks: hdrClicks};
  document.body.textContent = JSON.stringify({results, auth, headerEntry});
});
</script>""",
        encoding="utf-8",
    )
    proc = subprocess.run(
        [
            chrome, "--headless", "--disable-background-networking", "--disable-sync",
            "--no-first-run", "--host-resolver-rules=MAP * ~NOTFOUND",
            f"--user-data-dir={tmp_path / 'profile'}", "--dump-dom", page.as_uri(),
        ],
        check=True, capture_output=True, text=True, timeout=30,
    )
    return json.loads(proc.stdout.split("<body>", 1)[1].split("</body>", 1)[0])


def test_real_start_dom(tmp_path: Path) -> None:
    data = _dom_data(tmp_path)
    rows, auth, header_entry = data["results"], data["auth"], data["headerEntry"]

    assert rows["ok"] == {"login": True, "pending": True, "enter": rows["ok"]["enter"], "hit": {"hit": "button"}}
    assert isinstance(rows["ok"]["enter"], list) and len(rows["ok"]["enter"]) == 4
    assert rows["entry"]["login"] is False and rows["entry"]["enter"] == "login_unconfirmed"
    assert rows["outside"]["login"] is False
    assert rows["oauth"]["login"] == "authorizing"
    assert rows["oauth"]["enter"] == "login_unconfirmed"
    assert rows["overlay"]["login"] == "blocked_by_overlay" and rows["overlay"]["pending"] is True
    assert rows["overlay"]["enter"] == "blocked_by_overlay"
    assert rows["challenge"]["login"] == "security_check" and rows["challenge"]["enter"] == "security_check"
    assert rows["blank"]["login"] == "login_unconfirmed" and rows["blank"]["enter"] == "wrong_detail_page"
    assert rows["empty"]["login"] == "login_unconfirmed"
    assert rows["home"]["login"] == "login_unconfirmed" and rows["home"]["enter"] == "wrong_detail_page"
    assert rows["disabled"]["login"] is True and rows["disabled"]["enter"] == "untrusted_button"
    assert rows["duplicate"]["login"] is True and rows["duplicate"]["enter"] == "ambiguous_button"
    assert rows["missing"]["login"] is True and rows["missing"]["enter"] is None
    assert rows["hit-blocked"]["hit"].get("hit") == "other"

    assert rows["header-entry"]["login"] is False and rows["header-entry"]["enter"] == "login_unconfirmed"
    assert auth["entryLogin"] is False and len(auth["entryButton"]) == 4
    assert auth["clicked"] is True and auth["opens"] == 1
    assert auth["authorizing"] == "authorizing" and auth["pendingWithOAuth"] == "authorizing"
    assert auth["overlayLogin"] == "blocked_by_overlay" and auth["overlayPending"] is True
    assert auth["closeDenied"] == "waiting"
    assert auth["closeClosing"] == "closing" and auth["closeClear"] == "clear" and auth["closes"] == 1
    assert auth["afterCloseLogin"] is True
    assert auth["rootDetected"] is True

    # 0.1.26：当前页头 div.login-btn 入口（无 #start-login-box）唯一/命中/点击
    assert len(header_entry["ok"]["button"]) == 4 and header_entry["ok"]["login"] is False
    assert header_entry["outside"]["button"] is None
    assert header_entry["wrongText"]["button"] is None
    assert header_entry["duplicate"]["button"] is None
    assert header_entry["hidden"]["button"] is None
    assert header_entry["click"]["clicked"] is True and header_entry["click"]["clicks"] == 1


def test_enter_game_only_clicks_for_positive_row(tmp_path: Path, monkeypatch) -> None:
    data = _dom_data(tmp_path)
    rows = data["results"]
    monkeypatch.setattr("time.sleep", lambda _: None)

    class Driver:
        current_url = "https://start.qq.com/webgame/gamedetail/700724"
        window_handles = ["detail"]

        def __init__(self, row):
            self.login = row["login"]
            self.rect = row["enter"]
            self.first = row["hit"]
            self.last = row["hit"]
            self.events = []

        def execute_script(self, js, *args):
            if js == Controller.SECURITY_JS:
                return "clear"
            if js == Controller.LOGIN_OK_JS:
                return self.login
            if js == Controller.LOGIN_PENDING_JS:
                return False
            if js == Controller.ENTER_BUTTON_JS:
                return self.rect
            if js == Controller.HIT_TEST_JS:
                result, self.first = self.first, self.last
                return result
            if js == Controller.CANVAS_READY_JS:
                return True
            return None

        def execute_cdp_cmd(self, cmd, params):
            self.events.append(params["type"])
            self.current_url = "https://start.qq.com/game/arm-game/"

    for name, row in rows.items():
        ctl = Controller(data_dir=tmp_path, qr_file=tmp_path / "private" / "q.png", log=lambda _: None)
        ctl.driver = Driver(row)
        ok = ctl.enter_game(timeout=1, ready_timeout=1)
        assert ok is (name == "ok"), name
        assert ctl.driver.events == (["mousePressed", "mouseReleased"] if name == "ok" else []), name
