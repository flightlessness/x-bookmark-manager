import re
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

CDP_URL = "http://127.0.0.1:9223"
BOOKMARKS_URL = "https://x.com/i/bookmarks"


def parse_timeline(data):
    timeline = (
        data.get("data", {})
        .get("bookmark_timeline_v2", {})
        .get("timeline", {})
    )

    instructions = timeline.get("instructions", [])
    tweet_ids = []
    bottom_cursor = None
    top_cursor = None

    for instruction in instructions:
        for entry in instruction.get("entries", []):
            content = entry.get("content", {})
            entry_type = content.get("entryType", "")

            if entry_type == "TimelineTimelineItem":
                match = re.fullmatch(
                    r"tweet-(\d+)",
                    entry.get("entryId", "")
                )
                if match:
                    tweet_ids.append(match.group(1))

            elif entry_type == "TimelineTimelineCursor":
                cursor_type = content.get("cursorType")
                value = content.get("value")

                if cursor_type == "Bottom":
                    bottom_cursor = value
                elif cursor_type == "Top":
                    top_cursor = value

    return tweet_ids, bottom_cursor, top_cursor


def main():
    browser = None
    page = None
    responses = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(
                CDP_URL, timeout=10000
            )
            context = browser.contexts[0]
            page = context.new_page()

            def on_response(response):
                if (
                    "graphql" in response.url.lower()
                    and "bookmark" in response.url.lower()
                ):
                    try:
                        data = response.json()
                        if isinstance(data, dict):
                            responses.append({
                                "status": response.status,
                                "url": response.url,
                                "data": data
                            })
                    except Exception:
                        pass

            page.on("response", on_response)

            print("[Probe] 打开收藏页面...")
            response = page.goto(
                BOOKMARKS_URL,
                wait_until="domcontentloaded",
                timeout=60000
            )

            if response and response.status >= 400:
                raise RuntimeError(
                    f"页面加载失败，HTTP {response.status}"
                )

            if "/login" in page.url.lower():
                raise RuntimeError("X 登录状态失效。")

            page.wait_for_timeout(5000)

            print("[Probe] 初始请求数：", len(responses))

            for step in range(1, 7):
                print(f"\n[Probe] 向下滚动 {step}/6...")
                page.mouse.wheel(0, 2500)
                page.wait_for_timeout(3500)

            print("\n========== 分页请求结果 ==========")

            all_ids = set()

            for index, item in enumerate(responses, 1):
                ids, bottom, top = parse_timeline(item["data"])
                all_ids.update(ids)

                print(f"\n响应 {index}")
                print("HTTP 状态：", item["status"])
                print("接口路径：", urlparse(item["url"]).path)
                print("本页顶层帖子数：", len(ids))
                print("本页底部游标：", bottom or "未找到")
                print("本页顶部游标：", top or "未找到")

                if ids:
                    print("首条 ID：", ids[0])
                    print("末条 ID：", ids[-1])

            print("\n========== 汇总 ==========")
            print("捕获响应数：", len(responses))
            print("累计不同 Tweet ID：", len(all_ids))
            print("检查结束。未写入数据库，未修改 X 收藏状态。")

    finally:
        if page is not None:
            try:
                page.close()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass


if __name__ == "__main__":
    main()
