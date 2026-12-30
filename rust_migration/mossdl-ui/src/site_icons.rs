//! The icon of a site beside its downloads, as `src/figma/ui/SiteIcon.tsx`: the engine looks it up once,
//! and until then, or without one, the first letter is shown. Pictures nobody looks at are freed.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::net::Ipv4Addr;
use std::path::Path;
use std::sync::Arc;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use base64::Engine as _;
use gpui_kit::*;
use serde_json::{json, Map, Value};

use crate::kept_file::KeptFile;
use crate::shell_view::MossdlAppView;
use crate::theme::{host_from_url, UiPalette};

const FILE: &str = "site_icons.json";
const MAX_KEPT: usize = 120;
const MAX_KEPT_CHARS: usize = 12_288;
/// Longer than in the current app, because asking again starts Python.
const KEEP_ICON: u64 = 7 * 24 * 3600;
const KEEP_MISS: u64 = 3 * 24 * 3600;
/// Hosts drawn together are asked together; the engine takes 64 at once.
const GATHER: Duration = Duration::from_millis(30);
const AT_ONCE: usize = 64;
/// The engine answers "still fetching" for slow sites.
const ASK_AGAIN: Duration = Duration::from_secs(4);
const MAX_TRIES: u8 = 2;
const AFTER_FAILURE: Duration = Duration::from_secs(60);

struct Known {
    /// A data URL, or `None` for a site without an icon.
    icon: Option<String>,
    at: u64,
    /// Not after "still fetching": that says nothing about the site.
    keep: bool,
}

#[derive(Default)]
struct SiteIcons {
    app: Option<WeakEntity<MossdlAppView>>,
    file: Option<KeptFile>,
    known: HashMap<String, Known>,
    pictures: HashMap<String, Arc<RenderImage>>,
    /// How many places draw this host now.
    users: HashMap<String, usize>,
    wanted: BTreeSet<String>,
    /// Being asked for or decoded.
    busy: HashSet<String>,
    not_before: HashMap<String, Instant>,
    tries: HashMap<String, u8>,
    gathering: bool,
}

impl Global for SiteIcons {}

fn now_unix() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |time| time.as_secs())
}

/// The host as the engine names it. Addresses and names in the local network have no icon to look for.
fn site_of(url: &str) -> (String, bool) {
    let host = host_from_url(url).to_lowercase();
    let host = host.rsplit('@').next().unwrap_or_default().split([':', '?', '#']).next().unwrap_or_default();
    let host = host.strip_prefix("www.").unwrap_or(host).to_string();
    let known_name = host.contains('.') && !host.starts_with('[') && host.parse::<Ipv4Addr>().is_err();
    (host, known_name)
}

fn image_of(data_url: &str) -> Option<Image> {
    let (mime, body) = data_url.strip_prefix("data:")?.split_once(";base64,")?;
    let format = match mime {
        "image/x-icon" | "image/vnd.microsoft.icon" => ImageFormat::Ico,
        other => ImageFormat::from_mime_type(other)?,
    };
    Some(Image::from_bytes(format, base64::engine::general_purpose::STANDARD.decode(body.trim()).ok()?))
}

impl SiteIcons {
    fn settle(&mut self, host: &str, icon: Option<String>, keep: bool) {
        self.not_before.remove(host);
        self.tries.remove(host);
        self.known.insert(host.into(), Known { icon, at: now_unix(), keep });
    }

    fn load(&mut self, kept: &Value) {
        let now = now_unix();
        for (host, entry) in kept.as_object().into_iter().flatten() {
            let icon = entry["icon"].as_str().map(str::to_string);
            let at = entry["at"].as_u64().unwrap_or(0);
            if now.saturating_sub(at) < if icon.is_some() { KEEP_ICON } else { KEEP_MISS } {
                self.known.insert(host.clone(), Known { icon, at, keep: true });
            }
        }
    }

    fn save(&self) {
        let Some(file) = &self.file else { return };
        let fits = |known: &Known| known.keep && known.icon.as_ref().is_none_or(|icon| icon.len() <= MAX_KEPT_CHARS);
        let mut kept: Vec<_> = self.known.iter().filter(|(_, known)| fits(known)).collect();
        kept.sort_by_key(|(_, known)| std::cmp::Reverse(known.at));
        let kept: Map<String, Value> = kept.into_iter().take(MAX_KEPT).map(|(host, k)| (host.clone(), json!({ "icon": k.icon, "at": k.at }))).collect();
        file.write(&Value::Object(kept));
    }

    /// Takes in one answer; true when some hosts are still being fetched.
    fn take(&mut self, hosts: &[String], answer: &Value, now: Instant) -> bool {
        let pending: Vec<&str> = answer["pending"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        let mut again = false;
        for host in hosts {
            self.busy.remove(host);
            let icon = answer["icons"][host].as_str().map(str::to_string);
            if icon.is_some() || !pending.contains(&host.as_str()) {
                self.settle(host, icon, true);
                continue;
            }
            let tries = self.tries.entry(host.clone()).or_default();
            *tries += 1;
            if *tries > MAX_TRIES {
                self.settle(host, None, false);
            } else {
                self.not_before.insert(host.clone(), now + ASK_AGAIN);
                again = true;
            }
        }
        self.save();
        again
    }
}

fn want(host: &str, cx: &mut App) {
    let now = cx.background_executor().now();
    let icons = cx.default_global::<SiteIcons>();
    if icons.busy.contains(host) || icons.app.is_none() || icons.not_before.get(host).is_some_and(|at| *at > now) {
        return;
    }
    match icons.known.get(host) {
        Some(Known { icon: None, .. }) => {}
        Some(Known { icon: Some(data), .. }) => {
            let data = data.clone();
            decode(host.to_string(), data, cx);
        }
        None => {
            icons.wanted.insert(host.to_string());
            if !std::mem::replace(&mut icons.gathering, true) {
                let gather = cx.background_executor().timer(GATHER);
                cx.spawn(async move |cx| {
                    gather.await;
                    cx.update(ask);
                })
                .detach();
            }
        }
    }
}

fn ask(cx: &mut App) {
    let icons = cx.default_global::<SiteIcons>();
    icons.gathering = false;
    let hosts: Vec<String> = std::mem::take(&mut icons.wanted).into_iter().take(AT_ONCE).collect();
    let Some(app) = icons.app.as_ref().and_then(WeakEntity::upgrade) else { return };
    // Without an engine there is nobody to ask; the next draw wants them again.
    if hosts.is_empty() || !app.read(cx).live.connected() {
        return;
    }
    cx.default_global::<SiteIcons>().busy.extend(hosts.iter().cloned());
    app.update(cx, |app, cx| {
        app.call("favicons_get", json!({ "hosts": hosts }), cx, move |_, answer, cx| {
            let now = cx.background_executor().now();
            let icons = cx.default_global::<SiteIcons>();
            match answer {
                Ok(answer) if icons.take(&hosts, &answer, now) => {
                    let later = cx.background_executor().timer(ASK_AGAIN);
                    cx.spawn(async move |_, cx| {
                        later.await;
                        // Those still on screen ask again when they are drawn.
                        cx.update(|cx| cx.refresh_windows());
                    })
                    .detach();
                }
                Ok(_) => {}
                Err(error) => {
                    eprintln!("[mossdl-ui] [SITE_ICONS] {error}");
                    for host in &hosts {
                        icons.busy.remove(host);
                        icons.not_before.insert(host.clone(), now + AFTER_FAILURE);
                    }
                }
            }
            cx.refresh_windows();
        });
    });
}

fn decode(host: String, data: String, cx: &mut App) {
    cx.default_global::<SiteIcons>().busy.insert(host.clone());
    let svg = cx.svg_renderer();
    let decoded = cx.background_executor().spawn(async move {
        let image = image_of(&data).ok_or("not a picture")?;
        image.to_image_data(svg).map_err(|error| error.to_string())
    });
    cx.spawn(async move |cx| {
        let decoded = decoded.await;
        cx.update(|cx| {
            let icons = cx.default_global::<SiteIcons>();
            icons.busy.remove(&host);
            match decoded {
                // It can have been scrolled away meanwhile.
                Ok(picture) if icons.users.contains_key(&host) => _ = icons.pictures.insert(host, picture),
                Ok(_) => {}
                Err(error) => {
                    eprintln!("[mossdl-ui] [SITE_ICONS] {host}: {error}");
                    icons.settle(&host, None, true);
                }
            }
            cx.refresh_windows();
        });
    })
    .detach();
}

/// Exists while a place draws this host.
struct Shown;

impl Shown {
    fn new(host: String, cx: &mut Context<Self>) -> Self {
        *cx.default_global::<SiteIcons>().users.entry(host.clone()).or_default() += 1;
        cx.on_release(move |_, cx| {
            let icons = cx.default_global::<SiteIcons>();
            let left = icons.users.get(&host).map_or(0, |users| users - 1);
            if left > 0 {
                icons.users.insert(host.clone(), left);
                return;
            }
            icons.users.remove(&host);
            if let Some(picture) = icons.pictures.remove(&host) {
                cx.drop_image(picture, None);
            }
        })
        .detach();
        Self
    }
}

#[derive(IntoElement)]
pub struct SiteIcon {
    host: String,
    fetchable: bool,
    palette: UiPalette,
}

pub fn site_icon(url: &str, palette: UiPalette) -> SiteIcon {
    let (host, fetchable) = site_of(url);
    SiteIcon { host, fetchable, palette }
}

impl RenderOnce for SiteIcon {
    fn render(self, window: &mut Window, cx: &mut App) -> impl IntoElement {
        let tile = div().size_full().rounded(px(3.0)).overflow_hidden().flex().items_center().justify_center();
        if self.fetchable {
            let host = self.host.clone();
            window.use_keyed_state(ElementId::from((ElementId::from("site-icon"), host.clone())), cx, |_, cx| Shown::new(host, cx));
            if let Some(picture) = cx.default_global::<SiteIcons>().pictures.get(&self.host).cloned() {
                return tile.child(img(picture).size_full());
            }
            want(&self.host, cx);
        }
        let letter = self.host.chars().next().unwrap_or('?').to_uppercase().to_string();
        tile.bg(self.palette.bg_surface_3).text_size(rems(0.56)).font_weight(FontWeight::BOLD).text_color(self.palette.fg_strong).child(letter)
    }
}

impl MossdlAppView {
    /// Icons are asked for through this window's engine and kept in `folder`. Call on each draw.
    pub(crate) fn serve_site_icons(&self, folder: Option<&Path>, cx: &mut Context<Self>) {
        let app = cx.weak_entity();
        let icons = cx.default_global::<SiteIcons>();
        if icons.app.as_ref() != Some(&app) {
            icons.app = Some(app);
        }
        if let (None, Some(folder)) = (&icons.file, folder) {
            let file = KeptFile::new(folder.into(), FILE);
            if let Some(kept) = file.read() {
                icons.load(&kept);
            }
            icons.file = Some(file);
        }
    }
}

/// For tests: the hosts whose picture is in memory.
pub fn pictures_in_memory(cx: &App) -> Vec<String> {
    cx.try_global::<SiteIcons>().map(|icons| icons.pictures.keys().cloned().collect()).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::{image_of, site_of, SiteIcons, KEEP_MISS, MAX_TRIES};
    use serde_json::json;
    use std::time::Instant;

    #[test]
    fn only_names_on_the_internet_are_looked_up() {
        let look = |url: &str| site_of(url);
        assert_eq!(look("https://www.Example.com/a.zip"), ("example.com".into(), true));
        assert_eq!(look("https://user:pw@files.example.com:8443/a"), ("files.example.com".into(), true));
        assert_eq!(look("http://127.0.0.1:5000/a"), ("127.0.0.1".into(), false));
        assert!(!look("http://nas/a").1 && !look("http://[::1]/a").1 && !look("").1);
    }

    #[test]
    fn slow_sites_are_asked_again_but_not_for_ever() {
        let mut icons = SiteIcons::default();
        let hosts = ["a.com".to_string(), "b.com".to_string()];
        let answer = json!({ "icons": { "a.com": "data:image/png;base64,AA==", "b.com": null }, "pending": ["b.com"] });
        for _ in 0..MAX_TRIES {
            assert!(icons.take(&hosts, &answer, Instant::now()));
            assert!(icons.known.contains_key("a.com") && !icons.known.contains_key("b.com"));
        }
        assert!(!icons.take(&hosts, &answer, Instant::now()));
        assert!(icons.known["b.com"].icon.is_none() && !icons.known["b.com"].keep);
    }

    #[test]
    fn old_answers_are_forgotten() {
        let mut icons = SiteIcons::default();
        let now = super::now_unix();
        icons.load(&json!({ "new.com": { "icon": null, "at": now }, "old.com": { "icon": null, "at": now - KEEP_MISS - 1 } }));
        assert_eq!(icons.known.keys().collect::<Vec<_>>(), ["new.com"]);
        assert!(image_of("data:image/x-icon;base64,AAABAA==").is_some() && image_of("data:text/html;base64,AAAA").is_none());
    }
}
