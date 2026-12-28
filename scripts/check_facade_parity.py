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

安全：start_cloud.py 顶层只 import 标准库（selenium 在 launch() 内惰性导入），
本脚本只 import、不实例化，不触发任何浏览器/文件/网络副作用。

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
    msgs = _diff(cur, base)
    for m in msgs:
        print(f"FACADE-PARITY: FINDING {m}")
    if msgs:
        print(f"FACADE-PARITY: FAIL（{len(msgs)} 处门面差异；方法 {cur['method_count']}/{base['method_count']}，探针 {cur['probe_count']}/{base['probe_count']}）")
        return 1
    print(f"FACADE-PARITY: PASS（{cur['method_count']} 个方法、{cur['probe_count']} 个 JS 探针与基线全等）")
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
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
