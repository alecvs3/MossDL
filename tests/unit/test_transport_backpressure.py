from __future__ import annotations
import sys
from pathlib import Path
_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import shutil
import time
import unittest
from email.utils import formatdate

from engine.reliability import (
    FailureClass,
    TransportSignalError,
    classify_failure,
    classify_transport_signal,
    decide_retry,
    decorrelated_jitter,
    parse_retry_after,
)
from engine.rust_backend import signal_from_core_error


def _flatten(error: BaseException) -> list[BaseException]:
    if isinstance(error, BaseExceptionGroup):
        result: list[BaseException] = []
        for child in error.exceptions:
            result.extend(_flatten(child))
        return result
    return [error]


class TransportBackpressureTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(__file__).resolve().parent / ".test-artifacts" / "transport-backpressure" / self._testMethodName
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_429_retry_after_delta_seconds(self) -> None:
        signal = classify_transport_signal(429, "Too Many Requests", {"Retry-After": "42"})
        self.assertEqual(signal.category, "throttle")
        self.assertTrue(signal.retryable)
        self.assertEqual(signal.status_code, 429)
        self.assertEqual(signal.retry_after_seconds, 42.0)
        self.assertEqual(parse_retry_after(" 2.5 "), 2.5)

    def test_retry_after_http_date_and_invalid_values(self) -> None:
        future = time.time() + 120
        signal = classify_transport_signal(429, "", {"Retry-After": formatdate(future, usegmt=True)})
        self.assertIsNotNone(signal.retry_after_seconds)
        self.assertGreater(signal.retry_after_seconds, 100.0)
        self.assertLessEqual(signal.retry_after_seconds, 125.0)
        self.assertEqual(parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT"), 0.0)
        self.assertIsNone(parse_retry_after("not-a-date"))

    def test_403_html_block_page_is_throttle(self) -> None:
        signal = classify_transport_signal(
            403,
            "<html><head><title>Just a moment...</title></head><body>cloudflare</body></html>",
            {"Content-Type": "text/html; charset=UTF-8"},
        )
        self.assertEqual(signal.category, "throttle")
        self.assertTrue(signal.retryable)
        error = TransportSignalError(signal)
        self.assertEqual(classify_failure(error), FailureClass.RATE_LIMITED)
        self.assertTrue(decide_retry(error, 0).retry)

    def test_plain_403_remains_terminal(self) -> None:
        signal = classify_transport_signal(403, "forbidden", {})
        self.assertEqual(signal.category, "terminal")
        self.assertFalse(signal.retryable)

    def test_decorrelated_jitter_bounds(self) -> None:
        self.assertEqual(decorrelated_jitter(0.0), 1.0)
        for value in (decorrelated_jitter(2.0) for _ in range(50)):
            self.assertGreaterEqual(value, 1.0)
            self.assertLessEqual(value, 6.0)
        self.assertEqual(decorrelated_jitter(100.0, base_seconds=1.0, max_seconds=30.0, rng=lambda low, high: high), 30.0)

    def test_rust_core_error_maps_to_retryable_signal(self) -> None:
        signal = signal_from_core_error("THROTTLED:429:12.5")
        self.assertIsNotNone(signal)
        self.assertEqual(signal.category, "throttle")
        self.assertEqual(signal.status_code, 429)
        self.assertEqual(signal.retry_after_seconds, 12.5)
        error = TransportSignalError(signal, "THROTTLED:429:12.5")
        self.assertEqual(classify_failure(error), FailureClass.RATE_LIMITED)
        decision = decide_retry(error, 0, retry_after=error.retry_after)
        self.assertTrue(decision.retry)
        self.assertEqual(decision.delay_seconds, 12.5)

        retryable = signal_from_core_error("RETRYABLE:503:0 provider returned an HTML error page")
        self.assertIsNotNone(retryable)
        self.assertEqual(retryable.category, "retryable")
        self.assertIsNone(retryable.retry_after_seconds)
        self.assertEqual(classify_failure(TransportSignalError(retryable)), FailureClass.TRANSIENT_NETWORK)
        self.assertIsNone(signal_from_core_error("range retries exhausted"))


if __name__ == "__main__":
    unittest.main()
