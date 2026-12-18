# app/engine — 火影 START 云游戏协议层（L1 批 1）

把上游（基座壳壳引擎 March7thAssistant）的上游游戏云游戏协议层换成火影 START：

| 上游（上游游戏） | 火影 START（本层） |
|---|---|
| GAME_URL = sr.上游.com/cloud | `START_URL = start.qq.com/webgame/gamedetail/700724`（webpc, game_id=700724） |
| 登录弹层 `#上游-login-platform-iframe` | START `.login-btn` → QQ OAuth `graph.qq.com` iframe（旧 spike qrrefresh_probe 已验证） |
| localStorage 上游 localStorage 键 | START 页 localStorage（L1 批 2 细化） |
| 出码 `paths.qr_login_path()`（LOGS） | **只写 DATA/private/qrcode_login.png（0700）**；panel.py `/api/qrcode*` 已改读 private |
| profile | 复用旧方案 `private/profiles/s2-webpc-6`（run6 登录态，若在可免重扫） |

## 接入点清单（批 2 任务层调用）

1. `StartCloudController.launch(headless=True)`：起浏览器（安全参数白名单，**无任何绕过项**，
   面板 `_debug_port` 靠 `--naruto-daily-engine` 标记 + `--remote-debugging-port` 抓帧）；
2. `ensure_login_dialog()` + `extract_qr()` + `save_qr(png)`：出码（private/0700，扫码人工）；
3. `login_ok()` 轮询登录态；`save_cookies()/load_cookies()`：profile 持久化；
4. `enter_game(timeout, ready_timeout)`：CDP 真实鼠标点击「启动游戏」（0.1.16 的 JS
   .click() 不触发跳转、详情页 canvas 假阳性——已修）→ 等 /game/ 新窗口/tab（或同标签
   跳转，以 URL 含 `/game/` 判定）→ 等 video/canvas 就绪（start.qq.com/game/arm-game/；
   排队可能数十分钟，每 ~30s 打位次，超时区分「排队未轮到」）。失败原因见
   `executor.last_enter["reason"]`；返回后调用方必须立刻开始动作（长时间不操作会被踢出）。

## 安全红线（比上游更严）

- **不注入** `--disable-blink-features=AutomationControlled` 等绕过/stealth 参数（上游有，必须剔除）；
  `browser_args()` 过 `assert_no_bypass`；
- 二维码不写 LOGS/、不写证据目录；只经 `save_qr()` 写 private（0700，文件 0600）；
- 扫码人工完成：不自动登录、不点确认。

## CI 说明

本层真机行为（selenium 起浏览器/扫码/进游戏）在装机后验证（阶段 4）；
CI 覆盖：语法（py_compile）、参数白名单（无绕过项单测）、出码落点红线（G3 全仓扫描 app/）。
