import sqlite3
import json
from contextlib import closing, contextmanager
from pathlib import Path

DB_PATH = Path(__file__).parent / "bookmarks.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def database_session():
    with closing(get_connection()) as conn, conn:
        yield conn


def init_db():
    with database_session() as conn:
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
            "x_bookmark_rank": "INTEGER",
            "x_bookmark_account": "TEXT",
        }

        for name, definition in migrations.items():
            if name not in columns:
                conn.execute(
                    f"ALTER TABLE bookmarks ADD COLUMN {name} {definition}"
                )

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
    init_deleted_db()


def save_bookmark(bookmark):
    with database_session() as conn:
        conn.execute("""
            INSERT INTO bookmarks (
                tweet_id, text, author_id, author_name,
                created_at, url, category, tags, source_order
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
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
            bookmark.get("category", ""),
            bookmark.get("tags", ""),
            bookmark.get("source_order", 0)
        ))


def update_metadata(tweet_id, metadata):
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
    }

    fields = [
        field for field in metadata
        if field in allowed_fields
    ]

    if not fields:
        return

    assignments = ", ".join(
        f"{field} = ?" for field in fields
    )
    values = [metadata[field] for field in fields]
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

def get_bookmark_ids():
    with database_session() as conn:
        return {row["tweet_id"] for row in conn.execute("SELECT tweet_id FROM bookmarks")}


def remote_import_blocklist(conn, observed_at):
    return {
        row["tweet_id"] for row in conn.execute("""
            SELECT tweet_id FROM deleted_bookmarks
            WHERE x_sync_status = 'pending'
               OR (x_sync_status IN ('synced', 'removed_on_x', 'restored')
                   AND (unixepoch(?) IS NULL OR unixepoch(?) <= unixepoch(deleted_at)))
        """, (observed_at, observed_at))
    }


def get_remote_import_blocklist(observed_at):
    with database_session() as conn:
        return remote_import_blocklist(conn, observed_at)


def get_x_bookmark_sync_head():
    with database_session() as conn:
        row = conn.execute("SELECT head_ids FROM x_bookmark_sync_state WHERE id = 1").fetchone()
        return json.loads(row["head_ids"]) if row is not None else []


def get_tracked_x_bookmarks():
    with database_session() as conn:
        return {
            row["tweet_id"]: dict(row)
            for row in conn.execute("""
                SELECT tweet_id, x_bookmark_account, author_username FROM bookmarks
                WHERE x_bookmark_rank IS NOT NULL
                ORDER BY x_bookmark_rank, tweet_id
            """)
        }


def update_x_bookmark_order(conn, tweet_ids, observed_at):
    last = conn.execute("SELECT observed_at FROM x_bookmark_order_state WHERE id = 1").fetchone()
    if last is not None and last["observed_at"] >= observed_at:
        return

    rows = conn.execute("""
        SELECT tweet_id, x_bookmark_rank FROM bookmarks
        ORDER BY x_bookmark_rank, tweet_id
    """).fetchall()
    existing = {row["tweet_id"] for row in rows}
    observed = dict.fromkeys(tweet_id for tweet_id in tweet_ids if tweet_id in existing)
    if not observed:
        return

    # Keep the relative order of previously ranked bookmarks outside a partial capture.
    ordered = list(observed) + [
        row["tweet_id"] for row in rows
        if row["x_bookmark_rank"] is not None and row["tweet_id"] not in observed
    ]
    conn.executemany(
        "UPDATE bookmarks SET x_bookmark_rank = ? WHERE tweet_id = ?",
        enumerate(ordered, start=1),
    )
    conn.execute("""
        INSERT INTO x_bookmark_order_state (id, observed_at) VALUES (1, ?)
        ON CONFLICT(id) DO UPDATE SET observed_at = excluded.observed_at
    """, (observed_at,))


def import_remote_bookmarks(tweet_ids, *, x_order=(), observed_at=None, sync_head=None, account=None):
    with database_session() as conn:
        conn.execute("BEGIN IMMEDIATE")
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


def get_fetch_candidates(retry=False, limit=None):
    status = "error" if retry else "pending"
    with database_session() as conn:
        rows = conn.execute("""
            SELECT * FROM bookmarks
            WHERE metadata_status = ?
            ORDER BY source_order ASC, imported_at DESC
            LIMIT ?
        """, (status, -1 if limit is None else limit)).fetchall()
        return [dict(row) for row in rows]


def get_metadata_counts():
    with database_session() as conn:
        rows = conn.execute("""
            SELECT metadata_status, COUNT(*) AS total
            FROM bookmarks
            GROUP BY metadata_status
        """).fetchall()
        counts = {row["metadata_status"]: row["total"] for row in rows}
        return {
            "pending": counts.get("pending", 0),
            "success": counts.get("success", 0),
            "error": counts.get("error", 0)
        }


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


def finalize_delete(tweet_id):
    """
    Call only after X has confirmed that the bookmark was removed.
    Archive status and local removal happen in one SQLite transaction.
    """
    with database_session() as conn:
        row = conn.execute(
            "SELECT tweet_id FROM deleted_bookmarks WHERE tweet_id = ?",
            (tweet_id,)
        ).fetchone()

        if row is None:
            return False

        conn.execute(
            "DELETE FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,)
        )

        conn.execute("""
            UPDATE deleted_bookmarks
            SET x_sync_status = 'synced',
                deleted_at = CURRENT_TIMESTAMP,
                x_sync_error = ''
            WHERE tweet_id = ?
        """, (tweet_id,))

        return True


def fail_delete(tweet_id, error):
    """
    Keep the original bookmark and record the failed X operation.
    """
    with database_session() as conn:
        conn.execute("""
            UPDATE deleted_bookmarks
            SET x_sync_status = 'error',
                x_sync_error = ?
            WHERE tweet_id = ?
        """, (str(error)[:500], tweet_id))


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
            item = json.loads(row["bookmark_data"])
            item["deleted_at"] = row["deleted_at"]
            item["x_sync_status"] = row["x_sync_status"]
            item["x_sync_error"] = row["x_sync_error"]
            results.append(item)

        return results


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

        item = json.loads(row["bookmark_data"])

        columns = {
            column["name"]
            for column in conn.execute("PRAGMA table_info(bookmarks)")
        }

        data = {
            key: value
            for key, value in item.items()
            if key in columns and key not in {"x_bookmark_rank", "x_bookmark_account"}
        }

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

        return True


if __name__ == "__main__":
    init_db()
    print(f"数据库初始化成功：{DB_PATH}")
    print(f"当前收藏数量：{count_bookmarks()}")
