// Sandboxed QuickJS (rquickjs) Streamtape resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function evalJsConcat(expr) {
  const segs = expr.split("+");
  const parts = [];
  for (let i = 0; i < segs.length; i++) {
    const seg = segs[i].trim();
    const sm = seg.match(/^\(?['"]([^'"]*)['"]\)?((?:\.substr(?:ing)?\(\d+(?:\s*,\s*\d+)?\))*)$/);
    if (!sm) return null;
    let val = sm[1];
    const subRx = /\.substr(?:ing)?\((\d+)(?:\s*,\s*(\d+))?\)/g;
    let sub;
    while ((sub = subRx.exec(sm[2])) !== null) {
      const start = parseInt(sub[1], 10);
      const end = sub[2] !== undefined ? parseInt(sub[2], 10) : undefined;
      val = end !== undefined ? val.slice(start, end) : val.slice(start);
    }
    parts.push(val);
  }
  return parts.length ? parts.join("") : null;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "streamtape", message: "Streamtape video not found" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "streamtape",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || inputUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || inputUrl;
  let direct = null;

  const ids = ["norobotlink", "robotlink"];
  for (let i = 0; i < ids.length; i++) {
    const rx = new RegExp("document\\.getElementById\\(['\"]" + ids[i] + "['\"]\\)\\.innerHTML\\s*=\\s*([^;\\n]+)");
    const m = text.match(rx);
    if (m) {
      const evaluated = evalJsConcat(m[1].trim());
      if (evaluated && evaluated.indexOf("get_video") !== -1) {
        const raw = evaluated.replace(/^\/+/, "");
        direct = evaluated.indexOf("http") === 0 ? evaluated : ("https://" + raw);
        if (direct.indexOf("&stream=") === -1) direct += "&stream=1";
        break;
      }
    }
  }

  if (!direct) {
    const m = text.match(/id=["']videolink["'][^>]*>([^<]+)</);
    if (m) {
      const raw = m[1].trim();
      const tm = text.match(/document\.getElementById\(['"]videolink['"]\)\.innerHTML\s*=\s*.*?['"]&token=([^'"]+)['"]/);
      const token = tm ? tm[1] : "";
      direct = "https:" + raw + (token && raw.indexOf("&token=") === -1 ? ("&token=" + token) : "");
    }
  }

  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "streamtape",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=streamtape media_link_not_found",
    };
  }

  const segs = finalUrl.split("?")[0].split("/").filter(Boolean);
  let fname = segs.length ? segs[segs.length - 1] : "video.mp4";
  try { fname = decodeURIComponent(fname); } catch (_) {}
  if (fname.indexOf(".") === -1) {
    const og = text.match(/name=["']og:title["'][^>]*content=["']([^"']+)["']/i);
    fname = og ? unescapeHtml(og[1]).trim() : (fname + ".mp4");
  }
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: fname,
      headers: { Referer: finalUrl },
      accept_ranges: true,
    }],
  };
}
