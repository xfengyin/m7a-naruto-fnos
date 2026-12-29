#!/usr/bin/env python3
"""引擎分层门禁（阶段 2a）：engine 内部 import 方向与零 I/O 断言。

分层模型（层号小者不得依赖层号大者；同层允许）：
  L1 engine.browser*                        协议声明层（selenium 同名），零引擎依赖
  L2 engine.audit.* / engine.queue.* /
     engine.start_auth.{probes,qr_geometry,session_state,qr_files}
                                            纯函数与文件原子操作层（不依赖门面/闸门）
  L3 engine.start_auth.controller          登录闸层
  L4 engine.start_cloud                    门面层（浏览器生命周期 + 进游戏 + 闸门委托壳）
  L5 engine.task.* / engine.mfa.* / engine.mfa_gate /
     engine.game_login*                     任务与执行层

规则（全部 AST 定位，不钉行号——CHIEF-rulings §1.3）：
  L-1 browser.page 不得 import 任何 engine.*
  L-2 browser 包不得 import 任何 engine.*
  L-3 controller 不得 import engine.start_cloud
  L-4 qr_files  不得 import engine.start_cloud
  L-5 纯函数层不得 import engine.start_cloud / engine.start_auth.controller
  L-6 不得跨 ≥2 层「向上」依赖（层号增大方向）
  L-7 app/panel/** 不得 import engine.start_auth.controller
  L-8 L1/L2/L3 模块顶层不得有文件/网络写操作（导入期零 I/O）

豁免：
  engine/__init__.py -> engine.start_cloud  （包级公开 re-export，既有 API）
  同层互依（如 task.collect_batch -> task.collect）
  函数体内的延迟 import（与冻结守卫同口径）

用法：python3 scripts/check_layering.py [--self-test]
退出码：0 PASS；1 FAIL；2 SELF-ERROR
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _gate_kit import Requirement, Tree, emit, rel, run_selftest  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
LABEL = "ENGINE-LAYERING"
APP = ROOT / "app"

#: 分层映射（模块名 -> 层号）；未列出的 engine 子模块按其最近父包归类。
_LAYERS: dict[str, int] = {
    "engine": 0,
    "engine.browser": 1, "engine.browser.page": 1,
    "engine.audit": 2, "engine.audit.log": 2, "engine.audit.reasons": 2,
    "engine.queue": 2, "engine.queue.text": 2, "engine.queue.state_machine": 2,
    "engine.start_auth": 2, "engine.start_auth.probes": 2, "engine.start_auth.qr_geometry": 2,
    "engine.start_auth.session_state": 2, "engine.start_auth.qr_files": 2,
    "engine.start_auth.controller": 3,
    "engine.start_cloud": 4,
    "engine.task": 5, "engine.task.anchors": 5, "engine.task.detector": 5, "engine.task.flow": 5,
    "engine.task.pipeline": 5, "engine.task.pipelines": 5, "engine.task.collect": 5,
    "engine.task.collect_batch": 5, "engine.task.backfill": 5, "engine.task.executor": 5,
    "engine.task.runner": 5,
    "engine.mfa": 5, "engine.mfa.actions": 5, "engine.mfa.controller": 5, "engine.mfa.geometry": 5,
    "engine.mfa.live": 5, "engine.mfa.runner": 5, "engine.mfa.sources": 5,
    "engine.mfa_gate": 5, "engine.game_login": 5, "engine.game_login_cdp": 5,
}

#: 纯函数层全集（L-5 的扫描范围）
PURE_LAYER = frozenset(
    m for m, lv in _LAYERS.items()
    if lv == 2 and m not in ("engine.audit", "engine.queue", "engine.start_auth")
)

#: L-8：L1/L2/L3 模块顶层不得出现的调用名（写盘/联网/起进程）
_IO_CALLS = frozenset({
    "open", "makedirs", "mkdir", "remove", "unlink", "rmdir", "rename", "replace",
    "write_text", "write_bytes", "read_text", "read_bytes", "urlopen", "socket",
    "Popen", "run", "system", "chmod", "chown", "truncate",
})


def module_of(py: Path, app: Path | None = None) -> str:
    """app/engine/xxx/yyy.py -> engine.xxx.yyy（包 __init__ 归并到包名）。"""
    parts = py.relative_to(app or APP).with_suffix("").parts
    names = [p for p in parts[:-1] if p != "__init__"] + ([parts[-1]] if parts[-1] != "__init__" else [])
    return ".".join(names)


def layer_of(mod: str) -> int | None:
    if mod in _LAYERS:
        return _LAYERS[mod]
    # 未显式列出的子模块：取最长父前缀
    best = None
    for name, lv in _LAYERS.items():
        if mod.startswith(name + ".") and (best is None or len(name) > len(best[0])):
            best = (name, lv)
    return best[1] if best else None


def import_targets(py: Path) -> list[tuple[str, ast.AST]]:
    """该文件的 engine 内部 import 目标（模块限定名 + 节点，用于报告行号）。"""
    out: list[tuple[str, ast.AST]] = []
    for n in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
        if isinstance(n, ast.ImportFrom) and n.module and n.module.startswith("engine"):
            out.append((n.module, n))
        elif isinstance(n, ast.Import):
            for a in n.names:
                if a.name.startswith("engine"):
                    out.append((a.name, n))
    return out


def module_level_calls(tree: ast.Module) -> list[ast.Call]:
    """模块导入期会执行的调用：跳过函数体 / 类体 / lambda 体。"""
    out: list[ast.Call] = []

    def walk(node: ast.AST) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(child, ast.Call):
                out.append(child)
            walk(child)

    walk(tree)
    return out


def findings(root: Path) -> list[str]:
    out: list[str] = []
    app = root / "app"

    # L-1 / L-2：browser 层零引擎依赖
    for name in ("engine.browser", "engine.browser.page"):
        for py in sorted(app.rglob("*.py")):
            if module_of(py, app) != name:
                continue
            for tgt, node in import_targets(py):
                out.append(f"{rel(root, py)}:{node.lineno}: {name} 反向依赖 {tgt}（L1 协议层须零引擎依赖）")

    # L-3 / L-4：闸门层不得依赖门面（否则循环导入）
    for name in ("engine.start_auth.controller", "engine.start_auth.qr_files"):
        for py in sorted(app.rglob("*.py")):
            if module_of(py, app) != name:
                continue
            for tgt, node in import_targets(py):
                if tgt == "engine.start_cloud":
                    out.append(f"{rel(root, py)}:{node.lineno}: {name} 反向依赖 engine.start_cloud（会成环）")

    # L-5：纯函数层不得依赖门面/闸门
    for py in sorted(app.rglob("*.py")):
        if module_of(py, app) not in PURE_LAYER:
            continue
        for tgt, node in import_targets(py):
            if tgt in ("engine.start_cloud", "engine.start_auth.controller"):
                out.append(f"{rel(root, py)}:{node.lineno}: 纯函数层 {module_of(py, app)} 依赖 {tgt}（应为叶子）")

    # L-6：不得跨 ≥2 层向上依赖
    for py in sorted(app.rglob("*.py")):
        src_mod = module_of(py, app)
        if not src_mod.startswith("engine."):
            continue
        la = layer_of(src_mod)
        if la is None:
            continue
        for tgt, node in import_targets(py):
            lb = layer_of(tgt)
            if lb is None:
                continue
            if lb - la >= 2:
                out.append(f"{rel(root, py)}:{node.lineno}: {src_mod}(L{la}) 跨层依赖 {tgt}(L{lb})")

    # L-7：面板不得 import 闸门实现
    for py in sorted((app / "panel").rglob("*.py")):
        for tgt, node in import_targets(py):
            if tgt == "engine.start_auth.controller":
                out.append(f"{rel(root, py)}:{node.lineno}: 面板反向依赖闸门实现（应用门面）")

    # L-8：L1/L2/L3 模块顶层零 I/O 调用
    for py in sorted(app.rglob("*.py")):
        mod = module_of(py, app)
        lv = layer_of(mod)
        if lv is None or lv > 3:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for sub in module_level_calls(tree):
            fn = sub.func
            called = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            if called in _IO_CALLS:
                out.append(f"{rel(root, py)}:{sub.lineno}: 导入期调用 {called}()（L{lv} 须零 I/O）")
    return out


def anchors(root: Path) -> list[str]:
    """每个分层给一个「文件:行号」锚点（证明映射表未失效，且可被 CI 汇总解析）。"""
    seen: dict[int, str] = {}
    app = root / "app"
    for py in sorted((app / "engine").rglob("*.py")):
        lv = layer_of(module_of(py, app))
        if lv is None or lv in seen:
            continue
        tree = ast.parse(py.read_text(encoding="utf-8"))
        line = 1
        for n in tree.body:
            if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant):
                continue  # 跳过 module docstring
            line = n.lineno
            break
        seen[lv] = f"L{lv}={rel(root, py)}:{line}"
    return [seen[k] for k in sorted(seen)]


# ---------- 自测注入（复制真实树后在任意路径注入违规）----------

def _top_import_end(py: Path) -> int:
    """顶层 import 语句的最后行号（1-based）；没有则返回 docstring 之后。"""
    text = py.read_text(encoding="utf-8")
    tree = ast.parse(text)
    ends = [n.end_lineno for n in tree.body
            if isinstance(n, (ast.Import, ast.ImportFrom))]
    if ends:
        return max(ends)
    # 无 import：插在 module docstring 之后
    if tree.body and isinstance(tree.body[0], ast.Expr) and isinstance(tree.body[0].value, ast.Constant):
        return tree.body[0].end_lineno
    return 0


def _inject_lines(tmp: Path, rel_path: str, lines_to_add: list[str]) -> None:
    py = tmp / "app" / rel_path
    text = py.read_text(encoding="utf-8")
    block = "\n".join(lines_to_add) + "\n"
    if any(l.strip() and l in text for l in lines_to_add):
        return
    lines = text.splitlines(keepends=True)
    idx = _top_import_end(py)
    lines.insert(idx, block)
    py.write_text("".join(lines), encoding="utf-8")


def _inject_import(tmp: Path, rel_path: str, line: str) -> None:
    _inject_lines(tmp, rel_path, [line])


def _inject_top_io(tmp: Path, rel_path: str) -> None:
    # 门禁只做 AST 静态扫描，注入样本不会被执行；此处只需命中导入期调用黑名单。
    _inject_lines(tmp, rel_path, ["_open_probe = open('/tmp/__layering_probe__', 'w')"])


def main() -> int:
    if "--self-test" in sys.argv:
        positives = [
            ("L-1 browser.page 反向依赖 start_cloud",
             lambda t: _inject_import(t, "engine/browser/page.py", "from engine.start_cloud import START_URL")),
            ("L-2 browser 包反向依赖 audit.log",
             lambda t: _inject_import(t, "engine/browser/__init__.py", "from engine.audit.log import format_log_line")),
            ("L-3 controller 反向依赖 start_cloud",
             lambda t: _inject_import(t, "engine/start_auth/controller.py", "from engine.start_cloud import StartCloudController")),
            ("L-4 qr_files 反向依赖 start_cloud",
             lambda t: _inject_import(t, "engine/start_auth/qr_files.py", "from engine.start_cloud import invalidate_qr_file")),
            ("L-5 session_state 依赖闸门",
             lambda t: _inject_import(t, "engine/start_auth/session_state.py", "from engine.start_auth.controller import LoginGate")),
            ("L-6 queue.text 跨层依赖 runner",
             lambda t: _inject_import(t, "engine/queue/text.py", "from engine.task.runner import main")),
            ("L-7 面板反向依赖闸门实现",
             lambda t: _inject_import(t, "panel/panel.py", "from engine.start_auth.controller import LoginGate")),
            ("L-8 controller 导入期写盘",
             lambda t: _inject_top_io(t, "engine/start_auth/controller.py")),
        ]
        return run_selftest(LABEL, ROOT, findings, positives)
    return emit(LABEL, findings(ROOT), anchors(ROOT),
                "分层方向正确、无反向依赖与跨层依赖、L1–L3 导入期零 I/O",
                "引擎分层被破坏")


if __name__ == "__main__":
    sys.exit(main())
