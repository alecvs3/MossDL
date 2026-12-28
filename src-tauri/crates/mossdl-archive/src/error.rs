//! Structured error types for `mossdl-archive`.

use std::fmt;

#[derive(Debug)]
pub enum Error {
    Io(std::io::Error),
    /// Not a supported RAR, 7z, or ZIP archive.
    NotArchive,
    /// Legacy RAR 1.3 / 1.4 (`RE~^`): requires external fallback.
    OldFormat,
    /// Valid archive using a feature not implemented in pure Rust (e.g. custom RarVM, >4 GiB dict).
    Unsupported(&'static str),
    /// A required volume of a multi-volume set is missing.
    MissingVolume(String),
    /// Damaged or hostile archive data.
    Corrupt(&'static str),
    /// Archive or member is encrypted and no password was supplied.
    NeedPassword,
    /// Supplied password is wrong.
    BadPassword,
    /// Decoded member failed CRC32 or BLAKE2sp verification.
    BadChecksum(String),
    /// Operation was canceled via the caller's cancellation token.
    Canceled,
}

pub type Result<T> = std::result::Result<T, Error>;

impl From<std::io::Error> for Error {
    fn from(e: std::io::Error) -> Self {
        if e.kind() == std::io::ErrorKind::UnexpectedEof {
            Error::Corrupt("unexpected end of data")
        } else {
            Error::Io(e)
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Error::Io(e) => write!(f, "{e}"),
            Error::NotArchive => f.write_str("not a RAR, 7z, or ZIP archive"),
            Error::OldFormat => f.write_str("RAR 1.3 / 1.4 archives are not supported"),
            Error::Unsupported(what) => write!(f, "not supported yet: {what}"),
            Error::MissingVolume(name) => write!(f, "a part of this archive is missing; {name} is incomplete"),
            Error::Corrupt(what) => write!(f, "damaged archive: {what}"),
            Error::NeedPassword => f.write_str("a password is needed"),
            Error::BadPassword => f.write_str("wrong password"),
            Error::BadChecksum(name) => write!(f, "checksum mismatch: {name}"),
            Error::Canceled => f.write_str("archive job canceled"),
        }
    }
}

impl std::error::Error for Error {}
