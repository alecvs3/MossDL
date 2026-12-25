from __future__ import annotations

import email.message
import importlib.util
import io
import json
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.plugin_contracts import validate_plugin_contract

PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "huggingface"


def _load_module(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, PLUGIN_DIR / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


provider = _load_module("hf_test_provider", "provider.py")


class _FakeResponse:
    def __init__(self, body: bytes = b"", headers: dict[str, str] | None = None, status: int = 200):
        self._body = body
        self.status = status
        msg = email.message.Message()
        for k, v in (headers or {}).items():
            msg[k] = v
        self.headers = msg

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _http_error(url: str, code: int, reason: str = "Error", headers: dict[str, str] | None = None):
    msg = email.message.Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urllib.error.HTTPError(url, code, reason, msg, io.BytesIO(b""))


class HuggingFaceUrlParsingTests(unittest.TestCase):
    def test_parse_model_repo_and_tree(self):
        p = provider.parse_hf_url("https://huggingface.co/meta-llama/Llama-3-8B")
        self.assertEqual((p.repo_type, p.url_prefix, p.repo_id, p.revision, p.subpath, p.is_file),
                         ("models", "", "meta-llama/Llama-3-8B", "main", "", False))

        p2 = provider.parse_hf_url("https://hf.co/meta-llama/Llama-3-8B/tree/v1.0/original/weights")
        self.assertEqual((p2.repo_type, p2.repo_id, p2.revision, p2.subpath, p2.is_file),
                         ("models", "meta-llama/Llama-3-8B", "v1.0", "original/weights", False))

    def test_parse_datasets_and_spaces(self):
        ds = provider.parse_hf_url("https://huggingface.co/datasets/wikimedia/wikipedia/tree/main/20231101.en")
        self.assertEqual((ds.repo_type, ds.url_prefix, ds.repo_id, ds.revision, ds.subpath, ds.is_file),
                         ("datasets", "datasets/", "wikimedia/wikipedia", "main", "20231101.en", False))

        sp = provider.parse_hf_url("https://huggingface.co/spaces/gradio/demo/blob/main/app.py")
        self.assertEqual((sp.repo_type, sp.url_prefix, sp.repo_id, sp.revision, sp.subpath, sp.is_file),
                         ("spaces", "spaces/", "gradio/demo", "main", "app.py", True))

    def test_parse_single_segment_and_resolve_urls(self):
        root = provider.parse_hf_url("https://huggingface.co/gpt2")
        self.assertEqual((root.repo_id, root.is_file), ("gpt2", False))

        f = provider.parse_hf_url("https://huggingface.co/gpt2/resolve/main/config.json")
        self.assertEqual((f.repo_id, f.revision, f.subpath, f.is_file), ("gpt2", "main", "config.json", True))

    def test_parse_invalid_urls(self):
        with self.assertRaises(ProviderUnavailable):
            provider.parse_hf_url("https://example.com/owner/repo")
        with self.assertRaises(ProviderUnavailable):
            provider.parse_hf_url("https://huggingface.co/owner/repo/discussions/1")
        with self.assertRaises(ProviderUnavailable):
            provider.parse_hf_url("https://huggingface.co/owner/repo/blob/main")


class HuggingFaceEnumerateResolveTests(unittest.TestCase):
    def test_enumerate_tree_with_folders_lfs_and_pagination(self):
        page1 = json.dumps([
            {"type": "file", "path": "config.json", "size": 548, "oid": "abc"},
            {"type": "directory", "path": "onnx", "oid": "dir1"},
        ]).encode()
        page2 = json.dumps([
            {
                "type": "file",
                "path": "onnx/nested/model.onnx",
                "size": 130,
                "lfs": {"oid": "a" * 64, "size": 449599},
            }
        ]).encode()

        seen_requests = []

        def fake_urlopen(req, timeout=30):
            seen_requests.append((req.full_url, dict(req.header_items())))
            if len(seen_requests) == 1:
                return _FakeResponse(
                    page1,
                    headers={"Link": '<https://huggingface.co/api/models/org/demo/tree/main?recursive=true&cursor=2>; rel="next"'},
                )
            return _FakeResponse(page2)

        with mock.patch.object(provider.route_http, "urlopen", side_effect=fake_urlopen):
            items = provider.enumerate("https://huggingface.co/org/demo", {"token": "hf_secret_123"})

        self.assertEqual(len(seen_requests), 2)
        self.assertEqual(seen_requests[0][1].get("Authorization"), "Bearer hf_secret_123")

        by_path = {i.relative_path: i for i in items}
        self.assertIn("onnx", by_path)
        self.assertIn("onnx/nested", by_path)  # synthesized parent folder
        self.assertEqual(by_path["onnx"].metadata["type"], "folder")
        self.assertEqual(by_path["onnx/nested"].parent_id, "folder:onnx")

        model = by_path["onnx/nested/model.onnx"]
        self.assertEqual(model.size, 449599)
        self.assertEqual(model.checksum, f"sha256:{'a' * 64}")
        self.assertEqual(model.metadata["sha256"], "a" * 64)
        self.assertEqual(model.parent_id, "folder:onnx/nested")
        self.assertEqual(
            model.direct_url,
            "https://huggingface.co/org/demo/resolve/main/onnx/nested/model.onnx?download=true",
        )
        self.assertEqual(model.headers, {"Authorization": "Bearer hf_secret_123"})

    def test_enumerate_subpath_strips_prefix(self):
        payload = json.dumps([
            {"type": "file", "path": "weights/shard-001.safetensors", "size": 1000},
        ]).encode()
        with mock.patch.object(provider.route_http, "urlopen", return_value=_FakeResponse(payload)):
            items = provider.enumerate("https://huggingface.co/datasets/org/ds/tree/v2/weights")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].relative_path, "shard-001.safetensors")
        self.assertEqual(
            items[0].direct_url,
            "https://huggingface.co/datasets/org/ds/resolve/v2/weights/shard-001.safetensors?download=true",
        )

    def test_resolve_single_blob_uses_head_and_env_token(self):
        sha = "b" * 64
        captured = {}

        def fake_urlopen(req, timeout=30):
            captured["method"] = req.get_method()
            captured["url"] = req.full_url
            captured["auth"] = req.get_header("Authorization")
            return _FakeResponse(headers={"X-Linked-Size": "2048", "X-Linked-Etag": f'"{sha}"'})

        with mock.patch.dict(os.environ, {"HF_TOKEN": "hf_env_tok"}, clear=False):
            with mock.patch.object(provider.route_http, "urlopen", side_effect=fake_urlopen):
                items = provider.resolve("https://huggingface.co/org/demo/blob/main/dir/weights.bin")

        self.assertEqual(captured["method"], "HEAD")
        self.assertEqual(captured["auth"], "Bearer hf_env_tok")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].display_name, "weights.bin")
        self.assertEqual(items[0].size, 2048)
        self.assertEqual(items[0].checksum, f"sha256:{sha}")
        self.assertEqual(items[0].headers, {"Authorization": "Bearer hf_env_tok"})

    def test_resolve_repo_filters_folders_and_selected_ids(self):
        payload = json.dumps([
            {"type": "directory", "path": "sub"},
            {"type": "file", "path": "sub/a.bin", "size": 10},
            {"type": "file", "path": "sub/b.bin", "size": 20},
        ]).encode()
        with mock.patch.object(provider.route_http, "urlopen", return_value=_FakeResponse(payload)):
            all_files = provider.resolve("https://huggingface.co/org/demo")
            selected = provider.resolve("https://huggingface.co/org/demo", {"selected_item_ids": ["sub/b.bin"]})

        self.assertEqual([f.relative_path for f in all_files], ["sub/a.bin", "sub/b.bin"])
        self.assertEqual([f.relative_path for f in selected], ["sub/b.bin"])

        with self.assertRaises(NeedsUser):
            provider.resolve("https://huggingface.co/org/demo", {"selected_item_ids": []})

    def test_error_mapping_401_403_404_429(self):
        for code in (401, 403):
            err = _http_error("https://huggingface.co/api/models/org/gated/tree/main", code, "Forbidden")
            with mock.patch.object(provider.route_http, "urlopen", side_effect=err):
                with self.assertRaises(ProviderMappedError) as ctx:
                    provider.enumerate("https://huggingface.co/org/gated")
            self.assertEqual(ctx.exception.category, "auth_required")
            self.assertEqual(ctx.exception.status_code, code)

        err404 = _http_error("https://huggingface.co/api/models/org/missing/tree/main", 404, "Not Found")
        with mock.patch.object(provider.route_http, "urlopen", side_effect=err404):
            with self.assertRaises(ProviderMappedError) as ctx:
                provider.enumerate("https://huggingface.co/org/missing")
        self.assertEqual(ctx.exception.category, "not_found")
        self.assertEqual(ctx.exception.status_code, 404)

        err429 = _http_error("https://huggingface.co/api/models/org/busy/tree/main", 429, "Too Many", {"Retry-After": "60"})
        with mock.patch.object(provider.route_http, "urlopen", side_effect=err429):
            with self.assertRaises(ProviderMappedError) as ctx:
                provider.enumerate("https://huggingface.co/org/busy")
        self.assertEqual(ctx.exception.category, "quota_exceeded")
        self.assertEqual(ctx.exception.retry_after, 60.0)

    def test_hooks_and_plugin_contract(self):
        sys.path.insert(0, str(PLUGIN_DIR))
        self.addCleanup(sys.modules.pop, "provider", None)
        sys.modules.pop("provider", None)  # another plugin's module may still have this name
        try:
            hooks = _load_module("hf_test_hooks", "hooks.py")
            with mock.patch.object(
                hooks.provider.route_http,
                "urlopen",
                return_value=_FakeResponse(headers={"Content-Length": "42"}),
            ):
                res = hooks.refresh({"item": {"source_url": "https://huggingface.co/org/demo/blob/main/a.txt"}})
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0]["size"], 42)
        finally:
            if sys.path and sys.path[0] == str(PLUGIN_DIR):
                sys.path.pop(0)

        result = validate_plugin_contract(PLUGIN_DIR)
        self.assertEqual(result["id"], "huggingface")
        self.assertEqual(result["status"], "passed")


if __name__ == "__main__":
    unittest.main()
