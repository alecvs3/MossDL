//! Drive-aware parallel small-file writer pool with recycled buffer slabs, cross-platform
//! I/O priority guards, real extent preallocation, and safe Unix permission restoration.

use std::collections::HashSet;
use std::fs::{self, File};
use std::io::{self, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::sync::{Arc, Condvar, Mutex};
use std::time::SystemTime;

use crate::platform::{IoPriority, finalize_staged_file, long_path, open_staged_file};

/// Files up to 4 MiB are handed to `ParWriter`; larger files stream directly.
pub const SMALL_FILE_THRESHOLD: u64 = 4 << 20;

/// Maximum queued payload bytes before `submit()` blocks for backpressure.
const QUEUE_BUDGET: u64 = 64 << 20;

/// Maximum number of small-file buffers retained in the slab recycling pool.
const MAX_RECYCLED_BUFS: usize = 64;
/// Don't hold overly huge allocations in the slab pool (> 512 KiB).
const MAX_RECYCLED_CAP: usize = 512 << 10;

struct WriteJob {
    target: PathBuf,
    data: Vec<u8>,
    mtime: Option<SystemTime>,
    unix_mode: Option<u32>,
}

struct Shared {
    files: AtomicU64,
    bytes: AtomicU64,
    error: Mutex<Option<String>>,
    failed: AtomicBool,
    stop: AtomicBool,
    cancel: Arc<AtomicBool>,
    queued: Mutex<u64>,
    room: Condvar,
    made_dirs: Mutex<HashSet<PathBuf>>,
    recycled: Mutex<Vec<Vec<u8>>>,
    origin_mark: Option<Arc<[u8]>>,
    mark_disabled: Arc<AtomicBool>,
}

/// Parallel writer pool targeting files inside a staging directory.
pub struct ParWriter {
    tx: Option<SyncSender<WriteJob>>,
    threads: Vec<std::thread::JoinHandle<()>>,
    shared: Arc<Shared>,
}

fn write_staged_file(
    target: &Path,
    data: &[u8],
    mtime: Option<SystemTime>,
    unix_mode: Option<u32>,
    origin_mark: Option<&[u8]>,
    mark_disabled: &AtomicBool,
    made_dirs: &Mutex<HashSet<PathBuf>>,
) -> Result<(), String> {
    let _io = IoPriority::raise();
    if let Some(parent) = target.parent() {
        let need_create = {
            let guard = made_dirs.lock().unwrap_or_else(|p| p.into_inner());
            !guard.contains(parent)
        };
        if need_create {
            fs::create_dir_all(long_path(parent))
                .map_err(|e| format!("create staging parent {}: {e}", parent.display()))?;
            made_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .insert(parent.to_path_buf());
        }
    }
    let mut file = open_staged_file(target, data.len() as u64)
        .map_err(|e| format!("create staged file {}: {e}", target.display()))?;
    let write_res = file
        .write_all(data)
        .map_err(|e| format!("write staged file {}: {e}", target.display()));
    if write_res.is_ok() {
        finalize_staged_file(target, &file, mtime, unix_mode, origin_mark, mark_disabled);
    }
    drop(file);
    if let Err(err) = write_res {
        let _ = fs::remove_file(long_path(target));
        return Err(err);
    }
    Ok(())
}

impl ParWriter {
    pub fn new(threads: usize, cancel: Arc<AtomicBool>) -> Self {
        Self::with_origin_mark(threads, cancel, None, Arc::new(AtomicBool::new(false)))
    }

    pub fn with_origin_mark(
        threads: usize,
        cancel: Arc<AtomicBool>,
        origin_mark: Option<Arc<[u8]>>,
        mark_disabled: Arc<AtomicBool>,
    ) -> Self {
        let shared = Arc::new(Shared {
            files: AtomicU64::new(0),
            bytes: AtomicU64::new(0),
            error: Mutex::new(None),
            failed: AtomicBool::new(false),
            stop: AtomicBool::new(false),
            cancel,
            queued: Mutex::new(0),
            room: Condvar::new(),
            made_dirs: Mutex::new(HashSet::new()),
            recycled: Mutex::new(Vec::with_capacity(MAX_RECYCLED_BUFS)),
            origin_mark,
            mark_disabled,
        });
        let (tx, rx) = sync_channel::<WriteJob>(1024);
        let rx = Arc::new(Mutex::new(rx));
        let count = threads.max(1);
        let mut handles = Vec::with_capacity(count);
        for idx in 0..count {
            let rx_clone = rx.clone();
            let sh_clone = shared.clone();
            let handle = std::thread::Builder::new()
                .name(format!("archive-parwrite-{idx}"))
                .spawn(move || worker_loop(&rx_clone, &sh_clone))
                .expect("spawn parwrite worker");
            handles.push(handle);
        }
        Self {
            tx: Some(tx),
            threads: handles,
            shared,
        }
    }

    /// Borrows a recycled buffer slab from the pool to avoid fresh page-fault allocations.
    pub fn take_buffer(&self, capacity_hint: usize) -> Vec<u8> {
        let mut buf = self
            .shared
            .recycled
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .pop()
            .unwrap_or_default();
        buf.clear();
        if buf.capacity() < capacity_hint {
            buf.reserve(capacity_hint - buf.capacity());
        }
        buf
    }

    pub fn check(&self) -> Result<(), String> {
        if self.shared.cancel.load(Ordering::Relaxed) {
            return Err("archive job canceled".into());
        }
        if self.shared.failed.load(Ordering::Relaxed) {
            if let Some(err) = self
                .shared
                .error
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .take()
            {
                return Err(err);
            }
            return Err("parallel staging write failed".into());
        }
        Ok(())
    }

    pub fn submit(
        &self,
        target: PathBuf,
        data: Vec<u8>,
        mtime: Option<SystemTime>,
    ) -> Result<(), String> {
        self.submit_with_mode(target, data, mtime, None)
    }

    pub fn submit_with_mode(
        &self,
        target: PathBuf,
        data: Vec<u8>,
        mtime: Option<SystemTime>,
        unix_mode: Option<u32>,
    ) -> Result<(), String> {
        self.check()?;
        let len = data.len() as u64;
        {
            let mut queued = self.shared.queued.lock().unwrap_or_else(|p| p.into_inner());
            while *queued > 0
                && *queued + len > QUEUE_BUDGET
                && !self.shared.failed.load(Ordering::Relaxed)
                && !self.shared.cancel.load(Ordering::Relaxed)
            {
                queued = self
                    .shared
                    .room
                    .wait(queued)
                    .unwrap_or_else(|p| p.into_inner());
            }
            *queued += len;
        }
        self.check()?;
        if let Some(tx) = &self.tx {
            tx.send(WriteJob {
                target,
                data,
                mtime,
                unix_mode,
            })
            .map_err(|_| "parallel writer pool stopped".to_string())?;
        }
        Ok(())
    }

    pub fn ensure_dir(&self, dir: &Path) -> Result<(), String> {
        let need_create = {
            let guard = self
                .shared
                .made_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            !guard.contains(dir)
        };
        if need_create {
            let _io = IoPriority::raise();
            fs::create_dir_all(long_path(dir))
                .map_err(|e| format!("create staging dir {}: {e}", dir.display()))?;
            self.shared
                .made_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .insert(dir.to_path_buf());
        }
        Ok(())
    }

    pub fn abandon(&self) {
        self.shared.stop.store(true, Ordering::Relaxed);
        self.shared.room.notify_all();
    }

    pub fn finish(mut self) -> Result<(u64, u64), String> {
        self.tx.take();
        for handle in self.threads.drain(..) {
            let _ = handle.join();
        }
        self.check()?;
        Ok((
            self.shared.files.load(Ordering::Relaxed),
            self.shared.bytes.load(Ordering::Relaxed),
        ))
    }
}

impl Drop for ParWriter {
    fn drop(&mut self) {
        self.shared.stop.store(true, Ordering::Relaxed);
        self.shared.room.notify_all();
        self.tx.take();
        for handle in self.threads.drain(..) {
            let _ = handle.join();
        }
    }
}

fn worker_loop(rx: &Mutex<Receiver<WriteJob>>, shared: &Shared) {
    loop {
        let mut job = {
            let guard = rx.lock().unwrap_or_else(|p| p.into_inner());
            match guard.recv() {
                Ok(job) => job,
                Err(_) => return,
            }
        };
        let len = job.data.len() as u64;
        if !shared.stop.load(Ordering::Relaxed)
            && !shared.failed.load(Ordering::Relaxed)
            && !shared.cancel.load(Ordering::Relaxed)
        {
            match write_staged_file(
                &job.target,
                &job.data,
                job.mtime,
                job.unix_mode,
                shared.origin_mark.as_deref(),
                &shared.mark_disabled,
                &shared.made_dirs,
            ) {
                Ok(()) => {
                    shared.files.fetch_add(1, Ordering::Relaxed);
                    shared.bytes.fetch_add(len, Ordering::Relaxed);
                }
                Err(err) => {
                    let mut slot = shared.error.lock().unwrap_or_else(|p| p.into_inner());
                    if slot.is_none() {
                        *slot = Some(err);
                    }
                    shared.failed.store(true, Ordering::Relaxed);
                }
            }
        }
        // Recycle moderately sized buffers to avoid page-fault churn on small-file archives.
        let mut buf = std::mem::take(&mut job.data);
        if buf.capacity() > 0 && buf.capacity() <= MAX_RECYCLED_CAP {
            buf.clear();
            let mut pool = shared.recycled.lock().unwrap_or_else(|p| p.into_inner());
            if pool.len() < MAX_RECYCLED_BUFS {
                pool.push(buf);
            }
        }
        drop(job);
        {
            let mut queued = shared.queued.lock().unwrap_or_else(|p| p.into_inner());
            *queued = queued.saturating_sub(len);
        }
        shared.room.notify_all();
    }
}

/// Double-buffered asynchronous writer for large (> 4 MiB) files inside solid or
/// seek-sensitive extractions so the single decoder/applier thread never stalls on `WriteFile`.
pub struct AsyncFileWriter {
    tx: Option<SyncSender<Vec<u8>>>,
    spare: Receiver<Vec<u8>>,
    cur: Vec<u8>,
    chunk_size: usize,
    handle: Option<std::thread::JoinHandle<io::Result<File>>>,
}

impl AsyncFileWriter {
    const CHUNK_SIZE: usize = 1 << 20;
    const DEPTH: usize = 4;

    pub fn new(mut file: File) -> io::Result<Self> {
        let (tx, rx) = sync_channel::<Vec<u8>>(Self::DEPTH);
        let (spare_tx, spare_rx) = sync_channel::<Vec<u8>>(Self::DEPTH + 1);
        for _ in 0..Self::DEPTH {
            let _ = spare_tx.send(Vec::with_capacity(Self::CHUNK_SIZE));
        }
        let handle = std::thread::Builder::new()
            .name("archive-large-write".into())
            .spawn(move || -> io::Result<File> {
                let _io = IoPriority::raise();
                while let Ok(mut buf) = rx.recv() {
                    file.write_all(&buf)?;
                    buf.clear();
                    let _ = spare_tx.try_send(buf);
                }
                Ok(file)
            })?;
        Ok(Self {
            tx: Some(tx),
            spare: spare_rx,
            cur: Vec::with_capacity(Self::CHUNK_SIZE),
            chunk_size: Self::CHUNK_SIZE,
            handle: Some(handle),
        })
    }

    fn flush_cur(&mut self) -> io::Result<()> {
        if self.cur.is_empty() {
            return Ok(());
        }
        let next = self
            .spare
            .try_recv()
            .unwrap_or_else(|_| Vec::with_capacity(self.chunk_size));
        let full = std::mem::replace(&mut self.cur, next);
        if let Some(tx) = &self.tx {
            if tx.send(full).is_err() {
                if let Some(h) = self.handle.take() {
                    if let Ok(Err(e)) = h.join() {
                        return Err(e);
                    }
                }
                return Err(io::Error::new(
                    io::ErrorKind::BrokenPipe,
                    "async large file writer stopped",
                ));
            }
        }
        Ok(())
    }

    pub fn write_all(&mut self, mut bytes: &[u8]) -> io::Result<()> {
        while !bytes.is_empty() {
            let space = self.chunk_size.saturating_sub(self.cur.len());
            let take = space.min(bytes.len());
            self.cur.extend_from_slice(&bytes[..take]);
            bytes = &bytes[take..];
            if self.cur.len() >= self.chunk_size {
                self.flush_cur()?;
            }
        }
        Ok(())
    }

    pub fn finish(mut self) -> io::Result<File> {
        self.flush_cur()?;
        self.tx.take();
        match self.handle.take() {
            Some(h) => h.join().unwrap_or_else(|_| {
                Err(io::Error::other("async large file writer panicked"))
            }),
            None => Err(io::Error::other("async large file writer already finished")),
        }
    }
}

impl Drop for AsyncFileWriter {
    fn drop(&mut self) {
        self.tx.take();
        if let Some(h) = self.handle.take() {
            let _ = h.join();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    fn tmp_dir(tag: &str) -> PathBuf {
        static N: AtomicUsize = AtomicUsize::new(0);
        let dir = std::env::temp_dir().join(format!(
            "mossdl-archive-parwrite-{tag}-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn writes_many_small_files_recycles_buffers_and_propagates_errors() {
        let dir = tmp_dir("many");
        let cancel = Arc::new(AtomicBool::new(false));
        let pool = ParWriter::new(4, cancel.clone());
        for i in 0..200u32 {
            let path = dir.join(format!("sub{}/file_{i}.txt", i % 5));
            let mut buf = pool.take_buffer(32);
            buf.extend_from_slice(format!("payload-{i}").as_bytes());
            pool.submit(path, buf, None).unwrap();
        }
        let (files, bytes) = pool.finish().unwrap();
        assert_eq!(files, 200);
        assert!(bytes > 0);
        assert_eq!(fs::read(dir.join("sub2/file_12.txt")).unwrap(), b"payload-12");

        let err_dir = tmp_dir("err");
        fs::write(err_dir.join("blocker"), b"x").unwrap();
        let pool2 = ParWriter::new(2, cancel);
        pool2
            .submit(err_dir.join("blocker/child.txt"), b"hello".to_vec(), None)
            .unwrap();
        assert!(pool2.finish().is_err());

        let _ = fs::remove_dir_all(&dir);
        let _ = fs::remove_dir_all(&err_dir);
    }
}
