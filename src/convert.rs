//! Converting the values of a loop to the types its tags have in the schema, for
//! convert_data_types=True.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

/// Convert the data types of the values in rows of loop data, in place. `tags` are the full names of
/// the tags of the columns, and `convert_tag` is Schema.convert_tag().
///
/// Each string is only converted once for each column, as values are repeated so often that this is
/// many times faster than converting them all. `convert_tag` must therefore always return the same,
/// immutable, value for the same string.
#[pyfunction]
pub fn convert_rows<'py>(py: Python<'py>, rows: &Bound<'py, PyList>, tags: Vec<Bound<'py, PyString>>,
                         convert_tag: &Bound<'py, PyAny>) -> PyResult<()> {
    // The strings converted in each column, and the last of them and what it was converted to
    let converted: Vec<Bound<'py, PyDict>> = tags.iter().map(|_| PyDict::new(py)).collect();
    let mut last: Vec<Option<(Bound<'py, PyAny>, Bound<'py, PyAny>)>> = vec![None; tags.len()];

    for row in rows.iter() {
        let row = row.cast_into::<PyList>()?;
        for (col, tag) in tags.iter().enumerate() {
            let value = row.get_item(col)?;
            if let Some((last_value, last_result)) = &last[col] {
                if last_value.is(&value) {
                    if !last_result.is(&value) {
                        row.set_item(col, last_result)?;
                    }
                    continue;
                }
            }
            if !value.is_exact_instance_of::<PyString>() {
                row.set_item(col, convert_tag.call1((tag, value))?)?;
                continue;
            }
            let result = match converted[col].get_item(&value)? {
                Some(result) => result,
                None => {
                    let result = convert_tag.call1((tag, &value))?;
                    converted[col].set_item(&value, &result)?;
                    result
                }
            };
            row.set_item(col, &result)?;
            last[col] = Some((value, result));
        }
    }
    Ok(())
}
