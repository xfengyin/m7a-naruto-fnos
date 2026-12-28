"""面板路由表（阶段 1 从 panel.py 的 do_GET/do_POST 逐字登记为常量；纯常量模块，导入期零 I/O）。

条目形状 `(method, path, handler, needs_auth, idempotent)`：
- `method`：`GET` / `POST`；
- `path`：分派字面量（`==` 的路由）或前缀字面量（`startswith` 的两条）；
- `handler`：阶段 3a 分发层要绑定的处理函数名（由路径确定性派生：方法小写 + 路径分段下划线化；
  根路径 `/` 记 `index`），本阶段不创建这些函数、也不消费本表；
- `needs_auth`：该分支是否需要已登录（`False` = 位于 `is_authed()` 闸之前或就是未登录分支）；
- `idempotent`：是否走 `run_idempotent(request_id, …)` 重放（红线 7 口径，仅写接口 8 条）。

共 65 条（GET 33 + POST 32），顺序与 `panel.py` 源码顺序逐条一致，
与 tests/snapshots/golden/routes.json（freeze_kit.extract_routes 的 AST 提取结果）全等。
阶段 1 只登记、不改 `do_GET`/`do_POST` 分派结构（改写属阶段 3a），不新增任何路由。
"""
from __future__ import annotations

ROUTES: tuple[tuple[str, str, str, bool, bool], ...] = (
    ("GET", "/healthz", "get_healthz", False, False),
    ("GET", "/login", "get_login", False, False),
    ("GET", "/api/", "get_api", False, False),  # startswith
    ("GET", "/", "get_index", True, False),
    ("GET", "/assets/avatar.png", "get_assets_avatar_png", True, False),
    ("GET", "/assets/mascot.webp", "get_assets_mascot_webp", True, False),
    ("GET", "/assets/poses/", "get_assets_poses", True, False),  # startswith
    ("GET", "/api/status", "get_api_status", True, False),
    ("GET", "/api/settings", "get_api_settings", True, False),
    ("GET", "/api/schema", "get_api_schema", True, False),
    ("GET", "/api/account", "get_api_account", True, False),
    ("GET", "/api/characters", "get_api_characters", True, False),
    ("GET", "/api/accounts", "get_api_accounts", True, False),
    ("GET", "/api/backup", "get_api_backup", True, False),
    ("GET", "/api/run", "get_api_run", True, False),
    ("GET", "/api/live", "get_api_live", True, False),
    ("GET", "/api/check_update", "get_api_check_update", True, False),
    ("GET", "/api/client_update/check", "get_api_client_update_check", True, False),
    ("GET", "/api/network", "get_api_network", True, False),
    ("GET", "/api/channels", "get_api_channels", True, False),
    ("GET", "/api/workflows", "get_api_workflows", True, False),
    ("GET", "/api/workflow", "get_api_workflow", True, False),
    ("GET", "/api/values", "get_api_values", True, False),
    ("GET", "/api/install/log", "get_api_install_log", True, False),
    ("GET", "/api/tasks", "get_api_tasks", True, False),
    ("GET", "/api/tasks/diagnostics", "get_api_tasks_diagnostics", True, False),
    ("GET", "/api/logs", "get_api_logs", True, False),
    ("GET", "/api/qrcode", "get_api_qrcode", True, False),
    ("GET", "/api/qrcode.png", "get_api_qrcode_png", True, False),
    ("GET", "/api/config", "get_api_config", True, False),
    ("GET", "/api/form", "get_api_form", True, False),
    ("GET", "/api/schedule", "get_api_schedule", True, False),
    ("GET", "/logout", "get_logout", True, False),
    ("POST", "/login", "post_login", False, False),
    ("POST", "/api/nav/click", "post_api_nav_click", True, False),
    ("POST", "/api/backup", "post_api_backup", True, False),
    ("POST", "/api/uninstall", "post_api_uninstall", True, False),
    ("POST", "/api/network", "post_api_network", True, False),
    ("POST", "/api/client_update/download", "post_api_client_update_download", True, False),
    ("POST", "/api/upload/banner", "post_api_upload_banner", True, False),
    ("POST", "/api/workflow/new", "post_api_workflow_new", True, False),
    ("POST", "/api/workflow/delete", "post_api_workflow_delete", True, False),
    ("POST", "/api/install/start", "post_api_install_start", True, False),
    ("POST", "/api/account/relogin", "post_api_account_relogin", True, False),
    ("POST", "/api/account/start/login", "post_api_account_start_login", True, True),
    ("POST", "/api/account/start/clear", "post_api_account_start_clear", True, True),
    ("POST", "/api/account/game/preferred-platform", "post_api_account_game_preferred_platform", True, True),
    ("POST", "/api/account/game/authorization", "post_api_account_game_authorization", True, True),
    ("POST", "/api/account/game/authorization/revoke", "post_api_account_game_authorization_revoke", True, True),
    ("POST", "/api/account/game/login", "post_api_account_game_login", True, True),
    ("POST", "/api/account/game/relogin", "post_api_account_game_relogin", True, True),
    ("POST", "/api/account/game/clear", "post_api_account_game_clear", True, True),
    ("POST", "/api/account/prelogin", "post_api_account_prelogin", True, False),
    ("POST", "/api/accounts/save", "post_api_accounts_save", True, False),
    ("POST", "/api/accounts/switch", "post_api_accounts_switch", True, False),
    ("POST", "/api/account/clear", "post_api_account_clear", True, False),
    ("POST", "/api/task/start", "post_api_task_start", True, False),
    ("POST", "/api/task/stop", "post_api_task_stop", True, False),
    ("POST", "/api/schedule", "post_api_schedule", True, False),
    ("POST", "/api/values", "post_api_values", True, False),
    ("POST", "/api/form", "post_api_form", True, False),
    ("POST", "/api/config", "post_api_config", True, False),
    ("POST", "/api/settings", "post_api_settings", True, False),
    ("POST", "/api/settings/password", "post_api_settings_password", True, False),
    ("POST", "/api/update", "post_api_update", True, False),
)
