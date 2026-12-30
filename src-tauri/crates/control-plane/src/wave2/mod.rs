//! Wave 2 pure policy engines ported 1-to-1 from Python (`engine/`),
//! verified by cross-language differential parity tests.
//!
//! Modules covered in this batch:
//! - `lifecycle`: `engine/lifecycle.py` (task lifecycle stage machine)
//! - `challenge_lifecycle`: `engine/challenge_lifecycle.py` (CAPTCHA challenge state machine)
//! - `challenge_routing`: `engine/challenge_routing.py` (solver contract routing)
//! - `multipart_gate`: `engine/multipart_gate.py` (multi-part sibling & payload gates)
//! - `capture`: `engine/capture.py` (URL redaction, normalization, ranking, noise)
//! - `reliability`: `engine/reliability.py` (transport signal classification & retry policy)

pub mod capture;
pub mod challenge_lifecycle;
pub mod challenge_routing;
pub mod lifecycle;
pub mod multipart_gate;
pub mod reliability;
