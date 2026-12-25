"""Which addresses are the same file, and which of them to try first.

A wrong merge could hand someone the wrong build, so links stay apart whenever the address leaves doubt.
A CAPTCHA or sign-in only changes the order here; it never changes a file's chance.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote, urlsplit

FILE_EXT = re.compile(r"\.(zip|exe|msi|msix|7z|rar|dmg|iso|apk|jar|deb|rpm|pkg|appimage|xz|gz|bz2|tgz|tar|zst|mrpack|xpi|crx|ttf|otf|vsix|flatpak|run|snap|whl|pk3|wad|torrent)$", re.I)
NAME_IN_TEXT = re.compile(r"[\w.+-]+\.(?:zip|exe|msi|msix|7z|rar|dmg|iso|apk|jar|deb|rpm|pkg|appimage|tar\.gz|tar\.xz|tar\.bz2|tgz)(?![\w.])", re.I)
# a number that pins down which release this is: 1.2, 200_19684, 1507
NAME_VERSION = re.compile(r"\d+\.\d+|\d+_\d{3,}|(?<!\d)\d{4,}")
GENERIC = set("setup install installer download downloads latest app application file files release releases main master stable "
              "win windows mac macos osx linux android ios x64 x86 arm arm64 amd64 aarch universal portable client desktop update updater v".split())
ARCH = {"x64": "x64", "amd64": "x64", "x86_64": "x64", "intel": "x64", "win64": "x64", "64bit": "x64", "x86": "x86", "ia32": "x86", "i386": "x86", "win32": "x86", "32bit": "x86",
        "arm64": "arm64", "aarch64": "arm64", "silicon": "arm64", "arm": "arm", "armv7": "arm", "armeabi": "arm"}
SYSTEM = {"windows": "win", "win": "win", "win32": "win", "win64": "win", "win98": "win98", "win2000": "win2000", "winxp": "winxp", "mac": "mac", "macos": "mac", "osx": "mac", "linux": "linux", "android": "android", "ios": "ios"}
VARIANT = set("alpha beta betas nightly preview canary insider dev devel master legacy old portable classic".split())
LANGUAGE = set("de fr es it ja zh ru pt pl ko nl".split())
QUERY_ALWAYS = {"arch", "os", "platform", "lang", "language", "edition", "type", "software", "product", "file", "filename", "f", "channel"}
QUERY_RELEASE = {"version", "v", "ver", "build", "id"}
HOME_HOSTS = ("github.com", "gitlab.com", "codeberg.org")


def _host(url):
    h = (urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _address(url):
    """The address without tracking noise, for links that name no file."""
    p = urlsplit(url)
    q = "&".join(f"{k}={v}" for k, v in parse_qsl(p.query, keep_blank_values=True) if not k.lower().startswith("utm_"))
    return _host(url) + p.path.rstrip("/") + ("?" + q if q else "")


def _path_name(url):
    """(file name in the address, the folders before it) or (None, folders)."""
    parts = [unquote(x) for x in urlsplit(url).path.split("/") if x]
    if len(parts) > 1 and parts[-1].lower() == "download" and FILE_EXT.search(parts[-2]):
        return parts[-2], parts[:-2]                     # SourceForge: /file.tar.gz/download
    if parts and FILE_EXT.search(parts[-1]):
        return parts[-1], parts[:-1]
    return None, parts


def _tokens(segment):
    s = segment.lower().replace("x86_64", "x64").replace("x86-64", "x64")
    return [t for t in re.split(r"[^a-z0-9]+", s) if t]


def _marks(folders, query, stem_tokens, versioned):
    """What the folders and query say about which build this is. Anything the name already says is left out."""
    out, named_arch, named_system = set(), {ARCH[t] for t in stem_tokens if t in ARCH}, {SYSTEM[t] for t in stem_tokens if t in SYSTEM}
    for seg in folders:
        low = seg.lower()
        if low in LANGUAGE:
            out.add("lang:" + low)
        used = False
        for t in _tokens(seg):
            if t in ARCH and not named_arch:
                out.add("arch:" + ARCH[t])
            if t in SYSTEM and (not named_system or SYSTEM[t] in ("win98", "win2000", "winxp")):
                out.add("os:" + SYSTEM[t])
            if t in VARIANT and t not in stem_tokens:
                out.add("kind:" + t.rstrip("s"))
            used = used or t in ARCH or t in SYSTEM
        if not versioned and not used and any(c.isdigit() for c in low):
            out.add("rel:" + low.lstrip("v"))
    for k, v in query:
        k = k.lower()
        if k in QUERY_ALWAYS or (not versioned and k in QUERY_RELEASE):
            out.add(f"q:{k}={v.lower()}")
    return out


def same_file_key(name, url, text, page):
    """Links with equal keys are taken to be one file. When in doubt the keys differ."""
    found, folders = _path_name(url)
    query = parse_qsl(urlsplit(url).query)
    raw = unquote(name or "").strip()
    direct = found is not None
    if not FILE_EXT.search(raw):
        raw = found or ""
    if not raw:                                           # a redirect: only a versioned name in the text will do
        m = NAME_IN_TEXT.search(text or "")
        if not m or not NAME_VERSION.search(FILE_EXT.sub("", m.group(0))):
            return ("address", _address(url))
        raw = m.group(0)
    elif not direct and not NAME_VERSION.search(FILE_EXT.sub("", raw)):
        return ("address", _address(url))                 # "Sample.dmg" behind two redirects may be two builds
    norm = re.sub(r"[\s_+\-]+", "-", raw.lower())
    stem = FILE_EXT.sub("", raw.lower())
    stem_tokens = _tokens(stem)
    versioned = bool(NAME_VERSION.search(stem.replace("x86_64", "")))
    words = [w for t in stem_tokens for w in re.findall(r"[a-z]+", t) if t not in ARCH and t not in SYSTEM]
    if not any(len(w) >= 3 and w not in GENERIC for w in words):   # setup.exe, master.zip, v1.2.zip
        chosen = sorted((k.lower(), v.lower()) for k, v in query if k.lower() in QUERY_ALWAYS | QUERY_RELEASE)
        return ("generic", norm, _host(url), "/".join(folders).lower(), tuple(chosen))
    if not direct:                                        # numbers in a redirect's path are ids, not releases
        folders, versioned = [f for f in folders if not f.isdigit()], True
    return ("file", norm) + tuple(sorted(_marks(folders, query, stem_tokens, versioned)))


def _rank(link, start):
    """Smaller is tried first."""
    url = link["url"]
    p, host = urlsplit(url), _host(url)
    path = p.path.lower()
    name, _ = _path_name(url)
    home = _host(start) if start else ""
    base = ".".join(home.split(".")[-2:])
    own = bool(base) and (host == base or host.endswith("." + base))
    page_host = "/blob/" in path and host in ("huggingface.co", "github.com")
    return (
        bool(link.get("gated")),                                        # sign-in or CAPTCHA last
        page_host or name is None,                                      # a page or redirect after a plain file address
        not (own or (host in HOME_HOSTS and "/releases/" in path)),     # the project's site or its release page
        bool(re.search(r"mirror", host + path)),                        # a copy that calls itself a mirror
        p.scheme != "https",
        -float(link.get("value") or 0.0),                               # then the link model's own order
    )


def mirror_order(links, start=""):
    """links: [{"url", "gated"?, "value"?}] of one file. The same links, the one to try first at the front."""
    return sorted(links, key=lambda link: _rank(link, start or link.get("start", "")))
