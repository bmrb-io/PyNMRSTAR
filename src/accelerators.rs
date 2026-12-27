use std::mem::MaybeUninit;

use pyo3::prelude::*;
use pyo3::exceptions::{PyIndexError, PyRuntimeError, PyValueError};
use pyo3::ffi;
use pyo3::import_exception;
use pyo3::intern;
use pyo3::pybacked::PyBackedStr;
use pyo3::sync::PyOnceLock;
use pyo3::types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple, PyType};

use crate::utils::{copy_short, push_short, Quoting};

import_exception!(pynmrstar.exceptions, InvalidStateError);

/// The types which convert_data_types=True converts values to, other than the built-in ones:
/// Decimal and date. Like strings and numbers, their values never change.
static DECIMAL: PyOnceLock<Py<PyType>> = PyOnceLock::new();
static DATE: PyOnceLock<Py<PyType>> = PyOnceLock::new();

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
    /// Whether what the dictionary gives for a value is always written the same way: whether
    /// everything in it is None, a bool, an int, a float, or a str
    constant_dict: bool,
    /// The string to write for None, if the dictionary is a constant one
    none: Option<Bound<'py, PyString>>,
}

impl<'a, 'py> Converter<'a, 'py> {
    fn new(py: Python<'py>, dict: Option<&'a Bound<'py, PyAny>>) -> PyResult<Self> {
        let exact_dict = dict.and_then(|d| d.cast_exact::<PyDict>().ok());
        // Whether a value is of a built-in type whose values never change, other than str
        let is_builtin = |value: &Bound<'py, PyAny>| value.is_none()
            || value.is_exact_instance_of::<PyBool>()
            || value.is_exact_instance_of::<PyInt>()
            || value.is_exact_instance_of::<PyFloat>();
        let (str_lookup, constant_dict) = match (dict, exact_dict) {
            (None, _) => (false, true),
            (Some(_), Some(d)) => d.iter().fold((false, true), |(str_lookup, constant_dict), (key, value)| {
                (str_lookup || !is_builtin(&key),
                 constant_dict && (is_builtin(&value) || value.is_exact_instance_of::<PyString>()))
            }),
            (Some(_), None) => (true, false),
        };
        let mut converter = Converter { dict, exact_dict, str_lookup, constant_dict, none: None };
        if constant_dict {
            // Nothing in the dictionary runs Python code when it is looked up or written
            converter.none = Some(converter.convert(py, py.None().bind(py))?);
        }
        Ok(converter)
    }

    /// Whether the string convert() returns for the value is the value itself, whenever it
    /// is asked: no Python code is run to convert it, and nothing is looked up.
    #[inline(always)]
    fn is_unchanged(&self, value: &Bound<'py, PyAny>) -> bool {
        !self.str_lookup && value.is_exact_instance_of::<PyString>()
    }

    /// Whether convert() returns an equal string for the value whenever it is asked, without
    /// running any Python code: whether both the value and what the dictionary gives for it are
    /// of types whose values never change, and which Python itself converts to strings.
    fn is_constant(&self, py: Python<'py>, value: &Bound<'py, PyAny>) -> bool {
        let is_type = |cell: &PyOnceLock<Py<PyType>>, module, name| {
            cell.import(py, module, name).is_ok_and(|constant_type| value.get_type().is(constant_type))
        };
        self.constant_dict
            && (value.is_none()
                || value.is_exact_instance_of::<PyString>()
                || value.is_exact_instance_of::<PyInt>()
                || value.is_exact_instance_of::<PyFloat>()
                || value.is_exact_instance_of::<PyBool>()
                || is_type(&DECIMAL, "decimal", "Decimal")
                || is_type(&DATE, "datetime", "date"))
    }

    /// Returns the string to print for a value.
    fn convert(&self, py: Python<'py>, value: &Bound<'py, PyAny>) -> PyResult<Bound<'py, PyString>> {
        if !self.str_lookup {
            if let Ok(string) = value.cast_exact::<PyString>() {
                return Ok(string.clone());
            }
        }
        if value.is_none() {
            if let Some(none) = &self.none {
                return Ok(none.clone());
            }
        }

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

/// Write the start of a saveframe, up to its loops: the comment, which goes before the saveframe,
/// the saveframe header, and the tags.
#[allow(clippy::too_many_arguments)]
fn write_saveframe_start<'py>(
    py: Python<'py>,
    result: &mut Vec<u8>,
    comment: &str,
    name: &str,
    tag_prefix: &str,
    tags: &[Tag<'py>],
    skip_empty_tags: bool,
    converter: &Converter<'_, 'py>,
    null_values: Option<&Bound<'py, PyAny>>,
) -> PyResult<()> {
    // The name of each tag, or "" if it is not a string
    let names: Vec<&str> = tags.iter().map(|(name, _)| {
        name.as_ref().and_then(|name| name.cast::<PyString>().ok()).and_then(|s| s.to_str().ok()).unwrap_or("")
    }).collect();

    result.reserve(100 + comment.len() + tags.len() * (tag_prefix.len() + 50));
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

        let string_val = converter.convert(py, tag_value)?;
        let string_val = string_val.to_str()?;
        if string_val.is_empty() {
            return Err(PyValueError::new_err(format!(
                "Cannot generate NMR-STAR for entry, as empty strings are not valid tag values in NMR-STAR. Please either replace the empty strings with None objects, or set pynmrstar.definitions.STR_CONVERSION_DICT[''] = '.' to have them written as null values. Saveframe: {} Tag: {}",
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
            quoting.write(string_val, result);
            result.extend_from_slice(b";\n");
        } else {
            // Single line format: pad to max_width + 2 spaces
            let formatted_tag_len = tag_prefix.len() + 1 + tag_name.len();
            push_spaces(result, max_width.saturating_sub(formatted_tag_len) + 2);
            quoting.write(string_val, result);
            result.push(b'\n');
        }
    }
    Ok(())
}

const SAVEFRAME_END: &[u8] = b"\nsave_\n";

/// Format a saveframe in NMR-STAR format, given its loops already formatted.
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
    let converter = Converter::new(py, str_conversion_dict)?;
    let mut loops: Vec<&str> = Vec::with_capacity(formatted_loops.len());
    let mut loops_ascii = true;
    for formatted_loop in &formatted_loops {
        let text = formatted_loop.to_str()?;
        // A string has as many bytes of UTF-8 as it has characters only if it is ASCII
        loops_ascii = loops_ascii && text.len() == formatted_loop.len()?;
        loops.push(text);
    }

    // Everything before the loops
    let mut result: Vec<u8> = Vec::new();
    write_saveframe_start(py, &mut result, comment, name, tag_prefix, &tags.0, skip_empty_tags, &converter, null_values)?;

    // The loops follow, and then the saveframe is closed. The loops are most of a saveframe, so
    //  when everything is ASCII they are copied straight into the string returned.
    let ascii = loops_ascii && result.is_ascii();
    let total = result.len() + loops.iter().map(|text| text.len()).sum::<usize>() + SAVEFRAME_END.len();

    if ascii {
        if let Some(mut string) = AsciiString::new(py, total)? {
            let mut written = 0;
            for part in std::iter::once(result.as_slice()).chain(loops.iter().map(|text| text.as_bytes())).chain([SAVEFRAME_END]) {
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
    result.extend_from_slice(SAVEFRAME_END);
    new_string(py, &result, false)
}

/// A loop to format: its tags, category, and data.
type LoopArguments<'py> = (TagNames<'py>, PyBackedStr, Bound<'py, PyAny>);
/// A saveframe to format: its comment, name, tag prefix, tags, and loops.
type SaveframeArguments<'py> = (PyBackedStr, PyBackedStr, PyBackedStr, Tags<'py>, Vec<LoopArguments<'py>>);

/// Format saveframes in NMR-STAR format, one after another and separated by newlines, after `header`.
///
/// The result is what formatting each loop with format_loop(), then each saveframe with
/// format_saveframe(), and then joining those would be, and values are converted to strings in
/// the same order. But the text of an entry is large enough that copying it from each of those
/// to the next takes as long as formatting it does, so this writes all of it straight to where
/// it goes.
///
/// Raises an exception if anything can't be formatted, or if it needs handling which only Python
/// has. The caller must then format the saveframes one at a time, which raises the right exception.
#[pyfunction]
pub fn format_saveframes<'py>(
    py: Python<'py>,
    header: &str,
    saveframes: Vec<SaveframeArguments<'py>>,
    skip_empty_loops: bool,
    skip_empty_tags: bool,
    str_conversion_dict: Option<&Bound<'py, PyAny>>,
    null_values: &Bound<'py, PyAny>,
) -> PyResult<Bound<'py, PyString>> {
    let converter = Converter::new(py, str_conversion_dict)?;

    // The columns to print of each loop, in order, if not all of them. They are found before any
    //  value is converted to a string, so that if a loop turns out to need Python's handling,
    //  no value is converted both here and there - which could be seen, if converting a value
    //  does more than that.
    let mut loop_columns: Vec<Option<Vec<usize>>> = Vec::new();
    if skip_empty_tags {
        for (_, _, _, _, loops) in &saveframes {
            for (tags, _, data) in loops {
                loop_columns.push(if data.is_empty()? { None } else { Some(columns_with_data(&tags.0, data, null_values)?) });
            }
        }
    }
    let mut loop_columns = loop_columns.iter();

    let mut result = Text { text: Vec::with_capacity(header.len() + 256), tables: Vec::new() };
    result.text.extend_from_slice(header.as_bytes());

    let mut plans = Vec::new();
    for (idx, (comment, name, tag_prefix, tags, loops)) in saveframes.iter().enumerate() {
        if idx > 0 {
            result.text.push(b'\n');
        }
        // The loops of a saveframe are read before its tags, as they are when each is formatted
        //  on its own
        for (tags, category, data) in loops {
            let columns = loop_columns.next().and_then(|columns| columns.as_deref());
            // A loop with only null values has no tags left to print
            if columns.is_some_and(|columns| columns.is_empty()) {
                continue;
            }
            plans.push(LoopPlan::new(py, &tags.0, category, data, skip_empty_loops, &converter, columns)?);
        }
        write_saveframe_start(py, &mut result.text, comment, name, tag_prefix, &tags.0, skip_empty_tags, &converter, Some(null_values))?;
        for plan in plans.drain(..) {
            result.add_loop(plan);
        }
        result.text.extend_from_slice(SAVEFRAME_END);
    }
    result.into_py_string(py)
}

/// The columns of a loop which have a value that is not null-equivalent, for skip_empty_tags.
///
/// Fails if printing only those columns is something Loop.filter() would refuse to do, or would do
/// differently: if there are no tags, or one is not a tag Loop.add_tag() accepts unchanged.
fn columns_with_data<'py>(tags: &[Bound<'py, PyString>], data: &Bound<'py, PyAny>, null_values: &Bound<'py, PyAny>) -> PyResult<Vec<usize>> {
    let needs_python = || PyRuntimeError::new_err("Loop needs to be filtered by Loop.filter()");

    if tags.is_empty() {
        return Err(needs_python());
    }
    let mut names = std::collections::HashSet::with_capacity(tags.len());
    for tag in tags {
        let name = tag.to_str()?;
        let is_simple = !name.is_empty() && name.bytes().all(|b| (0x21..=0x7E).contains(&b) && b != b'.');
        if !is_simple || !names.insert(name.to_ascii_lowercase()) || null_values.contains(tag)? {
            return Err(needs_python());
        }
    }

    let mut has_data = vec![false; tags.len()];
    // The last value in each column found to be null, as the next one is usually the same object
    let mut last_null: Vec<Option<Bound<'py, PyAny>>> = vec![None; tags.len()];
    for row in data.cast::<PyList>()?.iter() {
        let row = row.cast_into::<PyList>()?;
        if row.len() != tags.len() {
            return Err(needs_python());
        }
        for (col, has_data) in has_data.iter_mut().enumerate() {
            if *has_data {
                continue;
            }
            let value = row.get_item(col)?;
            if last_null[col].as_ref().is_some_and(|last| last.is(&value)) {
                continue;
            }
            if null_values.contains(&value)? {
                last_null[col] = Some(value);
            } else {
                *has_data = true;
            }
        }
    }
    Ok((0..tags.len()).filter(|&col| has_data[col]).collect())
}

/// Formatted text, from which to make a Python string. The rows of loops - nearly all of the
/// text of a large entry - are only written once the string has been allocated, straight into it.
struct Text {
    /// All of the text but the tables
    text: Vec<u8>,
    /// The tables, and the position in the text at which each goes
    tables: Vec<(usize, Measured)>,
}

impl Text {
    fn add_loop(&mut self, plan: LoopPlan) {
        if self.text.is_empty() {
            self.text = plan.header.into_bytes();
        } else {
            self.text.extend_from_slice(plan.header.as_bytes());
        }
        if let Some(measured) = plan.data {
            if measured.multiline_size == 0 {
                self.tables.push((self.text.len(), measured));
            } else {
                measured.write_multiline(&mut self.text);
            }
            self.text.extend_from_slice(LOOP_END);
        }
    }

    fn into_py_string<'py>(self, py: Python<'py>) -> PyResult<Bound<'py, PyString>> {
        let total = self.text.len() + self.tables.iter().map(|(_, table)| table.table_size()).sum::<usize>();
        let ascii = self.tables.iter().all(|(_, table)| table.ascii) && self.text.is_ascii();

        // ASCII can be written straight into the string returned
        let mut string = if ascii { AsciiString::new(py, total)? } else { None };
        let mut buffer: Vec<u8> = Vec::new();
        let out: &mut [MaybeUninit<u8>] = match &mut string {
            Some(string) => string.text(),
            None => {
                buffer.reserve_exact(total);
                &mut buffer.spare_capacity_mut()[..total]
            }
        };

        let mut written = 0;
        let mut copied = 0;
        for (position, table) in &self.tables {
            put(out, written, &self.text[copied..*position]);
            written += position - copied;
            copied = *position;
            let size = table.table_size();
            table.write_table(&mut out[written..written + size]);
            written += size;
        }
        put(out, written, &self.text[copied..]);
        written += self.text.len() - copied;

        match string {
            Some(string) => Ok(string.finish(written)),
            None => {
                assert_eq!(written, total);
                // SAFETY: all `total` bytes of the spare capacity were written above: each piece
                //  of the text, and each table (the whole of which write_table() writes), in turn
                unsafe { buffer.set_len(total) };
                new_string(py, &buffer, false)
            }
        }
    }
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

    /// The value at an index, which the row had when its length was checked.
    fn get(&self, idx: usize) -> PyResult<Bound<'py, PyAny>> {
        match self {
            // Fails if a list was shortened by the Python code run converting a value
            Row::List(list) => list.get_item(idx).map_err(|_| PyIndexError::new_err("list index out of range")),
            Row::Tuple(tuple) => tuple.get_item(idx),
            Row::Other(values) => Ok(values[idx].clone()),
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
                "Cannot generate NMR-STAR for entry, as empty strings are not valid tag values in NMR-STAR. Please either replace the empty strings with None objects, or set pynmrstar.definitions.STR_CONVERSION_DICT[''] = '.' to have them written as null values.\nLoop: {} Row: {} Column: {}",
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

    fn num_rows(&self) -> usize {
        self.changed.len() / self.num_cols.div_ceil(64)
    }

    /// The size of a row which has no multiline values
    fn row_size(&self) -> usize {
        6 + self.widths.iter().sum::<usize>()
    }

    /// The size of the rows, when there are no multiline values: every row is then the same
    /// size, so the size of the result is known before it is written.
    fn table_size(&self) -> usize {
        self.num_rows() * self.row_size()
    }

    /// Print the data rows, none of which has a multiline value, into `out` - which is
    /// table_size() bytes, all of which are written.
    fn write_table(&self, out: &mut [MaybeUninit<u8>]) {
        let num_rows = self.num_rows();
        let row_size = self.row_size();
        assert_eq!(out.len(), num_rows * row_size);
        let mut values = self.values();

        // Each value is at its column's offset. Each row starts as a copy of the row above,
        //  so only the values which differ from the ones above them need writing.
        let offsets: Vec<usize> = self.widths.iter().scan(5, |pos, width| {
            let offset = *pos;
            *pos += width;
            Some(offset)
        }).collect();
        // The length of the value written above in each column
        let mut lengths_above = vec![0; self.num_cols];
        let mut start = 0;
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
    }

    /// Print the data rows, some of which have multiline values.
    fn write_multiline(&self, result: &mut Vec<u8>) {
        let num_rows = self.num_rows();
        result.reserve(num_rows * self.row_size() + self.multiline_size + 16);
        let mut values = self.values();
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
                    push_spaces(result, col_width - text.len());
                }
            }
            result.push(b'\n');
        }
    }
}

/// The state of the first pass of formatting a loop: what has been measured, and the value last
/// read in each column.
struct Reader<'a, 'py> {
    converter: &'a Converter<'a, 'py>,
    category: &'a str,
    /// The number of values each row must have
    num_tags: usize,
    /// The columns of the data to print, if not all of them
    columns: Option<&'a [usize]>,
    measured: Measured,
    /// The string last read in each column
    previous: Vec<Option<Bound<'py, PyString>>>,
    /// The value last read in each column, if the string it was converted to is the one it
    /// always would be (see Converter::is_unchanged() and is_constant()), and null otherwise. A
    /// value which is the same object as this is written as the one above it is, without
    /// looking at the object. The values are kept alive by `previous`, or by `constants`.
    unchanged: Vec<*mut ffi::PyObject>,
    /// The value last read in each column, if it is in `unchanged` and is not the string in
    /// `previous`. Empty until there is one.
    constants: Vec<Option<Bound<'py, PyAny>>>,
}

impl<'a, 'py> Reader<'a, 'py> {
    /// Read the rows of a loop's data: convert every value to a string, determine how it must be
    /// quoted, and track the column widths.
    fn read_rows(&mut self, py: Python<'py>, data: &Bound<'py, PyList>) -> PyResult<()> {
        let num_cols = self.measured.num_cols;
        // The rows are those the list has as each is reached, up to the number it started with:
        //  converting a value can run Python code, which could change the list
        let num_rows = data.len();
        let mut row_idx = 0;
        while row_idx < num_rows.min(data.len()) {
            let row = row_at(data, row_idx)?;
            let row_len = match sequence_len(&row) {
                Some(len) => Ok(len),
                None => Err(Row::new(row.clone())?),
            };
            let len = match &row_len {
                Ok(len) => *len,
                Err(other) => other.len(),
            };
            if len != self.num_tags {
                return Err(InvalidStateError::new_err(format!(
                    "The number of tags must match the width of the data. Error in loop '{}'. \
                     In this case, there are {} tags, and row number {} has {} tags.",
                    self.category, self.num_tags, row_idx, len
                )));
            }

            self.measured.add_row();
            let other = match row_len {
                Ok(_) if self.read_in_place(py, row_idx, &row)? => None,
                Ok(_) => Some(Row::new(row)?),
                Err(other) => Some(other),
            };
            if let Some(other) = other {
                match self.columns {
                    None => other.for_each(num_cols, |col_idx, value| self.read(py, row_idx, col_idx, value))?,
                    Some(columns) => {
                        for (col_idx, &column) in columns.iter().enumerate() {
                            self.read(py, row_idx, col_idx, other.get(column)?)?;
                        }
                    }
                }
            }
            row_idx += 1;
        }
        Ok(())
    }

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
            let string_val = self.converter.convert(py, &value)?;
            if self.converter.is_constant(py, &value) {
                let unchanged = value.as_ptr();
                if self.constants.is_empty() {
                    self.constants.resize(self.measured.num_cols, None);
                }
                self.constants[col_idx] = Some(value);
                (unchanged, string_val)
            } else {
                (std::ptr::null_mut(), string_val)
            }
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
    #[inline(always)]
    fn read_in_place(&mut self, py: Python<'py>, row_idx: usize, row: &Bound<'py, PyAny>) -> PyResult<bool> {
        match self.columns {
            None => self.read_items(py, row_idx, row, |col_idx| col_idx),
            Some(columns) => self.read_items(py, row_idx, row, |col_idx| columns[col_idx]),
        }
    }

    /// Read the values of a row which is a list or a tuple, in place: for each column, the one at
    /// the index `column` gives, which is less than the number of tags. Returns false, having
    /// read nothing, if it is neither.
    #[cfg(not(any(Py_GIL_DISABLED, PyPy, GraalPy, pynmrstar_portable)))]
    #[inline(always)]
    fn read_items(&mut self, py: Python<'py>, row_idx: usize, row: &Bound<'py, PyAny>, column: impl Fn(usize) -> usize) -> PyResult<bool> {
        let num_cols = self.measured.num_cols;
        let row_ptr = row.as_ptr();
        // SAFETY: the row is a list or a tuple where it is read as one. Each item is read at
        //  an index within the row's current size - converting a value can run Python code,
        //  which could shorten a list - and is used at once, while the row still refers to it.
        unsafe {
            if ffi::PyList_Check(row_ptr) != 0 {
                for col_idx in 0..num_cols {
                    let index = column(col_idx) as ffi::Py_ssize_t;
                    if index >= ffi::PyList_GET_SIZE(row_ptr) {
                        return Err(PyIndexError::new_err("list index out of range"));
                    }
                    let item = ffi::PyList_GET_ITEM(row_ptr, index);
                    if item != self.unchanged[col_idx] {
                        self.read_new(py, row_idx, col_idx, Bound::from_borrowed_ptr(py, item))?;
                    }
                }
                Ok(true)
            } else if ffi::PyTuple_Check(row_ptr) != 0 {
                // The size of a tuple does not change, and the row has been checked to have a
                //  value for each tag
                for col_idx in 0..num_cols {
                    let item = ffi::PyTuple_GET_ITEM(row_ptr, column(col_idx) as ffi::Py_ssize_t);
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
    fn read_items(&mut self, _py: Python<'py>, _row_idx: usize, _row: &Bound<'py, PyAny>, _column: impl Fn(usize) -> usize) -> PyResult<bool> {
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

const LOOP_END: &[u8] = b"\n   stop_\n";

/// A loop ready to be printed: its text up to the data, and the data if there is any, after
/// which the loop is closed.
struct LoopPlan {
    header: String,
    data: Option<Measured>,
}

impl LoopPlan {
    /// `columns` are those to print, if not all of them. There must then be data.
    fn new<'py>(py: Python<'py>, tags: &[Bound<'py, PyString>], category: &str, data: &Bound<'py, PyAny>,
                skip_empty_loops: bool, converter: &Converter<'_, 'py>, columns: Option<&[usize]>) -> PyResult<Self> {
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
                return Ok(LoopPlan { header: String::new(), data: None });
            } else if tags.is_empty() {
                return Ok(LoopPlan { header: "\n   loop_\n\n   stop_\n".to_string(), data: None });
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
        let mut add_tag = |tag: &Bound<'py, PyString>| {
            header.push_str("      ");
            header.push_str(category);
            header.push('.');
            header.push_str(tag.to_str()?);
            header.push('\n');
            PyResult::Ok(())
        };
        match columns {
            Some(columns) => columns.iter().try_for_each(|&column| add_tag(&tags[column]))?,
            None => tags.iter().try_for_each(add_tag)?,
        }
        header.push('\n');

        if data.is_empty() {
            header.push_str("\n   stop_\n");
            return Ok(LoopPlan { header, data: None });
        }

        // First pass: convert every value to a string, determine how it must be quoted, and
        //  track the column widths. The second pass prints the rows, once there is a string
        //  to print them into.
        let num_cols = columns.map_or(tags.len(), |columns| columns.len());
        let mut reader = Reader {
            converter,
            category,
            num_tags: tags.len(),
            columns,
            measured: Measured::new(data.len(), num_cols),
            previous: vec![None; num_cols],
            unchanged: vec![std::ptr::null_mut(); num_cols],
            constants: Vec::new(),
        };
        reader.read_rows(py, &data)?;
        Ok(LoopPlan { header, data: Some(reader.measured) })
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
    let converter = Converter::new(py, str_conversion_dict)?;
    let plan = LoopPlan::new(py, &tags.0, category, data, skip_empty_loops, &converter, None)?;
    let mut result = Text { text: Vec::new(), tables: Vec::with_capacity(1) };
    result.add_loop(plan);
    result.into_py_string(py)
}
