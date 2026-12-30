//! Queue hours follow the user's clock. macOS and Linux read it through SQLite.
#![cfg(windows)]
use super::db_actor::DbActor;
use super::torture_tests::temp_control_plane;
use windows_sys::Win32::Foundation::SYSTEMTIME;
use windows_sys::Win32::System::SystemInformation::GetLocalTime;

fn windows_hour() -> u8 {
    let mut now: SYSTEMTIME = unsafe { std::mem::zeroed() };
    unsafe { GetLocalTime(&mut now) };
    now.wHour as u8
}

#[test]
fn sqlite_knows_the_local_hour() {
    let (cp, dir) = temp_control_plane("clock");
    let actor = DbActor::spawn(&dir.join("downloads.sqlite3"), cp.store().unwrap().unwrap(), None).unwrap();
    // The hour may change between two readings.
    assert!([windows_hour(), actor.local_hour(), windows_hour()].windows(2).any(|pair| pair[0] == pair[1]));
    actor.shutdown();
    drop((actor, cp));
    let _ = std::fs::remove_dir_all(&dir);
}
