Release notes
=============

3.6.5
~~~~~

Minor improvements:

- Creating an entry with :py:meth:`pynmrstar.Entry.from_template` is about eight times as fast, and
  :py:meth:`pynmrstar.Entry.normalize` is about three times as fast for an entry created that way. The ``from_template()``
  and ``sort_tags()`` methods of :py:class:`pynmrstar.Saveframe` and :py:class:`pynmrstar.Loop` are faster as well. What
  they return is unchanged.
- Validating is faster, most of all for entries with a lot of data: :py:meth:`pynmrstar.Entry.validate` and
  :py:meth:`pynmrstar.Entry.validate_full` are at least three times as fast for a 7 MB entry. What they report is unchanged.
- :py:meth:`pynmrstar.Entry.normalize` is about twice as fast for large entries. ``add_missing_tags()``, comparing loops which
  differ, and :py:meth:`pynmrstar.Entry.from_database` with ``convert_data_types=True`` are faster as well.

3.6.4
~~~~~

Minor improvements:

- Reading NMR-STAR is 2.6 times as fast over the whole BMRB archive, and nearly 4 times as fast for entries larger than
  1 MB.
- Writing NMR-STAR is twice as fast over the whole archive. With ``skip_empty_tags=True`` it is 7 times as fast.
- Reading with ``convert_data_types=True`` is 2.6 times as fast over the whole archive.
- What is read and written is unchanged, other than by the bug fixes below.

Bug fixes:

- ``from_file()`` and ``from_string()`` of :py:class:`pynmrstar.Entry` and :py:class:`pynmrstar.Saveframe` now use the
  ``schema`` they are given when ``convert_data_types=True``. It was ignored, and the default schema used instead.
- Writing an entry, saveframe, or loop with ``skip_empty_tags=True`` no longer raises a ``ValueError`` if a loop has
  only null values. As none of its tags would be printed, the loop is left out.
- :py:func:`pynmrstar.utils.quote_value` returned what it had returned before for a value equal to the one given, even
  if the two are not written the same way: after ``Decimal('1.5')``, ``Decimal('1.50')`` was written as ``1.5``, and
  after ``0.0``, ``-0.0`` was written as ``0.0``. It also kept returning what a value was written as before
  ``STR_CONVERSION_DICT`` was changed. Writing entries, saveframes and loops was not affected.
- The error raised when a value to be written is an empty string suggested setting ``STR_CONVERSION_DICT[''] = None``.
  It now suggests ``STR_CONVERSION_DICT[''] = '.'``. Either writes the empty string as the null value ``.``, but with
  ``None``, :py:func:`pynmrstar.utils.quote_value` returns ``None`` for it, and validating and comparing treat it as
  the text ``None`` rather than as a null value. If you set it to ``None``, what is written does not change.

Deprecations:

- :py:func:`pynmrstar.utils.quote_value` no longer caches what it returns, which is what fixes the bug above, so a
  change to ``STR_CONVERSION_DICT`` takes effect right away. ``quote_value.cache_clear()`` has nothing left to clear:
  calling it still works, but does nothing other than raise a :py:exc:`DeprecationWarning`. Nothing in the library
  calls ``quote_value()`` when writing NMR-STAR, so the cache no longer made writing faster; code which calls it
  directly for many values will find it somewhat slower.

3.6.3
~~~~~

Minor improvements:

- ``import pynmrstar`` is about three times as fast, as ``requests`` is now only imported when needed.
- Minor parser improvements in worst-case scenarios.

Bug fixes:

- Fixes to :py:meth:`pynmrstar.Entry.normalize`, which could change what a reference is to. Entries whose saveframes and
  rows are already numbered 1, 2, 3, ... with nothing missing were only affected by the labels problem.

  Since 3.6.0:

  - ``_Assembly_segment_description.Assembly_segment_ID`` follows the segment it names, rather than being numbered
    1, 2, 3, ...
  - Saveframes with whitespace in their name, which can't be written, are renamed along with the references to them. Only
    the references were changed, so they no longer matched.
  - It is up to nine times as fast.

  In all versions:

  - References to a row which is renumbered are now updated when they give only its number, as most do. For example,
    removing the first of three experiments renumbered the others, but left ``_Chem_shift_experiment.Experiment_ID`` as
    it was, and so naming the wrong experiment. (Experiments have only been renumbered since 3.6.0, but this affected
    other loops before then, such as ``_Entity_assembly``.) If a reference could be to more than one row, or is to a row
    which isn't there and another row would get its number, the rows keep the numbers they have.
  - If there is a reference to a saveframe which isn't there, and another saveframe would get its number, the saveframes
    in that category keep the numbers they have and a warning is logged. Removing the first of two entities but not its
    chemical shifts used to make them the other entity's.
  - Blank references to a saveframe stay blank. Those which the dictionary requires a value for were pointed at the last
    saveframe which had no ID. In 3.6.2 this included ``_Entity_assembly`` rows with a label for a ``chem_comp``.
  - The rows of a saveframe with no ID, or with the same ID as another, are given their own saveframe's new ID rather than
    another's. If the rows of a saveframe with no ID agree on what it was, references to that number follow it.
  - Where a loop has several labels for the same kind of saveframe, each sets its own ID. All of the IDs of an ``_Angle``
    or ``_Torsion_angle`` were set from its last label, and either of the citations in ``_Chem_shift_ref`` was used for
    both. A label whose own ID tag is missing no longer sets a different one.
  - Rows with an ``Ordinal`` are sorted by number even if one of them is blank. They were sorted as text, putting 10
    before 2 (and since 3.6.0, then renumbered in that order), or raised a ``TypeError`` if the blank was ``None``.
  - A saveframe with no ID tag is sorted after one with a blank ID, so normalizing again doesn't renumber them.
  - A ``chem_comp`` with no ID tag no longer raises an ``IndexError``, and one with a blank ID doesn't blank its rows'.

3.6.2
~~~~~

Minor improvements:

- The packaged NMR-STAR dictionary is now version 3.2.14.1. It fixes the ``Temp_calibration_method``
  enumeration of ``_Auto_relaxation_list``, ``_Heteronucl_T1rho_list``, and ``_Heteronucl_T2_list``, in which
  "solid lead nitrate" had been truncated to "solid", so validation reported the real value as not allowed.

Bug fixes:

- :py:meth:`pynmrstar.Entry.from_database` can load chemcomps again (e.g. ``Entry.from_database('chemcomp_ATP')``).
  It lowercased the ID it was given, but the API looks chemcomps up by their uppercase ligand code, so every chemcomp
  was reported as not existing. The ligand code may now be given in any case.
- :py:meth:`pynmrstar.Entry.normalize` no longer nulls an ``*_ID`` tag whose ``*_label`` points at a saveframe with no
  ID of its own; the existing value is kept. For example, ``_Entity.Nonpolymer_comp_ID`` was wiped when the
  ``chem_comp`` saveframe it named had a null ``_Chem_comp.ID``. This applies to both free and loop tags.
- :py:meth:`pynmrstar.Entry.normalize` no longer fills in blank references to a loop's row index. When a row that had
  no index was numbered, every blank reference to that index was pointed at it. For example, a blank
  ``_Entity_poly_seq.Comp_index_ID`` would be made to name whichever residue had been missing its
  ``_Entity_comp_index.ID``. Blank references now stay blank.
- :py:meth:`pynmrstar.Entry.normalize` now numbers a row-index column that other tags refer to even when it has
  more than one blank. Several blanks were treated as duplicate indexes, so the column was left unnumbered.

3.6.1
~~~~~

Minor improvements:

- Parsing NMR-STAR is now between 1.3 and 2 times as fast, with the largest gains for the largest entries.
- Parsed entries take around 40% less memory, and the most memory used while parsing a large entry is around a
  quarter of what it was.
- Writing NMR-STAR (``str()`` and ``format()`` on entries, saveframes, and loops) is between 1.5 and 3 times as
  fast, with the largest gains for the largest entries.
- The result of parsing, and the output written, are unchanged.
- Altogether, parsing is now around 8 to 13 times as fast, and writing around 11 to 30 times as fast, as in 3.3.6,
  the last release using the C module.
- Supports free-threaded Python 3.14 and later (3.14t) without enabling the GIL, so several threads can parse and
  write entries at once.


3.6.0
~~~~~

Major improvements:

- New :py:meth:`pynmrstar.Entry.validate_full`, which validates a whole entry against the full NMR-STAR
  dictionary and returns a list of :py:class:`pynmrstar.ValidationIssue` objects rather than strings. Each issue
  has a :py:class:`pynmrstar.Severity`, a stable check name (e.g. ``tag.missing``), the saveframe, loop, tag,
  and row it came from, and a ``details`` dictionary holding the rest of what its message says (the expected
  value, the tag that should come first, ...), so results can be filtered, compared across runs, located, and
  reworded. It reports everything :py:meth:`pynmrstar.Entry.validate` does, plus the checks of BMRB's own
  validator: saveframe structure (duplicate names and categories, missing mandatory categories, ordering,
  ``Sf_framecode`` and ``Sf_category`` mismatches), mandatory tags including the dictionary's conditional
  rules, unknown, misplaced, invalid, duplicated, and out-of-order tags, row index numbering, references to
  parent values and saveframes that do not exist, local IDs, and sample components. Validate against the
  requirements of the public archive (``profile='public'``, the default) or BMRB's internal annotation
  requirements (``profile='internal'``). Findings BMRB's validator does not make are at
  :py:attr:`pynmrstar.Severity.STRICT`, and ``metadata_only=True`` limits the per-value checks to the
  dictionary's metadata tags, as BMRB's validator does. Messages are written for people and may be reworded in
  later releases; code that needs fixed wording should build it from the check name and ``details``.
- :py:class:`pynmrstar.Schema` now loads the whole NMR-STAR dictionary distribution rather than only the tag
  table: enumerations, saveframe categories, per-profile mandatory flags, conditional rules, the relationships
  between tags, and default values. The distribution (dictionary version 3.2.14.0) is packaged with the library
  and used by default, without touching the network. ``Schema(version='latest')`` downloads and caches the
  newest dictionary release, and ``Schema(version='x.y.z.w')`` loads a specific release (3.2.14.0 or later) from
  the package or the cache, otherwise downloading the release tagged ``nmr-star-vx.y.z.w`` in the dictionary
  repository and caching it. ``schema_file`` may now also be a directory holding a dictionary distribution.
- New :py:func:`pynmrstar.repair.insert_mandatory_tags`, which adds the tags (and if need be, loops) the
  dictionary requires but an entry lacks, and :py:meth:`pynmrstar.Entry.add_row_indexes`, which numbers every
  loop's row index column.
- :py:class:`pynmrstar.exceptions.ParsingError` now reliably carries the line the problem is on as its
  ``line_number`` attribute, including for problems found while adding tags to a saveframe or loop, and
  correctly for files containing multi-line values that start on the same line as their semicolon.

Potentially breaking changes:

- The existing ``validate()`` methods of entries, saveframes, and loops now also report values outside a closed
  enumeration (or which differ from an enumerated value only by capitalization), dates which do not exist,
  non-ASCII characters, and loop rows in which every value is null. Entries which previously validated without
  errors may now report some.
- :py:meth:`pynmrstar.Entry.normalize` now also repairs saveframe references: it sets every ``Sf_framecode`` tag
  to the name of its saveframe, replaces whitespace in saveframe references with underscores, and adds a
  missing ``$`` to them. It fills in the ID tag paired with a saveframe reference outside of a loop, as it
  already did within loops.
- :py:meth:`pynmrstar.Entry.normalize` now renumbers the row index column the dictionary defines for every loop,
  rather than only columns named ``ID`` (and never ``_Experiment.ID``), and rewrites the references to the
  numbers that change. Where a reference cannot be followed unambiguously, or the column already contains
  duplicate values, a referenced column is left as it is.
- A ``Sf_framecode`` tag whose value differs from its saveframe's name is now a parse warning rather than an
  error: it is logged, and only raises a ParsingError when parsing with ``raise_parse_warnings=True``. The
  saveframe keeps the name from its ``save_`` header, and the mismatch is reported by
  :py:meth:`pynmrstar.Entry.validate_full`.
- The text of parse errors has changed: the line number is no longer part of the message, but appended by
  ``str()`` as "Error detected on line N." and available as ``ParsingError.line_number``.
- The packaged ``reference_files/schema.csv`` has been replaced by the dictionary distribution's files,
  starting with ``reference_files/xlschem_ann.csv``. ``pynmrstar.definitions.SCHEMA_URL`` now points at
  the distribution's tag table on the ``nmr-star-production`` branch rather than the one in the root of the
  dictionary repository. A :py:class:`pynmrstar.Schema` loaded from the dictionary distribution has a
  ``schema_file`` of None.


3.5.3
~~~~~

Packaging fixes:

- Wheels are now provided for Python 3.14.
- PyNMRSTAR now declares that it requires Python 3.8 or newer. Versions since 3.4.0 could be installed on Python 3.7,
  but failed when imported.


3.5.2
~~~~~

Minor improvements:

- Parsing NMR-STAR is now more than twice as fast again, and nearly three times as fast for entries with many
  saveframes. Adding a saveframe while parsing previously took time proportional to the number of saveframes
  already read.
- Writing NMR-STAR (``str()`` and ``format()`` on entries, saveframes, and loops) is more than twice as fast.
- The output of both is unchanged.
- :py:meth:`pynmrstar.Entry.get_json`, :py:meth:`pynmrstar.Saveframe.get_json`, :py:meth:`pynmrstar.Loop.get_json`,
  :py:meth:`pynmrstar.Entry.get_tag`, :py:meth:`pynmrstar.Saveframe.get_tag`, and :py:meth:`pynmrstar.Loop.get_tag`
  are now typed to reflect the different shapes of result they return depending on their arguments.
- Getting a saveframe from an entry using a key which is not a name, an ordinal, or a slice now raises a clear
  ValueError, rather than a KeyError.


3.5.1
~~~~~

Minor improvements:

- Further code optimizations have decreased NMR-STAR parsing time by nearly another 50%.
- Saveframe and loop properties which were intended to be read only are now properly typed that way to make it clearer
  to end users by surfacing type warnings. Specifically :py:attr:`pynmrstar.Entry.frame_list`,
  :py:attr:`pynmrstar.Saveframe.tags`, :py:attr:`pynmrstar.Saveframe.loops`, and :py:attr:`pynmrstar.Loop.tags`.


3.5.0
~~~~~

Major improvements:

- The library now scans for whitespace in a fully unicode-aware manner. It warns when whitespace other than
  that officially allowed in the STAR specification is found (' ', '\\t', '\\r', '\\n', '\\v') but it still parses it without
  issues. If raise_parse_warnings is set, an exception is thrown.

Minor improvements:

- :py:attr:`pynmrstar.Loop.category` is now a property to be able to validate it when set. Previously,
  invalid loop categories (tag prefixes) could be provided.

Potentially breaking changes:

- `pynmrstar.definitions.WHITESPACE` has been removed. This allowed users to set custom characters that they
  considered whitespace. This functionality was never encouraged. Instead, the standard STAR whitespace characters
  are considered official whitespace characters, but anything in Unicode considered whitespace is also handled properly.

3.4.0
~~~~~

Major improvements:

The C helper module has been reimplemented in Rust and other performance critical functions have also been
moved to the Rust module. (Specifically, the Parsing logic and the loop string formatting logic.) Additional effort
towards maximizing the performance of the Rust module has been made, leading to massive speedups in performance
of common actions.

- Parsing a file is now nearly twice as fast.
- Rendering an Entry to a string is now nearly three times as fast.

This change is tested to be and understood to be fully backwards compatible, but due to the major nature of the
change is getting a new minor version number.

3.3.6
~~~~~

Update :py:meth:`pynmrstar.Entry.from_file`, :py:meth:`pynmrstar.Saveframe.from_file`, :py:meth:`pynmrstar.Loop.from_file`,
:py:meth:`pynmrstar.Entry.write_to_file`, and :py:meth:`pynmrstar.Saveframe.write_to_file`
to support Path objects in addition to strings for the file name.

3.3.5
~~~~~

No code changes, just repackaging to fix some build issues in previous releases. Dropping official support for
Python3.7 but the code still runs without issue in Python3.7 environments.

3.3.4
~~~~~

Minor improvements:

- Support creating :py:class:`pynmrstar.Entry`, :py:class:`pynmrstar.Saveframe`, and :py:class:`pynmrstar.Loop`
  objects from string or from file while specifying a Schema object to be used rather than the default schema.


3.3.3
~~~~~

Minor improvements:

- Preserve whatever capitalization was used when calling :py:meth:`pynmrstar.Loop.get_tags` with ``dict_result=True``
  so that it is easy to index into the resulting dictionary.

Other changes:

- Updates to the package metadata to tell PyPI that Python versions through 3.12 are supported.
- Minor updates to the documentation.
- Ended official support for end-of-life Python 3.6 and stopped building wheels for it. You should
  still be able to install on 3.6 if you are able to build cnmrstar from source. Alternatively, use version 3.3.2.

3.3.2
~~~~~

Minor improvements:

- Fix a bug in :py:attr:`pynmrstar.Saveframe.category` which incorrectly modified the sf_category tag and value. Note
  that setting the category now creates a `Sf_framecode` tag if it wasn't previously present, since there is no way
  to set the category of a saveframe otherwise.
- Fix a bug in :py:meth:`pynmrstar.Entry.remove_empty_saveframes` which failed to remove all saveframes when
  removing more than one saveframe.

3.3.1
~~~~~

Minor improvements:

- The module now uses it's own `pynmrstar` logger rather than the default (root) logger. This enables
  the end user of the library to have much better control over the log level and output of the logging,
  and avoids setting state on the root logger in a way that could conflict with calling code.
- It is now possible to specify `raise_parse_warnings` when calling :py:meth:`pynmrstar.Entry.from_file`,
  :py:meth:`pynmrstar.Entry.from_string`, :py:meth:`pynmrstar.Saveframe.from_file`,
  :py:meth:`pynmrstar.Saveframe.from_string`, :py:meth:`pynmrstar.Loop.from_file`,
  and :py:meth:`pynmrstar.Loop.from_string`. This will result in certain ignorable but technically wrong
  issues found when parsing to result in throwing of a :py:exc:`pynmrstar.exceptions.ParsingError` rather
  than just a warning being logged. Use this if you want to ensure that you never silently parse invalid files.
- Some exceptions are displayed with less of a traceback when the traceback is not relevant to the exception.

3.3.0
~~~~~

:py:meth:`pynmrstar.Loop.add_data` has been significantly improved. Adding data to a loop used to be somewhat
cumbersome, but the function has been updated to support adding data in two new ways which should be significantly
easier. For one, you can provide a list of dictionaries of tags to add. For example, adding
``[{'name': 'Jeff', 'location': 'Connecticut'}, {'name': 'Chad', 'location': 'Madison'}]`` to a loop will add two new
rows, and set the values of ``name`` and ``location`` to the values provided. If there are other tags in the loop, they will
be assigned null values for the rows corresponding to the tags added.

An additional way to add data, is adding a dictionary of lists, as such (corresponds to the example above):
``{'name': ['Jon', 'Connecticut'], 'location': ['Chad', 'Madison']}``. This will also create two new rows in the loop
and assign the values provided.

For both of these, any tags present in the loop for which you do no provide values, or tags for which you provide fewer
values than other tags, will have the remaining values filled in with null values.

See the function help/documentation (:py:meth:`pynmrstar.Loop.add_data`) for more details. The original functionality
has been preserved for backwards compatibility, though the new functionality is expected to be easier to use and lead
to more readable code.

Other minor improvements:

- When checking if a token found in a data block while parsing is in the reserved keywords,
  perform the check case-insensitively.
- Fix a typo in an error message.

3.2.1
~~~~~

Minor improvements.

Changes:

- Improved retry logic to better handle throttling on the server.
- Fixed a bug in the retry logic which would return the wrong content type
  under certain circumstances.
- Better detection of ReadTheDocs environment to determine if check for cnmrstar
  is needed.


3.2.0
~~~~~

Performance, performance, and packaging!

This release makes some relatively large under-the-hood changes to improve performance, as well
as to set up the library for further performance improvements in the future. Attempts were made to
avoid changes which could impact current code, but a few (unlikely to be an issue) breaking changes have
been made.

PyNMR-STAR is now distributed in binary (wheel) form! This not only should speed up installation, but it will
also allow us to more tightly integrate the c library in the future, leading to even faster code.

Changes:

- Significant speed improvements all over the library:

  - Formatting an Entry object as a string is now up to four times faster under certain circumstances,
    but significantly faster under all circumstances.
  - Deleting saveframes from entries with a large number of saveframes is now significantly faster
  - :py:class:`pynmrstar.Entry`, :py:class:`pynmrstar.Saveframe`, and :py:class:`pynmrstar.Loop`
    equality comparisons are much faster (and also more exacting - see the breaking changes).
  - Iterating over saveframes in an entry, Loops in a saveframe, and rows in a loop is now roughly twice as fast

-  Added new :py:meth:`pynmrstar.Saveframe.remove_loop`, :py:meth:`pynmrstar.Saveframe.remove_tag`, and
   :py:meth:`pynmrstar.Loop.remove_tag` methods. All are capable of removing more than one loop/tag (respectively)
   at a time. Please use these rather than `del saveframe[tag]` constructions as it is less ambiguous as to whether a tag
   or loop will be removed for others reading your code.
-  A bug which erroneously omitted loops when getting the string representation of a saveframe with no tags
   has been resolved. This shouldn't have been triggered in practice, since :py:class:`pynmrstar.Saveframe` objects,
   to be valid NMR-STAR, require at least two tags. (The ``Sf_framecode`` and ``Sf_category`` tags.)

Potentially breaking changes:

- Equality checks operate differently. Before, :py:class:`pynmrstar.Entry`, :py:class:`pynmrstar.Saveframe`, and
  :py:class:`pynmrstar.Loop` classes, when compared using the `__eq__` built-in, performed a "NMR-STAR-aware" comparison. This meant comparing
  tag names case insensitively, etc. This was very slow, and may have lead to confusing behavior in some circumstances. If
  you want to perform this type of comparison, use :py:meth:`pynmrstar.Entry.compare`, :py:meth:`pynmrstar.Saveframe.compare`, and
  :py:meth:`pynmrstar.Loop.compare` and check if the list of differences is empty. `__eq__` now checks if the objects have the same exact
  contents - including source, tag capitalization, etc. Previously the string representation of an entry would compare equal
  to the actual Entry object, for example.
- If you use :py:func:`pynmrstar.utils.quote_value` (very unlikely) and you also modify
  :py:attr:`pynmrstar.definitions.STR_CONVERSION_DICT` (extraordinarily unlikely) then you must call
  :py:func:`pynmrstar.utils.quote_value.clear_cache` before performing any operations which render objects
  as NMR-STAR strings.
- :py:meth:`pynmrstar.Saveframe.delete_tag` has been renamed to :py:meth:`pynmrstar.Saveframe.remove_tag`.
  :py:meth:`pynmrstar.Loop.delete_tag` has been renamed to :py:meth:`pynmrstar.Loop.remove_tag`.
  :py:meth:`pynmrstar.Loop.delete_data_by_tag_value` has been renamed to :py:meth:`pynmrstar.Loop.remove_data_by_tag_value`.
  :py:meth:`pynmrstar.Entry.delete_empty_saveframes` has been renamed to :py:meth:`pynmrstar.Entry.remove_empty_saveframes`.
  All of the original methods remain for now in a deprecated state. Please update them as they will be removed in the 4.0 release.
- :py:attr:`pynmrstar.Entry.frame_list`, :py:attr:`pynmrstar.Saveframe.tags`, :py:attr:`pynmrstar.Saveframe.category`,
  :py:attr:`pynmrstar.Saveframe.loops`, and :py:attr:`pynmrstar.Loop.tags` have all been converted into properties. Of them,
  only :py:attr:`pynmrstar.Saveframe.category` can be set - the others are read only. Please use the built in functions to modify
  these rather than manually modifying the returned lists. In version 4.0, modifying these directly will be impossible as they
  will become iterators, and all modification must be done through the provided methods. This will allow for more speed
  improvements in the library, as well as more robust sanity checks.

3.1.1
~~~~~

Changes:

-  Significant extra detail added to most error messages.
-  A new exception called :py:exc:`pynmrstar.exceptions.InvalidStateError` is thrown when trying to
   perform actions which cannot be completed because the current state of the
   objects cannot be properly mapped to NMR-STAR. When using the appropriate setters and getters
   rather than directly modifying object attributes, it is somewhat hard to create such invalid states. The exception
   inherits from :py:exc:`ValueError` (which is the exception that used to be thrown in these circumstances) so no code changes
   should be necessary to catch these exceptions.
-  The parser now properly handles some ultra rare edge cases during loop parsing during which it previously either
   threw exceptions when it shouldn't have, or failed to throw an exception when it should have.
-  Deprecated :py:meth:`pynmrstar.Loop.add_data_by_tag`. This was originally used
   internally when parsing an entry, but it is recommended
   to use :py:meth:`pynmrstar.Loop.add_data` instead, or
   ``loop[['Number', 'Unit']] = [[1,2,3],['db', 'atm', 'bar']]`` style
   assignments. New methods to make tag assignment in a loop easier are also being considered.

Potentially breaking changes:

-  Saveframe tags no longer store the line number from which a tag was
   originally read. This was not always set anyway, since saveframes could also be created from
   scratch. This was also never advertised to calling code, so it's very unlikely this change will affect you.
-  Long deprecated methods :py:meth:`!pynmrstar.Loop.add_column`,
   :py:meth:`pynmrstar.Loop.add_data_by_column`, and :py:meth:`pynmrstar.Loop.get_columns` were removed.
   Also, the long deprecated root level reference to :py:func:`~pynmrstar.utils.iter_entries` was removed,
   but the function is still available in :py:mod:`pynmrstar.utils`.

3.1.0
~~~~~

Changes:

-  PyNMRSTAR automatically retries fetching an entry from the BMR API
   using an exponential backoff if rate limited.
-  PyNMRSTAR now lists the package :doc:`Requests <requests:index>` as a requirement, which
   allows it to significantly speed up fetching entries
   from the database. It will still work if requests is not installed
   though, as in the case where you have checked out
   the code locally and don't have requests installed - you just won't
   get the enhanced performance.

Breaking changes:

-  The default value of ``skip_empty_loops`` of the methods
   :py:meth:`pynmrstar.Entry.write_to_file` and :py:meth:`pynmrstar.Saveframe.write_to_file` has
   been changed to ``True`` to write out empty loops. Technically
   according to the NMR-STAR format, empty loops should
   be omitted. In practice, many libraries fail to treat a missing tag
   as equivalent to a present but null tag, and
   would be confused by the fact that reading in a file and writing it
   back out again would cause these empty loops to
   go missing. You can still manually specify ``skip_empty_loops=True``
   to maintain the previous behavior.

3.0.9
~~~~~

Changes:

-  The library now tolerates keywords (``save_``, ``stop_``, etc.) that are
   not entirely lowercase which is technically allowed according to the STAR
   specification.
-  Minor improvements to the c module

Breaking changes:

-  When calling :py:meth:`pynmrstar.Loop.filter` with ``ignore_missing_tags=False``,
   the Loop will now throw a :py:exc:`KeyError` rather than a :py:exc:`ValueError`.

3.0.8
~~~~~

Changes:

-  Extra validation of tag names in saveframes and loops to ensure that
   users do not create tag names which contain whitespace or are the empty string.
-  :py:attr:`pynmrstar.Saveframe.name` has been converted to a property from an attibute.
   This allows extra verification of the saveframe name, so that it can also be checked to
   ensure it does not contain whitespace or the empty string. This should generally not
   affect calling code.
-  Updated code to use new api.bmrb.io domain when fetching entries

Potentially breaking change:

-  When the name of a saveframe is reassigned, if the tag ``sf_framecode``,
   is present, it is automatically updated. Also, if the tag ``sf_framecode``
   is assigned, then the saveframe name is updated.

3.0.7
~~~~~

Yanked due to a packaging error.

3.0.6
~~~~~

Changes:

-  If there is an issue with the number of data elements in a loop
   during parsing, raise a :py:exc:`pynmrstar.exceptions.ParsingError` rather than the :py:exc:`ValueError` that
   would be raised normally.
-  :py:meth:`pynmrstar.Entry.write_to_file` had a default value of ``True`` for
   ``skip_empty_tags`` - this value has been changed to a default of ``False`` to match the
   default for :py:meth:`pynmrstar.Saveframe.write_to_file()`.

3.0.5
~~~~~

Changes:

-  Add new :py:exc:`pynmrstar.exceptions.FormattingException`, and throw it when formatting an entry with an
   empty string as a tag value with context information, rather than just allowing
   the :py:exc:`ValueError` from :py:func:`pynmrstar.utils.quote_value` to go uncaught. **Note** - This exception
   has since been renamed to :py:exc:`pynmrstar.exceptions.InvalidStateError`
-  :py:meth:`pynmrstar.Entry.__str__` and :py:meth:`pynmrstar.Saveframe.__str__`
   show empty loops to help development, but :py:meth:`pynmrstar.Entry.format`,
   :py:meth:`pynmrstar.Entry.write_to_file`, :py:meth:`pynmrstar.Saveframe.format`,
   and :py:meth:`pynmrstar.Saveframe.write_to_file` still do not
-  Update to :py:meth:`pynmrstar.Entry.normalize` to ensure that all tags have the proper
   capitalization.
-  Minor improvement in behavior of :py:meth:`pynmrstar.Loop.filter` to preserve the case
   of the existing tags if the filtered tags were the same but with different
   capitalization.

3.0.4
~~~~~

Changes:

-  Update packaging to mark that the 3.x branch is only for Python3.

3.0.2, 3.03
~~~~~~~~~~~

Changes:

-  Minor bug fixes to :py:meth:`pynmrstar.Entry.normalize`

3.0.1
~~~~~

Changes:

-  Added support for ``skip_empty_tags`` in :py:meth:`pynmrstar.Entry.write_to_file`
   and :py:meth:`pynmrstar.Saveframe.write_to_file`.
   Originally it was only available in :py:meth:`pynmrstar.Entry.format`

3.0
~~~

3.0 has been a long time coming! There are some major improvements,
specifically:

- Type annotations for all functions and classes
- Classes are broken out into their own files
- More consistent method naming in a few places
- A lot of minor improvements and cleanup

As much as possible, old method and functions have been preserved with
a :py:exc:`DeprecationWarning` to help you migrate to version 3. Using an editor like PyCharm will show where
your code using the PyNMR-STAR v2 library may be using deprecated methods/functions or have other
incompatibilities with version 3.

If you do not have the time to make the minor changes that may be
needed to start working with version 3, you can continue using the version 2 branch, which will no longer receive
updates, but will still have any major bugs fixed. To do that, either checkout the v2 branch
from GitHub, or if using PyPI, simply specify ``pynmrstar<=3`` rather than ``pynmrstar`` when using
``pip install`` or a ``requirements.txt`` file.

Breaking changes:

-  :py:meth:`pynmrstar.Saveframe.get_tag` now returns a list of values rather than a
   single value. This is to be consistent with :py:meth:`pynmrstar.Loop.get_tag`
   and :py:meth:`pynmrstar.Entry.get_tag`.

   Furthermore, calling :py:meth:`pynmrstar.Entry.get_tag`
   or :py:meth:`pynmrstar.Saveframe.get_tag` will return all values for that
   tag within any children objects. (For example, you can get the
   values of loop tags within a loop in a specific saveframe by calling
   :py:meth:`pynmrstar.Saveframe.get_tag` rather than
   first getting a reference to the Loop and then :py:meth:`pynmrstar.Loop.get_tag`.)
-  Global variables to control behavior have been removed, and
   definitions that under certain circumstances
   might be edited have been moved to the definitions submodule. Those
   previous module-level features have been
   preserved where possible:


-  ``pynmrstar.VERBOSE`` has been replaced with setting the log level using
   the standard logging module
-  ``pynmrstar.RAISE_PARSE_WARNINGS`` has been moved to the
   ``raise_parse_warnings`` argument of the parse() function
   in the parser module
-  ``pynmrstar.SKIP_EMPTY_LOOPS`` is now the default behavior, but empty
   loops can be printed by specifying ``skip_empty_loops=False`` as an argument
   to :py:meth:`pynmrstar.Entry.format`, :py:meth:`pynmrstar.Entry.write_to_file`,
   :py:meth:`pynmrstar.Saveframe.format`, :py:meth:`pynmrstar.Saveframe.write_to_file`,
   :py:meth:`pynmrstar.Loop.format`
-  NMR-STAR 2.1 files are no longer supported. NMR-STAR 2.1 is no longer
   officially supported by the BMRB. Please
   refer to `this resource <https://bmrb.io/bmrb/news/20200407.shtml>`__
   if you still have 2.1 files you need to convert.

Other changes:

-  :py:class:`pynmrstar.Entry`, :py:class:`pynmrstar.Saveframe`, and
   :py:class:`pynmrstar.Loop` have a ``format()`` method to customize how
   the entry is formatted. Use this if you want to only show tags with values,
   hide comments, etc. The ``skip_empty_tags`` argument will only print tags
   with non-null values.
-  :py:attr:`pynmrstar.Entry.entry_id` is now a property rather than a variable. When set,
   it will update the ``Entry_ID`` tags throughout the entry automatically
-  The :py:meth:`pynmrstar.Entry.normalize` method has been made more robust and fully
   featured than in v2.

2.6.5
~~~~~

Releases from this point forward will only fix bugs, no new features
will be added on the 2.x branch. Please prepare to migrate your code to the 3.x
branch once you are running in a Python3 environment.

Changes:

-  Fix a bug in :py:meth:`pynmrstar.Entry.normalize` which sorted loop and saveframe tags
   according to the default schema rather than provided schema.
-  Added :py:exc:`DeprecationWarning` to methods and functions that are removed in
   v3.x releases or will be removed in the future.
-  Fix a bug in :py:meth:`pynmrstar.Loop.filter` triggered when a loop only has one tag.

2.6.4
~~~~~

Changes:

-  Fixed a bug in the c tokenizer which would incorrectly throw a parse
   exception if a file had a comment prior to the ``data_ENTRY_ID`` token.
-  Fixed a bug in :py:meth:`pynmrstar.Loop.add_data` that would replace the
   existing data rather than appending to it.

2.6.3
~~~~~

Changes:

-  Improvements to :py:meth:`pynmrstar.Entry.from_template`
-  Added new :py:attr:`pynmrstar.Saveframe.empty` and :py:attr:`pynmrstar.Loop.empty`
   properties which will indicate if the saveframe or loop has any tag values set.
-  Added option ``default_values`` to :py:meth:`pynmrstar.Entry.from_template`,
   :py:meth:`pynmrstar.Saveframe.from_template` and :py:meth:`pynmrstar.Loop.from_template`
   classmethods which will set tags to the schema defined default value if present.
-  Fix a bug in :py:meth:`pynmrstar.Entry.write_to_file` and :py:meth:`pynmrstar.Saveframe.write_to_file`
   which would write an empty output file if an exception occurred during string formatting.
   Instead the output file is not touched if an error occurs.
-  Updated built-in schema to 3.2.1.5

2.6.2
~~~~~

Changes:

-  Added :py:func:`pynmrstar.utils.iter_entries` generator for retrieving all BMRB entries.
-  Added :py:meth:`pynmrstar.Entry.from_template` method
-  Only print saveframe descriptions once per category
-  Code linting

Breaking changes:

-  Converted ``frame_dict`` and ``category_list`` methods of ``Entry``
   class into properties (:py:attr:`pynmrstar.Entry.frame_dict` and :py:attr:`pynmrstar.Entry.category_list`).
   You will need to remove the () from your code if you use those methods.
