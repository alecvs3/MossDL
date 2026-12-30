//! The path from a range worker to the disk writer.
//!
//! Workers gather what they receive into `BATCH`-sized 4 KiB-aligned buffers
//! and hand whole batches over, so the writer does one positional write and
//! one journal update per MiB instead of per socket read. On Windows, large
//! segmented files (`>= NO_BUFFERING_MIN_SIZE`) use `FILE_FLAG_NO_BUFFERING`
//! + `FSCTL_SET_SPARSE` to bypass the Windows Cache Manager dirty-page
//! throttle (2.2-2.5 GiB/s sustained write and ~2 ms crash-safe finish).
//! What is in flight is bounded in bytes, not messages: one download may hold
//! up to `DOWNLOAD_HOLD_MAX` waiting for the disk, and all downloads in the
//! process together at most `HOLD_MAX`.
use std::alloc::{self, Layout};
use std::ops::{Deref, DerefMut};
use std::path::{Path, PathBuf};
use std::ptr::{self, NonNull};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};
use tokio::sync::{mpsc, OwnedSemaphorePermit, Semaphore};

/// Alignment required for Windows `FILE_FLAG_NO_BUFFERING` direct NVMe I/O.
pub const PAGE_ALIGN: usize = 4096;
/// One worker's buffer size, and so the unit of handoff to the writer (1 MiB).
pub const BATCH: usize = 1024 * 1024;
/// Maximum bytes coalesced into one positional write pass.
pub const WRITE_MAX: usize = 4 * 1024 * 1024;
/// Minimum segmented file size to enable Windows `FILE_FLAG_NO_BUFFERING`.
#[cfg(windows)]
pub const NO_BUFFERING_MIN_SIZE: u64 = 32 * 1024 * 1024;
/// Recycled `BATCH`-sized buffers retained per download to avoid allocator churn.
const SPARE_MAX: usize = 32;
/// Minimum elapsed transfer time before taking a mid-transfer checkpoint flush.
const MIN_CHECKPOINT_INTERVAL: Duration = Duration::from_secs(1);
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

/// 4 KiB-aligned owned byte buffer suitable for `FILE_FLAG_NO_BUFFERING` writes.
pub struct AlignedBuf {
    ptr: *mut u8,
    len: usize,
    cap: usize,
}

unsafe impl Send for AlignedBuf {}
unsafe impl Sync for AlignedBuf {}

impl Default for AlignedBuf {
    fn default() -> Self {
        Self {
            ptr: NonNull::<u8>::dangling().as_ptr(),
            len: 0,
            cap: 0,
        }
    }
}

impl AlignedBuf {
    pub fn with_capacity(min_cap: usize) -> Self {
        if min_cap == 0 {
            return Self::default();
        }
        let cap = min_cap.div_ceil(PAGE_ALIGN) * PAGE_ALIGN;
        let layout = Layout::from_size_align(cap, PAGE_ALIGN).expect("valid page layout");
        let ptr = unsafe { alloc::alloc(layout) };
        if ptr.is_null() {
            alloc::handle_alloc_error(layout);
        }
        Self { ptr, len: 0, cap }
    }

    #[inline]
    pub fn len(&self) -> usize {
        self.len
    }

    #[inline]
    pub fn capacity(&self) -> usize {
        self.cap
    }

    #[inline]
    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    #[cfg(test)]
    #[inline]
    pub fn as_ptr(&self) -> *const u8 {
        self.ptr
    }

    #[inline]
    pub fn clear(&mut self) {
        self.len = 0;
    }

    pub fn reserve(&mut self, additional: usize) {
        let needed = self.len.checked_add(additional).expect("AlignedBuf overflow");
        if needed <= self.cap {
            return;
        }
        let new_cap = needed.max(self.cap.saturating_mul(2)).div_ceil(PAGE_ALIGN) * PAGE_ALIGN;
        let new_layout = Layout::from_size_align(new_cap, PAGE_ALIGN).expect("valid page layout");
        let new_ptr = if self.cap == 0 {
            unsafe { alloc::alloc(new_layout) }
        } else {
            let old_layout = Layout::from_size_align(self.cap, PAGE_ALIGN).expect("valid page layout");
            unsafe { alloc::realloc(self.ptr, old_layout, new_cap) }
        };
        if new_ptr.is_null() {
            alloc::handle_alloc_error(new_layout);
        }
        self.ptr = new_ptr;
        self.cap = new_cap;
    }

    #[inline]
    pub fn extend_from_slice(&mut self, data: &[u8]) {
        if data.is_empty() {
            return;
        }
        self.reserve(data.len());
        unsafe {
            ptr::copy_nonoverlapping(data.as_ptr(), self.ptr.add(self.len), data.len());
        }
        self.len += data.len();
    }
}

impl Deref for AlignedBuf {
    type Target = [u8];

    #[inline]
    fn deref(&self) -> &[u8] {
        if self.len == 0 {
            &[]
        } else {
            unsafe { std::slice::from_raw_parts(self.ptr, self.len) }
        }
    }
}

impl DerefMut for AlignedBuf {
    #[inline]
    fn deref_mut(&mut self) -> &mut [u8] {
        if self.len == 0 {
            &mut []
        } else {
            unsafe { std::slice::from_raw_parts_mut(self.ptr, self.len) }
        }
    }
}

impl Drop for AlignedBuf {
    fn drop(&mut self) {
        if self.cap > 0 {
            let layout = Layout::from_size_align(self.cap, PAGE_ALIGN).expect("valid page layout");
            unsafe { alloc::dealloc(self.ptr, layout) };
        }
    }
}

fn process_room() -> Arc<Semaphore> {
    static ROOM: OnceLock<Arc<Semaphore>> = OnceLock::new();
    ROOM.get_or_init(|| {
        let hold_max = crate::mem::buffer_budget().hold_max;
        Arc::new(Semaphore::new((hold_max / UNIT) as usize))
    })
    .clone()
}

/// Bounded per-download pool of recycled 4 KiB-aligned `BATCH`-capacity buffers.
#[derive(Default)]
struct SparePool {
    buffers: Mutex<Vec<AlignedBuf>>,
}

impl SparePool {
    fn take(&self) -> AlignedBuf {
        let mut pool = self.buffers.lock().unwrap_or_else(|p| p.into_inner());
        pool.pop().unwrap_or_else(|| AlignedBuf::with_capacity(BATCH))
    }

    fn give(&self, mut buf: AlignedBuf) {
        // Only recycle standard BATCH-sized buffers so an oversized test/chunk
        // buffer never bloats the spare pool.
        if buf.capacity() < BATCH || buf.capacity() > BATCH * 2 {
            return;
        }
        buf.clear();
        let mut pool = self.buffers.lock().unwrap_or_else(|p| p.into_inner());
        let spare_max = crate::mem::buffer_budget().spare_max.min(SPARE_MAX);
        if pool.len() < spare_max {
            pool.push(buf);
        }
    }
}

pub struct WriteChunk {
    pub offset: u64,
    pub data: AlignedBuf,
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
    own_limit: u64,
    shared: Arc<Semaphore>,
    shared_units: u64,
    waits: AtomicU64,
    waited_ms: AtomicU64,
}

impl Hold {
    /// A download's hold, drawing on the process-wide RAM-scaled budget.
    pub fn new() -> Arc<Self> {
        let budget = crate::mem::buffer_budget();
        Self::within_limits(process_room(), budget.hold_max, budget.download_hold_max)
    }

    #[cfg(test)]
    fn within(shared: Arc<Semaphore>, shared_bytes: u64) -> Arc<Self> {
        Self::within_limits(shared, shared_bytes, DOWNLOAD_HOLD_MAX)
    }

    fn within_limits(shared: Arc<Semaphore>, shared_bytes: u64, own_bytes: u64) -> Arc<Self> {
        Arc::new(Self {
            own: Arc::new(Semaphore::new((own_bytes / UNIT) as usize)),
            own_limit: own_bytes,
            shared,
            shared_units: shared_bytes / UNIT,
            waits: AtomicU64::new(0),
            waited_ms: AtomicU64::new(0),
        })
    }

    async fn reserve(&self, bytes: usize) -> Result<(OwnedSemaphorePermit, OwnedSemaphorePermit), String> {
        let units = (bytes as u64).div_ceil(UNIT).clamp(1, self.own_limit / UNIT) as u32;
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

    async fn submit(&self, offset: u64, data: AlignedBuf) -> Result<(), String> {
        let hold = self.hold.reserve(data.len()).await?;
        self.tx
            .send(WriteChunk { offset, data, pool: self.pool.clone(), _hold: hold })
            .map_err(|_| "disk writer channel closed unexpectedly".to_string())
    }
}

/// One worker's contiguous, not yet handed-over bytes.
pub struct Batch {
    buf: AlignedBuf,
    start: u64,
    opened: Instant,
}

impl Batch {
    pub fn new(start: u64) -> Self {
        Self { buf: AlignedBuf::with_capacity(BATCH), start, opened: Instant::now() }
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

/// Open a `.part` file for segmented writing, using `FILE_FLAG_NO_BUFFERING`
/// on Windows when `size >= NO_BUFFERING_MIN_SIZE`. Falls back transparently to
/// buffered I/O with structured telemetry if unbuffered open/preallocation fails.
pub fn open_part_file(
    part_path: &Path,
    size: u64,
    transfer_id: Option<&str>,
) -> Result<(std::fs::File, bool, u64), String> {
    #[cfg(windows)]
    if size >= NO_BUFFERING_MIN_SIZE {
        use std::os::windows::fs::OpenOptionsExt;
        const FILE_FLAG_NO_BUFFERING: u32 = 0x2000_0000;
        let aligned_len = size.div_ceil(PAGE_ALIGN as u64) * PAGE_ALIGN as u64;
        let attempt = std::fs::OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(false)
            .custom_flags(FILE_FLAG_NO_BUFFERING)
            .open(part_path);
        match attempt {
            Ok(file) => {
                if let Err(err) = super::set_sparse(&file, true) {
                    super::range_policy::decision(
                        transfer_id,
                        "writer_no_buffering_fallback",
                        serde_json::json!({"stage": "set_sparse", "reason": err}),
                    );
                } else {
                    return Ok((file, true, aligned_len));
                }
            }
            Err(err) => {
                super::range_policy::decision(
                    transfer_id,
                    "writer_no_buffering_fallback",
                    serde_json::json!({"stage": "open", "reason": err.to_string()}),
                );
            }
        }
    }
    #[cfg(not(windows))]
    let _ = transfer_id;
    let file = std::fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .open(part_path)
        .map_err(|e| format!("failed to open destination {}: {e}", part_path.display()))?;
    #[cfg(windows)]
    if size >= super::SPARSE_MIN_SIZE {
        if let Err(err) = super::set_sparse(&file, true) {
            // exFAT and FAT32 have no such files. There the holes are filled, which is only slower.
            super::range_policy::decision(transfer_id, "writer_not_sparse", serde_json::json!({ "reason": err }));
        }
    }
    Ok((file, false, size))
}

/// Write a slice to an unbuffered handle: any 4 KiB-aligned interior is written
/// directly via `FILE_FLAG_NO_BUFFERING` (zero-copy when already page-aligned),
/// while any non-4K head/tail fragments are retained in `unaligned` for buffered
/// write-back at close/checkpoint.
fn write_unbuffered_or_stage(
    dest_file: &std::fs::File,
    offset: u64,
    data: &[u8],
    stage_buf: &mut AlignedBuf,
    unaligned: &mut Vec<(u64, Vec<u8>)>,
) -> Result<(), String> {
    let align = PAGE_ALIGN as u64;
    let end = offset + data.len() as u64;
    let aligned_start = offset.div_ceil(align) * align;
    let aligned_end = (end / align) * align;
    if aligned_end <= aligned_start {
        unaligned.push((offset, data.to_vec()));
        return Ok(());
    }
    if aligned_start > offset {
        let head_len = (aligned_start - offset) as usize;
        unaligned.push((offset, data[..head_len].to_vec()));
    }
    let mid_start = (aligned_start - offset) as usize;
    let mid_end = (aligned_end - offset) as usize;
    let mid = &data[mid_start..mid_end];
    if (mid.as_ptr() as usize) % PAGE_ALIGN == 0 {
        super::write_at_offset(dest_file, aligned_start, mid)?;
    } else {
        stage_buf.clear();
        stage_buf.extend_from_slice(mid);
        super::write_at_offset(dest_file, aligned_start, stage_buf)?;
    }
    if end > aligned_end {
        unaligned.push((aligned_end, data[mid_end..].to_vec()));
    }
    Ok(())
}

fn flush_unaligned_buffered(
    part_path: &Path,
    unaligned: &[(u64, Vec<u8>)],
    truncate_to: Option<u64>,
) -> Result<(), String> {
    if unaligned.is_empty() && truncate_to.is_none() {
        return Ok(());
    }
    let buffered = std::fs::OpenOptions::new()
        .write(true)
        .open(part_path)
        .map_err(|e| format!("failed to reopen {} for tail write: {e}", part_path.display()))?;
    for (offset, bytes) in unaligned {
        super::write_at_offset(&buffered, *offset, bytes)?;
    }
    if let Some(exact_len) = truncate_to {
        buffered
            .set_len(exact_len)
            .map_err(|e| format!("failed to set final file length to {exact_len}: {e}"))?;
    }
    buffered.sync_data().map_err(|e| e.to_string())?;
    Ok(())
}

struct Checkpoint {
    snapshot: super::checkpoint::Journal,
    tails: Vec<(u64, Vec<u8>)>,
}

impl Checkpoint {
    fn save(self, file: &std::fs::File) -> Result<(), String> {
        // The snapshot includes unaligned fragments. This handle is buffered,
        // and Journal::save syncs this same handle before publishing coverage.
        for (offset, bytes) in self.tails {
            super::write_at_offset(file, offset, &bytes)
                .map_err(|e| format!("checkpoint tail write at {offset}: {e}"))?;
        }
        self.snapshot.save(file)
    }
}

struct LazyFlusher {
    tx: Option<std::sync::mpsc::Sender<Checkpoint>>,
    done_rx: std::sync::mpsc::Receiver<Result<Duration, String>>,
    handle: Option<std::thread::JoinHandle<()>>,
}

impl LazyFlusher {
    fn finish(&mut self) -> Result<(), String> {
        self.tx.take();
        if let Some(handle) = self.handle.take() {
            handle.join().map_err(|_| "checkpoint flusher panicked".to_string())?;
        }
        for result in self.done_rx.try_iter() {
            result?;
        }
        Ok(())
    }
}

impl Drop for LazyFlusher {
    fn drop(&mut self) {
        // Even a failed writer must not leave a checkpoint racing the next attempt.
        if let Err(error) = self.finish() {
            eprintln!("[CHECKPOINT_SHUTDOWN_FAILED] {error}");
        }
    }
}

#[derive(Debug, PartialEq)]
pub enum Coverage {
    Complete { journal_written: bool },
    Incomplete,
}

/// The disk writer: drains batches into the part file at their offsets,
/// journals them, reports progress, and lazily spawns a flusher thread only
/// when a mid-transfer checkpoint actually becomes due.
///
/// Incomplete coverage is normal after cancellation or an interrupted range.
/// Errors are genuine writer failures and take precedence over range fallback.
pub fn run_disk_writer(
    dest_file: std::fs::File,
    part_path: PathBuf,
    unbuffered: bool,
    allocated_size: u64,
    mut journal: super::checkpoint::Journal,
    mut rx: mpsc::UnboundedReceiver<WriteChunk>,
    hold: Arc<Hold>,
    total_size: u64,
    transfer_id: Option<String>,
) -> Result<Coverage, String> {
    // Declared first so it drops last — after `rx`, `drained`, `coalesce_buf`,
    // and any recycled `SparePool` buffers are freed — returning this blocking
    // thread's mimalloc segments to the OS before it parks in tokio's pool.
    struct WriterCollectGuard;
    impl Drop for WriterCollectGuard {
        fn drop(&mut self) {
            crate::mem::collect_idle();
        }
    }
    let _collect_on_exit = WriterCollectGuard;

    let started_at = Instant::now();
    let mut flusher: Option<LazyFlusher> = None;
    let mut journal_written = false;
    let mut budget = super::checkpoint::FlushBudget::new(total_size, started_at);
    // Bytes the running checkpoint covers; one checkpoint at a time.
    let mut in_flight: Option<u64> = None;
    let mut rate = 0.0;
    let mut rate_mark = (started_at, journal.completed());
    let report = |written: u64| {
        super::emit_progress(transfer_id.as_deref(), written.min(total_size), Some(total_size));
    };
    let mut coalesce_buf = AlignedBuf::default();
    let mut unaligned: Vec<(u64, Vec<u8>)> = Vec::new();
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
                if unbuffered {
                    write_unbuffered_or_stage(
                        &dest_file,
                        run_offset,
                        &drained[idx].data,
                        &mut coalesce_buf,
                        &mut unaligned,
                    )?;
                } else {
                    super::write_at_offset(&dest_file, run_offset, &drained[idx].data)?;
                }
            } else {
                coalesce_buf.clear();
                for chunk in &drained[idx..end_idx] {
                    coalesce_buf.extend_from_slice(&chunk.data);
                }
                if unbuffered {
                    // `coalesce_buf` is already 4 KiB-aligned; check offset/length alignment.
                    let align = PAGE_ALIGN as u64;
                    if run_offset % align == 0 && (coalesce_buf.len() as u64) % align == 0 {
                        super::write_at_offset(&dest_file, run_offset, &coalesce_buf)?;
                    } else {
                        let tmp = coalesce_buf.to_vec();
                        write_unbuffered_or_stage(
                            &dest_file,
                            run_offset,
                            &tmp,
                            &mut coalesce_buf,
                            &mut unaligned,
                        )?;
                    }
                } else {
                    super::write_at_offset(&dest_file, run_offset, &coalesce_buf)?;
                }
            }
            let run_len = run_end - run_offset;
            journal.record(run_offset, run_len)?;
            budget.wrote(run_len);
            idx = end_idx;
        }
        // Dropping drained chunks releases Hold room and returns buffers to SparePool.
        drained.clear();
        if let Some(f) = flusher.as_ref() {
            if let Ok(result) = f.done_rx.try_recv() {
                let took = result?;
                if let Some(covered) = in_flight.take() {
                    budget.finished(covered, took);
                }
            }
        }
        let now = Instant::now();
        let written = journal.completed();
        let span = now.duration_since(rate_mark.0);
        if span >= Duration::from_secs(1) {
            rate = written.saturating_sub(rate_mark.1) as f64 / span.as_secs_f64();
            rate_mark = (now, written);
        }
        // Hand off staged fragments together with their snapshot. A single
        // short batch must not veto every subsequent checkpoint.
        if in_flight.is_none()
            && now.duration_since(started_at) >= MIN_CHECKPOINT_INTERVAL
            && budget.due(now, hold.room(), rate)
        {
            if flusher.is_none() {
                let flush_file = std::fs::OpenOptions::new()
                    .write(true)
                    .open(&part_path)
                    .or_else(|err| if unbuffered { Err(err) } else { dest_file.try_clone() })
                    .map_err(|e| format!("failed to open checkpoint handle: {e}"))?;
                let (flush_tx, flush_rx) = std::sync::mpsc::channel::<Checkpoint>();
                let (done_tx, done_rx) = std::sync::mpsc::channel::<Result<Duration, String>>();
                let handle = std::thread::spawn(move || {
                    for snapshot in flush_rx {
                        let started = Instant::now();
                        let result = snapshot.save(&flush_file).map(|_| started.elapsed());
                        if done_tx.send(result).is_err() {
                            break;
                        }
                    }
                });
                flusher = Some(LazyFlusher { tx: Some(flush_tx), done_rx, handle: Some(handle) });
            }
            if let Some(f) = flusher.as_ref() {
                in_flight = Some(budget.started(now));
                journal_written = true;
                f.tx.as_ref().ok_or("checkpoint flusher already closed")?
                    .send(Checkpoint { snapshot: journal.clone(), tails: std::mem::take(&mut unaligned) })
                    .map_err(|_| "checkpoint flusher stopped unexpectedly".to_string())?;
            }
        }
    }
    // The final save must not race a checkpoint still writing the journal.
    if let Some(mut f) = flusher {
        f.finish()?;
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
        drop(dest_file);
        if unbuffered {
            let need_truncate = (allocated_size != total_size).then_some(total_size);
            flush_unaligned_buffered(&part_path, &unaligned, need_truncate)?;
        }
        return Ok(Coverage::Complete { journal_written });
    }
    // Incomplete/paused transfer: flush any staged unaligned tail via buffered
    // handle before persisting the resume journal so every journaled byte is durable.
    if unbuffered && !unaligned.is_empty() {
        dest_file.sync_data().map_err(|e| e.to_string())?;
        drop(dest_file);
        flush_unaligned_buffered(&part_path, &unaligned, (allocated_size != total_size).then_some(total_size))?;
        let reopened = std::fs::OpenOptions::new()
            .write(true)
            .open(&part_path)
            .map_err(|e| e.to_string())?;
        journal.save(&reopened)?;
    } else {
        journal.save(&dest_file)?;
    }
    Ok(Coverage::Incomplete)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A hold on a private process budget, so parallel tests don't share one.
    fn isolated(shared_bytes: u64) -> Arc<Hold> {
        Hold::within(Arc::new(Semaphore::new((shared_bytes / UNIT) as usize)), shared_bytes)
    }

    #[test]
    fn checkpoint_never_publishes_unwritten_tails() {
        use super::super::checkpoint::Journal;
        let file_path = std::env::temp_dir().join(format!("mossdl-tails-{}.part", std::process::id()));
        let journal_path = file_path.with_extension("ranges.json");
        let file = std::fs::File::create_new(&file_path).unwrap();
        file.set_len(8192).unwrap();
        let open = || Journal::open(journal_path.clone(), &file, 8192, "id".into());
        let mut snapshot = open();
        let mut tails = Vec::new();
        let payload = vec![23; 8191];
        write_unbuffered_or_stage(&file, 1, &payload, &mut AlignedBuf::default(), &mut tails).unwrap();
        snapshot.record(4096, 4096).unwrap();
        snapshot.save(&file).unwrap();
        snapshot.record(1, 4095).unwrap();
        let readonly = std::fs::File::open(&file_path).unwrap();
        let error = Checkpoint { snapshot: snapshot.clone(), tails: tails.clone() }
            .save(&readonly).unwrap_err();
        assert!(error.contains("checkpoint tail write at 1"));
        assert_eq!(open().pending(1), vec![(0, 4095)]);
        Checkpoint { snapshot, tails }.save(&file).unwrap();
        assert_eq!(open().pending(1), vec![(0, 0)]);
        assert_eq!(&std::fs::read(&file_path).unwrap()[1..], payload);
        drop(readonly);
        drop(file);
        std::fs::remove_file(journal_path).unwrap();
        std::fs::remove_file(file_path).unwrap();
    }

    #[tokio::test]
    async fn partial_coverage_is_distinct_from_disk_failure() {
        use super::super::checkpoint::Journal;
        let path = std::env::temp_dir().join(format!("mossdl-coverage-{}.part", std::process::id()));
        let journal_path = path.with_extension("ranges.json");
        let file = std::fs::File::create_new(&path).unwrap();
        file.set_len(64).unwrap();
        for fail in [false, true] {
            let journal = Journal::open(journal_path.clone(), &file, 64, "id".into());
            let hold = isolated(HOLD_MAX);
            let (sink, rx) = Sink::new(hold.clone());
            let mut batch = Batch::new(journal.completed());
            batch.push(&[42; 32]);
            batch.submit(&sink).await.unwrap();
            drop(sink);
            let target = if fail { std::fs::File::open(&path).unwrap() } else { file.try_clone().unwrap() };
            let part = path.clone();
            let result = tokio::task::spawn_blocking(move || {
                run_disk_writer(target, part, false, 64, journal, rx, hold, 64, None)
            }).await.unwrap();
            if fail {
                assert!(result.unwrap_err().contains("offset 32"));
            } else {
                assert_eq!(result.unwrap(), Coverage::Incomplete);
            }
            assert_eq!(Journal::open(journal_path.clone(), &file, 64, "id".into()).completed(), 32);
        }
        drop(file);
        std::fs::remove_file(journal_path).unwrap();
        std::fs::remove_file(path).unwrap();
    }

    #[test]
    fn aligned_buf_is_page_aligned_and_grows_cleanly() {
        let mut buf = AlignedBuf::with_capacity(100);
        assert_eq!(buf.capacity() % PAGE_ALIGN, 0);
        assert_eq!(buf.as_ptr() as usize % PAGE_ALIGN, 0);
        buf.extend_from_slice(&[7u8; 5000]);
        assert_eq!(buf.len(), 5000);
        assert_eq!(buf.as_ptr() as usize % PAGE_ALIGN, 0);
        assert!(buf.iter().all(|&b| b == 7));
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
