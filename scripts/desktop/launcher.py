import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlencode, urlsplit

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PYTHON = sys.executable
STATUS = sys.stdout
PAGE_ERROR = "无法打开 Chrome 页面。可退出后重新启动。"
RUNNING_FETCH = {"running", "paused", "stopping"}


def notify(text, **details):
    print(json.dumps({"text": text, **details}, ensure_ascii=False), file=STATUS, flush=True)


class ChromeProfileBusy(RuntimeError):
    pass


class ChromeDisconnected(RuntimeError):
    pass


class ShutdownGate:
    def __init__(self, app):
        self.app = app
        self.lock = threading.Lock()
        self.closing = False
        self.active = 0

    def begin(self):
        with self.lock:
            self.closing = True

    def drained(self):
        with self.lock:
            return self.active == 0

    def __call__(self, environ, start_response):
        with self.lock:
            accepted = not self.closing
            if accepted:
                self.active += 1
        if not accepted:
            start_response("503 Service Unavailable", [("Content-Type", "text/plain; charset=utf-8")])
            message = ("Saving changes and closing. Please wait." if os.getenv("X_BOOKMARK_LANGUAGE") == "en"
                       else "正在保存并关闭，请稍候。")
            yield message.encode()
            return
        try:
            response = self.app(environ, start_response)
            try:
                yield from response
            finally:
                if hasattr(response, "close"):
                    response.close()
        finally:
            with self.lock:
                self.active -= 1


def next_command(commands):
    # A browser crash can end the service while stdin is still open. Do not
    # hold the interpreter's buffered stdin lock in a daemon thread at exit.
    try:
        with os.fdopen(os.dup(sys.stdin.fileno()), "r", encoding="utf-8") as source:
            for line in source:
                command = line.strip()
                if command == "quit":
                    break
                commands.put(command)
    finally:
        commands.put("quit")


def wait_for_chrome(profile, process):
    port_file = profile / "DevToolsActivePort"
    for _ in range(80):
        if process.poll() is not None:
            raise RuntimeError("专用 Chrome 未能启动。")
        try:
            lines = port_file.read_text(encoding="ascii").splitlines()
            if len(lines) >= 2 and lines[1].startswith("/devtools/browser/"):
                port = int(lines[0])
                if 0 < port <= 65535:
                    return f"http://127.0.0.1:{port}"
        except (FileNotFoundError, ValueError):
            # Chrome may still be publishing the port file.
            pass
        time.sleep(0.25)
    raise RuntimeError("Chrome 调试端口未就绪。")


def connect_chrome(playwright, chrome, cdp, browser_error):
    # A fresh profile can publish its port just before CDP accepts connections.
    for attempt in range(3):
        if chrome.poll() is not None:
            raise ChromeDisconnected("专用 Chrome 未能启动。")
        try:
            browser = playwright.chromium.connect_over_cdp(cdp, timeout=4000)
        except browser_error:
            if attempt == 2:
                raise
            time.sleep(0.4)
        else:
            if not browser.contexts:
                raise RuntimeError("没有找到可用的 Chrome 会话。")
            return browser


def open_library(context, page, url):
    # A restored session can contain unrelated tabs. Only reuse the library
    # or an empty tab. Page objects can also become stale between commands.
    if page is None or page.is_closed() or not (
        page.url == "about:blank" or page.url.startswith(url + "/")
    ):
        page = context.new_page()
    if page.url != url + "/":
        page.goto(url, wait_until="domcontentloaded", timeout=12000)
    page.bring_to_front()
    return page


def start_website(repo, cdp):
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    os.environ["X_BOOKMARK_CDP_URL"] = cdp
    import app as project
    from werkzeug.serving import make_server

    gate = ShutdownGate(project.app)
    host = project.LISTEN_HOST
    try:
        with socket.socket() as probe:
            probe.bind((host, 8765))
    except OSError as exc:
        raise RuntimeError("端口 8765 已被占用。请先关闭占用该端口的程序后再启动管理器。") from exc
    try:
        server = make_server(host, 8765, gate, threaded=True, passthrough_errors=True)
    except (OSError, SystemExit) as exc:
        raise RuntimeError("端口 8765 已被占用。请先关闭占用该端口的程序后再启动管理器。") from exc
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return project, gate, server, f"http://127.0.0.1:{server.server_port}"


def job_status(project):
    with project.fetch_lock:
        state = dict(project.fetch_state)
    return state, project.get_sync_state()["status"] == "running", project.get_delete_job()["status"] == "running"


def can_close_website(project, gate):
    if not gate.drained():
        return False
    project.request_shutdown()
    fetch, syncing, deleting = job_status(project)
    return fetch["status"] not in RUNNING_FETCH and not syncing and not deleting


def signed_in(page):
    if page.is_closed():
        return False
    url = urlsplit(page.url)
    if url.hostname not in {"x.com", "www.x.com"} or "/login" in url.path:
        return False
    if page.locator('[data-testid="AppTabBar_Profile_Link"], [data-testid="SideNav_AccountSwitcher_Button"]').count():
        return True
    if page.get_by_role("link", name="Profile", exact=True).count():
        return True
    return url.path.rstrip("/") in {"/i/bookmarks", "/i/history"} and (
        page.get_by_role("tab", selected=True).filter(has_text="Bookmarks").count() > 0
    )


def latest_report(reports):
    paths = sorted(reports.glob("bookmark_diagnostic_*.json"), reverse=True)
    return paths[0] if paths else None


def open_preview(context, web_url, report):
    page = context.new_page()
    page.goto(f"{web_url}/sync", wait_until="domcontentloaded", timeout=10000)
    page.locator('input[name="report"]').set_input_files(str(report), timeout=10000)
    page.locator('form[action="/sync/preview"] button[type="submit"]').click(timeout=10000)
    page.bring_to_front()


def main(repo, support):
    import fcntl
    from playwright.sync_api import Error as BrowserError, sync_playwright
    os.umask(0o077)
    support.mkdir(parents=True, exist_ok=True)
    with (support / "launcher.lock").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("已有一个收藏管理器正在运行。") from None
        with (support / "launcher.log").open("a", buffering=1) as log:
            sys.stdout = sys.stderr = log
            run(repo, support, log, BrowserError, sync_playwright)


def run(repo, support, log, BrowserError, sync_playwright, translate=str):
    profile = support / "Chrome"
    reports = support / "Reports"
    if profile.is_symlink():
        raise ChromeProfileBusy("无法使用专用 Chrome 资料目录。")
    profile.mkdir(mode=0o700, exist_ok=True)
    reports.mkdir(exist_ok=True)
    if (profile / "SingletonLock").is_symlink():
        owner = (profile / "SingletonLock").readlink().name.rsplit("-", 1)[-1]
        if owner.isdigit():
            try:
                os.kill(int(owner), 0)
            except ProcessLookupError:
                pass
            else:
                raise ChromeProfileBusy("专用 Chrome 仍由另一个进程使用。请先关闭它。")
    (profile / "DevToolsActivePort").unlink(missing_ok=True)
    commands = queue.Queue()
    threading.Thread(target=next_command, args=(commands,), daemon=True).start()
    notify("正在启动网站和专用 Chrome…")
    chrome = subprocess.Popen([
        CHROME, f"--user-data-dir={profile}", "--remote-debugging-address=127.0.0.1",
        "--remote-debugging-port=0", "--no-first-run", "--no-default-browser-check",
        "--disable-background-mode", "about:blank",
    ], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
       env={k: v for k, v in os.environ.items() if k not in {
           "FLASK_SECRET_KEY", "X_BOOKMARK_LAN_PASSWORD", "X_BOOKMARK_CDP_URL", "X_CLIENT_ID", "X_REDIRECT_URI",
       }})
    cdp = None
    server = gate = project = collector = None
    try:
        cdp = wait_for_chrome(profile, chrome)
        project, gate, server, web_url = start_website(repo, cdp)
        with sync_playwright() as playwright:
            browser = connect_chrome(playwright, chrome, cdp, BrowserError)
            context = browser.contexts[0]
            blank = next((page for page in context.pages if page.url == "about:blank"), None)
            web_page = open_library(context, blank, web_url)
            login_page = None
            request_capture = False
            next_check = 0.0
            quitting = False
            report = latest_report(reports)
            report_at_start = report
            note = "管理器已打开。可在网页中同步 X 收藏。"
            last_note = None

            while True:
                try:
                    action = commands.get(timeout=0.5)
                except queue.Empty:
                    action = ""
                if action == "quit" and not quitting:
                    quitting = True
                    gate.begin()
                    request_capture = False
                if not quitting and (chrome.poll() is not None or not browser.is_connected()):
                    raise ChromeDisconnected("专用 Chrome 已关闭或连接中断。")
                if quitting:
                    if collector is None and can_close_website(project, gate):
                        break
                    state, syncing, deleting = job_status(project)
                    if collector is not None:
                        note = "正在退出：等待 X 收藏采集写完报告…"
                    elif syncing:
                        note = "正在退出：等待 X 收藏同步完成…"
                    elif deleting:
                        note = "正在退出：等待取消收藏完成…"
                    elif state["status"] in RUNNING_FETCH:
                        note = translate("正在退出：等待帖子信息保存（{processed} / {total}）…").format(
                            processed=state["processed"], total=state["total"])
                    else:
                        note = "正在退出：等待网页操作完成并保存…"
                else:
                    try:
                        if action == "open":
                            try:
                                web_page = open_library(context, web_page, web_url)
                            except BrowserError:
                                # The first call may have just delivered a delayed tab-close event.
                                if web_page is None or not web_page.is_closed():
                                    raise
                                web_page = open_library(context, None, web_url)
                            note = "管理器已打开。可在网页中同步 X 收藏。"
                        elif action in {"login", "capture"}:
                            if action == "capture":
                                request_capture = collector is None
                            elif login_page is None or login_page.is_closed():
                                login_page = context.new_page()
                                login_page.goto("https://x.com/i/bookmarks", wait_until="commit", timeout=10000)
                            if action == "login":
                                try:
                                    login_page.bring_to_front()
                                except BrowserError:
                                    if not login_page.is_closed():
                                        raise
                                    login_page = context.new_page()
                                    login_page.goto("https://x.com/i/bookmarks", wait_until="commit", timeout=10000)
                                    login_page.bring_to_front()
                                note = "请在专用 Chrome 窗口中确认 X 账号。"
                        elif action == "preview" and report:
                            open_preview(context, web_url, report)
                    except BrowserError:
                        if not browser.is_connected():
                            raise ChromeDisconnected("专用 Chrome 已关闭或连接中断。") from None
                        if action == "login":
                            if login_page and not login_page.is_closed() and login_page.url in ("about:blank", "chrome-error://chromewebdata/"):
                                try:
                                    login_page.close()
                                except BrowserError:
                                    pass
                            login_page = None
                        elif action == "open":
                            web_page = None
                        note = PAGE_ERROR

                    if request_capture and collector is None and time.monotonic() >= next_check:
                        next_check = time.monotonic() + 2
                        try:
                            if login_page is None or login_page.is_closed():
                                login_page = context.new_page()
                                login_page.goto("https://x.com/i/bookmarks", wait_until="commit", timeout=10000)
                            if signed_in(login_page):
                                request_capture = False
                                login_page.close()
                                login_page = None
                                report_at_start = report
                                collector = subprocess.Popen([
                                    PYTHON, str(repo / "scripts/diagnostics/bookmark_sync_diagnostic.py"),
                                ], cwd=reports, stdout=log, stderr=log)
                                note = "正在只读采集 X 收藏。可同时使用管理页面。"
                        except BrowserError:
                            note = "网站可使用。X 登录或连接尚未就绪。"

                if collector is not None and collector.poll() is not None:
                    code = collector.returncode
                    collector = None
                    updated = latest_report(reports)
                    if updated and updated != report_at_start:
                        try:
                            payload = json.loads(updated.read_text())
                            count = payload["unique_tweet_count"]
                            report = updated
                            if payload["status"] == "complete":
                                note = translate("采集完成，已保存 {count} 条。可预览导入。").format(count=count)
                            elif count:
                                note = translate("采集结束，已保存 {count} 条部分结果。可预览导入。").format(count=count)
                            else:
                                note = "采集结束，未读取到收藏。请检查 Chrome 中的 X 页面。"
                        except (OSError, ValueError, KeyError):
                            note = "采集结束，但无法验证报告。"
                    else:
                        note = translate("采集未生成新报告（状态 {code}）。").format(code=code)

                display = (note, bool(report), quitting)
                if display != last_note:
                    print(f"[launcher] {note}", file=log, flush=True)
                    notify(note, ready=True, preview=bool(report), quitting=quitting, url=web_url,
                           page_error=note == PAGE_ERROR)
                    last_note = display

            notify("结果已写入磁盘，正在关闭网站与专用 Chrome…", quitting=True)
            server.shutdown()
            server.server_close()
            server = None
            try:
                browser.new_browser_cdp_session().send("Browser.close")
            except BrowserError:
                pass
    finally:
        if gate is not None:
            gate.begin()
            while not can_close_website(project, gate):
                time.sleep(0.5)
        if collector is not None:
            collector.wait()
        if server is not None:
            server.shutdown()
            server.server_close()
        if chrome.poll() is None:
            try:
                chrome.wait(timeout=8)
            except subprocess.TimeoutExpired:
                chrome.terminate()
                try:
                    chrome.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    # Do not force kill a browser with pending profile writes.
                    raise ChromeProfileBusy("专用 Chrome 仍由另一个进程使用。请先关闭它。") from None
    notify("已保存并关闭。", done=True)


if __name__ == "__main__":
    try:
        main(Path(sys.argv[1]), Path(sys.argv[2]))
    except Exception as exc:
        notify(f"启动或运行失败：{exc}", error=True)
        raise
