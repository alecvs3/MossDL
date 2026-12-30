// Sandboxed QuickJS (rquickjs) DataNodes resolver.
function resolve(inputUrl) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "datanodes", message: "DataNodes file not found" };
  }
  const body = resp.body || "";
  const finalUrl = resp.url || inputUrl;

  const inputs = html.select(body, "form input[name]");
  const fields = {};
  for (let i = 0; i < inputs.length; i++) {
    const a = inputs[i].attrs || {};
    if (a.name) fields[a.name] = a.value || "";
  }
  const filename = fields.fname || finalUrl.split("/").pop() || "download.bin";

  const pairs = [];
  const keys = Object.keys(fields);
  for (let i = 0; i < keys.length; i++) {
    pairs.push(encodeURIComponent(keys[i]) + "=" + encodeURIComponent(fields[keys[i]]));
  }
  if (!fields.op) pairs.push("op=download2");

  const postUrl = url.resolve(finalUrl, "/download");
  const postResp = http.post(postUrl, {
    headers: {
      "Content-Type": "application/x-www-form-urlencoded",
      Referer: finalUrl,
    },
    body: pairs.join("&"),
  });

  const postBody = postResp.body || "";
  const loc = postResp.headers && postResp.headers["location"];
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

  const siteKeyM = postBody.match(/data-sitekey=["']([^"']+)["']/i);
  if (siteKeyM || postResp.challenge || /cf-turnstile|please wait/i.test(postBody)) {
    if (browser.available()) {
      try {
        const solved = browser.solve(finalUrl, {
          solve_turnstile: true,
          wait_ms: 6000,
          timeout_ms: 25000,
          click_selector: "[data-dl-free], #method_free, button#method_free, input#method_free, #downloadbtn, button[type='submit']",
        });
        let dlUrl = (solved.downloads && solved.downloads[0]) || (solved.json_urls && solved.json_urls[0]) || null;
        if (!dlUrl && solved.html) {
          const m2 = solved.html.match(/href=["'](https?:\/\/[^"']+\/(?:d|dl|files)\/[^"']+)["']/i);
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
      provider: "datanodes",
      kind: siteKeyM ? "turnstile" : "browser_handoff",
      message: "DataNodes requires CAPTCHA/timer verification",
      details: {
        url: finalUrl,
        filename: filename,
        site_key: siteKeyM ? siteKeyM[1] : null,
      },
    };
  }

  const dlM = postBody.match(/href=["'](https?:\/\/[^"']+\/(?:d|dl|files)\/[^"']+)["']/i);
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
    provider: "datanodes",
    kind: "browser_handoff",
    message: "Continue DataNodes download in browser",
    details: { url: finalUrl, filename: filename },
  };
}
