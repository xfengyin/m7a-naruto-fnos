"""面板更新服务（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

25 个更新相关函数。打桩名字（`panel_version` / `latest_run`，实测 patch 名单）经
`host.<name>` 读取；模块内私有辅助互相调用保持裸名（§5.51 O1：只有被打桩的入口名字走 host）。
标准库改本模块顶层直接导入；`panel.py` 以导入形态再导出（§5.48，禁 `def` 委托壳）。
本模块无可变模块状态（无 `global` 语句）。
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import shutil
import socket
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlparse

from panel_kit import host

# 更新请求超时（仅本模块用，随模块搬出；默认参数在 def 时求值，不能走 host.）
UPDATE_TIMEOUT = 10

def panel_version():
    try:
        value = (host.PANEL_DIR / "VERSION").read_text(encoding="utf-8").strip()
        if value:
            return value
    except Exception:
        pass
    for manifest in (host.PANEL_DIR.parent / "manifest", Path("/var/apps/naruto-daily/manifest")):
        try:
            match = re.search(r"^version\s*=\s*(\S+)", manifest.read_text(encoding="utf-8"), re.M)
            if match:
                return match.group(1)
        except Exception:
            continue
    return "1.0.45"
def overview_reading(text, key):
    match = re.search(
        r"^%s:\s*(?:#.*)?\n\s+value:\s*([^\s#]+)\s*\n\s+timestamp:\s*([^\s#]+)" % re.escape(key),
        text, re.M)
    if not match:
        return None
    try:
        return {"value": float(match.group(1)), "timestamp": float(match.group(2))}
    except ValueError:
        return None
def _version_key(value):
    return tuple(int(part) for part in re.findall(r"\d+", str(value or "")))
def _valid_release_tag(tag):
    return bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tag or ""))
def _is_github_release_url(url, repo, tag):
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and parsed.path == "/%s/releases/tag/%s" % (repo, quote(tag, safe=""))
    )
def _is_github_asset_url(url, repo, tag):
    parsed = urlparse(url)
    expected = "/%s/releases/download/%s/%s" % (repo, quote(tag, safe=""), host.FPK_ASSET_NAME)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and unquote(parsed.path) == unquote(expected)
    )
def _is_github_expanded_url(url, repo, tag):
    parsed = urlparse(url)
    return (
        parsed.scheme == "https"
        and parsed.hostname == "github.com"
        and parsed.path == "/%s/releases/expanded_assets/%s" % (repo, quote(tag, safe=""))
    )
def _update_error_detail(exc):
    """只输出固定错误类别，不把 URL、响应正文或 token 带到面板。"""
    if isinstance(exc, urllib.error.HTTPError):
        code = exc.code
        if code == 403:
            body = ""
            try:
                body = exc.read(4096).decode("utf-8", "replace").lower()
            except Exception:
                pass
            try:
                remaining = str((exc.headers or {}).get("X-RateLimit-Remaining") or "")
            except Exception:
                remaining = ""
            if remaining == "0" or "rate limit" in body:
                return "API 限流（HTTP 403）"
        return "HTTP %s" % code
    if isinstance(exc, (urllib.error.URLError, TimeoutError, socket.timeout)):
        return "网络不可达"
    if isinstance(exc, (json.JSONDecodeError, ET.ParseError, ValueError)):
        return "响应格式异常"
    return "请求异常"
def _update_request(url, timeout=UPDATE_TIMEOUT):
    request = urllib.request.Request(url, headers={"User-Agent": "naruto-daily-fnos"})
    return urllib.request.urlopen(request, timeout=timeout)
def _release_from_api(repo):
    urls = (
        ("GitHub API", "https://api.github.com/repos/%s/releases/latest" % repo),
        ("备用镜像", "https://github.kotori.top/https://api.github.com/repos/%s/releases/latest" % repo),
    )
    errors = []
    for label, url in urls:
        try:
            with _update_request(url) as response:
                data = json.loads(response.read())
            if not isinstance(data, dict):
                raise ValueError("invalid release json")
            tag = str(data.get("tag_name") or "").strip()
            if not _valid_release_tag(tag):
                raise ValueError("missing tag_name")
            assets = data.get("assets") or []
            fpk = next((item for item in assets if item.get("name") == host.FPK_ASSET_NAME), None)
            asset_url = (fpk or {}).get("browser_download_url") or ""
            if not _is_github_asset_url(asset_url, repo, tag):
                asset_url = ""
            return {
                "tag": tag,
                "release_url": "https://github.com/%s/releases/tag/%s" % (repo, quote(tag, safe="")),
                "notes": data.get("body") or "",
                "asset_url": asset_url,
                "asset_name": host.FPK_ASSET_NAME if asset_url else "",
                "source": label,
            }, errors
        except Exception as exc:
            errors.append("%s：%s" % (label, _update_error_detail(exc)))
    return None, errors
def _release_from_html(repo):
    latest_url = "https://github.com/%s/releases/latest" % repo
    try:
        with _update_request(latest_url) as response:
            final_url = response.geturl() or latest_url
            response.read()
        match = re.search(r"/releases/tag/([^/?#]+)", urlparse(final_url).path)
        if not match:
            raise ValueError("missing release tag")
        tag = unquote(match.group(1))
        if not _valid_release_tag(tag) or not _is_github_release_url(final_url, repo, tag):
            raise ValueError("untrusted release redirect")
        release_url = "https://github.com/%s/releases/tag/%s" % (repo, quote(tag, safe=""))
        asset_url = ""
        asset_name = ""
        errors = []
        expanded_url = "https://github.com/%s/releases/expanded_assets/%s" % (
            repo, quote(tag, safe=""))
        try:
            with _update_request(expanded_url) as response:
                final_expanded = response.geturl() or expanded_url
                page = response.read().decode("utf-8", "replace")
            if not _is_github_expanded_url(final_expanded, repo, tag):
                raise ValueError("untrusted expanded assets redirect")
        except Exception as exc:
            page = ""
            errors.append("Releases 网页资产：%s" % _update_error_detail(exc))
        if page:
            for href in re.findall(r'href="([^"]+)"', page):
                href = html.unescape(href)
                candidate = urljoin("https://github.com/", href)
                if _is_github_asset_url(candidate, repo, tag):
                    asset_url = candidate
                    asset_name = host.FPK_ASSET_NAME
                    break
            if not asset_url:
                errors.append("Releases 网页资产：未找到本仓 FPK 链接")
        return {
            "tag": tag,
            "release_url": release_url,
            "notes": "",
            "asset_url": asset_url,
            "asset_name": asset_name,
            "source": "GitHub Releases HTML",
        }, errors
    except Exception as exc:
        return None, ["Releases 网页：%s" % _update_error_detail(exc)]
def _release_from_atom(repo):
    url = "https://github.com/%s/releases.atom" % repo
    try:
        with _update_request(url) as response:
            root = ET.fromstring(response.read())
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entry = root.find("atom:entry", ns)
        if entry is None:
            raise ValueError("missing release entry")
        tag = ""
        release_url = ""
        for link in entry.findall("atom:link", ns):
            href = link.get("href") or ""
            match = re.search(r"/releases/tag/([^/?#]+)", urlparse(href).path)
            if match:
                candidate = unquote(match.group(1))
                if not _valid_release_tag(candidate) or not _is_github_release_url(href, repo, candidate):
                    continue
                tag = candidate
                release_url = "https://github.com/%s/releases/tag/%s" % (
                    repo, quote(tag, safe=""))
                break
        if not tag:
            raise ValueError("missing release tag")
        notes = entry.findtext("atom:content", default="", namespaces=ns) or ""
        return {
            "tag": tag,
            "release_url": release_url,
            "notes": html.unescape(notes),
            "asset_url": "",
            "asset_name": "",
            "source": "GitHub Releases Atom",
        }, []
    except Exception as exc:
        return None, ["Releases Atom：%s" % _update_error_detail(exc)]
def _release_info(repo):
    info, errors = _release_from_api(repo)
    if info:
        return info, errors
    html_info, html_errors = _release_from_html(repo)
    errors.extend(html_errors)
    if html_info:
        return html_info, errors
    atom_info, atom_errors = _release_from_atom(repo)
    errors.extend(atom_errors)
    return atom_info, errors
def _update_failure_message(errors):
    detail = "；".join(errors)
    return "无法访问 GitHub Releases" + ("：" + detail if detail else "")
def github_update():
    info, _ = _release_info(host.ENGINE_REPO)
    if not info:
        return None
    return {"latest": info["tag"], "url": info["release_url"], "notes": info["notes"]}
def check_update():
    current = str((host.latest_run() or {}).get("version") or "").strip()
    info, errors = _release_info(host.ENGINE_REPO)
    if info:
        latest = info["tag"]
        if current and _version_key(latest) <= _version_key(current):
            return {"ok": True, "up_to_date": True, "current": current, "latest": current, "source": "GitHub"}
        return {"ok": True, "up_to_date": False, "current": current, "latest": latest,
                "url": info["release_url"], "notes": info["notes"], "source": "GitHub"}
    return {"ok": False, "error": _update_failure_message(errors), "current": current}
def weekly_status(text):
    now = datetime.now()
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    start = monday.timestamp()

    def number(key):
        try:
            return float(host.get_scalar(text, key) or 0)
        except Exception:
            return 0.0

    def enabled(key):
        return host.parse_bool(host.get_scalar(text, key))

    items = [
        (enabled("echo_of_war_enable"), number("echo_of_war_timestamp")),
        (enabled("currencywars_enable"), number("currencywars_timestamp")),
        (enabled("weekly_divergent_enable"), number("weekly_divergent_timestamp")),
        (any(enabled(k) for k in ("forgottenhall_enable", "purefiction_enable", "apocalyptic_enable")),
         max(number("forgottenhall_timestamp"), number("purefiction_timestamp"), number("apocalyptic_timestamp"))),
    ]
    active = [(on, ts) for on, ts in items if on]
    done = sum(1 for _, ts in active if ts >= start)
    return {"done": done, "total": len(active), "week_start": start}
def client_release():
    info, _ = _release_info(host.FPK_REPO)
    if not info:
        return None
    return {
        "tag": info["tag"],
        "url": info["asset_url"],
        "name": info["asset_name"],
        "notes": info["notes"],
    }
def check_client_update():
    current = host.panel_version()
    info, errors = _release_info(host.FPK_REPO)
    if not info:
        return {"ok": False, "error": _update_failure_message(errors), "current": current}
    latest = info["tag"].lstrip("v")
    if _version_key(latest) <= _version_key(current):
        return {"ok": True, "up_to_date": True, "current": current, "latest": current}
    if not info["asset_url"] or info["asset_name"] != host.FPK_ASSET_NAME:
        return {"ok": False, "error": "发现新版本 %s，但未找到本仓 FPK 下载地址" % latest,
                "current": current, "latest": latest}
    return {"ok": True, "up_to_date": False, "current": current, "latest": latest,
            "url": info["asset_url"], "name": info["asset_name"], "notes": info["notes"]}
def download_client_update():
    info = check_client_update()
    if not info.get("ok"):
        return False, info.get("error") or "检查更新失败"
    if info.get("up_to_date"):
        return False, "已经是最新版本"
    if not info.get("url"):
        return False, "没有找到 FPK 下载地址"
    target_dir = host.DATA / "updates"
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / (info["name"] or ("naruto-daily-" + info["latest"] + ".fpk"))
    with urllib.request.urlopen(info["url"], timeout=120) as response, target.open("wb") as out:
        shutil.copyfileobj(response, out)
    return True, str(target)
def channel_catalog_data():
    text = host.read_config_text()
    added = host.get_value(text, "notification_added_channels", "channels") or []
    try:
        if str(host.SRC) not in sys.path:
            sys.path.insert(0, str(host.SRC))
        from module.channel_catalog import CHANNELS
    except Exception:
        return {"channels": [], "added": added}
    channels = []
    for channel in CHANNELS:
        if channel.id == "winotify":
            continue
        fields = []
        for field in channel.fields:
            fields.append({
                "key": field.key, "label": field.label, "kind": field.kind,
                "description": field.description, "required": field.required,
                "secret": field.secret, "choices": list(field.choices),
                "placeholder": field.placeholder, "value": host.get_value(text, field.key,
                    "switch" if field.kind == "switch" else ("number" if field.kind == "number" else "text")),
            })
        channels.append({
            "id": channel.id, "name": channel.name, "description": channel.description,
            "enable_key": channel.enable_key, "enable": host.get_value(text, channel.enable_key, "switch"),
            "fields": fields,
        })
    return {"channels": channels, "added": added}
def list_workflows():
    items = []
    if host.WORKFLOWS.is_dir():
        for path in sorted(host.WORKFLOWS.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            items.append({
                "name": path.stem,
                "title": data.get("name") or path.stem,
                "steps": len(data.get("steps") or []),
                "mtime": datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
    return items
def gacha_overview():
    directory = host.DATA / "gacha"
    accounts = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            info = data.get("info") or {}
            records = data.get("list") or []
            uid = str(info.get("uid") or path.stem)
            five = sum(1 for row in records if str(row.get("rank_type")) == "5")
            times = [row.get("time") for row in records if row.get("time")]
            accounts.append({
                "uid": uid, "count": len(records), "five": five,
                "updated": info.get("updated") or (max(times) if times else ""),
            })
    return {"accounts": accounts}
def latest_run():
    if not host.RUNS.is_dir():
        return None
    active = host.read_json(host.RUNS / "active.json", None)
    if isinstance(active, dict):
        run_id = active.get("id") or active.get("run_id")
        if run_id:
            data = host.read_json(host.RUNS / (str(run_id) + ".json"), None)
            if isinstance(data, dict):
                return data
    files = [p for p in host.RUNS.glob("*.json") if p.name != "active.json"]
    if not files:
        return None
    newest = max(files, key=lambda p: p.stat().st_mtime)
    data = host.read_json(newest, None)
    return data if isinstance(data, dict) else None
def latest_log():
    # 0.1.13：runner 实时输出在 DATA/task.log（start_task 写），优先返回它——
    # 面板「等待输出…」根因是 latest_log 只扫 LOGS/ 与 SRC/logs，读不到 task.log。
    task_log = host.DATA / "task.log"
    if task_log.is_file():
        return task_log
    candidates = []
    for folder in (host.LOGS, host.SRC / "logs"):
        if folder.is_dir():
            candidates.extend(p for p in folder.glob("*.log") if p.is_file())
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)
