from functools import lru_cache
from ipaddress import IPv4Address, IPv4Interface, ip_address
import re
import secrets
import subprocess
from time import monotonic
from urllib.parse import urlsplit

from flask import Response, request

from ui_language import tr


LAN_USERNAME = "xbookmarks"


@lru_cache(maxsize=1)
def wifi_interface(_time_bucket):
    try:
        hardware_ports = subprocess.run(
            ["/usr/sbin/networksetup", "-listallhardwareports"],
            capture_output=True, text=True, check=True, timeout=2,
        ).stdout
        device = re.search(r"(?m)^Hardware Port: (?:Wi-Fi|AirPort)\s*\nDevice: (en\d+)\b", hardware_ports)
        if not device:
            return None
        info = subprocess.run(
            ["/sbin/ifconfig", device[1]],
            capture_output=True, text=True, check=True, timeout=2,
        ).stdout
        if not re.search(r"(?m)^\s*status: active\s*$", info):
            return None
        match = re.search(r"(?m)^\s*inet (\d+(?:\.\d+){3}) netmask (0x[0-9a-fA-F]+)\b", info)
        if match:
            interface = IPv4Interface(f"{match[1]}/{IPv4Address(int(match[2], 16))}")
            if interface.ip.is_private and not interface.ip.is_link_local:
                return interface
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def current_wifi():
    return wifi_interface(int(monotonic() // 5))


def is_local_request():
    try:
        address = ip_address(request.remote_addr or "")
        return address.is_loopback
    except ValueError:
        return False


def lan_details(password, password_required):
    if not password or not is_local_request():
        return None
    interface = current_wifi()
    return {
        "url": f"http://{interface.ip}:{request.environ['SERVER_PORT']}/" if interface else None,
        "username": LAN_USERNAME,
        "password": password,
        "password_required": password_required(),
    }


def install_lan_access(app, password, password_required):
    @app.before_request
    def authenticate():
        try:
            host = urlsplit(request.host_url).hostname
            client = ip_address(request.remote_addr or "")
        except ValueError:
            return Response(tr("无效的访问地址。"), 400)

        if client.is_loopback:
            if host in {"localhost", "127.0.0.1", "::1"}:
                return None
            return Response(tr("请使用管理器的本机地址。"), 403)

        interface = current_wifi() if password else None
        if not interface or host != str(interface.ip) or client not in interface.network:
            return Response(tr("请通过 Mac 当前的 Wi-Fi 地址从同一局域网访问。"), 403)

        if password_required():
            auth = request.authorization
            if (
                not auth or auth.type != "basic"
                or not secrets.compare_digest((auth.username or "").encode(), LAN_USERNAME.encode())
                or not secrets.compare_digest((auth.password or "").encode(), password.encode())
            ):
                return Response(
                    tr("请使用 Mac 管理器首页里的手机访问账号和密码。"), 401,
                    headers={"WWW-Authenticate": 'Basic realm="X Bookmark Manager", charset="UTF-8"'},
                )

        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("Origin")
            if not origin:
                try:
                    referrer = urlsplit(request.referrer or "")
                    origin = f"{referrer.scheme}://{referrer.netloc}"
                except ValueError:
                    origin = None
            if origin != request.host_url.rstrip("/"):
                return Response(tr("请从手机上的管理器页面提交操作。"), 403)
        return None

    @app.after_request
    def prevent_shared_caching(response):
        if password:
            response.cache_control.no_store = True
        return response
