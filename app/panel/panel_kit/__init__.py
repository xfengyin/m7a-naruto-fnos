"""面板兄弟模块（阶段 1：`routes` / `auth`；阶段 3a 起扩展 `render` / `idempotency` / `views` / `services`）。

约束（技术方案 §2.3 R-导入 / R-无导入副作用）：
- 全部顶层绝对导入（`from panel_kit.xxx import …`），禁止相对导入——面板三种加载方式
  （脚本启动 / cron `import panel` / 测试按路径 `exec_module`）都无包上下文；
- 模块级零环境变量读取、零文件系统访问，只有常量、纯函数与显式收口的写函数。
"""

# ---- host 桥（阶段 3a）：兄弟模块经 `panel_kit.host.<name>` 晚绑定读取入口全局 ----
import panel_kit.host  # noqa: E402,F401  （确保 `panel_kit.host` 可作为包属性访问）
from panel_kit.host import bind_host, bound  # noqa: E402,F401
