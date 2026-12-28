"""阶段 0 · 切片 0.7：按文件名给既有测试打 mfa / dom 标记（新增文件，不改既有测试）。

只做标记归类，不改断言、不改用例名、不跳过任何用例、不引入 sleep：
- mfa：tests/test_mfa_*.py（沿用 0.7 切片口径，供分片与 -ra 跳过清单统计）；
- dom：4 个带「需要 Chrome」跳过逻辑的既有文件 + 0.6 新增的 tests/characterization/test_index_page_dom.py；
- known_behavior：测试计划 §2.4 预留的标记（本文件只注册，不给既有用例添加）。

已由 tests/characterization/conftest.py 注册的 dom 标记在这里重复注册无副作用（pytest 允许同名 marker）；
该子目录的 conftest 继续保留，不改动。
"""
from __future__ import annotations

from pathlib import Path

import pytest

TESTS_DIR = Path(__file__).resolve().parent

DOM_FILES = frozenset({
    "test_qr_element_027.py",
    "test_qr_element_027_qa.py",
    "test_qr_expired_028_qa.py",
    "test_start_gate_026_qa.py",
    "characterization/test_index_page_dom.py",
})
MFA_PREFIX = "test_mfa_"


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "mfa: 依赖 maafw/Pillow 的 MFA 任务层用例（按文件名 test_mfa_* 标注）")
    config.addinivalue_line("markers", "dom: 需要 Chrome 的离线 DOM 夹具用例（按文件名标注）")
    config.addinivalue_line("markers", "known_behavior: 已知缺陷行为钉住用例（测试计划 §2.4）")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        path = Path(str(item.fspath))
        try:
            rel = path.relative_to(TESTS_DIR).as_posix()
        except ValueError:
            continue
        if path.name.startswith(MFA_PREFIX) and "mfa" not in item.keywords:
            item.add_marker(pytest.mark.mfa)
        if rel in DOM_FILES and "dom" not in item.keywords:
            item.add_marker(pytest.mark.dom)
