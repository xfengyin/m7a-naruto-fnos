"""更新检查离线回退测试：API 限流/镜像 502 时使用 GitHub Releases HTML/Atom。"""

from __future__ import annotations

import importlib.util
import io
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
API = "https://api.github.com/repos/xfengyin/m7a-naruto-fnos/releases/latest"
MIRROR = "https://github.kotori.top/https://api.github.com/repos/xfengyin/m7a-naruto-fnos/releases/latest"
LATEST = "https://github.com/xfengyin/m7a-naruto-fnos/releases/latest"
TAG_URL = "https://github.com/xfengyin/m7a-naruto-fnos/releases/tag/v0.1.19"
EXPANDED = "https://github.com/xfengyin/m7a-naruto-fnos/releases/expanded_assets/v0.1.19"
ASSET_URL = "https://github.com/xfengyin/m7a-naruto-fnos/releases/download/v0.1.19/com.naruto.daily.fpk"
ATOM = "https://github.com/xfengyin/m7a-naruto-fnos/releases.atom"


class FakeResponse:
    def __init__(self, body: bytes = b"", url: str = "") -> None:
        self._body = body
        self._url = url

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, *args):
        return self._body

    def geturl(self) -> str:
        return self._url


def _http_error(url: str, code: int, headers: dict | None = None, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", headers or {}, io.BytesIO(body))


def _load_panel():
    spec = importlib.util.spec_from_file_location("naruto_panel_update_under_test", ROOT / "app" / "panel" / "panel.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install(monkeypatch, panel, handler):
    calls: list[str] = []

    def fake_urlopen(request, timeout=10):
        url = getattr(request, "full_url", str(request))
        calls.append(url)
        return handler(url)

    monkeypatch.setattr(panel.urllib.request, "urlopen", fake_urlopen)
    return calls


def _html_handler(url: str):
    if url == API:
        raise _http_error(url, 403, {"X-RateLimit-Remaining": "0"}, b'{"message":"API rate limit exceeded"}')
    if url == MIRROR:
        raise _http_error(url, 502, body=b"<html>502 Bad Gateway</html>")
    if url == LATEST:
        return FakeResponse(b"<html>release</html>", TAG_URL)
    if url == EXPANDED:
        return FakeResponse(
            b'<a href="/xfengyin/m7a-naruto-fnos/releases/download/v0.1.19/com.naruto.daily.fpk">FPK</a>'
        )
    raise AssertionError("unexpected update URL: " + url)


def test_client_update_falls_back_to_releases_html(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.19")
    calls = _install(monkeypatch, panel, _html_handler)
    result = panel.check_client_update()
    assert result["ok"] is True
    assert result["up_to_date"] is True
    assert result["current"] == result["latest"] == "0.1.19"
    release = panel.client_release()
    assert release["tag"] == "v0.1.19"
    assert release["url"] == ASSET_URL
    assert release["name"] == "com.naruto.daily.fpk"
    assert calls[:4] == [API, MIRROR, LATEST, EXPANDED]


def test_engine_update_falls_back_to_releases_html(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "latest_run", lambda: {"version": "0.1.19"})
    _install(monkeypatch, panel, _html_handler)
    github = panel.github_update()
    assert github["latest"] == "v0.1.19"
    assert github["url"] == TAG_URL
    result = panel.check_update()
    assert result["ok"] is True
    assert result["up_to_date"] is True
    assert result["current"] == "0.1.19"


def test_atom_fallback_after_html_failure(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.19")
    atom = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>release</title>
    <link rel="alternate" href="https://github.com/xfengyin/m7a-naruto-fnos/releases/tag/v0.1.19"/>
    <content type="html">&lt;h2&gt;0.1.19&lt;/h2&gt;</content>
  </entry>
</feed>"""

    def handler(url: str):
        if url in (API, MIRROR):
            raise _http_error(url, 403 if url == API else 502, {"X-RateLimit-Remaining": "0"},
                              b'{"message":"API rate limit exceeded"}')
        if url == LATEST:
            raise urllib.error.URLError("html unavailable")
        if url == ATOM:
            return FakeResponse(atom)
        raise AssertionError("unexpected update URL: " + url)

    calls = _install(monkeypatch, panel, handler)
    result = panel.check_client_update()
    assert result["ok"] is True
    assert result["up_to_date"] is True
    assert panel.client_release()["tag"] == "v0.1.19"
    assert panel.client_release()["url"] == ""
    assert ATOM in calls


def test_api_success_remains_preferred(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.19")
    body = (
        '{"tag_name":"v0.1.19","html_url":"%s","body":"notes","assets":['
        '{"name":"com.naruto.daily.fpk","browser_download_url":"%s"}]}' % (TAG_URL, ASSET_URL)
    ).encode()

    def handler(url: str):
        if url == API:
            return FakeResponse(body)
        raise AssertionError("API success must not trigger fallback: " + url)

    calls = _install(monkeypatch, panel, handler)
    result = panel.check_client_update()
    assert result["ok"] is True and result["up_to_date"] is True
    release = panel.client_release()
    assert release["url"] == ASSET_URL
    assert calls == [API, API]


def test_failure_message_classifies_api_limit_mirror_and_network(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.19")

    def handler(url: str):
        if url == API:
            raise _http_error(url, 403, {"X-RateLimit-Remaining": "0"}, b'{"message":"API rate limit exceeded"}')
        if url == MIRROR:
            raise _http_error(url, 502, body=b"502")
        raise urllib.error.URLError("network down")

    _install(monkeypatch, panel, handler)
    result = panel.check_client_update()
    assert result["ok"] is False
    assert "up_to_date" not in result
    error = result["error"]
    assert "GitHub API：API 限流（HTTP 403）" in error
    assert "备用镜像：HTTP 502" in error
    assert "Releases 网页：网络不可达" in error
    assert "Releases Atom：网络不可达" in error
    assert panel.check_update()["ok"] is False


def test_html_rejects_cross_domain_release_redirect(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.19")

    def handler(url: str):
        if url in (API, MIRROR):
            raise _http_error(url, 403 if url == API else 502, {"X-RateLimit-Remaining": "0"},
                              b'{"message":"API rate limit exceeded"}')
        if url == LATEST:
            return FakeResponse(
                b"<html>release</html>",
                "https://evil.example/xfengyin/m7a-naruto-fnos/releases/tag/v0.1.19",
            )
        if url == ATOM:
            raise urllib.error.URLError("atom unavailable")
        raise AssertionError("unexpected update URL: " + url)

    calls = _install(monkeypatch, panel, handler)
    result = panel.check_client_update()
    assert result["ok"] is False
    assert "Releases 网页：响应格式异常" in result["error"]
    assert EXPANDED not in calls
    assert panel.client_release() is None


def test_html_rejects_cross_domain_and_wrong_repo_assets(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.18")

    def handler(url: str):
        if url == API:
            raise _http_error(url, 403, {"X-RateLimit-Remaining": "0"}, b'{"message":"API rate limit exceeded"}')
        if url == MIRROR:
            raise _http_error(url, 502, body=b"502")
        if url == LATEST:
            return FakeResponse(b"<html>release</html>", TAG_URL)
        if url == EXPANDED:
            return FakeResponse(
                b'<a href="https://evil.example/xfengyin/m7a-naruto-fnos/releases/download/v0.1.19/com.naruto.daily.fpk">bad</a>'
                b'<a href="/other/repo/releases/download/v0.1.19/com.naruto.daily.fpk">wrong repo</a>'
                b'<a href="/xfengyin/m7a-naruto-fnos/releases/download/v0.1.19/other.fpk">wrong name</a>'
            )
        raise AssertionError("unexpected update URL: " + url)

    _install(monkeypatch, panel, handler)
    result = panel.check_client_update()
    assert result["ok"] is False
    assert result.get("up_to_date") is not True
    assert "未找到本仓 FPK 下载地址" in result["error"]
    release = panel.client_release()
    assert release["tag"] == "v0.1.19"
    assert release["url"] == ""


def test_atom_only_tag_does_not_claim_update_ready(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.18")
    atom = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>release</title>
    <link rel="alternate" href="https://github.com/xfengyin/m7a-naruto-fnos/releases/tag/v0.1.19"/>
  </entry>
</feed>"""

    def handler(url: str):
        if url in (API, MIRROR):
            raise _http_error(url, 403 if url == API else 502, {"X-RateLimit-Remaining": "0"},
                              b'{"message":"API rate limit exceeded"}')
        if url == LATEST:
            raise urllib.error.URLError("html unavailable")
        if url == ATOM:
            return FakeResponse(atom)
        raise AssertionError("unexpected update URL: " + url)

    _install(monkeypatch, panel, handler)
    result = panel.check_client_update()
    assert result["ok"] is False
    assert result.get("up_to_date") is not True
    assert "未找到本仓 FPK 下载地址" in result["error"]
    assert panel.client_release()["url"] == ""


def test_html_rejects_cross_domain_expanded_assets_redirect(monkeypatch) -> None:
    panel = _load_panel()
    monkeypatch.setattr(panel, "panel_version", lambda: "0.1.18")

    def handler(url: str):
        if url == API:
            raise _http_error(url, 403, {"X-RateLimit-Remaining": "0"}, b'{"message":"API rate limit exceeded"}')
        if url == MIRROR:
            raise _http_error(url, 502, body=b"502")
        if url == LATEST:
            return FakeResponse(b"<html>release</html>", TAG_URL)
        if url == EXPANDED:
            return FakeResponse(
                b'<a href="/xfengyin/m7a-naruto-fnos/releases/download/v0.1.19/com.naruto.daily.fpk">fpk</a>',
                "https://evil.example/xfengyin/m7a-naruto-fnos/releases/expanded_assets/v0.1.19",
            )
        raise AssertionError("unexpected update URL: " + url)

    _install(monkeypatch, panel, handler)
    result = panel.check_client_update()
    assert result["ok"] is False
    assert result.get("up_to_date") is not True
    assert "未找到本仓 FPK 下载地址" in result["error"]
    assert panel.client_release()["url"] == ""
