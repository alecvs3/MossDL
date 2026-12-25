//! What a single-connection partial file was downloaded from.
//!
//! Such a partial grows from byte 0, so its length is its progress, but the
//! length says nothing about which version of the file it holds. The record sits
//! where a segmented partial keeps its ranges, so every cleanup already covers it.
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
struct Source {
    size: Option<u64>,
    version: Option<String>,
}

#[derive(Serialize, Deserialize)]
struct Stored {
    stream: Source,
}

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Partial {
    None,
    Stream,
    Segmented,
}

pub fn record_path(part: &Path) -> PathBuf {
    part.with_extension("part.ranges.json")
}

fn load(part: &Path) -> Option<Source> {
    let raw = std::fs::read(record_path(part)).ok()?;
    serde_json::from_slice::<Stored>(&raw).ok().map(|stored| stored.stream)
}

pub fn partial(part: &Path) -> Partial {
    if !part.exists() || !record_path(part).exists() {
        Partial::None
    } else if load(part).is_some() {
        Partial::Stream
    } else {
        Partial::Segmented
    }
}

pub struct Record {
    part: PathBuf,
    source: Option<Source>,
    saved: bool,
}

impl Record {
    /// A partial without a stream record cannot be continued: it may be an older
    /// version, or preallocated for several connections and full of holes.
    pub fn open(part: &Path) -> Result<Self, String> {
        let source = load(part);
        let record = Self { part: part.to_path_buf(), saved: source.is_some(), source };
        if record.source.is_none() && std::fs::metadata(part).is_ok_and(|meta| meta.len() > 0) {
            eprintln!("[STREAM_RESTART] {} has no record of its source; starting over", part.display());
            record.discard()?;
        }
        Ok(record)
    }

    pub fn discard(&self) -> Result<(), String> {
        for path in [self.part.clone(), record_path(&self.part)] {
            match std::fs::remove_file(&path) {
                Err(error) if error.kind() != std::io::ErrorKind::NotFound => {
                    return Err(format!("could not remove partial file {}: {error}", path.display()));
                }
                _ => {}
            }
        }
        Ok(())
    }

    /// The tag to send as `If-Range`; only a strong ETag is allowed there.
    pub fn if_range(&self) -> Option<&str> {
        self.source.as_ref()?.version.as_deref().filter(|tag| tag.starts_with('"'))
    }

    /// A body that starts at byte 0 replaces whatever was there.
    pub fn begin(&mut self, size: Option<u64>, version: Option<String>) {
        let source = Some(Source { size, version });
        if self.source != source {
            // The record on disk must never describe bytes from another version.
            self.finish();
            self.saved = false;
        }
        self.source = source;
    }

    /// Whether a continued body belongs to the file the partial came from.
    pub fn continues(&self, size: Option<u64>, version: &Option<String>) -> bool {
        let same = |a: Option<&str>, b: Option<&str>| a.zip(b).is_none_or(|(a, b)| a == b);
        self.source.as_ref().is_some_and(|source| {
            source.size.zip(size).is_none_or(|(a, b)| a == b)
                && same(source.version.as_deref(), version.as_deref())
        })
    }

    /// Small files finish before this is ever called, so they cost no extra write.
    pub fn save(&mut self) {
        let Some(stream) = self.source.clone().filter(|_| !self.saved && self.part.exists()) else { return };
        let written = serde_json::to_vec(&Stored { stream })
            .map_err(|error| error.to_string())
            .and_then(|raw| std::fs::write(record_path(&self.part), raw).map_err(|error| error.to_string()));
        match written {
            Ok(()) => self.saved = true,
            Err(error) => eprintln!("[STREAM_RECORD_FAILED] {}: {error}; a resume will start over", self.part.display()),
        }
    }

    pub fn finish(&self) {
        if !self.saved { return }
        if let Err(error) = std::fs::remove_file(record_path(&self.part)) {
            eprintln!("[STREAM_RECORD_CLEANUP_FAILED] {}: {error}", self.part.display());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_a_matching_stream_partial_is_continued() {
        let dir = std::env::temp_dir().join(format!("mossdl-stream-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let part = dir.join("a.bin.part");
        let tag = |v: &str| Some(v.to_string());

        let mut record = Record::open(&part).unwrap();
        record.begin(Some(9), tag("\"v1\""));
        record.save();
        assert!(!record_path(&part).exists(), "nothing to describe yet");
        std::fs::write(&part, b"abc").unwrap();
        record.save();
        assert_eq!(partial(&part), Partial::Stream);
        record.begin(Some(9), tag("\"v2\""));
        assert!(!record_path(&part).exists(), "it described the older version");
        record.begin(Some(9), tag("\"v1\""));
        record.save();

        let again = Record::open(&part).unwrap();
        assert_eq!(again.if_range(), Some("\"v1\""));
        assert!(again.continues(Some(9), &tag("\"v1\"")));
        assert!(again.continues(None, &None));
        assert!(!again.continues(Some(9), &tag("\"v2\"")));
        assert!(!again.continues(Some(10), &None));

        std::fs::write(record_path(&part), br#"{"schema":1,"size":9,"ranges":[[0,3]]}"#).unwrap();
        assert_eq!(partial(&part), Partial::Segmented);
        Record::open(&part).unwrap();
        assert!(!part.exists() && !record_path(&part).exists());
        std::fs::remove_dir_all(dir).unwrap();
    }
}
