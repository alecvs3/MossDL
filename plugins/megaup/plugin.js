// Sandboxed QuickJS (rquickjs) MegaUp resolver.
function smallCookieHeader(cookies) {
  if (!cookies || typeof cookies !== "object") return "";
  const pairs = [];
  const keys = Object.keys(cookies);
  for (let i = 0; i < keys.length; i++) {
    const k = keys[i];
    if (/^(?:cf_clearance|__cf_bm|PHPSESSID|filehosting)$/i.test(k)) {
      pairs.push(k + "=" + cookies[k]);
    }
  }
  return pairs.join("; ");
}

function tryMegaupBrowser(targetUrl, inputUrl, finalUrl, filename, excludeUrl) {
  if (!browser.available()) return null;
  try {
    const solved = browser.solve(targetUrl, {
      solve_turnstile: true,
      wait_ms: 5500,
      timeout_ms: 25000,
      click_selector: "#btndownload, a.btn-download, a.btn--primary[href*='download.megaup.net'], button[type='submit']",
    });
    let direct = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
    // Links to download.megaup.net/?url= are the next page, not the file.
    if (direct) {
      const hdrs = { Referer: solved.url || finalUrl };
      if (solved.user_agent) hdrs["User-Agent"] = solved.user_agent;
      const ck = smallCookieHeader(solved.cookies);
      if (ck) hdrs.Cookie = ck;
      return {
        items: [{
          source_url: inputUrl,
          direct_url: direct,
          filename: filename,
          size: null,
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
    return { outcome: "not_found", provider: "megaup", message: "MegaUp file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  let filename = decodeURIComponent(finalUrl.split("?")[0].split("/").pop() || "download.bin");
  const titleEl = html.selectOne(body, "title");
  if (titleEl && titleEl.text) {
    const cleaned = titleEl.text.replace(/\s*-\s*MegaUp.*$/i, "").trim();
    if (cleaned) filename = cleaned;
  }

  let dlUrl = null;
  const links = html.select(body, "a[href]");
  for (let i = 0; i < links.length; i++) {
    const href = links[i].attrs && links[i].attrs.href;
    if (href && /download\.megaup\.net/i.test(href)) {
      dlUrl = url.resolve(finalUrl, href);
      break;
    }
  }

  if (dlUrl) {
    const step2 = http.get(dlUrl, { headers: { Referer: finalUrl } });
    if (step2.status === 403 || step2.challenge || /just a moment/i.test(step2.body || "")) {
      const solvedRes = tryMegaupBrowser(dlUrl, inputUrl, finalUrl, filename, dlUrl);
      if (solvedRes) return solvedRes;
      return {
        outcome: "needs_user",
        provider: "megaup",
        kind: "browser_handoff",
        message: "MegaUp download gateway requires browser verification",
        details: { url: dlUrl, page_url: finalUrl, filename: filename },
      };
    }
    const loc = step2.headers && step2.headers["location"];
    if (loc && /^https?:\/\//i.test(loc)) {
      return {
        items: [{
          source_url: inputUrl,
          direct_url: loc,
          filename: filename,
          size: null,
          headers: { Referer: finalUrl },
          accept_ranges: true,
        }],
      };
    }
  }

  const solvedRes = tryMegaupBrowser(dlUrl || finalUrl, inputUrl, finalUrl, filename, finalUrl);
  if (solvedRes) return solvedRes;

  return {
    outcome: "needs_user",
    provider: "megaup",
    kind: "browser_handoff",
    message: "Continue MegaUp download in browser",
    details: { url: finalUrl, filename: filename },
  };
}
