"""0.1.19 后端审计补齐单测：/api/nav/click 每次请求都写审计行（含失败分支）。

0.1.15 只在成功转发时写 DATA/logs/cdp-input.log，403/400/503/502 全不留痕——
故障无现场可查（前端 #W4 配套后端项）。本组用例钉死：
- 403（manual_nav 关）→ result=403_manual_nav_off，x/y=-1；
- 400（参数非法 / 坐标为负）→ result=400_bad_args；
- 503（无 CDP 端口）→ result=503_no_cdp；
- 502（无 start.qq.com 页 / 转发失败）→ result=502_no_target；
- 成功 → result=ok（沿用 manual_click 行格式）；
- 审计行只含 ts/x/y/result，无页面内容/URL/二维码/账号密码等敏感字段。
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import re
from pathlib import Path

AUDIT_RE = re.compile(
    r"^manual_click ts=\S+ \S+ x=-?\d+ y=-?\d+ source=manual result=\S+$")


def load_panel(tmp: Path) -> object:
    os.environ["NARUTO_DATA_DIR"] = str(tmp)
    spec = importlib.util.spec_from_file_location(
        "panel_mod", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def _fake_handler(panel: object, body: str) -> object:
    """模拟 BaseHTTPRequestHandler 的最小实例（do_POST 的 /api/nav/click 分支）。"""

    class Fake:
        def __init__(self) -> None:
            self.path = "/api/nav/click"
            self.headers = {"Content-Length": str(len(body))}
            self.rfile = io.BytesIO(body.encode("utf-8"))
            self.sent = None

        def is_authed(self) -> bool:
            return True

        def read_body(self, limit: int = 1024 * 1024) -> str:
            length = int(self.headers.get("Content-Length") or 0)
            if length > limit:
                return ""
            return self.rfile.read(length).decode("utf-8", "replace")

        def send_text(self, status: int, text: str, ctype: str | None = None,
                      headers: dict | None = None) -> None:
            self.sent = (status, text)

        def send_json(self, status: int, payload: dict) -> None:
            self.sent = (status, payload)

        def redirect(self, location: str, cookie: str | None = None) -> None:  # pragma: no cover
            self.sent = (302, location)

    return Fake()


def _audit_lines(tmp: Path) -> list[str]:
    log = tmp / "logs" / "cdp-input.log"
    if not log.is_file():
        return []
    return log.read_text(encoding="utf-8").splitlines()


def test_nav_audit_403_written(tmp_path: Path) -> None:
    """manual_nav 未开启（403）也必须写审计：result=403_manual_nav_off，x/y=-1。"""
    panel = load_panel(tmp_path)
    assert panel.manual_nav_enabled() is False  # 默认关
    h = _fake_handler(panel, "{}")
    panel.Handler.do_POST(h)  # type: ignore[attr-defined]
    assert h.sent and h.sent[0] == 403
    lines = _audit_lines(tmp_path)
    assert lines, "403 也必须写审计行（不留痕回归）"
    assert any("result=403_manual_nav_off" in l and "x=-1 y=-1" in l for l in lines)


def test_nav_audit_400_bad_args_written(monkeypatch, tmp_path: Path) -> None:
    """参数非法（400）→ result=400_bad_args（x/y=-1）；坐标为负 → 同码但带实际坐标。"""
    panel = load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    h = _fake_handler(panel, "{}")  # 缺 x/y
    panel.Handler.do_POST(h)  # type: ignore[attr-defined]
    assert h.sent and h.sent[0] == 400
    lines = _audit_lines(tmp_path)
    assert any("result=400_bad_args" in l and "x=-1 y=-1" in l for l in lines)
    h2 = _fake_handler(panel, '{"x": -5, "y": 10}')  # 坐标为负
    panel.Handler.do_POST(h2)  # type: ignore[attr-defined]
    assert h2.sent and h2.sent[0] == 400
    lines2 = _audit_lines(tmp_path)
    assert any("result=400_bad_args" in l and "x=-5 y=10" in l for l in lines2)


def test_nav_audit_503_no_cdp_written(monkeypatch, tmp_path: Path) -> None:
    """无 CDP 端口（503）→ result=503_no_cdp。"""
    panel = load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    monkeypatch.setattr(panel, "_debug_port", lambda: None)
    h = _fake_handler(panel, '{"x": 10, "y": 20}')
    panel.Handler.do_POST(h)  # type: ignore[attr-defined]
    assert h.sent and h.sent[0] == 503
    assert any("result=503_no_cdp" in l and "x=10 y=20" in l for l in _audit_lines(tmp_path))


def test_nav_audit_502_no_target_written(monkeypatch, tmp_path: Path) -> None:
    """无 start.qq.com 页 / 转发失败（502）→ result=502_no_target。"""
    panel = load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    monkeypatch.setattr(panel, "_debug_port", lambda: 9222)
    monkeypatch.setattr(panel, "_ws_click", lambda port, x, y: False)
    h = _fake_handler(panel, '{"x": 30, "y": 40}')
    panel.Handler.do_POST(h)  # type: ignore[attr-defined]
    assert h.sent and h.sent[0] == 502
    assert any("result=502_no_target" in l and "x=30 y=40" in l for l in _audit_lines(tmp_path))


def test_nav_audit_ok_written(monkeypatch, tmp_path: Path) -> None:
    """成功转发（200）→ result=ok（沿用 manual_click 行格式）。"""
    panel = load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    monkeypatch.setattr(panel, "_debug_port", lambda: 9222)
    monkeypatch.setattr(panel, "_ws_click", lambda port, x, y: True)
    h = _fake_handler(panel, '{"x": 320, "y": 180}')
    panel.Handler.do_POST(h)  # type: ignore[attr-defined]
    assert h.sent and h.sent[0] == 200
    lines = _audit_lines(tmp_path)
    assert any("result=ok" in l and "x=320 y=180" in l for l in lines)


def test_nav_audit_lines_no_sensitive_fields(monkeypatch, tmp_path: Path) -> None:
    """审计行只含 ts/x/y/result（严格格式），无 URL/二维码/账号密码等敏感字段。"""
    panel = load_panel(tmp_path)
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    monkeypatch.setattr(panel, "_debug_port", lambda: 9222)
    monkeypatch.setattr(panel, "_ws_click", lambda port, x, y: False)
    # 依次触发 400(负坐标) / 403 由关开关重载触发 / 502
    panel.Handler.do_POST(_fake_handler(panel, '{"x": -1, "y": 2}'))  # type: ignore[attr-defined]
    monkeypatch.delenv("NARUTO_MANUAL_NAV", raising=False)
    panel.Handler.do_POST(_fake_handler(panel, "{}"))  # type: ignore[attr-defined]
    monkeypatch.setenv("NARUTO_MANUAL_NAV", "1")
    panel.Handler.do_POST(_fake_handler(panel, '{"x": 5, "y": 6}'))  # type: ignore[attr-defined]
    lines = _audit_lines(tmp_path)
    assert len(lines) >= 3
    for line in lines:
        assert AUDIT_RE.match(line), f"审计行格式不符：{line!r}"
        assert "start.qq.com" not in line
        assert "qrcode" not in line
        assert "url=" not in line
        assert "密码" not in line and "token" not in line
