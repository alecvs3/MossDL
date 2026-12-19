//! Checksum algorithms the engine's providers actually hand us.
//!
//! A transfer always reports its SHA-256 so the engine has one stable identity
//! for the artifact, but providers verify with whatever they publish -- MD5 and
//! SHA-1 are still common on older hosts. Both digests come from a single pass
//! over the file: reading a finished download twice to hash it is the kind of
//! cost that shows up on large archives.

use crc32fast::Hasher as Crc32Hasher;
use md5::Md5;
use sha1::Sha1;
use sha2::{Digest, Sha256, Sha384, Sha512};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Algorithm {
    Sha256,
    Sha384,
    Sha512,
    Sha1,
    Md5,
    Crc32,
}

impl Algorithm {
    pub fn parse(name: &str) -> Option<Self> {
        match name.trim().to_ascii_lowercase().as_str() {
            "sha256" | "sha-256" => Some(Self::Sha256),
            "sha384" | "sha-384" => Some(Self::Sha384),
            "sha512" | "sha-512" => Some(Self::Sha512),
            "sha1" | "sha-1" => Some(Self::Sha1),
            "md5" => Some(Self::Md5),
            "crc32" | "crc-32" => Some(Self::Crc32),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Sha256 => "sha256",
            Self::Sha384 => "sha384",
            Self::Sha512 => "sha512",
            Self::Sha1 => "sha1",
            Self::Md5 => "md5",
            Self::Crc32 => "crc32",
        }
    }
}

/// Split an `algorithm:hex` checksum into its parts.
///
/// A bare hex digest is read as SHA-256, which is what the engine sent before
/// any algorithm was named.
pub fn split(checksum: &str) -> Result<(Algorithm, String), String> {
    let checksum = checksum.trim();
    match checksum.split_once(':') {
        None => Ok((Algorithm::Sha256, checksum.to_ascii_lowercase())),
        Some((name, digest)) => match Algorithm::parse(name) {
            Some(algorithm) => Ok((algorithm, digest.trim().to_ascii_lowercase())),
            None => Err(format!("unsupported checksum algorithm: {name}")),
        },
    }
}

enum Secondary {
    Sha384(Sha384),
    Sha512(Sha512),
    Sha1(Sha1),
    Md5(Md5),
    Crc32(Crc32Hasher),
}

/// Computes SHA-256 plus, when the expected checksum uses one, a second digest.
pub struct MultiHasher {
    sha256: Sha256,
    secondary: Option<Secondary>,
}

impl MultiHasher {
    pub fn new(expected: Option<Algorithm>) -> Self {
        Self {
            sha256: Sha256::new(),
            secondary: match expected {
                // SHA-256 is already being computed; asking for it twice would
                // just hash every byte a second time.
                None | Some(Algorithm::Sha256) => None,
                Some(Algorithm::Sha384) => Some(Secondary::Sha384(Sha384::new())),
                Some(Algorithm::Sha512) => Some(Secondary::Sha512(Sha512::new())),
                Some(Algorithm::Sha1) => Some(Secondary::Sha1(Sha1::new())),
                Some(Algorithm::Md5) => Some(Secondary::Md5(Md5::new())),
                Some(Algorithm::Crc32) => Some(Secondary::Crc32(Crc32Hasher::new())),
            },
        }
    }

    pub fn update(&mut self, data: &[u8]) {
        self.sha256.update(data);
        match self.secondary.as_mut() {
            Some(Secondary::Sha384(hasher)) => hasher.update(data),
            Some(Secondary::Sha512(hasher)) => hasher.update(data),
            Some(Secondary::Sha1(hasher)) => hasher.update(data),
            Some(Secondary::Md5(hasher)) => hasher.update(data),
            Some(Secondary::Crc32(hasher)) => hasher.update(data),
            None => {}
        }
    }

    /// Returns `(sha256, digest_for_the_expected_algorithm)`.
    pub fn finish(self) -> (String, String) {
        let sha256 = format!("{:x}", self.sha256.finalize());
        let secondary = match self.secondary {
            Some(Secondary::Sha384(hasher)) => format!("{:x}", hasher.finalize()),
            Some(Secondary::Sha512(hasher)) => format!("{:x}", hasher.finalize()),
            Some(Secondary::Sha1(hasher)) => format!("{:x}", hasher.finalize()),
            Some(Secondary::Md5(hasher)) => format!("{:x}", hasher.finalize()),
            Some(Secondary::Crc32(hasher)) => format!("{:08x}", hasher.finalize()),
            None => sha256.clone(),
        };
        (sha256, secondary)
    }
}

/// Whether `digest` satisfies `checksum`, where `digest` was produced by the
/// algorithm `checksum` names.
pub fn matches(checksum: Option<&str>, digest: &str) -> bool {
    match checksum {
        None => true,
        Some(value) => match split(value) {
            Ok((_, expected)) => digest.eq_ignore_ascii_case(&expected),
            Err(_) => false,
        },
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_bare_digest_is_read_as_sha256() {
        let (algorithm, digest) = split("ABC123").unwrap();
        assert_eq!(algorithm, Algorithm::Sha256);
        assert_eq!(digest, "abc123");
    }

    #[test]
    fn named_algorithms_are_split_off() {
        assert_eq!(split("md5:d41d8c").unwrap(), (Algorithm::Md5, "d41d8c".to_string()));
        assert_eq!(split("sha-1:da39a3").unwrap(), (Algorithm::Sha1, "da39a3".to_string()));
        assert_eq!(split("sha384:abcd").unwrap(), (Algorithm::Sha384, "abcd".to_string()));
        assert_eq!(split("sha-512:ef01").unwrap(), (Algorithm::Sha512, "ef01".to_string()));
        assert_eq!(split("crc32:0d4a1185").unwrap(), (Algorithm::Crc32, "0d4a1185".to_string()));
    }

    #[test]
    fn unknown_algorithms_are_refused() {
        assert!(split("blake99:deadbeef").is_err());
    }

    #[test]
    fn crc32_sha384_sha512_known_vectors() {
        let mut h_crc = MultiHasher::new(Some(Algorithm::Crc32));
        h_crc.update(b"hello world");
        let (_, crc) = h_crc.finish();
        assert_eq!(crc, "0d4a1185");

        let mut h_384 = MultiHasher::new(Some(Algorithm::Sha384));
        h_384.update(b"hello world");
        let (_, s384) = h_384.finish();
        assert_eq!(
            s384,
            "fdbd8e75a67f29f701a4e040385e2e23986303ea10239211af907fcbb83578b3e417cb71ce646efd0819dd8c088de1bd"
        );

        let mut h_512 = MultiHasher::new(Some(Algorithm::Sha512));
        h_512.update(b"hello world");
        let (_, s512) = h_512.finish();
        assert_eq!(
            s512,
            "309ecc489c12d6eb4cc40f50c902f2b4d0ed77ee511a7c7a9bcd3ca86d4cd86f989dd35bc5ff499670da34255b45b0cfd830e81f605dcf7dc5542e93ae9cd76f"
        );
    }

    #[test]
    fn both_digests_come_from_one_pass() {
        let mut hasher = MultiHasher::new(Some(Algorithm::Md5));
        hasher.update(b"hello ");
        hasher.update(b"world");
        let (sha256, md5) = hasher.finish();
        assert_eq!(sha256, "b94d27b9934d3e08a52e52d7da7dabfac484efe37a5380ee9088f7ace2efcde9");
        assert_eq!(md5, "5eb63bbbe01eeed093cb22bb8f5acdc3");
    }

    #[test]
    fn sha256_is_not_hashed_twice() {
        let mut hasher = MultiHasher::new(Some(Algorithm::Sha256));
        hasher.update(b"hello world");
        let (sha256, expected) = hasher.finish();
        assert_eq!(sha256, expected);
    }

    #[test]
    fn matching_is_case_insensitive_and_algorithm_aware() {
        assert!(matches(None, "anything"));
        assert!(matches(Some("md5:5EB63BBBE01EEED093CB22BB8F5ACDC3"), "5eb63bbbe01eeed093cb22bb8f5acdc3"));
        assert!(!matches(Some("md5:0000"), "5eb63bbbe01eeed093cb22bb8f5acdc3"));
        assert!(matches(Some("crc32:0D4A1185"), "0d4a1185"));
        assert!(!matches(Some("blake99:0000"), "0000"), "an unknown algorithm never matches");
    }
}
