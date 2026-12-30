//! Download control promotion and declared mirror-row grouping.
//! Exact port of `engine/explore_mirror_rows.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use url::Url;

use super::format_links::{format_link_label, is_mirror_word, star_best_format};
use super::intent::{
    creator_post, creator_shop, free_download_button, is_locker_navigation, post_attachment,
    release_child,
};
use super::mirror_links::{group_mirror_links, opens_one_file};
use super::other_product::{
    hold_back_help, is_other_program_article, is_site_file, marks_main_content,
    prefer_own_hosted_files,
};
use crate::dom_tools::{urldefrag, CleanedElementDto, MatrixElementDto, MirrorRow};

const SPONSOR_TRAP_HOSTS: &[&str] = &[
    "avast.com", "mcafee.com", "norton.com", "avg.com", "opera.com", "totalav.com", "youtu.be",
    "youtube.com", "discord.gg", "discord.com", "patreon.com", "ko-fi.com", "addtoany.com",
    "virustotal.com",
];

const STOP_TITLE_WORDS: &[&str] = &[
    "download", "free", "mod", "mods", "pack", "shader", "shaders", "for", "the", "and", "with",
    "from", "latest", "version", "minecraft", "beamng", "gta", "ets2", "ats", "windows", "linux",
    "macos", "android", "official", "full", "file", "files", "all",
];

fn title_tokens(title: &str) -> HashSet<String> {
    title
        .to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| {
            let min_len = if w.is_ascii() { 3 } else { 2 };
            w.chars().count() >= min_len
                && !STOP_TITLE_WORDS.contains(w)
                && !w.chars().all(|c| c.is_ascii_digit())
        })
        .map(str::to_string)
        .collect()
}

pub fn is_declared_file_step(source_url: &str, target_url: &str, label: &str) -> bool {
    static STEP_RE: OnceLock<Regex> = OnceLock::new();
    if !(target_url.starts_with("https://") || target_url.starts_with("http://")) {
        return false;
    }
    let re = STEP_RE.get_or_init(|| {
        Regex::new(r"(?i)^\s*(?:continue|proceed)\s+to\s+(?:your|the)\s+(?:file|download)\s*[\u2192\u00bb>]?\s*$").unwrap()
    });
    if !re.is_match(label) {
        return false;
    }
    Url::parse(source_url)
        .ok()
        .is_some_and(|u| {
            u.query_pairs().any(|(k, v)| {
                matches!(k.as_ref(), "url" | "target" | "destination") && v == target_url
            })
        })
}

pub fn rank_download_controls(
    raw: &[CleanedElementDto],
    elements: &mut [MatrixElementDto],
    page_title: &str,
    source_url: &str,
    original_url: &str,
    cooling_hosts: &HashSet<String>,
) {
    static DL_CTRL: OnceLock<Regex> = OnceLock::new();
    static DISPATCH: OnceLock<Regex> = OnceLock::new();
    static GATE_BRAND: OnceLock<Regex> = OnceLock::new();
    static PLAT_INST: OnceLock<Regex> = OnceLock::new();
    static SIZE_LBL: OnceLock<Regex> = OnceLock::new();
    static INTER_URL: OnceLock<Regex> = OnceLock::new();
    static INTER_ACT: OnceLock<Regex> = OnceLock::new();
    static PREREQ_H: OnceLock<Regex> = OnceLock::new();
    static NON_DL_URL: OnceLock<Regex> = OnceLock::new();
    static REPORT_LBL: OnceLock<Regex> = OnceLock::new();
    static LOCALE_SEG: OnceLock<Regex> = OnceLock::new();
    static EXT_DL_H: OnceLock<Regex> = OnceLock::new();

    let region_rank = |r: &str| match r {
        "article" => 3,
        "main" => 2,
        "" => 1,
        _ => 0,
    };
    let mut evidence: HashMap<(String, String), usize> = HashMap::new();
    for (idx, el) in raw.iter().enumerate() {
        if region_rank(&el.dom_region) == 0 && el.section_heading.is_empty() {
            continue;
        }
        let key = (el.target_url.clone(), el.text.clone());
        let sc = (region_rank(&el.dom_region), !el.section_heading.is_empty() as i32);
        let replace = match evidence.get(&key) {
            None => true,
            Some(&prev_i) => {
                let p = &raw[prev_i];
                let psc = (region_rank(&p.dom_region), !p.section_heading.is_empty() as i32);
                sc > psc
            }
        };
        if replace {
            evidence.insert(key, idx);
        }
    }

    let subject_tokens = title_tokens(page_title);
    let src_parsed = Url::parse(source_url).ok();
    let src_host = src_parsed
        .as_ref()
        .and_then(|u| u.host_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .trim_start_matches("www.")
        .to_string();
    let loc_re = LOCALE_SEG.get_or_init(|| {
        Regex::new(r"(?i)^/(fr|de|es|it|pt|ru|ja|jp|ko|zh|nl|pl|tr|vi|id|th|ar|sv|cs|ro|hu|el|uk|da|fi|no|he)(?:/|$)").unwrap()
    });
    let src_locale = src_parsed.as_ref().and_then(|u| {
        let path = u.path().to_ascii_lowercase();
        loc_re.captures(&path).map(|c| c[1].to_ascii_lowercase())
    });
    let src_clean = urldefrag(source_url).trim_end_matches('/');
    let has_main = marks_main_content(raw);

    let dl_ctrl = DL_CTRL.get_or_init(|| {
        Regex::new(r#"(?i)^(?:(?:start|free|direct|regular|slow|fast|mirror)\s+download(?:\s+(?:now|here|file|link))?|download(?:\s+(?:now|here|file|link|mod|pack|installer|the\s+installer|latest(?:\s+version)?|from\s+[\w .+-]{1,32}|server\s*\d+|for\s+[\w .+-]{1,24}|\[[^\]]{1,48}\]|\([^)]{1,36}\)|"[^"]{1,48}"|\d+(?:[.,]\d+)?\s*(?:[kKmMgGtT]i?[bB]|bytes)|the\s+zip(?:-?file)?(?:\s+without\s+installer)?|[\w .+-]{1,40}\b(?:pack|mod|installer|setup|zip|rar|7z|exe|msi|apk|iso|mcpack|mcaddon)(?:\s+(?:rp|bp))?))?|create\s+download\s+link|generate\s+(?:download\s+)?link|get\s+(?:file|link|download)|click\s+here\s+to\s+(?:download|continue|proceed)|continue\s+to\s+(?:external\s+site|download|link)|proceed\s+to\s+(?:external\s+site|download|link)|go\s+to\s+(?:external\s+site|download|link)|skip\s+(?:ad|to\s+download)|no\s+thanks,?\s+just\s+take\s+me\s+to\s+the\s+downloads?|take\s+me\s+to\s+the\s+downloads?|(?:telecharger|télécharger|descargar|herunterladen|baixar|scarica|scaricare|pobierz|indir|скачать|загрузить|завантажити|下载|下載|ダウンロード|다운로드|تحميل)(?:\s+[\w .+-]{1,32})?)$"#).unwrap()
    });
    let dispatch_re = DISPATCH.get_or_init(|| {
        Regex::new(r"(?i)(?:/(?:(?:download|downloads)/(?:mirror|file|mod|pack|version|get|start)/|download-mod/\d+|get-(?:manual|installer|file|mod|shared|download)/|(?:download|dl)/\d+(?:$|/|[?&#])|getfile(?:\.\w+)?|package/download/|mod/[^/]+/download)|[?&](?:act=dl|fileid=\d+))").unwrap()
    });
    let gate_brand = GATE_BRAND.get_or_init(|| {
        Regex::new(r"(?i)\b(?:bstlar|boostellar|boostylink|linkvertise|lootlabs|lootlinks|ouo\.io|work\.ink|adfoc\.us|modsfire|modsbase|modsfile|sharemods|mediafire|pixeldrain|gofile|datanodes|fuckingfast|buzzheavier|filekeeper|simfileshare|uploadhaven|megaup)\b").unwrap()
    });
    let plat_inst = PLAT_INST.get_or_init(|| {
        Regex::new(r"(?i)\b(?:windows|linux|macos|android)\b.*\b(?:installer|portable|setup|package|zip|exe|msi|apk|appimage|dmg)\b").unwrap()
    });
    let size_lbl = SIZE_LBL
        .get_or_init(|| Regex::new(r"(?i)^[\[(]?\s*\d+(?:[.,]\d+)?\s*[KMGT]i?B\s*[\])]?$").unwrap());
    let inter_url = INTER_URL
        .get_or_init(|| Regex::new(r"(?i)/(?:download|mirror|go|out|redirect|purchase|link|dl|get)/").unwrap());
    let inter_act = INTER_ACT.get_or_init(|| {
        Regex::new(r"(?i)^(?:continue|proceed|click\s+here|go\s+to\s+site|visit\s+link|open\s+link|get\s+link)$").unwrap()
    });
    let prereq_h = PREREQ_H.get_or_init(|| {
        Regex::new(r"(?i)\b(?:how\s+to\s+install|install\s+(?:forge|optifine|fabric|iris|neoforge|java|modloader)|download\s+(?:forge|optifine|fabric|iris|java)|requirements?|prerequisites?|dependencies|other\s+mods\s+you\s+might)\b").unwrap()
    });
    let non_dl_url = NON_DL_URL.get_or_init(|| {
        Regex::new(r"(?i)(?:/(?:login|signin|sign-in|register|signup|account|sitemap\.xml|feed|wp-comments-post\.php)(?:$|[/?#])|[?&]mini_login=)").unwrap()
    });
    let report_lbl = REPORT_LBL.get_or_init(|| {
        Regex::new(r"(?i)\b(?:i\s+want\s+to\s+report|report\s+(?:this|broken|abuse|spam|link))\b").unwrap()
    });
    let ext_dl_h = EXT_DL_H
        .get_or_init(|| Regex::new(r"(?i)^external downloads?(?: links?)?:?$").unwrap());

    let mut promoted = false;
    let mut format_indices: Vec<usize> = Vec::new();

    for idx in 0..elements.len() {
        let item = &mut elements[idx];
        if is_site_file(&item.target_url, source_url, page_title) {
            item.score = item.score.min(15);
            item.category = "secondary".to_string();
            item.is_best = false;
            continue;
        }
        let free_button = item.dom_region == "aside"
            && item.target_url.is_empty()
            && free_download_button(&item.tag, &item.text, &item.element_classes);
        let label = item.text.split_whitespace().collect::<Vec<_>>().join(" ");
        let is_size_link = item.tag == "a"
            && !item.is_chrome
            && size_lbl.is_match(&label)
            && opens_one_file(&item.target_url);
        if is_size_link
            && item.unfollowable_reason.as_deref() == Some("Direct media file")
            && !Url::parse(&item.target_url)
                .ok()
                .map(|u| u.path().contains('.'))
                .unwrap_or(false)
        {
            item.followable = true;
            item.unfollowable_reason = None;
        }
        if is_size_link && item.size_hint.is_empty() {
            item.size_hint = label.trim_matches(['[', ']', '(', ')', ' ']).to_string();
        }
        if (item.is_chrome && !free_button) || !item.followable {
            continue;
        }
        let tgt_parsed = Url::parse(&item.target_url).ok();
        let tgt_clean = urldefrag(&item.target_url).trim_end_matches('/');
        let is_self_get =
            !src_clean.is_empty() && tgt_clean == src_clean && !item.method.eq_ignore_ascii_case("POST");
        let el = evidence
            .get(&(item.target_url.clone(), item.text.clone()))
            .map(|&i| &raw[i]);
        let tgt_locale = tgt_parsed.as_ref().and_then(|u| {
            let path = u.path().to_ascii_lowercase();
            loc_re.captures(&path).map(|c| c[1].to_ascii_lowercase())
        });
        let is_locale = el.is_some_and(|e| e.attributes.contains_key("hreflang"))
            || (!src_host.is_empty()
                && item.host == src_host
                && !item.method.eq_ignore_ascii_case("POST")
                && tgt_locale.is_some()
                && src_locale != tgt_locale);

        if let Some(e) = el {
            if creator_shop(&item.target_url)
                && ext_dl_h.is_match(e.section_heading.trim())
                && e.attributes
                    .get("title")
                    .is_some_and(|t| t.contains(&item.target_url))
            {
                item.score = 45;
                item.category = "candidate".to_string();
                item.is_best = false;
                promoted = true;
                continue;
            }
        }
        let free_post = el.is_some_and(|e| {
            matches!(e.dom_region.as_str(), "main" | "article")
                && creator_post(&item.target_url, &label)
        });
        let attachment = el.is_some_and(|e| {
            post_attachment(source_url, &item.target_url, &e.attributes, &label)
        });
        let sponsor = SPONSOR_TRAP_HOSTS
            .iter()
            .any(|h| item.host == *h || item.host.ends_with(&format!(".{h}")));
        if (sponsor && !(free_post || attachment))
            || is_locker_navigation(&item.target_url)
            || non_dl_url.is_match(&item.target_url)
            || report_lbl.is_match(&label)
            || item.file_kind == "checksums"
            || is_self_get
            || is_locale
        {
            item.score = item.score.min(15);
            item.category = "secondary".to_string();
            item.is_best = false;
            continue;
        }
        let heading = el.map(|e| e.section_heading.as_str()).unwrap_or("");
        let is_prereq = !heading.is_empty() && prereq_h.is_match(heading);
        let label_tokens = title_tokens(&format!("{label} {}", item.filename_hint));
        let shares_subject =
            !subject_tokens.is_empty() && subject_tokens.intersection(&label_tokens).next().is_some();
        if is_prereq && !shares_subject {
            item.score = item.score.min(35);
            item.category = "secondary".to_string();
            item.is_best = false;
            continue;
        }
        let in_content = el.is_some_and(|e| matches!(e.dom_region.as_str(), "article" | "main"));
        let declared_step = is_declared_file_step(
            if original_url.is_empty() {
                source_url
            } else {
                original_url
            },
            &item.target_url,
            &label,
        );
        let is_release =
            el.is_some() && shares_subject && release_child(source_url, &item.target_url, &label);
        if free_button {
            item.is_chrome = false;
            item.payload_role = "other".to_string();
        }
        let is_explicit = declared_step || dl_ctrl.is_match(&label);
        let format_label = if let Some(e) = el {
            if in_content || !heading.is_empty() {
                format_link_label(
                    &label,
                    e.attributes.get("title").map(String::as_str).unwrap_or(""),
                    &item.target_url,
                    source_url,
                )
            } else {
                String::new()
            }
        } else {
            String::new()
        };
        if !format_label.is_empty() && !label.chars().any(|c| c.is_alphabetic()) {
            item.text = format_label.split_whitespace().collect::<Vec<_>>().join(" ");
        }
        let is_dispatch = el.is_some() && dispatch_re.is_match(&item.target_url);
        let is_gate_brand = in_content && gate_brand.is_match(&label) && label.len() <= 120;
        let is_related = has_main
            && !in_content
            && item.file_kind == "other"
            && is_other_program_article(&label, page_title);
        let is_plat_inst = el.is_some() && plat_inst.is_match(&label) && label.len() <= 100 && !is_related;
        let is_interstitial = inter_act.is_match(&label)
            && (in_content || inter_url.is_match(&item.target_url) || item.is_shortlink);
        let is_dl_post = item.method.eq_ignore_ascii_case("POST")
            && item.form_data.as_ref().is_some_and(|fd| {
                !fd.is_empty()
                    && (matches!(
                        fd.get("op").map(|s| s.to_ascii_lowercase()).as_deref(),
                        Some("download1" | "download2" | "download")
                    ) || fd.keys().any(|k| k.eq_ignore_ascii_case("method_free"))
                        || is_explicit)
            });
        let label_low = label.to_ascii_lowercase();
        let is_art_short = item.is_shortlink
            && el.is_some()
            && (in_content || !heading.is_empty())
            && !["facebook", "twitter", "discord", "youtube", "instagram", "tiktok", "patreon"]
                .iter()
                .any(|bad| label_low.contains(bad));

        if free_button
            || free_post
            || is_release
            || attachment
            || (el.is_some() && is_explicit)
            || is_dispatch
            || !format_label.is_empty()
            || is_gate_brand
            || is_plat_inst
            || is_interstitial
            || is_dl_post
            || is_art_short
            || is_size_link
        {
            let file_bound = is_dl_post
                && item
                    .form_data
                    .as_ref()
                    .and_then(|fd| fd.get("file_id"))
                    .is_some_and(|v| !v.is_empty());
            let base = if file_bound || declared_step || attachment {
                95
            } else if is_dl_post {
                82
            } else {
                80
            };
            item.score = item.score.max(base);
            item.category = "high_utility".to_string();
            if !format_label.is_empty() {
                format_indices.push(idx);
            }
            if let Some(e) = el {
                if e.section_heading.to_ascii_lowercase().starts_with("via ") {
                    item.group_path = vec![e.section_heading.clone()];
                }
            }
            promoted = true;
        }
        if shares_subject && !is_related && (item.category == "high_utility" || item.score >= 55) {
            item.score = (item.score + 12).min(100);
            item.category = "high_utility".to_string();
            promoted = true;
        }
    }

    if prefer_own_hosted_files(elements, page_title, source_url) > 0 {
        promoted = true;
    }
    hold_back_help(elements);
    star_best_format(&format_indices, elements);
    group_mirror_links(raw, elements, &evidence, source_url, cooling_hosts);
    if promoted {
        let format_ids: HashSet<String> = format_indices
            .iter()
            .map(|&i| elements[i].id.clone())
            .collect();
        for item in elements.iter_mut() {
            if item.payload_role == "page_media" || item.file_kind == "pictures" {
                item.score = item.score.min(35);
                item.category = "secondary".to_string();
                item.is_best = false;
            }
        }
        elements.sort_by_key(|item| {
            (
                !item.is_best,
                -item.score,
                format_ids.contains(&item.id) && is_mirror_word(&item.text),
            )
        });
    }
}

pub fn rank_mirror_rows(
    title: &str,
    elements: &mut Vec<MatrixElementDto>,
    rows: &[MirrorRow],
) -> usize {
    static PART_RE: OnceLock<Regex> = OnceLock::new();
    static MIRROR_RE: OnceLock<Regex> = OnceLock::new();
    static TITLE_TRIM: OnceLock<Regex> = OnceLock::new();

    let part_re = PART_RE.get_or_init(|| Regex::new(r"(?i)\bpart\s*([1-9]\d{0,2})\b").unwrap());
    let mirror_re = MIRROR_RE.get_or_init(|| Regex::new(r"(?i)^(?:link|mirror|host)\s+([\w .-]{1,48}):").unwrap());

    let mut by_url: HashMap<String, Vec<(u32, usize)>> = HashMap::new();
    for (idx, item) in elements.iter().enumerate() {
        let t = item.text.trim();
        if let Some(cap) = part_re.captures(t) {
            if cap.get(0).map(|m| m.as_str()) == Some(t)
                && item.tag == "a"
                && item.followable
                && !item.is_chrome
            {
                if let Ok(n) = cap[1].parse::<u32>() {
                    by_url.entry(item.target_url.clone()).or_default().push((n, idx));
                }
            }
        }
    }
    if by_url.is_empty() || rows.is_empty() {
        return 0;
    }

    let mut groups: Vec<(String, String, u32, Vec<(u32, usize)>)> = Vec::new();
    let mut assigned: HashSet<String> = HashSet::new();
    for row in rows {
        let Some(cap) = mirror_re.captures(&row.text) else {
            continue;
        };
        let mirror = cap[1].trim().to_string();
        let rest = &row.text[cap.get(0).unwrap().end()..];
        let expected: HashSet<u32> = part_re
            .captures_iter(rest)
            .filter_map(|c| c[1].parse::<u32>().ok())
            .collect();
        if expected.len() < 2 {
            continue;
        }
        let mut links: Vec<String> = row.links.clone();
        links.sort();
        links.dedup();
        let mut matches = Vec::new();
        for link in links {
            if let Some(entries) = by_url.get(&link).cloned() {
                for (n, orig_idx) in entries {
                    if expected.contains(&n) {
                        let orig_id = elements[orig_idx].id.clone();
                        let use_idx = if assigned.contains(&orig_id) {
                            let mut dup = elements[orig_idx].clone();
                            dup.id = format!("{orig_id}/mirror-{}", groups.len());
                            elements.push(dup);
                            elements.len() - 1
                        } else {
                            assigned.insert(orig_id);
                            orig_idx
                        };
                        matches.push((n, use_idx));
                    }
                }
            }
        }
        if !matches.is_empty() {
            let max_exp = *expected.iter().max().unwrap();
            groups.push((row.section.clone(), mirror, max_exp, matches));
        }
    }
    if groups.is_empty() {
        return 0;
    }
    for item in elements.iter_mut() {
        item.is_best = false;
        if item.payload_role == "page_media" || item.tag == "img" {
            item.category = "secondary".to_string();
        }
    }
    let trim_re = TITLE_TRIM
        .get_or_init(|| Regex::new(r"(?i)\s+free download(?:\s*[«|–—-].*)?$").unwrap());
    let package_title = trim_re.replace(title, "").trim().to_string();
    for (section, mirror, total, matches) in &groups {
        let present: HashSet<u32> = matches.iter().map(|(n, _)| *n).collect();
        let complete = present.len() == *total as usize;
        let pkg = if !package_title.is_empty() {
            package_title.clone()
        } else if !section.is_empty() {
            section.clone()
        } else {
            "Download".to_string()
        };
        for &(n, idx) in matches {
            let item = &mut elements[idx];
            item.is_multipart = true;
            item.multipart_part = n;
            item.multipart_total = *total;
            item.multipart_base = pkg.clone();
            item.package_name = pkg.clone();
            item.logical_group_id = format!("row:{section}:{pkg}");
            item.mirror_host = mirror.clone();
            item.payload_role = "core_payload".to_string();
            item.multipart_format = "linked_parts".to_string();
            item.file_kind = "other".to_string();
            item.score = if complete { 98 } else { 75 };
            item.category = "high_utility".to_string();
        }
    }
    let complete_rows: Vec<&(String, String, u32, Vec<(u32, usize)>)> = groups
        .iter()
        .filter(|g| g.3.iter().map(|(n, _)| *n).collect::<HashSet<_>>().len() == g.2 as usize)
        .collect();
    if let Some(first_row) = complete_rows.first() {
        let chosen = if matches!(first_row.1.to_ascii_lowercase().as_str(), "megaup" | "megaup.net") {
            complete_rows
                .iter()
                .find(|g| g.0 == first_row.0 && matches!(g.1.to_ascii_lowercase().as_str(), "gofile" | "gofile.io"))
                .copied()
                .unwrap_or(first_row)
        } else {
            first_row
        };
        for &(_, idx) in &chosen.3 {
            elements[idx].is_best = true;
        }
    }
    elements.sort_by_key(|item| (!item.is_best, -item.score, item.multipart_part));
    groups.len()
}
