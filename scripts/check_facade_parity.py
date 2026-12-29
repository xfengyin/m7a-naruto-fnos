#!/usr/bin/env python3
"""门面等价门禁：StartCloudController 的方法面与 25 个 JS 探针常量必须与基线全等。

用途（技术方案 §2.8 门面保留、§3.3、§5 阶段 0 切片 0.2）：
  阶段 2 拆 start_cloud.py 时，25 个测试文件直接 import StartCloudController、
  161 行触碰其私有成员。门面必须保留全部 53 个方法名（含 property 的 getter/setter）
  与 25 个 JS 探针常量的**值**——探针是发给浏览器的行为，改一个字符就不是纯重构。

判据（与 tests/ci-facade-baseline.json 全等才 PASS）：
  1. 方法面：按 AST 收集类体内全部 FunctionDef，记录 (名字, 装饰器种类) 的多重集。
     装饰器种类 ∈ {plain, property, <name>.setter, staticmethod, classmethod}。
     口径 = 53 = 50 plain + login_block 的 property 与 setter + _qr_rect staticmethod。
  2. JS 探针：类体里名字以 _JS 结尾的赋值，**import 后取运行期值**的 sha256
     （8 个常量引用同类内其他常量做拼接，静态求值会漏；运行期取值由解释器保证一致）。
     探针值用 UTF-8 编码后取 sha256。

阶段 2a 扩展（第三类断言：属性面）：
   3. 属性面：类内 `self.<name>` 的写入并集（含注解赋值）必须与脚本内显式常量
      `EXPECTED_ATTRS` **完全相等**（缺失/多出都 FAIL），且 `login_block` 必须是
      property + setter。基准取自冻结基线 refactor-base-0.1.30 的属性集合，以常量写死，
      不依赖运行时 import 基线 tag，也**不写进** tests/ci-facade-baseline.json。
   4. 写后语义（W-1..W-5）：真实构造最小实例（临时目录，不碰仓库文件），校验
      写入直达、私有名与 property 同源、以及 `login_block` 非空时 `invalidate_qr()`
      恰好 1 次 / 置 None 时 0 次。

安全：start_cloud.py 顶层只 import 标准库（selenium 在 launch() 内惰性导入），
本脚本只 import、不实例化，不触发任何浏览器/文件/网络副作用（写后语义用临时目录，
且不调用真实的 invalidate_qr，而是以实例级计数闭包替换）。

用法：
  python3 scripts/check_facade_parity.py            # 比对基线
  python3 scripts/check_facade_parity.py --write    # 把当前面写入 tests/ci-facade-baseline.json
  python3 scripts/check_facade_parity.py --self-test  # 负对照：坏基线必须 FAIL
退出码：0 PASS；1 FAIL（面变了或基线缺失）；2 SELF-ERROR（import 失败等自身问题）。
"""
from __future__ import annotations

import ast
import hashlib
import importlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENGINE = ROOT / "app" / "engine"
MODULE = "start_cloud"
CLASS = "StartCloudController"
OUT = ROOT / "tests" / "ci-facade-baseline.json"


def _kind(fn: ast.FunctionDef) -> str:
    ds = []
    for d in fn.decorator_list:
        if isinstance(d, ast.Name):
            ds.append(d.id)
        elif isinstance(d, ast.Attribute) and isinstance(d.value, ast.Name):
            ds.append(f"{d.value.id}.{d.attr}")
        else:
            ds.append(ast.unparse(d))
    return ",".join(sorted(ds)) if ds else "plain"


def method_surface(tree: ast.Module) -> list[list[str]]:
    cls = _find_class(tree)
    out = []
    for n in cls.body:
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
            out.append([n.name, _kind(n)])
    out.sort()
    return out


def _find_class(tree: ast.Module) -> ast.ClassDef:
    for n in tree.body:
        if isinstance(n, ast.ClassDef) and n.name == CLASS:
            return n
    raise LookupError(f"{MODULE}.py 里找不到 class {CLASS}")


def js_names(tree: ast.Module) -> list[str]:
    cls = _find_class(tree)
    return sorted(
        t.id
        for n in cls.body
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
        for t in n.targets
        if t.id.endswith("_JS")
    )


def probe_hashes(tree: ast.Module) -> dict[str, str]:
    for path in (str(ROOT / "app"), str(ENGINE)):
        if path not in sys.path:
            sys.path.insert(0, path)
    mod = importlib.import_module(MODULE)
    cls = getattr(mod, CLASS)
    out = {}
    for name in js_names(tree):
        val = getattr(cls, name)
        if not isinstance(val, str):
            raise TypeError(f"{CLASS}.{name} 不是 str（{type(val).__name__}）")
        out[name] = hashlib.sha256(val.encode("utf-8")).hexdigest()
    return out


#: 属性面基准（冻结基线 refactor-base-0.1.30 的 `self.<name>` 写入并集，含注解赋值）。
#: 常量变更必须同时给出负控证据（见 --self-test 的 6 项负对照）。
EXPECTED_ATTRS: frozenset[str] = frozenset({
    '_detail_handle', '_dialog_root', '_enter_polls', '_launched', '_log', '_login_block',
    '_login_miss', 'browser', 'data_dir', 'debug_port', 'driver', 'last_enter', 'login_block',
    'login_reused', 'login_state', 'profile_dir', 'progress_callback', 'qr_expired', 'qr_file',
    'qr_refresh_clicked', 'queue_position', 'queue_requeue_failures', 'queue_requeues',
    'queue_session_expired', 'queue_stalled', 'queue_waited_s', 'requeue_failure_limit',
    'requeue_limit',
})


def _impl_classes(tree: ast.Module, root: Path = ROOT) -> list[ast.ClassDef]:
    """控制器对象的实现类集合：目标类 + 它在本仓/引擎树里的直接基类（阶段 2b 的 mixin）。

    属性面守的是「控制器对象暴露的属性」，而 2b 把方法体搬进 LaunchGate /
    EnterGameGate / BackNavGate 后，`self.<attr> = ...` 的写入点也随之搬走；
    只扫目标类会把搬走的写入误判成「属性缺失」。故按类名解析直接基类，
    在 root 的 app/engine 全树里查找同名 ClassDef 一并计入（找不到的基类忽略，
    例如 object/Protocol）。

    root 必须与被分析的 tree 同源：自测分析副本树时若仍读真实仓库，
    副本里的 mixin 注入会被漏检（§5.31 第 3 条 M1）。
    """
    cls = _find_class(tree)
    bases = [b.id for b in cls.bases if isinstance(b, ast.Name)]
    out = [cls]
    if not bases:
        return out
    seen = set(bases)
    candidates: list[ast.Module] = [tree]
    for py in sorted((root / "app" / "engine").rglob("*.py")):
        try:
            candidates.append(ast.parse(py.read_text(encoding="utf-8")))
        except SyntaxError:
            continue
    for mod in candidates:
        for n in mod.body:
            if isinstance(n, ast.ClassDef) and n.name in seen:
                out.append(n)
    return out


def attr_surface(tree: ast.Module, root: Path = ROOT) -> set[str]:
    """控制器对象（含 mixin 实现类）内 self.<name> 的写入目标并集。"""
    out: set[str] = set()
    for cls in _impl_classes(tree, root):
        for n in ast.walk(cls):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id == "self" \
                    and isinstance(n.ctx, ast.Store):
                out.add(n.attr)
            elif isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Attribute) \
                    and isinstance(n.target.value, ast.Name) and n.target.value.id == "self":
                out.add(n.target.attr)
    return out


def attr_findings(tree: ast.Module, root: Path = ROOT) -> list[str]:
    """属性面：缺失 / 多出 / login_block 的 property+setter 结构。"""
    msgs: list[str] = []
    actual = attr_surface(tree, root)
    for name in sorted(EXPECTED_ATTRS - actual):
        msgs.append(f"属性缺失: {name}")
    for name in sorted(actual - EXPECTED_ATTRS):
        msgs.append(f"属性多出（基线无此属性）: {name}")
    name_kinds = [(n.name, _kind(n)) for n in _find_class(tree).body if isinstance(n, ast.FunctionDef)]
    if ("login_block", "property") not in name_kinds:
        msgs.append("login_block 必须是 property")
    if ("login_block", "login_block.setter") not in name_kinds:
        msgs.append("login_block 必须有 setter")
    return msgs


def _reload_controller(root: Path):
    """按给定 root 重新导入 start_cloud（自测时指向副本树，避免模块缓存串树）。"""
    for m in [k for k in list(sys.modules)
              if k == MODULE or k == "engine" or k.startswith("engine.") or k.startswith("panel")]:
        del sys.modules[m]
    app = root / "app"
    for path in (str(app), str(app / "engine")):
        if path not in sys.path:
            sys.path.insert(0, path)
    mod = importlib.import_module(MODULE)
    return getattr(mod, CLASS)


def runtime_findings(root: Path) -> list[str]:
    """写后语义 W-1..W-5（真实构造最小实例；临时目录，不写仓库）。"""
    import tempfile

    msgs: list[str] = []
    try:
        cls = _reload_controller(root)
    except Exception as e:
        return [f"写后语义无法导入 {MODULE}: {type(e).__name__}: {e}"]
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        ctl = cls(data_dir=d, qr_file=d / "q.png", log=lambda m: None)

        sentinel = object()
        # W-1 写入直达：driver
        ctl.driver = sentinel
        if ctl.driver is not sentinel:
            msgs.append("W-1 ctl.driver 写入未直达（读到的是别的对象）")
        # W-2 写入直达：last_enter（同一对象）
        ctl.last_enter = {"reason": "probe"}
        if ctl.last_enter != {"reason": "probe"}:
            msgs.append("W-2 ctl.last_enter 写入后读回不一致")
        # W-3 私有名直写与 property 同源
        ctl._login_block = "security_check"
        if ctl.login_block != "security_check":
            msgs.append("W-3 _login_block 直写后 login_block 读回不一致")
        # W-4 _dialog_root 直写可读回
        ctl._dialog_root = sentinel
        if ctl._dialog_root is not sentinel:
            msgs.append("W-4 _dialog_root 直写后读回不是同一对象")
        # W-5 setter 副作用次数：非空恰好 1 次；置 None 不新增
        calls: list[int] = []
        ctl.invalidate_qr = lambda: calls.append(1)
        ctl.login_block = "security_check"
        if len(calls) != 1:
            msgs.append(f"W-5 login_block 非空时 invalidate_qr 调用 {len(calls)} 次（应恰 1 次）")
        ctl.login_block = None
        if len(calls) != 1:
            msgs.append(f"W-5 login_block 置 None 后 invalidate_qr 累计 {len(calls)} 次（不应新增）")
        if ctl.login_block is not None:
            msgs.append("W-5 login_block 置 None 后未读回 None")
    return msgs


def build(tree: ast.Module | None = None) -> dict:
    if tree is None:
        tree = ast.parse((ENGINE / f"{MODULE}.py").read_text(encoding="utf-8"), filename=str(ENGINE / f"{MODULE}.py"))
    return {
        "class": f"{MODULE}.{CLASS}",
        "method_count": sum(1 for _ in method_surface(tree)),
        "methods": method_surface(tree),
        "probe_count": len(js_names(tree)),
        "probes": probe_hashes(tree),
    }


def _diff(cur: dict, base: dict) -> list[str]:
    msgs = []
    cm, bm = Counter(map(tuple, cur["methods"])), Counter(map(tuple, base["methods"]))
    for name, kind in sorted((bm - cm).keys()):
        msgs.append(f"方法缺失或装饰器变了: {name} [{kind}]")
    for name, kind in sorted((cm - bm).keys()):
        msgs.append(f"方法新增或装饰器变了: {name} [{kind}]")
    cp, bp = cur["probes"], base["probes"]
    for k in sorted(set(bp) - set(cp)):
        msgs.append(f"JS 探针缺失: {k}")
    for k in sorted(set(cp) - set(bp)):
        msgs.append(f"JS 探针新增: {k}")
    for k in sorted(set(cp) & set(bp)):
        if cp[k] != bp[k]:
            msgs.append(f"JS 探针值变了: {k}  基线 {bp[k][:12]}… 当前 {cp[k][:12]}…")
    return msgs


def main() -> int:
    if "--self-test" in sys.argv:
        return self_test()
    try:
        cur = build()
    except Exception as e:  # import 失败、类不存在等：这是脚本自身或树结构问题
        print(f"FACADE-PARITY: SELF-ERROR 无法构建门面面: {type(e).__name__}: {e}")
        return 2

    if "--write" in sys.argv:
        OUT.write_text(json.dumps(cur, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"FACADE-PARITY: 已写入 {OUT.relative_to(ROOT)}（{cur['method_count']} 方法 / {cur['probe_count']} 探针）")
        return 0

    if not OUT.is_file():
        print(f"FACADE-PARITY: FAIL 基线缺失 {OUT.relative_to(ROOT)}（先运行 --write）")
        return 1
    base = json.loads(OUT.read_text(encoding="utf-8"))
    tree = ast.parse((ENGINE / f"{MODULE}.py").read_text(encoding="utf-8"), filename=str(ENGINE / f"{MODULE}.py"))
    msgs = _diff(cur, base) + attr_findings(tree, ROOT) + runtime_findings(ROOT)
    for m in msgs:
        print(f"FACADE-PARITY: FINDING {m}")
    if msgs:
        print(f"FACADE-PARITY: FAIL（{len(msgs)} 处门面差异；方法 {cur['method_count']}/{base['method_count']}，"
              f"探针 {cur['probe_count']}/{base['probe_count']}）")
        return 1
    actual = attr_surface(tree, ROOT)
    print(f"FACADE-PARITY: PASS（{cur['method_count']} 个方法、{cur['probe_count']} 个 JS 探针与基线全等；"
          f"属性面 {len(actual & EXPECTED_ATTRS)}/{len(EXPECTED_ATTRS)} 且写后语义 W-1..W-5 通过）")
    return 0


def self_test() -> int:
    """负对照：① 改一个探针哈希 ② 删一个方法 ③ 把 setter 改成 plain，三种都必须 FAIL。"""
    try:
        cur = build()
    except Exception as e:
        print(f"FACADE-PARITY: SELF-TEST SELF-ERROR 无法构建: {e}")
        return 2
    cases = {
        "探针哈希被改": lambda d: d["probes"].__setitem__(next(iter(d["probes"])), "0" * 64),
        "方法被删": lambda d: d["methods"].pop(),
        "setter 装饰器丢失": lambda d: d["methods"].__setitem__(
            next(i for i, m in enumerate(d["methods"]) if m[1] == "login_block.setter"), ["login_block", "plain"]
        ),
        "探针被改名": lambda d: d["probes"].__setitem__("NEW_PROBE_JS", d["probes"].pop(next(iter(d["probes"])))),
    }
    ok = True
    for label, mutate in cases.items():
        bad = json.loads(json.dumps(cur))
        mutate(bad)
        if _diff(cur, bad):
            print(f"FACADE-PARITY: SELF-TEST PASS（{label}：检出 {len(_diff(cur, bad))} 处）")
        else:
            print(f"FACADE-PARITY: SELF-TEST FAIL（{label}：坏基线未被检出）")
            ok = False
    # 正对照：基线 == 当前 必须 0 差异
    if _diff(cur, json.loads(json.dumps(cur))):
        print("FACADE-PARITY: SELF-TEST FAIL（正对照：相同输入却报差异）")
        ok = False
    else:
        print("FACADE-PARITY: SELF-TEST PASS（正对照：相同输入 0 差异）")

    # 属性面/写后语义的 6 项负对照：复制真实树 → 注入违规 → 重新构建并断言必红
    import shutil
    import tempfile as _tf

    def _inject(root: Path, rel_path: str, old: str, new: str) -> None:
        py = root / "app" / rel_path
        text = py.read_text(encoding="utf-8")
        assert old in text, f"注入锚点缺失: {rel_path}: {old!r}"
        py.write_text(text.replace(old, new, 1), encoding="utf-8")

    def _inject_all(root: Path, rel_path: str, old: str, new: str) -> None:
        py = root / "app" / rel_path
        text = py.read_text(encoding="utf-8")
        assert old in text, f"注入锚点缺失: {rel_path}: {old!r}"
        py.write_text(text.replace(old, new), encoding="utf-8")

    injections = [
        ("属性丢失（删 progress_callback 初始化行）",
         lambda t: _inject(t, "engine/start_cloud.py",
                           "        self.progress_callback: Any = None\n", "")),
        ("属性多出（新增实例属性）",
         lambda t: _inject(t, "engine/start_cloud.py",
                           "        self._launched = False\n",
                           "        self._launched = False\n        self.brand_new_attr = 1\n")),
        ("login_block setter 装饰器丢失",
         lambda t: _inject(t, "engine/start_cloud.py", "    @login_block.setter\n", "")),
        ("setter 不调 invalidate_qr",
         lambda t: _inject(t, "engine/start_cloud.py",
                           "        LoginGate.login_block.fset(self, value)",
                           "        self._login_block = value")),
        ("setter 调两次 invalidate_qr",
         lambda t: _inject(t, "engine/start_cloud.py",
                           "        LoginGate.login_block.fset(self, value)",
                           "        LoginGate.login_block.fset(self, value)\n"
                           "        LoginGate.login_block.fset(self, value)")),
        ("写后读回不一致（driver 写到别处）",
         lambda t: _inject(t, "engine/start_cloud.py",
                           "        self.driver: Any = None  # selenium WebDriver，懒加载",
                           "        self._driver: Any = None  # selenium WebDriver，懒加载")),
        # 阶段 2b 后属性写入几乎全在 mixin：注入必须落在副本树的 mixin 里，
        # 否则 _impl_classes 读真实仓库会把副本注入吞掉（§5.31 第 3 条 M1）。
        ("mixin 属性丢失（launch.py 的 _enter_polls 改名）",
         lambda t: _inject_all(t, "engine/enter_game/launch.py",
                               "self._enter_polls", "self._enter_polls_gone")),
        ("mixin 属性多出（launch.py 新增实例属性）",
         lambda t: _inject(t, "engine/enter_game/launch.py",
                           "        self._enter_polls = 0\n",
                           "        self._enter_polls = 0\n        self.brand_new_mixin_attr = 1\n")),
    ]
    with _tf.TemporaryDirectory() as td:
        tmp = Path(td)
        for label, inject in injections:
            shutil.rmtree(tmp / "app", ignore_errors=True)
            shutil.copytree(ROOT / "app", tmp / "app",
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            inject(tmp)
            try:
                tree_bad = ast.parse((tmp / "app" / "engine" / f"{MODULE}.py").read_text(encoding="utf-8"))
                bad_msgs = attr_findings(tree_bad, tmp) + runtime_findings(tmp)
            except Exception as e:
                bad_msgs = [f"{type(e).__name__}: {e}"]
            if bad_msgs:
                print(f"FACADE-PARITY: SELF-TEST PASS（{label}：检出 {len(bad_msgs)} 条，如 {bad_msgs[0]}）")
            else:
                print(f"FACADE-PARITY: SELF-TEST FAIL（{label}：坏树未被检出）")
                ok = False
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
