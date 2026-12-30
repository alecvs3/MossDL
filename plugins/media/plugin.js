// Sandboxed QuickJS (rquickjs) Media (HLS / DASH / direct stream) metadata & resolver.
function parseHlsStreams(playlistText, baseUrl) {
  const lines = String(playlistText || "").split(/\r?\n/);
  const streams = [];
  let pendingInfo = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i].trim();
    if (!line) continue;
    if (line.startsWith("#EXT-X-STREAM-INF:")) {
      const attrs = line.slice("#EXT-X-STREAM-INF:".length);
      const bwM = attrs.match(/BANDWIDTH=(\d+)/i);
      const resM = attrs.match(/RESOLUTION=(\d+x\d+)/i);
      const nameM = attrs.match(/NAME="([^"]+)"/i);
      const codecsM = attrs.match(/CODECS="([^"]+)"/i);
      pendingInfo = {
        bandwidth: bwM ? parseInt(bwM[1], 10) : null,
        resolution: resM ? resM[1] : null,
        name: nameM ? nameM[1] : null,
        codecs: codecsM ? codecsM[1] : null,
      };
    } else if (!line.startsWith("#") && pendingInfo) {
      pendingInfo.url = url.resolve(baseUrl, line);
      streams.push(pendingInfo);
      pendingInfo = null;
    }
  }
  return streams;
}

function resolve(inputUrl, ctx) {
  const resp = http.get(inputUrl);
  if (resp.status === 404 || resp.status === 410) {
    return { outcome: "not_found", provider: "media", message: "Media stream not found" };
  }
  const finalUrl = resp.url || inputUrl;
  const body = resp.body || "";
  const title = decodeURIComponent(finalUrl.split("?")[0].split("/").pop() || "stream");

  const isHls = body.indexOf("#EXTM3U") !== -1 || /\.m3u8(?:\?|$)/i.test(finalUrl);
  const streams = isHls ? parseHlsStreams(body, finalUrl) : [];

  if (ctx && ctx.operation === "metadata") {
    return {
      outcome: "metadata",
      provider: "media",
      title: title,
      url: finalUrl,
      extra: {
        format: isHls ? "hls" : "direct",
        streams: streams,
      },
    };
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: finalUrl,
      filename: title,
      size: null,
      accept_ranges: true,
    }],
  };
}
