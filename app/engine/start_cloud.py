"""火影 START 云游戏协议层（L1 批 1，适配自基座壳壳引擎框架，只借机制不抄绕过逻辑）。

把上游游戏云游戏协议层（上游 module/game/cloud.py 的 CloudGameController）换成火影 START：

- 游戏入口：START 网页版 webpc `game_id=700724`（start.qq.com/webgame/gamedetail/700724）；
- 登录：START 登录弹层 `.login-btn` → QQ OAuth graph.qq.com iframe（旧 spike qrrefresh_probe
  已验证的路径）→ 二维码只写 **DATA/private/（0700）**（panel.py 已改读 private，取证红线）；
- 扫码人工完成：只出码 + 轮询登录态，不自动登录、不点确认；
- 进游戏：登录后点「启动游戏」→ 新窗口 video/canvas（start.qq.com/game/arm-game/）；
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
        # 诊断日志：每行带时间戳，只记步骤/存在性/域名（G4 红线：不记 URL/token/码值）
        self._log = log or (lambda msg: print(
            "[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True))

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
        except Exception as exc:
            raise RuntimeError(
                f"浏览器启动失败（chromedriver={driver_path or '<selenium-manager>'}）：{type(exc).__name__}: {exc}"
            ) from exc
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
        self._launched = False
        try:
            self.launch(headless=headless)
            self._log("[login] 浏览器已重启（CDP 端口 %d）" % self.debug_port)
            return True
        except Exception as exc:  # noqa: BLE001
            self._log("[login] 浏览器重启失败：%s" % exc)
            return False

    # ---- 登录与二维码 ----

    LOGIN_BUTTON_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  const sel=['#start-login-box .login-btn','.login-btn','button.login-btn','a.login-btn',
             '[class*=login][class*=btn]','[class*=avatar][class*=login]'];
  for (const q of sel){ const el=document.querySelector(q); if(el && vis(el)){ const r=el.getBoundingClientRect();
    return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; } }
  const all=Array.from(document.querySelectorAll('button,a,div[role=button],span,img')).filter(vis);
  for (const el of all){ const t=(el.innerText||el.alt||'').trim();
    if (/登录|扫码登录|点击登录/.test(t) && t.length<24){ const r=el.getBoundingClientRect();
      return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; } }
  return null; })()
"""

    QR_IFRAME_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  const hosts=[];
  for (const f of Array.from(document.querySelectorAll('iframe')).filter(vis)){
    try { const h=new URL(f.src).hostname; hosts.push(h);
      if (h.includes('graph.qq.com') || h.includes('xui.ptlogin2.qq.com')
          || h.includes('ssl.ptlogin2.qq.com') || h.includes('qr.qq.com')){
        const r=f.getBoundingClientRect(); return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; } }
    catch { /* 跨域 src */ } } if (hosts.length){ return {hosts: hosts}; } return null; })()
"""

    LOGIN_OK_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  const btn=document.querySelector('#start-login-box .login-btn,.login-btn');
  if (btn && vis(btn)) return false;
  return !!document.querySelector('.user-nick,.nick-name,[class*=user][class*=name]'); })()
"""

    # 0.1.14：在 OAuth iframe 内定位二维码元素本身（QR <img>/<canvas>），
    # 只裁码区域——整块 iframe 是 QQ 授权确认页（含文案），观感=「网页展示错误」（真机 OCR 实证）。
    # 元素坐标相对 iframe 视口，由 _qr_element_rect 叠加 iframe 主页面偏移。
    QR_ELEMENT_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  if (s.display==='none' || r.width<=0 || r.height<=0) return false;
  if (e.tagName==='IMG' && !(e.complete && e.naturalWidth>0)) return false;  // 0.1.14：等码图加载完成，防裁白图
  return true; }
  const sel=['#qrlogin_img','img.qrImg','img[src*="ptqrshow"]','img[src*="qr"]','img[class*="qr"]',
             'canvas','#qrcode','.qrcode','[class*="qrcode"] img'];
  for (const q of sel){ const el=document.querySelector(q);
    if (el && vis(el)){ const r=el.getBoundingClientRect();
      if (r.width>=80 && r.height>=80){ return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; } } }
  const cands=[];
  for (const el of Array.from(document.querySelectorAll('img,canvas,#qr_area,[class*=qr]')).filter(vis)){
    const r=el.getBoundingClientRect();
    if (r.width>=60 && r.height>=60){ cands.push([Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]); }
    if (cands.length>=6) break;
  }
  return {candidates: cands}; })()
"""

    # 0.1.13：连续未命中登录按钮后 dump 页面现状（红线：URL 只记 host+path 不记 query/token，
    # 按钮只记短文本、域名可记——供真机校准选择器）。
    PAGE_DIAG_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  const out={title:(document.title||'').slice(0,80)};
  try{ const u=new URL(location.href); out.host=u.hostname; out.path=u.pathname; }catch(e){ out.host=''; out.path=''; }
  const btns=[];
  for (const el of Array.from(document.querySelectorAll('button,a,div[role=button],span,[class*=btn]')).filter(vis)){
    const t=(el.innerText||el.alt||'').trim();
    if(t && t.length<24 && !btns.includes(t)) btns.push(t);
    if(btns.length>=12) break;
  }
  out.buttons=btns;
  const hosts=[];
  for (const f of Array.from(document.querySelectorAll('iframe')).filter(vis)){
    try{ hosts.push(new URL(f.src).hostname); }catch(e){}
  }
  out.iframe_hosts=hosts.slice(0,8);
  return out; })()
"""

    def ensure_login_dialog(self) -> bool:
        """打开 START 登录弹层（幂等：OAuth iframe 已开不重开、不重刷日志）。

        0.1.14 稳定化：登录闸每 2 秒轮询本方法，若不幂等则每轮都点登录、
        弹层每 2 秒重开、二维码每 2 秒刷新——用户无法稳定扫码（真机 20:39 实证）。
        """
        if self._evaluate_bool(self.LOGIN_OK_JS):
            self._login_miss = 0
            self._log("[login] 已登录（无需弹层）")
            return False
        if self._dialog_open():
            return True  # 已开：不重开、不刷「点击/裁剪」日志（幂等）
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
        self._log("[login] 找到登录按钮 rect=[%d,%d,%d,%d]，点击" % (x, y, w, h))
        self.driver.execute_script(
            "document.elementFromPoint(arguments[0],arguments[1]).click();", x + w // 2, y + h // 2
        )
        # 点击后等 OAuth iframe 出现（至多 ~8s），让 extract_qr 能命中
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            found = self._evaluate_rect(self.QR_IFRAME_JS)
            if isinstance(found, list) and len(found) == 4:
                self._log("[login] 登录弹层已开（iframe rect=[%d,%d,%d,%d]）" % tuple(found))
                return True
            time.sleep(0.5)
        self._log("[login] 点击后 8s 未见 OAuth iframe")
        return True

    def _dialog_open(self) -> bool:
        """OAuth iframe 是否已开（幂等判定：QR_IFRAME_JS 命中 4 元 rect 即已开）。"""
        found = self._evaluate(self.QR_IFRAME_JS)
        return isinstance(found, list) and len(found) == 4

    def extract_qr(self) -> bytes | None:
        """从 QQ OAuth iframe 截取二维码 PNG（元素级：只裁二维码元素区域）。

        0.1.14：iframe 整块是 QQ 授权确认页（含权限文案），观感=「网页展示错误」；
        改为进 iframe 定位二维码元素本身（QR img/canvas），叠加 iframe 主页面偏移后
        只对码区域裁剪。元素未命中 → 回退 iframe 整块（保底出图）+ 候选诊断。
        """
        value = self._evaluate(self.QR_IFRAME_JS)
        if isinstance(value, dict) and "hosts" in value:
            hosts = value.get("hosts") or []
            self._log("[qr] 有 %d 个可见 iframe（host: %s），未命中 QQ OAuth host" % (
                len(hosts), ",".join(str(h) for h in hosts[:6])))
            return None
        if not isinstance(value, list) or len(value) != 4:
            self._log("[qr] 无 OAuth iframe（等待登录弹层…）")
            return None
        if not self.driver:
            return None
        ix, iy, iw, ih = (int(v) for v in value)
        self._log("[qr] OAuth iframe rect=[%d,%d,%d,%d]" % (ix, iy, iw, ih))
        elem = self._qr_element_rect(ix, iy)
        if elem is not None:
            x, y, w, h = elem
            self._log("[qr] 二维码元素 rect=[%d,%d,%d,%d]（元素级）" % (x, y, w, h))
        else:
            x, y, w, h = ix, iy, iw, ih
            self._log("[qr] 二维码元素未命中，回退 iframe 整块 rect=[%d,%d,%d,%d]" % (x, y, w, h))
        try:
            shot = self.driver.get_screenshot_as_png()
        except Exception as exc:  # noqa: BLE001 - 截图失败返回 None，由调用方等待重试
            self._log("[qr] 截图失败：%s" % type(exc).__name__)
            return None
        png = self._crop_png(shot, x, y, w, h)
        self._log("[qr] 裁剪后 %d 字节（原图 %d）" % (len(png), len(shot)))
        return png

    def _qr_element_rect(self, iframe_x: int, iframe_y: int) -> tuple[int, int, int, int] | None:
        """进 OAuth iframe 定位二维码元素，返回主页面坐标系下的裁剪 rect。

        真机 DOM（20:52 诊断）：graph.qq.com/oauth2.0/authorize 授权页内还有一层嵌套
        iframe（xui.ptlogin2.qq.com/cgi-bin/xlogin），二维码元素是其中的
        IMG#qrlogin_img（87x87，src=ptqrshow）。坐标需逐层叠加偏移：
        iframe_xy（主页面）→ xui iframe 在授权页内 rect → QR 元素在 xui 内 rect。
        失败/未命中返回 None。
        """
        if not self.driver:
            return None
        try:
            frames = self.driver.find_elements("tag name", "iframe")
            target = None
            for f in frames:
                try:
                    src = f.get_attribute("src") or ""
                except Exception:  # noqa: BLE001
                    src = ""
                if any(h in src for h in (
                        "graph.qq.com", "xui.ptlogin2.qq.com",
                        "ssl.ptlogin2.qq.com", "qr.qq.com")):
                    target = f
                    break
            if target is None:
                self._log("[qr] 未找到 QQ OAuth iframe 元素（切 frame 失败，回退整块）")
                return None
            offset_x, offset_y = iframe_x, iframe_y
            self.driver.switch_to.frame(target)
            try:
                # 授权页内嵌套的 QQ 登录 iframe（xui/ssl.ptlogin2 或 qr.qq.com）→ 叠加其偏移
                inner = self.driver.find_elements("tag name", "iframe")
                inner_target = None
                for g in inner:
                    try:
                        gsrc = g.get_attribute("src") or ""
                    except Exception:  # noqa: BLE001
                        gsrc = ""
                    if any(h in gsrc for h in (
                            "xui.ptlogin2.qq.com", "ssl.ptlogin2.qq.com", "qr.qq.com")):
                        inner_target = g
                        break
                if inner_target is not None:
                    inner_rect = self.driver.execute_script(
                        "const r=arguments[0].getBoundingClientRect();"
                        "return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)];",
                        inner_target,
                    )
                    if isinstance(inner_rect, list) and len(inner_rect) == 4:
                        offset_x += int(inner_rect[0])
                        offset_y += int(inner_rect[1])
                    self.driver.switch_to.frame(inner_target)
                value = self.driver.execute_script(self.QR_ELEMENT_JS)
            finally:
                for _ in range(3):  # 逐层退出回主文档
                    try:
                        self.driver.switch_to.default_content()
                        break
                    except Exception:  # noqa: BLE001
                        pass
        except Exception as exc:  # noqa: BLE001 - 切 frame/求值失败回退整块
            self._log("[qr] 元素级提取异常：%s（回退 iframe 整块）" % type(exc).__name__)
            return None
        if isinstance(value, list) and len(value) == 4:
            ex, ey, ew, eh = (int(v) for v in value)
            return offset_x + ex, offset_y + ey, ew, eh
        if isinstance(value, dict) and value.get("candidates"):
            cands = value["candidates"]
            self._log("[qr] 二维码元素未命中，可见 img/canvas 候选=%s" % ",".join(
                "[%d,%d,%d,%d]" % tuple(int(c) for c in cand) for cand in cands[:4]))
        return None

    def save_qr(self, png: bytes) -> None:
        """二维码只写 private/（0700）；绝不写 LOGS/（取证红线）。"""
        self.qr_file.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.qr_file.parent, 0o700)
        self.qr_file.write_bytes(png)
        os.chmod(self.qr_file, 0o600)
        self._log("[qr] 二维码已生成 → %s（等待人工扫码）" % self.qr_file)

    def login_ok(self) -> bool:
        return self._evaluate_bool(self.LOGIN_OK_JS)

    # ---- 进游戏 ----

    def enter_game(self, timeout: int = 60) -> bool:
        """登录后点「启动游戏」，切到新窗口并等 video/canvas 就绪。"""
        if not self.driver:
            return False
        try:
            self.driver.execute_script(
                "return (() => { const b=[...document.querySelectorAll('button,a,div[role=button]')]"
                ".find(e => /启动游戏|进入游戏/.test((e.innerText||'').trim()) && (e.innerText||'').trim().length<12);"
                " if (b) b.click(); return !!b; })()"
            )
        except Exception:  # noqa: BLE001
            return False
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if len(self.driver.window_handles) >= 2:
                self.driver.switch_to.window(self.driver.window_handles[-1])
                break
            time.sleep(1)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._canvas_ready():
                return True
            time.sleep(1)
        return False

    def _canvas_ready(self) -> bool:
        if not self.driver:
            return False
        try:
            return bool(self.driver.execute_script(
                "return (() => { const v=document.querySelector('video'),c=document.querySelector('canvas');"
                " return !!(v && v.videoWidth>0) || !!(c && c.width>0); })()"
            ))
        except Exception:  # noqa: BLE001
            return False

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

    def _evaluate(self, js: str) -> object:
        """原始求值（返回列表/字典/纯值）；异常返回 None。"""
        if not self.driver:
            return None
        try:
            return self.driver.execute_script(js)
        except Exception:  # noqa: BLE001
            return None

    def _evaluate_bool(self, js: str) -> bool:
        if not self.driver:
            return False
        try:
            return bool(self.driver.execute_script(js))
        except Exception:  # noqa: BLE001
            return False

    def _evaluate_rect(self, js: str) -> list[int] | None:
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(js)
        except Exception:  # noqa: BLE001
            return None
        if isinstance(value, list) and len(value) == 4:
            return [int(v) for v in value]
        return None

    def _dump_page_diagnostics(self) -> None:
        """连续未命中登录按钮后 dump 页面现状（红线内：只记域名/文本/存在性）。"""
        value = self._evaluate(self.PAGE_DIAG_JS)
        if not isinstance(value, dict):
            self._log("[login] 页面诊断：求值失败（浏览器可能无响应）")
            return
        title = str(value.get("title") or "?").strip() or "?"
        host = str(value.get("host") or "?").strip() or "?"
        path = str(value.get("path") or "").strip()
        buttons = value.get("buttons") or []
        hosts = value.get("iframe_hosts") or []
        self._log("[login] 页面诊断: title=%s url=%s%s 可见按钮候选=[%s] iframe_hosts=[%s]" % (
            title, host, path,
            ",".join(str(b) for b in buttons[:8]),
            ",".join(str(h) for h in hosts[:8]),
        ))

    @staticmethod
    def _crop_png(png: bytes, x: int, y: int, w: int, h: int) -> bytes:
        """裁剪整页截图到二维码区域（Pillow 可选；无 Pillow 时整图返回）。"""
        if w <= 0 or h <= 0:
            return png
        try:
            from PIL import Image
            from io import BytesIO

            image = Image.open(BytesIO(png))
            image = image.crop((x, y, x + w, y + h))
            out = BytesIO()
            image.save(out, format="PNG")
            return out.getvalue()
        except Exception:  # noqa: BLE001 - 无 Pillow 退整图，真机可装
            return png
