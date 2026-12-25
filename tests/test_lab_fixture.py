"""Exercise the actual local fixture graph and byte delivery."""
import json
import unittest
from http.client import HTTPConnection
from urllib.parse import urlsplit

from benchmark.explore_corpus.lab.fixture import _build, serve
from benchmark.explore_corpus.lab.tasks import payload


class LabFixtureTests(unittest.TestCase):
    def test_graph_depth_and_mirrors(self):
        graph, files = _build(7)
        ids = set()
        for start, steps in (
            ("static", ["static"]),
            ("start", ["release", "platform", "architecture", "format"]),
        ):
            pending = [(start, ())]
            reached = set()
            while pending:
                state_id, tokens = pending.pop()
                state = graph[state_id]
                self.assertEqual(state["step"], steps[len(tokens)])
                for option in state["controls"]:
                    self.assertNotIn(option["id"], ids)
                    ids.add(option["id"])
                    if "next" in option:
                        pending.append((option["next"], (*tokens, option["label"])))
                    else:
                        self.assertEqual(len(tokens) + 1, len(steps))
                        reached.add(files[option["href"]])
            self.assertTrue({payload("2.1", "Windows", "arm64", "installer"),
                             payload("2.0", "Linux", "x64", "portable")} <= reached)

        options = {item["label"]: files[item["href"]] for item in graph["static"]["controls"]}
        self.assertEqual(len(options), 33)
        for name, body in options.items():
            if name.endswith("Mirror A"):
                self.assertEqual(body, options[name[:-1] + "B"])
        self.assertNotEqual(options["1.9 Windows x64 portable Archive"],
                            options["2.1 Windows x64 portable Mirror A"])

    def test_seeded_order(self):
        graph, files = _build(0)
        self.assertEqual((graph, files), _build(0))
        def labels(seed):
            return [c["label"] for c in _build(seed)[0]["static"]["controls"]]

        self.assertNotEqual(labels(0), labels(1))

    def test_http_delivery_and_closed_routes(self):
        with serve() as origin:
            self.assertEqual(urlsplit(origin).hostname, "127.0.0.1")
            client = HTTPConnection(urlsplit(origin).netloc, timeout=3)
            self.addCleanup(client.close)

            def get(path, status=200, headers=None):
                client.request("GET", path, headers=headers or {})
                response = client.getresponse()
                self.assertEqual(response.status, status)
                return response.read(), response.headers

            flat, _ = get("/static")
            self.assertEqual(flat.count(b"<a "), 33)
            catalog, headers = get("/catalog.json")
            self.assertEqual(headers.get_content_type(), "application/json")
            self.assertEqual(json.loads(catalog), _build(0)[0]["static"]["controls"])
            for item in json.loads(catalog):
                self.assertIn(item["href"].encode(), flat)
                self.assertIn(item["label"].encode(), flat)
                self.assertIn(item["id"].encode(), flat)
            dynamic, _ = get("/dynamic")
            self.assertIn(b'src="/app.js"', dynamic)
            js, _ = get("/app.js")
            graph = json.loads(js.split(b" = ", 1)[1].split(b";", 1)[0])
            state = graph["start"]
            for label in ("2.1", "Windows", "x64"):
                step = next(c for c in state["controls"] if c["label"] == label)
                state = graph[step["next"]]
            for choice in state["controls"]:
                body, headers = get(choice["href"])
                self.assertEqual(headers.get_content_type(), "application/zip")
                self.assertEqual(headers.get_content_disposition(), "attachment")
                expected_version = "1.9" if "Archive" in choice["label"] else "2.1"
                self.assertEqual(body, payload(expected_version, "Windows", "x64",
                                               choice["label"].split()[0]))
            get("/unknown", 404)
            get("/dynamic", 404, {"Host": "other.invalid"})
