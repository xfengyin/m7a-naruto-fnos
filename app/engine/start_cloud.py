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

    def close_login_dialog(self) -> bool:
        """关闭 START 登录弹层（ESC → 关闭按钮 → 移除 OAuth iframe），并验证无残留。

        0.1.19 必修根因（真机 2026-12-19 00:00 连跑 3 次全挂）：
        ensure_start_login 在有会话 cookie 时仍先点「登录」按钮把弹层+全屏遮罩打开，
        随后 login_ok() 变 true 就返回——弹层没关，enter_game 点「启动游戏」打在遮罩上
        → no_game_window。本方法在登录闸放行前调用，弹层必须清掉再返回：
        ESC → 关闭按钮 → 移除 OAuth iframe，最后确认 _dialog_open() 为 False。
        """
        if not self.driver:
            return False
        if not self._dialog_open():
            self._log("[login] 弹层未开，无需关闭")
            return True
        # 1) ESC（QQ OAuth 弹层一般支持 Esc 关闭）
        try:
            for kind in ("keyDown", "keyUp"):
                self.driver.execute_cdp_cmd("Input.dispatchKeyEvent", {
                    "type": kind, "code": "Escape", "key": "Escape",
                    "windowsVirtualKeyCode": 27, "nativeVirtualKeyCode": 27,
                })
            time.sleep(0.5)
            if not self._dialog_open():
                self._log("[login] 登录弹层已关闭（ESC）")
                return True
        except Exception:  # noqa: BLE001 - ESC 失败换关闭按钮
            pass
        # 2) 关闭按钮
        try:
            if self._evaluate_bool(self.CLOSE_DIALOG_BTN_JS):
                time.sleep(0.5)
                if not self._dialog_open():
                    self._log("[login] 登录弹层已关闭（关闭按钮）")
                    return True
        except Exception:  # noqa: BLE001
            pass
        # 3) 最后手段：移除 OAuth iframe（遮罩若仍在，由 enter_game 命中自检兜底）
        try:
            self.driver.execute_script(
                "return (() => { let n=0; for (const f of Array.from(document.querySelectorAll('iframe'))){"
                " try { const h=new URL(f.src).hostname;"
                " if (h.includes('graph.qq.com')||h.includes('ptlogin2.qq.com')||h.includes('qr.qq.com')){"
                " f.remove(); n++; } } catch(e){} } return n; })()"
            )
            time.sleep(0.3)
        except Exception:  # noqa: BLE001
            pass
        if not self._dialog_open():
            self._log("[login] 登录弹层已关闭（移除 OAuth iframe）")
            return True
        self._log("[login] 弹层关闭失败：OAuth iframe 仍存在")
        return False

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

    # 0.1.17：「启动游戏」按钮定位（滚动到可见后取视口 rect）。
    # JS .click() 在 START 实测不触发跳转（0.1.16 假成功根因 1），只用来定位/滚动，
    # 实际点击走 CDP Input.dispatchMouseEvent（与 StartCloudExecutor.click 同款）。
    # 0.1.18：真机 DOM 实证——按钮是 DIV（launch-box/launch-btn-container-label 等，
    # 无 role=button），文本在最内层 DIV（launch-btn-text，88×30）；旧选择器
    # button/a/div[role=button]/span/img 不覆盖 → no_button。改遍历 body * 按文本匹配，
    # 取最小面积命中元素（内层文本节点），避免命中含「不消耗云游戏时长 启动游戏」的外层。
    ENTER_BUTTON_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const hits=[];
  for (const el of Array.from(document.querySelectorAll('body *')).filter(vis)){
    const t=(el.innerText||el.alt||'').trim();
    if (/启动游戏|进入游戏|开始游戏/.test(t) && t.length<12){
      const r=el.getBoundingClientRect();
      hits.push({el: el, area: r.width*r.height, x:Math.floor(r.x), y:Math.floor(r.y),
                 w:Math.ceil(r.width), h:Math.ceil(r.height)});
    }
  }
  if(!hits.length) return null;
  hits.sort((a,b)=>a.area-b.area);  // 最小面积 = 最内层文本节点（launch-btn-text）
  const b=hits[0];
  b.el.scrollIntoView({block:'center', inline:'center'});
  const r=b.el.getBoundingClientRect();
  return [Math.floor(r.x),Math.floor(r.y),Math.ceil(r.width),Math.ceil(r.height)]; })()
"""

    # 0.1.18：按钮未命中时的页面诊断——URL + 前 5 个可见候选文案（截断 20 字），
    # 区分「页面没渲染完（SPA 登录后重渲染晚）」与「选择器不对（文案不同）」。
    ENTER_DIAG_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const out={url:(location.href||'').slice(0,120), ready:document.readyState};
  const cands=[];
  for (const el of Array.from(document.querySelectorAll('body *')).filter(vis)){
    const t=(el.innerText||el.alt||'').trim().replace(/\s+/g,' ');
    if (t && t.length<24 && !cands.includes(t)) cands.push(t.slice(0,20));
    if (cands.length>=5) break;
  }
  out.candidates=cands;
  return out; })()
"""

    # 0.1.19：点击启动后无新窗口时的现场 dump——URL 域名、readyState、可见弹层/对话框文案
    # （前 5 条各截 40 字）、排队/等待关键词命中；不记 URL 参数/token/账号（红线）。
    WINDOW_DUMP_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && s.visibility!=='hidden' && r.width>0 && r.height>0; }
  const out={ready:document.readyState};
  try{ const u=new URL(location.href); out.host=u.hostname; out.path=u.pathname; }catch(e){ out.host='?'; out.path=''; }
  const modals=[];
  const sel=['[role=dialog]','.modal','.dialog','[class*=modal]','[class*=dialog]','.toast','[class*=popup]','[class*=tip]'];
  for (const q of sel){
    for (const el of Array.from(document.querySelectorAll(q)).filter(vis)){
      const t=(el.innerText||'').trim().replace(/\s+/g,' ').slice(0,40);
      if (t && !modals.includes(t)) modals.push(t);
      if (modals.length>=5) break;
    }
    if (modals.length>=5) break;
  }
  out.modals=modals;
  const text=(document.body&&document.body.innerText||'').replace(/\s+/g,' ');
  const kw=['排队','等候','正在','加载','维护','时长','次数','人满','稍后','繁忙','挤','失败'];
  out.keywords=kw.filter(k=>text.includes(k));
  return out; })()
"""

    # 0.1.17：排队识别（游戏页排队时没有 video/canvas，文案含「排队/等候/当前玩家」）。
    # 兼容同源 iframe（arm-game 可能用 iframe 承载游戏/排队内容）；跨域 iframe 静默跳过。
    QUEUE_TEXT_JS = r"""
return (() => { let t=(document.body&&document.body.innerText||'').replace(/\s+/g,' ');
  for (const f of Array.from(document.querySelectorAll('iframe'))) {
    try { if (f.contentDocument && f.contentDocument.body) {
      t += ' ' + (f.contentDocument.body.innerText||'').replace(/\s+/g,' '); } } catch(e) {} }
  if (!/排队|等候|当前玩家/.test(t)) return null;
  const m=t.match(/第\s*(\d+)\s*位/);
  return { queued:true, position:m?parseInt(m[1],10):null, sample:t.slice(0,160) }; })()
"""

    # 0.1.17：画面就绪收紧——video.videoWidth>0 或 canvas 尺寸>0（含同源 iframe）。
    # 与 _canvas_ready() 的 /game/ URL 门联合用，消灭详情页 canvas 假阳性。
    CANVAS_READY_JS = r"""
return (() => { function readyIn(d){ const v=d.querySelector('video'),c=d.querySelector('canvas');
  return (v && v.videoWidth>0 && v.videoHeight>0) || (c && c.width>0 && c.height>0); }
  if (readyIn(document)) return true;
  for (const f of Array.from(document.querySelectorAll('iframe'))) {
    try { if (f.contentDocument && readyIn(f.contentDocument)) return true; } catch(e) {} }
  return false; })()
"""

    # 0.1.19：点「启动游戏」前的命中自检——elementFromPoint 确认坐标落在按钮（或其子节点）上，
    # 不是登录弹层的全屏遮罩（真机 2026-12-19 00:00 连跑 3 次：登录弹层没关就去点按钮 →
    # 点击打在遮罩上 → 60s no_game_window，稳定复现）。向上找祖先按钮文本，找不到即非按钮。
    HIT_TEST_JS = r"""
return (() => { const el=document.elementFromPoint(arguments[0],arguments[1]);
  if(!el) return null;
  let n=el, depth=0;
  while (n && n!==document.body && depth<8){
    const t=(n.innerText||(n.getAttribute&&n.getAttribute('aria-label'))||'').trim();
    if (/启动游戏|进入游戏|开始游戏/.test(t) && t.length<12) return {hit:'button', tag:n.tagName||''};
    n=n.parentElement; depth++;
  }
  const cls=(el.className&&el.className.toString?el.className.toString():'');
  return {hit:'other', tag:el.tagName||'', cls:String(cls).slice(0,40)}; })()
"""

    # 0.1.19：登录弹层关闭——优先 ESC（QQ OAuth 弹层一般支持），其次找关闭按钮。
    CLOSE_DIALOG_BTN_JS = r"""
return (() => { function vis(e){ if(!e) return false; const s=getComputedStyle(e), r=e.getBoundingClientRect();
  return s.display!=='none' && r.width>0 && r.height>0; }
  const sel=['.el-dialog__headerbtn','[class*=dialog][class*=close]','[class*=close-btn]',
             '[class*=icon-close]','button[aria-label*="关闭"]','[class*=modal][class*=close]'];
  for (const q of sel){ const el=document.querySelector(q);
    if (el && vis(el)){ el.click(); return true; } }
  const all=Array.from(document.querySelectorAll('button,a,div[role=button]')).filter(vis);
  for (const el of all){ const t=(el.getAttribute('aria-label')||el.innerText||'').trim();
    if (/关闭|取消|Close/.test(t) && t.length<10){ el.click(); return true; } }
  return false; })()
"""

    def enter_game(self, *, timeout: int = 60, ready_timeout: int = 1800) -> bool:
        """登录后真实点击「启动游戏」→ 等 /game/ 窗口 → 等 video/canvas 就绪。

        0.1.17 修复（真机实证，0.1.16 是假成功）：
        - 0.1.16 用 JS .click() 点「启动游戏」不触发跳转（10s+ URL 仍是 gamedetail）；
        - 随即 _canvas_ready() 命中详情页横幅 canvas → 假 True，采集/runner 全部采错画面。
        本版：JS 只负责定位按钮 rect（getBoundingClientRect，不在首屏先 scrollIntoView），
        实际点击走 CDP Input.dispatchMouseEvent（mousePressed+mouseReleased 打在按钮中心）；
        进游戏页以「新窗口 handle 差集 + URL 含 /game/」判定（兼容同标签跳转），切过去后
        不再回旧窗口；画面就绪仅在 /game/ 窗口判定；排队时每 ~30s 打位次日志。

        两段语义：timeout=进游戏页（拿到 /game/ 窗口，秒级）；ready_timeout=画面就绪
        （排队可能数十分钟，实测约 25min，默认 1800s）。超时区分原因：
        last_enter["reason"] = "queue_timeout"（排队未轮到，带最后位次）/ "ready_timeout"。

        返回后调用方必须立刻开始动作——游戏长时间不操作会被踢出（真机实测）。
        """
        if not self.driver:
            self.last_enter = {"phase": "window", "reason": "no_driver", "ok": False, "queue": None}
            self._log("[enter] 浏览器未启动，无法进游戏")
            return False
        self.last_enter = {"phase": "window", "reason": "pending", "ok": False, "queue": None}
        handles_before = set(self._safe_handles())
        if self._on_game_page():
            # 重入/同标签跳转：已在游戏页，直接等画面（不再点击、不再切窗口）
            self.last_enter["reason"] = "already_on_game"
            self._log("[enter] 已在游戏页（/game/），直接等画面就绪")
        else:
            # 0.1.18：登录后先在游戏详情页（登录可能重渲染/跳 home），再轮询按钮。
            self._ensure_detail_page()
            rect = self._poll_enter_button(timeout)
            if rect is None:
                self.last_enter["reason"] = "no_button"
                diag = self._evaluate(self.ENTER_DIAG_JS)
                if isinstance(diag, dict):
                    self._log("[enter] 超时未找到「启动游戏/进入游戏」按钮：url=%s ready=%s 候选=[%s]" % (
                        str(diag.get("url") or "?"), str(diag.get("ready") or "?"),
                        ",".join(str(c) for c in (diag.get("candidates") or [])[:5])))
                else:
                    self._log("[enter] 超时未找到「启动游戏/进入游戏」按钮（页面诊断求值失败）")
                return False
            x, y, w, h = rect
            cx, cy = x + w // 2, y + h // 2
            self._log("[enter] 「启动游戏」按钮 rect=[%d,%d,%d,%d]（第 %d 次轮询命中），命中自检 (%d,%d)" % (
                x, y, w, h, self._enter_polls, cx, cy))
            # 0.1.19：命中自检——坐标必须落在按钮上，不是登录弹层的全屏遮罩。
            # 真机 3/3 复现：弹层没关 → 点击打遮罩 → 60s no_game_window；这里先关弹层重试，
            # 仍不中直接报 blocked_by_overlay（不傻等 timeout 秒再报 no_game_window）。
            hit = self._hit_test(cx, cy)
            if hit is None or hit.get("hit") != "button":
                self._log("[enter] 命中自检失败：(x=%d,y=%d) 命中=%s（疑似登录弹层遮罩残留）" % (
                    cx, cy, hit or "null"))
                if self.close_login_dialog():
                    hit2 = self._hit_test(cx, cy)
                    if hit2 is not None and hit2.get("hit") == "button":
                        self._log("[enter] 关闭弹层后命中自检通过，继续点击")
                    else:
                        self.last_enter["reason"] = "blocked_by_overlay"
                        self._log("[enter] 关闭弹层后仍被遮挡（命中=%s）→ blocked_by_overlay" % (hit2 or "null"))
                        return False
                else:
                    self.last_enter["reason"] = "blocked_by_overlay"
                    self._log("[enter] 弹层关闭失败，启动按钮仍被遮挡 → blocked_by_overlay")
                    return False
            self._log("[enter] 命中自检通过，CDP 真实鼠标点击中心 (%d,%d)" % (cx, cy))
            try:
                self._dispatch_click(cx, cy)
            except Exception as exc:  # noqa: BLE001 - CDP 调用失败直接放弃本轮
                self.last_enter["reason"] = "click_error"
                self._log("[enter] CDP 点击失败：%s" % type(exc).__name__)
                return False
            # 0.1.19：点击后等待窗口从 60s 提到 180s（排队可能先不跳转），
            # 期间每 15s 打一行进度（handles 数），失败前 dump 现场（不猜）。
            deadline = time.monotonic() + max(timeout, 180)
            last_report = 0.0
            while time.monotonic() < deadline:
                if self._switch_to_game_window(handles_before):
                    break
                if time.monotonic() - last_report >= 15:
                    waited = int(time.monotonic() - (deadline - max(timeout, 180)))
                    self._log("[enter] 等待游戏窗口…已 %ds，handles=%d（点击后未跳转，继续等）" % (
                        waited, len(self._safe_handles())))
                    last_report = time.monotonic()
                time.sleep(1)
            else:
                # 失败前必须 dump 现场：同标签排队 / 弹层 / 未知，细分原因。
                # 页内排队 → 继续等窗口（_dump_window_failure 内部处理，窗口出现返回 True）。
                if not self._dump_window_failure(handles_before):
                    return False
        # 第二段：等画面就绪（排队可能数十分钟，每 ~30s 打位次日志）
        self.last_enter["phase"] = "ready"
        queue: dict[str, Any] | None = None
        started = time.monotonic()
        deadline = time.monotonic() + ready_timeout
        last_report = 0.0
        while time.monotonic() < deadline:
            if self._canvas_ready():
                self.last_enter.update(ok=True, reason="canvas_ready", queue=queue)
                self._log("[enter] 游戏画面就绪（video/canvas，等待 %ds）" % int(time.monotonic() - started))
                return True
            q = self._queue_state()
            if q is not None:
                queue = q
                self.last_enter["queue"] = q
            if time.monotonic() - last_report >= 30:
                waited = int(time.monotonic() - started)
                pos = (queue or {}).get("position")
                if pos is not None:
                    self._log("[enter] 排队中：第 %d 位（已等待 %ds）" % (pos, waited))
                elif queue:
                    self._log("[enter] 排队中（未取到位次，已等待 %ds）" % waited)
                last_report = time.monotonic()
            time.sleep(1)
        if queue:
            self.last_enter["reason"] = "queue_timeout"
            self._log("[enter] 超时：排队未轮到（最后位次=%s，等待 %ds）" % (
                queue.get("position"), int(time.monotonic() - started)))
        else:
            self.last_enter["reason"] = "ready_timeout"
            self._log("[enter] 超时：无 video/canvas 且无排队文案（等待 %ds）" % int(time.monotonic() - started))
        return False

    def _ensure_detail_page(self) -> None:
        """0.1.18：登录放行后确保当前在游戏详情页（登录可能重渲染/跳到 home）。"""
        try:
            url = self.driver.current_url or ""
        except Exception:  # noqa: BLE001
            return
        if "/webgame/gamedetail/700724" in url or GAME_PATH in url:
            return
        self._log("[enter] 登录后不在游戏详情页（url=%s），navigate 回 %s" % (
            url.split("?")[0][:80], START_URL.split("?")[0]))
        try:
            self.driver.get(START_URL)
        except Exception as exc:  # noqa: BLE001
            self._log("[enter] navigate 回详情页失败：%s" % type(exc).__name__)
            return
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                if self.driver.execute_script("return document.readyState;") == "complete":
                    return
            except Exception:  # noqa: BLE001
                pass
            time.sleep(0.5)

    def _poll_enter_button(self, timeout: int) -> list[int] | None:
        """0.1.18：按钮定位加重试——每秒轮询至 timeout（SPA 登录后重渲染晚，
        fast-fail 一次都不等 → no_button 假阴性，真机 15:41/15:49 复现）。"""
        self._enter_polls = 0
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._enter_polls += 1
            rect = self._evaluate_rect(self.ENTER_BUTTON_JS)
            if rect is not None:
                return rect
            if self._enter_polls % 5 == 1:  # 每 5 次（~5s）记一行，不刷屏
                try:
                    url = (self.driver.current_url or "").split("?")[0][:80]
                except Exception:  # noqa: BLE001
                    url = "?"
                self._log("[enter] 等待「启动游戏」按钮…（第 %d 次，url=%s）" % (self._enter_polls, url))
            time.sleep(1)
        return None

    def _dump_window_failure(self, handles_before: set[str]) -> None:
        """0.1.19：点击后无新窗口时的失败现场 dump（不猜）——区分
        同标签排队（queued_in_page，继续等）/ 弹层（no_window_with_modal，附文案）/
        未知（no_window_unknown）。返回 True=页内排队且等待期间窗口已出现（调用方继续
        到就绪段）；False=失败。dump 只记域名/文案，不记 URL 参数/token/账号（红线）。"""
        try:
            url = (self.driver.current_url or "").split("?")[0][:80]
        except Exception:  # noqa: BLE001
            url = "?"
        diag = self._evaluate(self.WINDOW_DUMP_JS)
        ready = "?"
        modals: list[str] = []
        keywords: list[str] = []
        if isinstance(diag, dict):
            ready = str(diag.get("ready") or "?")
            modals = [str(m) for m in (diag.get("modals") or [])]
            keywords = [str(k) for k in (diag.get("keywords") or [])]
        handles_n = len(self._safe_handles())
        # 同标签内出现排队/等待关键词 → 视为页内排队，继续等窗口（到 ready_timeout）
        if any(k in keywords for k in ("排队", "等候", "稍后", "繁忙", "人满")):
            self.last_enter["reason"] = "queued_in_page"
            self._log("[enter] 点击后页内出现排队文案（%s）——按同标签排队继续等窗口" % ",".join(keywords[:4]))
            self._log("[enter] 现场：url=%s ready=%s handles=%d modals=[%s]" % (
                url, ready, handles_n, ",".join(modals[:3])))
            return self._wait_window_extended(handles_before)
        if modals:
            self.last_enter["reason"] = "no_window_with_modal"
            self._log("[enter] %ds 内未出现 /game/ 窗口（页内有弹层）：url=%s ready=%s handles=%d modals=[%s]" % (
                180, url, ready, handles_n, ",".join(modals[:5])))
            return False
        self.last_enter["reason"] = "no_window_unknown"
        self._log("[enter] %ds 内未出现 /game/ 窗口（未知）：url=%s ready=%s handles=%d keywords=%s" % (
            180, url, ready, handles_n, ",".join(keywords[:5]) or "-"))
        return False

    def _wait_window_extended(self, handles_before: set[str]) -> bool:
        """同标签页内排队时继续等窗口（到 ready_timeout）；窗口出现返回 True。"""
        deadline = time.monotonic() + 1800
        last_report = 0.0
        while time.monotonic() < deadline:
            if self._switch_to_game_window(handles_before):
                return True
            if time.monotonic() - last_report >= 30:
                waited = int(time.monotonic() - (deadline - 1800))
                self._log("[enter] 页内排队等待窗口…已 %ds，handles=%d" % (waited, len(self._safe_handles())))
                last_report = time.monotonic()
            time.sleep(1)
        self.last_enter["reason"] = "queue_timeout"
        self._log("[enter] 页内排队超时（1800s 未开窗口）")
        return False

    def _on_game_page(self) -> bool:
        """当前窗口是否已是 /game/ 游戏页（进游戏页判据，兼容同标签跳转）。"""
        if not self.driver:
            return False
        try:
            return GAME_PATH in (self.driver.current_url or "")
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
        挡住；None 表示求值失败（保守按「未命中」处理，由调用方报 blocked_by_overlay）。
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
        if not self.driver:
            return False
        try:
            if GAME_PATH in (self.driver.current_url or ""):
                return True
        except Exception:  # noqa: BLE001
            pass
        for h in self._safe_handles():
            if h in handles_before:
                continue
            try:
                self.driver.switch_to.window(h)
            except Exception:  # noqa: BLE001 - 切窗失败继续找下一个候选
                continue
            try:
                url = self.driver.current_url or ""
            except Exception:  # noqa: BLE001
                url = ""
            if GAME_PATH in url:
                self._log("[enter] 已切到游戏窗口（新 tab，URL 含 /game/）")
                return True
            # 新窗口不是游戏页（广告/空白）→ 不算成功；留在该窗口由后续轮继续判定
        return False

    def _queue_state(self) -> dict[str, Any] | None:
        """排队状态：无排队/等候文案返回 None；有则带 position（第 N 位，可能为 null）。"""
        if not self.driver:
            return None
        try:
            value = self.driver.execute_script(self.QUEUE_TEXT_JS)
        except Exception:  # noqa: BLE001 - 求值失败按无排队处理
            return None
        if isinstance(value, dict) and value.get("queued"):
            return {"position": value.get("position"), "sample": value.get("sample")}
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
            return bool(self.driver.execute_script(self.CANVAS_READY_JS))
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
