"""Unit tests for the round-robin load balancer."""

from __future__ import annotations

import threading
import unittest
from collections import Counter

from reverseproxy.config import ServerConfig, UpstreamGroup
from reverseproxy.loadbalancer import RoundRobinBalancer, UnknownGroupError


def group(name: str, *addresses: str) -> UpstreamGroup:
    return UpstreamGroup(
        name=name,
        policy="round_robin",
        servers=tuple(ServerConfig(address=a, port=80) for a in addresses),
    )


class LoadBalancerTest(unittest.TestCase):
    def setUp(self) -> None:
        self.balancer = RoundRobinBalancer(
            {
                "two": group("two", "frontend1", "frontend2"),
                "one": group("one", "frontend1"),
                "other": group("other", "frontend1", "frontend2", "frontend3"),
            }
        )

    def test_rotation(self) -> None:
        picks = [self.balancer.pick("two").address for _ in range(4)]
        self.assertEqual(picks, ["frontend1", "frontend2", "frontend1", "frontend2"])

    def test_single_server_group(self) -> None:
        self.assertEqual(
            [self.balancer.pick("one").address for _ in range(3)],
            ["frontend1", "frontend1", "frontend1"],
        )

    def test_three_server_rotation(self) -> None:
        picks = [self.balancer.pick("other").address for _ in range(6)]
        self.assertEqual(
            picks,
            ["frontend1", "frontend2", "frontend3", "frontend1", "frontend2", "frontend3"],
        )

    def test_counters_are_independent_between_groups(self) -> None:
        self.assertEqual(self.balancer.pick("two").address, "frontend1")
        self.assertEqual(self.balancer.pick("other").address, "frontend1")
        self.assertEqual(self.balancer.pick("two").address, "frontend2")
        self.assertEqual(self.balancer.pick("other").address, "frontend2")
        self.assertEqual(self.balancer.pick("two").address, "frontend1")

    def test_unknown_group(self) -> None:
        with self.assertRaises(UnknownGroupError):
            self.balancer.pick("missing")

    def test_invalid_policy_rejected(self) -> None:
        bad = UpstreamGroup(
            name="bad",
            policy="ip_hash",
            servers=(ServerConfig(address="a", port=80),),
        )
        with self.assertRaises(ValueError):
            RoundRobinBalancer({"bad": bad})

    def test_concurrent_access_is_balanced(self) -> None:
        threads_count = 16
        per_thread = 250
        results: list[str] = []
        lock = threading.Lock()

        def worker() -> None:
            local = [self.balancer.pick("two").address for _ in range(per_thread)]
            with lock:
                results.extend(local)

        threads = [threading.Thread(target=worker) for _ in range(threads_count)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        counts = Counter(results)
        self.assertEqual(len(results), threads_count * per_thread)
        self.assertEqual(counts["frontend1"], counts["frontend2"])
        self.assertEqual(counts["frontend1"], threads_count * per_thread // 2)


if __name__ == "__main__":
    unittest.main()
