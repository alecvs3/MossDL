//! Reads known stretches of a file on the web a little ahead, with several requests at once.

use super::contents::{trouble, Source, Trouble};
use super::ranges::{Budget, Remote, Way, Web};
use std::cell::RefCell;
use std::collections::{BTreeMap, VecDeque};
use std::sync::{Arc, Condvar, Mutex, MutexGuard};
use std::time::Duration;

const PIECE: u64 = 8 << 20;
const WORKERS: usize = 3;
const TRIES: u32 = 3;

#[derive(Default)]
struct Shared {
    /// The next piece to ask for, and how many the reader has taken.
    next: usize,
    taken: usize,
    ready: BTreeMap<usize, Result<Vec<u8>, Trouble>>,
    fetched: u64,
    stop: bool,
}

type State = Arc<(Mutex<Shared>, Condvar)>;

fn lock(state: &State) -> MutexGuard<'_, Shared> {
    state.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

pub(super) struct Ahead<'a> {
    size: u64,
    pieces: Arc<Vec<(u64, u64)>>,
    state: State,
    /// Pieces the reader is in now, by where they start.
    here: RefCell<VecDeque<(u64, Vec<u8>)>>,
    progress: &'a dyn Fn(u64),
}

impl<'a> Ahead<'a> {
    /// `stretches`: from and to (not included), in order. Reads have to go forward through them.
    pub fn new(way: &Way, url: &str, size: u64, stretches: &[(u64, u64)], progress: &'a dyn Fn(u64)) -> Self {
        let cut = |&(from, to): &(u64, u64)| (from..to).step_by(PIECE as usize).map(move |at| (at, to.min(at + PIECE)));
        let pieces: Arc<Vec<_>> = Arc::new(stretches.iter().flat_map(cut).collect());
        let state = State::default();
        for _ in 0..WORKERS.min(pieces.len()) {
            let (way, url, pieces, state) = (way.clone(), url.to_owned(), Arc::clone(&pieces), Arc::clone(&state));
            std::thread::spawn(move || work(&way, &url, &pieces, &state));
        }
        Self { size, pieces, state, here: RefCell::default(), progress }
    }

    /// The next piece, waiting for it.
    fn take(&self) -> Result<Option<(u64, Vec<u8>)>, Trouble> {
        let mut shared = lock(&self.state);
        let Some(&(from, _)) = self.pieces.get(shared.taken) else { return Ok(None) };
        loop {
            let index = shared.taken;
            if let Some(piece) = shared.ready.remove(&index) {
                shared.taken += 1;
                self.state.1.notify_all();
                return piece.map(|data| Some((from, data)));
            }
            let fetched = shared.fetched;
            drop(shared);
            (self.progress)(fetched);
            shared = lock(&self.state);
            if !shared.ready.contains_key(&index) {
                shared = self.state.1.wait_timeout(shared, Duration::from_millis(250)).unwrap_or_else(|p| p.into_inner()).0;
            }
        }
    }
}

impl Drop for Ahead<'_> {
    fn drop(&mut self) {
        lock(&self.state).stop = true;
        self.state.1.notify_all();
    }
}

fn work(way: &Way, url: &str, pieces: &[(u64, u64)], state: &State) {
    let web = Web::new(way.clone());
    loop {
        let index = {
            let mut shared = lock(state);
            while !shared.stop && shared.next < pieces.len() && shared.next > shared.taken + WORKERS {
                shared = state.1.wait(shared).unwrap_or_else(|p| p.into_inner());
            }
            if shared.stop || shared.next >= pieces.len() {
                return;
            }
            shared.next += 1;
            shared.next - 1
        };
        let (from, to) = pieces[index];
        let piece = match &web {
            Ok(web) => fetch(web, url, from, to - from),
            Err(why) => Err(trouble("unreachable", why.clone())),
        };
        let mut shared = lock(state);
        shared.fetched += piece.as_ref().map_or(0, |data| data.len() as u64);
        shared.ready.insert(index, piece);
        state.1.notify_all();
    }
}

fn fetch(web: &Web, url: &str, from: u64, length: u64) -> Result<Vec<u8>, Trouble> {
    let budget = Budget::new(usize::MAX, Duration::from_secs(3600));
    let mut tries = 0;
    loop {
        tries += 1;
        match Remote::unopened(web, &budget, url).fetch(from, length) {
            Err(why) if tries < TRIES && why.code != "no_partial" => {
                eprintln!("[ZIP_PIECE_RETRY] bytes {from}+{length}, try {tries}: {}", why.detail);
                std::thread::sleep(Duration::from_secs(u64::from(tries)));
            }
            other => return other,
        }
    }
}

impl Source for Ahead<'_> {
    fn size(&self) -> u64 {
        self.size
    }

    fn read_at(&self, offset: u64, length: u64) -> Result<Vec<u8>, Trouble> {
        let mut here = self.here.borrow_mut();
        let mut out = Vec::with_capacity(length as usize);
        while (out.len() as u64) < length {
            let at = offset + out.len() as u64;
            while here.front().is_some_and(|(from, data)| from + data.len() as u64 <= offset) {
                here.pop_front();
            }
            let part = here.iter().find(|(from, data)| (*from..from + data.len() as u64).contains(&at));
            if let Some((from, data)) = part {
                let start = (at - from) as usize;
                out.extend_from_slice(&data[start..data.len().min(start + length as usize - out.len())]);
                continue;
            }
            match self.take()? {
                Some((from, data)) if from <= at => here.push_back((from, data)),
                _ => return Err(trouble("unreadable", format!("byte {at} was not planned to be read"))),
            }
        }
        Ok(out)
    }
}
