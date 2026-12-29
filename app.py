import os
import re
import json
import base64
import hashlib
import secrets
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests
import database
import following
import x_list_sync
from flask import (
    Flask, abort, redirect, render_template, render_template_string, request, session,
    jsonify, send_from_directory, url_for, Response
)
from ui_strings import StatusMessage
from ui_language import install_language, tr
from dotenv import load_dotenv
from itsdangerous import BadData, URLSafeSerializer, URLSafeTimedSerializer

from bookmark_media import IMAGE_SUFFIXES, cache_image, cached_image_name, media_directory
from chrome_control import (
    POST_UNAVAILABLE_STATES, UNBOOKMARK_CONCURRENCY, ChromePostReader,
    delete_bookmark as x_delete_bookmark, verify_bookmark_states,
)
from lan_access import install_lan_access, is_local_request, lan_details
from scripts.diagnostics.bookmark_sync_diagnostic import (
    CaptureBusy, analyze_report, bookmark_order_timestamp, collect_report, has_sync_overlap,
)
from x_web import XResultUnknown, XWebError

from database import (
    init_db, count_bookmarks,
    get_all_bookmarks, bookmark_exists,
    update_metadata, get_fetch_candidates, get_missing_detail_candidates,
    get_metadata_counts,
    prepare_delete, finalize_delete, fail_delete,
    get_deleted_bookmarks, restore_deleted_bookmark,
    save_last_unbookmark_batch, get_last_unbookmark_retry_ids,
    get_unbookmark_failures, get_unbookmark_failure_ids,
    get_bookmark_ids, get_x_bookmark_sync_head, get_remote_import_blocklist, import_remote_bookmarks,
    get_tracked_x_bookmarks, archive_removed_x_bookmark, set_x_post_unavailable_reason,
    get_bookmark_categories, create_bookmark_category, rename_bookmark_category,
    delete_bookmark_category, assign_bookmark_category, get_bookmark_category_counts,
    lan_password_required, set_lan_password_required,
    tailscale_password_required, set_tailscale_password_required,
    CONTENT_TYPE_NAMES,
)

load_dotenv()

app = Flask(__name__)
install_language(app)
app.secret_key = os.getenv("FLASK_SECRET_KEY")

if not app.secret_key:
    raise RuntimeError("请检查 .env 中的 FLASK_SECRET_KEY")

CLIENT_ID = os.getenv("X_CLIENT_ID")
REDIRECT_URI = os.getenv("X_REDIRECT_URI")
AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
TOKEN_FILE = database.DB_PATH.parent / "tokens.json"
LIST_TOKEN_FILE = TOKEN_FILE.with_name("tokens.lists.json")

SCOPES = [
    "bookmark.read",
    "bookmark.write",
    "tweet.read",
    "users.read",
    "offline.access",
]

LINK_PATTERN = re.compile(
    r"(?:\[[^\]]*\]\()?"
    r"(https?://(?:www\.)?(?:x\.com|twitter\.com)/"
    r"(?:i/web/status/|[^/\s)]+/status/)\d+)"
    r"(?:\))?",
    re.IGNORECASE
)
ID_PATTERN = re.compile(r"/status/(\d+)", re.IGNORECASE)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax"
)

LAN_ACCESS_PASSWORD = os.getenv("X_BOOKMARK_LAN_PASSWORD", "").strip()
LISTEN_HOST = "0.0.0.0" if LAN_ACCESS_PASSWORD else "127.0.0.1"
install_lan_access(app, LAN_ACCESS_PASSWORD, lan_password_required, tailscale_password_required)

LIST_SYNC_ENABLED = False


@app.before_request
def configure_request():
    # 50,000 URL-encoded IDs exceed Flask's default form limit. Keep other endpoints bounded.
    if request.endpoint in {"move_bookmarks_to_category", "start_delete_bookmarks", "import_notes", "start_fetch"}:
        request.max_content_length = request.max_form_memory_size = 4 * 1024 * 1024
    if LIST_SYNC_ENABLED:
        return
    if (request.endpoint in {"following_lists", "following_list_preview", "following_list_action"}
            or (request.endpoint == "connect" and request.args.get("purpose") == "lists")
            or (request.endpoint == "callback" and session.get("oauth_lists"))):
        abort(404)


init_db()
if LIST_SYNC_ENABLED:
    x_list_sync.recover_interrupted()

# 单进程后台任务状态。收藏内容仍逐条写入 SQLite，因此中途停止也不会丢失已完成结果。
shutdown_requested = threading.Event()
fetch_lock = threading.Lock()
fetch_resume_event = threading.Event()
fetch_resume_event.set()
ACTIVE_FETCH_STATUSES = {"running", "paused", "stopping"}
queued_sync_metadata = set()
fetch_state = {
    "status": "idle",
    "retry": False,
    "chrome_fallback": False,
    "total": 0,
    "processed": 0,
    "success": 0,
    "failed": 0,
    "current_id": "",
    "message": "尚未开始",
    "started_at": None,
    "finished_at": None
}


def request_shutdown():
    """Drain the current operation without resuming a paused batch."""
    with fetch_lock:
        shutdown_requested.set()
        if fetch_state["status"] in {"running", "paused"}:
            fetch_state["status"] = "stopping"
        fetch_resume_event.set()


def get_fetch_state():
    with fetch_lock:
        state = dict(fetch_state)
    state["remaining"] = max(0, state["total"] - state["processed"])
    state["percent"] = (
        round(state["processed"] / state["total"] * 100)
        if state["total"] else 0
    )
    state["counts"] = get_metadata_counts()
    return state


class PostUnavailable(Exception):
    def __init__(self, reason):
        self.reason = reason
        super().__init__("原帖已删除，已停止重试。" if reason == "deleted" else "作者账号已封禁，已停止重试。")


@app.template_filter("fetch_error")
def fetch_error(error):
    # Older libraries stored the requests error string.
    raw = str(error or "未知错误")
    code = getattr(getattr(error, "response", None), "status_code", None)
    legacy = re.match(r"^(401|404|429) Client Error\b", raw)
    if legacy:
        code = int(legacy[1])
    return {
        401: "401 · FxTwitter 无权读取，帖子可能是私密的。",
        404: "404 · FxTwitter 未找到帖子，暂时无法确认是否已删除。",
        429: "429 · FxTwitter 限流，请稍后重试。",
    }.get(code, raw[:300])


def record_fetch_failure(tweet_id, exc, *, batch=False):
    message = fetch_error(exc)
    update_metadata(tweet_id, {
        "metadata_status": "error",
        "metadata_error": message,
        "metadata_skip_reason": exc.reason if isinstance(exc, PostUnavailable) else None,
    }, batch_failure=batch)
    return message


def chrome_fallback_needed(exc, response=None, data=None):
    raw = str(exc or "")
    code = getattr(getattr(exc, "response", None), "status_code", None)
    if code is None and response is not None:
        code = getattr(response, "status_code", None)
    if isinstance(data, dict) and data.get("code") in (401, 404):
        return True
    status = data.get("status") if isinstance(data, dict) else None
    if isinstance(status, dict) and status.get("type") == "tombstone" and status.get("reason") not in database.SKIP_REASONS:
        return True
    if code in (401, 404):
        return True
    return bool(re.search(r"\b(401|404)\b", raw) or "unavailable" in raw.lower() or "未找到" in raw or "无权读取" in raw)


def save_fetched_metadata(item, update_data):
    tweet_id = item["tweet_id"]
    update_metadata(tweet_id, update_data)
    if not shutdown_requested.is_set():
        cache_image(update_data.get("article_cover_url") or update_data.get("thumbnail_url"))
    if not shutdown_requested.is_set():
        cache_image(update_data.get("author_avatar"))


def fetch_from_chrome(item, chrome_reader):
    details = chrome_reader.read(
        item["tweet_id"], expected_account=item.get("x_bookmark_account") or None,
    )
    availability = details.get("availability")
    if availability in database.SKIP_REASONS:
        raise PostUnavailable(availability)
    if availability != "ok":
        raise ValueError("X 显示原帖暂时不可用，已保留本地收藏。")
    username = details.get("author_username") or ""
    update_data = {
        "text": details.get("text") or item.get("text") or "",
        "author_id": details.get("author_id") or "",
        "author_name": details.get("author_name") or "",
        "author_username": username,
        "author_avatar": details.get("author_avatar") or "",
        "created_at": details.get("created_at") or "",
        "url": details.get("url") or (f"https://x.com/{username}/status/{item['tweet_id']}" if username else item.get("url") or ""),
        "thumbnail_url": details.get("thumbnail_url") or "",
        "media_type": details.get("media_type") or "",
        "metadata_status": "success",
        "metadata_error": "",
        "metadata_skip_reason": None,
    }
    if not (update_data["author_name"] or update_data["author_username"] or update_data["text"]):
        raise ValueError("专用 Chrome 未能读取原帖详情。")
    save_fetched_metadata(item, update_data)


def fetch_one_metadata(item, chrome_reader=None):
    tweet_id = item["tweet_id"]
    api_url = f"https://api.fxtwitter.com/2/status/{tweet_id}"

    response = requests.get(
        api_url,
        headers={"User-Agent": "Mozilla/5.0 XBookmarkManager/1.0"},
        timeout=(5, 15)
    )
    data = None
    try:
        data = response.json()
    except ValueError:
        response.raise_for_status()
        raise ValueError("接口没有返回有效的 Post 信息") from None
    status = data.get("status") if isinstance(data, dict) else None
    try:
        # Only the focal post counts. Quotes and thread entries can have their own tombstones.
        if (isinstance(status, dict) and status.get("type") == "tombstone"
                and status.get("reason") in database.SKIP_REASONS
                and status.get("provider", "twitter") == "twitter"
                and str(status.get("id", tweet_id)) == tweet_id
                and getattr(response, "status_code", 200) in (200, 401, 404)):
            raise PostUnavailable(status["reason"])
        response.raise_for_status()
        if isinstance(data, dict) and data.get("code") in (401, 404, 429):
            raise ValueError(fetch_error(f"{data['code']} Client Error"))
        if not isinstance(status, dict) or not status or status.get("type") == "tombstone":
            raise ValueError("接口没有返回有效的 Post 信息")
    except PostUnavailable:
        raise
    except Exception as exc:
        reader = chrome_reader() if callable(chrome_reader) else chrome_reader
        if reader is not None and chrome_fallback_needed(exc, response, data):
            try:
                fetch_from_chrome(item, reader)
                return
            except PostUnavailable:
                raise
            except Exception as chrome_exc:
                raise ValueError(f"{fetch_error(exc)} {chrome_exc}") from chrome_exc
        raise

    author = status.get("author") or {}
    media = status.get("media") or {}

    # 提取 X Article 封面
    article = status.get("article") or {}
    article_title = article.get("title") or ""
    article_id = article.get("id") or ""
    article_url = f"https://x.com/i/article/{article_id}" if article_id else ""
    cover_media = article.get("cover_media") or {}
    cover_info = cover_media.get("media_info") or {}
    article_cover_url = cover_info.get("original_img_url") or ""
    media_items = media.get("all") or []

    thumbnail_url = ""
    media_type = ""

    if media_items:
        first_media = media_items[0]
        thumbnail_url = (
            first_media.get("thumbnail_url")
            or first_media.get("url")
            or ""
        )
        media_type = first_media.get("type", "")

    if media.get("videos") or any(entry.get("type") in {"video", "gif", "animated_gif"} for entry in media_items):
        media_type = "video"
    elif not media_type and media.get("photos"):
        media_type = "photo"

    update_data = {
        "text": status.get("text") or item.get("text") or article.get("preview_text") or "",
        "author_id": author.get("id", ""),
        "author_name": author.get("name", ""),
        "author_username": author.get("screen_name", ""),
        "author_avatar": author.get("avatar_url", ""),
        "created_at": status.get("created_at", ""),
        "url": status.get("url") or item["url"],
        "thumbnail_url": thumbnail_url,
        "media_type": media_type,
        "metadata_status": "success",
        "metadata_error": "",
        "metadata_skip_reason": None,
    }

    # 只有 API 实际返回非空内容时，才更新 Article 字段。
    # 缺失字段不覆盖数据库中已有的文章信息。
    if article_title:
        update_data["article_title"] = article_title
    if article_url:
        update_data["article_url"] = article_url
    if article_cover_url:
        update_data["article_cover_url"] = article_cover_url

    save_fetched_metadata(item, update_data)


def fetch_worker(candidate_items):
    chrome_session = {"reader": None, "lock": False}
    try:
        # candidate_items 是启动时的固定快照，失败项不会在同一轮里被无限重复请求。
        offline_errors = 0
        database.begin_fetch_round()
        chrome_fallback = bool(fetch_state.get("chrome_fallback"))

        def ensure_chrome_reader():
            if chrome_session["reader"] is not None:
                return chrome_session["reader"]
            if not x_operation_lock.acquire(blocking=False):
                raise ValueError("正在处理 X 收藏，暂时无法用专用 Chrome 补全。")
            chrome_session["lock"] = True
            reader = ChromePostReader()
            reader.open()
            chrome_session["reader"] = reader
            return reader

        for item in candidate_items:
            fetch_resume_event.wait()
            tweet_id = item["tweet_id"]
            with fetch_lock:
                if shutdown_requested.is_set():
                    fetch_state.update(status="idle", current_id="", finished_at=time.time())
                    return
                fetch_state["current_id"] = tweet_id
                fetch_state["message"] = StatusMessage('正在获取 {tweet_id}', tweet_id=tweet_id)
            try:
                # A full sync may have reclassified an item while this batch was paused.
                current = database.get_bookmark_batch([tweet_id])
                if not current or database.skip_reason(current[0]):
                    with fetch_lock:
                        fetch_state["processed"] += 1
                    continue
                fetch_one_metadata(
                    current[0],
                    chrome_reader=ensure_chrome_reader if chrome_fallback else None,
                )
                offline_errors = 0
                with fetch_lock:
                    fetch_state["success"] += 1
            except Exception as exc:
                # Leave unattempted items pending instead of turning a network
                # outage into hundreds of failed records.
                offline = isinstance(exc, (requests.ConnectionError, requests.Timeout))
                offline_errors = offline_errors + 1 if offline else 0
                response = getattr(exc, "response", None)
                limited = getattr(response, "status_code", None) == 429
                record_fetch_failure(tweet_id, exc, batch=True)
                with fetch_lock:
                    fetch_state["failed"] += 1
                if limited or offline_errors >= 3:
                    with fetch_lock:
                        queued_sync_metadata.clear()
                        fetch_state["processed"] += 1
                        fetch_state.update(status="error", current_id="", finished_at=time.time(),
                                           message="帖子补全暂时受限，请稍后继续。" if limited else
                                                   "连续连接失败，已停止补全。请检查网络后继续。")
                    return
            with fetch_lock:
                fetch_state["processed"] += 1
                fetch_state["message"] = StatusMessage('已处理 {processed} / {total} 条', processed=fetch_state["processed"], total=fetch_state["total"])
            time.sleep(0.15)

        with fetch_lock:
            fetch_state["status"] = "completed"
            fetch_state["current_id"] = ""
            fetch_state["finished_at"] = time.time()
            fetch_state["message"] = "本轮获取完成"

    except Exception as exc:
        with fetch_lock:
            fetch_state["status"] = "error"
            fetch_state["current_id"] = ""
            fetch_state["finished_at"] = time.time()
            fetch_state["message"] = StatusMessage('任务异常：{error}', error=str(exc)[:200])
    finally:
        if chrome_session["reader"] is not None:
            chrome_session["reader"].close()
        if chrome_session["lock"]:
            x_operation_lock.release()
        with fetch_lock:
            start_queued_metadata()


def start_metadata_task(candidates, retry=False, chrome_fallback=False):
    """Start a task while the caller holds fetch_lock."""
    fetch_state.update(
        status="running", retry=retry, chrome_fallback=chrome_fallback,
        total=len(candidates), processed=0, success=0,
        failed=0, current_id="", message="任务已启动，正在准备获取...",
        started_at=time.time(), finished_at=None,
    )
    fetch_resume_event.set()
    try:
        threading.Thread(
            target=fetch_worker, args=(candidates,), name="bookmark-metadata", daemon=True,
        ).start()
    except RuntimeError:
        app.logger.exception("无法启动帖子信息获取任务")
        fetch_state.update(status="error", message="无法启动获取任务，请稍后重试。", finished_at=time.time())
        return False
    return True


def start_queued_metadata():
    if shutdown_requested.is_set() or not queued_sync_metadata or fetch_state["status"] in ACTIVE_FETCH_STATUSES:
        return
    candidates = [
        item for item in get_fetch_candidates() if item["tweet_id"] in queued_sync_metadata
    ]
    queued_sync_metadata.clear()
    if candidates:
        start_metadata_task(candidates)


HTML = """
{% from 'post_text.html' import post_text -%}
{% from 'x_post_links.html' import x_post_attrs, x_post_web_fallback with context -%}
{% from 'bookmark_categories.html' import category_navigation, category_options, category_view_fields with context -%}
{% from 'list_order.html' import order_button, order_field, order_link -%}
<!DOCTYPE html>
<html lang="{{ 'en' if ui_language() == 'en' else 'zh-CN' }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ tr('X 收藏管理器') }}</title>
<link rel="stylesheet" href="{{ url_for('static', filename='bookmark-dialog.css') }}">
<style>
* { box-sizing: border-box; }
body {
    font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    max-width: 1180px; margin: 35px auto; padding: 18px;
    background: var(--page); color: var(--text);
}
.panel {
    background: var(--surface); padding: 25px; border-radius: 17px;
    box-shadow: 0 4px 24px #0000000d; margin-bottom: 20px;
}
h1 { margin-top: 0; } h2 { margin-top: 0; }
.muted { color: var(--muted); }
.home-heading { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px 16px; align-items: baseline; }
.home-heading h1 { margin: 0; }
.home-summary { margin: 10px 0 0; }
.home-tools { margin-top: 12px; }
.home-tool-row { display: flex; flex-wrap: wrap; gap: 8px; }
.home-tool-row button { margin: 0; }
.home-tool-row button[aria-expanded="true"] { background: var(--hover); }
.home-tool-panel { margin-top: 12px; }
.home-sync .sync-actions { display: flex; flex-wrap: wrap; gap: 10px; }
.home-sync .sync-actions button, .home-sync button { margin: 10px 7px 0 0; }
.home-sync h2 { margin: 18px 0 8px; font-size: 18px; }
.home-sync .warning { padding: 12px; background: var(--warning); border-radius: 10px; }
.bookmark-heading { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; }
.bookmark-heading h2 { margin: 0; font-size: 28px; line-height: 1.2; }
.bookmark-heading #visible-bookmark-count { font-size: 20px; font-weight: 650; color: var(--text); }
@media (max-width: 600px) {
    .bookmark-heading { flex-wrap: wrap; }
    .bookmark-heading h2 { font-size: 24px; }
    .bookmark-heading #visible-bookmark-count { font-size: 18px; }
}
textarea, input[type=text], select {
    width: 100%; padding: 13px; border: 1px solid var(--border);
    border-radius: 10px; font-size: 14px; background: var(--surface);
}
textarea { min-height: 150px; font-family: monospace; resize: vertical; }
button {
    background: var(--button); color: var(--button-text); border: 0; padding: 10px 16px;
    border-radius: 10px; font-size: 14px; line-height: 1.2; min-height: 40px;
    cursor: pointer; margin: 10px 7px 0 0;
}
button:hover { background: var(--hover); }
button.secondary { background: var(--secondary); }
button:disabled { opacity: .45; cursor: not-allowed; }
.notice {
    padding: 13px; background: var(--notice); border-radius: 10px;
    margin: 15px 0; line-height: 1.6;
}
.stats { display: flex; flex-wrap: wrap; gap: 18px; color: var(--muted); font-size: 13px; margin: 12px 0; }
.grid {
    display: grid; grid-template-columns: repeat(4, minmax(0, 1fr));
    align-items: start; gap: 17px; margin-top: 20px;
}
.card {
    background: var(--surface); border: 1px solid var(--line); border-radius: 14px;
    overflow: hidden; min-width: 0; transition: box-shadow .2s;
}
.card:hover { box-shadow: 0 5px 20px #00000012; }
.cover { width: 100%; height: auto; display: block; background: var(--line); }
.no-cover {
    height: 150px; display: flex; align-items: center; justify-content: center;
    color: var(--quiet); background: var(--chip); font-size: 14px;
}
.card-body { padding: 15px; }
.author { display: flex; align-items: center; gap: 9px; margin-bottom: 12px; min-width: 0; }
.avatar { width: 36px; height: 36px; border-radius: 50%; object-fit: cover; background: var(--line); flex-shrink: 0; }
.author-avatar-link { display: block; flex-shrink: 0; border-radius: 50%; }
.author-avatar-link .avatar { display: block; }
.author-info { min-width: 0; }
.author-name { font-size: 14px; font-weight: 650; overflow-wrap: anywhere; }
.username { font-size: 12px; color: var(--subtle); overflow-wrap: anywhere; }
.post-text {
    font-size: 14px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere;
    display: -webkit-box; -webkit-line-clamp: 5; -webkit-box-orient: vertical;
    overflow: hidden; min-height: 70px;
}
.card-footer {
    margin-top: 13px; padding-top: 11px; border-top: 1px solid var(--line);
    display: flex; justify-content: space-between; gap: 8px; align-items: center;
}
.card a { color: var(--link); text-decoration: none; font-size: 13px; }
.card a:hover { text-decoration: underline; }
.small { font-size: 12px; color: var(--quiet); }
.topline { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.search-form, .author-filter { display: flex; align-items: center; gap: 8px; margin: 14px 0; }
.search-form input[type=text], .author-filter select { flex: 1; min-width: 0; width: auto; }
.search-form button, .author-filter button, .bulk-tools button, .bulk-tools .list-order { margin: 0; flex-shrink: 0; }
.bulk-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; margin: 14px 0; padding: 8px; }
.bulk-tools label, .bulk-tools select, .bulk-tools button, .bulk-tools .list-order {
    font-size: 14px; line-height: 1.2;
}
.bulk-tools select { width: auto; min-height: 40px; padding: 8px 12px; }
.bulk-tools .category-form { margin: 0; }
.bulk-tools.has-selection {
    position: sticky; top: 0; z-index: 2; background: var(--surface);
    border-radius: 12px; box-shadow: 0 3px 14px #0002;
}
.bulk-tools button.danger { background: var(--danger); }
.fetch-failures, .unbookmark-failures { margin: 14px 0; }
.fetch-failures .fetch-controls, .unbookmark-failures .fetch-controls { display: flex; flex-wrap: wrap; gap: 10px; margin: 12px 0; }
.fetch-failures button, .unbookmark-failures button { margin: 0; }
.unbookmark-failure-item { padding: 14px 0; border-bottom: 1px solid var(--line); }
#my-bookmarks:not(:has(.bulk-tools.has-selection)) #delete-job[data-running] {
    position: sticky; top: 0; z-index: 2;
}
.category-tabs { display: flex; flex-wrap: wrap; gap: 8px; margin: 15px 0 10px; }
.category-tabs a {
    max-width: 100%; padding: 7px 12px; border-radius: 18px; background: var(--chip);
    color: var(--chip-text); font-size: 13px; text-decoration: none; overflow-wrap: anywhere;
}
.category-tabs a[aria-current="page"] { background: var(--button); color: var(--button-text); }
.category-tabs span { opacity: .75; }
.category-manager { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 0 0 14px; }
.category-manager .category-form { margin: 0; }
.category-manager .category-form input[type="text"] { width: 180px; }
.card-category summary { color: var(--link); font-size: 13px; cursor: pointer; overflow-wrap: anywhere; }
.following-group-manager { margin: 12px 0; }
.following-group-manager summary { color: var(--link); cursor: pointer; }
.following-group-manager .category-form { flex-wrap: wrap; max-width: 470px; }
.following-group-manager input[type="text"] { flex: 1 1 145px; }
.category-form { display: flex; align-items: center; gap: 6px; margin-top: 8px; }
.category-form input[type="text"], .category-form select { min-width: 0; padding: 8px; }
.category-form button { margin: 0; flex-shrink: 0; padding: 8px 12px; font-size: 14px; min-height: 36px; }
.bulk-tools .category-form button, .bulk-tools button, .bulk-tools .list-order {
    min-height: 40px; padding: 10px 16px; font-size: 14px; line-height: 1.2;
}
.bulk-tools .list-order { margin-left: auto; margin-right: -8px; }
.card-category { margin-top: 12px; }
.category-move { margin: 0; max-width: 100%; }
.select-card { display: flex; align-items: center; gap: 7px; padding: 9px 12px; font-size: 13px; }
.progress-track {
    height: 13px; background: var(--track); border-radius: 99px;
    overflow: hidden; margin: 16px 0 9px;
}
.progress-fill {
    height: 100%; width: 0%; background: var(--text); border-radius: 99px;
    transition: width .25s ease;
}
.fetch-controls { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; }
.progress-meta { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; font-size: 13px; color: var(--muted); }
@media (max-width: 980px) {
    .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 600px) {
    body {
        margin: 8px auto;
        padding: 8px;
    }

    .panel {
        padding: 16px;
        border-radius: 14px;
    }

    .grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 12px;
    }

    .card.landscape-cover { grid-column: 1 / -1; }

    button {
        min-height: 42px;
    }

    .topline {
        align-items: flex-start;
    }

    .card-footer {
        flex-wrap: wrap;
        justify-content: flex-start;
    }

    .card-footer form {
        margin-left: auto !important;
    }

    .fetch-controls {
        align-items: stretch;
    }

    form[action="/"] {
        display: flex;
        align-items: stretch;
        gap: 8px;
    }

    form[action="/"] input[type="text"] {
        flex: 1;
        min-width: 0;
    }

    form[action="/"] button {
        margin: 0;
        flex-shrink: 0;
    }

}
</style>
{% include 'bookmark_theme_head.html' %}
</head>
<body>
{% include 'bookmark_theme_control.html' %}

<div class="panel">
    <div class="home-heading">
        <h1>{{ tr('X 收藏管理器') }}</h1>
    </div>
    {% if config.get("LOCAL_ORGANIZE") %}
    <p class="notice">{{ tr('本地整理模式 ·') }} <a href="#import-notes">{{ tr('粘贴帖子链接') }}</a> {{ tr('即可导入。要同步或取消 X 收藏，请切换到专用 Chrome。') }}</p>
    <style>#bulk-delete, form[data-background-delete] { display: none !important; }</style>
    {% endif %}
    <p class="home-summary muted"><span id="home-bookmark-count">{{ count }}</span> {{ unit(count, '条本地收藏') }} · {{ tr('已获取信息：') }}{{ metadata.success }} · {{ tr('待获取：') }}{{ metadata.pending }} · {{ tr('获取失败：') }}{{ metadata.error }}{% if metadata.skipped %} · {{ tr('已停止重试：') }}{{ metadata.skipped }}{% endif %}{% if x_oauth_status == "active" %} · {{ tr('✓ X OAuth 令牌在有效期内') }}{% elif x_oauth_status == "expired" %} · {{ tr('X OAuth 令牌已过期') }}{% elif x_oauth_status == "unknown" %} · {{ tr('X OAuth 令牌的有效期无法确认') }}{% endif %}</p>
    {% if message %}<div class="notice">{{ tr(message) }}</div>{% endif %}
    {% set open_tool = 'sync' if sync_open else ('phone-access' if request.args.get('phone_access') == '1' else ('following-groups' if request.args.get('following_group_message') else '')) %}
    <div class="home-tools" id="home-tools">
        <div class="home-tool-row" role="group" aria-label="{{ tr('首页工具') }}">
            {% if not config.get("LOCAL_ORGANIZE") %}
            <button type="button" data-home-tool="sync" aria-controls="sync" aria-expanded="{{ 'true' if open_tool == 'sync' else 'false' }}">{{ tr('同步 X 收藏') }}</button>
            {% endif %}
            <button type="button" data-home-tool="following-groups" aria-controls="following-groups" aria-expanded="{{ 'true' if open_tool == 'following-groups' else 'false' }}">{{ tr('管理分组') }}</button>
            {% if phone_access %}
            <button type="button" data-home-tool="phone-access" aria-controls="phone-access" aria-expanded="{{ 'true' if open_tool == 'phone-access' else 'false' }}">{{ tr('手机访问 ·') }} {{ tr("需密码") if phone_access.password_required or phone_access.tailscale_password_required else tr("免密码") }}</button>
            {% endif %}
            <button type="button" data-home-tool="fetch-details" aria-controls="fetch-details" aria-expanded="false">{{ tr('获取 Post 信息') }}</button>
            <button type="button" data-home-tool="import-notes" aria-controls="import-notes" aria-expanded="false">{{ tr('导入 Notes 收藏') }}</button>
        </div>
        {% if not config.get("LOCAL_ORGANIZE") %}{% include 'bookmark_sync.html' %}{% endif %}
        {% include 'following_groups.html' %}
        {% if phone_access %}
        <div class="home-tool-panel" id="phone-access"{% if open_tool != 'phone-access' %} hidden{% endif %}>
            <form method="post" action="{{ url_for('update_lan_password_requirement') }}" aria-labelledby="wifi-password-heading">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                <p id="wifi-password-heading">{{ tr('同一 Wi-Fi 访问') }} · {{ tr("需密码") if phone_access.password_required else tr("免密码") }}</p>
                <button type="submit" name="require_password" value="{{ '0' if phone_access.password_required else '1' }}">
                    {{ tr("关闭 Wi-Fi 密码验证") if phone_access.password_required else tr("开启 Wi-Fi 密码验证") }}
                </button>
            </form>
            <p class="muted">{{ tr('关闭后，同一 Wi-Fi 下能连接到这台 Mac 的设备都可以直接打开。') }}</p>
            {% if phone_access.url %}
            <p>{{ tr('在同一 Wi-Fi 下用手机打开') }} <a href="{{ phone_access.url }}">{{ phone_access.url }}</a></p>
            {% else %}
            <p>{{ tr('Mac 当前没有可用的 Wi-Fi 地址。') }}</p>
            {% endif %}
            <form method="post" action="{{ url_for('update_tailscale_password_requirement') }}" aria-labelledby="tailscale-password-heading">
                <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
                <p id="tailscale-password-heading">{{ tr('Tailscale 访问') }} · {{ tr("需密码") if phone_access.tailscale_password_required else tr("免密码") }}</p>
                <button type="submit" name="require_password" value="{{ '0' if phone_access.tailscale_password_required else '1' }}">
                    {{ tr("关闭 Tailscale 密码验证") if phone_access.tailscale_password_required else tr("开启 Tailscale 密码验证") }}
                </button>
            </form>
            <p class="muted">{{ tr('默认需要密码。关闭后，能连上这台 Mac Tailscale 地址的设备都可以直接打开。') }}</p>
            {% if phone_access.tailscale_urls %}
            <p>{{ tr('离开局域网后，先打开手机上的 Tailscale，再打开') }}
                {% for url in phone_access.tailscale_urls %}
                <a href="{{ url }}">{{ url }}</a>{% if not loop.last %} · {% endif %}
                {% endfor %}
            </p>
            {% else %}
            <p class="muted">{{ tr('未检测到 Tailscale 地址。Mac 和手机登录同一 Tailscale 账号后，刷新本页即可显示远程地址。') }}</p>
            {% endif %}
            <p>{{ tr('用户名') }} <code>{{ phone_access.username }}</code>{{ tr('，密码') }} <code>{{ phone_access.password }}</code></p>
        </div>
        {% endif %}
        <div class="home-tool-panel" id="fetch-details" hidden>
            <p class="muted">
                {{ tr('使用 FxTwitter 公开接口获取正文、作者和媒体封面，不消耗 X API Credits。\n        任务会在后台连续处理全部待获取帖子，网页实时更新进度。') }}
            </p>
            <div class="fetch-controls">
                <button id="startBtn" onclick="startFetch(false)">{{ tr('开始自动获取') }}</button>
                <button class="secondary" id="missingBtn" onclick="startFetch('missing')" {% if not metadata.missing %}hidden{% endif %}>{{ tr('重新获取缺失信息') }}（{{ metadata.missing }}）</button>
                <button class="secondary" id="lastRetryBtn" onclick="startFetch('last')" {% if not metadata.last_failed %}hidden{% endif %}>{{ tr('重试上一轮失败项') }}（{{ metadata.last_failed }}）</button>
                <button class="secondary" id="retryBtn" onclick="startFetch(true)" {% if not metadata.error %}hidden{% endif %}>{{ tr('重试全部失败项') }}（{{ metadata.error }}）</button>
                <button class="secondary" id="pauseBtn" onclick="pauseFetch()" disabled>{{ tr('暂停') }}</button>
                <button class="secondary" id="resumeBtn" onclick="resumeFetch()" disabled>{{ tr('继续') }}</button>
            </div>
            <p class="muted">{{ tr('缺失信息会先向 FxTwitter 重试。遇到 401、404 或暂时不可用时，再用已登录的专用 Chrome 只读补全，不会取消收藏。') }}</p>
            <div class="progress-track">
                <div class="progress-fill" id="progressFill"></div>
            </div>
            <div class="progress-meta">
                <span id="progressText">{{ tr('尚未开始') }}</span>
                <span id="progressPercent">0%</span>
            </div>
            <div class="stats" id="liveStats">
                <span>{{ tr('成功：0') }}</span><span>{{ tr('失败：0') }}</span><span>{{ tr('剩余：0') }}</span>
            </div>
        </div>
        <div class="home-tool-panel" id="import-notes" hidden>
            <p class="muted">{{ tr('将 Notes 中的 Markdown 内容复制到下面。已存在的收藏会自动去重。') }}</p>
            <form action="/import-notes" method="post">
                {{ order_field(order) }}
                <textarea name="notes" placeholder="{{ tr('粘贴 Notes 中的 X 收藏链接...') }}" required></textarea>
                <button type="submit">{{ tr('导入收藏到本地') }}</button>
            </form>
        </div>
    </div>
</div>

{% if failed_bookmarks %}
<details class="panel fetch-failures" id="fetch-failures">
    <summary style="display:flex; justify-content:space-between; align-items:center; gap:10px; cursor:pointer; list-style:none;">
        <span style="font-size:18px; font-weight:650;">{{ tr('获取失败的帖子（{count}）').format(count=failed_bookmarks|length) }}</span>
        <span style="font-size:13px; color:var(--link); white-space:nowrap;">{{ tr('展开 / 收起 ▾') }}</span>
    </summary>
    <p class="muted">
        {{ tr('上一轮仅包含最近一次批量获取中仍然失败的帖子。已明确删除或封禁的帖子不再重试。') }}
    </p>
    <div class="fetch-controls">
        <button class="secondary" id="retry-last-fetch" type="button" onclick="startFetch('last')"
                {% if not metadata.last_failed %}hidden{% endif %}>{{ tr('重试上一轮失败项') }}（{{ metadata.last_failed }}）</button>
        <button class="secondary" id="retry-all-fetch" type="button" onclick="startFetch(true)"
                {% if not metadata.error %}hidden{% endif %}>{{ tr('重试全部失败项') }}（{{ metadata.error }}）</button>
    </div>
    {{ order_button('failed-bookmarks') }}
    <div id="failed-bookmarks">
    {% for item in failed_bookmarks %}
    <div style="padding:14px 0; border-bottom:1px solid var(--line);">
        <div style="font-weight:600; margin-bottom:6px;">Tweet ID：{{ item.tweet_id }}</div>
        <div class="muted" style="font-size:13px; margin-bottom:6px;">
            {{ tr('最近失败：') }}{% if item.metadata_failed_at %}<time datetime="{{ item.metadata_failed_at }}">{{ item.metadata_failed_at | local_datetime }}</time>{% else %}{{ tr('时间未记录') }}{% endif %}
        </div>
        <div style="font-size:13px; color:var(--amber); margin-bottom:8px; overflow-wrap:anywhere;">
            {{ tr('失败原因：') }}{{ tr(item.metadata_error | fetch_error) }}
        </div>
        <div style="display:flex; flex-wrap:wrap; gap:14px; align-items:center;">
            <a {{ x_post_attrs(item) }} style="color:var(--link); font-size:13px;">{{ tr('打开原帖 ↗') }}</a>
            {{ x_post_web_fallback(item) }}
            <form action="/retry-one" method="post" style="margin:0;">
                {{ order_field(order) }}
                <input type="hidden" name="tweet_id" value="{{ item.tweet_id }}">
                <button type="submit" style="margin:0; padding:7px 13px; font-size:12px;">{{ tr('重试这条') }}</button>
            </form>
        </div>
    </div>
    {% endfor %}
    </div>

    <div style="display:flex; justify-content:flex-end; padding-top:14px;">
        <button type="button"
                onclick="const d=this.closest('details'); d.open=false; d.scrollIntoView({behavior:'smooth', block:'start'});"
                style="margin:0; background:var(--soft-blue); color:var(--link); border:1px solid var(--blue-border);">
            {{ tr('收起失败列表 ↑') }}
        </button>
    </div>
</details>
{% endif %}
<div class="panel" id="my-bookmarks">
    <div class="bookmark-heading">
        <h2>{{ tr('我的收藏') }}</h2>
        <span id="visible-bookmark-count">{{ result_count }} {{ unit(result_count, '条显示结果') }}</span>
    </div>
    {% if category_message %}<div class="notice" role="status">{{ tr(category_message) }}</div>{% endif %}
    <div class="notice" id="delete-job" data-status-url="{{ url_for('delete_bookmarks_status') }}"
         data-start-url="{{ url_for('start_delete_bookmarks') }}" data-csrf="{{ csrf_token }}" hidden>
        <div id="delete-job-status" role="status"></div>
        <div id="delete-job-error" hidden></div>
    </div>
    {% if unbookmark_failures or last_unbookmark_retry_ids %}
    <details class="panel unbookmark-failures" id="unbookmark-failures"
             data-start-url="{{ url_for('start_delete_bookmarks') }}" data-csrf="{{ csrf_token }}">
        <summary style="display:flex; justify-content:space-between; align-items:center; gap:10px; cursor:pointer; list-style:none;">
            <span style="font-size:18px; font-weight:650;">{{ tr('取消收藏失败记录（{count}）').format(count=unbookmark_failures|length) }}</span>
            <span style="font-size:13px; color:var(--link); white-space:nowrap;">{{ tr('展开 / 收起 ▾') }}</span>
        </summary>
        <p class="muted">
            {{ tr('这里列出仍留在本地、最近一次取消失败或结果待核对的帖子。上一轮重试会包含最近一次取消收藏中尚未完成的帖子。') }}
        </p>
        <div class="fetch-controls">
            <button class="secondary" id="retry-last-unbookmark" type="button"
                    {% if not last_unbookmark_retry_ids %}hidden{% endif %}>{{ tr('重试上一轮取消失败项') }}（{{ last_unbookmark_retry_ids|length }}）</button>
            <button class="secondary" id="retry-all-unbookmark" type="button"
                    {% if not unbookmark_failure_ids %}hidden{% endif %}>{{ tr('重试全部取消失败项') }}（{{ unbookmark_failure_ids|length }}）</button>
        </div>
        <script type="application/json" id="retry-last-unbookmark-ids">{{ last_unbookmark_retry_ids | tojson }}</script>
        <script type="application/json" id="retry-all-unbookmark-ids">{{ unbookmark_failure_ids | tojson }}</script>
        {% if last_unbookmark_pending %}
        <p class="muted">{{ tr('上一轮还有 {count} 条尚未处理。').format(count=last_unbookmark_pending) }}</p>
        {% endif %}
        <div id="unbookmark-failure-list">
        {% for item in unbookmark_failures %}
        <div class="unbookmark-failure-item">
            <div style="font-weight:600; margin-bottom:6px;">Tweet ID：{{ item.tweet_id }}{% if item.author_username %} · @{{ item.author_username }}{% endif %}</div>
            <div class="muted" style="font-size:13px; margin-bottom:6px;">
                {{ tr('最近失败：') }}{% if item.deleted_at %}<time datetime="{{ item.deleted_at }}">{{ item.deleted_at | sqlite_datetime }}</time>{% else %}{{ tr('时间未记录') }}{% endif %}
            </div>
            <div style="font-size:13px; color:var(--amber); margin-bottom:8px; overflow-wrap:anywhere;">
                {{ tr('失败原因：') }}{{ tr(item.x_sync_error or ('取消收藏结果待核对。再次提交将先读取 X 状态。' if item.x_sync_status != 'error' else '取消收藏失败')) }}
            </div>
            <a {{ x_post_attrs(item) }} style="color:var(--link); font-size:13px;">{{ tr('打开原帖 ↗') }}</a>
        </div>
        {% endfor %}
        </div>
    </details>
    {% endif %}
    <form class="search-form" action="/" method="get">
        {{ order_field(order) }}
        {% if selected_author %}<input type="hidden" name="author" value="{{ selected_author.key }}">{% endif %}
        {% if selected_category %}<input type="hidden" name="category" value="{{ selected_category }}">{% endif %}
        <input type="text" name="q" value="{{ query }}"
            placeholder="{{ tr('搜索正文、作者、用户名或 Tweet ID...') }}">
        <button type="submit">{{ tr('搜索') }}</button>
    </form>
    {{ category_navigation() }}
    {% if authors %}
    <form class="author-filter" action="/" method="get">
        {{ order_field(order) }}
        <input type="hidden" name="q" value="{{ query }}">
        {% if selected_category %}<input type="hidden" name="category" value="{{ selected_category }}">{% endif %}
        <label for="author-filter">{{ tr('博主') }}</label>
        <select name="author" id="author-filter">
            <option value="">{{ tr('全部博主') }}</option>
            {% for author in authors %}
            <option value="{{ author.key }}"{% if selected_author and selected_author.key == author.key %} selected{% endif %}>{{ author.label }} · {{ author.bookmarks|length }} {{ unit(author.bookmarks|length, '条') }}</option>
            {% endfor %}
        </select>
        <button type="submit">{{ tr('筛选') }}</button>
    </form>
    {% endif %}
    {% if selected_category == 'uncategorized' and metadata.missing %}
    <div class="fetch-controls" id="uncategorized-refetch">
        <button type="button" class="secondary missing-fetch-btn" onclick="startFetch('missing')">{{ tr('重新获取缺失信息') }}（{{ metadata.missing }}）</button>
        <span class="muted">{{ tr('先重试 FxTwitter，必要时用已登录的专用 Chrome 只读补全。失败时保留本地收藏和原帖链接。') }}</span>
    </div>
    {% endif %}
    <div class="bulk-tools" id="bulk-tools" data-author="{{ selected_author.label if selected_author else '' }}"
         data-category="{{ selected_category }}" data-url="{{ url_for('start_delete_bookmarks') }}" data-csrf="{{ csrf_token }}">
        {% if bookmarks %}
        <label><input id="select-all-bookmarks" type="checkbox"> {{ tr('全选筛选结果') }}</label>
        {% if categories %}
        <form id="move-bookmarks-form" class="category-form category-move" action="{{ url_for('move_bookmarks_to_category') }}" method="post">
            {{ category_view_fields() }}
            <input type="hidden" name="csrf_token" value="{{ csrf_token }}">
            <select name="destination" aria-label="{{ tr('批量移动到分类') }}" required>
                <option value="" selected disabled>{{ tr('选择目标分类') }}</option>
                {{ category_options(categories) }}
            </select>
            <button class="secondary" id="move-selected" type="submit" disabled>{{ tr('移动选中项') }}</button>
        </form>
        {% endif %}
        <button class="danger" id="bulk-delete" type="button" disabled>{{ tr('取消选中的收藏') }}</button>
        <button class="secondary" id="refetch-selected" type="button" disabled>{{ tr('重新获取信息') }}</button>
        {% endif %}
        <span id="bulk-status" role="status"></span>
        {{ order_link(url_for('index', q=query or none, author=selected_author.key if selected_author else none,
                             category=selected_category or none,
                             order=none if order else 'reverse', _anchor='my-bookmarks'), order) }}
    </div>
    {% if bookmarks %}
    <div class="grid" id="bookmark-grid">
        {% include 'bookmark_cards.html' %}
    </div>
    {% if pending_cards %}
    <script type="application/json" id="pending-cards">{{ pending_cards | tojson }}</script>
    <div style="text-align:center">
        <button type="button" class="secondary" id="load-cards"
                data-url="{{ url_for('bookmark_cards') }}" data-limit="{{ card_limit }}"
                data-query="{{ query }}" data-order="{{ order or '' }}"
                data-author="{{ selected_author.key if selected_author else '' }}">{{ tr('加载更多收藏') }}</button>
    </div>
    {% endif %}
    {% endif %}
    <p id="empty-bookmarks" class="muted"{% if bookmarks %} hidden{% endif %}>{{ tr('没有找到收藏。') }}</p>
</div>

{% include 'bookmark_dialog.html' %}
<script src="{{ url_for('static', filename='bookmark-bulk.js') }}"></script>
{% if not config.get("LOCAL_ORGANIZE") %}<script src="{{ url_for('static', filename='bookmark-sync.js') }}"></script>{% endif %}
<script>
let progressTimer = null;
let seenActiveTask = false;
let finishedRefreshDone = false;
async function postAction(url, data = {}) {
    const response = await fetch(url, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(data)
    });
    return await response.json();
}

async function startFetch(retry, tweetIds) {
    try {
        const payload = {retry};
        if (tweetIds) payload.tweet_ids = tweetIds;
        const result = await postAction("/start-fetch", payload);
        if (!result.ok) {
            await showBookmarkDialog(result.message || uiText("无法启动任务", "Could not start task"), false);
            return;
        }
        seenActiveTask = true;
        finishedRefreshDone = false;
        showHomeTool("fetch-details");
        await updateProgress();
    } catch (error) {
        await showBookmarkDialog(uiText("启动失败，请检查本地 Flask 服务是否正常运行。", "Could not start. Check the local Flask service."), false);
    }
}

async function pauseFetch() {
    await postAction("/pause-fetch");
    updateProgress();
}

async function resumeFetch() {
    await postAction("/resume-fetch");
    updateProgress();
}

function refreshAfterMetadata() {
    if (bookmarkFormSubmitting || bulkTools?.classList.contains("has-selection")) return;
    if (bookmarkDialogPending) {
        bookmarkDialog.addEventListener("close", () => setTimeout(refreshAfterMetadata, 0), {once: true});
    } else if (bulkActionRunning) {
        setTimeout(refreshAfterMetadata, 900);
    } else {
        location.reload();
    }
}

function openHomeHash() {
    const id = location.hash.slice(1);
    if (!id) return;
    const target = document.getElementById(id);
    if (!target) return;
    for (let node = target; node; node = node.parentElement) {
        if (node.tagName === "DETAILS") node.open = true;
    }
}
window.addEventListener("hashchange", openHomeHash);
openHomeHash();

async function updateProgress() {
    try {
        const response = await fetch("/fetch-progress");
        const state = await response.json();

        document.getElementById("progressFill").style.width = state.percent + "%";
        document.getElementById("progressPercent").textContent = state.percent + "%";
        document.getElementById("progressText").textContent = state.message;

        const stats = [
            [uiText("成功：", "Fetched: "), state.success],
            [uiText("失败：", "Failed: "), state.failed],
            [uiText("剩余：", "Remaining: "), state.remaining],
            [uiText("当前 ID：", "Current ID: "), state.current_id || uiText("无", "None")],
        ];
        document.getElementById("liveStats").replaceChildren(...stats.map(([label, value]) => {
            const span = document.createElement("span");
            span.textContent = label + value;
            return span;
        }));

        const active = state.status === "running" || state.status === "paused";
        if (active) {
            seenActiveTask = true;
            if (!progressTimer) progressTimer = setInterval(updateProgress, 900);
        }
        document.getElementById("startBtn").disabled = active;
        for (const [id, label, count] of [
            ["missingBtn", uiText("重新获取缺失信息", "Refetch missing details"), state.counts.missing],
            ["lastRetryBtn", uiText("重试上一轮失败项", "Retry last batch failures"), state.counts.last_failed],
            ["retryBtn", uiText("重试全部失败项", "Retry all failures"), state.counts.error],
            ["retry-last-fetch", uiText("重试上一轮失败项", "Retry last batch failures"), state.counts.last_failed],
            ["retry-all-fetch", uiText("重试全部失败项", "Retry all failures"), state.counts.error],
        ]) {
            const btn = document.getElementById(id);
            if (!btn) continue;
            btn.disabled = active;
            btn.hidden = !count;
            btn.textContent = label + " (" + count + ")";
        }
        const refetchSelected = document.getElementById("refetch-selected");
        if (refetchSelected) {
            refetchSelected.dataset.busy = active ? "1" : "";
            document.getElementById("bulk-tools")?.dispatchEvent(new Event("fetch-updated"));
        }
        document.querySelectorAll(".missing-fetch-btn").forEach(btn => {
            btn.disabled = active;
            btn.hidden = !state.counts.missing;
            btn.textContent = uiText("重新获取缺失信息", "Refetch missing details") + " (" + state.counts.missing + ")";
        });
        document.getElementById("pauseBtn").disabled = state.status !== "running";
        document.getElementById("resumeBtn").disabled = state.status !== "paused";

        if (["completed", "error", "idle"].includes(state.status)) {
            if (progressTimer) {
                clearInterval(progressTimer);
                progressTimer = null;
            }
            if ((state.status === "completed" || state.status === "error")
                && seenActiveTask && !finishedRefreshDone) {
                // 任务结束后刷新一次，让卡片和失败列表同步最新数据库内容。
                finishedRefreshDone = true;
                setTimeout(refreshAfterMetadata, 900);
            }
        }
    } catch (error) {
        document.getElementById("progressText").textContent = uiText("正在连接本地任务...", "Connecting to local tasks…");
    }
}

updateProgress();
const homeToolRow = document.querySelector(".home-tool-row");
function showHomeTool(toolId) {
    if (!homeToolRow) return;
    homeToolRow.querySelectorAll("[data-home-tool]").forEach(button => {
        const panel = document.getElementById(button.dataset.homeTool);
        const open = button.dataset.homeTool === toolId;
        button.setAttribute("aria-expanded", open ? "true" : "false");
        if (panel) panel.hidden = !open;
    });
}
if (homeToolRow) {
    homeToolRow.addEventListener("click", event => {
        const button = event.target.closest("[data-home-tool]");
        if (!button) return;
        showHomeTool(button.getAttribute("aria-expanded") === "true" ? "" : button.dataset.homeTool);
    });
    if (location.hash === "#import-notes") showHomeTool("import-notes");
    if (location.hash === "#sync") showHomeTool("sync");
    window.addEventListener("hashchange", () => {
        if (location.hash === "#sync") showHomeTool("sync");
        if (location.hash === "#import-notes") showHomeTool("import-notes");
    });
}
</script>
{% include 'cover_layout.html' %}
</body>
</html>
"""



TRASH_HTML = """
{% from 'post_text.html' import post_text -%}
{% from 'x_post_links.html' import x_post_attrs, x_post_web_fallback with context -%}
{% from 'list_order.html' import order_field, order_link -%}
<!DOCTYPE html>
<html lang="{{ 'en' if ui_language() == 'en' else 'zh-CN' }}">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{ tr('回收站 - X 收藏管理器') }}</title>
<link rel="stylesheet" href="{{ url_for('static', filename='bookmark-dialog.css') }}">
<style>
* { box-sizing: border-box; }
body {
    font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    max-width: 1180px;
    margin: 35px auto;
    padding: 18px;
    background: var(--page);
    color: var(--text);
}
.panel {
    background: var(--surface);
    padding: 25px;
    border-radius: 17px;
    box-shadow: 0 4px 24px #0000000d;
    margin-bottom: 20px;
}
h1 { margin-top: 0; }
.muted { color: var(--muted); line-height: 1.6; }
.back-link { color: var(--link); text-decoration: none; font-size: 14px; }
.grid {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    align-items: start;
    gap: 17px;
    margin-top: 20px;
}
.card {
    background: var(--surface);
    border: 1px solid var(--line);
    border-radius: 14px;
    overflow: hidden;
    min-width: 0;
}
.cover {
    width: 100%;
    height: auto;
    display: block;
    background: var(--line);
}
.no-cover {
    height: 110px;
    display: flex;
    align-items: center;
    justify-content: center;
    color: var(--quiet);
    background: var(--chip);
}
.card-body { padding: 15px; }
.author {
    display: flex;
    align-items: center;
    gap: 9px;
    margin-bottom: 12px;
    min-width: 0;
}
.avatar {
    width: 36px;
    height: 36px;
    border-radius: 50%;
    object-fit: cover;
    background: var(--line);
    flex-shrink: 0;
}
.author-info { min-width: 0; }
.author-name { font-size: 14px; font-weight: 650; overflow-wrap: anywhere; }
.username { font-size: 12px; color: var(--subtle); overflow-wrap: anywhere; }
.post-text {
    font-size: 14px;
    line-height: 1.65;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    display: -webkit-box;
    -webkit-line-clamp: 6;
    -webkit-box-orient: vertical;
    overflow: hidden;
    min-height: 60px;
}
.meta {
    margin-top: 13px;
    padding-top: 11px;
    border-top: 1px solid var(--line);
    font-size: 12px;
    color: var(--muted);
    line-height: 1.8;
    overflow-wrap: anywhere;
}
.status {
    display: inline-block;
    padding: 3px 9px;
    border-radius: 20px;
    background: var(--line);
    color: var(--text);
    font-size: 12px;
}
.status.synced { background: var(--green-bg); color: var(--green-text); }
.status.error { background: var(--orange-bg); color: var(--orange-text); }
.status.pending { background: var(--yellow-bg); color: var(--yellow-text); }
.status.restored { background: var(--blue-bg); color: var(--blue-text); }
.actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    margin-top: 13px;
}
.actions a { color: var(--link); text-decoration: none; font-size: 13px; }
button {
    background: var(--button);
    color: var(--button-text);
    border: 0;
    padding: 10px 16px;
    border-radius: 10px;
    font-size: 14px;
    line-height: 1.2;
    min-height: 40px;
    cursor: pointer;
}
button:hover { background: var(--hover); }
button:disabled { opacity: .45; cursor: not-allowed; }
.notice {
    padding: 13px;
    background: var(--notice);
    border-radius: 10px;
    margin: 15px 0;
    line-height: 1.6;
}
.error-text { color: var(--orange-text); font-size: 12px; overflow-wrap: anywhere; }
@media (max-width: 980px) {
    .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 600px) {
    body { margin: 10px auto; padding: 10px; }
    .panel { padding: 17px; }
    .grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    /* 手机端触控与布局优化 */
    body {
        margin: 8px auto;
        padding: 8px;
    }

    .panel {
        padding: 16px;
        border-radius: 14px;
    }

    .grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
        gap: 12px;
    }

    .card.landscape-cover { grid-column: 1 / -1; }

    button {
        min-height: 42px;
    }

    .topline {
        align-items: flex-start;
    }

    .card-footer {
        flex-wrap: wrap;
        justify-content: flex-start;
    }

    .card-footer form {
        margin-left: auto !important;
    }

    form[action="/"] {
        display: flex;
        align-items: stretch;
        gap: 8px;
    }

    form[action="/"] input[type="text"] {
        flex: 1;
        min-width: 0;
    }

    form[action="/"] button {
        margin: 0;
        flex-shrink: 0;
    }

}
</style>
{% include 'bookmark_theme_head.html' %}
</head>
<body>
{% include 'bookmark_theme_control.html' %}

<div class="panel">
    <h1>{{ tr('回收站') }}</h1>
    <p class="muted">
        {{ tr('这里保存已经处理过的收藏记录。你可以查看原帖和同步状态，\n        也可以将记录恢复到本地收藏库。') }}
    </p>
    <p class="muted">
        {{ tr('注意：恢复只会恢复本地记录，不会重新收藏 X。') }}
    </p>
    <a class="back-link" href="/">{{ tr('← 返回我的收藏') }}</a>
    {% if message %}
    <div class="notice">{{ tr(message) }}</div>
    {% endif %}
</div>

<div class="panel" id="trash-history">
    <h2>{{ tr('删除历史（{count}）').format(count=deleted_bookmarks|length) }}</h2>
    {{ order_link(url_for('trash_route', order=none if order else 'reverse', _anchor='trash-history'), order) }}

    {% if deleted_bookmarks %}
    <div class="grid">
        {% for item in deleted_bookmarks %}
        <article class="card">

            {% if item.article_cover_url or item.thumbnail_url %}
            <a {{ x_post_attrs(item) }}>
                <img class="cover" src="{{ (item.article_cover_url or item.thumbnail_url) | local_image }}"
                     alt="{{ tr('Post 封面') }}" loading="lazy">
            </a>
            {% else %}
            <div class="no-cover">{{ tr('没有封面图片') }}</div>
            {% endif %}

            <div class="card-body">
                <div class="author">
                    {% set profile = x_profile_url(item) %}
                    {% if profile %}<a class="author-avatar-link" href="{{ profile }}" target="_blank" rel="noopener noreferrer" aria-label="{{ tr('打开 X 主页') }}">{% endif %}
                    {% if item.author_avatar %}
                    <img class="avatar" src="{{ item.author_avatar | local_image }}"
                         alt="{{ tr('作者头像') }}" loading="lazy">
                    {% else %}
                    <div class="avatar"></div>
                    {% endif %}
                    {% if profile %}</a>{% endif %}

                    <div class="author-info">
                        <div class="author-name">
                            {{ item.author_name or tr('未知作者') }}
                        </div>
                        <div class="username">
                            {% if item.author_username %}
                                @{{ item.author_username }}
                            {% else %}
                                {{ tr('作者信息尚未获取') }}
                            {% endif %}
                        </div>
                    </div>
                </div>

                {% if item.article_title %}
                <div class="article-title">
                    <strong>{{ item.article_title }}</strong>
                </div>
                {% endif %}
                {{ post_text(item, tr("尚未获取 Post 正文。")) }}

                <div class="meta">
                    <div>Tweet ID：{{ item.tweet_id }}</div>
                    <div>{{ tr('删除时间：') }}{{ item.deleted_at or tr('未知') }}</div>
                    <div>
                        {{ tr('同步状态：') }}
                        {% if item.x_sync_status == 'synced' %}
                            <span class="status synced">{{ tr('已同步取消 X 收藏') }}</span>
                        {% elif item.x_sync_status == 'local_unavailable' %}
                            <span class="status">{{ tr('仅本地移除 · 原帖不可用、已删除或作者已封禁') }}</span>
                        {% elif item.x_sync_status == 'removed_on_x' %}
                            <span class="status synced">{{ tr('已在 X 取消收藏') }}</span>
                        {% elif item.x_sync_status == 'unknown' %}
                            <span class="status pending">{{ tr('待核对') }}</span>
                        {% elif item.x_sync_status == 'error' %}
                            <span class="status error">{{ tr('取消收藏失败') }}</span>
                        {% elif item.x_sync_status == 'pending' %}
                            <span class="status pending">{{ tr('处理中断 / 待确认') }}</span>
                        {% elif item.x_sync_status == 'restored' %}
                            <span class="status restored">{{ tr('已恢复到本地') }}</span>
                        {% else %}
                            <span class="status">{{ item.x_sync_status or tr('未知') }}</span>
                        {% endif %}
                    </div>

                    {% if item.x_sync_error %}
                    <div class="error-text">
                        {{ tr('错误信息：') }}{{ tr(item.x_sync_error) }}
                    </div>
                    {% endif %}
                </div>

                <div class="actions">
                    <a {{ x_post_attrs(item) }}>
                        {{ tr('在 X 查看原帖 ↗') }}
                    </a>
                    {{ x_post_web_fallback(item) }}

                    {% if item.x_sync_status != 'restored' %}
                    <form action="/restore-bookmark" method="post"
                          style="margin:0;"
                          data-confirm="{{ tr('确定将这条记录恢复到本地收藏库吗？') }}">
                        {{ order_field(order) }}
                        <input type="hidden" name="tweet_id"
                               value="{{ item.tweet_id }}">
                        <input type="hidden" name="csrf_token"
                               value="{{ csrf_token }}">
                        <button type="submit" disabled>{{ tr('恢复到本地') }}</button>
                    </form>
                    {% else %}
                    <span class="status restored">{{ tr('已在本地收藏库') }}</span>
                    {% endif %}
                </div>
            </div>
        </article>
        {% endfor %}
    </div>
    {% else %}
    <p class="muted">{{ tr('回收站还是空的。') }}</p>
    {% endif %}
</div>

{% include 'bookmark_dialog.html' %}
{% include 'cover_layout.html' %}
</body>
</html>
"""


def get_csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def bookmark_author_groups(bookmarks):
    ids_by_username = defaultdict(set)
    for item in bookmarks:
        username = (item.get("author_username") or "").strip().lower()
        if username and item.get("author_id"):
            ids_by_username[username].add(item["author_id"])

    groups = {}
    for item in bookmarks:
        username = (item.get("author_username") or "").strip()
        normalized = username.lower()
        author_id = item.get("author_id")
        known_ids = ids_by_username.get(normalized, ())
        if not author_id and len(known_ids) == 1:
            author_id = next(iter(known_ids))
        if author_id:
            key = f"id:{author_id}"
        elif username and not known_ids:
            key = f"username:{normalized}"
        else:
            continue

        group = groups.setdefault(key, {
            "key": key, "name": "", "username": "", "bookmarks": [],
        })
        if not group["name"]:
            group["name"] = (item.get("author_name") or "").strip()
        if not group["username"]:
            group["username"] = username
        group["bookmarks"].append(item)

    for group in groups.values():
        identifier = group["key"].split(":", 1)[1]
        group["label"] = group["name"] or group["username"] or tr("作者 {id}").format(id=identifier)
    label_counts = Counter(group["label"].casefold() for group in groups.values())
    for group in groups.values():
        if label_counts[group["label"].casefold()] > 1:
            username = group["username"]
            distinct_username = (
                username and username.casefold() != group["label"].casefold()
                and len(ids_by_username.get(username.lower(), ())) <= 1
            )
            detail = username if distinct_username else f'ID {group["key"].split(":", 1)[1]}'
            group["label"] = f'{group["label"]}（{detail}）'
    return groups


def oauth_status():
    try:
        tokens = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        return None
    try:
        expires_at = tokens.get("expires_at")
        if expires_at is None:
            # Older token files recorded only a lifetime in seconds.
            expires_at = TOKEN_FILE.stat().st_mtime + int(tokens["expires_in"])
        return "active" if time.time() < float(expires_at) else "expired"
    except (KeyError, OSError, TypeError, ValueError, OverflowError):
        return "unknown"


@app.template_filter("local_datetime")
def format_local_datetime(value):
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


@app.template_filter("sqlite_datetime")
def format_sqlite_datetime(value):
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M:%S %z")


@app.template_filter("local_image")
def local_image(url):
    name = cached_image_name(url)
    return url_for("bookmark_image", name=name) if name else url


@app.template_global()
def x_profile_url(item):
    handle = (item.get("author_username") or item.get("username") or "").strip().removeprefix("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", handle):
        post = re.match(r"https?://(?:(?:www|mobile)\.)?(?:x\.com|twitter\.com)/([A-Za-z0-9_]{1,15})/status/([0-9]+)(?:[/?#]|$)",
                        item.get("url") or "", re.I)
        handle = post[1] if post and post[2] == str(item.get("tweet_id")) else ""
    if handle and handle.lower() != "i":
        return "https://x.com/" + handle
    uid = str(item.get("author_id") or item.get("user_id") or "")
    return "https://x.com/intent/user?user_id=" + uid if re.fullmatch("[0-9]{1,20}", uid) else ""


@app.template_global()
def x_post_web_url(item):
    tweet_id = str(item["tweet_id"])
    if not re.fullmatch(r"[0-9]+", tweet_id):
        return "#"

    username = (item.get("author_username") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_]{1,15}", username):
        original = re.match(
            r"https?://(?:(?:www|mobile)\.)?(?:x\.com|twitter\.com)"
            r"/([A-Za-z0-9_]{1,15})/status/([0-9]+)(?:[/?#]|$)",
            item.get("url") or "",
            re.IGNORECASE,
        )
        username = original[1] if original and original[2] == tweet_id else ""
    path = f"{username}/status" if username and username.lower() != "i" else "i/web/status"
    return f"https://x.com/{path}/{tweet_id}"


@app.get("/bookmark-media/<name>")
def bookmark_image(name):
    stem, dot, suffix = name.partition(".")
    if not re.fullmatch(r"[0-9a-f]{64}", stem) or dot + suffix not in IMAGE_SUFFIXES.values():
        abort(404)
    response = send_from_directory(media_directory(), name, max_age=86400)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.cache_control.private = True
    response.cache_control.public = False
    return response


def list_order(values):
    return "reverse" if values.get("order") == "reverse" else None


CARD_BATCH = 48


@app.post("/bookmark-cards")
def bookmark_cards():
    # The client supplies a bounded slice of the original filtered order.
    # New sync results must never shift the selection during a bulk action.
    if not form_csrf_valid():
        abort(400)
    ids = request.form.getlist("tweet_id")
    if not 1 <= len(ids) <= CARD_BATCH or not all(i.isascii() and i.isdigit() for i in ids):
        abort(400)
    cards = database.get_bookmark_batch(list(dict.fromkeys(ids)))
    categories = get_bookmark_categories()
    groups = bookmark_author_groups(cards)
    author = request.form.get("author")
    return render_template(
        "bookmark_cards.html", bookmarks=cards, order=list_order(request.form),
        query=request.form.get("q", ""), selected_author={"key": author} if author else None,
        selected_category=request.form.get("category", ""), categories=categories,
        category_names={folder["id"]: folder["name"] for folder in categories},
        author_by_post={item["tweet_id"]: group for group in groups.values() for item in group["bookmarks"]},
        content_type_names=CONTENT_TYPE_NAMES, following_ids=following.following_ids(),
        csrf_token=get_csrf_token(),
    )


def render_home(message="", query="", author="", category="", category_message="", manage_categories=False,
               preview=None, confirmation=None, sync_message="", sync_open=False):
    all_bookmarks = get_all_bookmarks()
    groups = bookmark_author_groups(all_bookmarks)
    authors = sorted(groups.values(), key=lambda group: (-len(group["bookmarks"]), group["label"].casefold()))
    selected_author = groups.get(author)
    visible_bookmarks = selected_author["bookmarks"] if selected_author else all_bookmarks
    categories = get_bookmark_categories()
    category_names = {folder["id"]: folder["name"] for folder in categories}
    category_counts = Counter(item["category_id"] for item in all_bookmarks)
    if category == "uncategorized":
        visible_bookmarks = [item for item in visible_bookmarks if item["category_id"] is None]
    else:
        selected_id = parse_category_id(category)
        if selected_id in category_names:
            visible_bookmarks = [item for item in visible_bookmarks if item["category_id"] == selected_id]
        else:
            category = ""
    failed_bookmarks = sorted(
        (item for item in all_bookmarks if item["metadata_status"] == "error" and not database.skip_reason(item)),
        key=lambda item: item["metadata_failed_at"] or "",
        reverse=True,
    )
    unbookmark_failures = get_unbookmark_failures()
    last_unbookmark_retry_ids = get_last_unbookmark_retry_ids()
    failed_ids = {item["tweet_id"] for item in unbookmark_failures}
    last_unbookmark_pending = sum(1 for tweet_id in last_unbookmark_retry_ids if tweet_id not in failed_ids)

    if query:
        q = query.lower().strip()
        visible_bookmarks = [
            item for item in visible_bookmarks
            if q in (item.get("tweet_id") or "").lower()
            or q in (item.get("url") or "").lower()
            or q in (item.get("text") or "").lower()
            or q in (item.get("author_name") or "").lower()
            or q in (item.get("author_username") or "").lower()
        ]

    order = list_order(request.values)
    if order:
        visible_bookmarks = visible_bookmarks[::-1]
    return render_template_string(
        HTML,
        count=len(all_bookmarks),
        bookmarks=visible_bookmarks[:CARD_BATCH],
        result_count=len(visible_bookmarks),
        card_limit=CARD_BATCH,
        pending_cards=[item["tweet_id"] for item in visible_bookmarks[CARD_BATCH:]],
        order=order,
        authors=authors,
        following_ids=following.following_ids(),
        following_groups=following.get_groups(),
        author_by_post={item["tweet_id"]: group for group in authors for item in group["bookmarks"]},
        content_type_names=CONTENT_TYPE_NAMES,
        selected_author=selected_author,
        categories=categories,
        category_names=category_names,
        category_counts=category_counts,
        selected_category=category,
        category_message=category_message,
        manage_categories=manage_categories,
        message=message,
        query=query,
        metadata=get_metadata_counts(),
        failed_bookmarks=failed_bookmarks,
        unbookmark_failures=unbookmark_failures,
        unbookmark_failure_ids=[item["tweet_id"] for item in unbookmark_failures],
        last_unbookmark_retry_ids=last_unbookmark_retry_ids,
        last_unbookmark_pending=last_unbookmark_pending,
        x_oauth_status=oauth_status(),
        phone_access=lan_details(LAN_ACCESS_PASSWORD, lan_password_required, tailscale_password_required),
        csrf_token=get_csrf_token(),
        preview=preview,
        confirmation=confirmation,
        sync_message=sync_message,
        sync_open=sync_open or bool(preview),
        sync_state=localized_state(get_sync_state()),
    )


@app.route("/")
def index():
    return render_home(
        message=request.args.get("message", ""),
        query=request.args.get("q", ""),
        author=request.args.get("author", ""),
        category=request.args.get("category", ""),
        category_message=request.args.get("category_message", ""),
        manage_categories=request.args.get("manage_categories") == "1",
    )


@app.post("/settings/lan-password")
def update_lan_password_requirement():
    if not LAN_ACCESS_PASSWORD or not is_local_request():
        abort(403)
    if not form_csrf_valid():
        abort(400)

    require_password = request.form.get("require_password")
    if require_password not in {"0", "1"}:
        abort(400)
    set_lan_password_required(require_password == "1")
    return redirect(url_for("index", phone_access=1, _anchor="phone-access"), code=303)


@app.post("/settings/tailscale-password")
def update_tailscale_password_requirement():
    if not LAN_ACCESS_PASSWORD or not is_local_request():
        abort(403)
    if not form_csrf_valid():
        abort(400)

    require_password = request.form.get("require_password")
    if require_password not in {"0", "1"}:
        abort(400)
    set_tailscale_password_required(require_password == "1")
    return redirect(url_for("index", phone_access=1, _anchor="phone-access"), code=303)


def parse_category_id(value):
    return int(value) if re.fullmatch(r"[1-9][0-9]{0,17}", value) else None


def category_redirect(message, *, manage=False):
    return redirect(url_for(
        "index", q=request.form.get("q") or None, author=request.form.get("author") or None,
        category=request.form.get("category") or None, category_message=message,
        manage_categories=1 if manage else None, order=list_order(request.form), _anchor="my-bookmarks",
    ), code=303)


@app.post("/categories")
def manage_bookmark_categories():
    if not form_csrf_valid():
        return category_redirect("请求验证失败，请刷新页面后重试。", manage=True)
    action = request.form.get("action")
    category_id = parse_category_id(request.form.get("category_id", ""))
    if action == "delete":
        removed = category_id is not None and delete_bookmark_category(category_id)
        message = "分类已删除，其中的收藏已移到「未分类」。" if removed else "找不到这个分类。"
        return category_redirect(message, manage=True)
    if action not in {"create", "rename"}:
        return category_redirect("无法识别分类操作。", manage=True)

    name = request.form.get("name", "").strip()
    if not 1 <= len(name) <= 80 or any(ord(character) < 32 for character in name):
        return category_redirect("请输入 1 至 80 个字符的分类名称。", manage=True)
    if name in {"全部", "未分类"}:
        return category_redirect("请选择其他分类名称。", manage=True)
    try:
        if action == "create":
            create_bookmark_category(name)
            message = tr("已新建分类「{name}」。").format(name=name)
        elif category_id is not None and rename_bookmark_category(category_id, name):
            message = tr("分类已改名为「{name}」。").format(name=name)
        else:
            message = "找不到这个分类。"
    except sqlite3.IntegrityError:
        message = "这个分类名称已存在。"
    return category_redirect(message, manage=True)


@app.post("/categories/move")
def move_bookmarks_to_category():
    wants_json = request.accept_mimetypes.best_match(["text/html", "application/json"]) == "application/json"

    def respond(message, status=200, **data):
        if wants_json:
            return jsonify(message=tr(message), **data), status
        return category_redirect(message)

    if not form_csrf_valid():
        return respond("请求验证失败，请刷新页面后重试。", 400)
    destination = request.form.get("destination", "")
    category_id = parse_category_id(destination)
    if category_id is None and destination != "uncategorized":
        return respond("请选择目标分类。", 400)
    tweet_ids = dict.fromkeys(request.form.getlist("tweet_id"))
    if not tweet_ids or not all(tweet_id.isascii() and tweet_id.isdigit() for tweet_id in tweet_ids):
        return respond("请选择要移动的收藏。", 400)
    moved = assign_bookmark_category(tweet_ids, category_id)
    if moved is None:
        return respond("目标分类已不存在，请重新选择。", 404)
    message = tr("已移动 {count} 条收藏。").format(count=len(moved)) if moved else "没有需要移动的收藏。"
    if not wants_json:
        return category_redirect(message)
    counts = {"uncategorized" if key is None else str(key): count
              for key, count in get_bookmark_category_counts().items()}
    return respond(message, moved_ids=moved, category_counts=counts)


sync_lock = threading.Lock()
sync_defaults = {
    "status": "idle",
    "message": "尚未同步。",
    "total": 0,
    "added": 0,
    "capture_status": None,
    "removed": 0,
    "reconcile_message": "",
    "reason": None,
    "stop_reason": None,
}
sync_state = sync_defaults.copy()


def get_sync_state():
    with sync_lock:
        return dict(sync_state)


def update_sync_state(**fields):
    with sync_lock:
        sync_state.update(fields)


def reconcile_removed_bookmarks(report, tracked, cdp_url):
    if report["status"] not in {"complete", "probable_end"}:
        return 0, "本轮未核对到收藏列表末尾，已保留本地旧收藏。"
    account = report.get("account")
    if not account:
        return 0, "本轮无法确认采集使用的 X 账号，已保留本地旧收藏。"

    observed = report.get("x_bookmark_order", report["unique_tweet_ids"])
    observed_ids = set(observed)
    owners = {item["x_bookmark_account"] for item in tracked.values() if item["x_bookmark_account"]}
    # Legacy ranks lack an account. Require continuity with the previous list
    # before treating a legacy bookmark as a candidate for this account.
    legacy_matches = owners <= {account} and has_sync_overlap(
        [tweet_id for tweet_id in observed if tweet_id in tracked],
        [tweet_id for tweet_id in tracked if tweet_id in observed_ids],
    )
    candidates = {
        tweet_id: item["author_username"]
        for tweet_id, item in tracked.items()
        if (tweet_id not in observed_ids or item["x_post_unavailable_reason"]) and (
            item["x_bookmark_account"] == account
            or (item["x_bookmark_account"] is None and legacy_matches)
        )
    }
    unmatched_legacy = sum(
        item["x_bookmark_account"] is None and tweet_id not in observed_ids
        for tweet_id, item in tracked.items()
    ) if not legacy_matches else 0
    legacy_message = StatusMessage('另有 {count} 条旧记录无法确认所属账号，已保留。', count=unmatched_legacy) if unmatched_legacy else ""
    if not candidates:
        return 0, legacy_message or "未发现需要复查的 X 收藏。"

    removed = still_bookmarked = unavailable = visible = 0
    interruption = ""
    update_sync_state(message=StatusMessage('正在逐条核对 {count} 条缺失或标为不可用的收藏。', count=len(candidates)))
    with closing(verify_bookmark_states(candidates, account, cdp_url=cdp_url)) as results:
        try:
            for index, (tweet_id, bookmarked) in enumerate(results, start=1):
                if shutdown_requested.is_set():
                    break
                if bookmarked is True or bookmarked is False:
                    if tracked[tweet_id]["x_post_unavailable_reason"]:
                        set_x_post_unavailable_reason(tweet_id, None)
                    if bookmarked is True:
                        still_bookmarked += 1
                    elif tweet_id in observed_ids:
                        visible += 1
                    else:
                        removed += archive_removed_x_bookmark(tweet_id, account, allow_legacy=legacy_matches)
                elif bookmarked in POST_UNAVAILABLE_STATES:
                    unavailable += set_x_post_unavailable_reason(tweet_id, bookmarked)
                update_sync_state(
                    message=StatusMessage('核对收藏 {index} / {total}，已移入回收站 {removed} 条。', index=index, total=len(candidates), removed=removed),
                    removed=removed,
                )
        except XWebError as exc:
            interruption = str(exc)

    unsettled = len(candidates) - removed - still_bookmarked - unavailable - visible
    unavailable_message = StatusMessage('原帖不可用，已保留本地收藏 {count} 条，', count=unavailable) if unavailable else ""
    visible_message = StatusMessage('恢复可见并保留 {count} 条，', count=visible) if visible else ""
    return removed, StatusMessage(
        "已移入回收站 {removed} 条，X 上仍收藏 {kept} 条，{unavailable}{visible}未能确认而保留 {unknown} 条。{error}{legacy}",
        removed=removed, kept=still_bookmarked, unavailable=unavailable_message, visible=visible_message,
        unknown=unsettled, error=interruption, legacy=legacy_message,
    )


def sync_worker(mode):
    try:
        # A bookmark removed locally during capture should not be added back by this run.
        existing = get_bookmark_ids()
        tracked = get_tracked_x_bookmarks() if mode == "full" else {}
        cdp_url = os.getenv("X_BOOKMARK_CDP_URL")
        owner = database.library_account()
        previous_head = get_x_bookmark_sync_head() if owner and mode == "incremental" else []
        phase = "正在查找新增收藏，已读取 {count} 条收藏。" if previous_head else "正在全量读取，已读取 {count} 条收藏。"

        def update_progress(_scrolls, observed):
            if shutdown_requested.is_set():
                return False
            update_sync_state(message=StatusMessage(phase, count=observed))

        def verify_tail():
            nonlocal phase
            if shutdown_requested.is_set():
                return False
            phase = "正在重新打开收藏页，核对尾部，已读取 {count} 条收藏。"
            update_sync_state(message="正在重新打开收藏页，核对尾部…")

        report = collect_report(
            cdp_url=cdp_url,
            on_progress=update_progress,
            previous_head=previous_head,
            on_verify=verify_tail, expected_account=owner,
        )
        tweet_ids = report["unique_tweet_ids"]
        coverage = report["status"]
        limited = report["stop_reason"] == "direct_rate_limited"
        if report["stop_reason"] == "account_changed":
            update_sync_state(status="error", message="采集期间 X 账号已切换，请确认账号后重新同步。")
            return
        account = report.get("account")
        if report["stop_reason"] == "account_mismatch" or (owner and account and account != owner):
            raise database.SyncAccountError("X 账号与收藏库不匹配，请在专用 Chrome 中切回原账号。")
        if not tweet_ids and coverage != "complete":
            update_sync_state(
                status="error",
                reason=report["reason"],
                message="X 暂时限制了收藏读取，请稍后再同步。" if limited else (
                    report["capture_error"] or "未读取到可同步的收藏，请检查专用 Chrome 中的 X 收藏页。"
                ),
            )
            return

        if not account:
            raise database.SyncAccountError("无法确认 X 账号，未写入收藏。请在专用 Chrome 中登录后重试。")
        sync_head = report["sync_head"] if coverage in {"complete", "probable_end", "incremental"} else None
        new_ids = [tweet_id for tweet_id in tweet_ids if tweet_id not in existing]
        added = import_remote_bookmarks(
            new_ids,
            x_order=report.get("x_bookmark_order", tweet_ids),
            observed_at=bookmark_order_timestamp(report),
            sync_head=sync_head,
            account=report.get("account"),
        )
        if added:
            with fetch_lock:
                queued_sync_metadata.update(new_ids)
                start_queued_metadata()
        removed, reconcile_message = 0, ""
        if mode == "full" and not shutdown_requested.is_set():
            removed, reconcile_message = reconcile_removed_bookmarks(report, tracked, cdp_url)
        update_sync_state(
            status="completed",
            message={
                "complete": "全量同步完成，已确认 X 的末页。",
                "probable_end": "同步完成。两次采集在同一处结束，疑似已到末尾。",
                "incremental": "增量同步完成，已与上次的收藏顺序接上。",
                "incomplete": "X 暂时限制了收藏读取，已保存读到的收藏。" if limited else "本轮同步结束，已保存读到的收藏。",
            }[coverage],
            total=len(tweet_ids),
            added=added,
            removed=removed,
            reconcile_message=reconcile_message,
            capture_status=coverage,
            reason=report["reason"],
            stop_reason=report["stop_reason"],
        )
    except (CaptureBusy, database.SyncAccountError) as exc:
        update_sync_state(status="error", message=str(exc))
    except Exception:
        app.logger.exception("同步 X 收藏失败")
        update_sync_state(status="error", message="同步失败，请稍后重试。")


def form_csrf_valid():
    submitted = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    return bool(expected) and secrets.compare_digest(
        submitted.encode("utf-8"), expected.encode("utf-8")
    )


def following_filters(values):
    filters = {key: values[key] for key in ("q", "scope", "group", "review", "change", "account")
               if values.get(key)}
    if order := list_order(values):
        filters["order"] = order
    return filters


def render_following(preview=None, message="", status=200, fragment=False):
    filters = following_filters(request.values)
    accounts, groups, latest = following.accounts_and_groups()
    authors = bookmark_author_groups(get_all_bookmarks())
    query = filters.get("q", "").strip().removeprefix("@").casefold()
    group_id = parse_category_id(filters.get("group", ""))
    selection = []
    for item in accounts.values():
        user_id = item["user_id"]
        if (filters.get("account") and filters["account"] != user_id
                or filters.get("scope") != "all" and not item["listed"]
                or group_id and group_id not in item["groups"]
                or filters.get("review") and filters["review"] != item["review"]
                or filters.get("change") and (not latest or item["changed_import"] != latest["id"]
                                              or item["change_kind"] != filters["change"])):
            continue
        author = authors.get(f"id:{user_id}")
        item["username"] = item["username"] or (author["username"] if author else "")
        item["label"] = item["display_name"] or (author["name"] if author else "") or (
            f'@{item["username"]}' if item["username"] else tr("X 用户 {user_id}").format(user_id=user_id)
        )
        if query and not any(query in item[key].casefold() for key in ("label", "username", "bio", "note", "user_id")):
            continue
        item["bookmark_count"] = len(author["bookmarks"]) if author else 0
        item["avatar"] = next((post["author_avatar"] for post in author["bookmarks"] if post["author_avatar"]), "") if author else ""
        selection.append(item)
    selection.sort(
        key=lambda item: (-item["bookmark_count"], item["label"].casefold(), item["user_id"]),
        reverse=bool(filters.get("order")),
    )
    page_size = 40
    pages = max(1, (len(selection) + page_size - 1) // page_size)
    page = min(pages, max(1, request.args.get("page", 1, type=int)))
    page_accounts = selection[(page - 1) * page_size: page * page_size]
    for item in page_accounts:
        avatar = cached_image_name(item["avatar"])
        item["avatar"] = url_for("bookmark_image", name=avatar) if avatar else ""
        author = authors.get(f'id:{item["user_id"]}')
        item["recent_posts"] = author["bookmarks"][:3] if author else []
    next_url = url_for("following_home", **filters, page=page + 1) if page < pages else ""
    order_url = url_for("following_home", **{**filters, "order": None if "order" in filters else "reverse"},
                        _anchor="accounts")
    return render_template(
        "following_cards.html" if fragment else "following.html",
        preview=preview, message=message or request.args.get("message", ""),
        accounts=page_accounts, matches=len(selection),
        listed=sum(item["listed"] for item in accounts.values()), groups=groups, latest=latest,
        filters=filters, next_url=next_url, order_url=order_url, reviews=following.REVIEWS, changes=following.CHANGES,
        csrf_token=get_csrf_token(),
    ), status


@app.get("/following")
def following_home():
    return render_following(fragment=request.args.get("fragment") == "1")


@app.post("/following/preview")
def following_preview():
    request.max_content_length = following.MAX_IMPORT_BYTES + 128 * 1024
    if not form_csrf_valid():
        abort(400)
    try:
        files = [file for file in request.files.getlist("following_file") if file.filename]
        payload = following.read_following_files(files)
        token, counts = following.stage_import(payload, session.get("following_preview"))
    except following.ImportError as exc:
        return render_following(message=str(exc), status=400)
    session["following_preview"] = token
    return render_following(preview={
        "token": token, "counts": counts, "total": len(payload["accounts"]),
        "duplicates": payload["duplicates"],
    })


@app.post("/following/import")
def following_import():
    if not form_csrf_valid():
        abort(400)
    token = request.form.get("token")
    if not token or token != session.get("following_preview"):
        return render_following(message="请重新预览关注文件。", status=400)
    try:
        following.confirm_import(token)
    except following.ImportError as exc:
        return render_following(message=str(exc), status=400)
    session.pop("following_preview", None)
    return redirect(url_for("following_home", order=list_order(request.form),
                            message="已用新文件更新当前关注清单。"), code=303)


@app.post("/following/groups")
def following_group_action():
    if not form_csrf_valid():
        abort(400)
    name = request.form.get("name", "").strip()
    action = request.form.get("action")
    group_id = parse_category_id(request.form.get("group_id", ""))
    if action not in {"create", "rename", "delete"} or (action != "create" and not group_id):
        abort(400)
    if action != "delete" and not 1 <= len(name) <= 80:
        abort(400)
    try:
        if action == "create":
            following.create_group(name)
            message = "已新建分组。"
        elif following.update_group(group_id, None if action == "delete" else name):
            message = "已保存分组。"
        else:
            message = "分组已不存在，或仍有 List 操作正在执行。"
    except sqlite3.IntegrityError:
        message = "这个分组名称已经存在。"
    return redirect(url_for("index", following_group_message=message, order=list_order(request.form),
                            _anchor="following-groups"), code=303)


@app.post("/following/edit")
def following_edit():
    if not form_csrf_valid():
        abort(400)
    ids = list(dict.fromkeys(request.form.getlist("user_id")))
    action = request.form.get("action")
    review = request.form.get("account_review" if action == "notes" else "batch_review")
    note = request.form.get("note", "").strip()
    group_id = parse_category_id(request.form.get("group_id", ""))
    if any(not following.USER_ID.fullmatch(value) for value in ids):
        abort(400)
    filters = following_filters(request.form)
    if not ids:
        return redirect(url_for("following_home", **filters, message="请先勾选博主。", _anchor="accounts"), code=303)
    if action not in {"add", "remove", "review", "notes"} or (
        action in {"review", "notes"} and review not in following.REVIEWS
    ) or (action in {"add", "remove"} and not group_id) or (
        action == "notes" and (len(ids) != 1 or len(note) > 2000)
    ):
        abort(400)
    saved, queued = following.edit_accounts(
        ids, action, group_id=group_id, review=review, note=note,
        sync_change=x_list_sync.queue_change if LIST_SYNC_ENABLED else None,
    )
    if queued:
        start_x_list_worker()
        message = "分组已保存，正在后台同步到 X List。"
    elif saved and action in {"add", "remove"} and len(ids) > 1:
        message = "批量分组已保存到本地。"
    else:
        message = "已保存。" if saved else "请选择有效的分组。"
    return redirect(url_for("following_home", **filters, message=message, _anchor="accounts"), code=303)


list_worker_lock = threading.Lock()
list_worker_active = False


def x_lists_client():
    return x_list_sync.XListsClient(x_list_sync.access_token(LIST_TOKEN_FILE, CLIENT_ID, TOKEN_URL))


def run_x_list_worker():
    global list_worker_active
    if not LIST_SYNC_ENABLED:
        return
    while True:
        with list_worker_lock:
            try:
                job = x_list_sync.claim()
            except sqlite3.Error:
                app.logger.exception("无法读取 X List 同步任务")
                job = None
            if job is None:
                list_worker_active = False
                return
        managed, error = bool(job["managed"]), ""
        try:
            if job["action"] != "remove" or (job["managed"] and job["sync_removals"]):
                managed = x_lists_client().apply(job)
        except x_list_sync.ListSyncError as exc:
            error = str(exc)
        except Exception:
            app.logger.exception("X List 同步失败")
            error = "List 同步遇到本地错误，请先核对 X List。"

        try:
            x_list_sync.finish(job, managed, error)
        except sqlite3.Error:
            app.logger.exception("无法保存 X List 同步结果")
            error = "无法保存 List 同步结果。"
        if error:
            with list_worker_lock:
                list_worker_active = False
            return


def start_x_list_worker():
    global list_worker_active
    with list_worker_lock:
        if list_worker_active:
            return
        try:
            list_worker_active = True
            threading.Thread(target=run_x_list_worker, daemon=True).start()
        except RuntimeError:
            list_worker_active = False
            app.logger.exception("无法启动 X List 同步任务")


def render_following_lists(preview=None, message="", status=200):
    groups, bindings, jobs = x_list_sync.list_overview()
    return render_template(
        "following_lists.html", groups=groups, bindings=bindings, jobs=jobs, preview=preview,
        csrf_token=get_csrf_token(), message=message or request.args.get("message", ""),
        can_authorize=bool(CLIENT_ID and REDIRECT_URI and is_local_request()),
        oauth_configured=bool(CLIENT_ID and REDIRECT_URI),
        connected=bool(x_list_sync.read_tokens(LIST_TOKEN_FILE).get("access_token")),
        job_status={"pending": "待处理", "running": "同步中", "done": "已核对", "error": "同步失败"},
    ), status


@app.get("/following/lists")
def following_lists():
    return render_following_lists()


def list_preview_signer():
    return URLSafeTimedSerializer(app.secret_key, salt="following-list-preview")


@app.post("/following/lists/preview")
def following_list_preview():
    if not form_csrf_valid():
        abort(400)
    group_id = parse_category_id(request.form.get("group_id", ""))
    group, binding, members = x_list_sync.binding_details(group_id)
    if not group:
        return render_following_lists(message="请选择本地分组。", status=400)
    value = request.form.get("list", "").strip()
    match = re.fullmatch(
        r"(?:https://(?:(?:www\.)?x\.com|(?:www\.)?twitter\.com)/i/lists/)?"
        r"([1-9][0-9]{0,19})(?:[/?#].*)?", value,
    )
    list_id = binding["list_id"] if binding else match[1] if match else None
    if not list_id:
        return render_following_lists(message="请输入 X List 链接或数字 ID。", status=400)
    try:
        client = x_lists_client()
        owner_id = client.owner_id()
        name, private = client.owned_list(list_id, owner_id)
        if binding and binding["owner_id"] != owner_id:
            raise x_list_sync.ListSyncError("当前授权账号与绑定 List 的账号不一致。")
        remote = set().union(*client.member_pages(list_id))
    except x_list_sync.ListSyncError as exc:
        return render_following_lists(message=str(exc), status=409)
    missing = [item for item in members if item["user_id"] not in remote]
    return render_following_lists(preview={
        "group": group, "list_id": list_id, "name": name, "private": private, "bound": bool(binding),
        "local_count": len(members), "remote_count": len(remote), "missing": missing,
        "token": list_preview_signer().dumps([group_id, list_id, owner_id, name]) if not binding else "",
    })


@app.post("/following/lists/action")
def following_list_action():
    if not form_csrf_valid():
        abort(400)
    action = request.form.get("action")
    group_id = parse_category_id(request.form.get("group_id", ""))
    user_id = request.form.get("user_id", "")
    list_id = request.form.get("list_id", "")
    removals = request.form.get("sync_removals") == "1"
    queued = False
    try:
        if action == "bind":
            group_id, list_id, owner_id, name = list_preview_signer().loads(request.form.get("token", ""), max_age=600)
            x_list_sync.bind(group_id, list_id, owner_id, name, removals)
            message = "已绑定。之后单独调整一位博主的分组时会自动同步。"
        elif action in {"settings", "unbind"} and group_id:
            saved = x_list_sync.change_binding(group_id, unbind=action == "unbind", sync_removals=removals)
            message = "已保存绑定设置。" if saved else "绑定已不存在，或该分组仍在同步。"
        elif action == "sync" and group_id and following.USER_ID.fullmatch(user_id):
            queued = x_list_sync.queue_member(group_id, user_id, list_id)
            message = "该成员已提交后台同步。" if queued else "成员或绑定已变更，请重新选择。"
        elif action == "retry" and group_id and following.USER_ID.fullmatch(user_id):
            queued = x_list_sync.retry_job(group_id, user_id)
            message = "已提交后台重试。" if queued else "此操作已无法重试，请核对分组和绑定设置。"
        else:
            abort(400)
    except BadData:
        return render_following_lists(message="预览已失效，请重新预览。", status=400)
    except sqlite3.IntegrityError:
        return render_following_lists(message="这个分组或 X List 已被绑定，请检查现有绑定。", status=409)
    if queued:
        start_x_list_worker()
    return redirect(url_for("following_lists", message=message), code=303)


def localized_state(state):
    localized = {**state, "message": tr(state["message"])}
    if "reconcile_message" in state:
        localized["reconcile_message"] = tr(state["reconcile_message"])
    return localized


def render_sync(message="", preview=None, confirmation=None):
    return render_home(preview=preview, confirmation=confirmation, sync_message=message, sync_open=True)


@app.get("/sync")
def sync_home():
    return redirect(url_for("index", message=request.args.get("message") or None, _anchor="sync"))


@app.post("/sync/start")
def sync_start():
    if not form_csrf_valid():
        return jsonify(message=tr("请求验证失败，请刷新后重试。")), 400

    mode = request.form.get("mode", "incremental")
    if mode not in {"incremental", "full"}:
        return jsonify(message=tr("无法识别同步方式。")), 400

    with sync_lock:
        if sync_state["status"] == "running":
            return jsonify(localized_state(sync_state)), 409
        if not x_operation_lock.acquire(blocking=False):
            return jsonify(status="error", message=tr("正在处理 X 收藏，请稍后再试。")), 409
        sync_state.update(sync_defaults, status="running", message="正在连接已登录 X 的 Chrome…")

    def run_sync():
        try:
            sync_worker(mode)
        finally:
            x_operation_lock.release()

    try:
        threading.Thread(target=run_sync, name="x-bookmark-sync", daemon=True).start()
    except RuntimeError:
        x_operation_lock.release()
        app.logger.exception("无法启动 X 收藏同步任务")
        update_sync_state(status="error", message="无法启动同步任务，请稍后重试。")
        return jsonify(localized_state(get_sync_state())), 500
    return jsonify(localized_state(get_sync_state())), 202


@app.get("/sync/status")
def sync_status():
    return jsonify(localized_state(get_sync_state()))


SYNC_FORM_LIMIT = 16 * 1024 * 1024


@app.post("/sync/preview")
def sync_preview():
    request.max_content_length = SYNC_FORM_LIMIT
    if not form_csrf_valid():
        return render_sync("请求验证失败，请刷新后重试。"), 400

    upload = request.files.get("report")
    if not upload or not upload.filename:
        return render_sync("请选择诊断报告。"), 400

    try:
        report = json.load(upload.stream)
        preview = analyze_report(report)
    except (ValueError, RecursionError):
        return render_sync("无法读取报告，请选择本项目生成的收藏诊断 JSON。"), 400

    tweet_ids = preview["unique_tweet_ids"]
    existing = get_bookmark_ids()
    observed_at = bookmark_order_timestamp(report)
    archived = get_remote_import_blocklist(observed_at)
    new_ids = [tweet_id for tweet_id in tweet_ids if tweet_id not in existing and tweet_id not in archived]
    preview.update(
        total=len(tweet_ids),
        existing=sum(tweet_id in existing for tweet_id in tweet_ids),
        archived=sum(tweet_id in archived and tweet_id not in existing for tweet_id in tweet_ids),
        new=len(new_ids),
        samples=new_ids[:10],
    )
    confirmation = (
        URLSafeSerializer(app.secret_key, salt="bookmark-sync-preview").dumps({
            "new_ids": new_ids,
            "x_order": preview.get("x_bookmark_order", tweet_ids),
            "observed_at": observed_at,
            "account": report.get("account"),
        })
        if new_ids else None
    )
    return render_sync(preview=preview, confirmation=confirmation)


@app.post("/sync/import")
def sync_import():
    request.max_content_length = SYNC_FORM_LIMIT
    request.max_form_memory_size = SYNC_FORM_LIMIT
    if not form_csrf_valid():
        return render_sync("请求验证失败，请刷新后重试。"), 400
    try:
        confirmation = URLSafeSerializer(app.secret_key, salt="bookmark-sync-preview").loads(
            request.form.get("confirmation", "")
        )
    except BadData:
        return render_sync("导入预览无效，请重新选择诊断报告。"), 400

    if isinstance(confirmation, list):
        new_ids = confirmation
        added = import_remote_bookmarks(new_ids)
    else:
        new_ids = confirmation["new_ids"]
        account = confirmation.get("account")
        if account is not None and (not isinstance(account, str) or not re.fullmatch(r"[A-Za-z0-9_]{1,15}", account)):
            return render_sync("导入预览无效，请重新选择诊断报告。"), 400
        try:
            added = import_remote_bookmarks(
                new_ids, x_order=confirmation["x_order"], observed_at=confirmation["observed_at"], account=account,
            )
        except database.SyncAccountError as exc:
            return render_sync(str(exc)), 409
    message = tr("导入完成，新增 {added} 条，跳过已存在或已取消的收藏 {skipped} 条。").format(added=added, skipped=len(new_ids) - added)
    return redirect(url_for("index", message=message, _anchor="sync"))


@app.route("/trash")
def trash_route():
    order = list_order(request.args)
    deleted_bookmarks = get_deleted_bookmarks()
    return render_template_string(
        TRASH_HTML,
        deleted_bookmarks=deleted_bookmarks[::-1] if order else deleted_bookmarks,
        order=order,
        message=request.args.get("message", ""),
        csrf_token=get_csrf_token()
    )


@app.route("/restore-bookmark", methods=["POST"])
def restore_bookmark_route():
    submitted_token = request.form.get("csrf_token", "")
    expected_token = session.get("csrf_token", "")

    def back_to_trash(message):
        return redirect(url_for("trash_route", message=message, order=list_order(request.form)))

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(submitted_token, expected_token)
    ):
        return back_to_trash("请求验证失败，请刷新页面后重试。")

    tweet_id = request.form.get("tweet_id", "").strip()

    if not tweet_id.isdigit():
        return back_to_trash("Tweet ID 格式不正确。")

    try:
        if bookmark_exists(tweet_id):
            return back_to_trash("这条帖子已经存在于本地收藏库，没有覆盖现有记录。")

        restored = restore_deleted_bookmark(tweet_id)

    except Exception:
        app.logger.exception("恢复本地收藏时发生数据库错误")
        return back_to_trash("恢复失败，请检查本地数据库。")

    if not restored:
        return back_to_trash("没有找到这条删除历史记录。")

    return back_to_trash("已恢复到本地收藏库。X 端收藏状态没有改变。")


LOCAL_REMOVED = "原帖不可用、已删除或作者已封禁，仅移入本地回收站。"


def confirm_removal(tweet_id, owner, check_only):
    verification = {"expected_account": owner} if owner else {}
    if check_only:
        verification["check_only"] = True
    try:
        return x_delete_bookmark(tweet_id, **verification)
    except XResultUnknown:
        # Never issue a second click. Only a fresh page under the same account can settle it.
        if owner and not check_only and not shutdown_requested.is_set():
            try:
                with closing(verify_bookmark_states({tweet_id: ""}, owner)) as results:
                    found, state = next(results)
                    if found == tweet_id:
                        if state is False:
                            return True
                        if state in database.LOCAL_ARCHIVE_REASONS:
                            return state
            except (XWebError, StopIteration, RuntimeError, OSError):
                pass
        raise


def remove_one_bookmark(tweet_id):
    try:
        check_only = database.deletion_needs_check(tweet_id)
        owner = database.bookmark_owner(tweet_id)
        saved = database.get_bookmark_batch([tweet_id])
        known = database.skip_reason(saved[0]) if saved else None
        prepared = prepare_delete(tweet_id)
    except database.SyncAccountError as exc:
        return str(exc), 409
    except Exception:
        app.logger.exception("准备取消收藏时，本地数据库发生错误")
        return "本地数据库操作失败，未向 X 发送请求。", 500

    if not prepared:
        return "本地收藏中不存在这条帖子。", 404

    try:
        confirmed = known if known in database.SKIP_REASONS else confirm_removal(tweet_id, owner, check_only)
        local_reason = confirmed if confirmed in database.LOCAL_ARCHIVE_REASONS else None
        if check_only and confirmed is False:
            message = "已核对，X 上仍为已收藏。可重新发起取消收藏。"
            fail_delete(tweet_id, message)
            return message, 409
        if confirmed is not True and not local_reason:
            raise XResultUnknown("取消收藏结果待核对。再次提交将先读取 X 状态。")
    except XResultUnknown as exc:
        fail_delete(tweet_id, str(exc), unknown=True)
        return str(exc), 502
    except XWebError as exc:
        fail_delete(tweet_id, str(exc), unknown=check_only)
        return f"取消收藏失败：{exc}", 502
    except Exception:
        fail_delete(tweet_id, "发生未预期的请求错误", unknown=check_only)
        app.logger.exception("取消 X 收藏时发生未预期错误")
        return "取消收藏时发生错误，本地收藏已保留。", 502

    try:
        finalized = finalize_delete(tweet_id, unavailable=local_reason)
    except Exception:
        if local_reason:
            app.logger.exception("本地归档失败")
            return "本地归档失败，请检查收藏库。", 500
        app.logger.exception("X 已确认取消收藏，但本地更新失败")
        return "X 已确认取消收藏，但本地数据库更新失败。请暂时不要重复操作这条帖子。", 500

    if not finalized:
        if local_reason:
            return "本地归档失败，请检查收藏库。", 500
        return "X 已确认取消收藏，但本地归档记录异常。请暂时不要重复操作这条帖子。", 500

    if local_reason:
        return LOCAL_REMOVED, 200
    return "已从 X 取消收藏，并从本地收藏库移除。", 200


x_operation_lock = threading.Lock()
delete_job_lock = threading.Lock()
delete_job = {"status": "idle"}


def get_delete_job():
    with delete_job_lock:
        return delete_job | {
            "resolved_ids": list(delete_job.get("resolved_ids", ())),
            "failed_ids": list(delete_job.get("failed_ids", ())),
        }


def record_delete_result(tweet_id, message, status, progress):
    if status not in {200, 404}:
        progress["failed_ids"].append(tweet_id)
        progress["failed_id"] = tweet_id
        progress["failure"] = message
        with delete_job_lock:
            delete_job["failed_ids"] = list(progress["failed_ids"])
            delete_job["failed_id"] = tweet_id
            delete_job["error"] = message
        return
    if status == 200 and message != LOCAL_REMOVED:
        progress["removed"] += 1
    with delete_job_lock:
        if message == LOCAL_REMOVED:
            delete_job["local_removed"] = delete_job.get("local_removed", 0) + 1
        delete_job["resolved_ids"].append(tweet_id)
        delete_job["removed"] = progress["removed"]


def delete_bookmarks_worker(tweet_ids):
    progress = {"removed": 0, "failure": "", "failed_id": None, "failed_ids": []}
    pending = list(tweet_ids)
    next_index = 0
    try:
        with ThreadPoolExecutor(max_workers=UNBOOKMARK_CONCURRENCY) as pool:
            in_flight = {}

            def fill_window():
                nonlocal next_index
                while (
                    next_index < len(pending)
                    and len(in_flight) < UNBOOKMARK_CONCURRENCY
                    and not shutdown_requested.is_set()
                ):
                    tweet_id = pending[next_index]
                    next_index += 1
                    in_flight[pool.submit(remove_one_bookmark, tweet_id)] = tweet_id

            fill_window()
            while in_flight:
                done, _unused = wait(tuple(in_flight), return_when=FIRST_COMPLETED)
                for future in done:
                    tweet_id = in_flight.pop(future)
                    try:
                        message, status = future.result()
                    except Exception:
                        app.logger.exception("后台取消收藏失败")
                        message, status = "取消收藏时发生错误，请先核对 X 和本地的收藏状态。", 502
                    record_delete_result(tweet_id, message, status, progress)
                fill_window()
            if next_index < len(pending):
                progress["failure"] = progress["failure"] or "剩余收藏尚未处理。"
    except Exception:
        app.logger.exception("后台取消收藏失败")
        progress["failure"] = "取消收藏时发生错误，请先核对 X 和本地的收藏状态。"
    finally:
        with delete_job_lock:
            delete_job.update(
                status="failed" if progress["failed_ids"] or progress["failure"] else "completed",
                failed_id=progress["failed_id"], failed_ids=list(progress["failed_ids"]),
                error=progress["failure"],
            )
            x_operation_lock.release()


@app.get("/delete-bookmarks/status")
def delete_bookmarks_status():
    job = get_delete_job()
    if job["resolved_ids"]:
        job["bookmark_count"] = count_bookmarks()
        job["category_counts"] = {
            str(key) if key is not None else "uncategorized": count
            for key, count in get_bookmark_category_counts().items()
        }
    if job.get("error"):
        job["error"] = tr(job["error"])
    response = jsonify(job)
    response.cache_control.no_store = True
    return response


def begin_delete_bookmarks(tweet_ids):
    global delete_job
    with delete_job_lock:
        if not x_operation_lock.acquire(blocking=False):
            return jsonify(message=tr("正在处理 X 收藏，请稍后再试。")), 409
        previous_job = delete_job
        job_id = secrets.token_hex(12)
        try:
            save_last_unbookmark_batch(tweet_ids)
            delete_job = {
                "id": job_id, "status": "running", "total": len(tweet_ids),
                "removed": 0, "local_removed": 0, "resolved_ids": [], "failed_ids": [],
                "failed_id": None, "error": "",
            }
            threading.Thread(target=delete_bookmarks_worker, args=(tweet_ids,), daemon=True).start()
        except Exception:
            delete_job = previous_job
            x_operation_lock.release()
            app.logger.exception("无法启动后台取消收藏")
            return jsonify(message=tr("无法启动后台取消收藏，请重试。")), 500
    return jsonify(id=job_id, message="已提交给 Mac 后台处理，可以离开此页。"), 202


@app.post("/delete-bookmarks/start")
def start_delete_bookmarks():
    if not form_csrf_valid():
        return jsonify(message=tr("请求验证失败，请刷新页面后重试。")), 400

    tweet_ids = list(dict.fromkeys(request.form.getlist("tweet_id")))
    if not tweet_ids or any(not re.fullmatch(r"[0-9]{1,20}", tweet_id) for tweet_id in tweet_ids):
        return jsonify(message=tr("请选择有效的收藏后重试。")), 400
    return begin_delete_bookmarks(tweet_ids)


@app.post("/delete-bookmarks/retry")
def retry_delete_bookmarks():
    if not form_csrf_valid():
        return jsonify(message=tr("请求验证失败，请刷新页面后重试。")), 400
    scope = request.form.get("scope", "")
    if scope == "last":
        tweet_ids = get_last_unbookmark_retry_ids()
        empty = "上一轮没有可重试的取消失败项。"
    elif scope == "all":
        tweet_ids = get_unbookmark_failure_ids()
        empty = "目前没有取消失败项需要重试。"
    else:
        return jsonify(message=tr("请选择有效的收藏后重试。")), 400
    if not tweet_ids:
        return jsonify(message=tr(empty)), 400
    return begin_delete_bookmarks(tweet_ids)


@app.route("/delete-bookmark", methods=["POST"])
def delete_bookmark_route():
    wants_json = request.accept_mimetypes.best_match(["text/html", "application/json"]) == "application/json"
    query = request.form.get("q", "")
    author = request.form.get("author", "")
    category = request.form.get("category", "")
    tweet_id = request.form.get("tweet_id", "").strip()

    if not form_csrf_valid():
        message, status = "请求验证失败，请刷新页面后重试。", 400
    elif not tweet_id.isascii() or not tweet_id.isdigit():
        message, status = "Tweet ID 格式不正确。", 400
    elif not x_operation_lock.acquire(blocking=False):
        message, status = "正在处理 X 收藏，请稍后再试。", 409
    else:
        try:
            save_last_unbookmark_batch([tweet_id])
            message, status = remove_one_bookmark(tweet_id)
        finally:
            x_operation_lock.release()

    if wants_json:
        return jsonify(message=tr(message)), status
    if status in {200, 502}:
        return redirect(url_for("index", message=message, q=query or None, author=author or None,
                                category=category or None, order=list_order(request.form)))
    return render_home(message, query=query, author=author, category=category), status


@app.route("/import-notes", methods=["POST"])
def import_notes():
    notes = request.form.get("notes", "")
    if not notes.strip():
        return render_home("没有检测到输入内容。")

    matches = LINK_PATTERN.findall(notes)
    invalid = 0
    links = []

    for position, raw_url in enumerate(matches, start=1):
        url = raw_url.rstrip(".,;")
        id_match = ID_PATTERN.search(url)
        if not id_match:
            invalid += 1
            continue

        tweet_id = id_match.group(1)
        links.append((tweet_id, url, position))

    imported = database.import_links(links)
    duplicates = len(links) - imported
    message = tr(
        "导入完成！新增 {added} 条，跳过重复 {duplicates} 条，无法识别 {invalid} 条。本地总数：{total} 条。"
    ).format(added=imported, duplicates=duplicates, invalid=invalid, total=count_bookmarks())
    return render_home(message)


def selected_fetch_ids(data):
    raw = data.get("tweet_ids")
    if raw is None:
        raw = data.getlist("tweet_id") if hasattr(data, "getlist") else request.form.getlist("tweet_id")
    if isinstance(raw, str):
        raw = [raw]
    if raw in (None, []):
        return []
    if not isinstance(raw, (list, tuple)):
        return None
    tweet_ids = list(dict.fromkeys(str(item) for item in raw))
    if any(not re.fullmatch(r"[0-9]{1,20}", tweet_id) for tweet_id in tweet_ids):
        return None
    return tweet_ids


@app.route("/start-fetch", methods=["POST"])
def start_fetch():
    data = request.get_json(silent=True)
    if data is None:
        data = request.form
    elif not isinstance(data, dict):
        return jsonify(ok=False, message=tr("请求参数格式不正确。")), 400
    last_only = data.get("retry") == "last"
    missing = data.get("retry") == "missing"
    selected = data.get("retry") == "selected"
    retry = last_only or missing or selected or str(data.get("retry", "")).lower() in ("1", "true", "yes")
    # Continue accepting the former batch-size field from older pages.
    try:
        batch_size = int(data.get("batch_size", 50))
    except (TypeError, ValueError):
        batch_size = 50
    if batch_size not in (50, 100, 200):
        return jsonify(ok=False, message=tr("批次数量只能选择 50、100 或 200。")), 400

    tweet_ids = selected_fetch_ids(data) if selected else []
    if selected and tweet_ids is None:
        return jsonify(ok=False, message=tr("请选择要重新获取信息的收藏。")), 400
    if selected and not tweet_ids:
        return jsonify(ok=False, message=tr("请选择要重新获取信息的收藏。")), 400

    with fetch_lock:
        if fetch_state["status"] in ACTIVE_FETCH_STATUSES:
            return jsonify(ok=False, message=tr("已有获取任务正在运行。")), 409

        if selected:
            candidates = [
                item for item in database.get_bookmark_batch(tweet_ids)
                if not database.skip_reason(item)
            ]
        elif missing:
            candidates = get_missing_detail_candidates()
        else:
            candidates = get_fetch_candidates(retry=retry, last_only=last_only)
        if not candidates:
            return jsonify(
                ok=False,
                message=tr(
                    "请选择要重新获取信息的收藏。" if selected and not tweet_ids else
                    "目前没有可重新获取的选中帖子。" if selected else
                    "目前没有缺失的帖子信息需要重新获取。" if missing else
                    "上一轮没有可重试的失败项。" if last_only else
                    "目前没有失败项需要重试。" if retry else
                    "目前没有待获取的帖子。"
                )
            )

        if not start_metadata_task(candidates, retry=retry, chrome_fallback=missing or selected):
            return jsonify(ok=False, message=tr(fetch_state["message"])), 500
    return jsonify(ok=True, total=len(candidates), message=tr("获取任务已启动。"))


@app.route("/fetch-progress")
def fetch_progress():
    return jsonify(localized_state(get_fetch_state()))


@app.route("/pause-fetch", methods=["POST"])
def pause_fetch():
    with fetch_lock:
        if fetch_state["status"] != "running":
            return jsonify(ok=False, message=tr("当前没有正在运行的任务。"))
        fetch_state["status"] = "paused"
        fetch_state["message"] = "已暂停，点击“继续”可从当前进度接着处理。"
        fetch_resume_event.clear()
    return jsonify(ok=True)


@app.route("/resume-fetch", methods=["POST"])
def resume_fetch():
    with fetch_lock:
        if fetch_state["status"] != "paused":
            return jsonify(ok=False, message=tr("当前任务并未暂停。"))
        fetch_state["status"] = "running"
        fetch_state["message"] = "继续获取中..."
        fetch_resume_event.set()
    return jsonify(ok=True)


@app.route("/retry-one", methods=["POST"])
def retry_one():
    tweet_id = request.form.get("tweet_id", "").strip()
    items = database.get_bookmark_batch([tweet_id])
    if not items:
        return render_home("找不到这条收藏。")
    if database.skip_reason(items[0]):
        return render_home("原帖已删除或作者已封禁，已跳过。")
    if get_fetch_state()["status"] in ACTIVE_FETCH_STATUSES:
        return render_home("已有获取任务正在运行。")
    try:
        fetch_one_metadata(items[0])
        return render_home(tr("Tweet {tweet_id} 获取成功！").format(tweet_id=tweet_id))
    except Exception as exc:
        message = record_fetch_failure(tweet_id, exc)
        return render_home(tr("重试失败：{error}").format(error=tr(message)))


@app.route("/connect")
def connect():
    if not CLIENT_ID or not REDIRECT_URI:
        return tr("配置缺失：请检查 .env。"), 500

    for_lists = request.args.get("purpose") == "lists"
    if for_lists and not is_local_request():
        abort(403)

    callback_url = urlsplit(REDIRECT_URI)
    if (for_lists and callback_url.scheme in {"http", "https"}
            and callback_url.hostname in {"localhost", "127.0.0.1", "::1"}
            and callback_url.username is None
            and request.host_url != f"{callback_url.scheme}://{callback_url.netloc}/"):
        return redirect(f"{callback_url.scheme}://{callback_url.netloc}{url_for('connect', purpose='lists')}")

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state
    session["code_verifier"] = verifier
    session["oauth_lists"] = for_lists

    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": " ".join(x_list_sync.LIST_SCOPES if for_lists else SCOPES),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return redirect(AUTHORIZE_URL + "?" + urlencode(params))


@app.route("/callback")
def callback():
    error = request.args.get("error")
    if error:
        return Response(tr("X 授权未完成：{error}").format(error=error), status=400, mimetype="text/plain")

    code = request.args.get("code")
    returned_state = request.args.get("state")
    expected_state = session.get("oauth_state")
    verifier = session.get("code_verifier")
    for_lists = session.get("oauth_lists", False)

    if not code or not returned_state:
        return Response(tr("X 授权回调缺少必要参数。请从管理器重新发起连接。"), status=400, mimetype="text/plain")
    if not expected_state or not verifier:
        return Response(
            tr("找不到发起授权的浏览器会话。请在 Mac 上用同一个浏览器打开回调地址对应的管理器，重新连接 X。"),
            status=400, mimetype="text/plain",
        )
    if returned_state != expected_state:
        return Response(tr("这次回调和最近发起的授权不匹配。请完成最近一次连接。"), status=400, mimetype="text/plain")
    if for_lists and not is_local_request():
        abort(403)
    session.pop("oauth_state", None)
    session.pop("code_verifier", None)
    session.pop("oauth_lists", None)

    try:
        response = requests.post(
            TOKEN_URL,
            data={
                "code": code,
                "grant_type": "authorization_code",
                "client_id": CLIENT_ID,
                "redirect_uri": REDIRECT_URI,
                "code_verifier": verifier,
            },
            timeout=30,
            allow_redirects=False,
        )
        if not response.ok or response.is_redirect:
            return tr("Token 交换失败，HTTP {status}。").format(status=response.status_code), 400

        token_data = response.json()
        if not isinstance(token_data, dict) or not token_data.get("access_token"):
            return tr("X 没有返回有效的访问令牌。"), 502
        if for_lists:
            with x_list_sync.TOKEN_LOCK:
                x_list_sync.save_list_tokens(LIST_TOKEN_FILE, token_data, " ".join(x_list_sync.LIST_SCOPES))
            return redirect(url_for("following_lists", message="X List 授权已保存。"))
        try:
            token_data["expires_at"] = time.time() + int(token_data["expires_in"])
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        x_list_sync.save_tokens(TOKEN_FILE, token_data)
        return redirect("/?message=X%20账号授权成功")

    except x_list_sync.ListSyncError as exc:
        return Response(tr(str(exc)), status=502, mimetype="text/plain")
    except requests.RequestException:
        return tr("连接 X 授权服务器失败。"), 500
    except OSError:
        app.logger.exception("未能保存 X OAuth 令牌")
        return tr("X 授权成功，但本地无法保存令牌。"), 500


if __name__ == "__main__":
    print("X 收藏管理器正在启动...")
    app.run(host=LISTEN_HOST, port=8765, debug=False, threaded=True)
