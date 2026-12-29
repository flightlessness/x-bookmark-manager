import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from html import unescape
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs, urlencode, urlsplit

import database
from chrome_control import (
    POST_DELETED,
    POST_NOTICE_STATES,
    POST_SUSPENDED,
    POST_UNAVAILABLE,
    READ_ADD_BOOKMARK,
    READ_BOOKMARK_STATE,
    READ_REMOVE_BOOKMARK,
    UNBOOKMARK_CONCURRENCY,
)
from scripts.desktop import launcher
from scripts.desktop.launcher import ShutdownGate, can_close_website
from scripts.diagnostics.bookmark_sync_diagnostic import (
    BOOKMARK_NETWORK_ERROR,
    analyze_pages,
    analyze_report,
    embedded_bookmark_page,
    follow_bookmark_pages,
    is_bookmarks_request,
    parse_page,
    try_direct_pagination,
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
    def test_direct_pagination_uses_the_observed_endpoint_and_cursor(self):
        first = {"request_cursor": None, "page": parse_page(timeline("10", cursor="next"))}
        payload = timeline("11")
        payload["data"]["bookmark_timeline_v2"]["timeline"]["instructions"].append(
            {"type": "TimelineTerminateTimeline", "direction": "Bottom"}
        )
        template = Mock(method="GET", url=(
            "https://x.com/i/api/graphql/example/BookmarkTimeline?" + urlencode({
                "variables": json.dumps({"count": 20, "cursor": "old"}), "features": "{}",
            })
        ))
        template.all_headers.return_value = {"x-twitter-active-user": "yes", "cookie": "fixture"}
        page = Mock()
        page.evaluate.return_value = {"status": 200, "data": payload}
        records = [first]
        self.assertEqual(follow_bookmark_pages(page, records, template, [], None), "end_confirmed")
        sent = page.evaluate.call_args.args[1]
        variables = json.loads(parse_qs(urlsplit(sent["url"]).query)["variables"][0])
        self.assertEqual(variables, {"count": 20, "cursor": "next"})
        self.assertEqual(sent["headers"], {"x-twitter-active-user": "yes"})
        self.assertEqual(analyze_pages(records)["unique_tweet_ids"], ["10", "11"])

        page.evaluate.reset_mock()
        page.evaluate.return_value = {"status": 429, "data": None}
        records = [first]
        self.assertEqual(follow_bookmark_pages(page, records, template, [], None), "direct_rate_limited")
        self.assertEqual(records, [first])
        self.assertEqual(page.evaluate.call_count, 1)

        page.evaluate.return_value = {"status": 403, "data": None}
        observer = Mock()
        self.assertIsNone(try_direct_pagination(page, records, {}, [template], [], None, observer))
        page.remove_listener.assert_called_once_with("request", observer)
        page.on.assert_called_once_with("request", observer)
        self.assertEqual(records, [first])

    def test_direct_repeated_tail_requires_two_matching_reads(self):
        def capture(ids):
            first = parse_page(timeline("10", cursor="tail")) | {"tweet_ids": ids}
            empty = first | {"tweet_ids": []}
            return {
                "stop_reason": "direct_repeated_tail", "requests": [
                    {"request_cursor": None, "page": first},
                    {"request_cursor": "tail", "page": empty, "source": "direct_pagination"},
                ],
            }

        ids = ["10", "11", "12", "13", "14"]
        report = capture(ids)
        self.assertEqual(analyze_report(report)["status"], "incomplete")
        self.assertEqual(analyze_report(report | {"verification": capture(ids[::-1])})["status"], "incomplete")
        self.assertEqual(analyze_report(report | {"verification": capture(ids)})["status"], "probable_end")

    def test_desktop_start_does_not_open_or_collect_x(self):
        context_manager = MagicMock()
        browser = context_manager.__enter__.return_value.chromium.connect_over_cdp.return_value
        blank = Mock(url="about:blank")
        blank.is_closed.return_value = False
        browser_context = Mock(pages=[blank])
        browser.contexts = [browser_context]
        project = SimpleNamespace(request_shutdown=Mock(), fetch_lock=Lock(), fetch_state={"status": "idle"},
                                  get_sync_state=lambda: {"status": "idle"},
                                  get_delete_job=lambda: {"status": "idle"})
        with TemporaryDirectory() as temp, patch.object(launcher, "notify"), patch.object(
            launcher, "next_command", side_effect=lambda commands: (commands.put(""), commands.put("quit")),
        ), patch.object(launcher, "wait_for_chrome", return_value="http://127.0.0.1:9223"), patch.object(
            launcher, "start_website", return_value=(project, ShutdownGate(None), Mock(), "http://127.0.0.1:8765"),
        ), patch.object(launcher.subprocess, "Popen", return_value=Mock(poll=lambda: None)) as popen:
            launcher.run(Path(temp), Path(temp), StringIO(), RuntimeError, lambda: context_manager)
        browser_context.new_page.assert_not_called()
        self.assertEqual(popen.call_count, 1)

    def test_chrome_port_publish_and_connect_retry(self):
        proc = Mock(poll=lambda: None)
        with TemporaryDirectory() as temp:
            path = Path(temp) / "DevToolsActivePort"
            path.write_text("99999\n/devtools/browser/bad")
            with patch.object(launcher.time, "sleep", side_effect=lambda _: path.write_text(
                "53782\n/devtools/browser/test"
            )):
                url = launcher.wait_for_chrome(Path(temp), proc)
            self.assertEqual(url, "http://127.0.0.1:53782")
        driver = Mock()
        browser = Mock(contexts=[Mock()])
        connect = driver.chromium.connect_over_cdp
        connect.side_effect = [RuntimeError("port opening"), browser]
        with patch.object(launcher.time, "sleep"):
            self.assertIs(launcher.connect_chrome(driver, proc, url, RuntimeError), browser)
        self.assertEqual(connect.call_count, 2)
        proc.poll = lambda: 1
        with self.assertRaises(launcher.ChromeDisconnected):
            launcher.connect_chrome(driver, proc, url, RuntimeError)
        self.assertEqual(connect.call_count, 2)

    def test_chrome_uses_its_own_tab_and_handles_disconnect(self):
        context_manager = MagicMock()
        browser = context_manager.__enter__.return_value.chromium.connect_over_cdp.return_value
        restored = Mock(url="https://example.org")
        context = Mock(pages=[restored])
        browser.contexts = [context]
        browser.is_connected.return_value = False
        gate, server = ShutdownGate(None), Mock()
        project = SimpleNamespace(request_shutdown=Mock(), fetch_lock=Lock(), fetch_state={"status": "idle"},
                                  get_sync_state=lambda: {"status": "idle"},
                                  get_delete_job=lambda: {"status": "idle"})
        proc = Mock(poll=lambda: None)
        with (
            TemporaryDirectory() as temp, patch.object(launcher, "notify"),
            patch.object(launcher, "next_command", side_effect=lambda commands: commands.put("open")),
            patch.object(launcher, "wait_for_chrome", return_value="http://127.0.0.1:53642"),
            patch.object(launcher, "start_website", return_value=(project, gate, server, "http://127.0.0.1:8765")),
            patch.dict(os.environ, {"FLASK_SECRET_KEY": "dummy", "X_BOOKMARK_LAN_PASSWORD": "dummy"}),
            patch.object(launcher.subprocess, "Popen", return_value=proc) as popen,
        ):
            with self.assertRaises(launcher.ChromeDisconnected):
                launcher.run(Path(temp), Path(temp), StringIO(), RuntimeError, lambda: context_manager)
            self.assertIn(f"--user-data-dir={Path(temp) / 'Chrome'}", popen.call_args.args[0])
            self.assertNotIn("FLASK_SECRET_KEY", popen.call_args.kwargs["env"])
            self.assertNotIn("X_BOOKMARK_LAN_PASSWORD", popen.call_args.kwargs["env"])
        self.assertTrue(gate.closing)
        project.request_shutdown.assert_called()
        server.shutdown.assert_called_once()
        server.server_close.assert_called_once()
        restored.goto.assert_not_called()
        context.new_page.assert_called_once()

    def test_chrome_refuses_an_in_use_profile(self):
        with TemporaryDirectory() as temp, patch.object(launcher.subprocess, "Popen") as popen:
            profile = Path(temp) / "Chrome"
            profile.mkdir()
            (profile / "SingletonLock").symlink_to(f"host-{os.getpid()}")
            (profile / "DevToolsActivePort").write_text("keep")
            with self.assertRaises(launcher.ChromeProfileBusy):
                launcher.run(Path(temp), Path(temp), StringIO(), RuntimeError, Mock())
            popen.assert_not_called()
            self.assertEqual((profile / "DevToolsActivePort").read_text(), "keep")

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

    def test_desktop_waits_for_sync_and_background_deletion(self):
        gate = ShutdownGate(None)
        gate.begin()
        state = {"status": "running"}
        deletion = {"status": "idle"}
        app = SimpleNamespace(
            request_shutdown=Mock(), fetch_lock=Lock(), fetch_state={"status": "idle"}, fetch_resume_event=Event(),
            get_sync_state=lambda: state,
            get_delete_job=lambda: deletion,
        )
        self.assertFalse(can_close_website(app, gate))
        state["status"] = "completed"
        deletion["status"] = "running"
        self.assertFalse(can_close_website(app, gate))
        deletion["status"] = "completed"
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
        list_token_path = patch.object(self.project, "LIST_TOKEN_FILE", self.temp / f"{self._testMethodName}-lists.json")
        list_token_path.start()
        self.addCleanup(list_token_path.stop)
        database.init_db()
        self.client = self.project.app.test_client()
        self.client.get("/")
        with self.client.session_transaction() as session:
            self.csrf = session["csrf_token"]

    def test_card_batches_match_filtered_order_and_skip_missing_records(self):
        ids = [str(i) for i in range(100, 221)]
        links = [(i, f"https://x.com/demo/status/{i}", n) for n, i in enumerate(ids, 1)]
        self.assertEqual(database.import_links(links + links[:1]), len(ids))
        self.assertEqual(database.import_links(links), 0)
        database.save_bookmark({"tweet_id": "42", "url": "https://x.com/other/status/42"})
        home = self.client.get("/?q=demo&order=reverse").get_data(as_text=True)
        visible = re.findall(r'data-bookmark-id="([0-9]+)"', home)
        pending = json.loads(re.search(r'id="pending-cards">(.+?)</script>', home)[1])
        limit = self.project.CARD_BATCH
        self.assertEqual(len(visible), limit)
        self.assertEqual(visible + pending, ids[::-1])
        with database.database_session() as conn:
            conn.execute("DELETE FROM bookmarks WHERE tweet_id=?", (pending[1],))
        form = {"tweet_id": pending[:limit], "csrf_token": self.csrf, "q": "demo", "order": "reverse"}
        response = self.client.post("/bookmark-cards", data=form)
        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertEqual(re.findall(r'data-bookmark-id="([0-9]+)"', html), pending[:1] + pending[2:limit])
        self.assertIn('name="q" value="demo"', html)
        for invalid in ({"tweet_id": pending}, {"tweet_id": ["x"]}, {"csrf_token": ""}):
            self.assertEqual(self.client.post("/bookmark-cards", data=form | invalid).status_code, 400)

    def test_shutdown_wakes_paused_worker_without_starting_next_item(self):
        project = self.project
        with (
            patch.object(project, "shutdown_requested", Event()),
            patch.object(project, "fetch_resume_event", Event()),
            patch.object(project, "fetch_state", {"status": "paused"}),
            patch.object(project, "queued_sync_metadata", {"8"}),
            patch.object(project, "fetch_one_metadata") as fetch,
            patch.object(project, "start_metadata_task") as start,
        ):
            gate = ShutdownGate(None)
            gate.begin()
            self.assertFalse(launcher.can_close_website(project, gate))
            self.assertTrue(project.fetch_resume_event.is_set())
            project.fetch_worker([{"tweet_id": "7"}])
            self.assertTrue(launcher.can_close_website(project, gate))
            fetch.assert_not_called()
            start.assert_not_called()

    def test_offline_and_rate_limit_stop_fetch_without_exhausting_library(self):
        project = self.project
        for i in range(25):
            database.save_bookmark({"tweet_id": str(i)})
        for exc, attempts in ((project.requests.HTTPError(response=Mock(status_code=429)), 1),
                              (project.requests.ConnectionError("offline"), 3)):
            with (
                patch.object(project, "fetch_state", project.fetch_state.copy()),
                patch.object(project, "fetch_one_metadata", side_effect=exc) as fetch,
                patch.object(project.time, "sleep"),
            ):
                pending = database.get_fetch_candidates()
                project.fetch_worker(pending)
                self.assertEqual(fetch.call_count, attempts)
                self.assertEqual(project.fetch_state["status"], "error")
                self.assertEqual(len(database.get_fetch_candidates()), len(pending) - attempts)

    def test_account_switch_does_not_import_or_advance_head(self):
        project = self.project
        report = dict(status="incomplete", stop_reason="account_changed", unique_tweet_ids=["52"])
        with (
            patch.object(project, "sync_state", project.sync_defaults.copy()),
            patch.object(project, "collect_report", return_value=report),
            patch.object(project, "reconcile_removed_bookmarks") as reconcile,
        ):
            project.sync_worker("full")
            self.assertEqual(project.get_sync_state()["status"], "error")
            self.assertEqual(database.get_bookmark_ids(), set())
            self.assertEqual(database.get_x_bookmark_sync_head(), [])
            reconcile.assert_not_called()

    def test_sync_is_bound_across_sessions_without_advancing_foreign_head(self):
        project = self.project
        database.import_remote_bookmarks(["51"], x_order=["51"], account="Alpha",
            observed_at="2025-01-01T00:00:00+00:00", sync_head=["51"])
        with database.database_session() as conn:
            conn.execute("DROP TABLE x_sync_identity")  # v0.2.0 upgrade
        database.init_db()
        self.assertEqual(database.library_account(), "alpha")
        with (
            patch.object(project, "collect_report") as capture,
            patch.object(project, "sync_state", project.sync_defaults.copy()),
            patch.object(project, "start_queued_metadata") as queued,
            patch.object(project, "reconcile_removed_bookmarks") as reconcile,
        ):
            for mode, account in (("incremental", "beta"), ("full", "beta"), ("incremental", None)):
                capture.return_value = dict(status="complete", reason="end", stop_reason="complete",
                    unique_tweet_ids=["52"], sync_head=["52"], account=account,
                    started_at=datetime.now(timezone.utc).isoformat())
                project.sync_worker(mode)
                self.assertEqual(capture.call_args.kwargs["expected_account"], "alpha")
                self.assertEqual(project.get_sync_state()["status"], "error")
                self.assertEqual(database.get_bookmark_ids(), {"51"})
                self.assertEqual(database.get_x_bookmark_sync_head(), ["51"])
            queued.assert_not_called()
            reconcile.assert_not_called()
        with database.database_session() as conn:
            conn.execute("DELETE FROM bookmarks")
        database.init_db()
        with self.assertRaises(database.SyncAccountError):
            database.import_remote_bookmarks(["52"], account="beta")
        self.assertEqual(database.get_bookmark_ids(), set())
        self.assertEqual(database.library_account(), "alpha")

    def test_mixed_legacy_library_is_preserved(self):
        for post in ("61", "62"):
            database.save_bookmark({"tweet_id": post})
        with database.database_session() as conn:
            conn.execute("UPDATE bookmarks SET x_bookmark_account = 'fixture' || tweet_id")
        database.init_db()
        with self.assertRaises(database.SyncAccountError):
            database.library_account()
        self.assertEqual(database.get_bookmark_ids(), {"61", "62"})

    def test_large_urlencoded_move(self):
        database.save_bookmark({"tweet_id": "1000000000000000000"})
        ids = [str(10**18 + i) for i in range(20000)]
        response = self.client.post("/categories/move", data={"tweet_id": ids,
            "csrf_token": self.csrf, "destination": "uncategorized"}, headers={"Accept": "application/json"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(database.count_bookmarks(), 1)

    def test_ambiguous_response_never_archives(self):
        project = self.project
        database.save_bookmark({"tweet_id": "101"})
        with patch.object(project, "x_delete_bookmark", return_value=None):
            self.assertEqual(project.remove_one_bookmark("101")[1], 502)
        self.assertTrue(database.deletion_needs_check("101"))
        for answer in (None, "unknown"):
            with patch.object(project, "x_delete_bookmark", return_value=answer) as remote:
                self.assertEqual(project.remove_one_bookmark("101")[1], 502)
                remote.assert_called_once_with("101", check_only=True)
                self.assertTrue(database.deletion_needs_check("101"))
        self.assertTrue(database.bookmark_exists("101"))

    def test_quitting_a_batch_finishes_only_the_current_removal(self):
        project = self.project
        window = UNBOOKMARK_CONCURRENCY
        tweet_ids = [str(101 + index) for index in range(window + 1)]
        for post in tweet_ids:
            database.save_bookmark({"tweet_id": post})
        stop = Event()
        started = []
        started_lock = Lock()
        window_ready = Event()
        release = Event()

        def confirm(post, **_kwargs):
            self.assertTrue(database.deletion_needs_check(post))
            with started_lock:
                started.append(post)
                if len(started) >= window:
                    stop.set()
                    window_ready.set()
            self.assertTrue(release.wait(3))
            return True

        finished = Event()

        def run_worker():
            try:
                project.delete_bookmarks_worker(tweet_ids)
            finally:
                finished.set()

        with (
            patch.object(project, "delete_job", {"status": "running", "resolved_ids": []}),
            patch.object(project, "shutdown_requested", stop),
            patch.object(project, "x_operation_lock", Lock()),
            patch.object(project, "x_delete_bookmark", side_effect=confirm) as remote,
        ):
            project.x_operation_lock.acquire()
            worker = ThreadPoolExecutor(max_workers=1)
            try:
                worker.submit(run_worker)
                self.assertTrue(window_ready.wait(3))
                with started_lock:
                    self.assertEqual(set(started), set(tweet_ids[:-1]))
                release.set()
                self.assertTrue(finished.wait(3))
            finally:
                release.set()
                worker.shutdown(wait=True)
            self.assertFalse(project.x_operation_lock.locked())
            self.assertEqual(set(project.get_delete_job()["resolved_ids"]), set(tweet_ids[:-1]))
            self.assertEqual({call.args[0] for call in remote.call_args_list}, set(tweet_ids[:-1]))
        self.assertEqual(database.get_bookmark_ids(), {tweet_ids[-1]})

    def test_hidden_conflicting_and_unrelated_controls_are_rejected(self):
        import chrome_control
        from x_web import XWebError
        article = Mock()
        owner = Mock()
        article.element_handle.return_value = owner

        def locator_for(handles):
            locator = MagicMock()
            locator.count.return_value = len(handles)
            locator.nth.side_effect = lambda index: SimpleNamespace(
                element_handle=Mock(return_value=handles[index])
            )
            return locator

        for counts, visible, matches in (
            ((0, 0), True, True), ((1, 1), True, True), ((2, 0), True, True),
            ((1, 0), False, True), ((0, 1), False, True),
            ((1, 0), True, False), ((0, 1), True, False),
        ):
            with self.subTest(counts=counts, visible=visible, matches=matches):
                remove = [Mock() for _ in range(counts[0])]
                add = [Mock() for _ in range(counts[1])]
                for button in remove + add:
                    button.is_visible.return_value = visible
                    button.evaluate.side_effect = lambda script, arg, matches=matches: (
                        True if script.startswith("(button, article)") else matches
                    )
                article.locator.side_effect = lambda selector, remove=remove, add=add: locator_for(
                    remove if "removeBookmark" in selector or "aria-pressed=\"true\"" in selector else add
                )
                with self.assertRaises(XWebError):
                    chrome_control.confirmed_control(article, "123")

    def test_chrome_error_does_not_persist_browser_details(self):
        import chrome_control
        database.save_bookmark({"tweet_id": "215"})
        with patch.object(chrome_control, "sync_playwright") as playwright:
            chromium = playwright.return_value.__enter__.return_value.chromium
            chromium.connect_over_cdp.side_effect = chrome_control.PlaywrightError("private fixture address")
            message, code = self.project.remove_one_bookmark("215")
        self.assertEqual(code, 502)
        self.assertNotIn("private fixture", message)
        self.assertNotIn("private fixture", database.get_deleted_bookmarks()[0]["x_sync_error"])
        self.assertTrue(database.bookmark_exists("215"))

    def test_confirmed_removal_pins_the_control_and_rechecks_after_click(self):
        import chrome_control
        database.save_bookmark({"tweet_id": "216"})
        with (
            patch.object(chrome_control, "sync_playwright") as playwright,
            patch.object(chrome_control, "wait_for_confirmed_control") as ready,
            patch.object(chrome_control, "resolve_target_article") as current,
            patch.object(chrome_control, "confirmed_control") as confirmed,
        ):
            page = MagicMock(url="https://x.com/i/status/216")
            page.goto.return_value.status = 200
            page.evaluate.return_value = "bookmarked"
            browser = playwright.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            browser.contexts = [SimpleNamespace(new_page=lambda: page)]
            article, control = Mock(), Mock()
            ready.return_value = (article, True, control)
            current.return_value = article
            confirmed.return_value = (False, Mock())
            with patch.object(chrome_control, "confirm_bookmark_removed", return_value=True):
                self.assertEqual(self.project.remove_one_bookmark("216")[1], 200)
            control.click.assert_called_once()
            control.scroll_into_view_if_needed.assert_called()
            self.assertFalse(database.bookmark_exists("216"))

    def test_account_mismatch_cannot_remove_or_archive(self):
        import chrome_control
        database.import_remote_bookmarks(["214"], x_order=["214"], account="expected",
                                         observed_at=datetime.now(timezone.utc).isoformat())
        with (
            patch.object(chrome_control, "sync_playwright") as playwright,
            patch.object(chrome_control, "current_x_account", return_value="other"),
            patch.object(chrome_control, "wait_for_confirmed_control") as controls,
        ):
            page = MagicMock(url="https://x.com/i/status/214")
            page.is_closed.return_value = False
            page.goto.return_value.status = 200
            page.evaluate.return_value = "bookmarked"
            browser = playwright.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            browser.contexts = [SimpleNamespace(new_page=lambda: page)]
            message, code = self.project.remove_one_bookmark("214")
            self.assertEqual(code, 502)
            self.assertIn("账号", message)
            controls.assert_not_called()
            page.close.assert_called_once()
            self.assertTrue(database.bookmark_exists("214"))

    def test_sync_excludes_overlapping_deletes_and_releases_lock_on_start_error(self):
        project = self.project
        with patch.object(project, "sync_state", project.sync_defaults.copy()):
            form = {"csrf_token": self.csrf, "tweet_id": "121"}
            with project.x_operation_lock:
                for path in ("/sync/start", "/delete-bookmark", "/delete-bookmarks/start"):
                    self.assertEqual(self.client.post(path, data=form).status_code, 409)
            with patch.object(project.threading.Thread, "start", side_effect=RuntimeError), self.assertLogs(project.app.logger):
                self.assertEqual(self.client.post("/sync/start", data=form).status_code, 500)
            self.assertFalse(project.x_operation_lock.locked())

    def test_language_switch_persists_without_translating_user_content(self):
        database.save_bookmark({"tweet_id": "9001", "text": "搜索", "author_name": "未分类"})
        response = self.client.get("/settings/language/en/index?q=9001", follow_redirects=True)
        self.assertEqual(response.request.args["q"], "9001")
        html = response.get_data(as_text=True)
        self.assertIn('<html lang="en">', html)
        self.assertIn("My bookmarks", html)
        self.assertIn("搜索", html)
        self.assertIn("未分类", html)
        html = self.client.post("/import-notes", data={"notes": "https://x.com/test/status/9001"}).get_data(as_text=True)
        self.assertIn("Duplicates skipped: 1", html)
        response = self.client.post("/categories", data={"action": "create", "csrf_token": self.csrf, "name": "搜索"},
                                    follow_redirects=True)
        self.assertIn("Created category “搜索”.", response.get_data(as_text=True))
        self.assertEqual(self.client.get("/sync/status").json["message"], "Ready to sync.")
        self.assertIn("Trash is empty.", self.client.get("/trash").get_data(as_text=True))
        self.client.get("/settings/language/zh/trash_route")
        self.assertIn("回收站还是空的。", self.client.get("/trash").get_data(as_text=True))

    def test_english_pages_and_error_paths(self):
        from ui_strings import english
        database.save_bookmark({"tweet_id": "441", "author_id": "101", "text": "Read later"})
        self.client.get("/settings/language/en/index")
        sync_redirect = self.client.get("/sync")
        self.assertEqual(sync_redirect.status_code, 302)
        self.assertTrue(sync_redirect.headers["Location"].endswith("/#sync"))
        for path in ["/", "/trash", "/following"]:
            page = self.client.get(path)
            self.assertEqual(page.status_code, 200)
            html = page.get_data(as_text=True)
            self.assertIn('<html lang="en">', html)
            self.assertIn("简体中文", html)
            visible = re.sub(r"<(script|style)\b.*?</\1>", "", html, flags=re.S)
            self.assertNotRegex(visible.replace("简体中文", ""), "[一-龥]")
        self.assertIn("Author 101 · 1 post<", self.client.get("/").get_data(as_text=True))
        denied = self.client.get("/", base_url="http://example.com", headers={"Accept-Language": "en-US"})
        self.assertEqual(denied.status_code, 403)
        self.assertIn("Use the local address", denied.get_data(as_text=True))
        self.assertEqual(english("已移动 {count} 条收藏。").format(count=1), "Bookmarks moved: 1.")
        self.assertEqual(english("取消收藏失败：Chrome 页面操作超时。"), "Could not remove bookmark. Chrome timed out.")
        self.assertEqual(english("X List 请求未确认成功（HTTP 403）。"), "X List request not confirmed (HTTP 403).")
        self.assertEqual(self.client.get("/settings/language/en/unknown").status_code, 404)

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

    def test_retry_last_round_is_persistent_and_excludes_explicit_tombstones(self):
        project = self.project
        for n in range(10, 18):
            database.save_bookmark({"tweet_id": str(n), "source_order": n})
        database.update_metadata("10", {"metadata_status": "error", "metadata_error": "old"})
        database.set_x_post_unavailable_reason("17", POST_DELETED)

        def response(code, data):
            r = project.requests.Response()
            r.status_code = code
            r._content = json.dumps(data).encode()
            return r

        replies = [
            response(401, {"status": None}),
            response(404, {"status": None}),
            response(404, {"status": {"type": "tombstone", "reason": "deleted", "id": "13"}}),
            response(200, {"status": {"type": "tombstone", "reason": "suspended", "id": "14"}}),
            response(404, {"status": {"type": "tombstone", "reason": "deleted", "id": "9000"}}),
            response(200, {"status": {"text": "valid", "quote": {"type": "tombstone", "reason": "deleted"}}}),
        ]
        with (
            patch.object(project.requests, "get", side_effect=replies) as get,
            patch.object(project, "fetch_state", project.fetch_state.copy()),
            patch.object(project.time, "sleep"),
        ):
            project.fetch_worker(database.get_fetch_candidates())
            self.assertEqual(get.call_count, 6)
        database.init_db()
        self.assertEqual(database.get_metadata_counts()["skipped"], 3)
        self.assertEqual(database.get_metadata_counts()["last_failed"], 3)
        self.assertEqual(database.count_bookmarks(), 8)
        self.assertEqual([b["tweet_id"] for b in database.get_fetch_candidates(True)], ["10", "11", "12", "15"])
        page = self.client.get("/").get_data(as_text=True)
        for phrase in ("重试上一轮失败项", "重试全部失败项", "401 ·", "404 ·", "已停止重试"):
            self.assertIn(phrase, page)
        with patch.object(project, "start_metadata_task", return_value=True) as start:
            self.assertEqual(self.client.post("/start-fetch", json={"retry":"last"}).json["total"], 3)
            self.assertEqual([b["tweet_id"] for b in start.call_args.args[0]], ["11", "12", "15"])
        with patch.object(project.requests, "get", return_value=response(200, {"status":{"text":"ok"}})) as get:
            for post in ("13", "14", "17", "11"):
                self.client.post("/retry-one", data={"tweet_id":post})
            get.assert_called_once()
        self.assertEqual(database.get_metadata_counts()["last_failed"], 2)
        with patch.object(project.requests, "get", return_value=response(200, {"status":{"text":"ok"}})), \
                patch.object(project, "fetch_state", project.fetch_state.copy()), patch.object(project.time, "sleep"):
            project.fetch_worker(database.get_fetch_candidates(last_only=True))
        self.assertEqual(database.get_metadata_counts()["last_failed"], 0)
        self.assertEqual(database.get_metadata_counts()["error"], 1)
        # A fresh, verified X state can clear an older suspension.
        database.set_x_post_unavailable_reason("14", None)
        self.assertEqual(database.get_metadata_counts()["error"], 2)
        with patch.object(project, "x_delete_bookmark") as remote:
            self.assertEqual(project.remove_one_bookmark("13"), (project.LOCAL_REMOVED, 200))
            remote.assert_not_called()

    def test_confirmed_tombstones_archive_locally_only_on_request(self):
        project = self.project
        for i, reason in (("41", POST_DELETED), ("42", POST_SUSPENDED), ("43", POST_UNAVAILABLE)):
            database.save_bookmark({"tweet_id": i, "text":"archive me"})
            database.set_x_post_unavailable_reason(i, reason)
        with (
            patch.object(project, "x_delete_bookmark", side_effect=project.XWebError("offline")) as click,
            patch.object(project, "delete_job", {"status":"running", "resolved_ids":[]}),
            patch.object(project, "x_operation_lock", Lock()),
        ):
            project.x_operation_lock.acquire()
            project.delete_bookmarks_worker(["41","42","43"])
            job = project.get_delete_job()
            self.assertEqual(job["local_removed"],2)
            self.assertEqual(job["removed"],0)
            self.assertEqual(job["failed_id"],"43")
            self.assertEqual([call.args[0] for call in click.call_args_list], ["43"])
        self.assertEqual(database.get_bookmark_ids(), {"43"})
        self.assertEqual(database.import_remote_bookmarks(["41","42"],observed_at=datetime.now(timezone.utc).isoformat()),0)
        with patch.object(project, "x_delete_bookmark", return_value=POST_UNAVAILABLE) as unavailable:
            self.assertEqual(project.remove_one_bookmark("43"), (project.LOCAL_REMOVED, 200))
            unavailable.assert_called_once()
        self.assertFalse(database.bookmark_exists("43"))
        self.assertEqual(database.get_deleted_bookmarks()[0]["x_sync_status"], "local_unavailable")
        self.assertEqual(database.import_remote_bookmarks(["43"],observed_at=datetime.now(timezone.utc).isoformat()),0)
        self.assertIn("仅本地移除",self.client.get("/trash").get_data(as_text=True))
        self.assertTrue(database.restore_deleted_bookmark("41"))
        self.assertEqual(database.get_bookmark_batch(["41"])[0]["text"],"archive me")
        self.assertEqual(database.get_fetch_candidates(True), [])

    def test_live_post_notice_requires_explicit_reason(self):
        import chrome_control
        with patch.object(chrome_control, "sync_playwright") as driver, patch.object(chrome_control, "wait_for_confirmed_control") as buttons:
            page = MagicMock(url="https://x.com/i/status/50")
            browser = driver.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            browser.contexts = [SimpleNamespace(new_page=lambda: page)]
            page.goto.return_value.status = 404
            for reason in (POST_UNAVAILABLE, POST_SUSPENDED, POST_DELETED):
                page.evaluate.return_value = reason
                database.save_bookmark({"tweet_id":"50"})
                result = self.project.remove_one_bookmark("50")
                self.assertEqual(result, (self.project.LOCAL_REMOVED,200))
                self.assertFalse(database.bookmark_exists("50"))
                self.assertEqual(database.get_deleted_bookmarks()[0]["x_sync_status"], "local_unavailable")
            buttons.assert_not_called()

    def test_lost_click_confirmation_uses_one_read_only_check(self):
        project = self.project
        database.import_remote_bookmarks(["65"], x_order=["65"],account="fixture",
            observed_at=datetime.now(timezone.utc).isoformat())
        with (
            patch.object(project, "x_delete_bookmark", side_effect=project.XResultUnknown("unknown")) as click,
            patch.object(project, "verify_bookmark_states", return_value=((i, False) for i in ["65"])) as verify,
        ):
            self.assertEqual(project.remove_one_bookmark("65")[1],200)
            click.assert_called_once_with("65",expected_account="fixture")
            verify.assert_called_once_with({"65":""},"fixture")

    def test_profiles_in_library_trash_and_following(self):
        for n, attrs in [("41",{"author_username":"alice"}),("42",{"url":"https://x.com/bob/status/42"})]:
            database.save_bookmark({"tweet_id": n})
            database.update_metadata(n, {"author_avatar": "https://example.org/p.png", **attrs})
        html=self.client.get("/",headers={"User-Agent":"iPhone"}).get_data(as_text=True)
        for name in ("alice","bob"):
            self.assertIn('class="author-avatar-link" href="https://x.com/'+name+'"',html)
        database.prepare_delete("41")
        database.finalize_delete("41")
        self.assertIn('class="author-avatar-link" href="https://x.com/alice"',self.client.get("/trash").get_data(as_text=True))
        self.assertFalse(self.project.x_profile_url({"author_username":"../bad","author_id":"x&url=bad"}))
        self.assertEqual(self.project.x_profile_url({"username":"@smith","user_id":"5"}),"https://x.com/smith")

    def test_metadata_failures_show_latest_attempt_first_and_support_old_records(self):
        project = self.project
        for tweet_id, source_order in [(51, 1), (52, 2), (53, 3)]:
            database.save_bookmark({"tweet_id": str(tweet_id), "source_order": source_order})
        with database.database_session() as conn:
            conn.execute("ALTER TABLE bookmarks DROP COLUMN metadata_failed_at")
            conn.execute("UPDATE bookmarks SET metadata_status = 'error' WHERE tweet_id = '51'")
        database.init_db()

        batch_time = datetime(2026, 12, 4, 1, tzinfo=timezone.utc)
        retry_time = batch_time + timedelta(seconds=1)
        candidates = database.get_fetch_candidates()
        with patch.object(project, "fetch_state", project.fetch_state.copy()), patch.object(
            project.requests, "get", side_effect=project.requests.exceptions.SSLError("simulated TLS error"),
        ), patch.object(database, "datetime", wraps=datetime) as clock:
            clock.now.side_effect = [batch_time, batch_time, retry_time]
            project.fetch_worker(candidates)
            response = self.client.post("/retry-one", data={"tweet_id": "53"})

        html = response.get_data(as_text=True)
        self.assertLess(html.index("Tweet ID：53"), html.index("Tweet ID：52"))
        self.assertLess(html.index("Tweet ID：52"), html.index("Tweet ID：51"))
        self.assertIn(f'datetime="{retry_time.isoformat(timespec="microseconds")}"', html)
        self.assertIn(f'datetime="{batch_time.isoformat(timespec="microseconds")}"', html)
        self.assertIn("时间未记录", html)

        fetched = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"status": {"text": "Recovered"}})
        with patch.object(project.requests, "get", return_value=fetched):
            html = self.client.post("/retry-one", data={"tweet_id": "53"}).get_data(as_text=True)
        item = next(item for item in database.get_all_bookmarks() if item["tweet_id"] == "53")
        self.assertEqual(item["metadata_status"], "success")
        self.assertEqual(item["metadata_error"], "")
        self.assertIsNone(item["metadata_failed_at"])
        self.assertNotIn(f'datetime="{retry_time.isoformat(timespec="microseconds")}"', html)

    def test_restore_keeps_a_bookmark_that_has_already_returned(self):
        database.save_bookmark({"tweet_id": "44", "text": "archive"})
        self.assertTrue(database.prepare_delete("44"))
        self.assertTrue(database.finalize_delete("44"))
        database.save_bookmark({"tweet_id": "44", "text": "current"})
        self.assertFalse(database.restore_deleted_bookmark("44"))
        self.assertEqual(database.get_all_bookmarks()[0]["text"], "current")

    def test_sync_queues_only_new_posts_and_saves_images_for_offline_display(self):
        project = self.project
        database.save_bookmark({"tweet_id": "61", "text": "Existing text"})
        report = {
            "status": "incremental", "reason": "matched_previous_head", "stop_reason": "incremental_overlap",
            "account": "fixture", "unique_tweet_ids": ["62", "61"], "sync_head": ["62", "61"],
            "started_at": datetime.now(timezone.utc).isoformat(), "capture_error": None,
        }
        with patch.object(project, "fetch_state", {"status": "running"}), patch.object(
            project, "queued_sync_metadata", set(),
        ), patch.object(project, "sync_state", project.sync_defaults.copy()), patch.object(
            project, "collect_report", return_value=report,
        ), patch.object(project, "start_metadata_task") as task:
            project.sync_worker("incremental")
            task.assert_not_called()
            self.assertEqual(project.queued_sync_metadata, {"62"})
            project.fetch_state["status"] = "completed"
            with project.fetch_lock:
                project.start_queued_metadata()
            queued = task.call_args.args[0]
            self.assertEqual([item["tweet_id"] for item in queued], ["62"])

        image_url = "https://pbs.twimg.com/media/fixture?format=png"
        payload = {"status": {"text": "New text", "author": {"name": "New author"},
                              "media": {"all": [{"type": "photo", "url": image_url}]}}}
        fetched = SimpleNamespace(raise_for_status=lambda: None, json=lambda: payload)
        image = MagicMock()
        image.__enter__.return_value = image
        image.status_code = 200
        image.headers = {"Content-Type": "image/png"}
        image.iter_content.return_value = [b"test image bytes"]
        with patch.object(project.requests, "get", side_effect=[fetched, image]) as get:
            project.fetch_one_metadata(queued[0])
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
        page = self.client.get("/").get_data(as_text=True)
        self.assertIn("Existing text", page)
        self.assertIn("New author", page)
        path = re.search(r'src="(/bookmark-media/[^" ]+)"', page)[1]
        with self.client.get(path) as response:
            self.assertEqual(response.data, b"test image bytes")
        self.assertTrue(database.prepare_delete("62"))
        self.assertTrue(database.finalize_delete("62"))
        self.assertIn(path, self.client.get("/trash").get_data(as_text=True))

    def test_post_links_use_the_tweet_id_on_ios_and_keep_web_links(self):
        database.save_bookmark({"tweet_id": "71", "url": "https://twitter.com/Original/status/71?s=20"})
        database.save_bookmark({"tweet_id": "72", "url": "https://x.com/Other/status/73"})
        database.update_metadata("71", {"metadata_status": "error", "thumbnail_url": "https://pbs.twimg.com/media/fixture"})
        iphone = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X)"}
        phone_page = self.client.get("/", headers=iphone).get_data(as_text=True)
        self.assertEqual(phone_page.count('href="twitter://status?id=71"'), 3)
        self.assertIn('href="twitter://status?id=72"', phone_page)
        self.assertIn('href="https://x.com/Original/status/71"', phone_page)
        self.assertIn('href="https://x.com/i/web/status/72"', phone_page)

        database.update_metadata("71", {"author_username": "Current"})
        desktop_page = self.client.get("/").get_data(as_text=True)
        self.assertIn('href="https://x.com/Current/status/71" target="_blank"', desktop_page)
        self.assertNotIn("twitter://", desktop_page)
        self.assertTrue(database.prepare_delete("71"))
        self.assertTrue(database.finalize_delete("71"))
        trash_page = self.client.get("/trash", headers=iphone).get_data(as_text=True)
        self.assertEqual(trash_page.count('href="twitter://status?id=71"'), 2)
        self.assertIn('href="https://x.com/Current/status/71"', trash_page)

    def test_full_sync_keeps_unavailable_posts_in_the_local_library(self):
        project = self.project
        with database.database_session() as conn:
            conn.execute("""
                INSERT INTO bookmarks (tweet_id, text, thumbnail_url, x_bookmark_rank, x_bookmark_account)
                VALUES
                    ('71', 'saved text', '', 1, 'fixture'),
                    ('72', 'will archive', '', 2, 'fixture'),
                    ('73', 'saved deleted post', 'https://pbs.twimg.com/media/fixture.jpg', 3, 'fixture'),
                    ('74', 'saved from suspended account', '', 4, 'fixture'),
                    ('75', 'saved unavailable post', '', 5, 'fixture')
            """)
        report = {"status": "complete", "account": "fixture", "unique_tweet_ids": []}

        def verification(*_args, **_kwargs):
            yield "71", None
            yield "72", False
            yield "73", POST_DELETED
            yield "74", POST_SUSPENDED
            yield "75", POST_UNAVAILABLE

        with patch.object(project, "sync_state", project.sync_defaults.copy()), patch.object(
            project, "verify_bookmark_states", side_effect=verification,
        ):
            removed, message = project.reconcile_removed_bookmarks(report, database.get_tracked_x_bookmarks(), None)
        self.assertEqual(removed, 1)
        self.assertEqual(database.get_bookmark_ids(), {"71", "73", "74", "75"})
        self.assertIn("已保留本地收藏 3 条", message)
        saved, deleted, suspended, unavailable = database.get_all_bookmarks()
        self.assertEqual(saved["text"], "saved text")
        self.assertIsNone(saved["x_post_unavailable_reason"])
        self.assertEqual(deleted["x_post_unavailable_reason"], POST_DELETED)
        self.assertEqual(suspended["x_post_unavailable_reason"], POST_SUSPENDED)
        self.assertEqual(unavailable["x_post_unavailable_reason"], POST_UNAVAILABLE)
        self.assertEqual(deleted["text"], "saved deleted post")
        self.assertEqual(deleted["thumbnail_url"], "https://pbs.twimg.com/media/fixture.jpg")
        html = self.client.get("/").get_data(as_text=True)
        self.assertEqual(html.count("X 原帖不可用 · 已保留本地收藏"), 3)
        self.assertEqual(html.count("X 显示原帖已删除"), 1)
        self.assertEqual(html.count("作者账号已被封禁"), 1)
        self.assertIn("saved deleted post", html)

        captured_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        database.import_remote_bookmarks([], x_order=["73"], observed_at=captured_at, account="fixture")
        self.assertIn("X 显示原帖已删除", self.client.get("/").get_data(as_text=True))

        def recovery(candidates, *_args, **_kwargs):
            self.assertIn("73", candidates)
            yield "73", True
            yield "74", None
            yield "75", None

        with patch.object(project, "sync_state", project.sync_defaults.copy()), patch.object(
            project, "verify_bookmark_states", side_effect=recovery,
        ):
            project.reconcile_removed_bookmarks(report | {"unique_tweet_ids": ["73"]}, database.get_tracked_x_bookmarks(), None)
        self.assertNotIn("X 显示原帖已删除", self.client.get("/").get_data(as_text=True))
        self.assertEqual(self.client.get("/").get_data(as_text=True).count("X 原帖不可用 · 已保留本地收藏"), 2)

    def test_original_post_notice_migrates_and_survives_local_restore(self):
        with database.database_session() as conn:
            conn.execute("ALTER TABLE bookmarks DROP COLUMN x_post_unavailable_reason")
            conn.execute("ALTER TABLE bookmarks ADD COLUMN x_deleted_confirmed_at TEXT")
            conn.execute("INSERT INTO bookmarks (tweet_id, x_deleted_confirmed_at) VALUES ('76', '2026-12-05')")
            conn.execute("INSERT INTO deleted_bookmarks (tweet_id, bookmark_data) VALUES ('77', ?)", (
                json.dumps({"tweet_id": "77", "x_deleted_confirmed_at": "2026-12-05"}),
            ))
        database.init_db()
        self.assertEqual(database.get_all_bookmarks()[0]["x_post_unavailable_reason"], POST_DELETED)
        self.assertEqual(database.get_deleted_bookmarks()[0]["x_post_unavailable_reason"], POST_DELETED)
        self.assertTrue(database.restore_deleted_bookmark("77"))
        database.set_x_post_unavailable_reason("76", None)
        database.init_db()
        self.assertEqual(
            {item["tweet_id"]: item["x_post_unavailable_reason"] for item in database.get_all_bookmarks()},
            {"76": None, "77": POST_DELETED},
        )

    def test_article_preview_and_cover_when_post_text_is_empty(self):
        project = self.project
        database.save_bookmark({"tweet_id": "81"})
        cover_url = "https://pbs.twimg.com/media/article-cover.jpg"
        fetched = SimpleNamespace(raise_for_status=lambda: None, json=lambda: {"status": {
            "text": "", "article": {
                "id": "91", "title": "Article title", "preview_text": "Article preview",
                "cover_media": {"media_info": {"original_img_url": cover_url}},
            },
        }})
        with patch.object(project.requests, "get", return_value=fetched), patch.object(project, "cache_image") as cache:
            project.fetch_one_metadata(database.get_all_bookmarks()[0])
            cache.assert_any_call(cover_url)
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn("Article preview", html)
        self.assertIn("https://x.com/i/article/91", html)
        self.assertIn(cover_url, html)

    def test_content_type_folders_preserve_manual_choices(self):
        for tweet_id in ("91", "92", "93", "94", "95", "96", "97"):
            database.save_bookmark({"tweet_id": tweet_id})
        folder = database.create_bookmark_category("手动分类")
        database.assign_bookmark_category(["95"], folder)
        database.assign_bookmark_category(["96"], None)
        for tweet_id, extra in {
            "91": {}, "92": {"media_type": "photo"}, "93": {"media_type": "gif"},
            "94": {"article_title": "Article", "media_type": "video"},
            "95": {"media_type": "video"}, "96": {},
        }.items():
            database.update_metadata(tweet_id, {"metadata_status": "success", **extra})
        database.update_metadata("97", {"metadata_status": "error"})
        database.init_db()
        names = {item["id"]: item["name"] for item in database.get_bookmark_categories()}
        items = {item["tweet_id"]: item for item in database.get_all_bookmarks()}
        self.assertEqual([names[items[str(i)]["category_id"]] for i in range(91, 96)],
                         ["文字", "图文", "视频", "文章", "手动分类"])
        self.assertEqual(items["95"]["content_type"], "video")
        self.assertEqual(items["96"]["content_type"], "text")
        self.assertIsNone(items["96"]["category_id"])
        self.assertIsNone(items["97"]["content_type"])

    def test_avatar_opens_profile_and_name_keeps_author_filter(self):
        for tweet_id, author_id, text in [
            ("91", "9", "Match"), ("92", "9", "Other post by same author"), ("93", "10", "Another author"),
        ]:
            database.save_bookmark({"tweet_id": tweet_id, "author_id": author_id, "text": text})
        filtered = self.client.get("/?q=Match").get_data(as_text=True)
        self.assertIn('class="author-avatar-link" href="https://x.com/intent/user?user_id=9"', filtered)
        self.assertIn('href="/?author=id:9#my-bookmarks"', filtered)
        author_view = self.client.get("/?author=id:9").get_data(as_text=True)
        self.assertIn("Other post by same author", author_view)
        self.assertNotIn("Another author", author_view)

    def test_category_workflow_preserves_posts_and_combines_filters(self):
        for tweet_id, text in [("101", "Alpha subject"), ("102", "Beta subject"), ("103", "Alpha unfiled")]:
            database.save_bookmark({"tweet_id": tweet_id, "text": text, "author_id": "9", "author_name": "作者"})

        def manage(**fields):
            return self.client.post("/categories", data={"csrf_token": self.csrf, **fields}, follow_redirects=True)

        self.assertIn("已新建分类「Research」", manage(action="create", name=" Research ").get_data(as_text=True))
        self.assertIn("这个分类名称已存在", manage(action="create", name="research").get_data(as_text=True))
        folder = database.get_bookmark_categories()[0]["id"]
        move = self.client.post("/categories/move", data={
            "csrf_token": self.csrf, "tweet_id": ["101", "102", "101"], "destination": folder,
        }, follow_redirects=True)
        self.assertIn("已移动 2 条收藏", move.get_data(as_text=True))

        filtered = self.client.get("/", query_string={"category": folder, "author": "id:9", "q": "Alpha"}).get_data(as_text=True)
        self.assertIn("Alpha subject", filtered)
        self.assertNotIn("Alpha unfiled", filtered)
        self.assertNotIn("Beta subject", filtered)
        self.assertIn("取消选中的收藏", filtered)

        self.assertTrue(database.prepare_delete("102"))
        self.assertTrue(database.finalize_delete("102"))
        self.assertIn("分类已改名为「资料」", manage(action="rename", name="资料", category_id=folder).get_data(as_text=True))
        self.assertTrue(database.restore_deleted_bookmark("102"))
        self.assertIn("Beta subject", self.client.get(f"/?category={folder}").get_data(as_text=True))
        self.assertTrue(database.prepare_delete("102"))
        self.assertTrue(database.finalize_delete("102"))
        manage(action="delete", category_id=folder)
        manage(action="create", name="资料")
        self.assertTrue(database.restore_deleted_bookmark("102"))
        self.assertEqual(database.get_bookmark_ids(), {"101", "102", "103"})
        self.assertTrue(all(item["category_id"] is None for item in database.get_all_bookmarks()))

    def test_reverse_order_keeps_bookmark_filters_and_reverses_trash(self):
        folder = database.create_bookmark_category("资料")
        with database.database_session() as conn:
            conn.executemany("""
                INSERT INTO bookmarks (tweet_id, text, author_id, category_id, x_bookmark_rank)
                VALUES (?, ?, '9', ?, ?)
            """, [("101", "Alpha one", folder, 1), ("102", "Alpha two", folder, 2), ("103", "Alpha three", None, 3)])

        filters = {"q": "Alpha", "category": str(folder), "author": "id:9"}
        page = self.client.get("/", query_string=filters).get_data(as_text=True)
        self.assertEqual(re.findall(r'data-bookmark-id="(\d+)"', page), ["101", "102"])
        toggle = urlsplit(unescape(re.search(r'class="list-order" href="([^"]+)"', page)[1]))
        self.assertEqual(parse_qs(toggle.query), {key: [value] for key, value in (filters | {"order": "reverse"}).items()})
        reversed_page = self.client.get(toggle.path + "?" + toggle.query).get_data(as_text=True)
        self.assertEqual(re.findall(r'data-bookmark-id="(\d+)"', reversed_page), ["102", "101"])
        self.assertIn('category=uncategorized&amp;order=reverse', reversed_page)
        self.assertIn("恢复默认顺序", reversed_page)

        for tweet_id in ("101", "102"):
            self.assertTrue(database.prepare_delete(tweet_id))
            self.assertTrue(database.finalize_delete(tweet_id))
        with database.database_session() as conn:
            conn.execute("UPDATE deleted_bookmarks SET deleted_at = '2026-12-04T00:00:00+00:00' WHERE tweet_id = '101'")
            conn.execute("UPDATE deleted_bookmarks SET deleted_at = '2026-12-05T00:00:00+00:00' WHERE tweet_id = '102'")
        for order, expected in (("", ["102", "101"]), ("reverse", ["101", "102"])):
            trash = self.client.get("/trash", query_string={"order": order}).get_data(as_text=True)
            self.assertEqual(re.findall(r'name="tweet_id"\s+value="(\d+)"', trash), expected)
        restored = self.client.post("/restore-bookmark", data={
            "csrf_token": self.csrf, "tweet_id": "101", "order": "reverse",
        })
        self.assertEqual(parse_qs(urlsplit(restored.location).query)["order"], ["reverse"])

    def test_category_migration_and_validation(self):
        database.save_bookmark({"tweet_id": "111", "text": "Legacy active"})
        with database.database_session() as conn:
            conn.execute("ALTER TABLE bookmarks DROP COLUMN category_id")
            conn.execute("UPDATE bookmarks SET category = '旧分类' WHERE tweet_id = '111'")
            conn.execute("INSERT INTO deleted_bookmarks (tweet_id, bookmark_data) VALUES (?, ?)", (
                "112", json.dumps({"tweet_id": "112", "category": "旧分类"}),
            ))
        database.init_db()
        folder = database.get_bookmark_categories()[0]["id"]
        self.assertTrue(database.restore_deleted_bookmark("112"))
        self.assertEqual({item["category_id"] for item in database.get_all_bookmarks()}, {folder})

        payload = {"destination": "uncategorized", "tweet_id": "111"}
        denied = self.client.post("/categories/move", data=payload, follow_redirects=True)
        self.assertIn("请求验证失败", denied.get_data(as_text=True))
        unknown = self.client.post("/categories/move", data={**payload, "destination": "999", "csrf_token": self.csrf}, follow_redirects=True)
        self.assertIn("目标分类已不存在", unknown.get_data(as_text=True))
        moved = self.client.post("/categories/move", data={**payload, "csrf_token": self.csrf}, follow_redirects=True)
        self.assertIn("已移动 1 条收藏", moved.get_data(as_text=True))
        html = self.client.get("/?category=uncategorized").get_data(as_text=True)
        self.assertIn("Legacy active", html)

    def test_background_deletion_continues_after_submission_and_records_failure(self):
        project = self.project
        for tweet_id in ("121", "122", "123"):
            database.save_bookmark({"tweet_id": tweet_id})
        started, resume, finished = Event(), Event(), Event()
        worker = project.delete_bookmarks_worker

        def remote(tweet_id, **_kwargs):
            if tweet_id == "121":
                started.set()
                if not resume.wait(3):
                    raise RuntimeError("fixture did not resume")
                return True
            if tweet_id == "122":
                raise project.XWebError("测试失败")
            return True

        def run_worker(ids):
            try:
                worker(ids)
            finally:
                finished.set()

        form = {"csrf_token": self.csrf, "tweet_id": ["120", "121", "121", "122", "123"]}
        with (
            patch.object(project, "delete_job", {"status": "idle"}),
            patch.object(project, "delete_bookmarks_worker", side_effect=run_worker),
            patch.object(project, "x_delete_bookmark", side_effect=remote) as cancel,
        ):
            response = self.client.post("/delete-bookmarks/start", data=form)
            try:
                self.assertEqual(response.status_code, 202)
                self.assertTrue(started.wait(3))
                in_progress = self.client.get("/delete-bookmarks/status").json
                self.assertIn("120", in_progress["resolved_ids"])
                self.assertNotIn("121", in_progress["resolved_ids"])
                self.assertEqual(self.client.post("/delete-bookmarks/start", data=form).status_code, 409)
                self.assertEqual(self.client.post("/delete-bookmark", data={
                    "csrf_token": self.csrf, "tweet_id": "123",
                }, headers={"Accept": "application/json"}).status_code, 409)
            finally:
                resume.set()
                self.assertTrue(finished.wait(3))
            # Query from a new client after the original submission has returned.
            result = project.app.test_client().get("/delete-bookmarks/status").json
            self.assertEqual(result["id"], response.json["id"])
            self.assertEqual(result["status"], "failed")
            self.assertEqual(set(result["resolved_ids"]), {"120", "121", "123"})
            self.assertEqual(result["removed"], 2)
            self.assertEqual(result["failed_id"], "122")
            self.assertEqual(result["failed_ids"], ["122"])
            self.assertEqual(result["total"], 4)
            self.assertEqual({call.args[0] for call in cancel.call_args_list}, {"121", "122", "123"})
            self.assertEqual(database.get_bookmark_ids(), {"122"})
            self.assertEqual({row["tweet_id"]: row["x_sync_status"] for row in database.get_deleted_bookmarks()},
                             {"121": "synced", "122": "error", "123": "synced"})
            self.assertEqual(database.get_unbookmark_failure_ids(), ["122"])
            self.assertEqual(database.get_last_unbookmark_retry_ids(), ["122"])
            home = self.client.get("/").get_data(as_text=True)
            self.assertIn('<details class="panel unbookmark-failures" id="unbookmark-failures"', home)
            self.assertNotIn('id="unbookmark-failures" open', home)
            self.assertIn("取消收藏失败记录", home)
            self.assertIn("重试上一轮取消失败项", home)
            self.assertIn("重试全部取消失败项", home)
            self.assertIn("122", home)
            failed_at = next(row["deleted_at"] for row in database.get_deleted_bookmarks() if row["tweet_id"] == "122")
            shown = self.project.format_sqlite_datetime(failed_at)
            self.assertIn(shown, home)
            self.assertNotEqual(shown, failed_at)

    def test_unbookmark_retry_buttons_use_saved_failures(self):
        project = self.project
        for tweet_id in ("201", "202", "203"):
            database.save_bookmark({"tweet_id": tweet_id, "url": f"https://x.com/demo/status/{tweet_id}"})
        database.prepare_delete("201")
        database.fail_delete("201", "旧失败")
        with patch.object(project, "x_delete_bookmark", side_effect=project.XWebError("测试失败")):
            self.client.post("/delete-bookmark", data={"csrf_token": self.csrf, "tweet_id": "202"},
                             headers={"Accept": "application/json"})
        self.assertEqual(set(database.get_unbookmark_failure_ids()), {"201", "202"})
        self.assertEqual(database.get_last_unbookmark_retry_ids(), ["202"])

        started = []
        finished = Event()
        def capture(ids):
            started.append(list(ids))
            project.x_operation_lock.release()
            finished.set()

        with patch.object(project, "delete_bookmarks_worker", side_effect=capture):
            last = self.client.post("/delete-bookmarks/retry", data={"csrf_token": self.csrf, "scope": "last"})
            self.assertEqual(last.status_code, 202)
            self.assertTrue(finished.wait(3))
            self.assertEqual(started[-1], ["202"])
            finished.clear()
            every = self.client.post("/delete-bookmarks/retry", data={"csrf_token": self.csrf, "scope": "all"})
            self.assertEqual(every.status_code, 202)
            self.assertTrue(finished.wait(3))
            self.assertEqual(set(started[-1]), {"201", "202"})
            self.assertEqual(started[-1][0], database.get_unbookmark_failure_ids()[0])
        denied = self.client.post("/delete-bookmarks/retry", data={"scope": "all"})
        self.assertEqual(denied.status_code, 400)

    def test_old_library_creates_unbookmark_retry_table(self):
        with database.database_session() as conn:
            conn.execute("DROP TABLE last_unbookmark_batch")
        database.init_db()
        database.save_bookmark({"tweet_id": "301"})
        database.save_last_unbookmark_batch(["301"])
        self.assertEqual(database.get_last_unbookmark_retry_ids(), ["301"])

    def test_lost_confirmation_rechecks_without_clicking_again(self):
        database.save_bookmark({"tweet_id": "824"})
        payload = {"tweet_id": "824", "csrf_token": self.csrf}
        headers = {"Accept": "application/json"}
        import chrome_control

        with patch.object(chrome_control, "sync_playwright") as playwright:
            browser = playwright.return_value.__enter__.return_value.chromium.connect_over_cdp.return_value
            page = MagicMock()
            browser.contexts = [SimpleNamespace(new_page=lambda: page)]
            page.goto.return_value.status = 200
            page.url = "https://x.com/i/status/824"
            page.evaluate.return_value = "bookmarked"
            article, control = Mock(), Mock()
            with (
                patch.object(chrome_control, "STATE_TIMEOUT", 0),
                patch.object(chrome_control, "wait_for_stable_bookmark_state", return_value="bookmarked"),
                patch.object(chrome_control, "wait_for_confirmed_control", side_effect=[
                    (article, True, control),
                    (article, True, control),
                    (article, True, control),
                    (article, False, Mock()),
                ]),
                patch.object(chrome_control, "confirm_bookmark_removed", return_value=False),
                patch.object(chrome_control, "resolve_target_article", return_value=article),
                patch.object(chrome_control, "confirmed_control", return_value=(True, control)),
            ):
                response = self.client.post("/delete-bookmark", data=payload, headers=headers)
                self.assertEqual(response.status_code, 502)
                self.assertIn("待核对", response.json["message"])
                self.assertTrue(database.bookmark_exists("824"))
                self.assertEqual(database.get_deleted_bookmarks()[0]["x_sync_status"], "unknown")

                # The delayed response still shows the old state. Only read on this retry.
                response = self.client.post("/delete-bookmark", data=payload, headers=headers)
                self.assertEqual(response.status_code, 409)
                self.assertTrue(database.bookmark_exists("824"))
                control.click.assert_called_once()
                response = self.client.post("/delete-bookmark", data=payload, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertFalse(database.bookmark_exists("824"))
                self.assertEqual(database.get_deleted_bookmarks()[0]["x_sync_status"], "synced")
                self.client.post("/delete-bookmark", data=payload, headers=headers)
                control.click.assert_called_once()

    def test_following_import_and_organize_without_changing_bookmarks(self):
        def archive(*ids):
            records = [{"following": {"accountId": user_id}} for user_id in ids]
            return (BytesIO(("window.YTD.following.part0 = " + json.dumps(records)).encode()), "following.js")

        def preview(file):
            response = self.client.post("/following/preview", data={
                "csrf_token": self.csrf, "following_file": file,
            })
            self.assertEqual(response.status_code, 200)
            with self.client.session_transaction() as session:
                token = session["following_preview"]
            return response.get_data(as_text=True), token

        def confirm(token):
            response = self.client.post("/following/import", data={
                "csrf_token": self.csrf, "token": token,
            })
            self.assertEqual(response.status_code, 303)

        def edit(**fields):
            result = self.client.post("/following/edit", data={"csrf_token": self.csrf, **fields})
            self.assertEqual(result.status_code, 303)

        database.save_bookmark({
            "tweet_id": "1001", "author_id": "42", "author_name": "有收藏的博主", "text": "这是一条收藏预览",
        })
        database.update_metadata("1001", {"thumbnail_url": "https://pbs.twimg.com/media/example.jpg"})
        html, token = preview(archive("42", "43", "42"))
        self.assertIn("文件内重复 1 条", html)
        self.assertNotIn("有收藏的博主", html)
        self.assertEqual(self.client.get("/following").get_data(as_text=True).count("1 条本地收藏"), 0)
        confirm(token)
        for name in ("摄影", "常看"):
            group_page = self.client.post("/following/groups", data={
                "csrf_token": self.csrf, "name": name, "action": "create",
            }, follow_redirects=True)
            self.assertEqual(group_page.status_code, 200)
            self.assertEqual(group_page.request.path, "/")
            self.assertIn("已新建分组", group_page.get_data(as_text=True))
        groups = self.project.following.accounts_and_groups()[1]
        for group_id in groups:
            edit(action="add", user_id=["42"], group_id=group_id)
        with (
            patch.object(self.project.x_list_sync, "queue_change") as queue_change,
            patch.object(self.project, "start_x_list_worker") as start_worker,
            patch("requests.sessions.Session.request") as http_request,
            patch("chrome_control.sync_playwright") as chrome,
        ):
            edit(action="remove", user_id=["42"], group_id=group_id)
            edit(action="add", user_id=["42"], group_id=group_id)
            edit(action="notes", user_id="42", account_review="unfollow", note="以前收藏过教程")
            edit(action="review", user_id=["42"], batch_review="unfollow")
            queue_change.assert_not_called()
            start_worker.assert_not_called()
            http_request.assert_not_called()
            chrome.assert_not_called()
        account = self.project.following.accounts_and_groups()[0]["42"]
        self.assertTrue(account["listed"])
        self.assertEqual(account["review"], "unfollow")

        html = self.client.get("/following?q=教程&review=unfollow").get_data(as_text=True)
        self.assertIn("有收藏的博主", html)
        self.assertIn('href="/?author=id:42#my-bookmarks"', html)
        self.assertIn("以前收藏过教程", html)
        self.assertIn("这是一条收藏预览", html)
        self.assertIn('src="https://pbs.twimg.com/media/example.jpg"', html)
        self.assertNotIn("管理分组", html)
        home = self.client.get("/").get_data(as_text=True)
        self.assertIn("关注记录", home)
        self.assertIn("管理分组", home)
        self.assertNotIn('href="/following/lists"', home)

        html, token = preview((BytesIO(b"id,username\n43,one\n44,two\n"), "xporter.csv"))
        self.assertIn("1 个账号将移出当前清单", html)
        self.assertIn("有收藏的博主", self.client.get("/following").get_data(as_text=True))
        confirm(token)
        accounts, _, latest = self.project.following.accounts_and_groups()
        self.assertEqual(latest["counts"]["missing"], 1)
        self.assertFalse(accounts["42"]["listed"])
        self.assertEqual(set(accounts["42"]["groups"]), set(groups))
        self.assertEqual(accounts["42"]["note"], "以前收藏过教程")
        self.assertEqual(accounts["42"]["review"], "unfollow")
        self.assertNotIn("有收藏的博主", self.client.get("/following").get_data(as_text=True))
        self.assertIn("有收藏的博主", self.client.get("/following?scope=all&change=missing").get_data(as_text=True))
        self.assertEqual(database.get_bookmark_ids(), {"1001"})
        _, token = preview(archive("42", "43", "44"))
        confirm(token)
        self.assertIn("有收藏的博主", self.client.get("/following?scope=all&change=returned").get_data(as_text=True))

    def test_following_preview_validation_and_csv_rename(self):
        def csv_import(username):
            result = self.client.post("/following/preview", data={
                "csrf_token": self.csrf, "following_file": (
                    BytesIO(f"user_id,username,display_name,bio\n51,{username},Author,Cached bio\n".encode()),
                    "following.csv",
                ),
            })
            self.assertEqual(result.status_code, 200)
            with self.client.session_transaction() as session:
                token = session["following_preview"]
            return self.client.post("/following/import", data={
                "csrf_token": self.csrf, "token": token,
            })

        self.assertEqual(csv_import("old").status_code, 303)
        self.assertEqual(csv_import("new").status_code, 303)
        self.assertIn("@new", self.client.get("/following?change=renamed").get_data(as_text=True))
        self.assertIn("Cached bio", self.client.get("/following?q=cached").get_data(as_text=True))
        self.assertEqual(self.client.post("/following/preview", data={
            "csrf_token": self.csrf, "following_file": (BytesIO(b"alert('bad')"), "following.js"),
        }).status_code, 400)
        self.assertEqual(self.client.post("/following/import", data={"token": "wrong"}).status_code, 400)

    def test_following_scroll_serves_only_new_cards_and_retains_filters(self):
        with database.database_session() as conn:
            conn.executemany("INSERT INTO following_accounts (user_id, display_name) VALUES (?, ?)", [
                (str(i), f"博主 {i:03}") for i in range(1, 84)
            ])
        home = self.client.get("/following?q=博主").get_data(as_text=True)
        self.assertEqual(home.count("data-account-id="), 40)
        self.assertIn("全选已加载", home)
        self.assertNotIn("下一页", home)
        chunk = self.client.get("/following?q=博主&page=2&fragment=1").get_data(as_text=True)
        self.assertEqual(chunk.count("data-account-id="), 40)
        self.assertIn('data-account-id="41"', chunk)
        self.assertNotIn('data-account-id="1"', chunk)
        self.assertNotIn("<html", chunk)
        last = self.client.get("/following?q=博主&page=3&fragment=1").get_data(as_text=True)
        self.assertEqual(last.count("data-account-id="), 3)
        self.assertIn('data-next-url=""', last)

        page = self.client.get("/following", query_string={"q": "博主", "order": "reverse"}).get_data(as_text=True)
        self.assertEqual(re.findall(r'data-account-id="(\d+)"', page), [str(i) for i in range(83, 43, -1)])
        next_url = unescape(re.search(r'data-next-url="([^"]+)"', page)[1])
        self.assertEqual(parse_qs(urlsplit(next_url).query), {"q": ["博主"], "order": ["reverse"], "page": ["2"]})
        chunk = self.client.get(next_url + "&fragment=1").get_data(as_text=True)
        self.assertEqual(re.findall(r'data-account-id="(\d+)"', chunk), [str(i) for i in range(43, 3, -1)])

    def test_list_sync_disabled(self):
        with patch("requests.sessions.Session.request") as http:
            self.assertEqual(self.client.get("/following/lists").status_code, 404)
            self.assertEqual(self.client.get("/connect?purpose=lists").status_code, 404)
            for endpoint in ("preview", "action"):
                self.assertEqual(self.client.post("/following/lists/" + endpoint).status_code, 404)
            with self.client.session_transaction() as state:
                state["oauth_lists"] = True
            self.assertEqual(self.client.get("/callback").status_code, 404)
            http.assert_not_called()

    def test_x_list_binding_previews_and_only_removes_manager_added_members(self):
        self.enterContext(patch.object(self.project, "LIST_SYNC_ENABLED", True))
        project = self.project
        sync = project.x_list_sync
        with database.database_session() as conn:
            conn.executemany("INSERT INTO following_accounts (user_id) VALUES (?)", [("41",), ("42",), ("43",)])
        project.following.create_group("摄影")
        group = next(iter(project.following.accounts_and_groups()[1]))
        self.client.post("/following/edit", data={
            "csrf_token": self.csrf, "action": "add", "user_id": "41", "group_id": group,
        })
        remote = {"42"}
        writes = []

        def request(method, url, *, headers, timeout, allow_redirects, params=None, json=None):
            path = urlsplit(url).path
            if path == "/2/users/me":
                payload = {"data": {"id": "90"}}
            elif path == "/2/lists/500":
                payload = {"data": {"id": "500", "owner_id": "90", "name": "Photography", "private": True}}
            elif method == "GET":
                payload = {"data": [{"id": user_id} for user_id in sorted(remote)], "meta": {"result_count": len(remote)}}
            elif method == "POST":
                remote.add(json["user_id"])
                writes.append((method, json["user_id"]))
                payload = {"data": {"is_member": True}}
            else:
                user_id = path.rsplit("/", 1)[-1]
                remote.discard(user_id)
                writes.append((method, user_id))
                payload = {"data": {"is_member": False}}
            return SimpleNamespace(status_code=200, json=lambda: payload)

        def list_action(action, **data):
            return self.client.post("/following/lists/action", data={
                "csrf_token": self.csrf, "action": action, "group_id": group, **data,
            })

        def edit(action, ids):
            return self.client.post("/following/edit", data={
                "csrf_token": self.csrf, "action": action, "user_id": ids, "group_id": group,
            })

        client = sync.XListsClient("fake")
        with (
            patch.object(project, "x_lists_client", return_value=client),
            patch.object(project, "start_x_list_worker", side_effect=project.run_x_list_worker),
            patch.object(sync.requests, "request", side_effect=request),
        ):
            preview = self.client.post("/following/lists/preview", data={
                "csrf_token": self.csrf, "group_id": group, "list": "https://x.com/i/lists/500?s=20",
            })
            self.assertEqual(preview.status_code, 200)
            html = preview.get_data(as_text=True)
            self.assertIn("待加入 1 人", html)
            token = re.search(r'name="token" value="([^"]+)"', html)[1]
            self.assertEqual(list_action("bind", token=token, sync_removals="1").status_code, 303)
            self.assertEqual(writes, [])
            self.assertEqual(list_action("sync", list_id="500", user_id="41").status_code, 303)
            self.assertEqual(writes, [("POST", "41")])
            self.assertEqual(edit("add", "42").status_code, 303)
            self.assertEqual(edit("remove", "42").status_code, 303)
            self.assertEqual(writes, [("POST", "41")])
            self.assertEqual(edit("remove", "41").status_code, 303)
            self.assertEqual(writes, [("POST", "41"), ("DELETE", "41")])
            self.assertEqual(remote, {"42"})
            self.assertEqual(edit("add", ["41", "43"]).status_code, 303)
            self.assertEqual(remote, {"42"})
            self.assertIn("已核对", self.client.get("/following/lists").get_data(as_text=True))

    def test_list_oauth_is_separate_and_refreshes(self):
        self.enterContext(patch.object(self.project, "LIST_SYNC_ENABLED", True))
        project = self.project
        sync = project.x_list_sync
        with patch.multiple(project, CLIENT_ID="fixture", REDIRECT_URI="http://localhost/callback"):
            redirect_to_x = self.client.get("/connect?purpose=lists").location
            params = parse_qs(urlsplit(redirect_to_x).query)
            self.assertIn("list.write", params["scope"][0])
            self.assertNotIn("follows.write", params["scope"][0])
            with patch.object(project.requests, "post", return_value=SimpleNamespace(
                ok=True, is_redirect=False, json=lambda: {
                    "access_token": "short", "refresh_token": "refresh", "expires_in": 1,
                },
            )):
                response = self.client.get("/callback", query_string={"code": "fixture", "state": params["state"][0]})
            self.assertIn("/following/lists", response.location)
            self.assertFalse(project.TOKEN_FILE.exists())
            with patch.object(sync.requests, "post", return_value=SimpleNamespace(
                ok=True, status_code=200, json=lambda: {"access_token": "fresh", "expires_in": 3600},
            )) as post:
                self.assertEqual(sync.access_token(project.LIST_TOKEN_FILE, project.CLIENT_ID, project.TOKEN_URL), "fresh")
            self.assertEqual(post.call_args.kwargs["data"]["grant_type"], "refresh_token")
            self.assertEqual(sync.read_tokens(project.LIST_TOKEN_FILE)["refresh_token"], "refresh")

    def test_list_oauth_starts_from_the_callback_host(self):
        self.enterContext(patch.object(self.project, "LIST_SYNC_ENABLED", True))
        project = self.project
        callback_origin = "http://localhost:8765"
        with patch.multiple(project, CLIENT_ID="fixture", REDIRECT_URI=f"{callback_origin}/callback"):
            start = self.client.get("/connect?purpose=lists", base_url="http://127.0.0.1:8765")
            self.assertEqual(start.location, f"{callback_origin}/connect?purpose=lists")
            authorize = self.client.get(start.location)
            state = parse_qs(urlsplit(authorize.location).query)["state"][0]
            with patch.object(project.requests, "post", return_value=SimpleNamespace(
                ok=True, is_redirect=False, json=lambda: {"access_token": "fixture", "expires_in": 3600},
            )) as post:
                callback = {"code": "fixture", "state": state}
                wrong_host = self.client.get("/callback", base_url="http://127.0.0.1:8765", query_string=callback)
                self.assertIn("找不到发起授权的浏览器会话", wrong_host.get_data(as_text=True))
                stale = self.client.get(f"{callback_origin}/callback", query_string=callback | {"state": "stale"})
                self.assertIn("和最近发起的授权不匹配", stale.get_data(as_text=True))
                post.assert_not_called()
                verified = self.client.get(f"{callback_origin}/callback", query_string=callback)
                self.assertEqual(verified.status_code, 302, verified.get_data(as_text=True))
                self.assertIn("/following/lists", verified.location)
                post.assert_called_once()

    def test_bulk_category_move_returns_only_changed_bookmarks(self):
        for tweet_id in ("121", "122", "123"):
            database.save_bookmark({"tweet_id": tweet_id})
        html = self.client.get("/").get_data(as_text=True)
        self.assertIn('id="bulk-delete"', html)
        self.assertEqual(html.count('class="select-bookmark"'), 3)

        folder = database.create_bookmark_category("资料")
        database.assign_bookmark_category(["121"], folder)
        self.assertTrue(database.prepare_delete("123"))
        moved = self.client.post("/categories/move", data={
            "csrf_token": self.csrf, "destination": folder, "tweet_id": ["121", "122", "123", "999"],
        }, headers={"Accept": "application/json"})
        self.assertEqual(moved.status_code, 200)
        self.assertEqual(moved.json["moved_ids"], ["122"])
        self.assertEqual(moved.json["category_counts"], {str(folder): 2, "uncategorized": 1})

    def test_oauth_error_is_plain_text_and_expired_tokens_are_visible(self):
        error = self.client.get("/callback", query_string={"error": "<em>test</em>"})
        self.assertEqual(error.mimetype, "text/plain")
        self.project.TOKEN_FILE.write_text(json.dumps({"access_token": "fixture", "expires_at": 1}))
        self.assertIn("X OAuth 令牌已过期", self.client.get("/").get_data(as_text=True))


def post_page(*cells):
    body = "".join(f'<div data-testid="cellInnerDiv">{cell}</div>' for cell in cells)
    return (
        "<!doctype html><html><body><main>"
        f'<div data-testid="primaryColumn">{body}</div>'
        "</main></body></html>"
    )


def tombstone_article(notice):
    return (
        "<article role='article' tabindex='-1'>"
        f"<div><span><span><span>{notice} </span></span>"
        "<a href='https://help.x.com/rules-and-policies/notices-on-x' role='link'>"
        "<span>Learn more</span></a></span></div></article>"
    )


def live_article(tweet_id, text="saved post", quote="", hidden=False):
    style = " style='display:flex;width:0;height:0;overflow:hidden'" if hidden else ""
    return (
        f"<article role='article' tabindex='-1'{style}>"
        f"<a href='https://x.com/demo/status/{tweet_id}'>1h</a>"
        f"<div>{text}</div>"
        "<button aria-label='94 Bookmarks. Bookmarked' aria-pressed='true'>Bookmarked</button>"
        f"{quote}</article>"
    )


class BookmarkNoticeTests(TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright

        cls.playwright = sync_playwright().start()
        try:
            try:
                cls.browser = cls.playwright.chromium.launch(channel="chrome", headless=True)
            except PlaywrightError:
                cls.browser = cls.playwright.chromium.launch(headless=True)
        except PlaywrightError as exc:
            cls.playwright.stop()
            raise AssertionError("需要 Chrome 或 Playwright Chromium 才能核对帖子提示识别。") from exc
        cls.page = cls.browser.new_page()

    @classmethod
    def tearDownClass(cls):
        cls.page.close()
        cls.browser.close()
        cls.playwright.stop()

    def read_state(self, tweet_id, html):
        self.page.route("https://x.com/**", lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=html,
        ))
        try:
            self.page.goto(f"https://x.com/i/web/status/{tweet_id}", wait_until="domcontentloaded")
            return self.page.evaluate(READ_BOOKMARK_STATE, {
                "tweetId": tweet_id,
                "remove": READ_REMOVE_BOOKMARK,
                "add": READ_ADD_BOOKMARK,
                "postNotices": POST_NOTICE_STATES,
                "allowBookmarkState": True,
            })
        finally:
            self.page.unroute("https://x.com/**")

    def test_unavailable_notice_with_learn_more_is_recognized(self):
        html = post_page(tombstone_article("This post is unavailable."))
        self.assertEqual(self.read_state("50", html), POST_UNAVAILABLE)

    def test_suspended_notice_inside_tombstone_article_is_recognized(self):
        html = post_page(tombstone_article("This post is from a suspended account."))
        self.assertEqual(self.read_state("50", html), POST_SUSPENDED)

    def test_deleted_notice_inside_tombstone_article_is_recognized(self):
        html = post_page(tombstone_article("This Post was deleted by the Post author."))
        self.assertEqual(self.read_state("50", html), POST_DELETED)

    def test_legacy_notice_above_the_post_is_still_recognized(self):
        html = post_page("<div><span>This post is from a suspended account.</span></div>")
        self.assertEqual(self.read_state("50", html), POST_SUSPENDED)

    def test_quoted_unavailable_notice_does_not_override_live_bookmark(self):
        html = post_page(live_article("50", quote=tombstone_article("This post is unavailable.")))
        self.assertEqual(self.read_state("50", html), "bookmarked")

    def test_quoted_tombstone_is_ignored_before_permalink_appears(self):
        loading = (
            "<article role='article'><div>saved post still loading</div>"
            f"{tombstone_article('This post is unavailable.')}</article>"
        )
        self.assertIsNone(self.read_state("50", post_page(loading)))

    def test_thread_ancestor_does_not_hide_requested_tombstone(self):
        html = post_page(
            live_article("49", text="parent post"),
            tombstone_article("This post is from a suspended account."),
        )
        self.assertEqual(self.read_state("50", html), POST_SUSPENDED)

    def test_missing_page_notice_without_primary_column_is_recognized(self):
        html = (
            "<!doctype html><html><body><main>"
            "<h1>Page not found</h1>"
            "<div><div>Hmm...this page doesn’t exist. Try searching for something else.</div>"
            "<span>Search</span></div>"
            "</main></body></html>"
        )
        self.assertEqual(self.read_state("50", html), POST_DELETED)

    def test_nested_quote_tombstone_is_ignored_while_requested_post_loads(self):
        html = post_page(
            live_article("49", text="parent post", quote=tombstone_article("This Post was deleted by the Post author.")),
            "<article role='article'><div>saved post still loading</div></article>",
        )
        self.assertIsNone(self.read_state("50", html))

    def test_nested_quote_does_not_hide_requested_tombstone(self):
        html = post_page(
            live_article("49", text="parent post", quote=tombstone_article("This post is unavailable.")),
            tombstone_article("This post is from a suspended account."),
        )
        self.assertEqual(self.read_state("50", html), POST_SUSPENDED)

    def test_edited_post_history_link_still_reads_bookmark_state(self):
        html = post_page(
            "<article role='article' tabindex='-1'>"
            "<a href='https://x.com/demo/status/50/history'>Last edited</a>"
            "<a href='https://x.com/demo/status/50/analytics'>12 Views</a>"
            "<button aria-label='94 Bookmarks. Bookmarked' aria-pressed='true'>Bookmarked</button>"
            "</article>"
        )
        self.assertEqual(self.read_state("50", html), "bookmarked")

    def test_work_page_falls_back_when_background_target_is_unavailable(self):
        import chrome_control
        page = object()
        context = SimpleNamespace(new_page=lambda: page)
        browser = SimpleNamespace()
        self.assertIs(chrome_control.open_work_page(browser, context), page)

    def test_live_bookmark_still_reads_without_primary_column(self):
        html = (
            "<!doctype html><html><body><main>"
            f"{live_article('50')}"
            "</main></body></html>"
        )
        self.assertEqual(self.read_state("50", html), "bookmarked")

    def load_post(self, tweet_id, html):
        self.page.route("https://x.com/**", lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=html,
        ))
        self.page.goto(f"https://x.com/i/web/status/{tweet_id}", wait_until="domcontentloaded")

    def test_edited_post_history_link_still_finds_bookmark_control(self):
        import chrome_control
        html = post_page(
            "<article role='article' tabindex='-1'>"
            "<a href='https://x.com/demo/status/50/history'>Last edited</a>"
            "<button aria-label='94 Bookmarks. Bookmarked' aria-pressed='true'>Bookmarked</button>"
            "</article>"
        )
        self.load_post("50", html)
        try:
            article = chrome_control.resolve_target_article(self.page, "50")
            self.assertIsNotNone(article)
            self.assertTrue(chrome_control.confirmed_control(article, "50")[0])
        finally:
            self.page.unroute("https://x.com/**")

    def test_longer_status_id_is_not_treated_as_the_requested_post(self):
        html = post_page(
            "<article role='article' tabindex='-1'>"
            "<a href='https://x.com/demo/status/501/history'>Last edited</a>"
            "<button aria-label='94 Bookmarks. Bookmarked' aria-pressed='true'>Bookmarked</button>"
            "</article>"
        )
        self.assertIsNone(self.read_state("50", html))

    def test_hidden_hydration_clone_does_not_block_visible_bookmark_control(self):
        import chrome_control
        html = post_page(live_article("50", hidden=True), live_article("50"))
        self.load_post("50", html)
        try:
            article = chrome_control.resolve_target_article(self.page, "50")
            self.assertIsNotNone(article)
            self.assertTrue(article.is_visible())
            bookmarked, control = chrome_control.confirmed_control(article, "50")
            self.assertTrue(bookmarked)
            self.assertTrue(control.is_visible())
            ready = chrome_control.wait_for_confirmed_control(self.page, "50", 1000)
            self.assertTrue(ready[1])
        finally:
            self.page.unroute("https://x.com/**")

    def test_hidden_duplicate_button_inside_visible_post_is_ignored(self):
        import chrome_control
        html = post_page(
            "<article role='article' tabindex='-1'>"
            "<a href='https://x.com/demo/status/50'>1h</a>"
            "<button aria-label='94 Bookmarks. Bookmarked' aria-pressed='true'>Bookmarked</button>"
            "<button aria-label='94 Bookmarks. Bookmarked' aria-pressed='true' hidden>Bookmarked</button>"
            "</article>"
        )
        self.load_post("50", html)
        try:
            article = chrome_control.resolve_target_article(self.page, "50")
            self.assertTrue(chrome_control.confirmed_control(article, "50")[0])
        finally:
            self.page.unroute("https://x.com/**")

    def test_quoted_bookmark_button_is_ignored_on_visible_post(self):
        import chrome_control
        quote = (
            "<article role='article'>"
            "<a href='https://x.com/other/status/99'>quoted</a>"
            "<button aria-label='Bookmark' aria-pressed='false'>Bookmark</button>"
            "</article>"
        )
        html = post_page(live_article("50", quote=quote))
        self.load_post("50", html)
        try:
            article = chrome_control.resolve_target_article(self.page, "50")
            self.assertTrue(chrome_control.confirmed_control(article, "50")[0])
        finally:
            self.page.unroute("https://x.com/**")

    def test_two_visible_copies_of_the_same_post_are_rejected(self):
        import chrome_control
        html = post_page(live_article("50"), live_article("50", text="second copy"))
        self.load_post("50", html)
        try:
            self.assertIsNone(chrome_control.resolve_target_article(self.page, "50"))
        finally:
            self.page.unroute("https://x.com/**")

    def test_reader_waits_until_bookmark_state_stays_put(self):
        import chrome_control
        html = post_page("<article role='article'><div>loading</div></article>")
        self.load_post("50", html)
        try:
            self.page.evaluate("""() => {
                setTimeout(() => {
                    document.querySelector('main [data-testid="primaryColumn"]').innerHTML = `
                        <article role="article" tabindex="-1">
                            <a href="https://x.com/demo/status/50">1h</a>
                            <button aria-label="94 Bookmarks. Bookmarked" aria-pressed="true">Bookmarked</button>
                        </article>`;
                }, 250);
            }""")
            self.assertEqual(chrome_control.wait_for_stable_bookmark_state(self.page, "50", 3000), "bookmarked")
        finally:
            self.page.unroute("https://x.com/**")

    def test_bookmark_button_below_the_viewport_is_scrolled_into_view(self):
        import chrome_control
        html = post_page(
            "<div style='height:1400px'></div>" + live_article("50")
        )
        self.load_post("50", html)
        try:
            article, bookmarked, control = chrome_control.wait_for_confirmed_control(self.page, "50", 2000)
            self.assertTrue(bookmarked)
            box = control.bounding_box()
            self.assertIsNotNone(box)
            self.assertGreaterEqual(box["y"], 0)
            self.assertLess(box["y"] + box["height"], self.page.viewport_size["height"])
        finally:
            self.page.unroute("https://x.com/**")

    def test_removal_confirmation_requires_a_stable_unbookmarked_control(self):
        import chrome_control
        html = post_page(live_article("50"))
        self.load_post("50", html)
        try:
            self.assertFalse(chrome_control.confirm_bookmark_removed(self.page, "50", 400))
            self.page.evaluate("""() => {
                const button = document.querySelector('button');
                button.setAttribute('aria-label', 'Bookmark');
                button.setAttribute('aria-pressed', 'false');
                button.setAttribute('data-testid', 'bookmark');
            }""")
            self.assertTrue(chrome_control.confirm_bookmark_removed(self.page, "50", 2000))
        finally:
            self.page.unroute("https://x.com/**")
