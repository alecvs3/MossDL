//! Native Rust CAPTCHA & challenge solver crate for MossDL.
//!
//! Provides:
//! - `ocr`: Pure-Rust math CAPTCHA evaluator, `image`-based `[1, 1, 64, W]` grayscale
//!   preprocessing, CTC greedy decoding, and optional `ort` ONNX inference (`--features onnx`).
//! - `router`: Priority cascade router (`LocalMath/OCR` -> `StealthCdpClearcote` ->
//!   `ThirdPartyApi/FlareSolverr` -> `InteractiveUiPrompt`) with structured zero-silent-bail
//!   decision telemetry and `SolverStep` progress reporting.
//! - `api_solvers`: Typed request/response builders for 2Captcha, AntiCaptcha,
//!   CapSolver, and FlareSolverr.

pub mod api_solvers;
pub mod ocr;
pub mod router;

pub use api_solvers::{
    post_json_request, AntiCaptchaClient, ApiPollResult, ApiTaskRequest, CapSolverClient,
    FlareSolverrClient, FlareSolverrSolution, TwoCaptchaClient,
};
pub use ocr::{
    ctc_argmax_decode, ctc_greedy_decode, default_charset, preprocess_base64_image,
    preprocess_image_bytes, solve_math_captcha, OcrEngine, PreprocessedTensor,
};
pub use router::{
    CandidateDecision, CaptchaChallenge, CaptchaRouter, CaptchaType, ClearcoteCdpBackend,
    LocalMathOcrBackend, RouteOutcome, SolverBackend, SolverSolution, SolverStep, SolverTier,
};
