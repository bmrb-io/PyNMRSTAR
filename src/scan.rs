//! Finds the ordinary tokens of NMR-STAR - unquoted, ASCII, and separated by standard whitespace,
//! which is nearly all of them - by classifying the data 64 bytes at a time into bitmaps, rather
//! than a byte at a time. The bitmaps are built with SIMD instructions where every processor of
//! the architecture has them (SSE2 on x86, NEON on 64-bit ARM), and with a table otherwise, so
//! nothing here depends on the processor the library was built on.
//!
//! Anything else - comments, quoted and semicolon-delimited values, form feeds, non-ASCII
//! characters, and the last few bytes of the data - is left to the tokenizer in parser.rs.

/// The length of the data a Window describes
pub const WINDOW: usize = 64;

/// The classes of the WINDOW bytes of the data from `base`, with bit `i` describing byte `base + i`
#[derive(Clone, Copy)]
pub struct Window {
    base: usize,
    /// Standard whitespace: space, tab, newline, carriage return, vertical tab
    whitespace: u64,
    /// Newlines
    newline: u64,
    /// Bytes which are never part of an ordinary token, or of the whitespace between two: form
    /// feeds, and non-ASCII bytes (which may belong to a Unicode whitespace character)
    unusual: u64,
}

/// The first byte of a token which is not an ordinary one: a comment, a quoted value, or what
/// may be a semicolon-delimited value
pub const START_SPECIAL: u8 = 1;
/// The first byte of a tag
pub const START_UNDERSCORE: u8 = 2;
/// The first byte of a reserved keyword, in either case
pub const START_KEYWORD: u8 = 4;

/// The START_ flags of each byte, as the first byte of a token
pub static TOKEN_START: [u8; 256] = {
    let mut table = [0u8; 256];
    table[b'#' as usize] = START_SPECIAL;
    table[b'\'' as usize] = START_SPECIAL;
    table[b'"' as usize] = START_SPECIAL;
    table[b';' as usize] = START_SPECIAL;
    table[b'_' as usize] = START_UNDERSCORE;
    // data_, save_, stop_, loop_, global_
    let initials = b"dslgDSLG";
    let mut i = 0;
    while i < initials.len() {
        table[initials[i] as usize] = START_KEYWORD;
        i += 1;
    }
    table
};

/// Whether a byte ends an ordinary token: whether it is whitespace, or is not ASCII.
#[inline(always)]
pub fn stops_token(byte: u8) -> bool {
    byte == b' ' || (9..=13).contains(&byte) || byte >= 0x80
}

impl Window {
    /// A window which describes no data
    pub const fn none() -> Self {
        // No position within the data is less than WINDOW bytes after this base
        Window { base: usize::MAX - (WINDOW - 1), whitespace: 0, newline: 0, unusual: 0 }
    }

    /// Describe the WINDOW bytes from `pos`, which must all be within the data.
    #[inline(always)]
    fn load(&mut self, bytes: &[u8], pos: usize) {
        let block: &[u8; WINDOW] = bytes[pos..pos + WINDOW].try_into().unwrap();
        let (stop, newline, unusual) = classify(block);
        *self = Window { base: pos, whitespace: stop & !unusual, newline, unusual };
    }
}

/// Read the next token if it is an ordinary one: unquoted, entirely ASCII, and both preceded and
/// followed by standard whitespace. Returns where it starts and ends, and the TOKEN_START flags
/// of its first byte. `pos` is left at the whitespace which ends the token, and `line` (the
/// number of newlines before `pos`) is that of the token's first byte.
///
/// Returns None for any other token, and at the end of the data. Only standard whitespace has
/// then been passed, and `line` counts the newlines in it.
#[inline(always)]
pub fn next_ordinary(bytes: &[u8], window: &mut Window, pos: &mut usize, line: &mut usize) -> Option<(usize, usize, u8)> {
    let len = bytes.len();
    let mut at = *pos;

    // Pass the whitespace before the token
    let start = loop {
        let mut offset = at.wrapping_sub(window.base);
        if offset >= WINDOW {
            if len - at < WINDOW {
                *pos = at;
                return None;
            }
            window.load(bytes, at);
            offset = 0;
        }
        let newlines = window.newline >> offset;
        let not_whitespace = !window.whitespace >> offset;
        // Counting bits is slow on the x86 processors a build must allow for, which have no
        //  instruction for it, and most tokens do not start a line
        if not_whitespace == 0 {
            // The rest of the window is whitespace
            if newlines != 0 {
                *line += newlines.count_ones() as usize;
            }
            at = window.base + WINDOW;
            continue;
        }
        let passed = not_whitespace.trailing_zeros();
        let newlines = newlines & ((1u64 << passed) - 1);
        if newlines != 0 {
            *line += newlines.count_ones() as usize;
        }
        break at + passed as usize;
    };
    *pos = start;

    // start is within the window, so it is within the data
    let flags = TOKEN_START[bytes[start] as usize];
    if flags & START_SPECIAL != 0 {
        return None;
    }

    // Find the end of the token
    at = start;
    let end = loop {
        let stops = (window.whitespace | window.unusual) >> (at - window.base);
        if stops != 0 {
            break at + stops.trailing_zeros() as usize;
        }
        // The token continues into the next window
        at = window.base + WINDOW;
        if len - at < WINDOW {
            return None;
        }
        window.load(bytes, at);
    };
    if (window.unusual >> (end - window.base)) & 1 != 0 {
        return None;
    }

    *pos = end;
    Some((start, end, flags))
}

/// Classify 64 bytes. Returns three bitmaps, in which bit `i` describes byte `i`: the bytes at
/// which an ordinary token stops (standard whitespace, form feeds, non-ASCII bytes), the
/// newlines, and the unusual bytes (form feeds and non-ASCII bytes).
#[cfg(all(any(target_arch = "x86", target_arch = "x86_64"), target_feature = "sse2", not(pynmrstar_portable)))]
#[inline(always)]
fn classify(block: &[u8; WINDOW]) -> (u64, u64, u64) {
    #[cfg(target_arch = "x86")]
    use std::arch::x86::*;
    #[cfg(target_arch = "x86_64")]
    use std::arch::x86_64::*;

    let (mut stop, mut newline, mut unusual) = (0u64, 0u64, 0u64);
    // SAFETY: SSE2 is enabled for the whole build, and each load reads 16 bytes of the block
    #[allow(unused_unsafe)]
    unsafe {
        for (i, chunk) in block.chunks_exact(16).enumerate() {
            let bytes = _mm_loadu_si128(chunk.as_ptr() as *const __m128i);
            // Tab, newline, vertical tab, form feed and carriage return are bytes 9 to 13. The
            //  comparisons are signed, so no non-ASCII byte is in the range.
            let control = _mm_and_si128(_mm_cmpgt_epi8(bytes, _mm_set1_epi8(8)), _mm_cmplt_epi8(bytes, _mm_set1_epi8(14)));
            let space = _mm_cmpeq_epi8(bytes, _mm_set1_epi8(b' ' as i8));
            let form_feed = _mm_cmpeq_epi8(bytes, _mm_set1_epi8(0x0C));
            let line_feed = _mm_cmpeq_epi8(bytes, _mm_set1_epi8(b'\n' as i8));
            // The mask is made of the high bit of each byte, which a non-ASCII byte has set itself
            let stops = _mm_or_si128(_mm_or_si128(control, space), bytes);
            let unusuals = _mm_or_si128(form_feed, bytes);
            stop |= (_mm_movemask_epi8(stops) as u32 as u64) << (16 * i);
            newline |= (_mm_movemask_epi8(line_feed) as u32 as u64) << (16 * i);
            unusual |= (_mm_movemask_epi8(unusuals) as u32 as u64) << (16 * i);
        }
    }
    (stop, newline, unusual)
}

#[cfg(all(target_arch = "aarch64", target_endian = "little", not(pynmrstar_portable)))]
#[inline(always)]
fn classify(block: &[u8; WINDOW]) -> (u64, u64, u64) {
    use std::arch::aarch64::*;

    // SAFETY: NEON is part of every 64-bit ARM target Rust supports the standard library on,
    //  and each load reads 16 bytes of the block
    #[allow(unused_unsafe)]
    unsafe {
        /// Gather the high bit of each byte of four vectors into one integer, lowest byte first
        #[inline(always)]
        unsafe fn bitmask(vectors: [uint8x16_t; 4]) -> u64 {
            const BITS: [u8; 16] = [1, 2, 4, 8, 16, 32, 64, 128, 1, 2, 4, 8, 16, 32, 64, 128];
            let bits = vld1q_u8(BITS.as_ptr());
            // Every byte is 0x00 or 0xFF, so each keeps only the bit of its position within 8
            //  bytes, and adding neighbouring bytes three times packs 8 bytes into one
            let sum0 = vpaddq_u8(vandq_u8(vectors[0], bits), vandq_u8(vectors[1], bits));
            let sum1 = vpaddq_u8(vandq_u8(vectors[2], bits), vandq_u8(vectors[3], bits));
            let sum = vpaddq_u8(sum0, sum1);
            let sum = vpaddq_u8(sum, sum);
            vgetq_lane_u64::<0>(vreinterpretq_u64_u8(sum))
        }

        let zero = vdupq_n_u8(0);
        let (mut stops, mut line_feeds, mut unusuals) = ([zero; 4], [zero; 4], [zero; 4]);
        for (i, chunk) in block.chunks_exact(16).enumerate() {
            let bytes = vld1q_u8(chunk.as_ptr());
            // Tab, newline, vertical tab, form feed and carriage return are bytes 9 to 13
            let control = vandq_u8(vcgtq_u8(bytes, vdupq_n_u8(8)), vcltq_u8(bytes, vdupq_n_u8(14)));
            let space = vceqq_u8(bytes, vdupq_n_u8(b' '));
            let form_feed = vceqq_u8(bytes, vdupq_n_u8(0x0C));
            let non_ascii = vcgeq_u8(bytes, vdupq_n_u8(0x80));
            stops[i] = vorrq_u8(vorrq_u8(control, space), non_ascii);
            line_feeds[i] = vceqq_u8(bytes, vdupq_n_u8(b'\n'));
            unusuals[i] = vorrq_u8(form_feed, non_ascii);
        }
        (bitmask(stops), bitmask(line_feeds), bitmask(unusuals))
    }
}

#[cfg(any(
    pynmrstar_portable,
    not(any(
        all(any(target_arch = "x86", target_arch = "x86_64"), target_feature = "sse2"),
        all(target_arch = "aarch64", target_endian = "little")
    ))
))]
#[inline(always)]
fn classify(block: &[u8; WINDOW]) -> (u64, u64, u64) {
    classify_portable(block)
}

/// classify() without SIMD instructions, for the architectures with no implementation of their
/// own - and what the others are tested against.
#[allow(dead_code)]
fn classify_portable(block: &[u8; WINDOW]) -> (u64, u64, u64) {
    const STOP: u8 = 1;
    const NEWLINE: u8 = 2;
    const UNUSUAL: u8 = 4;
    static CLASSES: [u8; 256] = {
        let mut table = [0u8; 256];
        table[b' ' as usize] = STOP;
        table[b'\t' as usize] = STOP;
        table[b'\n' as usize] = STOP | NEWLINE;
        table[0x0B] = STOP;
        table[0x0C] = STOP | UNUSUAL;
        table[b'\r' as usize] = STOP;
        let mut i = 128;
        while i < 256 {
            table[i] = STOP | UNUSUAL;
            i += 1;
        }
        table
    };

    let (mut stop, mut newline, mut unusual) = (0u64, 0u64, 0u64);
    for (i, &byte) in block.iter().enumerate() {
        let class = CLASSES[byte as usize] as u64;
        stop |= (class & 1) << i;
        newline |= ((class >> 1) & 1) << i;
        unusual |= ((class >> 2) & 1) << i;
    }
    (stop, newline, unusual)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A reproducible stream of bytes which favours the bytes the classes are made of
    fn test_blocks() -> Vec<[u8; WINDOW]> {
        let mut blocks = Vec::new();
        // Every byte value, at every position
        for value in 0..=255u8 {
            let mut block = [b'x'; WINDOW];
            for position in 0..WINDOW {
                block[position] = value;
                blocks.push(block);
                block[position] = b'x';
            }
            blocks.push([value; WINDOW]);
        }
        let interesting = b" \t\n\x0B\x0C\r\x08\x0E\x1F!\x7F\x80\xC2\xA0\xFFab_;'\"#$";
        let mut state = 0x2545_F491_4F6C_DD1Du64;
        for _ in 0..20_000 {
            let mut block = [0u8; WINDOW];
            for byte in block.iter_mut() {
                state ^= state << 13;
                state ^= state >> 7;
                state ^= state << 17;
                *byte = if state & 0x300 == 0 { (state >> 16) as u8 } else { interesting[(state >> 16) as usize % interesting.len()] };
            }
            blocks.push(block);
        }
        blocks
    }

    #[test]
    fn classify_matches_the_portable_implementation() {
        for block in test_blocks() {
            assert_eq!(classify(&block), classify_portable(&block), "block {:?}", block);
        }
    }

    /// The tokens next_ordinary() finds, checked against a byte-at-a-time reading of the data
    #[test]
    fn ordinary_tokens_are_found_where_a_bytewise_scan_finds_them() {
        let is_whitespace = |b: u8| matches!(b, b' ' | b'\t' | b'\n' | 0x0B | b'\r');
        let is_unusual = |b: u8| b == 0x0C || b >= 0x80;

        let blocks = test_blocks();
        // Join the random blocks into pieces of data of various lengths, so that tokens and
        //  whitespace cross windows and the data ends at every offset within one
        for (i, chunk) in blocks[blocks.len() - 20_000..].chunks(5).enumerate() {
            let mut data: Vec<u8> = chunk.iter().flatten().copied().collect();
            data.truncate(data.len() - i % 97);

            let mut window = Window::none();
            let (mut pos, mut line) = (0usize, 0usize);
            loop {
                let before = pos;
                let found = next_ordinary(&data, &mut window, &mut pos, &mut line);

                // Only whitespace was passed, and line counts the newlines before pos
                let token_start = found.map_or(pos, |(start, _, _)| start);
                assert!(data[before..token_start].iter().all(|&b| is_whitespace(b)));
                let line_at = found.map_or(pos, |(start, _, _)| start);
                assert_eq!(line, data[..line_at].iter().filter(|&&b| b == b'\n').count());

                match found {
                    Some((start, end, flags)) => {
                        assert!(start < end && pos == end);
                        assert_eq!(flags, TOKEN_START[data[start] as usize]);
                        assert_eq!(flags & START_SPECIAL, 0);
                        assert!(data[start..end].iter().all(|&b| !is_whitespace(b) && !is_unusual(b)));
                        assert!(is_whitespace(data[end]));
                    }
                    None => {
                        // Pass whatever stopped it as the tokenizer would: a byte at a time
                        if pos >= data.len() {
                            break;
                        }
                        if data[pos] == b'\n' {
                            line += 1;
                        }
                        pos += 1;
                    }
                }
            }
        }
    }
}
