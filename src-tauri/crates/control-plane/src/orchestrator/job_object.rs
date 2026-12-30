//! OS-level child process containment (`ORCH-G5c`).
//!
//! Because Tauri release builds compile with `panic = "abort"`, `Drop` does not
//! unwind on a panic. Attaching spawned helper processes (`transfer-core`,
//! `archive-worker`) to a Windows Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`
//! guarantees the OS kernel terminates the entire child process tree on any exit
//! or abort — leaving zero orphan PIDs.

use std::process::Child;

#[cfg(windows)]
pub struct ChildContainment {
    job: windows_sys::Win32::Foundation::HANDLE,
}

#[cfg(windows)]
unsafe impl Send for ChildContainment {}
#[cfg(windows)]
unsafe impl Sync for ChildContainment {}

#[cfg(windows)]
impl ChildContainment {
    pub fn attach(child: &Child) -> Option<Self> {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Foundation::CloseHandle;
        use windows_sys::Win32::System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
            SetInformationJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        };

        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            if job.is_null() {
                return None;
            }
            let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
            info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
            let ok_set = SetInformationJobObject(
                job,
                JobObjectExtendedLimitInformation,
                (&info as *const JOBOBJECT_EXTENDED_LIMIT_INFORMATION).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            );
            if ok_set == 0 {
                CloseHandle(job);
                return None;
            }
            let proc_handle = child.as_raw_handle() as windows_sys::Win32::Foundation::HANDLE;
            let ok_assign = AssignProcessToJobObject(job, proc_handle);
            if ok_assign == 0 {
                // Process may already belong to an outer job without nested-job rights;
                // close handle cleanly and fall back to normal child drop.
                CloseHandle(job);
                return None;
            }
            Some(Self { job })
        }
    }
}

#[cfg(windows)]
impl Drop for ChildContainment {
    fn drop(&mut self) {
        if !self.job.is_null() {
            unsafe {
                windows_sys::Win32::Foundation::CloseHandle(self.job);
            }
            self.job = std::ptr::null_mut();
        }
    }
}

#[cfg(not(windows))]
pub struct ChildContainment;

#[cfg(not(windows))]
impl ChildContainment {
    pub fn attach(_child: &Child) -> Option<Self> {
        Some(Self)
    }
}
