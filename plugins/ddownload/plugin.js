// Sandboxed QuickJS (rquickjs) DDownload resolver.
function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "ddownload", message: "DDownload file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const segs = finalUrl.split("?")[0].split("/");
  const filename = decodeURIComponent(segs[segs.length - 1] || "download.bin");

  const siteKeyM = body.match(/data-sitekey=["']([^"']+)["']/i);
  const waitM = body.match(/id=["']countdownNum["'][^>]*>(\d+)</i);
  if (siteKeyM || resp.challenge || /cf-turnstile|countdownNum/i.test(body)) {
    if (browser.available()) {
      try {
        const solved = browser.solve(finalUrl, {
          solve_turnstile: true,
          wait_ms: 3500,
          timeout_ms: 25000,
          click_selector: "#downloadbtn, button#downloadbtn, input[name='method_free'], button[type='submit']",
        });
        let dlUrl = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
        if (!dlUrl && solved.html) {
          const m2 = solved.html.match(/href=["'](https?:\/\/[^"']+\/d\/[^"']+)["']/i);
          if (m2) dlUrl = m2[1];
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
      provider: "ddownload",
      kind: siteKeyM || /cf-turnstile/i.test(body) ? "turnstile" : "browser_handoff",
      message: "DDownload requires countdown and CAPTCHA verification",
      details: {
        url: finalUrl,
        filename: filename,
        site_key: siteKeyM ? siteKeyM[1] : null,
        wait_seconds: waitM ? parseInt(waitM[1], 10) : null,
      },
    };
  }

  const dlM = body.match(/href=["'](https?:\/\/[^"']+\/d\/[^"']+)["']/i);
  if (dlM) {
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

  return {
    outcome: "needs_user",
    provider: "ddownload",
    kind: "browser_handoff",
    message: "Continue DDownload in browser",
    details: { url: finalUrl, filename: filename },
  };
}
