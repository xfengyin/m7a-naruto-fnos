"""面板安装服务（阶段 3b 从 `panel.py` 逐字搬出；清单 §2.4 / 裁定 R-同全局共置）。

31 个安装函数 + `INSTALL_STEPS` / `STEP_FUNCS` 与 `_install_lock` / `_install_thread` 共置本模块：
写/读同一模块全局的函数必须落在同一模块（裁定 §5.33 R-同全局共置），
`STEP_FUNCS` 里的函数引用因此是本模块局部绑定（与基线在 panel.py 的导入期绑定同形态）。

搬移口径（逐字节可比）：函数体逐字保留，**唯一改动是入口全局的裸读改 `host.<name>`**（§5.35 第 3 条口径）；
标准库名字与 `panel_kit.render.index_url` 改本模块顶层直接导入，不改调用形态；
`panel.py` 以 `from panel_kit.services.install import …` 再导出（导入形态，禁 `def` 委托壳，§5.48 第 1 条）。
"""
from __future__ import annotations

import json
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from panel_kit import host
from panel_kit.render import index_url

def resolve_engine() -> Path:
    """L1 批1：火影 START 协议层随包进仓（$APPDEST/engine），不再下载上游星铁源码。"""
    engine = host.APP_DEST / "engine" / "start_cloud.py"
    if not engine.is_file():
        raise RuntimeError("引擎缺失：%s（L1 批1 应随包分发）" % engine)
    return engine
INSTALL_STEPS = [
    ("engine", "检查引擎（仓内 START 协议层）"),
    ("runtime", "准备 Python 3.12"),
    ("deps", "安装依赖"),
    ("browser", "准备浏览器"),
    ("ocr", "初始化 OCR"),
    ("finalize", "收尾"),
]
def build_env(extra=None):
    """应用用户没有可写的 HOME，uv 和 pip 的缓存全部落在数据目录。"""
    home = host.DATA / "home"
    cache = host.DATA / "cache"
    for path in (home, cache, host.DATA / "share"):
        path.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    env.setdefault("LANG", "C.UTF-8")
    env.update({
        "HOME": str(home),
        "XDG_CACHE_HOME": str(cache),
        "XDG_DATA_HOME": str(host.DATA / "share"),
        "UV_CACHE_DIR": str(cache / "uv"),
        "UV_PYTHON_INSTALL_DIR": str(host.PYTHON_DIR),
        "UV_PYTHON_INSTALL_MIRROR": host.PYTHON_MIRROR,
        "UV_DEFAULT_INDEX": index_url(),
        "UV_INDEX_URL": index_url(),
    })
    if extra:
        env.update(extra)
    return env
def default_install_state():
    return {
        "status": "idle",
        "current": None,
        "steps": {key: "pending" for key, _ in INSTALL_STEPS},
        "error": None,
        "started_at": None,
        "finished_at": None,
        "source_version": None,
    }
def load_install():
    state = host.read_json(host.INSTALL_STATE, None)
    if not isinstance(state, dict):
        return host.default_install_state()
    base = host.default_install_state()
    base.update(state)
    steps = base.get("steps") or {}
    for key, _ in INSTALL_STEPS:
        steps.setdefault(key, "pending")
    base["steps"] = steps
    return base
def save_install(state):
    host.write_json(host.INSTALL_STATE, state)
def stale_install_check():
    """面板重启后安装线程已不存在，把残留的 running 判为中断。"""
    state = host.load_install()
    if state.get("status") == "running":
        alive = _install_thread is not None and _install_thread.is_alive()
        if not alive:
            state["status"] = "failed"
            state["error"] = "上次安装中断，可以重试"
            state["finished_at"] = host.now_text()
            for key, value in state.get("steps", {}).items():
                if value == "running":
                    state["steps"][key] = "pending"
            host.save_install(state)
    return state
def set_step(key, status, error=None):
    state = host.load_install()
    state["steps"][key] = status
    state["current"] = key
    if error:
        state["error"] = error
    host.save_install(state)
def installed():
    state = host.load_install()
    return state.get("status") == "done" and all(
        state["steps"].get(key) == "done" for key, _ in INSTALL_STEPS
    ) and host.VENV.exists() and host.CONFIG.exists()
def run_cmd(cmd, cwd=None, env=None, logfile=None, timeout=None):
    env = env or os.environ.copy()
    host.DATA.mkdir(parents=True, exist_ok=True)
    with (logfile or host.INSTALL_LOG).open("a", encoding="utf-8") as handle:
        handle.write("\n$ " + " ".join(str(x) for x in cmd) + "\n")
        handle.flush()
        proc = subprocess.Popen(
            cmd, cwd=str(cwd) if cwd else None, env=env,
            stdout=handle, stderr=subprocess.STDOUT, start_new_session=True,
        )
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = -1
        handle.write("[exit %s]\n" % code)
        handle.flush()
    return code
def find_uv():
    candidates = [
        host.RUNTIME / "bin" / "uv",
        Path("/usr/local/bin/uv"),
        Path.home() / ".local/bin/uv",
    ]
    for cand in candidates:
        if cand.is_file():
            return cand
    found = shutil.which("uv")
    return Path(found) if found else None
def ensure_uv():
    uv = host.find_uv()
    if uv:
        return uv
    index = index_url()
    host.append_log("[install] uv not found, installing via pip --target")
    code = host.run_cmd([sys.executable, "-m", "pip", "install", "--target", str(host.RUNTIME), "uv", "-i", index])
    if code != 0:
        raise RuntimeError("uv 安装失败，系统缺少 pip 或网络不通")
    uv = host.RUNTIME / "bin" / "uv"
    if not uv.exists():
        raise RuntimeError("uv 安装后找不到可执行文件")
    return uv
def step_engine(force=False):
    """L1 批1：校验仓内引擎（app/engine/start_cloud.py）并备好依赖清单；不下载任何源码。"""
    host.DATA.mkdir(parents=True, exist_ok=True)
    engine = host.resolve_engine()
    code = subprocess.run(
        [sys.executable, "-m", "py_compile", str(engine)],
        capture_output=True, text=True, timeout=60,
    )
    if code.returncode != 0:
        raise RuntimeError("引擎语法检查失败：%s" % code.stderr.strip()[-200:])
    host.SRC.mkdir(parents=True, exist_ok=True)
    requirements = host.SRC / "requirements-engine.txt"
    in_repo = host.APP_DEST / "engine" / "requirements.txt"
    if not in_repo.is_file():
        raise RuntimeError("引擎依赖清单缺失：%s" % in_repo)
    shutil.copy2(in_repo, requirements)
    host.append_log("[install] engine ready: %s" % engine)
def step_runtime():
    uv = host.ensure_uv()
    host.PYTHON_DIR.mkdir(parents=True, exist_ok=True)
    env = host.build_env()
    code = host.run_cmd([str(uv), "python", "install", "3.12"], env=env)
    if code != 0:
        raise RuntimeError("Python 3.12 安装失败")
    host.append_log("[install] python ready")
def step_deps():
    uv = host.ensure_uv()
    env = host.build_env()
    code = host.run_cmd([str(uv), "venv", "--clear", "--python", "3.12", str(host.VENV)], cwd=host.SRC, env=env)
    if code != 0:
        raise RuntimeError("创建虚拟环境失败")
    requirements = host.SRC / "requirements-engine.txt"
    if not requirements.is_file():
        raise RuntimeError("缺少引擎依赖清单（先跑 engine 步骤）")
    code = host.run_cmd(
        [str(uv), "pip", "install", "-r", str(requirements),
         "--index-url", env["UV_DEFAULT_INDEX"],
         "--python", str(host.VENV / "bin" / "python")],
        cwd=host.SRC, env=env,
    )
    if code != 0:
        raise RuntimeError("安装 Python 依赖失败")
    host.append_log("[install] deps ready")
def py_exe():
    return host.VENV / "bin" / "python"
def fetch_file(url, target, timeout=120):
    existing = target.stat().st_size if target.exists() else 0
    headers = {"User-Agent": "naruto-daily-fnos"}
    if existing:
        headers["Range"] = "bytes=%d-" % existing
    request = urllib.request.Request(url, headers=headers)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:
            return
        raise
    with response:
        status = getattr(response, "status", 200)
        total = 0
        content_range = response.headers.get("Content-Range")
        if content_range and "/" in content_range:
            try:
                total = int(content_range.rsplit("/", 1)[1])
            except ValueError:
                total = 0
        elif response.headers.get("Content-Length"):
            total = existing + int(response.headers["Content-Length"])
        mode = "ab" if existing and status == 206 else "wb"
        if mode == "wb":
            existing = 0
        done = existing
        last_report = done
        step = max(total // 10, 1024 * 1024) if total else 1024 * 1024
        with target.open(mode) as out:
            while True:
                chunk = response.read(1024 * 256)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                if done - last_report >= step:
                    last_report = done
                    host.append_log("[install] arm64 下载 %d%% (%d/%d)" % (done * 100 // total, done, total) if total else "[install] arm64 下载 %d MB" % (done // 1024 // 1024))
    if total and target.stat().st_size != total:
        raise RuntimeError("下载大小不匹配: %d/%d" % (target.stat().st_size, total))
def download_arm64_browser():
    target = host.DATA / "browser_arm64"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    last_error = None
    for version in host.ARM64_BROWSER_VERSIONS:
        for base in (
            "https://registry.npmmirror.com/-/binary/chrome-for-testing/%s/linux-arm64/" % version,
            "https://storage.googleapis.com/chrome-for-testing-public/%s/linux-arm64/" % version,
        ):
            try:
                for name in ("chrome-linux-arm64.zip", "chromedriver-linux-arm64.zip"):
                    archive = target / name
                    host.append_log("[install] arm64 下载 %s" % (base + name))
                    host.fetch_file(base + name, archive)
                    with zipfile.ZipFile(archive) as zf:
                        zf.extractall(target)
                    archive.unlink(missing_ok=True)
                browser = target / "chrome-linux-arm64" / "chrome"
                driver = target / "chromedriver-linux-arm64" / "chromedriver"
                if not browser.is_file() or not driver.is_file():
                    raise RuntimeError("解压后找不到 chrome/chromedriver")
                browser.chmod(0o755)
                driver.chmod(0o755)
                for root_dir, _, files in os.walk(target):
                    for name in files:
                        try:
                            (Path(root_dir) / name).chmod(0o755)
                        except Exception:
                            pass
                host.write_json(host.DATA / "browser_env.json", {
                    "MARCH7TH_BROWSER_PATH": str(browser),
                    "MARCH7TH_DRIVER_PATH": str(driver),
                })
                host.append_log("[install] arm64 内置浏览器就绪: %s" % version)
                return
            except Exception as exc:
                last_error = exc
                continue
    raise RuntimeError("arm64 内置浏览器下载失败: %s" % last_error)
def detect_chromium_version(browser: str) -> str | None:
    """`<browser> --version` 输出如 "Chromium 156.0.8078.79"，取版本号。"""
    try:
        out = subprocess.run([browser, "--version"], capture_output=True, text=True, timeout=15)
        tokens = (out.stdout or out.stderr or "").split()
        for i, tok in enumerate(tokens):
            if i and re.fullmatch(r"\d+\.\d+\.\d+\.\d+", tok):
                return tok
    except Exception:
        pass
    return None
def _npmmirror_cf_versions() -> list[str]:
    """GET npmmirror chrome-for-testing 版本目录，返回按版本号倒序的可用版本（新→旧）。"""
    with urllib.request.urlopen(
        "https://registry.npmmirror.com/-/binary/chrome-for-testing/", timeout=15
    ) as resp:
        data = json.loads(resp.read())
    versions = [
        str(entry["name"]).strip("/")
        for entry in data
        if isinstance(entry, dict) and entry.get("name")
    ]
    return sorted(versions, reverse=True)
def download_chromedriver(version: str, dest_dir: Path, *, timeout: int = 180) -> Path:
    """从 npmmirror chrome-for-testing CDN 下载匹配 chromedriver-linux64（本机实测可达）。

    先试精确版本；404/失败时 GET npmmirror 版本目录筛同主版本最新版重试（chromedriver 与
    Chromium 同主版本兼容、selenium 可配对；本机 chromium 156.0.8078.79 在 npmmirror 无精确
    版——实测 404，156 系列只有 8060–8065+，必须走模糊匹配）。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    candidates = [version]
    try:
        major = version.split(".", 1)[0]
        fuzzy = [v for v in host._npmmirror_cf_versions() if v.split(".", 1)[0] == major]
        candidates += fuzzy[:3]
    except Exception:
        pass
    last_error = None
    for cand in candidates:
        for base in (
            "https://registry.npmmirror.com/-/binary/chrome-for-testing/%s/linux64/" % cand,
            "https://storage.googleapis.com/chrome-for-testing-public/%s/linux64/" % cand,
        ):
            try:
                archive = dest_dir / "chromedriver-linux64.zip"
                host.append_log("[install] x86_64 下载 chromedriver %s（%s）" % (cand, base))
                host.fetch_file(base + "chromedriver-linux64.zip", archive)
                with zipfile.ZipFile(archive) as zf:
                    zf.extractall(dest_dir)
                archive.unlink(missing_ok=True)
                driver = dest_dir / "chromedriver-linux64" / "chromedriver"
                if not driver.is_file():
                    raise RuntimeError("解压后找不到 chromedriver")
                driver.chmod(0o755)
                return driver
            except Exception as exc:
                last_error = exc
                continue
    raise RuntimeError(
        "chromedriver %s 下载失败（含同主版本模糊匹配）：%s" % (version, last_error)
    )
def download_chrome_for_testing():
    """x86_64 Chrome for Testing 下载（仓内逻辑，不再依赖上游 build.py；镜像优先）。"""
    target = host.DATA / "browser_cft"
    shutil.rmtree(target, ignore_errors=True)
    target.mkdir(parents=True, exist_ok=True)
    last_error = None
    for version in host.ARM64_BROWSER_VERSIONS:
        for base in (
            "https://registry.npmmirror.com/-/binary/chrome-for-testing/%s/linux64/" % version,
            "https://storage.googleapis.com/chrome-for-testing-public/%s/linux64/" % version,
        ):
            try:
                for name in ("chrome-linux64.zip",):
                    archive = target / name
                    host.append_log("[install] x86_64 下载 %s" % (base + name))
                    host.fetch_file(base + name, archive)
                    with zipfile.ZipFile(archive) as zf:
                        zf.extractall(target)
                    archive.unlink(missing_ok=True)
                browser = target / "chrome-linux64" / "chrome"
                if not browser.is_file():
                    raise RuntimeError("解压后找不到 chrome")
                browser.chmod(0o755)
                host.append_log("[install] x86_64 内置浏览器就绪: %s" % version)
                return browser
            except Exception as exc:
                last_error = exc
                continue
    raise RuntimeError("Chrome for Testing 下载失败: %s" % last_error)
def step_browser():
    """浏览器步（L1 接线残留修复，0.1.3）：不再依赖上游 build.py。

    优先宿主系统 Chromium（本机 /usr/bin/chromium 156.0.8078.79 已实测可用），
    未找到才回退 Chrome for Testing 下载（仓内逻辑，镜像可配）；就绪写标记。
    """
    if platform.machine().lower() in ("aarch64", "arm64"):
        browser = os.environ.get("NARUTO_BROWSER") or shutil.which("chromium") or shutil.which("chromium-browser")
        driver = os.environ.get("NARUTO_DRIVER") or shutil.which("chromedriver") or shutil.which("chromium-driver")
        if browser and driver:
            host.write_json(host.DATA / "browser_env.json", {"NARUTO_BROWSER": browser, "NARUTO_DRIVER": driver})
            host.append_log("[install] arm64 使用系统浏览器: %s / %s" % (browser, driver))
            return
        try:
            host.download_arm64_browser()
            return
        except Exception as exc:
            host.append_log("[install] arm64 内置浏览器不可用: %s" % exc)
        raise RuntimeError("arm64 内置浏览器下载失败，且未找到系统 chromium/chromedriver。请安装 chromium 和 chromium-driver，或设置 NARUTO_BROWSER / NARUTO_DRIVER")
    browser = os.environ.get("NARUTO_BROWSER") or (
        shutil.which("chromium") or shutil.which("chromium-browser")
        or shutil.which("google-chrome") or shutil.which("google-chrome-stable"))
    driver = os.environ.get("NARUTO_DRIVER") or shutil.which("chromedriver") or shutil.which("chromium-driver")
    if browser:
        host.BROWSER.mkdir(parents=True, exist_ok=True)
        if not driver:
            # 0.1.9：宿主系统 Chromium 但缺 chromedriver → 从 npmmirror 下载匹配版本
            version = host.detect_chromium_version(browser)
            try:
                if version:
                    driver = str(host.download_chromedriver(version, host.BROWSER / "chromedriver"))
                else:
                    raise RuntimeError("无法识别 chromium 版本")
            except Exception as exc:
                host.append_log("[install] chromedriver 获取失败（%s），回退 Chrome for Testing 双件套" % exc)
                path = host.download_chrome_for_testing()
                driver = str(host.download_chromedriver(host.detect_chromium_version(str(path)) or "", host.BROWSER / "chromedriver"))
        host.write_json(host.DATA / "browser_env.json", {"NARUTO_BROWSER": browser, "NARUTO_DRIVER": driver or ""})
        host.write_json(host.DATA / "browser_ready.json", {"path": browser, "driver": driver or "", "at": host.now_text()})
        host.append_log("[install] 浏览器使用宿主系统 Chromium: %s / driver: %s" % (browser, driver or "<无>"))
        return
    path = host.download_chrome_for_testing()
    driver2 = str(host.download_chromedriver(host.detect_chromium_version(str(path)) or "", host.BROWSER / "chromedriver"))
    host.write_json(host.DATA / "browser_env.json", {"NARUTO_BROWSER": str(path), "NARUTO_DRIVER": driver2})
    host.write_json(host.DATA / "browser_ready.json", {"path": str(path), "driver": driver2, "at": host.now_text()})
    host.append_log("[install] 浏览器已下载: %s" % path)
def step_ocr():
    """OCR 步（0.1.3）：rapidocr-onnxruntime 已随 deps 装；仓内校验导入+模型+实例化，
    不再调用上游 build.py --task ocr。"""
    code = host.run_cmd([
        str(host.py_exe()), "-c",
        "from rapidocr_onnxruntime import RapidOCR; import rapidocr_onnxruntime, pathlib;"
        " m = pathlib.Path(rapidocr_onnxruntime.__file__).parent;"
        " assert any(m.rglob('*.onnx')), 'rapidocr 模型文件缺失';"
        " RapidOCR();",
    ], cwd=str(host.APP_DEST), env=host.build_env())
    if code != 0:
        raise RuntimeError("OCR 就绪校验失败（rapidocr 导入/模型缺失）")
    host.append_log("[install] ocr ready")
def link_or_copy(src, dst):
    if dst.exists() or dst.is_symlink():
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        else:
            shutil.rmtree(dst, ignore_errors=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        os.symlink(src, dst)
    else:
        shutil.copytree(src, dst)
def install_scheduler_cron():
    scheduler = host.PANEL_DIR / "scheduler.py"
    python = host.VENV / "bin" / "python"
    if not python.exists() or not scheduler.exists():
        return
    line = "* * * * * NARUTO_DATA_DIR=%s NARUTO_APP_DEST=%s %s %s >> %s 2>&1" % (
        host.DATA, host.PANEL_DIR.parent, python, scheduler, host.DATA / "scheduler.log")
    try:
        result = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10)
        lines = [item for item in (result.stdout or "").splitlines() if "panel/scheduler.py" not in item]
        subprocess.run(["crontab", "-"], input="\n".join(lines + [line]) + "\n", text=True, timeout=10)
        host.append_log("[install] cron updated")
    except Exception as exc:
        host.append_log("[install] cron update failed: %s" % exc)
def step_finalize():
    host.LOGS.mkdir(parents=True, exist_ok=True)
    host.PRIVATE.mkdir(parents=True, exist_ok=True)
    os.chmod(host.PRIVATE, 0o700)
    host.BROWSER.mkdir(parents=True, exist_ok=True)
    # config：从仓内模板生成（0.1.4 起不依赖上游源码模板）
    if not host.CONFIG.exists():
        example = host.APP_DEST / "config" / "config.example.yaml"
        if not example.exists():
            raise RuntimeError("找不到配置模板（%s）" % example)
        shutil.copy2(example, host.CONFIG)
    # logs/config 软链（SRC 为引擎工作目录，engine 步骤已建；不存在则跳过）
    if host.SRC.is_dir():
        host.link_or_copy(host.LOGS, host.SRC / "logs")
        host.link_or_copy(host.CONFIG, host.SRC / "config.yaml")
    # browser profile：火影引擎用 DATA/browser/profile，不再做上游 3rdparty 软链
    host.BROWSER.mkdir(parents=True, exist_ok=True)
    try:
        host.install_scheduler_cron()
    except Exception:
        pass
    # schema：随包分发（app/panel/schema.json 已重建为火影三任务），不再从 SRC 引擎生成
    host.append_log("[install] schema in-repo (fire-naruto, not regenerated from upstream)")
    host.append_log("[install] finalize done")
STEP_FUNCS = {
    "engine": step_engine,
    "runtime": step_runtime,
    "deps": step_deps,
    "browser": step_browser,
    "ocr": step_ocr,
    "finalize": step_finalize,
}
_install_lock = threading.Lock()
_install_thread = None
def install_worker(force=False, update_only=False):
    state = host.load_install()
    state["status"] = "running"
    state["error"] = None
    state["started_at"] = host.now_text()
    state["finished_at"] = None
    steps = [item for item in INSTALL_STEPS if not update_only or item[0] in ("engine", "finalize")]
    if force:
        for key, _ in steps:
            state["steps"][key] = "pending"
    host.save_install(state)
    host.append_log("\n===== install start %s =====" % host.now_text())
    for key, label in steps:
        state = host.load_install()
        if state["steps"].get(key) == "done":
            continue
        host.set_step(key, "running")
        host.append_log("[install] %s" % label)
        try:
            STEP_FUNCS[key]()
        except Exception as exc:
            host.set_step(key, "failed", str(exc))
            state = host.load_install()
            state["status"] = "failed"
            state["finished_at"] = host.now_text()
            host.save_install(state)
            host.append_log("[install] FAILED %s: %s" % (label, exc))
            return
        host.set_step(key, "done")
    state = host.load_install()
    state["status"] = "done"
    state["current"] = None
    state["finished_at"] = host.now_text()
    host.save_install(state)
    host.append_log("[install] all done %s" % host.now_text())
def start_install(force=False, update_only=False):
    global _install_thread
    with _install_lock:
        if _install_thread and _install_thread.is_alive():
            return False, "安装正在进行"
        _install_thread = threading.Thread(target=host.install_worker, args=(force, update_only), daemon=True)
        _install_thread.start()
        return True, None
def cleanup_browser():
    """清掉上次残留的 Chrome/驱动和用户目录锁，避免第二次启动失败。

    0.1.11：覆盖两类 profile——DATA/browser 与 executor 的 DATA/private/profiles/*，
    并含引擎标记 `--naruto-daily-engine`（快速重试时前一轮残留是主要干扰源）。
    """
    patterns = []
    for root in (host.BROWSER, host.DATA / "private" / "profiles"):
        if not root.is_dir():
            continue
        for profile in [root] + sorted(root.glob("*")):
            patterns.append("--user-data-dir=" + str(profile))
            patterns.append("chromedriver.*" + str(profile))
    patterns.append("--naruto-daily-engine")
    for pattern in patterns:
        try:
            subprocess.run(["pkill", "-f", "--", pattern], timeout=5)
        except Exception:
            pass
    for root in (host.BROWSER, host.DATA / "private" / "profiles"):
        if not root.is_dir():
            continue
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            targets = [root / name] + [d / name for d in root.glob("*") if d.is_dir()]
            for target in targets:
                try:
                    if target.exists() or target.is_symlink():
                        target.unlink()
                except OSError:
                    pass
    host.invalidate_qr()
def ensure_headless_config():
    """NAS 没有显示器，未登录时不能切有窗口模式，否则浏览器必起不来。"""
    text = host.read_config_text()
    if not text:
        return
    changed = False
    if host.parse_bool(host.get_scalar(text, "browser_headless_restart_on_not_logged_in"), True):
        text = host.set_scalar(text, "browser_headless_restart_on_not_logged_in", False)
        changed = True
    if not host.parse_bool(host.get_scalar(text, "browser_headless_enable"), False):
        text = host.set_scalar(text, "browser_headless_enable", True)
        changed = True
    if changed:
        host.backup_config()
        tmp = host.CONFIG.with_name(host.CONFIG.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, host.CONFIG)
def ensure_chromedriver(browser: str, driver: str | None, *, timeout: int = 180) -> tuple[str, str | None]:
    """运行前确保 NARUTO_DRIVER 可执行；缺失则 npmmirror 补装（精确→模糊 156.x 回退）。

    返回 (driver_path, error)。任何升级/重装路径都不再走 selenium-manager 联网（0.1.10）。
    """
    if driver and Path(driver).is_file() and os.access(driver, os.X_OK):
        return driver, None
    try:
        version = host.detect_chromium_version(browser)
        if not version:
            return "", "无法识别 chromium 版本（%s）" % browser
        driver_path = host.download_chromedriver(version, host.BROWSER / "chromedriver", timeout=timeout)
        host.write_json(host.DATA / "browser_env.json", {"NARUTO_BROWSER": browser, "NARUTO_DRIVER": str(driver_path)})
        host.append_log("[run] chromedriver 自动补装: %s" % driver_path)
        return str(driver_path), None
    except Exception as exc:
        return "", "chromedriver 获取失败：%s" % exc
