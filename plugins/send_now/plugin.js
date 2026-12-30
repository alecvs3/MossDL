// Sandboxed QuickJS (rquickjs) Send.now resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "send_now", message: "Send.now file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const tsMatch = body.match(/class=["']cf-turnstile["'][^>]*data-sitekey=["']([^"']+)["']/i);
  if (tsMatch && /name=["']op["']\s+value=["']download1["']/i.test(body)) {
    return {
      outcome: "needs_captcha",
      provider: "send_now",
      kind: "turnstile",
      page_url: finalUrl,
      site_key: tsMatch[1],
      reason: "Send.now requires Turnstile verification",
    };
  }

  let parsedSize = null;
  const sharedM = body.match(/\[URL=[^\]]+\]([^\[]+?)\s+-\s+(\d+)\s*\[\/URL\]/);
  if (sharedM) {
    const n = parseInt(sharedM[2], 10);
    if (!isNaN(n)) parsedSize = n;
  }

  let inputs = html.select(body, "form input[type='hidden'][name]");
  if (!inputs || inputs.length === 0) {
    inputs = html.select(body, "form input[name]");
  }
  const fields = {};
  for (let i = 0; i < inputs.length; i++) {
    const a = inputs[i].attrs || {};
    if (a.name) fields[a.name] = a.value || "";
  }

  const pairs = [];
  const keys = Object.keys(fields);
  for (let i = 0; i < keys.length; i++) {
    pairs.push(encodeURIComponent(keys[i]) + "=" + encodeURIComponent(fields[keys[i]]));
  }

  const postResp = http.post(finalUrl, {
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      Referer: finalUrl,
    },
    body: pairs.join("&"),
    allow_redirects: false,
  });

  const hdrs = postResp.headers || {};
  let direct = hdrs["location"] || null;
  if (!direct && postResp.body) {
    if (/reached your download limit/i.test(postResp.body)) {
      return {
        outcome: "rate_limited",
        provider: "send_now",
        message: "Send.now free daily download limit reached",
        retry_after_secs: 3600,
      };
    }
    const m = postResp.body.match(/href=["'](https?:\/\/[^"']+\/d\/[^"']+)["']/i);
    if (m) direct = unescapeHtml(m[1]);
  }

  if (!direct) {
    return {
      outcome: "fallback_to_python",
      provider: "send_now",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=send_now missing_redirect_location",
    };
  }

  const absDirect = url.resolve(finalUrl, direct);
  let filename = decodeURIComponent(absDirect.split("?")[0].split("/").pop() || "download.bin");
  if (!filename || filename.indexOf(".") === -1) {
    const h = html.selectOne(body, "h1, h2, h3, h4, h5, h6");
    if (h && h.text) filename = h.text.trim();
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: absDirect,
      filename: filename,
      size: parsedSize,
      headers: { Referer: finalUrl },
      accept_ranges: true,
      item_id: fields.id || null,
    }],
  };
}
