from contextlib import suppress
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import monotonic
from urllib.parse import urlsplit

import requests

import database


IMAGE_SUFFIXES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/avif": ".avif",
}
MAX_IMAGE_SIZE = 24 * 1024 * 1024


def media_directory():
    return database.DB_PATH.parent / "bookmark_media"


def media_key(url):
    if not isinstance(url, str) or not url:
        return None
    try:
        address = urlsplit(url)
        if (address.scheme != "https" or address.hostname != "pbs.twimg.com"
                or address.port not in (None, 443) or address.username or address.password):
            return None
    except ValueError:
        return None
    return sha256(url.encode()).hexdigest()


def cached_image_name(url):
    key = media_key(url)
    if key is not None:
        directory = media_directory()
        for suffix in IMAGE_SUFFIXES.values():
            path = directory / (key + suffix)
            if path.is_file():
                return path.name
    return None


def cache_image(url):
    key = media_key(url)
    if key is None or cached_image_name(url):
        return
    temp_path = None
    try:
        deadline = monotonic() + 15
        with requests.get(url, stream=True, allow_redirects=False, timeout=(4, 5)) as response:
            mime = response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            suffix = IMAGE_SUFFIXES.get(mime)
            if response.status_code != 200 or suffix is None:
                return
            directory = media_directory()
            directory.mkdir(mode=0o700, exist_ok=True)
            with NamedTemporaryFile(dir=directory, prefix=".image-", delete=False) as output:
                temp_path = Path(output.name)
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    if output.tell() + len(chunk) > MAX_IMAGE_SIZE or monotonic() > deadline:
                        return
                    output.write(chunk)
                if not output.tell():
                    return
            temp_path.replace(directory / (key + suffix))
    except (OSError, requests.RequestException):
        # Keep the original image URL available when the cache cannot be filled.
        return
    finally:
        if temp_path is not None:
            with suppress(OSError):
                temp_path.unlink(missing_ok=True)
