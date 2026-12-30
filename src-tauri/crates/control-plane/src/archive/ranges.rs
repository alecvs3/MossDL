//! Pieces of a file on the web, over the route a download of it would use. Nothing is kept.

use super::contents::{trouble, Source, Trouble, TOO_SLOW, WINDOW};
use reqwest::header::{CONTENT_RANGE, CONTENT_TYPE, RANGE};
use std::cell::{Cell, RefCell};
use std::collections::BTreeMap;
use std::sync::Arc;
use std::time::{Duration, Instant};

const AGENT: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36";

/// The requests, time and bytes of one preview.
pub(super) struct Budget {
    pub requests: Cell<usize>,
    pub bytes: Cell<u64>,
    most: usize,
    ends: Instant,
}

impl Budget {
    pub fn new(most: usize, time: Duration) -> Self {
        Self { requests: Cell::new(0), bytes: Cell::new(0), most, ends: Instant::now() + time }
    }

    pub fn left(&self) -> Duration {
        self.ends.saturating_duration_since(Instant::now())
    }

    fn spend(&self, longest: Duration) -> Result<Duration, Trouble> {
        if self.requests.get() >= self.most || self.left() <= Duration::from_secs(1) {
            return Err(trouble(TOO_SLOW, "the requests or the time for this are used up"));
        }
        self.requests.set(self.requests.get() + 1);
        Ok(longest.min(self.left()))
    }
}

/// The route, and whether it still stands: a VPN that went away must not be replaced by the normal connection.
#[derive(Clone)]
pub(crate) struct Way {
    pub proxy: Option<String>,
    pub open: Arc<dyn Fn() -> bool + Send + Sync>,
}

impl Way {
    /// Through this proxy, or straight out when there is none.
    pub fn plain(proxy: Option<String>) -> Self {
        Self { proxy, open: Arc::new(|| true) }
    }
}

/// Why a small request got no answer.
pub(crate) enum NoAnswer {
    VpnOff,
    TooLong,
    /// Without the address, which may carry a key.
    Net(reqwest::Error),
}

impl NoAnswer {
    pub fn told(self) -> String {
        match self {
            Self::VpnOff => "the VPN is off".into(),
            Self::TooLong => "the answer is too long".into(),
            Self::Net(e) => e.to_string(),
        }
    }
}

/// The answer to `Web::look`.
pub(crate) struct Looked {
    pub status: u16,
    pub url: String,
    headers: reqwest::header::HeaderMap,
    pub start: Vec<u8>,
}

impl Looked {
    pub fn header(&self, name: &str) -> &str {
        self.headers.get(name).and_then(|v| v.to_str().ok()).unwrap_or_default()
    }

    /// The file name a server gives is often UTF-8, which `to_str` refuses.
    pub fn raw_header(&self, name: &str) -> Option<String> {
        self.headers.get(name).map(|v| v.as_bytes().iter().map(|b| *b as char).collect())
    }
}

/// Runs the requests and holds their connections.
pub(crate) struct Web {
    client: reqwest::Client,
    runtime: tokio::runtime::Runtime,
    way: Way,
}

impl Web {
    pub fn new(way: Way) -> Result<Self, String> {
        // A redirect to another site loses the sign-in; reqwest takes care of that.
        let mut client = reqwest::Client::builder().redirect(reqwest::redirect::Policy::limited(10)).connect_timeout(Duration::from_secs(15));
        client = match &way.proxy {
            Some(proxy) => client.proxy(reqwest::Proxy::all(proxy).map_err(|_| "the proxy address is not valid")?),
            None => client.no_proxy(),
        };
        Self::with_client(client.build().map_err(|e| e.without_url().to_string())?, way)
    }

    /// With a client that was set up for one special request.
    pub fn with_client(client: reqwest::Client, way: Way) -> Result<Self, String> {
        let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().map_err(|e| e.to_string())?;
        Ok(Self { client, runtime, way })
    }

    /// A request with a long answer: the status, the answer and whether it is packed with gzip.
    pub fn ask_long(&self, request: impl FnOnce(&reqwest::Client) -> reqwest::RequestBuilder, limit: Duration, most: usize) -> Result<(u16, Vec<u8>, bool), String> {
        self.read(request, limit, most).map_err(NoAnswer::told)
    }

    /// What a server says about an address, like a browser that opens it, and with `more` also the start of the answer.
    pub fn look(&self, url: &str, limit: Duration, first_byte: bool, more: impl Fn(&Looked) -> bool, most: usize) -> Result<Looked, NoAnswer> {
        if !(self.way.open)() {
            return Err(NoAnswer::VpnOff);
        }
        let mut request = self.client.get(url).timeout(limit).header("User-Agent", AGENT)
            .header("Accept", "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8");
        if first_byte {
            request = request.header(RANGE, "bytes=0-0");
        }
        self.runtime.block_on(async {
            let mut answer = request.send().await.map_err(NoAnswer::Net)?;
            let mut looked = Looked { status: answer.status().as_u16(), url: answer.url().to_string(), headers: answer.headers().clone(), start: Vec::new() };
            while more(&looked) && looked.start.len() < most {
                match answer.chunk().await.map_err(NoAnswer::Net)? {
                    Some(piece) => looked.start.extend_from_slice(&piece),
                    None => break,
                }
            }
            looked.start.truncate(most);
            Ok(looked)
        })
    }

    /// A whole file, piece by piece, with its size when it is told. Ends when nothing comes for `quiet`.
    pub fn stream(&self, url: &str, quiet: Duration, mut piece: impl FnMut(&[u8], Option<u64>) -> Result<(), String>) -> Result<(), String> {
        let net = |e: reqwest::Error| e.without_url().to_string();
        let late = |_| "the server stopped sending".to_owned();
        self.runtime.block_on(async {
            let mut answer = tokio::time::timeout(quiet, self.client.get(url).header("User-Agent", AGENT).send()).await.map_err(late)?.map_err(net)?;
            if !answer.status().is_success() {
                return Err(format!("HTTP {}", answer.status().as_u16()));
            }
            let size = answer.content_length();
            loop {
                if !(self.way.open)() {
                    return Err("the VPN is off".into());
                }
                match tokio::time::timeout(quiet, answer.chunk()).await.map_err(late)?.map_err(net)? {
                    Some(data) => piece(&data, size)?,
                    None => return Ok(()),
                }
            }
        })
    }

    /// One small request: the status and at most a megabyte of the answer. The address stays out of an error, it may carry a key.
    pub fn ask(&self, request: impl FnOnce(&reqwest::Client) -> reqwest::RequestBuilder, limit: Duration) -> Result<(u16, Vec<u8>), String> {
        self.try_ask(request, limit).map_err(NoAnswer::told)
    }

    /// `ask` for a caller that tells the reasons apart.
    pub fn try_ask(&self, request: impl FnOnce(&reqwest::Client) -> reqwest::RequestBuilder, limit: Duration) -> Result<(u16, Vec<u8>), NoAnswer> {
        self.read(request, limit, 1 << 20).map(|(status, data, _)| (status, data))
    }

    fn read(&self, request: impl FnOnce(&reqwest::Client) -> reqwest::RequestBuilder, limit: Duration, most: usize) -> Result<(u16, Vec<u8>, bool), NoAnswer> {
        if !(self.way.open)() {
            return Err(NoAnswer::VpnOff);
        }
        let net = |e: reqwest::Error| NoAnswer::Net(e.without_url());
        self.runtime.block_on(async {
            let mut answer = request(&self.client).timeout(limit).send().await.map_err(net)?;
            let (status, mut data) = (answer.status().as_u16(), Vec::new());
            let packed = answer.headers().get("content-encoding").is_some_and(|v| v == "gzip");
            while let Some(piece) = answer.chunk().await.map_err(net)? {
                data.extend_from_slice(&piece);
                if data.len() > most {
                    return Err(NoAnswer::TooLong);
                }
            }
            Ok((status, data, packed))
        })
    }
}

/// The size of a file that can be had in pieces; a web page or an error is no file.
pub(crate) fn file_size(way: Way, url: &str) -> Result<u64, String> {
    let (web, budget) = (Web::new(way)?, Budget::new(1, Duration::from_secs(20)));
    let remote = Remote::open(&web, &budget, url.to_owned(), BTreeMap::new(), Duration::from_secs(20));
    remote.map(|file| file.size.get()).map_err(|why| why.detail)
}

pub(super) struct Remote<'a> {
    web: &'a Web,
    budget: &'a Budget,
    url: String,
    headers: BTreeMap<String, String>,
    size: Cell<u64>,
    start: RefCell<Vec<u8>>,
    longest: Duration,
}

impl<'a> Remote<'a> {
    pub fn open(web: &'a Web, budget: &'a Budget, url: String, headers: BTreeMap<String, String>, longest: Duration) -> Result<Self, Trouble> {
        let remote = Self { headers, longest, ..Self::unopened(web, budget, &url) };
        let start = remote.fetch(0, WINDOW)?;
        remote.start.replace(start);
        Ok(remote)
    }

    /// For someone who knows the file already.
    pub fn unopened(web: &'a Web, budget: &'a Budget, url: &str) -> Self {
        Self { web, budget, url: url.to_owned(), headers: BTreeMap::new(), size: Cell::new(0), start: RefCell::default(), longest: Duration::from_secs(120) }
    }

    pub fn fetch(&self, offset: u64, length: u64) -> Result<Vec<u8>, Trouble> {
        let limit = self.budget.spend(self.longest)?;
        if !(self.web.way.open)() {
            return Err(trouble("unreachable", "the VPN is off"));
        }
        let mut request = self.web.client.get(&self.url).timeout(limit);
        if !self.headers.keys().any(|name| name.eq_ignore_ascii_case("user-agent")) {
            request = request.header("User-Agent", AGENT);
        }
        for (name, value) in &self.headers {
            request = request.header(name, value);
        }
        request = request.header(RANGE, format!("bytes={offset}-{}", offset + length - 1));
        // Addresses may carry keys, so they stay out of the text.
        let failed = |e: reqwest::Error| trouble(if e.is_timeout() { TOO_SLOW } else { "unreachable" }, e.without_url().to_string());
        let data = self.web.runtime.block_on(async {
            let answer = request.send().await.map_err(failed)?;
            let header = |name| answer.headers().get(name).and_then(|v| v.to_str().ok()).unwrap_or_default().to_owned();
            if answer.status().as_u16() >= 400 {
                return Err(trouble("unreachable", format!("HTTP {}", answer.status().as_u16())));
            }
            if header(CONTENT_TYPE).starts_with("text/html") {
                return Err(trouble("page", "the link opens a web page"));
            }
            let range = header(CONTENT_RANGE);
            let total = range.strip_prefix("bytes ").and_then(|r| r.split_once('/'))
                .filter(|(span, _)| span.starts_with(&format!("{offset}-"))).and_then(|(_, total)| total.parse::<u64>().ok());
            let Some(total) = total.filter(|_| answer.status().as_u16() == 206) else {
                return Err(trouble("no_partial", format!("HTTP {}", answer.status().as_u16())));
            };
            if self.size.get() != 0 && self.size.get() != total {
                return Err(trouble("unreachable", "the file changed while it was being read"));
            }
            self.size.set(total);
            let wanted = length.min(total.saturating_sub(offset)) as usize;
            let (mut answer, mut data) = (answer, Vec::new());
            while let Some(piece) = answer.chunk().await.map_err(failed)? {
                data.extend_from_slice(&piece);
                if data.len() >= wanted {
                    break;
                }
            }
            data.truncate(wanted);
            if data.len() < wanted {
                return Err(trouble("unreachable", "the server ended a piece early"));
            }
            Ok(data)
        })?;
        self.budget.bytes.set(self.budget.bytes.get() + data.len() as u64);
        Ok(data)
    }
}

impl Source for Remote<'_> {
    fn size(&self) -> u64 {
        self.size.get()
    }

    fn read_at(&self, offset: u64, length: u64) -> Result<Vec<u8>, Trouble> {
        let length = length.min(self.size.get().saturating_sub(offset));
        if length == 0 {
            return Ok(Vec::new());
        }
        if let Some(known) = self.start.borrow().get(offset as usize..(offset + length) as usize) {
            return Ok(known.to_vec());
        }
        self.fetch(offset, length)
    }
}
