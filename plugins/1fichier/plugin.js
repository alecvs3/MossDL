// Sandboxed QuickJS (rquickjs) 1Fichier resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function stripAffiliate(u) {
  const noFrag = u.split("#")[0];
  const qIdx = noFrag.indexOf("?");
  if (qIdx < 0) return noFrag;
  const base = noFrag.slice(0, qIdx);
  const firstParam = noFrag.slice(qIdx + 1).split("&")[0];
  return base + "?" + firstParam;
}

function parseWaitSeconds(text) {
  const m = text.match(/(?:vous devez attendre|you must wait)[^<]{0,40}?(\d+)\s*(minute|heure|hour)/i);
  if (!m) return null;
  const n = parseInt(m[1], 10);
  const unit = m[2].toLowerCase();
  return unit.indexOf("min") === 0 ? n * 60 : n * 3600;
}

function resolve(inputUrl) {
  const pageUrl = stripAffiliate(inputUrl);
  const resp = http.get(pageUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "1fichier", message: "1Fichier file not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "1fichier", message: "1Fichier rate limited" };
  }
  if (resp.challenge) {
    return {
      outcome: "needs_captcha",
      provider: "1fichier",
      kind: resp.challenge.kind || "browser_session",
      page_url: resp.url || pageUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  const finalUrl = resp.url || pageUrl;

  const nameM = text.match(/class=["']tier-name["'][^>]*>\s*([^<]+?)\s*</);
  const qIdx = pageUrl.indexOf("?");
  const fileCode = qIdx >= 0 ? pageUrl.slice(qIdx + 1) : "download";
  let name = nameM ? unescapeHtml(nameM[1].trim()) : fileCode;

  let direct = null;
  const links = html.select(text, "a[href]");
  for (let i = 0; i < links.length; i++) {
    const href = links[i].attrs && links[i].attrs.href;
    if (!href) continue;
    const abs = url.resolve(finalUrl, href);
    if (abs.indexOf("1fichier.com") !== -1 && abs.indexOf("/dl/") !== -1) {
      direct = abs;
      break;
    }
  }

  if (!direct) {
    const wait = parseWaitSeconds(text);
    if (wait !== null) {
      return {
        outcome: "rate_limited",
        provider: "1fichier",
        retry_after_secs: wait,
        message: "1Fichier free tier cooldown (" + Math.round(wait / 60) + " min)",
      };
    }
    const formM = text.match(/<form\b[^>]*\bid=["']f1["'][\s\S]*?<\/form>/i);
    if (!formM) {
      return {
        outcome: "fallback_to_python",
        provider: "1fichier",
        reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=1fichier download_link_not_found",
      };
    }
    if (/name=["']pass["']/.test(formM[0])) {
      return {
        outcome: "needs_user",
        provider: "1fichier",
        kind: "password",
        message: "1Fichier link requires a password",
        details: { url: pageUrl },
      };
    }
    const postResp = http.post(pageUrl, {
      headers: {
        "Content-Type": "application/x-www-form-urlencoded",
        Referer: pageUrl,
      },
      body: "did=0",
    });
    const loc = postResp.headers && postResp.headers["location"];
    if (loc) {
      direct = loc;
    } else {
      const reply = postResp.body || "";
      const wait2 = parseWaitSeconds(reply);
      if (wait2 !== null) {
        return {
          outcome: "rate_limited",
          provider: "1fichier",
          retry_after_secs: wait2,
          message: "1Fichier free tier cooldown",
        };
      }
      const fl = reply.match(/<a\b[^>]*href=["'](https?:\/\/(?!(?:www|img)\.)[\w-]+\.1fichier\.com\/\w+)["']/i);
      if (fl) {
        direct = unescapeHtml(fl[1]);
      } else {
        return {
          outcome: "needs_user",
          provider: "1fichier",
          kind: "browser_handoff",
          message: "Continue the 1Fichier download form in your browser",
          details: { url: pageUrl, reason: "download_form" },
        };
      }
    }
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: name || "download",
      accept_ranges: false,
      item_id: fileCode,
    }],
  };
}
