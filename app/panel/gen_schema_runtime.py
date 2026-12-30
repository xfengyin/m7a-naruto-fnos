"""从官方 settings_registry、content_pages 和 config.example.yaml 生成面板配置 schema。"""

import ast
import json
import os
import re
from collections import OrderedDict
from pathlib import Path

import yaml

SRC = Path(os.environ.get("NARUTO_SRC", "/vol1/@appdata/com.naruto.daily/src"))
OUT = Path(os.environ.get("NARUTO_SCHEMA_OUT", "/vol1/@appdata/com.naruto.daily/schema.json"))


def _load_choices():
    path = SRC / "module/search/setting_text.py"
    if not path.exists():
        return {}
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "CHOICES" for t in node.targets):
                return ast.literal_eval(node.value)
    except Exception:
        pass
    return {}


def _load_instances():
    path = SRC / "assets/config/instance_names.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


CHOICES = _load_choices()
INSTANCES = _load_instances()

DROP = set("""start_game_timeout update_via_launcher launcher_path launcher_title_name update_game_timeout
auto_set_resolution_enable auto_lower_graphics_enable game_optimization_enable auto_detect_game_hotkeys_enable
hotkey_interact hotkey_character_details hotkey_technique hotkey_map hotkey_warp hotkey_message hotkey_auto_battle
game_path game_launch_method auto_set_game_path_enable use_background_screenshot local_control_mode background_mouse_protection
adb_game_client adb_path adb_serial adb_device_type adb_tap_ms
pause_after_success exit_after_failure exit_app_after_success play_audio
close_window_action window_memory
hotkey_stop_task hotkey_pause_task hotkey_toggle_autoplot
update_full_enable mirrorchyan_cdk
autostart_open_gui autostart_minimize autostart_gui_task autostart_headless_task
cloud_game_fullscreen_enable browser_headless_enable browser_headless_restart_on_not_logged_in cloud_game_use_mobile_data""".split())

VERIFY = set("""universe_enable universe_category divergent_type universe_bonus_enable universe_frequency universe_count
universe_fate universe_difficulty universe_operation_mode universe_enable_gpu universe_timeout universe_timestamp
divergent_universe_daily_completed_count divergent_universe_daily_completed_timestamp
divergent_universe_weekly_completed_count divergent_universe_weekly_completed_timestamp""".split())

SPECIAL = {
    "power_plan": "power_plan",
    "instance_names": "kv",
    "instance_names_challenge_count": "kv_number",
    "notify_template": "template",
    "notification_added_channels": "channels",
    "scheduled_tasks": "schedule",
    "borrow_friends": "friend_list",
    "instance_teams": "team_list",
    "daily_memory_one_team": "team",
    "forgottenhall_team1": "team", "forgottenhall_team2": "team", "forgottenhall_team3": "team",
    "purefiction_team1": "team", "purefiction_team2": "team", "purefiction_team3": "team",
    "apocalyptic_team1": "team", "apocalyptic_team2": "team", "apocalyptic_team3": "team",
}

OPTION_OVERRIDES = {
    "browser_type": [("集成（Chrome For Testing）", "integrated"), ("Chrome", "chrome"), ("Edge", "edge")],
    "build_target_scheme": [("按副本名称识别", "instance"), ("按副本素材识别", "drop")],
    "notify_level": [("全部通知", "all"), ("仅错误", "error")],
    "update_source": [("GitHub", "GitHub"), ("Mirror 酱", "MirrorChyan")],
    "browser_scale_factor": [("50%", 0.5), ("67%", 0.67), ("75%", 0.75), ("80%", 0.8), ("无缩放（100%）", 1.0),
                             ("110%", 1.1), ("125%", 1.25), ("150%", 1.5), ("175%", 1.75), ("200%", 2.0)],
    "ui_language": [("自动", "auto"), ("简体中文", "zh_CN"), ("繁體中文", "zh_TW"),
                    ("日本語", "ja_JP"), ("한국어", "ko_KR"), ("English", "en_US")],
    "instance_team_number": [(str(i), str(i)) for i in range(1, 9)],
    "fight_team_number": [(str(i), str(i)) for i in range(1, 9)],
    "build_target_ornament_weekly_count": [(str(i), i) for i in range(0, 8)],
    "borrow_scroll_times": [(str(v), v) for v in (0, 5, 10, 20, 30, 50)],
    "weekly_relic_cleanup_day_of_week": [(f"周{'一二三四五六日'[i]}", i + 1) for i in range(7)],
    "currencywars_time_limit": [(str(v), v) for v in (60, 120, 180, 240, 300, 600)],
    "weekly_divergent_level": [(str(i), i) for i in range(0, 7)],
    "fight_timeout": [(str(v), v) for v in (5, 10, 12, 15, 20, 30, 60)],
    "unknowable_team_number": [(str(i), i) for i in range(1, 9)],
    "unknowable_rewrite_limit": [(str(v), v) for v in (0, 10, 20, 50)],
    "unknowable_difficulty": [(str(i), i) for i in range(0, 7)],
    "unknowable_count": [(str(i), i) for i in range(1, 6)],
    "unknowable_time_limit": [(str(v), v) for v in (60, 120, 240, 300, 600)],
    "unknowable_max_restarts": [(str(v), v) for v in (0, 1, 3, 5, 10)],
    "refresh_hour": [(f"{i:02d}:00", i) for i in range(24)],
    "cloud_game_max_queue_time": [(str(v), v) for v in (10, 30, 60, 120)],
    "cloud_game_login_timeout": [(str(v), v) for v in (5, 10, 20, 30, 60)],
}

if "instance_type" in CHOICES:
    OPTION_OVERRIDES["activity_gardenofplenty_instance_type"] = [
        (label, value) for value, label in CHOICES["instance_type"].items()
    ]

OPTION_ALLOW = {
    "after_finish": {"None", "RunScript", "Loop"},
    "browser_type": {"integrated"},
    "ocr_gpu_acceleration": {"auto", "cpu", "onnx_cpu"},
}


def parse_pages():
    src = (SRC / "module/content_pages.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    pages = OrderedDict()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "Page":
            args = node.args
            page_id = ast.literal_eval(args[0])
            name = ast.literal_eval(args[1])
            kind = ast.literal_eval(args[2])
            task_group = ast.literal_eval(args[4]) if len(args) > 4 else ""
            groups = []
            if len(args) > 5 and isinstance(args[5], ast.Tuple):
                for g in args[5].elts:
                    if isinstance(g, ast.Call) and isinstance(g.func, ast.Name) and g.func.id == "Group":
                        groups.append((ast.literal_eval(g.args[0]), ast.literal_eval(g.args[1])))
            pages[page_id] = {"name": name, "kind": kind, "task_group": task_group, "groups": groups}
    return pages


def parse_settings():
    src = (SRC / "module/settings_registry.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    rows = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("_plan", "_global"):
            args = node.args
            if len(args) < 5:
                continue
            try:
                title = ast.literal_eval(args[1])
                page = ast.literal_eval(args[2])
                section = ast.literal_eval(args[3])
                keys = ast.literal_eval(args[4]) or ()
            except Exception:
                continue
            kw = {}
            for k in node.keywords:
                try:
                    kw[k.arg] = ast.literal_eval(k.value)
                except Exception:
                    pass
            rows.append({"title": title, "page": page, "section": section,
                         "keys": list(keys), "role": kw.get("role", "card"),
                         "state_keys": list(kw.get("state_keys") or ())})
    return rows


def parse_config():
    text = (SRC / "assets/config/config.example.yaml").read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(text) or {}
    except Exception:
        data = {}
    comments = {}
    last_comment = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            last_comment = []
            continue
        if stripped.startswith("#"):
            last_comment.append(stripped.lstrip("#").strip())
            continue
        m = re.match(r"^([A-Za-z0-9_]+):\s*(.*)$", line)
        if m:
            key = m.group(1)
            rest = m.group(2)
            inline = ""
            if "#" in rest:
                inline = rest.split("#", 1)[1].strip()
            comments[key] = inline if inline else " ".join(last_comment)
            last_comment = []
    return data, comments


def extract_options(comment):
    if not comment:
        return []
    m = re.search(r"可选值[：:]\s*(.+)", comment)
    if not m:
        return []
    raw = re.split(r"。", m.group(1))[0]
    quoted = re.findall(r"[\"']([^\"']+)[\"']", raw)
    if quoted:
        out = []
        for value in quoted:
            if value not in out:
                out.append(value)
        return out
    out = []
    for part in re.split(r"[、,，]", raw):
        part = part.strip()
        if not part:
            continue
        if re.match(r"^(true|false|True|False|是|否)", part):
            part = re.split(r"[（(]", part)[0].strip()
        if part and part not in out:
            out.append(part)
    return out


def infer_type(key, default, comment, options):
    if key in SPECIAL:
        return SPECIAL[key], options
    if options:
        return "select", options
    if isinstance(default, bool):
        return "switch", options
    if isinstance(default, (int, float)) and not isinstance(default, bool):
        return "number", options
    if isinstance(default, (list, dict)):
        return "complex", options
    if any(word in key for word in ("token", "cdk", "password", "secret")):
        return "password", options
    return "text", options


LOCKED = {"control_backend", "cloud_game_enable", "ui_profile"}

VISIBILITY = {
    "build_target_scheme": ("build_target_enable", True),
    "build_target_ornament_weekly_count": ("build_target_enable", True),
    "build_target_use_user_instance_when_only_erosion_and_ornament": ("build_target_enable", True),
    "borrow_character_enable": ("borrow_enable", True),
    "borrow_friends": ("borrow_enable", True),
    "borrow_scroll_times": ("borrow_enable", True),
    "daily_memory_one_team": ("daily_memory_one_enable", True),
    "reward_redemption_code_enable": ("reward_enable", True),
}

LABEL_OVERRIDES = {
    "echo_of_war_enable": "启用历战余响（每周一次）",
    "echo_of_war_start_day_of_week": "执行日",
}

HELP_OVERRIDES = {
    "echo_of_war_enable": "每周只执行一次。开启后，到执行日会优先用开拓力完成。",
    "echo_of_war_start_day_of_week": "从这一天开始，本周内找时间执行一次；不是每天都打。",
    "power_enable": "开启后，完整运行会按顺序消耗开拓力。",
    "use_reserved_trailblaze_power": "每个副本最多补充一次，数量以游戏弹窗为准。",
    "use_fuel": "后备开拓力用完后，才使用燃料。",
    "borrow_enable": "开启后可借用好友的支援角色。",
    "borrow_character_enable": "即使日常实训要求已完成，也继续使用支援角色。",
    "build_target_enable": "按培养目标刷取材料，优先于默认副本。",
    "daily_enable": "开启后，完整运行会完成每日实训并领取奖励。",
}


def short_help(comment):
    if not comment:
        return ""
    text = re.split(r"。", comment)[0].strip()
    text = re.sub(r"^[^，。]{0,10}(设置|配置|列表)\s*", "", text)
    text = re.sub(r"\s+", " ", text)
    return text[:88]


def _ensure_group(pages, pages_meta, row):
    """原 build() 内层「页/组 setdefault」逐字搬入；page 不在 pages_meta 时返回 None（= continue）。"""
    page_id = row["page"]
    if page_id not in pages_meta:
        return None
    meta = pages_meta[page_id]
    page = pages.setdefault(page_id, {
        "id": page_id, "name": meta["name"], "kind": meta["kind"],
        "task_group": meta.get("task_group", ""), "groups": OrderedDict()
    })
    group_title = dict(meta["groups"]).get(row["section"], row["section"])
    return page["groups"].setdefault(row["section"], {"id": row["section"], "title": group_title, "fields": []})


def _kv_spec():
    """`instance_names`：kv_select + 全部副本的 choices 映射。"""
    return "kv_select", [], {name: list(values.keys()) for name, values in INSTANCES.items()}, "string"


def _instance_sub_spec(key):
    """`instance_names.<副本>`：select + 该副本的可选名。"""
    sub = key.split(".", 1)[1]
    return "select", [{"label": name, "value": name} for name in INSTANCES.get(sub, {}).keys()], None, "string"


def _choices_spec(key):
    """CHOICES 命中：select + 由取值形态推 value_type（全 bool → bool / 全数字 → number）。"""
    raw = CHOICES[key]
    options = [{"label": label, "value": value} for value, label in raw.items()]
    value_type = "string"
    if all(isinstance(v, bool) for v in raw):
        value_type = "bool"
    elif all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw):
        value_type = "number"
    return "select", options, None, value_type


def _override_spec(key):
    """OPTION_OVERRIDES 命中：select + 数值型 → number。"""
    options = [{"label": label, "value": value} for label, value in OPTION_OVERRIDES[key]]
    raw_values = [value for _, value in OPTION_OVERRIDES[key]]
    value_type = "string"
    if raw_values and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in raw_values):
        value_type = "number"
    return "select", options, None, value_type


def _field_spec(key, default, comment):
    """原 build() 的字段类型 if/elif 链逐字搬入（分派到上面四个助手），返回 (ftype, options, field_choices, value_type)。"""
    if key == "instance_names":
        return _kv_spec()
    if key.startswith("instance_names."):
        return _instance_sub_spec(key)
    if key in CHOICES and key != "browser_scale_factor":
        return _choices_spec(key)
    if key in OPTION_OVERRIDES:
        return _override_spec(key)
    ftype, options = infer_type(key, default, comment, extract_options(comment))
    options = [{"label": item, "value": item} for item in options] if options else []
    return ftype, options, None, "string"


def _kept_keys(row):
    """原 build() 的 `kept` 过滤逐字搬入。"""
    return [k for k in row["keys"] if k not in DROP and k not in VERIFY and k not in row.get("state_keys", [])]


def _apply_overrides(key, options, default):
    """原 build() 的 OPTION_ALLOW / script_path / ui_theme 三段逐字搬入。"""
    if key in OPTION_ALLOW and options:
        allowed = {str(item) for item in OPTION_ALLOW[key]}
        filtered = [o for o in options if str(o.get("value", "")) in allowed]
        if filtered:
            options = filtered
    if key == "script_path":
        default = ""
    if key == "ui_theme" and options:
        labels = {"auto": "跟随系统", "light": "三月", "dark": "长夜", "evernight": "长夜（解锁）"}
        options = [{"label": labels.get(str(o.get("value")), o.get("label")), "value": o.get("value")} for o in options]
    return options, default


def _field_label(key, row, kept, comment):
    """原 build() 的 label 计算逐字搬入（len(kept)==1 / 副标题 / LABEL_OVERRIDES）。"""
    if len(kept) == 1:
        label = row["title"]
    else:
        sub = re.split(r"。", comment)[0].strip() if comment else ""
        sub = re.sub(r"^[^，。]{0,10}(设置|配置)\s*", "", sub)
        label = (row["title"] + " · " + sub) if sub and len(sub) <= 26 else row["title"]
    return LABEL_OVERRIDES.get(key, label)


def _append_field(group, key, row, kept, comment, default, ftype, options, field_choices, value_type):
    """原 build() 的 group["fields"].append 逐字搬入。"""
    visible = VISIBILITY.get(key)
    group["fields"].append({
        "key": key,
        "label": _field_label(key, row, kept, comment),
        "type": ftype,
        "options": options,
        "default": default if isinstance(default, (str, int, float, bool)) else None,
        "help": HELP_OVERRIDES.get(key, short_help(comment)),
        "visible_if": ({"key": visible[0], "equals": visible[1]} if visible else None),
        "value_type": value_type,
        "choices": field_choices,
    })


def _assemble_result(pages):
    """原 build() 的 result 组装 + echo 页追加实例组逐字搬入。"""
    result = []
    for page in pages.values():
        groups = [g for g in page["groups"].values() if g["fields"]]
        if not groups:
            continue
        result.append({"id": page["id"], "name": page["name"], "kind": page["kind"],
                       "task_group": page.get("task_group", ""), "groups": groups})
    for page in result:
        if page["id"] == "echo":
            page["groups"].append({
                "id": "instance", "title": "副本",
                "fields": [{
                    "key": "instance_names.历战余响", "label": "历战余响副本", "type": "select",
                    "options": [{"label": name, "value": name} for name in INSTANCES.get("历战余响", {}).keys()],
                    "default": None, "visible_if": None, "value_type": "string", "choices": None,
                    "help": "与清体力里的历战余响副本是同一个设置",
                }],
            })
    return result


def build():
    pages_meta = parse_pages()
    rows = parse_settings()
    config, comments = parse_config()
    pages = OrderedDict()
    skipped = 0
    for row in rows:
        if row["role"] == "state" or not row["keys"]:
            skipped += 1
            continue
        kept = _kept_keys(row)
        for key in kept:
            group = _ensure_group(pages, pages_meta, row)
            if group is None:
                continue
            default = config.get(key)
            comment = comments.get(key, "")
            ftype, options, field_choices, value_type = _field_spec(key, default, comment)
            if ftype == "complex":
                skipped += 1
                continue
            options, default = _apply_overrides(key, options, default)
            if key in LOCKED:
                skipped += 1
                continue
            _append_field(group, key, row, kept, comment, default, ftype, options, field_choices, value_type)

    result = _assemble_result(pages)
    OUT.write_text(json.dumps({"pages": result}, ensure_ascii=False, indent=1), encoding="utf-8")
    fields = sum(len(g["fields"]) for p in result for g in p["groups"])
    print("pages:", len(result), "fields:", fields, "skipped:", skipped)
    for p in result:
        print(" ", p["id"], p["name"], [(g["title"], len(g["fields"])) for g in p["groups"]])


if __name__ == "__main__":
    build()
