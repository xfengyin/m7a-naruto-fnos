"""schema 生成器等价性守卫（PR-5-2 / 阶段 5）。

**为什么要有这个文件**：`app/panel/gen_schema_runtime.py` 是设备上的生成器，CI 从来没有跑过它
（`grep gen_schema ci.yml` 为空），所以阶段 5 拆 `build()` 时「拆完还等价」只能靠人眼。
本文件用一棵**合成 SRC 夹具树**（`tests/fixtures/schema_src/`）替身真实上游源码
（真实输入 `module/content_pages.py` / `module/settings_registry.py` 不在本仓），
生成结果与金样 `tests/fixtures/schema_expected.json` **逐字节比对** → CI 有了机器判据。

夹具刻意覆盖 `build()` 的全部分支：role=state / 空 keys / state_keys 排除 / DROP 与 VERIFY 过滤 /
len(kept)==1 与 >1 的 label / instance_names 与点号子键 / CHOICES hit / OPTION_OVERRIDES hit /
infer_type 六个出口（select / switch / number / complex / password / text）/ OPTION_ALLOW 过滤 /
script_path / ui_theme / LOCKED / VISIBILITY / LABEL_OVERRIDES / HELP_OVERRIDES /
page 不在 pages_meta（continue）/ echo 页追加 / 空组页丢弃。

**判据**：`build()` 输出 == 金样字节（sha256 `621ecd62e2900d2a38d7816df129eec4cb58a3b8c00c1cadbaea6c923ff1aa3a`）。
**负控**：改一处行为（`LABEL_OVERRIDES`）→ 输出必与金样不同（证明比较有牙齿，不是摆设）。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "schema_src"
GOLDEN = ROOT / "tests" / "fixtures" / "schema_expected.json"
GEN = ROOT / "app" / "panel" / "gen_schema_runtime.py"


def _load(monkeypatch, out_path: Path):
    monkeypatch.setenv("NARUTO_SRC", str(FIXTURE))
    monkeypatch.setenv("NARUTO_SCHEMA_OUT", str(out_path))
    spec = importlib.util.spec_from_file_location("gen_schema_under_test", str(GEN))
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def test_build_matches_golden(tmp_path: Path, monkeypatch) -> None:
    """夹具 → 生成输出必须与金样逐字节相同（含 stdout 计数行）。"""
    out = tmp_path / "schema.json"
    mod = _load(monkeypatch, out)
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        mod.build()
    got = out.read_bytes()
    want = GOLDEN.read_bytes()
    assert got == want, (
        "schema 生成输出与金样不一致：\n  got  sha=%s (%d B)\n  want sha=%s (%d B)"
        % (__import__("hashlib").sha256(got).hexdigest()[:16], len(got),
           __import__("hashlib").sha256(want).hexdigest()[:16], len(want))
    )
    assert "pages: 3 fields: 24 skipped: 4" in buf.getvalue(), buf.getvalue()


def test_golden_is_sensitive_to_behavior_change(tmp_path: Path, monkeypatch) -> None:
    """负控：改一处行为（LABEL_OVERRIDES 一个标签）→ 输出必与金样不同（证明比较有牙齿）。"""
    out = tmp_path / "schema.json"
    mod = _load(monkeypatch, out)
    # 用**下标赋值**而不是 `mod.X = ...`：`mod` 是 module_from_spec 的返回值，
    # 属性赋值会被 `gen_stub_names` 记成「对入口的桩」，从而改动 0.6 冻结的 26 桩契约
    mod.LABEL_OVERRIDES["log_level"] = "被改过的标签"
    with contextlib.redirect_stdout(io.StringIO()):
        mod.build()
    assert out.read_bytes() != GOLDEN.read_bytes(), "改了一处行为，金样比对却仍然通过（判据没有牙齿）"


def test_fixture_is_complete_for_branch_coverage(tmp_path: Path, monkeypatch) -> None:
    """夹具必须覆盖 build() 的关键形态（否则「等价」只是在测一条窄路径）。"""
    out = tmp_path / "schema.json"
    mod = _load(monkeypatch, out)
    with contextlib.redirect_stdout(io.StringIO()):
        mod.build()
    import json

    data = json.loads(out.read_text(encoding="utf-8"))
    fields = [f for p in data["pages"] for g in p["groups"] for f in g["fields"]]
    types = {f["type"] for f in fields}
    assert {"kv_select", "select", "switch", "number", "password", "text", "schedule"} <= types, sorted(types)
    assert any(f.get("visible_if") for f in fields), "visible_if 分支未覆盖"
    assert any(f.get("choices") for f in fields), "choices 分支未覆盖"
    # LOCKED / complex / role=state / 空 keys 共 4 条被跳过
    assert len(fields) == 24
    assert any(f["key"] == "build_target_scheme" for f in fields)
    # LOCKED(`control_backend`) 与「页不在 pages_meta」(`external_key`) 必须被丢弃；
    # `scheduled_tasks` 由 SPECIAL 映射成 schedule 类型，**保留**（不是 complex、不受 DROP 约束）
    assert not any(f["key"] in ("control_backend", "external_key") for f in fields)
    assert any(f["key"] == "scheduled_tasks" and f["type"] == "schedule" for f in fields)
