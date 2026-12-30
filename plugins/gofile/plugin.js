// Sandboxed QuickJS (rquickjs) Gofile resolver.
// Supports both single-file shares and multi-file folder trees, respects `canAccess`.

function resolve(inputUrl, ctx) {
  const m = inputUrl.match(/https?:\/\/(?:www\.)?gofile\.io\/d\/([A-Za-z0-9]+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "gofile",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gofile unsupported_url_shape",
    };
  }
  const code = m[1];
  const agent = "transfer-manager/0.1";
  const busy = { outcome: "rate_limited", provider: "gofile", message: "Gofile asks for a pause between requests" };

  const acctResp = http.post("https://api.gofile.io/accounts", {
    headers: { Accept: "application/json", "User-Agent": agent },
  });
  if (acctResp.status === 429) return busy;
  if (acctResp.status !== 200) {
    return {
      outcome: "fallback_to_python",
      provider: "gofile",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gofile guest_account_http_" + acctResp.status,
    };
  }
  const acct = JSON.parse(acctResp.body || "{}");
  const token = acct && acct.data && acct.data.token;
  if (!token) {
    return {
      outcome: "fallback_to_python",
      provider: "gofile",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gofile missing_guest_token",
    };
  }

  // The site expects a value made from the browser, the guest and the time (engine/providers/gofile.py).
  const slot = Math.floor(Date.now() / 1000 / 14400);
  const websiteToken = crypto.hash("sha256", [agent, "en-US", token, slot, "12af056dacea0b"].join("::"));
  const contentUrl =
    "https://api.gofile.io/contents/" +
    encodeURIComponent(code) +
    "?cache=true&sortField=createTime&sortDirection=1&pageSize=100";
  const contentResp = http.get(contentUrl, {
    headers: {
      Accept: "application/json",
      Authorization: "Bearer " + token,
      "User-Agent": agent,
      "X-Website-Token": websiteToken,
      "X-BL": "en-US",
      Referer: "https://gofile.io/",
      Origin: "https://gofile.io",
    },
  });
  if (contentResp.status === 429) return busy;
  if (contentResp.status === 404) {
    return { outcome: "not_found", provider: "gofile", message: "Gofile content not found" };
  }
  if (contentResp.status !== 200) {
    return {
      outcome: "fallback_to_python",
      provider: "gofile",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gofile contents_http_" + contentResp.status,
    };
  }

  const parsed = JSON.parse(contentResp.body || "{}");
  if (parsed.status === "error-notFound") {
    return { outcome: "not_found", provider: "gofile", message: "Gofile content not found" };
  }
  const data = parsed.data || {};
  const passwordFlag = data.password === true;
  const passwordStatus = data.passwordStatus;
  if (data.canAccess === false) {
    if (passwordFlag || passwordStatus === "passwordRequired" || passwordStatus === "passwordWrong") {
      return {
        outcome: "needs_user",
        provider: "gofile",
        kind: "password",
        message: passwordStatus === "passwordWrong" ? "Incorrect Gofile password" : "Gofile folder requires a password",
        details: { code: code },
      };
    }
    return {
      outcome: "fallback_to_python",
      provider: "gofile",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gofile access_denied",
    };
  }
  if (
    data.canAccess !== true &&
    (passwordStatus === "passwordRequired" ||
      passwordStatus === "passwordWrong" ||
      (passwordFlag && passwordStatus !== "passwordOk"))
  ) {
    return {
      outcome: "needs_user",
      provider: "gofile",
      kind: "password",
      message: passwordStatus === "passwordWrong" ? "Incorrect Gofile password" : "Gofile folder requires a password",
      details: { code: code },
    };
  }

  const dlHeaders = {
    Cookie: "accountToken=" + token,
    Referer: "https://gofile.io/",
  };

  const items = [];
  if (data.type === "file" && data.link) {
    items.push({
      source_url: inputUrl,
      direct_url: data.link,
      filename: data.name || code,
      size: typeof data.size === "number" ? data.size : null,
      headers: dlHeaders,
      accept_ranges: true,
      item_id: data.id || code,
    });
  } else if (data.children && typeof data.children === "object") {
    const keys = Object.keys(data.children);
    for (let i = 0; i < keys.length; i++) {
      const child = data.children[keys[i]];
      if (child && child.type === "file" && child.link) {
        items.push({
          source_url: inputUrl,
          direct_url: child.link,
          filename: child.name || child.id || "file.bin",
          size: typeof child.size === "number" ? child.size : null,
          headers: dlHeaders,
          accept_ranges: true,
          item_id: child.id || keys[i],
        });
      }
    }
  }

  if (items.length === 0) {
    return {
      outcome: "fallback_to_python",
      provider: "gofile",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=gofile empty_or_nested_folder",
    };
  }
  return { items: items };
}
