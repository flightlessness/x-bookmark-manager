"""First-run setup and console entry point for the standalone download."""
import argparse
import locale
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import subprocess
import sys
import time
import venv
import webbrowser
from contextlib import closing

from ui_strings import ENGLISH

ROOT = Path(__file__).resolve().parent
ENV = ROOT / ".venv"
RUNTIME = ROOT / ".runtime"


def console(text):
    return ENGLISH.get(text, text) if os.environ.get("X_BOOKMARK_LANGUAGE") == "en" else text


def configure_language(choice=None):
    stored = RUNTIME / "language"
    if choice:
        RUNTIME.mkdir(exist_ok=True)
        stored.write_text(choice, encoding="ascii")
    elif stored.is_file():
        choice = stored.read_text(encoding="utf-8", errors="replace").strip()
    if choice not in {"zh", "en"}:
        system = locale.getlocale()[0] or ""
        choice = "en" if system.lower().startswith("en") else "zh"
    os.environ["X_BOOKMARK_LANGUAGE"] = choice


def select_mode():
    while True:
        choice = input(console("1  本地整理（无需登录）\n2  专用 Chrome（可同步和取消 X 收藏）\n请选择，回车默认 1  ") +
                       "[en: English / zh: 中文] ").strip().lower()
        if choice not in {"en", "zh"}:
            return choice or "1"
        configure_language(choice)


def setup():
    python = ENV / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if Path(sys.prefix).resolve() != ENV.resolve():
        if not python.is_file():
            print(console("首次运行，正在创建独立 Python 环境…"), flush=True)
            venv.create(ENV, with_pip=True)
        return subprocess.call([str(python), str(Path(__file__).resolve()), *sys.argv[1:]])

    from importlib import metadata
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        name, version = line.split("==")
        try:
            if metadata.version(name) == version:
                continue
        except metadata.PackageNotFoundError:
            pass
        print(console("正在安装依赖，首次运行需要联网…"), flush=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                        "-r", "requirements.txt"], check=True)
        break

    initialize_config(ROOT)
    return None


def initialize_config(directory):
    from dotenv import dotenv_values
    config = directory / ".env"
    if not config.exists():
        template = (ROOT / ".env.example").read_text(encoding="utf-8")
        with config.open("x", encoding="utf-8") as output:
            output.write(template.replace("FLASK_SECRET_KEY=\n", "FLASK_SECRET_KEY=" + secrets.token_hex(32) + "\n"))
    if not dotenv_values(config).get("FLASK_SECRET_KEY"):
        raise RuntimeError(console("已有 .env 缺少 FLASK_SECRET_KEY。请按 README 修复，原文件未改动。"))


def find_chrome():
    if sys.platform == "darwin":
        for base in (Path("/Applications"), Path.home() / "Applications"):
            path = base / "Google Chrome.app/Contents/MacOS/Google Chrome"
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
    elif os.name == "nt":
        for key in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"):
            if os.environ.get(key):
                path = Path(os.environ[key]) / "Google/Chrome/Application/chrome.exe"
                if path.is_file():
                    return str(path)
    else:
        return shutil.which("google-chrome") or shutil.which("google-chrome-stable")


def local(launcher, on_ready=None):
    # Never attach local-only mode to an unrelated Chrome session on port 9223.
    import app
    from flask import jsonify, request

    app.app.config["LOCAL_ORGANIZE"] = True

    @app.app.before_request
    def require_chrome():
        if request.endpoint in {"sync_start", "start_delete_bookmarks", "delete_bookmark_route"}:
            return jsonify(message=app.tr("请切换到专用 Chrome 后重试。")), 409

    project, gate, server, url = launcher.start_website(ROOT, "http://127.0.0.1:0")
    try:
        print(console("本地管理器已启动 {url}  按回车退出。").format(url=url), flush=True)
        if on_ready:
            on_ready(url)
        else:
            webbrowser.open(url)
            input()
    finally:
        gate.begin()
        print(console("正在等待任务结束…"), flush=True)
        while not launcher.can_close_website(project, gate):
            time.sleep(0.5)
        server.shutdown()
        server.server_close()


def chrome_mode(launcher, chrome):
    from playwright.sync_api import Error, sync_playwright

    def status(text, **info):
        print(console(text), info.get("url", ""), flush=True)

    launcher.CHROME = chrome
    launcher.notify = status
    print(console("在专用 Chrome 中登录 X。可输入 login 打开登录页，open 返回管理器，quit 保存退出。"))
    with (RUNTIME / "launcher.log").open("a", encoding="utf-8") as log:
        launcher.run(ROOT, RUNTIME, log, Error, sync_playwright, translate=console)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--local", action="store_true", help="本地整理 / Local library")
    group.add_argument("--chrome", action="store_true", help="专用 Chrome / Dedicated Chrome")
    group.add_argument("--setup", action="store_true", help="仅初始化 / Setup only")
    parser.add_argument("--lang", choices=["zh", "en"], help="保存启动语言 / Save launcher language")
    args = parser.parse_args()
    os.umask(0o077)
    configure_language(args.lang)
    if sys.version_info < (3, 11):
        raise RuntimeError(console("请先安装 Python 3.11 或更新版本。"))
    if not (ROOT / "app.py").is_file():
        raise RuntimeError(console("请先完整解压发布包，再从解压目录启动。"))
    os.chdir(ROOT)
    result = setup()
    if result is not None:
        return result
    from scripts.desktop import launcher
    if args.setup:
        print(console("依赖和本地配置已就绪。"))
        return 0
    RUNTIME.mkdir(exist_ok=True)
    with closing(sqlite3.connect(RUNTIME / "instance.db", timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError(console("无法锁定运行目录。请检查是否已启动另一份管理器。")) from exc
        choice = "1" if args.local else "2" if args.chrome else select_mode()
        if choice == "2":
            chrome = find_chrome()
            if not chrome:
                raise RuntimeError(console("没有找到 Google Chrome，请安装后重试，或选择模式 1。"))
            chrome_mode(launcher, chrome)
        elif choice == "1":
            local(launcher)
        else:
            raise RuntimeError(console("请输入 1 或 2。"))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt):
        sys.exit(0)
    except subprocess.CalledProcessError:
        sys.exit(console("安装失败，请检查网络、Python 版本和 pip 输出后重试。"))
    except (OSError, RuntimeError, ImportError, sqlite3.Error) as exc:
        sys.exit(console("启动失败：{error}").format(error=console(str(exc))))
