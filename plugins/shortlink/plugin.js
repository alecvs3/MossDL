// Sandboxed QuickJS (rquickjs) Shortlink / redirect unwrapper.
function extractQueryTarget(u) {
  const qIdx = u.indexOf("?");
  if (qIdx < 0) return null;
  const qs = u.slice(qIdx + 1).split("#")[0].split("&");
  for (let i = 0; i < qs.length; i++) {
    const eq = qs[i].indexOf("=");
    if (eq < 0) continue;
    const k = decodeURIComponent(qs[i].slice(0, eq)).toLowerCase();
    const v = decodeURIComponent(qs[i].slice(eq + 1));
    if ((k === "url" || k === "u" || k === "target" || k === "redirect" || k === "dest" || k === "link") && /^https?:\/\//i.test(v)) {
      return v;
    }
  }
  return null;
}

function resolve(inputUrl) {
  let target = extractQueryTarget(inputUrl);

  if (!target) {
    const resp = http.get(inputUrl);
    if (resp.status === 404 || resp.status === 410) {
      return { outcome: "not_found", provider: "shortlink", message: "Shortlink not found" };
    }
    const hdrs = resp.headers || {};
    if (hdrs["location"] && /^https?:\/\//i.test(hdrs["location"])) {
      target = hdrs["location"];
    } else if (resp.url && resp.url !== inputUrl) {
      target = resp.url;
    } else if (resp.body) {
      const metaM = resp.body.match(/content=["']\d+;\s*url=([^"']+)["']/i);
      if (metaM) target = url.resolve(inputUrl, metaM[1]);
    }
  }

  if (!target) {
    return {
      outcome: "fallback_to_python",
      provider: "shortlink",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=shortlink target_not_found",
    };
  }

  const clean = target.split("?")[0].split("#")[0];
  const filename = decodeURIComponent(clean.split("/").pop() || "download.bin");

  return {
    items: [{
      source_url: inputUrl,
      direct_url: target,
      filename: filename,
      size: null,
      accept_ranges: true,
    }],
  };
}
