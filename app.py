import os
import re
import json
import base64
import hashlib
import secrets
import threading
import time
from pathlib import Path
from urllib.parse import urlencode

import requests
from flask import (
    Flask, redirect, render_template, render_template_string, request, session,
    jsonify, url_for
)
from dotenv import load_dotenv
from itsdangerous import BadData, URLSafeSerializer

from chrome_control import delete_bookmark as x_delete_bookmark
from scripts.diagnostics.bookmark_sync_diagnostic import analyze_report
from x_web import XWebError

from database import (
    init_db, count_bookmarks, save_bookmark,
    get_all_bookmarks, bookmark_exists,
    update_metadata, get_fetch_candidates,
    get_metadata_counts,
    prepare_delete, finalize_delete, fail_delete,
    get_deleted_bookmarks, restore_deleted_bookmark,
    get_bookmark_ids, import_remote_bookmarks
)

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY")

if not app.secret_key:
    raise RuntimeError("请检查 .env 中的 FLASK_SECRET_KEY")

CLIENT_ID = os.getenv("X_CLIENT_ID")
REDIRECT_URI = os.getenv("X_REDIRECT_URI")
AUTHORIZE_URL = "https://x.com/i/oauth2/authorize"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
TOKEN_FILE = Path(__file__).parent / "tokens.json"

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

init_db()

# 单进程后台任务状态。收藏内容仍逐条写入 SQLite，因此中途停止也不会丢失已完成结果。
fetch_lock = threading.Lock()
fetch_resume_event = threading.Event()
fetch_resume_event.set()
fetch_state = {
    "status": "idle",
    "retry": False,
    "batch_size": 50,
    "total": 0,
    "processed": 0,
    "success": 0,
    "failed": 0,
    "current_id": "",
    "message": "尚未开始",
    "started_at": None,
    "finished_at": None
}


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


def fetch_one_metadata(item):
    tweet_id = item["tweet_id"]
    api_url = f"https://api.fxtwitter.com/2/status/{tweet_id}"

    response = requests.get(
        api_url,
        headers={"User-Agent": "Mozilla/5.0 XBookmarkManager/1.0"},
        timeout=25
    )
    response.raise_for_status()

    data = response.json()
    status = data.get("status")
    if not isinstance(status, dict):
        raise ValueError("接口没有返回有效的 Post 信息")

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

    if not media_type:
        if media.get("videos"):
            media_type = "video"
        elif media.get("photos"):
            media_type = "photo"

    update_data = {
        "text": status.get("text", ""),
        "author_id": author.get("id", ""),
        "author_name": author.get("name", ""),
        "author_username": author.get("screen_name", ""),
        "author_avatar": author.get("avatar_url", ""),
        "created_at": status.get("created_at", ""),
        "url": status.get("url") or item["url"],
        "thumbnail_url": thumbnail_url,
        "media_type": media_type,
        "metadata_status": "success",
        "metadata_error": ""
    }

    # 只有 API 实际返回非空内容时，才更新 Article 字段。
    # 缺失字段不覆盖数据库中已有的文章信息。
    if article_title:
        update_data["article_title"] = article_title
    if article_url:
        update_data["article_url"] = article_url
    if article_cover_url:
        update_data["article_cover_url"] = article_cover_url

    update_metadata(tweet_id, update_data)


def fetch_worker(candidate_items, retry, batch_size):
    try:
        # candidate_items 是启动时的固定快照，失败项不会在同一轮里被无限重复请求。
        for batch_start in range(0, len(candidate_items), batch_size):
            batch_items = candidate_items[batch_start:batch_start + batch_size]

            for item in batch_items:
                # 暂停时在当前请求结束后停住；继续时从下一条接着处理。
                fetch_resume_event.wait()
                tweet_id = item["tweet_id"]

                with fetch_lock:
                    if fetch_state["status"] == "stopping":
                        return
                    fetch_state["current_id"] = tweet_id
                    fetch_state["message"] = f"正在获取 {tweet_id}"

                try:
                    fetch_one_metadata(item)
                    with fetch_lock:
                        fetch_state["success"] += 1
                except Exception as exc:
                    update_metadata(tweet_id, {
                        "metadata_status": "error",
                        "metadata_error": str(exc)[:300]
                    })
                    with fetch_lock:
                        fetch_state["failed"] += 1

                with fetch_lock:
                    fetch_state["processed"] += 1
                    fetch_state["message"] = (
                        f"已处理 {fetch_state['processed']} / "
                        f"{fetch_state['total']} 条"
                    )

                # 避免连续请求过快，减轻第三方接口压力。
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
            fetch_state["message"] = f"任务异常：{str(exc)[:200]}"


HTML = """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>X 收藏管理器</title>
<style>
* { box-sizing: border-box; }
body {
    font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    max-width: 1180px; margin: 35px auto; padding: 18px;
    background: #f5f5f5; color: #222;
}
.panel {
    background: white; padding: 25px; border-radius: 17px;
    box-shadow: 0 4px 24px #0000000d; margin-bottom: 20px;
}
h1 { margin-top: 0; } h2 { margin-top: 0; }
.muted { color: #777; }
.count { font-size: 42px; font-weight: 700; margin: 10px 0; }
textarea, input[type=text], select {
    width: 100%; padding: 13px; border: 1px solid #ddd;
    border-radius: 10px; font-size: 14px; background: white;
}
textarea { min-height: 150px; font-family: monospace; resize: vertical; }
button {
    background: #111; color: white; border: 0; padding: 12px 19px;
    border-radius: 24px; font-size: 14px; cursor: pointer; margin: 10px 7px 0 0;
}
button:hover { background: #444; }
button.secondary { background: #666; }
button:disabled { opacity: .45; cursor: not-allowed; }
.notice {
    padding: 13px; background: #f0f5ff; border-radius: 10px;
    margin: 15px 0; line-height: 1.6;
}
.stats { display: flex; flex-wrap: wrap; gap: 18px; color: #666; font-size: 13px; margin: 12px 0; }
.grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(270px, 1fr));
    gap: 17px; margin-top: 20px;
}
.card {
    background: white; border: 1px solid #eee; border-radius: 14px;
    overflow: hidden; min-width: 0; transition: box-shadow .2s;
}
.card:hover { box-shadow: 0 5px 20px #00000012; }
.cover { width: 100%; height: 210px; object-fit: cover; display: block; background: #eee; }
.no-cover {
    height: 150px; display: flex; align-items: center; justify-content: center;
    color: #999; background: #f0f0f0; font-size: 14px;
}
.card-body { padding: 15px; }
.author { display: flex; align-items: center; gap: 9px; margin-bottom: 12px; min-width: 0; }
.avatar { width: 36px; height: 36px; border-radius: 50%; object-fit: cover; background: #eee; flex-shrink: 0; }
.author-info { min-width: 0; }
.author-name { font-size: 14px; font-weight: 650; overflow-wrap: anywhere; }
.username { font-size: 12px; color: #888; overflow-wrap: anywhere; }
.post-text {
    font-size: 14px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere;
    display: -webkit-box; -webkit-line-clamp: 5; -webkit-box-orient: vertical;
    overflow: hidden; min-height: 70px;
}
.card-footer {
    margin-top: 13px; padding-top: 11px; border-top: 1px solid #eee;
    display: flex; justify-content: space-between; gap: 8px; align-items: center;
}
.card a { color: #1769aa; text-decoration: none; font-size: 13px; }
.card a:hover { text-decoration: underline; }
.small { font-size: 12px; color: #999; }
.topline { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
.progress-track {
    height: 13px; background: #ececec; border-radius: 99px;
    overflow: hidden; margin: 16px 0 9px;
}
.progress-fill {
    height: 100%; width: 0%; background: #222; border-radius: 99px;
    transition: width .25s ease;
}
.fetch-controls { display: flex; flex-wrap: wrap; align-items: end; gap: 10px; }
.batch-control { width: 150px; }
.batch-control label { display: block; font-size: 12px; color: #777; margin: 0 0 6px 3px; }
.progress-meta { display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; font-size: 13px; color: #666; }
@media (max-width: 600px) {
    body { margin: 10px auto; padding: 10px; }
    .panel { padding: 17px; }
    .grid { grid-template-columns: 1fr; }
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

    .batch-control {
        width: 100%;
    }

    .batch-control select {
        width: 100%;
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
</head>
<body>

<div class="panel">
    <h1>X 收藏管理器</h1>
    <p class="muted">把散落的收藏，变成自己的视觉化知识库。</p>
    <p><a href="/trash" style="color:#1769aa; text-decoration:none; font-size:14px;">打开回收站 ↗</a> · <a href="{{ url_for('sync_home') }}">从 X 诊断报告导入</a></p>
    <div class="count">{{ count }}</div>
    <p class="muted">条本地收藏</p>
    <div class="stats">
        <span>已获取信息：{{ metadata.success }}</span>
        <span>待获取：{{ metadata.pending }}</span>
        <span>获取失败：{{ metadata.error }}</span>
    </div>
    {% if connected %}<p class="muted">✓ X OAuth 已授权</p>{% endif %}
</div>

<div class="panel">
    <h2>获取 Post 信息</h2>
    <p class="muted">
        使用 FxTwitter 公开接口获取正文、作者和媒体封面，不消耗 X API Credits。
        任务会在后台连续处理全部待获取帖子，网页实时更新进度。
    </p>

    <div class="fetch-controls">
        <div class="batch-control">
            <label for="batchSize">每批数量</label>
            <select id="batchSize">
                <option value="50">50 条</option>
                <option value="100">100 条</option>
                <option value="200">200 条</option>
            </select>
        </div>
        <button id="startBtn" onclick="startFetch(false)">开始自动获取</button>
        {% if metadata.error > 0 %}
        <button class="secondary" id="retryBtn" onclick="startFetch(true)">自动重试失败项</button>
        {% endif %}
        <button class="secondary" id="pauseBtn" onclick="pauseFetch()" disabled>暂停</button>
        <button class="secondary" id="resumeBtn" onclick="resumeFetch()" disabled>继续</button>
    </div>

    <div class="progress-track">
        <div class="progress-fill" id="progressFill"></div>
    </div>
    <div class="progress-meta">
        <span id="progressText">尚未开始</span>
        <span id="progressPercent">0%</span>
    </div>
    <div class="stats" id="liveStats">
        <span>成功：0</span><span>失败：0</span><span>剩余：0</span>
    </div>
    {% if message %}<div class="notice">{{ message }}</div>{% endif %}
</div>

{% if failed_bookmarks %}
<details class="panel">
    <summary style="display:flex; justify-content:space-between; align-items:center; gap:10px; cursor:pointer; list-style:none;">
        <span style="font-size:18px; font-weight:650;">获取失败的帖子（{{ failed_bookmarks|length }}）</span>
        <span style="font-size:13px; color:#1769aa; white-space:nowrap;">展开 / 收起 ▾</span>
    </summary>
    <p class="muted">
        删除、私密或暂时无法访问的帖子也可能出现在这里。可单条重试，也可使用上方的自动重试。
    </p>
    {% for item in failed_bookmarks %}
    <div style="padding:14px 0; border-bottom:1px solid #eee;">
        <div style="font-weight:600; margin-bottom:6px;">Tweet ID：{{ item.tweet_id }}</div>
        <div style="font-size:13px; color:#b45309; margin-bottom:8px; overflow-wrap:anywhere;">
            失败原因：{{ item.metadata_error or '未知错误' }}
        </div>
        <div style="display:flex; flex-wrap:wrap; gap:14px; align-items:center;">
            <a href="https://x.com/i/web/status/{{ item.tweet_id }}" target="_blank" rel="noopener noreferrer"
               style="color:#1769aa; font-size:13px;">打开原帖 ↗</a>
            <form action="/retry-one" method="post" style="margin:0;">
                <input type="hidden" name="tweet_id" value="{{ item.tweet_id }}">
                <button type="submit" style="margin:0; padding:7px 13px; font-size:12px;">重试这条</button>
            </form>
        </div>
    </div>
    {% endfor %}

    <div style="display:flex; justify-content:flex-end; padding-top:14px;">
        <button type="button"
                onclick="const d=this.closest('details'); d.open=false; d.scrollIntoView({behavior:'smooth', block:'start'});"
                style="margin:0; background:#f0f4f8; color:#1769aa; border:1px solid #d9e2ec;">
            收起失败列表 ↑
        </button>
    </div>
</details>
{% endif %}<div class="panel">
    <h2>导入 Notes 收藏</h2>
    <p class="muted">将 Notes 中的 Markdown 内容复制到下面。已存在的收藏会自动去重。</p>
    <form action="/import-notes" method="post">
        <textarea name="notes" placeholder="粘贴 Notes 中的 X 收藏链接..." required></textarea>
        <button type="submit">导入收藏到本地</button>
    </form>
</div>

<div class="panel">
    <div class="topline">
        <h2>我的收藏</h2>
        <span class="muted small">{{ bookmarks|length }} 条显示结果</span>
    </div>
    <form action="/" method="get">
        <input type="text" name="q" value="{{ query }}"
            placeholder="搜索正文、作者、用户名或 Tweet ID...">
        <button type="submit">搜索</button>
    </form>
    {% if bookmarks %}
    <div class="grid">
        {% for item in bookmarks %}
        <article class="card">
            {% if item.article_cover_url or item.thumbnail_url %}
                <a href="https://x.com/i/web/status/{{ item.tweet_id }}" target="_blank" rel="noopener noreferrer">
                    <img class="cover" src="{{ item.article_cover_url or item.thumbnail_url }}" alt="Post 封面" loading="lazy">
                </a>
            {% else %}
                <div class="no-cover">
                    {% if item.metadata_status == 'error' %}暂时无法获取封面
                    {% elif item.metadata_status == 'pending' %}尚未获取封面
                    {% else %}此 Post 没有封面图片{% endif %}
                </div>
            {% endif %}
            <div class="card-body">
                <div class="author">
                    {% if item.author_avatar %}
                        <img class="avatar" src="{{ item.author_avatar }}" alt="作者头像" loading="lazy">
                    {% else %}<div class="avatar"></div>{% endif %}
                    <div class="author-info">
                        <div class="author-name">{{ item.author_name or '未知作者' }}</div>
                        <div class="username">
                            {% if item.author_username %}@{{ item.author_username }}
                            {% else %}作者信息尚未获取{% endif %}
                        </div>
                    </div>
                </div>
                {% if item.article_title %}
                <div class="article-title">
                    <strong>{{ item.article_title }}</strong>
                </div>
                {% endif %}
                <div class="post-text">
                    {% if item.article_url %}
                        <a href="{{ item.article_url }}" target="_blank" rel="noopener noreferrer">阅读 X Article ↗</a>
                    {% endif %}
                    {% if item.text and (not item.article_url or item.article_url not in item.text) %}
                        {{ item.text }}
                    {% elif not item.article_url %}
                        尚未获取 Post 正文，点击下方链接查看原帖。
                    {% endif %}
                </div>
                <div class="card-footer">
                    <a href="https://x.com/i/web/status/{{ item.tweet_id }}" target="_blank" rel="noopener noreferrer">在 X 查看原帖 ↗</a>
                    <span class="small">
                        {% if item.media_type == 'video' %}视频
                        {% elif item.media_type == 'photo' %}图片
                        {% elif item.metadata_status == 'success' %}文字
                        {% else %}#{{ item.source_order or item.tweet_id }}{% endif %}
                    </span>
                    <form action="/delete-bookmark" method="post"
                          onsubmit="return confirm('确定要从 X 取消收藏这条帖子吗？此操作会同步影响你的 X 账号。');"
                          style="margin:0; flex-shrink:0;">
                        <input type="hidden" name="tweet_id"
                               value="{{ item.tweet_id }}">
                        <input type="hidden" name="csrf_token"
                               value="{{ csrf_token }}">
                        <button type="submit"
                                style="background:#a32626; margin:0; padding:7px 12px; font-size:12px;">
                            取消收藏
                        </button>
                    </form>
                </div>
            </div>
        </article>
        {% endfor %}
    </div>
    {% else %}<p class="muted">没有找到收藏。</p>{% endif %}
</div>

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

async function startFetch(retry) {
    const batchSize = Number(document.getElementById("batchSize").value);
    try {
        const result = await postAction("/start-fetch", {
            retry: retry,
            batch_size: batchSize
        });
        if (!result.ok) {
            alert(result.message || "无法启动任务");
            return;
        }
        seenActiveTask = true;
        finishedRefreshDone = false;
        updateProgress();
    } catch (error) {
        alert("启动失败，请检查本地 Flask 服务是否正常运行。");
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

async function updateProgress() {
    try {
        const response = await fetch("/fetch-progress");
        const state = await response.json();

        document.getElementById("progressFill").style.width = state.percent + "%";
        document.getElementById("progressPercent").textContent = state.percent + "%";
        document.getElementById("progressText").textContent = state.message;

        document.getElementById("liveStats").innerHTML =
            `<span>成功：${state.success}</span>` +
            `<span>失败：${state.failed}</span>` +
            `<span>剩余：${state.remaining}</span>` +
            `<span>当前 ID：${state.current_id || "无"}</span>`;

        const active = state.status === "running" || state.status === "paused";
        if (active) {
            seenActiveTask = true;
            if (!progressTimer) progressTimer = setInterval(updateProgress, 900);
        }
        document.getElementById("startBtn").disabled = active;
        const retryBtn = document.getElementById("retryBtn");
        if (retryBtn) retryBtn.disabled = active;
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
                setTimeout(() => location.reload(), 900);
            }
        }
    } catch (error) {
        document.getElementById("progressText").textContent = "正在连接本地任务...";
    }
}

updateProgress();
</script>
</body>
</html>
"""



TRASH_HTML = """
<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>回收站 - X 收藏管理器</title>
<style>
* { box-sizing: border-box; }
body {
    font-family: -apple-system, BlinkMacSystemFont, sans-serif;
    max-width: 1180px;
    margin: 35px auto;
    padding: 18px;
    background: #f5f5f5;
    color: #222;
}
.panel {
    background: white;
    padding: 25px;
    border-radius: 17px;
    box-shadow: 0 4px 24px #0000000d;
    margin-bottom: 20px;
}
h1 { margin-top: 0; }
.muted { color: #777; line-height: 1.6; }
.back-link { color: #1769aa; text-decoration: none; font-size: 14px; }
.grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(270px, 1fr));
    gap: 17px;
    margin-top: 20px;
}
.card {
    background: white;
    border: 1px solid #eee;
    border-radius: 14px;
    overflow: hidden;
    min-width: 0;
}
.cover {
    width: 100%;
    height: 210px;
    object-fit: cover;
    display: block;
    background: #eee;
}
.no-cover {
    height: 110px;
    display: flex;
    align-items: center;
    justify-content: center;
    color: #999;
    background: #f0f0f0;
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
    background: #eee;
    flex-shrink: 0;
}
.author-info { min-width: 0; }
.author-name { font-size: 14px; font-weight: 650; overflow-wrap: anywhere; }
.username { font-size: 12px; color: #888; overflow-wrap: anywhere; }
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
    border-top: 1px solid #eee;
    font-size: 12px;
    color: #777;
    line-height: 1.8;
    overflow-wrap: anywhere;
}
.status {
    display: inline-block;
    padding: 3px 9px;
    border-radius: 20px;
    background: #eee;
    color: #444;
    font-size: 12px;
}
.status.synced { background: #e8f5e9; color: #23743a; }
.status.error { background: #fff1e8; color: #a34b16; }
.status.pending { background: #fff7df; color: #876414; }
.status.restored { background: #e8efff; color: #315b9b; }
.actions {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 10px;
    margin-top: 13px;
}
.actions a { color: #1769aa; text-decoration: none; font-size: 13px; }
button {
    background: #111;
    color: white;
    border: 0;
    padding: 9px 14px;
    border-radius: 22px;
    font-size: 13px;
    cursor: pointer;
}
button:hover { background: #444; }
button:disabled { opacity: .45; cursor: not-allowed; }
.notice {
    padding: 13px;
    background: #f0f5ff;
    border-radius: 10px;
    margin: 15px 0;
    line-height: 1.6;
}
.error-text { color: #a34b16; font-size: 12px; overflow-wrap: anywhere; }
@media (max-width: 600px) {
    body { margin: 10px auto; padding: 10px; }
    .panel { padding: 17px; }
    .grid { grid-template-columns: 1fr; }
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

    .batch-control {
        width: 100%;
    }

    .batch-control select {
        width: 100%;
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
</head>
<body>

<div class="panel">
    <h1>回收站</h1>
    <p class="muted">
        这里保存已经处理过的收藏记录。你可以查看原帖和同步状态，
        也可以将记录恢复到本地收藏库。
    </p>
    <p class="muted">
        注意：恢复只会恢复本地记录，不会重新收藏 X。
    </p>
    <a class="back-link" href="/">← 返回我的收藏</a>
    {% if message %}
    <div class="notice">{{ message }}</div>
    {% endif %}
</div>

<div class="panel">
    <h2>删除历史（{{ deleted_bookmarks|length }}）</h2>

    {% if deleted_bookmarks %}
    <div class="grid">
        {% for item in deleted_bookmarks %}
        <article class="card">

            {% if item.article_cover_url or item.thumbnail_url %}
            <a href="https://x.com/i/web/status/{{ item.tweet_id }}"
               target="_blank" rel="noopener noreferrer">
                <img class="cover" src="{{ item.article_cover_url or item.thumbnail_url }}"
                     alt="Post 封面" loading="lazy">
            </a>
            {% else %}
            <div class="no-cover">没有封面图片</div>
            {% endif %}

            <div class="card-body">
                <div class="author">
                    {% if item.author_avatar %}
                    <img class="avatar" src="{{ item.author_avatar }}"
                         alt="作者头像" loading="lazy">
                    {% else %}
                    <div class="avatar"></div>
                    {% endif %}

                    <div class="author-info">
                        <div class="author-name">
                            {{ item.author_name or '未知作者' }}
                        </div>
                        <div class="username">
                            {% if item.author_username %}
                                @{{ item.author_username }}
                            {% else %}
                                作者信息尚未获取
                            {% endif %}
                        </div>
                    </div>
                </div>

                {% if item.article_title %}
                <div class="article-title">
                    <strong>{{ item.article_title }}</strong>
                </div>
                {% endif %}
                <div class="post-text">
                    {% if item.article_url %}
                        <a href="{{ item.article_url }}" target="_blank" rel="noopener noreferrer">阅读 X Article ↗</a>
                    {% endif %}
                    {% if item.text and (not item.article_url or item.article_url not in item.text) %}
                        {{ item.text }}
                    {% elif not item.article_url %}
                        尚未获取 Post 正文。
                    {% endif %}
                </div>

                <div class="meta">
                    <div>Tweet ID：{{ item.tweet_id }}</div>
                    <div>删除时间：{{ item.deleted_at or '未知' }}</div>
                    <div>
                        同步状态：
                        {% if item.x_sync_status == 'synced' %}
                            <span class="status synced">已同步取消 X 收藏</span>
                        {% elif item.x_sync_status == 'error' %}
                            <span class="status error">取消收藏失败</span>
                        {% elif item.x_sync_status == 'pending' %}
                            <span class="status pending">处理中断 / 待确认</span>
                        {% elif item.x_sync_status == 'restored' %}
                            <span class="status restored">已恢复到本地</span>
                        {% else %}
                            <span class="status">{{ item.x_sync_status or '未知' }}</span>
                        {% endif %}
                    </div>

                    {% if item.x_sync_error %}
                    <div class="error-text">
                        错误信息：{{ item.x_sync_error }}
                    </div>
                    {% endif %}
                </div>

                <div class="actions">
                    <a href="https://x.com/i/web/status/{{ item.tweet_id }}"
                       target="_blank" rel="noopener noreferrer">
                        在 X 查看原帖 ↗
                    </a>

                    {% if item.x_sync_status != 'restored' %}
                    <form action="/restore-bookmark" method="post"
                          style="margin:0;"
                          onsubmit="return confirm('确定将这条记录恢复到本地收藏库吗？这不会重新收藏 X。');">
                        <input type="hidden" name="tweet_id"
                               value="{{ item.tweet_id }}">
                        <input type="hidden" name="csrf_token"
                               value="{{ csrf_token }}">
                        <button type="submit">恢复到本地</button>
                    </form>
                    {% else %}
                    <span class="status restored">已在本地收藏库</span>
                    {% endif %}
                </div>
            </div>
        </article>
        {% endfor %}
    </div>
    {% else %}
    <p class="muted">回收站还是空的。</p>
    {% endif %}
</div>

</body>
</html>
"""


def get_csrf_token():
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def render_home(message="", query=""):
    all_bookmarks = get_all_bookmarks()

    if query:
        q = query.lower().strip()
        all_bookmarks = [
            item for item in all_bookmarks
            if q in (item.get("tweet_id") or "").lower()
            or q in (item.get("url") or "").lower()
            or q in (item.get("text") or "").lower()
            or q in (item.get("author_name") or "").lower()
            or q in (item.get("author_username") or "").lower()
        ]

    tokens = None
    if TOKEN_FILE.exists():
        try:
            tokens = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    return render_template_string(
        HTML,
        count=count_bookmarks(),
        bookmarks=all_bookmarks,
        message=message,
        query=query,
        metadata=get_metadata_counts(),
        failed_bookmarks=[
            item for item in get_all_bookmarks()
            if item.get("metadata_status") == "error"
        ],
        connected=bool(tokens and tokens.get("access_token")),
        csrf_token=get_csrf_token()
    )


@app.route("/")
def index():
    return render_home(
        message=request.args.get("message", ""),
        query=request.args.get("q", "")
    )


def sync_csrf_valid():
    submitted = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    return bool(expected) and secrets.compare_digest(
        submitted.encode("utf-8"), expected.encode("utf-8")
    )


def render_sync(message="", preview=None, confirmation=None):
    return render_template(
        "bookmark_sync.html",
        message=message,
        preview=preview,
        confirmation=confirmation,
        csrf_token=get_csrf_token(),
    )


@app.get("/sync")
def sync_home():
    return render_sync(message=request.args.get("message", ""))


SYNC_FORM_LIMIT = 16 * 1024 * 1024


@app.post("/sync/preview")
def sync_preview():
    request.max_content_length = SYNC_FORM_LIMIT
    if not sync_csrf_valid():
        return render_sync("请求验证失败，请刷新后重试。"), 400

    upload = request.files.get("report")
    if not upload or not upload.filename:
        return render_sync("请选择诊断报告。"), 400

    try:
        preview = analyze_report(json.load(upload.stream))
    except (ValueError, RecursionError):
        return render_sync("无法读取报告，请选择本项目生成的收藏诊断 JSON。"), 400

    tweet_ids = preview["unique_tweet_ids"]
    existing = get_bookmark_ids()
    new_ids = [tweet_id for tweet_id in tweet_ids if tweet_id not in existing]
    preview.update(
        total=len(tweet_ids),
        existing=len(tweet_ids) - len(new_ids),
        new=len(new_ids),
        samples=new_ids[:10],
    )
    confirmation = (
        URLSafeSerializer(app.secret_key, salt="bookmark-sync-preview").dumps(new_ids)
        if new_ids else None
    )
    return render_sync(preview=preview, confirmation=confirmation)


@app.post("/sync/import")
def sync_import():
    request.max_content_length = SYNC_FORM_LIMIT
    request.max_form_memory_size = SYNC_FORM_LIMIT
    if not sync_csrf_valid():
        return render_sync("请求验证失败，请刷新后重试。"), 400
    try:
        new_ids = URLSafeSerializer(app.secret_key, salt="bookmark-sync-preview").loads(
            request.form.get("confirmation", "")
        )
    except BadData:
        return render_sync("导入预览无效，请重新选择诊断报告。"), 400

    added = import_remote_bookmarks(new_ids)
    message = f"导入完成，新增 {added} 条，跳过已存在 {len(new_ids) - added} 条。"
    return redirect(url_for("sync_home", message=message))


@app.route("/trash")
def trash_route():
    return render_template_string(
        TRASH_HTML,
        deleted_bookmarks=get_deleted_bookmarks(),
        message=request.args.get("message", ""),
        csrf_token=get_csrf_token()
    )


@app.route("/restore-bookmark", methods=["POST"])
def restore_bookmark_route():
    submitted_token = request.form.get("csrf_token", "")
    expected_token = session.get("csrf_token", "")

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(submitted_token, expected_token)
    ):
        return redirect("/trash?" + urlencode({
            "message": "请求验证失败，请刷新页面后重试。"
        }))

    tweet_id = request.form.get("tweet_id", "").strip()

    if not tweet_id.isdigit():
        return redirect("/trash?" + urlencode({
            "message": "Tweet ID 格式不正确。"
        }))

    try:
        if bookmark_exists(tweet_id):
            return redirect("/trash?" + urlencode({
                "message": "这条帖子已经存在于本地收藏库，没有覆盖现有记录。"
            }))

        restored = restore_deleted_bookmark(tweet_id)

    except Exception:
        app.logger.exception("恢复本地收藏时发生数据库错误")
        return redirect("/trash?" + urlencode({
            "message": "恢复失败，请检查本地数据库。"
        }))

    if not restored:
        return redirect("/trash?" + urlencode({
            "message": "没有找到这条删除历史记录。"
        }))

    return redirect("/trash?" + urlencode({
        "message": "已恢复到本地收藏库。X 端收藏状态没有改变。"
    }))


@app.route("/delete-bookmark", methods=["POST"])
def delete_bookmark_route():
    submitted_token = request.form.get("csrf_token", "")
    expected_token = session.get("csrf_token", "")

    if (
        not expected_token
        or not submitted_token
        or not secrets.compare_digest(submitted_token, expected_token)
    ):
        return render_home("请求验证失败，请刷新页面后重试。"), 400

    tweet_id = request.form.get("tweet_id", "").strip()

    if not tweet_id.isdigit():
        return render_home("Tweet ID 格式不正确。"), 400

    try:
        prepared = prepare_delete(tweet_id)
    except Exception:
        app.logger.exception("准备取消收藏时，本地数据库发生错误")
        return render_home("本地数据库操作失败，未向 X 发送请求。"), 500

    if not prepared:
        return render_home("本地收藏中不存在这条帖子。"), 404

    try:
        x_delete_bookmark(tweet_id)
    except XWebError as exc:
        fail_delete(tweet_id, str(exc))
        return redirect("/?" + urlencode({"message": f"取消收藏失败：{exc}"}))
    except Exception:
        fail_delete(tweet_id, "发生未预期的请求错误")
        app.logger.exception("取消 X 收藏时发生未预期错误")
        return redirect("/?" + urlencode({
            "message": "取消收藏时发生错误，本地收藏已保留。"
        }))

    try:
        finalized = finalize_delete(tweet_id)
    except Exception:
        app.logger.exception("X 已确认取消收藏，但本地更新失败")
        return render_home(
            "X 已确认取消收藏，但本地数据库更新失败。"
            "请暂时不要重复操作这条帖子。"
        ), 500

    if not finalized:
        return render_home(
            "X 已确认取消收藏，但本地归档记录异常。"
            "请暂时不要重复操作这条帖子。"
        ), 500

    return redirect("/?" + urlencode({
        "message": "已从 X 取消收藏，并从本地收藏库移除。"
    }))


@app.route("/import-notes", methods=["POST"])
def import_notes():
    notes = request.form.get("notes", "")
    if not notes.strip():
        return render_home("没有检测到输入内容。")

    matches = LINK_PATTERN.findall(notes)
    imported = duplicates = invalid = 0
    seen = set()

    for position, raw_url in enumerate(matches, start=1):
        url = raw_url.rstrip(".,;")
        id_match = ID_PATTERN.search(url)
        if not id_match:
            invalid += 1
            continue

        tweet_id = id_match.group(1)
        if tweet_id in seen or bookmark_exists(tweet_id):
            duplicates += 1
            continue

        seen.add(tweet_id)
        save_bookmark({
            "tweet_id": tweet_id,
            "url": url,
            "source_order": position
        })
        imported += 1

    message = (
        f"导入完成！新增 {imported} 条，跳过重复 {duplicates} 条，"
        f"无法识别 {invalid} 条。本地总数：{count_bookmarks()} 条。"
    )
    return render_home(message)


@app.route("/start-fetch", methods=["POST"])
def start_fetch():
    data = request.get_json(silent=True) or request.form
    retry = str(data.get("retry", "")).lower() in ("1", "true", "yes")
    try:
        batch_size = int(data.get("batch_size", 50))
    except (TypeError, ValueError):
        batch_size = 50
    if batch_size not in (50, 100, 200):
        return jsonify(ok=False, message="批次数量只能选择 50、100 或 200。"), 400

    with fetch_lock:
        if fetch_state["status"] in ("running", "paused"):
            return jsonify(ok=False, message="已有获取任务正在运行。"), 409

    # 固定本轮任务的候选 ID，避免失败项在同一轮被反复重试。
    candidates = get_fetch_candidates(retry=retry, limit=1_000_000)
    if not candidates:
        return jsonify(
            ok=False,
            message="目前没有待获取的帖子。" if not retry else "目前没有失败项需要重试。"
        )

    with fetch_lock:
        fetch_state.update({
            "status": "running",
            "retry": retry,
            "batch_size": batch_size,
            "total": len(candidates),
            "processed": 0,
            "success": 0,
            "failed": 0,
            "current_id": "",
            "message": "任务已启动，正在准备获取...",
            "started_at": time.time(),
            "finished_at": None
        })
        fetch_resume_event.set()

    worker = threading.Thread(
        target=fetch_worker,
        args=(candidates, retry, batch_size),
        daemon=True
    )
    worker.start()
    return jsonify(ok=True, total=len(candidates), message="获取任务已启动。")


@app.route("/fetch-progress")
def fetch_progress():
    return jsonify(get_fetch_state())


@app.route("/pause-fetch", methods=["POST"])
def pause_fetch():
    with fetch_lock:
        if fetch_state["status"] != "running":
            return jsonify(ok=False, message="当前没有正在运行的任务。")
        fetch_state["status"] = "paused"
        fetch_state["message"] = "已暂停，点击“继续”可从当前进度接着处理。"
        fetch_resume_event.clear()
    return jsonify(ok=True)


@app.route("/resume-fetch", methods=["POST"])
def resume_fetch():
    with fetch_lock:
        if fetch_state["status"] != "paused":
            return jsonify(ok=False, message="当前任务并未暂停。")
        fetch_state["status"] = "running"
        fetch_state["message"] = "继续获取中..."
        fetch_resume_event.set()
    return jsonify(ok=True)


@app.route("/retry-one", methods=["POST"])
def retry_one():
    tweet_id = request.form.get("tweet_id", "").strip()
    item = next(
        (b for b in get_all_bookmarks() if b["tweet_id"] == tweet_id),
        None
    )
    if not item:
        return render_home("找不到这条收藏。")

    try:
        fetch_one_metadata(item)
        return render_home(f"Tweet {tweet_id} 获取成功！")
    except Exception as exc:
        update_metadata(tweet_id, {
            "metadata_status": "error",
            "metadata_error": str(exc)[:300]
        })
        return render_home(f"重试失败：{str(exc)[:200]}")


@app.route("/connect")
def connect():
    if not CLIENT_ID or not REDIRECT_URI:
        return "配置缺失：请检查 .env。", 500

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode("ascii")).digest()
    ).decode("ascii").rstrip("=")
    state = secrets.token_urlsafe(32)
    session["oauth_state"] = state
    session["code_verifier"] = verifier

    params = {
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": " ".join(SCOPES),
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return redirect(AUTHORIZE_URL + "?" + urlencode(params))


@app.route("/callback")
def callback():
    error = request.args.get("error")
    if error:
        return f"X 授权未完成：{error}", 400

    code = request.args.get("code")
    returned_state = request.args.get("state")
    expected_state = session.pop("oauth_state", None)
    verifier = session.pop("code_verifier", None)

    if not code or not expected_state or returned_state != expected_state:
        return "授权验证失败，请返回首页重新连接。", 400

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
        )
        if not response.ok:
            return f"Token 交换失败，HTTP {response.status_code}。", 400

        token_data = response.json()
        TOKEN_FILE.write_text(json.dumps(token_data, indent=2), encoding="utf-8")
        TOKEN_FILE.chmod(0o600)
        return redirect("/?message=X%20账号授权成功")

    except requests.RequestException:
        return "连接 X 授权服务器失败。", 500


if __name__ == "__main__":
    print("X 收藏管理器正在启动...")
    print("请在同一 Wi-Fi 下使用 Mac 的局域网 IP 和端口 8765 访问")
    app.run(host="0.0.0.0", port=8765, debug=False, threaded=True)
