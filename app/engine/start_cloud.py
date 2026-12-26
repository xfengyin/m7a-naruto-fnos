"""火影 START 云游戏协议层（L1 批 1，适配自基座壳壳引擎框架，只借机制不抄绕过逻辑）。

把上游游戏云游戏协议层（上游 module/game/cloud.py 的 CloudGameController）换成火影 START：

- 游戏入口：START 网页版 webpc `game_id=700724`（start.qq.com/webgame/gamedetail/700724）；
- 登录：START 登录弹层 `.login-btn` → QQ OAuth graph.qq.com iframe（旧 spike qrrefresh_probe
  已验证的路径）→ 二维码只写 **DATA/private/（0700）**（panel.py 已改读 private，取证红线）；
- 扫码人工完成：只出码 + 轮询登录态，不自动登录、不点确认；
- 进游戏：登录后 CDP 真实鼠标点击「启动游戏」（JS .click() 不触发跳转，0.1.16 假成功
  实证）→ 等 /game/ 新窗口/tab（或同标签跳转）→ 等 video/canvas 就绪
  （start.qq.com/game/arm-game/；排队可能数十分钟，每 ~30s 打位次，超时区分「排队未轮到」）；
- profile 复用旧方案 private/profiles/s2-webpc-6（run6 登录态，若在可免重扫）。

安全红线（比上游更严）：**不注入** `--disable-blink-features=AutomationControlled` 等任何
绕过/stealth 参数（上游 cloud.py 有，必须剔除）；浏览器参数经 `assert_no_bypass` 校验。

CI 无真实浏览器：本模块真机验证在装机后（阶段 4）；单测覆盖常量/参数白名单/路径红线/逻辑。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

START_URL = "https://start.qq.com/webgame/gamedetail/700724"
GAME_ENTRY_URL = "https://start.qq.com/game/arm-game/"
GAME_PATH = "/game/"  # 进游戏页 URL 判据（arm-game 同标签/新 tab 都含此路径）

# 面板 _debug_port() 按 cmdline 含 "naruto" + --remote-debugging-port= 找引擎浏览器抓帧。
ENGINE_MARKER = "--naruto-daily-engine"
BROWSER_ENV = "NARUTO_BROWSER"
PROFILE_ENV = "NARUTO_PROFILE_DIR"

# 浏览器启动参数（安全白名单：不含任何绕过检测项；与旧方案 flags 红线同思路）。
BROWSER_FLAGS = (
    "--headless=new",
    "--disable-gpu",
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-dev-shm-usage",
    "--disable-extensions",
    "--disable-infobars",
    "--mute-audio",
    "--window-size=1280,720",
    "--lang=zh-CN",
)

FORBIDDEN_MARKERS = (
    "automationcontrolled",
    "excludeswitches",
    "enable-automation",
    "stealth",
    "disable-web-security",
    "user-agent=",
)


class ForbiddenFlagError(ValueError):
    """浏览器参数里出现绕过/不安全项。"""


def assert_no_bypass(argv: list[str]) -> None:
    for arg in argv:
        low = str(arg).lower()
        for marker in FORBIDDEN_MARKERS:
            if marker in low:
                raise ForbiddenFlagError(f"禁止的浏览器参数：{arg}")


def resolve_browser() -> str | None:
    """浏览器：环境变量优先，其次系统 chromium/chromium-browser/chrome。"""
    env = os.environ.get(BROWSER_ENV)
    if env and Path(env).is_file() and os.access(env, os.X_OK):
        return env
    for name in ("chromium", "chromium-browser", "google-chrome", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


QR_VALID_SUFFIX = ".valid"


def qr_valid_marker(qr_file: Path) -> Path:
    """与码图同目录的有效标记（private/0700）；面板仅凭它确认当前码可用于扫码。"""
    qr = Path(qr_file)
    return qr.with_name(qr.name + QR_VALID_SUFFIX)


def invalidate_qr_file(qr_file: Path) -> bool:
    """旧码立即失效：先删有效标记，再删图片；返回是否确认失效。"""
    marker = qr_valid_marker(qr_file)
    ok = True
    try:
        marker.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
        try:
            marker.write_bytes(b"")
        except OSError:
            pass
    try:
        Path(qr_file).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        ok = False
    try:
        if marker.exists() or marker.is_symlink() or Path(qr_file).exists() or Path(qr_file).is_symlink():
            ok = False
    except OSError:
        ok = False
    return ok


class StartCloudController:
    """START 云游戏控制器（火影协议层）：起浏览器、出码、轮询登录、进游戏、抓帧。

    QR 落点：由外部传入（面板 QR_FILE = DATA/private/qrcode_login.png，0700）；
    本类绝不写 LOGS/ 或任何日志目录（取证红线）。
    """

    def __init__(self, *, data_dir: Path, qr_file: Path, browser: str | None = None,
                 profile_dir: Path | None = None,
                 log: Callable[[str], None] | None = None) -> None:
        self.data_dir = Path(data_dir)
        self.qr_file = Path(qr_file)
        self.browser = browser or resolve_browser()
        self.profile_dir = Path(profile_dir) if profile_dir is not None else Path(
            os.environ.get(PROFILE_ENV, self.data_dir / "browser" / "profile"))
        self.debug_port = _pick_free_port()
        self.driver: Any = None  # selenium WebDriver，懒加载
        self._launched = False
        self._login_miss = 0  # 0.1.13：连续未命中登录按钮计数（~20s 后 dump 页面诊断）
        # 0.1.17：enter_game 诊断（phase/reason/queue/ok），供调用方区分「排队未轮到」等失败
        self.last_enter: dict[str, Any] | None = None
        self._login_block: str | None = None
        self._dialog_root: Any = None
        self.login_state = 'unknown'
        # 0.1.28：码过期观测（qr_expired=True 表示本轮见过过期层；
        # qr_refresh_clicked=True 表示已点过一次刷新控件，整轮只点一次）。
        self.qr_expired = False
        self.qr_refresh_clicked = False
        # 0.1.28：排队诊断（位次/累计等待/重排次数/是否停滞）。
        self.queue_position: int | None = None
        self.queue_waited_s = 0
        self.queue_requeues = 0
        self.queue_stalled = False
        # 0.1.29：计数口径（架构师裁定）——
        #   「点启动游戏的总次数 ≤2」= queue_requeues（停滞重排）+ 就地重排次数，合计 ≤2；
        #   queue_requeue_failures（回页失败）**独立计数、上限 2**，不消耗点启动配额
        #   （回页不点启动、无云端压力；两者不是共享预算）。
        self.queue_requeue_failures = 0
        self.requeue_limit = 2
        self.requeue_failure_limit = 2
        self._detail_handle: str | None = None
        # 0.1.30：会话快照显示已退出但队列仍活（保队列优先，不回页不重排）。
        self.queue_session_expired = False
        self.progress_callback: Any = None
        # 本轮进闸时是否已登录（复用既有会话）；由 executor 在确认后置真并刷新快照。
        self.login_reused = False
        # 诊断日志：每行带时间戳，只记步骤/存在性/域名（G4 红线：不记 URL/token/码值）
        self._log = log or (lambda msg: print(
            "[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True))

    @property
    def login_block(self) -> str | None:
        return self._login_block

    @login_block.setter
    def login_block(self, value: str | None) -> None:
        """任何阻断原因都立即作废旧码，不等下一轮轮询。"""
        self._login_block = value
        if value:
            self.invalidate_qr()

    def invalidate_qr(self) -> bool:
        return invalidate_qr_file(self.qr_file)

    def _notify_progress(self) -> None:
        """0.1.28：进度回调（排队阶段就地更新运行记录）。"""
        cb = getattr(self, 'progress_callback', None)
        if callable(cb):
            try:
                cb()
            except Exception:  # noqa: BLE001 - 记录失败不得影响主流程
                pass

    # ---- 浏览器 ----

    def browser_args(self, *, headless: bool = True) -> list[str]:
        """安全参数：白名单 + 引擎标记 + 调试端口 + profile（面板靠它抓帧）。"""
        argv = list(BROWSER_FLAGS)
        argv += [
            ENGINE_MARKER,
            f"--user-data-dir={self.profile_dir}",
            f"--remote-debugging-port={self.debug_port}",
            f"--app={START_URL}",
        ]
        if os.environ.get("NARUTO_NO_SANDBOX") != "0":
            # FNOS 环境无 SUID chrome-sandbox 且禁 user namespaces：不加秒退（旧方案真机实证）。
            argv.append("--no-sandbox")
        if headless:
            argv.append("--headless=new")
        # DPR 固定 1：getBoundingClientRect 是 CSS px，截图是设备 px，错位会让二维码裁剪落空
        argv.append("--force-device-scale-factor=1")
        assert_no_bypass(argv)
        return argv

    def launch(self, *, headless: bool = True) -> None:
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
        from selenium import webdriver

        if self.browser is None:
            raise RuntimeError("找不到浏览器：设置 NARUTO_BROWSER 或安装系统 chromium")
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.profile_dir, 0o700)
        # 0.1.11：清掉本 profile 的残留锁（快速重试/前一轮崩溃残留），避免启动即失败
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            lock = self.profile_dir / name
            try:
                if lock.exists() or lock.is_symlink():
                    lock.unlink()
            except OSError:
                pass
        options = Options()
        browser_bin = os.environ.get("NARUTO_BROWSER") or self.browser
        options.binary_location = browser_bin
        for flag in self.browser_args(headless=headless):
            options.add_argument(flag)
        # chromedriver：NARUTO_DRIVER（step_browser 已从 npmmirror 下载并写入 browser_env.json）；
        # 缺省交 selenium-manager（可能联网失败——0.1.9 起生产必带 NARUTO_DRIVER）
        driver_path = os.environ.get("NARUTO_DRIVER") or None
        service = Service(executable_path=driver_path, log_output=subprocess.DEVNULL)
        try:
            self.driver = webdriver.Chrome(service=service, options=options)
        except Exception:
            raise RuntimeError('浏览器启动失败') from None
        self._launched = True

    def driver_alive(self) -> bool:
        """浏览器连接是否存活（死连接不再每 2 秒假报「未找到登录按钮」）。"""
        if self.driver is None:
            return False
        try:
            self.driver.execute_script("return 1;")
            return True
        except Exception:  # noqa: BLE001 - 连接失效/进程退出
            return False

    def relaunch(self, *, headless: bool = True) -> bool:
        """浏览器进程退出后重启（0.1.13：避免对死连接无限轮询刷屏）。"""
        try:
            if self.driver is not None:
                self.driver.quit()
        except Exception:  # noqa: BLE001 - 死连接 quit 可能报错，忽略
            pass
        self.driver = None
        self._dialog_root = None
        self._launched = False
        try:
            self.launch(headless=headless)
            self._log('[login] 浏览器已重启')
            return True
        except Exception:  # noqa: BLE001
            self._log("[login] 浏览器重启失败")
            return False

    # ---- 登录与二维码 ----

    # 0.1.26：OAuth iframe 刚出现时内层框/码图可能尚未就绪，做有界等待再判失败。
    QR_READY_TIMEOUT = 6.0
    QR_READY_POLL = 0.4
    # 0.1.28：排队位次停滞判据——连续 STALL_SAMPLES 次采样位次不变且仍 >1 才判停滞。
    # 0.1.29（真机 21:09 缺陷）：采样必须**真正按 STALL_INTERVAL 节流**——0.1.28 把计数
    # 累加放在每秒主循环里（last_report 只管日志），导致 14 秒就攒够 10 次误判停滞。
    # 现在只有距上次**有效采样** ≥ STALL_INTERVAL 才采样并累加计数。
    STALL_INTERVAL = 30      # 两次有效采样之间的最小间隔（秒）
    STALL_SAMPLES = 10       # 连续位次不变 / 取不到的采样次数
    # 停滞判定时长**由单一来源导出**（测试工程师 A3：不得两处各写一份）。
    STALL_SECONDS = STALL_INTERVAL * STALL_SAMPLES   # = 300s（5 分钟）

    QR_IFRAME_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  const hosts=[];
  for (const f of Array.from(document.querySelectorAll('iframe')).filter(vis)){
    try { const u=new URL(f.src), h=u.hostname; hosts.push(h);
      if (u.protocol==='https:' && ['graph.qq.com','xui.ptlogin2.qq.com',
          'ssl.ptlogin2.qq.com','qr.qq.com'].includes(h)){
        const r=f.getBoundingClientRect(); return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; } }
    catch { /* 跨域 src */ } } if (hosts.length){ return {hosts: hosts}; } return null; })()
"""

    # 只返回布尔值/固定枚举；不把账号、弹层文案或 iframe 地址传到日志。
    _GUARD_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility==='visible' && r.width>0 && r.height>0
    && (!e.checkVisibility || e.checkVisibility({opacityProperty:true,visibilityProperty:true})); }
  const visible=q=>Array.from(document.querySelectorAll(q)).filter(vis);
  function challenged(doc){
    const prompt=/人机|安全验证|安全检查|滑块|拖动拼图|完成验证|验证码|短信验证|异常登录|登录异常|实名|人脸识别|身份验证|captcha|security check|verify you are human/i;
    const markers='[id*=captcha i],[class*=captcha i],[id*=turing i],[class*=turing i],iframe[src*=captcha i],iframe[src*=turing i],iframe[src*=challenge i],iframe[title*=验证],iframe[title*=captcha i]';
    if(prompt.test(doc.body?.innerText||'') || Array.from(doc.querySelectorAll(markers)).some(vis)) return true;
    return Array.from(doc.querySelectorAll('iframe')).filter(vis).some(e=>e.contentDocument && challenged(e.contentDocument));
  }
  const challenge=challenged(document) || (location.href!=='about:blank' && location.origin!=='https://start.qq.com');
"""
    SECURITY_JS = _GUARD_JS + "return challenge?'security_check':'clear'; })()"
    OAUTH_SECURITY_JS = _GUARD_JS + r"""
  return challenged(document) || !['https://graph.qq.com','https://xui.ptlogin2.qq.com',
    'https://ssl.ptlogin2.qq.com','https://qr.qq.com'].includes(location.origin) ? 'security_check' : 'clear'; })()
"""
    _ENTRY_JS = _GUARD_JS + r"""
  const oauth=visible('iframe').filter(f=>{
    try {return ['https://graph.qq.com','https://xui.ptlogin2.qq.com','https://ssl.ptlogin2.qq.com','https://qr.qq.com'].includes(new URL(f.src).origin);}
    catch {return false;}
  });
  function entry(){
    if(location.origin!=='https://start.qq.com' || oauth.length) return null;
    const boxes=visible('#start-login-box');
    let buttons=null;
    if(boxes.length===1){
      buttons=visible('#start-login-box .login-btn');
    } else if(boxes.length===0){
      // 0.1.26：当前详情页顶部登录入口（div.login-btn，位于 .t-header-main 内）；仍要求全页唯一。
      const all=visible('.login-btn');
      if(all.length===1 && all[0].closest('.t-header-main')) buttons=all;
    }
    if(!buttons || buttons.length!==1) return null;
    const el=buttons[0];
    if(el.closest('[disabled],[aria-disabled=true],dialog,[role=dialog],[aria-modal=true],.modal,.popup')) return null;
    return /^(登录|扫码登录|点击登录)$/.test((el.innerText||el.textContent||'').trim()) ? el : null;
  }
"""
    LOGIN_BUTTON_JS = _ENTRY_JS + r"""
  if(challenge) return 'security_check';
  const el=entry(); if(!el) return null;
  const r=el.getBoundingClientRect();
  return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; })()
"""
    LOGIN_CLICK_JS = _ENTRY_JS + r"""
  if(challenge) return 'security_check';
  const el=entry(); if(!el || !el.contains(document.elementFromPoint(arguments[0],arguments[1]))) return false;
  el.click(); return true; })()
"""
    # 0.1.20：移除未实证的昵称/账号区域硬门槛。登录完成必须同时满足：
    # 官方详情页 URL、页面就绪、登录入口/OAuth/残留弹层消失、无安全验证。
    # 关闭已知弹层时用 account(true) 只放行“弹层待关闭”，最终仍由严格 LOGIN_OK_JS 核验。
    _ACCOUNT_JS = _ENTRY_JS + r"""
  const overlaySelector='[role=dialog],[aria-modal=true],dialog[open],.el-dialog,.login-dialog,.login-modal,.el-overlay,.modal-mask,.modal,.dialog,.popup';
  function account(allowDialog){
    if(challenge) return 'security_check';
    if(location.href==='about:blank' || location.origin!=='https://start.qq.com' ||
       location.pathname!=='/webgame/gamedetail/700724') return 'login_unconfirmed';
    if(document.readyState!=='complete') return 'login_unconfirmed';
    if(!document.body || !(document.body.innerText||'').trim()) return 'login_unconfirmed';
    if(entry()) return false;
    if(oauth.length>1) return 'login_unconfirmed';
    if(oauth.length===1) return 'authorizing';
    if(visible('#start-login-box,.login-btn').length) return false;
    if(allowDialog!==true && visible(overlaySelector).length) return 'blocked_by_overlay';
    return true;
  }
"""
    LOGIN_OK_JS = _ACCOUNT_JS + 'return account(); })()'
    LOGIN_PENDING_JS = _ACCOUNT_JS + 'return account(true); })()'

    # 不把 iframe 地址交给驱动；仅允许唯一可见的受信框，返回元素及其内容区。
    QR_FRAME_JS = _ENTRY_JS + r"""
  if(window===window.top ? challenge : challenged(document)) return 'security_check';
  if(!oauth.length) return visible('iframe').length ? 'ambiguous' : 'pending';
  if(oauth.length!==1 || visible('iframe').length!==1) return 'ambiguous';
  const f=oauth[0], r=f.getBoundingClientRect();
  if(r.width!==f.offsetWidth || r.height!==f.offsetHeight) return 'ambiguous';
  return [f,r.left+f.clientLeft,r.top+f.clientTop,f.clientWidth,f.clientHeight]; })()
"""
    QR_ELEMENT_JS = _GUARD_JS + r"""
  if(challenged(document)) return 'security_check';
  if(visible('iframe').length) return 'ambiguous';
  const imgs=visible('img#qrlogin_img');
  if(!imgs.length) return 'pending';
  if(imgs.length!==1) return 'ambiguous';
  const e=imgs[0], r=e.getBoundingClientRect();
  if(e.tagName!=='IMG' || !e.complete || !e.naturalWidth || !e.naturalHeight) return 'pending';
  const u=new URL(e.currentSrc);
  if(!['https://ssl.ptlogin2.qq.com','https://xui.ptlogin2.qq.com','https://qr.qq.com'].includes(u.origin)
     || !['/ptqrshow','/ssl/ptqrshow'].includes(u.pathname)
     || r.width<80 || r.width>320 || Math.abs(r.width-r.height)>1) return 'ambiguous';
  // 0.1.27：QQ 二维码页在同一个 QR 容器（span#qr_area）内叠了一层透明的
  // span.qrlogin_img_out（hover 提示层），会挡住 elementFromPoint；
  // 只放行这一种同父 sibling 覆盖，其它任何遮挡仍判 ambiguous。
  // 0.1.28：码过期时页面会再叠 span.qr_mengban + span#qr_invalid_tips
  // （文案「二维码失效 请点击刷新」；真机结构：#qr_invalid_tips 的父是
  // SPAN#qr_invalid，#qr_invalid 的父才是 span#qr_area，所以过期层按
  // 「祖先链包含 qr_area」判定，不要求直接同父）。
  // 这两种已知过期层单独返回 'qr_expired'（不等于「正常可扫」，也不当未知遮挡），
  // 未知 class 的遮挡仍判 ambiguous（不得放宽）。
  function inQrArea(h){ if(!h) return false; const a=e.parentElement;
    return !!a && (h===a || (a.contains && a.contains(h))); }
  function isExpiredLayer(h){
    if(!inQrArea(h)) return false;
    const cls=typeof h.className==='string'?h.className:'';
    return h.id==='qr_mengban' || h.id==='qr_invalid_tips'
        || cls==='qr_mengban' || cls==='qr_invalid_tips';
  }
  function qrHit(h){
    return h===e || (h!==null && h.parentElement===e.parentElement
      && h.tagName==='SPAN' && h.classList.contains('qrlogin_img_out'));
  }
  let expired=false;
  for(const x of [r.left+1,r.left+r.width/2,r.right-1])
    for(const y of [r.top+1,r.top+r.height/2,r.bottom-1]){
      const h=document.elementFromPoint(x,y);
      if(qrHit(h)) continue;
      if(isExpiredLayer(h)){ expired=true; continue; }
      return 'ambiguous';
    }
  if(expired) return 'qr_expired';
  return [r.x,r.y,r.width,r.height]; })()
"""
    # 0.1.28：点一次「二维码失效 请点击刷新」以换新码（架构师签署，判据收紧）。
    # 前置五项缺一不可：① 唯一可见的过期层；② 文本严格等于 EXPIRED_TEXT；
    # ③ 位于二维码同父容器 span#qr_area 内（祖先链）；④ 命中自检通过（elementFromPoint
    # 落点确为该控件本身）；⑤ 整轮只点一次（调用方负责，点后未换码就停手不再点）。
    # 实测（0.1.28 取证）：JS .click() 与 CDP 坐标点击都能换出新码；这里用 JS .click()
    # ——控件在 L2 帧内，坐标需逐层投影，JS 点击免投影且真机实测有效。
    QR_REFRESH_JS = _GUARD_JS + r"""
  if(challenged(document)) return 'security_check';
  const EXPIRED_TEXT='二维码失效 请点击刷新';
  const area=document.querySelector('#qr_area');
  const img=document.querySelector('img#qrlogin_img');
  if(!area || !img) return null;
  if(img.parentElement!==area) return null;
  const tips=[...document.querySelectorAll('#qr_invalid_tips,.qr_invalid_tips')]
    .filter(e=>{ const s=getComputedStyle(e), r=e.getBoundingClientRect();
      return s.display!=='none' && s.visibility==='visible' && r.width>0 && r.height>0
        && (!e.checkVisibility || e.checkVisibility({opacityProperty:true,visibilityProperty:true})); });
  if(tips.length!==1) return null;
  const t=tips[0];
  if(!area.contains(t)) return null;
  const text=(t.textContent||'').replace(/\s+/g,' ').trim();
  if(text!==EXPIRED_TEXT) return null;
  const r=t.getBoundingClientRect();
  const x=r.left+r.width/2, y=r.top+r.height/2;
  const hit=document.elementFromPoint(x,y);
  if(hit!==t) return null;
  return [r.x,r.y,r.width,r.height]; })()
"""
    # 0.1.28：命中自检通过后，真正点一次过期提示层（元素自身 click）。
    QR_REFRESH_CLICK_JS = _GUARD_JS + r"""
  if(challenged(document)) return 'security_check';
  const t=document.querySelector('#qr_invalid_tips')||document.querySelector('.qr_invalid_tips');
  if(!t) return false;
  t.click();
  return true; })()
"""
    QR_CLIP_JS = _ENTRY_JS + r"""
  const [f,x,y,w,h,nested]=arguments;
  if(nested ? challenged(document) : challenge) return 'security_check';
  if(oauth.length!==1 || oauth[0]!==f) return null;
  for(const i of [1,w/2,w-1]) for(const j of [1,h/2,h-1])
    if(document.elementFromPoint(x+i,y+j)!==f) return null;
  return nested ? [x,y,w,h] : [x+scrollX,y+scrollY,w,h]; })()
"""

    # 诊断在浏览器侧聚合，不传页面文案、路径或未知域名。
    PAGE_DIAG_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  return {start:location.hostname==='start.qq.com',
    buttons:Array.from(document.querySelectorAll('button,a,[role=button],[class*=btn]')).filter(vis).length,
    frames:Array.from(document.querySelectorAll('iframe')).filter(vis).length}; })()
"""

    def ensure_login_dialog(self) -> bool:
        """打开 START 登录弹层（幂等：OAuth iframe 已开不重开、不重刷日志）。

        0.1.14 稳定化：登录闸每 2 秒轮询本方法，若不幂等则每轮都点登录、
        弹层每 2 秒重开、二维码每 2 秒刷新——用户无法稳定扫码（真机 20:39 实证）。
        """
        if self.login_ok():
            self._login_miss = 0
            self._log("[login] 已登录（无需弹层）")
            return False
        if self.login_block:
            return False
        if self.login_state not in ('signed_out', 'authorizing'):
            return False
        if self._dialog_open():
            return True  # 已开：不重开、不刷「点击/裁剪」日志（幂等）
        if self.login_block or self.login_state != 'signed_out':
            return False
        rect = self._evaluate_rect(self.LOGIN_BUTTON_JS)
        if rect is None:
            self._login_miss += 1
            if self._login_miss >= 10:  # ~20s（2s 轮询）仍未命中 → dump 页面诊断
                self._login_miss = 0
                self._dump_page_diagnostics()
            else:
                self._log("[login] 未找到登录按钮（等待 START 页面加载…）")
            return False
        self._login_miss = 0
        x, y, w, h = rect
        self._log('[login] 找到登录按钮')
        opened = self._evaluate(self.LOGIN_CLICK_JS, x + w // 2, y + h // 2)
        if opened is not True:
            self.login_block = 'security_check' if opened == 'security_check' else 'blocked_by_overlay'
            return False
        self._dialog_root = None
        # 点击后等 OAuth iframe 出现（至多 ~8s），让 extract_qr 能命中
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            if not self._safe_page('login_probe_failed'):
                return False
            if self._dialog_open():
                self._log('[login] 登录弹层已开')
                return True
            if self.login_block:
                return False
            time.sleep(0.5)
        self._log("[login] 点击后 8s 未见 OAuth iframe")
        return False

    def _dialog_open(self) -> bool:
        """OAuth iframe 是否已开（幂等判定：QR_IFRAME_JS 命中 4 元 rect 即已开）。"""
        try:
            found = self.driver.execute_script(self.QR_IFRAME_JS)
            if found is None or isinstance(found, dict) and 'hosts' in found:
                return False
            if isinstance(found, list) and len(found) == 4 and all(type(n) is int for n in found):
                return True
            raise ValueError
        except Exception:
            self.login_block = 'oauth_frame_failed'
            return False

    def _remember_dialog_root(self, frame: Any) -> None:
        """授权复核通过时记录弹层根节点；失败不阻断当前安全判定，但后续关不靠猜测。"""
        try:
            root = self.driver.execute_script(self.DIALOG_ROOT_JS, frame)
        except Exception:
            return
        if root:
            self._dialog_root = root

    def _oauth_guard(self) -> bool:
        """关闭弹层/启动前复核仍存在的授权子框（含跨域）。

        本人账号区域已出现也不能跳过：进入每个受信 OAuth iframe 检查安全验证；
        子框切换/求值异常、未知或多余可见 iframe、超出已观察层级均按无法判定阻断。
        """
        if self.login_block:
            return False
        failure = 'oauth_security_probe_failed'
        frames: list[Any] = []

        try:
            if not self._safe_page(failure):
                return False
            for depth in range(2):
                frame = self.driver.execute_script(self.QR_FRAME_JS)
                if frame == 'security_check':
                    self.login_block = 'security_check'
                    return False
                if frame == 'pending':
                    if depth == 0:
                        return True
                    break
                if (not isinstance(frame, list) or len(frame) != 5
                        or frame[0] is None or frame[3] == 0 or frame[4] == 0):
                    raise ValueError
                frames.append(frame)
                self.driver.switch_to.frame(frame[0])
                if not self._safe_page(failure, oauth=True):
                    return False
            if len(frames) == 2:
                inner = self.driver.execute_script(self.QR_FRAME_JS)
                if inner == 'security_check':
                    self.login_block = 'security_check'
                    return False
                if inner != 'pending':
                    raise ValueError
            if frames:
                frame = frames[0][0]
                self.driver.switch_to.default_content()
                frames = []
                if not self._safe_page(failure):
                    return False
                self._remember_dialog_root(frame)
            return True
        except Exception:
            self.login_block = self.login_block or failure
            return False
        finally:
            if frames:
                try:
                    self.driver.switch_to.default_content()
                except Exception:
                    self.login_block = self.login_block or failure

    def close_login_dialog(self) -> bool:
        """等待自然关闭；只对已确认根节点内可见且中心命中的关闭控件点击一次。"""
        clicked = False
        for attempt in range(13):
            if not self.login_pending():
                self.login_block = self.login_block or 'login_unconfirmed'
                return False
            if not self.invalidate_qr():
                self.login_block = 'qr_invalidate_failed'
                return False
            if not self._oauth_guard():
                reason = self.login_block or 'oauth_security_probe_failed'
                self._log('[login] 授权框安全复核未通过：%s，未关闭弹层、未启动游戏' % reason)
                return False
            allow = attempt >= 4 and not clicked
            try:
                state = self.driver.execute_script(self.CLOSE_DIALOG_BTN_JS, self._dialog_root, allow)
            except Exception:
                # 已确认根节点可能随页面重渲染失效：丢弃引用后重判，不猜测关闭。
                state = None
                if self._dialog_root is not None:
                    self._dialog_root = None
                    state = self._evaluate(self.CLOSE_DIALOG_BTN_JS, None, allow)
            if state == 'clear':
                self._dialog_root = None
                if attempt:
                    self._log('[login] 登录弹层已关闭，启动前另行核验命中')
                return True
            if state == 'closing':
                clicked = True
            elif state != 'waiting':
                self.login_block = 'security_check' if state == 'security_check' else 'login_probe_failed'
                return False
            if attempt < 12:
                time.sleep(0.25)
        self.login_block = 'blocked_by_overlay'
        self._log('[login] 登录弹层仍在，停止本轮，未启动游戏')
        return False

    def refresh_expired_qr(self) -> bool:
        """0.1.28：点一次「二维码失效 请点击刷新」换新码（架构师签署）。

        前置五项缺一不可（QR_REFRESH_JS 内逐项校验）：① 唯一可见的 #qr_invalid_tips；
        ② 文本严格等于「二维码失效 请点击刷新」；③ 祖先链在二维码容器 span#qr_area 内；
        ④ 命中自检通过（elementFromPoint 落点确为该控件本身）；⑤ 整轮只点一次
        （本方法用 self.qr_refresh_clicked 兜底，已点过就返回 False 停手）。

        点后等待 QR_ELEMENT_JS 恢复（可扫矩形）；未恢复则不再点，交外层收口。
        只点第一道门登录页里的过期提示层，不涉及游戏账号/协议/平台。
        """
        if self.qr_refresh_clicked:
            return False
        if not self.driver:
            return False
        frames: list[Any] = []
        try:
            for depth in range(2):
                frame = self.driver.execute_script(self.QR_FRAME_JS)
                if frame == 'security_check':
                    self.login_block = 'security_check'
                    return False
                if frame == 'pending':
                    if not depth:
                        return False
                    break
                if frame == 'ambiguous':
                    return False
                if not isinstance(frame, list) or len(frame) != 5 or frame[0] is None:
                    return False
                frames.append(frame)
                self.driver.switch_to.frame(frame[0])
                if not self._safe_page('oauth_security_probe_failed', oauth=True):
                    return False
            if not frames:
                return False
            target = self.driver.execute_script(self.QR_REFRESH_JS)
            if target == 'security_check':
                self.login_block = 'security_check'
                return False
            if not isinstance(target, list) or len(target) != 4:
                return False
            if not self.driver.execute_script(self.QR_REFRESH_CLICK_JS):
                return False
            self.qr_refresh_clicked = True
            self._log('[qr] 二维码已过期，已点一次刷新控件换码')
            # 点后等码恢复（页面换码需要时间，最多 ~12s）
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                time.sleep(1.0)
                if self.login_block:
                    return False
                value = self.driver.execute_script(self.QR_ELEMENT_JS)
                if isinstance(value, list) and len(value) == 4:
                    self._log('[qr] 已取到刷新后的新二维码')
                    return True
            self._log('[qr] 刷新后未取到新二维码，不再重试')
            return False
        except Exception:  # noqa: BLE001
            return False
        finally:
            if frames:
                try:
                    self.driver.switch_to.default_content()
                except Exception:  # noqa: BLE001
                    pass

    def extract_qr(self) -> bytes | None:
        """只有探测、退框及顶层复核全部成功后，才请求浏览器截取码图区域。"""
        if not self._safe_page('login_probe_failed'):
            return None
        clip = self._qr_clip()
        if not clip or self.login_block:
            return None
        try:
            result = self.driver.execute_cdp_cmd('Page.captureScreenshot', {
                'format': 'png', 'clip': dict(zip(('x', 'y', 'width', 'height'), clip), scale=1),
                'captureBeyondViewport': False})
            png = base64.b64decode(result['data'], validate=True)
            if (not png.startswith(b'\x89PNG\r\n\x1a\n') or png[12:16] != b'IHDR'
                    or abs(int.from_bytes(png[16:20], 'big') - clip[2]) > 1
                    or abs(int.from_bytes(png[20:24], 'big') - clip[3]) > 1):
                raise ValueError
            return png
        except Exception:
            self.login_block = 'qr_capture_failed'
            return None

    @staticmethod
    def _qr_rect(value):
        if value == 'pending':
            return None
        if (not isinstance(value, list) or len(value) != 4 or
                not all(type(n) in (float, int) and 0 <= n < 65536 for n in value)
                or not 80 <= value[2] <= 320 or abs(value[2] - value[3]) > 1):
            raise ValueError
        return value

    def check_oauth_status(self):
        if self._safe_page('login_probe_failed'):
            self._qr_clip(security_only=True)

    def _qr_clip(self, *, security_only=False):
        """仅支持已观察到的外层 OAuth → 可选内层登录框 → 唯一码图。

        0.1.26：OAuth iframe 刚出现时内层框/码图可能尚未就绪（QR_FRAME_JS/QR_ELEMENT_JS
        返回 pending/ambiguous、剪裁命中暂不通过），做有界等待（QR_READY_TIMEOUT）后
        重试；超时后 ambiguous 才按 qr_probe_failed 阻断，pending 交回外层循环继续等
        （不写 login_block）。安全验证/求值异常/层级越界仍立即阻断，不放宽任何判据。

        0.1.28：QR_ELEMENT_JS 新增 'qr_expired'（已知过期层 qr_mengban/qr_invalid_tips
        或可见 #qr_invalid）。过期**不是**未知遮挡，也不是安全验证：写 qr_expired
        标志并返回 None（不写 login_block），交外层执行「点一次刷新换码」；
        未点/点了没换回来时由外层按 qr_expired 收口。
        """
        deadline = time.monotonic() + self.QR_READY_TIMEOUT
        logged = False
        while True:
            state, clip, saw = self._qr_clip_attempt(security_only=security_only)
            if saw and not logged and not security_only:
                self._log('[qr] OAuth iframe 存在')
                logged = True
            if state == 'ok':
                return clip
            if state == 'qr_expired':
                # 过期不是阻断：标记后交外层处理（外层负责刷新或收口）。
                self.qr_expired = True
                return None
            if state == 'blocked' or security_only:
                return None
            if time.monotonic() >= deadline:
                if state == 'ambiguous':
                    self.login_block = self.login_block or 'qr_probe_failed'
                return None
            time.sleep(self.QR_READY_POLL)

    def _qr_clip_attempt(self, *, security_only=False):
        """一次二维码区域探测：返回 (state, clip, saw_oauth)。

        state ∈ ok / blocked / pending / ambiguous；异常仍按既有固定原因写 login_block。
        """
        failure = 'oauth_frame_failed'
        saw = False
        frames = []
        try:
            try:
                for depth in range(2):
                    frame = self.driver.execute_script(self.QR_FRAME_JS)
                    if frame == 'security_check':
                        self.login_block = frame
                        return 'blocked', None, saw
                    if frame == 'pending':
                        if not depth:
                            return 'pending', None, saw
                        break
                    if frame == 'ambiguous':
                        return 'ambiguous', None, saw
                    if not isinstance(frame, list) or len(frame) != 5 or frame[0] is None:
                        raise ValueError
                    frames.append(frame)
                    saw = True
                    self.driver.switch_to.frame(frame[0])
                    if not self._safe_page('oauth_security_probe_failed', oauth=True):
                        return 'blocked', None, saw
                failure = 'qr_probe_failed'
                value = self.driver.execute_script(self.QR_ELEMENT_JS)
                if value == 'security_check':
                    self.login_block = value
                    return 'blocked', None, saw
                if value == 'qr_expired':
                    # 0.1.28：已知过期层 → 不是未知遮挡、不是安全验证；不写 login_block。
                    return 'qr_expired', None, saw
                if value in ('pending', 'ambiguous'):
                    return value, None, saw
                rect = self._qr_rect(value)
                if not self._safe_page('oauth_security_probe_failed', oauth=True) or security_only or not rect:
                    return 'ok', None, saw
                x, y, w, h = rect
                for index, (target, dx, dy, fw, fh) in enumerate(reversed(frames)):
                    if not (0 <= x <= fw-w and 0 <= y <= fh-h):
                        raise ValueError
                    x, y = x+dx, y+dy
                    if len(frames) == 2 and index == 0:
                        failure = 'oauth_frame_failed'
                        self.driver.switch_to.parent_frame()
                        if not self._safe_page('oauth_security_probe_failed', oauth=True):
                            return 'blocked', None, saw
                        hit = self.driver.execute_script(self.QR_CLIP_JS, target, x, y, w, h, True)
                        if hit == 'security_check':
                            self.login_block = hit
                            return 'blocked', None, saw
                        if hit != [x, y, w, h]:
                            return 'ambiguous', None, saw
            finally:
                if frames:
                    try:
                        self.driver.switch_to.default_content()
                    except Exception:
                        self.login_block = self.login_block or 'oauth_frame_failed'
                        raise
                    if not self.login_block:
                        self._remember_dialog_root(frames[0][0])
            if not self._safe_page('login_probe_failed'):
                return 'blocked', None, saw
            failure = 'qr_probe_failed'
            value = self.driver.execute_script(self.QR_CLIP_JS, frames[0][0], x, y, w, h, False)
            if value == 'security_check':
                self.login_block = value
                return 'blocked', None, saw
            try:
                valid = bool(self._qr_rect(value)) and value[2:] == [w, h]
            except ValueError:
                valid = False
            if not valid:
                return 'ambiguous', None, saw
            return 'ok', value, saw
        except Exception:
            self.login_block = self.login_block or failure
            return 'blocked', None, saw

    def save_qr(self, png: bytes) -> None:
        """二维码只写 private/（0700）；绝不写 LOGS/（取证红线）。"""
        if self.login_block:
            raise RuntimeError('登录已阻断，拒绝写入二维码')
        self.qr_file.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.qr_file.parent, 0o700)
        if not invalidate_qr_file(self.qr_file):
            self.login_block = 'qr_invalidate_failed'
            raise RuntimeError('旧二维码未能作废')
        tmp = self.qr_file.with_name(self.qr_file.name + '.tmp')
        try:
            tmp.write_bytes(png)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.qr_file)
            os.chmod(self.qr_file, 0o600)
            info = os.stat(self.qr_file)
            marker = qr_valid_marker(self.qr_file)
            marker.write_text(
                json.dumps({'size': info.st_size, 'mtime_ns': info.st_mtime_ns}),
                encoding='utf-8',
            )
            os.chmod(marker, 0o600)
        except Exception:
            try:
                tmp.unlink()
            except OSError:
                pass
            invalidate_qr_file(self.qr_file)
            raise
        self._log('[qr] 二维码已生成（等待人工扫码）')

    def login_ok(self) -> bool:
        if self.login_block:
            return False
        state = self._evaluate(self.LOGIN_OK_JS)
        if state is True:
            self.login_state = 'confirmed'
            if not self.invalidate_qr():
                self.login_block = 'qr_invalidate_failed'
                return False
        elif state is False:
            self.login_state = 'signed_out'
        elif state in ('login_unconfirmed', 'authorizing', 'blocked_by_overlay'):
            self.login_state = state
        elif state == 'security_check':
            self.login_block = state
        else:
            self.login_block = 'login_probe_failed'
        self._record_session_state(state)
        return state is True

    def _record_session_state(self, state) -> None:
        """把真实页面探测结果写入会话快照（供面板账号页复用判定；不含任何凭据）。"""
        mapping = {
            True: 'logged_in',
            False: 'signed_out',
            'authorizing': 'authorizing',
            'security_check': 'blocked',
            'login_unconfirmed': 'checking',
            'blocked_by_overlay': 'blocked',
        }
        # bool 与 str 都是合法状态键；旧写法 `or state is True` 把 False 丢了，
        # signed_out 永远写不出来（面板只会显示「待核验」）。
        key = state if isinstance(state, (str, bool)) else None
        status = mapping.get(key, 'blocked' if self.login_block else 'unknown')
        snapshot = {
            'status': status,
            # 只有本轮真实探测到「进闸即已登录」才为真；未登录/阻断一律 False。
            'reused': bool(getattr(self, 'login_reused', False)) and status == 'logged_in',
            'reason': self.login_block,
            'checked_at': time.strftime('%Y-%m-%dT%H:%M:%S%z'),
        }
        try:
            path = Path(self.data_dir) / 'start_session_state.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + '.tmp')
            tmp.write_text(json.dumps(snapshot, ensure_ascii=False), encoding='utf-8')
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except OSError:
            pass

    def note_login_reused(self) -> None:
        """本轮进闸时已登录（复用既有会话）：置标记并立刻刷新快照，供面板判定。"""
        self.login_reused = True
        self._record_session_state(True)

    def login_pending(self) -> bool:
        """登录身份已成立但已知登录弹层仍在，仅用于关闭弹层前的放行探测。"""
        if self.login_block:
            return False
        state = self._evaluate(self.LOGIN_PENDING_JS)
        if state == 'security_check':
            self.login_block = state
            return False
        return state is True

    def _safe_page(self, failure: str, *, oauth: bool = False) -> bool:
        if not self.login_block:
            state = self._evaluate(self.OAUTH_SECURITY_JS if oauth else self.SECURITY_JS)
            if state != 'clear':
                self.login_block = 'security_check' if state == 'security_check' else failure
        if self.login_block and failure != 'login_probe_failed' and self.last_enter is not None:
            self.last_enter['reason'] = self.login_block
        return not self.login_block

    def _login_ready_for_action(self) -> bool:
        """启动前放行：严格登录态；仅当唯一残留为已知登录弹层时先按既有规则关闭。

        0.1.30：login_ok() 判 False（signed_out）→ 拆出独立原因 start_session_expired，
        不再折叠进通用的 login_unconfirmed（架构师裁定：面板须能区分「需重新扫码」与
        「页面加载中」）。
        """
        if self.login_ok():
            return True
        if self.login_state == 'signed_out':
            self.last_enter['reason'] = 'start_session_expired'
            return False
        if self.login_state == 'blocked_by_overlay' and self.login_pending():
            if self.close_login_dialog():
                return self.login_ok()
        return False

    # ---- 进游戏 ----

    # 0.1.17：「启动游戏」按钮定位（滚动到可见后取视口 rect）。
    # JS .click() 在 START 实测不触发跳转（0.1.16 假成功根因 1），只用来定位/滚动，
    # 实际点击走 CDP Input.dispatchMouseEvent（与 StartCloudExecutor.click 同款）。
    # 0.1.18：真机 DOM 实证——按钮是 DIV（launch-box/launch-btn-container-label 等，
    # 无 role=button），文本在最内层 DIV（launch-btn-text，88×30）；完整祖先链待真机复核。
    # 同文案不是身份证明。定位和命中共用同一详情页、登录态和唯一控件检查。
    _TARGET_JS = _ACCOUNT_JS + r"""
  const reject=reason=>arguments.length ? {hit:reason} : reason;
  if(location.pathname!=='/webgame/gamedetail/700724') return reject('wrong_detail_page');
  const state=account();
  if(state!==true) return reject(state==='authorizing'?'login_unconfirmed':state||'login_unconfirmed');
  const roots=visible('.user-playing-launch-container .launch-box .launch-box-right-btn');
  const labels=visible('.launch-btn-text');
  if(roots.length>1 || labels.length>1) return reject('ambiguous_button');
  if(!roots.length || !labels.length) return null;
  const target=labels[0];
  if(!roots[0].contains(target) || !/^(启动游戏|进入游戏)$/.test(target.innerText.trim()) ||
     target.closest('[disabled],[aria-disabled=true],dialog,[role=dialog],[aria-modal=true],.modal,.dialog,.popup'))
     return reject('untrusted_button');
  if(visible('button,[role=button],a,div,span').some(e=>!e.contains(target) && !target.contains(e) && /^(启动游戏|进入游戏)$/.test(e.innerText.trim())))
    return reject('ambiguous_button');
"""
    ENTER_BUTTON_JS = _TARGET_JS + r"""
  target.scrollIntoView({block:'center', inline:'center'});
  const r=target.getBoundingClientRect();
  return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; })()
"""

    # 只报告固定枚举，不输出页面原文。
    ENTER_DIAG_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const out={ready:document.readyState};
  out.candidates=Array.from(document.querySelectorAll('.launch-btn-text')).filter(vis).length;
  return out; })()
"""

    # 窗口诊断仅返回布尔值、计数和枚举。
    WINDOW_DUMP_JS = _GUARD_JS + r"""
  if(challenge) return 'security_check';
  const out={ready:document.readyState};
  out.start=location.hostname==='start.qq.com';
  const sel=['[role=dialog]','.modal','.dialog','[class*=modal]','[class*=dialog]','.toast','[class*=popup]','[class*=tip]'];
  out.modals=Array.from(document.querySelectorAll(sel.join(','))).filter(vis).length;
  const text=(document.body&&document.body.innerText||'').replace(/\s+/g,' ');
  out.queued=/排队|等候/.test(text);
  return out; })()
"""

    # 0.1.17：排队识别（游戏页排队时没有 video/canvas，文案含「排队/等候/当前玩家」）。
    # 兼容同源 iframe（arm-game 可能用 iframe 承载游戏/排队内容）；跨域 iframe 静默跳过。
    QUEUE_TEXT_JS = _GUARD_JS + r"""
  if(challenge) return 'security_check';
  let t=(document.body&&document.body.innerText||'').replace(/\s+/g,' ');
  for (const f of Array.from(document.querySelectorAll('iframe'))) {
    try { if (f.contentDocument && f.contentDocument.body) {
      t += ' ' + (f.contentDocument.body.innerText||'').replace(/\s+/g,' '); } } catch(e) {} }
  if (!/排队|等候|当前玩家/.test(t)) return null;
  const m=t.match(/第\s*(\d+)\s*位/);
  return { queued:true, position:m?parseInt(m[1],10):null }; })()
"""

    # 0.1.17：画面就绪收紧——video.videoWidth>0 或 canvas 尺寸>0（含同源 iframe）。
    # 与 _canvas_ready() 的 /game/ URL 门联合用，消灭详情页 canvas 假阳性。
    CANVAS_READY_JS = _GUARD_JS + r"""
  if(challenge) return 'security_check';
  function readyIn(d){ const v=d.querySelector('video'),c=d.querySelector('canvas');
  return (v && v.videoWidth>0 && v.videoHeight>0) || (c && c.width>0 && c.height>0); }
  if (readyIn(document)) return true;
  for (const f of Array.from(document.querySelectorAll('iframe'))) {
    try { if (f.contentDocument && readyIn(f.contentDocument)) return true; } catch(e) {} }
  return false; })()
"""
    # 0.1.19：点「启动游戏」前的命中自检——elementFromPoint 确认坐标落在按钮（或其子节点）上，
    # 不是登录弹层的全屏遮罩（真机 2026-12-19 00:00 连跑 3 次：登录弹层没关就去点按钮 →
    # 点击打在遮罩上 → 60s no_game_window，稳定复现）。只接受目标自身及其子节点。
    HIT_TEST_JS = _TARGET_JS + r"""
  const el=document.elementFromPoint(arguments[0],arguments[1]);
  if(!el) return null;
  if(visible('[role=dialog],[aria-modal=true],dialog[open],.el-overlay,.modal-mask,.modal,.dialog,.popup').length)
    return {hit:'other',tag:el.tagName,modal:true};
  const b=target.getBoundingClientRect();
  if(target.contains(el) && vis(el) && !el.closest('button,a,[role=button],[disabled],[aria-disabled=true]') &&
     arguments[0]===Math.floor(b.x)+Math.floor(Math.ceil(b.width)/2) &&
     arguments[1]===Math.floor(b.y)+Math.floor(Math.ceil(b.height)/2)) return {hit:'button'};
  const r=el.getBoundingClientRect();
  return {hit:'other', tag:el.tagName, full:r.width>=innerWidth*.95 && r.height>=innerHeight*.95,
    fixed:getComputedStyle(el).position==='fixed'}; })()
"""

    # 只记录已通过授权子框复核的弹层根节点；iframe 消失后仅允许关闭这个根节点。
    DIALOG_ROOT_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility==='visible' && r.width>0 && r.height>0
    && (!e.checkVisibility || e.checkVisibility({opacityProperty:true,visibilityProperty:true})); }
  const f=arguments[0];
  const sel='[role=dialog],[aria-modal=true],dialog[open],.el-dialog,.login-dialog,.login-modal';
  if(!f || !f.isConnected) return null;
  const root=f.closest(sel);
  return root && vis(root) ? root : null; })()
"""

    CLOSE_DIALOG_BTN_JS = _ACCOUNT_JS + r"""
  if(challenge) return 'security_check';
  if(account(true)!==true) return 'waiting';
  const sel='[role=dialog],[aria-modal=true],dialog[open],.el-dialog,.login-dialog,.login-modal';
  const allFrames=visible('iframe');
  const frames=allFrames.filter(f=>{
    try { const u=new URL(f.src); return u.protocol==='https:' &&
      ['graph.qq.com','xui.ptlogin2.qq.com','ssl.ptlogin2.qq.com','qr.qq.com'].includes(u.hostname); }
    catch { return false; }
  });
  if(allFrames.length!==frames.length) return 'waiting';
  const dialogs=visible(sel);
  const root=arguments[0], allow=arguments[1]===true;
  let dialog=null;
  if(dialogs.length){
    if(frames.length){
      if(frames.length!==1 || dialogs.some(d=>!d.contains(frames[0]))) return 'waiting';
      dialog=frames[0].closest(sel);
      if(!dialog || !vis(dialog)) return 'waiting';
      if(root && root!==dialog) return 'waiting';
    } else {
      // 授权 iframe 已消失：只关闭此前复核确认、当前唯一且可见的同一个根节点。
      if(dialogs.length!==1 || !root || !root.isConnected || !vis(root) || dialogs[0]!==root) return 'waiting';
      dialog=root;
    }
  } else {
    return frames.length ? 'waiting' : 'clear';
  }
  if(!allow) return 'waiting';
  const btn=dialog.querySelector('.el-dialog__headerbtn,button[aria-label="关闭"],button[aria-label="Close"],.close-btn,.icon-close');
  if(!vis(btn) || btn.closest('[disabled],[aria-disabled=true]')) return 'waiting';
  const r=btn.getBoundingClientRect(), top=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
  if(!top || !btn.contains(top)) return 'waiting';
  btn.click(); return 'closing'; })()
"""

    def _launch_point(self, rect: list[int]) -> tuple[int, int] | None:
        """重渲染期间只观察；重取坐标后连续两次命中同一中心才允许一次点击。"""
        previous = None
        tried_close = False
        for attempt in range(13):
            if attempt:
                time.sleep(0.25)
                fresh = self._evaluate_rect(self.ENTER_BUTTON_JS)
                if self.login_block:
                    return None
                if not fresh:
                    previous = None
                    continue
                rect = fresh
            x, y, w, h = rect
            point = (x + w // 2, y + h // 2)
            hit = self._hit_test(*point) or {}
            if hit.get('hit') in self._TARGET_FAILURES:
                self.login_block = hit['hit']
                return None
            if hit.get('hit') not in ('button', 'other'):
                self.login_block = 'hit_probe_failed'
                return None
            if hit.get('hit') == 'button':
                if point == previous:
                    return point
                previous = point
                continue
            previous = None
            if attempt in (0, 6, 12):
                tag = hit.get('tag')
                self._log('[enter] 命中自检失败，轮次=%d tag=%s full=%s fixed=%s modal=%s' % (
                    attempt + 1, tag if tag in ('DIV', 'IFRAME', 'SPAN', 'BUTTON') else 'unknown',
                    hit.get('full') is True, hit.get('fixed') is True, hit.get('modal') is True))
            if not tried_close and self._dialog_open():
                tried_close = True
                if not self.close_login_dialog():
                    return None
        return None

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 3600) -> bool:
        """登录后真实点击「启动游戏」→ 等 /game/ 窗口 → 等 video/canvas 就绪。

        0.1.17 修复（真机实证，0.1.16 是假成功）：
        - 0.1.16 用 JS .click() 点「启动游戏」不触发跳转（10s+ URL 仍是 gamedetail）；
        - 随即 _canvas_ready() 命中详情页横幅 canvas → 假 True，采集/runner 全部采错画面。
        本版：JS 只负责定位按钮 rect（getBoundingClientRect，不在首屏先 scrollIntoView），
        实际点击走 CDP Input.dispatchMouseEvent（mousePressed+mouseReleased 打在按钮中心）；
        进游戏页以「新窗口 handle 差集 + URL 含 /game/」判定（兼容同标签跳转），切过去后
        不再回旧窗口；画面就绪仅在 /game/ 窗口判定；排队时每 ~30s 打位次日志。

        两段语义：timeout=进游戏页（拿到 /game/ 窗口，秒级）；ready_timeout=画面就绪
        （排队可能数十分钟，默认 3600s）。超时区分原因：
        last_enter["reason"] = "queue_timeout"（排队未轮到，带最后位次）/ "ready_timeout"。

        0.1.28（架构师附条件签署）：排队**位次停滞**才自动重排，不是「超时即重排」。
        - 判据：连续 STALL_SAMPLES 次采样（每 30s，约 5 分钟）位次不变且仍 >1，
          且**至少取到过一次有效位次**（position 恒 null 时不得据此重排，只能等上限）。
        - 重排：整轮最多 requeue_limit（默认 2）次；每次重排必须重新走满停滞判据，
          不得连点。重排只重新点一次「启动游戏」（同一按钮、同一命中自检、同一路径），
          不重开浏览器、不清 profile、不动登录态。
        - 上限超时：仍在排队（有排队信息）→ queue_timeout（外部限制）；
          无排队信息 → ready_timeout（异常）。

        返回后调用方必须立刻开始动作——游戏长时间不操作会被踢出（真机实测）。
        """
        if not self.driver:
            self.last_enter = {"phase": "pre_click", "reason": "no_driver", "ok": False, "queue": None}
            self._log("[enter] 浏览器未启动，无法进游戏")
            return False
        self.last_enter = {"phase": "pre_click", "reason": "pending", "ok": False, "queue": None}
        handles_before = set(self._safe_handles())
        if not handles_before:
            self.last_enter['reason'] = 'window_probe_failed'
            return False
        try:
            detail_handle = self.driver.current_window_handle
        except Exception:  # noqa: BLE001
            detail_handle = None
        self._detail_handle = detail_handle
        if not self._login_ready_for_action():
            self.last_enter['reason'] = self.login_block or 'login_unconfirmed'
            return False
        # 0.1.29：整轮共享的等待截止时间（重排失败后按**剩余预算**继续等，不立刻判死）。
        # 0.1.30：本轮是否处于「会话快照显示已退出、但队列仍活」的保队列状态。
        self.queue_session_expired = False
        round_deadline = time.monotonic() + ready_timeout
        while True:
            if not self._launch_once(timeout, handles_before, detail_handle):
                # 0.1.30：按失败类别分流——
                # 会话级事实（start_session_expired / security_check）立即收场；
                # 只有「重排/回页场景」（queue_requeues > 0 或 queue_requeue_failures > 0）
                # 的导航/按钮类失败才按剩余预算继续等；首次启动 no_button 等失败
                # 须立即收场（tests/test_enter_retry_018.py 钉死 fast-fail 语义）。
                reason = self.last_enter.get("reason") if self.last_enter else None
                if reason in ('start_session_expired', 'security_check',
                              'login_probe_failed', 'oauth_security_probe_failed'):
                    return False
                if not (self.queue_requeues or self.queue_requeue_failures or self.queue_stalled):
                    return False
                remaining = round_deadline - time.monotonic()
                if remaining <= 0:
                    return False
                state2, queue2 = self._wait_ready(remaining)
                if state2 == 'ready':
                    return True
                if state2 == 'blocked':
                    return False
                if queue2:
                    self.last_enter["reason"] = "queue_requeue_failed"
                else:
                    self.last_enter["reason"] = "ready_timeout"
                return False
            remaining = round_deadline - time.monotonic()
            if remaining <= 0:
                state, queue = 'timeout', None
            else:
                state, queue = self._wait_ready(remaining)
            if state == 'ready':
                return True
            if state == 'blocked':
                # 安全验证/异常：原因已写入 last_enter（security_check 等），不得覆盖。
                return False
            if state == 'stalled':
                # 0.1.30（架构师签署）：重排触发器从「位次停滞」改为「确认队列已失效」。
                # 位次停滞只降级为诊断字段，不再触发回页重排（回页本身会主动放弃队列，
                # 且真机 2026-12-26 16:26 证明回页会触发 signed_out 快照）。
                self.queue_stalled = True
                self.queue_session_expired = True
                self._log(
                    "[enter] 排队位次停滞：第 %s 位，连续 %d 次采样未变（间隔 %ds，累计 %ds）；"
                    "按 0.1.30 口径保队列继续等，不回页重排"
                    % (self.queue_position, self.STALL_SAMPLES,
                       self.STALL_INTERVAL, self.STALL_SECONDS))
                # 保队列：直接在本窗口继续按剩余预算等待，不再走 _launch_once 点启动。
                remaining = round_deadline - time.monotonic()
                if remaining <= 0:
                    return False
                state2, queue2 = self._wait_ready(remaining)
                if state2 == 'ready':
                    return True
                if state2 == 'blocked':
                    return False
                # 到预算上限后按「队列失效」路径做会话预检（A/B 分流）。
                if self._queue_still_alive():
                    self.queue_session_expired = True
                    self.last_enter["reason"] = "queue_timeout"
                    return False
                pre = self._check_session_before_requeue(detail_handle)
                if pre == 'session_expired':
                    return False
                self.last_enter["reason"] = "queue_timeout" if queue2 else "ready_timeout"
                return False
            # 走到这里是上限超时
            # 0.1.30：队列失效路径先判 A（队列仍活 → 保队列不回页），
            # 否则详情页只读会话预检 → B（start_session_expired）或可重排。
            pre = self._check_session_before_requeue(detail_handle)
            if pre == 'session_expired':
                return False
            if queue:
                self.last_enter["reason"] = "queue_timeout"
                self._log("[enter] 超时：排队未轮到（最后位次=%s，等待 %ds）" % (
                    queue.get("position"), self.queue_waited_s))
            else:
                self.last_enter["reason"] = "ready_timeout"
                self._log("[enter] 超时：无 video/canvas 且无排队文案（等待 %ds）" % self.queue_waited_s)
            return False

    def _queue_still_alive(self) -> bool:
        """0.1.30 方案 A 三条件：/game/ 窗口 + 有排队文案 + 无画面。三项同时成立才算队列仍活。"""
        try:
            return (self._on_game_page()
                    and self._queue_state() is not None
                    and not self._canvas_ready())
        except Exception:  # noqa: BLE001
            return False

    def _check_session_before_requeue(self, detail_handle: str | None) -> str:
        """0.1.30：队列失效后、回页重排前的只读会话预检（A/B 分流）。

        只在详情页/回页前调用一次只读 login_ok()；排队 30s 节拍绝不调本方法
        （在 /game/ 窗口调 LOGIN_OK_JS 会恒返回 login_unconfirmed 并污染 session 快照）。
        返回 'session_expired'（B：须重新扫码）或 'clear'（可重排）。
        """
        ok, back_reason = self._back_to_detail_page(detail_handle)
        if not ok:
            self.queue_requeue_failures += 1
            self.last_enter["requeue_back_reason"] = back_reason
            self._log("[enter] 回页失败（%s），回页失败计数 %d/%d（不消耗点启动配额）" % (
                back_reason or 'unknown', self.queue_requeue_failures,
                self.requeue_failure_limit))
            return 'back_failed'
        self._detail_handle = self._detail_handle or detail_handle
        if not self._login_ready_for_action():
            reason = self.last_enter.get('reason') if self.last_enter else None
            if reason == 'start_session_expired' or self.login_state == 'signed_out':
                self.last_enter['reason'] = 'start_session_expired'
                self.queue_session_expired = True
                self._log("[enter] 队列已失效且 START 会话已退出，交还第一道门重新登录")
                return 'session_expired'
        return 'clear'

    def _close_own_login_dialog(self) -> None:
        """0.1.29：重排前幂等关掉**我们自己的** START 登录弹层。

        仅当 _dialog_open() 为真（弹层确实还在）时才执行；不因 login_state 是
        authorizing/signed_out 就去点关闭控件（那是猜着关东西）。
        close_login_dialog() 内部只对已确认根节点内可见且中心命中的关闭控件点一次，
        不碰游戏内任何控件。
        """
        try:
            if not self._dialog_open():
                return
            if self.close_login_dialog():
                self._log("[enter] 重排前已关闭 START 登录弹层")
        except Exception:  # noqa: BLE001 - 关弹层失败不得影响重排主流程
            return

    def _relaunch_in_place(self, timeout: int) -> bool:
        """0.1.29 级 3：不回页，在当前窗口就地找「启动游戏」按钮并点（命中自检须通过）。"""
        try:
            rect = self._poll_enter_button(min(timeout, 60))
        except Exception:  # noqa: BLE001
            return False
        if self.login_block or not rect:
            return False
        point = self._launch_point(rect)
        if point is None:
            return False
        try:
            self._dispatch_click(*point)
        except Exception:  # noqa: BLE001
            return False
        self._log("[enter] 就地重排：已点启动控件")
        return True

    def _launch_once(self, timeout: int, handles_before: set[str],
                     detail_handle: str | None) -> bool:
        """点一次「启动游戏」并等到 /game/ 窗口（0.1.17 原 enter_game 的前两段）。"""
        if self._on_game_page():
            # 重入/同标签跳转：已在游戏页，直接等画面（不再点击、不再切窗口）
            self.last_enter["reason"] = "already_on_game"
            self._log('[enter] 已在游戏页，直接等画面就绪')
            return True
        # 0.1.18：登录后先在游戏详情页（登录可能重渲染/跳 home），再轮询按钮。
        if not self._ensure_detail_page():
            self.last_enter['reason'] = 'navigation_failed'
            return False
        if not self._login_ready_for_action():
            self.last_enter['reason'] = self.login_block or 'login_unconfirmed'
            return False
        rect = self._poll_enter_button(timeout)
        if self.login_block:
            self.last_enter.update(phase='pre_click', reason=self.login_block)
            return False
        if rect is None:
            self.last_enter["reason"] = "no_button"
            diag = self._evaluate(self.ENTER_DIAG_JS)
            if isinstance(diag, dict):
                ready = diag.get('ready')
                self._log("[enter] 超时未找到「启动游戏/进入游戏」按钮：ready=%s 候选=%d" % (
                    ready if ready in ('complete', 'interactive', 'loading') else '?',
                    diag['candidates'] if type(diag.get('candidates')) is int else 0))
            else:
                self._log("[enter] 超时未找到「启动游戏/进入游戏」按钮（页面诊断求值失败）")
            return False
        self._log('[enter] 启动控件存在，轮询次数=%d' % self._enter_polls)
        point = self._launch_point(rect)
        if point is None:
            reason = self.login_block or 'blocked_by_overlay'
            self.last_enter.update(phase='pre_click', reason=reason)
            self._log('[enter] 点击前拦截：%s，未点击启动游戏' % reason)
            return False
        cx, cy = point
        self.last_enter['phase'] = 'dispatch'
        try:
            self._dispatch_click(cx, cy)
        except Exception:  # noqa: BLE001 - CDP 调用失败直接放弃本轮
            self.last_enter["reason"] = "click_error"
            self._log('[enter] phase=dispatch reason=click_error')
            return False
        self.last_enter['phase'] = 'window'
        self._log('[enter] 命中自检通过，已派发启动点击')
        # 0.1.19：点击后等待窗口从 60s 提到 180s（排队可能先不跳转），
        # 期间每 15s 打一行进度（handles 数），失败前 dump 现场（不猜）。
        deadline = time.monotonic() + max(timeout, 180)
        last_report = 0.0
        while time.monotonic() < deadline:
            if self._switch_to_game_window(handles_before):
                return True
            if self.login_block:
                return False
            if time.monotonic() - last_report >= 15:
                waited = int(time.monotonic() - (deadline - max(timeout, 180)))
                self._log("[enter] 等待游戏窗口…已 %ds，handles=%d（点击后未跳转，继续等）" % (
                    waited, len(self._safe_handles())))
                last_report = time.monotonic()
            time.sleep(1)
        # 失败前必须 dump 现场：同标签排队 / 弹层 / 未知，细分原因。
        # 页内排队 → 继续等窗口（_dump_window_failure 内部处理，窗口出现返回 True）。
        return self._dump_window_failure(handles_before)

    def _back_to_detail_page(self, detail_handle: str | None) -> tuple[bool, str | None]:
        """0.1.29 重排前回到 START 详情页（三级兜底）。

        0.1.28 缺陷（真机 21:10）：以 `_on_game_page()` 为导航前提，而云游戏排队页
        不是 /game/ 页 → 条件恒不成立 → 根本不导航；URL 又要求严格相等 →
        30 秒后必然失败并整轮判死（queue_requeue_failed）。

        0.1.29 三级：
        - 级 1：切回原窗口 → **无条件** driver.get(START_URL) → 等 readyState=complete
          且 **pathname 含 gamedetail/700724**（允许 query/hash 差异，不放宽到任意域）；
        - 级 2：原窗口不可用/导航失败 → switch_to.new_window('tab') 新开标签页打开
          START_URL，新句柄记为本轮详情句柄（selenium>=4.20 自带，不引入新依赖）；
        - 级 3：**不强制回页**，在当前窗口直接找「启动游戏」按钮（命中自检须通过）。

        返回 (成功, 失败原因枚举)；失败原因记固定枚举，不静默吞异常。
        """
        reason: str | None = None
        if detail_handle:
            try:
                self.driver.switch_to.window(detail_handle)
            except Exception:  # noqa: BLE001
                reason = 'requeue_back_switch_failed'
        if reason is None:
            try:
                self.driver.get(START_URL)
            except Exception:  # noqa: BLE001
                reason = 'requeue_back_nav_failed'
        if reason is None:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    if self.driver.execute_script("return document.readyState;") == "complete":
                        url = self.driver.current_url or ""
                        if 'gamedetail/700724' in url.split('?')[0].split('#')[0]:
                            return True, None
                        reason = 'requeue_back_not_detail'
                        break
                except Exception:  # noqa: BLE001
                    reason = 'requeue_back_probe_failed'
                    break
                time.sleep(0.5)
        # 级 2：新开标签页直接打开详情页。
        try:
            self.driver.switch_to.new_window('tab')
            self.driver.get(START_URL)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                try:
                    if self.driver.execute_script("return document.readyState;") == "complete":
                        url = self.driver.current_url or ""
                        if 'gamedetail/700724' in url.split('?')[0].split('#')[0]:
                            try:
                                self._detail_handle = self.driver.current_window_handle
                            except Exception:  # noqa: BLE001
                                pass
                            return True, None
                except Exception:  # noqa: BLE001
                    reason = 'requeue_back_newtab_probe_failed'
                    break
                time.sleep(0.5)
            else:
                reason = reason or 'requeue_back_newtab_not_detail'
        except Exception:  # noqa: BLE001
            reason = 'requeue_back_newtab_failed'
        return False, reason

    def _wait_ready(self, ready_timeout: int) -> tuple[str, dict[str, Any] | None]:
        """0.1.28：等画面就绪；返回 ('ready'|'stalled'|'blocked'|'timeout', queue)。

        停滞判据（架构师签署 + 真机补充事实 2026-12-25 18:00）：
        - 「位次不变」：连续 STALL_SAMPLES 次采样（每 30s）位次不变且仍 >1；
        - 「位次消失」：**曾经**取到过有效位次，随后连续 STALL_SAMPLES 次采样都取不到
          → 视为停滞（可重排）。真机事实：第 2 轮排队走到第 2 位后位次读不到，
          日志从「第 2 位」变成「未取到位次」，最终 queue_timeout 收场。
        - 「全程从未取到有效位次」（position 恒 null）→ **不得据此重排**，只能等上限
          （架构师明确要求，避免盲点「启动游戏」）。
        """
        self.last_enter = {"phase": "ready", "reason": "pending", "ok": False, "queue": None}
        queue: dict[str, Any] | None = None
        started = time.monotonic()
        deadline = started + ready_timeout
        last_report = 0.0
        last_position: int | None = None
        seen_valid_position = False
        stall_count = 0
        lost_count = 0
        # 0.1.29：采样节流——只有距上次有效采样 ≥ STALL_INTERVAL 才采样并累加计数；
        # 首次采样立即发生（不白等一轮）。
        last_sample: float | None = None
        while time.monotonic() < deadline:
            if not self._safe_page('ready_probe_failed'):
                # 被安全验证/异常阻断：原因已由 _safe_page 写入 last_enter，不得被超时覆盖。
                return 'blocked', queue
            if self._canvas_ready():
                self.last_enter.update(ok=True, reason="canvas_ready", queue=queue)
                self._log("[enter] 游戏画面就绪（video/canvas，等待 %ds）" % int(time.monotonic() - started))
                return 'ready', queue
            if self.login_block:
                self.last_enter['reason'] = self.login_block
                return 'blocked', queue
            now = time.monotonic()
            self.queue_waited_s = int(now - started)
            # 0.1.29：安全快检与画面就绪仍每轮都做；只有**位次采样**受 30s 节流。
            if last_sample is None or now - last_sample >= self.STALL_INTERVAL:
                last_sample = now
                q = self._queue_state()
                if self.login_block:
                    self.last_enter['reason'] = self.login_block
                    return 'blocked', queue
                if q is not None:
                    queue = q
                    self.last_enter["queue"] = q
                    pos = q.get('position')
                    self.queue_position = pos
                    if pos is not None:
                        seen_valid_position = True
                        lost_count = 0
                        if pos == last_position:
                            stall_count += 1
                        else:
                            stall_count = 0
                        last_position = pos
                        if (seen_valid_position and pos > 1
                                and stall_count >= self.STALL_SAMPLES):
                            self.queue_stalled = True
                            self._log(
                                "[enter] 排队位次停滞：第 %d 位，连续 %d 次采样未变（间隔 %ds，累计 %ds）"
                                % (pos, stall_count, self.STALL_INTERVAL,
                                   stall_count * self.STALL_INTERVAL))
                            self._notify_progress()
                            return 'stalled', queue
                    else:
                        # 位次消失：曾取到过 → 连续 N 次取不到算停滞；从未取到过 → 不算。
                        if seen_valid_position:
                            lost_count += 1
                            if lost_count >= self.STALL_SAMPLES:
                                self.queue_stalled = True
                                self._log(
                                    "[enter] 排队位次消失：曾取到过有效位次，连续 %d 次取不到，"
                                    "视为停滞（间隔 %ds，累计 %ds）"
                                    % (lost_count, self.STALL_INTERVAL,
                                       lost_count * self.STALL_INTERVAL))
                                self._notify_progress()
                                return 'stalled', queue
                        else:
                            lost_count = 0
            if now - last_report >= 30:
                waited = int(now - started)
                pos = (queue or {}).get("position")
                if pos is not None:
                    self._log("[enter] 排队中：第 %d 位（已等待 %ds）" % (pos, waited))
                elif queue:
                    self._log("[enter] 排队中（未取到位次，已等待 %ds）" % waited)
                last_report = now
                self._notify_progress()
            time.sleep(1)
        self._notify_progress()
        return 'timeout', queue

    def _ensure_detail_page(self) -> bool:
        """0.1.18：登录放行后确保当前在游戏详情页（登录可能重渲染/跳到 home）。"""
        try:
            url = self.driver.current_url or ""
        except Exception:  # noqa: BLE001
            return False
        if url.split('?')[0].split('#')[0] == START_URL:
            return True
        self._log("[enter] 登录后不在游戏详情页，返回 START 详情页")
        try:
            self.driver.get(START_URL)
        except Exception:  # noqa: BLE001
            return False
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if self.driver.execute_script("return document.readyState;") == "complete":
                    return self.driver.current_url.split('?')[0].split('#')[0] == START_URL
            except Exception:  # noqa: BLE001
                return False
            time.sleep(0.5)
        return False

    def _poll_enter_button(self, timeout: int) -> list[int] | None:
        """0.1.18：按钮定位加重试——每秒轮询至 timeout（SPA 登录后重渲染晚，
        fast-fail 一次都不等 → no_button 假阴性，真机 15:41/15:49 复现）。"""
        self._enter_polls = 0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._enter_polls += 1
            rect = self._evaluate_rect(self.ENTER_BUTTON_JS)
            if rect is not None or self.login_block:
                return rect
            if self._enter_polls % 5 == 1:  # 每 5 次（~5s）记一行，不刷屏
                self._log("[enter] 等待「启动游戏」按钮…（第 %d 次）" % self._enter_polls)
            time.sleep(1)
        return None

    def _dump_window_failure(self, handles_before: set[str]) -> bool:
        """同标签排队才继续等；页面原文和 URL 不进入诊断。"""
        diag = self._evaluate(self.WINDOW_DUMP_JS)
        if diag == 'security_check':
            self.login_block = self.last_enter['reason'] = 'security_check'
            return False
        if not isinstance(diag, dict) or type(diag.get('modals')) is not int:
            self.last_enter['reason'] = 'window_probe_failed'
            return False
        ready = diag.get('ready')
        self._log('[enter] start=%s ready=%s handles=%d modals=%d' % (
            diag.get('start') is True, ready if ready in ('loading','interactive','complete') else '?',
            len(self._safe_handles()), diag['modals']))
        if diag.get('queued') is True:
            self.last_enter["reason"] = "queued_in_page"
            self._log('[enter] 按同标签排队继续等窗口')
            return self._wait_window_extended(handles_before)
        self.last_enter['reason'] = 'no_window_with_modal' if diag['modals'] else 'no_window_unknown'
        return False

    def _wait_window_extended(self, handles_before: set[str]) -> bool:
        """同标签页内排队时继续等窗口（到 ready_timeout）；窗口出现返回 True。"""
        deadline = time.monotonic() + 1800
        last_report = 0.0
        while time.monotonic() < deadline:
            if self._switch_to_game_window(handles_before):
                return True
            if self.login_block:
                return False
            if time.monotonic() - last_report >= 30:
                waited = int(time.monotonic() - (deadline - 1800))
                self._log("[enter] 页内排队等待窗口…已 %ds，handles=%d" % (waited, len(self._safe_handles())))
                last_report = time.monotonic()
            time.sleep(1)
        if not self._safe_page('window_probe_failed'):
            return False
        self.last_enter["reason"] = "queue_timeout"
        self._log("[enter] 页内排队超时（1800s 未开窗口）")
        return False

    def _on_game_page(self) -> bool:
        """当前窗口是否已是 /game/ 游戏页（进游戏页判据，兼容同标签跳转）。"""
        if not self.driver:
            return False
        try:
            return (self.driver.current_url or '').split('?')[0].split('#')[0] == GAME_ENTRY_URL
        except Exception:  # noqa: BLE001 - 取 URL 失败按未进游戏处理
            return False

    def _safe_handles(self) -> list[str]:
        if not self.driver:
            return []
        try:
            return list(self.driver.window_handles)
        except Exception:  # noqa: BLE001
            return []

    def _dispatch_click(self, x: int, y: int) -> None:
        """CDP 真实鼠标事件（与 StartCloudExecutor.click 同款）打在视口坐标。

        0.1.16 用 JS .click() 不触发跳转（真机实证）；真实 mousePressed/mouseReleased
        会开新 tab 进游戏（真机实证，同一浏览器同一坐标）。
        """
        for kind in ("mousePressed", "mouseReleased"):
            self.driver.execute_cdp_cmd("Input.dispatchMouseEvent", {
                "type": kind,
                "x": int(x),
                "y": int(y),
                "button": "left",
                "clickCount": 1,
            })

    def _hit_test(self, x: int, y: int) -> dict[str, Any] | None:
        """elementFromPoint 命中自检：确认 (x, y) 落在「启动游戏」按钮或其子节点上。

        返回 {"hit": "button", ...} 表示命中按钮；{"hit": "other", ...} 表示被遮罩/其它元素
        挡住；None 表示求值失败（停止点击，报 hit_probe_failed）。
        """
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(self.HIT_TEST_JS, int(x), int(y))
        except Exception:  # noqa: BLE001 - 求值失败按未命中处理
            return None
        if isinstance(value, dict) and value.get("hit"):
            return value
        return None

    def _switch_to_game_window(self, handles_before: set[str]) -> bool:
        """进游戏页判定：以 URL 含 /game/ 为主，handle 差集为辅。

        - 同标签跳转（当前窗口 URL 已变 /game/）→ True（不切窗口）；
        - 新开 tab：只在 handle 差集里找 URL 含 /game/ 的新窗口并切过去；
          切过去后不再回旧窗口（后续 content_rect/frame_provider 都取新窗口）。
        """
        if not self._safe_page('window_probe_failed'):
            return False
        if self._on_game_page():
            return True
        handles = self._safe_handles()
        if not handles:
            self.login_block = self.last_enter['reason'] = 'window_probe_failed'
            return False
        try:
            original = getattr(self.driver, 'current_window_handle', None)
        except Exception:  # noqa: BLE001
            self.login_block = 'window_probe_failed'
            if self.last_enter is not None:
                self.last_enter['reason'] = self.login_block
            return False
        for h in handles:
            if h in handles_before:
                continue
            try:
                self.driver.switch_to.window(h)
            except Exception:  # noqa: BLE001
                self.login_block = self.last_enter['reason'] = 'window_probe_failed'
                return False
            if not self._safe_page('window_probe_failed'):
                return False
            if self._on_game_page():
                self._log('[enter] 已切到游戏窗口（新 tab）')
                return True
            # 空白页加载期间仍回到详情页检查安全提示，避免旧窗口被漏检。
            if original is not None:
                try:
                    self.driver.switch_to.window(original)
                except Exception:  # noqa: BLE001
                    self.login_block = self.last_enter['reason'] = 'window_probe_failed'
                    return False
                if not self._safe_page('window_probe_failed'):
                    return False
        return False

    def _queue_state(self) -> dict[str, Any] | None:
        """排队状态：无排队/等候文案返回 None；有则带 position（第 N 位，可能为 null）。"""
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(self.QUEUE_TEXT_JS)
        except Exception:  # noqa: BLE001
            self.login_block = 'ready_probe_failed'
            return None
        if value == 'security_check':
            self.login_block = 'security_check'
            return None
        if isinstance(value, dict) and value.get("queued"):
            pos = value.get('position')
            return {'position': pos if type(pos) is int and pos >= 0 else None}
        return None

    def _canvas_ready(self) -> bool:
        """画面就绪判定：只在 /game/ 窗口有效（0.1.17 消灭详情页 canvas 假阳性）。

        详情页自带 canvas（横幅/预览），0.1.16 在此直接返回 True → 假成功；
        本版先断言当前窗口 URL 含 /game/，再要求 video.videoWidth>0 或 canvas 尺寸>0。
        """
        if not self.driver:
            return False
        if not self._on_game_page():
            return False
        try:
            state = self.driver.execute_script(self.CANVAS_READY_JS)
        except Exception:  # noqa: BLE001
            state = None
        if state == 'security_check':
            self.login_block = 'security_check'
        elif state is not True and state is not False:
            self.login_block = 'ready_probe_failed'
        return state is True

    # ---- 登录态持久化（profile 复用 s2-webpc-6 思路） ----

    def save_cookies(self) -> bool:
        if not self.driver:
            return False
        try:
            raw = json.dumps(self.driver.get_cookies(), ensure_ascii=False)
            self.profile_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(self.profile_dir, 0o700)
            (self.profile_dir / "start-cookies.json").write_text(raw, encoding="utf-8")
            os.chmod(self.profile_dir / "start-cookies.json", 0o600)
            return True
        except Exception:  # noqa: BLE001
            return False

    def load_cookies(self) -> bool:
        if not self.driver:
            return False
        path = self.profile_dir / "start-cookies.json"
        if not path.is_file():
            return False
        try:
            for cookie in json.loads(path.read_text(encoding="utf-8")):
                try:
                    self.driver.add_cookie(cookie)
                except Exception:  # noqa: BLE001 - 无效 cookie 跳过
                    pass
            return True
        except Exception:  # noqa: BLE001
            return False

    # ---- 工具 ----

    def _evaluate(self, js: str, *args: object) -> object:
        """原始求值（返回列表/字典/纯值）；异常返回 None。"""
        if not self.driver:
            return None
        try:
            return self.driver.execute_script(js, *args)
        except Exception:  # noqa: BLE001
            return None

    def _evaluate_bool(self, js: str) -> bool:
        if not self.driver:
            return False
        try:
            return bool(self.driver.execute_script(js))
        except Exception:  # noqa: BLE001
            return False

    _TARGET_FAILURES = ('security_check', 'login_unconfirmed', 'blocked_by_overlay',
                        'wrong_detail_page', 'ambiguous_button', 'untrusted_button')

    def _evaluate_rect(self, js: str) -> list[int] | None:
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(js)
        except Exception:  # noqa: BLE001
            if js == self.ENTER_BUTTON_JS:
                self.login_block = 'button_probe_failed'
            return None
        if value in self._TARGET_FAILURES:
            self.login_block = value
            return None
        if (isinstance(value, list) and len(value) == 4 and all(type(v) is int for v in value)
                and min(value[2:]) > 0):
            return value
        if js == self.ENTER_BUTTON_JS and value is not None:
            self.login_block = 'button_probe_failed'
        return None

    def _dump_page_diagnostics(self) -> None:
        """仅记录域名白名单与计数。"""
        value = self._evaluate(self.PAGE_DIAG_JS)
        if not isinstance(value, dict):
            self._log("[login] 页面诊断：求值失败（浏览器可能无响应）")
            return
        buttons, frames = value.get('buttons'), value.get('frames')
        self._log('[login] 页面诊断: host=%s 按钮候选=%d iframe=%d' % (
            'start.qq.com' if value.get('start') is True else 'unknown',
            buttons if type(buttons) is int else -1, frames if type(frames) is int else -1))
