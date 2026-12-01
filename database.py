import sqlite3
import json
from pathlib import Path

DB_PATH = Path(__file__).parent / "bookmarks.db"


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_connection() as conn:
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
        }

        for name, definition in migrations.items():
            if name not in columns:
                conn.execute(
                    f"ALTER TABLE bookmarks ADD COLUMN {name} {definition}"
                )


def save_bookmark(bookmark):
    with get_connection() as conn:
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

    with get_connection() as conn:
        conn.execute(
            f"""
            UPDATE bookmarks
            SET {assignments}
            WHERE tweet_id = ?
            """,
            values
        )

def get_bookmark_ids():
    with get_connection() as conn:
        return {row["tweet_id"] for row in conn.execute("SELECT tweet_id FROM bookmarks")}


def import_remote_bookmarks(tweet_ids):
    rows = ((tweet_id, f"https://x.com/i/web/status/{tweet_id}") for tweet_id in tweet_ids)
    with get_connection() as conn:
        cursor = conn.executemany("""
            INSERT INTO bookmarks (tweet_id, url)
            VALUES (?, ?)
            ON CONFLICT(tweet_id) DO NOTHING
        """, rows)
        return cursor.rowcount


def get_all_bookmarks():
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT * FROM bookmarks
            ORDER BY
                CASE WHEN source_order > 0 THEN 0 ELSE 1 END,
                source_order ASC,
                imported_at DESC
        """).fetchall()
        return [dict(row) for row in rows]


def get_fetch_candidates(retry=False, limit=50):
    status = "error" if retry else "pending"
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT * FROM bookmarks
            WHERE metadata_status = ?
            ORDER BY source_order ASC, imported_at DESC
            LIMIT ?
        """, (status, limit)).fetchall()
        return [dict(row) for row in rows]


def get_metadata_counts():
    with get_connection() as conn:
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
    with get_connection() as conn:
        row = conn.execute(
            "SELECT 1 FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,)
        ).fetchone()
        return row is not None


def count_bookmarks():
    with get_connection() as conn:
        return conn.execute(
            "SELECT COUNT(*) FROM bookmarks"
        ).fetchone()[0]


def delete_bookmark(tweet_id):
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM bookmarks WHERE tweet_id = ?",
            (tweet_id,)
        )


if __name__ == "__main__":
    init_db()
    print(f"数据库初始化成功：{DB_PATH}")
    print(f"当前收藏数量：{count_bookmarks()}")


# ============================================================
# Deleted bookmarks: deletion history and local recovery
# ============================================================

def init_deleted_db():
    with get_connection() as conn:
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
    with get_connection() as conn:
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
    with get_connection() as conn:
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
                x_sync_error = ''
            WHERE tweet_id = ?
        """, (tweet_id,))

        return True


def fail_delete(tweet_id, error):
    """
    Keep the original bookmark and record the failed X operation.
    """
    with get_connection() as conn:
        conn.execute("""
            UPDATE deleted_bookmarks
            SET x_sync_status = 'error',
                x_sync_error = ?
            WHERE tweet_id = ?
        """, (str(error)[:500], tweet_id))


def get_deleted_bookmarks():
    with get_connection() as conn:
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
    with get_connection() as conn:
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
            if key in columns
        }

        names = list(data.keys())
        placeholders = ", ".join("?" for _ in names)
        column_sql = ", ".join(names)

        conn.execute(
            f"INSERT OR REPLACE INTO bookmarks ({column_sql}) "
            f"VALUES ({placeholders})",
            [data[name] for name in names]
        )

        conn.execute("""
            UPDATE deleted_bookmarks
            SET x_sync_status = 'restored'
            WHERE tweet_id = ?
        """, (tweet_id,))

        return True


# Create the deletion-history table when this module is imported.
init_deleted_db()
