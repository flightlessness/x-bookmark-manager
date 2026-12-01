import os

from playwright.sync_api import (
    sync_playwright,
    TimeoutError as PlaywrightTimeoutError,
)

from x_web import XWebError


CDP_URL = os.getenv(
    "X_BOOKMARK_CDP_URL",
    "http://127.0.0.1:9223"
)

NAVIGATION_TIMEOUT = 60000
STATE_TIMEOUT = 15000


def delete_bookmark(tweet_id):
    """
    Remove one X bookmark through the user's logged-in Chrome.

    Returns True only after the page visibly confirms the
    bookmark has been removed.

    Never retries automatically.
    """

    tweet_id = str(tweet_id).strip()

    if not tweet_id.isdigit():
        raise XWebError("Tweet ID 格式不正确。")

    tweet_url = f"https://x.com/i/web/status/{tweet_id}"

    browser = None
    page = None

    try:
        with sync_playwright() as p:
            print(f"[Chrome] Connecting to {CDP_URL}")

            browser = p.chromium.connect_over_cdp(
                CDP_URL,
                timeout=10000
            )

            if not browser.contexts:
                raise XWebError("Chrome 中没有可用的浏览器会话。")

            context = browser.contexts[0]
            page = context.new_page()

            print(f"[Chrome] Opening Tweet {tweet_id}")

            response = page.goto(
                tweet_url,
                wait_until="domcontentloaded",
                timeout=NAVIGATION_TIMEOUT
            )

            if response and response.status >= 400:
                raise XWebError(
                    f"X 页面加载失败，HTTP {response.status}。"
                )

            page.wait_for_timeout(3000)

            current_url = page.url.lower()

            if (
                "/login" in current_url
                or "/i/flow/login" in current_url
            ):
                raise XWebError(
                    "Chrome 当前没有有效的 X 登录会话，请手动登录。"
                )

            target_link = page.locator(
                f'a[href$="/status/{tweet_id}"]'
            )

            article = page.locator("article").filter(
                has=target_link
            ).first

            try:
                article.wait_for(
                    state="visible",
                    timeout=STATE_TIMEOUT
                )
            except PlaywrightTimeoutError:
                raise XWebError(
                    "无法定位目标帖子，可能尚未加载或 X 页面发生变化。"
                )

            remove_button = article.locator(
                '[data-testid="removeBookmark"], '
                'button[aria-label*="Bookmark" i][aria-pressed="true"]'
            )

            add_button = article.locator(
                '[data-testid="bookmark"], '
                'button[aria-label*="Bookmark" i][aria-pressed="false"]'
            )

            print("[Chrome] Checking current bookmark state")

            if remove_button.count() > 0:
                print("[Chrome] Bookmark confirmed.")

            elif add_button.count() > 0:
                print(
                    "[Chrome] Bookmark is already absent. "
                    "No click is needed."
                )
                return True

            else:
                raise XWebError(
                    "无法识别收藏按钮状态，已停止操作。"
                )

            print("[Chrome] Clicking remove bookmark once.")

            remove_button.first.click(timeout=10000)

            print("[Chrome] Waiting for X to update the page.")

            try:
                add_button.first.wait_for(
                    state="visible",
                    timeout=STATE_TIMEOUT
                )
            except PlaywrightTimeoutError:
                raise XWebError(
                    "点击后未能确认取消收藏成功。"
                    "请手动检查 X 页面，不要直接重复操作。"
                )

            if remove_button.count() > 0:
                if remove_button.first.is_visible():
                    raise XWebError(
                        "页面仍显示已收藏状态，无法确认操作成功。"
                    )

            print("[Chrome] Bookmark removal confirmed.")
            return True

    except XWebError:
        raise

    except PlaywrightTimeoutError:
        raise XWebError(
            "Chrome 页面操作超时，无法确认取消收藏结果。"
        )

    except Exception as exc:
        raise XWebError(
            f"Chrome 自动化发生错误：{type(exc).__name__}: "
            f"{str(exc)[:250]}"
        )

    finally:
        if page is not None:
            try:
                if not page.is_closed():
                    page.close()
            except Exception:
                pass

