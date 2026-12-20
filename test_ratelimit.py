"""Sliding-window rate limiter tests."""
import unittest

from crashlens.ratelimit import SlidingWindowLimiter


class RateLimitTests(unittest.TestCase):
    def test_sliding_window_and_retry(self):
        now = [0.0]
        limiter = SlidingWindowLimiter(2, 60, clock=lambda: now[0])
        self.assertEqual(limiter.allow("a"), (True, 1, 0))
        now[0] = 10.0
        self.assertEqual(limiter.allow("a"), (True, 0, 0))
        allowed, remaining, retry = limiter.allow("a")
        self.assertFalse(allowed)
        self.assertEqual(remaining, 0)
        self.assertEqual(retry, 50)
        self.assertEqual(limiter.allow("b"), (True, 1, 0))
        now[0] = 70.1
        self.assertEqual(limiter.allow("a"), (True, 1, 0))

    def test_invalid_configuration(self):
        with self.assertRaises(ValueError):
            SlidingWindowLimiter(0)
