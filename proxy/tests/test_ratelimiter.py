"""Unit tests for the per-IP fixed-window rate limiter."""

from __future__ import annotations

import threading
import unittest

from reverseproxy.ratelimiter import FixedWindowLimiter


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class RateLimiterTest(unittest.TestCase):
    def test_three_requests_then_rejected(self) -> None:
        limiter = FixedWindowLimiter(3, 60.0)
        self.assertEqual([limiter.allow("10.0.0.1")[0] for _ in range(4)], [True, True, True, False])

    def test_retry_after_is_reported(self) -> None:
        clock = FakeClock()
        limiter = FixedWindowLimiter(1, 60.0, clock=clock)
        self.assertEqual(limiter.allow("a"), (True, 0.0))
        clock.advance(20.0)
        allowed, retry_after = limiter.allow("a")
        self.assertFalse(allowed)
        self.assertAlmostEqual(retry_after, 40.0)

    def test_window_expiry_resets_counter(self) -> None:
        clock = FakeClock()
        limiter = FixedWindowLimiter(3, 60.0, clock=clock)
        for _ in range(3):
            self.assertTrue(limiter.allow("a")[0])
        self.assertFalse(limiter.allow("a")[0])
        clock.advance(59.9)
        self.assertFalse(limiter.allow("a")[0])
        clock.advance(0.1)
        self.assertTrue(limiter.allow("a")[0])
        self.assertTrue(limiter.allow("a")[0])
        self.assertTrue(limiter.allow("a")[0])
        self.assertFalse(limiter.allow("a")[0])

    def test_per_ip_independence(self) -> None:
        limiter = FixedWindowLimiter(3, 60.0)
        for _ in range(3):
            self.assertTrue(limiter.allow("10.0.0.1")[0])
        self.assertFalse(limiter.allow("10.0.0.1")[0])
        self.assertTrue(limiter.allow("10.0.0.2")[0])
        self.assertTrue(limiter.allow("10.0.0.2")[0])
        self.assertTrue(limiter.allow("10.0.0.2")[0])
        self.assertFalse(limiter.allow("10.0.0.2")[0])

    def test_window_is_anchored_at_first_request(self) -> None:
        clock = FakeClock()
        limiter = FixedWindowLimiter(2, 60.0, clock=clock)
        self.assertTrue(limiter.allow("a")[0])
        clock.advance(30.0)
        self.assertTrue(limiter.allow("a")[0])
        clock.advance(29.0)
        self.assertFalse(limiter.allow("a")[0])
        clock.advance(1.0)
        self.assertTrue(limiter.allow("a")[0])

    def test_expired_entries_are_purged(self) -> None:
        clock = FakeClock()
        limiter = FixedWindowLimiter(1, 10.0, clock=clock, max_entries=5)
        for i in range(5):
            limiter.allow(f"ip-{i}")
        self.assertEqual(limiter.active_clients(), 5)
        clock.advance(11.0)
        limiter.allow("fresh")
        self.assertLessEqual(limiter.active_clients(), 2)

    def test_concurrent_requests_never_exceed_limit(self) -> None:
        limiter = FixedWindowLimiter(50, 60.0)
        allowed_count = 0
        lock = threading.Lock()

        def worker() -> None:
            nonlocal allowed_count
            local = sum(1 for _ in range(20) if limiter.allow("same-ip")[0])
            with lock:
                allowed_count += local

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(allowed_count, 50)

    def test_invalid_configuration(self) -> None:
        with self.assertRaises(ValueError):
            FixedWindowLimiter(0, 60.0)
        with self.assertRaises(ValueError):
            FixedWindowLimiter(3, 0.0)


if __name__ == "__main__":
    unittest.main()
