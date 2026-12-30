//! Watch one solve: `solve-probe <url> [click selector] [picture.png]`. Prints every stage with its time, then the
//! result without the page. For finding out why a site does not work.

use std::sync::Arc;
use std::time::{Duration, Instant};

use mossdl_stealth_cdp::pool;
use mossdl_stealth_cdp::request::SolveRequest;

fn main() {
    let mut args = std::env::args().skip(1);
    let Some(url) = args.next() else {
        eprintln!("usage: solve-probe <url> [click selector] [picture.png]");
        std::process::exit(2);
    };
    let click_selector = args.next().filter(|s| !s.is_empty());
    let picture: Option<std::path::PathBuf> = args.next().map(Into::into);
    let page = picture.as_ref().map(|p| p.with_extension("html"));
    let start = Instant::now();
    let stage = Arc::new(move |name: &str, details: serde_json::Value| eprintln!("{:6} ms  {name} {details}", start.elapsed().as_millis()));
    let request = SolveRequest { url, click_selector, picture, timeout: Duration::from_secs(25), settle: Duration::from_millis(2500), solve_turnstile: true, stage: Some(stage), ..SolveRequest::default() };
    let pool = pool::shared().expect("solver");
    match pool.solve_blocking(request) {
        Ok(mut result) => {
            if let Some(path) = page {
                std::fs::write(path, &result.html).expect("page saved");
            }
            println!("page: {} bytes", result.html.len());
            result.html.clear();
            println!("{}", serde_json::to_string_pretty(&result).expect("plain data"));
        }
        Err(e) => println!("failed: {e}"),
    }
    pool.close_blocking();
}
