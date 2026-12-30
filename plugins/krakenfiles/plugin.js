// Sandboxed QuickJS (rquickjs) Krakenfiles resolver.
function unescapeHtml(s) {
  return String(s || "")
    .replace(/&amp;/g, "&")
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">");
}

function tryBrowserSolve(pageUrl, inputUrl, fallbackName) {
  if (!browser.available()) return null;
  try {
    const solved = browser.solve(pageUrl, {
      solve_turnstile: true,
      wait_ms: 3000,
      timeout_ms: 25000,
      click_selector: "#dl-form button[type='submit'], button.download-now",
    });
    let direct = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
    if (!direct && solved.html) {
      const m = solved.html.match(/href=["'](https?:\/\/[^"']*(?:\/download\/|\.krakenfiles)[^"']*)["']/i);
      if (m) direct = unescapeHtml(m[1]);
    }
    if (direct) {
      const hdrs = { Referer: solved.url || pageUrl };
      if (solved.user_agent) hdrs["User-Agent"] = solved.user_agent;
      return {
        items: [{
          source_url: inputUrl,
          direct_url: direct,
          filename: fallbackName,
          headers: hdrs,
          accept_ranges: true,
        }],
      };
    }
  } catch (_) {}
  return null;
}

function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "krakenfiles", message: "Krakenfiles file not found" };
  }
  if (resp.status === 429) {
    return { outcome: "rate_limited", provider: "krakenfiles", message: "Krakenfiles rate limited" };
  }
  const finalUrl = resp.url || inputUrl;
  const segs = finalUrl.split("?")[0].split("/").filter(Boolean);
  const name = segs.length ? decodeURIComponent(segs[segs.length - 1]) : "download";

  if (resp.challenge) {
    const solvedRes = tryBrowserSolve(finalUrl, inputUrl, name);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "krakenfiles",
      kind: resp.challenge.kind || "browser_session",
      page_url: finalUrl,
      site_key: resp.challenge.site_key || null,
      reason: resp.challenge.reason || "challenge",
    };
  }
  const text = resp.body || "";
  let direct = null;

  const links = html.select(text, "a[href]");
  for (let i = 0; i < links.length; i++) {
    const href = links[i].attrs && links[i].attrs.href;
    if (!href) continue;
    const abs = url.resolve(finalUrl, href);
    if (abs.indexOf("/download/") !== -1 || abs.indexOf(".krakenfiles") !== -1) {
      direct = abs;
      break;
    }
  }
  if (!direct) {
    const m = text.match(/(?:download_url|downloadUrl|file_url)"?\s*[:=]\s*["']([^"']+)/i);
    if (m) direct = url.resolve(finalUrl, unescapeHtml(m[1]));
  }
  if (!direct) {
    const actionM = text.match(/<form[^>]*action=["']([^"']*\/download\/[^"']*)["']/i);
    const tokenM =
      text.match(/name=["']token["'][^>]*value=["']([^"']+)["']/i) ||
      text.match(/value=["']([^"']+)["'][^>]*name=["']token["']/i);
    if (actionM && tokenM) {
      const postUrl = url.resolve(finalUrl, unescapeHtml(actionM[1]));
      const hashM = finalUrl.match(/\/view\/([^/]+)\//i);
      const postHeaders = {
        "Content-Type": "application/x-www-form-urlencoded",
        Referer: finalUrl,
        "X-Requested-With": "XMLHttpRequest",
      };
      if (hashM) postHeaders.hash = hashM[1];
      const postResp = http.post(postUrl, {
        headers: postHeaders,
        body: "token=" + encodeURIComponent(unescapeHtml(tokenM[1])),
      });
      const postBody = (postResp && postResp.body) || "";
      if (postResp && postResp.status >= 200 && postResp.status < 300) {
        try {
          const parsed = JSON.parse(postBody);
          if (parsed && parsed.url) {
            direct = url.resolve(finalUrl, parsed.url);
          }
        } catch (_) {}
      }
      if (!direct) {
        if (
          !postResp ||
          postResp.status >= 400 ||
          postResp.challenge ||
          /captcha|not\s+valid|error/i.test(postBody)
        ) {
          const solvedRes = tryBrowserSolve(finalUrl, inputUrl, name);
          if (solvedRes) return solvedRes;
          return {
            outcome: "needs_captcha",
            provider: "krakenfiles",
            kind: "captcha",
            page_url: inputUrl,
            site_key: null,
            reason: "krakenfiles_captcha_required",
          };
        }
      }
    }
  }
  if (!direct) {
    const solvedRes = tryBrowserSolve(finalUrl, inputUrl, name);
    if (solvedRes) return solvedRes;
    return {
      outcome: "needs_captcha",
      provider: "krakenfiles",
      kind: "captcha",
      page_url: inputUrl,
      site_key: null,
      reason: "krakenfiles_captcha_required",
    };
  }
  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: name,
      accept_ranges: true,
    }],
  };
}
