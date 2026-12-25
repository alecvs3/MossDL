// What Settings search looks through: every row, plus shortcuts, themes, plugins
// and the options that live on other pages. tests/settings_search.test.ts fails
// when a SettingRow is added or renamed without its entry here.
import { HOTKEY_COMMANDS } from "../../../lib/hotkeys.ts";
import { THEMES } from "../../themes.ts";
import type { AppSettings, Page, SettingsTab } from "../../types";

export type SettingsView = SettingsTab | "plugins";

export interface SettingEntry {
  tab: SettingsView;
  section: string;
  /** The row's own label: also how the row is found on the page. */
  label: string;
  sub?: string;
  /** Other words people would type for it. */
  words?: string;
  /** A plain on/off setting that can be switched from the results. */
  toggle?: keyof AppSettings;
  /** The row that reveals this one while it is switched off. */
  under?: string;
  /** Lives on another page rather than in Settings. */
  page?: Page;
  /** Opens the plugin list narrowed to this name. */
  plugin?: string;
  /** Row to show when several entries share one place. */
  anchor?: string;
}

const G = "general", M = "media", N = "network", A = "appearance", L = "notifications", C = "captcha";

export const SETTING_ENTRIES: SettingEntry[] = [
  { tab: G, section: "Startup", label: "Launch on startup", sub: "Start MossDL when Windows boots", words: "autostart boot login run at", toggle: "startWithWindows" },
  { tab: G, section: "Startup", label: "Minimize to tray", sub: "Keep running in tray when closed", words: "background system notification area close hide", toggle: "systemTray" },
  { tab: G, section: "Startup", label: "Resume on launch", sub: "Auto-resume unfinished downloads", words: "autostart continue", toggle: "autoStart" },
  { tab: G, section: "Startup", label: "Clipboard watcher", sub: "Pick up copied links", words: "copy paste monitor links", toggle: "clipboardWatcher" },
  { tab: G, section: "Startup", label: "Click'N'Load (CNL2)", sub: "Listen on 127.0.0.1:9666 for browser Click'N'Load links into LinkGrabber", words: "cnl cnl2 jdownloader 9666 filecrypt flashgot", toggle: "clickNLoad" },
  { tab: G, section: "Startup", label: "Setup Wizard", sub: "Launch the initial configuration wizard", words: "onboarding welcome first run" },
  { tab: G, section: "Startup", label: "Browser Extension", sub: "MossDL Capture for Chrome, Edge, and Firefox", words: "addon capture integration brave opera" },
  { tab: G, section: "Startup", label: "Shared site logins", sub: "Browser cookies shared with MossDL (stored in OS keyring)", words: "cookies session browser auth login keyring", under: "Browser Extension" },
  { tab: G, section: "Storage", label: "Default save location", sub: "Where files are saved by default", words: "folder directory path destination download" },
  { tab: G, section: "Storage", label: "Clear history on exit", sub: "Remove completed items on close", words: "privacy delete", toggle: "clearOnExit" },
  { tab: G, section: "Storage", label: "Clear downloads on startup", sub: "Start with an empty download list and remove incomplete .part files on launch", words: "privacy delete reset fresh startup clean", toggle: "clearOnStartup" },
  { tab: G, section: "Storage", label: "Confirm before clearing", sub: "Ask before removing finished downloads from the list", words: "warning prompt dialog ask clear finished", toggle: "confirmClear" },
  { tab: G, section: "Updates", label: "Discord", sub: "Join the MossDL community", words: "help support chat feedback broken sites" },
  { tab: G, section: "Updates", label: "App updates", sub: "Check for a new version", words: "upgrade version release" },
  { tab: G, section: "Downloads", label: "Max concurrent downloads", sub: "Downloads running simultaneously", words: "parallel queue limit at once" },
  { tab: G, section: "Downloads", label: "Retry failed downloads", sub: "Auto-retry on connection error", words: "again reconnect", toggle: "retryFailed" },
  { tab: G, section: "Downloads", label: "Retry attempts", sub: "Attempts before giving up", words: "count tries", under: "Retry failed downloads" },
  { tab: G, section: "Downloads", label: "Auto-extract downloaded archives", sub: "Automatically extract .rar, .zip, .7z, .tar, and multi-part archives when downloads finish", words: "rar zip 7z tar gz archive extract auto unpack unrar", toggle: "autoExtractArchives" },
  { tab: G, section: "Downloads", label: "Extract destination", sub: "Extract to a separate folder or drive to avoid same-drive I/O contention", words: "extract folder path drive destination cross unpack archive" },
  { tab: G, section: "Downloads", label: "Direct unpack policy", sub: "Unpack while downloading based on drive type and location", words: "direct unpack streaming archive rar download hdd ssd network" },
  { tab: G, section: "Downloads", label: "Keep multi-part archives in their own folder", sub: "Save, extract, and group multi-part archive files inside a single package folder", words: "rar zip package subfolder extract group", toggle: "packageSubfolder" },
  { tab: G, section: "Downloads", label: "Delete archive parts after extraction", sub: "Remove .rar and split archive part files once extraction succeeds", words: "rar zip cleanup remove part files archive", toggle: "deleteArchivesAfterExtract" },
  { tab: G, section: "Downloads", label: "Auto-try saved & hinted archive passwords", sub: "Header-encrypted archives only; tries up to 5 candidates once with no external 7-Zip fallback", words: "archive password hint site remember auto try", toggle: "autoTrySitePasswords" },
  { tab: G, section: "Downloads", label: "Host cooldown decisions", sub: "Which engine decides when a busy site needs a break", words: "rust python breaker cooldown rate limit 429 throttle shadow compare" },

  { tab: M, section: "Default Format & Quality", label: "Default media mode", sub: "Download full video with audio, audio track only, or video only", words: "youtube ytdlp yt-dlp video audio mp3 mp4" },
  { tab: M, section: "Default Format & Quality", label: "Preferred max resolution", sub: "Highest available stream up to this resolution", words: "youtube ytdlp quality 4k 2160p 1440p 1080p 720p hd" },
  { tab: M, section: "Default Format & Quality", label: "Preferred container", sub: "Auto keeps the highest-quality native container; MP4 maximizes device compatibility", words: "youtube ytdlp mp4 mkv webm format remux" },
  { tab: M, section: "Default Format & Quality", label: "Audio format", sub: "Best downloads the original stream with zero re-encoding", words: "youtube ytdlp mp3 m4a flac opus audio only music", under: "Default media mode" },
  { tab: M, section: "Default Format & Quality", label: "Audio bitrate", sub: "Target bitrate when transcoding audio with FFmpeg", words: "youtube ytdlp 320 192 128 kbps audio quality", under: "Audio format" },
  { tab: M, section: "Packaging & Playlists", label: "Subtitles", sub: "Download captions when available on the video", words: "youtube ytdlp captions srt vtt cc" },
  { tab: M, section: "Packaging & Playlists", label: "Subtitle languages", sub: "Comma-separated language codes (for example: en, es, ja)", words: "youtube ytdlp captions language", under: "Subtitles" },
  { tab: M, section: "Packaging & Playlists", label: "Embed metadata & title", sub: "Write video title and creator tags into the muxed file", words: "youtube ytdlp tags artist thumbnail chapters", toggle: "mediaEmbedMetadata" },
  { tab: M, section: "Packaging & Playlists", label: "Skip sponsor segments", sub: "Cuts sponsored parts out of YouTube videos, using SponsorBlock's community data", words: "youtube sponsorblock ads adverts promo cut", toggle: "mediaSkipSponsors" },
  { tab: M, section: "Packaging & Playlists", label: "Playlist links", sub: "Whether a video URL with a playlist parameter downloads only that video or the whole list", words: "youtube ytdlp playlist list batch" },
  { tab: M, section: "Tools & Authentication", label: "FFmpeg", sub: "HD/4K DASH muxing and audio conversion", words: "ffmpeg mux merge dash 1080p 4k convert mp3" },
  { tab: M, section: "Tools & Authentication", label: "yt-dlp extractor engine", sub: "1,800+ streaming sites supported", words: "ytdlp yt-dlp version extractor gallery-dl gallery automatic updates install ffmpeg" },
  { tab: M, section: "Tools & Authentication", label: "Browser cookies for media", sub: "Optional browser profile for age-gated, private, or member-only videos", words: "youtube ytdlp cookies login age gated chrome edge firefox brave" },

  { tab: N, section: "Speed", label: "Limit download speed", sub: "Cap bandwidth used by MossDL", words: "throttle slow rate", toggle: "speedLimit" },
  { tab: N, section: "Speed", label: "Speed cap", sub: "Maximum download speed", words: "limit mb/s bandwidth throttle", under: "Limit download speed" },
  { tab: N, section: "Proxy", label: "Use proxy server", sub: "Route downloads through a proxy", words: "socks http", toggle: "proxy" },
  { tab: N, section: "Proxy", label: "Proxy address", sub: "Format: host:port", words: "server ip", under: "Use proxy server" },
  { tab: N, section: "Connections", label: "Connections per file", sub: "Parallel segments per download", words: "threads chunks multi speed" },
  { tab: N, section: "Connections", label: "Timeout", sub: "Seconds before stalled connection drops", words: "wait stall" },
  { tab: N, section: "Ad blocking", label: "Block ads and trackers", sub: "Page crawls, capture review and the browser skip ads", words: "adblock ublock privacy", toggle: "adblock" },
  { tab: N, section: "Ad blocking", label: "Full filter lists", sub: "EasyList, EasyPrivacy, uBlock filters and Peter Lowe's list", words: "adblock ublock", toggle: "adblockFullLists", under: "Block ads and trackers" },
  { tab: N, section: "Ad blocking", label: "Lists on this computer", sub: "Update the filter lists", words: "adblock refresh", under: "Block ads and trackers" },

  { tab: A, section: "Window", label: "Frosted glass window", sub: "Acrylic blur or Mica tint", words: "transparent transparency blur", toggle: "acrylic" },
  { tab: A, section: "Window", label: "Row size", sub: "Density of the download list", words: "compact small medium large height" },
  { tab: A, section: "Window", label: "Show speed indicators", sub: "Live speed next to active downloads", words: "graph", toggle: "showSpeeds" },
  { tab: A, section: "Display & Accessibility Scaling", label: "Interface scale", sub: "Scales menus, toolbars, fonts and dialogs", words: "zoom dpi bigger text size" },
  { tab: A, section: "Display & Accessibility Scaling", label: "Auto-enlarge on Fullscreen / Ultrawide", sub: "Larger interface on wide and maximized windows", words: "zoom scale monitor", toggle: "autoFullscreenScale" },
  { tab: A, section: "Color", label: "Color mode", sub: "Dark, light or system", words: "colour night theme" },
  { tab: A, section: "Color", label: "Accent color", sub: "Matches your Windows accent", words: "colour highlight theme" },
  { tab: A, section: "Language", label: "Display language", sub: "26 languages — auto-detects OS language by default", words: "translation locale sprache idioma langue язык 语言 言語 언어 لغة" },
  { tab: A, section: "Typography", label: "Interface font", sub: "Choose the typeface used throughout the application", words: "text inter segoe roboto" },

  { tab: L, section: "Alerts", label: "Download complete", sub: "Notify when a file finishes", words: "notification done toast", toggle: "notifComplete" },
  { tab: L, section: "Alerts", label: "Download failed", sub: "Notify on error", words: "notification", toggle: "notifFailed" },
  { tab: L, section: "Alerts", label: "Download paused", sub: "Notify on automatic pause", words: "notification", toggle: "notifPause" },
  { tab: L, section: "Sound", label: "Play sound on complete", sub: "Audio cue when a download finishes", words: "mute beep notification", toggle: "notifSound" },
  { tab: L, section: "Sound", label: "Sound preset", sub: "Which sound plays", words: "chime ding", under: "Play sound on complete" },

  // CAPTCHA switches need the consent on their own page, so none toggle from results.
  { tab: C, section: "Solver Engine", label: "Enable automated CAPTCHA solving", sub: "Master switch for all solver backends", words: "consent risk accept" },
  { tab: C, section: "Built-in Solvers", label: "Audio solver / speech-to-text", sub: "Solves audio CAPTCHA challenges locally" },
  { tab: C, section: "Built-in Solvers", label: "hCaptcha support", sub: "Handle hCaptcha challenges" },
  { tab: C, section: "Built-in Solvers", label: "reCAPTCHA v2 / v3", sub: "Handle Google reCAPTCHA challenges" },
  { tab: C, section: "Built-in Solvers", label: "Image / positional click", sub: "Off by default — experimental" },
  { tab: C, section: "Built-in Solvers", label: "Auto-skip after timeout", sub: "Skip unsolvable challenges after delay" },
  { tab: C, section: "Built-in Solvers", label: "CAPTCHA sound alert", sub: "Play a sound when a challenge appears", words: "notification" },
  { tab: C, section: "External API Solvers", label: "2captcha / Anti-Captcha", sub: "Paid API service", words: "anticaptcha" },
  { tab: C, section: "External API Solvers", label: "API key", sub: "Stored securely in system keychain", words: "2captcha token", under: "2captcha / Anti-Captcha" },
  { tab: C, section: "External API Solvers", label: "FlareSolverr", sub: "Local Cloudflare bypass service", words: "cloudflare" },
  { tab: C, section: "External API Solvers", label: "FlareSolverr endpoint", words: "url address server", under: "FlareSolverr" },
  { tab: C, section: "External API Solvers", label: "Auto-solve CAPTCHAs in Explore", sub: "Page and link verification", under: "Auto-solve every CAPTCHA" },
  { tab: C, section: "External API Solvers", label: "Auto-solve every CAPTCHA", sub: "Send new challenges straight to the solver" },
  { tab: C, section: "External API Solvers", label: "Auto-open Cloudflare Turnstile in browser", sub: "Launch helper in default browser" },
  { tab: C, section: "Pending Challenges", label: "Pending Challenges", sub: "Waiting to be solved", words: "queue" },

  { tab: "routes", section: "Connections", label: "Route Type", sub: "Direct, SOCKS5, HTTP proxy, system VPN or WireGuard", words: "vpn" },
  { tab: "routes", section: "Connections", label: "Auto-switch VPN / proxy when a host quota is hit", sub: "On the Connections page", words: "rotate limit ip", page: "routes" },
  { tab: "routes", section: "Connections", label: "Include proxies when switching", sub: "On the Connections page", words: "rotate", page: "routes" },
  { tab: "routes", section: "Connections", label: "Continue when the VPN is off", sub: "On the Connections page", words: "ip leak kill switch direct fallback hold wait", page: "routes" },
  { tab: "routes", section: "Connections", label: "Connection for new downloads", sub: "On the Connections page", words: "default vpn proxy wireguard", page: "routes" },
  { tab: "routes", section: "Connections", label: "VPN providers, WireGuard files and proxies", sub: "On the Connections page", words: "import conf add mullvad proton nord", page: "routes" },
  { tab: "accounts", section: "Accounts", label: "Provider & Hoster Accounts", sub: "Google Drive, Real-Debrid, Mega, 1Fichier, Rapidgator, MediaFire", words: "login sign in premium password cookie token oauth api key" },
];

const SHORTCUTS: SettingEntry[] = HOTKEY_COMMANDS.map((c) => ({
  tab: "shortcuts", section: c.group, label: c.label, sub: c.description,
  words: `shortcut hotkey keyboard key binding ${c.defaultBindings.join(" ")}`,
}));
const THEME_ENTRIES: SettingEntry[] = THEMES.map((t) => ({
  tab: "appearance", section: "Theme", label: t.name, sub: t.description, words: "theme colour color palette", anchor: `theme:${t.id}`,
}));

/** Everything searchable, given the plugins the engine reports. */
export function allEntries(plugins: { display_name: string; hosts: string[] }[]): SettingEntry[] {
  return [
    ...SETTING_ENTRIES, ...SHORTCUTS, ...THEME_ENTRIES,
    ...plugins.map((p): SettingEntry => ({
      tab: "plugins", section: "Plugins", label: p.display_name, sub: p.hosts.slice(0, 3).join(", "),
      words: `plugin site provider ${p.hosts.join(" ")}`, plugin: p.display_name,
    })),
  ];
}

/** Entries containing every word, best first: label start, label, then the rest. */
export function searchSettings(entries: SettingEntry[], query: string, tabLabel: (tab: SettingsView) => string): SettingEntry[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return [];
  const scored = entries.flatMap((entry) => {
    const label = entry.label.toLowerCase();
    const rest = [entry.section, tabLabel(entry.tab), entry.sub, entry.words].join(" ").toLowerCase();
    let score = entry.plugin ? -1 : 0;
    for (const word of words) {
      if (label.startsWith(word)) score += 4;
      else if (label.split(/[^a-z0-9]+/).some((part) => part.startsWith(word))) score += 3;
      else if (label.includes(word)) score += 2;
      else if (rest.includes(word)) score += 1;
      else return [];
    }
    return [{ entry, score }];
  });
  return scored.sort((a, b) => b.score - a.score).map((s) => s.entry);
}
