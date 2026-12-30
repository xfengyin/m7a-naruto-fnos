"""面板设置视图（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4）。

21 个设置 handler + 21 个配置/YAML/schema 辅助。`_schema_cache` 是 `global` 重绑定的
可变状态，按 R-同全局共置随 `regenerate_schema`/`load_schema` 搬进本模块，**不做导入式再导出**（§5.50）。
其余按 §5.51 O1：打桩名/入口常量/必留函数走 host，跨模块非打桩函数直接导入，同模块辅助裸名。
"""
from __future__ import annotations

import hmac
import json
import os
import re
import subprocess
from urllib.parse import parse_qs, urlparse

from panel_kit import host
from panel_kit.services.backup import backup_config, backup_data
from panel_kit.services.scheduler import load_schedule
from panel_kit.services.update import channel_catalog_data, list_workflows

# 可变状态与读写它的两个函数共置（R-同全局共置）；不做导入式再导出。
_schema_cache = None

def read_config_text():
    try:
        return host.CONFIG.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
def scalar_pattern(key):
    return re.compile(r"^(" + re.escape(key) + r":)[ \t]*(.*)$", re.M)
def get_scalar(text, key, default=None):
    match = scalar_pattern(key).search(text)
    if not match:
        return default
    raw = match.group(2).strip()
    if raw and raw[0] in "\"'":
        quote = raw[0]
        end = raw.find(quote, 1)
        return raw[1:end] if end > 0 else raw[1:]
    return raw.split(" #", 1)[0].strip()
def yaml_value(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(str(value), ensure_ascii=False)
def set_scalar(text, key, value):
    pattern = scalar_pattern(key)
    replacement = yaml_value(value)
    if pattern.search(text):
        return pattern.sub(lambda m: "%s %s" % (m.group(1), replacement), text, count=1)
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "%s: %s\n" % (key, replacement)
def parse_bool(value, default=False):
    if value is None:
        return default
    return str(value).strip().lower() in ("true", "1", "yes", "on")
def _key_line_index(lines, key):
    for index, line in enumerate(lines):
        if re.match(r"^" + re.escape(key) + r":", line):
            return index
    return -1
def _block_end(lines, start):
    last = start
    index = start + 1
    while index < len(lines):
        line = lines[index]
        if line.strip() == "":
            probe = index + 1
            while probe < len(lines) and lines[probe].strip() == "":
                probe += 1
            if probe < len(lines) and lines[probe].startswith((" ", "\t", "-")):
                index = probe
                continue
            break
        if line.startswith((" ", "\t", "-")):
            last = index
            index += 1
            continue
        break
    return last + 1
def get_team(text, key):
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index < 0:
        return []
    rest = lines[index][lines[index].find(":") + 1:]
    inline = rest.split("#", 1)[0].strip()
    value = None
    if inline and inline not in ("[]", "null", "~"):
        try:
            value = __import__("ast").literal_eval(inline)
        except Exception:
            return []
    else:
        end = _block_end(lines, index)
        block = [line.strip() for line in lines[index + 1:end] if line.strip()]
        parsed = []
        cursor = 0
        while cursor < len(block):
            item = block[cursor]
            if not item.startswith("- "):
                cursor += 1
                continue
            content = item[2:].strip()
            if content.startswith("- "):
                name = content[2:].strip()
                count = 0
                if cursor + 1 < len(block) and re.match(r"^- -?\d+$", block[cursor + 1]):
                    try:
                        count = int(block[cursor + 1][2:].strip())
                    except Exception:
                        count = 0
                    cursor += 1
                parsed.append([name, count])
            else:
                try:
                    v = __import__("ast").literal_eval(content)
                    if isinstance(v, (list, tuple)) and len(v) >= 2:
                        parsed.append([str(v[0]), int(v[1]) if isinstance(v[1], int) else 0])
                except Exception:
                    pass
            cursor += 1
        value = parsed
    if not isinstance(value, list):
        return []
    result = []
    for item in value:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            result.append([str(item[0]), int(item[1]) if isinstance(item[1], int) else 0])
    return result
def set_team(text, key, team):
    cleaned = []
    for item in team[:4]:
        name = str(item[0]).strip() if item else ""
        count = int(item[1]) if len(item) > 1 and str(item[1]).strip() not in ("", "-") else 0
        if name:
            cleaned.append([name, count])
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    new_block = ["  - " + repr(item) for item in cleaned] or ["  []"]
    if index < 0:
        lines.append(key + ":")
        lines.extend(new_block)
        return "\n".join(lines) + "\n"
    head = lines[index]
    colon = head.find(":")
    comment = ""
    rest = head[colon + 1:]
    if "#" in rest:
        comment = "  " + rest[rest.find("#"):].strip()
    lines[index:_block_end(lines, index)] = [head[:colon + 1] + comment] + new_block
    return "\n".join(lines) + "\n"
def config_form():
    text = read_config_text()
    scalars = {}
    for field in host.FORM_FIELDS:
        if field["type"] == "bool":
            scalars[field["key"]] = parse_bool(get_scalar(text, field["key"]))
        else:
            scalars[field["key"]] = get_scalar(text, field["key"], "")
    teams = {key: get_team(text, key) for key, _ in host.TEAM_KEYS}
    return {"scalars": scalars, "teams": teams}
def schema_file():
    return host.SCHEMA_RUNTIME if host.SCHEMA_RUNTIME.exists() else host.SCHEMA_FILE
def regenerate_schema():
    gen = host.PANEL_DIR / "gen_schema_runtime.py"
    if not gen.exists():
        return False
    env = host.build_env({"NARUTO_SRC": str(host.SRC), "NARUTO_SCHEMA_OUT": str(host.SCHEMA_RUNTIME)})
    subprocess.run([str(host.py_exe()), str(gen)], cwd=str(host.PANEL_DIR), env=env, timeout=180,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    global _schema_cache
    _schema_cache = host.read_json(host.SCHEMA_RUNTIME, _schema_cache or {"pages": []})
    return True
def load_schema():
    global _schema_cache
    if _schema_cache is None:
        _schema_cache = host.read_json(schema_file(), {"pages": []})
    return _schema_cache
def schema_types():
    types = {}
    for page in load_schema().get("pages", []):
        for group in page.get("groups", []):
            for field in group.get("fields", []):
                types[field["key"]] = field["type"]
    return types
def get_block_value(text, key):
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index < 0:
        return None
    inline = lines[index][lines[index].find(":") + 1:].split("#", 1)[0].strip()
    if inline and inline not in ("[]", "{}", "null", "~"):
        try:
            return __import__("ast").literal_eval(inline)
        except Exception:
            return inline
    end = _block_end(lines, index)
    block = "\n".join(lines[index + 1:end]).strip()
    if not block:
        return None
    try:
        return __import__("ast").literal_eval(block)
    except Exception:
        return None
def get_value(text, key, ftype):
    if "." in key:
        base, sub = key.split(".", 1)
        obj = get_block_value(text, base)
        return obj.get(sub, "") if isinstance(obj, dict) else ""
    if ftype == "team":
        return get_team(text, key)
    if ftype == "kv_select":
        try:
            import yaml
            data = yaml.safe_load(text) or {}
            value = data.get(key)
            return value if isinstance(value, dict) else None
        except Exception:
            return None
    if ftype in ("power_plan", "kv", "kv_number", "friend_list", "team_list", "template", "channels"):
        return get_block_value(text, key)
    raw = get_scalar(text, key)
    if ftype == "switch":
        return parse_bool(raw)
    if ftype == "number":
        try:
            return int(raw)
        except Exception:
            try:
                return float(raw)
            except Exception:
                return 0
    return raw if raw is not None else ""
def set_json_value(text, key, value):
    payload = json.dumps(value, ensure_ascii=False)
    lines = text.splitlines()
    index = _key_line_index(lines, key)
    if index >= 0:
        end = _block_end(lines, index)
        lines[index:end] = ["%s: %s" % (key, payload)]
        return "\n".join(lines) + "\n"
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "%s: %s\n" % (key, payload)
def set_value(text, key, ftype, value):
    if "." in key:
        base, sub = key.split(".", 1)
        obj = get_block_value(text, base)
        if not isinstance(obj, dict):
            obj = {}
        obj[sub] = value
        return set_json_value(text, base, obj)
    if ftype == "team":
        return set_team(text, key, value if isinstance(value, list) else [])
    if ftype in ("power_plan", "kv", "kv_number", "friend_list", "team_list", "template", "channels", "kv_select"):
        return set_json_value(text, key, value)
    if ftype == "switch":
        return set_scalar(text, key, bool(value))
    if ftype == "number":
        try:
            return set_scalar(text, key, int(value))
        except Exception:
            return set_scalar(text, key, value)
    return set_scalar(text, key, "" if value is None else str(value))
def apply_values(payload):
    text = read_config_text()
    if not text:
        return False, "config.yaml 还没生成"
    types = schema_types()
    values = payload.get("values") or {}
    for key, value in values.items():
        ftype = types.get(key)
        if not ftype:
            continue
        text = set_value(text, key, ftype, value)
    backup_config()
    try:
        import yaml
        yaml.safe_load(text)
    except ImportError:
        pass
    except Exception as exc:
        return False, "配置格式校验失败：%s" % exc
    tmp = host.CONFIG.with_name(host.CONFIG.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, host.CONFIG)
    return True, None
def apply_config_form(payload):
    text = read_config_text()
    if not text:
        return False, "config.yaml 还没生成"
    scalars = payload.get("scalars") or {}
    for field in host.FORM_FIELDS:
        key = field["key"]
        if key not in scalars:
            continue
        value = scalars[key]
        if field["type"] == "bool":
            text = set_scalar(text, key, bool(value))
        elif field["type"] == "select":
            if value not in field["options"]:
                return False, "无效选项：%s" % key
            text = set_scalar(text, key, value)
        else:
            text = set_scalar(text, key, str(value))
    teams = payload.get("teams") or {}
    valid = {key for key, _ in host.TEAM_KEYS}
    for key, team in teams.items():
        if key in valid and isinstance(team, list):
            text = set_team(text, key, team)
    backup_config()
    tmp = host.CONFIG.with_name(host.CONFIG.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, host.CONFIG)
    return True, None
def get_api_settings(page, path):
    page.send_json(200, {
        "mirror": host.load_settings().get("mirror", host.MIRROR),
        "channel": host.load_settings().get("channel", "stable"),
        "password_set": bool(host.current_password()),
    })
    return
def get_api_schema(page, path):
    page.send_json(200, load_schema())
    return
def get_api_backup(page, path):
    ok, result = backup_data()
    if ok:
        page.send_json(200, {"ok": True, "path": result})
    else:
        page.send_text(500, result)
    return
def get_api_network(page, path):
    page.send_json(200, {"allow_lan": host.allow_lan()})
    return
def get_api_channels(page, path):
    page.send_json(200, channel_catalog_data())
    return
def get_api_workflows(page, path):
    page.send_json(200, {"workflows": list_workflows()})
    return
def get_api_workflow(page, path):
    name = (parse_qs(urlparse(page.path).query).get("name") or [""])[0]
    target = host.WORKFLOWS / (name + ".json")
    if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
        page.send_json(200, json.loads(target.read_text(encoding="utf-8")))
    else:
        page.send_text(404, "not found")
    return
def get_api_values(page, path):
    text = read_config_text()
    types = schema_types()
    values = {key: get_value(text, key, ftype) for key, ftype in types.items()}
    page.send_json(200, values)
    return
def get_api_config(page, path):
    if not host.CONFIG.is_file():
        page.send_text(404, "config.yaml 还没生成")
        return
    page.send_text(200, read_config_text())
    return
def get_api_form(page, path):
    page.send_json(200, config_form())
    return
def get_api_schedule(page, path):
    page.send_json(200, load_schedule())
    return
def post_api_backup(page, path, body):
    ok, result = backup_data()
    if ok:
        page.send_json(200, {"ok": True, "path": result})
    else:
        page.send_text(500, result)
    return
def post_api_network(page, path, body):
    try:
        data = json.loads(body or "{}")
        allow = bool(data.get("allow_lan", True))
        (host.DATA / "network.json").write_text(json.dumps({"allow_lan": allow}, ensure_ascii=False), encoding="utf-8")
        page.send_json(200, {"ok": True, "allow_lan": allow, "restart": True})
    except Exception as exc:
        page.send_text(500, "保存失败：%s" % exc)
    return
def post_api_workflow_new(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        payload = {}
    name = str(payload.get("name") or "").strip()
    if not re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name):
        page.send_json(400, {"error": "invalid name"})
        return
    host.WORKFLOWS.mkdir(parents=True, exist_ok=True)
    target = host.WORKFLOWS / (name + ".json")
    if target.exists():
        page.send_json(409, {"error": "exists"})
        return
    target.write_text(json.dumps({"name": name, "steps": []}, ensure_ascii=False, indent=2), encoding="utf-8")
    page.send_json(200, {"ok": True, "name": name})
    return
def post_api_workflow_delete(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        payload = {}
    name = str(payload.get("name") or "").strip()
    target = host.WORKFLOWS / (name + ".json")
    if re.fullmatch(r"[\w\u4e00-\u9fff-]{1,40}", name) and target.is_file():
        target.unlink()
        page.send_json(200, {"ok": True})
    else:
        page.send_json(404, {"error": "not found"})
    return
def post_api_schedule(page, path, body):
    try:
        schedule = json.loads(body or "[]")
    except Exception:
        page.send_text(400, "计划格式不正确")
        return
    if not isinstance(schedule, list):
        page.send_text(400, "计划格式不正确")
        return
    cleaned = []
    for job in schedule[:20]:
        if not isinstance(job, dict):
            continue
        when = str(job.get("time") or "")
        if not re.match(r"^\d{2}:\d{2}$", when):
            continue
        if job.get("task") not in host.TASK_NAME:
            continue
        cleaned.append({"time": when, "task": job["task"], "enabled": bool(job.get("enabled", True))})
    host.write_json(host.SCHEDULE, cleaned)
    page.send_json(200, {"ok": True, "schedule": cleaned})
    return
def post_api_values(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "格式不正确")
        return
    ok, error = apply_values(payload or {})
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
def post_api_form(page, path, body):
    try:
        payload = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "表单格式不正确")
        return
    ok, error = apply_config_form(payload or {})
    if ok:
        page.send_json(200, {"ok": True})
    else:
        page.send_text(400, error)
    return
def post_api_config(page, path, body):
    if not body or not body.strip():
        page.send_text(400, "内容为空")
        return
    try:
        backup_config()
        tmp = host.CONFIG.with_name(host.CONFIG.name + ".tmp")
        tmp.write_text(body, encoding="utf-8")
        os.replace(tmp, host.CONFIG)
        page.send_json(200, {"ok": True})
    except Exception as exc:
        page.send_text(500, "保存失败：%s" % exc)
    return
def post_api_settings(page, path, body):
    try:
        data = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "格式不正确")
        return
    settings = host.load_settings()
    if "mirror" in data:
        if data["mirror"] not in host.INDEX_MIRROR:
            page.send_text(400, "无效的下载源")
            return
        settings["mirror"] = data["mirror"]
    if "channel" in data:
        if data["channel"] not in ("stable", "beta"):
            page.send_text(400, "无效的更新通道")
            return
        settings["channel"] = data["channel"]
    host.write_json(host.SETTINGS_FILE, settings)
    page.send_json(200, {"ok": True})
    return
def post_api_settings_password(page, path, body):
    try:
        data = json.loads(body or "{}")
    except Exception:
        page.send_text(400, "格式不正确")
        return
    old = str(data.get("old") or "")
    new = str(data.get("new") or "")
    if not hmac.compare_digest(old, host.current_password()):
        page.send_text(400, "原密码不正确")
        return
    try:
        if new == "":
            host.PASSWORD_FILE.unlink(missing_ok=True)
            page.send_json(200, {"ok": True, "disabled": True})
            return
        if len(new) < 4:
            page.send_text(400, "新密码至少 4 位")
            return
        host.PASSWORD_FILE.parent.mkdir(parents=True, exist_ok=True)
        host.PASSWORD_FILE.write_text(new, encoding="utf-8")
        os.chmod(host.PASSWORD_FILE, 0o600)
    except Exception as exc:
        page.send_text(500, "保存失败：%s" % exc)
        return
    page.send_json(200, {"ok": True})
    return
