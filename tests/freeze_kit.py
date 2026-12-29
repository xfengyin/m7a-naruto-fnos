"""阶段 0 冻结用例的公共夹具（切片 0.2）。

只服务新增的 tests/snapshots/*、tests/test_freeze_guard_*、tests/test_freeze_contract_*：
按文件路径加载 panel.py / start_cloud.py（不依赖包上下文）、起一个只听 127.0.0.1 临时端口的
真实 HTTP 服务、记录型桩、读取 tests/ci-stub-names.json 名单。不改任何既有测试与 app/ 代码。
"""
from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import os
import sys
import threading
import types
from collections.abc import Sequence
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
APP_DIR = REPO / "app"
PANEL_DIR = APP_DIR / "panel"
PANEL_PY = PANEL_DIR / "panel.py"
PANEL_KIT_DIR = PANEL_DIR / "panel_kit"
START_CLOUD_PY = APP_DIR / "engine" / "start_cloud.py"
STUB_NAMES_JSON = REPO / "tests" / "ci-stub-names.json"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def load_by_path(path: Path, module_name: str, env: dict | None = None):
    """按文件路径加载模块；env 只在加载期间生效，加载完恢复原环境（模块级常量在导入期读取）。"""
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise AssertionError("无法按路径加载 %s" % path)
    module = importlib.util.module_from_spec(spec)
    saved = {key: os.environ.get(key) for key in (env or {})}
    try:
        for key, value in (env or {}).items():
            os.environ[key] = str(value)
        spec.loader.exec_module(module)
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    return module


def panel_sources() -> list[str]:
    """`app/panel/**/*.py` 全部源码，`panel.py` 优先、其余按路径排序（路由提取的扫描集合）。

    阶段 3b 起 `Handler` 与分发表按模块搬出 `panel.py`（首个是 `panel_kit/http.py`），
    路由与 `do_GET`/`do_POST` 可能落在任意面板模块；逐文件解析而不是拼成一份，
    因为每份模块都带 `from __future__ import annotations`，拼接会违反文件级语法。
    """
    files = [PANEL_PY]
    files += sorted(py for py in PANEL_KIT_DIR.rglob("*.py") if py != PANEL_PY)
    return [py.read_text(encoding="utf-8") for py in files if py.is_file()]

def load_panel(data_dir: Path):
    """加载 app/panel/panel.py，数据目录指向一个空临时目录（无密码 → is_authed 直接放行）。"""
    return load_by_path(
        PANEL_PY, "qa_freeze_panel_%x" % (id(data_dir) & 0xFFFFFFFF),
        {"NARUTO_DATA_DIR": str(data_dir), "NARUTO_APP_DEST": str(APP_DIR)},
    )


def load_start_cloud():
    return load_by_path(START_CLOUD_PY, "qa_freeze_start_cloud")


class PanelServer:
    """与 panel.main() 同样的 ThreadingHTTPServer + Handler，只换成本机临时端口。"""

    def __init__(self, panel):
        self.panel = panel
        self.httpd = panel.ThreadingHTTPServer(("127.0.0.1", 0), panel.Handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    def request(self, method: str, path: str, body: str | bytes | None = None,
                headers: dict | None = None):
        """返回 (status, 按发送顺序排列的响应头列表, 响应体字节)。"""
        if isinstance(body, str):
            body = body.encode("utf-8")
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_address[1], timeout=15)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            resp = conn.getresponse()
            data = resp.read()
            return resp.status, resp.getheaders(), data
        finally:
            conn.close()

    def get_json(self, path: str):
        status, _, body = self.request("GET", path)
        return status, json.loads(body.decode("utf-8"))

    def post_json(self, path: str, payload):
        status, _, body = self.request("POST", path, json.dumps(payload),
                                       {"Content-Type": "application/json"})
        return status, json.loads(body.decode("utf-8"))


class Recorder:
    """记录型桩：记调用次数与参数；可给固定返回值或按参数计算的 side_effect。"""

    def __init__(self, name: str, result=None, side_effect=None, events: list | None = None):
        self.name = name
        self.result = result
        self.side_effect = side_effect
        self.events = events
        self.calls = []
        self.call_count = 0

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        self.call_count += 1
        if self.events is not None:
            self.events.append(self.name)
        if self.side_effect is not None:
            return self.side_effect(*args, **kwargs)
        return self.result

    @property
    def last_args(self):
        return self.calls[-1][0] if self.calls else None

    @property
    def last_kwargs(self):
        return self.calls[-1][1] if self.calls else {}


class TrackingDict(dict):
    """dict 子类：记录成员判断（`x in TASK_NAME`）次数，契约用例据此证明常量被读取。"""

    def __init__(self, *args, name="TASK_NAME", events=None):
        super().__init__(*args)
        self.name = name
        self.events = events
        self.contains_count = 0

    def __contains__(self, key):
        self.contains_count += 1
        if self.events is not None:
            self.events.append(self.name)
        return super().__contains__(key)

    @property
    def call_count(self):
        return self.contains_count


def install(panel, monkeypatch, events: list | None = None, **stubs):
    """把一组 Recorder/TrackingDict 装到 panel 模块上（monkeypatch 负责还原），返回名字 → 桩。"""
    out = {}
    for name, stub in stubs.items():
        if isinstance(stub, (Recorder, TrackingDict)):
            out[name] = stub
        elif callable(stub):
            out[name] = Recorder(name, side_effect=stub, events=events)
        else:
            out[name] = Recorder(name, result=stub, events=events)
        monkeypatch.setattr(panel, name, out[name])
    return out


def stub_names(path: Path = STUB_NAMES_JSON) -> list[str]:
    """读取 tests/ci-stub-names.json（架构师脚本生成）。

    兼容三种结构：顶层数组；{"names": [...]}；{"stubs": [...]} / {"stub_names": [...]}。
    元素是名字字符串，或带 "name" 键的对象。
    """
    if not path.is_file():
        raise AssertionError("缺少 %s（切片 0.2 架构师侧产出），call_count 守卫无法取名" % path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        for key in ("names", "stubs", "stub_names"):
            if isinstance(raw.get(key), list):
                raw = raw[key]
                break
        else:
            raise AssertionError("%s 需要顶层数组或 names/stubs/stub_names 键" % path)
    names = []
    for item in raw:
        name = item.get("name") if isinstance(item, dict) else item
        assert isinstance(name, str) and name, "桩名必须是非空字符串: %r" % (item,)
        names.append(name)
    assert len(set(names)) == len(names), "桩名单有重复: %r" % names
    return names


# ------------------------------------------------------------------ 提取函数（capture 与比对共用）

def extract_routes(panel_src: str | Sequence[str]) -> list[list[str]]:
    """按源码顺序提取路由表：[method, "=="| "startswith", path]。

    `panel_src` 可以是单份源码（旧口径）或 **多份源码**（阶段 3b：`panel_sources()`），
    多份时逐份解析、合并结果，顺序仍按 `(方法序号, 表内序号/行号)` 排。

    两种来源（阶段 3a 起）：路由可写在 `do_GET`/`do_POST` 的 `if path == ...` 分支里（旧形态），
    也可写在模块级显式分发表 `_GET_ROUTES`（GET 段）里（3a 起的新形态）。两者可以共存：
    `_GET_ROUTES` 存在时 GET 段取该表，`do_POST` 仍按分支扫描；不存在时退回纯分支扫描。
    与 tests 之外任何工具无关；不存行号（纯结构重构会移动行号，但路由集合与顺序不得变）。
    """
    import ast

    def side(node):
        if isinstance(node, ast.Name) and node.id == "path":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "path":
            return True
        return False

    def route_of(test):
        if isinstance(test, ast.Compare) and side(test.left) and len(test.comparators) == 1:
            value = test.comparators[0]
            if isinstance(value, ast.Constant) and isinstance(test.ops[0], ast.Eq):
                return "==", str(value.value)
        if (isinstance(test, ast.Call) and isinstance(test.func, ast.Attribute)
                and test.func.attr == "startswith" and test.args and side(test.func.value)
                and isinstance(test.args[0], ast.Constant)):
            return "startswith", str(test.args[0].value)
        if isinstance(test, ast.BoolOp):
            for part in test.values:
                found = route_of(part)
                if found:
                    return found
        return None

    sources = [panel_src] if isinstance(panel_src, str) else list(panel_src)
    trees = [ast.parse(source) for source in sources]
    rows = []

    def literal_table(name):
        """模块级 `NAME = ((path, handler, needs_auth), ...)` 字面量；不是字面量则 None。

        多份源码时逐份查（阶段 3b：表可能已搬到 `panel_kit/http.py`）。
        """
        for node in (n for tree in trees for n in tree.body):
            target = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1 \
                    and isinstance(node.targets[0], ast.Name):
                target = node.targets[0]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                target = node.target
            if target is not None and target.id == name and node.value is not None:
                try:
                    return ast.literal_eval(node.value)
                except (ValueError, SyntaxError):
                    return None
        return None

    def extra_branches(method_name, table_name, table):
        """§5.39 M1 / §5.41：表存在时仍要扫对应方法——表外硬编码路由必须 fail-loud。"""
        table_paths = {str(entry[0]) for entry in table}
        extras = []
        for fn in (n for tree in trees for n in ast.walk(tree)):
            if isinstance(fn, ast.FunctionDef) and fn.name == method_name:
                for node in ast.walk(fn):
                    if isinstance(node, ast.If):
                        found = route_of(node.test)
                        if found and found[1] not in table_paths:
                            extras.append("%s（第 %d 行）" % (found[1], node.lineno))
        if extras:
            raise AssertionError(
                "%s 存在 %s 之外的硬编码路由（须登记进分发表）：%s"
                % (method_name, table_name, "、".join(sorted(set(extras)))))

    # 阶段 3a：显式分发表 `_GET_ROUTES` / `_POST_ROUTES`（字面量），GET/POST 对称处理。
    tables = {}
    for method_index, method, table_name, table_key in (
            (0, "do_GET", "_GET_ROUTES", "get"),
            (1, "do_POST", "_POST_ROUTES", "post")):
        table = literal_table(table_name)
        if table is None:
            continue
        tables[table_key] = table
        for index, entry in enumerate(table):
            path = str(entry[0])
            op = "startswith" if path.endswith("/") and path != "/" else "=="
            rows.append((method_index, index, method[3:], op, path))
        extra_branches(method, table_name, table)

    for method_index, method in enumerate(("do_GET", "do_POST")):
        if method[3:].lower() in tables:
            continue
        for fn in (n for tree in trees for n in ast.walk(tree)):
            if isinstance(fn, ast.FunctionDef) and fn.name == method:
                for node in ast.walk(fn):
                    if isinstance(node, ast.If):
                        found = route_of(node.test)
                        if found:
                            # ast.walk 是广度优先，嵌套分支会错位：改按源码行号排成源码顺序
                            rows.append((method_index, node.lineno, method[3:], found[0], found[1]))
    rows.sort()
    return [[method, op, path] for _, _, method, op, path in rows]


def find_class_method(sources, class_name: str, method_name: str):
    """在多份源码里定位 `class <class_name>` 的 `<method_name>` 方法（AST FunctionDef）。

    阶段 3b 起 `Handler` 已搬出 `panel.py`（`panel_kit/http.py`），"方法体 ≤ 40 行" 这类
    结构守卫不能再钉单文件；找不到直接 AssertionError（fail-loud，不静默跳过）。
    """
    import ast

    for source in sources:
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, ast.ClassDef) and node.name == class_name:
                for child in node.body:
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                            and child.name == method_name:
                        return child
    raise AssertionError("未找到 %s.%s（扫描 %d 份源码）" % (class_name, method_name, len(sources)))

def probe_hashes(start_cloud_module, start_cloud_src: str) -> dict:
    """StartCloudController 类级赋值中运行时值为 str 的常量（= 25 个 JS 探针）的名字与哈希。

    名字与顺序取自 AST（类体里的赋值语句），值取运行时 getattr，哈希 = sha256(utf-8)。
    """
    import ast

    tree = ast.parse(start_cloud_src)
    cls = next(node for node in tree.body
               if isinstance(node, ast.ClassDef) and node.name == "StartCloudController")
    names = []
    for node in cls.body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        for name in targets:
            value = getattr(start_cloud_module.StartCloudController, name)
            if isinstance(value, str):
                names.append(name)
    klass = start_cloud_module.StartCloudController
    return {
        "names": names,
        "sha256": {name: sha256_text(getattr(klass, name)) for name in names},
        "lengths": {name: len(getattr(klass, name)) for name in names},
    }


def next_action_table(panel) -> dict:
    return {key: dict(value) for key, value in panel.NEXT_ACTION.items()}


def snapshot_get_root(tmp_dir: Path):
    """在空数据目录下起真实服务取 GET / 的 (status, headers, body)。"""
    panel = load_panel(tmp_dir)
    with PanelServer(panel) as server:
        return server.request("GET", "/")
