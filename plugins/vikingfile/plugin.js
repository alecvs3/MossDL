// Sandboxed QuickJS (rquickjs) VikingFile resolver.
function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "vikingfile", message: "VikingFile not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  let filename = decodeURIComponent(finalUrl.split("?")[0].split("/").pop() || "download.bin");
  const nameM = body.match(/id=["']filename["'][^>]*>([^<]+)</i) || body.match(/"filename"\s*:\s*"([^"]+)"/i);
  if (nameM && nameM[1].trim()) filename = nameM[1].trim();

  const siteKeyM = body.match(/data-sitekey=["']([^"']+)["']/i) || body.match(/sitekey['"]?\s*[:=]\s*['"]([^'"]+)['"]/i);
  if ((siteKeyM || resp.challenge || /turnstile|cf-turnstile/i.test(body)) && browser.available()) {
    try {
      const solved = browser.solve(finalUrl, {
        solve_turnstile: true,
        wait_ms: 2500,
        timeout_ms: 25000,
        click_selector: "#download, a.download-btn, button#download-btn, a[href*='vikingfile'][href*='/d/']",
      });
      let dlUrl = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
      if (!dlUrl && solved.html) {
        const m = solved.html.match(/href=["'](https?:\/\/[^"']*(?:r2\.cloudflarestorage\.com|vikingfile\.com\/d)\/[^"']*)["']/i);
        if (m) dlUrl = m[1];
      }
      if (dlUrl) {
        const hdrs = { Referer: solved.url || finalUrl };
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

  if (siteKeyM || resp.challenge || /turnstile|cf-turnstile/i.test(body)) {
    return {
      outcome: "needs_user",
      provider: "vikingfile",
      kind: "turnstile",
      message: "VikingFile requires Cloudflare Turnstile verification",
      details: {
        url: finalUrl,
        filename: filename,
        site_key: siteKeyM ? siteKeyM[1] : null,
      },
    };
  }

  return {
    outcome: "needs_user",
    provider: "vikingfile",
    kind: "browser_handoff",
    message: "Continue VikingFile download in browser",
    details: { url: finalUrl, filename: filename },
  };
}
