//! Disposable progress-store experiment. Never opens a user profile.
use rusqlite::Connection;
use std::{
    fs::{self, File},
    io::Write,
    path::Path,
    time::Instant,
};

const TASKS: usize = 10_000;
const BATCHES: usize = 200;
type Update = (usize, u64);

fn updates(batch: usize, width: usize) -> impl Iterator<Item = Update> {
    (0..width).map(move |offset| ((batch * width + offset) * 7919 % TASKS, batch as u64 + 1))
}

fn report(
    label: &str,
    width: usize,
    mut times: Vec<u128>,
    start: Instant,
    path: &Path,
    values: &[u64],
) {
    let reopen = start.elapsed().as_micros();
    let mut expected = vec![0; TASKS];
    for batch in 0..BATCHES {
        for (id, value) in updates(batch, width) {
            expected[id] = value;
        }
    }
    assert_eq!(values, expected);
    times.sort_unstable();
    println!(
        "{label},{width},{},{},{reopen},{}",
        times[BATCHES / 2],
        times[BATCHES * 95 / 100 - 1],
        fs::metadata(path).unwrap().len()
    );
}

fn sqlite(path: &Path, width: usize, sync: &str) {
    let mut db = Connection::open(path).unwrap();
    db.execute_batch(&format!(
        "PRAGMA journal_mode=WAL;
         PRAGMA synchronous={sync};
         CREATE TABLE progress(id INTEGER PRIMARY KEY, done INTEGER NOT NULL);"
    ))
    .unwrap();
    let tx = db.transaction().unwrap();
    for id in 0..TASKS {
        tx.execute("INSERT INTO progress VALUES (?,0)", [id])
            .unwrap();
    }
    tx.commit().unwrap();
    let mut times = Vec::new();
    for batch in 0..BATCHES {
        let start = Instant::now();
        let tx = db.transaction().unwrap();
        {
            let mut statement = tx
                .prepare_cached("UPDATE progress SET done=? WHERE id=?")
                .unwrap();
            for (id, value) in updates(batch, width) {
                statement.execute((value, id)).unwrap();
            }
        }
        tx.commit().unwrap();
        times.push(start.elapsed().as_micros());
    }
    drop(db);
    let start = Instant::now();
    let db = Connection::open(path).unwrap();
    let mut read = db.prepare("SELECT done FROM progress ORDER BY id").unwrap();
    let values: Vec<u64> = read
        .query_map([], |r| r.get(0))
        .unwrap()
        .collect::<Result<_, _>>()
        .unwrap();
    report(sync, width, times, start, path, &values);
}

// The trace has a fixed task universe, fixed batch width and monotonically increasing progress.
// A torn final frame is ignored. Corruption of a complete frame fails verification.
fn replay(bytes: &[u8], width: usize) -> Vec<u64> {
    let mut values = vec![0; TASKS];
    for frame in bytes.chunks_exact(width * 16 + 4) {
        let (payload, checksum) = frame.split_at(width * 16);
        assert_eq!(crc32fast::hash(payload).to_le_bytes(), checksum);
        for update in payload.chunks_exact(16) {
            let id = u64::from_le_bytes(update[..8].try_into().unwrap()) as usize;
            values[id] = u64::from_le_bytes(update[8..].try_into().unwrap());
        }
    }
    values
}

fn journal(path: &Path, width: usize, sync_interval: usize) {
    let mut file = File::create(path).unwrap();
    let mut values = vec![0; TASKS];
    let mut times = Vec::new();
    let mut frame = Vec::with_capacity(width * 16 + 4);
    for batch in 0..BATCHES {
        let start = Instant::now();
        frame.clear();
        for (id, value) in updates(batch, width) {
            frame.extend_from_slice(&(id as u64).to_le_bytes());
            frame.extend_from_slice(&value.to_le_bytes());
        }
        frame.extend_from_slice(&crc32fast::hash(&frame).to_le_bytes());
        file.write_all(&frame).unwrap();
        if (batch + 1) % sync_interval == 0 {
            file.sync_all().unwrap();
        }
        for (id, value) in updates(batch, width) {
            values[id] = value;
        }
        times.push(start.elapsed().as_micros());
    }
    drop(file);
    let start = Instant::now();
    let bytes = fs::read(path).unwrap();
    let restored = replay(&bytes, width);
    let label = format!("journal-{sync_interval}");
    report(&label, width, times, start, path, &restored);
    assert_eq!(values, restored);
    let truncated = replay(&bytes[..bytes.len() - 1], width);
    let mut prior = vec![0; TASKS];
    for batch in 0..BATCHES - 1 {
        for (id, value) in updates(batch, width) {
            prior[id] = value;
        }
    }
    assert_eq!(truncated, prior);
}

fn main() {
    println!("store,width,p50_us,p95_us,reopen_us,closed_bytes");
    for round in 0..5 {
        for width in [1, 64] {
            let dir = tempfile::tempdir().unwrap();
            for step in 0..4 {
                let path = dir.path().join(step.to_string());
                match (step + round) % 4 {
                    0 => sqlite(&path, width, "NORMAL"),
                    1 => sqlite(&path, width, "FULL"),
                    2 => journal(&path, width, 1),
                    _ => journal(&path, width, 10),
                }
            }
        }
    }
}
