import sqlite3
import json
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

DB_PATH = Path(__file__).parent / "bookmarks.db"
CONTENT_TYPE_NAMES = {"text": "文字", "photo": "图文", "video": "视频", "article": "文章"}


def get_connection():
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 10000")
    return conn


@contextmanager
def database_session():
    with closing(get_connection()) as conn, conn:
        yield conn


def lan_password_required():
    with closing(get_connection()) as conn:
        row = conn.execute("SELECT password_required FROM lan_access_settings WHERE id = 1").fetchone()
        return row is None or bool(row["password_required"])


def set_lan_password_required(required):
    with database_session() as conn:
        conn.execute("""
            INSERT INTO lan_access_settings (id, password_required) VALUES (1, ?)
            ON CONFLICT(id) DO UPDATE SET password_required = excluded.password_required
        """, (int(required),))


def tailscale_password_required():
    with closing(get_connection()) as conn:
        row = conn.execute(
            "SELECT tailscale_password_required FROM lan_access_settings WHERE id = 1"
        ).fetchone()
        return row is None or bool(row["tailscale_password_required"])


def set_tailscale_password_required(required):
    with database_session() as conn:
        conn.execute("""
            INSERT INTO lan_access_settings (id, password_required, tailscale_password_required)
            VALUES (1, 1, ?)
            ON CONFLICT(id) DO UPDATE SET tailscale_password_required = excluded.tailscale_password_required
        """, (int(required),))


def init_db():
    init_deleted_db()
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS following_accounts (
                user_id TEXT PRIMARY KEY NOT NULL,
                username TEXT NOT NULL DEFAULT '',
                display_name TEXT NOT NULL DEFAULT '',
                bio TEXT NOT NULL DEFAULT '',
                note TEXT NOT NULL DEFAULT '',
                review TEXT NOT NULL DEFAULT 'unreviewed'
                    CHECK (review IN ('unreviewed', 'keep', 'unfollow')),
                listed INTEGER NOT NULL DEFAULT 1 CHECK (listed IN (0, 1)),
                changed_import INTEGER,
                change_kind TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS following_groups (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL UNIQUE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS following_group_members (
                user_id TEXT NOT NULL REFERENCES following_accounts(user_id) ON DELETE CASCADE,
                group_id INTEGER NOT NULL REFERENCES following_groups(id) ON DELETE CASCADE,
                PRIMARY KEY (user_id, group_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS following_list_bindings (
                group_id INTEGER PRIMARY KEY REFERENCES following_groups(id) ON DELETE CASCADE,
                list_id TEXT NOT NULL UNIQUE,
                owner_id TEXT NOT NULL,
                list_name TEXT NOT NULL,
                sync_removals INTEGER NOT NULL DEFAULT 0 CHECK(sync_removals IN (0, 1))
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS following_list_jobs (
                group_id INTEGER NOT NULL REFERENCES following_list_bindings(group_id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES following_accounts(user_id) ON DELETE CASCADE,
                action TEXT NOT NULL CHECK(action IN ('add', 'remove')),
                status TEXT NOT NULL CHECK(status IN ('pending', 'running', 'done', 'error')),
                managed INTEGER NOT NULL DEFAULT 0 CHECK(managed IN (0, 1)),
                revision INTEGER NOT NULL DEFAULT 1,
                error TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY(group_id, user_id)
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS following_imports (
                id INTEGER PRIMARY KEY,
                imported_at TEXT NOT NULL,
                complete INTEGER NOT NULL,
                counts TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS following_import_previews (
                token TEXT PRIMARY KEY NOT NULL,
                created_at INTEGER NOT NULL,
                base_import INTEGER NOT NULL,
                payload TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS lan_access_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                password_required INTEGER NOT NULL CHECK (password_required IN (0, 1)),
                tailscale_password_required INTEGER NOT NULL DEFAULT 1
                    CHECK (tailscale_password_required IN (0, 1))
            )
        """)
        lan_columns = {row["name"] for row in conn.execute("PRAGMA table_info(lan_access_settings)")}
        if "tailscale_password_required" not in lan_columns:
            conn.execute("""
                ALTER TABLE lan_access_settings
                ADD COLUMN tailscale_password_required INTEGER NOT NULL DEFAULT 1
                    CHECK (tailscale_password_required IN (0, 1))
            """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bookmark_categories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL UNIQUE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS bookmarks (
                tweet_id TEXT PRIMARY KEY,
                text TEXT NOT NULL DEFAULT '',
                author_id TEXT DEFAULT '',
                author_name TEXT DEFAULT '',
                created_at TEXT DEFAULT '',
                url TEXT DEFAULT '',
                category TEXT DEFAULT '',
                tags TEXT DEFAULT '',
                source_order INTEGER DEFAULT 0,
                imported_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(bookmarks)")
        }

        migrations = {
            "source_order": "INTEGER DEFAULT 0",
            "author_username": "TEXT DEFAULT ''",
            "author_avatar": "TEXT DEFAULT ''",
            "thumbnail_url": "TEXT DEFAULT ''",
            "article_cover_url": "TEXT DEFAULT ''",
            "article_title": "TEXT DEFAULT ''",
            "article_url": "TEXT DEFAULT ''",
            "media_type": "TEXT DEFAULT ''",
            "metadata_status": "TEXT DEFAULT 'pending'",
            "metadata_error": "TEXT DEFAULT ''",
            "metadata_failed_at": "TEXT",
            "metadata_skip_reason": "TEXT",
            "category_id": "INTEGER REFERENCES bookmark_categories(id) ON DELETE SET NULL",
            "content_type": "TEXT",
            "category_manual": "INTEGER NOT NULL DEFAULT 0",
            "x_bookmark_rank": "INTEGER",
            "x_bookmark_account": "TEXT",
            "x_post_unavailable_reason": "TEXT",
        }

        for name, definition in migrations.items():
            if name not in columns:
                conn.execute(
                    f"ALTER TABLE bookmarks ADD COLUMN {name} {definition}"
                )
        if "x_post_unavailable_reason" not in columns and "x_deleted_confirmed_at" in columns:
            conn.execute("""
                UPDATE bookmarks SET x_post_unavailable_reason = 'deleted'
                WHERE x_deleted_confirmed_at IS NOT NULL
            """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS last_fetch_failures (
                tweet_id TEXT PRIMARY KEY REFERENCES bookmarks(tweet_id) ON DELETE CASCADE
            )
        """)
        if "category_id" not in columns:
            migrate_category_names(conn)
        if "content_type" not in columns:
            for row in conn.execute("SELECT tweet_id FROM bookmarks").fetchall():
                classify_bookmark(conn, row["tweet_id"])

        conn.execute("""
            CREATE TABLE IF NOT EXISTS x_bookmark_order_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                observed_at TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS x_bookmark_sync_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                observed_at TEXT NOT NULL,
                head_ids TEXT NOT NULL
            )
        """)

        conn.execute("""
            CREATE TABLE IF NOT EXISTS x_sync_identity (
                id INTEGER PRIMARY KEY CHECK (id = 1), account TEXT NOT NULL
            )
        """)
        # v0.2.0 stored the handle on individual bookmarks. Never guess between owners.
        conn.execute("""
            INSERT OR IGNORE INTO x_sync_identity (id, account)
            SELECT 1, MIN(lower(x_bookmark_account)) FROM bookmarks
            WHERE x_bookmark_account <> '' HAVING COUNT(DISTINCT lower(x_bookmark_account)) = 1
        """)


def category_id_for_name(conn, name):
    key = name.casefold()
    conn.execute("""
        INSERT INTO bookmark_categories (name, name_key) VALUES (?, ?)
        ON CONFLICT(name_key) DO NOTHING
    """, (name, key))
    return conn.execute("SELECT id FROM bookmark_categories WHERE name_key = ?", (key,)).fetchone()[0]


def classify_bookmark(conn, tweet_id):
    item = conn.execute("""
        SELECT content_type, category_id, category_manual, metadata_status,
               article_url, article_title, article_cover_url, media_type, thumbnail_url,
               EXISTS (
                   SELECT 1 FROM deleted_bookmarks AS deleted
                   WHERE deleted.tweet_id = bookmarks.tweet_id AND deleted.x_sync_status = 'pending'
               ) AS pending_delete
        FROM bookmarks WHERE tweet_id = ?
    """, (tweet_id,)).fetchone()
    if item is None or item["pending_delete"]:
        return

    if item["article_url"] or item["article_title"] or item["article_cover_url"]:
        kind = "article"
    elif item["media_type"] in {"video", "gif", "animated_gif"}:
        kind = "video"
    elif item["media_type"] == "photo" or item["thumbnail_url"]:
        kind = "photo"
    elif item["metadata_status"] == "success":
        kind = "text"
    else:
        return

    category_id = item["category_id"]
    if category_id is None and not item["category_manual"] and not item["content_type"]:
        category_id = category_id_for_name(conn, CONTENT_TYPE_NAMES[kind])
    conn.execute("UPDATE bookmarks SET content_type = ?, category_id = ? WHERE tweet_id = ?",
                 (kind, category_id, tweet_id))


def migrate_category_names(conn):
    for row in conn.execute("SELECT DISTINCT category FROM bookmarks WHERE category <> ''").fetchall():
        name = row["category"].strip()
        if name:
            category_id = category_id_for_name(conn, name)
            conn.execute("UPDATE bookmarks SET category_id = ? WHERE category = ?", (category_id, row["category"]))

    for row in conn.execute("SELECT tweet_id, bookmark_data FROM deleted_bookmarks").fetchall():
        try:
            snapshot = json.loads(row["bookmark_data"])
        except (TypeError, ValueError):
            continue
        name = snapshot.get("category") if isinstance(snapshot, dict) else None
        if isinstance(name, str) and name.strip():
            snapshot["category_id"] = category_id_for_name(conn, name.strip())
            conn.execute("UPDATE deleted_bookmarks SET bookmark_data = ? WHERE tweet_id = ?",
                         (json.dumps(snapshot, ensure_ascii=False), row["tweet_id"]))


def import_links(links):
    """Insert in a single transaction. Preserve the first URL, order and existing metadata."""
    with database_session() as conn:
        return conn.executemany("""
            INSERT INTO bookmarks (tweet_id, url, source_order)
            VALUES (?, ?, ?) ON CONFLICT(tweet_id) DO NOTHING
        """, links).rowcount


def get_bookmark_batch(ids):
    if not ids:
        return []
    with database_session() as conn:
        slots = ",".join("?" for _ in ids)
        rows = conn.execute(f"SELECT * FROM bookmarks WHERE tweet_id IN ({slots})", ids)
        by_id = {row["tweet_id"]: dict(row) for row in rows}
    return [by_id[i] for i in ids if i in by_id]


def save_bookmark(bookmark):
    with database_session() as conn:
        category = (bookmark.get("category") or "").strip()
        category_id = category_id_for_name(conn, category) if category else None
        conn.execute("""
            INSERT INTO bookmarks (
                tweet_id, text, author_id, author_name,
                created_at, url, category, tags, source_order, category_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(tweet_id) DO UPDATE SET
                url = excluded.url,
                source_order = CASE
                    WHEN excluded.source_order > 0
                    THEN excluded.source_order
                    ELSE bookmarks.source_order
                END
        """, (
            bookmark.get("tweet_id", ""),
            bookmark.get("text", ""),
            bookmark.get("author_id", ""),
            bookmark.get("author_name", ""),
            bookmark.get("created_at", ""),
            bookmark.get("url", ""),
            category,
            bookmark.get("tags", ""),
            bookmark.get("source_order", 0),
            category_id,
        ))


def get_bookmark_categories():
    with database_session() as conn:
        return [dict(row) for row in conn.execute("SELECT id, name FROM bookmark_categories ORDER BY name_key")]


def create_bookmark_category(name):
    with database_session() as conn:
        cursor = conn.execute("INSERT INTO bookmark_categories (name, name_key) VALUES (?, ?)", (name, name.casefold()))
        return cursor.lastrowid


def rename_bookmark_category(category_id, name):
    with database_session() as conn:
        cursor = conn.execute("UPDATE bookmark_categories SET name = ?, name_key = ? WHERE id = ?",
                              (name, name.casefold(), category_id))
        return bool(cursor.rowcount)


def delete_bookmark_category(category_id):
    with database_session() as conn:
        return bool(conn.execute("DELETE FROM bookmark_categories WHERE id = ?", (category_id,)).rowcount)


def assign_bookmark_category(tweet_ids, category_id):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if category_id is not None and not conn.execute(
            "SELECT 1 FROM bookmark_categories WHERE id = ?", (category_id,),
        ).fetchone():
            return None
        available = conn.execute("""
            SELECT tweet_id, category_id FROM bookmarks
            WHERE tweet_id IN (SELECT value FROM json_each(?))
              AND NOT EXISTS (
                  SELECT 1 FROM deleted_bookmarks AS deleted
                  WHERE deleted.tweet_id = bookmarks.tweet_id AND deleted.x_sync_status = 'pending'
              )
        """, (json.dumps(list(tweet_ids)),)).fetchall()
        conn.execute("""
            UPDATE bookmarks SET category_id = ?, category_manual = 1
            WHERE tweet_id IN (SELECT value FROM json_each(?))
        """, (category_id, json.dumps([row["tweet_id"] for row in available])))
        return [row["tweet_id"] for row in available if row["category_id"] != category_id]


def get_bookmark_category_counts():
    with database_session() as conn:
        return {row["category_id"]: row["total"] for row in conn.execute("""
            SELECT category_id, COUNT(*) AS total FROM bookmarks GROUP BY category_id
        """)}


def update_metadata(tweet_id, metadata, *, batch_failure=False):
    allowed_fields = {
        "text",
        "author_id",
        "author_name",
        "author_username",
        "author_avatar",
        "created_at",
        "url",
        "thumbnail_url",
        "article_cover_url",
        "article_title",
        "article_url",
        "media_type",
        "metadata_status",
        "metadata_error",
        "metadata_skip_reason",
    }

    values_by_field = {field: value for field, value in metadata.items() if field in allowed_fields}
    if "metadata_status" in values_by_field:
        values_by_field["metadata_failed_at"] = (
            datetime.now(timezone.utc).isoformat(timespec="microseconds")
            if values_by_field["metadata_status"] == "error" else None
        )

    if not values_by_field:
        return

    assignments = ", ".join(
        f"{field} = ?" for field in values_by_field
    )
    values = list(values_by_field.values())
    values.append(tweet_id)

    with database_session() as conn:
        conn.execute(
            f"""
            UPDATE bookmarks
            SET {assignments}
            WHERE tweet_id = ?
            """,
            values
        )
        if batch_failure:
            conn.execute("""
                INSERT OR IGNORE INTO last_fetch_failures
                SELECT tweet_id FROM bookmarks WHERE tweet_id = ? AND metadata_status = 'error'
            """, (tweet_id,))
        if metadata.get("metadata_status") == "success":
            conn.execute("DELETE FROM last_fetch_failures WHERE tweet_id = ?", (tweet_id,))
            classify_bookmark(conn, tweet_id)

def get_bookmark_ids():
    with database_session() as conn:
        return {row["tweet_id"] for row in conn.execute("SELECT tweet_id FROM bookmarks")}


def remote_import_blocklist(conn, observed_at):
    return {
        row["tweet_id"] for row in conn.execute("""
            SELECT tweet_id FROM deleted_bookmarks
            WHERE x_sync_status IN ('pending', 'local_unavailable')
               OR (x_sync_status IN ('synced', 'removed_on_x', 'restored')
                   AND (unixepoch(?) IS NULL OR unixepoch(?) <= unixepoch(deleted_at)))
        """, (observed_at, observed_at))
    }


def get_remote_import_blocklist(observed_at):
    with database_session() as conn:
        return remote_import_blocklist(conn, observed_at)


class SyncAccountError(ValueError):
    pass


def _library_account(conn):
    owners = conn.execute("""
        SELECT account FROM x_sync_identity
        UNION SELECT lower(x_bookmark_account) FROM bookmarks WHERE x_bookmark_account <> ''
        LIMIT 2
    """).fetchall()
    if len(owners) > 1:
        raise SyncAccountError("此收藏库含多个 X 账号的记录，已暂停同步。请备份后使用单账号收藏库。")
    return owners[0][0] if owners else None


def library_account():
    with database_session() as conn:
        return _library_account(conn)


def get_x_bookmark_sync_head():
    with database_session() as conn:
        row = conn.execute("SELECT head_ids FROM x_bookmark_sync_state WHERE id = 1").fetchone()
        return json.loads(row["head_ids"]) if row is not None else []


def get_tracked_x_bookmarks():
    with database_session() as conn:
        return {
            row["tweet_id"]: dict(row)
            for row in conn.execute("""
                SELECT tweet_id, x_bookmark_account, author_username,
                       COALESCE(x_post_unavailable_reason, metadata_skip_reason) AS x_post_unavailable_reason FROM bookmarks
                WHERE x_bookmark_rank IS NOT NULL
                ORDER BY x_bookmark_rank, tweet_id
            """)
        }


def set_x_post_unavailable_reason(tweet_id, reason):
    with database_session() as conn:
        cursor = conn.execute("""
            UPDATE bookmarks SET x_post_unavailable_reason = ?,
                metadata_skip_reason = CASE WHEN ? IS NULL THEN NULL ELSE metadata_skip_reason END
            WHERE tweet_id = ?
        """, (reason, reason, tweet_id))
        return bool(cursor.rowcount)


def update_x_bookmark_order(conn, tweet_ids, observed_at):
    last = conn.execute("SELECT observed_at FROM x_bookmark_order_state WHERE id = 1").fetchone()
    if last is not None and last["observed_at"] >= observed_at:
        return

    rows = conn.execute("""
        SELECT tweet_id, x_bookmark_rank FROM bookmarks
        ORDER BY x_bookmark_rank, tweet_id
    """).fetchall()
    current_ranks = {row["tweet_id"]: row["x_bookmark_rank"] for row in rows}
    observed = dict.fromkeys(tweet_id for tweet_id in tweet_ids if tweet_id in current_ranks)
    if not observed:
        return

    # Keep the relative order of previously ranked bookmarks outside a partial capture.
    ordered = list(observed) + [
        row["tweet_id"] for row in rows
        if row["x_bookmark_rank"] is not None and row["tweet_id"] not in observed
    ]
    conn.executemany(
        "UPDATE bookmarks SET x_bookmark_rank = ? WHERE tweet_id = ?",
        ((rank, tweet_id) for rank, tweet_id in enumerate(ordered, start=1) if current_ranks[tweet_id] != rank),
    )
    conn.execute("""
        INSERT INTO x_bookmark_order_state (id, observed_at) VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET observed_at = excluded.observed_at
    """, (observed_at,))


def import_remote_bookmarks(tweet_ids, *, x_order=(), observed_at=None, sync_head=None, account=None):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if account:
            account = account.lower()
            owner = _library_account(conn)
            if owner and owner != account:
                raise SyncAccountError("X 账号与收藏库不匹配，请在专用 Chrome 中切回原账号。")
            conn.execute("INSERT OR IGNORE INTO x_sync_identity VALUES (1, ?)", (account,))
        # Confirm again under the write lock. Trash can change after preview.
        blocked = remote_import_blocklist(conn, observed_at)
        rows = (
            (tweet_id, f"https://x.com/i/web/status/{tweet_id}")
            for tweet_id in tweet_ids if tweet_id not in blocked
        )
        cursor = conn.executemany("""
            INSERT INTO bookmarks (tweet_id, url)
            VALUES (?, ?)
            ON CONFLICT(tweet_id) DO NOTHING
        """, rows)
        if observed_at is not None and x_order:
            x_order = [tweet_id for tweet_id in x_order if tweet_id not in blocked]
            update_x_bookmark_order(conn, x_order, observed_at)
            if account:
                conn.executemany("""
                    UPDATE bookmarks SET x_bookmark_account = ?
                    WHERE tweet_id = ? AND x_bookmark_account IS NULL
                """, ((account, tweet_id) for tweet_id in x_order))
        if observed_at is not None and sync_head is not None:
            sync_head = [tweet_id for tweet_id in sync_head if tweet_id not in blocked]
            conn.execute("""
                INSERT INTO x_bookmark_sync_state (id, observed_at, head_ids) VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    observed_at = excluded.observed_at,
                    head_ids = excluded.head_ids
                WHERE excluded.observed_at > x_bookmark_sync_state.observed_at
            """, (observed_at, json.dumps(sync_head)))
        return cursor.rowcount


def get_all_bookmarks():
    with database_session() as conn:
        rows = conn.execute("""
            SELECT * FROM bookmarks
            ORDER BY
                x_bookmark_rank IS NULL,
                x_bookmark_rank,
                CASE WHEN source_order > 0 THEN 0 ELSE 1 END,
                source_order ASC,
                imported_at DESC
        """).fetchall()
        return [dict(row) for row in rows]


SKIP_REASONS = frozenset({"deleted", "suspended"})
LOCAL_ARCHIVE_REASONS = frozenset({"deleted", "suspended", "unavailable"})
FETCHABLE = """COALESCE(x_post_unavailable_reason,'') NOT IN ('deleted','suspended')
               AND COALESCE(metadata_skip_reason,'') NOT IN ('deleted','suspended')"""


def skip_reason(item):
    for field in ("x_post_unavailable_reason", "metadata_skip_reason"):
        if item.get(field) in SKIP_REASONS:
            return item[field]


def begin_fetch_round():
    with database_session() as conn:
        conn.execute("DELETE FROM last_fetch_failures")


def get_fetch_candidates(retry=False, limit=None, *, last_only=False):
    status = "error" if retry or last_only else "pending"
    with database_session() as conn:
        rows = conn.execute(f"""
            SELECT * FROM bookmarks
            WHERE metadata_status = ? AND {FETCHABLE}
              AND (? = 0 OR tweet_id IN (SELECT tweet_id FROM last_fetch_failures))
            ORDER BY source_order ASC, imported_at DESC
            LIMIT ?
        """, (status, int(last_only), -1 if limit is None else limit)).fetchall()
        return [dict(row) for row in rows]


MISSING_DETAILS = """(
    metadata_status != 'success'
    OR TRIM(COALESCE(author_name, '')) = ''
    OR TRIM(COALESCE(author_username, '')) = ''
    OR TRIM(COALESCE(text, '')) = ''
)"""


def get_missing_detail_candidates(limit=None):
    with database_session() as conn:
        rows = conn.execute(f"""
            SELECT * FROM bookmarks
            WHERE {FETCHABLE} AND {MISSING_DETAILS}
            ORDER BY source_order ASC, imported_at DESC
            LIMIT ?
        """, (-1 if limit is None else limit,)).fetchall()
        return [dict(row) for row in rows]


def get_metadata_counts():
    with database_session() as conn:
        return dict(conn.execute(f"""
            SELECT COUNT(*) FILTER (WHERE metadata_status = 'pending' AND {FETCHABLE}) AS pending,
                   COUNT(*) FILTER (WHERE metadata_status = 'success') AS success,
                   COUNT(*) FILTER (WHERE metadata_status = 'error' AND {FETCHABLE}) AS error,
                   COUNT(*) FILTER (WHERE metadata_status = 'error' AND {FETCHABLE}
                       AND tweet_id IN (SELECT tweet_id FROM last_fetch_failures)) AS last_failed,
                   COUNT(*) FILTER (WHERE metadata_status != 'success' AND NOT ({FETCHABLE})) AS skipped,
                   COUNT(*) FILTER (WHERE {FETCHABLE} AND {MISSING_DETAILS}) AS missing
            FROM bookmarks
        """).fetchone())


def bookmark_exists(tweet_id):
    with database_session() as conn:
        row = conn.execute(
            "SELECT 1 FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,)
        ).fetchone()
        return row is not None


def count_bookmarks():
    with database_session() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM bookmarks"
        ).fetchone()[0]


# ============================================================
# Deleted bookmarks: deletion history and local recovery
# ============================================================

def init_deleted_db():
    with database_session() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS deleted_bookmarks (
                tweet_id TEXT PRIMARY KEY,
                bookmark_data TEXT NOT NULL,
                deleted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                x_sync_status TEXT NOT NULL DEFAULT 'pending',
                x_sync_error TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_deleted_at
            ON deleted_bookmarks(deleted_at)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS last_unbookmark_batch (
                tweet_id TEXT PRIMARY KEY,
                position INTEGER NOT NULL
            )
        """)


def bookmark_owner(tweet_id):
    with database_session() as conn:
        row = conn.execute("SELECT x_bookmark_account FROM bookmarks WHERE tweet_id = ?", (tweet_id,)).fetchone()
        if not row:
            return None
        return row["x_bookmark_account"] or _library_account(conn)


def prepare_delete(tweet_id):
    """
    Save a complete snapshot before attempting to remove the X bookmark.
    The original bookmark remains in the normal table.
    """
    with database_session() as conn:
        row = conn.execute(
            "SELECT * FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,)
        ).fetchone()

        if row is None:
            return False

        snapshot = json.dumps(dict(row), ensure_ascii=False)

        conn.execute("""
            INSERT INTO deleted_bookmarks (
                tweet_id, bookmark_data, x_sync_status, x_sync_error
            )
            VALUES (?, ?, 'pending', '')
            ON CONFLICT(tweet_id) DO UPDATE SET
                bookmark_data = excluded.bookmark_data,
                deleted_at = CURRENT_TIMESTAMP,
                x_sync_status = 'pending',
                x_sync_error = ''
        """, (tweet_id, snapshot))

        return True


def finalize_delete(tweet_id, *, unavailable=None):
    """
    Only confirmed removals or explicit unavailability can leave the active library.
    Archive status and local removal happen in one SQLite transaction.
    """
    with database_session() as conn:
        row = conn.execute(
            "SELECT bookmark_data FROM deleted_bookmarks WHERE tweet_id = ? AND x_sync_status = 'pending'",
            (tweet_id,)
        ).fetchone()

        if row is None:
            return False

        conn.execute(
            "DELETE FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,)
        )

        snapshot = row["bookmark_data"]
        state = "synced"
        if unavailable is not None:
            if unavailable not in LOCAL_ARCHIVE_REASONS:
                raise ValueError("Unconfirmed unavailable post")
            item = json.loads(snapshot)
            if not item.get("metadata_skip_reason"):
                item["x_post_unavailable_reason"] = unavailable
            snapshot = json.dumps(item, ensure_ascii=False)
            state = "local_unavailable"
        conn.execute("""
            UPDATE deleted_bookmarks
            SET x_sync_status = ?, bookmark_data = ?,
                deleted_at = CURRENT_TIMESTAMP,
                x_sync_error = ''
            WHERE tweet_id = ?
        """, (state, snapshot, tweet_id))

        return True


def deletion_needs_check(tweet_id):
    with database_session() as conn:
        return conn.execute("""
            SELECT 1 FROM deleted_bookmarks WHERE tweet_id = ?
            AND x_sync_status IN ('pending', 'unknown')
        """, (tweet_id,)).fetchone() is not None


def fail_delete(tweet_id, error, *, unknown=False):
    """
    Keep the original bookmark and record the failed X operation.
    """
    with database_session() as conn:
        conn.execute("""
            UPDATE deleted_bookmarks
            SET x_sync_status = ?,
                x_sync_error = ?
            WHERE tweet_id = ?
        """, ("unknown" if unknown else "error", str(error)[:500], tweet_id))
        classify_bookmark(conn, tweet_id)


UNBOOKMARK_FAILURE_STATUSES = ("error", "unknown", "pending")


def save_last_unbookmark_batch(tweet_ids):
    with database_session() as conn:
        conn.execute("DELETE FROM last_unbookmark_batch")
        conn.executemany(
            "INSERT INTO last_unbookmark_batch (tweet_id, position) VALUES (?, ?)",
            [(tweet_id, position) for position, tweet_id in enumerate(tweet_ids)],
        )


def get_last_unbookmark_retry_ids():
    with database_session() as conn:
        return [row["tweet_id"] for row in conn.execute("""
            SELECT bookmarks.tweet_id
            FROM last_unbookmark_batch
            JOIN bookmarks ON bookmarks.tweet_id = last_unbookmark_batch.tweet_id
            ORDER BY last_unbookmark_batch.position
        """)]


def get_unbookmark_failures():
    with database_session() as conn:
        rows = conn.execute("""
            SELECT bookmarks.tweet_id, bookmarks.url, bookmarks.author_name,
                   bookmarks.author_username, bookmarks.author_id,
                   deleted_bookmarks.deleted_at, deleted_bookmarks.x_sync_status,
                   deleted_bookmarks.x_sync_error
            FROM bookmarks
            JOIN deleted_bookmarks ON deleted_bookmarks.tweet_id = bookmarks.tweet_id
            WHERE deleted_bookmarks.x_sync_status IN ('error', 'unknown', 'pending')
            ORDER BY deleted_bookmarks.deleted_at DESC, bookmarks.tweet_id
        """).fetchall()
        return [dict(row) for row in rows]


def get_unbookmark_failure_ids():
    return [item["tweet_id"] for item in get_unbookmark_failures()]


def archive_removed_x_bookmark(tweet_id, account, *, allow_legacy=False):
    """Move a verified remote removal to the local trash in one transaction."""
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        item = conn.execute("""
            SELECT b.* FROM bookmarks AS b
            LEFT JOIN deleted_bookmarks AS d ON d.tweet_id = b.tweet_id
            WHERE b.tweet_id = ? AND b.x_bookmark_rank IS NOT NULL
              AND (b.x_bookmark_account = ? OR (? AND b.x_bookmark_account IS NULL))
              AND (d.x_sync_status IS NULL OR d.x_sync_status != 'pending')
        """, (tweet_id, account, allow_legacy)).fetchone()
        if item is None:
            return False
        conn.execute("""
            INSERT INTO deleted_bookmarks (tweet_id, bookmark_data, x_sync_status, x_sync_error)
            VALUES (?, ?, 'removed_on_x', '')
            ON CONFLICT(tweet_id) DO UPDATE SET
                bookmark_data = excluded.bookmark_data,
                deleted_at = CURRENT_TIMESTAMP,
                x_sync_status = excluded.x_sync_status,
                x_sync_error = ''
        """, (tweet_id, json.dumps(dict(item), ensure_ascii=False)))
        conn.execute("DELETE FROM bookmarks WHERE tweet_id = ?", (tweet_id,))
        return True


def get_deleted_bookmarks():
    with database_session() as conn:
        rows = conn.execute("""
            SELECT *
            FROM deleted_bookmarks
            ORDER BY deleted_at DESC
        """).fetchall()

        results = []

        for row in rows:
            item = read_bookmark_snapshot(row["bookmark_data"])
            item["deleted_at"] = row["deleted_at"]
            item["x_sync_status"] = row["x_sync_status"]
            item["x_sync_error"] = row["x_sync_error"]
            results.append(item)

        return results


def read_bookmark_snapshot(data):
    item = json.loads(data)
    if "x_post_unavailable_reason" not in item and item.get("x_deleted_confirmed_at"):
        item["x_post_unavailable_reason"] = "deleted"
    return item


def restore_deleted_bookmark(tweet_id):
    """
    Restore a snapshot into the local bookmarks table.
    This does not re-bookmark the post on X.
    """
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("""
            SELECT bookmark_data
            FROM deleted_bookmarks
            WHERE tweet_id = ?
        """, (tweet_id,)).fetchone()

        if row is None:
            return False

        item = read_bookmark_snapshot(row["bookmark_data"])

        columns = {
            column["name"]
            for column in conn.execute("PRAGMA table_info(bookmarks)")
        }

        data = {
            key: value
            for key, value in item.items()
            if key in columns and key not in {"x_bookmark_rank", "x_bookmark_account"}
        }
        if data.get("category_id") is not None and not conn.execute(
            "SELECT 1 FROM bookmark_categories WHERE id = ?", (data["category_id"],),
        ).fetchone():
            data["category_id"] = None

        names = list(data.keys())
        placeholders = ", ".join("?" for _ in names)
        column_sql = ", ".join(names)

        inserted = conn.execute(
            f"INSERT INTO bookmarks ({column_sql}) VALUES ({placeholders}) "
            "ON CONFLICT(tweet_id) DO NOTHING",
            [data[name] for name in names]
        )
        if not inserted.rowcount:
            return False

        conn.execute("""
            UPDATE deleted_bookmarks
            SET x_sync_status = 'restored'
            WHERE tweet_id = ?
        """, (tweet_id,))
        classify_bookmark(conn, tweet_id)

        return True


if __name__ == "__main__":
    init_db()
    print(f"数据库初始化成功：{DB_PATH}")
    print(f"当前收藏数量：{count_bookmarks()}")
