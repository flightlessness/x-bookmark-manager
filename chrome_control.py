from contextlib import ExitStack, suppress
import os
import re
import time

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
# Keep a small window of background tabs. Opening every selected post at once can stall Chrome.
UNBOOKMARK_CONCURRENCY = 8

NAVIGATION_TIMEOUT = 60000
STATE_TIMEOUT = 25000
CHECK_TIMEOUT = 15000
STABLE_READS = 3
STABLE_GAP_MS = 150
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
    "This post was deleted by its author",
    "此帖子已被作者删除",
    "这条帖子已被帖子作者删除",
    "此帖子已被帖子作者删除",
    "此帖子已被删除",
    "此帖已被作者删除",
    "这条帖子已被作者删除",
    "這則貼文已被作者刪除",
    "這則貼文已遭作者刪除",
    "Hmm...this page doesn't exist. Try searching for something else",
    "Hmm...this page doesn’t exist. Try searching for something else",
    "Page not found",
)
POST_NOTICE_STATES = {
    **dict.fromkeys(DELETED_POST_NOTICES, POST_DELETED),
    **dict.fromkeys((
        "This post is from a suspended account",
        "This tweet is from a suspended account",
        "此帖子来自已被冻结的账号",
        "此帖子来自已被封禁的账号",
        "这条帖子来自已被冻结的账号",
        "此帖子来自已被冻结的帐户",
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


def _page_for_target(context, target_id, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for page in getattr(context, "pages", []) or []:
            try:
                session = context.new_cdp_session(page)
                try:
                    info = session.send("Target.getTargetInfo")
                finally:
                    session.detach()
            except PlaywrightError:
                continue
            if info.get("targetInfo", {}).get("targetId") == target_id:
                return page
        time.sleep(0.05)
    return None


def open_work_page(browser, context):
    """Open a working tab without switching away from the manager window."""
    create_session = getattr(browser, "new_browser_cdp_session", None)
    if create_session is None:
        return context.new_page()
    session = None
    try:
        session = create_session()
        for params in (
            {"url": "about:blank", "background": True},
            {"url": "about:blank", "newWindow": True, "background": True},
        ):
            try:
                created = session.send("Target.createTarget", params)
            except PlaywrightError:
                continue
            page = _page_for_target(context, created.get("targetId"))
            if page is not None:
                return page
    except (PlaywrightError, AttributeError, TypeError):
        pass
    finally:
        if session is not None:
            with suppress(PlaywrightError, AttributeError):
                session.detach()
    return context.new_page()


STATUS_PATH = """(pathname, tweetId) => {
    const marker = "/status/" + tweetId;
    let from = 0;
    while (true) {
        const index = pathname.indexOf(marker, from);
        if (index < 0) return false;
        const end = index + marker.length;
        if (end === pathname.length || pathname[end] === "/") return true;
        from = index + 1;
    }
}"""
READ_BOOKMARK_STATE = """({tweetId, remove, add, postNotices, allowBookmarkState}) => {
    const ownsStatus = """ + STATUS_PATH + """;
    if (!["x.com", "www.x.com"].includes(location.hostname) || !ownsStatus(location.pathname, tweetId)) return null;
    const posts = new Set([...document.querySelectorAll("article a[href]")]
        .filter(link => ownsStatus(link.pathname, tweetId))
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
    // Missing posts currently render outside primaryColumn, on the generic main page.
    const column = document.querySelector('main [data-testid="primaryColumn"]')
        || document.querySelector("main");
    if (!column) return null;
    const cell = '[data-testid="cellInnerDiv"]';
    const firstCell = column.querySelector(cell);
    const articles = [...column.querySelectorAll("article")];
    const topLevelArticles = articles.filter(article => !article.parentElement?.closest("article"));
    const firstArticle = topLevelArticles[0] || null;
    const statusIds = article => [...article.querySelectorAll("a[href]")]
        .map(link => (link.pathname.match(/\\/status\\/(\\d+)(?:\\/|$)/) || [])[1])
        .filter(Boolean);
    const noticeKey = value => value.trim().replace(/\\s+/g, " ")
        .replace(/[\\u2018\\u2019]/g, "'")
        .replace(/\\s*(?:learn more|了解更多|詳しくはこちら|詳細を見る|詳細はこちら)\\s*$/i, "")
        .replace(/[.。]$/, "").toLowerCase();
    const tombstoneArticle = article => !statusIds(article).length
        && Object.hasOwn(postNotices, noticeKey(article.innerText));
    // Nested quote cards are not the requested post. Ancestors in a thread keep
    // their own status links, so a later top-level tombstone can still match.
    const focalTombstone = article => tombstoneArticle(article)
        && topLevelArticles.includes(article)
        && topLevelArticles.slice(0, topLevelArticles.indexOf(article)).every(previous => statusIds(previous).length);
    for (const element of column.querySelectorAll("span, div, h1")) {
        if (element.children.length || element.closest("aside, nav, a, button, [role=button]")) continue;
        const ownerArticle = element.closest("article");
        if (ownerArticle) {
            if (!focalTombstone(ownerArticle)) continue;
        } else if ((element.closest(cell) && element.closest(cell) !== firstCell)
            || (firstArticle && !(element.compareDocumentPosition(firstArticle) & Node.DOCUMENT_POSITION_FOLLOWING))) {
            continue;
        }
        const text = noticeKey(element.textContent);
        if (Object.hasOwn(postNotices, text) && visible(element)) return postNotices[text];
    }
    return null;
}"""


def owned_visible_buttons(article, selector):
    """Visible controls that belong to this article, ignoring hidden clones and quoted posts."""
    found = []
    locator = article.locator(selector)
    owner = article.element_handle(timeout=CHECK_TIMEOUT)
    if owner is None:
        return found
    for index in range(locator.count()):
        handle = locator.nth(index).element_handle(timeout=CHECK_TIMEOUT)
        if (
            handle
            and handle.is_visible()
            and handle.evaluate(
                "(button, article) => button.closest('article') === article",
                owner,
            )
        ):
            found.append(handle)
    return found


TARGET_POST_ARTICLE = """(article, id) => {
    const ownsStatus = """ + STATUS_PATH + """;
    const visible = element => {
        const rect = element.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0
            && getComputedStyle(element).visibility === "visible";
    };
    return visible(article)
        && !article.parentElement?.closest("article")
        && [...article.querySelectorAll("a[href]")].some(link =>
            link.closest("article") === article && link.origin === location.origin
            && ownsStatus(link.pathname, id));
}"""


def resolve_target_article(page, tweet_id):
    """Return the single visible article for this status, skipping zero-size hydration clones."""
    articles = page.locator("article").filter(
        has=page.locator(f'a[href*="/status/{tweet_id}"]')
    )
    matches = []
    for index in range(articles.count()):
        article = articles.nth(index)
        handle = article.element_handle(timeout=CHECK_TIMEOUT)
        if handle and handle.evaluate(TARGET_POST_ARTICLE, tweet_id):
            matches.append(article)
    return matches[0] if len(matches) == 1 else None


def confirmed_control(article, tweet_id):
    """Return a single visible control belonging to the target post, never a quoted post."""
    remove = owned_visible_buttons(article, REMOVE_BOOKMARK)
    add = owned_visible_buttons(article, ADD_BOOKMARK)
    states = (len(remove), len(add))
    if states in ((1, 0), (0, 1)):
        bookmarked = states == (1, 0)
        # Pin the exact button. If the timeline re-renders, a detached handle
        # fails safely instead of resolving the locator to a different post.
        control = (remove if bookmarked else add)[0]
        if control.is_visible() and control.evaluate("""(button, id) => {
            const ownsStatus = """ + STATUS_PATH + """;
            const post = button.closest("article");
            return ["x.com", "www.x.com"].includes(location.hostname)
                && ownsStatus(location.pathname, id)
                && post && [...post.querySelectorAll("a[href]")].some(link =>
                    link.closest("article") === post && link.origin === location.origin
                    && ownsStatus(link.pathname, id));
        }""", tweet_id):
            return bookmarked, control
    raise XWebError("无法识别收藏按钮状态，已停止操作。")


def bookmark_state_query(tweet_id, *, allow_bookmark_state=True):
    return {
        "tweetId": tweet_id, "remove": READ_REMOVE_BOOKMARK, "add": READ_ADD_BOOKMARK,
        "postNotices": POST_NOTICE_STATES, "allowBookmarkState": allow_bookmark_state,
    }


def read_bookmark_state(page, tweet_id, *, allow_bookmark_state=True):
    return page.evaluate(READ_BOOKMARK_STATE, bookmark_state_query(
        tweet_id, allow_bookmark_state=allow_bookmark_state,
    ))


def wait_for_stable_bookmark_state(page, tweet_id, timeout, *, allow_bookmark_state=True):
    """Keep reading until the same bookmark or notice state repeats."""
    deadline = time.monotonic() + timeout / 1000
    stable = None
    matches = 0
    while True:
        try:
            state = read_bookmark_state(page, tweet_id, allow_bookmark_state=allow_bookmark_state)
        except PlaywrightError:
            state = None
        if state and state == stable:
            matches += 1
            if matches >= STABLE_READS:
                return state
        else:
            stable = state or None
            matches = 1 if state else 0
        if time.monotonic() >= deadline:
            raise PlaywrightTimeoutError("Bookmark state did not stabilize.")
        page.wait_for_timeout(STABLE_GAP_MS)


def reveal_bookmark_control(control):
    """Bring the target bookmark button into the viewport before reading or clicking."""
    control.scroll_into_view_if_needed(timeout=5000)
    control.evaluate(
        "button => button.scrollIntoView({block: 'center', inline: 'nearest'})"
    )


def wait_for_confirmed_control(page, tweet_id, timeout):
    deadline = time.monotonic() + timeout / 1000
    last_error = None
    while True:
        article = resolve_target_article(page, tweet_id)
        if article is not None:
            try:
                bookmarked, control = confirmed_control(article, tweet_id)
                reveal_bookmark_control(control)
                return article, bookmarked, control
            except (XWebError, PlaywrightError) as exc:
                last_error = exc
        if time.monotonic() >= deadline:
            if isinstance(last_error, XWebError):
                raise last_error
            raise XWebError("无法定位目标帖子，可能尚未加载或 X 页面发生变化。")
        page.wait_for_timeout(100)


def confirm_bookmark_removed(page, tweet_id, timeout):
    """Accept removal only after the visible control and reader both stay unbookmarked."""
    deadline = time.monotonic() + timeout / 1000
    matches = 0
    while True:
        removed = False
        try:
            article = resolve_target_article(page, tweet_id)
            if article is not None:
                bookmarked, control = confirmed_control(article, tweet_id)
                reveal_bookmark_control(control)
                removed = (not bookmarked) and read_bookmark_state(page, tweet_id) == "unbookmarked"
        except (XWebError, PlaywrightError):
            removed = False
        matches = matches + 1 if removed else 0
        if matches >= STABLE_READS:
            return True
        if time.monotonic() >= deadline:
            return False
        page.wait_for_timeout(STABLE_GAP_MS)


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
    state = wait_for_stable_bookmark_state(
        page, tweet_id, CHECK_TIMEOUT, allow_bookmark_state=response.ok,
    )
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
            page = open_work_page(browser, browser.contexts[0])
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


def delete_bookmark(tweet_id, *, check_only=False, expected_account=None):
    """
    Remove one X bookmark through the user's logged-in Chrome.

    True confirms absence, False means still bookmarked on a read-only check.
    A specific tombstone reason permits local archival only.

    Never retries automatically.
    """

    tweet_id = str(tweet_id).strip()

    if not tweet_id.isdigit():
        raise XWebError("Tweet ID 格式不正确。")

    tweet_url = f"https://x.com/i/web/status/{tweet_id}"

    click_attempted = False
    try:
        with sync_playwright() as p, ExitStack() as tabs:
            address = os.getenv("X_BOOKMARK_CDP_URL", CDP_URL)

            browser = p.chromium.connect_over_cdp(
                address,
                timeout=10000
            )

            if not browser.contexts:
                raise XWebError("Chrome 中没有可用的浏览器会话。")

            context = browser.contexts[0]
            page = open_work_page(browser, context)

            # Release this temporary tab while Playwright is still connected.
            @tabs.callback
            def close_post():
                with suppress(PlaywrightError):
                    if not page.is_closed():
                        page.close()

            response = page.goto(
                tweet_url,
                wait_until="domcontentloaded",
                timeout=NAVIGATION_TIMEOUT
            )

            if response is None:
                raise XWebError("无法核对 X 页面，请检查网络和专用 Chrome 的登录状态。")
            if response.status >= 400 and response.status not in {404, 410}:
                raise XWebError(
                    f"X 页面加载失败，HTTP {response.status}。"
                )

            current_url = page.url.lower()

            if (
                "/login" in current_url
                or "/i/flow/login" in current_url
            ):
                raise XWebError(
                    "Chrome 当前没有有效的 X 登录会话，请手动登录。"
                )

            # Wait until the requested post keeps the same bookmark or notice state.
            state = wait_for_stable_bookmark_state(
                page, tweet_id, STATE_TIMEOUT, allow_bookmark_state=response.status < 400,
            )
            if state in {POST_DELETED, POST_SUSPENDED, POST_UNAVAILABLE}:
                if expected_account and current_x_account(page) != expected_account:
                    raise XWebError("无法确认当前 X 账号与收藏所属账号一致，操作已停止。")
                return state
            if response.status >= 400:
                raise XWebError("无法确认原帖状态，已保留本地收藏。")

            def verify_owner():
                if expected_account and current_x_account(page) != expected_account:
                    raise XWebError("无法确认当前 X 账号与收藏所属账号一致，操作已停止。")

            verify_owner()
            article, bookmarked, control = wait_for_confirmed_control(
                page, tweet_id, STATE_TIMEOUT
            )
            if not bookmarked:
                verify_owner()
                return True
            if check_only:
                return False

            verify_owner()
            article, bookmarked, control = wait_for_confirmed_control(
                page, tweet_id, STATE_TIMEOUT
            )
            if not bookmarked:
                verify_owner()
                return True
            reveal_bookmark_control(control)
            click_attempted = True
            control.click(timeout=10000)
            if not confirm_bookmark_removed(page, tweet_id, STATE_TIMEOUT):
                raise XWebError(
                    "点击后未能确认取消收藏成功。"
                    "请手动检查 X 页面，不要直接重复操作。"
                )

            verify_owner()
            print("[Chrome] Bookmark removal confirmed.")
            return True

    except Exception as exc:
        if click_attempted:
            raise XResultUnknown("取消收藏结果待核对。再次提交将先读取 X 状态。") from exc
        if isinstance(exc, XWebError):
            raise
        if isinstance(exc, PlaywrightTimeoutError):
            raise XWebError("Chrome 页面操作超时。") from exc

        raise XWebError("无法核对 X 页面，请检查网络和专用 Chrome 的登录状态。") from exc


READ_POST_DETAILS = """(tweetId) => {
    const textOf = element => (element && (element.innerText || element.textContent) || "").replace(/\\s+/g, " ").trim();
    const articles = [...document.querySelectorAll("article")].filter(article => !article.parentElement?.closest("article"));
    const target = articles.find(article => [...article.querySelectorAll("a[href]")].some(link =>
        (link.pathname || "").includes("/status/" + tweetId))) || null;
    if (!target) return null;
    const userName = target.querySelector('[data-testid="User-Name"]');
    const tweetText = target.querySelector('[data-testid="tweetText"]');
    const userLinks = [...target.querySelectorAll("a[href]")].map(link => link.getAttribute("href") || "")
        .filter(href => /^\\/[A-Za-z0-9_]{1,15}\\/?$/.test(href));
    const avatar = target.querySelector('img[src*="profile_images"]');
    const photo = target.querySelector('[data-testid="tweetPhoto"] img, img[src*="pbs.twimg.com/media"]');
    const video = target.querySelector("video");
    const nameText = textOf(userName);
    const username = userLinks[0] ? userLinks[0].replaceAll("/", "") : "";
    return {
        text: textOf(tweetText),
        author_name: nameText.split("\\n")[0] || nameText.split("@")[0].trim(),
        author_username: username,
        author_avatar: avatar ? avatar.src : "",
        thumbnail_url: (photo && photo.src) || (video && (video.poster || "")) || "",
        media_type: video ? "video" : (photo ? "photo" : ""),
        url: username ? ("https://x.com/" + username + "/status/" + tweetId) : location.href,
    };
}"""


def _walk_logged_in_tweet(obj, tweet_id, found):
    if isinstance(obj, dict):
        rest_id = str(obj.get("rest_id") or "")
        typename = obj.get("__typename")
        legacy = obj.get("legacy") if isinstance(obj.get("legacy"), dict) else None
        if rest_id == tweet_id and typename in {"TweetUnavailable", "TweetTombstone"}:
            reason = str(obj.get("reason") or "").lower()
            if "delet" in reason:
                found["availability"] = POST_DELETED
            elif "suspend" in reason:
                found["availability"] = POST_SUSPENDED
            else:
                found.setdefault("availability", POST_UNAVAILABLE)
        if rest_id == tweet_id and isinstance(legacy, dict) and (
            "full_text" in legacy or "created_at" in legacy
        ):
            note = (((obj.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {})
            text = ""
            if isinstance(note, dict):
                text = str(note.get("text") or "")
            text = text or str(legacy.get("full_text") or "")
            media = ((legacy.get("extended_entities") or {}).get("media")
                     or (legacy.get("entities") or {}).get("media") or [])
            first = media[0] if media and isinstance(media[0], dict) else {}
            media_type = ""
            if any(isinstance(entry, dict) and entry.get("type") in {"video", "animated_gif", "gif"} for entry in media):
                media_type = "video"
            elif media:
                media_type = "photo"
            core = obj.get("core") if isinstance(obj.get("core"), dict) else {}
            user = ((core.get("user_results") or {}).get("result")
                    if isinstance(core.get("user_results"), dict) else None)
            author = {}
            if isinstance(user, dict):
                user_legacy = user.get("legacy") if isinstance(user.get("legacy"), dict) else {}
                user_core = user.get("core") if isinstance(user.get("core"), dict) else {}
                avatar = user.get("avatar") if isinstance(user.get("avatar"), dict) else {}
                author = {
                    "author_id": str(user.get("rest_id") or user_legacy.get("id_str") or ""),
                    "author_name": str(user_legacy.get("name") or user_core.get("name") or ""),
                    "author_username": str(user_legacy.get("screen_name") or user_core.get("screen_name") or ""),
                    "author_avatar": str(avatar.get("image_url") or user_legacy.get("profile_image_url_https") or ""),
                }
            username = author.get("author_username") or ""
            found.update({
                "availability": "ok",
                "text": text,
                "created_at": str(legacy.get("created_at") or ""),
                "thumbnail_url": str(first.get("media_url_https") or first.get("media_url") or ""),
                "media_type": media_type,
                "url": f"https://x.com/{username}/status/{tweet_id}" if username else "",
                **author,
            })
        for value in obj.values():
            _walk_logged_in_tweet(value, tweet_id, found)
    elif isinstance(obj, list):
        for value in obj:
            _walk_logged_in_tweet(value, tweet_id, found)


def extract_logged_in_tweet(payload, tweet_id):
    found = {}
    _walk_logged_in_tweet(payload, str(tweet_id), found)
    return found


class ChromePostReader:
    """Read one bookmarked post through the logged-in dedicated Chrome session."""

    def __init__(self, cdp_url=None):
        self.cdp_url = cdp_url or os.getenv("X_BOOKMARK_CDP_URL", CDP_URL)
        self.playwright = None
        self.browser = None
        self.page = None
        self.payloads = {}
        self.current_id = None

    def open(self):
        self.playwright = sync_playwright().start()
        try:
            self.browser = self.playwright.chromium.connect_over_cdp(self.cdp_url, timeout=CHECK_TIMEOUT)
            if not self.browser.contexts:
                raise XWebError("Chrome 中没有可用的浏览器会话。")
            self.page = open_work_page(self.browser, self.browser.contexts[0])
            self.page.on("response", self._capture_graphql)
        except Exception:
            self.close()
            raise
        return self

    def close(self):
        if self.page is not None and not self.page.is_closed():
            with suppress(PlaywrightError):
                self.page.close()
        self.page = None
        if self.playwright is not None:
            with suppress(Exception):
                self.playwright.stop()
        self.playwright = None
        self.browser = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *_exc):
        self.close()

    def _capture_graphql(self, response):
        tweet_id = self.current_id
        if not tweet_id or "graphql" not in (response.url or ""):
            return
        try:
            payload = response.json()
        except Exception:
            return
        found = extract_logged_in_tweet(payload, tweet_id)
        if found:
            current = self.payloads.setdefault(tweet_id, {})
            if found.get("availability") == "ok" or "availability" not in current:
                current.update(found)

    def read(self, tweet_id, *, expected_account=None):
        tweet_id = str(tweet_id).strip()
        if not tweet_id.isdigit():
            raise XWebError("Tweet ID 格式不正确。")
        if self.page is None or self.page.is_closed():
            raise XWebError("专用 Chrome 未连接，无法补全私密或受限帖子。")

        self.current_id = tweet_id
        self.payloads[tweet_id] = {}
        response = self.page.goto(
            f"https://x.com/i/web/status/{tweet_id}",
            wait_until="domcontentloaded",
            timeout=NAVIGATION_TIMEOUT,
        )
        if response is None:
            raise XWebError("无法核对 X 页面，请检查网络和专用 Chrome 的登录状态。")
        current_url = self.page.url.lower()
        if "/login" in current_url or "/i/flow/login" in current_url:
            raise XWebError("Chrome 当前没有有效的 X 登录会话，请手动登录。")

        deadline = time.monotonic() + (STATE_TIMEOUT / 1000)
        details = {}
        notice = None
        while time.monotonic() < deadline:
            details = dict(self.payloads.get(tweet_id) or {})
            try:
                notice = read_bookmark_state(self.page, tweet_id, allow_bookmark_state=True)
            except PlaywrightError:
                notice = None
            if details.get("availability") == "ok" or notice in POST_UNAVAILABLE_STATES:
                break
            self.page.wait_for_timeout(350)

        account = current_x_account(self.page)
        if account is None:
            self.page.wait_for_timeout(1500)
            account = current_x_account(self.page)
        if expected_account and account and account != expected_account:
            raise XWebError("无法确认当前 X 账号与收藏所属账号一致，操作已停止。")
        if account is None:
            raise XWebError("Chrome 当前没有有效的 X 登录会话，请手动登录。")

        if notice in {POST_DELETED, POST_SUSPENDED}:
            return {"availability": notice}
        if details.get("availability") in {POST_DELETED, POST_SUSPENDED}:
            return {"availability": details["availability"]}
        if details.get("availability") == "ok" and (
            details.get("author_name") or details.get("author_username") or details.get("text")
        ):
            return details

        try:
            dom = self.page.evaluate(READ_POST_DETAILS, tweet_id)
        except PlaywrightError:
            dom = None
        if isinstance(dom, dict) and (dom.get("author_name") or dom.get("author_username") or dom.get("text")):
            username = str(dom.get("author_username") or "")
            return {
                "availability": "ok",
                "text": str(dom.get("text") or ""),
                "author_id": "",
                "author_name": str(dom.get("author_name") or ""),
                "author_username": username,
                "author_avatar": str(dom.get("author_avatar") or ""),
                "created_at": "",
                "url": str(dom.get("url") or (f"https://x.com/{username}/status/{tweet_id}" if username else "")),
                "thumbnail_url": str(dom.get("thumbnail_url") or ""),
                "media_type": str(dom.get("media_type") or ""),
            }
        if notice == POST_UNAVAILABLE or details.get("availability") == POST_UNAVAILABLE:
            return {"availability": POST_UNAVAILABLE}
        raise XWebError("专用 Chrome 未能读取原帖详情。")
