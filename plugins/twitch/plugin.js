// Sandboxed QuickJS (rquickjs) Twitch Clip resolver via Twitch GQL.
function resolve(inputUrl) {
  const m = inputUrl.match(/(?:clips\.twitch\.tv\/|twitch\.tv\/[^/]+\/clip\/)([A-Za-z0-9_-]+)/i);
  if (!m) {
    return {
      outcome: "fallback_to_python",
      provider: "twitch",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=twitch unsupported_url",
    };
  }
  const slug = m[1];
  const payload = JSON.stringify({
    operationName: "VideoAccessToken_Clip",
    variables: { slug: slug },
    extensions: {
      persistedQuery: {
        version: 1,
        sha256Hash: "36b89d2507fce29e5ca551df756d27c1cfe079e2609642b4390aa4c35796eb11",
      },
    },
  });

  const resp = http.post("https://gql.twitch.tv/gql", {
    headers: {
      "Client-ID": "kimne78kx3ncx6brgo4mv6wki5h1ko",
      "Content-Type": "application/json",
    },
    body: payload,
  });

  const parsed = JSON.parse(resp.body || "{}");
  const clip = parsed && parsed.data && parsed.data.clip;
  if (!clip) {
    return { outcome: "not_found", provider: "twitch", message: "Twitch clip not found" };
  }

  const qualities = Array.isArray(clip.videoQualities) ? clip.videoQualities : [];
  let best = null;
  let bestQ = -1;
  for (let i = 0; i < qualities.length; i++) {
    const q = qualities[i];
    if (!q || !q.sourceURL) continue;
    const num = parseInt(String(q.quality || "0"), 10) || 0;
    if (num > bestQ) {
      bestQ = num;
      best = q.sourceURL;
    }
  }
  if (!best) {
    return {
      outcome: "fallback_to_python",
      provider: "twitch",
      reason: "[RUST_PLUGIN_FALLBACK_PYTHON] provider=twitch no_video_qualities",
    };
  }

  let direct = best;
  const tok = clip.playbackAccessToken;
  if (tok && tok.signature && tok.value) {
    const sep = direct.indexOf("?") >= 0 ? "&" : "?";
    direct = direct + sep + "sig=" + encodeURIComponent(tok.signature) + "&token=" + encodeURIComponent(tok.value);
  }

  return {
    items: [{
      source_url: inputUrl,
      direct_url: direct,
      filename: slug + ".mp4",
      size: null,
      headers: { Referer: "https://www.twitch.tv/" },
      accept_ranges: true,
      item_id: clip.id ? String(clip.id) : slug,
    }],
  };
}
