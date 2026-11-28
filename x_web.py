import os
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

QUERY_ID = os.getenv("X_BOOKMARK_DELETE_QUERY_ID", "").strip()


class XWebError(Exception):
    pass


def get_credentials():
    """Read credentials from the local .env file."""
    credentials = {
        "auth_token": os.getenv("X_AUTH_TOKEN", "").strip(),
        "ct0": os.getenv("X_CT0", "").strip(),
        "bearer_token": os.getenv("X_WEB_BEARER_TOKEN", "").strip(),
        "transaction_id": os.getenv("X_CLIENT_TRANSACTION_ID", "").strip(),
    }

    required_keys = (
        "auth_token",
        "ct0",
        "bearer_token",
    )

    missing = [
        key for key in required_keys
        if not credentials[key]
    ]

    if not QUERY_ID:
        missing.append("X_BOOKMARK_DELETE_QUERY_ID")

    if missing:
        raise XWebError(
            "本地 .env 缺少配置：" + ", ".join(missing)
        )

    return credentials


def build_delete_request(tweet_id):
    """Build a DeleteBookmark request without sending it."""

    if not str(tweet_id).isdigit():
        raise XWebError("Tweet ID 格式不正确。")

    credentials = get_credentials()

    url = (
        f"https://x.com/i/api/graphql/"
        f"{QUERY_ID}/DeleteBookmark"
    )

    headers = {
        "authorization": f"Bearer {credentials['bearer_token']}",
        "content-type": "application/json",
        "x-csrf-token": credentials["ct0"],
        "x-twitter-active-user": "yes",
        "x-twitter-auth-type": "OAuth2Session",
        "origin": "https://x.com",
        "referer": "https://x.com/",
        "cookie": (
            f"auth_token={credentials['auth_token']}; "
            f"ct0={credentials['ct0']}"
        ),
    }

    if credentials["transaction_id"]:
        headers["x-client-transaction-id"] = credentials["transaction_id"]

    payload = {
        "variables": {
            "tweet_id": str(tweet_id)
        },
        "queryId": QUERY_ID,
    }

    return url, headers, payload


def check_delete_response(data):
    """Only accept X's explicit success marker."""

    if not isinstance(data, dict):
        raise XWebError("X 返回的数据格式不正确。")

    result = (
        data.get("data", {})
        .get("tweet_bookmark_delete")
    )

    if result == "Done":
        return True

    errors = data.get("errors", [])

    if errors:
        message = errors[0].get("message", "未知错误")
        raise XWebError(
            f"X 未确认取消收藏：{str(message)[:200]}"
        )

    raise XWebError(
        "X 没有返回预期的删除成功标志。"
    )


def delete_bookmark(tweet_id):
    """
    Send one DeleteBookmark request.

    This function is only called when explicitly invoked.
    It never logs credentials or automatically retries.
    """

    url, headers, payload = build_delete_request(tweet_id)
    credentials = get_credentials()
    credentials = get_credentials()

    try:
        response = requests.post(
            url,
            headers=headers,
            json=payload,
            timeout=20,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise XWebError(
            "连接 X 失败，请检查网络和本地会话状态。"
        )

    if response.status_code in (401, 403):
        raise XWebError(
            f"X 拒绝了请求（HTTP {response.status_code}）。"
            "请检查本地会话是否有效，或接口是否发生变化。"
        )

    if response.status_code == 429:
        raise XWebError(
            "X 暂时限制了请求频率，请停止操作并稍后再试。"
        )

    if 300 <= response.status_code < 400:
        raise XWebError(
            f"X 返回重定向（HTTP {response.status_code}），"
            "本次诊断没有自动跟随重定向。"
        )

    if not response.ok:
        content_type = response.headers.get("Content-Type", "")
        server = response.headers.get("Server", "")
        via = response.headers.get("Via", "")
        cf_ray_present = bool(response.headers.get("CF-Ray"))
        location_present = bool(response.headers.get("Location"))

        body = response.content[:8192].lower()

        if b"<html" in body or b"<!doctype html" in body:
            body_kind = "HTML"
        elif b"cloudflare" in body or b"attention required" in body:
            body_kind = "可能是 Cloudflare 拦截页面"
        elif b'"errors"' in body or b'"data"' in body:
            body_kind = "可能是 JSON"
        elif not body:
            body_kind = "空响应"
        else:
            body_kind = "其他或未知格式"

        raise XWebError(
            f"X 请求失败，HTTP {response.status_code}。"
            f" Content-Type: {content_type[:100]}。"
            f" Server: {server[:80]}。"
            f" Via: {via[:80]}。"
            f" CF-Ray 存在: {cf_ray_present}。"
            f" Location 存在: {location_present}。"
            f" 响应正文长度: {len(response.content)} bytes。"
            f" 正文类型判断: {body_kind}。"
        )

    try:
        data = response.json()
    except ValueError:
        raise XWebError("X 返回的内容不是有效 JSON。")

    return check_delete_response(data)
