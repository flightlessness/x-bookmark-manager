import json
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

CDP_URL = "http://127.0.0.1:9223"
BOOKMARKS_URL = "https://x.com/i/bookmarks"

MAX_PAGES = 500
IDLE_LIMIT = 3


def extract_tweet_ids(data):
    found = []
    seen = set()

    def walk(obj):
        if isinstance(obj, dict):
            rest_id = obj.get("rest_id")
            legacy = obj.get("legacy")

            if (
                isinstance(rest_id, str)
                and rest_id.isdigit()
                and isinstance(legacy, dict)
                and (
                    "full_text" in legacy
                    or "id_str" in legacy
                    or "created_at" in legacy
                )
            ):
                if rest_id not in seen:
                    seen.add(rest_id)
                    found.append(rest_id)

            for value in obj.values():
                walk(value)

        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(data)
    return found


def parse_bottom_cursor(data):
    timeline = (
        data.get("data", {})
        .get("bookmark_timeline_v2", {})
        .get("timeline", {})
    )

    bottom = None

    for instruction in timeline.get("instructions", []):
        for entry in instruction.get("entries", []):
            content = entry.get("content", {})

            if (
                content.get("entryType") == "TimelineTimelineCursor"
                and content.get("cursorType") == "Bottom"
            ):
                bottom = content.get("value")

    return bottom


def get_request_cursor(url):
    try:
        variables = parse_qs(urlparse(url).query).get("variables", [None])[0]
        if variables:
            return json.loads(variables).get("cursor")
    except Exception:
        pass
    return None


def inspect_bookmarks_page():
    captured = []
    requests_seen = set()
    browser = None
    page = None

    try:
        with sync_playwright() as p:
            print("[Sync] Connecting to Chrome...")
            browser = p.chromium.connect_over_cdp(
                CDP_URL, timeout=15000
            )

            if not browser.contexts:
                raise RuntimeError("没有找到可用的 Chrome 会话。")

            context = browser.contexts[0]
            page = context.new_page()

            def on_request(request):
                url = request.url
                if (
                    "graphql" in url.lower()
                    and "bookmark" in url.lower()
                ):
                    cursor = get_request_cursor(url)
                    key = cursor or "__FIRST_PAGE__"
                    requests_seen.add(key)

            def on_response(response):
                url = response.url
                if (
                    "graphql" not in url.lower()
                    or "bookmark" not in url.lower()
                ):
                    return

                try:
                    data = response.json()
                    if isinstance(data, dict):
                        captured.append({
                            "status": response.status,
                            "url": url,
                            "data": data
                        })
                except Exception:
                    pass

            page.on("request", on_request)
            page.on("response", on_response)

            print("[Sync] Opening bookmarks...")
            try:
                page.goto(
                    BOOKMARKS_URL,
                    wait_until="commit",
                    timeout=60000
                )
            except PlaywrightTimeoutError:
                print("[Sync] 页面导航等待超时，继续检查页面状态...")

            page.wait_for_timeout(8000)

            if "/login" in page.url.lower():
                raise RuntimeError("X 登录状态失效，请先登录。")

            seen_cursors = set()
            idle_rounds = 0
            previous_count = 0

            for step in range(1, MAX_PAGES + 1):
                page.evaluate(
                    "window.scrollTo(0, document.body.scrollHeight)"
                )
                page.wait_for_timeout(2500)

                current_count = len(captured)

                print(
                    f"[Sync] 第 {step} 轮："
                    f"响应 {current_count}，"
                    f"不同帖子 {len(set(
                        tweet_id
                        for item in captured
                        for tweet_id in extract_tweet_ids(item['data'])
                    ))}"
                )

                if current_count == previous_count:
                    idle_rounds += 1
                else:
                    idle_rounds = 0

                previous_count = current_count

                if idle_rounds >= IDLE_LIMIT:
                    break

            all_ids = []
            seen_ids = set()

            print("\n========== 分页结果 ==========")

            for index, item in enumerate(captured, 1):
                ids = extract_tweet_ids(item["data"])
                cursor = parse_bottom_cursor(item["data"])

                for tweet_id in ids:
                    if tweet_id not in seen_ids:
                        seen_ids.add(tweet_id)
                        all_ids.append(tweet_id)

                print(
                    f"响应 {index}: HTTP {item['status']}，"
                    f"帖子 {len(ids)}，"
                    f"Bottom cursor: {cursor or '无'}"
                )

            print("\n========== 汇总 ==========")
            print("请求数量：", len(requests_seen))
            print("响应数量：", len(captured))
            print("唯一 Tweet ID：", len(all_ids))

            output_path = "x_bookmark_ids.json"
            with open(output_path, "w", encoding="utf-8") as f:
                json.dump(all_ids, f, ensure_ascii=False, indent=2)

            print("ID 清单已保存：", output_path)
            print("本脚本只读取数据，不写入数据库，不修改收藏。")

    finally:
        if page is not None:
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                pass

        # 不调用 browser.close()，避免关闭用户的整个 Chrome。


if __name__ == "__main__":
    inspect_bookmarks_page()
