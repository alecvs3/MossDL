// Sandboxed QuickJS (rquickjs) Rapidgator resolver.
function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "rapidgator", message: "Rapidgator file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  if (/file not found|file was deleted|404 not found/i.test(body)) {
    return { outcome: "not_found", provider: "rapidgator", message: "Rapidgator file not found" };
  }

  let filename = decodeURIComponent(finalUrl.split("?")[0].split("/").pop() || "download.bin").replace(/\.html$/i, "");
  const titleEl = html.selectOne(body, "title");
  if (titleEl && titleEl.text) {
    const cleaned = titleEl.text.replace(/^Download\s+file\s+/i, "").trim();
    if (cleaned) filename = cleaned;
  }

  let sizeText = null;
  const sizeM = body.match(/File\s+size:\s*<strong>([^<]+)<\/strong>/i);
  if (sizeM) sizeText = sizeM[1].trim();

  const dlM = body.match(/href=["'](https?:\/\/[^"']+\/download\/[^"']+)["']/i);
  if (dlM && !/\/download\/(?:free|captcha)/i.test(dlM[1])) {
    return {
      items: [{
        source_url: inputUrl,
        direct_url: dlM[1],
        filename: filename,
        size: null,
        headers: { Referer: finalUrl },
        accept_ranges: true,
      }],
    };
  }

  const longWait = /wait\s+\d+\s*(?:min|minute|hour)/i.test(body);
  if (!longWait && browser.available()) {
    try {
      const solved = browser.solve(finalUrl, {
        solve_turnstile: true,
        wait_ms: 3000,
        timeout_ms: 25000,
        click_selector: "a.btn-free, #btn_free, a[href*='/download/free']",
      });
      let dlUrl = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
      if (!dlUrl && solved.html) {
        const m2 = solved.html.match(/href=["'](https?:\/\/[^"']+\/download\/[^"']+)["']/i);
        if (m2 && !/\/download\/(?:free|captcha)/i.test(m2[1])) dlUrl = m2[1];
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

  return {
    outcome: "needs_user",
    provider: "rapidgator",
    kind: resp.challenge ? "turnstile" : "browser_handoff",
    message: "Rapidgator free download requires browser verification",
    details: { url: finalUrl, filename: filename, size_text: sizeText },
  };
}
