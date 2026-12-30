//! A solve's hands: pressing one control, and collecting what was found at the end.

use std::time::Instant;

use serde_json::{json, Value};

use crate::browser::StealthContext;
use crate::links::{host_of, referer_for};
use crate::request::SolveResult;
use crate::solve::Solve;
use crate::solve_step::{Control, PageState};
use crate::turnstile::{default_time_seed, dispatch_human_click, jittered_point_in_box, BoundingBox};

const PRESS: &str = include_str!("press.js");

impl Solve<'_> {
    pub(crate) async fn press(&mut self, control: &Control, number: u32) -> Result<(), String> {
        let place = self.page.evaluate_isolated(&format!("{}({})", PRESS.trim_end(), control.index)).await.unwrap_or(Value::Null);
        let size = |k: &str| place[k].as_f64().unwrap_or(0.0);
        if place["gone"] == true || size("width") <= 0.0 {
            return Ok(()); // the page changed under us; the next look finds what is there now
        }
        let mut note = format!("pressed {:?}", if control.text.is_empty() { &control.id } else { &control.text });
        if let Some(advert) = place["advert"].as_str().filter(|s| !s.is_empty()) {
            note += &format!(", advert box removed ({} bytes)", advert.len());
        }
        let covered = place["covered"].as_str().is_some_and(|s| !s.is_empty());
        if covered {
            // Something of the page itself lies on top, so a real press would land there.
            note += ", covered, by script";
            self.page.evaluate_isolated(&format!("window.__controls[{}].click()", control.index)).await.ok();
        } else {
            let area = BoundingBox { x: size("x"), y: size("y"), width: size("width"), height: size("height") };
            let (x, y) = jittered_point_in_box(area, default_time_seed());
            dispatch_human_click(&self.guard.shared.transport, self.page.session_id(), x, y, None).await?;
        }
        self.guard.shared.seen().note(note);
        self.req.notify(if number == 1 { "step_advance" } else { "step2_clicked" }, json!({ "control": control.text }));
        self.result.presses = number;
        Ok(())
    }

    pub(crate) async fn finish(mut self, context: &StealthContext, state: PageState, started: Instant) -> Result<SolveResult, String> {
        let r = &mut self.result;
        r.url = if state.url.is_empty() { self.req.url.clone() } else { state.url };
        r.title = state.title;
        r.html = self.page.content().await.unwrap_or_default();
        r.user_agent = self.page.user_agent().await.unwrap_or_default();
        if let Some(path) = &self.req.picture {
            let shot = self.guard.shared.transport.send("Page.captureScreenshot", json!({ "format": "png" }), Some(self.page.session_id())).await?;
            let bytes = crate::intercept::decode_base64(shot["data"].as_str().unwrap_or_default());
            std::fs::write(path, bytes).map_err(|e| format!("picture: {e}"))?;
        }
        let jar = context.cookies().await?;
        r.cookies = crate::cookies::for_url(&jar, &r.url);
        for (name, value) in crate::cookies::for_url(&jar, &self.req.url) {
            r.cookies.entry(name).or_insert(value);
        }
        r.clearance_ttl = crate::cookies::clearance_ttl(&jar, &host_of(&self.req.url));
        {
            let mut seen = self.guard.shared.seen();
            if seen.adverts_blocked > 0 {
                let blocked = seen.adverts_blocked;
                seen.note(format!("{blocked} advert requests blocked"));
            }
            r.downloads = seen.downloads.iter().map(|d| d.url.clone()).collect();
            (r.json_urls, r.redirects, r.notes) = (seen.json_urls.clone(), seen.redirects.clone(), seen.notes.clone());
        }
        if let Some((url, source)) = self.direct {
            if !r.user_agent.is_empty() {
                r.direct_headers.insert("User-Agent".into(), r.user_agent.clone());
            }
            if let Some(referer) = referer_for(&r.url, &url) {
                r.direct_headers.insert("Referer".into(), referer);
            }
            let cookies = crate::cookies::for_url(&jar, &url);
            if !cookies.is_empty() {
                r.direct_headers.insert("Cookie".into(), cookies.iter().map(|(k, v)| format!("{k}={v}")).collect::<Vec<_>>().join("; "));
            }
            (r.direct_url, r.direct_source) = (Some(url), Some(source));
        }
        r.elapsed_ms = started.elapsed().as_millis() as u64;
        Ok(self.result)
    }
}
