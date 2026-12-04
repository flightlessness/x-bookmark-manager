import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import database
from scripts.desktop.launcher import ShutdownGate, can_close_website
from scripts.diagnostics.bookmark_sync_diagnostic import (
    BOOKMARK_NETWORK_ERROR,
    analyze_pages,
    embedded_bookmark_page,
    is_bookmarks_request,
    parse_page,
)


def timeline(tweet_id, cursor=None, terminal=False):
    entries = [{
        "entry_id": f"tweet-{tweet_id}",
        "content": {"__typename": "TimelineTimelineItem"},
    }]
    if cursor:
        entries.append({
            "entry_id": "cursor-bottom-0",
            "content": {"__typename": "TimelineTimelineCursor", "cursor_type": "Bottom", "value": cursor},
        })
    instructions = [{"__typename": "TimelineAddEntries", "entries": entries}]
    if terminal:
        instructions.append({"__typename": "TimelineTerminateTimeline", "direction": "Bottom"})
    return {"data": {"bookmark_timeline_v2": {"timeline": {"instructions": instructions}}}}


class PaginationTests(TestCase):
    def test_new_history_document_and_later_page_form_a_chain(self):
        state = json.dumps(timeline("10", cursor="next"), separators=(",", ":"))
        html = f"<script>cache.push({json.dumps(state)});</script>"
        initial = embedded_bookmark_page(html)
        self.assertEqual(initial["tweet_ids"], ["10"])
        self.assertTrue(is_bookmarks_request(SimpleNamespace(
            url="https://api.x.com/graphql/query/BookmarkTimeline", method="GET",
        )))
        last = parse_page(timeline("20", terminal=True))
        report = analyze_pages([
            {"request_cursor": None, "page": initial},
            {"request_cursor": "next", "page": last},
        ])
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["unique_tweet_ids"], ["10", "20"])
        self.assertIsNone(embedded_bookmark_page("<html>No initial state</html>"))

    def test_desktop_waits_for_manual_sync(self):
        gate = ShutdownGate(None)
        gate.begin()
        state = {"status": "running"}
        app = SimpleNamespace(
            fetch_lock=Lock(), fetch_state={"status": "idle"}, fetch_resume_event=Event(),
            get_sync_state=lambda: state,
        )
        self.assertFalse(can_close_website(app, gate))
        state["status"] = "completed"
        self.assertTrue(can_close_website(app, gate))

    def test_recovered_cursor_does_not_hide_unresolved_or_conflicting_pages(self):
        initial = parse_page(timeline("10", cursor="next"))
        terminal = parse_page(timeline("20", terminal=True))
        first = {"request_cursor": None, "page": initial}
        failed = {"request_cursor": "next", "error": BOOKMARK_NETWORK_ERROR}
        final = {"request_cursor": "next", "page": terminal}
        self.assertEqual(analyze_pages([first, failed, final])["status"], "complete")
        self.assertEqual(analyze_pages([first, failed])["reason"], "missing_next_page")
        self.assertEqual(analyze_pages([first, final, failed])["reason"], "capture_errors")
        self.assertEqual(analyze_pages([first, failed, final, {
            "request_cursor": "next", "page": parse_page(timeline("21", terminal=True)),
        }])["reason"], "conflicting_responses")
        self.assertEqual(analyze_pages([first, dict(failed, error="HTTP 401"), final])["reason"], "capture_errors")


class AppTests(TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.temp = Path(directory.name)
        patch_db = patch.object(database, "DB_PATH", cls.temp / "startup.db")
        patch_db.start()
        cls.addClassCleanup(patch_db.stop)
        with patch.dict(os.environ, {"FLASK_SECRET_KEY": "regression-tests", "X_BOOKMARK_LAN_PASSWORD": ""}):
            import app
        cls.project = app
        cls.project.app.config["TESTING"] = True

    def setUp(self):
        db_path = patch.object(database, "DB_PATH", self.temp / f"{self._testMethodName}.db")
        db_path.start()
        self.addCleanup(db_path.stop)
        token_path = patch.object(self.project, "TOKEN_FILE", self.temp / f"{self._testMethodName}.json")
        token_path.start()
        self.addCleanup(token_path.stop)
        database.init_db()
        self.client = self.project.app.test_client()
        self.client.get("/sync")
        with self.client.session_transaction() as session:
            self.csrf = session["csrf_token"]

    def preview(self, tweet_id, timestamp):
        report = {
            "started_at": timestamp,
            "requests": [{"request_cursor": None, "page": parse_page(timeline(tweet_id, terminal=True))}],
        }
        return self.client.post(
            "/sync/preview", data={"csrf_token": self.csrf, "report": (BytesIO(json.dumps(report).encode()), "report.json")},
        ).get_data(as_text=True)

    def test_report_preview_and_commit_both_protect_archived_bookmarks(self):
        old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
        html = self.preview("21", old)
        confirmation = re.search(r'name="confirmation" value="([^"]+)"', html)[1]
        database.save_bookmark({"tweet_id": "21"})
        self.assertTrue(database.prepare_delete("21"))
        self.assertTrue(database.finalize_delete("21"))
        response = self.client.post("/sync/import", data={"csrf_token": self.csrf, "confirmation": confirmation})
        self.assertEqual(response.status_code, 302)
        self.assertFalse(database.bookmark_exists("21"))
        self.assertIn("已取消收藏 1 条", self.preview("21", old))
        self.assertEqual(database.import_remote_bookmarks(["21"]), 0)
        with database.database_session() as conn:
            conn.execute("UPDATE deleted_bookmarks SET deleted_at=datetime('now','-1 day')")
        self.assertEqual(database.import_remote_bookmarks(["21"], observed_at=datetime.now(timezone.utc).isoformat()), 1)

    def test_concurrent_metadata_start_creates_one_worker(self):
        project = self.project
        barrier = Barrier(2)
        entered = Event()
        release = Event()
        starts = []

        def worker(items):
            starts.append(items)
            entered.set()
            release.wait(3)

        def start():
            with project.app.test_client() as client:
                barrier.wait(3)
                return client.post("/start-fetch", json={"batch_size": 100}).status_code

        database.save_bookmark({"tweet_id": "31"})
        try:
            with patch.object(project, "fetch_worker", side_effect=worker):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    self.assertEqual(sorted(pool.map(lambda _: start(), range(2))), [200, 409])
                self.assertTrue(entered.wait(3))
                self.assertEqual(len(starts), 1)
        finally:
            release.set()
            with project.fetch_lock:
                project.fetch_state["status"] = "idle"

    def test_restore_keeps_a_bookmark_that_has_already_returned(self):
        database.save_bookmark({"tweet_id": "44", "text": "archive"})
        self.assertTrue(database.prepare_delete("44"))
        self.assertTrue(database.finalize_delete("44"))
        database.save_bookmark({"tweet_id": "44", "text": "current"})
        self.assertFalse(database.restore_deleted_bookmark("44"))
        self.assertEqual(database.get_all_bookmarks()[0]["text"], "current")

    def test_oauth_error_is_plain_text_and_expired_tokens_are_visible(self):
        error = self.client.get("/callback", query_string={"error": "<em>test</em>"})
        self.assertEqual(error.mimetype, "text/plain")
        self.project.TOKEN_FILE.write_text(json.dumps({"access_token": "fixture", "expires_at": 1}))
        self.assertIn("X OAuth 令牌已过期", self.client.get("/").get_data(as_text=True))
