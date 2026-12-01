import json
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright

CDP_URL = os.getenv("X_BOOKMARK_CDP_URL", "http://127.0.0.1:9223")
BOOKMARKS_URL = "https://x.com/i/bookmarks"
MAX_SCROLLS = 500
IDLE_LIMIT = 3


def is_bookmarks_request(request):
    url = urlparse(request.url)
    parts = url.path.rstrip("/").split("/")
    return (
        url.hostname in {"x.com", "www.x.com", "api.x.com"}
        and len(parts) >= 3
        and parts[-3] == "graphql"
        and parts[-1] == "Bookmarks"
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
        kind = instruction["type"]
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
            entry_type = content["entryType"]
            entry_id = entry["entryId"]
            if entry_type == "TimelineTimelineItem" and entry_id.startswith("tweet-"):
                tweet_id = entry_id.removeprefix("tweet-")
                if not tweet_id.isascii() or not tweet_id.isdigit():
                    raise ValueError("收藏帖子 ID 格式无法识别")
                tweet_ids.append(tweet_id)
            elif entry_type == "TimelineTimelineCursor":
                if content.get("cursorType") == "Bottom":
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

        visited.add(cursor)
        ordered_ids.extend(page["tweet_ids"])
        cursor = page["bottom_cursor"]
        if page["terminal"]:
            if cursor is not None:
                return result("incomplete", "conflicting_end_signal")
            if any("error" in record for record in records):
                return result("incomplete", "capture_errors")
            if set(pages) != visited:
                return result("incomplete", "responses_outside_chain")
            return result("complete", "explicit_bottom_termination")
        if cursor is None:
            return result("incomplete", "no_explicit_end_signal")

    return result("incomplete", "cursor_loop")


def analyze_report(report):
    """Validate an uploaded diagnostic report and recompute the captured chain."""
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

    analysis = analyze_pages(records)
    if report.get("capture_error"):
        analysis.update(status="incomplete", reason="capture_error")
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


def capture_history_bookmarks(page, records):
    tab = page.get_by_role("tab", selected=True).filter(has_text="Bookmarks")
    tab.wait_for(state="visible", timeout=15000)

    indexed = {}
    observed = {}
    idle_rounds = 0
    conflict = False
    try:
        for step in range(1, MAX_SCROLLS + 1):
            size = len(observed)
            offset = page.evaluate("window.scrollY")
            for index, tweet_id in page.evaluate(BOOKMARK_ROWS):
                if index is not None:
                    if index in indexed and indexed[index] != tweet_id:
                        conflict = True
                        return "rendered_order_changed"
                    indexed[index] = tweet_id
                observed[tweet_id] = None
            if step % 25 == 0:
                print(f"[诊断] 已滚动 {step} 次，观察到 {len(observed)} 条收藏。")
            page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.65))")
            page.wait_for_timeout(450)
            progressed = len(observed) != size or page.evaluate("window.scrollY") != offset
            idle_rounds = 0 if progressed else idle_rounds + 1
            if idle_rounds >= IDLE_LIMIT * 2:
                return "rendered_no_progress"
        return "rendered_scroll_limit"
    finally:
        if observed and not conflict:
            records.append({
                "source": "rendered_bookmarks",
                "request_cursor": None,
                "page": {
                    "tweet_ids": list(observed),
                    "bottom_cursor": None,
                    "terminal": False,
                },
            })


def capture_bookmarks(records):
    with sync_playwright() as playwright:
        browser = playwright.chromium.connect_over_cdp(CDP_URL, timeout=15000)
        if not browser.contexts:
            raise RuntimeError("没有找到可用的 Chrome 会话。")
        page = browser.contexts[0].new_page()
        pending = {}
        activity = 0

        def on_request(request):
            nonlocal activity
            if not is_bookmarks_request(request):
                return
            activity += 1
            record = {"method": request.method}
            records.append(record)
            pending[request] = record
            try:
                record["request_cursor"] = get_request_cursor(request)
            except (ValueError, TypeError, PlaywrightError) as exc:
                record["error"] = str(exc)[:200]

        def on_finished(request):
            nonlocal activity
            record = pending.pop(request, None)
            if record is None:
                return
            activity += 1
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
            nonlocal activity
            record = pending.pop(request, None)
            if record is not None:
                activity += 1
                record["error"] = "收藏请求发生网络错误"

        try:
            page.on("request", on_request)
            page.on("requestfinished", on_finished)
            page.on("requestfailed", on_failed)
            response = page.goto(BOOKMARKS_URL, wait_until="commit", timeout=60000)
            if response is not None and not response.ok:
                raise RuntimeError(f"收藏页面加载失败，HTTP {response.status}。")
            page.wait_for_timeout(8000)
            if urlparse(page.url).path.rstrip("/") == "/i/history":
                page.remove_listener("request", on_request)
                page.remove_listener("requestfinished", on_finished)
                page.remove_listener("requestfailed", on_failed)
                pending.clear()
                records.clear()
                return capture_history_bookmarks(page, records)

            idle_rounds = 0
            for step in range(1, MAX_SCROLLS + 1):
                if "/login" in urlparse(page.url).path:
                    raise RuntimeError("X 登录状态失效，请先登录。")
                if not pending and analyze_pages(records)["status"] == "complete":
                    return "end_confirmed"

                previous_activity = activity
                page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                page.wait_for_timeout(2500)
                print(f"[诊断] 滚动 {step}，已观察到 {len(records)} 个收藏请求。")
                idle_rounds = idle_rounds + 1 if activity == previous_activity else 0
                if idle_rounds >= IDLE_LIMIT:
                    return "no_network_progress"

            return "scroll_limit"
        finally:
            for record in pending.values():
                record.setdefault("error", "采集停止时请求尚未完成")
            pending.clear()
            try:
                page.close()
            except PlaywrightError:
                pass


def inspect_bookmarks():
    started_at = datetime.now().astimezone()
    records = []
    capture_error = None
    try:
        stop_reason = capture_bookmarks(records)
    except (RuntimeError, PlaywrightError) as exc:
        stop_reason = "capture_error"
        capture_error = str(exc).splitlines()[0][:200]

    analysis = analyze_pages(records)
    if capture_error:
        analysis.update(status="incomplete", reason="capture_error")

    filename = f"bookmark_diagnostic_{started_at:%Y%m%d_%H%M%S_%f}.json"
    output_path = Path(filename)
    report = {
        "started_at": started_at.isoformat(),
        "captured_at": datetime.now().astimezone().isoformat(),
        "stop_reason": stop_reason,
        "capture_error": capture_error,
        "request_count": len(records),
        "unique_tweet_count": len(analysis["unique_tweet_ids"]),
        **analysis,
        "requests": records,
    }
    with output_path.open("x", encoding="utf-8") as file:
        json.dump(report, file, ensure_ascii=False, indent=2)

    print(f"[诊断] {analysis['status']} · {analysis['reason']} · {report['unique_tweet_count']} 条")
    if capture_error:
        print(f"[诊断] {capture_error}")
    print(f"[诊断] 报告已保存：{output_path.resolve()}")
    return analysis["status"] == "complete"


if __name__ == "__main__":
    raise SystemExit(0 if inspect_bookmarks() else 1)
