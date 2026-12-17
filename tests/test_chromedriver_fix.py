"""0.1.9 chromedriver 断点修复单测：下载 URL 走 npmmirror、版本匹配、launch 接 NARUTO_DRIVER。"""

from __future__ import annotations

import importlib.util
import json
import zipfile
from io import BytesIO
from pathlib import Path

import pytest


def load_panel() -> object:
    spec = importlib.util.spec_from_file_location(
        "panel_mod", str(Path(__file__).resolve().parents[1] / "app" / "panel" / "panel.py")
    )
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_detect_chromium_version(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    panel = load_panel()

    class FakeResult:
        stdout = "Chromium 156.0.8078.79 built on Ubuntu, running on Ubuntu 20.04\n"
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *a, **k: FakeResult())
    assert panel.detect_chromium_version("/usr/bin/chromium") == "156.0.8078.79"


def test_download_chromedriver_url_is_npmmirror(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """下载源必须是 npmmirror（本机可达）；不得走 googlechromelabs（selenium-manager 断点）。"""
    panel = load_panel()
    captured: list[str] = []

    def fake_fetch(url: str, dest: Path) -> None:
        captured.append(url)
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("chromedriver-linux64/chromedriver", "#!/bin/sh\n")
        dest.write_bytes(buf.getvalue())

    monkeypatch.setattr(panel, "fetch_file", fake_fetch)
    driver = panel.download_chromedriver("156.0.8078.79", tmp_path / "cd")
    assert "npmmirror.com/-/binary/chrome-for-testing/156.0.8078.79/linux64/chromedriver-linux64.zip" in captured[0]
    assert driver.is_file()
    assert not any("googlechromelabs" in u for u in captured)


def test_engine_has_no_googlechromelabs_reference() -> None:
    """引擎代码不得引用 googlechromelabs（G4 对偶：出现必红）。"""
    source = Path(__file__).resolve().parents[1] / "app" / "engine"
    for py in source.rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="replace")
        assert "googlechromelabs" not in text, f"{py.name} 引用 selenium-manager CDN"


def test_launch_wires_driver_and_binary() -> None:
    """start_cloud.launch 必须接 NARUTO_DRIVER（Service executable_path）与 binary_location=NARUTO_BROWSER。"""
    source = Path(__file__).resolve().parents[1] / "app" / "engine" / "start_cloud.py"
    text = source.read_text(encoding="utf-8")
    assert 'options.binary_location = os.environ.get("NARUTO_BROWSER")' in text
    assert 'Service(executable_path=driver_path' in text
    assert 'os.environ.get("NARUTO_DRIVER")' in text
    assert 'webdriver.Chrome(service=service, options=options)' in text
