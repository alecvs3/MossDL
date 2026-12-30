// Sandboxed QuickJS (rquickjs) TurboBit resolver.
function normalizeUrl(u) {
  return u.replace(/https?:\/\/(?:www\.)?(?:trbt\.cc|turb\.cc|turb\.pw|turbobif\.com|hitf\.cc)/i, "https://turbobit.net");
}

function resolve(inputUrl) {
  const pageUrl = normalizeUrl(inputUrl);
  const resp = http.get(pageUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "turbobit", message: "TurboBit file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || pageUrl;

  if (/file was not found|file not found/i.test(body)) {
    return { outcome: "not_found", provider: "turbobit", message: "TurboBit file not found" };
  }

  const titleEl = html.selectOne(body, ".file-title, h1");
  const sizeEl = html.selectOne(body, ".file-size");
  const filename = (titleEl && titleEl.text)
    ? titleEl.text.trim()
    : decodeURIComponent(finalUrl.split("?")[0].split("/").pop() || "download.bin").replace(/\.html$/i, "");
  const sizeText = (sizeEl && sizeEl.text) ? sizeEl.text.trim() : null;

  const freeLink = html.selectOne(body, "a[href*='/download/free/']");
  const freeUrl = (freeLink && freeLink.attrs && freeLink.attrs.href)
    ? url.resolve(finalUrl, freeLink.attrs.href)
    : finalUrl;

  if (browser.available()) {
    try {
      const solved = browser.solve(freeUrl, {
        solve_turnstile: true,
        wait_ms: 3500,
        timeout_ms: 25000,
        click_selector: "#btn-download, a[href*='/download/free/'], button[type='submit'], input.btn-grey",
      });
      let dlUrl = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
      if (!dlUrl && solved.html) {
        const m2 = solved.html.match(/href=["'](https?:\/\/[^"']*turbobit[^"']*\/download\/redirect\/[^"']+)["']/i);
        if (m2) dlUrl = m2[1];
      }
      if (dlUrl) {
        const hdrs = { Referer: solved.url || freeUrl };
        if (solved.user_agent) hdrs["User-Agent"] = solved.user_agent;
        return {
          items: [{
            source_url: inputUrl,
            direct_url: dlUrl,
            filename: filename,
            size: null,
            headers: hdrs,
            accept_ranges: true,
          }],
        };
      }
    } catch (_) {}
  }

  return {
    outcome: "needs_user",
    provider: "turbobit",
    kind: resp.challenge ? "turnstile" : "browser_handoff",
    message: "TurboBit free download requires CAPTCHA/timer verification in browser",
    details: { url: freeUrl, page_url: finalUrl, filename: filename, size_text: sizeText },
  };
}
