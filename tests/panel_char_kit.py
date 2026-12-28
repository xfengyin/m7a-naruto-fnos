"""阶段 0 · 切片 0.6 面板特征公共夹具：65 条路由 × 3 种请求的矩阵驱动与金样。

不修改既有测试与 app/：
- 复用 0.2 的 freeze_kit.load_panel / PanelServer / extract_routes / stub_names；
- 路由清单取自 do_GET/do_POST 的 AST 提取，不手写、不绑定行号；
- 三条请求轴：未鉴权（密码已设置，无 Cookie/Bearer → 401/302）、鉴权最小负载（GET 200 JSON/HTML/text、
  POST 按公开入口实际状态码）、同 request_id 重放（写接口幂等）；
- `_matrix_golden()` 返回外部可观察的 (status, shape) 金样，供矩阵用例逐项比对。
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

import freeze_kit as fk

REPO = Path(__file__).resolve().parents[1]
ROUTES_GOLDEN = REPO / "tests" / "snapshots" / "golden" / "routes.json"
INDEX_SHA_GOLDEN = REPO / "tests" / "snapshots" / "golden" / "index.sha256"
REQUEST_ID = "qa-stage0-0.6-replay"
IDEMPOTENT_ROUTES = frozenset({
    "/api/account/start/login", "/api/account/start/clear",
    "/api/account/game/preferred-platform", "/api/account/game/authorization",
    "/api/account/game/authorization/revoke", "/api/account/game/login",
    "/api/account/game/relogin", "/api/account/game/clear",
})
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def routes() -> list[tuple[str, str, str]]:
    return fk.extract_routes(fk.PANEL_PY.read_text(encoding="utf-8"))


def concrete_paths(method: str, op: str, path: str) -> list[str]:
    """把 startswith 分支展开成具体样本（认证前缀与静态资源各取一个实际存在的落点）。"""
    if op == "==":
        return [path]
    if method == "GET" and path == "/api/":
        return ["/api/status"]
    if method == "GET" and path == "/assets/poses/":
        poses = sorted((fk.PANEL_DIR / "assets" / "poses").glob("*.webp"))
        return ["/assets/poses/" + poses[0].name] if poses else ["/assets/poses/missing.webp"]
    return [path]


def shape_of(status: int, headers: list[tuple[str, str]], body: bytes) -> dict[str, Any]:
    """只记录外部可观察的形状：status、内容类型、是否 JSON 及键集合、响应体 sha256（按需）。"""
    ct = next((v for k, v in headers if k.lower() == "content-type"), "")
    result: dict[str, Any] = {"status": status, "content_type": ct}
    if body.startswith(b"{") or body.startswith(b"["):
        try:
            data = json.loads(body.decode("utf-8"))
            result["json"] = True
            result["kind"] = "object" if isinstance(data, dict) else "array"
            if isinstance(data, dict):
                result["keys"] = sorted(data.keys())
            return result
        except (ValueError, UnicodeDecodeError):
            pass
    result["json"] = False
    result["body_sha256"] = hashlib.sha256(body).hexdigest()
    result["body_len"] = len(body)
    return result


def auth_headers(panel: Any) -> dict[str, str]:
    """密码已设置时，构造合法 Bearer token（不改 app/）。"""
    return {"Authorization": "Bearer " + panel.session_token()}


def make_panel(tmp_path: Path, monkeypatch: Any) -> Any:
    """空数据目录下加载 panel.py；用于 65×3 矩阵与 S14/S15。"""
    monkeypatch.setenv("NARUTO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("NARUTO_APP_DEST", str(fk.APP_DIR))
    return fk.load_panel(tmp_path)


def set_password(panel: Any) -> None:
    """写 0600 密码文件，让 is_authed 进入鉴权判定（面板真实行为）。"""
    panel.PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
    panel.PASSWORD_FILE.write_text("qa-stage0-0.6-password", encoding="utf-8")
    panel.PASSWORD_FILE.chmod(0o600)
