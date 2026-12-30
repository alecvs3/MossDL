// Sandboxed QuickJS (rquickjs) Dropbox resolver.
function resolve(inputUrl) {
  const hashIdx = inputUrl.indexOf("#");
  const frag = hashIdx >= 0 ? inputUrl.slice(hashIdx) : "";
  const noFrag = hashIdx >= 0 ? inputUrl.slice(0, hashIdx) : inputUrl;
  const qIdx = noFrag.indexOf("?");
  const base = qIdx >= 0 ? noFrag.slice(0, qIdx) : noFrag;
  const query = qIdx >= 0 ? noFrag.slice(qIdx + 1) : "";

  const params = [];
  let hasDl = false;
  if (query) {
    const parts = query.split("&");
    for (let i = 0; i < parts.length; i++) {
      if (!parts[i]) continue;
      const eq = parts[i].indexOf("=");
      const k = eq >= 0 ? parts[i].slice(0, eq) : parts[i];
      if (k === "dl") {
        if (!hasDl) {
          params.push("dl=1");
          hasDl = true;
        }
      } else {
        params.push(parts[i]);
      }
    }
  }
  if (!hasDl) params.push("dl=1");
  const direct = base + "?" + params.join("&") + frag;

  const pathMatch = base.match(/^https?:\/\/[^/]+(\/.*)?$/i);
  const path = pathMatch && pathMatch[1] ? pathMatch[1] : "/";
  const segs = path.split("/").filter(Boolean);
  const fname = segs.length > 0 ? decodeURIComponent(segs[segs.length - 1]) : "dropbox-download";
  const isFolder = path.indexOf("/scl/fo/") !== -1;

  return {
    items: [
      {
        source_url: inputUrl,
        direct_url: direct,
        filename: fname,
        accept_ranges: !isFolder,
        item_id: path,
      },
    ],
  };
}
