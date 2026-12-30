import hashlib
import json
import logging
import re
import warnings
from pathlib import Path
from typing import TextIO, BinaryIO, Union, List, Optional, Dict, Any, Tuple, Sequence, Literal, Callable, Iterator, \
    overload

from pynmrstar import definitions, utils, loop as loop_mod, saveframe as saveframe_mod, parser
from pynmrstar._internal import _json_serialize, _interpret_file_text, _get_entry_from_database, write_to_file
from pynmrstar.exceptions import InvalidStateError
from pynmrstar.schema import Schema
from pynmrstar.validation import Severity, ValidationIssue, _row_index_tag, _value_type, check_saveframes, check_mandatory_tags, \
    check_invalid_tags, check_tag_order, check_row_indexes, check_related_tags, check_local_ids, \
    check_frame_codes, check_sample_saveframe, check_charset, check_empty_rows, check_data_values, \
    check_data_types, check_loop_widths

logger = logging.getLogger('pynmrstar')


def _shared_decoration(first: str, second: str) -> int:
    """How many leading and trailing words two tags' names have in common.

    ``Dipole_1_Comp_index_ID_2`` and ``Dipole_1_Entity_ID_2`` share four
    (``Dipole``, ``1`` and ``ID``, ``2``) -- the words that say which atom a
    column describes, as opposed to what it says about that atom."""

    first_words = first.rsplit('.', 1)[-1].lower().split('_')
    second_words = second.rsplit('.', 1)[-1].lower().split('_')
    length = min(len(first_words), len(second_words))
    leading = 0
    while leading < length and first_words[leading] == second_words[leading]:
        leading += 1
    trailing = 0
    while trailing < length - leading and first_words[-1 - trailing] == second_words[-1 - trailing]:
        trailing += 1
    return leading + trailing


class Entry(object):
    """An object oriented representation of a BMRB entry. You can initialize this
    object several ways; (e.g. from a file, from the official database,
    from scratch) see the class methods below. """

    def __contains__(self, item: Any):
        """ Check if the given item is present in the entry. """

        # Prepare for processing
        if isinstance(item, (list, tuple)):
            to_process: List[Union[str, saveframe_mod.Saveframe, loop_mod.Loop]] = list(item)
        elif isinstance(item, (loop_mod.Loop, saveframe_mod.Saveframe, str)):
            to_process = [item]
        else:
            return False

        for item in to_process:
            if isinstance(item, saveframe_mod.Saveframe):
                if item not in self._frame_list:
                    return False
            elif isinstance(item, (loop_mod.Loop, str)):
                found = False
                for saveframe in self._frame_list:
                    if item in saveframe:
                        found = True
                        break
                if not found:
                    return False
            else:
                return False
        return True

    def __delitem__(self, item: Union['saveframe_mod.Saveframe', int, str]) -> None:
        """Remove the indicated saveframe."""

        if isinstance(item, int):
            try:
                del self._frame_list[item]
            except IndexError:
                raise IndexError(f'Index out of range: no saveframe at index: {item}')
        else:
            self.remove_saveframe(item)

    def __eq__(self, other) -> bool:
        """Returns True if this entry is equal to another entry, false
        if it is not equal."""

        if not isinstance(other, Entry):
            return False

        return (self.entry_id, self._frame_list) == (other.entry_id, other._frame_list)

    @overload
    def __getitem__(self, item: Union[int, str]) -> 'saveframe_mod.Saveframe': ...

    @overload
    def __getitem__(self, item: slice) -> List['saveframe_mod.Saveframe']: ...

    def __getitem__(self, item: Union[int, str, slice]) -> Union['saveframe_mod.Saveframe',
                                                                 List['saveframe_mod.Saveframe']]:
        """Get the indicated saveframe, by name or by position. A slice returns a list of saveframes."""

        if isinstance(item, str):
            return self.get_saveframe_by_name(item)

        # Anything a list accepts as an index - including slices and numpy integers
        try:
            return self._frame_list[item]
        except TypeError:
            raise ValueError("You can only get a saveframe by ordinal or name. You attempted to get: "
                             f"'{repr(item)}'") from None

    def __init__(self, **kwargs) -> None:
        """ You should not directly instantiate an Entry using this method.
            Instead use the class methods:

            :py:meth:`Entry.from_database`, :py:meth:`Entry.from_file`,
            :py:meth:`Entry.from_string`, :py:meth:`Entry.from_scratch`,
            :py:meth:`Entry.from_json`, and :py:meth:`Entry.from_template`"""

        # Default initializations
        self._entry_id: Union[str, int] = 0
        self._frame_list: List[saveframe_mod.Saveframe] = []
        self.source: Optional[str] = None

        # They initialized us wrong
        if len(kwargs) == 0:
            raise ValueError("You should not directly instantiate an Entry using this method. Instead use the "
                             "class methods: Entry.from_database(), Entry.from_file(), Entry.from_string(), "
                             "Entry.from_scratch(), and Entry.from_json().")

        if 'the_string' in kwargs:
            star_text: str = kwargs['the_string']
            self.source = "from_string()"
        elif 'file_name' in kwargs:
            star_text = _interpret_file_text(kwargs['file_name'])
            self.source = f"from_file('{kwargs['file_name']}')"
        # Creating from template (schema)
        elif 'all_tags' in kwargs:
            self._entry_id = kwargs['entry_id']

            saveframe_categories: dict = {}
            schema = utils.get_schema(kwargs['schema'])
            schema_obj = schema.schema
            for tag in [schema_obj[x.lower()] for x in schema.schema_order]:
                category = tag['SFCategory']
                if category not in saveframe_categories:
                    saveframe_categories[category] = True
                    templated_saveframe = saveframe_mod.Saveframe.from_template(category, category + "_1",
                                                                                entry_id=self._entry_id,
                                                                                all_tags=kwargs['all_tags'],
                                                                                default_values=kwargs['default_values'],
                                                                                schema=schema)
                    self._frame_list.append(templated_saveframe)
            entry_saveframe = self.get_saveframes_by_category('entry_information')[0]
            entry_saveframe['NMR_STAR_version'] = schema.version
            entry_saveframe['Original_NMR_STAR_version'] = schema.version
            return
        else:
            # Initialize a blank entry
            self._entry_id = kwargs['entry_id']
            self.source = "from_scratch()"
            return

        # Load the BMRB entry from the file
        parser.parse(star_text,
                     parse_into=self,
                     source=self.source,
                     convert_data_types=kwargs.get('convert_data_types', False),
                     raise_parse_warnings=kwargs.get('raise_parse_warnings', False),
                     schema=kwargs.get('schema', None))

    def __iter__(self) -> saveframe_mod.Saveframe:
        """ Yields each of the saveframes contained within the entry. """

        for saveframe in self._frame_list:
            yield saveframe

    def __len__(self) -> int:
        """ Returns the number of saveframes in the entry."""

        return len(self._frame_list)

    def __repr__(self) -> str:
        """Returns a description of the entry."""

        return f"<pynmrstar.Entry '{self._entry_id}' {self.source}>"

    def __setitem__(self, key: Union[int, str], item: 'saveframe_mod.Saveframe') -> None:
        """Set the indicated saveframe."""

        # It is a saveframe
        if isinstance(item, saveframe_mod.Saveframe):
            # Add by ordinal
            if isinstance(key, int):
                self._frame_list[key] = item

            # TODO: Consider stripping this behavior out - it isn't clear it is useful
            else:
                # Add by key
                contains_frame: bool = False
                for pos, frame in enumerate(self._frame_list):
                    if frame.name == key:
                        if contains_frame:
                            raise ValueError(f"Cannot replace the saveframe with the name '{frame.name} "
                                             f"because multiple saveframes in the entry have the same name. "
                                             f'This library does not allow that normally, as it is '
                                             f'invalid NMR-STAR. Did you manually edit the Entry.frame_list '
                                             f'object? Please use the Entry.add_saveframe() method instead to '
                                             f'add new saveframes.')
                        self._frame_list[pos] = item
                        contains_frame = True

                if not contains_frame:
                    raise ValueError(f"Saveframe with name '{key}' does not exist and therefore cannot be "
                                     f"written to. Use the add_saveframe() method to add new saveframes.")
        else:
            raise ValueError("You can only assign a saveframe to an entry splice. You attempted to assign: "
                             f"'{repr(item)}'")

    def __str__(self, skip_empty_loops: bool = False, skip_empty_tags: bool = False, show_comments: bool = True) -> str:
        """Returns the entire entry in STAR format as a string."""

        saveframes = list(self)

        # Format the entry all at once, if possible
        to_format = []
        seen_categories = set()
        for saveframe_obj in saveframes:
            if type(saveframe_obj) is not saveframe_mod.Saveframe:
                break
            # Only the first saveframe in each category has a comment
            category = saveframe_obj.category
            comment = saveframe_obj._get_comment(True) if show_comments and category not in seen_categories else ""
            seen_categories.add(category)
            to_format.append((saveframe_obj, comment))
        else:
            result = saveframe_mod._format_saveframes(f"data_{self.entry_id}\n\n", to_format,
                                                      skip_empty_loops, skip_empty_tags)
            if result is not None:
                return result

        # Otherwise, format each saveframe individually
        sf_strings = []
        seen_saveframes = {}
        for saveframe_obj in saveframes:
            if saveframe_obj.category in seen_saveframes:
                sf_strings.append(saveframe_obj.format(skip_empty_loops=skip_empty_loops,
                                                       skip_empty_tags=skip_empty_tags, show_comments=False))
            else:
                sf_strings.append(saveframe_obj.format(skip_empty_loops=skip_empty_loops,
                                                       skip_empty_tags=skip_empty_tags, show_comments=show_comments))
                seen_saveframes[saveframe_obj.category] = True

        if not sf_strings:
            return f"data_{self.entry_id}\n\n"
        # Joined in one go, as the saveframes can be large
        return "\n".join([f"data_{self.entry_id}\n", *sf_strings])

    @property
    def category_list(self) -> List[str]:
        """ Returns a list of the unique categories present in the entry. """

        category_list = []
        for saveframe in self._frame_list:
            category = saveframe.category
            if category and category not in category_list:
                category_list.append(category)
        return list(category_list)

    @property
    def empty(self) -> bool:
        """ Check if the entry has no data. Ignore the structural tags."""

        for saveframe in self._frame_list:
            if not saveframe.empty:
                return False

        return True

    @property
    def entry_id(self) -> Union[str, int]:
        """ When read, fetches the entry ID.

        When set, updates the entry ID for the Entry, and updates all the tags which
        are foreign keys of the Entry_ID. (For example, Entry.ID and
        Citation.Entry_ID will be updated, if present.)
        """
        return self._entry_id

    @entry_id.setter
    def entry_id(self, value: Union[str, int]) -> None:
        self._entry_id = value

        schema = utils.get_schema()
        for saveframe in self._frame_list:
            for tag in saveframe.tags:
                fqtn = (saveframe.tag_prefix + "." + tag[0]).lower()

                try:
                    if schema.schema[fqtn]['entryIdFlg'] == 'Y':
                        tag[1] = self._entry_id
                except KeyError:
                    pass

            for loop in saveframe.loops:
                for tag in loop.tags:
                    fqtn = (loop.category + "." + tag).lower()
                    try:
                        if schema.schema[fqtn]['entryIdFlg'] == 'Y':
                            loop[tag] = [self._entry_id] * len(loop[tag])
                    except KeyError:
                        pass

    @property
    def frame_dict(self) -> Dict[str, 'saveframe_mod.Saveframe']:
        """Returns a dictionary of saveframe name -> saveframe object mappings."""

        fast_dict = dict((frame.name, frame) for frame in self._frame_list)

        # If there are no duplicates then continue
        if len(fast_dict) == len(self._frame_list):
            return fast_dict

        # Figure out where the duplicate is
        frame_dict = {}

        for frame in self._frame_list:
            if frame.name in frame_dict:
                raise InvalidStateError("The entry has multiple saveframes with the same name. That is not allowed in "
                                        "the NMR-STAR format. Please remove or rename one. Duplicate name: "
                                        f"'{frame.name}'. Furthermore, please use Entry.add_saveframe() and "
                                        f"Entry.remove_saveframe() rather than manually editing the Entry.frame_list "
                                        f"list, which will prevent this state from existing in the future.")
            frame_dict[frame.name] = frame

        return frame_dict

    @property
    def frame_list(self) -> Sequence['saveframe_mod.Saveframe']:
        return self._frame_list

    @classmethod
    def from_database(cls,
                      entry_num: Union[str, int],
                      convert_data_types: bool = False,
                      schema: Schema = None):
        """Create an entry corresponding to the most up to date entry on
        the public BMRB server. (Requires ability to initiate outbound
        HTTP connections.)

        Setting convert_data_types to True will automatically convert
        the data loaded from the file into the corresponding python type as
        determined by loading the standard BMRB schema. This would mean that
        all floats will be represented as decimal.Decimal objects, all integers
        will be python int objects, strings and vars will remain strings, and
        dates will become datetime.date objects. When printing str() is called
        on all objects. Other that converting uppercase "E"s in scientific
        notation floats to lowercase "e"s this should not cause any change in
        the way re-printed NMR-STAR objects are displayed. Specify a custom
        schema object to use using the schema parameter."""

        return _get_entry_from_database(entry_num,
                                        convert_data_types=convert_data_types,
                                        schema=schema)

    @classmethod
    def from_file(cls,
                  the_file: Union[str, Path, TextIO, BinaryIO],
                  convert_data_types: bool = False,
                  raise_parse_warnings: bool = False,
                  schema: Schema = None):
        """Create an entry by loading in a file. If the_file starts with
        http://, https://, or ftp:// then we will use those protocols to
        attempt to open the file. the_file can be a string path, pathlib.Path 
        object, or an open file handle.
        
        Setting convert_data_types to True will automatically convert
        the data loaded from the file into the corresponding python type as
        determined by loading the standard BMRB schema. This would mean that
        all floats will be represented as decimal.Decimal objects, all integers
        will be python int objects, strings and vars will remain strings, and
        dates will become datetime.date objects. When printing str() is called
        on all objects. Other that converting uppercase "E"s in scientific
        notation floats to lowercase "e"s this should not cause any change in
        the way re-printed NMR-STAR objects are displayed. Specify a custom
        schema object to use using the schema parameter.

        Setting raise_parse_warnings to True will result in the raising of a
        ParsingError rather than logging a warning when non-valid (but
        ignorable) issues are found. """

        return cls(file_name=the_file,
                   convert_data_types=convert_data_types,
                   raise_parse_warnings=raise_parse_warnings,
                   schema=schema)

    @classmethod
    def from_json(cls, json_dict: Union[dict, str]):
        """Create an entry from JSON (serialized or unserialized JSON)."""

        # If they provided a string, try to load it using JSON
        if not isinstance(json_dict, dict):
            try:
                json_dict = json.loads(json_dict)
            except (TypeError, ValueError):
                raise ValueError("The JSON you provided was neither a Python dictionary nor a JSON string.")

        # Make sure it has the correct keys
        if "saveframes" not in json_dict:
            raise ValueError("The JSON you provide must be a hash and must contain the key 'saveframes' - even if the "
                             "key points to 'None'.")
        if "entry_id" not in json_dict and "bmrb_id" not in json_dict:
            raise ValueError("The JSON you provide must be a hash and must contain the key 'entry_id' - even if the"
                             " key points to 'None'.")
        # Until the migration is complete, 'bmrb_id' is a synonym for
        #  'entry_id'
        if 'entry_id' not in json_dict:
            json_dict['entry_id'] = json_dict['bmrb_id']

        # Create an entry from scratch and populate it
        ret = Entry.from_scratch(json_dict['entry_id'])
        ret._frame_list = [saveframe_mod.Saveframe.from_json(x) for x in json_dict['saveframes']]
        ret.source = "from_json()"

        # Return the new loop
        return ret

    @classmethod
    def from_string(cls,
                    the_string: str,
                    convert_data_types: bool = False,
                    raise_parse_warnings: bool = False,
                    schema: Schema = None):
        """Create an entry by parsing a string.


        Setting convert_data_types to True will automatically convert
        the data loaded from the file into the corresponding python type as
        determined by loading the standard BMRB schema. This would mean that
        all floats will be represented as decimal.Decimal objects, all integers
        will be python int objects, strings and vars will remain strings, and
        dates will become datetime.date objects. When printing str() is called
        on all objects. Other that converting uppercase "E"s in scientific
        notation floats to lowercase "e"s this should not cause any change in
        the way re-printed NMR-STAR objects are displayed. Specify a custom
        schema object to use using the schema parameter.

        Setting raise_parse_warnings to True will result in the raising of a
        ParsingError rather than logging a warning when non-valid (but
        ignorable) issues are found."""

        return cls(the_string=the_string,
                   convert_data_types=convert_data_types,
                   raise_parse_warnings=raise_parse_warnings,
                   schema=schema)

    @classmethod
    def from_scratch(cls, entry_id: Union[str, int]):
        """Create an empty entry that you can programmatically add to.
        You must pass a value corresponding to the Entry ID.
        (The unique identifier "xxx" from "data_xxx".)"""

        return cls(entry_id=entry_id)

    @classmethod
    def from_template(cls,
                      entry_id,
                      all_tags=False,
                      default_values=False,
                      schema=None) -> 'Entry':
        """ Create an entry that has all of the saveframes and loops from the
        schema present. No values will be assigned. Specify the entry
        ID when calling this method.

        The optional argument 'all_tags' forces all tags to be included
        rather than just the mandatory tags.

        The optional argument 'default_values' will insert the default
        values from the schema.

        The optional argument 'schema' allows providing a custom schema."""

        schema = utils.get_schema(schema)
        entry = cls(entry_id=entry_id, all_tags=all_tags, default_values=default_values, schema=schema)
        entry.source = f"from_template({schema.version})"
        return entry

    def add_saveframe(self, frame) -> None:
        """Add a saveframe to the entry."""

        if not isinstance(frame, saveframe_mod.Saveframe):
            raise ValueError("You can only add instances of saveframes using this method. You attempted to add "
                             f"the object: '{repr(frame)}'.")

        # Do not allow the addition of saveframes with the same name
        #  as a saveframe which already exists in the entry
        if frame.name in self.frame_dict:
            raise ValueError(f"Cannot add a saveframe with name '{frame.name}' since a saveframe with that "
                             f"name already exists in the entry.")

        self._frame_list.append(frame)

    def compare(self, other) -> List[str]:
        """Returns the differences between two entries as a list.
        Non-equal entries will always be detected, but specific differences
        detected depends on order of entries."""

        diffs = []
        if self is other:
            return []
        if isinstance(other, str):
            if str(self) == other:
                return []
            else:
                return ['String was not exactly equal to entry.']
        elif not isinstance(other, Entry):
            return ['Other object is not of class Entry.']
        try:
            if str(self.entry_id) != str(other.entry_id):
                diffs.append(f"Entry ID does not match between entries: '{self.entry_id}' vs '{other.entry_id}'.")
            if len(self._frame_list) != len(other.frame_list):
                diffs.append(f"The number of saveframes in the entries are not equal: '{len(self._frame_list)}' vs "
                             f"'{len(other.frame_list)}'.")
            for frame in self._frame_list:
                other_frame_dict = other.frame_dict
                if frame.name not in other_frame_dict:
                    diffs.append(f"No saveframe with name '{frame.name}' in other entry.")
                else:
                    comp = frame.compare(other_frame_dict[frame.name])
                    if len(comp) > 0:
                        diffs.append(f"Saveframes do not match: '{frame.name}'.")
                        diffs.extend(comp)

        except AttributeError as err:
            diffs.append(f"An exception occurred while comparing: '{err}'.")

        return diffs

    def add_missing_tags(self, schema: Schema = None, all_tags: bool = False) -> None:
        """ Automatically adds any missing tags (according to the schema)
        to all saveframes and loops and sorts the tags. """

        for saveframe in self._frame_list:
            saveframe.add_missing_tags(schema=schema, all_tags=all_tags)

    def delete_empty_saveframes(self) -> None:
        """ Deprecated. Please use `py:meth:pynmrstar.Entry.remove_empty_saveframes`. """

        warnings.warn('Deprecated. Please use remove_empty_saveframes() instead.', DeprecationWarning)
        return self.remove_empty_saveframes()

    def format(self, skip_empty_loops: bool = True, skip_empty_tags: bool = False, show_comments: bool = True) -> str:
        """ The same as calling str(Entry), except that you can pass options
        to customize how the entry is printed.

        skip_empty_loops will omit printing loops with no tags at all. (A loop with null tags is not "empty".)
        skip_empty_tags will omit tags in the saveframes and loops which have no non-null values.
          (A loop with only null values is omitted entirely.)
        show_comments will show the standard comments before a saveframe."""

        return self.__str__(skip_empty_loops=skip_empty_loops, skip_empty_tags=skip_empty_tags,
                            show_comments=show_comments)

    @overload
    def get_json(self, serialize: Literal[True] = True) -> str: ...
    @overload
    def get_json(self, serialize: Literal[False]) -> dict: ...
    @overload
    def get_json(self, serialize: bool = True) -> Union[dict, str]: ...
    def get_json(self, serialize: bool = True) -> Union[dict, str]:
        """ Returns the entry in JSON format. If serialize is set to
        False a dictionary representation of the entry that is
        serializeable is returned instead."""

        frames = [x.get_json(serialize=False) for x in self._frame_list]

        entry_dict = {
            "entry_id": self.entry_id,
            "saveframes": frames
        }

        if serialize:
            return json.dumps(entry_dict, default=_json_serialize)
        else:
            return entry_dict

    def get_loops_by_category(self, value: str) -> List['loop_mod.Loop']:
        """Allows fetching loops by category."""

        value = utils.format_category(value).lower()

        results = []
        for frame in self._frame_list:
            for one_loop in frame.loops:
                if one_loop.category.lower() == value:
                    results.append(one_loop)
        return results

    def get_saveframe_by_name(self, saveframe_name: str) -> 'saveframe_mod.Saveframe':
        """Allows fetching a saveframe by name."""

        frames = self.frame_dict
        if saveframe_name in frames:
            return frames[saveframe_name]
        else:
            raise KeyError(f"No saveframe with name '{saveframe_name}'")

    def get_saveframes_by_category(self, value: str) -> List['saveframe_mod.Saveframe']:
        """Allows fetching saveframes by category."""

        return self.get_saveframes_by_tag_and_value("sf_category", value)

    def get_saveframes_by_tag_and_value(self, tag_name: str, value: Any) -> List['saveframe_mod.Saveframe']:
        """Allows fetching saveframe(s) by tag and tag value."""

        ret_frames = []

        for frame in self._frame_list:
            results = frame.get_tag(tag_name)
            if results != [] and results[0] == value:
                ret_frames.append(frame)

        return ret_frames

    @overload
    def get_tag(self, tag: str, whole_tag: Literal[False] = False) -> List[Any]: ...
    @overload
    def get_tag(self, tag: str, whole_tag: Literal[True]) -> List[List[Any]]: ...
    @overload
    def get_tag(self, tag: str, whole_tag: bool = False) -> list: ...
    def get_tag(self, tag: str, whole_tag: bool = False) -> list:
        """ Given a tag (E.g. _Assigned_chem_shift_list.Data_file_name)
        return a list of all values for that tag. Specify whole_tag=True
        and the [tag_name, tag_value] pair will be returned."""

        if "." not in str(tag):
            raise ValueError("You must provide the tag category to call this method at the entry level. For "
                             "example, you must provide 'Entry.Title' rather than 'Title' as the tag if calling"
                             " this at the Entry level. You can call Saveframe.get_tag('Title') without issue.")

        results = []
        for frame in self._frame_list:
            results.extend(frame.get_tag(tag, whole_tag=whole_tag))

        return results

    def get_tags(self, tags: list) -> Dict[str, list]:
        """ Given a list of tags, get all of the tags and return the
        results in a dictionary."""

        # All tags
        if tags is None or not isinstance(tags, list):
            raise ValueError("Please provide a list of tags.")

        results = {}
        for tag in tags:
            results[tag] = self.get_tag(tag)

        return results

    def normalize(self, schema: Optional[Schema] = None) -> None:
        """ Sorts saveframes, loops, and tags according to the schema
        provided (or BMRB default if none provided).

        Also repairs saveframe labels and the references to them, re-assigns ID
        tag values, and updates tag links to ID values.

        Saveframes are numbered 1, 2, 3, ... in each category, unless there is a
        reference to one which isn't in the entry and another would be given its
        number. That would make it a reference to the wrong saveframe, so the
        category keeps the numbers it has, and a warning is logged.

        Note that the framecode repairs mean normalizing an entry can *remove* a
        validation finding -- ``validate_full()`` reports a ``Sf_framecode`` that
        disagrees with its saveframe's name, and this fixes exactly that. Run
        validation first if you want to see it. (:meth:`Entry.format` is pure and
        does not normalize, so rendering an entry never has this effect.)"""

        # Assign all the ID tags, and update all links to ID tags
        my_schema = utils.get_schema(schema)

        # Repair the saveframe pointers before anything reads them: the link
        # updating below dereferences a value by stripping its leading '$' and
        # looking the saveframe up by name, so a reference missing its marker or
        # carrying whitespace has to be fixed first or that lookup misses.
        self._fix_framecodes(schema=my_schema)
        self._mark_framecode_values(schema=my_schema)

        # Sort the saveframes according to ID, if an ID exists. Otherwise, still sort by category
        ordering = my_schema.category_order

        def sf_key(_: saveframe_mod.Saveframe) -> Tuple[Union[int, float], Union[int, float], bool]:
            """ Helper function to sort the saveframes.
            Returns (category order, saveframe order, whether there is no ID tag). A saveframe without the tag can't
            be given a number, so it goes after one with a blank ID, which can and so would be before it next time. """

            # If not a real category, generate an artificial but stable order > the real saveframes
            try:
                category_order = ordering.index(_.tag_prefix)
            except (ValueError, KeyError):
                if _.category is None:
                    category_order = float('infinity')
                else:
                    category_order = len(ordering) + abs(int(hashlib.sha1(str(_.category).encode()).hexdigest(), 16))

            # See if there is an ID tag, and it is a number
            saveframe_id = float('infinity')
            try:
                saveframe_id = int(_.get_tag("ID")[0])
            except (ValueError, KeyError, IndexError, TypeError):
                # Either there is no ID, or it is not a number. By default it will sort at the end of saveframes of its
                # category. Note that the entry_information ID tag has a different meaning, but since there should
                # only ever be one saveframe of that category, the sort order for it can be any value.
                pass

            return category_order, saveframe_id, not _.get_tag("ID")

        def loop_key(_) -> Union[int, float]:
            """ Helper function to sort the loops."""

            try:
                return ordering.index(_.category)
            except ValueError:
                # Generate an arbitrary sort order for loops that aren't in the schema but make sure that they
                #  always come after loops in the schema
                return len(ordering) + abs(int(hashlib.sha1(str(_.category).encode()).hexdigest(), 16))

        def sort_by_ordinal(loop: 'loop_mod.Loop') -> None:
            """ Sorts the rows of a loop by its Ordinal tag, if it has one. A row without an ordinal stays after
            the row it follows. If any ordinal isn't a number, the rows are left in the order they are in, rather
            than sorting them as text (as Loop.sort_rows() would) and so putting 10 before 2."""

            position = loop.tag_index('Ordinal')
            if position is None:
                return
            ordinals = []
            ordinal = float('-infinity')
            for row in loop.data:
                if row[position] not in definitions.NULL_VALUES:
                    try:
                        ordinal = float(row[position])
                    except (ValueError, TypeError):
                        return
                ordinals.append(ordinal)
            order = sorted(range(len(ordinals)), key=ordinals.__getitem__)
            loop.data = [loop.data[_] for _ in order]

        # Go through all the saveframes
        for each_frame in self._frame_list:
            each_frame.sort_tags(schema=my_schema)
            # Iterate through the loops
            for each_loop in each_frame:
                each_loop.sort_tags(schema=my_schema)

                # See if we can sort the rows (in addition to tags)
                sort_by_ordinal(each_loop)
            each_frame.loops.sort(key=loop_key)
        self._frame_list.sort(key=sf_key)

        # Calculate all the categories present
        categories: set = set()
        for each_frame in self._frame_list:
            categories.add(each_frame.category)

        # tag_prefix -> tag -> original value -> mapped value
        mapping: dict = {}

        # The start of every key which is looked up in the mapping. Nothing refers to most loop tags, so there is no
        #  need to store all of their values.
        referred_to = {f"{_['Foreign Table']}.{_['Foreign Column']}" for _ in my_schema.schema.values()
                       if _.get('Foreign Table')}

        # id() of a saveframe -> its original number, and the one it has been given
        local_ids: Dict[int, Tuple[Any, Any]] = {}

        # Label tag -> the ID tag which goes with it, as worked out by id_tag_for(). Kept with the schema, as finding
        #  one means going through all of its tags.
        id_tags: Dict[str, Optional[str]] = my_schema._label_id_tags

        def id_tag_for(label: str, tags: Sequence[str]) -> Optional[str]:
            """ The one of the given tags which holds the ID of the saveframe the label tag names. A category
            describing several atoms has a label and an ID for each -- Entity_label_1 goes with Entity_ID_1, and not
            with Entity_ID_2 -- so where there are several take the one whose name is most like the label's. That is
            decided from all of the tags the category can have: if the label's own ID tag isn't one of those given,
            the others are still not its ID. """

            if label not in id_tags:
                foreign_table = my_schema.schema[label]['Foreign Table']
                prefix = label.rsplit('.', 1)[0] + '.'
                matches = [candidate for candidate, candidate_schema in my_schema.schema.items()
                           if candidate.startswith(prefix) and
                           # Tags added with Schema.add_tag() don't have these
                           candidate_schema.get('Foreign Table') == foreign_table and
                           candidate_schema.get('Foreign Column') == 'ID' and
                           candidate_schema.get('entryIdFlg') != 'Y']
                id_tags[label] = max(matches, key=lambda _: _shared_decoration(label, _), default=None)
            return id_tags[label] if id_tags[label] in tags else None

        def holds_own_id(tag_schema: dict, frame: saveframe_mod.Saveframe) -> bool:
            """ Whether a loop tag holds the number of the saveframe the loop is in. """

            return tag_schema['lclSfIdFlg'] == 'Y' and tag_schema['entryIdFlg'] != 'Y' and \
                tag_schema['BMRB data type'] == 'int' and \
                f"_{tag_schema['Foreign Table']}".lower() == (frame.tag_prefix or '').lower()

        # A saveframe with no ID may still have rows which say what it was. id() of a saveframe -> (the tag it is the
        #  value of, the value). Only if they all agree, and no other saveframe has or had that number.
        ids_from_rows: Dict[int, Tuple[str, Any]] = {}
        claims: Dict[Tuple[str, str], int] = {}
        for each_frame in self._frame_list:
            frame_id = next(iter(each_frame.get_tag('ID')), None)
            found = {}
            if frame_id not in definitions.NULL_VALUES:
                found[(f'{each_frame.tag_prefix}.id'.lower(), str(frame_id))] = None
            else:
                for each_loop in each_frame:
                    for x, tag in enumerate(each_loop.tags):
                        tag_schema = my_schema.schema.get(f'{each_loop.category}.{tag}'.lower())
                        if tag_schema and holds_own_id(tag_schema, each_frame):
                            parent = f"{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']}"
                            for row in each_loop.data:
                                if row[x] not in definitions.NULL_VALUES:
                                    found[(f'_{parent}'.lower(), str(row[x]))] = (parent, row[x])
                if len(found) == 1:
                    ids_from_rows[id(each_frame)] = next(iter(found.values()))
            for claim in found:
                claims[claim] = claims.get(claim, 0) + 1
        ids_from_rows = {frame: (parent, value) for frame, (parent, value) in ids_from_rows.items()
                         if claims[(f'_{parent}'.lower(), str(value))] == 1}

        # id() of a saveframe -> the number to give it: 1, 2, 3, ... in each category
        numbers: Dict[int, Any] = {}
        # The same, for the categories in which that changes a number a saveframe has. The key is the ID tag.
        renumbered: Dict[str, List['saveframe_mod.Saveframe']] = {}
        original_numbers: Dict[int, Any] = {}
        for each_category in categories:
            for number, each_frame in enumerate(self.get_saveframes_by_category(each_category), 1):
                numbers[id(each_frame)] = number
                id_tag = f'{each_frame.tag_prefix}.id'.lower()
                id_schema = my_schema.schema.get(id_tag)
                if not id_schema or id_schema.get('lclSfIdFlg') != 'Y' or id_schema.get('entryIdFlg') == 'Y' or \
                        id_schema.get('BMRB data type') != 'int':
                    continue
                original = next(iter(each_frame.get_tag('ID')), None)
                if original in definitions.NULL_VALUES:
                    original = ids_from_rows.get(id(each_frame), (None, None))[1]
                original_numbers[id(each_frame)] = original
                if original not in definitions.NULL_VALUES and str(original) != str(number):
                    renumbered.setdefault(id_tag, [])
        if renumbered:
            for each_frame in self._frame_list:
                if id(each_frame) in original_numbers:
                    renumbered.get(f'{each_frame.tag_prefix}.id'.lower(), []).append(each_frame)

            for id_tag, missing in self._references_to_missing(renumbered, original_numbers, id_tag_for, holds_own_id,
                                                               my_schema).items():
                frames = renumbered[id_tag]
                captured = {value: tag for value, tag in missing.items()
                            if value in {str(numbers[id(_)]) for _ in frames}}
                if not captured:
                    continue
                # Another saveframe would get the number, and the reference would become one to it
                described = ', '.join(f'{captured[_]} {_}' for _ in sorted(captured, key=int))
                logger.warning(f"Not renumbering the {frames[0].category} saveframes, as there are references to ones "
                               f"which don't exist and they would become references to others: {described}")
                # Any which have no number get one which nothing has, and nothing refers to
                in_use = [str(original_numbers[id(_)]) for _ in frames] + list(missing)
                unused = max((int(_) for _ in in_use if _.isdecimal()), default=0) + 1
                for each_frame in frames:
                    numbers[id(each_frame)] = original_numbers[id(each_frame)]
                    if numbers[id(each_frame)] in definitions.NULL_VALUES:
                        numbers[id(each_frame)] = unused
                        unused += 1

        # Reassign the ID tags first
        for each_category in categories:

            # First in the saveframe tags
            for each_frame in self.get_saveframes_by_category(each_category):
                new_number = numbers[id(each_frame)]
                for tag in each_frame.tags:
                    tag_schema = my_schema.schema.get(f"{each_frame.tag_prefix}.{tag[0]}".lower())
                    if not tag_schema:
                        continue

                    # Make sure the capitalization of the tag is correct
                    tag[0] = tag_schema['Tag field']

                    if tag_schema['lclSfIdFlg'] == 'Y':
                        # If it's an Entry_ID tag, set it that way
                        if tag_schema['entryIdFlg'] == 'Y':
                            mapping[f'{each_frame.tag_prefix[1:]}.{tag[0]}.{tag[1]}'] = self._entry_id
                            tag[1] = self._entry_id
                        # Must be an integer to avoid renumbering the chem_comp ID, for example
                        elif tag_schema['BMRB data type'] == "int":
                            prev_tag = tag[1]
                            local_ids.setdefault(id(each_frame), (prev_tag, new_number))
                            tag[1] = str(new_number) if isinstance(prev_tag, str) else new_number
                            # A saveframe which had no ID cannot have been referred to by it, and a blank
                            # reference is not a reference to it: mapping '.' would point every blank reference
                            # at the last saveframe numbered.
                            if prev_tag not in definitions.NULL_VALUES:
                                mapping[f'{each_frame.tag_prefix[1:]}.{tag[0]}.{prev_tag}'] = tag[1]
                        # We need to still store all the other tag values too
                        else:
                            mapping[f'{each_frame.tag_prefix[1:]}.{tag[0]}.{tag[1]}'] = tag[1]
                    else:
                        mapping[f'{each_frame.tag_prefix[1:]}.{tag[0]}.{tag[1]}'] = tag[1]

                # There may not be an ID tag, but the rows of its loops still have to say which saveframe they're in
                local_ids.setdefault(id(each_frame), (None, new_number))

                # If they said which that was, references to that number are to this saveframe
                if id(each_frame) in ids_from_rows:
                    parent, value = ids_from_rows[id(each_frame)]
                    mapping[f'{parent}.{value}'] = str(new_number) if isinstance(value, str) else new_number

                # Then in the loop
                for loop in each_frame:
                    for x, tag in enumerate(loop.tags):
                        tag_schema = my_schema.schema.get(f"{loop.category}.{tag}".lower())
                        if not tag_schema:
                            continue

                        # Make sure the tags have the proper capitalization
                        loop.tags[x] = tag_schema['Tag field']

                        # (If a row is too short, go through them all the same, to raise the IndexError)
                        mapping_key = f'{loop.category[1:]}.{tag}'
                        store = mapping_key in referred_to or any(len(row) <= x for row in loop.data)
                        if not store and loop.data and tag_schema['lclSfIdFlg'] != 'Y':
                            continue

                        for row in loop.data:
                            # We don't re-map loop IDs, but we should still store them
                            if store:
                                mapping[f'{mapping_key}.{row[x]}'] = row[x]

                            if tag_schema['lclSfIdFlg'] == 'Y':
                                # If it's an Entry_ID tag, set it that way
                                if tag_schema['entryIdFlg'] == 'Y':
                                    row[x] = self._entry_id
                                # Integers are numbered below, along with the references to them. If that was done
                                #  here the new number would be taken for an original one, and mapped again.
                                elif tag_schema['BMRB data type'] == "int":
                                    pass
                                # Handle chem_comp and it's ilk
                                else:
                                    parent_id_tag = f"{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']}"
                                    parent_id_value = next(iter(each_frame.get_tag(parent_id_tag)), None)
                                    # A saveframe with no ID says nothing about what its rows' should be
                                    if parent_id_value in definitions.NULL_VALUES:
                                        continue
                                    if isinstance(row[x], str):
                                        row[x] = str(parent_id_value)
                                    else:
                                        row[x] = parent_id_value

        # The saveframes by name, once a label has to be looked up. None are renamed from here on.
        frames_by_name: Optional[Dict[str, 'saveframe_mod.Saveframe']] = None

        # Now fix any other references
        for saveframe in self:
            # Position of an ID tag -> the ID of the saveframe the label beside it names
            labelled: Dict[int, Any] = {}
            for tag in saveframe.tags:
                tag_schema = my_schema.schema.get(f"{saveframe.tag_prefix}.{tag[0]}".lower())
                if not tag_schema:
                    continue
                if tag_schema['Foreign Table'] and tag_schema['Sf pointer'] != 'Y':

                    if tag[1] in definitions.NULL_VALUES:
                        if tag_schema['Nullable']:
                            continue
                        else:
                            logger.warning("A foreign key tag that is not nullable was set to "
                                           f"a null value. Tag: {saveframe.tag_prefix}.{tag[1]} Primary key: "
                                           f"{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']} "
                                           f"Value: {tag[1]}")

                    try:
                        tag[1] = mapping[f"{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']}.{tag[1]}"]
                    except KeyError:
                        logger.warning(f'The tag {saveframe.tag_prefix}.{tag[0]} has value {tag[1]} '
                                       f'but there is no valid primary key.')

                # A free saveframe pointer with an ID tag beside it: the pointer
                # names the saveframe, so the ID is whatever that saveframe's
                # own ID tag says. The loop version of this is below; free tags
                # need it too, and _Entity.Nonpolymer_comp_label paired with
                # _Entity.Nonpolymer_comp_ID is the common case. A saveframe
                # with no ID of its own says nothing about what the ID should
                # be, so the value already there is kept rather than nulled.
                elif tag_schema['Foreign Table'] and tag_schema['Foreign Column'] == 'Sf_framecode':
                    if tag[1] in definitions.NULL_VALUES:
                        continue
                    names = [f'{saveframe.tag_prefix}.{_[0]}'.lower() for _ in saveframe.tags]
                    id_tag = id_tag_for(f'{saveframe.tag_prefix}.{tag[0]}'.lower(), names)
                    if id_tag is not None:
                        if frames_by_name is None:
                            frames_by_name = self.frame_dict
                        try:
                            target_id = frames_by_name[str(tag[1])[1:]].get_tag('ID')[0]
                        except (KeyError, IndexError):
                            logger.warning(f'Missing frame {tag[1]} pointed to by {saveframe.tag_prefix}.{tag[0]}')
                        else:
                            if target_id not in definitions.NULL_VALUES:
                                labelled[names.index(id_tag)] = target_id
            # Set once every tag has been read, or a new ID could be taken for an original one and mapped again
            for position, target_id in labelled.items():
                saveframe.tags[position][1] = target_id

            # Now apply the remapping to loops...
            for loop in saveframe:
                for x, tag in enumerate(loop.tags):
                    tag_schema = my_schema.schema.get(f"{loop.category}.{tag}".lower())
                    if not tag_schema:
                        continue

                    # The ID of the saveframe this loop is in: rows without it are given it, and rows with the
                    #  saveframe's original ID get its new one, even if another saveframe had the same ID. If the
                    #  saveframe had no ID all of its rows get the new one, as the number they have could now be
                    #  another saveframe's.
                    original_id = new_id = None
                    had_no_id = False
                    #  (A saveframe with no category isn't numbered, so it has nothing to give them.)
                    if tag_schema['lclSfIdFlg'] == 'Y' and tag_schema['entryIdFlg'] != 'Y' and \
                            tag_schema['BMRB data type'] == 'int' and id(saveframe) in local_ids:
                        original_id, new_id = local_ids[id(saveframe)]
                        if not holds_own_id(tag_schema, saveframe):
                            original_id = None
                        elif original_id in definitions.NULL_VALUES:
                            original_id = None
                            had_no_id = True

                    if new_id is not None or (tag_schema['Foreign Table'] and tag_schema['Sf pointer'] != 'Y'):
                        for row in loop.data:
                            if new_id is not None and (had_no_id or row[x] in definitions.NULL_VALUES):
                                row[x] = str(new_id) if isinstance(row[x], str) else new_id
                                continue
                            if original_id is not None and str(row[x]) == str(original_id):
                                row[x] = str(new_id) if isinstance(original_id, str) else new_id
                                continue
                            if not tag_schema['Foreign Table']:
                                continue

                            if row[x] in definitions.NULL_VALUES:
                                if tag_schema['Nullable']:
                                    continue
                                else:
                                    logger.warning("A foreign key reference tag that is not nullable was set to "
                                                   f"a null value. Tag: {loop.category}.{tag} Foreign key: "
                                                   f"{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']} "
                                                   f"Value: {row[x]}")
                            try:
                                row[x] = mapping[
                                    f"{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']}.{row[x]}"]
                            except KeyError:
                                if (loop.category == '_Atom_chem_shift' or loop.category == '_Entity_comp_index') and \
                                        (tag == 'Atom_ID' or tag == 'Comp_ID'):
                                    continue
                                logger.warning(f'The tag {loop.category}.{tag} has value {row[x]} '
                                               f'but there is no valid primary key '
                                               f"{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']} "
                                               f"with the tag value.")

                # If there is both a label tag and an ID tag, do the reassignment. This is after all of the remapping,
                #  or a new ID could be taken for an original one and mapped again.
                loop_tags = [f'{loop.category}.{_}'.lower() for _ in loop.tags]
                for x, tag in enumerate(loop.tags):
                    tag_schema = my_schema.schema.get(loop_tags[x])
                    if not tag_schema:
                        continue

                    # We found a framecode reference
                    if tag_schema['Foreign Table'] and tag_schema['Foreign Column'] == 'Sf_framecode':

                        # Check if there is a tag pointing to the 'ID' tag
                        id_tag = id_tag_for(loop_tags[x], loop_tags)
                        if id_tag is None:
                            continue
                        tag_pos = loop_tags.index(id_tag)

                        for row in loop.data:
                            # Check if the tag is null
                            if row[x] in definitions.NULL_VALUES:
                                if not tag_schema['Nullable']:
                                    logger.warning(f"A foreign saveframe reference tag that is not nullable was"
                                                   f" set to a null value. Tag: {loop.category}.{tag} "
                                                   f"Foreign saveframe: {tag_schema['Foreign Table']}"
                                                   f".{tag_schema['Foreign Column']}")
                                continue
                            if frames_by_name is None:
                                frames_by_name = self.frame_dict
                            try:
                                target_id = frames_by_name[row[x][1:]].get_tag('ID')[0]
                            except (KeyError, IndexError):
                                logger.warning(f"Missing frame {row[x]} pointed to by {loop.category}.{tag}")
                            else:
                                # As for the free tags above: no ID on
                                # the target keeps the one already here.
                                if target_id not in definitions.NULL_VALUES:
                                    row[tag_pos] = target_id

        # Renumber every loop's row-index column, and rewrite the references
        # to the numbers that change. See _renumber_row_indexes().
        self._renumber_row_indexes(my_schema)

    def _references_to_missing(self, id_tags: Dict[str, List['saveframe_mod.Saveframe']], numbers: Dict[int, Any],
                               id_tag_for: Callable, holds_own_id: Callable,
                               schema: Schema) -> Dict[str, Dict[str, str]]:
        """The references in the entry to saveframes which aren't in it, for
        the given ID tags: ID tag -> number -> the first tag which has it.

        A reference beside a label which names a saveframe with an ID isn't
        included, as it is going to be set from that. ``numbers`` has the
        original number of each saveframe, and the functions are those of
        :meth:`normalize`, which this is part of."""

        null_values = definitions.NULL_VALUES
        known = {id_tag: {str(numbers[id(_)]) for _ in frames} for id_tag, frames in id_tags.items()}
        missing: Dict[str, Dict[str, str]] = {}

        # Labels which supply an ID. One which is blank is about to be given a number, if it is one.
        supplies_id = set()
        for saveframe in self._frame_list:
            frame_id = saveframe.get_tag('ID')
            if frame_id and (frame_id[0] not in null_values or id(saveframe) in numbers):
                supplies_id.add(f'${saveframe.name}')

        def check(category: Optional[str], names: Sequence[str], rows: Sequence[Sequence[Any]],
                  frame: Optional['saveframe_mod.Saveframe']) -> None:
            """ Goes through a loop, or the tags of a saveframe as a loop of one row (with no frame). """

            tags = [f'{category}.{_}'.lower() for _ in names]
            labels: Optional[Dict[str, int]] = None
            for x, tag in enumerate(tags):
                tag_schema = schema.schema.get(tag)
                if not tag_schema or not tag_schema.get('Foreign Table') or tag_schema['Sf pointer'] == 'Y':
                    continue
                id_tag = f"_{tag_schema['Foreign Table']}.{tag_schema['Foreign Column']}".lower()
                if id_tag not in known:
                    continue
                if frame is None:
                    # It's numbered rather than being a reference
                    if tag_schema['lclSfIdFlg'] == 'Y':
                        continue
                # All of the rows of a saveframe with no ID are given its new one
                elif holds_own_id(tag_schema, frame) and next(iter(frame.get_tag('ID')), None) in null_values:
                    continue

                if labels is None:
                    labels = {}
                    for position, label in enumerate(tags):
                        label_schema = schema.schema.get(label)
                        if label_schema and label_schema.get('Foreign Table') and \
                                label_schema['Foreign Column'] == 'Sf_framecode':
                            labels[id_tag_for(label, tags)] = position
                label_position = labels.get(tag)
                for row in rows:
                    if row[x] in null_values or str(row[x]) in known[id_tag] or \
                            (label_position is not None and row[label_position] in supplies_id):
                        continue
                    missing.setdefault(id_tag, {}).setdefault(str(row[x]), tag_schema['Tag'])

        for saveframe in self._frame_list:
            check(saveframe.tag_prefix, [_[0] for _ in saveframe.tags], [[_[1] for _ in saveframe.tags]], None)
            for loop in saveframe:
                check(loop.category, loop.tags, loop.data, saveframe)
        return missing

    def _renumber_row_indexes(self, schema: Schema) -> None:
        """Renumber every loop's row-index column 1, 2, 3, … and rewrite the
        references to the numbers that change.

        The dictionary marks one tag per loop category as its row index
        (``Row Index Key``). Renumbering one is only safe if everything pointing
        at it is rewritten to match, and that is harder than it is for a
        saveframe's local ID, because **a loop row number is not unique in the
        entry**. ``_Entity_comp_index.ID`` 5 means a different residue in each
        entity saveframe, and ``_Atom_chem_shift`` tells them apart by the
        ``Entity_ID`` beside it. A single old → new map would rewrite every
        entity's shifts from one entity's renumbering.

        The dictionary states the full key: ``Table Primary Key`` marks the
        columns that identify a row, and for a loop that is the row index plus
        ``Entry_ID`` plus the local ID of the saveframe the loop sits in --
        ``(ID, Entry_ID, Entity_ID)`` for ``_Entity_comp_index``,
        ``(ID, Entry_ID, Experiment_list_ID)`` for ``_Experiment``. ``Entry_ID``
        is one value for the whole entry and discriminates nothing, so what is
        left is the saveframe's own ID -- which the referring side may or may
        not carry. Of the 463 references to a loop row index in the dictionary,
        211 carry it; the other 252 rely on there being one assembly, one
        experiment list, one of whatever it is.

        So the rule is decided per reference, from the numbers as they were
        before any changed:

        * **the reference carries the discriminator** -- it is to the row with
          that number and that discriminator;
        * **it does not, but there is one loop of that category in this entry**
          -- its row numbers are unique entry-wide, so the number is enough.
          This is the common case;
        * **it does not, and there are several** -- the reference is genuinely
          ambiguous, so no row of that category has its number changed.
          Corrupting the reference would be worse than leaving the numbering
          untidy.

        A column that already contains duplicates is also left alone when its
        category can be referred to: old → new is not a function there, so there
        is no correct way to follow it. ``validate_full``'s
        ``check_row_indexes`` is what reports that.

        A reference to a row which is not there cannot be followed either. If a
        row would be given the number it has, the reference would become one to
        that row, so again no number in that loop is changed.

        A null reference stays null. A row that had no number gets one, but
        nothing could have been pointing at it, so no reference follows it --
        which is also why several null indexes do not count as duplicates.

        One row index is itself a reference to another:
        ``_Assembly_segment_description.Assembly_segment_ID``. It says which
        segment a row describes, so it is only ever changed to follow that.
        """

        null_values = definitions.NULL_VALUES

        # Which tags refer to which, the primary key of each loop category
        # minus Entry_ID, and the tags of each category.
        children_of: Dict[str, List[str]] = {}
        for child, parent in schema.parent_tags.items():
            children_of.setdefault(parent.lower(), []).append(child)

        key_columns: Dict[str, List[str]] = {}
        tags_of: Dict[str, List[str]] = {}
        row_indexes = set()
        for tag, data in schema.schema.items():
            category = tag.rsplit('.', 1)[0]
            tags_of.setdefault(category, []).append(tag)
            if (data.get('Table Primary Key') or '').strip().upper().startswith('Y') \
                    and not tag.endswith('.entry_id'):
                key_columns.setdefault(category, []).append(tag)
            if (data.get('Row Index Key') or '').strip() == 'Y':
                row_indexes.add(tag)

        def points_at(tag: str) -> Optional[str]:
            """The tag this one draws its values from, as a lowercase name."""

            data = schema.schema.get(tag)
            if not data:
                return None
            table = (data.get('Foreign Table') or '').strip()
            column = (data.get('Foreign Column') or '').strip()
            return f'_{table}.{column}'.lower() if table and column else None

        def counterparts(child: str, wanted: List[Optional[str]]) -> Optional[List[str]]:
            """The tags on the referring side that mean the same as the parent's
            discriminators: the ones drawing from the same tag. A category
            describing several atoms has one such column per atom -- Entity_ID_1
            and Entity_ID_2 beside Comp_index_ID_1 and Comp_index_ID_2 -- and
            pairing a reference with another atom's discriminator would rewrite
            it from the wrong residue's renumbering. So pair it with the column
            that shares its name's decoration, or with none if that does not
            settle it."""

            found: List[str] = []
            for target in wanted:
                match = [_ for _ in tags_of[child.rsplit('.', 1)[0]] if target and points_at(_) == target]
                if len(match) > 1:
                    scores = sorted(((_shared_decoration(child, _), _) for _ in match), reverse=True)
                    match = [scores[0][1]] if scores[0][0] > scores[1][0] else []
                if not match:
                    return None
                found.append(match[0])
            return found

        loops_of: Dict[str, List['loop_mod.Loop']] = {}
        for saveframe in self._frame_list:
            for loop in saveframe.loops:
                loops_of.setdefault((loop.category or '').lower(), []).append(loop)

        # The loops to renumber, and what to set each reference to afterwards:
        # (list the reference is in, its position there, the row, the position
        # of the row's index).
        to_renumber: List[Tuple['loop_mod.Loop', str]] = []
        to_follow: List[Tuple[list, int, list, int]] = []

        for category, loops in loops_of.items():
            referred_to: Dict[str, List[Tuple['loop_mod.Loop', str]]] = {}
            for loop in loops:
                index_tag = _row_index_tag(loop, schema)
                if index_tag is None or not loop.data:
                    continue
                full_index = f'{category}.{index_tag}'.lower()
                if points_at(full_index) in row_indexes:
                    continue
                if full_index in children_of:
                    referred_to.setdefault(full_index, []).append((loop, index_tag))
                else:
                    # Nothing points at it, so there is nothing to keep in step.
                    to_renumber.append((loop, index_tag))

            for full_index, indexed_loops in referred_to.items():
                discriminators = [_ for _ in key_columns.get(category, []) if _ != full_index]
                wanted = [points_at(_) for _ in discriminators]
                # An empty loop has no rows for a reference to be to
                only_loop = sum(1 for _ in loops if _.data) == 1

                # The rows by (discriminators, number), and by number alone, for the loops which can be
                #  renumbered. The other loops' rows keep their numbers, so references to them do too.
                by_key: Dict[Tuple[tuple, str], Tuple[list, int]] = {}
                by_number: Dict[str, Tuple[list, int]] = {}
                # Each loop, its row index, its rows' discriminators (None if they do not all have them), and
                #  whether any number it has would change
                candidates: List[Tuple['loop_mod.Loop', str, Optional[set], bool]] = []
                for loop, index_tag in indexed_loops:
                    position = loop.tags.index(index_tag)
                    columns = [loop.tag_index(_) for _ in discriminators]
                    keys: Optional[set] = None
                    if None not in columns and not any(row[_] in null_values for row in loop.data for _ in columns):
                        keys = {tuple(str(row[_]) for _ in columns) for row in loop.data}

                    numbered = [row for row in loop.data if row[position] not in null_values]
                    if len({str(row[position]) for row in numbered}) != len(numbered):
                        continue

                    changes = any(row[position] not in null_values and str(row[position]) != str(number)
                                  for number, row in enumerate(loop.data, 1))
                    candidates.append((loop, index_tag, keys, changes))
                    for row in numbered:
                        if keys is not None:
                            by_key[(tuple(str(row[_]) for _ in columns), str(row[position]))] = (row, position)
                        if only_loop:
                            by_number[str(row[position])] = (row, position)

                # The references which are not to any of those rows, as (discriminators, number)
                unmatched = set()
                ambiguous = False
                # If every number is already right, the references are too
                if any(changes for _, _, _, changes in candidates):
                    for holder, at, key in self._references_to(children_of[full_index], counterparts, wanted, loops_of,
                                                               schema):
                        number = str(holder[at])
                        if only_loop and candidates[0][2] is None:
                            key = None
                        target = by_number.get(number) if key is None else by_key.get((key, number))
                        if target is not None:
                            to_follow.append((holder, at, *target))
                        elif key is None and not only_loop:
                            ambiguous = True
                        else:
                            unmatched.add((key, number))

                for loop, index_tag, keys, changes in candidates:
                    if changes:
                        new_numbers = {str(_) for _ in range(1, len(loop.data) + 1)}
                        if ambiguous or (keys is None and not only_loop and unmatched) or \
                                any(number in new_numbers and (key is None or keys is None or key in keys)
                                    for key, number in unmatched):
                            continue
                    to_renumber.append((loop, index_tag))

        for loop, index_tag in to_renumber:
            loop.renumber_rows(index_tag)
        for holder, at, row, position in to_follow:
            holder[at] = row[position]

    def _references_to(self, children: List[str], counterparts: Callable, wanted: List[Optional[str]],
                       loops_of: Dict[str, List['loop_mod.Loop']],
                       schema: Schema) -> Iterator[Tuple[list, int, Optional[tuple]]]:
        """Every reference in the entry held in one of the given tags which is
        not null, as (list it is in, position in the list, discriminators). The
        discriminators are None if the reference does not carry them. See
        :meth:`_renumber_row_indexes`, which this is part of."""

        null_values = definitions.NULL_VALUES
        frames_of: Dict[str, List['saveframe_mod.Saveframe']] = {}
        for saveframe in self._frame_list:
            frames_of.setdefault((saveframe.tag_prefix or '').lower(), []).append(saveframe)

        for child in children:
            category = child.rsplit('.', 1)[0]
            if category not in loops_of and category not in frames_of:
                continue
            key_tags = counterparts(child, wanted)
            child_name = schema.schema[child]['Tag']

            for loop in loops_of.get(category, []):
                position = loop.tag_index(child_name)
                if position is None:
                    continue
                columns = [None] if key_tags is None else [loop.tag_index(schema.schema[_]['Tag']) for _ in key_tags]
                for row in loop.data:
                    if row[position] in null_values:
                        continue
                    if None in columns or any(row[_] in null_values for _ in columns):
                        yield row, position, None
                    else:
                        yield row, position, tuple(str(row[_]) for _ in columns)

            for saveframe in frames_of.get(category, []):
                values = {f'{category}.{tag[0]}'.lower(): tag for tag in saveframe.tags}
                tag = values.get(child)
                if tag is None or tag[1] in null_values:
                    continue
                key = [None] if key_tags is None else [values.get(_, [None, None])[1] for _ in key_tags]
                yield tag, 1, None if any(_ in null_values for _ in key) else tuple(str(_) for _ in key)

    def _framecode_values(self, schema: Schema):
        """Every saveframe-pointer value in the entry, as (container, setter) pairs.

        A tag points at a saveframe when the dictionary sets its ``Sf pointer``
        flag -- the same rule ``validation._value_type`` uses to call a tag's
        type ``FRAMECODE``. Yields a callable rather than a reference
        because a value may live in a saveframe tag pair or in a loop row, and
        the caller should not have to care which."""

        for saveframe in self._frame_list:
            for tag in saveframe.tags:
                tag_schema = schema.schema.get(f'{saveframe.tag_prefix}.{tag[0]}'.lower())
                if tag_schema and _value_type(tag_schema)[0] == 'FRAMECODE':
                    yield tag[1], lambda value, _tag=tag: _tag.__setitem__(1, value)
            for loop in saveframe.loops:
                for position, name in enumerate(loop.tags):
                    tag_schema = schema.schema.get(f'{loop.category}.{name}'.lower())
                    if not tag_schema or _value_type(tag_schema)[0] != 'FRAMECODE':
                        continue
                    for row in loop.data:
                        yield row[position], \
                            lambda value, _row=row, _at=position: _row.__setitem__(_at, value)

    def _fix_framecodes(self, schema: Optional[Schema] = None) -> None:
        """Repair saveframe labels and the references to them. Three repairs:

        * a saveframe whose name has whitespace in it is renamed, with each run
          of whitespace becoming a single underscore, and the references to it
          follow. Only the constructors accept such a name, and it cannot be
          written. If the new name is taken, a number is added to it;
        * every ``Sf_framecode`` tag is set to the name of the saveframe holding
          it, since the name is what a reference resolves against;
        * in every saveframe-pointer value, runs of whitespace become a single
          underscore -- a framecode with a space in it is not writable as a
          ``$reference``.

        Null values are left alone: a missing reference is not a misspelt one.

        Called by :meth:`normalize` before anything reads a pointer, because
        dereferencing one means stripping its ``$`` and looking the saveframe up
        by name -- so a reference carrying whitespace has to be repaired before
        that lookup rather than after it.
        """

        my_schema: Schema = utils.get_schema(schema)

        # Original name -> new name, for the saveframes which have to be renamed
        renamed: Dict[str, str] = {}
        names = {saveframe.name for saveframe in self._frame_list}
        for saveframe in self._frame_list:
            if not isinstance(saveframe.name, str) or not re.search(r'\s', saveframe.name):
                continue
            base_name = new_name = re.sub(r'\s+', '_', saveframe.name)
            suffix = 2
            while new_name in names:
                new_name = f'{base_name}_{suffix}'
                suffix += 1
            names.add(new_name)
            renamed[saveframe.name] = new_name
            saveframe.name = new_name

        for saveframe in self._frame_list:
            for tag in saveframe.tags:
                if tag[0].lower() == 'sf_framecode':
                    tag[1] = saveframe.name

        for value, assign in self._framecode_values(my_schema):
            if value is None or not isinstance(value, str):
                continue
            if value in definitions.NULL_VALUES or value.strip() in ('.', '?'):
                continue
            marker, name = ('$', value[1:]) if value.startswith('$') else ('', value)
            collapsed = marker + renamed.get(name, re.sub(r'\s+', '_', name))
            if collapsed != value:
                assign(collapsed)

    def add_row_indexes(self, schema: Optional[Schema] = None) -> None:
        """Number the rows of every loop that has a row-index column, 1, 2, 3, …

        The dictionary marks one tag per loop category as its row index
        (``Row Index Key``), so a caller does not have to know that it is
        ``Ordinal`` in one category and ``ID`` in another. Loops without one are
        left alone.

        **A row index may also be a key other loops refer to** -- ``_Experiment.ID``
        is named as a parent by 54 tags -- and renumbering one of those without
        rewriting its references breaks them. This method renumbers regardless,
        because it does exactly what it says; :meth:`normalize` is the one that
        has to be conservative about it.
        """

        my_schema: Schema = utils.get_schema(schema)

        for saveframe in self._frame_list:
            for loop in saveframe.loops:
                index_tag = _row_index_tag(loop, my_schema)
                if index_tag is not None:
                    loop.renumber_rows(index_tag)

    def _mark_framecode_values(self, schema: Optional[Schema] = None) -> None:
        """Ensure every saveframe-pointer value carries its ``$``.

        A no-op on an entry read from a well-formed file -- the marker is part
        of the value as pynmrstar holds it, so a parsed reference already has
        one. It earns its place on an entry assembled through the API, where a
        pointer is easily written as a bare saveframe name.
        """

        my_schema: Schema = utils.get_schema(schema)

        for value, assign in self._framecode_values(my_schema):
            if value is None or not isinstance(value, str):
                continue
            if value in definitions.NULL_VALUES or value.strip() in ('.', '?'):
                continue
            if not value.startswith('$'):
                assign(f'${value}')

    def print_tree(self) -> None:
        """Prints a summary, tree style, of the frames and loops in
        the entry."""

        print(repr(self))
        frame: saveframe_mod.Saveframe
        for pos, frame in enumerate(self):
            print(f"\t[{pos}] {repr(frame)}")
            for pos2, one_loop in enumerate(frame):
                print(f"\t\t[{pos2}] {repr(one_loop)}")

    def remove_empty_saveframes(self) -> None:
        """ This method will remove all empty saveframes in an entry
        (the loops in the saveframe must also be empty for the saveframe
        to be deleted). "Empty" means no values in tags, not no tags present."""

        self._frame_list = [_ for _ in self._frame_list if not _.empty]

    def remove_saveframe(self, item: Union[str, List[str], Tuple[str], 'saveframe_mod.Saveframe',
                                           List['saveframe_mod.Saveframe'], Tuple['saveframe_mod.Saveframe']]) -> None:
        """ Removes one or more saveframes from the entry. You can remove saveframes either by passing the saveframe
        object itself, the saveframe name (as a string), or a list or tuple of either."""

        parsed_list: list
        if isinstance(item, tuple):
            parsed_list = list(item)
        elif isinstance(item, list):
            parsed_list = item
        elif isinstance(item, (str, saveframe_mod.Saveframe)):
            parsed_list = [item]
        else:
            raise ValueError('The item you provided was not one or more saveframe objects or saveframe names (strings).'
                             f' Item type: {type(item)}')

        frames_to_remove = []
        for saveframe in parsed_list:
            if isinstance(saveframe, str):
                try:
                    frames_to_remove.append(self.frame_dict[saveframe])
                except KeyError:
                    raise ValueError('At least one saveframe specified to remove was not found in this saveframe. '
                                     f'First missing saveframe: {saveframe}')
            elif isinstance(saveframe, saveframe_mod.Saveframe):
                if saveframe not in self._frame_list:
                    raise ValueError('At least one loop specified to remove was not found in this saveframe. First '
                                     f'missing loop: {saveframe}')
                frames_to_remove.append(saveframe)
            else:
                raise ValueError('One of the items you provided was not a saveframe object or saveframe name '
                                 f'(string). Item: {repr(saveframe)}')

        self._frame_list = [_ for _ in self._frame_list if _ not in frames_to_remove]

    def rename_saveframe(self, original_name: str, new_name: str) -> None:
        """ Renames a saveframe and updates all pointers to that
        saveframe in the entry with the new name."""

        # Strip off the starting $ in the names
        if original_name.startswith("$"):
            original_name = original_name[1:]
        if new_name.startswith("$"):
            new_name = new_name[1:]

        # Make sure there is no saveframe called what the new name is
        if [x.name for x in self._frame_list].count(new_name) > 0:
            raise ValueError(f"Cannot rename the saveframe '{original_name}' as '{new_name}' because a "
                             f"saveframe with that name already exists in the entry.")

        # This can raise a ValueError, but no point catching it since it really is a ValueError if they provide a name
        #  of a saveframe that doesn't exist in the entry.
        change_frame = self.get_saveframe_by_name(original_name)

        # Update the saveframe
        change_frame.name = new_name

        # What the new references should look like
        old_reference = "$" + original_name
        new_reference = "$" + new_name

        # Go through all the saveframes
        for each_frame in self:
            # Iterate through the tags
            for each_tag in each_frame.tags:
                if each_tag[1] == old_reference:
                    each_tag[1] = new_reference
            # Iterate through the loops
            for each_loop in each_frame:
                for each_row in each_loop:
                    for pos, val in enumerate(each_row):
                        if val == old_reference:
                            each_row[pos] = new_reference

    def validate_full(self, schema: Schema = None, profile: str = None,
                      severities: Sequence[str] = None, metadata_only: bool = False) -> List[ValidationIssue]:
        """Validate the entry against the NMR-STAR dictionary, returning a list
        of :class:`pynmrstar.ValidationIssue`.

        It reports everything :meth:`validate` does, and differs from it in
        two ways that matter:

        * **It returns structured findings rather than strings**, so a caller can
          filter by severity, identify a finding across runs by its ``check``
          name, and locate the tag it came from.
        * **It is entry-wide.** The dictionary's mandatory rules are conditional
          -- whether a tag is required can depend on the value of a tag in a
          *different* saveframe -- so they cannot be evaluated one saveframe at a
          time. :meth:`validate`, ``Saveframe.validate()`` and
          ``Loop.validate()`` check each object on its own.

        :param schema: The schema to validate against; the cached one by default.
        :param profile: Which set of the dictionary's validation flags to apply
            (see ``definitions.VALIDATION_PROFILES``). Defaults to ``public``,
            the requirements of the public archive. BMRB's annotation tooling
            uses ``internal``.
        :param severities: Restrict the result to these severities. By default
            every severity is returned. :attr:`Severity.STRICT` holds the
            findings BMRB's own validator does not report, so leaving it out
            gives that validator's view of the dictionary rules.
        :param metadata_only: Check values only in the tags and loops the
            dictionary marks as metadata, skipping the experimental data
            (chemical shifts, peaks, constraints, ...). This is the reach of
            BMRB's own validator, and is much faster on a large entry.
        """

        my_schema: Schema = utils.get_schema(schema)
        if profile is None:
            profile = definitions.DEFAULT_VALIDATION_PROFILE

        if severities is None:
            wanted = set(Severity)
        else:
            wanted = {Severity(_) for _ in severities}

        issues: List[ValidationIssue] = []
        issues.extend(check_saveframes(self, my_schema, profile))
        issues.extend(check_invalid_tags(self, my_schema, profile))
        issues.extend(check_mandatory_tags(self, my_schema, profile))
        issues.extend(check_tag_order(self, my_schema, profile))
        issues.extend(check_row_indexes(self, my_schema, profile))
        issues.extend(check_related_tags(self, my_schema, profile))
        issues.extend(check_local_ids(self, my_schema, profile, metadata_only))
        issues.extend(check_frame_codes(self, my_schema, profile, metadata_only))
        issues.extend(check_sample_saveframe(self, my_schema, profile))
        issues.extend(check_data_types(self, my_schema, profile, metadata_only))
        issues.extend(check_data_values(self, my_schema, profile, metadata_only))
        issues.extend(check_empty_rows(self, my_schema, profile, metadata_only))
        issues.extend(check_charset(self, my_schema, profile, metadata_only))
        issues.extend(check_loop_widths(self, my_schema, profile))

        # A value-mandatory tag that is null breaks two rules at once: the
        # profile's requirement and the dictionary's NOT NULL. One finding says
        # it -- the first, which also names the requirement.
        missing_value = {(_.saveframe, _.tag) for _ in issues if _.check == 'tag.missing_value'}
        issues = [_ for _ in issues
                  if not (_.check == 'value.null_not_allowed' and _.row in (None, 0)
                          and (_.saveframe, _.tag) in missing_value)]

        return [_ for _ in issues if _.severity in wanted]

    def validate(self, validate_schema: bool = True, schema: Schema = None,
                 validate_star: bool = True) -> List[str]:
        """Validate an entry in a variety of ways. Returns a list of
        errors found. 0-length list indicates no errors found. By
        default all validation modes are enabled.

        validate_schema - Determines if the entry is validated against
        the NMR-STAR schema. You can pass your own custom schema if desired,
        otherwise the cached schema will be used.

        validate_star - Determines if the STAR syntax checks are ran.

        See also :meth:`validate_full`, which adds the checks that need the
        whole entry -- the dictionary's mandatory and conditional rules,
        saveframe and tag ordering, references between saveframes and rows --
        and returns structured :class:`pynmrstar.ValidationIssue` objects
        rather than strings.
        """

        errors = []

        # They should validate for something...
        if not validate_star and not validate_schema:
            errors.append("Validate() should be called with at least one validation method enabled.")

        if validate_star:

            # Check for saveframes with same name
            saveframe_names = sorted(x.name for x in self)
            for ordinal in range(0, len(saveframe_names) - 2):
                if saveframe_names[ordinal] == saveframe_names[ordinal + 1]:
                    errors.append(f"Multiple saveframes with same name: '{saveframe_names[ordinal]}'")

            # Check for dangling references
            fdict = self.frame_dict

            for each_frame in self:
                # Iterate through the tags
                for each_tag in each_frame.tags:
                    tag_copy = str(each_tag[1])
                    if (tag_copy.startswith("$")
                            and tag_copy[1:] not in fdict):
                        errors.append(f"Dangling saveframe reference '{each_tag[1]}' in "
                                      f"tag '{each_frame.tag_prefix}.{each_tag[0]}'")

                # Iterate through the loops
                for each_loop in each_frame:
                    for each_row in each_loop:
                        for pos, val in enumerate(each_row):
                            val = str(val)
                            if val.startswith("$") and val[1:] not in fdict:
                                errors.append(f"Dangling saveframe reference '{val}' in tag "
                                              f"'{each_loop.category}.{each_loop.tags[pos]}'")

        # Ask the saveframes to check themselves for errors
        for frame in self:
            errors.extend(frame.validate(validate_schema=validate_schema, schema=schema, validate_star=validate_star))

        return errors

    def write_to_file(self, file_name: Union[str, Path], format_: str = "nmrstar", show_comments: bool = True,
                      skip_empty_loops: bool = False, skip_empty_tags: bool = False) -> None:
        """ Writes the entry to the specified file in NMR-STAR format.

        Optionally specify:
        show_comments=False to disable the comments that are by default inserted. Ignored when writing json.
        skip_empty_loops=False to force printing loops with no tags at all (loops with null tags are still printed)
        skip_empty_tags=True will omit tags in the saveframes and loops which have no non-null values.
          (A loop with only null values is omitted entirely.)
        format_=json to write to the file in JSON format."""

        write_to_file(self, file_name=file_name, format_=format_, show_comments=show_comments,
                      skip_empty_loops=skip_empty_loops, skip_empty_tags=skip_empty_tags)
