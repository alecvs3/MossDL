// Sandboxed QuickJS (rquickjs) FuckingFast resolver.
function isCloudflare(resp) {
  if (!resp) return false;
  const hdrs = resp.headers || {};
  if (String(hdrs["cf-mitigated"] || "").toLowerCase() === "challenge") return true;
  if (resp.status === 403 || resp.status === 503) {
    const low = String(resp.body || "").slice(0, 8192).toLowerCase();
    if (
      low.indexOf("just a moment") >= 0 ||
      low.indexOf("challenges.cloudflare.com") >= 0 ||
      low.indexOf("__cf_chl_") >= 0 ||
      low.indexOf("attention required") >= 0
    ) {
      return true;
    }
  }
  return false;
}

function extractRedirect(postResp) {
  if (!postResp) return null;
  const hdrs = postResp.headers || {};
  let direct = hdrs["hx-redirect"] || hdrs["location"] || null;
  if (!direct && postResp.body) {
    const m = postResp.body.match(/https?:\/\/[^\s"'<>]+/i);
    if (m) direct = m[0];
  }
  return direct;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "fuckingfast", message: "FuckingFast file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const hashIdx = inputUrl.indexOf("#");
  let filename = hashIdx >= 0 ? decodeURIComponent(inputUrl.slice(hashIdx + 1)) : "";

  let direct = null;
  // Pattern 1: HTMX hx-post="/dl/..." or "/f/<id>/go"
  const btn = html.selectOne(body, "[hx-post]");
  if (btn && btn.attrs && btn.attrs["hx-post"]) {
    const postUrl = url.resolve(finalUrl, btn.attrs["hx-post"]);
    const postResp = http.post(postUrl, {
      headers: {
        Referer: finalUrl,
        "HX-Request": "true",
      },
    });
    direct = extractRedirect(postResp);
  }

  // Pattern 2: inline window.open("https://fuckingfast.co/dl/...")
  if (!direct) {
    const m = body.match(/window\.open\(\s*["'](https?:\/\/[^"']+\/dl\/[^"']+)["']/i);
    if (m) direct = m[1];
  }

  // Pattern 3: direct dl.fuckingfast.co/dl/... URL in script body
  if (!direct) {
    const m = body.match(/https?:\/\/(?:dl\.)?fuckingfast\.co\/dl\/[A-Za-z0-9_\-]+/i);
    if (m) direct = m[0];
  }

  // Pattern 4: live HTMX /f/<id>/go endpoint (works even when GET page is Cloudflare-challenged)
  if (!direct) {
    const cleanUrl = inputUrl.split("#")[0].split("?")[0];
    const idM = cleanUrl.match(/https?:\/\/(?:www\.)?fuckingfast\.co\/([A-Za-z0-9]{6,})\/?$/i);
    if (idM) {
      const goUrl = "https://fuckingfast.co/f/" + idM[1] + "/go";
      const postResp = http.post(goUrl, {
        headers: {
          Referer: cleanUrl,
          "HX-Request": "true",
        },
      });
      if (postResp.status === 404 || postResp.status === 410) {
        return { outcome: "not_found", provider: "fuckingfast", message: "FuckingFast file not found" };
      }
      direct = extractRedirect(postResp);
    }
  }

  if (!direct) {
    if (isCloudflare(resp)) {
      return {
        outcome: "needs_user",
        provider: "fuckingfast",
        kind: "turnstile",
        message: "FuckingFast requires Cloudflare Turnstile clearance",
        details: { url: inputUrl, host: "fuckingfast.co" },
      };
    }
    return {
      outcome: "fallback_to_python",
      provider: "fuckingfast",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=fuckingfast download_link_not_found",
    };
  }

  const absDirect = url.resolve(finalUrl, direct);
  if (!filename) {
    filename = decodeURIComponent(absDirect.split("?")[0].split("/").pop() || "download.bin");
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: absDirect,
      filename: filename,
      size: null,
      headers: { Referer: finalUrl },
      accept_ranges: true,
    }],
  };
}
