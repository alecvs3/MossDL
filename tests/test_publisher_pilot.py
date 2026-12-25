"""Context joins, pinned metadata, and explicit release exclusions."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.data_factory.sources import pilot
from scripts.data_factory.sources.publisher import build_tasks, directory, releases_for


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.md = "### HTTP Clients\n  - [requests](https://github.com/psf/requests) - client"
        self.leads = directory(self.md)["requests"]
        self.release = {"info": {"name": "Requests", "version": "2.32.5", "project_urls": {
            "Repository": "https://github.com/psf/requests/"}}, "urls": []}
        self.index = {"name": "requests", "files": []}
        for kind, suffix, digest in [("bdist_wheel", "-py3-none-any.whl", "a"), ("sdist", ".tar.gz", "b")]:
            shared = {"filename": "requests-2.32.5" + suffix, "size": 123, "yanked": False}
            self.release["urls"].append(dict(shared, packagetype=kind, digests={"sha256": digest * 64}))
            self.index["files"].append(dict(shared, hashes={"sha256": digest * 64}))

    def join(self):
        return releases_for("requests", "2.32.5", self.leads, self.release, self.index)

    def test_context_and_typed_selection(self):
        self.assertEqual(self.leads, [{"category": "HTTP Clients", "repo": "psf/requests", "line": 2}])
        self.assertFalse(directory(self.md.replace("github.com", "github.com.example.com")))
        result = list(build_tasks(self.join()))
        self.assertEqual([goal["format"] for goal, _ in result], ["source", "wheel"])
        self.assertTrue(result[0][1]["name"].endswith(".tar.gz"))
        self.assertNotIn("sha256", json.dumps([goal for goal, _ in result]))

    def test_identity_and_registry_disagreement(self):
        self.release["info"]["project_urls"]["Repository"] += "unrelated"
        with self.assertRaisesRegex(ValueError, "unresolved_repository"):
            self.join()
        self.release["info"]["project_urls"]["Repository"] = "https://github.com/psf/requests"
        self.index["files"][0]["hashes"]["sha256"] = "c" * 64
        with self.assertRaisesRegex(ValueError, "index_disagreement"):
            self.join()
        self.index["files"].append(copy.deepcopy(self.index["files"][0]))
        with self.assertRaisesRegex(ValueError, "index_missing_or_ambiguous"):
            self.join()

    def test_yanked_is_never_a_target(self):
        self.release["urls"][0]["yanked"] = True
        self.assertIsNone(list(build_tasks(self.join()))[1][1])

    def test_cache_replay_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(pilot, "PROJECTS", {"requests": ("2.32.5",)}):
            root = Path(temp)
            (root / "objects").mkdir()
            manifest = {}
            bodies = [self.md, json.dumps(self.index), json.dumps(self.release)]
            for (name, url), text in zip(pilot._inputs(), bodies, strict=True):
                digest = pilot._digest(text.encode())
                (root / "objects" / digest).write_bytes(text.encode())
                manifest[name] = {"url": url, "digest": digest}
            raw = json.dumps(manifest).encode()
            revision = pilot._digest(raw)
            (root / (revision + ".json")).write_bytes(raw)
            self.assertEqual(pilot.generate(root, revision)["selection_tasks"], 2)
            self.assertEqual(pilot.generate(root, revision)["verified_deliveries"], 0)
            (root / "objects" / digest).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "changed_input"):
                pilot.generate(root, revision)
