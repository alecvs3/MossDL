//! Wave 1 pure stateless utilities ported 1-to-1 from Python (`engine/`),
//! verified by cross-language differential parity tests.
//!
//! Modules covered in this batch:
//! - `url_cleanup`: `engine/url_cleanup.py` (`strip_tracking_params`)
//! - `content_disposition`: `engine/content_disposition.py` (`filename_from_disposition`)
//! - `file_sniff`: `engine/file_sniff.py` (`suffix_from_head`)
//! - `download_key`: `engine/download_key.py` (`download_key`)
//! - `failure_reasons`: `engine/failure_reasons.py` (`failure_reason` from `engine/failure_reasons.json`)
//! - `host_refusal`: `engine/host_refusal.py` (`refusal`)
//! - `protocols`: `engine/protocols.py` (`resolve_protocol`)

pub mod content_disposition;
pub mod download_key;
pub mod failure_reasons;
pub mod file_sniff;
pub mod host_refusal;
pub mod protocols;
pub mod url_cleanup;
