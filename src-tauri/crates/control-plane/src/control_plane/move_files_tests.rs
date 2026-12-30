use super::*;

struct Place(PathBuf);

impl Place {
    fn new(name: &str) -> Self {
        let dir = std::env::temp_dir().join(format!("mossdl-move-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("a")).unwrap();
        fs::create_dir_all(dir.join("b")).unwrap();
        Self(dir)
    }

    fn a(&self, name: &str) -> PathBuf {
        self.0.join("a").join(name)
    }

    fn b(&self, name: &str) -> PathBuf {
        self.0.join("b").join(name)
    }

    fn names(&self, folder: &str) -> Vec<String> {
        let mut names: Vec<_> = fs::read_dir(self.0.join(folder)).unwrap().map(|e| e.unwrap().file_name().into_string().unwrap()).collect();
        names.sort();
        names
    }

    /// A part of 12 MB of which two pieces are saved, with its journal.
    fn part(&self, copied: bool) -> Move {
        let data: Vec<u8> = (0..12_000_000_u32).map(|i| (i % 251) as u8).collect();
        fs::write(self.a("x.bin.part"), data).unwrap();
        let made = self.a("x.bin.part").metadata().unwrap().created().unwrap().duration_since(UNIX_EPOCH).unwrap().as_nanos() as u64;
        let journal = json!({ "schema": 1, "size": 12_000_000, "identity": "v", "created_ns": made, "ranges": [[0, 5_000_000], [9_000_000, 9_100_000]] });
        fs::write(self.a("x.bin.part.ranges.json"), journal.to_string()).unwrap();
        let folder = |name: &str| self.0.join(name).to_string_lossy().into_owned();
        Move { from: folder("a"), to: folder("b"), names: vec!["x.bin.part".into(), "x.bin.part.ranges.json".into()], mark: "t".into(), copied, ..Move::default() }
    }

    /// The journal fits the part beside it, so the downloader goes on with it.
    fn fits(&self) {
        let journal: Value = serde_json::from_slice(&fs::read(self.b("x.bin.part.ranges.json")).unwrap()).unwrap();
        let made = self.b("x.bin.part").metadata().unwrap().created().unwrap().duration_since(UNIX_EPOCH).unwrap().as_nanos() as u64;
        assert_eq!(journal["created_ns"], made);
        assert_eq!(journal["ranges"], json!([[0, 5_000_000], [9_000_000, 9_100_000]]));
    }
}

impl Drop for Place {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn only_the_saved_pieces_are_copied_and_the_download_can_go_on() {
    let place = Place::new("copy");
    let moving = place.part(true);
    let journal = place.a("x.bin.part.ranges.json").metadata().unwrap().len();
    assert_eq!(moving.bytes(), Ok(5_100_000 + journal));
    let mut last = 0;
    moving.copy(&mut |done| { last = done; true }).unwrap();
    assert_eq!(last, 5_100_000 + journal);
    assert_eq!(place.names("a").len(), 2, "the old files stay until the new ones are in place");
    assert_eq!(moving.settle(), Ok(true));
    assert_eq!(moving.settle(), Ok(true), "it can be repeated");
    assert!(moving.remove_old().is_empty());
    assert_eq!((place.names("a").len(), place.names("b")), (0, moving.names.clone()));
    let copy = fs::read(place.b("x.bin.part")).unwrap();
    assert_eq!(copy.len(), 12_000_000);
    assert!(copy[..5_000_000].iter().enumerate().all(|(i, byte)| *byte == (i % 251) as u8));
    assert!((9_000_000..9_100_000).all(|i| copy[i] == (i % 251) as u8));
    assert!(copy[6_000_000..8_000_000].iter().all(|byte| *byte == 0), "what is not saved is not copied");
    place.fits();
}

#[test]
fn on_one_drive_the_files_are_renamed() {
    let place = Place::new("rename");
    let moving = place.part(false);
    assert_eq!(moving.settle(), Ok(true));
    assert_eq!((place.names("a").len(), place.names("b")), (0, moving.names.clone()));
    place.fits();
}

#[test]
fn nothing_changes_when_a_name_is_taken_or_the_copy_is_stopped() {
    let place = Place::new("taken");
    for copied in [true, false] {
        let moving = place.part(copied);
        if copied {
            let mut calls = 0;
            assert_eq!(moving.copy(&mut |_| { calls += 1; calls < 2 }), Err(Stopped::Canceled));
            moving.copy(&mut |_| true).unwrap();
        }
        fs::write(place.b("x.bin.part.ranges.json"), "theirs").unwrap();
        assert!(moving.settle().unwrap_err().contains("already exists"));
        assert!(moving.remove_old().is_empty() && moving.old_complete());
        assert!(moving.remove_copies().is_empty());
        assert_eq!(place.names("b"), ["x.bin.part.ranges.json"]);
        assert_eq!(fs::read(place.b("x.bin.part.ranges.json")).unwrap(), b"theirs");
        fs::remove_file(place.b("x.bin.part.ranges.json")).unwrap();
    }
}

#[test]
fn a_crash_between_two_files_is_made_good() {
    let place = Place::new("crash");
    let moving = place.part(true);
    moving.copy(&mut |_| true).unwrap();
    fs::rename(moving.copy_of(0), place.b("x.bin.part")).unwrap();
    assert_eq!(moving.settle(), Ok(true));
    assert!(moving.remove_old().is_empty());
    assert_eq!((place.names("a").len(), place.names("b")), (0, moving.names.clone()));
    place.fits();
}

#[cfg(windows)]
#[test]
fn a_finished_file_keeps_its_origin_and_its_date() {
    let place = Place::new("origin");
    fs::write(place.a("x.bin"), b"done").unwrap();
    fs::write(format!("{}:Zone.Identifier", place.a("x.bin").display()), b"[ZoneTransfer]\r\nZoneId=3").unwrap();
    let date = place.a("x.bin").metadata().unwrap().modified().unwrap();
    let moving = Move { names: vec!["x.bin".into()], ..place.part(true) };
    moving.copy(&mut |_| true).unwrap();
    assert_eq!(moving.settle(), Ok(true));
    assert_eq!(fs::read(place.b("x.bin")).unwrap(), b"done");
    assert_eq!(fs::read(format!("{}:Zone.Identifier", place.b("x.bin").display())).unwrap(), b"[ZoneTransfer]\r\nZoneId=3");
    assert_eq!(place.b("x.bin").metadata().unwrap().modified().unwrap(), date);
}
