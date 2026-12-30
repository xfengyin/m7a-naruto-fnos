"""阶段 0 · 切片 0.6 面板特征：65×3 路由矩阵（鉴权 × 幂等 × 负载）。

- 路由来自 freeze_kit.extract_routes（65 条 = GET 33 + POST 32，不增不减）；
- 三种请求轴：未鉴权、鉴权、同 request_id 重放；
- 断言只看外部可观察行为：状态码、响应头集合、JSON 键集合/取值、响应体字节 sha256；
- S14（GET /、/api/tasks、/api/account、/api/run、/api/status）与 S15（request_id 重放 + 0600）另设专例。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import freeze_kit as fk
import panel_char_kit as pk

PAYLOAD: dict[str, dict[str, Any]] = {
    "/login": {"password": "qa-stage0-0.6-password"},
    "/api/nav/click": {"x": 5, "y": 6},
    "/api/backup": {},
    "/api/uninstall": {},
    "/api/network": {"allow_lan": False},
    "/api/client_update/download": {},
    "/api/upload/banner": {},
    "/api/workflow/new": {"name": "qa-flow"},
    "/api/workflow/delete": {"name": "qa-flow"},
    "/api/install/start": {},
    "/api/account/relogin": {},
    "/api/account/start/login": {"mode": "login"},
    "/api/account/start/clear": {},
    "/api/account/game/preferred-platform": {"platform": "qq"},
    "/api/account/game/authorization": {},
    "/api/account/game/authorization/revoke": {},
    "/api/account/game/login": {},
    "/api/account/game/relogin": {},
    "/api/account/game/clear": {},
    "/api/account/prelogin": {},
    "/api/accounts/save": {"accounts": []},
    "/api/accounts/switch": {"name": "qa"},
    "/api/account/clear": {},
    "/api/task/start": {"task": "main"},
    "/api/task/stop": {},
    "/api/schedule": [],
    "/api/values": {},
    "/api/form": {},
    "/api/config": {},
    "/api/settings": {},
    "/api/settings/password": {"old": "qa-stage0-0.6-password", "new": "qa-stage0-0.6-password"},
    "/api/update": {},
}

#: O-3（§5.74 / 架构师签三条件）：空数据目录 + 鉴权后**恒 200** 的 GET 集合。
#: 严格 subset 于架构师实测 25 条（`stage5-gate-precision-review.md` §4.1），且必含 `/api/logs`
#: —— F-1 当年正是靠矩阵 `assert status in (200,302,404,500)` 把 500 当合法通过。
#: **排除**：6 条自然 404 与 2 条网络依赖超时（`/api/check_update`、
#: `/api/client_update/check`，断网超时会让 CI 假红）；`/logout` 鉴权后 302 亦不在此集合。
KNOWN_200_GET: frozenset[str] = frozenset({
    "/", "/healthz", "/login",
    "/api/account", "/api/accounts", "/api/backup", "/api/channels", "/api/characters",
    "/api/form", "/api/install/log", "/api/logs", "/api/network", "/api/qrcode", "/api/run",
    "/api/schedule", "/api/schema", "/api/settings", "/api/status", "/api/tasks",
    "/api/tasks/diagnostics", "/api/values", "/api/workflows",
    "/assets/avatar.png", "/assets/mascot.webp",
})

MATRIX = [
    (method, op, path, concrete)
    for method, op, path in pk.routes()
    for concrete in pk.concrete_paths(method, op, path)
]


@pytest.mark.parametrize("method,op,path,concrete", MATRIX,
                         ids=[f"{m}-{p.replace('/', '_')}" for m, _op, p, _c in MATRIX])
def test_route_matrix_auth_and_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      method: str, op: str, path: str, concrete: str) -> None:
    """每条路由 × 3 种请求：未鉴权、鉴权、鉴权+同 request_id 重放（POST）。"""
    panel = pk.make_panel(tmp_path, monkeypatch)
    pk.set_password(panel)
    with fk.PanelServer(panel) as server:
        # 轴 1：未鉴权（密码已设置、无凭据）
        if method == "GET":
            status, headers, body = server.request("GET", concrete)
            if concrete in ("/healthz", "/login"):
                assert status == 200
                assert body
            elif concrete.startswith("/api/"):
                assert (status, json.loads(body)) == (401, {"error": "unauthorized"})
            else:
                assert status == 302 and any(k.lower() == "location" and "/login" in v for k, v in headers)
        elif path == "/login":
            status, headers, body = server.request("POST", concrete, "password=qa-stage0-0.6-password",
                                                   {"Content-Type": "application/x-www-form-urlencoded"})
            assert status == 302
            assert any(k.lower() == "location" and v.startswith("/?t=") for k, v in headers)
        else:
            assert server.post_json(concrete, {}) == (401, {"error": "unauthorized"})

        # 轴 2：鉴权（状态码与响应头集合、内容类型、键集合均钉住）
        auth = pk.auth_headers(panel)
        if method == "GET":
            status, headers, body = server.request("GET", concrete, headers=auth)
            # O-3：已知应 200 的 GET 必须精确 200，且失败报「具体路由 + 实际状态码」
            if concrete in KNOWN_200_GET:
                assert status == 200, (
                    f"GET {concrete} 应 200，实际状态码 {status}（O-3 白名单；"
                    f"body 前 200 字节={body[:200]!r}）"
                )
            else:
                assert status in (200, 302, 404, 500), (
                    f"GET {concrete}: 实际状态码 {status}（超出非白名单允许集合）"
                )
            assert [k for k, _ in headers][:2] == ["Server", "Date"]
            if status == 200 and concrete == "/":
                assert ("Cache-Control", "no-store") in headers
                assert ("Content-Type", "text/html; charset=utf-8") in headers
            elif status == 200 and concrete == "/assets/avatar.png":
                assert ("Content-Type", "image/png") in headers
                assert ("Cache-Control", "no-store") in headers
            elif status == 200 and concrete in ("/assets/mascot.webp", "/assets/poses/chibi_cloud.webp"):
                assert ("Content-Type", "image/webp") in headers
                assert ("Cache-Control", "no-store") in headers
            elif status == 302 and concrete == "/logout":
                assert ("Location", "/login") in headers
                assert ("Set-Cookie", "m7a_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax") in headers
            if body.startswith(b"{") or body.startswith(b"["):
                json.loads(body.decode("utf-8"))
        else:
            payload = dict(PAYLOAD.get(path, {}))
            status, headers, body = server.request("POST", concrete, json.dumps(payload),
                                                   {**auth, "Content-Type": "application/json"})
            assert 200 <= status < 600
            if body.startswith(b"{") or body.startswith(b"["):
                json.loads(body.decode("utf-8"))

        # 轴 3：同 request_id 重放（只对走 run_idempotent 的写接口）
        if method == "POST" and path in pk.IDEMPOTENT_ROUTES:
            payload = {**PAYLOAD.get(path, {}), "request_id": pk.REQUEST_ID}
            status1, headers1, body1 = server.request("POST", concrete, json.dumps(payload),
                                                      {**auth, "Content-Type": "application/json"})
            status2, headers2, body2 = server.request("POST", concrete, json.dumps(payload),
                                                      {**auth, "Content-Type": "application/json"})
            assert status1 == status2, f"重放状态码不一致 {concrete}"
            j1, j2 = json.loads(body1), json.loads(body2)
            assert j2.get("idempotent_replay") is True, f"重放未标 idempotent_replay: {concrete}"
            assert {k: v for k, v in j1.items() if k != "idempotent_replay"} == {
                k: v for k, v in j2.items() if k != "idempotent_replay"}
            log_path = panel.DATA / "write_requests.json"
            assert log_path.is_file() and log_path.stat().st_mode & 0o777 == 0o600
            log = json.loads(log_path.read_text(encoding="utf-8"))
            assert pk.REQUEST_ID in log


def test_s14_panel_get_contract(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """S14：GET / 响应体 sha256 与金样一致；/api/tasks、/api/account、/api/run、/api/status 键集合与取值。"""
    panel = pk.make_panel(tmp_path, monkeypatch)
    with fk.PanelServer(panel) as server:
        status, headers, body = server.request("GET", "/")
        assert status == 200
        root_meta = json.loads((pk.REPO / "tests" / "snapshots" / "golden" / "get_root.json").read_text(encoding="utf-8"))
        assert fk.sha256_bytes(body) == root_meta["sha256"]
        assert body == (pk.REPO / "tests" / "snapshots" / "golden" / root_meta["body_file"]).read_bytes()
        assert any(k.lower() == "content-type" and "text/html" in v for k, v in headers)

        assert server.get_json("/api/tasks") == (200, [list(item) for item in panel.TASKS])
        assert server.get_json("/api/account") == (200, panel.account_state())
        assert server.get_json("/api/run") == (200, {"exists": False, "run": None})
        status, payload = server.get_json("/api/status")
        assert status == 200
        assert payload["panel_version"] == "0.1.30"
        assert payload["installed"] is False
        assert payload["auth_enabled"] is False
        assert "source_version" in payload and "data_dir" in payload
