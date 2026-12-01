from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

CDP_URL = "http://127.0.0.1:9223"
BOOKMARKS_URL = "https://x.com/i/bookmarks"


def inspect_pagination(obj, path="$"):
    if isinstance(obj, dict):
        for key, value in obj.items():
            current = f"{path}.{key}"
            key_lower = key.lower()

            if any(word in key_lower for word in (
                "cursor", "pageinfo", "has_more",
                "hasnext", "next_cursor", "timeline"
            )):
                if isinstance(value, (dict, list)):
                    print(f"\n{current}:")
                    if isinstance(value, dict):
                        print("  字段：", list(value.keys()))
                        for k, v in value.items():
                            if not isinstance(v, (dict, list)):
                                print(f"  {k}: {str(v)[:250]}")
                    else:
                        print("  列表长度：", len(value))
                else:
                    print(f"{current}: {str(value)[:250]}")

            inspect_pagination(value, current)

    elif isinstance(obj, list):
        for i, item in enumerate(obj[:3]):
            inspect_pagination(item, f"{path}[{i}]")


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
                url = response.url
                if (
                    "graphql" in url.lower()
                    and "bookmark" in url.lower()
                ):
                    try:
                        data = response.json()
                        if isinstance(data, dict):
                            captured.append((response.status, url, data))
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
                raise RuntimeError("X 登录状态失效，请先手动登录。")

            print("[Probe] 等待收藏请求...")
            page.wait_for_timeout(12000)

            if not captured:
                print("没有捕获到收藏接口响应。")
                return

            for index, (status, url, data) in enumerate(captured, 1):
                print(f"\n========== 响应 {index} ==========")
                print("HTTP 状态：", status)
                print("接口路径：", urlparse(url).path)
                print("顶层字段：", list(data.keys()))
                print("\n分页相关字段：")
                inspect_pagination(data)

                print("\nGraphQL errors：", bool(data.get("errors")))

            print("\n检查完成：仅读取网络响应，没有写入数据库。")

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
