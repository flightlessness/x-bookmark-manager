from playwright.sync_api import sync_playwright

CDP_URL = "http://127.0.0.1:9223"
BOOKMARKS_URL = "https://x.com/i/bookmarks"


def show_scalar_fields(obj, prefix=""):
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else key

            if isinstance(value, (str, int, float, bool)) or value is None:
                if any(word in key.lower() for word in (
                    "cursor", "entryid", "entry_id",
                    "type", "value", "tweetid"
                )):
                    print(f"      {path} = {str(value)[:200]}")
            elif isinstance(value, dict):
                show_scalar_fields(value, path)


def main():
    browser = None
    page = None
    captured = []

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
                            captured.append(data)
                    except Exception:
                        pass

            page.on("response", on_response)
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

            page.wait_for_timeout(12000)

            if not captured:
                print("没有捕获到收藏响应。")
                return

            timeline = (
                captured[0]
                .get("data", {})
                .get("bookmark_timeline_v2", {})
                .get("timeline", {})
            )

            instructions = timeline.get("instructions", [])
            print("========== Instructions ==========")
            print("指令数量：", len(instructions))

            for i, instruction in enumerate(instructions):
                print(f"\n--- Instruction {i + 1} ---")
                print("字段：", list(instruction.keys()))

                entries = instruction.get("entries", [])
                print("entries 数量：", len(entries))

                for j, entry in enumerate(entries):
                    content = entry.get("content", {})
                    print(f"\n  Entry {j + 1}")
                    print("  entryId：", entry.get("entryId"))
                    print("  content 字段：", list(content.keys()))
                    show_scalar_fields(entry)

                if "entry" in instruction:
                    print("\n  单独 entry：")
                    show_scalar_fields(instruction["entry"])

            print("\n========== Response Objects ==========")
            objects = timeline.get("responseObjects", {})
            print("类型：", type(objects).__name__)

            if isinstance(objects, dict):
                print("顶层字段：", list(objects.keys()))
                for key, value in objects.items():
                    print(
                        f"  {key}: {type(value).__name__}",
                        f"字段={list(value.keys()) if isinstance(value, dict) else ''}"
                    )
            elif isinstance(objects, list):
                print("列表长度：", len(objects))
                for item in objects[:5]:
                    print("  ", item)

            print("\n检查完成：没有写入数据库或操作收藏。")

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
