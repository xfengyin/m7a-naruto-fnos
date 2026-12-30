"""阶段 4 · F-1 回归单测：`GET /api/logs` 有日志文件时必须 200。

对应缺陷 F-1（§5.69）：`panel_kit.services.accounts_state.clean_lines()` 用裸名 `ANSI_RE`
（定义在 `panel.py:307`），拆模块后命名空间没有它 → `NameError` → `clean_lines()` 抛错
→ `views/system.py:get_api_logs` 捕获后返回 **500**。真实用户路径：
「跑过一次任务 → 打开面板日志页」→ **必定 500**。

判据（行为等价）：
1. 有日志文件时返回 **200**，且 body 等于「清理后的日志文本」（`ANSI_RE` 转义被剥离）。
2. 无日志文件时返回 **200**，body 空，头部 `X-Log-File` 为空。
3. 清理不改正常文本，只剥离 ANSI 转义序列（断言 root cause）。

判据强度：**已证明**（直接调用 Handler，两条路径均有断言；见负控）。

注意：本测试走 `views/system.py` 真实 `Handler.do_GET`，与生产同一条调用链；
panel.py 经 `freeze_kit.load_panel` 按路径加载，`host.*` 晚绑定到该模块 globals，
所以 `host.ANSI_RE` 能正确解析（修复前为 `NameError`）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402
import panel_char_kit as pk  # noqa: E402

ANSI_RE = __import__("re").compile(r"\x1b\[[0-9;]*[A-Za-z]")
RAW = "line one\n\x1b[31mred\x1b[0m line two\nline three\n"
CLEANED = "line one\nred line two\nline three\n"


class _FakeHandler:
    """最小 HTTP handler：只给 `send_text`/`send_bytes`，够 `do_GET` 用。"""

    def __init__(self, path: str):
        self.path = path
        self.headers = {}
        self.command = "GET"
        self.sent = None

    def is_authed(self) -> bool:
        return True

    def send_text(self, status: int, text: str, ctype: str | None = None,
                  headers: dict | None = None) -> None:
        self.sent = ("text", status, text, headers or {})

    def send_bytes(self, status: int, data: bytes, content_type: str = "text/plain") -> None:
        self.sent = ("bytes", status, data, headers or {})

    def send_json(self, status: int, payload: dict) -> None:
        self.sent = ("json", status, payload, {})

    def redirect(self, location: str, cookie: str | None = None) -> None:  # pragma: no cover
        self.sent = ("redirect", 302, location, {})


def _get(panel, path: str):
    h = _FakeHandler(path)
    panel.Handler.do_GET(h)  # type: ignore[attr-defined]
    assert h.sent is not None, "do_GET 没有返回"
    return h.sent


def test_api_logs_with_log_file_returns_200(tmp_path: Path) -> None:
    """旧代码（裸名 `ANSI_RE`）在这条路径抛 NameError → 500，修复后 200。"""
    panel = fk.load_panel(tmp_path / "d")
    log_dir = Path(panel.DATA) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "run-20261230.log").write_text(RAW, encoding="utf-8")

    kind, status, body, headers = _get(panel, "/api/logs")

    assert kind == "text", ("预期 send_text，实际 %r" % (kind,))
    assert status == 200, ("预期 200，实际 %d：body=%r headers=%r" % (status, body, headers))
    assert body == CLEANED, ("ANSI 转义未剥离：%r" % body)
    assert headers.get("X-Log-File") == "run-20261230.log", ("头部丢失：%r" % headers)


def test_api_logs_no_log_file_returns_200_empty(tmp_path: Path) -> None:
    """无日志文件时返回 200、空 body、X-Log-File 空（现有行为不退化）。"""
    panel = fk.load_panel(tmp_path / "d2")
    kind, status, body, headers = _get(panel, "/api/logs")
    assert status == 200, status
    assert body == "", repr(body)
    assert headers.get("X-Log-File") == "", repr(headers)


def test_clean_lines_identical_with_and_without_ansi(tmp_path: Path) -> None:
    """`clean_lines` 对不含转义的文本原样返回（负控：不误伤正常日志）。"""
    from panel_kit.services.accounts_state import clean_lines  # noqa: E402
    panel = fk.load_panel(tmp_path / "d3")
    panel.DATA.mkdir(parents=True, exist_ok=True)
    plain = "alpha\nbeta\ngamma\n"
    (Path(panel.DATA) / "task.log").write_text(plain, encoding="utf-8")
    assert clean_lines(Path(panel.DATA) / "task.log", 10) == ["alpha\n", "beta\n", "gamma\n"]

def test_api_logs_matrix_shape_with_log_file(tmp_path: Path, monkeypatch) -> None:
    """**矩阵的「有日志文件」形态**（§5.69 第 4 条）：真实 HTTP 服务 + 真实 Handler + 已落盘日志。

    矩阵（tests/test_refactor_06_panel_routes.py）跑的是**空数据目录**，`/api/logs` 只走
    「无日志 → 200 空 body」分支，且断言只要求 200/302/404/500 之一 → F-1 的 500 在矩阵里
    **合法通过**。这条补的正是矩阵缺的那个形态：有日志文件时必须 200 且内容是清理后的文本。
    """
    panel = pk.make_panel(tmp_path, monkeypatch)
    log_dir = Path(panel.DATA) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    (log_dir / "run-20261230-1200.log").write_text(RAW, encoding="utf-8")
    with fk.PanelServer(panel) as srv:
        status, headers, body = srv.request("GET", "/api/logs")
    assert status == 200, ("有日志文件时 /api/logs 必须 200，实际 %d：%r" % (status, body[:200]))
    assert body.decode("utf-8") == CLEANED, ("响应体应为清理后文本，实际 %r" % body)
    header_map = {k.lower(): v for k, v in headers}
    assert header_map.get("x-log-file") == "run-20261230-1200.log", header_map


def test_api_logs_matrix_shape_without_log_file(tmp_path: Path, monkeypatch) -> None:
    """矩阵现状形态（空数据目录）不退化：200 + 空 body + X-Log-File 空。"""
    panel = pk.make_panel(tmp_path, monkeypatch)
    with fk.PanelServer(panel) as srv:
        status, headers, body = srv.request("GET", "/api/logs")
    assert status == 200, status
    assert body == b"", body
    header_map = {k.lower(): v for k, v in headers}
    assert header_map.get("x-log-file") == "", header_map
