"""合成 content_pages（schema 生成器等价性夹具）：含 setting 页、echo 页、无字段页。"""

Page("main", "主页", "setting", None, "日常", (
    Group("general", "常规"),
    Group("advanced", "高级"),
))
Page("echo", "回响", "setting", None, "", (
    Group("instance", "副本"),
))
Page("empty", "空页", "setting", None, "", (
    Group("only", "唯一组"),
))
