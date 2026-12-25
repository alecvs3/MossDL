"""Owned SampleApp fixture. Only observable controls are valid benchmark actions."""
from __future__ import annotations

import html
import json
import random
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import product
from threading import Thread
from typing import Iterator

from .tasks import payload

_DIMENSIONS = (
    ("release", ("2.1", "2.0")),
    ("platform", ("Windows", "Linux")),
    ("architecture", ("x64", "arm64")),
)
_FORMATS = ("portable", "installer")


def _build(seed: int) -> tuple[dict, dict[str, bytes]]:
    """Return the exact transition graph rendered by both UIs and local inert files."""
    rng = random.Random(seed)
    graph = {}
    files = {}

    def opaque_id() -> str:
        return f"c{rng.getrandbits(96):024x}"

    def node(tokens: tuple, flat: bool = False) -> str:
        state_id = "static" if flat else ("start" if not tokens else opaque_id())
        controls = []
        if not flat and len(tokens) < len(_DIMENSIONS):
            step, values = _DIMENSIONS[len(tokens)]
            for value in values:
                controls.append({"label": value, "next": node((*tokens, value))})
        else:
            step = "static" if flat else "format"

            def download(label: str, body: bytes) -> None:
                path = f"/files/{opaque_id()}.zip"
                files[path] = body
                controls.append({"label": label, "href": path})

            choices = product(*(values for _, values in _DIMENSIONS)) if flat else [tokens]
            for triple in choices:
                for kind in _FORMATS:
                    body = payload(*triple, kind)
                    prefix = " ".join((*triple, kind)) if flat else kind
                    for mirror in ("A", "B"):
                        download(f"{prefix} Mirror {mirror}", body)
            # A valid ZIP with a different release, available outside the listed versions.
            if flat:
                download("1.9 Windows x64 portable Archive", payload("1.9", "Windows", "x64", "portable"))
            else:
                download("portable Archive 1.9", payload("1.9", tokens[1], tokens[2], "portable"))

        rng.shuffle(controls)
        for control in controls:
            control["id"] = opaque_id()
        graph[state_id] = {"step": step, "controls": controls}
        return state_id

    node(())
    node((), flat=True)
    return graph, files


_HEAD = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>SampleApp downloads</title>
<style>
body{font:16px system-ui;margin:2rem auto;max-width:1050px}
main{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(290px,1fr))}
button,a{font:inherit;background:#edf4fc;color:#123860;padding:8px;
border:1px solid #b0c2d4;border-radius:5px;text-align:center;cursor:pointer}
</style></head><body><h1>SampleApp downloads</h1>"""
_SCRIPT = """
const main = document.querySelector('main');
function render(id) {
    const state = graph[id];
    main.replaceChildren();
    for (const option of state.controls) {
        const el = document.createElement(option.href ? 'a' : 'button');
        el.id = option.id;
        el.textContent = option.label;
        if (option.href) {
            el.href = option.href;
            el.download = 'SampleApp.zip';
        } else {
            el.addEventListener('click', () => render(option.next));
        }
        main.appendChild(el);
    }
    main.dataset.step = state.step;
}
render('start');
"""


def _resources(seed: int) -> dict[str, bytes]:
    graph, resources = _build(seed)
    flat = graph.pop("static")["controls"]
    resources["/catalog.json"] = json.dumps(flat).encode()
    links = "".join(
        f'<a download="SampleApp.zip" id="{option["id"]}" href="{option["href"]}">'
        f'{html.escape(option["label"])}</a>' for option in flat
    )
    resources["/static"] = (_HEAD + f'<main data-step="static">{links}</main></body></html>').encode()
    resources["/dynamic"] = (_HEAD + '<main></main><script src="/app.js"></script></body></html>').encode()
    resources["/app.js"] = ("const graph = " + json.dumps(graph) + ";" + _SCRIPT).encode()
    return resources


@contextmanager
def serve(seed: int = 0) -> Iterator[str]:
    """Serve a closed, deterministic in-memory route table on an ephemeral loopback port."""
    with serve_resources(_resources(seed)) as origin:
        yield origin


@contextmanager
def serve_resources(resources: dict[str, bytes]) -> Iterator[str]:
    """Serve an in-memory owned fixture on loopback only."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.headers.get("Host") != authority or self.path not in resources:
                self.send_error(404)
                return
            body = resources[self.path]
            self.send_response(200)
            if self.path.endswith(".zip"):
                self.send_header("Content-Disposition", 'attachment; filename="SampleApp.zip"')
                self.send_header("Content-Type", "application/zip")
            elif self.path == "/catalog.json":
                self.send_header("Content-Type", "application/json")
            elif self.path == "/app.js":
                self.send_header("Content-Type", "text/javascript; charset=utf-8")
            else:
                self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            # Do not log request URLs in experiment output.
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        authority = f"127.0.0.1:{server.server_port}"
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://{authority}"
        finally:
            server.shutdown()
            thread.join()
