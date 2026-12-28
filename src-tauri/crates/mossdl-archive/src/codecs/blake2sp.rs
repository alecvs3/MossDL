//! BLAKE2sp: eight BLAKE2s leaves over 64-byte blocks taken in turn, and a root hashing the
//! eight leaf digests. RAR 5 uses it instead of CRC32 when asked to (WinRAR "BLAKE2
//! checksum"). Written from RFC 7693 (BLAKE2s) and the BLAKE2 specification's tree
//! parameters (fanout 8, depth 2, inner length 32), with an 8-way AVX2 SIMD fast path on
//! x86-64 that compresses all 8 leaves simultaneously.

const IV: [u32; 8] = [
    0x6A09E667, 0xBB67AE85, 0x3C6EF372, 0xA54FF53A,
    0x510E527F, 0x9B05688C, 0x1F83D9AB, 0x5BE0CD19,
];

const SIGMA: [[usize; 16]; 10] = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
    [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3],
    [11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4],
    [7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8],
    [9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13],
    [2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9],
    [12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11],
    [13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10],
    [6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5],
    [10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0],
];

#[inline(always)]
fn g(v: &mut [u32; 16], a: usize, b: usize, c: usize, d: usize, x: u32, y: u32) {
    v[a] = v[a].wrapping_add(v[b]).wrapping_add(x);
    v[d] = (v[d] ^ v[a]).rotate_right(16);
    v[c] = v[c].wrapping_add(v[d]);
    v[b] = (v[b] ^ v[c]).rotate_right(12);
    v[a] = v[a].wrapping_add(v[b]).wrapping_add(y);
    v[d] = (v[d] ^ v[a]).rotate_right(8);
    v[c] = v[c].wrapping_add(v[d]);
    v[b] = (v[b] ^ v[c]).rotate_right(7);
}

/// One BLAKE2s instance with tree parameters.
#[derive(Clone)]
struct Blake2s {
    h: [u32; 8],
    t: u64,
    buf: [u8; 64],
    len: usize,
    last_node: bool,
}

impl Blake2s {
    /// digest 32, no key, fanout 8, depth 2, leaf length 0, inner length 32.
    fn new(node_offset: u32, node_depth: u8, last_node: bool) -> Blake2s {
        let mut p = [0u8; 32];
        p[0] = 32; // digest length
        p[2] = 8; // fanout
        p[3] = 2; // depth
        p[8..12].copy_from_slice(&node_offset.to_le_bytes());
        p[14] = node_depth;
        p[15] = 32; // inner length
        let mut h = IV;
        for (i, w) in h.iter_mut().enumerate() {
            *w ^= u32::from_le_bytes(p[i * 4..i * 4 + 4].try_into().unwrap());
        }
        Blake2s { h, t: 0, buf: [0; 64], len: 0, last_node }
    }

    fn compress(&mut self, block: &[u8; 64], last: bool) {
        let mut m = [0u32; 16];
        for (i, w) in m.iter_mut().enumerate() {
            *w = u32::from_le_bytes(block[i * 4..i * 4 + 4].try_into().unwrap());
        }
        let mut v = [0u32; 16];
        v[..8].copy_from_slice(&self.h);
        v[8..].copy_from_slice(&IV);
        v[12] ^= self.t as u32;
        v[13] ^= (self.t >> 32) as u32;
        if last {
            v[14] = !v[14];
            if self.last_node {
                v[15] = !v[15];
            }
        }
        for s in &SIGMA {
            g(&mut v, 0, 4, 8, 12, m[s[0]], m[s[1]]);
            g(&mut v, 1, 5, 9, 13, m[s[2]], m[s[3]]);
            g(&mut v, 2, 6, 10, 14, m[s[4]], m[s[5]]);
            g(&mut v, 3, 7, 11, 15, m[s[6]], m[s[7]]);
            g(&mut v, 0, 5, 10, 15, m[s[8]], m[s[9]]);
            g(&mut v, 1, 6, 11, 12, m[s[10]], m[s[11]]);
            g(&mut v, 2, 7, 8, 13, m[s[12]], m[s[13]]);
            g(&mut v, 3, 4, 9, 14, m[s[14]], m[s[15]]);
        }
        for i in 0..8 {
            self.h[i] ^= v[i] ^ v[i + 8];
        }
    }

    fn update(&mut self, mut data: &[u8]) {
        while !data.is_empty() {
            if self.len == 64 {
                self.t += 64;
                let b = self.buf;
                self.compress(&b, false);
                self.len = 0;
            }
            let k = (64 - self.len).min(data.len());
            self.buf[self.len..self.len + k].copy_from_slice(&data[..k]);
            self.len += k;
            data = &data[k..];
        }
    }

    fn finish(mut self) -> [u8; 32] {
        self.t += self.len as u64;
        self.buf[self.len..].fill(0);
        let b = self.buf;
        self.compress(&b, true);
        let mut out = [0u8; 32];
        for (i, w) in self.h.iter().enumerate() {
            out[i * 4..i * 4 + 4].copy_from_slice(&w.to_le_bytes());
        }
        out
    }
}

#[cfg(target_arch = "x86_64")]
fn has_avx2() -> bool {
    use std::sync::OnceLock;
    static HAS: OnceLock<bool> = OnceLock::new();
    *HAS.get_or_init(|| std::is_x86_feature_detected!("avx2"))
}

/// Compresses one non-final 64-byte block per leaf across all 8 leaves in parallel via AVX2.
#[cfg(target_arch = "x86_64")]
#[target_feature(enable = "avx2")]
unsafe fn compress8_avx2(leaves: &mut [Blake2s; 8], blocks: &[&[u8; 64]; 8]) {
    use std::arch::x86_64::*;

    // SAFETY: Caller verified AVX2 via `has_avx2()`; all pointers/arrays are in-bounds locals.
    unsafe {
        let mask16 = _mm256_setr_epi8(
            2, 3, 0, 1, 6, 7, 4, 5, 10, 11, 8, 9, 14, 15, 12, 13,
            2, 3, 0, 1, 6, 7, 4, 5, 10, 11, 8, 9, 14, 15, 12, 13,
        );
        let mask8 = _mm256_setr_epi8(
            1, 2, 3, 0, 5, 6, 7, 4, 9, 10, 11, 8, 13, 14, 15, 12,
            1, 2, 3, 0, 5, 6, 7, 4, 9, 10, 11, 8, 13, 14, 15, 12,
        );

        macro_rules! g8 {
            ($v:expr, $a:expr, $b:expr, $c:expr, $d:expr, $x:expr, $y:expr) => {{
                $v[$a] = _mm256_add_epi32(_mm256_add_epi32($v[$a], $v[$b]), $x);
                $v[$d] = _mm256_shuffle_epi8(_mm256_xor_si256($v[$d], $v[$a]), mask16);
                $v[$c] = _mm256_add_epi32($v[$c], $v[$d]);
                let xb1 = _mm256_xor_si256($v[$b], $v[$c]);
                $v[$b] = _mm256_or_si256(_mm256_srli_epi32::<12>(xb1), _mm256_slli_epi32::<20>(xb1));
                $v[$a] = _mm256_add_epi32(_mm256_add_epi32($v[$a], $v[$b]), $y);
                $v[$d] = _mm256_shuffle_epi8(_mm256_xor_si256($v[$d], $v[$a]), mask8);
                $v[$c] = _mm256_add_epi32($v[$c], $v[$d]);
                let xb2 = _mm256_xor_si256($v[$b], $v[$c]);
                $v[$b] = _mm256_or_si256(_mm256_srli_epi32::<7>(xb2), _mm256_slli_epi32::<25>(xb2));
            }};
        }

        // Transpose leaf state words h[0..8] into 8 lane-packed AVX2 vectors.
        let mut h = [_mm256_setzero_si256(); 8];
        for w in 0..8 {
            h[w] = _mm256_setr_epi32(
                leaves[0].h[w] as i32,
                leaves[1].h[w] as i32,
                leaves[2].h[w] as i32,
                leaves[3].h[w] as i32,
                leaves[4].h[w] as i32,
                leaves[5].h[w] as i32,
                leaves[6].h[w] as i32,
                leaves[7].h[w] as i32,
            );
        }

        // Load 16 message words across all 8 leaves.
        let mut m = [_mm256_setzero_si256(); 16];
        for w in 0..16 {
            let off = w * 4;
            let word = |leaf: usize| -> i32 {
                u32::from_le_bytes([
                    blocks[leaf][off],
                    blocks[leaf][off + 1],
                    blocks[leaf][off + 2],
                    blocks[leaf][off + 3],
                ]) as i32
            };
            m[w] = _mm256_setr_epi32(
                word(0), word(1), word(2), word(3), word(4), word(5), word(6), word(7),
            );
        }

        let mut v = [_mm256_setzero_si256(); 16];
        v[..8].copy_from_slice(&h);
        for w in 0..8 {
            v[8 + w] = _mm256_set1_epi32(IV[w] as i32);
        }
        let t_lo = _mm256_setr_epi32(
            leaves[0].t as i32,
            leaves[1].t as i32,
            leaves[2].t as i32,
            leaves[3].t as i32,
            leaves[4].t as i32,
            leaves[5].t as i32,
            leaves[6].t as i32,
            leaves[7].t as i32,
        );
        let t_hi = _mm256_setr_epi32(
            (leaves[0].t >> 32) as i32,
            (leaves[1].t >> 32) as i32,
            (leaves[2].t >> 32) as i32,
            (leaves[3].t >> 32) as i32,
            (leaves[4].t >> 32) as i32,
            (leaves[5].t >> 32) as i32,
            (leaves[6].t >> 32) as i32,
            (leaves[7].t >> 32) as i32,
        );
        v[12] = _mm256_xor_si256(v[12], t_lo);
        v[13] = _mm256_xor_si256(v[13], t_hi);

        for s in &SIGMA {
            g8!(v, 0, 4, 8, 12, m[s[0]], m[s[1]]);
            g8!(v, 1, 5, 9, 13, m[s[2]], m[s[3]]);
            g8!(v, 2, 6, 10, 14, m[s[4]], m[s[5]]);
            g8!(v, 3, 7, 11, 15, m[s[6]], m[s[7]]);
            g8!(v, 0, 5, 10, 15, m[s[8]], m[s[9]]);
            g8!(v, 1, 6, 11, 12, m[s[10]], m[s[11]]);
            g8!(v, 2, 7, 8, 13, m[s[12]], m[s[13]]);
            g8!(v, 3, 4, 9, 14, m[s[14]], m[s[15]]);
        }

        for w in 0..8 {
            let updated = _mm256_xor_si256(h[w], _mm256_xor_si256(v[w], v[w + 8]));
            let mut lanes = [0u32; 8];
            _mm256_storeu_si256(lanes.as_mut_ptr().cast(), updated);
            for leaf in 0..8 {
                leaves[leaf].h[w] = lanes[leaf];
            }
        }
    }
}

/// Streaming BLAKE2sp.
#[derive(Clone)]
pub(crate) struct Hasher {
    leaves: [Blake2s; 8],
    /// position in the current 512-byte stripe
    pos: usize,
}

impl Hasher {
    pub(crate) fn new() -> Hasher {
        Hasher {
            leaves: std::array::from_fn(|i| Blake2s::new(i as u32, 0, i == 7)),
            pos: 0,
        }
    }

    pub(crate) fn update(&mut self, mut data: &[u8]) {
        // Align to a 512-byte stripe boundary first.
        if self.pos != 0 {
            let align = (512 - self.pos).min(data.len());
            self.update_scalar(&data[..align]);
            data = &data[align..];
        }

        // Fast 8-way AVX2 path: when aligned at stripe boundary and >= 512 bytes remain.
        #[cfg(target_arch = "x86_64")]
        if self.pos == 0 && data.len() >= 512 && has_avx2() {
            // If all 8 leaves hold a buffered 64-byte block, flush them all at once.
            if self.leaves.iter().all(|l| l.len == 64) {
                for l in &mut self.leaves {
                    l.t += 64;
                }
                let bufs: [[u8; 64]; 8] = std::array::from_fn(|i| self.leaves[i].buf);
                let refs: [&[u8; 64]; 8] = std::array::from_fn(|i| &bufs[i]);
                // SAFETY: guarded by `has_avx2()`.
                unsafe { compress8_avx2(&mut self.leaves, &refs) };
                for l in &mut self.leaves {
                    l.len = 0;
                }
            }
            // Compress full non-final 512-byte stripes directly from `data` only when
            // at least one full subsequent 512-byte stripe remains (guaranteeing every
            // leaf 0..8 receives more data so none of these 8 blocks is final).
            if self.leaves.iter().all(|l| l.len == 0) {
                while data.len() >= 1024 {
                    for l in &mut self.leaves {
                        l.t += 64;
                    }
                    let refs: [&[u8; 64]; 8] =
                        std::array::from_fn(|i| data[i * 64..(i + 1) * 64].try_into().unwrap());
                    // SAFETY: guarded by `has_avx2()`.
                    unsafe { compress8_avx2(&mut self.leaves, &refs) };
                    data = &data[512..];
                }
            }
        }

        self.update_scalar(data);
    }

    fn update_scalar(&mut self, mut data: &[u8]) {
        while !data.is_empty() {
            let leaf = self.pos / 64;
            let k = (64 - self.pos % 64).min(data.len());
            self.leaves[leaf].update(&data[..k]);
            self.pos = (self.pos + k) % 512;
            data = &data[k..];
        }
    }

    pub(crate) fn finish(self) -> [u8; 32] {
        let mut root = Blake2s::new(0, 1, true);
        for leaf in self.leaves {
            root.update(&leaf.finish());
        }
        root.finish()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn blake2s_rfc7693_abc() {
        let mut s = Blake2s { h: IV, t: 0, buf: [0; 64], len: 0, last_node: false };
        s.h[0] ^= 0x0101_0020;
        s.update(b"abc");
        let want = [
            0x50, 0x8C, 0x5E, 0x8C, 0x32, 0x7C, 0x14, 0xE2, 0xE1, 0xA7, 0x2B, 0xA3, 0x4E, 0xEB,
            0x45, 0x2F, 0x37, 0x45, 0x8B, 0x20, 0x9E, 0xD6, 0x3A, 0x29, 0x4D, 0x99, 0x9B, 0x4C,
            0x86, 0x67, 0x59, 0x82,
        ];
        assert_eq!(s.finish(), want);
    }

    #[test]
    fn split_updates_and_avx2_match_scalar_exactly() {
        for &len in &[0usize, 1, 63, 64, 511, 512, 513, 1024, 1536, 4096, 5000, 16384] {
            let data: Vec<u8> = (0..len as u32).map(|i| (i.wrapping_mul(7) + 3) as u8).collect();
            let mut fast = Hasher::new();
            fast.update(&data);

            let mut scalar = Hasher::new();
            scalar.update_scalar(&data);
            assert_eq!(fast.finish(), scalar.finish(), "mismatch at len={len}");

            let mut chunked = Hasher::new();
            for c in data.chunks(77) {
                chunked.update(c);
            }
            let mut scalar2 = Hasher::new();
            scalar2.update_scalar(&data);
            assert_eq!(chunked.finish(), scalar2.finish(), "chunked mismatch at len={len}");
        }
    }
}
