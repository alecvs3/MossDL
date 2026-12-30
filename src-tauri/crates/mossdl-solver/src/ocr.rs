//! Pure-Rust math CAPTCHA evaluator, image preprocessing pipeline (`[1, 1, 64, W]`),
//! CTC greedy decoder, and optional `ort` ONNX Runtime inference (`--features onnx`).

use std::path::{Path, PathBuf};
use std::sync::OnceLock;

use base64::Engine as _;
use image::imageops::FilterType;
use regex::Regex;

pub const OCR_TARGET_HEIGHT: u32 = 64;
pub const OCR_MIN_WIDTH: u32 = 32;

/// Evaluate simple arithmetic CAPTCHA prompts matching `engine/ddddocr_solver.py`:
/// `(\d+)\s*([+\-*/xX]|plus|minus|times)\s*(\d+)` (case-insensitive).
pub fn solve_math_captcha(text: &str) -> Option<i64> {
    if text.trim().is_empty() {
        return None;
    }
    static MATH_RE: OnceLock<Regex> = OnceLock::new();
    let re = MATH_RE.get_or_init(|| {
        Regex::new(r"(?i)(\d+)\s*([+\-*/xX]|plus|minus|times)\s*(\d+)")
            .expect("valid math captcha regex")
    });
    let caps = re.captures(text)?;
    let a: i64 = caps.get(1)?.as_str().parse().ok()?;
    let op = caps.get(2)?.as_str().to_ascii_lowercase();
    let b: i64 = caps.get(3)?.as_str().parse().ok()?;
    match op.as_str() {
        "+" | "plus" => a.checked_add(b),
        "-" | "minus" => a.checked_sub(b),
        "*" | "x" | "times" => a.checked_mul(b),
        "/" => {
            if b == 0 {
                None
            } else {
                Some(a / b)
            }
        }
        _ => None,
    }
}

/// Preprocessed grayscale NCHW `[1, 1, 64, W]` f32 tensor normalized to `[0.0, 1.0]`.
#[derive(Debug, Clone)]
pub struct PreprocessedTensor {
    pub height: usize,
    pub width: usize,
    pub data: Vec<f32>,
}

impl PreprocessedTensor {
    pub fn shape(&self) -> [usize; 4] {
        [1, 1, self.height, self.width]
    }
}

/// Decode raw image bytes (PNG/JPEG/GIF/WebP/BMP), bilinearly resize to
/// `H = 64, W = max(round(w * 64 / h), 32)`, convert to 8-bit grayscale,
/// and normalize to `f32 / 255.0` in row-major `[1, 1, 64, W]` layout.
pub fn preprocess_image_bytes(bytes: &[u8]) -> Result<PreprocessedTensor, String> {
    let img = image::load_from_memory(bytes)
        .map_err(|e| format!("Failed to decode CAPTCHA image: {e}"))?;
    let (w, h) = (img.width(), img.height().max(1));
    let target_w = ((w as f64 * (OCR_TARGET_HEIGHT as f64) / (h as f64)).round() as u32)
        .max(OCR_MIN_WIDTH);
    let resized = img.resize_exact(target_w, OCR_TARGET_HEIGHT, FilterType::Triangle);
    let gray = resized.to_luma8();
    let data: Vec<f32> = gray.as_raw().iter().map(|&px| (px as f32) / 255.0).collect();

    Ok(PreprocessedTensor {
        height: OCR_TARGET_HEIGHT as usize,
        width: target_w as usize,
        data,
    })
}

/// Decode a base64 string or `data:image/...;base64,...` URI and preprocess it.
pub fn preprocess_base64_image(data_uri_or_b64: &str) -> Result<PreprocessedTensor, String> {
    let raw_b64 = data_uri_or_b64
        .split_once(',')
        .map(|(_, b)| b)
        .unwrap_or(data_uri_or_b64)
        .trim();
    let bytes = base64::engine::general_purpose::STANDARD
        .decode(raw_b64)
        .map_err(|e| format!("Invalid base64 CAPTCHA image: {e}"))?;
    preprocess_image_bytes(&bytes)
}

/// Standard CTC greedy decoder: deduplicates consecutive identical indices and skips blank (`0`).
pub fn ctc_greedy_decode(indices: &[usize], charset: &[String]) -> String {
    let mut out = String::new();
    let mut last_idx: Option<usize> = None;
    for &idx in indices {
        if Some(idx) != last_idx && idx != 0 {
            if let Some(ch) = charset.get(idx) {
                out.push_str(ch);
            }
        }
        last_idx = Some(idx);
    }
    out.trim().to_owned()
}

/// Compute per-timestep argmax over flattened `[seq_len, num_classes]` logits and CTC-decode.
pub fn ctc_argmax_decode(
    logits: &[f32],
    seq_len: usize,
    num_classes: usize,
    charset: &[String],
) -> String {
    if seq_len == 0 || num_classes == 0 || logits.len() < seq_len * num_classes {
        return String::new();
    }
    let mut indices = Vec::with_capacity(seq_len);
    for t in 0..seq_len {
        let row = &logits[t * num_classes..(t + 1) * num_classes];
        let mut best_idx = 0usize;
        let mut best_val = f32::NEG_INFINITY;
        for (c, &val) in row.iter().enumerate() {
            if val > best_val {
                best_val = val;
                best_idx = c;
            }
        }
        indices.push(best_idx);
    }
    ctc_greedy_decode(&indices, charset)
}

/// Default alphanumeric charset matching `engine/ddddocr_solver.py` fallback (`""`, `0-9`, `A-Z`, `a-z`).
pub fn default_charset() -> Vec<String> {
    let mut cs = Vec::with_capacity(63);
    cs.push(String::new()); // blank = 0
    for c in '0'..='9' {
        cs.push(c.to_string());
    }
    for c in 'A'..='Z' {
        cs.push(c.to_string());
    }
    for c in 'a'..='z' {
        cs.push(c.to_string());
    }
    cs
}

/// Offline OCR engine with optional `ort` ONNX Runtime inference (`--features onnx`).
pub struct OcrEngine {
    model_path: Option<PathBuf>,
    charset: Vec<String>,
    #[cfg(feature = "onnx")]
    session: Option<ort::session::Session>,
}

impl OcrEngine {
    pub fn new(model_path: Option<PathBuf>, charset: Option<Vec<String>>) -> Self {
        Self {
            model_path,
            charset: charset.unwrap_or_else(default_charset),
            #[cfg(feature = "onnx")]
            session: None,
        }
    }

    pub fn model_path(&self) -> Option<&Path> {
        self.model_path.as_deref()
    }

    pub fn is_model_available(&self) -> bool {
        self.model_path.as_ref().is_some_and(|p| p.is_file())
    }

    pub fn charset(&self) -> &[String] {
        &self.charset
    }

    /// Run ONNX inference over raw image bytes when compiled with `--features onnx`.
    #[cfg(feature = "onnx")]
    pub fn recognize_image(&mut self, image_bytes: &[u8]) -> Result<String, String> {
        use ort::value::Tensor;

        if self.session.is_none() {
            let path = self
                .model_path
                .as_ref()
                .ok_or_else(|| "ONNX model path not configured".to_owned())?;
            let sess = ort::session::Session::builder()
                .map_err(|e| format!("ort builder error: {e}"))?
                .with_intra_threads(2)
                .map_err(|e| format!("ort thread config error: {e}"))?
                .commit_from_file(path)
                .map_err(|e| format!("Failed to load ONNX model {}: {e}", path.display()))?;
            self.session = Some(sess);
        }

        let tensor = preprocess_image_bytes(image_bytes)?;
        let shape = tensor.shape();
        let input = Tensor::from_array((shape, tensor.data.into_boxed_slice()))
            .map_err(|e| format!("Failed to build ort input tensor: {e}"))?;

        let sess = self.session.as_mut().expect("session initialized");
        let outputs = sess
            .run(ort::inputs![input])
            .map_err(|e| format!("ONNX inference failed: {e}"))?;
        let (out_shape, out_data) = outputs[0]
            .try_extract_tensor::<f32>()
            .map_err(|e| format!("Failed to extract ONNX output tensor: {e}"))?;

        let dims: Vec<usize> = out_shape.iter().map(|&d| d as usize).collect();
        let (seq_len, num_classes) = match dims.as_slice() {
            [t, 1, c] => (*t, *c),
            [1, t, c] => (*t, *c),
            [t, c] => (*t, *c),
            _ => return Err(format!("Unsupported ONNX output tensor shape: {dims:?}")),
        };
        Ok(ctc_argmax_decode(out_data, seq_len, num_classes, &self.charset))
    }

    /// Fallback when compiled without `--features onnx`: validates preprocessing and
    /// returns an explicit diagnostic reason (never fails silently).
    #[cfg(not(feature = "onnx"))]
    pub fn recognize_image(&mut self, image_bytes: &[u8]) -> Result<String, String> {
        let _tensor = preprocess_image_bytes(image_bytes)?;
        Err("ONNX OCR inference requires building mossdl-solver with `--features onnx`".to_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use image::{ImageFormat, RgbImage};
    use std::io::Cursor;

    fn make_png(width: u32, height: u32, luma: u8) -> Vec<u8> {
        let img = RgbImage::from_fn(width, height, |_, _| image::Rgb([luma, luma, luma]));
        let mut buf = Cursor::new(Vec::new());
        img.write_to(&mut buf, ImageFormat::Png).unwrap();
        buf.into_inner()
    }

    #[test]
    fn math_captcha_evaluates_all_operators() {
        assert_eq!(solve_math_captcha("What is 12 + 7?"), Some(19));
        assert_eq!(solve_math_captcha("25 - 9 ="), Some(16));
        assert_eq!(solve_math_captcha("6 * 7"), Some(42));
        assert_eq!(solve_math_captcha("8 x 9"), Some(72));
        assert_eq!(solve_math_captcha("4 X 5"), Some(20));
        assert_eq!(solve_math_captcha("15 plus 3"), Some(18));
        assert_eq!(solve_math_captcha("20 MINUS 6"), Some(14));
        assert_eq!(solve_math_captcha("7 Times 8"), Some(56));
        assert_eq!(solve_math_captcha("21 / 4"), Some(5));
        assert_eq!(solve_math_captcha("10 / 0"), None);
        assert_eq!(solve_math_captcha("no numbers here"), None);
    }

    #[test]
    fn image_preprocessing_enforces_height_64_and_min_width_32() {
        // 160x40 -> scale = 64/40 = 1.6 -> width = round(256) = 256
        let wide = make_png(160, 40, 255);
        let t_wide = preprocess_image_bytes(&wide).unwrap();
        assert_eq!(t_wide.shape(), [1, 1, 64, 256]);
        assert_eq!(t_wide.data.len(), 64 * 256);
        assert!((t_wide.data[0] - 1.0).abs() < 1e-5);

        // 10x100 -> scaled width = round(6.4) = 6 -> clamped to 32
        let narrow = make_png(10, 100, 0);
        let t_narrow = preprocess_image_bytes(&narrow).unwrap();
        assert_eq!(t_narrow.shape(), [1, 1, 64, 32]);
        assert_eq!(t_narrow.data.len(), 64 * 32);
        assert!((t_narrow.data[0] - 0.0).abs() < 1e-5);

        let b64 = format!(
            "data:image/png;base64,{}",
            base64::engine::general_purpose::STANDARD.encode(&wide)
        );
        let t_b64 = preprocess_base64_image(&b64).unwrap();
        assert_eq!(t_b64.shape(), [1, 1, 64, 256]);
    }

    #[test]
    fn ctc_greedy_and_argmax_decode() {
        let cs = default_charset();
        // indices: [0(blank), 1('0'), 1('0'), 0(blank), 1('0'), 11('A'), 11('A'), 37('a')]
        let decoded = ctc_greedy_decode(&[0, 1, 1, 0, 1, 11, 11, 37], &cs);
        assert_eq!(decoded, "00Aa");

        // 3 timesteps, 4 classes: blank=0, '0'=1, '1'=2, '2'=3
        let logits = [
            0.1, 0.9, 0.0, 0.0, // '0'
            0.2, 0.8, 0.1, 0.0, // '0' (dedup)
            0.0, 0.1, 0.95, 0.2, // '1'
        ];
        assert_eq!(ctc_argmax_decode(&logits, 3, 4, &cs), "01");
    }
}
