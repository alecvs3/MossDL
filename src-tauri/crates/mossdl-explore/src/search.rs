//! Wave 7 Rust multi-page Explore search (`engine/explore_search.py` + `explore_request.py`
//! + `explore_press.py`), calling `mossdl_explore_rank::explore_pick::handle_request` directly
//! in-process with `SolveBudget` and universal `explore_search_cancel`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;
use std::time::{Duration, Instant};

use regex::Regex;
use serde_json::{json, Value};
use url::Url;

use crate::crawl::{crawl_single_page, CrawlOptions};
use crate::host_deps::ExploreOutcome;
use crate::ExploreRuntime;

pub const MAX_PAGES: usize = 8;
pub const STOP_AT: f64 = 0.90;
pub const CARRY: f64 = 0.3;
pub const SAME_FOLDER: f64 = 0.8;
pub const TIME_LIMIT: Duration = Duration::from_secs(90);
pub const MAX_LINKS: usize = 800;
pub const MAX_FILES: usize = 18;
pub const LIKELY: f64 = 0.60;
pub const SAME_CHANCE: f64 = 0.05;
pub const MAX_OFFERED_BUTTONS: usize = 2;
pub const MAX_PAGE_SOLVES: usize = 3;

#[derive(Default)]
pub struct SolveBudget {
    hosts: HashSet<String>,
}

impl SolveBudget {
    pub fn allow(&mut self, host: &str) -> bool {
        if self.hosts.contains(host) || self.hosts.len() >= MAX_PAGE_SOLVES {
            return false;
        }
        self.hosts.insert(host.to_string());
        true
    }
}

pub fn page_key(url: &str) -> String {
    let Ok(u) = Url::parse(url) else { return url.to_string() };
    let host = u.host_str().unwrap_or("").trim_start_matches("www.");
    format!("{host}{}", u.path().trim_end_matches('/'))
}

fn folder_of(key: &str) -> &str {
    key.rsplit_once('/').map(|(a, _)| a).unwrap_or("")
}

fn is_download_button(el: &Value) -> bool {
    static DL_RE: OnceLock<Regex> = OnceLock::new();
    static VETO_RE: OnceLock<Regex> = OnceLock::new();
    let dl_re = DL_RE.get_or_init(|| Regex::new(r"(?i)\bdownload|\bget (?:the )?(?:file|link|installer)\b").unwrap());
    let veto_re = VETO_RE.get_or_init(|| {
        Regex::new(r"(?i)\b(?:buy|purchase|subscribe|sign|log ?in|register|premium|donate|checkout|order|trial|upgrade|install (?:our|the) app|manager|accelerat)").unwrap()
    });
    let tag = el.get("tag").and_then(Value::as_str).unwrap_or("");
    let target = el.get("target_url").and_then(Value::as_str).unwrap_or("");
    let method = el.get("method").and_then(Value::as_str).unwrap_or("GET");
    let followable = el.get("followable").and_then(Value::as_bool).unwrap_or(true);
    let has_item = el.get("item_id").is_some_and(|v| !v.is_null());
    let text = el.get("text").and_then(Value::as_str).unwrap_or("");
    tag != "a" && !target.starts_with("http") && method == "GET" && followable && !has_item && dl_re.is_match(text) && !veto_re.is_match(text)
}

fn known_file(el: &Value) -> bool {
    let followable = el.get("followable").and_then(Value::as_bool).unwrap_or(true);
    let has_hint = el.get("filename_hint").and_then(Value::as_str).is_some_and(|s| !s.is_empty());
    let kind = el.get("file_kind").and_then(Value::as_str).unwrap_or("");
    !followable && has_hint && !matches!(kind, "pictures" | "checksums")
}

fn file_name_of(el: &Value) -> String {
    if el.get("is_multipart").and_then(Value::as_bool).unwrap_or(false) {
        if let Some(base) = el.get("multipart_base").and_then(Value::as_str).filter(|s| !s.is_empty()) {
            return base.to_ascii_lowercase();
        }
    }
    if known_file(el) {
        if let Some(hint) = el.get("filename_hint").and_then(Value::as_str).filter(|s| !s.is_empty()) {
            return hint.to_ascii_lowercase();
        }
    }
    let target = el.get("target_url").and_then(Value::as_str).unwrap_or("");
    if let Ok(u) = Url::parse(target) {
        if let Some(seg) = u.path_segments().and_then(|s| s.last()).filter(|s| !s.is_empty()) {
            return seg.to_ascii_lowercase();
        }
    }
    el.get("text").and_then(Value::as_str).unwrap_or("").to_ascii_lowercase()
}

#[derive(Clone)]
struct FoundFile {
    value: f64,
    element: Value,
    page: String,
    chance: f64,
    reasons: Vec<String>,
}

/// Cancel an active Explore search (`explore_search_cancel` RPC).
pub fn cancel_search(runtime: &ExploreRuntime, progress_id: &str) -> Value {
    let cancelled = runtime.session.cancel_progress(progress_id);
    json!({ "cancelled": cancelled })
}

pub async fn search_page(runtime: &ExploreRuntime, opts: CrawlOptions) -> ExploreOutcome {
    let began = Instant::now();
    let cancel = runtime.session.register_cancel(&opts.search_id);
    let mut budget = SolveBudget::default();

    let first_outcome = crawl_single_page(runtime, &opts, false).await;
    let first = match first_outcome {
        ExploreOutcome::Handled(v) => v,
        fb @ ExploreOutcome::FallbackToPython { .. } => {
            runtime.session.finish_cancel(&opts.search_id);
            return fb;
        }
    };

    let mut opened: HashSet<String> = HashSet::new();
    opened.insert(page_key(&opts.url));
    if let Some(fu) = first.get("final_url").and_then(Value::as_str) {
        opened.insert(page_key(fu));
    }

    let mut queue: HashMap<String, (f64, String)> = HashMap::new();
    let mut files: HashMap<String, FoundFile> = HashMap::new();
    let mut gates: Vec<Value> = Vec::new();
    let mut read_pages: Vec<String> = Vec::new();
    let mut buttons: Vec<(f64, String, Value)> = Vec::new();
    let mut pages = vec![opts.url.clone()];
    let mut none_prob = 1.0f64;

    let mut current_resp = first.clone();
    let mut current_page = opts.url.clone();
    let mut current_chance = 1.0f64;
    let stopped: &str;

    loop {
        if current_resp.get("gated").and_then(Value::as_bool).unwrap_or(false) {
            gates.push(json!({
                "url": current_resp.get("verification_url").and_then(Value::as_str).unwrap_or(&current_page),
                "page_url": current_page,
                "chance": (current_chance * 10000.0).round() / 10000.0,
                "gate_type": current_resp.get("gate_type"),
                "reason": current_resp.get("terminal_reason"),
            }));
        }

        let here = page_key(&current_page);
        read_pages.push(here.clone());

        if let Some(els) = current_resp.get("elements").and_then(Value::as_array) {
            if let Some(btn) = els.iter().find(|e| is_download_button(e)) {
                buttons.push((current_chance, current_page.clone(), btn.clone()));
            }

            let mut link_items: Vec<(String, Value)> = Vec::new();
            let mut seen_keys: HashSet<String> = HashSet::new();
            for el in els {
                let target = el.get("target_url").and_then(Value::as_str).unwrap_or("");
                if !target.starts_with("http") {
                    continue;
                }
                let key = page_key(target);
                if key == here && !known_file(el) {
                    continue;
                }
                if seen_keys.insert(key.clone()) {
                    link_items.push((key, el.clone()));
                    if link_items.len() >= MAX_LINKS {
                        break;
                    }
                }
            }

            if !link_items.is_empty() {
                let pick_req = json!({
                    "goal": opts.request,
                    "start": opts.url,
                    "here": current_page,
                    "links": link_items.iter().map(|(_, e)| json!({
                        "url": e.get("target_url").and_then(Value::as_str).unwrap_or(""),
                        "text": e.get("text").and_then(Value::as_str).unwrap_or(""),
                    })).collect::<Vec<_>>(),
                });
                if let Ok(answer) = mossdl_explore_rank::explore_pick::handle_request(&pick_req) {
                    let carried = current_chance.powf(CARRY);
                    if let Some(rated_links) = answer.get("links").and_then(Value::as_array) {
                        for ((key, el), link) in link_items.into_iter().zip(rated_links.iter()) {
                            let ch = link.get("chance").and_then(Value::as_f64).unwrap_or(0.0);
                            let wt = link.get("weight").and_then(Value::as_f64).unwrap_or(1.0);
                            let is_f = link.get("is_file").and_then(Value::as_bool).unwrap_or(false);
                            let val = ch * wt * carried;
                            if is_f || known_file(&el) {
                                let name = file_name_of(&el);
                                let replace = files.get(&name).is_none_or(|f| val > f.value);
                                if replace {
                                    files.insert(
                                        name,
                                        FoundFile {
                                            value: val,
                                            element: el,
                                            page: current_page.clone(),
                                            chance: 0.0,
                                            reasons: Vec::new(),
                                        },
                                    );
                                }
                            } else if el.get("followable").and_then(Value::as_bool).unwrap_or(true)
                                && !opened.contains(&key)
                            {
                                let prev = queue.get(&key).map(|(v, _)| *v).unwrap_or(0.0);
                                if val > prev {
                                    if let Some(tu) = el.get("target_url").and_then(Value::as_str) {
                                        queue.insert(key, (val, tu.to_string()));
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // Rate top files against each other in-process.
        let mut sorted_names: Vec<String> = files.keys().cloned().collect();
        sorted_names.sort_by(|a, b| {
            files[b]
                .value
                .partial_cmp(&files[a].value)
                .unwrap_or(std::cmp::Ordering::Equal)
        });
        sorted_names.truncate(MAX_FILES);

        let worth_next = next_page_key(&queue, &read_pages)
            .map(|k| page_worth(&queue, &read_pages, &k))
            .unwrap_or(0.0);

        if !sorted_names.is_empty() {
            let rate_req = json!({
                "goal": opts.request,
                "start": opts.url,
                "unopened": worth_next,
                "files": sorted_names.iter().map(|n| {
                    let f = &files[n];
                    json!({
                        "name": n,
                        "url": f.element.get("target_url").and_then(Value::as_str).unwrap_or(""),
                        "text": f.element.get("text").and_then(Value::as_str).unwrap_or(""),
                        "page": f.page,
                        "value": f.value,
                    })
                }).collect::<Vec<_>>(),
            });
            if let Ok(ans) = mossdl_explore_rank::explore_pick::handle_request(&rate_req) {
                none_prob = ans.get("none").and_then(Value::as_f64).unwrap_or(1.0);
                if let Some(rated) = ans.get("files").and_then(Value::as_array) {
                    for (name, r) in sorted_names.iter().zip(rated.iter()) {
                        if let Some(f) = files.get_mut(name) {
                            f.chance = r.get("chance").and_then(Value::as_f64).unwrap_or(0.0);
                            f.reasons = r
                                .get("reasons")
                                .and_then(Value::as_array)
                                .map(|arr| arr.iter().filter_map(|v| v.as_str().map(str::to_string)).collect())
                                .unwrap_or_default();
                        }
                    }
                }
            }
        }

        let best = files.values().map(|f| f.chance).fold(0.0f64, f64::max);
        if !opts.search_id.is_empty() {
            runtime.deps.emit_event(
                "ExploreSolverProgress",
                None,
                json!({
                    "request_id": opts.search_id,
                    "step": "search",
                    "pages": pages.len(),
                    "files": files.len(),
                    "best": (best * 10000.0).round() / 10000.0,
                }),
            );
        }

        if best >= STOP_AT {
            stopped = "sure";
            break;
        }
        if cancel.is_cancelled() {
            stopped = "cancelled";
            break;
        }
        if queue.is_empty() {
            stopped = "no_more_pages";
            break;
        }
        if pages.len() >= MAX_PAGES {
            stopped = "page_limit";
            break;
        }
        if began.elapsed() >= TIME_LIMIT {
            stopped = "time_limit";
            break;
        }

        let mut next_resp: Option<(String, f64, Value)> = None;
        while !queue.is_empty() && pages.len() < MAX_PAGES && !cancel.is_cancelled() {
            let Some(key) = next_page_key(&queue, &read_pages) else { break };
            let Some((ch, next_url)) = queue.remove(&key) else { break };
            opened.insert(key);
            pages.push(next_url.clone());
            let host = Url::parse(&next_url).ok().and_then(|u| u.host_str().map(str::to_string)).unwrap_or_default();
            let side_opts = CrawlOptions {
                url: next_url.clone(),
                force_headless: false,
                auth: None,
                source_url: opts.url.clone(),
                request: String::new(),
                search_id: opts.search_id.clone(),
                allow_headless: budget.allow(&host),
            };
            if let ExploreOutcome::Handled(v) = crawl_single_page(runtime, &side_opts, true).await {
                next_resp = Some((next_url, ch, v));
                break;
            }
        }
        match next_resp {
            Some((p, ch, r)) => {
                current_page = p;
                current_chance = ch;
                current_resp = r;
            }
            None => {
                stopped = if cancel.is_cancelled() {
                    "cancelled"
                } else if !queue.is_empty() {
                    "page_limit"
                } else {
                    "no_more_pages"
                };
                break;
            }
        }
    }

    runtime.session.finish_cancel(&opts.search_id);

    // Assemble final output matching `engine/explore_search.py::_result`.
    let gated_pages: HashSet<String> = gates
        .iter()
        .filter_map(|g| g.get("page_url").and_then(Value::as_str).map(str::to_string))
        .collect();
    let mut rated: Vec<FoundFile> = files.into_values().filter(|f| f.chance > 0.0).collect();
    rated.sort_by(|a, b| b.chance.partial_cmp(&a.chance).unwrap_or(std::cmp::Ordering::Equal));
    for i in 0..rated.len().saturating_sub(1) {
        if gated_pages.contains(&rated[i].page)
            && !gated_pages.contains(&rated[i + 1].page)
            && (rated[i].chance - rated[i + 1].chance) < SAME_CHANCE
        {
            rated.swap(i, i + 1);
        }
    }

    let mut chosen_elements: Vec<Value> = Vec::new();
    let mut chosen_urls: HashSet<String> = HashSet::new();
    for f in &rated {
        let mut el = f.element.clone();
        if let Some(obj) = el.as_object_mut() {
            obj.insert("chance".to_string(), json!((f.chance * 10000.0).round() / 10000.0));
            obj.insert("chance_reasons".to_string(), json!(f.reasons));
            obj.insert("found_on".to_string(), json!(f.page));
            obj.insert("mirrors".to_string(), json!([]));
        }
        if let Some(u) = el.get("target_url").and_then(Value::as_str) {
            chosen_urls.insert(u.to_string());
        }
        chosen_elements.push(el);
    }

    let best = rated.first().map(|f| f.chance).unwrap_or(0.0);
    let mut offered_btns: Vec<Value> = Vec::new();
    if best < LIKELY {
        buttons.sort_by(|a, b| b.0.partial_cmp(&a.0).unwrap_or(std::cmp::Ordering::Equal));
        for (_, page, mut btn) in buttons.into_iter().take(MAX_OFFERED_BUTTONS) {
            if let Some(obj) = btn.as_object_mut() {
                obj.insert("found_on".to_string(), json!(page));
            }
            offered_btns.push(btn);
        }
    }

    let rest: Vec<Value> = first
        .get("elements")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter(|e| {
                    e.get("target_url")
                        .and_then(Value::as_str)
                        .is_none_or(|u| !chosen_urls.contains(u))
                })
                .cloned()
                .collect()
        })
        .unwrap_or_default();

    let btn_ids: Vec<Value> = offered_btns.iter().map(|b| b.get("id").cloned().unwrap_or(Value::Null)).collect();
    let mut all_elements = chosen_elements;
    all_elements.extend(offered_btns);
    all_elements.extend(rest);

    let mut out = first;
    if let Some(obj) = out.as_object_mut() {
        let total = all_elements.len();
        obj.insert("elements".to_string(), Value::Array(all_elements));
        obj.insert("total_elements".to_string(), json!(total));
        if !rated.is_empty() {
            obj.insert("terminal".to_string(), json!(false));
        }
        obj.insert(
            "pick".to_string(),
            json!({
                "request": opts.request,
                "pages": pages,
                "stopped": stopped,
                "files": rated.len(),
                "buttons": btn_ids,
                "none": (none_prob * 10000.0).round() / 10000.0,
                "gates": gates,
            }),
        );
    }
    ExploreOutcome::Handled(out)
}

fn page_worth(queue: &HashMap<String, (f64, String)>, read_pages: &[String], key: &str) -> f64 {
    let Some((base, _)) = queue.get(key) else { return 0.0 };
    let folder = folder_of(key);
    let beside = if folder.is_empty() {
        0
    } else {
        read_pages.iter().filter(|k| folder_of(k) == folder).count() as i32
    };
    base * SAME_FOLDER.powi(beside)
}

fn next_page_key(queue: &HashMap<String, (f64, String)>, read_pages: &[String]) -> Option<String> {
    queue
        .keys()
        .max_by(|a, b| {
            page_worth(queue, read_pages, a)
                .partial_cmp(&page_worth(queue, read_pages, b))
                .unwrap_or(std::cmp::Ordering::Equal)
        })
        .cloned()
}
