"""The same calls on copies of one database, answered by Python and by Rust, give the same answers.

Add calls to `calls`. The Rust half is `control_plane/local_rpc_tests.rs::answers_for_python`.
"""
import base64
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from engine import file_types
from engine.db import TaskStore
from engine.extractor_index import load_extractor_index
from engine.fallback import source_fingerprint
from engine.secrets import InMemorySecretBackend, SecretManager
from engine.shortlinks import load_catalog
from tests.fixtures import installs_stand_in, vpn_stand_in
from tests.fixtures.seam_harness import EngineSeamHarness

ROOT = Path(__file__).parents[1]
ARCHIVES = ROOT / "tests" / "fixtures" / "archives"
NOW_KEYS = {"duration_seconds", "updated_at", "checked_at", "cli_path"}  # the moment of asking


HTML = {"Content-Type": "text/html; charset=utf-8"}
LOOKS = {  # what a server answers, for the Add window's look at a link
    "titled": (b"<html><head><title>\n A &amp; B: <b>&#8220;C?*&#8221; \xc3\xbc </title>", 200, HTML),
    "russian": ("<title>\u041c\u0438\u0440</title>".encode("cp1251"), 200, {"Content-Type": "text/html; charset=windows-1251"}),
    "untitled": (b"<html>", 200, {"Content-Type": "text/html"}),
    "long": (b"<title>" + b"word " * 60 + b"</title>", 200, HTML),
    "one-byte": (b"<", 206, {**HTML, "Content-Range": "bytes 0-0/9000"}),
    "moved": (b"", 302, {"Location": "/look/titled?a=1"}), "titled?a=1": (b"<title>Moved</title>", 200, HTML),
    "to-host": (b"", 302, {"Location": "/look/untitled"}), "round": (b"", 302, {"Location": "/look/round"}),
    "gone.zip": (b"<title>Not found</title>", 404, HTML), "gone": (b"no", 404, {"Content-Type": "text/plain"}), "blocked.rar": (b"<title>Wait</title>", 403, HTML), "locked.bin": (b"<title>Error response</title>", 401, HTML),
    "named": (b"x" * 50, 200, {"Content-Type": "application/octet-stream", "Content-Disposition": "attachment; filename*=UTF-8''%C3%BC%20b.zip"}),
    "utf8": (b"x", 200, {"Content-Type": "text/html", "Content-Disposition": 'attachment; filename="a.html"'}), "untyped": (b"x" * 9, 200, {}),
    "dir%20a/caf%C3%A9.xyz": (b"x" * 9, 200, {"Content-Type": "audio/x-odd"}),
    "feed": (b'<?xml version="1.0"?><!-- a --><rss version="2.0">', 200, {"Content-Type": "application/rss+xml"}),
    "plain.xml": (b"<other/>", 200, {"Content-Type": "text/xml"}), "bucket": (b"<ListBucketResult><Name>b</Name>", 200, {"Content-Type": "application/xml"}),
    "listing": (b"<html><title>Index of /pub</title><h1>", 200, HTML)}


class Files(BaseHTTPRequestHandler):
    """Serves the test's folder in pieces; below /whole/ only whole files, as some servers do."""
    folder: Path

    def do_HEAD(self):
        name = self.path.lstrip("/")
        path = self.folder / name.removeprefix("whole/")
        if path.is_file():
            self.send_response(200)
            self.send_header("Content-Length", str(path.stat().st_size))
            if not name.startswith("whole/"):
                self.send_header("Accept-Ranges", "bytes")
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
        self.end_headers()

    def of_a_provider(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        status, told = vpn_stand_in.answer(self.command, self.path.removeprefix("/vpn/"), self.headers, body)
        if isinstance(told, bytes):  # a file, whole or a part of it
            return self.answer(told, status, installs_stand_in.head(self.path, self.headers) if status == 206 else {})
        self.answer(vpn_stand_in.text_of(self.path, told).encode(), status, {"Content-Type": "application/json"})

    do_POST = do_PATCH = do_DELETE = of_a_provider

    def do_GET(self):
        if self.path.startswith("/vpn/"):
            return self.of_a_provider()
        if self.path.startswith("http://from-"):  # a proxy with an address of its own
            address = self.path.removeprefix("http://from-").split(".")[0]
            return self.answer(json.dumps({"ip": f"192.0.2.{address}"}).encode(), 200, {"Content-Type": "application/json"})
        if self.path.startswith("http://"):  # asked as a proxy
            signed_in = "Proxy-Authorization" in self.headers
            self.answer(b"" if signed_in else b'{"origin":"192.0.2.7","ip":"192.0.2.8"}', 407 if signed_in else 200, {"Content-Type": "application/json"})
            return
        name = self.path.lstrip("/")
        path = self.folder / name.removeprefix("whole/")
        if name.startswith("look/"):
            return self.answer(*LOOKS.get(name.removeprefix("look/"), (b"", 404, {})))
        if name == "page":
            data, status, extra = b"<html>", 200, {"Content-Type": "text/html"}
        elif not path.is_file():
            data, status, extra = b"", 404, {}
        elif name.startswith("whole/") or "Range" not in self.headers:
            data, status, extra = path.read_bytes(), 200, {}
        else:
            whole = path.read_bytes()
            first, last = self.headers["Range"].removeprefix("bytes=").split("-")
            data = whole[int(first):int(last) + 1]
            status, extra = 206, {"Content-Range": f"bytes {first}-{int(first) + len(data) - 1}/{len(whole)}"}
        self.answer(data, status, {"Content-Type": "application/json", **extra} if name.endswith(".json") else extra)

    def answer(self, data, status, extra):
        self.send_response(status)
        for key, value in {**extra, "Content-Length": str(len(data))}.items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(data)
        except ConnectionError:
            pass  # the reader had enough

    def log_message(self, *_):
        pass


def pack(files: Path) -> None:
    """Archives of every kind, and an unpacked download with some inside."""
    with zipfile.ZipFile(files / "mixed.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("read me.txt", "hello " * 5000)
        z.writestr("dir/", "")
        z.writestr("dir/ünï.bin", os.urandom(300_000))
        z.writestr("dir/stored.bin", os.urandom(70_000), zipfile.ZIP_STORED)
        with z.open("streamed.txt", "w", force_zip64=True) as streamed:
            streamed.write(b"line\n" * 1000)
    whole = (files / "mixed.zip").read_bytes()
    out = files / "out"
    (out / "deeper" / "too deep").mkdir(parents=True)
    for name, data in {"a.zip": whole, "notes.txt": b"x", "deeper/set.7z.001": b"x", "deeper/set.7z.003": b"x", "deeper/too deep/b.zip": whole,
                       "old.z01": b"x", "old.zip": whole, "bad.7z": b"not one", "movie.001": b"x"}.items():
        (out / name).write_bytes(data)
    shutil.copy(ARCHIVES / "crypted.rar", out)
    for rar in ARCHIVES.glob("*.rar"):
        shutil.copy(rar, files)


def seed(store: TaskStore, files: Path) -> None:
    db = store.db
    (files / "kept.bin").write_bytes(b"abc")
    for name, size in (("half", 500), ("again", 7)):  # Rust compares unfinished downloads with the disk when it starts
        (files / f"{name}.bin.part").write_bytes(b"x" * size)
    folder = str(files)

    def task(ident, url, state, done=0, **more):
        row = {"id": ident, "source_url": url, "destination": folder, "display_name": f"{ident}.bin", "state": state,
               "completed_bytes": done, **more}
        db.execute(f"INSERT INTO tasks({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))

    task("kept", "https://h.test/f.zip?utm_source=a", "completed", 3, finished_at=500.0, stage_history_json=json.dumps([
        {"to": "queued", "entered_at": 100.0}, {"to": "solving_captcha", "entered_at": 110.0, "detail": {"reason": "asked"}},
        {"to": "downloading", "entered_at": 200.5}, {"to": "completed", "entered_at": 500.0}]))
    pack(files)
    for ident, name in (("zipped", "mixed.zip"), ("locked", "crypted.rar"), ("broken", "kept.bin")):
        task(ident, f"https://h.test/{name}", "completed", 1, display_name=name)
    db.execute("INSERT INTO archive_jobs(id,task_id,input_path,output_directory,policy_json,state,operation,created_at,updated_at)"
               " VALUES ('j','zipped',?,?,'{}','completed','extract',1,1)", (str(files / "mixed.zip"), str(files / "out")))
    task("half", "https://h.test/f.zip", "paused", 500)
    task("lost", "https://h.test/f.zip", "completed", 900, finished_at=400.0)
    task("failed", "https://h.test/g.zip", "failed", 7, error="gone", finished_at=300.0)
    task("again", "https://h.test/g.zip", "paused", 7)
    task("chosen1", "https://h.test/album", "paused", selection_json='["b","a"]')
    task("chosen2", "https://h.test/album", "paused", selection_json='["a","b"]')
    task("chosen3", "https://h.test/album", "paused", selection_json='["c"]')
    media = {"media_options": {"quality": "720p", "url": "https://v.test/a?id=1&sig=%s", "token": "%s"}}
    for i in (1, 2):
        task(f"video{i}", "https://v.test/watch?v=1", "paused", browser_context_json=json.dumps(media) % (i, i))
    task("video3", "https://v.test/watch?v=1", "paused", browser_context_json='{"media_options":{"quality":"480p"}}')

    # One file on several hosts, stopped by the first.
    links = [{"url": u, **more} for u, more in [
        ("https://www.mediafire.com/file/abc/f.bin/file", {}), ("https://pixeldrain.com/u/abc", {}), ("https://gofile.io/d/x1", {"found_on": "https://p.test"}),
        ("https://nowhere.test/page", {}), ("https://nowhere.test/f.zip?utm_source=a", {}), ("https://go.test/r/1", {"host": "www.1fichier.com"}),
        ("https://go.test/r/2", {"followable": True}), ("ftp://x.test/f.zip", {}), ("https://pixeldrain.com/u/def", {}), ("https://rests.test/f.zip", {})]]
    task("stuck", "https://stopped.test/f", "needs_user", display_name="Same.bin", size=1234, user_action="turnstile", alternates_json=json.dumps(links[:3]))
    task("same", "https://1fichier.com/?abc", "paused", display_name="same.bin", size=1234, alternates_json=json.dumps(links[1:]))
    task("other size", "https://1fichier.com/?abd", "paused", display_name="same.bin", size=1235)
    for url, plugin in (("https://gofile.io/d/x1", "gofile"), ("https://nowhere.test/f.zip", "generic")):
        db.execute("INSERT INTO provider_attempts VALUES ('stuck',?,?,'direct','failed',NULL,NULL,1,1,NULL)", (source_fingerprint(url), plugin))

    for at, (old, new, why) in enumerate([("queued", "downloading", None), ("downloading", "paused", "you"), ("downloading", "paused", "you"),
                                          ("paused", "retrying", "HTTP 503"), ("retrying", "failed", "gone")]):
        for ident in ("kept", "failed"):
            db.execute("INSERT INTO task_transitions(task_id,revision,from_state,to_state,event_type,reason,created_at) VALUES (?,?,?,?,?,?,?)",
                       (ident, at, old, new, "x", why, 120.0 + at))
    for i, (kind, status, solver, params, ended) in enumerate([
            ("CaptchaType.turnstile", "solved", "clearcote", {"page_url": "https://p.test/a?token=x&b=1", "host": "p.test"}, 130.0),
            ("recaptcha_v2", "failed", "my_own_solver", {"browser_engine": "camoufox"}, 140.0),
            ("hcaptcha", "pending", None, {}, None), ("strange_kind", "skipped", None, {"group_id": "g"}, 150.0)]):
        db.execute("INSERT INTO captcha_challenges(id,task_id,provider_id,captcha_type,status,params_json,solver_id,error,created_at,expires_at,resolved_at)"
                   " VALUES (?,?,?,?,?,?,?,?,?,?,?)", (f"c{i}", "kept", "p", kind, status, json.dumps(params), solver,
                                                       "no" if status == "failed" else None, 112.0 + i, 190.0, ended))
    life = {"state": "manual_required", "generation": 2, "reason": "asked", "updated_at": 5.0, "history": []}
    for ident, on, params in (("open", "chosen1", {"page_url": "ftp://p.test/a", "lifecycle": life}), ("picture", "failed", {"image_data": "x", "lifecycle": life}),
                              ("closed", "failed", {"page_url": "https://p.test/", "lifecycle": {**life, "state": "expired"}})):
        db.execute("INSERT INTO captcha_challenges(id,task_id,provider_id,captcha_type,status,params_json,timeout_seconds,created_at,expires_at)"
                   " VALUES (?,?,'p','turnstile',?,?,90,1,9e9)", (ident, on, "expired" if ident == "closed" else "pending", json.dumps(params)))
    for hop, (host, state, error) in enumerate([("s.test", "resolved", None), ("t.test", "failed", "blocked")]):
        db.execute("INSERT INTO shortlink_chains VALUES (?,?,?,?,?,?,?,?)", ("kept", hop, "h", host, "sl", state, error, 160.0 + hop))
    for i, (outcome, code, error) in enumerate([("resolved", 200, None), ("failed", 404, None), ("rate_limited", 429, "slow down"), ("", None, None)]):
        db.execute("INSERT INTO provider_attempts VALUES (?,?,?,?,?,?,?,?,?,?)",
                   ("kept", f"f{i}", f"prov{i}", "direct", outcome, code, None, 170.0 + i, 175.0 if i else None, error))
    for i, (level, stage) in enumerate([("WARN", "transfer"), ("error", "state"), ("info", "transfer"), ("Error", "archive")]):
        db.execute("INSERT INTO diagnostic_logs(task_id,level,stage,message,created_at) VALUES (?,?,?,?,?)", ("kept", level, stage, "m" * 300, 180.0 + i))
    db.commit()


def account_calls():
    ref = "keychain://mossdl-test-nothing-here"
    yield "save_account", {"id": "a", "provider_id": "mega", "credential_ref": ref}
    yield "save_account", {"id": "b", "provider_id": "mega", "credential_ref": ref, "label": "B", "priority": 5, "quota_bytes": 10, "used_bytes": 3,
                           "health": {"x": [1]}, "config": {"y": None}, "scope": ["s"], "enabled": 1}
    yield "save_account", {"id": "c", "provider_id": "mega", "credential_ref": "secret://c", "state": "healthy", "enabled": False}
    yield "save_account", {"id": "d", "provider_id": "mega", "credential_ref": ref, "priority": 9, "expires_at": 5.0}
    yield "save_account", {"id": "d2", "provider_id": "mega", "credential_ref": "plain"}
    yield "save_account", {"id": "d3", "provider_id": "mega"}
    yield "account_create", {"id": "e", "provider_id": "mega", "credential_ref": ref, "label": None}
    yield "account_create", {"provider_id": "mega"}
    yield "account_create", {"provider_id": "mega", "secret_value": " "}
    yield "account_update", {"id": "e", "provider_id": "mega", "credential_ref": ref, "quota_bytes": 5, "used_bytes": 5, "priority": 7}
    yield "list_accounts", {}
    for more in ({}, {"account_id": "a"}, {"account_id": "c"}, {"account_id": "d"}):
        yield "account_select", {"provider_id": "mega", **more}
    yield "account_select", {"provider_id": "nobody"}
    yield "refresh_account", {"account_id": "a"}
    yield "refresh_account", {"account_id": "never"}
    yield "account_delete", {"account_id": "b"}
    yield "account_delete", {"account_id": "b"}
    yield "list_accounts", {"provider_id": "mega"}
    yield "google_oauth_get_auth_url", {}
    yield "google_oauth_get_auth_url", {"client_id": "a b/c~*&é", "redirect_uri": "http://127.0.0.1:1/x?y"}
    yield "debrid_unlock", {"url": "https://h.test/a"}
    yield "debrid_unlock", {"url": "nonsense://"}


def explore_calls(web: str):
    yield "urls_extract", {"text": "Download https://example.com/a.zip?utm_source=x and (example.org/b.tar.gz)."}
    yield "urls_extract", {"text": "no links here, just setup.zip"}
    yield "hosts_refusing", {"hosts": ["stopped.test", "www.stopped.test", "rests.test", "ok.test"]}
    yield "shortlink_catalog", {}
    yield "shortlink_list_supported_hosts", {}
    yield "list_shortlink_chain", {"task_id": "kept"}
    yield "list_shortlink_chain", {"task_id": "none"}
    yield "explore_search_cancel", {"explore_progress_id": "not-running"}
    yield "probe_links", {"urls": [f"{web}/mixed.zip", f"{web}/whole/mixed.zip"]}


def route_calls(files: Path, web: str):
    (files / "ip.json").write_text('{"ip":"192.0.2.1"}', encoding="utf-8")
    key, other = base64.b64encode(b"k" * 32).decode(), base64.b64encode(b"o" * 32).decode()
    good = "\r\n".join(["\ufeff[interface]", f"privatekey = {key} # mine", "Address=10.0.0.2/32", "Address = fd00::1/128", "DNS=1.1.1.1", "MTU=1280",
                        "; note", "PostUp=a;b", "[Peer]", f"PublicKey={other}", "AllowedIPs=0.0.0.0/0", "allowedips=::/0", "Endpoint=[::1]:51820",
                        "Odd Key=1", "[Other]", "Endpoint=x:1", ""])
    yield "route_import_wireguard", {"conf_text": good}
    yield "route_import_wireguard", {"conf_text": good + f"[Peer]\nPublicKey={key}\nPresharedKey={key}\nEndpoint=h.test:1"}
    for old, new in [(key, "your-key"), (key, "short"), (key, ""), ("10.0.0.2/32", "10.0.0.300"), ("[Peer]", "[Pear]"), ("[::1]:51820", "::1"),
                     ("[::1]:51820", "h:0"), ("[::1]:51820", "h:65536"), ("[::1]:51820", ""), (other, "no"), (other, "")]:
        yield "route_import_wireguard", {"conf_text": good.replace(old, new)}
    yield "route_import_wireguard", {"conf_text": good + f"[Peer]\nPublicKey={key}\nPresharedKey=no\nEndpoint=h.test:1"}
    yield "route_import_wireguard", {}
    yield "tunnel_status", {}
    yield "route_save_wireguard", {"id": "wg", "conf_text": good, "region": "Home"}
    yield "route_save_wireguard", {"id": "wg", "conf_text": good}
    yield "route_save_wireguard", {"id": "app", "conf_text": good, "tunnel": "system"}
    yield "route_save_wireguard", {"id": "bad", "conf_text": good, "tunnel": "else"}
    yield "route_save_wireguard", {"id": " ", "conf_text": good}
    yield "route_save_wireguard", {"id": "bad", "conf_text": "nothing"}
    proxy, nobody = web.removeprefix("http://"), "127.0.0.1:9"
    for route in ({"id": "direct", "kind": "direct", "healthcheck_url": f"{web}/ip.json"},
                  {"id": "plain", "kind": "http_proxy", "endpoint": web, "healthcheck_url": "http://h.test/ip"},
                  {"id": "nobody", "kind": "socks5", "endpoint": f"socks5://{nobody}"}, {"id": "sys-nosuchvpn", "kind": "system_vpn"}):
        yield "route_save", route
        yield "route_health", {"profile_id": route["id"]}
    yield "route_health", {"profile_id": "never"}
    yield "route_list", {}
    for gone in ("wg", "app", "wg", "direct"):
        yield "route_delete", {"profile_id": gone}
    yield "route_list", {}
    for endpoint, kind in ((proxy, None), (web, "http_proxy"), (f"http://a:b@{proxy}", "http_proxy"), (nobody, "http_proxy"), (nobody, "socks5"),
                           ("", "http_proxy"), (proxy, "strange")):
        yield "routes_test_proxy_download", {"endpoint": endpoint, **({"kind": kind} if kind else {})}


def captcha_calls(web: str):
    yield "captcha_get_config", {}
    for solver in ({"id": "twocaptcha", "api_key": " 0123456789abcdef "}, {"id": "anticaptcha", "api_key": "short", "priority": 5}, {"id": "twocaptcha", "enabled": False},
                   {"id": "capmonster", "api_key": "wrong"}, {"id": "audio_speech", "speech_service": "google"}, {"id": "audio_speech", "api_key": "google-key-1"},
                   {"id": "flaresolverr", "enabled": True}, {"id": "ddddocr", "enabled": False}, {"id": "nobody", "enabled": True}, {"id": "twocaptcha", "api_key": " "}):
        yield "captcha_set_config", {"config": {"solvers": [solver]}}
    yield "captcha_set_config", {"sound_enabled": True, "auto_skip_timeout": False}
    yield "captcha_get_config", {}
    for solver in ("twocaptcha", "anticaptcha", "capmonster", "local_ocr"):
        yield "captcha_check_balance", {"solver_id": solver}
    yield "flaresolverr_configure", {"endpoint": f"{web}/whole/"}
    yield "flaresolverr_check_health", {}
    yield "flaresolverr_configure", {"endpoint": "http://127.0.0.1:9"}
    yield "flaresolverr_check_health", {}
    yield "captcha_list_pending", {}
    yield "captcha_list_pending", {"task_id": "failed"}
    yield "captcha_get_active_ui", {}
    for ident in ("open", "closed", "never"):
        yield "captcha_get_challenge", {"challenge_id": ident}
        yield "captcha_handoff_open", {"challenge_id": ident}
        yield "captcha_handoff_open", {"challenge_id": ident, "generation": 1}
    yield "captcha_solve", {"challenge_id": "open", "generation": 1}
    yield "captcha_solve", {"challenge_id": "open", "solution": {}}
    yield "captcha_solve", {"challenge_id": "picture", "generation": 2, "solution": {"token": ""}}
    yield "captcha_skip", {"challenge_id": "open", "generation": 1}
    yield "captcha_skip", {"challenge_id": "open", "generation": 2, "scope": "single"}
    yield "captcha_skip", {"challenge_id": "open", "generation": 2}
    yield "captcha_skip", {"challenge_id": "never"}
    yield "captcha_get_challenge", {"challenge_id": "open"}
    yield "captcha_list_pending", {}


def sites() -> list[str]:
    """An address of every kind on every site that a plugin, yt-dlp or gallery-dl knows, and some that only look like it."""
    index, manifests = load_extractor_index(), json.loads((ROOT / "plugins" / "plugins_index.json").read_text(encoding="utf-8"))["plugins"]
    hosts = {host.replace("*", "x") for plugin in manifests for host in plugin["manifest"].get("hosts") or [] if host != "*"}
    paths = ("", "/", "/abc", "/file/abc/x", "/folder/abc", "/d/abc", "/u/abc", "/abcdefghijkl/f.rar", "/watch?v=1", "/redirect?q=https://a.test", "/album/x")
    media = sorted(index["ytdlp_hosts"] | index["gallerydl_hosts"])
    odd = ["https://my.bandcamp.com/track/a", "https://youtu.be/abc", "https://bit.ly/abc", "https://bit.ly/one-two-three-four", "https://nobody.test/a",
           "https://notyoutube.com/watch?v=1", "http://WWW.YouTube.com/Shorts/x", "https://steamcommunity.com/linkfilter/?u=x"]
    return [f"https://{host}{path}" for host in sorted(hosts) for path in paths] + [f"https://{host}{path}" for host in media for path in ("/", "/abc/def")] + odd


def owner(service, url: str, catalog: dict):
    """What `analyze_link` says before it goes to the web."""
    def stop(_url):
        raise InterruptedError
    from engine import intake_analysis, media_extractor
    from engine.shortlinks import is_catalogued, is_path_scoped_shortlink, reads_like_page
    asked = []

    def media(link):
        from engine.extractor_index import lookup_url
        asked.append(lookup_url(link)["ytdlp"] and not is_path_scoped_shortlink(link) and not media_extractor._fast_media_host_match(link))
        return media_extractor._fast_media_host_match(link)
    try:
        found = intake_analysis.analyze_link(url, inspect=service.plugins.inspect_url, is_shortlink=lambda _: False, unwrap_shortlink=stop, probe=stop, media_can_handle=media)
    except InterruptedError:
        found = is_catalogued(url, catalog) and not reads_like_page(url, catalog)
    return "only_yt_dlp_knows" if any(asked) else {**found, "url": url} if isinstance(found, dict) else found


def file_links() -> list[str]:
    """A link to a file of every known type, and some whose name is written in another way."""
    kinds = set(file_types.EXTENSIONS) | file_types._UNCATEGORIZED | file_types._DOMAIN_LIKE | file_types._UNFINISHED | file_types.WEB_PAGE_EXTENSIONS
    return [f"https://h.test/a/x.{kind}" for kind in sorted(kinds)] + [
        "https://h.test/a.7z.001", "https://h.test/app-1.250", "https://h.test/v#x.zip", "https://h.test/a.b#x.zip", "https://h.test/a.zip/", "https://h.test/",
        "https://h.test/get?file=a.zip", "https://h.test/A%20b.ZIP?x=1", "https://h.test/a.zip.part", "magnet:?x=a.zip", "https://h.test/a%20(1).rar"]


def link_calls(web: str):
    yield "owners", {"urls": sites()}
    yield "file_links", {"urls": file_links()}
    for name in LOOKS:
        yield "intake_analyze", {"url": f"{web}/look/{name}"}
    packed = base64.b64encode(f"AA{web}/look/named?utm_source=aZZ".encode()).decode()
    for url in (f" {web}/look/titled?utm_source=x ", f"{web.removeprefix('http:')}/look/titled", f"thunder://{packed}", "thunder://bm8=", "flashget://!",
                "MAGNET:?xt=urn:btih:a", "ftp://h.test/a.zip", "file:///c:/a", "https://a:b@h.test/", "", "https://", "http://127.0.0.1:9/a", f"{web}/none/", f"{web}/mixed.zip"):
        yield "intake_analyze", {"url": url}


def calls(files: Path, web: str):
    yield from link_calls(web)
    yield from captcha_calls(web)
    yield from account_calls()
    yield from route_calls(files, web)
    yield from vpn_stand_in.calls(web)
    yield from installs_stand_in.calls(web)
    yield from explore_calls(web)
    kept, missing, page = str(files / "kept.bin"), str(files / "none.bin"), str(files / "page.bin")
    (files / "page.bin").write_bytes(b"  <HTML><body>")
    yield from ((("task_timeline", {"id": ident})) for ident in ("kept", "half", "failed", "never"))
    yield "duplicate_tasks", {}
    yield "use_as_other_host", {"id": "other size", "into": "stuck"}
    yield "use_as_other_host", {"id": "stuck", "into": "stuck"}
    yield "use_as_other_host", {"id": "never", "into": "stuck"}
    yield "switch_task_host", {"id": "half", "host": "pixeldrain.com"}
    yield "switch_task_host", {"id": "stuck", "host": "stopped.test"}
    yield "use_as_other_host", {"id": "same", "into": "stuck"}
    yield "captcha_history", {"limit": 10}
    for more in ({}, {"expected_size": 3}, {"expected_size": 4}, {"expected_checksum": "00"}, {"algorithm": "md5"},
                 {"algorithm": "sha1", "expected_checksum": "A9993E364706816ABA3E25717850C26C9CD0D89D"}, {"task_id": "kept"}):
        yield "verify_download", {"path": kept, **more}
    yield "verify_download", {"path": missing}
    for kind in (None, "text/html; charset=utf-8", "text/plain"):
        yield "verify_download", {"path": page, "content_type": kind}
    for ident in ("zipped", "locked", "broken", "none"):
        yield "archive_preview", {"task_ids": [ident]}
    names = [["mixed.zip"], *([r.name] for r in sorted(ARCHIVES.glob("*.rar"))), ["parts.part1.rar", "parts.part2.rar"], ["kept.bin"], ["none.zip"],
             ["page"], ["whole/mixed.zip"]]
    for parts in names:
        yield "archive_preview", {"links": [{"url": f"{web}/{name}", "referrer": f"{web}/list"} for name in parts]}
    yield "archive_preview", {"links": []}
    yield "archive_preview", {"links": [{"url": "ftp://h.test/a.zip"}]}
    yield "archive_inner_list", {"task_id": "zipped"}
    yield "archive_inner_list", {"task_id": "locked"}
    for paths in (["read me.txt", "dir/ünï.bin", "streamed.txt"], ["dir\\stored.bin"], ["not there"], []):
        yield "archive_extract_remote_zip", {"url": f"{web}/mixed.zip", "target_dir": str(files / "TAKEN"), "selected_paths": paths}
    yield "archive_extract_remote_zip", {"url": f"{web}/whole/mixed.zip", "target_dir": str(files / "TAKEN"), "selected_paths": ["read me.txt"]}
    yield "remove_duplicate_tasks", {"ids": ["half", "again", "video3"]}
    yield "duplicate_tasks", {}


def comparable(answer, method):
    if method == "verify_download" and isinstance(answer, dict):
        answer = {**answer, "metadata": {}}  # Python adds a guess of the file type that nothing shows
    if method == "archive_extract_remote_zip" and isinstance(answer, dict):
        answer = {k: answer[k] for k in ("extracted", "skipped", "total_archive_bytes")}  # how many requests it took is each side's own
    if method == "archive_preview" and isinstance(answer, dict) and "read_bytes" in answer:
        answer = {**answer, "read_bytes": answer["read_bytes"] > 0}
    if method == "route_health" and isinstance(answer, dict):
        answer = {**answer, "checked_at": 0, "error": (answer.get("error") or "").split(" (")[0]}  # the system's own words differ
    if method == "routes_test_proxy_download" and isinstance(answer, dict):
        # Python shows its library's words where Rust says it plainly.
        own = {"Nothing answers at this address": "no proxy", "the proxy address is not valid": "no proxy", "<urlopen error no host given>": "no proxy"}
        error = str(answer.get("error"))
        answer = {**answer, "latency_ms": 0, "error": "no proxy" if error.startswith("Error connecting to SOCKS5") else own.get(error, error)}
    if method == "intake_analyze" and isinstance(answer, dict) and answer["kind"] == "unknown":
        answer = {**answer, "message": answer["message"].split(":")[0]}  # the library's own words
    if method == "captcha_history" and isinstance(answer, list):  # one was skipped a moment ago
        answer = [{**row, "resolved_at": min(row.get("resolved_at") or 0, 1e9), "duration_seconds": None} for row in answer]
    if method in {"captcha_list_pending", "captcha_get_challenge"}:
        rows = [answer] if isinstance(answer, dict) else answer if isinstance(answer, list) else []
        for row in rows:  # the clock, and a page that only the engine serves
            row.update(time_remaining=0, resolved_at=bool(row["resolved_at"]), loopback_url=None)
            row["params"]["lifecycle"].update(updated_at=0, history=[{**step, "at": 0} for step in row["params"]["lifecycle"]["history"]])
    if method in installs_stand_in.CALLS and isinstance(answer, dict):
        answer = installs_stand_in.comparable(answer)
    if method == "ui_settings_update" and isinstance(answer, dict):
        return "saved"  # Python answers before it has settled the route, Rust after; what is stored is asked for next
    if method == "ui_settings_get" and isinstance(answer, dict):
        answer = {**answer, "general": {**answer["general"], "savePath": ""}}  # each side's own folder
    if method.startswith("route_save") and isinstance(answer, dict):
        answer = {**answer, "credential_ref": (answer.get("credential_ref") or "").rsplit("/", 1)[0]}  # each side makes its own
    if method == "route_list" and isinstance(answer, list):
        answer = [comparable(route, "route_save") for route in answer]
    if isinstance(answer, dict) and isinstance(answer.get("health"), dict):
        answer = {**answer, "health": comparable(answer["health"], "route_health")}
    if isinstance(answer, dict) and isinstance(answer.get("route"), dict):
        answer = {**answer, "route": comparable(answer["route"], "route_save")}
    if method == "route_list_active_pool" and isinstance(answer, list):
        answer = [{**row, "profile": comparable(row["profile"], "route_save")} for row in answer]
    if method == "archive_inner_list" and isinstance(answer, dict):
        answer = {**answer, "archives": [{**a, "error": bool(a.get("error"))} for a in answer["archives"]]}
    if method == "probe_links" and isinstance(answer, dict) and isinstance(answer.get("outcomes"), list):
        answer = {
            **answer,
            "outcomes": [{k: v for k, v in o.items() if k != "latency_ms"} for o in answer["outcomes"]],
        }
    if isinstance(answer, dict):
        return {k: None if k in NOW_KEYS else comparable(v, "") for k, v in answer.items()}
    if isinstance(answer, list):
        return [comparable(v, "") for v in answer]
    return round(answer, 3) if isinstance(answer, float) else answer


class SameAnswers(unittest.TestCase):
    maxDiff = None

    def test_every_call(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
            base, files = Path(temp), Path(temp) / "files"
            files.mkdir()
            store = TaskStore(base / "seed" / "downloads.sqlite3")
            seed(store, files)
            store.close()
            for side in ("python", "rust"):
                shutil.copytree(base / "seed", base / side)
            Files.folder = files
            server = ThreadingHTTPServer(("127.0.0.1", 0), Files)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            web = f"http://127.0.0.1:{server.server_port}"
            asked = list(calls(files, web))
            ours, catalog = [], load_catalog()
            with installs_stand_in.for_python(base / "python-solvers"), vpn_stand_in.for_python(vpn_stand_in.programs(base / "python-vpn"), web), EngineSeamHarness(base / "python") as harness:
                harness.service.secrets = SecretManager(InMemorySecretBackend())
                for method, params in asked:
                    if method == "file_links":
                        ours.append([file_types.is_file_link(url) for url in params["urls"]])
                        continue
                    if method == "owners":
                        ours.append([owner(harness.service, url, catalog) for url in params["urls"]])
                        continue
                    try:
                        ours.append(json.loads(json.dumps(harness.service.dispatch(method, dict(params)))))
                    except Exception:
                        ours.append("error")
            taken = [(p.relative_to(files).as_posix(), p.read_bytes()) for p in sorted((files / "TAKEN").rglob("*")) if p.is_file()]
            shutil.rmtree(files / "TAKEN")
            (base / "calls.json").write_text(json.dumps(asked), encoding="utf-8")
            run = subprocess.run(
                ["cargo", "test", "-q", "-p", "mossdl-control-plane", "--lib", "answers_for_python", "--", "--ignored"],
                cwd=ROOT / "src-tauri", env={**os.environ, "MOSSDL_TEST_CALLS": str(base), "MOSSDL_EXPLORE_BROWSE": "rust", "MOSSDL_TEST_VPN_API": f"{web}/vpn", **installs_stand_in.for_rust(base / "rust-solvers"),
                                                    "MOSSDL_TEST_VPN_PROGRAMS": str(vpn_stand_in.programs(base / "rust-vpn"))}, capture_output=True, text=True, encoding="utf-8")
            self.assertEqual(run.returncode, 0, run.stdout[-3000:] + run.stderr[-3000:])
            theirs = json.loads((base / "answers.json").read_text(encoding="utf-8"))
            self.assertEqual(len(taken), 4)
            self.assertEqual(*[installs_stand_in.files(base / f"{side}-solvers") for side in ("python", "rust")])
            self.assertEqual(taken, [(p.relative_to(files).as_posix(), p.read_bytes()) for p in sorted((files / "TAKEN").rglob("*")) if p.is_file()])
            for (method, params), python, rust in zip(asked, ours, theirs, strict=True):
                if method in {"owners", "file_links"}:
                    self.assertEqual([(u, p, r) for u, p, r in zip(params["urls"], python, rust, strict=True) if p != r], [])
                    continue
                with self.subTest(method, params=params):
                    self.assertEqual(comparable(python, method), comparable(rust, method))


if __name__ == "__main__":
    unittest.main()
