use std::borrow::Cow;
use std::collections::HashSet;

use pyo3::prelude::*;
use pyo3::exceptions::PyValueError;
use pyo3::ffi;
use pyo3::types::{IntoPyDict, PyList, PyString};
use pyo3::{import_exception, intern};

use crate::scan::{self, Window};
use crate::utils::{is_reserved_keyword, normalize, starts_with_ignore_case};

// Import the ParsingError exception from pynmrstar.exceptions
import_exception!(pynmrstar.exceptions, ParsingError);

// Byte classes used by the tokenizer to scan whitespace and tokens with one table lookup per byte
const CLASS_OTHER: u8 = 0;
/// Standard whitespace: space, tab, newline, carriage return, vertical tab
const CLASS_WHITESPACE: u8 = 1;
/// Form feed - whitespace, but reported as unusual
const CLASS_UNUSUAL_WHITESPACE: u8 = 2;
/// A non-ASCII byte - may begin a multi-byte Unicode whitespace character
const CLASS_NON_ASCII: u8 = 3;

static BYTE_CLASS: [u8; 256] = {
    let mut table = [CLASS_OTHER; 256];
    table[b' ' as usize] = CLASS_WHITESPACE;
    table[b'\n' as usize] = CLASS_WHITESPACE;
    table[b'\t' as usize] = CLASS_WHITESPACE;
    table[b'\r' as usize] = CLASS_WHITESPACE;
    table[0x0B] = CLASS_WHITESPACE;
    table[0x0C] = CLASS_UNUSUAL_WHITESPACE;
    let mut i = 128;
    while i < 256 {
        table[i] = CLASS_NON_ASCII;
        i += 1;
    }
    table
};

// Tokenizer state
pub struct TokenizerState<'a> {
    /// The data being tokenized, which is borrowed from the caller unless it had to be changed
    pub full_data: Cow<'a, str>,
    index: usize,
    pub line_no: usize,
    /// Line number (1-based) on which the token last returned by get_token began.
    /// line_no cannot be used for this: it is advanced past the token, and past
    /// the whitespace which follows it, so it names the token's last line - and
    /// for a token followed by a newline, the line after that.
    pub token_line: usize,
    pub last_delimiter: char,
    /// Line number (0-based) where non-standard whitespace was first encountered, if any.
    pub unusual_whitespace_line: Option<usize>,
    /// Lines this tokenizer's data gained over the file it was read from, from
    /// normalize() splitting `;content` in two. See source_line().
    inserted_lines: Vec<usize>,
    /// The classes of the bytes around index, which ordinary tokens are found with
    window: Window,
}

impl<'a> TokenizerState<'a> {
    pub fn new() -> Self {
        TokenizerState {
            full_data: Cow::Borrowed(""),
            index: 0,
            line_no: 0,
            token_line: 0,
            last_delimiter: ' ',
            unusual_whitespace_line: None,
            inserted_lines: Vec::new(),
            window: Window::none(),
        }
    }

    fn reset(&mut self) {
        self.full_data = Cow::Borrowed("");
        self.index = 0;
        self.line_no = 0;
        self.token_line = 0;
        self.last_delimiter = ' ';
        self.unusual_whitespace_line = None;
        self.inserted_lines.clear();
        self.window = Window::none();
    }

    /// Translate a line number in the data being tokenized back to the line of
    /// the file it came from. They differ only where a `;content` value was
    /// split across two lines before tokenizing; without this, every line
    /// reported after such a value would be off by one, and confidently so.
    pub fn source_line(&self, line: usize) -> usize {
        if self.inserted_lines.is_empty() {
            return line;
        }
        line - self.inserted_lines.partition_point(|&inserted| inserted < line)
    }

    fn is_standard_whitespace(b: u8) -> bool {
        matches!(b, b' ' | b'\n' | b'\t' | b'\r' | b'\x0B')
    }

    pub fn load_string(&mut self, data: Cow<'a, str>, inserted_lines: Vec<usize>) {
        self.reset();
        self.full_data = data;
        self.inserted_lines = inserted_lines;
    }

    /// Check if the byte position starts with a Unicode whitespace character.
    /// Returns the number of bytes to advance (0 if not whitespace).
    fn whitespace_len_at(s: &str, pos: usize) -> usize {
        if pos >= s.len() {
            return 0;
        }
        let b = s.as_bytes()[pos];
        // Fast path: ASCII bytes (covers >99% of NMR-STAR content)
        match BYTE_CLASS[b as usize] {
            CLASS_OTHER => 0,
            CLASS_WHITESPACE | CLASS_UNUSUAL_WHITESPACE => 1,
            _ => Self::unicode_whitespace_len_at(s, pos),
        }
    }

    /// Slow path of whitespace_len_at(), for a non-ASCII byte.
    #[cold]
    fn unicode_whitespace_len_at(s: &str, pos: usize) -> usize {
        if !s.is_char_boundary(pos) {
            return 0;
        }
        if let Some(c) = s[pos..].chars().next() {
            if c.is_whitespace() {
                return c.len_utf8();
            }
        }
        0
    }

    fn pass_whitespace(&mut self) {
        let bytes = self.full_data.as_bytes();
        let mut index = self.index;
        while index < bytes.len() {
            let b = bytes[index];
            match BYTE_CLASS[b as usize] {
                CLASS_WHITESPACE => {
                    if b == b'\n' {
                        self.line_no += 1;
                    }
                    index += 1;
                }
                CLASS_OTHER => break,
                _ => {
                    // Form feed, or a non-ASCII byte which may start Unicode whitespace
                    let len = Self::whitespace_len_at(&self.full_data, index);
                    if len == 0 {
                        break;
                    }
                    if self.unusual_whitespace_line.is_none() {
                        self.unusual_whitespace_line = Some(self.line_no);
                    }
                    index += len;
                }
            }
        }
        self.index = index;
    }

    fn check_multiline(&self, length: usize) -> bool {
        let end = (self.index + length).min(self.full_data.len());
        memchr::memchr(b'\n', &self.full_data.as_bytes()[self.index..end]).is_some()
    }

    fn update_line_number(&mut self, start_pos: usize, length: usize) {
        let end = (start_pos + length).min(self.full_data.len());
        self.line_no += memchr::memchr_iter(b'\n', &self.full_data.as_bytes()[start_pos..end]).count();
    }

    fn find_substring(&self, needle: &str, start_pos: usize) -> Option<usize> {
        if start_pos >= self.full_data.len() {
            return None;
        }
        let haystack = &self.full_data.as_bytes()[start_pos..];

        // Single-byte searches (quotes, newlines) use memchr, which is SIMD accelerated
        if needle.len() == 1 {
            return memchr::memchr(needle.as_bytes()[0], haystack);
        }

        // Two-byte searches (e.g., "\n;"): find each occurrence of the first byte with
        //  memchr, and check the byte which follows it
        if needle.len() == 2 {
            let needle_bytes = needle.as_bytes();
            let mut offset = 0;
            while let Some(found) = memchr::memchr(needle_bytes[0], &haystack[offset..]) {
                let pos = offset + found;
                if pos + 1 >= haystack.len() {
                    return None;
                }
                if haystack[pos + 1] == needle_bytes[1] {
                    return Some(pos);
                }
                offset = pos + 1;
            }
            return None;
        }

        // Fall back to str::find for longer patterns
        self.full_data[start_pos..].find(needle)
    }

    fn get_next_whitespace(&self, start_pos: usize) -> usize {
        let bytes = self.full_data.as_bytes();
        let mut pos = start_pos;
        while pos < bytes.len() {
            match BYTE_CLASS[bytes[pos] as usize] {
                CLASS_OTHER => pos += 1,
                CLASS_NON_ASCII => {
                    if Self::whitespace_len_at(&self.full_data, pos) > 0 {
                        return pos;
                    }
                    pos += 1;
                }
                _ => return pos,
            }
        }
        pos
    }

    pub fn get_token(&mut self) -> Result<Option<(usize, usize)>, String> {
        // Nearly every token is an ordinary one, which is found without looking at each byte
        let bytes = self.full_data.as_bytes();
        if let Some((start, end, _)) = scan::next_ordinary(bytes, &mut self.window, &mut self.index, &mut self.line_no) {
            self.last_delimiter = if bytes[start] == b'$' && end - start > 1 { '$' } else { ' ' };
            self.token_line = self.source_line(self.line_no + 1);
            return Ok(Some((start, end)));
        }
        // Anything else is read a byte at a time, from where the whitespace before it ended

        // Reset delimiter
        self.last_delimiter = '?';

        // Skip whitespace
        self.pass_whitespace();

        // Check if we're at the end
        if self.index >= self.full_data.len() {
            return Ok(None);
        }

        // The whitespace before the token has been passed, so line_no now names
        // the line the token starts on. Record it before the token is consumed.
        self.token_line = self.source_line(self.line_no + 1);

        let bytes = self.full_data.as_bytes();

        // Handle comments
        if bytes[self.index] == b'#' {
            if let Some(length) = self.find_substring("\n", self.index) {
                let start = self.index;
                let end = self.index + length;
                self.last_delimiter = '#';
                // The comment runs to the first newline, so that is the only newline passed
                self.line_no += 1;
                self.index += length + 1;
                return Ok(Some((start, end)));
            } else {
                // Comment at end of file with no newline
                return Ok(None);
            }
        }

        // Handle multiline values (semicolon-delimited)
        if self.index + 1 < bytes.len() && bytes[self.index] == b';' && bytes[self.index + 1] == b'\n' {
            if let Some(length) = self.find_substring("\n;", self.index) {
                // We started with a newline so count it
                self.line_no += 1;
                self.index += 2;

                let start = self.index;
                let end = self.index + length - 1;
                self.last_delimiter = ';';
                self.update_line_number(self.index, length);
                self.index += length;
                return Ok(Some((start, end)));
            } else {
                return Err("Invalid file. Semicolon-delineated value was not terminated.".to_string());
            }
        }

        // Handle single-quoted values
        if bytes[self.index] == b'\'' {
            if let Some(mut end_quote) = self.find_substring("'", self.index + 1) {
                // Make sure we don't stop for quotes not followed by whitespace
                loop {
                    let absolute_quote_pos = self.index + end_quote + 1;
                    if absolute_quote_pos + 1 < self.full_data.len() && Self::whitespace_len_at(&self.full_data, absolute_quote_pos + 1) == 0 {
                        // Search for next quote starting after this one
                        if let Some(next_relative_idx) = self.find_substring("'", absolute_quote_pos + 1) {
                            // Update end_quote to be relative to self.index + 1 (after opening quote)
                            end_quote = (absolute_quote_pos - self.index - 1) + next_relative_idx + 1;
                        } else {
                            return Err("Invalid file. Single quoted value was never terminated at end of file.".to_string());
                        }
                    } else {
                        break;
                    }
                }

                // Check for newlines
                if self.check_multiline(end_quote + 1) {
                    return Err("Invalid file. Single quoted value was not terminated on the same line it began.".to_string());
                }

                self.index += 1;
                let start = self.index;
                let end = self.index + end_quote;
                self.last_delimiter = '\'';
                // check_multiline() has made sure the value holds no newline, so the line is unchanged
                self.index += end_quote + 1;
                return Ok(Some((start, end)));
            } else {
                return Err("Invalid file. Single quoted value was not terminated.".to_string());
            }
        }

        // Handle double-quoted values
        if bytes[self.index] == b'"' {
            if let Some(mut end_quote) = self.find_substring("\"", self.index + 1) {
                // Make sure we don't stop for quotes not followed by whitespace
                loop {
                    let absolute_quote_pos = self.index + end_quote + 1;
                    if absolute_quote_pos + 1 < self.full_data.len() && Self::whitespace_len_at(&self.full_data, absolute_quote_pos + 1) == 0 {
                        // Search for next quote starting after this one
                        if let Some(next_relative_idx) = self.find_substring("\"", absolute_quote_pos + 1) {
                            // Update end_quote to be relative to self.index + 1 (after opening quote)
                            end_quote = (absolute_quote_pos - self.index - 1) + next_relative_idx + 1;
                        } else {
                            return Err("Invalid file. Double quoted value was never terminated at end of file.".to_string());
                        }
                    } else {
                        break;
                    }
                }

                // Check for newlines
                if self.check_multiline(end_quote + 1) {
                    return Err("Invalid file. Double quoted value was not terminated on the same line it began.".to_string());
                }

                self.index += 1;
                let start = self.index;
                let end = self.index + end_quote;
                self.last_delimiter = '"';
                // check_multiline() has made sure the value holds no newline, so the line is unchanged
                self.index += end_quote + 1;
                return Ok(Some((start, end)));
            } else {
                return Err("Invalid file. Double quoted value was not terminated.".to_string());
            }
        }

        // Handle normal unquoted tokens
        let end_pos = self.get_next_whitespace(self.index);
        let start = self.index;
        let end = end_pos;

        // Set delimiter for unquoted tokens
        self.last_delimiter = ' ';

        // Check if it's a reference (starts with $ and delimiter was space)
        let token_slice = &self.full_data[start..end];
        if token_slice.starts_with('$') && self.last_delimiter == ' ' && token_slice.len() > 1 {
            self.last_delimiter = '$';
        }

        // The token ends at the first whitespace, so the only newline it can pass is the one ending it
        if self.full_data.as_bytes().get(end_pos) == Some(&b'\n') {
            self.line_no += 1;
        }
        let ws_len = Self::whitespace_len_at(&self.full_data, end_pos);
        if ws_len > 0 && self.unusual_whitespace_line.is_none()
            && !Self::is_standard_whitespace(self.full_data.as_bytes()[end_pos])
        {
            self.unusual_whitespace_line = Some(self.line_no);
        }
        // Advance past the token and any trailing whitespace
        // If at end of file (ws_len=0), end_pos already equals full_data.len()
        self.index = end_pos + ws_len;
        Ok(Some((start, end)))
    }
}

/// The Python strings created for short tokens, so that equal values share one string object.
/// NMR-STAR is very repetitive - a 10 MB entry has some two million loop values, but only around
/// twelve thousand distinct ones - so this saves most of the string allocations, and their memory.
///
/// It is direct-mapped: a value replaces whichever value was in its slot. A file can therefore make
/// it miss, but never make it slow, as one keyed by a hash table could be made to.
struct StringCache {
    slots: Vec<CacheSlot>,
    shift: u32,
}

/// Aligned so that a slot is always within one cache line: the slots are read at random
#[repr(align(32))]
struct CacheSlot {
    /// The key of the token in this slot (see StringCache::key()), and the string created for it
    key: (u64, u64),
    string: Option<Py<PyString>>,
}

/// For each token length a key can hold, the bytes of its two words which belong to the token
static KEY_MASKS: [(u64, u64); 16] = {
    let mut masks = [(0u64, 0u64); 16];
    let mut len = 0;
    while len < 16 {
        masks[len] = if len < 8 {
            ((1u64 << (8 * len)) - 1, 0)
        } else if len == 8 {
            (u64::MAX, 0)
        } else {
            (u64::MAX, (1u64 << (8 * (len - 8))) - 1)
        };
        len += 1;
    }
    masks
};

impl StringCache {
    /// The longest token cached: its bytes and its length must fit in the 16 bytes of a key
    const MAX_LEN: usize = 15;

    /// A key no token has: no key has a length this large in its last byte
    const NO_KEY: (u64, u64) = (u64::MAX, u64::MAX);

    /// A cache sized for parsing data_len bytes: larger files have more distinct values, but a
    /// small file should not pay to allocate a large cache.
    fn new(data_len: usize) -> Self {
        let bits = (data_len / 64).max(1).ilog2().clamp(8, 15);
        let slots = (0..1usize << bits).map(|_| CacheSlot { key: Self::NO_KEY, string: None }).collect();
        StringCache { slots, shift: 64 - bits }
    }

    /// A token of at most MAX_LEN bytes, packed into 16 bytes: its bytes in order, padded with
    /// zeros, with its length in the last byte. Built from (overlapping) loads of whole words, as
    /// copying a variable number of bytes is relatively slow.
    #[inline]
    fn key(bytes: &[u8]) -> (u64, u64) {
        let len = bytes.len();
        let word = |at: usize| u64::from_le_bytes(bytes[at..at + 8].try_into().unwrap());
        let half = |at: usize| u32::from_le_bytes(bytes[at..at + 4].try_into().unwrap()) as u64;
        let (low, high) = match len {
            0 => (0, 0),
            1..=3 => {
                let low = bytes[0] as u64 | (bytes[len / 2] as u64) << (8 * (len / 2))
                    | (bytes[len - 1] as u64) << (8 * (len - 1));
                (low, 0)
            }
            4..=7 => (half(0) | half(len - 4) << (8 * (len - 4)), 0),
            8 => (word(0), 0),
            _ => (word(0), word(len - 8) >> (8 * (16 - len))),
        };
        (low, high | (len as u64) << 56)
    }

    /// The key() of the token of `len` bytes (at most MAX_LEN) at the start of `bytes`, for a
    /// token which is followed by enough data to read 16 bytes whatever its length. There is
    /// then no need to branch on the length, which is as good as random.
    #[inline(always)]
    fn key_within(bytes: &[u8; 16], len: usize) -> (u64, u64) {
        let low = u64::from_le_bytes(bytes[..8].try_into().unwrap());
        let high = u64::from_le_bytes(bytes[8..].try_into().unwrap());
        let (low_mask, high_mask) = KEY_MASKS[len];
        (low & low_mask, (high & high_mask) | (len as u64) << 56)
    }

    /// The Python string for a token.
    #[inline]
    fn get<'py>(&mut self, py: Python<'py>, token: &str) -> Bound<'py, PyString> {
        if token.len() > Self::MAX_LEN {
            return PyString::new(py, token);
        }
        self.get_keyed(py, Self::key(token.as_bytes()), token, 0, token.len())
    }

    /// The Python string for the token `data[start..end]`, which is at most MAX_LEN bytes and
    /// has the given key.
    #[inline(always)]
    fn get_keyed<'py>(&mut self, py: Python<'py>, key: (u64, u64), data: &str, start: usize, end: usize) -> Bound<'py, PyString> {
        // Multiply-shift hashing of each half of the key
        let hash = key.0.wrapping_mul(0x9E37_79B9_7F4A_7C15) ^ key.1.wrapping_mul(0xC2B2_AE3D_27D4_EB4F);
        let slot = &mut self.slots[(hash >> self.shift) as usize];
        if slot.key == key {
            if let Some(string) = &slot.string {
                return string.bind(py).clone();
            }
        }
        Self::fill(py, slot, key, &data[start..end])
    }

    /// Create the string of a token which is not in the cache, replacing whichever was in its slot.
    #[inline(never)]
    fn fill<'py>(py: Python<'py>, slot: &mut CacheSlot, key: (u64, u64), token: &str) -> Bound<'py, PyString> {
        let string = PyString::new(py, token);
        slot.key = key;
        slot.string = Some(string.clone().unbind());
        string
    }
}

/// A token: the position of its text in the tokenizer's data or, for the rare token whose text had
/// to be changed (embedded STAR), in ParserContext::rewritten. Kept small, as one is stored for
/// every value of a loop until the loop ends.
#[derive(Clone, Copy)]
struct TokenValue {
    start: usize,
    end: usize,
}

impl TokenValue {
    /// Set in start for a token whose text is in ParserContext::rewritten
    const REWRITTEN: usize = 1 << (usize::BITS - 1);

    fn is_rewritten(self) -> bool {
        self.start & Self::REWRITTEN != 0
    }

    fn as_str<'a>(self, full_data: &'a str, rewritten: &'a str) -> &'a str {
        if self.is_rewritten() {
            &rewritten[self.start & !Self::REWRITTEN..self.end]
        } else {
            &full_data[self.start..self.end]
        }
    }

    /// Create the Python string for this token directly from the source data, without an
    /// intermediate Rust String
    fn to_py<'py>(self, py: Python<'py>, full_data: &str, rewritten: &str, cache: &mut StringCache) -> Bound<'py, PyString> {
        cache.get(py, self.as_str(full_data, rewritten))
    }
}

/// The value above the next one of a column, which most values are equal to.
#[derive(Clone, Copy)]
struct Above {
    /// The StringCache::key() of the value, LONG_KEY if it is too long to have one, or NO_KEY
    key: (u64, u64),
    /// Its string, which the row above keeps alive
    string: *mut ffi::PyObject,
}

/// The rows of the loop being read, which are built as its values are.
///
/// Each row is a Python list, filled in place: it is not reachable from Python until the loop is
/// complete. A value equal to the one above it shares its string, as do equal short values
/// throughout the file (see StringCache) - NMR-STAR is repetitive enough that few values need a
/// string of their own.
struct LoopRows {
    /// The number of values in a row
    columns: usize,
    /// The column of the next value
    column: usize,
    /// The row being filled, when column is not 0. Owned.
    row: *mut ffi::PyObject,
    /// The complete rows. Owned.
    rows: Vec<*mut ffi::PyObject>,
    above: Vec<Above>,
    /// The text of the value above, for the columns whose Above has LONG_KEY
    above_long: Vec<TokenValue>,
    /// The last value added, for error messages
    last: Option<TokenValue>,
    /// The line the last row was read from, when rows are being read a line at a time
    line: Line,
    /// How many more times a line may be found not to be laid out as the one above it, before
    /// no more are looked at. Every line which is adds to it.
    line_attempts: usize,
    /// The values of a line which differ from those above them, in the order of their columns
    changed: Vec<Changed>,
    /// The number of rows the loop must have before its lines are next compared, and how many
    /// rows were last waited for
    line_after: usize,
    line_pause: usize,
}

/// A line of a loop which holds exactly one row, with only spaces around its values. The lines
/// after it which are as long as it is nearly always have the same values in most of their
/// columns, in the same places - software writes loops with their columns aligned - and then
/// only the parts of a line which differ from the line above need reading. Comparing the lines
/// a word at a time finds those without looking at the rest.
struct Line {
    /// Where the line starts, and its length including its newline
    start: usize,
    len: usize,
    /// Where the part of the line which belongs to each column starts: at the start of the line
    /// for the first column and at the start of its value for the others, so that a column has
    /// its value and the spaces after it. Followed by where the newline is.
    column_starts: Vec<usize>,
    /// Where the value of each column ends, with its quote if it has one
    column_ends: Vec<usize>,
    /// The column each byte of the line belongs to
    column_at: Vec<u32>,
    /// Where the text of the line's last value is
    last: (usize, usize),
}

impl Line {
    /// Bring `column_at` up to date with `column_starts`, for columns `first` to `last` (none of
    /// them the first column), all of which have moved: each starts within `from..to`, and did.
    /// The columns before and after them have not moved, so the first of those starts before
    /// `from` and the second no earlier than `to`: the bytes of `from..to` each belong to one
    /// of the columns which moved, or to the one before them.
    fn columns_moved(&mut self, first: usize, last: usize, from: usize, to: usize) {
        for column in first - 1..=last {
            let column_from = self.column_starts[column].max(from);
            let column_to = self.column_starts[column + 1].min(to);
            if column_from < column_to {
                self.column_at[column_from..column_to].fill(column as u32);
            }
        }
    }
}

/// A value of a line which differs from the one above it
#[derive(Clone, Copy)]
struct Changed {
    column: usize,
    /// Where the value starts and ends in the line, with its quotes if it has them
    at: usize,
    after: usize,
    /// Where its text is in the data
    start: usize,
    end: usize,
}


impl LoopRows {
    /// The key of a value too long for the string cache. No token has this length in its key.
    const LONG_KEY: (u64, u64) = (0, 0xFE << 56);

    fn new() -> Self {
        LoopRows {
            columns: 0,
            column: 0,
            row: std::ptr::null_mut(),
            rows: Vec::new(),
            above: Vec::new(),
            above_long: Vec::new(),
            last: None,
            line: Line { start: 0, len: 0, column_starts: Vec::new(), column_ends: Vec::new(), column_at: Vec::new(), last: (0, 0) },
            line_attempts: 0,
            changed: Vec::new(),
            line_after: 0,
            line_pause: 0,
        }
    }

    /// Discard any rows, and start a loop with the given number of columns.
    fn start(&mut self, _py: Python, columns: usize) {
        self.release();
        self.columns = columns;
        self.above.clear();
        self.above.resize(columns, Above { key: StringCache::NO_KEY, string: std::ptr::null_mut() });
        self.above_long.clear();
        self.above_long.resize(columns, TokenValue { start: 0, end: 0 });
        self.last = None;
        self.line_attempts = 16;
        self.line_after = 0;
        self.line_pause = 0;
    }

    /// Release the rows which were never added to a loop. Requires the thread to be attached to
    /// the interpreter, as it is throughout parsing.
    fn release(&mut self) {
        // SAFETY: each pointer is an owned reference to a list. A row being filled has null
        //  items, which the deallocation of a list allows.
        unsafe {
            if !self.row.is_null() {
                ffi::Py_DECREF(self.row);
            }
            for row in self.rows.drain(..) {
                ffi::Py_DECREF(row);
            }
        }
        self.row = std::ptr::null_mut();
        self.column = 0;
    }

    /// Whether any value has been added
    fn has_values(&self) -> bool {
        self.column != 0 || !self.rows.is_empty()
    }

    /// Add the next value: an ordinary token, `data[start..end]`. The value above it may be one whose
    /// text is in `rewritten`.
    #[inline(always)]
    fn push_ordinary(&mut self, py: Python, data: &str, rewritten: &str, start: usize, end: usize, cache: &mut StringCache) -> PyResult<()> {
        let bytes = data.as_bytes();
        let len = end - start;
        if len > StringCache::MAX_LEN || bytes.len() - start < 16 {
            return self.push_value(py, TokenValue { start, end }, data, rewritten, cache);
        }
        let key = StringCache::key_within(bytes[start..start + 16].try_into().unwrap(), len);
        let above = &mut self.above[self.column];
        let string = if above.key == key {
            // SAFETY: the string is that of the value above, which is in the row above
            unsafe { ffi::Py_INCREF(above.string) };
            above.string
        } else {
            let string = cache.get_keyed(py, key, data, start, end).into_ptr();
            *above = Above { key, string };
            string
        };
        self.push_string(py, string)
    }

    /// Add the next value, whatever kind of token it is.
    fn push_value(&mut self, py: Python, value: TokenValue, data: &str, rewritten: &str, cache: &mut StringCache) -> PyResult<()> {
        let text = value.as_str(data, rewritten);
        let above = self.above[self.column];
        let key = if text.len() <= StringCache::MAX_LEN { StringCache::key(text.as_bytes()) } else { Self::LONG_KEY };
        let same = above.key == key
            && (key != Self::LONG_KEY || self.above_long[self.column].as_str(data, rewritten) == text);
        let string = if same {
            // SAFETY: the string is that of the value above, which is in the row above
            unsafe { ffi::Py_INCREF(above.string) };
            above.string
        } else {
            let string = if key == Self::LONG_KEY {
                self.above_long[self.column] = value;
                PyString::new(py, text).into_ptr()
            } else {
                cache.get_keyed(py, key, text, 0, text.len()).into_ptr()
            };
            self.above[self.column] = Above { key, string };
            string
        };
        self.last = Some(value);
        self.push_string(py, string)
    }

    /// Add the next value, given an owned reference to its string.
    #[inline(always)]
    fn push_string(&mut self, py: Python, string: *mut ffi::PyObject) -> PyResult<()> {
        if self.column == 0 {
            // SAFETY: the thread is attached to the interpreter
            let row = unsafe { ffi::PyList_New(self.columns as ffi::Py_ssize_t) };
            if row.is_null() {
                // SAFETY: the reference is owned, and is not used again
                unsafe { ffi::Py_DECREF(string) };
                return Err(PyErr::fetch(py));
            }
            self.row = row;
        }
        // SAFETY: row is a new list of `columns` items, of which item `column` (which is less
        //  than `columns`) has not been set
        unsafe { ffi::PyList_SET_ITEM(self.row, self.column as ffi::Py_ssize_t, string) };
        self.column += 1;
        if self.column == self.columns {
            self.rows.push(self.row);
            self.row = std::ptr::null_mut();
            self.column = 0;
        }
        Ok(())
    }

    /// Read the rows of the lines which follow the row just completed, for as long as each is
    /// laid out as the line above it. The last value of the row is `data[last_start..last_end]`.
    /// Returns the number of lines read, the last of which is then `self.line`.
    #[inline]
    fn read_lines(&mut self, py: Python, data: &str, last_start: usize, last_end: usize, cache: &mut StringCache) -> PyResult<usize> {
        let bytes = data.as_bytes();
        self.line_attempts -= 1;
        // Only spaces may follow the row on its line, and the next line must be as long
        let mut newline = last_end;
        while bytes.get(newline) == Some(&b' ') {
            newline += 1;
        }
        if bytes.get(newline) != Some(&b'\n') {
            return Ok(0);
        }
        let Some(before) = memchr::memrchr(b'\n', &bytes[..last_start]) else { return Ok(0) };
        let start = before + 1;
        let len = newline + 1 - start;
        if bytes.get(newline + len) != Some(&b'\n') {
            return Ok(0);
        }

        // The row must be all there is on the line. As the line ends with the row's last value,
        //  it is if the line has as many values as a row has.
        let line = &mut self.line;
        line.column_starts.clear();
        line.column_ends.clear();
        line.column_at.clear();
        let mut pos = start;
        loop {
            while bytes[pos] == b' ' {
                pos += 1;
            }
            if pos == newline {
                break;
            }
            let column = line.column_starts.len();
            let Some((_, _, after)) = line_value(bytes, pos).filter(|_| column < self.columns) else { return Ok(0) };
            line.column_at.resize(if column == 0 { 0 } else { pos - start }, column.wrapping_sub(1) as u32);
            line.column_starts.push(if column == 0 { 0 } else { pos - start });
            line.column_ends.push(after - start);
            pos = after;
        }
        if line.column_starts.len() != self.columns {
            return Ok(0);
        }
        line.column_at.resize(len - 1, self.columns as u32 - 1);
        line.column_starts.push(len - 1);
        line.start = start;
        line.len = len;
        line.last = (last_start, last_end);

        // Reading a value which differs costs more than reading it as the tokenizer does, and
        //  more again when which of the values differ changes from line to line, which the
        //  processor can not then predict. So when too many do, which is measured over a number
        //  of lines, the lines are left to the tokenizer for a while.
        const WINDOW: usize = 32;
        let mut lines = 0;
        // The values which differed, and the columns which differed in one line and not the next
        let (mut differed, mut swapped) = (0, 0);
        let mut columns_above = 0u64;
        while self.read_line(py, data, cache)? {
            lines += 1;
            let columns = self.changed.iter().fold(0u64, |columns, changed| columns | 1 << (changed.column % 64));
            differed += self.changed.len();
            swapped += (columns ^ columns_above).count_ones() as usize;
            columns_above = columns;
            if lines % WINDOW == 0 {
                // Measured, comparing lines is slower when some two fifths of the values differ
                //  and they are in the same columns of every line, and when a fifth do in
                //  columns picked at random
                if (2 * differed + swapped) * 5 > 4 * self.columns * WINDOW {
                    self.line_pause = (self.line_pause * 2).max(256);
                    self.line_after = self.rows.len() + self.line_pause;
                    break;
                }
                (differed, swapped) = (0, 0);
            }
        }
        self.line_attempts += lines;
        Ok(lines)
    }

    /// Read a row from the line after `self.line`, if it is as long and each part of it which
    /// differs has as many values as the same part of that line - and it then becomes
    /// `self.line`. If not, returns false, and no row has been added.
    #[inline(always)]
    fn read_line(&mut self, py: Python, data: &str, cache: &mut StringCache) -> PyResult<bool> {
        let bytes = data.as_bytes();
        let len = self.line.len;
        let start = self.line.start + len;
        if bytes.len() - start < len || bytes[start + len - 1] != b'\n' {
            return Ok(false);
        }
        let above = &bytes[start - len..start];
        let line = &bytes[start..start + len];
        let word = |bytes: &[u8], at: usize| u64::from_le_bytes(bytes[at..at + 8].try_into().unwrap());
        let column_starts = &self.line.column_starts[..];

        // Find the values which differ, without changing anything until the whole line is known
        //  to be a row
        self.changed.clear();
        // The line is the same as the one above, or has been read, up to here. (The newline, which
        //  is the same, belongs to no column.)
        let mut at = 0;
        while at < len - 1 {
            // The first byte from there which differs from the line above, a word at a time. The
            //  last word of a line starts before `at` if it has to, to be within the line.
            let (word_at, differs) = if len >= 8 {
                let word_at = at.min(len - 8);
                (word_at, word(above, word_at) ^ word(line, word_at))
            } else {
                (0, (0..len).fold(0, |differs, i| differs | ((above[i] ^ line[i]) as u64) << (8 * i)))
            };
            let differs = differs & (u64::MAX << (8 * (at - word_at)));
            if differs == 0 {
                at = word_at + 8;
                continue;
            }
            let differs_at = word_at + differs.trailing_zeros() as usize / 8;

            // Read the values from the column which differs, up to where a value next starts
            //  where one does in the line above. Up to there, there must be as many values as
            //  the line above has: a value may be longer than the one above it and so start
            //  earlier or end later, as long as the line gets back in step.
            let differs_in = self.line.column_at[differs_at] as usize;
            let differs_after_value = differs_at > self.line.column_ends[differs_in];

            // Most often only that column's value differs, and the next one starts where the one
            //  above it does. Where that is is known without reading the value, so the processor
            //  can be comparing what follows while it does.
            if !differs_after_value {
                let next_start = column_starts[differs_in + 1];
                let value_at = skip_spaces(bytes, start + column_starts[differs_in]);
                if let Some((value_start, value_end, after)) = line_value(bytes, value_at) {
                    if skip_spaces(bytes, after) == start + next_start {
                        self.changed.push(Changed {
                            column: differs_in, at: value_at - start, after: after - start, start: value_start, end: value_end,
                        });
                        at = next_start;
                        continue;
                    }
                }
            }

            // If only the spaces after the column's value differ, the next value starts there
            let (first, mut pos) = if differs_after_value {
                (differs_in + 1, start + differs_at)
            } else {
                (differs_in, start + column_starts[differs_in])
            };
            let mut column = first;
            loop {
                pos = skip_spaces(bytes, pos);
                if column != first && pos - start == column_starts[column] {
                    break;
                }
                if column == self.columns {
                    return Ok(false);
                }
                let Some((value_start, value_end, after)) = line_value(bytes, pos) else { return Ok(false) };
                self.changed.push(Changed { column, at: pos - start, after: after - start, start: value_start, end: value_end });
                column += 1;
                pos = after;
            }
            // (Which is after the byte which differs, as that is in the first of the columns read)
            at = pos - start;
        }

        // The row is the strings of the row above, but for the values which differ
        // SAFETY: the thread is attached to the interpreter. The list is new, and each of its
        //  items is set once, to an owned reference. The string above each column is in the row
        //  above, which keeps it alive.
        unsafe {
            let row = ffi::PyList_New(self.columns as ffi::Py_ssize_t);
            if row.is_null() {
                return Err(PyErr::fetch(py));
            }
            let strings_above = |row: *mut ffi::PyObject, above: &[Above], columns: std::ops::Range<usize>| {
                for column in columns {
                    ffi::Py_INCREF(above[column].string);
                    ffi::PyList_SET_ITEM(row, column as ffi::Py_ssize_t, above[column].string);
                }
            };
            let mut next = 0;
            // The columns in a row whose values start in different places from the ones above
            //  them: the first and last, and the part of the line in which they start or started
            let mut moved: Option<(usize, usize, usize, usize)> = None;
            for &Changed { column, at, after, start: value_start, end: value_end } in &self.changed {
                strings_above(row, &self.above, next..column);
                next = column + 1;
                let string = if value_end - value_start > StringCache::MAX_LEN {
                    self.above[column].key = Self::LONG_KEY;
                    self.above_long[column] = TokenValue { start: value_start, end: value_end };
                    PyString::new(py, &data[value_start..value_end]).into_ptr()
                } else {
                    let key = match bytes.get(value_start..value_start + 16) {
                        Some(following) => StringCache::key_within(following.try_into().unwrap(), value_end - value_start),
                        None => StringCache::key(&bytes[value_start..value_end]),
                    };
                    self.above[column].key = key;
                    cache.get_keyed(py, key, data, value_start, value_end).into_ptr()
                };
                self.above[column].string = string;
                ffi::PyList_SET_ITEM(row, column as ffi::Py_ssize_t, string);

                // The value may start and end in different places from the one above it
                self.line.column_ends[column] = after;
                let was_at = self.line.column_starts[column];
                if column != 0 && at != was_at {
                    self.line.column_starts[column] = at;
                    let (from, to) = (at.min(was_at), at.max(was_at));
                    moved = Some(match moved {
                        Some((first, last, moved_from, moved_to)) if last + 1 == column => {
                            (first, column, moved_from.min(from), moved_to.max(to))
                        }
                        Some((first, last, moved_from, moved_to)) => {
                            self.line.columns_moved(first, last, moved_from, moved_to);
                            (column, column, from, to)
                        }
                        None => (column, column, from, to),
                    });
                }
            }
            if let Some((first, last, moved_from, moved_to)) = moved {
                self.line.columns_moved(first, last, moved_from, moved_to);
            }
            strings_above(row, &self.above, next..self.columns);
            self.rows.push(row);
        }
        self.line.last = match self.changed.last() {
            Some(changed) if changed.column + 1 == self.columns => (changed.start, changed.end),
            _ => (self.line.last.0 + len, self.line.last.1 + len),
        };
        self.line.start = start;
        Ok(true)
    }

    /// Move the complete rows into a Python list.
    fn take<'py>(&mut self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        // SAFETY: the list is new, and each of its items is set once, to an owned reference
        unsafe {
            let list = Bound::from_owned_ptr_or_err(py, ffi::PyList_New(self.rows.len() as ffi::Py_ssize_t))?;
            for (index, row) in self.rows.drain(..).enumerate() {
                ffi::PyList_SET_ITEM(list.as_ptr(), index as ffi::Py_ssize_t, row);
            }
            Ok(list.cast_into_unchecked())
        }
    }
}

/// Where the spaces from `pos` end. There must be something other than a space after them.
#[inline(always)]
fn skip_spaces(bytes: &[u8], mut pos: usize) -> usize {
    // There are a different number of spaces each time, which is found without a branch on each
    while let Some(word) = bytes.get(pos..pos + 8) {
        let not_spaces = u64::from_le_bytes(word.try_into().unwrap()) ^ (u64::MAX / 0xFF * b' ' as u64);
        if not_spaces != 0 {
            return pos + not_spaces.trailing_zeros() as usize / 8;
        }
        pos += 8;
    }
    while bytes[pos] == b' ' {
        pos += 1;
    }
    pos
}

/// The value which starts at `start`, in a line being read by LoopRows::read_line(). Returns
/// where its text is and where the value ends, if it is a value which can be read without the
/// tokenizer: not a keyword, a comment, or anything else which is not simply a value, and
/// followed by a space or by a newline.
#[inline(always)]
fn line_value(bytes: &[u8], start: usize) -> Option<(usize, usize, usize)> {
    let first = bytes[start];
    if first == b'\'' || first == b'"' {
        // A quoted value ends at the first quote which is followed by whitespace
        let mut pos = start + 1;
        loop {
            let byte = *bytes.get(pos)?;
            pos += 1;
            if byte == b'\n' {
                return None;
            }
            if byte == first {
                match *bytes.get(pos)? {
                    b' ' | b'\n' => break,
                    // Other whitespace, or what may be Unicode whitespace, is for the tokenizer
                    after if scan::stops_token(after) => return None,
                    _ => {}
                }
            }
        }
        let (text_start, text_end) = (start + 1, pos - 1);
        // An empty value, and a quoted stop_, are for the tokenizer and what follows it
        if text_start == text_end || (text_end - text_start == 5 && bytes[text_end - 1] == b'_') {
            return None;
        }
        Some((text_start, text_end, pos))
    } else {
        let flags = scan::TOKEN_START[first as usize];
        if flags & (scan::START_SPECIAL | scan::START_UNDERSCORE) != 0 {
            return None;
        }
        // Most values are shorter than a word, in which the first byte which could end a value
        //  is found at once: one which is not a printable ASCII character
        const ONES: u64 = u64::MAX / 0xFF;
        let mut end = start;
        while let Some(word) = bytes.get(end..end + 8) {
            let word = u64::from_le_bytes(word.try_into().unwrap());
            // Bytes less than 0x21 (the lowest of them exactly), and bytes of 0x80 and above
            let stops = ((word.wrapping_sub(ONES * 0x21) & !word) | word) & (ONES * 0x80);
            if stops != 0 {
                end += stops.trailing_zeros() as usize / 8;
                break;
            }
            end += 8;
        }
        loop {
            let byte = *bytes.get(end)?;
            if byte <= b' ' || byte >= 0x80 {
                // Other whitespace, a control character, or what may be Unicode whitespace is
                //  for the tokenizer
                if byte != b' ' && byte != b'\n' {
                    return None;
                }
                break;
            }
            end += 1;
        }
        // Every keyword ends with an underscore
        if end == start || (flags & scan::START_KEYWORD != 0 && bytes[end - 1] == b'_') {
            return None;
        }
        Some((start, end, end))
    }
}

impl Drop for LoopRows {
    fn drop(&mut self) {
        self.release();
    }
}

/// A set of names - of tags, which split_simple_tag() accepted - compared as Python compares
/// their str.lower(): as these are ASCII, without regard to the case of their letters.
///
/// A saveframe or loop has few enough tags that looking through a hash of each is quicker than
/// a hash table, which is only built for one with a great many.
struct NameSet {
    /// A hash of each name, and where the name is in the data
    hashes: Vec<u64>,
    spans: Vec<(usize, usize)>,
    /// The names in lowercase, once there are more than LINEAR_MAX
    table: HashSet<Vec<u8>>,
}

impl NameSet {
    const LINEAR_MAX: usize = 128;

    fn new() -> Self {
        NameSet { hashes: Vec::new(), spans: Vec::new(), table: HashSet::new() }
    }

    fn clear(&mut self) {
        self.hashes.clear();
        self.spans.clear();
        self.table.clear();
    }

    fn len(&self) -> usize {
        self.spans.len()
    }

    /// A hash which names differing only in the case of their letters share
    fn hash(name: &[u8]) -> u64 {
        // Setting this bit turns an uppercase letter into its lowercase
        const LOWER: u64 = 0x2020_2020_2020_2020;
        let mut hash = name.len() as u64;
        let mut chunks = name.chunks_exact(8);
        for chunk in &mut chunks {
            let word = u64::from_le_bytes(chunk.try_into().unwrap()) | LOWER;
            hash = (hash.rotate_left(5) ^ word).wrapping_mul(0x9E37_79B9_7F4A_7C15);
        }
        let mut last = [0u8; 8];
        last[..chunks.remainder().len()].copy_from_slice(chunks.remainder());
        (hash.rotate_left(5) ^ (u64::from_le_bytes(last) | LOWER)).wrapping_mul(0x9E37_79B9_7F4A_7C15)
    }

    /// Add the name `data[start..end]`. Returns false, without adding it, if the set has it.
    fn insert(&mut self, data: &[u8], start: usize, end: usize) -> bool {
        let name = &data[start..end];
        if self.spans.len() < Self::LINEAR_MAX {
            let hash = Self::hash(name);
            for (other_hash, &(other_start, other_end)) in self.hashes.iter().zip(&self.spans) {
                if *other_hash == hash && data[other_start..other_end].eq_ignore_ascii_case(name) {
                    return false;
                }
            }
            self.hashes.push(hash);
        } else {
            if self.table.is_empty() {
                self.table.extend(self.spans.iter().map(|&(start, end)| data[start..end].to_ascii_lowercase()));
            }
            if !self.table.insert(name.to_ascii_lowercase()) {
                return false;
            }
        }
        self.spans.push((start, end));
        true
    }
}

struct ParserContext<'a> {
    tokenizer: TokenizerState<'a>,
    line_number: usize,
    delimiter: char,
    token: Option<(usize, usize)>,
    processed_token: Option<String>,  // For rare cases where we need to process the token
    entry: Py<PyAny>,
    current_saveframe: Option<Py<PyAny>>,
    current_loop: Option<Py<PyAny>>,
    /// The rows of the loop being read
    rows: LoopRows,
    /// The text of the tokens which had to be changed, which TokenValues can refer to
    rewritten: String,
    in_loop: bool,
    raise_parse_warnings: bool,
    _convert_data_types: bool,
    _schema: Option<Py<PyAny>>,
    /// Saveframe._for_parser and Loop._for_parser, which create the objects to read into
    new_saveframe: Py<PyAny>,
    new_loop: Py<PyAny>,
    source: Py<PyString>,
    add_tags_kwargs: Py<PyAny>,
    add_data_kwargs: Py<PyAny>,
    current_loop_tags_len: usize,
    warned_unusual_whitespace: bool,
    // The entry's saveframe list, and the names of the saveframes in it. Saveframes are
    // appended directly, as Entry.add_saveframe() checks for duplicate names by building a
    // dictionary of every saveframe - O(n^2) over a whole file.
    frame_list: Py<PyList>,
    saveframe_names: HashSet<String>,
    // The string members of definitions.NULL_VALUES, which can't be tag names. None if it has
    // members other than strings and None, which disables adding tags without Python.
    null_tag_names: Option<Vec<String>>,
    // State of the current saveframe, for add_saveframe_tags_fast(). Only reliable while every
    // tag of the saveframe has been added that way, which sf_fast_path tracks.
    sf_fast_path: bool,
    sf_name: String,
    sf_tag_prefix: Option<String>,
    sf_tags: NameSet,
    // The tags of the loop being read
    loop_tags: NameSet,
    // The lowercased categories of the current saveframe's loops, for the duplicate check
    //  Saveframe.add_loop() would make. Its check builds Saveframe.loop_dict, a dictionary of
    //  every loop in the saveframe - O(n^2) over a saveframe with many loops.
    sf_loop_categories: HashSet<String>,
    string_cache: StringCache,
}

impl<'a> ParserContext<'a> {
    fn new(py: Python, entry: Py<PyAny>, source: String, raise_parse_warnings: bool,
           convert_data_types: bool, schema: Option<Py<PyAny>>, tokenizer: TokenizerState<'a>) -> PyResult<Self> {
        // Cache module/class lookups at initialization
        let saveframe_mod = py.import("pynmrstar.saveframe")?;
        let new_saveframe = saveframe_mod.getattr("Saveframe")?.getattr("_for_parser")?.into();

        let loop_mod = py.import("pynmrstar.loop")?;
        let new_loop = loop_mod.getattr("Loop")?.getattr("_for_parser")?.into();

        // Pre-create reusable dictionaries for kwargs

        let add_tags_kwargs = if let Some(schema) = &schema {
            [
                ("convert_data_types", convert_data_types.into_pyobject(py)?.to_owned().into_any().unbind()),
                ("schema", schema.clone_ref(py))
            ].into_py_dict(py)?.into()
        } else {
            [("convert_data_types", convert_data_types.into_pyobject(py)?.to_owned().into_any().unbind())]
                .into_py_dict(py)?.into()
        };

        let add_data_kwargs = if let Some(schema) = &schema {
            [
                ("rearrange", true.into_pyobject(py)?.to_owned().into_any().unbind()),
                ("convert_data_types", convert_data_types.into_pyobject(py)?.to_owned().into_any().unbind()),
                ("schema", schema.clone_ref(py))
            ].into_py_dict(py)?.into()
        } else {
            [
                ("rearrange", true.into_pyobject(py)?.to_owned().into_any().unbind()),
                ("convert_data_types", convert_data_types.into_pyobject(py)?.to_owned().into_any().unbind())
            ].into_py_dict(py)?.into()
        };

        let frame_list = entry.bind(py).getattr("_frame_list")?.cast_into::<PyList>()?;
        let mut saveframe_names = HashSet::new();
        for frame in frame_list.iter() {
            if let Ok(name) = frame.getattr("name")?.extract::<String>() {
                saveframe_names.insert(name);
            }
        }

        let mut null_tag_names = Some(Vec::new());
        for value in py.import("pynmrstar.definitions")?.getattr("NULL_VALUES")?.try_iter()? {
            let value = value?;
            if value.is_none() {
                continue;
            }
            match value.cast_exact::<PyString>() {
                Ok(s) => null_tag_names.as_mut().unwrap().push(s.to_str()?.to_string()),
                Err(_) => {
                    null_tag_names = None;
                    break;
                }
            }
        }

        Ok(ParserContext {
            frame_list: frame_list.unbind(),
            saveframe_names,
            null_tag_names,
            sf_fast_path: false,
            sf_name: String::new(),
            sf_tag_prefix: None,
            sf_tags: NameSet::new(),
            loop_tags: NameSet::new(),
            sf_loop_categories: HashSet::new(),
            string_cache: StringCache::new(tokenizer.full_data.len()),
            tokenizer,
            line_number: 0,
            delimiter: ' ',
            token: None,
            processed_token: None,
            entry,
            current_saveframe: None,
            current_loop: None,
            rows: LoopRows::new(),
            rewritten: String::new(),
            in_loop: false,
            source: PyString::new(py, &source).unbind(),
            raise_parse_warnings,
            _convert_data_types: convert_data_types,
            _schema: schema,
            new_saveframe,
            new_loop,
            add_tags_kwargs,
            add_data_kwargs,
            current_loop_tags_len: 0,
            warned_unusual_whitespace: false,
        })
    }

    fn get_token(&mut self, py: Python) -> PyResult<bool> {
        // Clear any previous processed token
        self.processed_token = None;

        // Get token and skip comments
        loop {
            match self.tokenizer.get_token() {
                Ok(Some((start, end))) => {
                    if self.tokenizer.last_delimiter != '#' {
                        let token_str = &self.tokenizer.full_data[start..end];

                        // Handle embedded STAR unwrapping for semicolon-delimited tokens
                        if self.tokenizer.last_delimiter == ';' && token_str.starts_with("\n   ") {
                            let mut shift_over = true;
                            let lines: Vec<&str> = token_str.split('\n').collect();

                            for line in &lines[1..] {  // Skip first empty line
                                if !line.is_empty() && !line.starts_with("   ") {
                                    shift_over = false;
                                    break;
                                }
                            }

                            if shift_over && token_str.contains("\n   ;") {
                                // Process the string and store it separately
                                let mut processed = token_str.trim_end_matches('\n').to_string();
                                processed = processed.replace("\n   ", "\n");
                                self.processed_token = Some(processed);
                            }
                        }

                        self.token = Some((start, end));
                        self.line_number = self.tokenizer.token_line;
                        self.delimiter = self.tokenizer.last_delimiter;

                        // Check for unusual whitespace (warn/raise once per file)
                        if !self.warned_unusual_whitespace {
                            if let Some(line) = self.tokenizer.unusual_whitespace_line {
                                self.warned_unusual_whitespace = true;
                                let line = self.tokenizer.source_line(line + 1);
                                let msg = "Non-standard whitespace character found. \
                                           Only standard whitespace characters (space, tab, newline, \
                                           vertical tab, carriage return) are expected in NMR-STAR files.";
                                if self.raise_parse_warnings {
                                    // The line the whitespace is on, which need not be the
                                    // line of the token being read when it is noticed.
                                    return Err(parsing_error(msg, line));
                                } else {
                                    let logging = py.import("logging")?;
                                    let logger = logging.call_method1("getLogger", ("pynmrstar",))?;
                                    logger.call_method1("warning", (format!("{} Found on line {}.", msg, line),))?;
                                }
                            }
                        }

                        return Ok(true);
                    }
                    // If it's a comment, continue to get the next token
                }
                Ok(None) => {
                    self.token = None;
                    return Ok(false);
                }
                Err(e) => return Err(ParsingError::new_err((e, self.tokenizer.token_line))),
            }
        }
    }

    fn token_str(&self) -> &str {
        // Return processed token if available
        if let Some(ref processed) = self.processed_token {
            processed
        } else if let Some((start, end)) = self.token {
            &self.tokenizer.full_data[start..end]
        } else {
            ""
        }
    }

    /// The current token, as a TokenValue which stays valid as further tokens are read.
    fn token_value(&mut self) -> TokenValue {
        if let Some(processed) = &self.processed_token {
            let start = self.rewritten.len();
            self.rewritten.push_str(processed);
            TokenValue { start: start | TokenValue::REWRITTEN, end: self.rewritten.len() }
        } else if let Some((start, end)) = self.token {
            TokenValue { start, end }
        } else {
            TokenValue { start: 0, end: 0 }
        }
    }

    fn raise_error(&self, message: &str) -> PyErr {
        parsing_error(message, self.line_number)
    }
}

/// Build a ParsingError against a line of the file.
///
/// ParsingError takes (message, line_number=None) and renders the line itself,
/// so the caller gets it as an attribute rather than glued into the message
/// text. Line 0 means no token has been read yet, so there is no line to name.
fn parsing_error(message: &str, line_number: usize) -> PyErr {
    if line_number == 0 {
        ParsingError::new_err(message.to_string())
    } else {
        ParsingError::new_err((message.to_string(), line_number))
    }
}

/// The number of tags currently held by a Saveframe or a Loop.
fn tag_count(py: Python, object: &Py<PyAny>) -> PyResult<usize> {
    object.getattr(py, "tags")?.bind(py).len()
}

/// The message carried by a Python exception.
fn error_message(py: Python, error: &PyErr) -> String {
    match error.value(py).str() {
        Ok(message) => message.to_string(),
        Err(_) => error.to_string(),
    }
}

/// Attach the right line number to a failure raised while adding a batch of tags.
///
/// Tags are read one at a time but handed to Python in batches, so by the time
/// one is rejected the tokenizer has moved on to whatever ended the batch. The
/// batch is added one tag at a time and stops at the first failure, so the
/// number of tags that landed is the index of the offending one within the
/// batch - and the line each was read from was recorded as it was read.
fn locate_failed_tag(py: Python, error: PyErr, object: &Py<PyAny>,
                     tags_before: usize, lines: &[usize]) -> PyErr {
    if !error.is_instance_of::<pyo3::exceptions::PyValueError>(py) {
        return error;
    }
    let added = match tag_count(py, object) {
        Ok(after) if after >= tags_before => after - tags_before,
        _ => return error,
    };
    match lines.get(added) {
        Some(line) => parsing_error(&error_message(py, &error), *line),
        None => error,
    }
}

fn parse_initial(py: Python, ctx: &mut ParserContext) -> PyResult<()> {
    // Get first token
    if !ctx.get_token(py)? {
        return Err(ctx.raise_error("Empty file"));
    }

    let token = ctx.token_str();

    // Validate data_ token
    if !starts_with_ignore_case(token, "data_") {
        return Err(ctx.raise_error(&format!(
            "Invalid file. NMR-STAR files must start with 'data_' followed by the data name. \
             Did you accidentally select the wrong file? Your file started with '{}'.",
            token
        )));
    }

    if token.len() < 6 {
        return Err(ctx.raise_error(
            "'data_' must be followed by data name. Simply 'data_' is not allowed."
        ));
    }

    if ctx.delimiter != ' ' {
        return Err(ctx.raise_error("The data_ keyword may not be quoted or semicolon-delimited."));
    }

    // Set entry_id
    let entry_id = &token[5..];
    ctx.entry.setattr(py, "_entry_id", entry_id)?;

    Ok(())
}

fn parse_entry_body(py: Python, ctx: &mut ParserContext) -> PyResult<()> {
    while ctx.get_token(py)? {
        let token = ctx.token_str();

        if !starts_with_ignore_case(token, "save_") {
            return Err(ctx.raise_error(&format!(
                "Only 'save_NAME' is valid in the body of a NMR-STAR file. Found '{}'.",
                token
            )));
        }

        if token.len() < 6 {
            return Err(ctx.raise_error(
                "'save_' must be followed by saveframe name. You have a 'save_' tag which is \
                 illegal without a specified saveframe name."
            ));
        }

        if ctx.delimiter != ' ' {
            return Err(ctx.raise_error("The save_ keyword may not be quoted or semicolon-delimited."));
        }

        // Create the saveframe, as Saveframe.from_scratch() would
        let name = token[5..].to_string();
        let saveframe = ctx.new_saveframe.bind(py).call1((name.as_str(), ctx.source.bind(py)))?;

        // Equivalent to Entry.add_saveframe(), with the duplicate name check done in O(1)
        if ctx.saveframe_names.contains(&name) {
            return Err(PyValueError::new_err(format!(
                "Cannot add a saveframe with name '{}' since a saveframe with that name already exists in the entry.",
                name
            )));
        }
        ctx.frame_list.bind(py).append(&saveframe)?;
        ctx.saveframe_names.insert(name.clone());
        ctx.current_saveframe = Some(saveframe.into());

        // Tags can be added without Python unless they need converting using the schema
        ctx.sf_fast_path = !ctx._convert_data_types && ctx.null_tag_names.is_some();
        ctx.sf_name = name;
        ctx.sf_tag_prefix = None;
        ctx.sf_tags.clear();
        ctx.sf_loop_categories.clear();

        // Parse saveframe body
        parse_saveframe_body(py, ctx)?;
    }

    Ok(())
}

/// Split a tag into its category and tag name, if it is a tag which Loop.add_tag() and
/// Saveframe.add_tag() would store without changing it or raising an error: printable ASCII
/// (so without whitespace, and lowercased the same way by Python and Rust), a category starting
/// with '_', exactly one '.', and a tag name which is not null-equivalent. Returns the position
/// of the '.'.
fn split_simple_tag(tag: &str, null_tag_names: &[String]) -> Option<usize> {
    let bytes = tag.as_bytes();
    if bytes.first() != Some(&b'_') {
        return None;
    }
    let (mut printable, mut dots, mut dot) = (true, 0usize, 0usize);
    for (index, &byte) in bytes.iter().enumerate() {
        printable &= (0x21..=0x7E).contains(&byte);
        if byte == b'.' {
            dots += 1;
            dot = index;
        }
    }
    if !printable || dots != 1 {
        return None;
    }
    let name = &tag[dot + 1..];
    if name.is_empty() || null_tag_names.iter().any(|null| null == name) {
        return None;
    }
    Some(dot)
}

/// Add tags to a newly created loop directly, rather than through Loop.add_tag(), when they are
/// all tags which Loop.add_tag() would accept unchanged (see split_simple_tag()) with a single
/// category and no duplicates. The result is the same: the category is set from the first tag,
/// and the tag names are stored without it.
///
/// Returns where the category is in the data. Returns None, having changed nothing, if any tag
/// needs the full handling of Loop.add_tag() - which includes every tag it would reject, so
/// errors are always raised by Python.
fn add_loop_tags_fast(py: Python, ctx: &mut ParserContext, tags: &[(TokenValue, usize)]) -> PyResult<Option<(usize, usize)>> {
    let ParserContext { tokenizer, null_tag_names, loop_tags, string_cache, current_loop, .. } = ctx;
    let Some(null_tag_names) = null_tag_names else { return Ok(None) };
    let data: &str = &tokenizer.full_data;

    let mut category: Option<(usize, usize)> = None;
    loop_tags.clear();
    for (tag, _) in tags {
        if tag.is_rewritten() {
            return Ok(None);
        }
        let Some(dot) = split_simple_tag(tag.as_str(data, ""), null_tag_names) else { return Ok(None) };
        let tag_category = (tag.start, tag.start + dot);
        match category {
            None => category = Some(tag_category),
            Some((start, end)) if !data[start..end].eq_ignore_ascii_case(&data[tag_category.0..tag_category.1]) => return Ok(None),
            _ => {}
        }
        if !loop_tags.insert(data.as_bytes(), tag.start + dot + 1, tag.end) {
            return Ok(None);
        }
    }
    let Some((start, end)) = category else { return Ok(None) };

    // The category is one its setter would accept, so it is stored as the setter would store it
    let loop_obj = current_loop.as_ref().unwrap().bind(py);
    let names = PyList::new(py, loop_tags.spans.iter().map(|&(start, end)| string_cache.get(py, &data[start..end])))?;
    loop_obj.setattr(intern!(py, "_category"), &data[start..end])?;
    loop_obj.setattr(intern!(py, "_tags"), names)?;
    loop_obj.setattr(intern!(py, "_lc_tags_cache"), py.None())?;
    Ok(category)
}

/// Add a batch of tags to the current saveframe directly, rather than through
/// Saveframe.add_tags(), when they are all tags which Saveframe.add_tag() would accept unchanged:
/// see split_simple_tag(), plus the saveframe's tag prefix, no duplicates, and an Sf_framecode
/// matching the saveframe name. The result is the same: the tag prefix is set from the first
/// tag, Sf_category sets the category, and each tag is stored as [name, value].
///
/// Returns false, having changed nothing, if any tag needs the full handling of
/// Saveframe.add_tag() - which includes every tag it would reject or warn about, so those are
/// always handled by Python. The rest of the saveframe's tags then go through Python as well.
fn add_saveframe_tags_fast(py: Python, ctx: &mut ParserContext, pending: &[(TokenValue, TokenValue, usize)]) -> PyResult<bool> {
    let ParserContext {
        tokenizer, rewritten, string_cache, null_tag_names, current_saveframe,
        sf_fast_path, sf_name, sf_tag_prefix, sf_tags, ..
    } = ctx;
    if !*sf_fast_path {
        return Ok(false);
    }
    let data: &str = &tokenizer.full_data;
    let rewritten: &str = rewritten;
    let null_tag_names = null_tag_names.as_deref().unwrap_or(&[]);

    // Check every tag before changing anything but the set of names, which is not used
    //  again for this saveframe if any tag is not accepted
    let first_name = sf_tags.len();
    let mut prefix: Option<&str> = sf_tag_prefix.as_deref();
    let mut category_value: Option<TokenValue> = None;
    let mut accepted = true;
    for (tag, value, _) in pending {
        if tag.is_rewritten() {
            accepted = false;
            break;
        }
        let text = tag.as_str(data, rewritten);
        let Some(dot) = split_simple_tag(text, null_tag_names) else { accepted = false; break };
        let (tag_prefix, name) = (&text[..dot], &text[dot + 1..]);
        match prefix {
            None => prefix = Some(tag_prefix),
            Some(p) if p != tag_prefix => { accepted = false; break }
            _ => {}
        }
        if !sf_tags.insert(data.as_bytes(), tag.start + dot + 1, tag.end) {
            accepted = false;
            break;
        }
        if name.eq_ignore_ascii_case("sf_framecode") && value.as_str(data, rewritten) != sf_name.as_str() {
            accepted = false;
            break;
        }
        if name.eq_ignore_ascii_case("sf_category") {
            category_value = Some(*value);
        }
    }
    if !accepted {
        *sf_fast_path = false;
        return Ok(false);
    }

    let saveframe = current_saveframe.as_ref().unwrap().bind(py);
    let new_prefix = if sf_tag_prefix.is_none() { prefix.map(str::to_string) } else { None };
    if let Some(new_prefix) = &new_prefix {
        saveframe.setattr(intern!(py, "tag_prefix"), new_prefix)?;
    }
    let saveframe_tags = saveframe.getattr(intern!(py, "_tags"))?.cast_into::<PyList>()?;
    for (&(start, end), (_, value, _)) in sf_tags.spans[first_name..].iter().zip(pending) {
        let name = string_cache.get(py, &data[start..end]);
        saveframe_tags.append(PyList::new(py, [name, value.to_py(py, data, rewritten, string_cache)])?)?;
    }
    if let Some(value) = category_value {
        saveframe.setattr(intern!(py, "_category"), value.to_py(py, data, rewritten, string_cache))?;
    }
    saveframe.setattr(intern!(py, "_lc_tags_cache"), py.None())?;

    if new_prefix.is_some() {
        *sf_tag_prefix = new_prefix;
    }
    Ok(true)
}

/// Add the pending tags to the current saveframe.
fn flush_saveframe_tags(py: Python, ctx: &mut ParserContext, pending: &mut Vec<(TokenValue, TokenValue, usize)>) -> PyResult<()> {
    if pending.is_empty() {
        return Ok(());
    }
    // The buffer is kept, to be reused for the next tags
    let tags_to_add = std::mem::take(pending);
    let result = add_saveframe_tags(py, ctx, &tags_to_add);
    *pending = tags_to_add;
    pending.clear();
    result
}

fn add_saveframe_tags(py: Python, ctx: &mut ParserContext, tags_to_add: &[(TokenValue, TokenValue, usize)]) -> PyResult<()> {
    if add_saveframe_tags_fast(py, ctx, tags_to_add)? {
        return Ok(());
    }

    let saveframe = ctx.current_saveframe.as_ref().unwrap();
    // Materialize TokenValues into a list of (str, str) tuples for Python
    let full_data = &ctx.tokenizer.full_data;
    let rewritten = &ctx.rewritten;
    let cache = &mut ctx.string_cache;
    let materialized = PyList::new(py, tags_to_add
        .iter()
        .map(|(tag, value, _)| (tag.to_py(py, full_data, rewritten, cache), value.to_py(py, full_data, rewritten, cache))))?;
    let tags_before = tag_count(py, saveframe)?;
    if let Err(error) = saveframe.call_method(py, "add_tags", (materialized,),
                                              Some(ctx.add_tags_kwargs.bind(py).cast()?)) {
        let lines: Vec<usize> = tags_to_add.iter().map(|(_, _, line)| *line).collect();
        return Err(locate_failed_tag(py, error, saveframe, tags_before, &lines));
    }
    Ok(())
}

fn parse_saveframe_body(py: Python, ctx: &mut ParserContext) -> PyResult<()> {
    // Each pending tag carries the line it was read from, so that a tag rejected
    // at flush time can still be reported against its own line.
    let mut pending_tags: Vec<(TokenValue, TokenValue, usize)> = Vec::new();

    while ctx.get_token(py)? {
        let token = ctx.token_str();

        if token.eq_ignore_ascii_case("loop_") {
            // Flush any pending tags before processing loop
            flush_saveframe_tags(py, ctx, &mut pending_tags)?;
            if ctx.delimiter != ' ' {
                return Err(ctx.raise_error("The loop_ keyword may not be quoted or semicolon-delimited."));
            }

            // Create the loop, as Loop.from_scratch() would
            let new_loop = ctx.new_loop.bind(py).call1((ctx.source.bind(py),))?;

            ctx.current_loop = Some(new_loop.into());
            ctx.rows.start(py, 0);
            ctx.in_loop = true;

            parse_loop_tags(py, ctx)?;

        } else if token.eq_ignore_ascii_case("save_") {
            // Flush any pending tags before exiting saveframe
            flush_saveframe_tags(py, ctx, &mut pending_tags)?;

            if ctx.delimiter != ' ' {
                return Err(ctx.raise_error("The save_ keyword may not be quoted or semicolon-delimited."));
            }

            // Check tag_prefix is set. While every tag has been added by add_saveframe_tags_fast(),
            //  it is set if there has been one.
            let saveframe = ctx.current_saveframe.as_ref().unwrap();
            let has_tag_prefix = if ctx.sf_fast_path {
                ctx.sf_tag_prefix.is_some()
            } else {
                !saveframe.getattr(py, intern!(py, "tag_prefix"))?.is_none(py)
            };
            if !has_tag_prefix {
                let frame_name = saveframe.getattr(py, "name")?;
                return Err(ctx.raise_error(&format!(
                    "The tag prefix was never set! Either the saveframe had no tags, you \
                     tried to read a version 2.1 file, or there is something else wrong with \
                     your file. Saveframe error occurred within: '{}'",
                    frame_name.extract::<String>(py)?
                )));
            }

            break; // Exit saveframe

        } else if token.starts_with('_') {
            if ctx.delimiter != ' ' {
                return Err(ctx.raise_error(&format!(
                    "Saveframe tags may not be quoted or semicolon-delimited. Quoted tag: '{}'.",
                    token
                )));
            }

            // Capture tag name as TokenValue
            let tag_line = ctx.line_number;
            let tag_name = ctx.token_value();

            // Get tag value
            if !ctx.get_token(py)? {
                return Err(ctx.raise_error("Tag without value"));
            }
            let value = ctx.token_str();

            if ctx.delimiter == ' ' {
                if is_reserved_keyword(value) {
                    return Err(ctx.raise_error(&format!(
                        "Cannot use keywords as data values unless quoted or semi-colon \
                         delimited. Illegal value: '{}'",
                        value
                    )));
                }
                if value.starts_with('_') {
                    return Err(ctx.raise_error(&format!(
                        "Cannot have a tag value start with an underscore unless the entire value \
                         is quoted. You may be missing a data value on the previous line. \
                         Illegal value: '{}'",
                        value
                    )));
                }
            }

            // Capture value as TokenValue
            let value_token = ctx.token_value();

            // Collect tag-value pair for batch addition
            pending_tags.push((tag_name, value_token, tag_line));
        } else {
            // Invalid token in saveframe
            let frame_name = ctx.current_saveframe.as_ref().unwrap()
                .getattr(py, "name")?
                .extract::<String>(py)?;

            if frame_name == "internaluseyoushouldntseethis_frame" {
                return Err(ctx.raise_error(&format!(
                    "Invalid token found in loop contents. Expecting 'loop_' but found: '{}'",
                    token
                )));
            } else {
                return Err(ctx.raise_error(&format!(
                    "Invalid token found in saveframe '{}'. Expecting a tag, \
                     loop, or 'save_' token but found: '{}'",
                    frame_name, token
                )));
            }
        }
    }

    // Validate saveframe was properly closed
    if ctx.token.is_none() || !ctx.token_str().eq_ignore_ascii_case("save_") {
        return Err(ctx.raise_error(
            "Saveframe improperly terminated at end of file. Saveframes must be terminated \
             with the 'save_' token."
        ));
    }

    Ok(())
}

fn parse_loop_tags(py: Python, ctx: &mut ParserContext) -> PyResult<()> {
    // As with saveframe tags, each tag carries the line it was read from: they
    // are added to the loop in one batch, once the first data value is seen.
    let mut tags: Vec<(TokenValue, usize)> = Vec::new();

    while ctx.in_loop && ctx.get_token(py)? {
        let token = ctx.token_str();

        // Check if this is a tag
        if token.starts_with('_') && ctx.delimiter == ' ' {
            // Capture tag as TokenValue
            let tag_value = ctx.token_value();

            // Collect tag for batch addition
            tags.push((tag_value, ctx.line_number));
        } else {
            // First non-tag token, batch add all tags to loop
            let simple_category = if tags.is_empty() { None } else { add_loop_tags_fast(py, ctx, &tags)? };
            let loop_obj = ctx.current_loop.as_ref().unwrap();

            // Batch add all collected tags (materialize to strings for Python)
            if !tags.is_empty() && simple_category.is_none() {
                let cache = &mut ctx.string_cache;
                let materialized = PyList::new(py, tags
                    .iter()
                    .map(|(tv, _)| tv.to_py(py, &ctx.tokenizer.full_data, &ctx.rewritten, cache)))?;
                let tags_before = tag_count(py, loop_obj)?;
                if let Err(error) = loop_obj.call_method1(py, "add_tag", (materialized,)) {
                    let lines: Vec<usize> = tags.iter().map(|(_, line)| *line).collect();
                    return Err(locate_failed_tag(py, error, loop_obj, tags_before, &lines));
                }
            }

            add_loop_to_saveframe(py, ctx, simple_category)?;

            let tags_len = tags.len();
            ctx.current_loop_tags_len = tags_len;
            ctx.rows.start(py, tags_len);

            // Parse loop data (without consuming current token)
            parse_loop_data(py, ctx)?;
            break;
        }
    }

    Ok(())
}

/// Equivalent to Saveframe.add_loop() for the current loop, with the duplicate category check
/// done in O(1). Categories are lowercased as Python lowercases them, so they match exactly as
/// they would there: by Python, unless the category is one add_loop_tags_fast() set, which is
/// ASCII, and is then given as its position in the data.
fn add_loop_to_saveframe(py: Python, ctx: &mut ParserContext, simple_category: Option<(usize, usize)>) -> PyResult<()> {
    let loop_obj = ctx.current_loop.as_ref().unwrap().bind(py);
    let duplicate = match simple_category {
        Some((start, end)) => {
            let category = &ctx.tokenizer.full_data[start..end];
            if ctx.sf_loop_categories.insert(category.to_ascii_lowercase()) { None } else { Some(category.to_string()) }
        }
        None => {
            let category = loop_obj.getattr(intern!(py, "category"))?;
            // A loop without a category is never a duplicate, as Saveframe.loop_dict leaves it out
            if category.is_none() {
                None
            } else {
                let lc_category: String = category.call_method0(intern!(py, "lower"))?.extract()?;
                if ctx.sf_loop_categories.insert(lc_category) { None } else { Some(category.extract::<String>()?) }
            }
        }
    };
    if let Some(category) = duplicate {
        return Err(PyValueError::new_err(format!(
            "You cannot have two loops with the same category in one saveframe. Category: '{}'.",
            category
        )));
    }
    let saveframe = ctx.current_saveframe.as_ref().unwrap().bind(py);
    saveframe.getattr(intern!(py, "_loops"))?.cast_into::<PyList>()?.append(loop_obj)?;
    Ok(())
}

/// Read the values of a loop which follow the current token, for as long as they are ordinary
/// tokens - as all but a few are - without the bookkeeping which get_token() does for each token.
/// The first token which needs a closer look is left unread, for get_token() to return: a
/// comment, a quoted or semicolon-delimited value, anything not ASCII, and what could be a tag
/// or a keyword.
fn read_ordinary_values(py: Python, ctx: &mut ParserContext) -> PyResult<()> {
    let ParserContext { tokenizer, rows, rewritten, string_cache, line_number, .. } = ctx;
    let data: &str = &tokenizer.full_data;
    let bytes = data.as_bytes();
    // Kept in local variables, rather than in the tokenizer, for the duration of the loop
    let mut window = tokenizer.window;
    let (mut pos, mut line) = (tokenizer.index, tokenizer.line_no);
    let mut last: Option<(usize, usize, usize)> = None;

    let result = loop {
        let Some((start, end, flags)) = scan::next_ordinary(bytes, &mut window, &mut pos, &mut line) else {
            break Ok(());
        };
        // Every keyword ends with an underscore
        if flags != 0 && (flags & scan::START_UNDERSCORE != 0 || bytes[end - 1] == b'_') {
            pos = start;
            break Ok(());
        }
        if let Err(error) = rows.push_ordinary(py, data, rewritten, start, end, string_cache) {
            break Err(error);
        }
        last = Some((start, end, line));

        // If that completed a row which is the whole of a line, the lines which follow are
        //  probably laid out as it is, and can be read by comparing each with the one above it
        if rows.column == 0 && rows.line_attempts > 0 && rows.rows.len() >= rows.line_after {
            match rows.read_lines(py, data, start, end, string_cache) {
                Ok(0) => {}
                Ok(lines) => {
                    line += lines;
                    // The newline of the last line is still to be passed
                    pos = rows.line.start + rows.line.len - 1;
                    last = Some((rows.line.last.0, rows.line.last.1, line));
                }
                Err(error) => break Err(error),
            }
        }
    };

    tokenizer.window = window;
    tokenizer.index = pos;
    tokenizer.line_no = line;
    if let Some((start, end, line)) = last {
        // What reading the last of the values with get_token() would have left behind
        rows.last = Some(TokenValue { start, end });
        *line_number = tokenizer.source_line(line + 1);
    }
    result
}

fn parse_loop_data(py: Python, ctx: &mut ParserContext) -> PyResult<()> {
    loop {
        if ctx.token.is_none() {
            return Err(ctx.raise_error("Loop improperly terminated at end of file. \
                                        Loops must end with the 'stop_' token, but the \
                                        file ended without the stop token."));
        }

        let token = ctx.token_str();

        if token.eq_ignore_ascii_case("stop_") {
            if ctx.delimiter != ' ' {
                return Err(ctx.raise_error("The stop_ keyword may not be quoted or semicolon-delimited."));
            }

            let loop_obj = ctx.current_loop.as_ref().unwrap();
            let tags_len = ctx.current_loop_tags_len;

            // Warnings/errors for empty loops
            if tags_len == 0 {
                if ctx.raise_parse_warnings {
                    return Err(ctx.raise_error("Loop with no tags."));
                } else {
                    // Log warning via Python logger
                    let logging = py.import("logging")?;
                    let logger = logging.call_method1("getLogger", ("pynmrstar",))?;
                    logger.call_method1("warning", (format!("Loop with no tags in parsed file on line: {}", ctx.line_number),))?;
                }
            }

            if !ctx.rows.has_values() {
                if ctx.raise_parse_warnings {
                    return Err(ctx.raise_error("Loop with no data."));
                } else {
                    // Log warning via Python logger
                    let logging = py.import("logging")?;
                    let logger = logging.call_method1("getLogger", ("pynmrstar",))?;
                    logger.call_method1("warning", (format!("Loop with no data on line: {}", ctx.line_number),))?;
                }
            }

            // Add data to loop
            if ctx.rows.has_values() {
                if ctx.rows.column != 0 {
                    let category = loop_obj.getattr(py, "category")?;
                    return Err(ctx.raise_error(&format!(
                        "The loop being parsed, '{}' does not have the expected number of data elements. \
                         This indicates that either one or more tag values are either missing from or \
                         duplicated in this loop.",
                        category.extract::<String>(py)?
                    )));
                }

                // Unless the values need converting, the rows are added just as Loop.add_data() would
                let rows = ctx.rows.take(py)?;
                let loop_data = loop_obj.getattr(py, intern!(py, "data"))?.into_bound(py);
                match loop_data.cast_exact::<PyList>() {
                    Ok(loop_data) if !ctx._convert_data_types => {
                        if loop_data.is_empty() {
                            // The loop was created to be read into, so nothing else has its (empty) list
                            loop_obj.setattr(py, intern!(py, "data"), rows)?;
                        } else {
                            for row in rows.iter() {
                                loop_data.append(row)?;
                            }
                        }
                    }
                    _ => {
                        loop_obj.call_method(py, "add_data", (rows,), Some(ctx.add_data_kwargs.bind(py).cast()?))?;
                    }
                }
            }

            ctx.rows.start(py, 0);
            ctx.current_loop = None;
            ctx.current_loop_tags_len = 0;
            ctx.in_loop = false;
            break;

        } else if token.starts_with('_') && ctx.delimiter == ' ' {
            return Err(ctx.raise_error(&format!(
                "Cannot have more loop tags after loop data. Or perhaps this \
                 was a data value which was not quoted (but must be, \
                 if it starts with '_')? Value: '{}'.",
                token
            )));

        } else {
            // Data value
            let tags_len = ctx.current_loop_tags_len;

            if tags_len == 0 {
                return Err(ctx.raise_error(&format!(
                    "Data value found in loop before any loop tags were defined. Value: '{}'",
                    token
                )));
            }

            if is_reserved_keyword(token) && ctx.delimiter == ' ' {
                let mut error = format!(
                    "Cannot use keywords as data values unless quoted or semi-colon \
                     delimited. Perhaps this is a loop that wasn't properly terminated \
                     with a 'stop_' keyword before the saveframe ended or another loop \
                     began? Value found where 'stop_' or another data value expected: '{}'.",
                    token
                );

                if let Some(last) = ctx.rows.last {
                    let last_value = last.as_str(&ctx.tokenizer.full_data, &ctx.rewritten);
                    error.push_str(&format!(" Last loop data element parsed: '{}'.", last_value));
                }

                return Err(ctx.raise_error(&error));
            }

            let token_value = ctx.token_value();
            ctx.rows.push_value(py, token_value, &ctx.tokenizer.full_data, &ctx.rewritten, &mut ctx.string_cache)?;

            // The values which follow this one are nearly all ordinary tokens
            read_ordinary_values(py, ctx)?;
        }

        // Get next token
        if !ctx.get_token(py)? {
            return Err(ctx.raise_error("Loop improperly terminated at end of file. \
                                        Loops must end with the 'stop_' token, but the \
                                        file ended without the stop token."));
        }
    }

    Ok(())
}

#[pyfunction]
#[pyo3(signature = (data, entry, source, raise_parse_warnings, convert_data_types, schema=None))]
pub fn parse(
    py: Python,
    data: &str,
    entry: Py<PyAny>,
    source: String,
    raise_parse_warnings: bool,
    convert_data_types: bool,
    schema: Option<&Bound<PyAny>>,
) -> PyResult<Py<PyAny>> {
    // Convert to PyObject if Some
    let schema = schema.map(|s| s.clone().into());

    // Preprocess data (same as Python's Parser.load_data): fix DOS line endings, and change
    //  '\n; data ' started multi-lines to '\n;\ndata'. The data is borrowed from Python, and only
    //  copied if it needs changing.
    let (data, inserted_lines) = normalize(data);

    // Create tokenizer and load data
    let mut tokenizer = TokenizerState::new();
    tokenizer.load_string(data, inserted_lines);

    // Create parser context
    let mut ctx = ParserContext::new(py, entry.clone_ref(py), source,
                                     raise_parse_warnings, convert_data_types, schema, tokenizer)?;
    // Parse
    parse_initial(py, &mut ctx)?;
    parse_entry_body(py, &mut ctx)?;

    Ok(entry)
}

#[cfg(test)]
mod tests {
    use super::StringCache;

    #[test]
    fn cache_keys_are_the_zero_padded_bytes_and_length() {
        let data = b"abcdefghijklmnop\x00\x00";
        for start in 0..3 {
            for len in 0..=StringCache::MAX_LEN {
                let token = &data[start..start + len];
                let mut packed = [0u8; 16];
                packed[..len].copy_from_slice(token);
                packed[15] = len as u8;
                let expected = (u64::from_le_bytes(packed[..8].try_into().unwrap()),
                                u64::from_le_bytes(packed[8..].try_into().unwrap()));
                assert_eq!(StringCache::key(token), expected, "start {} len {}", start, len);
                let following: &[u8; 16] = data[start..start + 16].try_into().unwrap();
                assert_eq!(StringCache::key_within(following, len), expected, "start {} len {}", start, len);
            }
        }
    }
}
