"""阶段 3a 契约：`panel_kit.host` 的三种加载方式可读性 + 26 桩晚绑定 call_count（PR-3a-1 交付）。

依据：技术方案 §2.3（导入机制七条约束：入口末尾 `bind_host(globals())`、模块级零 I/O）、
清单 `stage3a-extraction-list.md` §3.3、CHIEF-rulings §5.34 第 1/2 条。

守卫目标：`bind_host` 必须绑定**入口命名空间字典**（`globals()`），
- 三种加载方式（① pytest 正常 import / ② `spec_from_file_location` 无包加载 / ③ `__main__` 脚本）
  下 `panel_kit.host.<name>` 都能取到，且与入口模块属性**同一对象**；
- 晚绑定：测试对 `panel.<name>` 的 monkeypatch 经 `host` 立即可见（调用计数如实增加）；
- 未绑定时抛 `AttributeError`（不得抛 KeyError）。

不改任何既有测试与 app/ 行为（本文件只读/打桩）。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import freeze_kit as fk  # noqa: E402

REPO = fk.REPO
APP_DIR = fk.APP_DIR
PANEL_PY = fk.PANEL_PY
STUB_NAMES = fk.stub_names()


def _subprocess_python(code: str, data_dir: Path, *, panel_kit_path: bool = False) -> subprocess.CompletedProcess:
    """在「PYTHONPATH=app、cwd 在别处」的 CI 等价上下文里跑一段 Python。

    `panel_kit_path=True` 时额外把 `app/panel` 放进 PYTHONPATH，供「未绑定 host」用例直接
    `import panel_kit`（该模式下不能同时依赖 `from panel import panel`：普通模块 panel.py
    会压过命名空间包，这是 PEP 420 的既有优先级）。
    """
    env = dict(os.environ)
    paths = [str(APP_DIR)] + ([str(APP_DIR / "panel")] if panel_kit_path else [])
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env["NARUTO_DATA_DIR"] = str(data_dir)
    env["NARUTO_APP_DEST"] = str(APP_DIR)
    return subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env=env,
        cwd=str(data_dir), timeout=180,
    )


# ---------------------------------------------------------------------------
# ① pytest 正常 import（`from panel import panel`）
# ---------------------------------------------------------------------------

def test_pythonpath_import_host_reads_all_stubs(tmp_path: Path) -> None:
    """方式①：PYTHONPATH=app 下 `from panel import panel`，host 读到全部 26 桩名且同一对象。"""
    code = textwrap.dedent(
        """
        import json
        from panel import panel as p
        import panel_kit.host as h
        names = json.loads(%r)
        print(json.dumps({
            "bound": h.bound(),
            "missing": [n for n in names if not hasattr(h, n)],
            "mismatch": [n for n in names if getattr(h, n, None) is not getattr(p, n, None)],
            "count": len(names),
        }))
        """
    ) % json.dumps(STUB_NAMES)
    proc = _subprocess_python(code, tmp_path)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["bound"] is True, data
    assert data["count"] == 26, data
    assert data["missing"] == [], data
    assert data["mismatch"] == [], data


# ---------------------------------------------------------------------------
# ② spec_from_file_location 无包加载（18 个既有测试文件用的方式；F-A 的根因模式）
# ---------------------------------------------------------------------------

def test_spec_loading_host_reads_all_stubs(tmp_path: Path) -> None:
    """方式②：按路径 exec_module 加载（不进 sys.modules），host 仍读到全部 26 桩名。"""
    panel = fk.load_panel(tmp_path)
    import panel_kit.host as host  # noqa: PLC0415  （加载之后再取，确保绑定已生效）

    assert host.bound() is True
    missing = [n for n in STUB_NAMES if not hasattr(host, n)]
    mismatch = [n for n in STUB_NAMES if getattr(host, n) is not getattr(panel, n)]
    assert missing == []
    assert mismatch == []


# ---------------------------------------------------------------------------
# ③ `__main__` 脚本方式（与 `python3 panel.py` 同一形态；拦在建监听端口之前）
# ---------------------------------------------------------------------------

def test_script_mode_host_reads_all_stubs(tmp_path: Path) -> None:
    """方式③：以 `__main__` 执行 panel.py（拦掉 ThreadingHTTPServer），host 读到全部 26 桩名。"""
    code = textwrap.dedent(
        """
        import http.server
        import json
        import sys
        from pathlib import Path

        class _Stop(Exception):
            pass

        class _Server(http.server.ThreadingHTTPServer):
            def __init__(self, *args, **kwargs):
                raise _Stop()

        http.server.ThreadingHTTPServer = _Server
        path = Path(%r)
        namespace = {"__name__": "__main__", "__file__": str(path), "__builtins__": __builtins__}
        try:
            exec(compile(path.read_text(encoding="utf-8"), str(path), "exec"), namespace)
        except _Stop:
            pass
        import panel_kit.host as h
        names = json.loads(%r)
        print(json.dumps({
            "bound": h.bound(),
            "missing": [n for n in names if not hasattr(h, n)],
            "mismatch": [n for n in names if getattr(h, n, None) is not namespace.get(n)],
        }))
        """
    ) % (str(PANEL_PY), json.dumps(STUB_NAMES))
    proc = _subprocess_python(code, tmp_path)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["bound"] is True, data
    assert data["missing"] == [], data
    assert data["mismatch"] == [], data


# ---------------------------------------------------------------------------
# 26 桩晚绑定 call_count 契约（经 host 调用 → 打到 monkeypatch 的桩上）
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", STUB_NAMES)
def test_host_late_binding_call_count(name: str, tmp_path: Path) -> None:
    """逐个桩名：patch `panel.<name>` 后 `host.<name>` 同一对象，经 host 调用计数 +1。"""
    panel = fk.load_panel(tmp_path)
    import panel_kit.host as host  # noqa: PLC0415

    calls: list[tuple[tuple, dict]] = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))
        return None

    setattr(panel, name, recorder)
    try:
        assert getattr(host, name) is recorder, "host 未晚绑定到被 patch 的桩"
        getattr(host, name)("probe")
        assert len(calls) == 1, "经 host 的调用没有打到桩上（call_count=%d）" % len(calls)
    finally:
        delattr(panel, name)


# ---------------------------------------------------------------------------
# 未绑定语义：AttributeError（不是 KeyError）
# ---------------------------------------------------------------------------

def test_host_unbound_raises_attribute_error(tmp_path: Path) -> None:
    """未绑定任何入口时读桩名必须是 AttributeError（方案 §2.3：不得抛 KeyError）。"""
    code = textwrap.dedent(
        """
        import json
        import panel_kit.host as h
        try:
            h.now_text
        except AttributeError:
            print(json.dumps({"kind": "AttributeError", "bound": h.bound()}))
        except KeyError:
            print(json.dumps({"kind": "KeyError"}))
        else:
            print(json.dumps({"kind": "none"}))
        """
    )
    proc = _subprocess_python(code, tmp_path, panel_kit_path=True)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout.strip().splitlines()[-1])
    assert data["kind"] == "AttributeError", data
    assert data["bound"] is False


# ---------------------------------------------------------------------------
# ��禁 P-2 名单与 tests/ci-stub-names.json 单一事实源一致
# ---------------------------------------------------------------------------

def test_gate_stub_names_constant_matches_json() -> None:
    """门禁脚本的兜底常量必须与 `tests/ci-stub-names.json` 完全一致（防漂移）。"""
    sys.path.insert(0, str(REPO / "scripts"))
    import check_layering  # noqa: PLC0415

    assert check_layering.PANEL_STUB_NAMES == frozenset(STUB_NAMES)
    assert len(check_layering.PANEL_STUB_NAMES) == 26
