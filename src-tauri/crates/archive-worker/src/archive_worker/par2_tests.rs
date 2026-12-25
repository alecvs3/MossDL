//! The fixture set was made with par2cmdline-turbo: three volumes, 1000-byte blocks, eight recovery blocks.
use super::*;

struct Set(PathBuf);

impl Set {
    fn new(label: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("mossdl-par2-{label}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        for entry in fs::read_dir(fixtures()).unwrap().flatten() {
            fs::copy(entry.path(), dir.join(entry.file_name())).unwrap();
        }
        Self(dir)
    }
    fn path(&self, name: &str) -> PathBuf {
        self.0.join(name)
    }
    fn damage(&self, name: &str, at: usize, len: usize) {
        let mut data = fs::read(self.path(name)).unwrap();
        data[at..at + len].iter_mut().for_each(|b| *b ^= 0xFF);
        fs::write(self.path(name), data).unwrap();
    }
    fn repair(&self) -> Par2Report {
        repair(&self.path("pack.zip.001"), &AtomicBool::new(false), |_| None).unwrap()
    }
    fn whole(&self, name: &str) -> bool {
        fs::read(self.path(name)).ok() == fs::read(fixtures().join(name)).ok()
    }
    /// Rewrites bytes inside every PAR2 packet and gives each packet a valid hash again.
    fn forge(&self, change: impl Fn(&mut [u8])) {
        for path in par2_files(&self.0).unwrap() {
            let mut data = fs::read(&path).unwrap();
            let mut at = 0;
            while at + 64 <= data.len() {
                let len = u64::from_le_bytes(data[at + 8..at + 16].try_into().unwrap()) as usize;
                change(&mut data[at + 32..at + len]);
                let sum = SliceHasher::checksum(&data[at + 32..at + len], (len - 32) as u64).md5;
                data[at + 16..at + 32].copy_from_slice(&sum);
                at += len;
            }
            fs::write(path, data).unwrap();
        }
    }
}

impl Drop for Set {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn fixtures() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../tests/fixtures/par2")
}

fn replace(data: &mut [u8], from: &[u8], to: &[u8]) {
    assert_eq!(from.len(), to.len());
    if let Some(at) = data.windows(from.len()).position(|w| w == from) {
        data[at..at + to.len()].copy_from_slice(to);
    }
}

#[test]
fn damaged_shortened_and_missing_volumes_are_restored() {
    let set = Set::new("restore");
    set.damage("pack.zip.001", 10, 5);
    let file = OpenOptions::new().write(true).open(set.path("pack.zip.002")).unwrap();
    file.set_len(6_500).unwrap();
    drop(file);
    let report = set.repair();
    assert_eq!((report.status, report.repaired_blocks), ("repaired", 2), "{report:?}");
    assert!(report.created_files.is_empty());
    assert!(set.whole("pack.zip.001") && set.whole("pack.zip.002"));

    let set = Set::new("missing");
    fs::remove_file(set.path("pack.zip.003")).unwrap();
    let report = set.repair();
    assert_eq!(report.status, "repaired", "{report:?}");
    assert_eq!(report.created_files, ["pack.zip.003"]);
    assert!(set.whole("pack.zip.003"));
    assert!(!set.path(".pack.zip.003.repairing").exists());
}

#[test]
fn eight_damaged_blocks_are_the_most_that_can_be_restored() {
    let set = Set::new("limit");
    set.damage("pack.zip.001", 0, 500);
    set.damage("pack.zip.002", 0, 7_000);
    assert_eq!(set.repair().status, "repaired");
    assert!(["001", "002", "003"].iter().all(|n| set.whole(&format!("pack.zip.{n}"))));

    set.damage("pack.zip.001", 0, 1_500);
    set.damage("pack.zip.002", 0, 7_000);
    let before = fs::read(set.path("pack.zip.002")).unwrap();
    let report = set.repair();
    assert_eq!(report.status, "unrepairable");
    assert!(report.reason.unwrap().contains("9 blocks"));
    assert_eq!(fs::read(set.path("pack.zip.002")).unwrap(), before);
}

#[test]
fn extra_bytes_at_the_end_are_removed() {
    let set = Set::new("long");
    OpenOptions::new().append(true).open(set.path("pack.zip.002")).unwrap().write_all(b"junk").unwrap();
    assert_eq!(set.repair().status, "repaired");
    assert!(set.whole("pack.zip.002"));
}

#[test]
fn nothing_happens_without_damage_or_without_par2() {
    let set = Set::new("intact");
    assert_eq!(set.repair().status, "intact");
    for path in par2_files(&set.0).unwrap() {
        fs::remove_file(path).unwrap();
    }
    assert_eq!(set.repair().status, "no_par2");
}

#[test]
fn a_set_cannot_reach_outside_its_folder() {
    let set = Set::new("escape");
    set.damage("pack.zip.001", 0, 5);
    set.forge(|packet| replace(packet, b"pack.zip.003", b"../evil.0003"));
    let report = set.repair();
    assert_eq!(report.status, "unusable");
    assert!(report.reason.unwrap().contains("unsafe file name"));
}

#[test]
fn files_that_are_not_volumes_of_this_archive_are_never_written() {
    let set = Set::new("other");
    fs::rename(set.path("pack.zip.003"), set.path("mydiary.docx")).unwrap();
    set.damage("mydiary.docx", 0, 5);
    set.damage("pack.zip.001", 0, 5);
    let before = fs::read(set.path("mydiary.docx")).unwrap();
    set.forge(|packet| replace(packet, b"pack.zip.003", b"mydiary.docx"));
    assert_eq!(set.repair().repaired_files, ["pack.zip.001"]);
    assert_eq!(fs::read(set.path("mydiary.docx")).unwrap(), before);
}

#[test]
fn wrong_recovery_data_changes_nothing() {
    let set = Set::new("forged");
    set.damage("pack.zip.001", 0, 5);
    let before = fs::read(set.path("pack.zip.001")).unwrap();
    set.forge(|packet| {
        if packet[16..].starts_with(b"PAR 2.0\0RecvSlic") {
            packet[40] ^= 1;
        }
    });
    assert_eq!(set.repair().status, "unrepairable");
    assert_eq!(fs::read(set.path("pack.zip.001")).unwrap(), before);
}

#[test]
fn hostile_headers_end_quickly() {
    let set = Set::new("hostile");
    set.damage("pack.zip.001", 0, 5);
    // A block size of 2^62 bytes, then a packet length that would seek backwards for ever.
    set.forge(|packet| {
        if packet[16..].starts_with(b"PAR 2.0\0Main") {
            packet[32..40].copy_from_slice(&(1u64 << 62).to_le_bytes());
        }
    });
    assert_eq!(set.repair().status, "unusable");
    for path in par2_files(&set.0).unwrap() {
        let mut data = b"PAR2\0PKT".to_vec();
        data.extend(u64::MAX.wrapping_sub(3).to_le_bytes());
        data.extend([0; 200]);
        fs::write(path, data).unwrap();
    }
    assert_eq!(set.repair().status, "unusable");
}

#[test]
fn volume_names_share_a_family() {
    for (name, base) in [
        ("Pack.part01.rar", Some("pack")), ("pack.rar", Some("pack")), ("pack.r00", Some("pack")),
        ("pack.z01", Some("pack")), ("movie.mkv.001", Some("movie.mkv")), ("pack.zip.001", Some("pack.zip")),
        ("setup.exe", None), ("notes.txt", None), ("rar", None),
    ] {
        assert_eq!(family(name).as_deref(), base, "{name}");
    }
}
