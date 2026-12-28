//! Pure-Rust archive decompression codecs (MIT-derived from `rarchive` v0.1.2,
//! upgraded with cancellation, Windows long paths, full 7z/RAR/ZIP metadata, and
//! parallel RAR 5 BMI2 dispatch).

pub(crate) mod bits;
pub(crate) mod blake2sp;
pub(crate) mod crypto;
pub(crate) mod filter;
pub(crate) mod huffman;
pub(crate) mod lzma;
pub(crate) mod rar4;
pub(crate) mod sevenz;
pub(crate) mod unpack5;
pub(crate) mod zip;
pub(crate) mod zipcrypt;
