"""切片 0.6 DOM 用例的 pytest 配置（新增文件，不改任何既有 conftest / 测试）。

- 注册 `dom` 标记：需要 google-chrome / chromium 的页面行为用例（HTTP 桩 + headless --dump-dom）。
- 禁止在 CI 里设置 NARUTO_SNAPSHOT_UPDATE=1：DOM-6 的端点调用金样只能在冻结基线上本地生成一次，
  CI 只做比对；检测到该变量直接失败，防止金样被悄悄重写。
"""
from __future__ import annotations

import os

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "dom: 需要 google-chrome/chromium 的页面行为用例（HTTP 桩 + headless --dump-dom）")
    if os.environ.get("NARUTO_SNAPSHOT_UPDATE") == "1" and (os.environ.get("GITHUB_ACTIONS") == "true" or os.environ.get("CI")):
        raise pytest.UsageError("CI 中禁止设置 NARUTO_SNAPSHOT_UPDATE=1：金样只能在冻结基线上本地生成一次")
