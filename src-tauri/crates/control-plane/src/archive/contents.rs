//! Reads the file list out of an archive's own headers, given only small pieces of the archive.
//! Follows `engine/archive_headers.py`; each read of a remote archive is one web request.

use super::ask;
use crate::control_plane::move_files::allow_holes;
use serde_json::{json, Value};
use std::fs::{self, File};
use std::io::{Seek, SeekFrom, Write};
use std::path::Path;

pub(super) const RAR4: &[u8] = b"Rar!\x1a\x07\x00";
pub(super) const RAR5: &[u8] = b"Rar!\x1a\x07\x01\x00";
pub(super) const SEVEN_ZIP: &[u8] = b"7z\xbc\xaf\x27\x1c";
pub(super) const WINDOW: u64 = 64 * 1024;
const ZIP_TAIL: u64 = 512 * 1024;
/// The packed file list sits just before the end; long lists need the second try.
const TAILS_7Z: [u64; 2] = [256 * 1024, 8 * 1024 * 1024];

/// Why nothing can be shown: a code the window turns into a sentence, and a detail for the log.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Trouble {
    pub code: &'static str,
    pub detail: String,
}

pub(super) fn trouble(code: &'static str, detail: impl Into<String>) -> Trouble {
    Trouble { code, detail: detail.into() }
}

/// The reads allowed for one preview are used up.
pub(super) const TOO_SLOW: &str = "too_slow";

pub(super) trait Source {
    fn size(&self) -> u64;
    fn read_at(&self, offset: u64, length: u64) -> Result<Vec<u8>, Trouble>;
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) struct Entry {
    pub path: String,
    pub size: u64,
    pub encrypted: bool,
    pub directory: bool,
}

fn entry(path: &str, size: u64, encrypted: bool, directory: bool) -> Entry {
    Entry { path: path.replace('\\', "/"), size, encrypted, directory }
}

/// The worker's list, in the same shape.
pub(super) fn entries_of(listed: &Value) -> Vec<Entry> {
    listed["entries"].as_array().into_iter().flatten()
        .map(|e| entry(e["path"].as_str().unwrap_or_default(), e["size"].as_u64().unwrap_or(0), e["encrypted"] == true, e["directory"] == true))
        .collect()
}

fn le(data: &[u8], at: usize, bytes: usize) -> Option<u64> {
    Some(data.get(at..at.checked_add(bytes)?)?.iter().rev().fold(0, |value, byte| value << 8 | u64::from(*byte)))
}

/// One file of a ZIP, with what is needed to fetch it alone.
#[derive(Debug, Clone)]
pub(super) struct ZipMember {
    pub entry: Entry,
    /// Its line in the ZIP's own list, unchanged.
    pub record: Vec<u8>,
    pub packed: u64,
    pub offset: u64,
}

pub(super) fn zip_members(last: &dyn Source) -> Result<Vec<ZipMember>, Trouble> {
    let start = last.size().saturating_sub(ZIP_TAIL);
    let tail = last.read_at(start, last.size() - start)?;
    let bad = |why: &str| trouble("unreadable", format!("zip list not readable: {why}"));
    // The end record is 22 bytes plus a comment of up to 64 KiB.
    let from = tail.len().saturating_sub(22 + 65535);
    let end = (from..=tail.len().saturating_sub(22)).rev()
        .find(|&at| tail[at..].starts_with(b"PK\x05\x06") && le(&tail, at + 20, 2).is_some_and(|comment| at + 22 + comment as usize <= tail.len()))
        .ok_or_else(|| bad("no end record"))?;
    let mut length = le(&tail, end + 12, 4).unwrap_or(0);
    let mut list_end = end;
    if end >= 20 && tail[end - 20..].starts_with(b"PK\x06\x07") {
        // ZIP64: the bigger end record sits right before its locator.
        let big = tail[..end - 20].windows(4).rposition(|w| w == b"PK\x06\x06").ok_or_else(|| bad("no zip64 record"))?;
        length = le(&tail, big + 40, 8).ok_or_else(|| bad("zip64 record cut off"))?;
        list_end = big;
    }
    let list_start = (start + list_end as u64).checked_sub(length).ok_or_else(|| bad("the list is in another part"))?;
    let list = match list_start.checked_sub(start) {
        Some(at) => tail[at as usize..list_end].to_vec(),
        None => last.read_at(list_start, length)?,
    };
    let (mut members, mut at) = (Vec::new(), 0);
    while at < list.len() {
        let member = zip_member(&list[at..]).ok_or_else(|| bad("damaged entry"))?;
        at += member.record.len();
        members.push(member);
    }
    Ok(members)
}

fn zip_member(data: &[u8]) -> Option<ZipMember> {
    if !data.starts_with(b"PK\x01\x02") {
        return None;
    }
    let flags = le(data, 8, 2)?;
    let (mut packed, mut size, mut offset) = (le(data, 20, 4)?, le(data, 24, 4)?, le(data, 42, 4)?);
    let (name, extra, comment) = (le(data, 28, 2)? as usize, le(data, 30, 2)? as usize, le(data, 32, 2)? as usize);
    let raw = data.get(46..46 + name)?;
    let mut fields = data.get(46 + name..46 + name + extra)?;
    while let (Some(id), Some(len)) = (le(fields, 0, 2), le(fields, 2, 2)) {
        let field = fields.get(4..4 + len as usize)?;
        if id == 1 {
            let mut at = 0;
            for value in [&mut size, &mut packed, &mut offset] {
                if *value == 0xFFFF_FFFF {
                    *value = le(field, at, 8)?;
                    at += 8;
                }
            }
        }
        fields = &fields[4 + len as usize..];
    }
    let text = if flags & 0x800 != 0 { String::from_utf8(raw.to_vec()).ok()? } else { cp437(raw) };
    let text = text.split('\0').next().unwrap_or_default();
    Some(ZipMember {
        entry: entry(text, size, flags & 1 != 0, text.ends_with('/')),
        record: data.get(..46 + name + extra + comment)?.to_vec(),
        packed,
        offset,
    })
}

/// How ZIP writes names it does not mark as Unicode.
fn cp437(raw: &[u8]) -> String {
    const HIGH: &str = "ÇüéâäàåçêëèïîìÄÅÉæÆôöòûùÿÖÜ¢£¥₧ƒáíóúñÑªº¿⌐¬½¼¡«»░▒▓│┤╡╢╖╕╣║╗╝╜╛┐└┴┬├─┼╞╟╚╔╩╦╠═╬╧╨╤╥╙╘╒╓╫╪┘┌█▄▌▐▀αßΓπΣσµτΦΘΩδ∞φε∩≡±≥≤⌠⌡÷≈°∙·√ⁿ²■\u{a0}";
    raw.iter().map(|&b| if b < 128 { char::from(b) } else { HIGH.chars().nth(usize::from(b) - 128).unwrap_or('_') }).collect()
}

pub(super) fn list_zip(last: &dyn Source) -> Result<Vec<Entry>, Trouble> {
    Ok(zip_members(last)?.into_iter().map(|m| m.entry).collect())
}

enum Block {
    /// Header length, length of the packed data after it, and the file it describes.
    Next(u64, u64, Option<Entry>),
    End,
    /// The header goes on after what has been read.
    Cut,
    NamesLocked,
    Damaged,
}

fn vint(data: &[u8], at: &mut usize) -> Option<u64> {
    let mut value = 0u64;
    for shift in (0..64).step_by(7) {
        let byte = *data.get(*at)?;
        *at += 1;
        value |= u64::from(byte & 127) << shift;
        if byte & 128 == 0 {
            return Some(value);
        }
    }
    None
}

fn rar5_block(data: &[u8]) -> Block {
    let mut at = 4;
    let Some(size) = vint(data, &mut at) else { return Block::Cut };
    let Some(end) = usize::try_from(size).ok().and_then(|size| at.checked_add(size)) else { return Block::Damaged };
    if end > data.len() {
        return Block::Cut;
    }
    rar5_fields(&data[..end], at).unwrap_or(Block::Damaged)
}

fn rar5_fields(data: &[u8], mut at: usize) -> Option<Block> {
    let end = data.len();
    let next = |at: &mut usize| vint(data, at);
    let (kind, flags) = (next(&mut at)?, next(&mut at)?);
    let extra = if flags & 1 != 0 { next(&mut at)? } else { 0 };
    let packed = if flags & 2 != 0 { next(&mut at)? } else { 0 };
    match kind {
        4 => return Some(Block::NamesLocked),
        5 => return Some(Block::End),
        // Flag 8: the rest of a file that began in the volume before.
        2 if flags & 8 == 0 => {}
        _ => return Some(Block::Next(end as u64, packed, None)),
    }
    let file_flags = next(&mut at)?;
    let unpacked = next(&mut at)?;
    next(&mut at)?;
    at += 4 * usize::from(file_flags & 2 != 0) + 4 * usize::from(file_flags & 4 != 0);
    next(&mut at)?;
    next(&mut at)?;
    let length = usize::try_from(next(&mut at)?).ok()?;
    let name = String::from_utf8_lossy(data.get(at..at.checked_add(length)?)?).into_owned();
    let mut encrypted = false;
    at = end.checked_sub(usize::try_from(extra).ok()?)?;
    while at < end {
        let size = usize::try_from(next(&mut at)?).ok()?;
        encrypted |= vint(data, &mut at.clone())? == 1;
        at = at.checked_add(size)?;
    }
    let size = if file_flags & 8 != 0 { 0 } else { unpacked };
    Some(Block::Next(end as u64, packed, Some(entry(&name, size, encrypted, file_flags & 1 != 0))))
}

/// Old RAR stores a plain name, then the differences that make it Unicode.
fn rar4_name(raw: &[u8]) -> String {
    let split = raw.iter().position(|b| *b == 0).unwrap_or(raw.len());
    let (plain, packed) = (&raw[..split], raw.get(split + 1..).unwrap_or_default());
    let text = |bytes: &[u8]| String::from_utf8_lossy(bytes).into_owned();
    if packed.is_empty() {
        return text(plain);
    }
    unpack_name(plain, packed).map_or_else(|| text(plain), |units| String::from_utf16_lossy(&units))
}

fn unpack_name(plain: &[u8], packed: &[u8]) -> Option<Vec<u16>> {
    let (mut out, high): (Vec<u16>, u16) = (Vec::new(), u16::from(packed[0]) << 8);
    let (mut at, mut flags, mut bits) = (1, 0u8, 0);
    let byte = |at: &mut usize| packed.get(*at).copied().inspect(|_| *at += 1);
    while at < packed.len() {
        if bits == 0 {
            (flags, bits) = (byte(&mut at)?, 8);
        }
        bits -= 2;
        match flags >> bits & 3 {
            0 => out.push(byte(&mut at)?.into()),
            1 => out.push(u16::from(byte(&mut at)?) | high),
            2 => out.push(u16::from_le_bytes([byte(&mut at)?, byte(&mut at)?])),
            _ => {
                let count = byte(&mut at)?;
                let shift = if count & 128 != 0 { Some(byte(&mut at)?) } else { None };
                for _ in 0..(count & 127) + 2 {
                    let old = *plain.get(out.len())?;
                    out.push(shift.map_or(old.into(), |shift| u16::from(old.wrapping_add(shift)) | high));
                }
            }
        }
    }
    Some(out)
}

fn rar4_block(data: &[u8]) -> Block {
    let (Some(kind), Some(flags), Some(end)) = (le(data, 2, 1), le(data, 3, 2), le(data, 5, 2)) else { return Block::Cut };
    if end < 7 {
        return Block::Damaged;
    }
    if end as usize > data.len() {
        return Block::Cut;
    }
    if kind == 0x73 && flags & 0x80 != 0 {
        return Block::NamesLocked;
    }
    if kind == 0x7B {
        return Block::End;
    }
    rar4_fields(&data[..end as usize], kind, flags).unwrap_or(Block::Damaged)
}

fn rar4_fields(data: &[u8], kind: u64, flags: u64) -> Option<Block> {
    let end = data.len() as u64;
    let mut packed = if flags & 0x8000 != 0 || kind == 0x74 { le(data, 7, 4)? } else { 0 };
    if kind != 0x74 {
        return Some(Block::Next(end, packed, None));
    }
    let (mut unpacked, length, mut at) = (le(data, 11, 4)?, le(data, 26, 2)? as usize, 32);
    if flags & 0x100 != 0 {
        packed |= le(data, 32, 4)? << 32;
        unpacked |= le(data, 36, 4)? << 32;
        at = 40;
    }
    if flags & 1 != 0 {
        return Some(Block::Next(end, packed, None));
    }
    let name = rar4_name(data.get(at..at + length)?);
    Some(Block::Next(end, packed, Some(entry(&name, unpacked, flags & 4 != 0, flags & 0xE0 == 0xE0))))
}

/// Hop from header to header, skipping the packed data between. Returns (entries, complete).
pub(super) fn list_rar(volumes: &[&dyn Source]) -> Result<(Vec<Entry>, bool), Trouble> {
    let mut entries = Vec::new();
    for source in volumes {
        match rar_volume(*source, &mut entries) {
            Err(stop) if stop.code == TOO_SLOW && !entries.is_empty() => return Ok((entries, false)),
            done => done?,
        }
    }
    Ok((entries, true))
}

fn rar_volume(source: &dyn Source, entries: &mut Vec<Entry>) -> Result<(), Trouble> {
    let (mut window, mut base) = (source.read_at(0, WINDOW)?, 0u64);
    let five = window.starts_with(RAR5);
    if !five && !window.starts_with(RAR4) {
        return Err(trouble("unreadable", "a part is not a rar file"));
    }
    let damaged = || trouble("unreadable", "damaged rar header");
    let mut at = if five { 8 } else { 7 };
    while at < source.size() {
        let seen = at.checked_sub(base).and_then(|from| window.get(from as usize..)).filter(|seen| !seen.is_empty());
        match seen.map_or(Block::Cut, |seen| if five { rar5_block(seen) } else { rar4_block(seen) }) {
            Block::End => break,
            Block::NamesLocked => return Err(trouble("names_locked", "")),
            Block::Damaged => return Err(damaged()),
            Block::Cut if base == at => return Err(damaged()),
            Block::Cut => (window, base) = (source.read_at(at, WINDOW)?, at),
            Block::Next(length, packed, found) => {
                entries.extend(found);
                at = at.checked_add(length).and_then(|at| at.checked_add(packed)).ok_or_else(damaged)?;
            }
        }
    }
    Ok(())
}

/// Put the start and end into an otherwise empty file of the full size, and let the worker list that.
pub(super) fn list_7z(first: &dyn Source, last: &dyn Source, one: bool, worker: &Path) -> Result<Vec<Entry>, Trouble> {
    let wrong = || trouble("unreadable", "7z list is not where it should be");
    let head = first.read_at(0, 32)?;
    let (offset, length) = (le(&head, 12, 8).ok_or_else(wrong)?, le(&head, 20, 8).ok_or_else(wrong)?);
    let total = offset.checked_add(length).and_then(|end| end.checked_add(32)).ok_or_else(wrong)?;
    let last_start = if one { 0 } else { total.checked_sub(last.size()).ok_or_else(wrong)? };
    let mut problem = String::new();
    for tail in TAILS_7Z {
        let start = (total - length).saturating_sub(tail).max(32).max(last_start);
        if start >= total || total - start > 32 * 1024 * 1024 || total - last_start > last.size() {
            return Err(wrong());
        }
        let data = last.read_at(start - last_start, total - start)?;
        match list_pieces(&head, start, &data, total, worker) {
            Ok(entries) => return Ok(entries),
            Err(ask::Refused::Password { .. }) => return Err(trouble("names_locked", "")),
            Err(ask::Refused::Other(why)) => problem = why,
        }
        if start == 32 || start == last_start {
            break;
        }
    }
    Err(trouble("unreadable", format!("7z list not readable: {problem}")))
}

fn list_pieces(head: &[u8], start: u64, data: &[u8], total: u64, worker: &Path) -> Result<Vec<Entry>, ask::Refused> {
    let unique = crate::control_plane::wave4_rpc::new_uuid_v4().map_err(ask::Refused::Other)?;
    let folder = std::env::temp_dir().join(format!("mossdl-preview-{unique}"));
    let path = folder.join("list.7z");
    let write = || {
        fs::create_dir_all(&folder)?;
        let mut file = File::create(&path)?;
        allow_holes(&file);
        file.set_len(total)?;
        file.write_all(head)?;
        file.seek(SeekFrom::Start(start))?;
        file.write_all(data)
    };
    let listed = write().map_err(|e: std::io::Error| ask::Refused::Other(e.to_string())).and_then(|()| ask::list(worker, &path, None));
    if let Err(e) = fs::remove_dir_all(&folder) {
        eprintln!("[ARCHIVE_PREVIEW_LEFT] {}: {e}", folder.display());
    }
    listed.map(|listed| entries_of(&listed))
}

/// What the window shows.
pub(super) fn report(format: &str, entries: &[Entry], complete: bool) -> Value {
    const MOST: usize = 1000;
    let files: Vec<&Entry> = entries.iter().filter(|e| !e.directory).collect();
    json!({
        "format": format, "files": files.len(), "complete": complete,
        "entries": files.iter().take(MOST).map(|e| json!({ "path": e.path, "size": e.size })).collect::<Vec<_>>(),
        "unpacked_size": files.iter().map(|e| e.size).sum::<u64>(), "encrypted": files.iter().any(|e| e.encrypted),
    })
}
