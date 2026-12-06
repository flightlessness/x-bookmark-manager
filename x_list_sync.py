import json
import threading
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

import requests

from database import database_session
from following import USER_ID


LIST_SCOPES = ("tweet.read", "users.read", "list.read", "list.write", "offline.access")
TOKEN_LOCK = threading.Lock()
API_BASE = "https://api.x.com/2"


class ListSyncError(RuntimeError):
    pass


def read_tokens(path):
    try:
        tokens = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return tokens if isinstance(tokens, dict) else {}


def save_tokens(path, tokens):
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                            prefix=".token-", delete=False) as handle:
        temp_path = Path(handle.name)
        try:
            json.dump(tokens, handle)
            handle.close()
            temp_path.replace(path)
        finally:
            with suppress(FileNotFoundError):
                temp_path.unlink()


def save_list_tokens(path, tokens, scopes):
    if not isinstance(tokens, dict) or not isinstance(tokens.get("access_token"), str) or not tokens["access_token"]:
        raise ListSyncError("X 没有返回有效的 List 访问令牌。")
    try:
        lifetime = int(tokens["expires_in"])
        granted = tokens.get("scope", scopes)
        if not isinstance(granted, str) or not {"list.read", "list.write"} <= set(granted.split()):
            raise ListSyncError("X 未授予 List 的读取和写入权限。")
        if lifetime <= 0:
            raise ValueError
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        raise ListSyncError("X 返回的 List 令牌有效期无效。") from exc

    tokens = tokens | {"expires_at": time.time() + lifetime, "scope": granted}
    save_tokens(path, tokens)
    return tokens


def access_token(path, client_id, token_url):
    with TOKEN_LOCK:
        tokens = read_tokens(path)
        scope = tokens.get("scope")
        if not isinstance(scope, str) or not {"list.read", "list.write"} <= set(scope.split()):
            raise ListSyncError("请在 Mac 上连接或重新授权 X List。")
        try:
            if tokens.get("access_token") and float(tokens["expires_at"]) > time.time() + 30:
                return tokens["access_token"]
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        if not client_id or not tokens.get("refresh_token"):
            raise ListSyncError("请在 Mac 上连接或重新授权 X List。")
        try:
            response = requests.post(token_url, data={
                "grant_type": "refresh_token", "client_id": client_id, "refresh_token": tokens["refresh_token"],
            }, timeout=20, allow_redirects=False)
            if response.status_code in (400, 401, 403):
                raise ListSyncError("X 拒绝刷新 List 授权，请在 Mac 上重新连接。")
            if not response.ok:
                raise ListSyncError(f"暂时无法刷新 X List 授权（HTTP {response.status_code}）。")
            refreshed = response.json()
            if isinstance(refreshed, dict):
                refreshed.setdefault("refresh_token", tokens["refresh_token"])
            return save_list_tokens(path, refreshed, tokens.get("scope", ""))["access_token"]
        except (requests.RequestException, ValueError) as exc:
            raise ListSyncError("无法刷新 X List 授权，请稍后重试。") from exc


class XListsClient:
    def __init__(self, token):
        self.token = token

    def request(self, method, path, *, missing_ok=False, **kwargs):
        try:
            response = requests.request(method, API_BASE + path, headers={
                "Authorization": f"Bearer {self.token}",
            }, timeout=20, allow_redirects=False, **kwargs)
        except requests.RequestException as exc:
            raise ListSyncError("无法连接 X List 接口，请稍后核对并重试。") from exc
        if response.status_code == 401:
            raise ListSyncError("X List 授权无效，请在 Mac 上重新连接。")
        if response.status_code == 402:
            raise ListSyncError("X API 积分不足或未启用计费。")
        if response.status_code == 403:
            raise ListSyncError("X 拒绝了操作，请检查 List 归属和开发者权限。")
        if response.status_code == 429:
            raise ListSyncError("X API 请求达到限额，请稍后重试。")
        if response.status_code == 404:
            if missing_ok:
                return {}
            raise ListSyncError("X 找不到该 List 或账号，或当前授权无法访问。")
        if response.status_code != 200:
            raise ListSyncError(f"X List 请求未确认成功（HTTP {response.status_code}）。")
        try:
            body = response.json()
        except ValueError as exc:
            raise ListSyncError("X List 返回了无法读取的结果。") from exc
        if not isinstance(body, dict) or body.get("errors"):
            raise ListSyncError("X List 返回了错误或不完整的数据。")
        return body

    def owner_id(self):
        data = self.request("GET", "/users/me").get("data")
        user_id = data.get("id") if isinstance(data, dict) else None
        if not isinstance(user_id, str) or not USER_ID.fullmatch(user_id):
            raise ListSyncError("无法确认当前授权的 X 账号。")
        return user_id

    def owned_list(self, list_id, owner_id):
        data = self.request("GET", f"/lists/{list_id}", params={"list.fields": "owner_id,private"}).get("data")
        if not isinstance(data, dict) or data.get("id") != list_id or data.get("owner_id") != owner_id:
            raise ListSyncError("只能绑定当前授权账号自己创建的 X List。")
        name = data.get("name")
        return (name if isinstance(name, str) and name else list_id), data.get("private") is True

    def member_pages(self, list_id):
        params = {"max_results": 100}
        cursors = set()
        for _ in range(100):
            body = self.request("GET", f"/lists/{list_id}/members", params=dict(params))
            rows = body.get("data", [])
            meta = body.get("meta")
            if not isinstance(rows, list) or not isinstance(meta, dict) or meta.get("result_count") != len(rows):
                raise ListSyncError("X List 分页不完整，请重新预览。")
            ids = set()
            for row in rows:
                user_id = row.get("id") if isinstance(row, dict) else None
                if not isinstance(user_id, str) or not USER_ID.fullmatch(user_id):
                    raise ListSyncError("X List 返回了无效的成员资料。")
                ids.add(user_id)
            yield ids

            token = meta.get("next_token")
            if token is None:
                return
            if not isinstance(token, str) or not token or token in cursors:
                raise ListSyncError("X List 分页游标无效，请重新预览。")
            cursors.add(token)
            params["pagination_token"] = token
        raise ListSyncError("X List 分页未完整结束，请稍后重新预览。")

    def contains(self, list_id, user_id):
        return any(user_id in page for page in self.member_pages(list_id))

    def apply(self, job):
        list_id, user_id = job["list_id"], job["user_id"]
        if job["action"] == "remove" and (not job["managed"] or not job["sync_removals"]):
            return bool(job["managed"])
        if self.owner_id() != job["owner_id"]:
            raise ListSyncError("当前授权账号与绑定 List 的账号不一致。")

        if job["action"] == "add":
            if self.contains(list_id, user_id):
                return bool(job["managed"])
            data = self.request("POST", f"/lists/{list_id}/members", json={"user_id": user_id}).get("data")
            if not isinstance(data, dict) or data.get("is_member") is not True:
                raise ListSyncError("X 没有确认已添加该成员，请重新预览。")
            return True

        data = self.request("DELETE", f"/lists/{list_id}/members/{user_id}", missing_ok=True).get("data")
        if not (isinstance(data, dict) and data.get("is_member") is False) and self.contains(list_id, user_id):
            raise ListSyncError("X 没有确认已移除该成员，请重新预览。")
        return False


def bind(group_id, list_id, owner_id, name, sync_removals):
    with database_session() as conn:
        conn.execute("""
            INSERT INTO following_list_bindings (group_id, list_id, owner_id, list_name, sync_removals)
            VALUES (?, ?, ?, ?, ?)
        """, (group_id, list_id, owner_id, name, sync_removals))


def binding_details(group_id):
    with database_session() as conn:
        conn.execute("BEGIN")
        group = conn.execute("SELECT id, name FROM following_groups WHERE id = ?", (group_id,)).fetchone()
        binding = conn.execute("SELECT * FROM following_list_bindings WHERE group_id = ?", (group_id,)).fetchone()
        members = conn.execute("""
            SELECT a.user_id, a.username, a.display_name FROM following_group_members m
            JOIN following_accounts a ON a.user_id = m.user_id WHERE m.group_id = ?
            ORDER BY a.display_name, a.username, a.user_id
        """, (group_id,)).fetchall()
        return group, binding, members


def list_overview():
    with database_session() as conn:
        conn.execute("BEGIN")
        groups = {row["id"]: row["name"] for row in conn.execute(
            "SELECT id, name FROM following_groups ORDER BY name_key"
        )}
        bindings = {row["group_id"]: row for row in conn.execute("SELECT * FROM following_list_bindings")}
        jobs = conn.execute("""
            SELECT j.*, g.name AS group_name, COALESCE(NULLIF(a.display_name, ''), NULLIF(a.username, ''), j.user_id) AS label
            FROM following_list_jobs j
            JOIN following_groups g ON g.id = j.group_id
            JOIN following_accounts a ON a.user_id = j.user_id
            ORDER BY CASE j.status WHEN 'running' THEN 0 WHEN 'error' THEN 1 WHEN 'pending' THEN 2 ELSE 3 END,
                     j.updated_at DESC
            LIMIT 60
        """).fetchall()
        return groups, bindings, jobs


def queue_change(conn, group_id, user_id, action):
    binding = conn.execute("SELECT * FROM following_list_bindings WHERE group_id = ?", (group_id,)).fetchone()
    if not binding or (action == "remove" and not binding["sync_removals"]):
        return False
    if action == "remove":
        existing = conn.execute("""
            SELECT managed, status FROM following_list_jobs WHERE group_id = ? AND user_id = ?
        """, (group_id, user_id)).fetchone()
        if not existing or (not existing["managed"] and existing["status"] != "running"):
            return False
    conn.execute("""
        INSERT INTO following_list_jobs (group_id, user_id, action, status, updated_at)
        VALUES (?, ?, ?, 'pending', ?)
        ON CONFLICT(group_id, user_id) DO UPDATE SET
            action = excluded.action, revision = revision + 1,
            status = CASE WHEN status = 'running' THEN status ELSE 'pending' END,
            error = '', updated_at = excluded.updated_at
    """, (group_id, user_id, action, timestamp()))
    return True


def claim():
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            UPDATE following_list_jobs AS j SET status = 'done', error = ''
            WHERE j.status = 'pending'
              AND (j.action = 'add') <> EXISTS (
                SELECT 1 FROM following_group_members m WHERE m.group_id = j.group_id AND m.user_id = j.user_id
              )
        """)
        row = conn.execute("""
            SELECT j.*, b.list_id, b.owner_id, b.sync_removals
            FROM following_list_jobs j JOIN following_list_bindings b ON b.group_id = j.group_id
            WHERE j.status = 'pending' ORDER BY j.updated_at LIMIT 1
        """).fetchone()
        if row:
            conn.execute("UPDATE following_list_jobs SET status = 'running' WHERE group_id = ? AND user_id = ?",
                         (row["group_id"], row["user_id"]))
        return row


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def finish(job, managed, error):
    with database_session() as conn:
        conn.execute("""
            UPDATE following_list_jobs
            SET managed = ?, status = CASE WHEN revision != ? THEN 'pending' ELSE ? END,
                error = CASE WHEN revision != ? THEN '' ELSE ? END, updated_at = ?
            WHERE group_id = ? AND user_id = ?
        """, (managed, job["revision"], "error" if error else "done", job["revision"],
              error, timestamp(), job["group_id"], job["user_id"]))


def queue_member(group_id, user_id, list_id):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        member = conn.execute("""
            SELECT 1 FROM following_group_members m
            JOIN following_list_bindings b ON b.group_id = m.group_id
            WHERE m.group_id = ? AND m.user_id = ? AND b.list_id = ?
        """, (group_id, user_id, list_id)).fetchone()
        return bool(member and queue_change(conn, group_id, user_id, "add"))


def retry_job(group_id, user_id):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute("""
            SELECT j.status, EXISTS(
                SELECT 1 FROM following_group_members m WHERE m.group_id = j.group_id AND m.user_id = j.user_id
            ) AS belongs
            FROM following_list_jobs j WHERE j.group_id = ? AND j.user_id = ?
        """, (group_id, user_id)).fetchone()
        return bool(job and job["status"] in ("error", "pending") and
                    queue_change(conn, group_id, user_id, "add" if job["belongs"] else "remove"))


def change_binding(group_id, *, unbind=False, sync_removals=False):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM following_list_jobs WHERE group_id = ? AND status = 'running'",
                        (group_id,)).fetchone():
            return False
        if unbind:
            cursor = conn.execute("DELETE FROM following_list_bindings WHERE group_id = ?", (group_id,))
        else:
            cursor = conn.execute("UPDATE following_list_bindings SET sync_removals = ? WHERE group_id = ?",
                                  (sync_removals, group_id))
            if not sync_removals:
                conn.execute("""
                    UPDATE following_list_jobs SET status = 'done', error = ''
                    WHERE group_id = ? AND action = 'remove' AND status IN ('pending', 'error')
                """, (group_id,))
        return bool(cursor.rowcount)


def recover_interrupted():
    with database_session() as conn:
        conn.execute("""
            UPDATE following_list_jobs SET status = 'error', error = '上次处理被中断，请先预览并核对 X List。'
            WHERE status = 'running'
        """)
