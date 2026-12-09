"""Mirror the local archive to the owner's Site. Never opens X or modifies SQLite."""
import argparse
import hashlib
import json
import logging
import re
import sqlite3
import time
import threading
from collections import Counter
from contextlib import closing
from itertools import groupby
from pathlib import Path

import requests
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
SITE = "https://flightlessness-x-archive.slowvine16.chatgpt.site"
ENABLED = ROOT / ".env.sites-enabled"
IMAGE = re.compile(r"[0-9a-f]{64}\.(?:jpg|png|gif|webp|avif)")
POST_FIELDS = """tweet_id text author_id author_name author_username author_avatar created_at url
category category_id tags imported_at source_order thumbnail_url media_type metadata_status
metadata_error article_cover_url article_title article_url x_bookmark_rank metadata_failed_at
content_type category_manual x_post_unavailable_reason x_deleted_confirmed_at""".split()


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root=ROOT):
    media = root / "bookmark_media"
    files = {p.name: p for p in media.glob("*") if IMAGE.fullmatch(p.name) and p.is_file() and not p.is_symlink()}
    media_keys = {name.split(".")[0]: name for name in files}
    rows = {}

    def put(kind, key, data):
        payload = encode(data)
        rows[kind, str(key)] = (sha(payload.encode()), payload)

    def post(data):
        result = {k: data[k] for k in POST_FIELDS if k in data}
        if "x_post_unavailable_reason" not in result and result.get("x_deleted_confirmed_at"):
            result["x_post_unavailable_reason"] = "deleted"
        for key, url in [("cover_file", result.get("article_cover_url") or result.get("thumbnail_url")),
                         ("avatar_file", result.get("author_avatar"))]:
            if url:
                result[key] = media_keys.get(sha(url.encode()))
        return result

    def add_author(data):
        key = data.get("author_id") or data.get("author_username") or data.get("author_name")
        if key:
            put("author", key, {k: data.get(k) for k in ("author_id", "author_name", "author_username", "author_avatar", "avatar_file")})

    uri = (root / "bookmarks.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        for row in db.execute("SELECT tweet_id, bookmark_data, deleted_at, x_sync_status, x_sync_error FROM deleted_bookmarks ORDER BY deleted_at,tweet_id"):
            item = post(json.loads(row["bookmark_data"]))
            add_author(item)
            item.update({k: row[k] for k in ("deleted_at", "x_sync_status", "x_sync_error")})
            put("trash", row["tweet_id"], item)
        for row in db.execute("SELECT * FROM bookmarks ORDER BY imported_at,tweet_id"):
            item = post(dict(row))
            add_author(item)
            put("bookmark", row["tweet_id"], item)
        for kind, table, columns, key in [
            ("category", "bookmark_categories", "id,name", "id"),
            ("account", "following_accounts", "user_id,username,display_name,bio,note,review,listed,changed_import,change_kind", "user_id"),
            ("group", "following_groups", "id,name", "id"),
            ("member", "following_group_members", "user_id,group_id", None),
        ]:
            for row in db.execute(f"SELECT {columns} FROM {table}"):
                put(kind, row[key] if key else f"{row['user_id']}:{row['group_id']}", dict(row))
    return rows, files


class Site:
    def __init__(self):
        config = dotenv_values(ROOT / ".env.sites")
        if config.get("SITES_ORIGIN") != SITE:
            raise ValueError("Mac 上传地址与私有站点不符")
        self.headers = {"OAI-Sites-Authorization": "Bearer " + config["SITES_SERVICE_TOKEN"],
                        "X-Mac-Upload-Key": config["SITES_UPLOAD_KEY"]}
        self.http = requests.Session()

    def check_access(self, media=None):
        paths = ["/api/access-probe", "/", "/api/items", "/api/sync/manifest"]
        if media:
            paths.append("/media/" + media)
        for path in paths:
            result = self.http.get(SITE + path, allow_redirects=False, timeout=15)
            if result.status_code not in (301, 302, 303, 307, 308, 401, 403):
                raise RuntimeError("匿名访问检查未通过，未继续上传")

    def call(self, method, path, **kwargs):
        headers = self.headers | kwargs.pop("headers", {})
        response = self.http.request(method, SITE + "/api/sync/" + path, headers=headers,
                                     allow_redirects=False, timeout=(10, 45), **kwargs)
        if response.status_code != 200 or "application/json" not in response.headers.get("Content-Type", ""):
            raise RuntimeError(f"Sites 上传接口返回 HTTP {response.status_code}")
        return response.json()

    def manifest(self):
        found, cursor = {}, 0
        while True:
            part = self.call("GET", f"manifest?after={cursor}")["rows"]
            for row in part:
                found[row["kind"], row["id"]] = row["digest"]
            if len(part) < 500:
                return found
            cursor = part[-1]["cursor"]


def sample(rows):
    chosen = {}
    counts = Counter()
    for key in sorted(rows):
        if counts[key[0]] < 2:
            chosen[key] = rows[key]
            counts[key[0]] += 1
    return chosen


def send(site, rows, files, full):
    remote = site.manifest()
    changes = {}
    for (kind, key), (digest, payload) in rows.items():
        if remote.get((kind, key)) != digest:
            changes[kind, key] = dict(kind=kind, id=key, digest=digest, payload=payload)
    if full:
        for kind, key in remote.keys() - rows.keys():
            changes[kind, key] = dict(kind=kind, id=key, payload=None)
    for name, path in files.items():
        data = path.read_bytes()
        digest = sha(data)
        endpoint = "media/" + name
        if site.call("GET", endpoint)["digest"] != digest:
            site.call("PUT", endpoint, headers={"X-Content-SHA256": digest}, data=data)
            if site.call("GET", endpoint)["digest"] != digest:
                raise RuntimeError("R2 图片校验失败")
    # Keep the active bookmark and its trash transition in the same D1 batch.
    batch = []
    for _, group in groupby(sorted(changes.values(), key=lambda c: c["id"]), key=lambda c: c["id"]):
        group = list(group)
        if len(batch) + len(group) > 40:
            site.call("POST", "delta", json={"changes": batch})
            batch = []
        batch.extend(group)
    if batch:
        site.call("POST", "delta", json={"changes": batch})
    verified = site.manifest()
    if any(verified.get(k) != v[0] for k, v in rows.items()) or (full and verified.keys() != rows.keys()):
        raise RuntimeError("D1 记录复核失败")
    return len(changes)


def run(mode):
    if mode == "inspect":
        rows, files = snapshot()
        counts = dict(Counter(key[0] for key in rows))
        return {"本地记录": counts, "缓存图片": len(files)}
    import fcntl
    with (ROOT / ".env.sites-lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        # Build a fresh consistent SQLite snapshot after obtaining the uploader lock.
        rows, files = snapshot()
        fingerprint = sha(encode([sorted((k, v[0]) for k, v in rows.items()),
                                  sorted((name, sha(p.read_bytes())) for name, p in files.items())]).encode())
        previous = ENABLED.read_text().strip() if ENABLED.exists() else ""
        if mode == "auto" and (not previous or previous == fingerprint):
            return {"待上传变更": 0}
        site = Site()
        try:
            example_media = dict(sorted(files.items())[:1])
            site.check_access(next(iter(example_media), None))
            if not previous or mode == "sample":
                chosen = sample(rows)
                send(site, chosen, example_media, full=False)
                proof = site.call("POST", "verify", json={"keys": list(chosen), "media": list(example_media)})
                expected = {k: v[0] for k, v in chosen.items()}
                if {(k, i): d for k, i, d in proof["rows"]} != expected:
                    raise RuntimeError("样本正文和状态回读校验失败")
                if dict(proof["files"]) != {name: sha(p.read_bytes()) for name, p in example_media.items()}:
                    raise RuntimeError("样本图片字节回读校验失败")
                site.check_access(next(iter(example_media), None))
                if mode == "sample":
                    return {"已复核样本": len(chosen), "已复核图片": len(example_media)}
            n = send(site, rows, files, full=True)
            tmp = ENABLED.with_suffix(".sites-tmp")
            tmp.write_text(fingerprint)
            tmp.replace(ENABLED)
            return {"已复核记录": len(rows), "本轮变化": n, "已复核缓存图片": len(files)}
        finally:
            site.http.close()


def watch():
    while ENABLED.is_file():
        try:
            run("auto")
        except (OSError, ValueError, RuntimeError, sqlite3.Error, KeyError) as exc:
            logging.warning("Sites 增量上传未完成，稍后重试 (%s)", type(exc).__name__)
        time.sleep(60)


def start_if_enabled(db_path):
    if ENABLED.is_file() and Path(db_path).resolve() == ROOT / "bookmarks.db":
        threading.Thread(target=watch, name="sites-upload", daemon=True).start()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inspect", "sample", "sync"))
    args = parser.parse_args()
    print(encode(run(args.mode)))
