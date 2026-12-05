import csv
import io
import json
import re
import secrets
import time
from datetime import datetime, timezone

from database import database_session


MAX_IMPORT_BYTES = 8 * 1024 * 1024
USER_ID = re.compile(r"[1-9][0-9]{0,19}")
USERNAME = re.compile(r"[A-Za-z0-9_]{1,15}")
ARCHIVE_PREFIX = re.compile(r"^\s*window\.YTD\.following\.part([0-9]{1,6})\s*=\s*")
REVIEWS = {"unreviewed": "待整理", "keep": "保留", "unfollow": "待取关"}
CHANGES = {"added": "新增", "renamed": "账号改名", "missing": "本轮未出现", "returned": "重新出现"}


class ImportError(ValueError):
    pass


def read_following_files(files):
    accounts = {}
    size = 0
    duplicate_count = 0
    archive_parts = set()
    csv_count = 0
    for file in files:
        data = file.stream.read(MAX_IMPORT_BYTES - size + 1)
        size += len(data)
        if size > MAX_IMPORT_BYTES:
            raise ImportError("关注文件总大小不能超过 8 MB。请选解压后的关注文件。")
        try:
            source = data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ImportError("请使用 UTF-8 的关注归档或 CSV。") from exc

        prefix = ARCHIVE_PREFIX.match(source)
        if prefix:
            part = int(prefix[1])
            if part in archive_parts or csv_count:
                raise ImportError("请选同一份归档的关注文件，每个分卷只选一次。")
            archive_parts.add(part)
            try:
                records = json.loads(source[prefix.end():].strip().removesuffix(";"))
                if not isinstance(records, list):
                    raise TypeError
                rows = [{"id": row["following"]["accountId"]} for row in records]
            except (ValueError, KeyError, TypeError) as exc:
                raise ImportError("关注归档内容无效，请核对文件是否完整。") from exc
        elif file.filename.lower().endswith(".csv"):
            if archive_parts or csv_count:
                raise ImportError("每次请选择一份 CSV，或一组关注归档文件。")
            csv_count += 1
            reader = csv.DictReader(io.StringIO(source, newline=""), strict=True)
            try:
                headings = {heading.strip().lower(): heading for heading in (reader.fieldnames or [])}
            except csv.Error as exc:
                raise ImportError("CSV 格式无效。") from exc
            id_column = next((headings[key] for key in ("account_id", "user_id", "user id", "userid", "id")
                              if key in headings), None)
            if not id_column:
                raise ImportError("CSV 需要 account_id 或 user_id 列，请保留 X 的数字用户 ID。")

            def column(*names):
                return next((headings[name] for name in names if name in headings), "")

            name_column = column("display_name", "display name", "name")
            username_column = column("username", "handle", "screen_name")
            bio_column = column("bio", "description")
            try:
                rows = [{"id": row.get(id_column), "username": row.get(username_column),
                         "display_name": row.get(name_column), "bio": row.get(bio_column)}
                        for row in reader]
            except csv.Error as exc:
                raise ImportError("CSV 格式无效。") from exc
        else:
            raise ImportError("请选择 X 归档中的 data/following.js（含分卷），或带用户 ID 的 CSV。")

        for row in rows:
            user_id = str(row["id"]).strip()
            if not USER_ID.fullmatch(user_id):
                raise ImportError("有一条记录缺少有效的 X 用户 ID，尚未导入任何账号。")
            username = (row.get("username") or "").strip().removeprefix("@")
            item = {
                "user_id": user_id,
                "username": username if USERNAME.fullmatch(username) else "",
                "display_name": (row.get("display_name") or "").strip()[:160],
                "bio": (row.get("bio") or "").strip()[:1000],
            }
            if user_id in accounts:
                duplicate_count += 1
                item = {key: value or accounts[user_id][key] for key, value in item.items()}
            accounts[user_id] = item

    if not accounts and not archive_parts:
        raise ImportError("文件中没有关注账号。")
    archive = bool(archive_parts)
    contiguous = archive and min(archive_parts) == 0 and len(archive_parts) == max(archive_parts) + 1
    return {"accounts": list(accounts.values()), "can_compare": contiguous,
            "duplicates": duplicate_count}


def latest_import(conn):
    return conn.execute("SELECT * FROM following_imports ORDER BY id DESC LIMIT 1").fetchone()


def compare_import(conn, accounts):
    existing = {row["user_id"]: row for row in conn.execute(
        "SELECT user_id, username, listed FROM following_accounts"
    )}
    incoming = {item["user_id"]: item for item in accounts}
    changes = {key: [] for key in CHANGES}
    for user_id, item in incoming.items():
        current = existing.get(user_id)
        if current is None:
            changes["added"].append(user_id)
            continue
        if not current["listed"]:
            changes["returned"].append(user_id)
        if (current["username"] and item["username"]
                and current["username"].casefold() != item["username"].casefold()):
            changes["renamed"].append(user_id)
    changes["missing"] = [user_id for user_id, row in existing.items() if row["listed"] and user_id not in incoming]
    return changes


def stage_import(payload, previous_token):
    token = secrets.token_urlsafe(24)
    now = int(time.time())
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM following_import_previews WHERE created_at < ? OR token = ?",
                     (now - 3600, previous_token))
        last = latest_import(conn)
        conn.execute("INSERT INTO following_import_previews VALUES (?, ?, ?, ?)",
                     (token, now, last["id"] if last else 0, json.dumps(payload, ensure_ascii=False)))
        changes = compare_import(conn, payload["accounts"])
    return token, {key: len(ids) for key, ids in changes.items()}


def confirm_import(token, complete):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        pending = conn.execute("""
            SELECT * FROM following_import_previews WHERE token = ? AND created_at >= ?
        """, (token, int(time.time()) - 3600)).fetchone()
        if not pending:
            raise ImportError("预览已失效，请重新选择文件。")
        last = latest_import(conn)
        if pending["base_import"] != (last["id"] if last else 0):
            raise ImportError("关注清单已经更新，请重新预览。")
        payload = json.loads(pending["payload"])
        if complete and not payload["can_compare"]:
            raise ImportError("当前文件不能作为完整归档核对。")
        accounts = payload["accounts"]
        if not accounts and not complete:
            raise ImportError("空归档须确认是最新的完整清单，才能记录关注变化。")

        changes = compare_import(conn, accounts)
        if not complete:
            changes["missing"] = []
            changes["returned"] = []
        counts = {key: len(ids) for key, ids in changes.items()}
        counts["total"] = len(accounts)
        cursor = conn.execute("INSERT INTO following_imports (imported_at, complete, counts) VALUES (?, ?, ?)",
                              (datetime.now(timezone.utc).isoformat(), int(complete), json.dumps(counts)))
        import_id = cursor.lastrowid
        conn.executemany("""
            INSERT INTO following_accounts (user_id, username, display_name, bio)
            VALUES (:user_id, :username, :display_name, :bio)
            ON CONFLICT(user_id) DO UPDATE SET
                username = COALESCE(NULLIF(excluded.username, ''), following_accounts.username),
                display_name = COALESCE(NULLIF(excluded.display_name, ''), following_accounts.display_name),
                bio = COALESCE(NULLIF(excluded.bio, ''), following_accounts.bio)
        """, accounts)
        for kind, ids in changes.items():
            conn.executemany("""
                UPDATE following_accounts SET changed_import = ?, change_kind = ?,
                    listed = CASE ? WHEN 'missing' THEN 0 WHEN 'returned' THEN 1 ELSE listed END
                WHERE user_id = ?
            """, [(import_id, kind, kind, user_id) for user_id in ids])
        conn.execute("DELETE FROM following_import_previews WHERE token = ?", (token,))


def accounts_and_groups():
    with database_session() as conn:
        conn.execute("BEGIN")
        accounts = {row["user_id"]: dict(row) for row in conn.execute("SELECT * FROM following_accounts")}
        groups = conn.execute("SELECT id, name FROM following_groups ORDER BY name_key").fetchall()
        last = latest_import(conn)
        for item in accounts.values():
            item["groups"] = []
        for member in conn.execute("SELECT user_id, group_id FROM following_group_members"):
            accounts[member["user_id"]]["groups"].append(member["group_id"])
        if last:
            last = dict(last)
            last["counts"] = json.loads(last["counts"])
        return accounts, {group["id"]: group["name"] for group in groups}, last


def following_ids():
    with database_session() as conn:
        return {row["user_id"] for row in conn.execute("SELECT user_id FROM following_accounts")}


def create_group(name):
    with database_session() as conn:
        conn.execute("INSERT INTO following_groups (name, name_key) VALUES (?, ?)", (name, name.casefold()))


def update_group(group_id, name):
    with database_session() as conn:
        if name is None:
            result = conn.execute("DELETE FROM following_groups WHERE id = ?", (group_id,))
        else:
            result = conn.execute("UPDATE following_groups SET name = ?, name_key = ? WHERE id = ?",
                                  (name, name.casefold(), group_id))
        return bool(result.rowcount)


def edit_accounts(ids, action, *, group_id=None, review=None, note=None):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if action == "notes":
            conn.execute("UPDATE following_accounts SET note = ?, review = ? WHERE user_id = ?",
                         (note, review, ids[0]))
        elif action == "review":
            conn.execute("UPDATE following_accounts SET review = ? WHERE user_id IN (SELECT value FROM json_each(?))",
                         (review, json.dumps(ids)))
        else:
            if not conn.execute("SELECT 1 FROM following_groups WHERE id = ?", (group_id,)).fetchone():
                return False
            if action == "add":
                conn.execute("""
                    INSERT OR IGNORE INTO following_group_members (user_id, group_id)
                    SELECT user_id, ? FROM following_accounts WHERE user_id IN (SELECT value FROM json_each(?))
                """, (group_id, json.dumps(ids)))
            else:
                conn.execute("""
                    DELETE FROM following_group_members WHERE group_id = ? AND user_id IN (SELECT value FROM json_each(?))
                """, (group_id, json.dumps(ids)))
    return True
