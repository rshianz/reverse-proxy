"""Unit tests for configuration loading and validation."""

from __future__ import annotations

import copy
import os
import tempfile
import unittest

from reverseproxy.config import ConfigError, load_config, parse_config, parse_duration

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SHIPPED = os.path.join(ROOT, "config", "proxy.yaml")


def base_document() -> dict:
    return {
        "listeners": {
            "http": {"address": "0.0.0.0", "port": 8080},
            "ssh": {"address": "0.0.0.0", "port": 2222},
        },
        "http": {
            "routes": [
                {"domain": "myapp.ir", "path": "/test", "upstream_group": "one"},
            ]
        },
        "upstreams": {
            "one": {
                "policy": "round_robin",
                "servers": [{"address": "frontend1", "port": 80}],
            }
        },
        "ssh": {"destination": {"address": "ssh-server", "port": 22}},
        "rate_limit": {"algorithm": "fixed_window", "requests": 3, "window": "1m"},
        "logging": {"file": "/tmp/proxy-test.log"},
    }


class ConfigTest(unittest.TestCase):
    def test_shipped_configuration_loads(self) -> None:
        cfg = load_config(SHIPPED)
        self.assertEqual(cfg.http_listener.port, 8080)
        self.assertEqual(cfg.ssh_listener.port, 2222)
        self.assertEqual(cfg.rate_limit.requests, 3)
        self.assertEqual(cfg.rate_limit.window_seconds, 60.0)
        self.assertEqual(cfg.rate_limit.algorithm, "fixed_window")
        self.assertEqual(cfg.ssh.destination.address, "ssh-server")
        self.assertEqual(cfg.ssh.destination.port, 22)
        self.assertGreaterEqual(len(cfg.routes), 10)
        self.assertIn("website_frontends", cfg.upstreams)
        self.assertEqual(len(cfg.upstreams["website_frontends"].servers), 2)
        self.assertEqual(cfg.logging.file, "/app/logs/proxy.log")
        self.assertEqual(cfg.timeouts.connect, 5.0)
        self.assertEqual(cfg.limits.max_body_bytes, 16777216)

    def test_defaults_are_applied(self) -> None:
        cfg = parse_config(base_document())
        self.assertEqual(cfg.timeouts.connect, 5.0)
        self.assertEqual(cfg.timeouts.shutdown, 10.0)
        self.assertEqual(cfg.limits.max_header_bytes, 65536)
        self.assertEqual(cfg.limits.max_connections, 512)
        self.assertFalse(cfg.logging.also_stdout)

    def test_duration_parsing(self) -> None:
        self.assertEqual(parse_duration("1m", "x"), 60.0)
        self.assertEqual(parse_duration("5s", "x"), 5.0)
        self.assertEqual(parse_duration("500ms", "x"), 0.5)
        self.assertEqual(parse_duration("2h", "x"), 7200.0)
        self.assertEqual(parse_duration(3, "x"), 3.0)
        for bad in ("", "1x", "-5s", "0s", "abc", None, True):
            with self.assertRaises(ConfigError):
                parse_duration(bad, "x")

    def _invalid(self, mutate) -> str:
        doc = copy.deepcopy(base_document())
        mutate(doc)
        with self.assertRaises(ConfigError) as ctx:
            parse_config(doc)
        return str(ctx.exception)

    def test_missing_listener_settings(self) -> None:
        self.assertIn("listeners", self._invalid(lambda d: d.pop("listeners")))
        self.assertIn("listeners.http", self._invalid(lambda d: d["listeners"].pop("http")))
        self.assertIn("listeners.ssh", self._invalid(lambda d: d["listeners"].pop("ssh")))
        self.assertIn("address", self._invalid(lambda d: d["listeners"]["http"].pop("address")))
        self.assertIn("port", self._invalid(lambda d: d["listeners"]["http"].pop("port")))

    def test_invalid_ports(self) -> None:
        for port in (0, 70000, -1, "8080", True):
            msg = self._invalid(lambda d, p=port: d["listeners"]["http"].__setitem__("port", p))
            self.assertIn("port", msg)
        self.assertIn("differ", self._invalid(lambda d: d["listeners"]["ssh"].__setitem__("port", 8080)))

    def test_invalid_addresses(self) -> None:
        for address in ("", "bad address", "host:80", "-bad", None):
            msg = self._invalid(lambda d, a=address: d["listeners"]["http"].__setitem__("address", a))
            self.assertIn("address", msg)

    def test_invalid_upstreams(self) -> None:
        self.assertIn("upstreams", self._invalid(lambda d: d.pop("upstreams")))
        self.assertIn("upstreams", self._invalid(lambda d: d.__setitem__("upstreams", {})))
        self.assertIn(
            "servers",
            self._invalid(lambda d: d["upstreams"]["one"].__setitem__("servers", [])),
        )
        self.assertIn(
            "policy",
            self._invalid(lambda d: d["upstreams"]["one"].__setitem__("policy", "ip_hash")),
        )
        self.assertIn(
            "port",
            self._invalid(
                lambda d: d["upstreams"]["one"]["servers"][0].__setitem__("port", 0)
            ),
        )

    def test_invalid_routes(self) -> None:
        self.assertIn("routes", self._invalid(lambda d: d["http"].__setitem__("routes", [])))
        self.assertIn(
            "upstream_group",
            self._invalid(
                lambda d: d["http"]["routes"][0].__setitem__("upstream_group", "missing")
            ),
        )
        self.assertIn(
            "path",
            self._invalid(lambda d: d["http"]["routes"][0].__setitem__("path", "test")),
        )
        self.assertIn(
            "domain",
            self._invalid(lambda d: d["http"]["routes"][0].__setitem__("domain", "bad domain")),
        )

    def test_invalid_rate_limit(self) -> None:
        self.assertIn(
            "algorithm",
            self._invalid(lambda d: d["rate_limit"].__setitem__("algorithm", "token_bucket")),
        )
        self.assertIn(
            "requests",
            self._invalid(lambda d: d["rate_limit"].__setitem__("requests", 0)),
        )
        self.assertIn(
            "requests",
            self._invalid(lambda d: d["rate_limit"].__setitem__("requests", -2)),
        )
        self.assertIn(
            "window",
            self._invalid(lambda d: d["rate_limit"].__setitem__("window", "0s")),
        )
        self.assertIn(
            "window",
            self._invalid(lambda d: d["rate_limit"].__setitem__("window", "soon")),
        )

    def test_invalid_ssh_and_logging(self) -> None:
        self.assertIn("ssh", self._invalid(lambda d: d.pop("ssh")))
        self.assertIn(
            "ssh.destination",
            self._invalid(lambda d: d["ssh"].pop("destination")),
        )
        self.assertIn("logging.file", self._invalid(lambda d: d["logging"].__setitem__("file", "")))

    def test_missing_and_malformed_files(self) -> None:
        with self.assertRaises(ConfigError):
            load_config("/nonexistent/proxy.yaml")
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
            handle.write("listeners: [unclosed\n")
            bad_path = handle.name
        try:
            with self.assertRaises(ConfigError):
                load_config(bad_path)
        finally:
            os.unlink(bad_path)
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
            handle.write("")
            empty_path = handle.name
        try:
            with self.assertRaises(ConfigError):
                load_config(empty_path)
        finally:
            os.unlink(empty_path)


if __name__ == "__main__":
    unittest.main()
