"""面板 HTTP 传输层（阶段 3b 从 `panel.py` 逐字搬出；方案 B / 裁定 §5.46 第 4 条）。

内容（清单 §2.4 的 `panel_kit/http.py`，170 行口径）：
- `MAX_BODY`：请求体上限（原 `panel.py:168`，只被 `read_body` 使用，随 `Handler` 走）；
- `_GET_ROUTES` / `_POST_ROUTES`：显式分发表（GET 33 + POST 32），与 `panel_kit.routes.ROUTES`
  逐条相等（`tests/test_refactor_3a_{get,post}_dispatch.py` 守护）；
- `_GET_NON_DISPATCH`：`/api/` 只承担未登录 401 判定、**不参与分派**；
- `_POST_BY_PATH`：POST 路径 → `(handler, needs_auth)` 索引；
- `_match_get`：按源码顺序匹配 GET 路由（前缀只有 `/assets/poses/`）；
- `Handler`：`BaseHTTPRequestHandler` 子类（纯传输层，不含业务判定）。

搬移口径（行为等价，逐字节可比）：
- 表与 `_match_get` **逐字搬**，未改一字；
- `Handler` 的 9 个方法体逐字保留，**唯一改动是分派与鉴权的晚绑定**（B1 / §5.46 第 4 条）：
  `globals()[handler](self, path)` → `host.resolve(handler)(self, path)`；
  `globals()[route[0]](…)` ×2 → `host.resolve(route[0])(…)`；
  鉴权用的 `current_password` / `session_token` / `COOKIE_NAME` / `USERNAME` 改 `host.<name>`
  （这四个名字仍留 `panel.py`，见清单 §2.4 必留名单；§5.48 的 P-6 守卫保证它们在入口 globals 里）。
- `panel.py` 用 `from panel_kit.http import …` 再导出这些名字（**导入/赋值形态，禁 `def` 委托壳**，
  §5.48 第 1 条），因此 `panel.Handler` / `panel._GET_ROUTES` / `panel._match_get` 等旧读点仍可用。

约束：模块级零 I/O、零环境变量读取、零路径派生（导入期规则 ②，`check_layering` P-5 守着）。
"""
from __future__ import annotations

import hmac
import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import urlparse

from panel_kit import host
from panel_kit.auth import basic_credentials, bearer_token, cookie_matches

MAX_BODY = 1024 * 1024

# ---------------------------------------------------------------- GET 分派（阶段 3a / 清单 §4.1）
# 显式分发表：顺序与源码逐条一致（`/api/` 在第三位，只承担未登录 401 判定，不参与分派）。
# 与 panel_kit.routes.ROUTES 的 GET 段逐条相等（tests/test_refactor_3a_get_dispatch.py 守护）。
_GET_ROUTES: tuple[tuple[str, str, bool], ...] = (
    ("/healthz", "get_healthz", False),
    ("/login", "get_login", False),
    ("/api/", "get_api", False),
    ("/", "get_index", True),
    ("/assets/avatar.png", "get_assets_avatar_png", True),
    ("/assets/mascot.webp", "get_assets_mascot_webp", True),
    ("/assets/poses/", "get_assets_poses", True),
    ("/api/status", "get_api_status", True),
    ("/api/settings", "get_api_settings", True),
    ("/api/schema", "get_api_schema", True),
    ("/api/account", "get_api_account", True),
    ("/api/characters", "get_api_characters", True),
    ("/api/accounts", "get_api_accounts", True),
    ("/api/backup", "get_api_backup", True),
    ("/api/run", "get_api_run", True),
    ("/api/live", "get_api_live", True),
    ("/api/check_update", "get_api_check_update", True),
    ("/api/client_update/check", "get_api_client_update_check", True),
    ("/api/network", "get_api_network", True),
    ("/api/channels", "get_api_channels", True),
    ("/api/workflows", "get_api_workflows", True),
    ("/api/workflow", "get_api_workflow", True),
    ("/api/values", "get_api_values", True),
    ("/api/install/log", "get_api_install_log", True),
    ("/api/tasks", "get_api_tasks", True),
    ("/api/tasks/diagnostics", "get_api_tasks_diagnostics", True),
    ("/api/logs", "get_api_logs", True),
    ("/api/qrcode", "get_api_qrcode", True),
    ("/api/qrcode.png", "get_api_qrcode_png", True),
    ("/api/config", "get_api_config", True),
    ("/api/form", "get_api_form", True),
    ("/api/schedule", "get_api_schedule", True),
    ("/logout", "get_logout", True),
)
_GET_NON_DISPATCH = frozenset({"/api/"})


def _match_get(path: str) -> tuple[str, bool] | None:
    """按源码顺序匹配 GET 路由：尾斜杠为前缀匹配（`/` 除外），`/api/` 跳过分派。"""
    for route_path, handler, needs_auth in _GET_ROUTES:
        if route_path in _GET_NON_DISPATCH:
            continue
        if route_path.endswith("/") and route_path != "/":
            if path.startswith(route_path):
                return handler, needs_auth
        elif path == route_path:
            return handler, needs_auth
    return None

# ---------------------------------------------------------------- POST 分派（阶段 3a / 清单 §4.1）
# 显式分发表：顺序与源码逐条一致；`/login` 在鉴权闸之前（needs_auth=False）。
# 与 panel_kit.routes.ROUTES 的 POST 段逐条相等（tests/test_route_inventory_freeze.py 守护）。
_POST_ROUTES: tuple[tuple[str, str, bool], ...] = (
    ("/login", "post_login", False),
    ("/api/nav/click", "post_api_nav_click", True),
    ("/api/backup", "post_api_backup", True),
    ("/api/uninstall", "post_api_uninstall", True),
    ("/api/network", "post_api_network", True),
    ("/api/client_update/download", "post_api_client_update_download", True),
    ("/api/upload/banner", "post_api_upload_banner", True),
    ("/api/workflow/new", "post_api_workflow_new", True),
    ("/api/workflow/delete", "post_api_workflow_delete", True),
    ("/api/install/start", "post_api_install_start", True),
    ("/api/account/relogin", "post_api_account_relogin", True),
    ("/api/account/start/login", "post_api_account_start_login", True),
    ("/api/account/start/clear", "post_api_account_start_clear", True),
    ("/api/account/game/preferred-platform", "post_api_account_game_preferred_platform", True),
    ("/api/account/game/authorization", "post_api_account_game_authorization", True),
    ("/api/account/game/authorization/revoke", "post_api_account_game_authorization_revoke", True),
    ("/api/account/game/login", "post_api_account_game_login", True),
    ("/api/account/game/relogin", "post_api_account_game_relogin", True),
    ("/api/account/game/clear", "post_api_account_game_clear", True),
    ("/api/account/prelogin", "post_api_account_prelogin", True),
    ("/api/accounts/save", "post_api_accounts_save", True),
    ("/api/accounts/switch", "post_api_accounts_switch", True),
    ("/api/account/clear", "post_api_account_clear", True),
    ("/api/task/start", "post_api_task_start", True),
    ("/api/task/stop", "post_api_task_stop", True),
    ("/api/schedule", "post_api_schedule", True),
    ("/api/values", "post_api_values", True),
    ("/api/form", "post_api_form", True),
    ("/api/config", "post_api_config", True),
    ("/api/settings", "post_api_settings", True),
    ("/api/settings/password", "post_api_settings_password", True),
    ("/api/update", "post_api_update", True),
)
_POST_BY_PATH = {path: (handler, needs_auth) for path, handler, needs_auth in _POST_ROUTES}

class Handler(BaseHTTPRequestHandler):
    server_version = "naruto-daily/3.0"

    def log_message(self, fmt, *args):
        pass

    def is_authed(self):
        if not host.current_password():
            return True
        token = host.session_token()
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            key, _, value = part.strip().partition("=")
            if key == host.COOKIE_NAME and cookie_matches(value, token):
                return True
        auth = self.headers.get("Authorization") or ""
        bearer = bearer_token(auth)
        if bearer is not None and hmac.compare_digest(bearer, token):
            return True
        try:
            credentials = basic_credentials(auth)
            if credentials is not None:
                user, password = credentials
                if user == host.USERNAME and hmac.compare_digest(password, host.current_password()):
                    return True
        except Exception:
            pass
        return False

    def send_bytes(self, status, data, content_type="text/plain; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def send_text(self, status, body, content_type="text/plain; charset=utf-8", headers=None):
        self.send_bytes(status, body.encode("utf-8"), content_type, headers)

    def send_json(self, status, payload):
        self.send_text(status, json.dumps(payload, ensure_ascii=False), "application/json; charset=utf-8")

    def redirect(self, location, cookie=None):
        self.send_response(302)
        self.send_header("Location", location)
        if cookie:
            self.send_header("Set-Cookie", cookie)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def read_body(self, limit=MAX_BODY):
        length = int(self.headers.get("Content-Length") or 0)
        if length > limit:
            return None
        return self.rfile.read(length).decode("utf-8", "replace")

    def do_GET(self):
        path = urlparse(self.path).path
        route = _match_get(path)
        handler, needs_auth = route if route is not None else (None, True)
        if needs_auth and not self.is_authed():
            if path.startswith("/api/"):
                self.send_json(401, {"error": "unauthorized"})
            else:
                self.redirect("/login")
            return
        if handler is None:
            self.send_text(404, "not found")
            return
        host.resolve(handler)(self, path)

    def do_POST(self):
        path = urlparse(self.path).path
        route = _POST_BY_PATH.get(path)
        if route is not None and not route[1]:
            host.resolve(route[0])(self, path, None)
            return
        if not self.is_authed():
            self.send_json(401, {"error": "unauthorized"})
            return
        body = self.read_body()
        if route is None:
            self.send_text(404, "not found")
            return
        host.resolve(route[0])(self, path, body)
