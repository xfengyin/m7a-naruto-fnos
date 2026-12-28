"""假 Selenium driver（阶段 0 · 切片 0.4 公共夹具；测试计划 §3.2、技术方案 §4.1）。

用途：让 StartCloudController / runner 在没有浏览器、不装 selenium 的情况下走完
「登录闸 → 点启动 → 切 /game/ 窗口 → 排队采样 → 回页预检」整条链路。

约定：
- execute_script(js, *args) 按 **JS 文本 sha256** 识别探针（名字取自
  StartCloudController 的类级 *_JS 常量 + 代码里内联的几段脚本），不绑定私有函数名；
- 显式脚本 on('QUEUE_TEXT_JS', 常量或 callable(driver, args)) 优先；没有脚本时按当前窗口
  的 Page 字段派生默认应答；未知探针在 strict 下直接抛错（不猜）；
- 所有交互都留痕：js_calls（探针名、参数、所在窗口）、timeline（虚拟时刻、探针名）、
  cdp_calls / get_calls / switch_calls / new_windows。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field, replace
from typing import Any, Callable

from engine.start_cloud import GAME_ENTRY_URL, START_URL, StartCloudController

INLINE_JS = {
    "READY_STATE_JS": "return document.readyState;",
    "INNER_SIZE_JS": "return [window.innerWidth, window.innerHeight];",
    "ALIVE_JS": "return 1;",
}
JS_TEXT: dict[str, str] = {
    name: getattr(StartCloudController, name)
    for name in dir(StartCloudController)
    if name.endswith("_JS") and isinstance(getattr(StartCloudController, name), str)
}
JS_TEXT.update(INLINE_JS)
JS_HASH = {name: hashlib.sha256(js.encode("utf-8")).hexdigest() for name, js in JS_TEXT.items()}
HASH_NAME = {digest: name for name, digest in JS_HASH.items()}
_SHA_CACHE: dict[str, str] = {}      # js 原文 → sha256（被测代码每次传同一个常量字符串，避免逐次重算）


def _sha(js: str) -> str:
    digest = _SHA_CACHE.get(js)
    if digest is None:
        digest = _SHA_CACHE[js] = hashlib.sha256(js.encode("utf-8")).hexdigest()
    return digest


def probe_name(js: str) -> str:
    """JS 文本 → 探针名；不认识返回 'UNKNOWN_JS'。"""
    return HASH_NAME.get(_sha(js), "UNKNOWN_JS")


@dataclass
class Page:
    """一个标签页的可观察状态（字段只放应答值，不放 DOM）。"""

    account: Any = True          # account()：True / False(已退出) / 'login_unconfirmed' / 'blocked_by_overlay' / 'authorizing'
    button_rect: list[int] | None = field(default_factory=lambda: [200, 300, 88, 30])
    hit: str = "button"          # HIT_TEST_JS：'button' | 'other'
    candidates: int = 1          # ENTER_DIAG_JS 候选数
    queued: bool = False         # 排队文案
    position: int | None = None  # 位次（None=未取到）
    canvas: bool = False         # video/canvas 已就绪
    challenge: bool = False      # 页内安全验证 → 各安全探针返回 'security_check'
    modals: int = 0
    ready: str = "complete"      # document.readyState

    def copy(self) -> "Page":
        return replace(self)


@dataclass
class Window:
    url: str
    page: Page = field(default_factory=Page)
    handle: str = ""


class _SwitchTo:
    def __init__(self, driver: "FakeDriver") -> None:
        self._d = driver

    def window(self, handle: str) -> None:
        self._d.switch_calls.append(handle)
        if self._d.fails("fail_switch", handle):
            raise RuntimeError("fake_driver: switch_to.window(%s) failed" % handle)
        if handle not in self._d.windows:
            raise RuntimeError("fake_driver: no such window %s" % handle)
        self._d.current = handle

    def new_window(self, kind: str = "tab") -> str:
        self._d.new_windows.append(kind)
        if self._d.fails("fail_new_window", kind):
            raise RuntimeError("fake_driver: new_window failed")
        handle = "h-new-%d" % len(self._d.windows)
        self._d.windows[handle] = Window(self._d.land(START_URL), self._d.new_window_page.copy(), handle)
        self._d.current = handle
        return handle

    def frame(self, frame: Any) -> None:
        self._d.switch_calls.append(("frame", frame))

    def default_content(self) -> None:
        self._d.switch_calls.append("default_content")


class FakeDriver:
    """WebDriver 替身：按 JS 文本哈希应答，默认值来自当前窗口的 Page。"""

    def __init__(self, *, clock: Any = None, strict: bool = True) -> None:
        self.clock = clock
        self.strict = strict
        self.windows: dict[str, Window] = {"h-detail": Window(START_URL, handle="h-detail")}
        self.current = "h-detail"
        self.overrides: dict[str, Any] = {}        # sha256(js) → 常量 | callable(driver, args)
        self.fail_switch: Any = False              # bool | callable(handle) -> bool
        self.fail_get: Any = False
        self.fail_new_window: Any = False
        self.fail_url: Any = False                 # current_url 抛错
        self.new_window_page: Page = Page()        # 级 2 新标签页的页面状态
        self.landing: dict[str, str] = {}          # driver.get(url) 实际落到的 URL（缺省=请求的 URL）
        self.on_click: Callable[["FakeDriver"], None] | None = None   # mouseReleased 之后的钩子
        self.cdp_calls: list[tuple[str, dict]] = []
        self.get_calls: list[str] = []
        self.switch_calls: list[Any] = []
        self.new_windows: list[str] = []
        self.js_calls: list[tuple[str, tuple, str]] = []
        self.timeline: list[tuple[float, str]] = []
        self.switch_to = _SwitchTo(self)

    # ---- 配置 ----
    def on(self, key: str, answer: Any) -> "FakeDriver":
        """给探针脚本应答：key 是探针名或 JS 原文；answer 是常量或 callable(driver, args)。"""
        digest = JS_HASH.get(key) or _sha(key)
        self.overrides[digest] = answer
        return self

    def open_game_window(self, page: Page | None = None) -> Window:
        """模拟点击后弹出的 /game/ 新标签页（当前窗口不变，由被测代码自己切过去）。"""
        win = Window(GAME_ENTRY_URL + "?from=fake", page or Page(), "h-game")
        self.windows[win.handle] = win
        return win

    def fails(self, attr: str, arg: Any) -> bool:
        rule = getattr(self, attr)
        return bool(rule(arg) if callable(rule) else rule)

    def land(self, url: str) -> str:
        return self.landing.get(url, url)

    # ---- WebDriver 接口 ----
    @property
    def window_handles(self) -> list[str]:
        return list(self.windows)

    @property
    def current_window_handle(self) -> str:
        return self.current

    @property
    def current_url(self) -> str:
        if self.fails("fail_url", self.current):
            raise RuntimeError("fake_driver: current_url failed")
        return self.windows[self.current].url

    def get(self, url: str) -> None:
        self.get_calls.append(url)
        if self.fails("fail_get", url):
            raise RuntimeError("fake_driver: get failed")
        self.windows[self.current].url = self.land(url)

    def execute_script(self, js: str, *args: Any) -> Any:
        name = probe_name(js)
        self.js_calls.append((name, args, self.current))
        if self.clock is not None:
            self.timeline.append((self.clock.now(), name))
        digest = _sha(js)
        if digest in self.overrides:
            answer = self.overrides[digest]
            return answer(self, args) if callable(answer) else answer
        handler = DEFAULTS.get(name)
        if handler is None:
            if self.strict:
                raise AssertionError("fake_driver: 未脚本化的探针 %s" % name)
            return None
        return handler(self, args)

    def execute_cdp_cmd(self, cmd: str, params: dict) -> dict:
        self.cdp_calls.append((cmd, dict(params)))
        if cmd == "Input.dispatchMouseEvent" and params.get("type") == "mouseReleased":
            if self.on_click is not None:
                self.on_click(self)
        return {}

    # ---- 观测 ----
    def page(self, handle: str | None = None) -> Page:
        return self.windows[handle or self.current].page

    def clicks(self) -> int:
        """真实鼠标点击次数（mouseReleased 事件数）。"""
        return sum(1 for cmd, p in self.cdp_calls
                   if cmd == "Input.dispatchMouseEvent" and p.get("type") == "mouseReleased")

    def count(self, name: str) -> int:
        return sum(1 for call in self.js_calls if call[0] == name)

    def calls(self, name: str) -> list[tuple[tuple, str]]:
        return [(args, handle) for n, args, handle in self.js_calls if n == name]

    def sample_times(self, name: str) -> list[float]:
        return [t for t, n in self.timeline if n == name]


def _page(d: FakeDriver) -> Page:
    return d.page()


def _on_detail(d: FakeDriver) -> bool:
    # 与 account() 原文一致：只看 pathname，允许 query/hash 差异。
    return "/webgame/gamedetail/700724" in d.current_url.split("?")[0].split("#")[0]


def _security(d: FakeDriver, _args: tuple) -> str:
    return "security_check" if _page(d).challenge else "clear"


def _login_ok(d: FakeDriver, _args: tuple) -> Any:
    # JS 原文：有安全验证先报 security_check；不在 gamedetail 详情页时 account() 恒返回 login_unconfirmed。
    if _page(d).challenge:
        return "security_check"
    return _page(d).account if _on_detail(d) else "login_unconfirmed"


def _login_pending(d: FakeDriver, args: tuple) -> Any:
    # account(true)：忽略弹层——已登录或仅被弹层挡住时为 True，其余与 account() 相同。
    if _page(d).challenge:
        return "security_check"
    if not _on_detail(d):
        return "login_unconfirmed"
    return True if _page(d).account in (True, "blocked_by_overlay") else _page(d).account


DEFAULTS: dict[str, Callable[[FakeDriver, tuple], Any]] = {
    "SECURITY_JS": _security,
    "OAUTH_SECURITY_JS": _security,
    "LOGIN_OK_JS": _login_ok,
    "LOGIN_PENDING_JS": _login_pending,
    "QR_IFRAME_JS": lambda d, a: None,
    "QR_FRAME_JS": lambda d, a: "pending",
    "DIALOG_ROOT_JS": lambda d, a: None,
    "CLOSE_DIALOG_BTN_JS": lambda d, a: "clear",
    "LOGIN_BUTTON_JS": lambda d, a: None,
    "ENTER_BUTTON_JS": lambda d, a: _page(d).button_rect,
    "ENTER_DIAG_JS": lambda d, a: {"ready": _page(d).ready, "candidates": _page(d).candidates},
    "HIT_TEST_JS": lambda d, a: {"hit": _page(d).hit, "tag": "DIV" if _page(d).hit == "button" else "SPAN",
                                 "full": True, "fixed": False, "modal": False},
    "WINDOW_DUMP_JS": lambda d, a: "security_check" if _page(d).challenge else {
        "ready": _page(d).ready, "start": d.current_url.startswith("https://start.qq.com"),
        "modals": _page(d).modals, "queued": _page(d).queued},
    "QUEUE_TEXT_JS": lambda d, a: "security_check" if _page(d).challenge else (
        {"queued": True, "position": _page(d).position} if _page(d).queued else None),
    "CANVAS_READY_JS": lambda d, a: "security_check" if _page(d).challenge else _page(d).canvas,
    "READY_STATE_JS": lambda d, a: _page(d).ready,
    "INNER_SIZE_JS": lambda d, a: [1280, 720],
    "ALIVE_JS": lambda d, a: 1,
}


def default_answer(name: str, driver: FakeDriver, args: tuple) -> Any:
    """按 Page 字段给出的默认应答；供 on() 的 callable 在覆盖后回落使用。"""
    return DEFAULTS[name](driver, args)
