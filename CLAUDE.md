# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

PyNMRSTAR is a Python library for reading, writing, and manipulating NMR-STAR data files, maintained by BMRB (Biological Magnetic Resonance Bank). It uses a hybrid Rust+Python implementation where the Rust code (via PyO3/maturin) handles parsing and formatting for performance.

## Build and Test Commands

All commands should be run in the virtual environment:

```bash
# Activate virtual environment (managed by uv)
source .venv/bin/activate

# Development install (builds Rust extension)
uv pip install -e .

# Build just the Rust extension
maturin develop

# Run full test suite
python -m pynmrstar.unit_tests

# Run specific test module
python -m unittest pynmrstar.unit_tests.test_entry

# Run with coverage
coverage run --source=pynmrstar -m pynmrstar.unit_tests
coverage report

# Build documentation
cd docs && make html
```

## Releasing

**Keep `pyproject.toml`'s `version` in step with `docs/release-notes.rst`.** Whenever you add release notes, check that
the version at the top of `docs/release-notes.rst` matches `version` in `pyproject.toml`. If you start a new section,
bump `version` to match in the same commit. If you add to an existing section, make sure `version` already matches it.
Never leave notes for an unreleased version while `pyproject.toml` still names the last released one. If you do, `v3`
gets merged and tagged with the old version, and the PyPI upload fails because that version already exists. (This
happened with 3.6.2.)

Releases are built and uploaded to PyPI by GitHub Actions, not locally:

1. Development happens on `v3-dev`; CI (`.github/workflows/continous_integration.yml`) runs the tests on pushes to it
   and on pull requests into `v3`.
2. Bump `version` in `pyproject.toml` (the only place it is set) and add a section to `docs/release-notes.rst`.
3. Merge `v3-dev` into `v3` with a pull request.
4. Run `./release.sh`, which checks the above and gives a link to create the GitHub release (tag `vX.Y.Z` on `v3`;
   pre-releases are tagged on `v3-dev` with `./release.sh v3-dev`).
5. Publishing the GitHub release runs `.github/workflows/manylinux_wheel_builder.yml`, which builds the wheels
   (cibuildwheel) and sdist and uploads them to PyPI via trusted publishing.

## Architecture

### Core Data Model Hierarchy

```
Entry (represents an NMR-STAR entry, e.g., BMRB entry 15000)
  └── Saveframe (groups related data, e.g., "entry_information")
        ├── Tags (single-value key-value pairs)
        └── Loop (tabular data with rows/columns)
```

### Key Source Files

| File | Purpose |
|------|---------|
| `pynmrstar/entry.py` | Entry class - main container for NMR-STAR data |
| `pynmrstar/saveframe.py` | Saveframe class - groups tags and loops |
| `pynmrstar/loop.py` | Loop class - tabular data handling |
| `pynmrstar/schema.py` | Schema validation using BMRB dictionary |
| `pynmrstar/_internal.py` | File I/O, network requests, JSON serialization |
| `src/parser.rs` | Rust parser (performance-critical) |
| `src/scan.rs` | Finds the parser's ordinary tokens 64 bytes at a time (SSE2, NEON, or portable code) |
| `src/accelerators.rs` | Rust formatting for loops, saveframes, and whole entries |
| `src/convert.rs` | Converts loop data for `convert_data_types=True`, each distinct value of a column once |

### Rust/Python Boundary

The Rust code in `src/` provides:
- `parse()` - Tokenize and parse NMR-STAR text
- `quote_value()` - Proper quoting of values for output
- `format_loop()` / `format_saveframe()` - Fast string formatting
- `format_saveframes()` - Formats saveframes and their loops into one string; `Entry` and `Saveframe` use it unless
  a saveframe or loop is of a subclass or has had `format()` or `__str__()` replaced
- `convert_rows()` - Converts the data types of loop data

Python code handles the object model, validation, and public API.

### Construction Patterns

All core classes use factory methods for construction:
- `from_file()`, `from_string()`, `from_database()`, `from_scratch()`, `from_json()`, `from_template()`

Container protocol is fully supported (`__getitem__`, `__iter__`, `__len__`, etc.).

### Tag Format

Tags follow the pattern `_Category.tag_name`. Categories are extracted/formatted via `format_category()` which adds the `_` prefix and strips the tag suffix.

## Test Structure

Tests are in `pynmrstar/unit_tests/`:
- `test_entry.py`, `test_saveframe.py`, `test_loop.py` - Core class tests
- `test_schema.py`, `test_parser.py`, `test_utils.py` - Supporting tests
- `sample_files/` - Test data files
- `naughty-strings/` - Edge case string testing

## External Dependencies

- BMRB API at `https://api.bmrb.io/v2` for fetching entries
- Schema loaded from packaged reference or BMRB GitHub
