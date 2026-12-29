from functools import lru_cache
from ipaddress import IPv4Address, IPv4Interface, IPv6Address, IPv6Interface, ip_address, ip_network
import json
import re
import secrets
import subprocess
from time import monotonic
from urllib.parse import urlsplit

from flask import Response, request

from ui_language import tr


LAN_USERNAME = "xbookmarks"
TAILSCALE_V4 = ip_network("100.64.0.0/10")
TAILSCALE_V6 = ip_network("fd7a:115c:a1e0::/48")
TAILSCALE_COMMANDS = (
    "/usr/local/bin/tailscale",
    "/Applications/Tailscale.app/Contents/MacOS/Tailscale",
    "/opt/homebrew/bin/tailscale",
)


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


def is_tailscale_address(address):
    return address in TAILSCALE_V4 or address in TAILSCALE_V6


def parse_tailscale_addresses(info):
    addresses = []
    for match in re.finditer(r"(?m)^\s*inet (\d+(?:\.\d+){3})\b", info):
        address = IPv4Address(match[1])
        if address in TAILSCALE_V4:
            addresses.append(address)
    for match in re.finditer(r"(?m)^\s*inet6 (fd7a:115c:a1e0:[0-9a-fA-F:]+)", info):
        address = IPv6Address(match[1].split("%", 1)[0])
        if address in TAILSCALE_V6:
            addresses.append(address)
    return tuple(dict.fromkeys(addresses))


def tailscale_cli_names():
    for command in TAILSCALE_COMMANDS:
        try:
            payload = json.loads(subprocess.run(
                [command, "status", "--json"],
                capture_output=True, text=True, check=True, timeout=2,
            ).stdout)
        except (OSError, ValueError, subprocess.SubprocessError, json.JSONDecodeError):
            continue
        self_info = payload.get("Self") or {}
        names = []
        dns_name = (self_info.get("DNSName") or "").rstrip(".").lower()
        host_name = (self_info.get("HostName") or "").strip().lower()
        if dns_name:
            names.append(dns_name)
        if host_name and " " not in host_name:
            names.append(host_name)
        return tuple(dict.fromkeys(names))
    return ()


@lru_cache(maxsize=1)
def tailscale_interface(_time_bucket):
    try:
        info = subprocess.run(
            ["/sbin/ifconfig"],
            capture_output=True, text=True, check=True, timeout=2,
        ).stdout
        addresses = parse_tailscale_addresses(info)
        if not addresses:
            return None
        return {"addresses": addresses, "names": tailscale_cli_names()}
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def current_tailscale():
    return tailscale_interface(int(monotonic() // 5))


def is_local_request():
    try:
        address = ip_address(request.remote_addr or "")
        return address.is_loopback
    except ValueError:
        return False


def lan_details(password, password_required, tailscale_password_required):
    if not password or not is_local_request():
        return None
    interface = current_wifi()
    tailscale = current_tailscale()
    port = request.environ["SERVER_PORT"]
    tailscale_urls = []
    if tailscale:
        for address in tailscale["addresses"]:
            if address.version == 4:
                tailscale_urls.append(f"http://{address}:{port}/")
        for name in tailscale["names"]:
            if "." in name:
                tailscale_urls.append(f"http://{name}:{port}/")
    return {
        "url": f"http://{interface.ip}:{port}/" if interface else None,
        "tailscale_urls": tuple(dict.fromkeys(tailscale_urls)),
        "username": LAN_USERNAME,
        "password": password,
        "password_required": password_required(),
        "tailscale_password_required": tailscale_password_required(),
    }


def request_origin():
    origin = request.headers.get("Origin")
    if origin:
        return origin
    try:
        referrer = urlsplit(request.referrer or "")
        if referrer.scheme and referrer.netloc:
            return f"{referrer.scheme}://{referrer.netloc}"
    except ValueError:
        return None
    return None


def authorized(password):
    auth = request.authorization
    return (
        auth and auth.type == "basic"
        and secrets.compare_digest((auth.username or "").encode(), LAN_USERNAME.encode())
        and secrets.compare_digest((auth.password or "").encode(), password.encode())
    )


def password_challenge():
    return Response(
        tr("请使用 Mac 管理器首页里的手机访问账号和密码。"), 401,
        headers={"WWW-Authenticate": 'Basic realm="X Bookmark Manager", charset="UTF-8"'},
    )


def install_lan_access(app, password, password_required, tailscale_password_required):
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

        wifi = current_wifi() if password else None
        tailscale = current_tailscale() if password else None
        wifi_ok = bool(wifi and host == str(wifi.ip) and client in wifi.network)
        tailscale_hosts = set()
        if tailscale:
            tailscale_hosts.update(str(address) for address in tailscale["addresses"])
            tailscale_hosts.update(tailscale["names"])
        tailscale_ok = bool(
            tailscale and is_tailscale_address(client) and host in tailscale_hosts
        )
        if not wifi_ok and not tailscale_ok:
            return Response(tr("请通过 Mac 当前的 Wi-Fi 或 Tailscale 地址访问。"), 403)

        needs_password = (
            tailscale_password_required() if tailscale_ok else password_required()
        )
        if needs_password:
            if not authorized(password):
                return password_challenge()

        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if request_origin() != request.host_url.rstrip("/"):
                return Response(tr("请从手机上的管理器页面提交操作。"), 403)
        return None

    @app.after_request
    def prevent_shared_caching(response):
        if password:
            response.cache_control.no_store = True
        return response
