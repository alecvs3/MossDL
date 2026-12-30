// Sandboxed QuickJS (rquickjs) Discourse forum attachment resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolve(inputUrl) {
  const urlM = inputUrl.match(/^(https?:\/\/[^/]+)(\/[^?#]*)?/i);
  if (!urlM) {
    return {
      outcome: "fallback_to_python",
      provider: "discourse",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=discourse invalid_url",
    };
  }
  const origin = urlM[1];
  const path = urlM[2] || "/";

  if (path.indexOf("/uploads/") !== -1) {
    const segs = path.split("/").filter(Boolean);
    return {
      items: [{
        source_url: inputUrl,
        direct_url: inputUrl,
        filename: segs.length ? decodeURIComponent(segs[segs.length - 1]) : "attachment",
        accept_ranges: true,
        item_id: path,
      }],
    };
  }

  const parts = path.split("/").filter(Boolean);
  let topicId = null;
  if (parts.length >= 2 && parts[0] === "t") {
    topicId = parts.length >= 3 ? parts[2] : parts[1];
  }
  if (!topicId) {
    return {
      outcome: "fallback_to_python",
      provider: "discourse",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=discourse missing_topic_id",
    };
  }

  const resp = http.get(origin + "/t/" + topicId + ".json", {
    headers: { Accept: "application/json" },
  });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "discourse", message: "Discourse topic not found" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "discourse",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=discourse topic_http_" + resp.status,
    };
  }

  const data = JSON.parse(resp.body || "{}");
  const posts = (data.post_stream && Array.isArray(data.post_stream.posts)) ? data.post_stream.posts : [];
  const items = [];
  const seen = {};
  const rx = /href=["']([^"']*(?:\/uploads\/|\/original\/)[^"']+)["']/g;

  for (let i = 0; i < posts.length; i++) {
    const cooked = String((posts[i] && posts[i].cooked) || "");
    rx.lastIndex = 0;
    let m;
    while ((m = rx.exec(cooked)) !== null) {
      const direct = url.resolve(origin, unescapeHtml(m[1]));
      if (seen[direct]) continue;
      seen[direct] = true;
      const segs = direct.split("?")[0].split("/").filter(Boolean);
      const fname = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "attachment";
      items.push({
        source_url: inputUrl,
        direct_url: direct,
        filename: fname,
        accept_ranges: true,
        item_id: direct,
      });
    }
  }

  if (items.length) return { items: items };
  return {
    outcome: "fallback_to_python",
    provider: "discourse",
    reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=discourse no_attachments_found",
  };
}
