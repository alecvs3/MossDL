// Sandboxed QuickJS (rquickjs) Cloud.mail.ru resolver.
function quotePy(s) {
  return encodeURIComponent(String(s || "")).replace(/%2F/g, "/");
}

function resolve(inputUrl) {
  const pathM = inputUrl.match(/^https?:\/\/[^/]+(\/[^?#]*)/i);
  const path = pathM ? pathM[1] : "";
  const parts = path.split("/").filter(Boolean);
  const weblink = (parts.length > 1 && parts[0] === "public")
    ? parts.slice(1).join("/")
    : parts.join("/");
  if (!weblink) {
    return {
      outcome: "fallback_to_python",
      provider: "cloud_mail_ru",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=cloud_mail_ru missing_weblink",
    };
  }

  const dispResp = http.get("https://cloud.mail.ru/api/v3/dispatcher", {
    headers: { Accept: "application/json" },
  });
  if (dispResp.status < 200 || dispResp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "cloud_mail_ru",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=cloud_mail_ru dispatcher_http_" + dispResp.status,
    };
  }
  const disp = JSON.parse(dispResp.body || "{}");
  const weblinkGet = disp && disp.body && disp.body.weblink_get && disp.body.weblink_get[0] && disp.body.weblink_get[0].url;
  if (!weblinkGet) {
    return {
      outcome: "fallback_to_python",
      provider: "cloud_mail_ru",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=cloud_mail_ru missing_dispatcher_url",
    };
  }
  const baseUrl = String(weblinkGet).replace(/\/+$/, "");

  const listUrl = "https://cloud.mail.ru/api/v4/public/list?weblink=" + quotePy(weblink) +
    "&sort=name&order=asc&offset=0&limit=500&version=4";
  const resp = http.get(listUrl, { headers: { Accept: "application/json" } });
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "cloud_mail_ru", message: "Cloud.mail.ru share not found" };
  }
  if (resp.status < 200 || resp.status >= 300) {
    return {
      outcome: "fallback_to_python",
      provider: "cloud_mail_ru",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=cloud_mail_ru list_http_" + resp.status,
    };
  }

  const data = JSON.parse(resp.body || "{}");
  if (data.type === "file") {
    return {
      items: [{
        source_url: inputUrl,
        direct_url: baseUrl + "/" + weblink.replace(/^\/+/, ""),
        filename: data.name || "mailru_file",
        size: typeof data.size === "number" ? data.size : null,
        accept_ranges: true,
        item_id: weblink,
      }],
    };
  }

  const items = [];
  function walk(nodes, prefix) {
    for (let i = 0; i < nodes.length; i++) {
      const node = nodes[i];
      const name = node.name || "item";
      const nwl = node.weblink || "";
      const rel = prefix ? prefix + "/" + name : name;
      if (node.type === "folder" && nwl) {
        const subUrl = "https://cloud.mail.ru/api/v4/public/list?weblink=" + quotePy(nwl) +
          "&sort=name&order=asc&offset=0&limit=500&version=4";
        const sr = http.get(subUrl, { headers: { Accept: "application/json" } });
        if (sr.status >= 200 && sr.status < 300) {
          const sd = JSON.parse(sr.body || "{}");
          walk(sd.list || [], rel);
        }
      } else if (nwl) {
        items.push({
          source_url: inputUrl,
          direct_url: baseUrl + "/" + nwl.replace(/^\/+/, ""),
          filename: name,
          size: typeof node.size === "number" ? node.size : null,
          accept_ranges: true,
          item_id: nwl,
          relative_path: rel,
        });
      }
    }
  }
  walk(data.list || [], "");
  if (items.length) return { items: items };
  return { outcome: "not_found", provider: "cloud_mail_ru", message: "Cloud.mail.ru share is empty" };
}
