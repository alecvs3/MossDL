import assert from "node:assert/strict";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { I18nextProvider } from "react-i18next";
import i18next from "i18next";
import { createServer } from "vite";

const i18n = i18next.createInstance();
await i18n.init({ lng: "en", resources: { en: { translation: {} } } });
const vite = await createServer({
  configFile: false,
  optimizeDeps: { noDiscovery: true, include: [] },
  server: { middlewareMode: true, hmr: false, watch: null },
});
try {
  const { DownloadsStatusBar } = await vite.ssrLoadModule("/src/figma/components/DownloadsStatusBar.tsx");
  const downloads = [
    { size: 4, speed: 0, status: "completed" },
    { size: 8, speed: 2, status: "downloading", rawState: "downloading" },
    { size: 1, speed: 9, status: "paused" },
  ];
  const html = renderToStaticMarkup(React.createElement(I18nextProvider, { i18n },
    React.createElement(DownloadsStatusBar, { downloads, selectedCount: 0 })));
  assert.match(html, /13\.0 MB/);
  assert.match(html, /2\.0 MB\/s/);
  assert.doesNotMatch(html, /11\.0 MB\/s/);
  console.log("Downloads status bar displays aggregate byte sizes and active speed correctly");
} finally {
  await vite.close();
}
