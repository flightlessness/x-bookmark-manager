"""Start the Mac app. Return only fixed status codes and a loopback URL to AppKit."""
from contextlib import closing
from enum import IntEnum
import os
import plistlib
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

os.umask(0o077)
root = Path(__file__).resolve().parent
sys.path.insert(0, str(root))
from dotenv import load_dotenv
import database
import start
from scripts.desktop import launcher


class Status(IntEnum):
    OK = 0
    BUSY = 10
    CONFIG = 11
    CHROME_MISSING = 12
    DATA = 13
    CHROME_START = 14
    SERVER = 15
    PROFILE_BUSY = 16
    DISCONNECTED = 17
    DATABASE = 18


def library_ready(url):
    print("URL " + url, flush=True)
    for line in sys.stdin:
        if line.strip() == "quit":
            return


def check_runtime(data, lang, live):
    from importlib.metadata import version
    from playwright.sync_api import sync_playwright
    import app

    # An isolated interpreter can still find its original compiled-in prefix.
    runtime = root.parent / "runtime"
    if Path(sys.prefix).resolve() != runtime.resolve():
        raise RuntimeError("Python prefix outside the app")
    for line in (root / "requirements.txt").read_text().splitlines():
        name, pin = line.split("==")
        if version(name) != pin:
            raise RuntimeError("Bundled version mismatch for " + name)
    if app.TOKEN_FILE.parent != data or app.media_directory().parent != data:
        raise RuntimeError("Unexpected storage path")
    with sync_playwright() as driver:
        if driver.chromium.name != "chromium":
            raise RuntimeError("Playwright driver unavailable")
    marker = '<html lang="en">' if lang == "en" else '<html lang="zh-CN">'
    if live:
        from http.client import HTTPConnection

        def probe(url):
            with closing(HTTPConnection(url.removeprefix("http://"), timeout=5)) as conn:
                conn.request("GET", "/")
                response = conn.getresponse()
                if response.status != 200 or marker not in response.read().decode():
                    raise RuntimeError("Server check failed")

        try:
            start.local(launcher, on_ready=probe)
        except (OSError, RuntimeError, SystemExit):
            return Status.SERVER
    client = app.app.test_client()
    if client.get("/following/lists").status_code != 404:
        raise RuntimeError("List sync is not disabled")
    if marker not in client.get("/").get_data(as_text=True):
        raise RuntimeError("Language check failed")
    sync = client.get("/sync")
    if sync.status_code != 302 or not sync.headers.get("Location", "").endswith("/#sync"):
        raise RuntimeError("Missing page or resource /sync")
    for path in ("/following", "/trash", "/static/bookmark-theme.css"):
        if client.get(path).status_code != 200:
            raise RuntimeError("Missing page or resource " + path)
    link = "https://x.com/example/status/10001"
    response = client.post("/import-notes", data={"notes": link + " " + link})
    if response.status_code != 200 or database.count_bookmarks() != 1:
        raise RuntimeError("Local import check failed")
    if live:
        print("CHROME_FOUND" if start.find_chrome() else "CHROME_MISSING", flush=True)
    print("OK", lang, flush=True)
    return Status.OK


def launch(data, mode, lang):
    data.mkdir(parents=True, exist_ok=True)
    start.RUNTIME = data / "Runtime"
    start.RUNTIME.mkdir(exist_ok=True)
    os.environ["X_BOOKMARK_LANGUAGE"] = lang
    database.DB_PATH = data / "bookmarks.db"
    with closing(sqlite3.connect(start.RUNTIME / "instance.db", timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                return Status.BUSY
            raise
        try:
            start.initialize_config(data)
            load_dotenv(data / ".env", override=True)
        except (RuntimeError, UnicodeError):
            return Status.CONFIG
        os.environ["PYTHON_DOTENV_DISABLED"] = "1"
        if mode in ("check", "diagnose"):
            return check_runtime(data, lang, mode == "diagnose")
        if mode in ("local", "trial"):
            os.environ["X_BOOKMARK_CDP_URL"] = "http://127.0.0.1:0"
            try:
                start.local(launcher, on_ready=library_ready)
            except SystemExit:
                return Status.SERVER
        elif mode == "chrome":
            chrome = start.find_chrome()
            if not chrome:
                return Status.CHROME_MISSING
            from playwright.sync_api import Error, sync_playwright

            ready = False

            def status(message, **info):
                nonlocal ready
                if info.get("ready") and info.get("url") and not ready:
                    print("URL " + info["url"], flush=True)
                    ready = True
                if info.get("page_error"):
                    print("PAGE_ERROR", flush=True)
                elif info.get("ready") and not info.get("quitting"):
                    print("PAGE_READY", flush=True)

            launcher.CHROME = chrome
            launcher.notify = status
            with (start.RUNTIME / "launcher.log").open("a", encoding="utf-8") as log:
                try:
                    launcher.run(root, start.RUNTIME, log, Error, sync_playwright, translate=start.console)
                except launcher.ChromeProfileBusy:
                    return Status.PROFILE_BUSY
                except SystemExit:
                    return Status.SERVER
                except (Error, RuntimeError, OSError):
                    return Status.DISCONNECTED if ready else Status.CHROME_START
        return Status.OK


def library_directory():
    # Match the native launcher's Show data folder, even if the app is renamed.
    info = root.parents[1] / "Info.plist"
    name = "X Bookmark Manager"
    if info.is_file():
        with info.open("rb") as source:
            name = plistlib.load(source)["CFBundleName"]
        if name not in {"X Bookmark Manager", "X Bookmark Manager Dev"}:
            raise ValueError("Unexpected application name")
    return Path.home() / "Library/Application Support" / name


def run(mode, lang):
    if mode not in ("local", "trial", "chrome", "check", "diagnose") or lang not in ("en", "zh"):
        raise ValueError("Invalid launch options")
    try:
        if mode in ("check", "diagnose", "trial"):
            # Never open the user's real library or profile during diagnostics.
            with TemporaryDirectory(prefix="xbm-check-") as folder:
                return launch(Path(folder), mode, lang)
        return launch(library_directory(), mode, lang)
    except sqlite3.DatabaseError as exc:
        if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            return Status.DATABASE
        return Status.DATA
    except OSError:
        return Status.DATA


if __name__ == "__main__":
    sys.exit(run(*sys.argv[1:]))
