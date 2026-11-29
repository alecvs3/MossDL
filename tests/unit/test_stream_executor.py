"""A streamed response that finishes early must not deadlock its own caller."""
import threading
import unittest

from engine import http_client
from engine.stream_executor import StreamExecutor


class StreamExecutorTests(unittest.TestCase):
    def test_callback_on_a_finished_task_does_not_block_the_caller(self):
        header_parsed, cleaned = threading.Event(), threading.Event()

        def cleanup(_future):
            header_parsed.wait()
            cleaned.set()

        def caller():
            with StreamExecutor(max_workers=1) as pool:
                task = pool.submit(lambda: 7)
                self.assertEqual(task.result(), 7)
                task.add_done_callback(cleanup)
                header_parsed.set()

        thread = threading.Thread(target=caller, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the caller is waiting for itself")
        self.assertTrue(cleaned.wait(5))

    @unittest.skipUnless(http_client._HAVE_CURL_CFFI, "curl_cffi is not installed")
    def test_http_sessions_use_it(self):
        self.addCleanup(http_client.drop_session, "stream-executor-test")
        session = http_client._get_session(http_client.DEFAULT_IMPERSONATE, "stream-executor-test")
        self.assertIsInstance(session.executor, StreamExecutor)


if __name__ == "__main__":
    unittest.main()
