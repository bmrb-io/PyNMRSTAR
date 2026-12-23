use pyo3::prelude::*;
use pyo3::exceptions::PyValueError;
use pyo3::intern;
use memchr::{memchr2_iter, memchr_iter};
use std::borrow::Cow;

pub const RESERVED_KEYWORDS: [&str; 5] = ["data_", "save_", "loop_", "stop_", "global_"];

/// Prepare data for the tokenizer: convert DOS and old Mac line endings to newlines, and fix
/// multiline semicolon values where content appears on the same line as the semicolon.
/// The latter transforms patterns like `\n;content\n` to `\n;\ncontent\n`, which is equivalent
/// to the regex: `\n;([^\n]+?)\n` -> `\n;\n$1\n`
///
/// The data is borrowed unless it had to be changed, which few files need.
///
/// Returns the rewritten data along with the line numbers, *in the rewritten
/// data*, of each line a break was inserted after. Every inserted break pushes
/// the rest of the file down a line, so anything reporting a position has to
/// undo that before naming a line of the file the user actually has.
pub fn normalize(data: &str) -> (Cow<'_, str>, Vec<usize>) {
    let bytes = data.as_bytes();

    // One pass finds both what needs converting and what may need fixing: carriage returns and
    //  semicolons are rare, where newlines (which the pattern starts with) are not
    let mut has_carriage_return = false;
    let semicolons = memchr2_iter(b';', b'\r', bytes).take_while(|&pos| {
        has_carriage_return = bytes[pos] == b'\r';
        !has_carriage_return
    });
    let (fixed, inserted_lines) = fix_multiline_semicolons(data, semicolons);
    if !has_carriage_return {
        return (fixed.map_or(Cow::Borrowed(data), Cow::Owned), inserted_lines);
    }

    let converted = data.replace("\r\n", "\n").replace('\r', "\n");
    let (fixed, inserted_lines) = fix_multiline_semicolons(&converted, memchr_iter(b';', converted.as_bytes()));
    (Cow::Owned(fixed.unwrap_or(converted)), inserted_lines)
}

/// Insert a newline after each semicolon which starts a line and is followed by content, given
/// the positions of the data's semicolons in order. Returns None if nothing needed inserting,
/// and the line numbers described by normalize().
fn fix_multiline_semicolons(data: &str, semicolons: impl Iterator<Item = usize>) -> (Option<String>, Vec<usize>) {
    let bytes = data.as_bytes();
    let len = bytes.len();

    // Only allocated once a newline needs inserting, as most files need none
    let mut result: Option<String> = None;
    let mut last_end = 0;
    let mut inserted_lines: Vec<usize> = Vec::new();
    // The number of newlines before `counted_to`
    let (mut newline_count, mut counted_to) = (0, 0);

    // Set once the data has no more lines. The remaining semicolons are still read, as the
    //  caller learns what else the data holds from being asked for them.
    let mut last_line = false;

    for semicolon in semicolons {
        // Check if we have the `\n;` pattern, with at least one more character after it
        if last_line || semicolon == 0 || bytes[semicolon - 1] != b'\n' || semicolon + 1 >= len {
            continue;
        }
        let after_semi = semicolon + 1;
        // Check if next char is NOT a newline (meaning there's content on same line)
        if bytes[after_semi] == b'\n' {
            continue;
        }
        // Find the next newline after the semicolon. Without one, there is no line after
        //  this one to start with a semicolon either.
        if memchr::memchr(b'\n', &bytes[after_semi..]).is_none() {
            last_line = true;
            continue;
        }
        // We found the pattern: \n;[content]\n
        // Copy everything up to and including \n;
        let result = result.get_or_insert_with(|| String::with_capacity(len + 64));
        result.push_str(&data[last_end..after_semi]);
        // Insert the extra newline
        result.push('\n');
        // The semicolon sits on the line after the newlines before it, plus one line for
        //  each break already inserted above it
        newline_count += memchr_iter(b'\n', &bytes[counted_to..semicolon]).count();
        counted_to = semicolon;
        inserted_lines.push(newline_count + 1 + inserted_lines.len());
        // Update position to continue from the content
        last_end = after_semi;
    }

    if let Some(result) = &mut result {
        // Append remaining data
        result.push_str(&data[last_end..]);
    }
    (result, inserted_lines)
}

pub fn is_reserved_keyword(token: &str) -> bool {
    RESERVED_KEYWORDS.iter().any(|&kw| token.eq_ignore_ascii_case(kw))
}

pub fn starts_with_ignore_case(s: &str, prefix: &str) -> bool {
    // For ASCII-only prefixes, we can safely check byte-by-byte
    if s.len() < prefix.len() {
        return false;
    }

    let s_bytes = s.as_bytes();
    let prefix_bytes = prefix.as_bytes();

    for i in 0..prefix.len() {
        if !s_bytes[i].eq_ignore_ascii_case(&prefix_bytes[i]) {
            return false;
        }
    }
    true
}

#[pyfunction]
#[pyo3(signature = (orig, str_conversion_dict=None))]
pub fn quote_value(orig: &Bound<PyAny>, str_conversion_dict: Option<&Bound<'_, PyAny>>) -> PyResult<String> {
    // Apply STR_CONVERSION_DICT if provided
    let converted: std::borrow::Cow<'_, Bound<'_, PyAny>> = if let Some(conv_dict) = str_conversion_dict {
        if conv_dict.contains(orig)? {
            std::borrow::Cow::Owned(conv_dict.get_item(orig)?)
        } else {
            std::borrow::Cow::Borrowed(orig)
        }
    } else {
        std::borrow::Cow::Borrowed(orig)
    };

    // Convert to string. A value which is (or was converted to) None is a null value, as it is
    //  when the formatters in accelerators.rs write it.
    let str_obj = if converted.is_none() { intern!(orig.py(), ".").clone() } else { converted.str()? };
    let s = str_obj.to_str()?;

    // Don't allow empty string
    if s.is_empty() {
        return Err(PyValueError::new_err("Empty strings are not allowed as values. Use the None singleton, or '.' to represent null values."));
    }

    // Delegate to the internal implementation
    Ok(quote_value_str(s))
}

/// Internal function to quote a value for NMR-STAR format.
/// This is a simpler version that takes a string directly.
pub fn quote_value_str(s: &str) -> String {
    // Don't allow empty string - return as-is, caller handles this error
    if s.is_empty() {
        return String::new();
    }

    let quoting = Quoting::of(s);
    let mut result = Vec::with_capacity(quoting.quoted_len(s));
    quoting.write(s, &mut result);
    // The value is written whole, and only ASCII is added to it
    String::from_utf8(result).expect("a quoted string is valid UTF-8")
}

// Byte flags used to classify a value for quoting in a single pass
const QF_NEWLINE: u8 = 1;
const QF_SINGLE_QUOTE: u8 = 2;
const QF_DOUBLE_QUOTE: u8 = 4;
/// ASCII whitespace, as recognized by char::is_whitespace()
const QF_WHITESPACE: u8 = 8;
/// A non-ASCII byte - the value may contain Unicode whitespace
const QF_NON_ASCII: u8 = 16;

static QUOTE_FLAGS: [u8; 256] = {
    let mut table = [0u8; 256];
    table[b'\n' as usize] = QF_NEWLINE | QF_WHITESPACE;
    table[b'\'' as usize] = QF_SINGLE_QUOTE;
    table[b'"' as usize] = QF_DOUBLE_QUOTE;
    table[b' ' as usize] = QF_WHITESPACE;
    table[b'\t' as usize] = QF_WHITESPACE;
    table[b'\r' as usize] = QF_WHITESPACE;
    table[0x0B] = QF_WHITESPACE;
    table[0x0C] = QF_WHITESPACE;
    let mut i = 128;
    while i < 256 {
        table[i] = QF_NON_ASCII;
        i += 1;
    }
    table
};

/// How a (non-empty) value must be written in NMR-STAR. Determining this separately from
/// writing the value lets the formatters measure and write values without allocating a
/// quoted copy of each one.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Quoting {
    /// Written as-is
    Bare,
    /// Wrapped in single quotes
    Single,
    /// Wrapped in double quotes
    Double,
    /// A multi-line value which already ends with a newline, written as-is
    Multiline,
    /// A multi-line value, written with a newline appended
    MultilineAppendNewline,
    /// A value containing embedded STAR ("\n;"): every line is indented by three spaces
    Embedded,
}

impl Quoting {
    /// Determine how a non-empty value must be quoted.
    pub fn of(s: &str) -> Quoting {
        Self::classify(s).0
    }

    /// Whether a non-empty value is seen at once to be ASCII which is written as it is: it
    /// has only plain bytes (see all_plain()), and its first is none which a value can not
    /// start with unquoted or which a keyword starts with. Other values may be too, which
    /// classify() tells.
    #[inline(always)]
    pub fn is_plainly_bare(bytes: &[u8]) -> bool {
        // Whitespace, quotes and b'#' are not plain, so are not to be looked for here; and no
        //  keyword is shorter than five bytes
        all_plain(bytes) && bytes[0] != b'_' && (bytes.len() < 5 || !matches!(bytes[0] | 0x20, b'd' | b's' | b'l' | b'g'))
    }

    /// Determine how a non-empty value must be quoted, and whether it is all ASCII.
    pub fn classify(s: &str) -> (Quoting, bool) {
        // Most values are numbers and short names, none of whose bytes have any flags
        if all_plain(s.as_bytes()) {
            return (Self::of_flags(s, 0), true);
        }
        let mut flags = 0u8;
        let mut rest = s.as_bytes();
        while !rest.is_empty() {
            let (chunk, after) = rest.split_at(rest.len().min(64));
            for &b in chunk {
                flags |= QUOTE_FLAGS[b as usize];
            }
            // A value with a newline is a multiline value whatever else is in it, and those
            //  can be long: all that the rest of it has to say is whether it is ASCII
            if flags & QF_NEWLINE != 0 {
                return (Self::of_flags(s, flags), flags & QF_NON_ASCII == 0 && after.is_ascii());
            }
            rest = after;
        }
        (Self::of_flags(s, flags), flags & QF_NON_ASCII == 0)
    }

    /// Determine how a non-empty value must be quoted, given the QUOTE_FLAGS of all of its bytes.
    fn of_flags(s: &str, flags: u8) -> Quoting {
        let bytes = s.as_bytes();

        if flags & QF_NEWLINE != 0 {
            // Handle embedded STAR format multiline comments
            if s.contains("\n;") {
                return Quoting::Embedded;
            }
            return if s.ends_with('\n') { Quoting::Multiline } else { Quoting::MultilineAppendNewline };
        }

        let has_single = flags & QF_SINGLE_QUOTE != 0;
        let has_double = flags & QF_DOUBLE_QUOTE != 0;

        // If it has both single and double quotes, it can only be wrapped in a quote which
        //  is never followed by whitespace within the value
        if has_single && has_double {
            let mut can_wrap_single = true;
            let mut can_wrap_double = true;
            for (i, &b) in bytes.iter().enumerate() {
                if (b == b'\'' || b == b'"') && i + 1 < bytes.len() && starts_with_whitespace(&s[i + 1..]) {
                    if b == b'\'' {
                        can_wrap_single = false;
                    } else {
                        can_wrap_double = false;
                    }
                }
            }

            return if can_wrap_single {
                Quoting::Single
            } else if can_wrap_double {
                Quoting::Double
            } else {
                // Must use multiline format
                Quoting::MultilineAppendNewline
            };
        }

        // Check if we need wrapping: a leading character with special meaning, a
        //  reserved keyword prefix, or whitespace anywhere
        let needs_wrapping = matches!(bytes[0], b'_' | b'"' | b'\'' | b'#')
            || (matches!(bytes[0] | 0x20, b'd' | b's' | b'l' | b'g')
                && RESERVED_KEYWORDS.iter().any(|kw| starts_with_ignore_case(s, kw)))
            || flags & QF_WHITESPACE != 0
            || (flags & QF_NON_ASCII != 0 && s.chars().any(|c| c.is_whitespace()));

        if needs_wrapping {
            if has_single { Quoting::Double } else { Quoting::Single }
        } else {
            Quoting::Bare
        }
    }

    /// Whether the quoted value spans lines, and so must be written as a semicolon-delimited value.
    pub fn is_multiline(self) -> bool {
        matches!(self, Quoting::Multiline | Quoting::MultilineAppendNewline | Quoting::Embedded)
    }

    /// The length in bytes of the value once quoted.
    pub fn quoted_len(self, s: &str) -> usize {
        match self {
            Quoting::Bare | Quoting::Multiline => s.len(),
            Quoting::Single | Quoting::Double => s.len() + 2,
            Quoting::MultilineAppendNewline => s.len() + 1,
            Quoting::Embedded => {
                let prefix = if s.starts_with('\n') { 0 } else { 4 };
                prefix + s.len() + memchr_iter(b'\n', s.as_bytes()).count() * 3 + 1
            }
        }
    }

    /// Append the quoted value to the output.
    pub fn write(self, s: &str, out: &mut Vec<u8>) {
        let bytes = s.as_bytes();
        match self {
            Quoting::Bare | Quoting::Multiline => out.extend_from_slice(bytes),
            Quoting::Single => {
                out.push(b'\'');
                out.extend_from_slice(bytes);
                out.push(b'\'');
            }
            Quoting::Double => {
                out.push(b'"');
                out.extend_from_slice(bytes);
                out.push(b'"');
            }
            Quoting::MultilineAppendNewline => {
                out.extend_from_slice(bytes);
                out.push(b'\n');
            }
            Quoting::Embedded => {
                if !s.starts_with('\n') {
                    out.extend_from_slice(b"\n   ");
                }
                let mut last_end = 0;
                for i in memchr_iter(b'\n', bytes) {
                    out.extend_from_slice(&bytes[last_end..=i]);
                    out.extend_from_slice(b"   ");
                    last_end = i + 1;
                }
                out.extend_from_slice(&bytes[last_end..]);
                out.push(b'\n');
            }
        }
    }
}

/// Whether every byte is ASCII from b'(' up. No such byte has any QUOTE_FLAGS: whitespace and
/// both quotes come before b'('. (Some bytes below b'(' have no flags either, which is for the
/// caller to find out.) Eight bytes are tested at a time, as values are mostly short.
#[inline(always)]
fn all_plain(bytes: &[u8]) -> bool {
    const ONES: u64 = u64::MAX / 255;
    // The high bit of each byte which is not plain, among others. Subtracting b'(' from each
    //  byte borrows - setting that byte's high bit - for a byte below it. A borrow can spill
    //  into the bytes above, but only when there is a byte to report anyway.
    #[inline(always)]
    fn not_plain(word: u64) -> u64 {
        (word.wrapping_sub(ONES * b'(' as u64) | word) & (ONES * 0x80)
    }
    #[inline(always)]
    fn word(bytes: &[u8]) -> u64 {
        u64::from_le_bytes(bytes[..8].try_into().expect("eight bytes"))
    }
    #[inline(always)]
    fn half(bytes: &[u8]) -> u64 {
        u32::from_le_bytes(bytes[..4].try_into().expect("four bytes")) as u64
    }

    let len = bytes.len();
    if len >= 8 {
        // Whole words, and then the last eight bytes, which may overlap the last of them
        let mut found = not_plain(word(&bytes[len - 8..]));
        for chunk in bytes.chunks_exact(8) {
            found |= not_plain(word(chunk));
        }
        found == 0
    } else if len >= 4 {
        // The first and last four bytes, which overlap unless there are eight
        not_plain(half(bytes) | half(&bytes[len - 4..]) << 32) == 0
    } else if len > 0 {
        // The first, middle and last bytes are all of up to three; the rest is filled with plain bytes
        let filled = ONES * b'0' as u64;
        not_plain(filled << 24 | bytes[0] as u64 | (bytes[len / 2] as u64) << 8 | (bytes[len - 1] as u64) << 16) == 0
    } else {
        true
    }
}

/// Copy `len` bytes, which are most often few: up to sixteen are copied as two words, halves
/// or pairs which overlap as they need to, rather than by a call.
///
/// # Safety
/// `src` must be valid for reading `len` bytes, `dst` for writing them, and they must not overlap.
#[inline(always)]
pub unsafe fn copy_short(src: *const u8, dst: *mut u8, len: usize) {
    use std::ptr::{read_unaligned, write_unaligned};
    // SAFETY: each read and write is within the first `len` bytes, by the test before it
    unsafe {
        if len > 16 {
            std::ptr::copy_nonoverlapping(src, dst, len);
        } else if len >= 8 {
            let (first, last) = (read_unaligned(src as *const u64), read_unaligned(src.add(len - 8) as *const u64));
            write_unaligned(dst as *mut u64, first);
            write_unaligned(dst.add(len - 8) as *mut u64, last);
        } else if len >= 4 {
            let (first, last) = (read_unaligned(src as *const u32), read_unaligned(src.add(len - 4) as *const u32));
            write_unaligned(dst as *mut u32, first);
            write_unaligned(dst.add(len - 4) as *mut u32, last);
        } else if len >= 2 {
            let (first, last) = (read_unaligned(src as *const u16), read_unaligned(src.add(len - 2) as *const u16));
            write_unaligned(dst as *mut u16, first);
            write_unaligned(dst.add(len - 2) as *mut u16, last);
        } else if len == 1 {
            *dst = *src;
        }
    }
}

/// Append bytes, which are most often few, to a buffer.
#[inline(always)]
pub fn push_short(out: &mut Vec<u8>, bytes: &[u8]) {
    out.reserve(bytes.len());
    // SAFETY: there is room for the bytes after those of the buffer, which a slice of
    //  something else can not overlap, and they are part of it once written
    unsafe {
        copy_short(bytes.as_ptr(), out.as_mut_ptr().add(out.len()), bytes.len());
        out.set_len(out.len() + bytes.len());
    }
}

/// Whether the string begins with a (Unicode) whitespace character.
fn starts_with_whitespace(s: &str) -> bool {
    s.chars().next().is_some_and(|c| c.is_whitespace())
}

#[cfg(test)]
mod tests {
    use super::{all_plain, normalize, push_short, Quoting, QUOTE_FLAGS};

    /// push_short() appends what extend_from_slice() does.
    #[test]
    fn push_short_appends_the_bytes() {
        let source: Vec<u8> = (0..100u8).collect();
        for before in [0, 1, 7, 33] {
            for len in 0..=40 {
                for start in [0, 1, 50] {
                    let mut out = vec![b'x'; before];
                    let mut expected = out.clone();
                    push_short(&mut out, &source[start..start + len]);
                    expected.extend_from_slice(&source[start..start + len]);
                    assert_eq!(out, expected, "{len} bytes after {before}");
                }
            }
        }
    }

    /// all_plain() says of every string what looking at each of its bytes does, and is never
    /// true of a string with a byte which has QUOTE_FLAGS.
    #[test]
    fn all_plain_matches_a_bytewise_check() {
        let plain = |bytes: &[u8]| bytes.iter().all(|&b| (b'('..0x80).contains(&b));
        for byte in 0..=255u8 {
            if QUOTE_FLAGS[byte as usize] != 0 {
                assert!(!plain(&[byte]), "byte {byte} has flags");
            }
            // The byte at each position of strings of each length
            for len in 1..=40 {
                for position in 0..len {
                    for filler in [b'(', b'0', b'z', 0x7F] {
                        let mut bytes = vec![filler; len];
                        bytes[position] = byte;
                        assert_eq!(all_plain(&bytes), plain(&bytes), "byte {byte} at {position} of {len}");
                    }
                }
            }
        }
        assert!(all_plain(b""));
    }

    /// classify() finds the quoting which the flags of every byte give.
    #[test]
    fn classify_matches_the_flags_of_every_byte() {
        // What follows a newline is still looked at for whether it is ASCII
        for (after, ascii) in [("", true), ("x", true), ("\u{e9}", false), ("\n;", true), ("\n;\u{e9}", false)] {
            for len in [0, 1, 62, 63, 64, 65, 200] {
                let s = format!("a\n{}{after}", "x".repeat(len));
                let flags = s.bytes().fold(0, |flags, b| flags | QUOTE_FLAGS[b as usize]);
                assert!(Quoting::classify(&s) == (Quoting::of_flags(&s, flags), ascii), "{s:?}");
            }
        }

        let alphabet = ["a", "(", "&", " ", "'", "\"", "\n", "_", "#", ";", "\u{e9}", "\u{a0}", "data_", "stop_"];
        let mut indices = [0usize; 4];
        loop {
            for len in 1..=indices.len() {
                let s: String = indices[..len].iter().map(|&i| alphabet[i]).collect();
                let flags = s.bytes().fold(0, |flags, b| flags | QUOTE_FLAGS[b as usize]);
                let expected = (Quoting::of_flags(&s, flags), s.is_ascii());
                assert!(Quoting::classify(&s) == expected, "{s:?}");
                if Quoting::is_plainly_bare(s.as_bytes()) {
                    assert!(expected == (Quoting::Bare, true), "{s:?}");
                }
                // And with enough before and after it to be read a word at a time
                // And long enough for what follows a newline to be skipped
                let longer = format!("{s}{}{s}", "x".repeat(130));
                let flags = longer.bytes().fold(0, |flags, b| flags | QUOTE_FLAGS[b as usize]);
                assert!(Quoting::classify(&longer) == (Quoting::of_flags(&longer, flags), longer.is_ascii()), "{longer:?}");
                for prefix in ["d", "S", "l", "G", "_", "data", "DATA_", "glob"] {
                    let prefixed = format!("{prefix}{s}");
                    if Quoting::is_plainly_bare(prefixed.as_bytes()) {
                        assert!(Quoting::classify(&prefixed) == (Quoting::Bare, true), "{prefixed:?}");
                    }
                }
                let long = format!("12345678{s}12345678");
                let flags = long.bytes().fold(0, |flags, b| flags | QUOTE_FLAGS[b as usize]);
                assert!(Quoting::classify(&long) == (Quoting::of_flags(&long, flags), long.is_ascii()), "{long:?}");
            }
            let mut position = 0;
            while position < indices.len() {
                indices[position] += 1;
                if indices[position] < alphabet.len() {
                    break;
                }
                indices[position] = 0;
                position += 1;
            }
            if position == indices.len() {
                break;
            }
        }
    }

    /// normalize() as it was first written: the line endings converted, then every newline
    /// looked at for a semicolon after it.
    fn normalize_reference(data: &str) -> (String, Vec<usize>) {
        let data = data.replace("\r\n", "\n").replace('\r', "\n");
        let bytes = data.as_bytes();
        let mut result = String::new();
        let mut last_end = 0;
        let mut inserted_lines = Vec::new();
        for (newline_count, nl_pos) in bytes.iter().enumerate().filter(|(_, &b)| b == b'\n').map(|(i, _)| i).enumerate() {
            if nl_pos + 2 < bytes.len() && bytes[nl_pos + 1] == b';' && bytes[nl_pos + 2] != b'\n'
                && bytes[nl_pos + 2..].contains(&b'\n')
            {
                result.push_str(&data[last_end..nl_pos + 2]);
                result.push('\n');
                inserted_lines.push(newline_count + 2 + inserted_lines.len());
                last_end = nl_pos + 2;
            }
        }
        result.push_str(&data[last_end..]);
        (result, inserted_lines)
    }

    #[test]
    fn normalize_matches_the_reference() {
        // Every string of up to 7 of the characters which matter
        let alphabet = [b';', b'\n', b'\r', b'a'];
        for len in 0..=7u32 {
            for mut n in 0..4usize.pow(len) {
                let mut data = String::new();
                for _ in 0..len {
                    data.push(alphabet[n % 4] as char);
                    n /= 4;
                }
                let (normalized, inserted_lines) = normalize(&data);
                assert_eq!((normalized.into_owned(), inserted_lines), normalize_reference(&data), "data {:?}", data);
            }
        }
    }
}
