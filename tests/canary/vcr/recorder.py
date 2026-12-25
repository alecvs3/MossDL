"""VCR cassette recorder (live pass-through) and contract-fixture bootstrapper."""

from __future__ import annotations

import argparse
import base64
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from engine.plugin_catalog import load_manifest
from engine.provider_sdk import declared_operations, validate_operation_envelope

from .cassette import (
    CASSETTES_DIR,
    SCHEMA_VERSION,
    VCRCassette,
    VCRInteraction,
    VCRRequest,
    VCRResponse,
    save_cassette,
)
from .replay import PLUGINS_ROOT, REPO_ROOT, VCRReplaySession, isolated_plugin_call

INDEX_PATH = REPO_ROOT / "plugins" / "plugins_index.json"
_NOW_ISO = "2026-12-19T00:00:00Z"


def _inter(method: str, url: str, status: int, ctype: str, body: str | dict | list,
           final_url: str | None = None, hdrs: dict[str, str] | None = None) -> VCRInteraction:
    text = body if isinstance(body, str) else json.dumps(body, separators=(",", ":"))
    resp = VCRResponse(status=status, url=final_url or url, headers={"content-type": ctype, **(hdrs or {})}, body_text=text)
    return VCRInteraction(VCRRequest(method.upper(), url), resp)

def _og_html(prop: str, content: str) -> str:
    return f'<html><head><meta property="{prop}" content="{content}"></head></html>'

def _html(url: str, body: str, op: str = "resolve") -> dict[str, Any]:
    return {"op": op, "url": url, "ints": [_inter("GET", url, 200, "text/html; charset=utf-8", body)]}

def _json_spec(url: str, api: str, payload: Any) -> dict[str, Any]:
    return {"op": "resolve", "url": url, "ints": [_inter("GET", api, 200, "application/json", payload)]}

def _steps(url: str, ints: list[VCRInteraction], *, op: str = "resolve",
           match: list[str] | None = None, outcome: str | None = None, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"op": op, "url": url, "match": match or [url], "ints": ints, "outcome": outcome, "params": params}

def _locker_steps(url: str, dl_url: str, direct_url: str, link_attr: str = 'id="downloadbtn"') -> dict[str, Any]:
    return _steps(url, [
        _inter("GET", url, 200, "text/html", f'<a {link_attr} href="{direct_url}">DL</a>'),
        _inter("GET", dl_url, 206, "application/zip", "PK\x03\x04", hdrs={"content-range": "bytes 0-3/1024"}),
    ])


def _contract_specs() -> dict[str, dict[str, Any]]:
    """Per-plugin HTTP/DOM contract specs exercising every real hooks.<op> parser."""
    mf_b64 = base64.b64encode(b"https://download123.mediafire.com/abc/sample.zip").decode()
    gu_cfg = base64.b64encode(bytes(b ^ k for b, k in zip(b'{"videoUrl":"https://cdn.gupload.xyz/v/sample.mp4"}', b"G7#kP!2qZxV9mRwL" * 4))).decode()
    mega_key = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8"
    od_canon = "https://onedrive.live.com/?cid=123&id=123!456"
    od_tok = "u!" + base64.urlsafe_b64encode(od_canon.encode()).decode().rstrip("=")
    return {
        "1fichier": _html("https://1fichier.com/?abc123", '<a href="https://1fichier.com/dl/abc123/sample.bin">Download</a>'),
        "anontransfer": _html("https://anontransfer.com/file/abc123", '<a href="/download/abc123/sample.zip">Download</a>'),
        "archive_org": _json_spec("https://archive.org/details/sample_item", "https://archive.org/metadata/sample_item",
                                  {"files": [{"name": "sample.zip", "size": "2048", "md5": "d41d8cd98f00b204e9800998ecf8427e"}]}),
        "bandcamp": _html("https://artist.bandcamp.com/track/sample",
                          '<div data-tralbum="{&quot;trackinfo&quot;:[{&quot;id&quot;:1,&quot;title&quot;:&quot;track.mp3&quot;,&quot;file&quot;:{&quot;mp3-128&quot;:&quot;https://t4.bcbits.com/stream/sample.mp3&quot;}}]}"></div>'),
        "box": _html("https://app.box.com/s/samplehash", '<a href="https://app.box.com/shared/static/sample.zip">Download</a>'),
        "bunkr": _html("https://bunkr.cr/v/abc123", '<a class="ic-download-01" href="https://cdn.bunkr.cr/sample.mp4">DL</a>'),
        "buzzheavier": _steps("https://buzzheavier.com/f/sample123", [
            _inter("GET", "https://buzzheavier.com/f/sample123", 200, "text/html", '<a class="download-btn" hx-get="/f/sample123/dl">DL</a>'),
            _inter("GET", "https://buzzheavier.com/f/sample123/dl", 200, "text/plain", "", hdrs={"hx-redirect": "https://dl.buzzheavier.com/sample.zip"}),
        ]),
        "catbox": _steps("https://files.catbox.moe/sample.mp4", []),
        "chevereto_generic": _html("https://demo.chevereto.com/image/abc", _og_html("og:image", "https://demo.chevereto.com/images/sample.jpg")),
        "cloud_mail_ru": _steps("https://cloud.mail.ru/public/abc1/xyz2", [
            _inter("GET", "https://cloud.mail.ru/api/v3/dispatcher", 200, "application/json", {"body": {"weblink_get": [{"url": "https://cld.mail.ru/public"}]}}),
            _inter("GET", "https://cloud.mail.ru/api/v4/public/list", 200, "application/json", {"type": "file", "name": "sample.zip", "size": 1024}),
        ]),
        "clyp_it": _json_spec("https://clyp.it/sampleaudio", "https://api.clyp.it/sampleaudio", {"Mp3Url": "https://a.clyp.it/sample.mp3", "Title": "sample"}),
        "cyberdrop": _html("https://cyberdrop.me/f/abc123", '<a href="https://files.cyberdrop.me/f/sample.zip">sample.zip</a>'),
        "cyberfile": _html("https://cyberfile.me/abc123", '<a href="https://cyberfile.me/download_token/abc123/sample.zip">DL</a>'),
        "dailymotion": _json_spec("https://www.dailymotion.com/video/x123abc", "https://www.dailymotion.com/player/metadata/video/x123abc",
                                  {"title": "sample_vid", "qualities": {"720": [{"url": "https://cdn.dailymotion.com/sample.mp4"}]}}),
        "datanodes": _steps("https://datanodes.to/abc123/sample.rar", [
            _inter("GET", "https://datanodes.to/abc123/sample.rar", 200, "text/html",
                   '<form><input name="op" value="download1"><input name="fname" value="sample.rar"><input name="rand" value="r1"></form>'),
            _inter("POST", "https://datanodes.to/download", 200, "text/html",
                   '<div rand="r2" dl-token="d1" data-sitekey="0x4AAA">Please wait 1 seconds</div>'),
        ], outcome="needs_user"),
        "discourse": _json_spec("https://forums.plex.tv/t/sample-topic/1234", "https://forums.plex.tv/t/1234.json",
                                {"post_stream": {"posts": [{"cooked": '<a href="/uploads/default/original/sample.zip">dl</a>'}]}}),
        "doodstream": _steps("https://doodstream.com/d/abc123", [
            _inter("GET", "https://doodstream.com/d/abc123", 200, "text/html", '<script>$.get("/pass_md5/abc/xyz");</script>'),
            _inter("GET", "https://doodstream.com/pass_md5/abc/xyz", 200, "text/plain", "https://cdn.doodstream.com/dl/"),
        ]),
        "dropbox": _steps("https://www.dropbox.com/s/sample123/archive.zip", []),
        "fileditch": _steps("https://fileditchfiles.me/file.php?f=abc", [
            _inter("GET", "https://fileditchfiles.me/file.php?f=abc", 200, "text/html; charset=utf-8", '<a class="btn-main" href="https://cdn.fileditch.com/sample.zip">DL</a>'),
            _inter("GET", "https://cdn.fileditch.com/sample.zip", 200, "application/zip", "PK"),
        ], match=["https://fileditchfiles.me/file.php?f=abc"]),
        "filemail": _json_spec("https://www.filemail.com/d/abc12345", "https://www.filemail.com/api/transfer/get",
                               {"transferid": "abc12345", "files": [{"fileid": "f1", "filename": "sample.zip", "filesize": 1024, "downloadurl": "https://dl.filemail.com/f1/sample.zip"}]}),
        "filester": _steps("https://filester.me/d/sample123", [_inter("POST", "https://filester.me/v2/api/public/download", 200, "application/json", {"server": "https://s1.filester.me", "file": "abc/sample.zip", "token": "t1"})]),
        "flickr": _html("https://www.flickr.com/photos/user/123456", _og_html("og:image", "https://live.staticflickr.com/123/sample.jpg")),
        "fuckingfast": _steps("https://fuckingfast.co/abc123#sample.zip", [
            _inter("GET", "https://fuckingfast.co/abc123#sample.zip", 200, "text/html", '<button class="link-button" hx-post="/dl/abc123">Download</button>'),
            _inter("POST", "https://fuckingfast.co/dl/abc123", 200, "text/plain", "", hdrs={"hx-redirect": "https://dl.fuckingfast.co/dl/sample.zip"}),
        ], match=["https://fuckingfast.co/abc123"]),
        "generic": _steps("https://cdn.example.com/files/sample.zip", [_inter("HEAD", "https://cdn.example.com/files/sample.zip", 200, "application/zip", "", hdrs={"content-length": "4096"})]),
        "giphy": _html("https://giphy.com/gifs/sample-123", _og_html("og:video", "https://media.giphy.com/media/sample/giphy.mp4")),
        "gofile": _steps("https://gofile.io/d/folder123", [
            _inter("POST", "https://api.gofile.io/accounts", 200, "application/json", {"status": "ok", "data": {"token": "gf_tok"}}),
            _inter("GET", "https://api.gofile.io/contents/folder123", 200, "application/json",
                   {"status": "ok", "data": {"type": "folder", "children": {"c1": {"id": "c1", "type": "file", "name": "sample.zip", "size": 2048, "link": "https://store1.gofile.io/download/c1/sample.zip"}}}}),
        ]),
        "google-drive": _steps("https://drive.google.com/file/d/1AbCdEfGhIjK/view", []),
        "gupload": _html("https://gupload.xyz/e/abc123", f"<script>var _cfg = 'v1~{gu_cfg}';</script>"),
        "huggingface": _json_spec("https://huggingface.co/owner/repo/tree/main", "https://huggingface.co/api/models/owner/repo/tree/main?recursive=true",
                                  [{"type": "file", "path": "model.safetensors", "size": 4096}]),
        "iceyfile": _html("https://iceyfile.com/abc123", '<a href="https://iceyfile.com/download_token/abc123/sample.zip">DL</a>'),
        "imagebam": _html("https://www.imagebam.com/view/MEABC", '<img class="main-image" src="https://images4.imagebam.com/sample.jpg">'),
        "imagepond": _html("https://imagepond.net/image/abc123", _og_html("og:image", "https://imagepond.net/images/sample.png")),
        "imagevenue": _html("https://www.imagevenue.com/ME123", '<img id="main-image" src="https://cdn-thumbs.imagevenue.com/sample.jpg">'),
        "imgbb": _html("https://ibb.co/abc123", _og_html("og:image", "https://i.ibb.co/abc123/sample.jpg")),
        "imgbox": _html("https://imgbox.com/abc123", '<img id="img" src="https://images2.imgbox.com/sample.jpg">'),
        "imglike": _html("https://imglike.com/img/abc123", _og_html("og:image", "https://imglike.com/images/sample.jpg")),
        "imgur": _html("https://imgur.com/gallery/abc123", _og_html("og:image", "https://i.imgur.com/abc123.jpg")),
        "imx_to": _html("https://imx.to/i/abc123", '<img class="centred" src="https://i006.imx.to/i/sample.jpg">'),
        "koofr": _json_spec("https://koofr.eu/links/sample-cid", "https://app.koofr.net/api/v2/public/links/sample-cid", {"type": "file", "name": "sample.zip", "size": 1024}),
        "krakenfiles": _html("https://krakenfiles.com/view/abc123/file.html", '<script>download_url: "https://krakenfiles.com/download/abc123"</script>'),
        "media": _steps("https://cdn.example.com/live/stream.m3u8", [
            _inter("GET", "https://cdn.example.com/live/stream.m3u8", 200, "application/vnd.apple.mpegurl", "#EXTM3U\n#EXT-X-VERSION:3\n#EXTINF:6.0,\nseg0.ts\n#EXT-X-ENDLIST\n")
        ], op="metadata", outcome="metadata"),
        "mediafire": _html("https://www.mediafire.com/file/abc123/sample.zip", f'<a id="downloadButton" data-scrambled-url="{mf_b64}" href="#">Download</a>'),
        "mega": _steps(f"https://mega.nz/file/abc12345#{mega_key}", [
            _inter("POST", "https://g.api.mega.co.nz/cs", 200, "application/json", [{"s": 1024, "g": "https://gfs.mega.co.nz/dl/sample"}]),
            _inter("POST", "https://g.api.mega.co.nz/cs", 200, "application/json", [{"s": 1024, "g": "https://gfs.mega.co.nz/dl/sample"}]),
        ]),
        "ddownload": _steps("https://ddownload.com/abc123def456/sample.rar", [
            _inter("GET", "https://ddownload.com/abc123def456/sample.rar", 200, "text/html",
                   """<form name="F1"><input type="hidden" name="rand" value="r1"><span id="countdownNum">30</span><div class="cf-turnstile" data-sitekey="0x4AAA"></div></form>"""),
        ], outcome="needs_user"),
        "filekeeper": _steps("https://filekeeper.net/abc123def456/sample.rar", [
            _inter("GET", "https://filekeeper.net/abc123def456/sample.rar", 200, "text/html",
                   """<p>File name</p><p>sample.rar</p><p>File size</p><p>1.0 MB</p><div id="download-countdown" data-countdown="0" data-code="abc123def456" data-has-captcha="false"></div>"""),
            _inter("POST", "https://filekeeper.net/download", 302, "text/html", "", hdrs={"location": "https://edge01.fetchio.cc/f/sample"}),
        ]),
        "akirabox": _steps("https://akirabox.to/abc123DEF456/file", [
            _inter("GET", "https://akirabox.to/abc123DEF456/file", 200, "text/html",
                   """<script>self.__next_f.push([1,"7:[{\\"file\\":{\\"id\\":\\"abc123DEF456\\",\\"name\\":\\"sample\\",\\"extension\\":\\"rar\\",\\"size\\":1024,\\"password\\":false},\\"limits\\":{\\"waitSeconds\\":0,\\"captcha\\":true}}]"])</script>"""),
        ], outcome="needs_user"),
        "rapidgator": _steps("https://rapidgator.net/file/0123456789abcdef0123456789abcdef/sample.rar.html", [
            _inter("GET", "https://rapidgator.net/file/0123456789abcdef0123456789abcdef/sample.rar.html", 200, "text/html",
                   "<title>Download file sample.rar</title>File size: <strong>4.11 GB</strong>"),
        ], outcome="needs_user"),
        "nitroflare": _steps("https://nitroflare.com/view/ABC123DEF456789/sample.zip", [
            _inter("GET", "https://nitroflare.com/api/v2/getFileInfo?files=ABC123DEF456789", 200, "text/html",
                   """{"type":"success","result":{"files":{"ABC123DEF456789":{"status":"online","name":"sample.zip","size":"1024","premiumOnly":true}}}}"""),
        ], outcome="provider_mapped_error"),
        "megaup": _steps("https://megaup.net/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/sample.rar", [
            _inter("GET", "https://megaup.net/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/sample.rar", 200, "text/html",
                   """<title>sample.rar - MegaUp</title>sample.rar (1.00 GB)<a href='https://download.megaup.net/?url=t1'>DL</a>"""),
            _inter("GET", "https://download.megaup.net/?url=t1", 403, "text/html", "<title>Just a moment...</title>"),
        ], outcome="needs_user"),
        "mixdrop": _html("https://mixdrop.co/f/abc123", '<script>MDCore.wurl = "//s-mx.mixdrop.co/v/sample.mp4";</script>'),
        "modrinth": _json_spec("https://modrinth.com/mod/sodium", "https://api.modrinth.com/v2/project/sodium/version",
                               [{"id": "v1", "files": [{"primary": True, "filename": "sodium.jar", "size": 5120, "url": "https://cdn.modrinth.com/data/sodium.jar"}]}]),
        "modsbase": _locker_steps("https://modsbase.com/abc123/mod.zip.html", "https://modsbase.com/files/abc123/mod.zip", "https://modsbase.com/files/abc123/mod.zip"),
        "modsfile": _locker_steps("https://modsfile.com/abc123/mod.zip.html", "https://modsfile.com/files/abc123/mod.zip", "https://modsfile.com/files/abc123/mod.zip"),
        "modsfire": _locker_steps("https://modsfire.com/abc123", "https://modsfire.com/d/abc123", "/d/abc123", 'class="download-button"'),
        "nova_storage": _json_spec("https://nova.storage/d/file123", "https://nova.storage/api/file/file123/info", {"name": "sample.bin", "size": 1024}),
        "odysee": _html("https://odysee.com/@channel:1/video:2", _og_html("og:video", "https://cdn.odysee.com/sample.mp4")),
        "onedrive": _steps("https://1drv.ms/u/s!AmgSampleToken", [
            _inter("GET", "https://1drv.ms/u/s!AmgSampleToken", 200, "text/html", "", final_url=od_canon),
            _inter("GET", f"https://api.onedrive.com/v1.0/shares/{od_tok}/driveItem?$expand=children", 200, "application/json",
                   {"id": "od1", "name": "sample.zip", "size": 2048, "file": {}, "@microsoft.graph.downloadUrl": "https://public.dm.files.1drv.com/sample.zip"}),
        ]),
        "owncloud": _steps("https://cloud.nextcloud.org/s/share123", []),
        "page": _html("https://example.com/downloads/", '<html><body><a href="/downloads/bundle.zip">bundle.zip</a></body></html>', op="extract_links"),
        "pcloud": _json_spec("https://pcloud.link/publink/show?code=abc123", "https://api.pcloud.com/showpublink?code=abc123",
                             {"metadata": {"isfolder": False, "name": "sample.zip", "size": 1024}, "hosts": ["p-fra.pcloud.com"], "path": "/dl/sample.zip"}),
        "pillowcase": _steps("https://pillowcase.su/f/abc123", []),
        "pinterest": _html("https://www.pinterest.com/pin/123456/", _og_html("og:image", "https://i.pinimg.com/originals/sample.jpg")),
        "pixeldrain": _json_spec("https://pixeldrain.com/u/abc123", "https://pixeldrain.com/api/file/abc123/info", {"value": {"name": "sample.zip", "size": 2048, "hash": "h1"}}),
        "pixhost": _html("https://pixhost.to/show/123/img.jpg", '<img id="image" src="https://img1.pixhost.to/images/123/img.jpg">'),
        "postimg": _html("https://postimg.cc/abc123", '<a id="download" href="https://i.postimg.cc/abc123/sample.png">Download</a>'),
        "rootz": _json_spec("https://www.rootz.so/file/abc-123", "https://www.rootz.so/api/files/download/abc-123",
                            {"data": {"filename": "sample.rar", "url": "https://cdn.rootz.so/dl/abc-123", "size": 1024}}),
        "rumble": _steps("https://rumble.com/v123-sample.html", [
            _inter("GET", "https://rumble.com/v123-sample.html", 200, "text/html", '{"embedUrl":"https://rumble.com/embed/v123"}'),
            _inter("GET", "https://rumble.com/embedJS/u3?request=video&ver=2&v=v123", 200, "application/json", {"title": "sample", "ua": {"mp4": {"720": {"url": "https://sp.rmbl.ws/sample.mp4"}}}}),
        ]),
        "send_now": _html("https://send.now/abc123", '<a href="https://cdn.send.now/download/sample.zip">DL</a>'),
        "sendvid": _html("https://sendvid.com/vid123", '<source id="video_source" src="https://cdn.sendvid.com/vid123.mp4">'),
        "sharemods": _locker_steps("https://sharemods.com/abc123/mod.zip.html", "https://sharemods.com/files/abc123/mod.zip", "https://sharemods.com/files/abc123/mod.zip"),
        "shortlink": _html("https://02ip.ru/abc123", '<meta http-equiv="refresh" content="0;url=https://example.com/target.zip">', op="extract_links"),
        "simfileshare": _locker_steps("https://simfileshare.net/filedetails/12345/", "https://simfileshare.net/download/12345/", "https://simfileshare.net/download/12345/", 'class="dl"'),
        "sourceforge": _steps("https://sourceforge.net/projects/sample/files/sample.zip/download", [_inter("GET", "https://downloads.sourceforge.net/project/sample/sample.zip", 206, "application/zip", "PK\x03\x04", hdrs={"content-range": "bytes 0-3/4096"})]),
        "streamable": _json_spec("https://streamable.com/abc12", "https://api.streamable.com/videos/abc12", {"title": "sample", "files": {"mp4": {"url": "//cdn.streamable.com/video/mp4/abc12.mp4", "size": 2048}}}),
        "streamtape": _html("https://streamtape.com/v/abc123", '<div id="videolink">//streamtape.com/get_video?id=abc123</div><script>document.getElementById(\'videolink\').innerHTML = "" + \'&token=vcr\';</script>'),
        "swisstransfer": _json_spec("https://www.swisstransfer.com/d/11111111-2222-3333-4444-555555555555",
                                    "https://www.swisstransfer.com/api/links/11111111-2222-3333-4444-555555555555",
                                    {"data": {"downloadHost": "dl.swisstransfer.com", "container": {"UUID": "c1", "files": [{"UUID": "f1", "fileName": "sample.zip", "fileSizeInBytes": 1024}]}}}),
        "terabox": _steps("https://terabox.com/s/1abc123xyz", [
            _inter("GET", "https://www.1024terabox.com/sharing/link?surl=abc123xyz", 200, "text/html", '<script>var jsToken = "0123456789ABCDEF";</script>'),
            _inter("GET", "https://www.1024terabox.com/share/list", 200, "application/json",
                   {"errno": 0, "list": [{"fs_id": "101", "server_filename": "sample.zip", "path": "/sample.zip", "isdir": 0, "size": 2048, "dlink": "https://d.terabox.com/file/sample.zip"}]}),
        ]),
        "tiktok": _json_spec("https://www.tiktok.com/@user/video/123456", "https://www.tikwm.com/api/", {"data": {"id": "123456", "play": "https://cdn.tikwm.com/123456.mp4", "size": 4096}}),
        "transfer.it": _steps("https://transfer.it/t/abcDEF123456", [
            _inter("POST", "https://g.api.mega.co.nz/cs", 200, "application/json", [{"t": "Sample Transfer"}]),
            _inter("POST", "https://g.api.mega.co.nz/cs", 200, "application/json", [{"f": [{"h": "node1", "t": 0, "s": 1024, "k": mega_key, "a": ""}]}]),
            _inter("POST", "https://g.api.mega.co.nz/cs", 200, "application/json", [{"g": "https://gfs.transfer.it/dl/sample"}]),
        ]),
        "transfernow": _html("https://www.transfernow.net/dl/abc123",
                             '<script id="__NEXT_DATA__" type="application/json">' + json.dumps({"props": {"files": [{"id": "f1", "name": "sample.zip", "size": 1024, "downloadUrl": "https://dl.transfernow.net/sample.zip"}]}}) + "</script>"),
        "twitch": _html("https://www.twitch.tv/videos/123456", _og_html("og:video", "https://cdn.twitch.tv/sample.mp4")),
        "twitter": _json_spec("https://x.com/user/status/123456", "https://api.fxtwitter.com/2/status/123456", {"tweet": {"media": {"photos": [{"url": "https://pbs.twimg.com/media/sample.jpg"}]}}}),
        "upload_ee": _html("https://www.upload.ee/files/123/sample.zip.html", '<a id="d_l" href="https://www.upload.ee/download/123/sample.zip">DL</a>'),
        "vikingfile": _html("https://vikingfile.com/f/abc123", '<span id="filename">sample.zip</span><a href="https://vikingfile.com/d/abc123/sample.zip">Download</a>'),
        "vipr": _html("https://vipr.im/video/abc123", '<video><source src="https://cdn.vipr.im/sample.mp4"></video>'),
        "voe": _html("https://voe.sx/abc123", """<script>var sources = {'mp4': 'https://cdn.voe.sx/sample.mp4'};</script>"""),
        "vsco": _html("https://vsco.co/user/media/123", _og_html("og:image", "https://im.vsco.co/sample.jpg")),
        "webmshare": _html("https://webmshare.com/play/abc123", '<video><source src="//s1.webmshare.com/abc123.webm"></video>'),
        "wetransfer": _steps("https://wetransfer.com/downloads/file123/hash456", [
            _inter("POST", "https://wetransfer.com/api/v4/transfers/file123/download", 200, "application/json", {"direct_link": "https://download.wetransfer.com/file123/sample.zip"})
        ]),
        "whyp_it": _html("https://whyp.it/tracks/123", '<audio src="https://cdn.whyp.it/sample.mp3"></audio>'),
        "wordpress_media": _steps("https://blog.wordpress.com/wp-content/uploads/sample.jpg", []),
        "workupload": _steps("https://workupload.com/file/abc123", [
            _inter("GET", "https://workupload.com/file/abc123", 200, "text/html", '<table><tr><td>File name</td><td>sample.zip</td></tr><tr><td>File Size</td><td>2 KB</td></tr></table>'),
            _inter("GET", "https://workupload.com/start/abc123", 200, "text/html", "<html>ok</html>"),
            _inter("GET", "https://workupload.com/api/file/getDownloadServer/abc123", 200, "application/json", {"success": True, "data": {"url": "https://s1.workupload.com/download/abc123"}}),
        ]),
        "yandex_disk": _steps("https://disk.yandex.com/d/abc123", [
            _inter("GET", "https://cloud-api.yandex.net/v1/disk/public/resources/download", 200, "application/json", {"href": "https://downloader.disk.yandex.ru/sample.zip"}),
            _inter("GET", "https://cloud-api.yandex.net/v1/disk/public/resources", 200, "application/json", {"resource_id": "r1", "name": "sample.zip", "size": 1024}),
        ]),
    }


def record_live_cassette(plugin_id: str, url: str, operation: str = "resolve", *,
                         params: dict[str, Any] | None = None, out_dir: Path | None = None) -> VCRCassette:
    """Record a live scrubbed cassette using pass-through HTTP interception."""
    with VCRReplaySession(record_passthrough=True) as session:
        result = isolated_plugin_call(plugin_id, operation, dict(params or {"url": url}))
    manifest = load_manifest(PLUGINS_ROOT / plugin_id)
    validate_operation_envelope(plugin_id, operation, result, declared=declared_operations(manifest))
    cassette = VCRCassette(
        schema_version=SCHEMA_VERSION, plugin_id=plugin_id, operation=operation, input_url=url,
        match_urls=[url], source="recorded_live",
        recorded_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        interactions=session.recorded_interactions,
        expected={"outcome": "items" if isinstance(result, list) else "metadata",
                  "min_items": 1 if isinstance(result, list) else 0,
                  "item_checks": {"provider": plugin_id, "require_direct_url_or_meta": True}},
        params=params,
    )
    save_cassette(cassette, (out_dir or CASSETTES_DIR) / f"{plugin_id}.vcr.json")
    return cassette


def bootstrap_all_cassettes(*, out_dir: Path | None = None) -> list[str]:
    """Generate scrubbed contract cassettes for 100% of plugins_index.json."""
    index_data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
    specs = _contract_specs()
    target_dir = out_dir or CASSETTES_DIR
    written: list[str] = []
    for entry in index_data["plugins"]:
        pid = entry["manifest"]["id"]
        spec = specs[pid]
        op = spec["op"]
        outcome = spec.get("outcome") or ("metadata" if op == "metadata" else "items")
        cassette = VCRCassette(
            schema_version=SCHEMA_VERSION, plugin_id=pid, operation=op, input_url=spec["url"],
            match_urls=list(spec.get("match") or [spec["url"]]), source="contract_fixture",
            recorded_at=_NOW_ISO, interactions=list(spec["ints"]),
            expected={"outcome": outcome, "min_items": 0 if outcome != "items" else 1,
                      "item_checks": {"provider": pid, "require_direct_url_or_meta": True}},
            params=spec.get("params"),
        )
        written.append(str(save_cassette(cassette, target_dir / f"{pid}.vcr.json")))
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MossDL VCR cassette recorder & bootstrapper")
    parser.add_argument("--bootstrap", action="store_true", help="Bootstrap contract cassettes for all index plugins")
    parser.add_argument("--plugin", help="Record a single plugin live")
    parser.add_argument("--url", help="Target URL for --plugin")
    parser.add_argument("--op", default="resolve", help="Plugin operation (default: resolve)")
    parser.add_argument("--manifest", help="Record live cassettes for eligible entries in manifest.json")
    args = parser.parse_args(argv)
    if args.bootstrap:
        print(f"Bootstrapped {len(bootstrap_all_cassettes())} VCR cassettes in {CASSETTES_DIR}")
        return 0
    if args.plugin and args.url:
        c = record_live_cassette(args.plugin, args.url, args.op)
        print(f"Recorded {len(c.interactions)} interactions for {c.plugin_id}")
        return 0
    if args.manifest:
        data = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
        entries = data.get("plugins", data) if isinstance(data, dict) else data
        recorded = 0
        for row in (entries.values() if isinstance(entries, dict) else entries):
            if not isinstance(row, dict) or not row.get("url") or row.get("live_status") in {"NEEDS_AUTH", "DEAD_FIXTURE"}:
                continue
            pid = row.get("plugin_id") or row.get("id")
            if pid:
                try:
                    record_live_cassette(pid, row["url"], row.get("operation", "resolve"))
                    recorded += 1
                except Exception as exc:
                    print(f"Skip {pid}: {exc}")
        print(f"Recorded {recorded} live cassettes from {args.manifest}")
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
