import os
import re

from playwright.sync_api import (
    Error as PlaywrightError,
    sync_playwright,
    TimeoutError as PlaywrightTimeoutError,
)

from scripts.diagnostics.bookmark_sync_diagnostic import current_x_account
from x_web import XResultUnknown, XWebError


CDP_URL = os.getenv(
    "X_BOOKMARK_CDP_URL",
    "http://127.0.0.1:9223"
)

NAVIGATION_TIMEOUT = 60000
STATE_TIMEOUT = 15000
CHECK_TIMEOUT = 10000
REMOVE_BOOKMARK = (
    '[data-testid="removeBookmark"], button[aria-label*="Bookmark" i][aria-pressed="true"]'
)
ADD_BOOKMARK = (
    '[data-testid="bookmark"], button[aria-label*="Bookmark" i][aria-pressed="false"]'
)
READ_REMOVE_BOOKMARK = REMOVE_BOOKMARK + ', button[aria-label="Bookmarked" i], button[aria-label$=". Bookmarked" i]'
READ_ADD_BOOKMARK = ADD_BOOKMARK + ', button[aria-label="Bookmark" i]:not([aria-pressed="true"]):not([data-testid="removeBookmark"])'
POST_DELETED = "deleted"
POST_SUSPENDED = "suspended"
POST_UNAVAILABLE = "unavailable"
DELETED_POST_NOTICES = (
    "This Post was deleted by the Post author",
    "This Post was deleted",
    "This Tweet was deleted by the Tweet author",
    "This Tweet was deleted",
    "此帖子已被作者删除",
    "此帖子已被删除",
    "此帖已被作者删除",
    "这条帖子已被作者删除",
    "這則貼文已被作者刪除",
    "這則貼文已遭作者刪除",
)
POST_NOTICE_STATES = {
    **dict.fromkeys(DELETED_POST_NOTICES, POST_DELETED),
    **dict.fromkeys((
        "This post is from a suspended account",
        "This tweet is from a suspended account",
        "此帖子来自已被冻结的账号",
        "這則貼文來自已遭停權的帳號",
        "このポストは凍結されたアカウントのものです",
    ), POST_SUSPENDED),
    **dict.fromkeys((
        "This post is unavailable",
        "This tweet is unavailable",
        "This post is from an account that no longer exists",
        "此帖子不可用",
        "此帖子来自已停用的账号",
        "此帖不可用",
        "此推文不可用",
        "此貼文無法使用",
        "這則貼文無法顯示",
        "このポストは表示できません",
    ), POST_UNAVAILABLE),
}
POST_NOTICE_STATES = {text.lower(): state for text, state in POST_NOTICE_STATES.items()}
POST_UNAVAILABLE_STATES = frozenset(POST_NOTICE_STATES.values())

READ_BOOKMARK_STATE = """({tweetId, remove, add, postNotices, allowBookmarkState}) => {
    const path = `/status/${tweetId}`;
    if (!location.pathname.endsWith(path)) return null;
    const posts = new Set([...document.querySelectorAll("article a[href]")]
        .filter(link => link.pathname.endsWith(path))
        .map(link => link.closest("article")));
    const visible = element => element.getClientRects().length
        && getComputedStyle(element).visibility === "visible";
    const states = new Set();
    for (const post of posts) {
        for (const button of post.querySelectorAll(`${remove}, ${add}`)) {
            if (button.closest("article") !== post || !visible(button)) continue;
            if (button.matches(remove)) states.add("bookmarked");
            if (button.matches(add)) states.add("unbookmarked");
        }
    }
    if (posts.size) return allowBookmarkState && states.size === 1 ? states.values().next().value : null;

    // A notice on a quote or reply does not describe the requested post.
    const column = document.querySelector('main [data-testid="primaryColumn"]');
    if (!column) return null;
    const cell = '[data-testid="cellInnerDiv"]';
    const firstCell = column.querySelector(cell);
    const firstArticle = column.querySelector("article");
    for (const element of column.querySelectorAll("span, div")) {
        if (element.children.length || element.closest("article, aside, nav, a, button, [role=button]")
            || (element.closest(cell) && element.closest(cell) !== firstCell)
            || (firstArticle && !(element.compareDocumentPosition(firstArticle) & Node.DOCUMENT_POSITION_FOLLOWING))) continue;
        const text = element.textContent.trim().replace(/\\s+/g, " ").replace(/[.。]$/, "").toLowerCase();
        if (Object.hasOwn(postNotices, text) && visible(element)) return postNotices[text];
    }
    return null;
}"""


def bookmark_buttons(article):
    return article.locator(REMOVE_BOOKMARK), article.locator(ADD_BOOKMARK)


def open_post_for_verification(page, tweet_id, username):
    def navigate(path):
        return page.goto(
            f"https://x.com{path}", wait_until="domcontentloaded", timeout=CHECK_TIMEOUT,
        )

    if re.fullmatch(r"[A-Za-z0-9_]{1,15}", username or ""):
        response = navigate(f"/{username}/status/{tweet_id}")
        if response is not None and response.ok:
            return response

    return navigate(f"/i/status/{tweet_id}")


def check_bookmark_state(page, tweet_id, username, account):
    response = open_post_for_verification(page, tweet_id, username)
    if response is None or (not response.ok and response.status not in {403, 404, 410}):
        return None
    state = page.wait_for_function(
        READ_BOOKMARK_STATE,
        arg={
            "tweetId": tweet_id, "remove": READ_REMOVE_BOOKMARK, "add": READ_ADD_BOOKMARK,
            "postNotices": POST_NOTICE_STATES, "allowBookmarkState": response.ok,
        },
        timeout=CHECK_TIMEOUT,
    ).json_value()
    actual = current_x_account(page)
    if actual is None:
        return None
    if actual != account:
        raise XWebError("核对期间 X 账号已切换。")
    if state in POST_UNAVAILABLE_STATES:
        return state
    return {"bookmarked": True, "unbookmarked": False}.get(state)


def verify_bookmark_states(candidates, account, *, cdp_url=None):
    """Read each missing bookmark without clicking any X controls."""
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.connect_over_cdp(
                cdp_url or os.getenv("X_BOOKMARK_CDP_URL", CDP_URL), timeout=CHECK_TIMEOUT,
            )
            if not browser.contexts:
                raise XWebError("Chrome 中没有可用的浏览器会话。")
            page = browser.contexts[0].new_page()
            try:
                for tweet_id, username in candidates.items():
                    try:
                        state = check_bookmark_state(page, tweet_id, username, account)
                    except PlaywrightError:
                        if page.is_closed():
                            raise
                        state = None
                    yield tweet_id, state
            finally:
                if not page.is_closed():
                    page.close()
    except PlaywrightError as exc:
        raise XWebError("Chrome 会话中断，未核实的收藏已保留。") from exc


def delete_bookmark(tweet_id, *, check_only=False):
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

    click_attempted = False
    browser = None
    page = None

    try:
        with sync_playwright() as p:
            address = os.getenv("X_BOOKMARK_CDP_URL", CDP_URL)
            print(f"[Chrome] Connecting to {address}")

            browser = p.chromium.connect_over_cdp(
                address,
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

            remove_button, add_button = bookmark_buttons(article)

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

            if check_only:
                return False

            print("[Chrome] Clicking remove bookmark once.")

            click_attempted = True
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

    except Exception as exc:
        if click_attempted:
            raise XResultUnknown("取消收藏结果待核对。再次提交将先读取 X 状态。") from exc
        if isinstance(exc, XWebError):
            raise
        if isinstance(exc, PlaywrightTimeoutError):
            raise XWebError("Chrome 页面操作超时。") from exc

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

