//! The path from a range worker to the disk writer.
//!
//! Workers gather what they receive into `BATCH`-sized buffers and hand whole
//! batches over, so the writer does one positional write and one journal
//! update per 256 KiB instead of per socket read. What is in flight is bounded
//! in bytes, not messages: one download may hold up to `DOWNLOAD_HOLD_MAX`
//! waiting for the disk, and all downloads in the process together at most
//! `HOLD_MAX`, so six active files cannot queue six budgets' worth of memory.
//! A worker that has to wait for room records it as a disk hold, which later
//! tells a slow disk apart from a slow link.
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, OwnedSemaphorePermit, Semaphore};

/// One worker's buffer size, and so the unit of handoff to the writer.
pub const BATCH: usize = 256 * 1024;
/// Maximum bytes coalesced into one positional write pass (MDM WRITE_MAX).
pub const WRITE_MAX: usize = 4 * 1024 * 1024;
/// Recycled `BATCH`-sized buffers retained per download to avoid allocator churn.
const SPARE_MAX: usize = 32;
/// A partly filled batch is handed over at least this often, so progress and
/// the journal never lag a slow connection by more than this.
pub const FLUSH_EVERY: Duration = Duration::from_secs(1);
/// Received but unwritten bytes allowed across every download in the process
/// (about 2 s at 1 Gbit/s).
pub const HOLD_MAX: u64 = 256 * 1024 * 1024;
/// One download's share, so a download stuck on a slow volume leaves room for
/// downloads to other volumes.
pub const DOWNLOAD_HOLD_MAX: u64 = HOLD_MAX / 2;
/// A wait for hold room at least this long counts as the disk holding us up.
pub const DISK_HELD: Duration = Duration::from_millis(50);
/// Hold room is counted in KiB permits so a 256 MiB budget fits a semaphore.
const UNIT: u64 = 1024;

fn process_room() -> Arc<Semaphore> {
    static ROOM: OnceLock<Arc<Semaphore>> = OnceLock::new();
    ROOM.get_or_init(|| Arc::new(Semaphore::new((HOLD_MAX / UNIT) as usize))).clone()
}

/// Bounded per-download pool of recycled `BATCH`-capacity buffers.
#[derive(Default)]
struct SparePool {
    buffers: Mutex<Vec<Vec<u8>>>,
}

impl SparePool {
    fn take(&self) -> Vec<u8> {
        let mut pool = self.buffers.lock().unwrap_or_else(|p| p.into_inner());
        pool.pop().unwrap_or_else(|| Vec::with_capacity(BATCH))
    }

    fn give(&self, mut buf: Vec<u8>) {
        // Only recycle standard BATCH-sized buffers so an oversized test/chunk
        // buffer never bloats the spare pool.
        if buf.capacity() < BATCH || buf.capacity() > BATCH * 2 {
            return;
        }
        buf.clear();
        let mut pool = self.buffers.lock().unwrap_or_else(|p| p.into_inner());
        if pool.len() < SPARE_MAX {
            pool.push(buf);
        }
    }
}

pub struct WriteChunk {
    pub offset: u64,
    pub data: Vec<u8>,
    pool: Arc<SparePool>,
    /// Hold room this chunk occupies (its download's share and the process
    /// total); released once it has been written.
    _hold: (OwnedSemaphorePermit, OwnedSemaphorePermit),
}

impl Drop for WriteChunk {
    fn drop(&mut self) {
        let buf = std::mem::take(&mut self.data);
        if buf.capacity() > 0 {
            self.pool.give(buf);
        }
    }
}

/// Bytes waiting for the disk, and how often workers had to wait for room.
pub struct Hold {
    own: Arc<Semaphore>,
    shared: Arc<Semaphore>,
    shared_units: u64,
    waits: AtomicU64,
    waited_ms: AtomicU64,
}

impl Hold {
    /// A download's hold, drawing on the process-wide budget.
    pub fn new() -> Arc<Self> {
        Self::within(process_room(), HOLD_MAX)
    }

    fn within(shared: Arc<Semaphore>, shared_bytes: u64) -> Arc<Self> {
        Arc::new(Self {
            own: Arc::new(Semaphore::new((DOWNLOAD_HOLD_MAX / UNIT) as usize)),
            shared,
            shared_units: shared_bytes / UNIT,
            waits: AtomicU64::new(0),
            waited_ms: AtomicU64::new(0),
        })
    }

    async fn reserve(&self, bytes: usize) -> Result<(OwnedSemaphorePermit, OwnedSemaphorePermit), String> {
        let units = (bytes as u64).div_ceil(UNIT).clamp(1, DOWNLOAD_HOLD_MAX / UNIT) as u32;
        let started = Instant::now();
        // Own share first: a download at its cap waits without taking shared room.
        let own = self.own.clone().acquire_many_owned(units).await.map_err(|e| e.to_string())?;
        let shared = self.shared.clone().acquire_many_owned(units).await.map_err(|e| e.to_string())?;
        let waited = started.elapsed();
        if waited >= DISK_HELD {
            self.waits.fetch_add(1, Ordering::Relaxed);
            self.waited_ms.fetch_add(waited.as_millis() as u64, Ordering::Relaxed);
        }
        Ok((own, shared))
    }

    /// Free hold bytes this download could still use: the smaller of its own
    /// remaining share and what the process has left.
    pub fn room(&self) -> u64 {
        let own = self.own.available_permits() as u64;
        let shared = (self.shared.available_permits() as u64).min(self.shared_units);
        own.min(shared) * UNIT
    }


    /// `(waits, total milliseconds)` spent waiting on the disk.
    pub fn stalls(&self) -> (u64, u64) {
        (self.waits.load(Ordering::Relaxed), self.waited_ms.load(Ordering::Relaxed))
    }
}

/// A worker's handle on the writer: the channel, recycled buffer pool, and hold budget.
#[derive(Clone)]
pub struct Sink {
    tx: mpsc::UnboundedSender<WriteChunk>,
    hold: Arc<Hold>,
    pool: Arc<SparePool>,
}

impl Sink {
    pub fn new(hold: Arc<Hold>) -> (Self, mpsc::UnboundedReceiver<WriteChunk>) {
        let (tx, rx) = mpsc::unbounded_channel();
        (Self { tx, hold, pool: Arc::new(SparePool::default()) }, rx)
    }

    async fn submit(&self, offset: u64, data: Vec<u8>) -> Result<(), String> {
        let hold = self.hold.reserve(data.len()).await?;
        self.tx
            .send(WriteChunk { offset, data, pool: self.pool.clone(), _hold: hold })
            .map_err(|_| "disk writer channel closed unexpectedly".to_string())
    }
}

/// One worker's contiguous, not yet handed-over bytes.
pub struct Batch {
    buf: Vec<u8>,
    start: u64,
    opened: Instant,
}

impl Batch {
    pub fn new(start: u64) -> Self {
        Self { buf: Vec::with_capacity(BATCH), start, opened: Instant::now() }
    }

    /// Append bytes that follow the batch's current end; returns the appended
    /// region so an in-flight transform can decrypt it in place.
    pub fn push(&mut self, data: &[u8]) -> &mut [u8] {
        if self.buf.is_empty() {
            self.opened = Instant::now();
        }
        let at = self.buf.len();
        self.buf.extend_from_slice(data);
        &mut self.buf[at..]
    }

    /// The offset just past the batch's last byte.
    pub fn end(&self) -> u64 {
        self.start + self.buf.len() as u64
    }

    pub fn due(&self) -> bool {
        self.buf.len() >= BATCH || (!self.buf.is_empty() && self.opened.elapsed() >= FLUSH_EVERY)
    }

    pub fn deadline(&self) -> Option<tokio::time::Instant> {
        (!self.buf.is_empty()).then(|| (self.opened + FLUSH_EVERY).into())
    }

    /// Hand the batch to the writer and swap in a recycled buffer for the next one.
    /// Returns the offset now owned by the writer.
    pub async fn submit(&mut self, sink: &Sink) -> Result<u64, String> {
        let end = self.end();
        if !self.buf.is_empty() {
            let next = sink.pool.take();
            let data = std::mem::replace(&mut self.buf, next);
            sink.submit(self.start, data).await?;
        }
        self.start = end;
        Ok(end)
    }
}

/// The disk writer: drains batches into the part file at their offsets,
/// journals them, reports progress, and hands checkpoints to a flusher thread
/// so FlushFileBuffers never stops it from draining the hold.
///
/// Crash safety: a checkpoint is a journal snapshot taken after its bytes were
/// written, saved only after the data file is flushed (`Journal::save`), so a
/// saved journal never claims bytes that are not on disk.
pub fn run_disk_writer(
    dest_file: std::fs::File,
    mut journal: super::checkpoint::Journal,
    mut rx: mpsc::UnboundedReceiver<WriteChunk>,
    hold: Arc<Hold>,
    total_size: u64,
    transfer_id: Option<String>,
) -> Result<(), String> {
    let flush_file = dest_file
        .try_clone()
        .map_err(|e| format!("failed to share the part file with the flusher: {e}"))?;
    let (flush_tx, flush_rx) = std::sync::mpsc::channel::<super::checkpoint::Journal>();
    let (done_tx, done_rx) = std::sync::mpsc::channel::<Result<Duration, String>>();
    let flusher = std::thread::spawn(move || {
        for snapshot in flush_rx {
            let started = Instant::now();
            let result = snapshot.save(&flush_file).map(|_| started.elapsed());
            if done_tx.send(result).is_err() {
                break;
            }
        }
    });
    let mut budget = super::checkpoint::FlushBudget::new(total_size, Instant::now());
    // Bytes the running checkpoint covers; one checkpoint at a time.
    let mut in_flight: Option<u64> = None;
    let mut rate = 0.0;
    let mut rate_mark = (Instant::now(), journal.completed());
    let mut last_report = Instant::now();
    let report = |written: u64| {
        super::emit_progress(transfer_id.as_deref(), written.min(total_size), Some(total_size));
    };
    let mut coalesce_buf: Vec<u8> = Vec::with_capacity(WRITE_MAX);
    let mut drained: Vec<WriteChunk> = Vec::with_capacity(32);
    report(journal.completed());
    while let Some(first) = rx.blocking_recv() {
        drained.clear();
        let mut batch_bytes = first.data.len();
        drained.push(first);
        while batch_bytes < WRITE_MAX {
            match rx.try_recv() {
                Ok(next) => {
                    batch_bytes += next.data.len();
                    drained.push(next);
                }
                Err(_) => break,
            }
        }
        // Sort by offset so contiguous batches from the same worker coalesce
        // into a single positional write (up to WRITE_MAX = 4 MiB).
        if drained.len() > 1 {
            drained.sort_unstable_by_key(|c| c.offset);
        }
        let mut idx = 0;
        while idx < drained.len() {
            let run_offset = drained[idx].offset;
            let mut run_end = run_offset + drained[idx].data.len() as u64;
            let mut end_idx = idx + 1;
            while end_idx < drained.len()
                && drained[end_idx].offset == run_end
                && (run_end - run_offset) as usize + drained[end_idx].data.len() <= WRITE_MAX
            {
                run_end += drained[end_idx].data.len() as u64;
                end_idx += 1;
            }
            if end_idx == idx + 1 {
                super::write_at_offset(&dest_file, run_offset, &drained[idx].data)?;
            } else {
                coalesce_buf.clear();
                for chunk in &drained[idx..end_idx] {
                    coalesce_buf.extend_from_slice(&chunk.data);
                }
                super::write_at_offset(&dest_file, run_offset, &coalesce_buf)?;
            }
            let run_len = run_end - run_offset;
            journal.record(run_offset, run_len)?;
            budget.wrote(run_len);
            idx = end_idx;
        }
        // Dropping drained chunks releases Hold room and returns buffers to SparePool.
        drained.clear();
        if let Ok(result) = done_rx.try_recv() {
            let took = result?;
            if let Some(covered) = in_flight.take() {
                budget.finished(covered, took);
            }
        }
        let now = Instant::now();
        let written = journal.completed();
        let span = now.duration_since(rate_mark.0);
        if span >= Duration::from_secs(1) {
            rate = written.saturating_sub(rate_mark.1) as f64 / span.as_secs_f64();
            rate_mark = (now, written);
        }
        if in_flight.is_none() && budget.due(now, hold.room(), rate) {
            in_flight = Some(budget.started(now));
            flush_tx
                .send(journal.clone())
                .map_err(|_| "checkpoint flusher stopped unexpectedly".to_string())?;
        }
        if last_report.elapsed() >= Duration::from_millis(250) {
            report(written);
            last_report = Instant::now();
        }
    }
    // The final save must not race a checkpoint still writing the journal.
    drop(flush_tx);
    flusher.join().map_err(|_| "checkpoint flusher panicked".to_string())?;
    for result in done_rx.try_iter() {
        result?;
    }
    report(journal.completed());
    if journal.completed() == total_size {
        if total_size >= super::SPARSE_MIN_SIZE {
            // Clear sparse flag once every byte is written (matching MDM sparse::set(false)).
            let _ = super::set_sparse(&dest_file, false);
        }
        // Complete transfer: sync the part file's data directly before atomic
        // rename, skipping a redundant ranges.json write/sync/delete cycle.
        dest_file.sync_data().map_err(|e| e.to_string())?;
        return Ok(());
    }
    journal.save(&dest_file)?;
    Err("incomplete durable range coverage".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A hold on a private process budget, so parallel tests don't share one.
    fn isolated(shared_bytes: u64) -> Arc<Hold> {
        Hold::within(Arc::new(Semaphore::new((shared_bytes / UNIT) as usize)), shared_bytes)
    }

    #[tokio::test]
    async fn batches_are_contiguous_and_release_hold_room_once_written() {
        let hold = isolated(HOLD_MAX);
        let (sink, mut rx) = Sink::new(hold.clone());
        let mut batch = Batch::new(100);
        batch.push(&[1; 10]);
        batch.push(&[2; 5]);
        assert!(!batch.due());
        assert_eq!(batch.submit(&sink).await.unwrap(), 115);
        assert_eq!(hold.room(), DOWNLOAD_HOLD_MAX - UNIT);
        let chunk = rx.recv().await.unwrap();
        assert_eq!((chunk.offset, chunk.data.len()), (100, 15));
        drop(chunk);
        assert_eq!(hold.room(), DOWNLOAD_HOLD_MAX);
        batch.push(&[3; 4]);
        batch.submit(&sink).await.unwrap();
        assert_eq!(rx.recv().await.unwrap().offset, 115);
    }

    #[tokio::test]
    async fn a_full_batch_is_due() {
        let mut batch = Batch::new(0);
        batch.push(&vec![0; BATCH]);
        assert!(batch.due());
    }

    #[tokio::test]
    async fn an_empty_submit_sends_nothing() {
        let (sink, mut rx) = Sink::new(isolated(HOLD_MAX));
        let mut batch = Batch::new(7);
        assert_eq!(batch.submit(&sink).await.unwrap(), 7);
        drop(sink);
        assert!(rx.recv().await.is_none());
    }

    #[tokio::test]
    async fn a_full_hold_makes_the_worker_wait_and_counts_it() {
        let hold = isolated(HOLD_MAX);
        let (sink, mut rx) = Sink::new(hold.clone());
        let mut big = Batch::new(0);
        big.push(&vec![0; DOWNLOAD_HOLD_MAX as usize]);
        big.submit(&sink).await.unwrap();
        assert_eq!(hold.room(), 0, "the download's share is used up");
        let waiter = tokio::spawn({
            let sink = sink.clone();
            async move {
                let mut next = Batch::new(DOWNLOAD_HOLD_MAX);
                next.push(&[0; 10]);
                next.submit(&sink).await
            }
        });
        tokio::time::sleep(DISK_HELD * 2).await;
        assert!(!waiter.is_finished(), "a full hold must block the next batch");
        drop(rx.recv().await.unwrap());
        waiter.await.unwrap().unwrap();
        assert_eq!(hold.stalls().0, 1);
    }

    #[tokio::test]
    async fn downloads_share_one_process_ceiling() {
        // A process budget of 1.5 shares: the second download gets only what
        // the first left, not a full share of its own.
        let shared = Arc::new(Semaphore::new((DOWNLOAD_HOLD_MAX * 3 / 2 / UNIT) as usize));
        let first = Hold::within(shared.clone(), DOWNLOAD_HOLD_MAX * 3 / 2);
        let second = Hold::within(shared, DOWNLOAD_HOLD_MAX * 3 / 2);
        let (sink, mut rx) = Sink::new(first.clone());
        let mut big = Batch::new(0);
        big.push(&vec![0; DOWNLOAD_HOLD_MAX as usize]);
        big.submit(&sink).await.unwrap();
        assert_eq!(second.room(), DOWNLOAD_HOLD_MAX / 2);
        drop(rx.recv().await.unwrap());
        assert_eq!(second.room(), DOWNLOAD_HOLD_MAX);
    }

    #[tokio::test]
    async fn dropped_write_chunks_recycle_batch_buffers() {
        let hold = isolated(HOLD_MAX);
        let (sink, mut rx) = Sink::new(hold);
        let mut batch = Batch::new(0);
        batch.push(&vec![42u8; BATCH]);
        batch.submit(&sink).await.unwrap();
        let chunk = rx.recv().await.unwrap();
        let ptr = chunk.data.as_ptr();
        drop(chunk);
        // Next submit hands the recycled buffer back to the worker.
        batch.push(&[7u8; 16]);
        batch.submit(&sink).await.unwrap();
        assert_eq!(batch.buf.as_ptr(), ptr);
    }
}
