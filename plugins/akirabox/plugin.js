// Sandboxed QuickJS (rquickjs) AkiraBox resolver.
function resolve(inputUrl) {
  const m = inputUrl.match(/akirabox\.(?:com|to)\/([A-Za-z0-9_-]+)/i);
  const fileId = m ? m[1] : "";
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "akirabox", message: "AkiraBox file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  // Extract Next.js flight payload metadata if present (handles both raw and escaped JSON).
  let filename = fileId || "download";
  let size = null;
  let needsCaptcha = false;
  let needsPassword = false;
  let waitSeconds = 0;

  const unescaped = body.replace(/\\"/g, '"');
  const fileMatch = unescaped.match(/"file"\s*:\s*\{([^}]+)\}/);
  if (fileMatch) {
    const fm = fileMatch[1];
    const nameM = fm.match(/"name"\s*:\s*"([^"]+)"/);
    const extM = fm.match(/"extension"\s*:\s*"([^"]+)"/);
    const sizeM = fm.match(/"size"\s*:\s*(\d+)/);
    const pwdM = fm.match(/"password"\s*:\s*(true|false)/);
    if (nameM) {
      filename = extM && !nameM[1].toLowerCase().endsWith("." + extM[1].toLowerCase())
        ? nameM[1] + "." + extM[1]
        : nameM[1];
    }
    if (sizeM) size = parseInt(sizeM[1], 10);
    if (pwdM && pwdM[1] === "true") needsPassword = true;
  }
  const limitsMatch = unescaped.match(/"limits"\s*:\s*\{([^}]+)\}/);
  if (limitsMatch) {
    const lm = limitsMatch[1];
    if (/"captcha"\s*:\s*true/i.test(lm)) needsCaptcha = true;
    const waitM = lm.match(/"waitSeconds"\s*:\s*(\d+)/);
    if (waitM) waitSeconds = parseInt(waitM[1], 10);
  }

  if (needsPassword) {
    return {
      outcome: "needs_user",
      provider: "akirabox",
      kind: "password",
      message: "AkiraBox file requires a password",
      details: { url: finalUrl, filename: filename, size: size },
    };
  }

  if (needsCaptcha || resp.challenge || /cf-turnstile|turnstile|recaptcha/i.test(body)) {
    if (browser.available()) {
      try {
        const w = Math.min(Math.max((waitSeconds || 0) * 1000 + 1500, 3000), 12000);
        const solved = browser.solve(finalUrl, {
          solve_turnstile: true,
          wait_ms: w,
          timeout_ms: Math.max(25000, w + 15000),
          click_selector: "button[type='submit'], a.download-btn, button.download-btn, a[href*='download']",
        });
        let dlUrl = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
        if (!dlUrl && solved.html) {
          const sUnesc = solved.html.replace(/\\"/g, '"');
          const m2 = sUnesc.match(/"(?:downloadUrl|download_url)"\s*:\s*"(https?:\/\/[^"]+)"/i);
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
              size: size,
              headers: hdrs,
              accept_ranges: true,
              item_id: fileId || null,
            }],
          };
        }
      } catch (_) {}
    }
    return {
      outcome: "needs_user",
      provider: "akirabox",
      kind: "turnstile",
      message: "AkiraBox requires CAPTCHA verification",
      details: { url: finalUrl, filename: filename, size: size, wait_seconds: waitSeconds },
    };
  }

  const dlM = unescaped.match(/"(?:downloadUrl|download_url|url)"\s*:\s*"(https?:\/\/[^"]+)"/i);
  if (dlM) {
    return {
      items: [{
        source_url: inputUrl,
        direct_url: dlM[1],
        filename: filename,
        size: size,
        headers: { Referer: finalUrl },
        accept_ranges: true,
        item_id: fileId || null,
      }],
    };
  }

  return {
    outcome: "needs_user",
    provider: "akirabox",
    kind: "browser_handoff",
    message: "Continue AkiraBox download in browser",
    details: { url: finalUrl, filename: filename, size: size },
  };
}
