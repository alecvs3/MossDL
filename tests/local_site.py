"""A local web server that a test browser can open."""
from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Chromium refuses these with ERR_UNSAFE_PORT; the system may still hand one out.
BLOCKED_PORTS = frozenset({1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080})


def serve(test: unittest.TestCase, handler: type[BaseHTTPRequestHandler]) -> str:
    """Start the server for one test and return its address without a trailing slash."""
    refused = []  # kept open until a usable port is found, so none is drawn twice
    while (server := ThreadingHTTPServer(("127.0.0.1", 0), handler)).server_port in BLOCKED_PORTS:
        refused.append(server)
    for unusable in refused:
        unusable.server_close()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return f"http://127.0.0.1:{server.server_port}"
