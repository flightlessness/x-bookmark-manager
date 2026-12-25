from contextlib import closing
import hashlib
import json
import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from tempfile import gettempdir
from time import monotonic
from urllib.parse import parse_qs, parse_qsl, urlencode, urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

CDP_URL = os.getenv("X_BOOKMARK_CDP_URL", "http://127.0.0.1:9223")
BOOKMARKS_URL = "https://x.com/i/bookmarks"
CAPTURE_TIMEOUT = 12 * 60
IDLE_SECONDS = 6
TAIL_RETRIES = 2
SYNC_HEAD_SIZE = 100
SYNC_OVERLAP = 12
TAIL_SAMPLE_SIZE = 5
BOOKMARK_NETWORK_ERROR = "收藏请求发生网络错误"
X_PROFILE_LINK = (
    'a[data-testid="AppTabBar_Profile_Link"], '
    'nav a[aria-label="Profile"], nav a[aria-label="个人资料"]'
)
BOOKMARK_REQUEST_HEADERS = {
    "accept", "authorization", "x-client-transaction-id", "x-csrf-token", "x-twitter-active-user",
    "x-twitter-auth-type", "x-twitter-client-language",
}
FETCH_BOOKMARK_PAGE = """async ({url, headers}) => {
    const response = await fetch(url, {
        headers, credentials: 'include', redirect: 'error', signal: AbortSignal.timeout(12000),
    });
    return {status: response.status, data: response.ok ? await response.json() : null};
}"""
EMBEDDED_BOOKMARK_PAGE = re.compile(
    r'"\{\s*\\"data\\"\s*:\s*\{\s*\\"bookmark_timeline_v2\\"\s*:'
)


class CaptureBusy(RuntimeError):
    pass


def current_x_account(page):
    if urlparse(page.url).hostname not in {"x.com", "www.x.com"}:
        return None
    link = page.locator(X_PROFILE_LINK).first
    if not link.count():
        return None
    path = urlparse(link.get_attribute("href", timeout=2000) or "").path
    match = re.fullmatch(r"/([a-zA-Z0-9_]{1,15})/?", path)
    return match[1].lower() if match else None


def is_bookmarks_request(request):
    url = urlparse(request.url)
    parts = url.path.rstrip("/").split("/")
    return (
        url.hostname in {"x.com", "www.x.com", "api.x.com"}
        and len(parts) >= 3
        and parts[-3] == "graphql"
        and parts[-1] in {"Bookmarks", "BookmarkTimeline"}
        and request.method in {"GET", "POST"}
    )


def get_request_cursor(request):
    if request.method == "GET":
        raw = parse_qs(urlparse(request.url).query).get("variables", [None])[0]
        variables = json.loads(raw) if raw is not None else None
    else:
        body = request.post_data_json
        variables = body.get("variables") if isinstance(body, dict) else None
        if isinstance(variables, str):
            variables = json.loads(variables)

    if not isinstance(variables, dict):
        raise ValueError("无法解析请求的 variables")
    cursor = variables.get("cursor")
    if cursor is not None and (not isinstance(cursor, str) or not cursor):
        raise ValueError("请求游标格式无法识别")
    return cursor


def parse_page(data):
    if not isinstance(data, dict) or data.get("errors"):
        raise ValueError("响应包含 GraphQL 错误或格式无法识别")

    try:
        instructions = data["data"]["bookmark_timeline_v2"]["timeline"]["instructions"]
    except (KeyError, TypeError) as exc:
        raise ValueError("缺少收藏时间线") from exc
    if not isinstance(instructions, list):
        raise ValueError("时间线指令格式无法识别")

    tweet_ids = []
    bottom_cursors = set()
    instruction_types = []
    terminal = False

    for instruction in instructions:
        kind = instruction.get("type") or instruction.get("__typename")
        instruction_types.append(kind)
        entries = []
        if kind == "TimelineAddEntries":
            entries = instruction["entries"]
            if not isinstance(entries, list):
                raise ValueError("时间线列表格式无法识别")
        elif kind == "TimelineReplaceEntry":
            entries = [instruction["entry"]]
        elif kind == "TimelineTerminateTimeline":
            terminal |= instruction.get("direction") == "Bottom"
        elif kind == "TimelineClearCache":
            continue
        else:
            raise ValueError(f"未识别的时间线指令：{kind}")

        for entry in entries:
            content = entry["content"]
            entry_type = content.get("entryType") or content.get("__typename")
            entry_id = entry.get("entryId") or entry.get("entry_id") or ""
            if entry_type == "TimelineTimelineItem" and entry_id.startswith("tweet-"):
                tweet_id = entry_id.removeprefix("tweet-")
                if not tweet_id.isascii() or not tweet_id.isdigit():
                    raise ValueError("收藏帖子 ID 格式无法识别")
                tweet_ids.append(tweet_id)
            elif entry_type == "TimelineTimelineCursor":
                if (content.get("cursorType") or content.get("cursor_type")) == "Bottom":
                    cursor = content.get("value")
                    if cursor is not None and not isinstance(cursor, str):
                        raise ValueError("响应底部游标格式无法识别")
                    if cursor:
                        bottom_cursors.add(cursor)
            else:
                raise ValueError(f"未识别的时间线条目：{entry_type}")

    if len(bottom_cursors) > 1:
        raise ValueError("同一页返回多个不同的底部游标")

    return {
        "tweet_ids": list(dict.fromkeys(tweet_ids)),
        "bottom_cursor": next(iter(bottom_cursors), None),
        "terminal": terminal,
        "instruction_types": instruction_types,
    }


def embedded_bookmark_page(html):
    """The History document bootstraps the first result as an encoded JSON string."""
    decoder = json.JSONDecoder()
    for match in EMBEDDED_BOOKMARK_PAGE.finditer(html):
        try:
            encoded, _ = decoder.raw_decode(html, match.start())
            return parse_page(json.loads(encoded))
        except (ValueError, TypeError, KeyError, AttributeError):
            continue
    return None


def has_unresolved_request_errors(records):
    recovered_cursors = set()
    for record in reversed(records):
        if "error" in record:
            if (
                record["error"] != BOOKMARK_NETWORK_ERROR
                or "request_cursor" not in record
                or record["request_cursor"] not in recovered_cursors
            ):
                return True
        elif record.get("page") is not None:
            recovered_cursors.add(record["request_cursor"])
    return False


def analyze_pages(records):
    pages = {}
    for record in records:
        page = record.get("page")
        if page is not None:
            pages.setdefault(record["request_cursor"], []).append(page)

    cursor = None
    visited = set()
    ordered_ids = []

    def result(status, reason):
        return {
            "status": status,
            "reason": reason,
            "pages_in_chain": len(visited),
            "next_request_cursor": cursor if status != "complete" else None,
            "unique_tweet_ids": list(dict.fromkeys(ordered_ids)),
        }

    while cursor not in visited:
        candidates = pages.get(cursor, [])
        if not candidates:
            reason = "missing_first_page" if cursor is None else "missing_next_page"
            return result("incomplete", reason)

        page = candidates[0]
        signature = (page["bottom_cursor"], page["terminal"], page["tweet_ids"])
        if any(
            (item["bottom_cursor"], item["terminal"], item["tweet_ids"]) != signature
            for item in candidates[1:]
        ):
            return result("incomplete", "conflicting_responses")

        request_cursor = cursor
        visited.add(request_cursor)
        ordered_ids.extend(page["tweet_ids"])
        cursor = page["bottom_cursor"]
        if page["terminal"]:
            if cursor is not None:
                return result("incomplete", "conflicting_end_signal")
            if has_unresolved_request_errors(records):
                return result("incomplete", "capture_errors")
            if set(pages) != visited:
                return result("incomplete", "responses_outside_chain")
            return result("complete", "explicit_bottom_termination")
        if cursor is None:
            return result("incomplete", "no_explicit_end_signal")
        if (
            cursor == request_cursor
            and not page["tweet_ids"]
            and ordered_ids
            and set(pages) == visited
            and not has_unresolved_request_errors(records)
        ):
            return result("incomplete", "empty_repeated_cursor")

    return result("incomplete", "cursor_loop")


def merge_bookmark_order(network_ids, rendered_ids):
    network_set = set(network_ids)
    rendered_set = set(rendered_ids)
    shared = [tweet_id for tweet_id in rendered_ids if tweet_id in network_set]
    if not shared or shared != [tweet_id for tweet_id in network_ids if tweet_id in rendered_set]:
        return list(dict.fromkeys(network_ids + rendered_ids))

    before = {}
    extras = []
    for tweet_id in rendered_ids:
        if tweet_id in network_set:
            before[tweet_id] = extras
            extras = []
        else:
            extras.append(tweet_id)

    order = []
    for tweet_id in network_ids:
        order.extend(before.get(tweet_id, ()))
        order.append(tweet_id)
        if tweet_id == shared[-1]:
            order.extend(extras)
    return order


def analyze_capture(records):
    rendered = [record for record in records if record.get("source") == "rendered_bookmarks"]
    if not rendered:
        return analyze_pages(records)

    network = network_records(records)
    analysis = analyze_pages(network)
    network_ids = analysis["unique_tweet_ids"]
    rendered_ids = list(dict.fromkeys(
        tweet_id
        for record in rendered
        if record.get("page") is not None
        for tweet_id in record["page"]["tweet_ids"]
    ))
    rendered_conflict = any("error" in record for record in rendered)

    if not network:
        # Older History reports recorded the rendered timeline as a single page.
        analysis.update(
            reason="rendered_order_changed" if rendered_conflict else "no_explicit_end_signal",
            pages_in_chain=int(any(record.get("page") is not None for record in rendered)),
        )
    elif analysis["status"] == "complete":
        if rendered_conflict:
            analysis.update(status="incomplete", reason="rendered_order_changed")
        elif set(rendered_ids).difference(network_ids):
            analysis.update(status="incomplete", reason="rendered_bookmarks_outside_chain")

    analysis.update(
        unique_tweet_ids=list(dict.fromkeys(network_ids + rendered_ids)),
        x_bookmark_order=merge_bookmark_order(network_ids, rendered_ids),
        network_tweet_count=len(network_ids),
        rendered_tweet_count=len(rendered_ids),
    )
    return analysis


def network_records(records):
    return [record for record in records if record.get("source") != "rendered_bookmarks"]


def has_sync_overlap(observed, previous_head):
    anchors = {
        tuple(previous_head[i:i + SYNC_OVERLAP])
        for i in range(len(previous_head) - SYNC_OVERLAP + 1)
    }
    return any(
        tuple(observed[i:i + SYNC_OVERLAP]) in anchors
        for i in range(len(observed) - SYNC_OVERLAP + 1)
    )


def observed_tail(records, analysis, stop_reason):
    ordered = analysis["unique_tweet_ids"]
    if (
        analysis["reason"] != "empty_repeated_cursor"
        or stop_reason not in {"page_stalled", "direct_repeated_tail"}
        or len(ordered) < TAIL_SAMPLE_SIZE
        or has_unresolved_request_errors(records)
    ):
        return []

    rendered = next(
        (record["page"]["tweet_ids"] for record in records
         if record.get("source") == "rendered_bookmarks"),
        [],
    )
    network = analyze_pages(network_records(records))["unique_tweet_ids"]
    if stop_reason == "direct_repeated_tail":
        return ordered if network == ordered and any(
            record.get("source") == "direct_pagination" for record in records
        ) else []
    if network == ordered and rendered[-TAIL_SAMPLE_SIZE:] == ordered[-TAIL_SAMPLE_SIZE:]:
        return ordered
    return []


def bookmark_order_timestamp(report):
    observed_at = report.get("started_at") or report.get("captured_at")
    if not isinstance(observed_at, str):
        return None
    try:
        when = datetime.fromisoformat(observed_at)
        if when.tzinfo is None or when > datetime.now(timezone.utc):
            return None
        return when.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (ValueError, OverflowError):
        return None


def report_records(report):
    if not isinstance(report, dict) or not isinstance(report.get("requests"), list):
        raise ValueError("报告缺少请求记录")

    records = report["requests"]
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("请求记录格式无效")
        page = record.get("page")
        if page is None:
            if "error" not in record:
                raise ValueError("请求记录缺少响应和错误信息")
            continue
        if (
            not isinstance(page, dict)
            or "request_cursor" not in record
            or not isinstance(record["request_cursor"], (str, type(None)))
            or "bottom_cursor" not in page
            or not isinstance(page["bottom_cursor"], (str, type(None)))
            or not isinstance(page.get("terminal"), bool)
            or not isinstance(page.get("tweet_ids"), list)
            or not all(
                isinstance(tweet_id, str) and tweet_id.isascii() and tweet_id.isdigit()
                for tweet_id in page["tweet_ids"]
            )
        ):
            raise ValueError("响应记录格式无效")

    return records


def analyze_report(report):
    """Validate an uploaded diagnostic report and recompute the captured chain."""
    records = report_records(report)
    analysis = analyze_capture(records)
    if report.get("capture_error"):
        analysis.update(status="incomplete", reason="capture_error")
    elif report.get("verification") is not None:
        verification = report["verification"]
        checked_records = report_records(verification)
        first_tail = observed_tail(records, analysis, report.get("stop_reason"))
        checked_tail = observed_tail(
            checked_records, analyze_capture(checked_records), verification.get("stop_reason"),
        )
        if first_tail and first_tail == checked_tail and not verification.get("capture_error"):
            analysis.update(status="probable_end", reason="matching_tail_on_retry")
    return analysis


BOOKMARK_ROWS = """() => {
    const headings = [...document.querySelectorAll("h2")];
    const saved = '[data-testid="removeBookmark"], button[aria-label="Remove bookmark"], '
        + 'button[aria-label*="Bookmark" i][aria-pressed="true"]';
    const timeline = headings.find(node => node.textContent.trim() === "Timeline")?.closest("section");
    if (timeline) {
        return [...timeline.querySelectorAll("li[data-index]")].flatMap(row => {
            const card = row.querySelector('[role="link"][data-href*="/status/"]');
            const id = card?.getAttribute("data-href").match(/^\\/[^/]+\\/status\\/(\\d+)$/)?.[1];
            return id && card.querySelector(saved) ? [[Number(row.dataset.index), id]] : [];
        });
    }

    const bookmarks = headings.find(node => node.textContent.trim() === "Bookmarks");
    const feed = bookmarks?.closest("section") ?? document.querySelector('[data-testid="primaryColumn"]');
    return [...(feed?.querySelectorAll('article[data-testid="tweet"]') ?? [])].flatMap(card => {
        const path = card.querySelector("time")?.closest('a[href*="/status/"]')?.pathname;
        const id = path?.match(/^\\/[^/]+\\/status\\/(\\d+)$/)?.[1];
        return id && card.querySelector(saved) ? [[null, id]] : [];
    });
}"""


def scroll_bookmarks(page, records, pending, previous_head, on_progress, *, history):
    indexed = {}
    observed = {}
    conflict = False
    scrolls = 0
    retry_count = 0
    deadline = monotonic() + CAPTURE_TIMEOUT
    next_retry = monotonic() + IDLE_SECONDS
    furthest_offset = 0
    pages_seen = 0
    last_update = 0
    try:
        if history:
            tab = page.get_by_role("tab", selected=True).filter(has_text="Bookmarks")
            tab.wait_for(state="visible", timeout=15000)

        while monotonic() < deadline:
            if "/login" in urlparse(page.url).path:
                raise RuntimeError("X 登录状态失效，请先登录。")
            size = len(observed)
            if history:
                for index, tweet_id in page.evaluate(BOOKMARK_ROWS):
                    if index is not None:
                        if index in indexed and indexed[index] != tweet_id:
                            conflict = True
                            return "rendered_order_changed"
                        indexed[index] = tweet_id
                    observed[tweet_id] = None

            analysis = analyze_pages(records)
            ids = analysis["unique_tweet_ids"]
            pages = analysis["pages_in_chain"]
            if not pending and analysis["status"] == "complete":
                if set(observed).issubset(ids):
                    return "end_confirmed"
            if (
                previous_head and not pending
                and analysis["reason"] == "missing_next_page"
                and not has_unresolved_request_errors(records)
                and pages == len({record["request_cursor"] for record in records if "page" in record})
                and set(observed).issubset(ids)
                and has_sync_overlap(ids, previous_head)
            ):
                return "incremental_overlap"

            now = monotonic()
            offset = page.evaluate("window.scrollY")
            moved = offset > furthest_offset
            if moved or len(observed) > size or pages > pages_seen:
                furthest_offset = max(furthest_offset, offset)
                pages_seen = max(pages_seen, pages)
                retry_count = 0
                next_retry = now + IDLE_SECONDS

            if now - last_update >= 5:
                count = len(set(ids).union(observed))
                if on_progress is not None:
                    if on_progress(scrolls, count) is False:
                        return "shutdown"
                else:
                    print(f"[诊断] 已滚动 {scrolls} 次，观察到 {count} 条收藏。")
                last_update = now

            if now >= next_retry and not pending:
                if retry_count == TAIL_RETRIES:
                    return "page_stalled"
                # Move away from the loading boundary and re-enter it after the page settles.
                page.evaluate("window.scrollBy(0, -Math.floor(window.innerHeight * 0.5))")
                page.wait_for_timeout(450)
                page.evaluate("offset => window.scrollTo(0, offset)", offset)
                retry_count += 1
                next_retry = monotonic() + IDLE_SECONDS
            elif history:
                page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.8))")
            else:
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
            scrolls += 1
            page.wait_for_timeout(280 if history and moved else 650)
        return "capture_timeout"
    finally:
        if conflict:
            records.append({"source": "rendered_bookmarks", "error": "rendered_order_changed"})
        elif history:
            ordered = dict.fromkeys(indexed[index] for index in sorted(indexed))
            ordered.update(observed)
            records.append({
                "source": "rendered_bookmarks",
                "request_cursor": None,
                "page": {
                    "tweet_ids": list(ordered),
                    "bottom_cursor": None,
                    "terminal": False,
                },
            })


def direct_stop(analysis, previous_head):
    if analysis["status"] == "complete":
        return "end_confirmed"
    if analysis["reason"] == "empty_repeated_cursor":
        return "direct_repeated_tail"
    if analysis["reason"] == "missing_next_page" and has_sync_overlap(
        analysis["unique_tweet_ids"], previous_head,
    ):
        return "incremental_overlap"
    return None


def follow_bookmark_pages(page, records, request_template, previous_head, on_progress):
    """Continue the read-only request that the current X page made."""
    url = urlparse(request_template.url)
    if (request_template.method != "GET" or not is_bookmarks_request(request_template)
            or url.scheme != "https" or url.username or url.password or url.port not in (None, 443)):
        return None

    params = dict(parse_qsl(url.query, keep_blank_values=True))
    variables = json.loads(params["variables"])
    headers = {
        key: value for key, value in request_template.all_headers().items()
        if key.lower() in BOOKMARK_REQUEST_HEADERS
    }
    deadline = monotonic() + CAPTURE_TIMEOUT
    while monotonic() < deadline:
        analysis = analyze_pages(records)
        if on_progress:
            if on_progress(analysis["pages_in_chain"], len(analysis["unique_tweet_ids"])) is False:
                return "shutdown"
        if stop := direct_stop(analysis, previous_head):
            return stop
        if analysis["reason"] not in {"missing_first_page", "missing_next_page"}:
            return None

        cursor = analysis["next_request_cursor"]
        if cursor is None:
            variables.pop("cursor", None)
        else:
            variables["cursor"] = cursor
        params["variables"] = json.dumps(variables, separators=(",", ":"))
        result = page.evaluate(FETCH_BOOKMARK_PAGE, {
            "url": url._replace(query=urlencode(params), fragment="").geturl(),
            "headers": headers,
        })
        if result["status"] == 429:
            return "direct_rate_limited"
        if result["status"] != 200:
            return None
        records.append({
            "source": "direct_pagination", "request_cursor": cursor,
            "page": parse_page(result["data"]),
        })
    return "capture_timeout"


def try_direct_pagination(page, records, pending, templates, previous_head, on_progress, on_request):
    try:
        analysis = analyze_pages(records)
        reason = direct_stop(analysis, previous_head)
        if not pending and not has_unresolved_request_errors(records) and reason in {
            "end_confirmed", "incremental_overlap",
        }:
            return reason

        if not templates:
            page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        deadline = monotonic() + 5
        while (not templates or pending) and monotonic() < deadline:
            page.wait_for_timeout(200)
        if any(record.get("status") == 429 for record in records):
            return "direct_rate_limited"
        if not templates or pending or has_unresolved_request_errors(records):
            return None

        candidate_pages = records.copy()
        # A fetch from the page also emits request events. The direct reader
        # records those itself, so keep the scrolling fallback's chain separate.
        page.remove_listener("request", on_request)
        stop_reason = None
        try:
            stop_reason = follow_bookmark_pages(page, candidate_pages, templates[-1], previous_head, on_progress)
        finally:
            if stop_reason is None:
                page.on("request", on_request)
        if stop_reason:
            records[:] = candidate_pages
        return stop_reason
    except (PlaywrightError, KeyError, TypeError, ValueError):
        # The live endpoint can change. Continue collecting the page's own responses.
        return None


def capture_bookmarks(records, *, cdp_url=None, on_progress=None, previous_head=(), expected_account=None):
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(cdp_url or CDP_URL, timeout=15000)
        if not browser.contexts:
            raise RuntimeError("没有找到可用的 Chrome 会话。")
        page = browser.contexts[0].new_page()
        pending = {}
        templates = []

        def on_request(request):
            if not is_bookmarks_request(request):
                return
            record = {"method": request.method}
            records.append(record)
            pending[request] = record
            try:
                record["request_cursor"] = get_request_cursor(request)
                if request.method == "GET":
                    templates[:] = [request]
            except (ValueError, TypeError, PlaywrightError) as exc:
                record["error"] = str(exc)[:200]

        def on_finished(request):
            record = pending.pop(request, None)
            if record is None:
                return
            try:
                response = request.response()
                if response is None:
                    raise ValueError("没有收到 HTTP 响应")
                record["status"] = response.status
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                if "request_cursor" in record:
                    record["page"] = parse_page(response.json())
            except (ValueError, TypeError, KeyError, AttributeError, PlaywrightError) as exc:
                record["error"] = str(exc)[:200]

        def on_failed(request):
            record = pending.pop(request, None)
            if record is not None:
                record["error"] = BOOKMARK_NETWORK_ERROR

        try:
            page.on("request", on_request)
            page.on("requestfinished", on_finished)
            page.on("requestfailed", on_failed)
            response = page.goto(BOOKMARKS_URL, wait_until="commit", timeout=60000)
            if response is not None and not response.ok:
                raise RuntimeError(f"收藏页面加载失败，HTTP {response.status}。")
            try:
                page.locator(X_PROFILE_LINK).first.wait_for(state="attached", timeout=8000)
            except PlaywrightError:
                pass
            account = current_x_account(page)
            if expected_account and account and account != expected_account:
                return "account_mismatch", None
            if not account:
                previous_head = ()
            history = urlparse(page.url).path.rstrip("/") in {"/i/history", "/i/history/bookmarks"}
            if history and response is not None and not any(
                "page" in record and record["request_cursor"] is None for record in records
            ):
                try:
                    initial_page = embedded_bookmark_page(response.text())
                except PlaywrightError:
                    initial_page = None
                if initial_page is not None:
                    records.append({
                        "source": "document_bookmarks", "request_cursor": None, "page": initial_page,
                    })
            stop_reason = None
            if account:
                stop_reason = try_direct_pagination(
                    page, records, pending, templates, previous_head, on_progress, on_request,
                )
            if stop_reason is None:
                stop_reason = scroll_bookmarks(page, records, pending, previous_head, on_progress, history=history)
            final_account = current_x_account(page)
            if account and final_account and account != final_account:
                return "account_changed", None
            return stop_reason, account if account == final_account else None
        finally:
            for record in pending.values():
                record.setdefault("error", "采集停止时请求尚未完成")
            pending.clear()
            try:
                page.close()
            except PlaywrightError:
                pass


def capture_attempt(address, on_progress, previous_head=(), expected_account=None):
    records = []
    try:
        stop_reason, account = capture_bookmarks(
            records, cdp_url=address, on_progress=on_progress, previous_head=previous_head, expected_account=expected_account,
        )
        error = None
        if stop_reason == "account_mismatch":
            records.clear()
            error = "X 账号与收藏库不匹配，请在专用 Chrome 中切回原账号。"
        elif stop_reason == "account_changed":
            records.clear()
            error = "采集期间 X 账号已切换，请确认账号后重新同步。"
        elif stop_reason == "shutdown":
            error = "同步已中断，已保留读到的收藏。"
    except (RuntimeError, PlaywrightError) as exc:
        stop_reason = "capture_error"
        if isinstance(exc, PlaywrightError):
            error = "无法完成读取，请检查网络和专用 Chrome 的登录状态。"
        else:
            error = str(exc).split("\n", 1)[0][:200]
        account = None
    return {"stop_reason": stop_reason, "capture_error": error, "requests": records, "account": account}


def collect_report(*, cdp_url=None, on_progress=None, previous_head=(), on_verify=None, expected_account=None):
    address = cdp_url or CDP_URL
    started_at = datetime.now().astimezone()

    # The desktop launcher, CLI and web worker may share one Chrome session.
    lock_key = hashlib.sha256(address.rstrip("/").encode()).hexdigest()
    lock_path = Path(gettempdir()) / f"x-bookmark-capture-{lock_key}.db"
    with closing(sqlite3.connect(lock_path, timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                raise
            raise CaptureBusy("另一轮 X 收藏采集正在运行，请稍后重试。") from exc

        report = capture_attempt(address, on_progress, previous_head, expected_account)
        analysis = analyze_report(report)
        if (observed_tail(report["requests"], analysis, report["stop_reason"])
                and (on_verify is None or on_verify() is not False)):
            if on_verify is None:
                print("[诊断] 发现疑似尾页，正在重新打开收藏页核对。")
            verification = capture_attempt(address, on_progress, expected_account=expected_account or report.get("account"))
            if verification["stop_reason"] in {"account_changed", "account_mismatch"} or (
                report.get("account") and verification.get("account") and report["account"] != verification["account"]
            ):
                report = {"requests": [], "stop_reason": "account_changed", "account": None,
                          "capture_error": "采集期间 X 账号已切换，请确认账号后重新同步。"}
            elif analyze_report(verification)["status"] == "complete":
                report = verification
            else:
                report["verification"] = verification
                if report.get("account") != verification.get("account"):
                    report["account"] = None
            analysis = analyze_report(report)

    records = report["requests"]
    network_ids = analyze_pages(network_records(records))["unique_tweet_ids"]
    if report["stop_reason"] == "incremental_overlap":
        analysis.update(status="incremental", reason="matched_previous_head")

    head = network_ids
    if analysis["status"] == "incremental":
        observed = set(network_ids)
        head += [tweet_id for tweet_id in previous_head if tweet_id not in observed]

    return {
        **report,
        "started_at": started_at.isoformat(),
        "captured_at": datetime.now().astimezone().isoformat(),
        "request_count": len(records),
        "unique_tweet_count": len(analysis["unique_tweet_ids"]),
        **analysis,
        "sync_head": head[:SYNC_HEAD_SIZE],
    }


def inspect_bookmarks():
    try:
        report = collect_report()
    except CaptureBusy as exc:
        print(f"[诊断] {exc}")
        return False

    started_at = datetime.fromisoformat(report["started_at"])
    output_path = Path(f"bookmark_diagnostic_{started_at:%Y%m%d_%H%M%S_%f}.json")
    with output_path.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)

    print(f"[诊断] {report['status']} · {report['reason']} · {report['unique_tweet_count']} 条")
    if report["capture_error"]:
        print(f"[诊断] {report['capture_error']}")
    print(f"[诊断] 报告已保存：{output_path.resolve()}")
    return report["status"] == "complete"


if __name__ == "__main__":
    raise SystemExit(0 if inspect_bookmarks() else 1)
