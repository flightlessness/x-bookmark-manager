import json
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright

CDP_URL = "http://127.0.0.1:9223"
BOOKMARKS_URL = "https://x.com/i/bookmarks"


def get_pagination_params(request):
    result = {}

    try:
        query = parse_qs(urlparse(request.url).query)
        raw = query.get("variables", [None])[0]

        if raw:
            variables = json.loads(raw)
            result["variable_keys"] = list(variables.keys())

            for key, value in variables.items():
                if any(word in key.lower() for word in (
                    "cursor", "count", "page", "limit"
                )):
                    result[key] = value

    except Exception as exc:
        result["parse_error"] = str(exc)[:150]

    try:
        body = request.post_data_json
        if isinstance(body, dict):
            variables = body.get("variables", {})
            if isinstance(variables, dict):
                result["body_variable_keys"] = list(variables.keys())
                for key, value in variables.items():
                    if any(word in key.lower() for word in (
                        "cursor", "count", "page", "limit"
                    )):
                        result[f"body_{key}"] = value
    except Exception:
        pass

    return result


def parse_response(data):
    timeline = (
        data.get("data", {})
        .get("bookmark_timeline_v2", {})
        .get("timeline", {})
    )

    ids = []
    bottom = None
    instruction_types = []

    for instruction in timeline.get("instructions", []):
        instruction_types.append(instruction.get("type", ""))

        for entry in instruction.get("entries", []):
            content = entry.get("content", {})
            entry_type = content.get("entryType", "")

            if entry_type == "TimelineTimelineItem":
                entry_id = entry.get("entryId", "")
                if entry_id.startswith("tweet-"):
                    tweet_id = entry_id[6:]
                    if tweet_id.isdigit():
                        ids.append(tweet_id)

            elif (
                entry_type == "TimelineTimelineCursor"
                and content.get("cursorType") == "Bottom"
            ):
                bottom = content.get("value")

    return ids, bottom, instruction_types


def main():
    browser = None
    page = None
    responses = []
    requests = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(
                CDP_URL, timeout=10000
            )
            context = browser.contexts[0]
            page = context.new_page()

            def on_request(request):
                if (
                    "graphql" in request.url.lower()
                    and "bookmark" in request.url.lower()
                ):
                    requests.append({
                        "method": request.method,
                        "path": urlparse(request.url).path,
                        "params": get_pagination_params(request)
                    })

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
                                "data": data
                            })
                    except Exception:
                        pass

            page.on("request", on_request)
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

            previous_count = len(responses)
            idle_rounds = 0

            for step in range(1, 16):
                print(f"[Probe] 滚动 {step}/15，当前响应数 {len(responses)}")
                page.evaluate(
                    "window.scrollTo(0, document.body.scrollHeight)"
                )
                page.wait_for_timeout(3000)

                current_count = len(responses)

                if current_count == previous_count:
                    idle_rounds += 1
                else:
                    idle_rounds = 0

                previous_count = current_count

                if idle_rounds >= 3:
                    print("[Probe] 连续三轮没有新响应，停止滚动。")
                    break

            print("\n========== 请求参数 ==========")
            for i, item in enumerate(requests, 1):
                print(f"\n请求 {i}")
                print("方法：", item["method"])
                print("路径：", item["path"])
                print("分页参数：")
                print(json.dumps(
                    item["params"],
                    ensure_ascii=False,
                    indent=2
                ))

            print("\n========== 响应分页信息 ==========")
            all_ids = set()

            for i, item in enumerate(responses, 1):
                ids, bottom, types = parse_response(item["data"])
                all_ids.update(ids)

                print(f"\n响应 {i}")
                print("HTTP：", item["status"])
                print("帖子数：", len(ids))
                print("底部游标：", bottom or "无")
                print("指令类型：", types)

            print("\n========== 汇总 ==========")
            print("请求数量：", len(requests))
            print("响应数量：", len(responses))
            print("累计不同帖子：", len(all_ids))
            print("仅读取，没有写入数据库或修改收藏。")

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
