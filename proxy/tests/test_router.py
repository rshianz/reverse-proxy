"""Unit tests for the routing engine."""

from __future__ import annotations

import unittest

from reverseproxy.config import Route
from reverseproxy.router import Router, normalize_host


def routes() -> list[Route]:
    return [
        Route(domain="myapp.ir", path="/test", upstream_group="frontend_one", order=0),
        Route(domain="meow.ir", path="/test", upstream_group="frontend_two", order=1),
        Route(domain="myapp.ir", path="/website", upstream_group="frontend_one", order=2),
        Route(domain="myapp.ir", path="/meow", upstream_group="frontend_two", order=3),
        Route(domain="myapp.ir", path="/api", upstream_group="frontend_one", order=4),
        Route(domain="myapp.ir", path="/api/v2", upstream_group="frontend_two", order=5),
        Route(domain="*.example.com", path="/wild", upstream_group="frontend_two", order=6),
        Route(domain="myapp.ir", path="/", upstream_group="frontend_one", order=7),
    ]


class RouterTest(unittest.TestCase):
    def setUp(self) -> None:
        self.router = Router(routes())

    def test_domain_match(self) -> None:
        self.assertEqual(self.router.match("myapp.ir", "/test").upstream_group, "frontend_one")
        self.assertEqual(self.router.match("meow.ir", "/test").upstream_group, "frontend_two")

    def test_same_path_different_domains(self) -> None:
        self.assertEqual(self.router.match("myapp.ir", "/test").upstream_group, "frontend_one")
        self.assertEqual(self.router.match("meow.ir", "/test").upstream_group, "frontend_two")

    def test_same_domain_different_paths(self) -> None:
        self.assertEqual(self.router.match("myapp.ir", "/website").upstream_group, "frontend_one")
        self.assertEqual(self.router.match("myapp.ir", "/meow").upstream_group, "frontend_two")

    def test_unknown_domain_and_path(self) -> None:
        self.assertIsNone(self.router.match("unknown.example", "/test"))
        self.assertIsNone(self.router.match("meow.ir", "/website"))
        self.assertIsNone(self.router.match("", "/test"))

    def test_host_is_case_insensitive_and_port_is_ignored(self) -> None:
        self.assertEqual(self.router.match("MyApp.IR", "/test").upstream_group, "frontend_one")
        self.assertEqual(self.router.match("myapp.ir:8080", "/test").upstream_group, "frontend_one")
        self.assertEqual(self.router.match("myapp.ir.", "/test").upstream_group, "frontend_one")

    def test_longest_path_wins(self) -> None:
        self.assertEqual(self.router.match("myapp.ir", "/api/v2/items").upstream_group, "frontend_two")
        self.assertEqual(self.router.match("myapp.ir", "/api/items").upstream_group, "frontend_one")
        self.assertEqual(self.router.match("myapp.ir", "/api").upstream_group, "frontend_one")

    def test_path_matches_on_segment_boundary(self) -> None:
        self.assertEqual(self.router.match("myapp.ir", "/website").upstream_group, "frontend_one")
        self.assertEqual(self.router.match("myapp.ir", "/website/large").upstream_group, "frontend_one")
        route = self.router.match("myapp.ir", "/website2")
        self.assertEqual(route.path, "/")

    def test_wildcard_domain(self) -> None:
        self.assertEqual(self.router.match("a.example.com", "/wild").upstream_group, "frontend_two")
        self.assertIsNone(self.router.match("example.com", "/wild"))
        self.assertIsNone(self.router.match("a.example.com", "/test"))

    def test_exact_domain_beats_wildcard(self) -> None:
        router = Router(
            [
                Route(domain="*.example.com", path="/x", upstream_group="wild", order=0),
                Route(domain="a.example.com", path="/x", upstream_group="exact", order=1),
            ]
        )
        self.assertEqual(router.match("a.example.com", "/x").upstream_group, "exact")
        self.assertEqual(router.match("b.example.com", "/x").upstream_group, "wild")

    def test_config_order_breaks_ties(self) -> None:
        router = Router(
            [
                Route(domain="a.ir", path="/x", upstream_group="first", order=0),
                Route(domain="a.ir", path="/x", upstream_group="second", order=1),
            ]
        )
        self.assertEqual(router.match("a.ir", "/x").upstream_group, "first")

    def test_normalize_host(self) -> None:
        self.assertEqual(normalize_host("MyApp.IR:8080"), "myapp.ir")
        self.assertEqual(normalize_host("myapp.ir."), "myapp.ir")
        self.assertEqual(normalize_host("[::1]:8080"), "[::1]")


if __name__ == "__main__":
    unittest.main()
