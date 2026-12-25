//! Picks the page to open next and the file that matches a request, with a calibrated chance.
//!
//! The chance answers only "is this the file that was asked for?". It is separate from the 0-100
//! utility `score`, and a CAPTCHA, a sign-in or a plugin never changes it.

mod clues;
mod doubts;
pub mod likely;
mod product;
mod reasons;
mod routes;
mod text;
mod trees;

use std::sync::LazyLock;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use clues::{file_rows, link_rows, FileSeen, Link};
use trees::Forest;

const MODEL_JSON: &str = include_str!("explore_pick_model.json");
const MAX_LINKS: usize = 800;
const MAX_FILES: usize = 18;

/// Turns file scores into chances that add up to 1 together with "none of these".
#[derive(Debug, Deserialize)]
struct Percent {
    scale: f64,
    none: f64,
    none_value: f64,
    none_score: f64,
    none_unopened: f64,
    /// Added when nothing about the top file mentions the product.
    none_unmentioned: f64,
    /// Added when there is only one file to choose from.
    none_lone: f64,
    /// Added for each thing that speaks against the top file.
    none_doubt: f64,
}

/// Highest chance for a file nothing ties to the product.
const NO_TIE_LIMIT: f64 = 0.1;
/// Highest chance for a press kit, manual and the like that was not asked for.
const NOT_THE_PROGRAM_LIMIT: f64 = 0.3;
/// Highest chance for a file that shows another version than the one asked for.
const ANOTHER_VERSION_LIMIT: f64 = 0.5;

#[derive(Debug, Deserialize)]
struct Model {
    version: u32,
    links: Forest,
    files: Forest,
    percent: Percent,
}

static MODEL: LazyLock<Result<Model, String>> = LazyLock::new(|| {
    let model: Model = serde_json::from_str(MODEL_JSON).map_err(|e| format!("explore_pick model: {e}"))?;
    if model.version != 3 {
        return Err(format!("unsupported explore_pick model version {}", model.version));
    }
    model.links.check()?;
    model.files.check()?;
    Ok(model)
});

impl Percent {
    fn chances(&self, goal: &str, files: &[FileSeen], scores: &[f64], doubts: &[f64], unopened: f64) -> Vec<f64> {
        let best_value = files.iter().map(|f| f.value).fold(0.0, f64::max);
        let (mut first, mut top) = (0, f64::NEG_INFINITY);
        for (i, score) in scores.iter().enumerate() {
            if *score > top { (first, top) = (i, *score); }
        }
        let unmentioned = files.get(first).is_some_and(|f| clues::never_mentioned(goal, f));
        let mut z: Vec<f64> = scores.iter().map(|s| self.scale * s).collect();
        z.push(self.none + self.none_value * (best_value + 1e-3).ln()
            + self.none_score * self.scale * top + self.none_unopened * (unopened + 1e-3).ln()
            + self.none_doubt * doubts.get(first).copied().unwrap_or(0.0)
            + if unmentioned { self.none_unmentioned } else { 0.0 }
            + if files.len() == 1 { self.none_lone } else { 0.0 });
        let high = z.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let e: Vec<f64> = z.iter().map(|v| (v - high).exp()).collect();
        let sum: f64 = e.iter().sum();
        e.into_iter().map(|v| v / sum).collect()
    }
}

#[derive(Debug, Deserialize)]
struct LinkIn {
    url: String,
    #[serde(default)]
    text: String,
}

#[derive(Debug, Deserialize)]
struct FileIn {
    name: String,
    url: String,
    #[serde(default)]
    text: String,
    #[serde(default)]
    page: String,
    value: f64,
}

/// The files as one comparison sees them: trees, doubts and limits together. The last chance is "none of these".
fn compare_files(model: &Model, goal: &str, files: &[FileSeen], start: &str, unopened: f64) -> (Vec<Vec<f64>>, Vec<f64>) {
    let found = doubts::doubts(goal, files);
    let fewest = found.count.iter().copied().fold(f64::INFINITY, f64::min);
    let mut rows = file_rows(goal, files, start);
    for (row, count) in rows.iter_mut().zip(&found.count) { row.push(count - fewest); }
    let scores: Vec<f64> = rows.iter().map(|r| model.files.score(r)).collect();
    let mut chances = model.percent.chances(goal, files, &scores, &found.count, unopened);
    let tied = product::tied(goal, files, start);
    for (i, chance) in chances.iter_mut().take(files.len()).enumerate() {
        if found.not_the_program[i] { *chance = chance.min(NOT_THE_PROGRAM_LIMIT); }
        if found.another_version[i] { *chance = chance.min(ANOTHER_VERSION_LIMIT); }
        if !tied[i] { *chance = chance.min(NO_TIE_LIMIT); }
    }
    if let Some((none, files)) = chances.split_last_mut() { *none = 1.0 - files.iter().sum::<f64>(); }
    (rows, chances)
}

#[derive(Debug, Deserialize)]
struct Request {
    goal: String,
    /// The page the search began on.
    start: String,
    /// The page `links` came from.
    #[serde(default)]
    here: String,
    #[serde(default)]
    links: Vec<LinkIn>,
    /// Files found so far, most likely first.
    #[serde(default)]
    files: Vec<FileIn>,
    /// Value of the best link not opened yet; 0 when there is none.
    #[serde(default)]
    unopened: f64,
}

#[derive(Debug, Serialize)]
struct LinkOut {
    chance: f64,
    /// Multiplies the chance when deciding what to open; it says nothing about the file itself.
    weight: f64,
    is_file: bool,
}

#[derive(Debug, Serialize)]
struct FileOut {
    chance: f64,
    reasons: Vec<&'static str>,
}

#[derive(Debug, Serialize)]
struct Response {
    /// Same order as the request, at most `MAX_LINKS`.
    links: Vec<LinkOut>,
    /// Same order as the request, at most `MAX_FILES`.
    files: Vec<FileOut>,
    /// Chance that none of the files is the right one.
    none: f64,
}

pub fn handle_request(params: &Value) -> Result<Value, String> {
    let mut req = Request::deserialize(params).map_err(|e| format!("invalid explore_pick params: {e}"))?;
    if req.goal.trim().is_empty() {
        return Err("explore_pick needs a request to compare with".into());
    }
    if req.files.iter().any(|f| !f.value.is_finite() || f.value < 0.0) || !req.unopened.is_finite() || req.unopened < 0.0 {
        return Err("explore_pick values must be zero or more".into());
    }
    let model = MODEL.as_ref().map_err(Clone::clone)?;
    req.links.truncate(MAX_LINKS);
    req.files.truncate(MAX_FILES);
    req.goal = text::join_numbered_names(&req.goal);
    let start = text::page_key(&req.start);
    let links: Vec<Link> = req.links.iter().map(|l| Link { url: &l.url, text: &l.text }).collect();
    let links = link_rows(&req.goal, &links, &req.here, &start).iter().zip(&req.links).map(|(row, l)| LinkOut {
        chance: 1.0 / (1.0 + (-model.links.score(row)).exp()),
        weight: routes::weight(&req.goal, &req.start, &l.url, &l.text),
        is_file: text::is_file_path(text::split_address(&l.url).path),
    }).collect();
    let (mut files, mut none) = (Vec::new(), 1.0);
    if !req.files.is_empty() {
        let seen: Vec<FileSeen> = req.files.iter().map(|f| FileSeen { name: &f.name, url: &f.url, text: &f.text, page: &f.page, value: f.value }).collect();
        let (rows, mut chances) = compare_files(model, &req.goal, &seen, &start, req.unopened);
        none = chances.pop().unwrap_or(1.0);
        files = rows.iter().zip(chances).map(|(row, chance)| FileOut { chance, reasons: reasons::explain(row) }).collect();
    }
    serde_json::to_value(Response { links, files, none }).map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests;
