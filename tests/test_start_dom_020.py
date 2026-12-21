"""CI only: execute the controller scripts in an offline DOM, then replay probe results through CDP gating."""

import base64
import json
import shutil
import subprocess

from engine.start_cloud import StartCloudController as Controller
from engine.start_cloud import qr_valid_marker
from engine.task.executor import StartCloudExecutor


def test_real_start_dom(tmp_path, monkeypatch):
    chrome = shutil.which('google-chrome') or shutil.which('chromium')
    assert chrome, 'CI Test runner requires Chrome for the offline DOM gate'
    scripts = [Controller.LOGIN_OK_JS, Controller.ENTER_BUTTON_JS, Controller.HIT_TEST_JS,
               Controller.LOGIN_BUTTON_JS, Controller.LOGIN_CLICK_JS, Controller.QR_IFRAME_JS,
               Controller.CLOSE_DIALOG_BTN_JS, Controller.SECURITY_JS, Controller.QUEUE_TEXT_JS,
               Controller.CANVAS_READY_JS, Controller.WINDOW_DUMP_JS, Controller.OAUTH_SECURITY_JS,
               Controller.QR_ELEMENT_JS, Controller.DIALOG_ROOT_JS]
    # Fixture-only selectors. No runtime override, no profile reuse and no network navigation.
    page = tmp_path / 'dom.html'
    page.write_text('''<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'">
<main></main><script>const scripts=''' + json.dumps(scripts) + r''';
const main=document.querySelector('main'), results={};
const loc=new URL('https://start.qq.com/webgame/gamedetail/700724');
for(const name of ['production','chain','ok','hidden','empty','other','modal','duplicate','overlay','expired','challenge','wrong','disabled']){
  main.innerHTML=`<header id="self"><span class="nick">fixture</span></header>
    <aside class="user-nick">misleading</aside>
    <div class="user-playing-launch-container"><div class="launch-box"><div class="launch-box-right-btn">
    <div class="launch-btn-text" style="width:120px;height:40px"><span style="display:block;height:40px">启动游戏</span></div>
    </div></div></div>`;
  const self=main.querySelector('header'), target=main.querySelector('.launch-btn-text');
  if(name==='hidden') self.style.opacity='0';
  if(name==='empty') self.firstChild.textContent=' ';
  if(name==='other') self.remove();
  if(name==='modal') self.setAttribute('role','dialog');
  if(name==='duplicate') main.insertAdjacentHTML('beforeend','<div class="popup">启动游戏</div>');
  if(name==='overlay') main.insertAdjacentHTML('beforeend','<div style="position:fixed;inset:0;z-index:5"></div>');
  if(name==='challenge') main.insertAdjacentHTML('beforeend','<div>安全验证</div>');
  if(name==='disabled') target.setAttribute('aria-disabled','true');
  const url=name==='wrong'?new URL('/webgame/home',loc):loc;
  const [login,button,hit]=scripts.map(s=>new Function('location','return function(){'+
    (name==='production'?s:s.replace('const accountSelectors=null;',`const accountSelectors=['#self','.nick'];`)
      .replace('const launchChainVerified=false;',`const launchChainVerified=${name!=='chain'};`))+'}')(url));
  const rect=button(), args=Array.isArray(rect)?[rect[0]+60,rect[1]+20]:[10,10];
  const row=results[name]=[login(),rect,hit(...args)];
  if(name==='expired') self.remove();
  row.push(hit(...args));
}
const [login,,,button,click,frame,close,security,queue,ready,dump]=scripts.map(s=>
  new Function('location','return function(){'+s+'}')(loc));
main.innerHTML='<button class="login-btn">登录</button>';
const auth={outside:login(),outsideButton:button()};
main.innerHTML='<div id="start-login-box"><button class="login-btn">登录</button></div>';
let opens=0, closes=0;
main.querySelector('button').onclick=()=>{
  opens++;
  main.innerHTML='<div role="dialog"><button aria-label="关闭">X</button><iframe src="https://graph.qq.com/"></iframe></div>';
  main.querySelector('button').onclick=()=>{closes++;main.querySelector('[role=dialog]').remove();};
};
auth.initial=login(); auth.rect=button(); const [x,y,w,h]=auth.rect;
auth.clicked=click(x+Math.floor(w/2),y+Math.floor(h/2)); auth.opens=opens;
auth.pending=login(); auth.frame=frame(); auth.safe=security(); auth.denied=close(null,true);
const verifiedClose=new Function('location','return function(){'+scripts[6].replace('const accountSelectors=null;',
  `const accountSelectors=['#self','.nick'];`)+'}')(loc);
main.insertAdjacentHTML('afterbegin','<header id="self"><span class="nick">fixture</span></header>');
const verifiedLogin=new Function('location','return function(){'+scripts[0].replace('const accountSelectors=null;',
  `const accountSelectors=['#self','.nick'];`)+'}')(loc);
auth.confirmedWithFrame=verifiedLogin();
const rootOf=new Function('location','return function(){'+scripts[13]+'}')(loc);
const firstRoot=main.querySelector('[role=dialog]');
auth.rootDetected=rootOf(firstRoot.querySelector('iframe'))===firstRoot;
auth.wait=verifiedClose(null,false);
main.insertAdjacentHTML('beforeend','<div style="position:fixed;inset:0;z-index:9"></div>');
auth.covered=verifiedClose(null,true); main.lastChild.remove();
auth.closing=verifiedClose(null,true); auth.clear=verifiedClose(null,true); auth.closes=closes;
main.insertAdjacentHTML('beforeend','<div role="dialog"><button aria-label="关闭">X</button><iframe src="https://graph.qq.com/"></iframe></div>');
const goneRoot=Array.from(main.querySelectorAll('[role=dialog]')).pop();
let goneClicks=0; goneRoot.querySelector('button').onclick=()=>{goneClicks++;goneRoot.remove();};
goneRoot.querySelector('iframe').remove();
auth.goneWait=verifiedClose(goneRoot,false);
auth.goneClosing=verifiedClose(goneRoot,true);
auth.goneCloses=goneClicks;
auth.goneClear=verifiedClose(goneRoot,true);
main.insertAdjacentHTML('beforeend','<div role="dialog"><button aria-label="关闭">X</button></div>');
const unconfirmedRoot=Array.from(main.querySelectorAll('[role=dialog]')).pop();
auth.goneNoRoot=verifiedClose(null,true);
unconfirmedRoot.remove();
// 无关闭控件的弹层夹具必须保持可见尺寸：移除 iframe 后仍是可见弹层，生产应返回 waiting。
main.insertAdjacentHTML('beforeend','<div role="dialog" style="width:200px;height:100px"><span>layer</span><iframe src="https://graph.qq.com/"></iframe></div>');
const noCtrlRoot=Array.from(main.querySelectorAll('[role=dialog]')).pop();
noCtrlRoot.querySelector('iframe').remove();
auth.goneNoControl=verifiedClose(noCtrlRoot,true);
noCtrlRoot.remove();
auth.unknown=login();
main.innerHTML='<div>安全验证 排队</div><canvas></canvas>';
const [oauth,qr]=scripts.slice(11).map(s=>new Function('location','return function(){'+s+'}')(new URL('https://xui.ptlogin2.qq.com/')));
auth.challenge={};
for(const text of ['人机验证','安全验证','安全检查','滑块','拖动拼图','完成验证','验证码','短信验证','异常登录','登录异常','实名','人脸识别','身份验证','captcha','security check','verify you are human']){
  main.textContent=text;
  auth.challenge[text]=[login(),security(),queue(),ready(),dump(),close(true),click(1,1),oauth(),qr()];
}
main.innerHTML='<div hidden>验证码</div><canvas></canvas><div class="qrcode"></div>';
auth.noCode=[security(),oauth(),qr()];
main.innerHTML='<img id="qrlogin_img" width="87" height="87">';
const img=main.firstChild;
Object.defineProperties(img,{complete:{value:true},naturalWidth:{value:87},naturalHeight:{value:87},currentSrc:{value:'https://ssl.ptlogin2.qq.com/ptqrshow'}});
auth.code=qr(); main.append(img.cloneNode()); auth.duplicateCode=qr();
document.body.textContent=JSON.stringify({results,auth});
</script>''', encoding='utf-8')
    proc = subprocess.run([chrome, '--headless', '--disable-background-networking', '--disable-sync',
                           '--no-first-run', '--host-resolver-rules=MAP * ~NOTFOUND',
                           f'--user-data-dir={tmp_path / "profile"}', '--dump-dom', page.as_uri()],
                          check=True, capture_output=True, text=True, timeout=30)
    data = json.loads(proc.stdout.split('<body>', 1)[1].split('</body>', 1)[0])
    rows, auth = data['results'], data['auth']
    assert auth['outside'] == auth['unknown'] == 'account_selector_unverified'
    assert auth['outsideButton'] is None and auth['initial'] is False
    assert auth['clicked'] and auth['opens'] == 1 and auth['pending'] == 'authorizing'
    assert auth['confirmedWithFrame'] is True, '本人区域出现后不能因此跳过仍存在的授权子框'
    assert auth['rootDetected'] is True, '授权框所在弹层根节点应可被稳定确认'
    assert auth['goneWait'] == 'waiting' and auth['goneClosing'] == 'closing'
    assert auth['goneCloses'] == 1 and auth['goneClear'] == 'clear'
    assert auth['goneNoRoot'] == 'waiting' and auth['goneNoControl'] == 'waiting'
    assert auth['denied'] == auth['wait'] == auth['covered'] == 'waiting'
    assert auth['closing'] == 'closing' and auth['clear'] == 'clear' and auth['closes'] == 1
    assert len(auth['challenge']) == 16
    for prompt, checks in auth['challenge'].items():
        assert checks == ['security_check'] * 9, prompt
    assert auth['noCode'] == ['clear', 'clear', 'pending']
    assert auth['code'][2:] == [87, 87] and auth['duplicateCode'] == 'ambiguous'
    with monkeypatch.context() as scoped:
        _replay_authorization(tmp_path, scoped, auth)
    assert rows['production'][0] == 'account_selector_unverified'
    assert rows['chain'][1] == 'untrusted_button'
    for name in ('hidden', 'empty', 'other', 'modal'):
        assert rows[name][0] == 'login_unconfirmed'
    assert rows['expired'][2:] == [{'hit': 'button'}, {'hit': 'login_unconfirmed'}]
    assert rows['duplicate'][1] == 'ambiguous_button'
    assert rows['wrong'][1] == 'wrong_detail_page'
    assert rows['disabled'][1] == 'untrusted_button'
    assert rows['overlay'][2]['hit'] == 'other'
    assert rows['challenge'][0] == 'security_check'
    monkeypatch.setattr('time.sleep', lambda _: None)

    class Driver:
        current_url = 'https://start.qq.com/webgame/gamedetail/700724'
        window_handles = ['detail']

        def __init__(self, row):
            self.login, self.rect, self.first, self.last = row
            self.events = []

        def execute_script(self, js, *args):
            if js == Controller.SECURITY_JS:
                return 'clear'
            if js == Controller.LOGIN_OK_JS:
                return self.login
            if js == Controller.ENTER_BUTTON_JS:
                return self.rect
            if js == Controller.HIT_TEST_JS:
                result, self.first = self.first, self.last
                return result
            if js == Controller.CANVAS_READY_JS:
                return True
            return None

        def execute_cdp_cmd(self, cmd, params):
            self.events.append(params['type'])
            self.current_url = 'https://start.qq.com/game/arm-game/'

    for name, row in rows.items():
        ctl = Controller(data_dir=tmp_path, qr_file=tmp_path / 'private' / 'q.png', log=lambda _: None)
        ctl.driver = Driver(row)
        assert ctl.enter_game(timeout=1, ready_timeout=1) is (name == 'ok'), name
        assert ctl.driver.events == (['mousePressed', 'mouseReleased'] if name == 'ok' else []), name


def _replay_authorization(tmp_path, monkeypatch, auth):
    clock = [0]
    monkeypatch.setattr('time.monotonic', lambda: clock[0])
    monkeypatch.setattr('time.sleep', lambda delay: clock.__setitem__(0, clock[0] + delay))
    ctl = Controller(data_dir=tmp_path, qr_file=tmp_path / 'private' / 'q.png')
    ex = StartCloudExecutor(data_dir=tmp_path, qr_file=ctl.qr_file)
    ex._controller = ctl
    calls = []

    class Driver:
        opened = False

        def execute_script(self, js, *args):
            calls.append((clock[0], js))
            if js == ctl.LOGIN_OK_JS:
                if clock[0] >= 4:
                    return auth['unknown']
                return auth['pending' if self.opened else 'initial']
            if js == ctl.LOGIN_CLICK_JS:
                self.opened = True
                return auth['clicked']
            if js == ctl.QR_IFRAME_JS:
                return auth['frame'] if self.opened else None
            return {ctl.LOGIN_BUTTON_JS: auth['rect'], ctl.SECURITY_JS: auth['safe'], 'return 1;': 1}[js]

        def execute_cdp_cmd(self, cmd, params):
            assert cmd == 'Page.captureScreenshot' and params['clip']['width'] == 87
            return {'data': base64.b64encode(png)}

    ctl.driver = Driver()
    png = b'\x89PNG\r\n\x1a\n\0\0\0\rIHDR' + (87).to_bytes(4, 'big') * 2
    monkeypatch.setattr(ctl, '_qr_clip', lambda **kwargs: auth['code'])
    assert not ex.ensure_start_login(scan_timeout=10)
    assert ex.login_failure == 'account_selector_unverified' and clock[0] == 10
    assert ex._qr_saved and not ctl.qr_file.exists() and not qr_valid_marker(ctl.qr_file).exists()
    assert sum(js == ctl.LOGIN_CLICK_JS for _, js in calls) == 1
    assert all(js not in (ctl.CLOSE_DIALOG_BTN_JS, ctl.ENTER_BUTTON_JS) for _, js in calls)
    assert [js for t, js in calls if t >= 4] == [ctl.LOGIN_OK_JS] * 3
