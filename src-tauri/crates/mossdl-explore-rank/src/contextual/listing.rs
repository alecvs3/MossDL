//! Directory listings and version/platform installer tables.
//! Exact port of `engine/explore_listing.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use regex::Regex;
use scraper::{Html, Selector};
use url::Url;

use crate::dom_tools::{resolve_url, MatrixElementDto};

pub fn is_open_directory_html(html: &str) -> bool {
    let head: String = html.chars().take(8192).collect();
    let low = head.to_ascii_lowercase();
    (low.contains("<title>index of /") || low.contains("<h1>index of /"))
        && (low.contains("parent directory") || low.contains("href=\"../\"") || low.contains("href='../'"))
}

pub fn child_directory(source: &str, target: &str) -> bool {
    let (Ok(parent), Ok(child)) = (Url::parse(source), Url::parse(target)) else {
        return false;
    };
    if child.scheme() != parent.scheme()
        || child.host_str() != parent.host_str()
        || child.port() != parent.port()
        || child.query().is_some()
    {
        return false;
    }
    let prefix = format!("{}/", parent.path().trim_end_matches('/'));
    let cpath = child.path();
    if !cpath.starts_with(&prefix) || !cpath.ends_with('/') {
        return false;
    }
    let mid = &cpath[prefix.len()..(cpath.len() - 1)];
    !mid.is_empty() && mid != "." && mid != ".." && !mid.contains('/')
}

pub fn installer_links(
    html: &str,
    source: &str,
) -> (HashMap<String, (String, String)>, HashSet<String>) {
    static ENDPOINT: OnceLock<Regex> = OnceLock::new();
    static CHECKSUM: OnceLock<Regex> = OnceLock::new();
    static VER_CELL: OnceLock<Regex> = OnceLock::new();
    static PLAT_CELL: OnceLock<Regex> = OnceLock::new();

    let ep = ENDPOINT.get_or_init(|| {
        Regex::new(r"(?i)(?:[?&]fileid=\d+|/(?:getfile|download)(?:[.?]|/\d+))").unwrap()
    });
    let low = html.to_ascii_lowercase();
    if !low.contains("<table") || !low.contains("version") || !ep.is_match(html) {
        return (HashMap::new(), HashSet::new());
    }
    let ck = CHECKSUM.get_or_init(|| Regex::new(r"(?i)checksum|sha\d+|signature|md5").unwrap());
    let ver_re = VER_CELL.get_or_init(|| Regex::new(r"(?i)^v?\d+(?:\.\d+)+$").unwrap());
    let plat_re = PLAT_CELL.get_or_init(|| Regex::new(r"(?i)windows|linux|mac\s?os").unwrap());

    let doc = Html::parse_document(html);
    let table_sel = Selector::parse("table").unwrap();
    let tr_sel = Selector::parse("tr").unwrap();
    let cell_sel = Selector::parse("th, td").unwrap();
    let a_sel = Selector::parse("a[href]").unwrap();

    let mut targets = HashMap::new();
    let mut checksums = HashSet::new();

    for table in doc.select(&table_sel) {
        let mut headers: Vec<String> = Vec::new();
        for tr in table.select(&tr_sel) {
            let mut cells: Vec<String> = Vec::new();
            let mut links: Vec<(usize, String)> = Vec::new();
            let mut skip = false;
            for (ci, cell) in tr.select(&cell_sel).enumerate() {
                if let Some(cs) = cell.value().attr("colspan") {
                    if cs != "1" {
                        skip = true;
                    }
                }
                if let Some(rs) = cell.value().attr("rowspan") {
                    if rs != "1" {
                        skip = true;
                    }
                }
                let txt = cell
                    .text()
                    .collect::<Vec<_>>()
                    .join(" ")
                    .split_whitespace()
                    .collect::<Vec<_>>()
                    .join(" ");
                for a in cell.select(&a_sel) {
                    if let Some(href) = a.value().attr("href") {
                        if ep.is_match(href) && !ck.is_match(href) {
                            let target = resolve_url(source, href);
                            if target.starts_with("http://") || target.starts_with("https://") {
                                links.push((ci, target));
                            }
                        }
                    }
                }
                cells.push(txt);
            }
            if skip || cells.is_empty() {
                continue;
            }
            if cells[0].to_ascii_lowercase().contains("version") {
                headers = cells;
            } else if headers.len() == cells.len() && ver_re.is_match(&cells[0]) {
                for (index, url) in links {
                    if let Some(platform) = headers.get(index) {
                        if ck.is_match(platform) || ck.is_match(&cells[index]) {
                            checksums.insert(url);
                        } else if plat_re.is_match(platform) {
                            targets.insert(url, (cells[0].clone(), platform.clone()));
                        }
                    }
                }
            }
        }
    }
    (targets, checksums)
}

pub fn rank_listing(html: &str, source: &str, items: &mut [MatrixElementDto], system: &str) -> bool {
    let directory = is_open_directory_html(html);
    let (targets, checksums) = if directory {
        (HashMap::new(), HashSet::new())
    } else {
        installer_links(html, source)
    };
    let mut native_found = false;
    if directory || !targets.is_empty() {
        let native = system.replace("macos", "mac");
        for item in items.iter_mut() {
            if item.tag == "a" && item.followable && !item.is_chrome {
                if directory && child_directory(source, &item.target_url) {
                    item.score = item.score.max(55);
                    item.category = if item.score < 70 {
                        "candidate".to_string()
                    } else {
                        "high_utility".to_string()
                    };
                } else if checksums.contains(&item.target_url) {
                    item.score = item.score.min(15);
                    item.category = "secondary".to_string();
                    item.file_kind = "checksums".to_string();
                    item.is_best = false;
                } else if let Some((version, platform)) = targets.get(&item.target_url) {
                    item.text = format!("{version} — {platform}");
                    item.score = if platform.to_ascii_lowercase().contains(&native) {
                        94
                    } else {
                        80
                    };
                    native_found = native_found || item.score == 94;
                    item.category = "high_utility".to_string();
                }
            }
        }
    }
    directory || native_found
}
