#!/usr/bin/env python3
"""G11 chromedriver 配对冒烟门禁：真拉起 webdriver.Chrome 证明 driver↔browser 兼容。

0.1.8 真机教训：selenium 首次联网自动下载 chromedriver 依赖不可达域名 → 4 秒崩溃。
0.1.9 起 driver 由 npmmirror 本地获取（NARUTO_DRIVER），本门禁「不能只验文件存在」——
必须真跑一次 webdriver.Chrome 配对拉起（headless），配对失败即红。

用法：python3 scripts/check_driver_pairing.py [--self-test]
环境：CHROME_BIN=<chromium 可执行路径>  NARUTO_DRIVER=<chromedriver 路径>（或同 args）
依赖：selenium（pip 安装；CI job 内安装）
"""
from __future__ import annotations

import os
import sys


def run_pairing(chrome: str, driver: str) -> str | None:
    """返回 None=成功；失败返回错误信息。"""
    try:
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service
    except ImportError as exc:
        return f"selenium 未安装（{exc}）"
    opts = Options()
    opts.binary_location = chrome
    opts.add_argument("--headless")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    try:
        svc = Service(executable_path=driver)
        with webdriver.Chrome(service=svc, options=opts) as wd:
            wd.get("about:blank")
            return None
    except Exception as exc:
        return f"webdriver.Chrome 配对拉起失败：{type(exc).__name__}: {exc}"


def main() -> int:
    if "--self-test" in sys.argv:
        # 坏 driver 路径必须失败（对偶：门禁不是永远绿）
        err = run_pairing("/nonexistent/chrome", "/nonexistent/chromedriver")
        if err is None:
            print("SELF-TEST: FAIL（坏 driver 竟配对成功）")
            return 1
        print("SELF-TEST: PASS（坏 driver 被检出：%s）" % err.split(":")[0])
        return 0

    chrome = os.environ.get("CHROME_BIN")
    driver = os.environ.get("NARUTO_DRIVER")
    if not chrome or not driver:
        print("DRIVER-PAIR: FAIL（缺 CHROME_BIN / NARUTO_DRIVER）")
        return 1
    err = run_pairing(chrome, driver)
    if err is not None:
        print(f"DRIVER-PAIR: FAIL {err}")
        return 1
    print(f"DRIVER-PAIR: PASS（chromedriver 与 {chrome} 真拉起配对成功）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
