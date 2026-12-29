"""Daily Mac manager checks: import, search, categories, trash, unbookmark."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock, Thread
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

import database
from chrome_control import POST_UNAVAILABLE, UNBOOKMARK_CONCURRENCY


class ManagerCheckTests(TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.temp = Path(directory.name)
        patch_db = patch.object(database, "DB_PATH", cls.temp / "startup.db")
        patch_db.start()
        cls.addClassCleanup(patch_db.stop)
        with patch.dict(os.environ, {"FLASK_SECRET_KEY": "manager-check", "X_BOOKMARK_LAN_PASSWORD": ""}):
            import app
        cls.project = app
        cls.project.app.config["TESTING"] = True

    def setUp(self):
        db_path = patch.object(database, "DB_PATH", self.temp / f"{self._testMethodName}.db")
        db_path.start()
        self.addCleanup(db_path.stop)
        database.init_db()
        self.client = self.project.app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as session:
            self.csrf = session["csrf_token"]

    def test_import_skips_duplicates_and_search_finds_the_post(self):
        notes = "https://x.com/demo/status/101 https://twitter.com/demo/status/101"
        first = self.client.post("/import-notes", data={"notes": notes, "csrf_token": self.csrf})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(database.get_bookmark_ids(), {"101"})
        second = self.client.post("/import-notes", data={
            "notes": "https://x.com/demo/status/101", "csrf_token": self.csrf,
        }).get_data(as_text=True)
        self.assertIn("跳过重复", second)
        self.assertEqual(database.count_bookmarks(), 1)
        found = self.client.get("/?q=101").get_data(as_text=True)
        self.assertIn('data-bookmark-id="101"', found)
        missing = self.client.get("/?q=no-such-post").get_data(as_text=True)
        self.assertNotIn('data-bookmark-id="101"', missing)
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="home-tools"', home)
        self.assertIn('class="home-tool-row"', home)
        self.assertNotIn(">更多<", home)
        self.assertIn('id="import-notes"', home)
        self.assertIn('id="home-bookmark-count"', home)
        self.assertIn('class="bookmark-heading"', home)
        self.assertIn("搜索", home)
        self.assertIn('class="search-form"', home)
        self.assertIn('id="bulk-tools"', home)
        self.assertIn("倒序", home)
        self.assertIn(".bulk-tools .list-order { margin-left: auto; margin-right: -8px; }", home)
        self.assertIn(".bulk-tools .category-form button", home)
        self.assertIn("选择一个分类后，可以改名或删除。", home)
        self.assertNotIn('class="order-row"', home)
        self.assertNotIn("管理分类", home)
        self.assertIn('class="site-nav"', home)
        self.assertIn('href="/#sync"', home)
        self.assertIn('id="sync-form"', home)
        self.assertIn("全量核对", home)
        self.assertNotIn('href="/sync"', home)
        self.assertEqual(self.client.get("/sync").status_code, 302)
        self.assertNotIn("打开回收站 ↗", home)
        self.assertIn('data-bookmark-id="101"', home)
        bulk = home[home.index('id="bulk-tools"'):home.index('id="bookmark-grid"')]
        self.assertLess(bulk.index("取消选中的收藏"), bulk.index("重新获取信息"))
        self.assertIn('id="refetch-selected"', bulk)

    def test_categories_keep_posts_and_combine_with_search(self):
        database.save_bookmark({"tweet_id": "201", "text": "Alpha subject"})
        database.save_bookmark({"tweet_id": "202", "text": "Beta subject"})
        created = self.client.post("/categories", data={
            "csrf_token": self.csrf, "action": "create", "name": "Research",
        }, follow_redirects=True)
        self.assertIn("Research", created.get_data(as_text=True))
        folder = database.get_bookmark_categories()[0]["id"]
        moved = self.client.post("/categories/move", data={
            "csrf_token": self.csrf, "tweet_id": "201", "destination": folder,
        }, follow_redirects=True)
        self.assertIn("已移动 1 条收藏", moved.get_data(as_text=True))
        filtered = self.client.get("/", query_string={"category": folder, "q": "Alpha"}).get_data(as_text=True)
        self.assertIn("Alpha subject", filtered)
        self.assertNotIn("Beta subject", filtered)
        self.assertIn('value="rename"', filtered)
        self.assertIn("删除分类", filtered)
        self.assertNotIn("选择一个分类后，可以改名或删除。", filtered)

    def test_unbookmark_moves_confirmed_posts_to_trash_and_restore_returns_them(self):
        database.save_bookmark({"tweet_id": "301", "text": "Keep a local copy", "url": "https://x.com/demo/status/301"})
        with patch.object(self.project, "x_delete_bookmark", return_value=True):
            removed = self.client.post("/delete-bookmark", data={
                "csrf_token": self.csrf, "tweet_id": "301",
            }, headers={"Accept": "application/json"})
        self.assertEqual(removed.status_code, 200)
        self.assertFalse(database.bookmark_exists("301"))
        trash = self.client.get("/trash").get_data(as_text=True)
        self.assertIn("301", trash)
        restored = self.client.post("/restore-bookmark", data={
            "csrf_token": self.csrf, "tweet_id": "301",
        }, follow_redirects=True)
        self.assertEqual(restored.status_code, 200)
        self.assertTrue(database.bookmark_exists("301"))
        self.assertIn("Keep a local copy", self.client.get("/?q=301").get_data(as_text=True))

    def test_failed_unbookmark_stays_listed_for_retry(self):
        database.save_bookmark({"tweet_id": "401", "text": "Still saved", "url": "https://x.com/demo/status/401"})
        with patch.object(self.project, "x_delete_bookmark", side_effect=self.project.XWebError("测试失败")):
            failed = self.client.post("/delete-bookmark", data={
                "csrf_token": self.csrf, "tweet_id": "401",
            }, headers={"Accept": "application/json"})
        self.assertEqual(failed.status_code, 502)
        self.assertTrue(database.bookmark_exists("401"))
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("取消收藏失败记录", home)
        self.assertIn("401", home)
        self.assertIn("重试全部取消失败项", home)
        self.assertIn('<details class="panel unbookmark-failures" id="unbookmark-failures"', home)
        self.assertNotIn('id="unbookmark-failures" open', home)
        ids = json.loads(re.search(
            r'<script type="application/json" id="retry-all-unbookmark-ids">(.*?)</script>', home,
        ).group(1))
        self.assertEqual(ids, ["401"])

    def test_batch_unbookmark_continues_after_one_failure(self):
        for tweet_id in ("501", "502", "503"):
            database.save_bookmark({"tweet_id": tweet_id, "url": f"https://x.com/demo/status/{tweet_id}"})

        def remote(tweet_id, **_kwargs):
            if tweet_id == "502":
                raise self.project.XWebError("测试失败")
            return True

        with patch.object(self.project, "x_delete_bookmark", side_effect=remote) as cancel:
            self.project.delete_job = {
                "status": "running", "resolved_ids": [], "failed_ids": [], "removed": 0, "local_removed": 0,
            }
            self.project.x_operation_lock.acquire()
            self.project.delete_bookmarks_worker(["501", "502", "503"])
        job = self.project.get_delete_job()
        self.assertEqual({call.args[0] for call in cancel.call_args_list}, {"501", "502", "503"})
        self.assertEqual(set(job["resolved_ids"]), {"501", "503"})
        self.assertEqual(job["failed_ids"], ["502"])
        self.assertEqual(job["status"], "failed")
        self.assertEqual(database.get_bookmark_ids(), {"502"})

    def test_batch_unbookmark_opens_a_bounded_window_together(self):
        window = UNBOOKMARK_CONCURRENCY
        tweet_ids = [str(600 + index) for index in range(window + 1)]
        for tweet_id in tweet_ids:
            database.save_bookmark({"tweet_id": tweet_id, "url": f"https://x.com/demo/status/{tweet_id}"})

        started = []
        started_lock = Lock()
        first_window = Barrier(window)
        window_ready = Event()
        release = Event()

        def remote(tweet_id, **_kwargs):
            with started_lock:
                started.append(tweet_id)
                if len(started) >= window:
                    window_ready.set()
            if tweet_id != tweet_ids[-1]:
                first_window.wait(3)
                self.assertTrue(release.wait(3))
            return True

        finished = Event()

        def run_worker():
            try:
                self.project.delete_bookmarks_worker(tweet_ids)
            finally:
                finished.set()

        with patch.object(self.project, "x_delete_bookmark", side_effect=remote):
            self.project.delete_job = {
                "status": "running", "resolved_ids": [], "failed_ids": [], "removed": 0, "local_removed": 0,
            }
            self.project.x_operation_lock.acquire()
            worker = Thread(target=run_worker)
            worker.start()
            try:
                self.assertTrue(window_ready.wait(3))
                with started_lock:
                    self.assertEqual(set(started), set(tweet_ids[:-1]))
                    self.assertNotIn(tweet_ids[-1], started)
            finally:
                release.set()
                self.assertTrue(finished.wait(3))
                worker.join(3)

        job = self.project.get_delete_job()
        self.assertEqual(set(job["resolved_ids"]), set(tweet_ids))
        self.assertEqual(job["status"], "completed")
        self.assertEqual(database.get_bookmark_ids(), set())

    def test_batch_unbookmark_keeps_unknown_results_and_continues(self):
        for tweet_id in ("701", "702", "703"):
            database.save_bookmark({"tweet_id": tweet_id, "url": f"https://x.com/demo/status/{tweet_id}"})

        def remote(tweet_id, **_kwargs):
            if tweet_id == "702":
                raise self.project.XResultUnknown("取消收藏结果待核对。再次提交将先读取 X 状态。")
            return True

        with patch.object(self.project, "x_delete_bookmark", side_effect=remote):
            self.project.delete_job = {
                "status": "running", "resolved_ids": [], "failed_ids": [], "removed": 0, "local_removed": 0,
            }
            self.project.x_operation_lock.acquire()
            self.project.delete_bookmarks_worker(["701", "702", "703"])

        job = self.project.get_delete_job()
        self.assertEqual(set(job["resolved_ids"]), {"701", "703"})
        self.assertEqual(job["failed_ids"], ["702"])
        self.assertEqual(job["status"], "failed")
        self.assertTrue(database.bookmark_exists("702"))
        self.assertTrue(database.deletion_needs_check("702"))
        self.assertEqual(database.get_unbookmark_failure_ids(), ["702"])
        self.assertFalse(database.bookmark_exists("701"))
        self.assertFalse(database.bookmark_exists("703"))

    def test_missing_details_refetch_fills_from_chrome_after_fxtwitter_401(self):
        from chrome_control import extract_logged_in_tweet

        database.save_bookmark({"tweet_id": "801", "url": "https://x.com/i/web/status/801"})
        database.update_metadata("801", {
            "metadata_status": "error",
            "metadata_error": "401 · FxTwitter 无权读取，帖子可能是私密的。",
        })
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("重新获取缺失信息", home)
        self.assertIn("失败原因：", home)
        self.assertIn("在 X 查看原帖", home)
        uncategorized = self.client.get("/?category=uncategorized").get_data(as_text=True)
        self.assertIn('id="uncategorized-refetch"', uncategorized)
        with patch.object(self.project, "start_metadata_task", return_value=True) as start:
            started = self.client.post("/start-fetch", json={"retry": "missing"})
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json["total"], 1)
        self.assertEqual([item["tweet_id"] for item in start.call_args.args[0]], ["801"])
        self.assertTrue(start.call_args.kwargs["chrome_fallback"])

        payload = {"data": {"tweetResult": {"result": {
            "rest_id": "801",
            "legacy": {
                "full_text": "from graphql",
                "created_at": "Wed Dec 03 00:00:00 +0000 2025",
                "extended_entities": {"media": [{
                    "type": "photo",
                    "media_url_https": "https://pbs.twimg.com/media/cover.jpg",
                }]},
            },
            "core": {"user_results": {"result": {
                "rest_id": "9",
                "core": {"name": "Private Author", "screen_name": "private_user"},
                "avatar": {"image_url": "https://pbs.twimg.com/profile_images/a.jpg"},
            }}},
        }}}}
        extracted = extract_logged_in_tweet(payload, "801")
        self.assertEqual(extracted["author_username"], "private_user")
        self.assertEqual(extracted["text"], "from graphql")

        fx = self.project.requests.Response()
        fx.status_code = 401
        fx._content = b'{"status":null,"author":null,"code":401}'

        class FakeReader:
            def read(self, tweet_id, expected_account=None):
                return extracted

        with patch.object(self.project.requests, "get", return_value=fx), \
                patch.object(self.project, "cache_image"):
            self.project.fetch_one_metadata(
                database.get_bookmark_batch(["801"])[0], chrome_reader=FakeReader(),
            )
        saved = database.get_bookmark_batch(["801"])[0]
        self.assertEqual(saved["metadata_status"], "success")
        self.assertEqual(saved["author_name"], "Private Author")
        self.assertEqual(saved["author_username"], "private_user")
        self.assertEqual(saved["text"], "from graphql")
        self.assertEqual(saved["thumbnail_url"], "https://pbs.twimg.com/media/cover.jpg")
        self.assertEqual(saved["url"], "https://x.com/private_user/status/801")
        self.assertIsNotNone(saved["category_id"])
        self.assertTrue(database.bookmark_exists("801"))

    def test_missing_details_keep_bookmark_and_link_when_chrome_cannot_read(self):
        database.save_bookmark({"tweet_id": "802", "url": "https://x.com/i/web/status/802"})
        fx = self.project.requests.Response()
        fx.status_code = 404
        fx._content = b'{"status":{"type":"tombstone","reason":"unavailable","id":"802"},"code":404}'

        class FakeReader:
            def read(self, tweet_id, expected_account=None):
                return {"availability": "unavailable"}

        with patch.object(self.project.requests, "get", return_value=fx):
            with self.assertRaises(ValueError):
                self.project.fetch_one_metadata(
                    database.get_bookmark_batch(["802"])[0], chrome_reader=FakeReader(),
                )
        self.project.record_fetch_failure("802", ValueError("X 显示原帖暂时不可用，已保留本地收藏。"))
        saved = database.get_bookmark_batch(["802"])[0]
        self.assertEqual(saved["metadata_status"], "error")
        self.assertTrue(database.bookmark_exists("802"))
        self.assertIsNone(database.skip_reason(saved))
        card = self.client.get("/?q=802").get_data(as_text=True)
        self.assertIn("失败原因：", card)
        self.assertIn("已保留本地收藏", card)
        self.assertIn("在 X 查看原帖", card)
        self.assertEqual([item["tweet_id"] for item in database.get_missing_detail_candidates()], ["802"])

    def test_chrome_deleted_stops_retry_without_removing_local_bookmark(self):
        database.save_bookmark({"tweet_id": "803", "url": "https://x.com/i/web/status/803"})
        fx = self.project.requests.Response()
        fx.status_code = 404
        fx._content = b'{"status":null,"code":404}'

        class FakeReader:
            def read(self, tweet_id, expected_account=None):
                return {"availability": "deleted"}

        with patch.object(self.project.requests, "get", return_value=fx):
            with self.assertRaises(self.project.PostUnavailable):
                self.project.fetch_one_metadata(
                    database.get_bookmark_batch(["803"])[0], chrome_reader=FakeReader(),
                )
        self.project.record_fetch_failure("803", self.project.PostUnavailable("deleted"))
        saved = database.get_bookmark_batch(["803"])[0]
        self.assertEqual(database.skip_reason(saved), "deleted")
        self.assertTrue(database.bookmark_exists("803"))
        self.assertEqual(database.get_missing_detail_candidates(), [])

    def test_manual_category_is_kept_after_chrome_refetch(self):
        database.save_bookmark({"tweet_id": "804", "url": "https://x.com/i/web/status/804"})
        folder = database.create_bookmark_category("手动保留")
        database.assign_bookmark_category(["804"], folder)
        fx = self.project.requests.Response()
        fx.status_code = 401
        fx._content = b'{"status":null,"code":401}'

        class FakeReader:
            def read(self, tweet_id, expected_account=None):
                return {
                    "availability": "ok",
                    "text": "kept manual",
                    "author_id": "4",
                    "author_name": "Manual Author",
                    "author_username": "manual_user",
                    "author_avatar": "",
                    "created_at": "",
                    "url": "https://x.com/manual_user/status/804",
                    "thumbnail_url": "",
                    "media_type": "",
                }

        with patch.object(self.project.requests, "get", return_value=fx), \
                patch.object(self.project, "cache_image"):
            self.project.fetch_one_metadata(
                database.get_bookmark_batch(["804"])[0], chrome_reader=FakeReader(),
            )
        saved = database.get_bookmark_batch(["804"])[0]
        self.assertEqual(saved["category_id"], folder)
        self.assertEqual(saved["category_manual"], 1)

    def test_failed_fetch_history_lists_retry_actions_collapsed(self):
        database.create_bookmark_category("待整理")
        database.save_bookmark({"tweet_id": "901", "url": "https://x.com/i/web/status/901"})
        database.save_bookmark({"tweet_id": "902", "url": "https://x.com/i/web/status/902"})
        database.update_metadata("901", {
            "metadata_status": "error",
            "metadata_error": "404 · FxTwitter 未找到帖子，暂时无法确认是否已删除。",
        })
        database.update_metadata("902", {
            "metadata_status": "error",
            "metadata_error": "401 · FxTwitter 无权读取，帖子可能是私密的。",
        })
        with database.database_session() as conn:
            conn.execute("INSERT INTO last_fetch_failures (tweet_id) VALUES ('902')")
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn('<details class="panel fetch-failures" id="fetch-failures">', home)
        self.assertNotIn('id="fetch-failures" open', home)
        self.assertIn("获取失败的帖子（2）", home)
        self.assertIn("展开 / 收起 ▾", home)
        self.assertIn("上一轮仅包含最近一次批量获取中仍然失败的帖子。已明确删除或封禁的帖子不再重试。", home)
        section = home[home.index('id="fetch-failures"'):home.index('id="my-bookmarks"')]
        self.assertIn("重试上一轮失败项", section)
        self.assertIn("重试全部失败项", section)
        self.assertIn("重试上一轮失败项（1）", section)
        self.assertIn("重试全部失败项（2）", section)
        home_with_tools = self.client.get("/").get_data(as_text=True)
        bulk = home_with_tools[home_with_tools.index('id="bulk-tools"'):home_with_tools.index('id="bookmark-grid"')]
        self.assertLess(bulk.index("全选筛选结果"), bulk.index("选择目标分类"))
        self.assertLess(bulk.index("选择目标分类"), bulk.index("移动选中项"))
        self.assertLess(bulk.index("移动选中项"), bulk.index("取消选中的收藏"))
        self.assertLess(bulk.index("取消选中的收藏"), bulk.index("重新获取信息"))

    def test_selected_refetch_uses_chrome_fallback_and_keeps_failed_bookmarks(self):
        database.save_bookmark({"tweet_id": "911", "text": "Keep filled", "url": "https://x.com/demo/status/911"})
        database.save_bookmark({"tweet_id": "912", "url": "https://x.com/i/web/status/912"})
        database.save_bookmark({"tweet_id": "913", "url": "https://x.com/i/web/status/913"})
        database.update_metadata("911", {"metadata_status": "success", "author_name": "Demo"})
        database.update_metadata("912", {
            "metadata_status": "error",
            "metadata_error": "401 · FxTwitter 无权读取，帖子可能是私密的。",
        })
        database.set_x_post_unavailable_reason("913", "deleted")
        empty = self.client.post("/start-fetch", json={"retry": "selected", "tweet_ids": []})
        self.assertEqual(empty.status_code, 400)
        skipped = self.client.post("/start-fetch", json={"retry": "selected", "tweet_ids": ["913"]})
        self.assertEqual(skipped.status_code, 200)
        self.assertFalse(skipped.json["ok"])
        with patch.object(self.project, "start_metadata_task", return_value=True) as start:
            started = self.client.post("/start-fetch", json={"retry": "selected", "tweet_ids": ["911", "912", "913"]})
        self.assertEqual(started.status_code, 200)
        self.assertEqual(started.json["total"], 2)
        self.assertEqual([item["tweet_id"] for item in start.call_args.args[0]], ["911", "912"])
        self.assertTrue(start.call_args.kwargs["chrome_fallback"])

        fx = self.project.requests.Response()
        fx.status_code = 404
        fx._content = b'{"status":{"type":"tombstone","reason":"unavailable","id":"912"},"code":404}'

        class FakeReader:
            def read(self, tweet_id, expected_account=None):
                return {"availability": "unavailable"}

        with patch.object(self.project.requests, "get", return_value=fx):
            with self.assertRaises(ValueError):
                self.project.fetch_one_metadata(
                    database.get_bookmark_batch(["912"])[0], chrome_reader=FakeReader(),
                )
        self.project.record_fetch_failure("912", ValueError("X 显示原帖暂时不可用，已保留本地收藏。"))
        self.assertTrue(database.bookmark_exists("912"))
        self.assertTrue(database.bookmark_exists("911"))
        self.assertIn("在 X 查看原帖", self.client.get("/?q=912").get_data(as_text=True))

    def test_confirmed_unavailable_unbookmark_archives_locally_after_snapshot(self):
        database.save_bookmark({
            "tweet_id": "921", "text": "Keep snapshot", "url": "https://x.com/demo/status/921",
        })
        with patch.object(self.project, "x_delete_bookmark", return_value=POST_UNAVAILABLE) as remote:
            removed = self.client.post("/delete-bookmark", data={
                "csrf_token": self.csrf, "tweet_id": "921",
            }, headers={"Accept": "application/json"})
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.json["message"], self.project.LOCAL_REMOVED)
        remote.assert_called_once()
        self.assertFalse(database.bookmark_exists("921"))
        trash = database.get_deleted_bookmarks()[0]
        self.assertEqual(trash["tweet_id"], "921")
        self.assertEqual(trash["text"], "Keep snapshot")
        self.assertEqual(trash["x_sync_status"], "local_unavailable")
        self.assertEqual(trash["x_post_unavailable_reason"], POST_UNAVAILABLE)
        self.assertIn("仅本地移除", self.client.get("/trash").get_data(as_text=True))
        self.assertEqual(database.import_remote_bookmarks(
            ["921"], observed_at=datetime.now(timezone.utc).isoformat(),
        ), 0)
        self.assertTrue(database.restore_deleted_bookmark("921"))
        self.assertEqual(database.get_bookmark_batch(["921"])[0]["text"], "Keep snapshot")

    def test_unconfirmed_or_unread_post_keeps_local_bookmark(self):
        import chrome_control
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        database.save_bookmark({"tweet_id": "922", "text": "Still local", "url": "https://x.com/demo/status/922"})
        with patch.object(chrome_control, "sync_playwright") as driver:
            page = MagicMock(url="https://x.com/i/web/status/922")
            browser = driver.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            browser.contexts = [SimpleNamespace(new_page=lambda: page)]
            page.goto.return_value.status = 503
            failed = self.client.post("/delete-bookmark", data={
                "csrf_token": self.csrf, "tweet_id": "922",
            }, headers={"Accept": "application/json"})
        self.assertEqual(failed.status_code, 502)
        self.assertTrue(database.bookmark_exists("922"))
        self.assertEqual(database.get_bookmark_batch(["922"])[0]["text"], "Still local")

        with patch.object(chrome_control, "sync_playwright") as driver, patch.object(
            chrome_control, "wait_for_stable_bookmark_state",
            side_effect=PlaywrightTimeoutError("Bookmark state did not stabilize."),
        ):
            page = MagicMock(url="https://x.com/i/web/status/922")
            browser = driver.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            browser.contexts = [SimpleNamespace(new_page=lambda: page)]
            page.goto.return_value.status = 200
            unread = self.client.post("/delete-bookmark", data={
                "csrf_token": self.csrf, "tweet_id": "922",
            }, headers={"Accept": "application/json"})
        self.assertEqual(unread.status_code, 502)
        self.assertTrue(database.bookmark_exists("922"))
        self.assertEqual(database.get_bookmark_batch(["922"])[0]["text"], "Still local")

        with patch.object(chrome_control, "sync_playwright") as driver, patch.object(
            chrome_control, "wait_for_stable_bookmark_state", return_value=POST_UNAVAILABLE,
        ), patch.object(chrome_control, "wait_for_confirmed_control") as buttons:
            page = MagicMock(url="https://x.com/i/web/status/922")
            browser = driver.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            browser.contexts = [SimpleNamespace(new_page=lambda: page)]
            page.goto.return_value.status = 404
            confirmed = self.client.post("/delete-bookmark", data={
                "csrf_token": self.csrf, "tweet_id": "922",
            }, headers={"Accept": "application/json"})
        self.assertEqual(confirmed.status_code, 200)
        self.assertFalse(database.bookmark_exists("922"))
        buttons.assert_not_called()

    def test_old_lan_settings_keep_tailscale_password_on(self):
        with database.database_session() as conn:
            conn.execute("DROP TABLE lan_access_settings")
            conn.execute("""
                CREATE TABLE lan_access_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    password_required INTEGER NOT NULL CHECK (password_required IN (0, 1))
                )
            """)
            conn.execute("INSERT INTO lan_access_settings (id, password_required) VALUES (1, 0)")
        database.init_db()
        self.assertFalse(database.lan_password_required())
        self.assertTrue(database.tailscale_password_required())
        database.set_tailscale_password_required(False)
        self.assertFalse(database.lan_password_required())
        self.assertFalse(database.tailscale_password_required())
        database.set_lan_password_required(True)
        self.assertTrue(database.lan_password_required())
        self.assertFalse(database.tailscale_password_required())

    def test_launcher_fails_when_port_8765_is_busy(self):
        import os
        import socket
        from scripts.desktop import launcher

        previous = Path.cwd()
        self.addCleanup(os.chdir, previous)
        holder = socket.socket()
        holder.bind(("127.0.0.1", 8765))
        holder.listen(1)
        self.addCleanup(holder.close)
        with self.assertRaisesRegex(RuntimeError, "8765"):
            launcher.start_website(Path(__file__).resolve().parents[1], "http://127.0.0.1:0")
