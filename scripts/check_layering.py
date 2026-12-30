#!/usr/bin/env python3
"""引擎分层门禁（阶段 2a 起）：engine 内部 import 方向与零 I/O 断言。

分层模型（层号小者不得依赖层号大者；同层允许）：
  L1 engine.browser*                        协议声明层（selenium 同名），零引擎依赖
  L2 engine.audit.* / engine.queue.* /
     engine.start_auth.{probes,qr_geometry,session_state,qr_files}
                                            纯函数与文件原子操作层（不依赖门面/闸门）
  L3 engine.start_auth.controller / engine.enter_game.*  闸门层（登录闸 / 进游戏 / 回页）
  L4 engine.start_cloud                    门面层（闸门委托壳 + 状态初始化）
  L5 engine.task.* / engine.mfa.* / engine.mfa_gate /
     engine.game_login*                     任务与执行层

规则（全部 AST 定位，不钉行号——CHIEF-rulings §1.3）：
  L-1 browser.page 不得 import 任何 engine.*
  L-2 browser 包不得 import 任何 engine.*
  L-3 / L-4 闸门层（layer_of == 3，由 _LAYERS 派生）不得 import engine.start_cloud
  L-5 纯函数层不得 import engine.start_cloud / engine.start_auth.controller
  L-6 不得跨 ≥2 层「向上」依赖（层号增大方向）
  L-7 app/panel/** 不得 import engine.start_auth.controller
  L-8 L1/L2/L3 模块顶层不得有文件/网络写操作（导入期零 I/O）

面板规则（阶段 3a / 技术方案 §2.8 硬规则，§5.34 第 3 条；编号沿用方案）：
  P-1（①）app/panel/** 禁止相对导入（面板三种加载方式都无包上下文）
  P-2（③）panel_kit/** 禁止裸引用 26 个被打桩名字（一律 host.<name>）
  P-3（⑤）Popen/run/urlopen/killpg 必须属性访问形态（便于测试按模块属性打桩）
  P-4（⑦）路由表不得出现 /static
  P-5（②）panel_kit/** 导入期（模块级 + 类体，含嵌套类体）禁止 os.environ/os.getenv/open(/路径派生；
        类的方法体属函数级不判，`str.join` 不算路径派生，`from os.path import join` 裸调用算路径派生
        （§5.44 第 3 条 M1/M2、§5.47 第 2 条 M3/M4）
  P-6（B4′）panel_kit/** 内每个 `host.<name>` 必须是 panel.py 的模块级全局（已再导出）
  P-7（§5.52 第 6 条 O1、§5.54 第 3 条）`host.X` 的白名单**分两档**，理由不同：
        · **私有辅助（`_` 开头、panel_kit 内定义）：严格禁止走 host**，唯一豁免是 test_direct_names
          （测试直接读/写的 2 个 panel 属性）。理由：私有辅助本可在同模块裸名互调，一旦写成
          `host._x()` 就必须靠再导出才能过 P-6 —— 那就是「自证式循环导出」，是缺陷不是风格。
        · **公开名：放行**。理由：panel_kit 不能 `import panel`（循环导入），panel_kit 之间
          调用公开函数**只能**经 host，这是合法通路，不是 O1 违规。
        · 另放行：26 桩/patch 名单（测试按名打桩，必须走 host）、bridge（host.py 自身 API）。
        · 其余一律报红（不在任何白名单内）。
        判定顺序必须是「test_direct_names → patched → bridge → kit_private → globals_of_panel」：
        `kit_private` 一旦排在 `globals_of_panel` 之后，再导出即放行，私有辅助分支永不执行（§5.54 M1 fail-open）。
        残余（已知、可量化）：公开名里仍有部分纯粹为满足 P-6 而走 host（应在 0.1.31+ 改回裸名）。

豁免：
  engine/__init__.py -> engine.start_cloud / engine.browser(.page)
    （F3：显式白名单 _ENGINE_INIT_EXEMPT，包级公开 re-export，既有 API；
      2b-2a 落地 browser 生命周期后由其 PR 增补符号）
  同层互依（如 task.collect_batch -> task.collect）
  函数体内的延迟 import（与冻结守卫同口径）

阶段 2b-0 修复（CHIEF-rulings §5.27 第 2/3 条）：
  F1  import 覆盖面补齐——此前 `from engine import start_cloud`（包形式）、
      `from .. import start_cloud`（相对）、`from engine.start_auth import controller`
      （模块的 alias 是子模块）三种写法均不命中规则目标，整条绕过 L-3/L-4/L-7；
      现记录「模块名 + 每个 alias 的展开名」，相对导入解析为绝对名。
  F2  三个包 __init__（audit/queue/start_auth）纳入 L-5 扫描（此前被隐式排除）。
  F3  engine/__init__.py 从「隐式整文件跳过」改为显式豁免白名单。
  F6  _IO_CALLS 补 copy/copy2/move/rmtree/mkstemp/touch/dump
      （§5.27 第 4 条事实纠正：原表无 get/post；run/system 保持——
       subprocess.run 在导入期判违规是正确行为）。

用法：python3 scripts/check_layering.py [--self-test]
退出码：0 PASS；1 FAIL；2 SELF-ERROR
"""
from __future__ import annotations

import ast
import hashlib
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
    "engine.enter_game": 3, "engine.enter_game.launch": 3, "engine.enter_game.back_nav": 3,
    "engine.start_cloud": 4,
    "engine.task": 5, "engine.task.anchors": 5, "engine.task.detector": 5, "engine.task.flow": 5,
    "engine.task.pipeline": 5, "engine.task.pipelines": 5, "engine.task.collect": 5,
    "engine.task.collect_batch": 5, "engine.task.backfill": 5, "engine.task.executor": 5,
    "engine.task.runner": 5,
    "engine.mfa": 5, "engine.mfa.actions": 5, "engine.mfa.controller": 5, "engine.mfa.geometry": 5,
    "engine.mfa.live": 5, "engine.mfa.runner": 5, "engine.mfa.sources": 5,
    "engine.mfa_gate": 5, "engine.game_login": 5, "engine.game_login_cdp": 5,
}

#: 纯函数层全集（L-5 的扫描范围；F2：含三个包 __init__ —— 此前的排除是隐式漏检面）
PURE_LAYER = frozenset(m for m, lv in _LAYERS.items() if lv == 2)

#: F3：engine/__init__.py 的显式豁免符号（包级公开 re-export，既有 API）。
#: 2b-2a 落地 browser 生命周期后由其 PR 增补 engine.browser 相关符号。
_ENGINE_INIT_EXEMPT = frozenset({
    "engine.start_cloud", "engine.browser", "engine.browser.page",
})

#: L-8：L1/L2/L3 模块顶层不得出现的调用名（写盘/联网/起进程）
_IO_CALLS = frozenset({
    "open", "makedirs", "mkdir", "remove", "unlink", "rmdir", "rename", "replace",
    "write_text", "write_bytes", "read_text", "read_bytes", "urlopen", "socket",
    "Popen", "run", "system", "chmod", "chown", "truncate",
    # F6：shutil / tempfile / json 的常见写盘形态
    "copy", "copy2", "move", "rmtree", "mkstemp", "touch", "dump",
})

#: P-3（方案面板规则 ⑤）：进程/网络调用必须是属性访问形态（`subprocess.Popen` 等），
#: 裸名调用无法被测试按模块属性打桩。
_PANEL_ATTR_CALLS = {
    "Popen": "subprocess.Popen",
    "run": "subprocess.run",
    "urlopen": "urllib.request.urlopen",
    "killpg": "os.killpg",
}

#: P-5（方案面板规则 ②）：panel_kit/** 模块级禁止的路径派生调用名。
_PANEL_MODULE_PATH_CALLS = frozenset({
    "Path", "PurePath", "PosixPath", "resolve", "dirname", "abspath",
    "realpath", "expanduser", "normpath",
})


def _is_path_join(fn: ast.Attribute) -> bool:
    """路径类的 join：`os.path.join` / `posixpath.join` / `<Path>.joinpath`；`str.join` 不算。"""
    if fn.attr == "joinpath":
        return True
    if fn.attr != "join":
        return False
    value = fn.value
    if isinstance(value, ast.Attribute) and value.attr == "path" \
            and isinstance(value.value, ast.Name) and value.value.id == "os":
        return True
    return isinstance(value, ast.Name) and value.id in ("os", "posixpath", "ntpath")


def _path_join_imports(tree: ast.Module) -> set[str]:
    """`from os.path / posixpath / ntpath import join [as X]` 引入的裸名（§5.47 M4）。"""
    out: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and (node.module or "") in ("os.path", "posixpath", "ntpath"):
            for alias in node.names:
                if alias.name == "join":
                    out.add(alias.asname or "join")
    return out


def _module_level_nodes(tree: ast.Module):
    """遍历导入期执行到的节点：模块级语句 + 类体内的直接语句；函数/方法体不进入。

    §5.44 第 3 条 M1：类体在导入期执行，属规则②管辖；类的方法体属函数级，合法。
    """
    stack = list(tree.body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if isinstance(node, ast.ClassDef):
            # §5.47 M3：类中类的类体同样在导入期执行，内层 ClassDef 必须继续压栈递归；
            # 只排除方法定义（函数级，合法）。
            stack.extend(child for child in node.body
                         if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)))
            continue
        stack.extend(ast.iter_child_nodes(node))


def _node_index(tree: ast.AST) -> dict[str, list]:
    """一次 ast.walk 建立「节点类型 → 节点列表」索引（§5.56 第 5 条性能加固）。

    原实现对同一棵树做 6+ 遍 ast.walk（P-1/P-2/P-3/P-4/P-6/P-7 各自 walk 一次，
    import_targets 再 walk 一次）。这里只走一遍，各规则查对应的桶。
    每个桶内的顺序 = ast.walk 的 BFS 顺序，与原各规则单独 walk 的顺序**完全一致**，
    因此 findings 的逐条内容与顺序都不变（优化前后 diff 为空，见 PR 正文）。
    """
    idx: dict[str, list] = {"import_from": [], "load_name": [], "call": [], "const_str": [],
                            "host_attr": []}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            idx["import_from"].append(node)
        elif isinstance(node, ast.Name):
            if isinstance(node.ctx, ast.Load):
                idx["load_name"].append(node)
        elif isinstance(node, ast.Call):
            idx["call"].append(node)
        elif isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                idx["const_str"].append(node)
        elif isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and node.value.id == "host":
                idx["host_attr"].append(node)
    return idx


#: 内容寻址缓存（§5.56 第 5 条次项）：键是文件内容 sha1，不是路径。
#: 自测里 70 条负控各复制一棵树、只改 1 个文件，绝大多数文件内容相同 —— 按内容复用
#: AST 与节点索引，可省掉重复的 ast.parse + ast.walk。
#: 语义安全：内容相同则 AST 必然相同（AST 全程只读，任何规则都不 mutate 树）；
#: 内容不同则键不同，绝不会读到旧树的解析结果（3b-5 的「缓存不跨调用污染」结论对内容键同样成立）。
_AST_BY_DIGEST: dict[str, ast.AST] = {}
_INDEX_BY_DIGEST: dict[str, dict[str, list]] = {}


def _tree_by_digest(py: Path) -> tuple[str, ast.AST]:
    raw = py.read_bytes()
    digest = hashlib.sha1(raw).hexdigest()
    tree = _AST_BY_DIGEST.get(digest)
    if tree is None:
        tree = ast.parse(raw.decode("utf-8"))
        _AST_BY_DIGEST[digest] = tree
    return digest, tree


def _panel_globals(panel_py: Path) -> set[str]:
    """panel.py 的模块级全局名字集合（赋值、定义、导入）——P-6 的判定基准。"""
    out: set[str] = set()
    for node in ast.parse(panel_py.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            out.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
        elif isinstance(node, ast.Import):
            out.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            out.update(a.asname or a.name for a in node.names)
    return out

def _host_own_names(host_py: Path) -> set[str]:
    """`panel_kit/host.py` 自身的模块级名字（P-6 白名单）。

    `host.<name>` 不一定是入口名字：`bind_host` / `bound` / `resolve` 是桥自己的 API
    （§5.48 第 2 条 M2 的误报面）。白名单从 host.py 的 AST 现取，桥新增函数不会被误报。
    """
    if not host_py.is_file():
        return set()
    out: set[str] = set()
    for node in ast.parse(host_py.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(node.name)
        elif isinstance(node, ast.Assign):
            out.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            out.add(node.target.id)
        elif isinstance(node, ast.Import):
            out.update(a.asname or a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            out.update(a.asname or a.name for a in node.names)
    return out

#: P-2（方案面板规则 ③）的兜底名单：`tests/ci-stub-names.json` 缺失时使用（自测副本树不复制 tests/）。
#: 真实树以该 JSON 为准（单一事实源），`tests/test_refactor_3a_host_contract.py` 断言两者一致。
PANEL_STUB_NAMES = frozenset({
    "TASK_NAME", "_debug_port", "_npmmirror_cf_versions", "_profile_has_login", "_ws_click",
    "_ws_connect", "_ws_recv", "_ws_send", "append_log", "cleanup_browser", "collecting_active",
    "detect_chromium_version", "download_chromedriver", "fetch_file", "installed", "invalidate_qr",
    "latest_run", "now_text", "panel_version", "process_alive", "py_exe", "save_task",
    "start_task", "stop_task", "task_snapshot", "write_json",
})


def _load_panel_stub_names(root: Path) -> frozenset[str]:
    """读取被打桩名字名单：优先 root/tests/ci-stub-names.json（AST 生成），缺失时用兜底常量。"""
    import json

    path = root / "tests" / "ci-stub-names.json"
    if not path.is_file():
        return PANEL_STUB_NAMES
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return PANEL_STUB_NAMES
    names = data if isinstance(data, list) else data.get("names") or data.get("stubs") or data.get("stub_names")
    out = set()
    for item in names or []:
        out.add(item if isinstance(item, str) else item.get("name"))
    out.discard(None)
    return frozenset(out) or PANEL_STUB_NAMES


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


def _package_of(py: Path, app: Path) -> str:
    """相对 import 的解析基准：__init__.py 归并到包名，普通模块取父包。"""
    mod = module_of(py, app)
    if py.name == "__init__.py" or "." not in mod:
        return mod
    return mod.rsplit(".", 1)[0]


def _resolve_relative(pkg: str, level: int, module: str | None) -> str | None:
    """`from .mod import x` / `from .. import x` → 绝对模块名；越界返回 None。"""
    parts = pkg.split(".") if pkg else []
    up = level - 1
    if up < 0 or up > len(parts):
        return None
    if up:
        parts = parts[:len(parts) - up]
    base = ".".join(parts)
    if module:
        return f"{base}.{module}" if base else module
    return base or None


def import_targets(py: Path, app: Path | None = None,
                   tree: ast.AST | None = None,
                   import_froms: list | None = None) -> list[tuple[str, ast.AST]]:
    """该文件的 engine 内部 import 目标（模块限定名 + 节点，用于报告行号）。

    F1（§5.27 第 2 条）：对 ImportFrom 记录「模块名 + alias 展开名」——
    `from engine import start_cloud`、`from engine.start_auth import controller`
    的目标是 **alias 展开后的子模块**。alias 只在展开名命中分层映射表（_LAYERS）
    时记录：layer_of 的最长前缀回退会把 `engine.start_cloud.SomeSymbol` 也判成
    L4，无差别展开会给符号型 alias 制造误报；只展开映射表内的子模块，既覆盖
    全部违规形态（各层模块均已登记），又保证零误报。相对导入（level>0）先按
    `from` 文件所在包解析为绝对名，再走同一套记录与展开。
    """
    app = app or APP
    pkg = _package_of(py, app)
    out: list[tuple[str, ast.AST]] = []
    # 性能（§5.53 第 3 条）：调用方可在一次 findings() 内传入已解析的 AST，避免同一文件重复 parse。
    # 不传时行为与优化前完全一致。
    if import_froms is not None:
        # §5.56 第 5 条：调用方已建节点索引时直接用 import_from 桶，省一次全树 walk。
        nodes = import_froms
    else:
        if tree is None:
            tree = ast.parse(py.read_text(encoding="utf-8"))
        nodes = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    for n in nodes:
        if isinstance(n, ast.ImportFrom):
            if n.level == 0:
                if not (n.module and n.module.startswith("engine")):
                    continue
                out.append((n.module, n))
                for a in n.names:
                    expanded = f"{n.module}.{a.name}"
                    if expanded in _LAYERS:
                        out.append((expanded, n))
            else:
                full = _resolve_relative(pkg, n.level, n.module)
                if not (full and full.startswith("engine")):
                    continue
                out.append((full, n))
                for a in n.names:
                    expanded = f"{full}.{a.name}"
                    if expanded in _LAYERS:
                        out.append((expanded, n))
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

    # 性能（§5.53 第 3 条，只改内部数据获取方式，判据/文案/行号一概不动）：
    # 原实现对同一批文件做 5 次 `sorted(app.rglob("*.py"))` 全树遍历，并在每条规则里重复
    # `ast.parse`（同一文件 10+ 次）。这里遍历一次、每个文件只 parse 一次，结果复用。
    # 缓存是**每次 findings() 调用内局部**的（不跨调用），所以自测各负控的临时树互不影响。
    all_py = sorted(app.rglob("*.py"))
    _tree_cache: dict[Path, ast.AST] = {}

    def tree_of(py: Path) -> ast.AST:
        cached = _tree_cache.get(py)
        if cached is None:
            _, cached = _tree_by_digest(py)
            _tree_cache[py] = cached
        return cached

    # 同上：L-1..L-7 各自都要该文件的 import 目标（同一文件原被计算 5 遍），这里按文件复用。
    _targets_cache: dict[Path, list[tuple[str, ast.AST]]] = {}

    def targets_of(py: Path) -> list[tuple[str, ast.AST]]:
        cached = _targets_cache.get(py)
        if cached is None:
            index = index_of(py)
            cached = import_targets(py, app, tree=tree_of(py),
                                    import_froms=index["import_from"])
            _targets_cache[py] = cached
        return cached

    # 同上：各面板规则原各自 walk 一遍（P-1/P-2/P-3/P-4/P-6/P-7，共 6+ 遍），
    # 这里按文件建一次节点索引，各规则查桶（桶内顺序 = ast.walk 的 BFS 顺序，输出顺序不变）。
    _index_cache: dict[Path, dict[str, list]] = {}

    def index_of(py: Path) -> dict[str, list]:
        cached = _index_cache.get(py)
        if cached is None:
            digest, tree = _tree_by_digest(py)
            cached = _INDEX_BY_DIGEST.get(digest)
            if cached is None:
                cached = _node_index(tree)
                _INDEX_BY_DIGEST[digest] = cached
            _index_cache[py] = cached
        return cached

    # L-1 / L-2：browser 层零引擎依赖
    for name in ("engine.browser", "engine.browser.page"):
        for py in all_py:
            if module_of(py, app) != name:
                continue
            for tgt, node in targets_of(py):
                out.append(f"{rel(root, py)}:{node.lineno}: {name} 反向依赖 {tgt}（L1 协议层须零引擎依赖）")

    # L-3 / L-4：闸门层全体不得依赖门面（否则循环导入）。
    # §5.32 第 3 条：目标由 _LAYERS 经 layer_of 派生，不再手写元组，
    # 新增 L3 模块（如 enter_game.launch / back_nav）自动纳入。
    for py in all_py:
        name = module_of(py, app)
        if layer_of(name) != 3:
            continue
        for tgt, node in targets_of(py):
            if tgt == "engine.start_cloud":
                out.append(f"{rel(root, py)}:{node.lineno}: {name} 反向依赖 engine.start_cloud（会成环）")

    # L-5：纯函数层不得依赖门面/闸门
    for py in all_py:
        if module_of(py, app) not in PURE_LAYER:
            continue
        for tgt, node in targets_of(py):
            if tgt in ("engine.start_cloud", "engine.start_auth.controller"):
                out.append(f"{rel(root, py)}:{node.lineno}: 纯函数层 {module_of(py, app)} 依赖 {tgt}（应为叶子）")

    # L-6：不得跨 ≥2 层向上依赖
    for py in all_py:
        src_mod = module_of(py, app)
        # F3：engine/__init__.py（模块名恰为 "engine"）纳入扫描，豁免走显式白名单
        if src_mod != "engine" and not src_mod.startswith("engine."):
            continue
        la = layer_of(src_mod)
        if la is None:
            continue
        for tgt, node in targets_of(py):
            if src_mod == "engine" and tgt in _ENGINE_INIT_EXEMPT:
                continue
            lb = layer_of(tgt)
            if lb is None:
                continue
            if lb - la >= 2:
                out.append(f"{rel(root, py)}:{node.lineno}: {src_mod}(L{la}) 跨层依赖 {tgt}(L{lb})")

    # L-7：面板不得 import 闸门实现
    panel_files = sorted((app / "panel").rglob("*.py"))
    for py in panel_files:
        for tgt, node in targets_of(py):
            if tgt == "engine.start_auth.controller":
                out.append(f"{rel(root, py)}:{node.lineno}: 面板反向依赖闸门实现（应用门面）")

    # ---- 面板规则（阶段 3a / 技术方案 §2.8 硬规则 ①③⑤⑦；§5.34 第 3 条）----
    kit_files = sorted((app / "panel" / "panel_kit").rglob("*.py"))

    # P-1（①）：app/panel/** 禁止相对导入——面板三种加载方式都无包上下文
    for py in panel_files:
        for node in index_of(py)["import_from"]:
            if (node.level or 0) > 0:
                out.append(f"{rel(root, py)}:{node.lineno}: 面板禁止相对导入（level={node.level}，无包上下文）")

    # P-2（③）：panel_kit/** 禁止裸引用 26 个被打桩名字，一律 host.<name>
    stub_names = _load_panel_stub_names(root)
    for py in kit_files:
        for node in index_of(py)["load_name"]:
            if node.id in stub_names:
                out.append(f"{rel(root, py)}:{node.lineno}: 裸引用打桩名 {node.id}（应经 host.{node.id}）")

    # P-3（⑤）：进程/网络调用必须属性访问形态（便于测试打桩，禁止裸名调用）
    for py in panel_files:
        for node in index_of(py)["call"]:
            if isinstance(node.func, ast.Name) and node.func.id in _PANEL_ATTR_CALLS:
                out.append(f"{rel(root, py)}:{node.lineno}: {node.func.id}() 须属性访问形态"
                           f"（如 {_PANEL_ATTR_CALLS[node.func.id]}）")

    # P-4（⑦）：路由表不得出现 /static
    routes_py = app / "panel" / "panel_kit" / "routes.py"
    if routes_py.is_file():
        for node in index_of(routes_py)["const_str"]:
            if "/static" in node.value:
                out.append(f"{rel(root, routes_py)}:{node.lineno}: 路由表出现 /static（{node.value}）")

    # P-5（②）：panel_kit/** 导入期禁止 os.environ/os.getenv/open(/路径派生
    # （方案 §2.8 硬规则 ②；数据目录等由入口经 host 传入，兄弟模块导入期零 I/O、零环境读取；
    #  类体（含嵌套类体）在导入期执行故纳入，类的方法体属函数级不判；
    #  `str.join` 不算路径派生；`from os.path import join` 后的裸 join() 算路径派生）
    for py in kit_files:
        tree = tree_of(py)
        path_join_aliases = _path_join_imports(tree)
        for node in _module_level_nodes(tree):
            if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv") \
                    and isinstance(node.value, ast.Name) and node.value.id == "os":
                out.append(f"{rel(root, py)}:{node.lineno}: 模块级读取环境变量 os.{node.attr}")
            elif isinstance(node, ast.Name) and node.id == "__file__":
                out.append(f"{rel(root, py)}:{node.lineno}: 模块级用 __file__ 派生路径")
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id == "open":
                out.append(f"{rel(root, py)}:{node.lineno}: 模块级调用 open()（导入期 I/O）")
            elif isinstance(node, ast.Call):
                fn = node.func
                # §5.48 第 2 条 M2：`host.<name>()` 是桥的命名空间访问（如 `host.resolve`），
                # 与 `Path.resolve()` / `Path.joinpath()` 同名但不是路径派生，不判。
                if isinstance(fn, ast.Attribute) and isinstance(fn.value, ast.Name) \
                        and fn.value.id == "host":
                    continue
                called = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if isinstance(fn, ast.Name) and fn.id in path_join_aliases:
                    # §5.47 M4：`from os.path import join` 后裸调用 join(...) 也是路径派生
                    out.append(f"{rel(root, py)}:{node.lineno}: 模块级路径派生 {fn.id}()（from os.path import）")
                elif called in _PANEL_MODULE_PATH_CALLS or (isinstance(fn, ast.Attribute) and _is_path_join(fn)):
                    out.append(f"{rel(root, py)}:{node.lineno}: 模块级路径派生 {called}()")

    # P-6（B4′）：`host.X` 晚绑定读取的是入口命名空间；忘了在 panel.py 再导出会运行时 AttributeError。
    panel_py = app / "panel" / "panel.py"
    globals_of_panel = _panel_globals(panel_py) if panel_py.is_file() else set()
    # §5.48 第 2 条 M2：`host.bound()` / `host.resolve()` 是桥自己的 API，不是入口名字，不判。
    host_own = _host_own_names(app / "panel" / "panel_kit" / "host.py")
    for py in kit_files:
        for node in index_of(py)["host_attr"]:
            if node.attr not in globals_of_panel and node.attr not in host_own:
                out.append(f"{rel(root, py)}:{node.lineno}: host.{node.attr} 未在 panel.py 再导出")

    # P-7（§5.52 第 6 条 O1）：只允许「26 桩 ∪ patch 名单 ∪ 入口常量/必留函数 ∪ 桥自身 API」走 host。
    # 名单来自 tests/ci-stub-names.json（26 桩，patch 名单与之同集合）与 panel.py 的模块级绑定，
    # 避免把 panel_kit 内部私有辅助写成 host.X、再靠再导出自证（自证式循环导出）。
    patched = set(_load_panel_stub_names(root))
    # §5.54 第 3 条：测试直接读/写的 panel 属性免入 O1 回归面。
    # 这里只有 2 个是**必需的**：其余「kit 私有 + 被测试打桩」的名字（_debug_port/_ws_*/
    # _npmmirror_cf_versions 等）已在 26 桩名单里、被上面的 patched 先接住。
    # _match_get 不在本名单：它在 panel_kit/http.py 内定义、同模块直接调用，若写 host._match_get()
    # 就属于自证式循环（要再导出才能过 P-6），报红是正确的，不该豁免。
    test_direct_names = {"_profile_has_login", "_write_game_state"}
    # 只收「下划线开头的私有辅助」：公开函数在 panel_kit 之间走 host 是合法通路（不能 import panel），
    # 不属本判据；私有辅助本可裸名互调，一旦走 host 就必然要求再导出 —— 那才是自证式循环。
    kit_private = set()
    for kp in kit_files:
        kn = tree_of(kp)
        kit_private |= {n.name for n in kn.body
                        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name.startswith("_")}
    bridge = host_own
    for py in kit_files:
        for node in index_of(py)["host_attr"]:
            x = node.attr
            # §5.54 第 3 条：私有辅助必须排在 globals_of_panel 之前判。
            # 自证式循环的定义是「私有辅助走 host → P-6 要求再导出 → 于是再导出」；
            # 若先判 globals_of_panel，再导出即放行，本分支永远执行不到（fail-open）。
            if x in test_direct_names:
                continue
            elif x in patched:
                continue
            elif x in bridge:
                continue
            elif x in kit_private:
                out.append(f"{rel(root, py)}:{node.lineno}: host.{x} 是 panel_kit 私有辅助（自证式循环导出，应裸名）")
            elif x in globals_of_panel:
                continue
            else:
                out.append(f"{rel(root, py)}:{node.lineno}: host.{x} 不在 26 桩/patch/host 依赖白名单内")

    # L-8：L1/L2/L3 模块顶层零 I/O 调用
    for py in all_py:
        mod = module_of(py, app)
        lv = layer_of(mod)
        if lv is None or lv > 3:
            continue
        tree = tree_of(py)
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


def _inject_io_call(tmp: Path, rel_path: str, imports: list[str], call: str) -> None:
    """F6 负控：在 L1–L3 模块顶层注入一条黑名单调用（含所需 import）。"""
    _inject_lines(tmp, rel_path, imports + [call])


def _inject_p7_disease(tmp: Path) -> None:
    """病态负控：私有辅助被再导出 + 模块内以 host.<私有>() 调用（自证式循环的完整形态）。

    ① 在 panel.py 顶层 import 该私有名 → 它进入 globals_of_panel（等价于 3b-3 的过度再导出）；
    ② 在 panel_kit 内以 host.<私有>() 调用它 → 若 P-7 把 globals_of_panel 判在 kit_private 之前，
       就会被「已再导出」放行（fail-open），本负控即失效并变绿。
    """
    _inject_lines(tmp, "panel/panel.py",
                  ["from panel_kit.services.accounts_state import _write_game_auth  # noqa: F401"])
    _inject_lines(tmp, "panel/panel_kit/routes.py",
                  ["from panel_kit import host", "_p7_disease_probe = host._write_game_auth"])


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
            # ---- 阶段 2b 收口（§5.32 第 3 条）：L3 派生覆盖的 2 条负控 ----
            ("L-3/L-4 派生覆盖（from engine import start_cloud @ launch）",
             lambda t: _inject_import(t, "engine/enter_game/launch.py", "from engine import start_cloud")),
            ("L-3/L-4 派生覆盖（from engine.start_cloud import START_URL @ back_nav）",
             lambda t: _inject_import(t, "engine/enter_game/back_nav.py", "from engine.start_cloud import START_URL")),
            # ---- 阶段 2b-0（§5.27 第 2/3 条）新增负控 ----
            ("F1 相对导入绕过 L-3（from .. import start_cloud @ controller）",
             lambda t: _inject_import(t, "engine/start_auth/controller.py", "from .. import start_cloud")),
            ("F1 相对导入绕过 L-4（from .. import start_cloud @ qr_files）",
             lambda t: _inject_import(t, "engine/start_auth/qr_files.py", "from .. import start_cloud")),
            ("F1 包形式绕过 L-3（from engine import start_cloud @ controller）",
             lambda t: _inject_import(t, "engine/start_auth/controller.py", "from engine import start_cloud")),
            ("F1 包形式绕过 L-4（from engine import start_cloud @ qr_files）",
             lambda t: _inject_import(t, "engine/start_auth/qr_files.py", "from engine import start_cloud")),
            ("F1 子模块形式绕过 L-7（from engine.start_auth import controller @ panel）",
             lambda t: _inject_import(t, "panel/panel.py", "from engine.start_auth import controller")),
            ("F2 三包 __init__ 纳入 L-5（from .controller import LoginGate @ start_auth/__init__）",
             lambda t: _inject_import(t, "engine/start_auth/__init__.py", "from .controller import LoginGate")),
            ("F3 engine/__init__ 豁免外注入（跨层依赖 engine.task.runner）",
             lambda t: _inject_import(t, "engine/__init__.py", "from engine.task.runner import main")),
            ("F6 IO 黑名单新增（shutil.copy）",
             lambda t: _inject_io_call(t, "engine/start_auth/controller.py",
                                       ["import shutil as _s"], "_p = _s.copy('/tmp/__a__', '/tmp/__b__')")),
            ("F6 IO 黑名单新增（shutil.copy2）",
             lambda t: _inject_io_call(t, "engine/start_auth/controller.py",
                                       ["import shutil as _s"], "_p = _s.copy2('/tmp/__a__', '/tmp/__b__')")),
            ("F6 IO 黑名单新增（shutil.move）",
             lambda t: _inject_io_call(t, "engine/start_auth/controller.py",
                                       ["import shutil as _s"], "_p = _s.move('/tmp/__a__', '/tmp/__b__')")),
            ("F6 IO 黑名单新增（shutil.rmtree）",
             lambda t: _inject_io_call(t, "engine/start_auth/controller.py",
                                       ["import shutil as _s"], "_p = _s.rmtree('/tmp/__x__')")),
            ("F6 IO 黑名单新增（tempfile.mkstemp）",
             lambda t: _inject_io_call(t, "engine/start_auth/controller.py",
                                       ["import tempfile as _t"], "_p = _t.mkstemp()")),
            ("F6 IO 黑名单新增（Path.touch）",
             lambda t: _inject_io_call(t, "engine/start_auth/controller.py",
                                       ["from pathlib import Path as _P"], "_p = _P('/tmp/__x__').touch()")),
            ("F6 IO 黑名单新增（json.dump）",
             lambda t: _inject_io_call(t, "engine/start_auth/controller.py",
                                       ["import json as _j"], "_p = _j.dump({}, None)")),
            # ---- 阶段 3a 面板规则 ①③⑤⑦（§5.34 第 3 条）----
            ("P-1 面板相对导入（from . import auth @ panel_kit/routes.py）",
             lambda t: _inject_import(t, "panel/panel_kit/routes.py", "from . import auth")),
            ("P-3 裸名 Popen 调用（panel.py）",
             lambda t: _inject_lines(t, "panel/panel.py", ["Popen(['/bin/true'])"])),
            ("P-3 裸名 urlopen 调用（panel.py）",
             lambda t: _inject_lines(t, "panel/panel.py", ["urlopen('http://127.0.0.1/')"])),
            ("P-4 路由表出现 /static",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py", ['_static_route_probe = "/static/x"'])),
            # ---- 阶段 3a 收尾：面板规则 ②（§5.35 / 3a-6）----
            ("P-5 模块级 os.environ",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["import os", '_env_probe = os.environ.get("X")'])),
            ("P-5 模块级 os.getenv",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["import os", '_env_probe = os.getenv("X")'])),
            ("P-5 模块级 open()",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ['_open_probe = open("/tmp/__x__")'])),
            ("P-5 模块级 __file__ 派生路径",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["from pathlib import Path",
                                      "_path_probe = Path(__file__).resolve().parent"])),
            ("P-5 模块级 os.path.join 路径派生",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["import os.path", '_path_probe = os.path.join("a", "b")'])),
            # §5.44 第 3 条 M1：类体在导入期执行，也必须被规则②判到
            ("P-5 类体 os.environ",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["import os", "class _Probe:", '    _env = os.environ.get("X")'])),
            # §5.46 第 5 条 B4′：新 host.X 若在 panel.py 没有再导出，必须红
            ("P-6 host 名未再导出",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["from panel_kit import host", "_missing = host.not_exported_probe"])),
            # §5.52 第 6 条 O1：新造自证式循环导出 / 白名单外 host.X 都必须红
            ("P-7 自证式循环（host 私有辅助）",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["from panel_kit import host", "_o1 = host._default_game_auth"])),
            ("P-7 白名单外 host.X",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["from panel_kit import host", "_o1 = host.not_in_allowlist_probe"])),
            # §5.54 第 3 条：病态形态——私有辅助**已再导出** + 模块内 host._x() 调用。
            # 原两条负控注入的是「未再导出」变体（P-6 本就会报），恰好绕开病态，
            # 导致 P-7 fail-open 时自测仍全绿。
            ("P-7 自证式循环·已再导出（病态）", _inject_p7_disease),
            # §5.47 第 2 条 M3/M4：嵌套类体、`from os.path import join` 裸调用都必须被规则②判到
            ("P-5 嵌套类体 os.environ",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["import os", "class _Outer:",
                                      "    class _Inner:", '        _env = os.environ.get("X")'])),
            ("P-5 from os.path import join 后裸调用",
             lambda t: _inject_lines(t, "panel/panel_kit/routes.py",
                                     ["from os.path import join", '_p = join("a", "b")'])),
            # P-2：26 个打桩名逐个注入一条裸引用（方案 §2.8 规则 ③，逐名负控）
            *[(f"P-2 裸引用打桩名 {name}",
               (lambda t, n=name: _inject_lines(t, "panel/panel_kit/routes.py", [f"_bare_probe = {n}"])))
              for name in sorted(PANEL_STUB_NAMES)],
        ]
        rc = run_selftest(LABEL, ROOT, findings, positives)
        # 零误报对照：§5.44 第 3 条 M2（`str.join` 不是路径派生）、
        # §5.46 第 5 条 B4′（合法 host.<name> 全部在 panel.py globals 内）。
        import shutil
        import tempfile

        no_hit_cases = [
            ("模块级 str.join", lambda t: _inject_lines(
                t, "panel/panel_kit/routes.py", ['_str_probe = "|".join(["a", "b"])'])),
            ("合法 host.<name> 全在 panel.py globals", lambda t: None),
            # §5.48 第 2 条 M2：`host.bound()` / `host.resolve()` 是桥自己的 API，不是入口名字
            ("host 桥自身 API（bound/resolve）", lambda t: _inject_lines(
                t, "panel/panel_kit/routes.py",
                ["from panel_kit import host",
                 "_bridge_bound_probe = host.bound()",
                 '_bridge_resolved_probe = host.resolve("now_text")'])),
        ]
        for label, inject in no_hit_cases:
            with tempfile.TemporaryDirectory() as td:
                tmp = Path(td)
                shutil.copytree(ROOT / "app", tmp / "app",
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                inject(tmp)
                hits = findings(tmp)
            if hits:
                print(f"{LABEL}: SELF-TEST FAIL（零误报对照：{label} 被误报 {hits[0]}）")
                rc = 1
            else:
                print(f"{LABEL}: SELF-TEST PASS（零误报对照：{label} 0 条）")
        return rc
    return emit(LABEL, findings(ROOT), anchors(ROOT),
                "分层方向正确、无反向依赖与跨层依赖、L1–L3 导入期零 I/O",
                "引擎分层被破坏")


if __name__ == "__main__":
    sys.exit(main())
