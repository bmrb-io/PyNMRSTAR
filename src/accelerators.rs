use std::mem::MaybeUninit;

use pyo3::prelude::*;
use pyo3::exceptions::{PyIndexError, PyValueError};
use pyo3::ffi;
use pyo3::import_exception;
use pyo3::intern;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};

use crate::utils::{copy_short, push_short, Quoting};

import_exception!(pynmrstar.exceptions, InvalidStateError);

/// Converts values to the strings which represent them, applying STR_CONVERSION_DICT.
struct Converter<'a, 'py> {
    dict: Option<&'a Bound<'py, PyAny>>,
    /// The dictionary, when it is exactly a dict - it can then be read without calling
    /// into Python, and with one lookup rather than two
    exact_dict: Option<&'a Bound<'py, PyDict>>,
    /// Whether a str value could be a key of the dictionary. It can not when every key is
    /// None, a bool, an int, or a float, as none of those ever compare equal to a str -
    /// which is the case for the default dictionary. Then str values (almost all values)
    /// need not be looked up at all.
    str_lookup: bool,
}

impl<'a, 'py> Converter<'a, 'py> {
    fn new(dict: Option<&'a Bound<'py, PyAny>>) -> Self {
        let exact_dict = dict.and_then(|d| d.cast_exact::<PyDict>().ok());
        let str_lookup = match (dict, exact_dict) {
            (None, _) => false,
            (Some(_), Some(d)) => d.iter().any(|(key, _)| {
                !(key.is_none()
                    || key.is_exact_instance_of::<PyBool>()
                    || key.is_exact_instance_of::<PyInt>()
                    || key.is_exact_instance_of::<PyFloat>())
            }),
            (Some(_), None) => true,
        };
        Converter { dict, exact_dict, str_lookup }
    }

    /// Whether the string convert() returns for the value is the value itself, whenever it
    /// is asked: no Python code is run to convert it, and nothing is looked up.
    fn is_unchanged(&self, value: &Bound<'py, PyAny>) -> bool {
        !self.str_lookup && value.is_exact_instance_of::<PyString>()
    }

    /// Returns the string to print for a value.
    fn convert(&self, py: Python<'py>, value: Bound<'py, PyAny>) -> PyResult<Bound<'py, PyString>> {
        let value = if self.str_lookup {
            value
        } else {
            match value.cast_into_exact::<PyString>() {
                Ok(s) => return Ok(s),
                Err(err) => err.into_inner(),
            }
        };
        let value = &value;

        // Apply STR_CONVERSION_DICT if provided
        let converted = if let Some(dict) = self.exact_dict {
            dict.get_item(value)?
        } else if let Some(dict) = self.dict {
            if dict.contains(value)? { Some(dict.get_item(value)?) } else { None }
        } else {
            None
        };
        let converted = converted.as_ref().unwrap_or(value);

        // Convert to string, handling None specially (default conversion)
        if converted.is_none() {
            Ok(intern!(py, ".").clone())
        } else {
            converted.str()
        }
    }
}

/// Append `count` spaces.
fn push_spaces(out: &mut Vec<u8>, count: usize) {
    out.resize(out.len() + count, b' ');
}

/// Create a Python string from text which is valid UTF-8, and which is all ASCII if `ascii` -
/// when it only needs copying, where UTF-8 has to be decoded.
fn new_string<'py>(py: Python<'py>, text: &[u8], ascii: bool) -> PyResult<Bound<'py, PyString>> {
    if ascii {
        if let Some(mut buffer) = AsciiString::new(py, text.len())? {
            buffer.put(0, text);
            return Ok(buffer.finish(text.len()));
        }
    }
    // SAFETY: the caller guarantees the text is valid UTF-8
    Ok(PyString::new(py, unsafe { std::str::from_utf8_unchecked(text) }))
}

/// A new Python string of a known length, whose text - all of which is ASCII - is written
/// straight into it rather than being copied from a buffer once complete.
struct AsciiString<'py> {
    string: Bound<'py, PyString>,
    text: *mut MaybeUninit<u8>,
    len: usize,
}

impl<'py> AsciiString<'py> {
    /// A string to be filled with `len` bytes of ASCII. Returns None where the interpreter
    /// gives no way to fill a string in place.
    #[cfg(not(any(PyPy, GraalPy, pynmrstar_portable)))]
    fn new(py: Python<'py>, len: usize) -> PyResult<Option<Self>> {
        // SAFETY: PyUnicode_New() returns a new string with room for `len` characters of at
        //  most the code point given, which are bytes when that is 127. They are for its
        //  creator to fill in, and it is not used as a string until finish().
        unsafe {
            let string = Bound::from_owned_ptr_or_err(py, ffi::PyUnicode_New(len as ffi::Py_ssize_t, 127))?;
            let text = ffi::PyUnicode_1BYTE_DATA(string.as_ptr()) as *mut MaybeUninit<u8>;
            Ok(Some(AsciiString { string: string.cast_into_unchecked(), text, len }))
        }
    }

    #[cfg(any(PyPy, GraalPy, pynmrstar_portable))]
    fn new(_py: Python<'py>, _len: usize) -> PyResult<Option<Self>> {
        Ok(None)
    }

    /// The text of the string, to be written.
    fn text(&mut self) -> &mut [MaybeUninit<u8>] {
        // The empty string is shared, and so must not be written to - not even no bytes of it
        if self.len == 0 {
            return &mut [];
        }
        // SAFETY: the string owns `len` bytes at `text`, which nothing else can reach yet
        unsafe { std::slice::from_raw_parts_mut(self.text, self.len) }
    }

    /// Write `bytes`, which must be ASCII, at an offset.
    fn put(&mut self, at: usize, bytes: &[u8]) {
        put(self.text(), at, bytes);
    }

    /// The string, of which all `written` bytes must have been written - which must be all of it.
    fn finish(self, written: usize) -> Bound<'py, PyString> {
        assert_eq!(written, self.len, "the whole string must be written");
        self.string
    }
}

/// Copy `bytes` into `out` at an offset.
#[inline(always)]
fn put(out: &mut [MaybeUninit<u8>], at: usize, bytes: &[u8]) {
    let target = &mut out[at..at + bytes.len()];
    // SAFETY: target is exactly as long as bytes, and u8 and MaybeUninit<u8> have the same layout
    unsafe { copy_short(bytes.as_ptr(), target.as_mut_ptr() as *mut u8, bytes.len()) };
}

/// Fill `out[from..to]` with spaces.
#[inline(always)]
fn put_spaces(out: &mut [MaybeUninit<u8>], from: usize, to: usize) {
    out[from..to].fill(MaybeUninit::new(b' '));
}

/// The name and value of a saveframe tag: the first two items of each tag in Saveframe._tags.
/// A tag's first item is None here if the tag has no items, and its second if it has only one.
pub struct Tags<'py>(Vec<Tag<'py>>);

type Tag<'py> = (Option<Bound<'py, PyAny>>, Option<Bound<'py, PyAny>>);

impl<'a, 'py> FromPyObject<'a, 'py> for Tags<'py> {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        // Saveframe._tags is a list of lists, which can be read without making a Vec of each
        if let Ok(list) = obj.cast_exact::<PyList>() {
            let mut tags = Vec::with_capacity(list.len());
            let mut all_lists = true;
            for tag in list.iter() {
                match tag.cast_exact::<PyList>() {
                    Ok(tag) => {
                        let mut items = tag.iter();
                        tags.push((items.next(), items.next()));
                    }
                    Err(_) => {
                        all_lists = false;
                        break;
                    }
                }
            }
            if all_lists {
                return Ok(Tags(tags));
            }
        }
        // Anything else is read as any sequence of sequences is
        let tags: Vec<Vec<Bound<'py, PyAny>>> = obj.extract()?;
        Ok(Tags(tags.into_iter().map(|tag| {
            let mut items = tag.into_iter();
            (items.next(), items.next())
        }).collect()))
    }
}

/// Format a saveframe in NMR-STAR format.
/// Comments are handled by Python, this focuses on the heavy lifting of tag/loop formatting.
#[pyfunction]
#[pyo3(signature = (name, tag_prefix, tags, formatted_loops, skip_empty_tags=false, str_conversion_dict=None, null_values=None, comment=""))]
#[allow(clippy::too_many_arguments)] // Mirrors the arguments Python passes
pub fn format_saveframe<'py>(
    py: Python<'py>,
    name: &str,
    tag_prefix: &str,
    tags: Tags<'py>,  // List of [tag_name, tag_value]
    formatted_loops: Vec<Bound<'py, PyString>>,
    skip_empty_tags: bool,
    str_conversion_dict: Option<&Bound<'py, PyAny>>,
    null_values: Option<&Bound<'py, PyAny>>,
    comment: &str,
) -> PyResult<Bound<'py, PyString>> {
    let converter = Converter::new(str_conversion_dict);
    let tags = tags.0;
    let mut loops: Vec<&str> = Vec::with_capacity(formatted_loops.len());
    let mut loops_ascii = true;
    for formatted_loop in &formatted_loops {
        let text = formatted_loop.to_str()?;
        // A string has as many bytes of UTF-8 as it has characters only if it is ASCII
        loops_ascii = loops_ascii && text.len() == formatted_loop.len()?;
        loops.push(text);
    }

    // The name of each tag, or "" if it is not a string
    let names: Vec<&str> = tags.iter().map(|(name, _)| {
        name.as_ref().and_then(|name| name.cast::<PyString>().ok()).and_then(|s| s.to_str().ok()).unwrap_or("")
    }).collect();

    // Everything before the loops: the comment, which goes before the saveframe, the saveframe
    //  header, and the tags
    let mut result: Vec<u8> = Vec::with_capacity(100 + comment.len() + tags.len() * (tag_prefix.len() + 50));
    result.extend_from_slice(comment.as_bytes());
    result.extend_from_slice(b"save_");
    result.extend_from_slice(name.as_bytes());
    result.push(b'\n');

    // Calculate maximum tag width for formatting
    let max_width = tags.iter().zip(&names)
        .filter(|((name, _), _)| name.is_some())
        .map(|(_, name)| tag_prefix.len() + 1 + name.len())
        .max()
        .unwrap_or(0);

    // Process and print each tag
    for ((_, tag_value), &tag_name) in tags.iter().zip(&names) {
        let Some(tag_value) = tag_value else { continue };

        // Skip empty tags if requested
        if skip_empty_tags {
            if let Some(null_set) = null_values {
                if null_set.contains(tag_value).unwrap_or(false) {
                    continue;
                }
            }
        }

        let string_val = converter.convert(py, tag_value.clone())?;
        let string_val = string_val.to_str()?;
        if string_val.is_empty() {
            return Err(PyValueError::new_err(format!(
                "Cannot generate NMR-STAR for entry, as empty strings are not valid tag values in NMR-STAR. Please either replace the empty strings with None objects, or set pynmrstar.definitions.STR_CONVERSION_DICT[''] = None. Saveframe: {} Tag: {}",
                name, tag_name
            )));
        }
        let quoting = Quoting::of(string_val);

        result.extend_from_slice(b"   ");
        result.extend_from_slice(tag_prefix.as_bytes());
        result.push(b'.');
        result.extend_from_slice(tag_name.as_bytes());
        if quoting.is_multiline() {
            // Multiline value format (no padding needed before newline)
            result.extend_from_slice(b"\n;\n");
            quoting.write(string_val, &mut result);
            result.extend_from_slice(b";\n");
        } else {
            // Single line format: pad to max_width + 2 spaces
            let formatted_tag_len = tag_prefix.len() + 1 + tag_name.len();
            push_spaces(&mut result, max_width.saturating_sub(formatted_tag_len) + 2);
            quoting.write(string_val, &mut result);
            result.push(b'\n');
        }
    }

    // The loops follow, and then the saveframe is closed. The loops are most of a saveframe, so
    //  when everything is ASCII they are copied straight into the string returned.
    const CLOSE: &[u8] = b"\nsave_\n";
    let ascii = loops_ascii && result.is_ascii();
    let total = result.len() + loops.iter().map(|text| text.len()).sum::<usize>() + CLOSE.len();

    if ascii {
        if let Some(mut string) = AsciiString::new(py, total)? {
            let mut written = 0;
            for part in std::iter::once(result.as_slice()).chain(loops.iter().map(|text| text.as_bytes())).chain([CLOSE]) {
                string.put(written, part);
                written += part.len();
            }
            return Ok(string.finish(written));
        }
    }

    result.reserve_exact(total - result.len());
    for text in loops {
        result.extend_from_slice(text.as_bytes());
    }
    result.extend_from_slice(CLOSE);
    new_string(py, &result, false)
}

/// The values of one row of loop data which is neither a list nor a tuple, or which is read
/// on an interpreter whose lists and tuples can not be read in place.
enum Row<'py> {
    List(Bound<'py, PyList>),
    Tuple(Bound<'py, PyTuple>),
    Other(Vec<Bound<'py, PyAny>>),
}

impl<'py> Row<'py> {
    fn new(row: Bound<'py, PyAny>) -> PyResult<Self> {
        match row.cast_into::<PyList>() {
            Ok(list) => Ok(Row::List(list)),
            Err(err) => {
                let row = err.into_inner();
                match row.cast_into::<PyTuple>() {
                    Ok(tuple) => Ok(Row::Tuple(tuple)),
                    Err(err) => Ok(Row::Other(err.into_inner().extract()?)),
                }
            }
        }
    }

    fn len(&self) -> usize {
        match self {
            Row::List(list) => list.len(),
            Row::Tuple(tuple) => tuple.len(),
            Row::Other(values) => values.len(),
        }
    }

    /// Call `f` with the index and value of each of the row's first `len` values.
    fn for_each(&self, len: usize, mut f: impl FnMut(usize, Bound<'py, PyAny>) -> PyResult<()>) -> PyResult<()> {
        let mut count = 0;
        let mut f = |value| {
            f(count, value)?;
            count += 1;
            Ok::<_, PyErr>(())
        };
        match self {
            Row::List(list) => list.iter().take(len).try_for_each(&mut f)?,
            Row::Tuple(tuple) => tuple.iter().take(len).try_for_each(&mut f)?,
            Row::Other(values) => values.iter().take(len).try_for_each(|value| f(value.clone()))?,
        }
        // Converting a value can run Python code, which could shorten a list
        if count < len {
            return Err(PyIndexError::new_err("list index out of range"));
        }
        Ok(())
    }
}

/// What the first pass of format_loop() learns of a loop's values: the widths of its columns,
/// and the quoted text of the values which differ from the one above them - which, as equal
/// values are very often the same string (parsed files share one string between equal values),
/// are most often few.
struct Measured {
    num_cols: usize,
    /// The width of each column
    widths: Vec<usize>,
    /// The space the multiline values take
    multiline_size: usize,
    /// For each row, a bit for each column, set when its value differs from the one above
    changed: Vec<u64>,
    /// The text of the values whose bits are set, as it is to be written, in order
    text: Vec<u8>,
    /// For each of those values twice where its text ends, plus one if it is a multiline value
    ends: Vec<usize>,
    /// Whether all of the text is ASCII
    ascii: bool,
}

impl Measured {
    fn new(num_rows: usize, num_cols: usize) -> Self {
        Measured {
            num_cols,
            widths: vec![4; num_cols], // minimum width of 4
            multiline_size: 0,
            changed: Vec::with_capacity(num_rows * num_cols.div_ceil(64)),
            // Room for a first few rows' values, which is all that many loops have
            text: Vec::with_capacity(num_cols * num_rows.min(8) * 8),
            ends: Vec::with_capacity(num_cols * num_rows.min(8)),
            ascii: true,
        }
    }

    /// Start the next row. The rows printed are those started, which can differ from the
    /// number expected when the data changes while it is read.
    fn add_row(&mut self) {
        self.changed.resize(self.changed.len() + self.num_cols.div_ceil(64), 0);
    }

    /// Add the value of a column of the current row, which differs from the one above it.
    /// Values must be added in order.
    #[inline(always)]
    fn add(&mut self, row_idx: usize, col_idx: usize, value: &Bound<'_, PyString>, category: &str) -> PyResult<()> {
        let s = value.to_str()?;
        // Most values are numbers and names which are written as they are
        if s.is_empty() || !Quoting::is_plainly_bare(s.as_bytes()) {
            return self.add_quoted(row_idx, col_idx, s, category);
        }
        push_short(&mut self.text, s.as_bytes());
        self.added(col_idx, s.len(), false);
        Ok(())
    }

    /// Add a value which may need quoting.
    #[inline(never)]
    fn add_quoted(&mut self, row_idx: usize, col_idx: usize, s: &str, category: &str) -> PyResult<()> {
        if s.is_empty() {
            return Err(PyValueError::new_err(format!(
                "Cannot generate NMR-STAR for entry, as empty strings are not valid tag values in NMR-STAR. Please either replace the empty strings with None objects, or set pynmrstar.definitions.STR_CONVERSION_DICT[''] = None.\nLoop: {} Row: {} Column: {}",
                category, row_idx, col_idx
            )));
        }
        let (quoting, ascii) = Quoting::classify(s);
        self.ascii &= ascii;
        let start = self.text.len();
        quoting.write(s, &mut self.text);
        self.added(col_idx, self.text.len() - start, quoting.is_multiline());
        Ok(())
    }

    /// Note the value whose `len` bytes of text have just been added.
    #[inline(always)]
    fn added(&mut self, col_idx: usize, len: usize, multiline: bool) {
        if multiline {
            self.multiline_size += len + 5;
        } else {
            // Track width (but not for multiline values), +3 for spacing
            let width = len + 3;
            if width > self.widths[col_idx] {
                self.widths[col_idx] = width;
            }
        }
        let row_start = self.changed.len() - self.num_cols.div_ceil(64);
        self.changed[row_start + col_idx / 64] |= 1 << (col_idx % 64);
        self.ends.push(self.text.len() * 2 + multiline as usize);
    }

    /// The columns of a row whose values differ from the ones above them.
    fn changed_columns(&self, row_idx: usize) -> impl Iterator<Item = usize> + '_ {
        let words = self.num_cols.div_ceil(64);
        self.changed[row_idx * words..][..words].iter().enumerate().flat_map(|(word_idx, &word)| {
            let mut bits = word;
            std::iter::from_fn(move || {
                (bits != 0).then(|| {
                    let col_idx = word_idx * 64 + bits.trailing_zeros() as usize;
                    bits &= bits - 1;
                    col_idx
                })
            })
        })
    }

    /// The values added, in order: the text of each, and whether it is a multiline value.
    fn values(&self) -> impl Iterator<Item = (&[u8], bool)> + '_ {
        let mut start = 0;
        self.ends.iter().map(move |&end| {
            let text = &self.text[start..end / 2];
            start = end / 2;
            (text, end & 1 != 0)
        })
    }

    /// Print the data rows after the header.
    fn write<'py>(&self, py: Python<'py>, header: &str) -> PyResult<Bound<'py, PyString>> {
        const CLOSE: &[u8] = b"\n   stop_\n";
        let num_rows = self.changed.len() / self.num_cols.div_ceil(64);
        let row_size = 6 + self.widths.iter().sum::<usize>();
        let ascii = self.ascii && header.is_ascii();
        let mut values = self.values();

        if self.multiline_size == 0 {
            // Every row is then the same width, so the size of the result is known, and ASCII
            //  can be written straight into the string returned
            let total = header.len() + num_rows * row_size + CLOSE.len();
            let mut string = if ascii { AsciiString::new(py, total)? } else { None };
            let mut buffer: Vec<u8> = Vec::new();
            let out: &mut [MaybeUninit<u8>] = match &mut string {
                Some(string) => string.text(),
                None => {
                    buffer.reserve_exact(total);
                    &mut buffer.spare_capacity_mut()[..total]
                }
            };

            put(out, 0, header.as_bytes());
            // Each value is at its column's offset. Each row starts as a copy of the row above,
            //  so only the values which differ from the ones above them need writing.
            let offsets: Vec<usize> = self.widths.iter().scan(5, |pos, width| {
                let offset = *pos;
                *pos += width;
                Some(offset)
            }).collect();
            // The length of the value written above in each column
            let mut lengths_above = vec![0; self.num_cols];
            let mut start = header.len();
            for row_idx in 0..num_rows {
                if row_idx == 0 {
                    put_spaces(out, start, start + row_size - 1);
                    out[start + row_size - 1] = MaybeUninit::new(b'\n');
                } else {
                    out.copy_within(start - row_size..start, start);
                }
                let line = &mut out[start..start + row_size];
                for col_idx in self.changed_columns(row_idx) {
                    let (text, _) = values.next().expect("a value was added for each changed column");
                    let pos = offsets[col_idx];
                    put(line, pos, text);
                    // Clear what remains of the value above
                    if lengths_above[col_idx] > text.len() {
                        put_spaces(line, pos + text.len(), pos + lengths_above[col_idx]);
                    }
                    lengths_above[col_idx] = text.len();
                }
                start += row_size;
            }
            put(out, start, CLOSE);
            let written = start + CLOSE.len();

            return match string {
                Some(string) => Ok(string.finish(written)),
                None => {
                    assert_eq!(written, total);
                    // SAFETY: all `total` bytes of the spare capacity were written above: the
                    //  header, each row in turn (as spaces or a copy of the row above), and the end
                    unsafe { buffer.set_len(total) };
                    new_string(py, &buffer, false)
                }
            };
        }

        // Print into a buffer allocated once at (at least) the final size
        let mut result: Vec<u8> = Vec::with_capacity(header.len() + num_rows * row_size + self.multiline_size + 16);
        result.extend_from_slice(header.as_bytes());
        let mut row = vec![None; self.num_cols];
        for row_idx in 0..num_rows {
            for col_idx in self.changed_columns(row_idx) {
                row[col_idx] = values.next();
            }
            result.extend_from_slice(b"     ");
            for (value, col_width) in row.iter().zip(&self.widths) {
                let (text, multiline) = value.expect("the first row has every column's value");
                if multiline {
                    // Multiline value - format specially
                    result.extend_from_slice(b"\n;\n");
                    result.extend_from_slice(text);
                    result.extend_from_slice(b";\n");
                } else {
                    // Pad to column width
                    result.extend_from_slice(text);
                    push_spaces(&mut result, col_width - text.len());
                }
            }
            result.push(b'\n');
        }

        // Close the loop
        result.extend_from_slice(CLOSE);
        new_string(py, &result, ascii)
    }
}

/// The state of the first pass of format_loop(): what has been measured, and the value last
/// read in each column.
struct Reader<'a, 'py> {
    converter: Converter<'a, 'py>,
    category: &'a str,
    measured: Measured,
    /// The string last read in each column
    previous: Vec<Option<Bound<'py, PyString>>>,
    /// The value last read in each column, if the string it was converted to is the value
    /// itself and always would be (see Converter::is_unchanged()), and null otherwise. A value
    /// which is the same object as this is the string above it, without looking at the object.
    /// The strings are kept alive by `previous`.
    unchanged: Vec<*mut ffi::PyObject>,
}

impl<'a, 'py> Reader<'a, 'py> {
    /// Read the value of a column of the current row.
    #[inline(always)]
    fn read(&mut self, py: Python<'py>, row_idx: usize, col_idx: usize, value: Bound<'py, PyAny>) -> PyResult<()> {
        if value.as_ptr() == self.unchanged[col_idx] {
            return Ok(());
        }
        self.read_new(py, row_idx, col_idx, value)
    }

    /// Read a value which is not the same object as the one above it.
    fn read_new(&mut self, py: Python<'py>, row_idx: usize, col_idx: usize, value: Bound<'py, PyAny>) -> PyResult<()> {
        let (unchanged, string_val) = if self.converter.is_unchanged(&value) {
            // SAFETY: a value which is unchanged is a str
            (value.as_ptr(), unsafe { value.cast_into_unchecked::<PyString>() })
        } else {
            (std::ptr::null_mut(), self.converter.convert(py, value)?)
        };
        // A value which is the same string as the one above it is already measured
        let previous = &mut self.previous[col_idx];
        if !previous.as_ref().is_some_and(|previous| previous.is(&string_val)) {
            self.measured.add(row_idx, col_idx, &string_val, self.category)?;
            *previous = Some(string_val);
        }
        self.unchanged[col_idx] = unchanged;
        Ok(())
    }

    /// Read the values of a row which is a list or a tuple, in place. Returns false, having
    /// read nothing, if it is neither.
    #[cfg(not(any(Py_GIL_DISABLED, PyPy, GraalPy, pynmrstar_portable)))]
    #[inline(always)]
    fn read_in_place(&mut self, py: Python<'py>, row_idx: usize, row: &Bound<'py, PyAny>) -> PyResult<bool> {
        let num_cols = self.measured.num_cols;
        let row_ptr = row.as_ptr();
        // SAFETY: the row is a list or a tuple where it is read as one. Each item is read at
        //  an index within the row's current size - converting a value can run Python code,
        //  which could shorten a list - and is used at once, while the row still refers to it.
        unsafe {
            if ffi::PyList_Check(row_ptr) != 0 {
                for col_idx in 0..num_cols {
                    if col_idx as ffi::Py_ssize_t >= ffi::PyList_GET_SIZE(row_ptr) {
                        return Err(PyIndexError::new_err("list index out of range"));
                    }
                    let item = ffi::PyList_GET_ITEM(row_ptr, col_idx as ffi::Py_ssize_t);
                    if item != self.unchanged[col_idx] {
                        self.read_new(py, row_idx, col_idx, Bound::from_borrowed_ptr(py, item))?;
                    }
                }
                Ok(true)
            } else if ffi::PyTuple_Check(row_ptr) != 0 {
                // The size of a tuple does not change, and the row has been checked to be this long
                for col_idx in 0..num_cols {
                    let item = ffi::PyTuple_GET_ITEM(row_ptr, col_idx as ffi::Py_ssize_t);
                    if item != self.unchanged[col_idx] {
                        self.read_new(py, row_idx, col_idx, Bound::from_borrowed_ptr(py, item))?;
                    }
                }
                Ok(true)
            } else {
                Ok(false)
            }
        }
    }

    #[cfg(any(Py_GIL_DISABLED, PyPy, GraalPy, pynmrstar_portable))]
    fn read_in_place(&mut self, _py: Python<'py>, _row_idx: usize, _row: &Bound<'py, PyAny>) -> PyResult<bool> {
        Ok(false)
    }
}

/// A row of the data, which has more rows than the index.
#[cfg(not(any(Py_GIL_DISABLED, PyPy, GraalPy, pynmrstar_portable)))]
#[inline(always)]
fn row_at<'py>(data: &Bound<'py, PyList>, row_idx: usize) -> PyResult<Bound<'py, PyAny>> {
    // SAFETY: the index is within the list, which can not change while its item is read and
    //  a reference taken to it, as the thread is attached to the interpreter throughout
    unsafe {
        debug_assert!((row_idx as ffi::Py_ssize_t) < ffi::PyList_GET_SIZE(data.as_ptr()));
        Ok(Bound::from_borrowed_ptr(data.py(), ffi::PyList_GET_ITEM(data.as_ptr(), row_idx as ffi::Py_ssize_t)))
    }
}

#[cfg(any(Py_GIL_DISABLED, PyPy, GraalPy, pynmrstar_portable))]
fn row_at<'py>(data: &Bound<'py, PyList>, row_idx: usize) -> PyResult<Bound<'py, PyAny>> {
    data.get_item(row_idx)
}

/// The names of a loop's tags: Loop._tags.
pub struct TagNames<'py>(Vec<Bound<'py, PyString>>);

impl<'a, 'py> FromPyObject<'a, 'py> for TagNames<'py> {
    type Error = PyErr;

    fn extract(obj: Borrowed<'a, 'py, PyAny>) -> PyResult<Self> {
        // Loop._tags is a list of strings, which can be used as they are
        if let Ok(list) = obj.cast_exact::<PyList>() {
            let mut names = Vec::with_capacity(list.len());
            for name in list.iter() {
                match name.cast_into::<PyString>() {
                    // The text of each is needed, which not every string has
                    Ok(name) if name.to_str().is_ok() => names.push(name),
                    _ => break,
                }
            }
            if names.len() == list.len() {
                return Ok(TagNames(names));
            }
        }
        // Anything else is read as any sequence of strings is, or is the error that reading it as one is
        let names: Vec<String> = obj.extract()?;
        Ok(TagNames(names.into_iter().map(|name| PyString::new(obj.py(), &name)).collect()))
    }
}

/// The length of a row which is a list or a tuple.
fn sequence_len(row: &Bound<'_, PyAny>) -> Option<usize> {
    if let Ok(list) = row.cast::<PyList>() {
        Some(list.len())
    } else {
        row.cast::<PyTuple>().ok().map(|tuple| tuple.len())
    }
}

/// Format a loop in NMR-STAR format.
/// This is the performance-critical function that formats all the data in a loop.
#[pyfunction]
#[pyo3(signature = (tags, category, data, skip_empty_loops=false, str_conversion_dict=None))]
pub fn format_loop<'py>(
    py: Python<'py>,
    tags: TagNames<'py>,
    category: &str,
    data: &Bound<'py, PyAny>,
    skip_empty_loops: bool,
    str_conversion_dict: Option<&Bound<'py, PyAny>>,
) -> PyResult<Bound<'py, PyString>> {
    let tags = tags.0;
    // Loop.data is a list; anything else is read as a sequence of sequences into one
    let data = match data.cast::<PyList>() {
        Ok(list) => list.clone(),
        Err(_) => {
            let rows: Vec<Vec<Bound<'py, PyAny>>> = data.extract()?;
            PyList::new(py, rows.into_iter().map(|row| PyList::new(py, row)).collect::<PyResult<Vec<_>>>()?)?
        }
    };

    // Handle empty data case
    if data.is_empty() {
        if skip_empty_loops {
            return Ok(PyString::new(py, ""));
        } else if tags.is_empty() {
            return Ok(PyString::new(py, "\n   loop_\n\n   stop_\n"));
        }
        // Otherwise fall through to print tags with no data
    }

    if tags.is_empty() && !data.is_empty() {
        return Err(PyValueError::new_err(format!(
            "Impossible to print data if there are no associated tags. Error in loop '{}' which contains data but hasn't had any tags added.",
            category
        )));
    }

    let mut header = String::with_capacity(100 + tags.len() * (category.len() + 8));

    // Start the loop
    header.push_str("\n   loop_\n");

    // Print the tags
    for tag in &tags {
        header.push_str("      ");
        header.push_str(category);
        header.push('.');
        header.push_str(tag.to_str()?);
        header.push('\n');
    }
    header.push('\n');

    if data.is_empty() {
        header.push_str("\n   stop_\n");
        return Ok(PyString::new(py, &header));
    }

    // First pass: convert every value to a string, determine how it must be quoted, and
    //  track the column widths
    let num_cols = tags.len();
    let mut reader = Reader {
        converter: Converter::new(str_conversion_dict),
        category,
        measured: Measured::new(data.len(), num_cols),
        previous: vec![None; num_cols],
        unchanged: vec![std::ptr::null_mut(); num_cols],
    };

    // The rows are those the list has as each is reached, up to the number it started with:
    //  converting a value can run Python code, which could change the list
    let num_rows = data.len();
    let mut row_idx = 0;
    while row_idx < num_rows.min(data.len()) {
        let row = row_at(&data, row_idx)?;
        let row_len = match sequence_len(&row) {
            Some(len) => Ok(len),
            None => Err(Row::new(row.clone())?),
        };
        let len = match &row_len {
            Ok(len) => *len,
            Err(other) => other.len(),
        };
        if len != num_cols {
            return Err(InvalidStateError::new_err(format!(
                "The number of tags must match the width of the data. Error in loop '{}'. \
                 In this case, there are {} tags, and row number {} has {} tags.",
                category, num_cols, row_idx, len
            )));
        }

        reader.measured.add_row();
        let other = match row_len {
            Ok(_) if reader.read_in_place(py, row_idx, &row)? => None,
            Ok(_) => Some(Row::new(row)?),
            Err(other) => Some(other),
        };
        if let Some(other) = other {
            other.for_each(num_cols, |col_idx, value| reader.read(py, row_idx, col_idx, value))?;
        }
        row_idx += 1;
    }

    // Second pass: print the data rows
    reader.measured.write(py, &header)
}
