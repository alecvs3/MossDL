//! Consolidated integration test binary for Wave 1/2 parity and Wave 3 RPC tests.
//! Keeping these modules in one integration binary avoids linking 3 separate rusqlite/reqwest binaries.

#[path = "wave/wave1_parity.rs"]
mod wave1_parity;

#[path = "wave/wave2_parity.rs"]
mod wave2_parity;

#[path = "wave/wave3_rpc.rs"]
mod wave3_rpc;
