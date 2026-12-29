from base64 import b64encode
from ipaddress import IPv4Address, IPv4Interface, IPv6Address
from unittest import TestCase
from unittest.mock import patch

from flask import Flask

from lan_access import install_lan_access, parse_tailscale_addresses


PASSWORD = "lan-secret"
AUTH = {"Authorization": "Basic " + b64encode(f"xbookmarks:{PASSWORD}".encode()).decode()}
WIFI = IPv4Interface("192.168.1.20/24")
TAILSCALE = {
    "addresses": (IPv4Address("100.75.100.26"), IPv6Address("fd7a:115c:a1e0::30:641b")),
    "names": ("macbook.tailnet.ts.net", "macbook"),
}


class LanAccessTests(TestCase):
    def setUp(self):
        self.password_required = True
        self.tailscale_password_required = True
        app = Flask(__name__)
        app.config["TESTING"] = True
        install_lan_access(
            app, PASSWORD, lambda: self.password_required, lambda: self.tailscale_password_required,
        )

        @app.get("/")
        def home():
            return "ok"

        @app.post("/action")
        def action():
            return "saved"

        self.client = app.test_client()
        wifi = patch("lan_access.current_wifi", return_value=WIFI)
        tailscale = patch("lan_access.current_tailscale", return_value=TAILSCALE)
        wifi.start()
        tailscale.start()
        self.addCleanup(wifi.stop)
        self.addCleanup(tailscale.stop)

    def get(self, host, remote, headers=None):
        return self.client.get(
            "/",
            base_url=f"http://{host}",
            environ_base={"REMOTE_ADDR": remote},
            headers=headers or {},
        )

    def test_parse_tailscale_addresses_keeps_cgnat_and_ula(self):
        info = """
utun4: flags=8051
	inet 100.75.100.26 --> 100.75.100.26 netmask 0xffffffff
	inet6 fd7a:115c:a1e0::30:641b prefixlen 48
en0: flags=8863
	inet 192.168.1.20 netmask 0xffffff00
	inet 100.64.1.8 netmask 0xffffffff
"""
        self.assertEqual(
            parse_tailscale_addresses(info),
            (IPv4Address("100.75.100.26"), IPv4Address("100.64.1.8"), IPv6Address("fd7a:115c:a1e0::30:641b")),
        )

    def test_loopback_and_wifi_still_work(self):
        self.assertEqual(self.get("127.0.0.1:8765", "127.0.0.1").status_code, 200)
        denied = self.get("192.168.1.20:8765", "192.168.1.30")
        self.assertEqual(denied.status_code, 401)
        allowed = self.get("192.168.1.20:8765", "192.168.1.30", AUTH)
        self.assertEqual(allowed.status_code, 200)

    def test_tailscale_requires_password_and_matching_host(self):
        denied = self.get("100.75.100.26:8765", "100.94.86.70")
        self.assertEqual(denied.status_code, 401)
        allowed = self.get("100.75.100.26:8765", "100.94.86.70", AUTH)
        self.assertEqual(allowed.status_code, 200)
        named = self.get("macbook.tailnet.ts.net:8765", "100.94.86.70", AUTH)
        self.assertEqual(named.status_code, 200)
        wrong_host = self.get("192.168.1.20:8765", "100.94.86.70", AUTH)
        self.assertEqual(wrong_host.status_code, 403)
        public = self.get("100.75.100.26:8765", "8.8.8.8", AUTH)
        self.assertEqual(public.status_code, 403)

    def test_wifi_password_can_be_disabled_without_changing_tailscale(self):
        self.password_required = False
        self.assertEqual(self.get("192.168.1.20:8765", "192.168.1.30").status_code, 200)
        self.assertEqual(self.get("100.75.100.26:8765", "100.94.86.70").status_code, 401)
        self.assertEqual(self.get("100.75.100.26:8765", "100.94.86.70", AUTH).status_code, 200)

    def test_tailscale_password_can_be_disabled_without_changing_wifi(self):
        self.tailscale_password_required = False
        self.assertEqual(self.get("100.75.100.26:8765", "100.94.86.70").status_code, 200)
        self.assertEqual(self.get("macbook.tailnet.ts.net:8765", "100.94.86.70").status_code, 200)
        self.assertEqual(self.get("192.168.1.20:8765", "192.168.1.30").status_code, 401)
        self.assertEqual(self.get("192.168.1.20:8765", "192.168.1.30", AUTH).status_code, 200)
        self.password_required = False
        self.assertEqual(self.get("192.168.1.20:8765", "192.168.1.30").status_code, 200)
        self.assertEqual(self.get("100.75.100.26:8765", "100.94.86.70").status_code, 200)

    def test_tailscale_post_requires_matching_origin(self):
        blocked = self.client.post(
            "/action",
            base_url="http://100.75.100.26:8765",
            environ_base={"REMOTE_ADDR": "100.94.86.70"},
            headers=AUTH,
        )
        self.assertEqual(blocked.status_code, 403)
        allowed = self.client.post(
            "/action",
            base_url="http://100.75.100.26:8765",
            environ_base={"REMOTE_ADDR": "100.94.86.70"},
            headers={**AUTH, "Origin": "http://100.75.100.26:8765"},
        )
        self.assertEqual(allowed.status_code, 200)
