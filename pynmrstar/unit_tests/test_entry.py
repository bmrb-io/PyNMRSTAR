#!/usr/bin/env python3
import json
import logging
import os
import random
import unittest
import zlib
from copy import deepcopy as copy
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock

from pynmrstar import Entry, Saveframe, Loop, Schema, Severity, repair, utils
from pynmrstar.exceptions import ParsingError

our_path = os.path.dirname(os.path.realpath(__file__))
database_entry = Entry.from_database(15000)
sample_file_location = os.path.join(our_path, "sample_files", "bmr15000_3.str")
sample_saveframe_location = os.path.join(our_path, "sample_files", "saveframe.txt")
sample_loop_location = os.path.join(our_path, "sample_files", "loop.txt")
file_entry = Entry.from_file(sample_file_location)


class TestEntry(unittest.TestCase):

    def setUp(self):
        self.file_entry = copy(file_entry)
        self.maxDiff = None

    def test_edge_cases(self):
        """ Make sure that the various types of edge cases are properly handled. """

        Entry.from_file(os.path.join(our_path, 'sample_files', 'edge_cases.str'))
        Entry.from_file(os.path.join(our_path, 'sample_files', 'dos.str'))
        Entry.from_file(os.path.join(our_path, 'sample_files', 'nonewlines.str'))
        Entry.from_file(os.path.join(our_path, 'sample_files', 'onlynewlines.str'))

    def test_entry_delitem(self):
        tmp_entry = copy(self.file_entry)
        tmp_entry.frame_list.pop(0)
        del self.file_entry[0]
        self.assertEqual(self.file_entry, tmp_entry)

    def test_duplicate_saveframe_errors(self):
        tmp_entry = copy(self.file_entry)
        self.assertRaises(ValueError, tmp_entry.add_saveframe, tmp_entry[0])
        tmp_entry.frame_list.append(tmp_entry[0])
        self.assertRaises(ValueError, tmp_entry.__getattribute__, 'frame_dict')

    def test_entry_eq(self):
        # Normalize them both first
        db_copy = copy(database_entry)
        db_copy.normalize()
        self.file_entry.normalize()
        self.assertEqual(self.file_entry, db_copy)

    def test_getitem(self):
        self.assertEqual(self.file_entry['entry_information'],
                         self.file_entry.get_saveframe_by_name("entry_information"))
        self.assertEqual(self.file_entry[0], self.file_entry.get_saveframe_by_name("entry_information"))

        # Slices, and anything else a list accepts as an index (such as numpy integers), work as for a list
        class Index:
            def __index__(self):
                return 1

        self.assertEqual(self.file_entry[0:2], list(self.file_entry.frame_list[0:2]))
        self.assertEqual(self.file_entry[Index()], self.file_entry.frame_list[1])

        self.assertRaises(KeyError, lambda: self.file_entry['no_such_saveframe'])
        self.assertRaises(IndexError, lambda: self.file_entry[10000])
        for invalid in (1.0, None, b'entry_information'):
            with self.subTest(invalid=invalid):
                self.assertRaises(ValueError, lambda: self.file_entry[invalid])

    def test_init(self):
        # Make sure the correct errors are raised
        self.assertRaises(ValueError, Entry)
        self.assertRaises(ParsingError, Entry, the_string="test", entry_num="test")
        # Make sure string parsing is correct
        self.assertEqual(self.file_entry, Entry.from_string(str(self.file_entry)))
        self.assertEqual(str(self.file_entry), str(Entry.from_string(str(self.file_entry))))
        self.assertRaises(IOError, Entry.from_database, 0)
        # Chemcomps are found whatever the case of the ligand code or prefix
        for chemcomp_id in ('chemcomp_ATP', 'chemcomp_atp', 'ChemComp_Atp'):
            chemcomp = Entry.from_database(chemcomp_id)
            self.assertEqual(chemcomp.get_saveframes_by_category('chem_comp')[0]['ID'], ['ATP'])
            self.assertEqual(chemcomp.source, 'from_database(chemcomp_ATP)')
        self.assertRaises(IOError, Entry.from_database, 'chemcomp_NOTALIGAND')

        self.assertEqual(str(Entry.from_scratch(15000)), "data_15000\n\n")
        self.assertEqual(Entry.from_file(os.path.join(our_path, "sample_files", "bmr15000_3.str.gz")), self.file_entry)

    def test_from_file_path_support(self):
        """Test that from_file methods support pathlib.Path objects."""

        # Test Entry.from_file with Path object
        path_obj = Path(sample_file_location)
        entry_from_path = Entry.from_file(path_obj)
        self.assertEqual(entry_from_path, self.file_entry)

    def test___setitem(self):
        tmp_entry = copy(self.file_entry)
        tmp_entry[0] = tmp_entry.get_saveframe_by_name('entry_information')
        self.assertEqual(tmp_entry, self.file_entry)
        tmp_entry['entry_information'] = tmp_entry.get_saveframe_by_name('entry_information')
        self.assertEqual(tmp_entry, self.file_entry)

        self.assertRaises(ValueError, tmp_entry.__setitem__, 'entry_informations',
                          tmp_entry.get_saveframe_by_name('entry_information'))
        self.assertRaises(ValueError, tmp_entry.__setitem__, 'entry_information', 1)

    def test_compare(self):
        self.assertEqual(self.file_entry.compare(str(self.file_entry)), [])
        self.assertEqual(self.file_entry.compare(self.file_entry), [])

        mutated = copy(self.file_entry)
        mutated.frame_list.pop()
        self.assertEqual(self.file_entry.compare(mutated),
                         ["The number of saveframes in the entries are not equal: '25' vs '24'.",
                          "No saveframe with name 'assigned_chem_shift_list_1' in other entry."])

    def test_getmethods(self):
        self.assertEqual(5, len(self.file_entry.get_loops_by_category("_Vendor")))
        self.assertEqual(5, len(self.file_entry.get_loops_by_category("vendor")))

        self.assertEqual(self.file_entry.get_saveframe_by_name('assigned_chem_shift_list_1'), self.file_entry[-1])
        self.assertRaises(KeyError, self.file_entry.get_saveframe_by_name, 'no such saveframe')

        self.assertEqual(len(self.file_entry.get_saveframes_by_category("NMR_spectrometer")), 6)
        self.assertEqual(len(self.file_entry.get_saveframes_by_category("nmr_SPectrometer")), 0)
        self.assertEqual(self.file_entry.get_saveframes_by_category('no such category'), [])

        self.assertEqual(self.file_entry.get_saveframes_by_tag_and_value('Submission_date', '2006-09-07'),
                         [self.file_entry[0]])
        self.assertEqual(self.file_entry.get_saveframes_by_tag_and_value('submission_Date', '2006-09-07'),
                         [self.file_entry[0]])
        self.assertEqual(self.file_entry.get_saveframes_by_tag_and_value('test.submission_date', '2006-09-07'), [])

        self.assertRaises(ValueError, self.file_entry.get_tag, 'bad_tag')
        self.assertEqual(self.file_entry.get_tag("entry.Submission_date"), ['2006-09-07'])
        self.assertEqual(self.file_entry.get_tag("entry.Submission_date", whole_tag=True),
                         [[u'Submission_date', u'2006-09-07']])

    def test_validate_full(self):
        def structural(entry, **kwargs):
            """Only the saveframe-structure findings. An archived entry is
            structurally clean but does not carry every tag the dictionary
            wants, so the mandatory-tag findings are a separate question."""
            return [_ for _ in entry.validate_full(**kwargs) if _.check.startswith('saveframe.')]

        # A real archived entry is structurally clean
        self.assertEqual(structural(self.file_entry), [])

        entry = copy(self.file_entry)

        # The Sf_framecode tag disagreeing with the saveframe's own name. Set it
        # through the tag rather than through .name, which keeps the two in step.
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame.get_tag('Sf_framecode', whole_tag=True)[0][1] = 'something_else'
        issues = structural(entry)
        self.assertEqual([_.check for _ in issues], ['saveframe.framecode_mismatch'])
        self.assertEqual(issues[0].severity, Severity.ERROR)
        self.assertEqual(issues[0].saveframe, frame.name)
        self.assertEqual(issues[0].value, 'something_else')
        self.assertEqual(issues[0].tag, '_Entry.Sf_framecode')

        # An Sf_category value that disagrees with the dictionary. The category
        # a saveframe *is* comes from its tags, so this is a wrong value, not a
        # different category -- nothing else should be reported.
        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame.get_tag('Sf_category', whole_tag=True)[0][1] = 'not_a_category'
        issues = structural(entry)
        self.assertEqual([_.check for _ in issues], ['saveframe.invalid_category'])
        self.assertEqual(issues[0].category, 'entry_information')

        # A missing mandatory saveframe category
        entry = copy(self.file_entry)
        entry.remove_saveframe(entry.get_saveframes_by_category('citations')[0])
        issues = structural(entry)
        self.assertIn('saveframe.missing_mandatory_category', [_.check for _ in issues])

        # Profiles differ, and an unknown one is rejected. The internal view is
        # stricter than the public one, so it wants strictly more tags.
        self.assertEqual(structural(self.file_entry, profile='internal'), [])
        self.assertGreater(len(self.file_entry.validate_full(profile='internal')),
                           len(self.file_entry.validate_full(profile='public')))
        self.assertRaises(ValueError, self.file_entry.validate_full, profile='nope')

        # Severity filtering
        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame.get_tag('Sf_framecode', whole_tag=True)[0][1] = 'something_else'
        self.assertEqual(entry.validate_full(severities=['warning']), [])
        self.assertEqual(len(structural(entry, severities=['error'])), 1)

    def test_validate_full_saveframe_details(self):
        """Saveframe findings carry the other saveframe they are about, so a
        consumer can word them without re-deriving it."""

        entry = copy(self.file_entry)
        first = entry.get_saveframes_by_category('entry_information')[0]
        second = copy(first)
        second.name = 'entry_information_2'
        # Appended after the citations etc., so it is also out of order
        entry.add_saveframe(second)
        issues = {_.check: _ for _ in entry.validate_full() if _.saveframe == 'entry_information_2'}
        self.assertEqual(issues['saveframe.duplicate_category'].details,
                         {'previous_saveframe': first.name})
        order = issues['saveframe.order'].details
        self.assertEqual(order['previous_saveframe'], entry[-2].name)
        self.assertGreater(order['previous_ordinal'], order['ordinal'])

        # Saveframe names are compared without regard to case
        entry = copy(self.file_entry)
        third = copy(first)
        third.name = first.name.upper()
        entry.add_saveframe(third)
        issues = [_ for _ in entry.validate_full() if _.check == 'saveframe.duplicate_name']
        self.assertEqual([_.details for _ in issues], [{'previous_saveframe': first.name}])

    def test_validate_full_mandatory(self):
        entry = copy(self.file_entry)
        checks = lambda: [_ for _ in entry.validate_full(profile='internal') if _.check.startswith('tag.')]

        # Emptying a value-mandatory tag is reported as a missing value, and
        # removing it outright as a missing tag -- two different findings.
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame.get_tag('_Entry.Title', whole_tag=True)[0][1] = '.'
        found = [_ for _ in checks() if _.tag == '_Entry.Title']
        self.assertEqual([_.check for _ in found], ['tag.missing_value'])

        frame.remove_tag('Title')
        found = [_ for _ in checks() if _.tag == '_Entry.Title']
        self.assertEqual([_.check for _ in found], ['tag.missing'])
        self.assertEqual(found[0].saveframe, frame.name)
        self.assertEqual(found[0].category, 'entry_information')
        # Title is value-mandatory, which a consumer rewording the finding needs
        # to know: "missing" and "missing, and needs a value" are worded apart
        self.assertEqual(found[0].details, {'requires_value': True})

    def test_validate_full_mandatory_first_value_only(self):
        """A value-mandatory tag in a loop is judged on its *first* value.

        This is what the BMRB validator does -- CheckMandatoryTags reads one row
        of its result set and never loops -- and it is not what testing every
        value would do. Pinned in both directions because getting it wrong in
        either is silent: `all(...)` under-reports (which it did, missing two
        findings the Java tool makes on bmr7154) and `any(...)` would
        over-report.
        """

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('sample_conditions')[0]
        loop = frame['_Sample_condition_variable']
        column = loop.tags.index('Val')
        self.assertGreater(len(loop.data), 1, 'the fixture needs a multi-row loop')

        def missing_value():
            return [_ for _ in entry.validate_full(profile='internal')
                    if _.check == 'tag.missing_value' and _.tag == '_Sample_condition_variable.Val']

        # Every row populated: nothing to report.
        self.assertEqual(missing_value(), [])

        # Null in a row that is not the first: the original never looks at it.
        original = loop.data[-1][column]
        loop.data[-1][column] = '.'
        self.assertEqual(missing_value(), [])
        loop.data[-1][column] = original

        # Null in the first row: reported, even though every other row has one.
        original = loop.data[0][column]
        loop.data[0][column] = '.'
        found = missing_value()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].saveframe, frame.name)
        loop.data[0][column] = original

    def test_fix_framecodes(self):
        """Both halves of the BMRB validator's FixFramecodes (75)."""

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]

        # Half one: Sf_framecode is set to the saveframe's own name. Written
        # through the tag pair rather than the name setter, because the setter
        # keeps the two in step and the inconsistency only ever arrives from a
        # parsed file.
        frame.get_tag('Sf_framecode', whole_tag=True)[0][1] = 'something_else'
        entry._fix_framecodes()
        self.assertEqual(frame.get_tag('Sf_framecode')[0], frame.name)

        # Half two: whitespace inside a saveframe-pointer value collapses to a
        # single underscore -- a framecode with a space cannot be written as a
        # $reference.
        shifts = entry.get_saveframes_by_category('assigned_chemical_shifts')[0]
        shifts.get_tag('Sample_condition_list_label', whole_tag=True)[0][1] = '$a b\tc'
        entry._fix_framecodes()
        self.assertEqual(shifts.get_tag('Sample_condition_list_label')[0], '$a_b_c')

    def test_normalize_renames_saveframes_with_whitespace_in_the_name(self):
        """from_scratch() and from_template() accept a name with whitespace,
        which can't be written. The saveframe is renamed along with the
        references to it, so that they still match."""

        entry = Entry.from_scratch('15000')
        for name in ('Lab NEO', 'Lab_NEO', 'Lab  NEO', 'plain'):
            frame = Saveframe.from_scratch(name, 'NMR_spectrometer')
            frame.add_tags([['Sf_category', 'NMR_spectrometer'], ['Sf_framecode', name], ['ID', '.'],
                            ['Name', name]])
            entry.add_saveframe(frame)
        experiments = Saveframe.from_scratch('experiment_list', 'Experiment_list')
        experiments.add_tags([['Sf_category', 'experiment_list'], ['Sf_framecode', 'experiment_list'], ['ID', '.']])
        loop = Loop.from_scratch('_Experiment')
        loop.add_tag(['ID', 'NMR_spectrometer_ID', 'NMR_spectrometer_label'])
        loop.add_data([['1', '.', '$Lab NEO'], ['2', '.', '$Lab_NEO'], ['3', '.', '$Lab  NEO'], ['4', '.', '$plain'],
                       ['5', '.', 'Lab NEO']])
        experiments.add_loop(loop)
        entry.add_saveframe(experiments)

        entry.normalize()

        # Each reference is still to the spectrometer it was to before, and a name in use isn't taken
        by_name = {_.name: _ for _ in entry.get_saveframes_by_category('NMR_spectrometer')}
        self.assertEqual({name: _.get_tag('Name')[0] for name, _ in by_name.items()},
                         {'Lab_NEO_2': 'Lab NEO', 'Lab_NEO': 'Lab_NEO', 'Lab_NEO_3': 'Lab  NEO', 'plain': 'plain'})
        self.assertEqual(loop.get_tag('NMR_spectrometer_label'),
                         ['$Lab_NEO_2', '$Lab_NEO', '$Lab_NEO_3', '$plain', '$Lab_NEO_2'])
        self.assertEqual(loop.get_tag('NMR_spectrometer_ID'),
                         [by_name[_[1:]].get_tag('ID')[0] for _ in loop.get_tag('NMR_spectrometer_label')])
        for name, frame in by_name.items():
            self.assertEqual(frame.get_tag('Sf_framecode'), [name])

        # It can be written and read back, and normalizing again changes nothing
        written = str(entry)
        self.assertEqual(Entry.from_string(written).compare(entry), [])
        entry.normalize()
        self.assertEqual(str(entry), written)

    def test_fix_framecodes_leaves_nulls_alone(self):
        """The original's query excludes NULL, '.' and '?' explicitly: a missing
        reference is not a misspelt one."""

        entry = copy(self.file_entry)
        shifts = entry.get_saveframes_by_category('assigned_chemical_shifts')[0]
        for null in ('.', '?'):
            shifts.get_tag('Sample_condition_list_label', whole_tag=True)[0][1] = null
            entry._fix_framecodes()
            self.assertEqual(shifts.get_tag('Sample_condition_list_label')[0], null)

    def test_mark_framecode_values(self):
        """MarkFramecodeValues (73): every saveframe pointer carries its $.

        A no-op on an entry read from a well-formed file, since pynmrstar keeps
        the marker in the value -- so the test has to take one off first, which
        is the state an entry assembled through the API arrives in."""

        entry = copy(self.file_entry)
        shifts = entry.get_saveframes_by_category('assigned_chemical_shifts')[0]
        pointer = shifts.get_tag('Sample_condition_list_label', whole_tag=True)[0]
        self.assertTrue(pointer[1].startswith('$'))

        pointer[1] = pointer[1].lstrip('$')
        entry._mark_framecode_values()
        self.assertEqual(pointer[1], f'${shifts.get_tag("Sample_condition_list_label")[0].lstrip("$")}')
        self.assertTrue(pointer[1].startswith('$'))

        # Idempotent: running it again must not stack markers.
        entry._mark_framecode_values()
        self.assertFalse(pointer[1].startswith('$$'))

    def test_normalize_repairs_framecodes(self):
        """normalize() includes the framecode repairs, deliberately.

        It means normalizing can remove a validation finding: validate_full()
        reports a Sf_framecode that disagrees with its saveframe's name, and
        this fixes exactly that. BMRB's call -- there is no harm in repairing it
        without warning first -- but it is worth a test saying so out loud, so
        that nobody 'fixes' the interaction later by accident."""

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame.get_tag('Sf_framecode', whole_tag=True)[0][1] = 'something_else'

        # The mismatch is a finding before normalizing ...
        mismatches = [_ for _ in entry.validate_full(profile='internal')
                      if _.check == 'saveframe.framecode_mismatch']
        self.assertEqual(len(mismatches), 1)

        # ... and normalize() repairs it, so it is not one afterwards.
        entry.normalize()
        self.assertEqual(frame.get_tag('Sf_framecode')[0], frame.name)
        self.assertEqual([_ for _ in entry.validate_full(profile='internal')
                          if _.check == 'saveframe.framecode_mismatch'], [])

    def test_add_row_indexes(self):
        """Every loop with a row-index column is renumbered 1, 2, 3, ..."""

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        loop = frame['_Entry_author']
        position = loop.tags.index('Ordinal')
        expected = [str(_) for _ in range(1, len(loop.data) + 1)]

        # A gap is filled ...
        loop.data[1][position] = '.'
        entry.add_row_indexes()
        self.assertEqual([_[position] for _ in loop.data], expected)

        # ... and so is a column that is complete but wrong. The dictionary
        # names the index tag, so it is found under 'Ordinal' here and 'ID'
        # elsewhere without the caller saying which.
        for row, value in zip(loop.data, [str(_ * 10) for _ in range(1, len(loop.data) + 1)]):
            row[position] = value
        entry.add_row_indexes()
        self.assertEqual([_[position] for _ in loop.data], expected)

    def test_normalize_renumbers_a_referenced_row_index(self):
        """normalize() renumbers a referenced row index and brings its
        references with it.

        _Entity_comp_index.ID is a row index that both _Entity_poly_seq and
        _Atom_chem_shift point at. Renumbering it without rewriting those would
        silently reassign every chemical shift to the wrong residue."""

        entry = copy(self.file_entry)
        entity = entry.get_saveframes_by_category('entity')[0]
        index = entity['_Entity_comp_index']
        at_index = index.tags.index('ID')
        shifts = entry['assigned_chem_shift_list_1']['_Atom_chem_shift']
        at_shift = shifts.tags.index('Comp_index_ID')

        sequence = entity['_Entity_poly_seq']
        at_sequence = sequence.tags.index('Comp_index_ID')
        expected = [_.get_tag('Comp_index_ID') for _ in (shifts, sequence)]

        # Multiply every residue number by ten, everywhere it is used, so the
        # numbering is consistent but wrong.
        for loop, position in ((index, at_index), (shifts, at_shift), (sequence, at_sequence)):
            for row in loop.data:
                row[position] = str(int(row[position]) * 10)

        entry.normalize()
        self.assertEqual([_.get_tag('Comp_index_ID') for _ in (shifts, sequence)], expected)
        self.assertEqual([_[at_index] for _ in index.data],
                         [str(_) for _ in range(1, len(index.data) + 1)])
        self.assertTrue({str(_[at_shift]) for _ in shifts.data}
                        .issubset({str(_[at_index]) for _ in index.data}))

    def test_normalize_will_not_renumber_an_ambiguous_row_index(self):
        """With two loops of a category and no discriminator on the referring
        side, the reference cannot be followed -- so the column is left exactly
        as it is rather than corrupted.

        Reached here by removing the Entity_ID column the second entity's
        residues would otherwise be told apart by."""

        entry = copy(self.file_entry)
        entity = entry.get_saveframes_by_category('entity')[0]
        second = copy(entity)
        second.name = 'entity_2'
        entry.add_saveframe(second)

        for frame in (entity, second):
            loop = frame['_Entity_comp_index']
            position = loop.tag_index('Entity_ID')
            for row in loop.data:
                del row[position]
            del loop.tags[position]
            loop._lc_tags_cache = None

        loop = entity['_Entity_comp_index']
        at_index = loop.tags.index('ID')
        scrambled = [str(int(_[at_index]) * 10) for _ in loop.data]
        for row, value in zip(loop.data, scrambled):
            row[at_index] = value

        entry.normalize()
        self.assertEqual([_[at_index] for _ in loop.data], scrambled)

    def test_normalize_leaves_a_duplicated_row_index_alone(self):
        """A referenced index column that already repeats a value has no
        old -> new mapping to follow, so it is left for check_row_indexes to
        report rather than guessed at."""

        entry = copy(self.file_entry)
        loop = entry.get_saveframes_by_category('entity')[0]['_Entity_comp_index']
        at_index = loop.tags.index('ID')
        loop.data[1][at_index] = loop.data[0][at_index]
        before = [_[at_index] for _ in loop.data]

        entry.normalize()
        self.assertEqual([_[at_index] for _ in loop.data], before)

    def test_normalize_renumbers_each_atom_from_its_own_entity(self):
        """A loop describing two atoms carries a residue reference and an
        entity per atom. Each reference has to be rewritten from its own
        atom's entity -- Comp_index_ID_2 from Entity_ID_2, not Entity_ID_1."""

        def entity(entity_id, residues):
            rows = '\n'.join(f'{_} {entity_id} 1' for _ in residues)
            return (f'save_entity_{entity_id}\n_Entity.Sf_category entity\n'
                    f'_Entity.Sf_framecode entity_{entity_id}\n_Entity.ID {entity_id}\n_Entity.Entry_ID 1\n'
                    f'loop_\n_Entity_comp_index.ID\n_Entity_comp_index.Entity_ID\n_Entity_comp_index.Entry_ID\n'
                    f'{rows}\nstop_\nsave_\n')

        # Both entities' residues are misnumbered, and differently: entity 1's
        # residue 5 becomes 3, entity 2's becomes 1.
        entry = Entry.from_string(
            'data_1\n' + entity(1, [3, 4, 5]) + entity(2, [5, 6, 7]) +
            'save_constraints\n_Gen_dist_constraint_list.Sf_category general_distance_constraints\n'
            '_Gen_dist_constraint_list.Sf_framecode constraints\n_Gen_dist_constraint_list.ID 1\n'
            '_Gen_dist_constraint_list.Entry_ID 1\nloop_\n_Gen_dist_constraint.ID\n'
            '_Gen_dist_constraint.Member_ID\n_Gen_dist_constraint.Entity_ID_1\n'
            '_Gen_dist_constraint.Comp_index_ID_1\n_Gen_dist_constraint.Entity_ID_2\n'
            '_Gen_dist_constraint.Comp_index_ID_2\n_Gen_dist_constraint.Entry_ID\n'
            '_Gen_dist_constraint.Gen_dist_constraint_list_ID\n1 1 2 5 1 5 1 1\nstop_\nsave_\n')

        entry.normalize()
        loop = entry.get_loops_by_category('_Gen_dist_constraint')[0]
        self.assertEqual(loop.get_tag(['Entity_ID_1', 'Comp_index_ID_1', 'Entity_ID_2', 'Comp_index_ID_2']),
                         [['2', '1', '1', '3']])

    @staticmethod
    def _experiments_entry(*lists, references=(), list_id=True, peak_list=None):
        """An entry with an experiment list for each argument, holding experiments with those numbers. Experiments are
        named for the list and number they start with, and so are the references to them."""

        entry = Entry.from_scratch('1')

        def frame(category, prefix, number, *tags):
            new = Saveframe.from_scratch(f'{category}_{number}', prefix)
            new.add_tags([['Sf_category', category], ['Sf_framecode', new.name], ['ID', str(number)],
                          ['Entry_ID', '1'], *tags])
            entry.add_saveframe(new)
            return new

        for position, numbers in enumerate(lists, 1):
            loop = Loop.from_scratch('_Experiment')
            loop.add_tag(['ID', 'Name', 'Entry_ID'] + ['Experiment_list_ID'] * list_id)
            if numbers:
                loop.add_data([[_, f'{position}-{_}', '1'] + [str(position)] * list_id for _ in numbers])
            frame('experiment_list', 'Experiment_list', position).add_loop(loop)

        loop = Loop.from_scratch('_Chem_shift_experiment')
        loop.add_tag(['Experiment_ID', 'Experiment_name', 'Entry_ID', 'Assigned_chem_shift_list_ID'])
        loop.add_data([[number, name, '1', '1'] for number, name in references])
        frame('assigned_chemical_shifts', 'Assigned_chem_shift_list', 1).add_loop(loop)
        if peak_list:
            frame('spectral_peak_list', 'Spectral_peak_list', 1, ['Experiment_ID', peak_list])
        entry.normalize()
        return ([_.get_tag(['ID', 'Name']) for _ in entry.get_loops_by_category('_Experiment')],
                loop.get_tag(['Experiment_ID', 'Experiment_name']),
                entry['spectral_peak_list_1']['Experiment_ID'][0] if peak_list else None)

    def test_normalize_updates_references_without_the_key_of_a_row_index(self):
        """Most references to an experiment give only its number, and not the
        experiment list it is in. With one list that is enough, so they have
        to follow when the experiments are renumbered -- whether or not the
        experiments say which list they are in. 2 -> 1 and 3 -> 2 overlap, so
        a reference which is left behind is to the wrong experiment."""

        for list_id in (True, False):
            with self.subTest(list_id=list_id):
                experiments, references, peak_list = self._experiments_entry(
                    ['2', '3', '.', '7'], list_id=list_id, peak_list='3',
                    references=[('3', '1-3'), ('2', '1-2'), ('.', 'none'), ('7', '1-7'), ('9', 'missing')])
                self.assertEqual(experiments, [[['1', '1-2'], ['2', '1-3'], ['3', '1-.'], ['4', '1-7']]])
                self.assertEqual(references, [['2', '1-3'], ['1', '1-2'], ['.', 'none'], ['4', '1-7'],
                                              ['9', 'missing']])
                self.assertEqual(peak_list, '2')

    def test_normalize_leaves_row_indexes_an_ambiguous_reference_could_mean(self):
        """With two experiment lists, a number alone doesn't say which
        experiment is meant, so numbers which would change are left alone."""

        experiments, references, _ = self._experiments_entry(['2', '3'], ['1', '.'], references=[('2', '1-2')])
        self.assertEqual(experiments, [[['2', '1-2'], ['3', '1-3']], [['1', '2-1'], ['2', '2-.']]])
        self.assertEqual(references, [['2', '1-2']])

        # When nothing refers to them there is nothing to break
        experiments, _, _ = self._experiments_entry(['2', '3'], ['5', '.'], references=[('.', 'none')])
        self.assertEqual(experiments, [[['1', '1-2'], ['2', '1-3']], [['1', '2-5'], ['2', '2-.']]])

    def test_normalize_does_not_give_a_row_the_number_of_a_missing_one(self):
        """A reference to an experiment which was removed must not become a
        reference to whichever experiment is given its number."""

        experiments, references, _ = self._experiments_entry(['1', '3'], references=[('3', '1-3'), ('2', 'removed')])
        self.assertEqual(experiments, [[['1', '1-1'], ['3', '1-3']]])
        self.assertEqual(references, [['3', '1-3'], ['2', 'removed']])

        # A number which no experiment would be given does no harm
        experiments, references, _ = self._experiments_entry(['1', '3'], references=[('3', '1-3'), ('4', 'removed')])
        self.assertEqual(experiments, [[['1', '1-1'], ['2', '1-3']]])
        self.assertEqual(references, [['2', '1-3'], ['4', 'removed']])

    def test_normalize_ignores_empty_loops_when_following_a_row_index(self):
        """An empty loop has no rows a reference could be to, so it doesn't
        make a reference by number alone ambiguous."""

        experiments, references, _ = self._experiments_entry(['2', '3'], [], references=[('3', '1-3')])
        self.assertEqual(experiments, [[['1', '1-2'], ['2', '1-3']], []])
        self.assertEqual(references, [['2', '1-3']])

    def test_normalize_does_not_number_a_row_index_which_is_a_reference(self):
        """_Assembly_segment_description.Assembly_segment_ID is marked as a row
        index, but says which segment is described, so it follows the segment
        rather than counting 1, 2, 3."""

        entry = Entry.from_scratch('1')
        assembly = Saveframe.from_scratch('assembly', 'Assembly')
        assembly.add_tags([['Sf_category', 'assembly'], ['Sf_framecode', 'assembly'], ['ID', '1'], ['Entry_ID', '1']])
        segments = Loop.from_scratch('_Assembly_segment')
        segments.add_tag(['ID', 'Entry_ID', 'Assembly_ID'])
        segments.add_data([['4', '1', '1'], ['5', '1', '1'], ['6', '1', '1']])
        descriptions = Loop.from_scratch('_Assembly_segment_description')
        descriptions.add_tag(['Assembly_segment_ID', 'Code', 'Entry_ID', 'Assembly_ID'])
        descriptions.add_data([['6', 'third', '1', '1'], ['5', 'second', '1', '1']])
        assembly.add_loop(segments)
        assembly.add_loop(descriptions)
        entry.add_saveframe(assembly)

        entry.normalize()
        self.assertEqual(segments.get_tag('ID'), ['1', '2', '3'])
        self.assertEqual(sorted(descriptions.get_tag(['Assembly_segment_ID', 'Code'])),
                         [['2', 'second'], ['3', 'third']])

    def test_normalize_sorts_rows_by_ordinal(self):
        """Rows are sorted by their ordinal as a number. One without an
        ordinal stays after the row it follows, however the blank is written,
        rather than causing the others to be sorted as text."""

        def normalized(*ordinals):
            entry = Entry.from_scratch('1')
            frame = Saveframe.from_scratch('entry_information', 'Entry')
            frame.add_tags([['Sf_category', 'entry_information'], ['Sf_framecode', 'entry_information'], ['ID', '1']])
            loop = Loop.from_scratch('_Entry_author')
            loop.add_tag(['Ordinal', 'Family_name'])
            loop.add_data([[_, f'was {_}'] for _ in ordinals])
            frame.add_loop(loop)
            entry.add_saveframe(frame)
            entry.normalize()
            self.assertEqual([str(_) for _ in loop.get_tag('Ordinal')], [str(_ + 1) for _ in range(len(ordinals))])
            return [_[4:] for _ in loop.get_tag('Family_name')]

        self.assertEqual(normalized('10', '2', '1'), ['1', '2', '10'])
        self.assertEqual(normalized(10, 2, 1), ['1', '2', '10'])
        for null in ('.', '?', None):
            with self.subTest(null=null):
                self.assertEqual(normalized('10', null, '9', '2'), ['2', '9', '10', str(null)])
                self.assertEqual(normalized(null, '2', '1'), [str(null), '1', '2'])
        self.assertEqual(normalized('10', 'b', '2'), ['10', 'b', '2'])

    def test_normalize_keeps_blank_references_to_a_row_index_blank(self):
        """A row with no index gets a number, but a blank reference is not a
        reference to that row, so it must stay blank rather than follow it."""

        entry = Entry.from_string(
            'data_1\nsave_entity_1\n_Entity.Sf_category entity\n_Entity.Sf_framecode entity_1\n'
            '_Entity.ID 1\n_Entity.Entry_ID 1\n'
            'loop_\n_Entity_comp_index.ID\n_Entity_comp_index.Comp_ID\n_Entity_comp_index.Entity_ID\n'
            '_Entity_comp_index.Entry_ID\n1 ALA 1 1\n. GLY 1 1\nstop_\n'
            'loop_\n_Entity_poly_seq.Hetero\n_Entity_poly_seq.Mon_ID\n_Entity_poly_seq.Num\n'
            '_Entity_poly_seq.Comp_index_ID\n_Entity_poly_seq.Entity_ID\n_Entity_poly_seq.Entry_ID\n'
            '. ALA 1 1 1 1\n. GLY 2 . 1 1\nstop_\nsave_\n')

        entry.normalize()
        self.assertEqual(entry['entity_1']['_Entity_comp_index'].get_tag('ID'), ['1', '2'])
        self.assertEqual(entry['entity_1']['_Entity_poly_seq'].get_tag('Comp_index_ID'), ['1', '.'])

    def test_normalize_numbers_several_blank_row_indexes(self):
        """Several blank indexes are not duplicates -- nothing can refer to a
        blank -- so a referenced column with more than one is still numbered,
        and the references to its numbered rows still follow."""

        entry = Entry.from_string(
            'data_1\nsave_entity_1\n_Entity.Sf_category entity\n_Entity.Sf_framecode entity_1\n'
            '_Entity.ID 1\n_Entity.Entry_ID 1\n'
            'loop_\n_Entity_comp_index.ID\n_Entity_comp_index.Comp_ID\n_Entity_comp_index.Entity_ID\n'
            '_Entity_comp_index.Entry_ID\n. ALA 1 1\n7 GLY 1 1\n. SER 1 1\nstop_\n'
            'loop_\n_Entity_poly_seq.Hetero\n_Entity_poly_seq.Mon_ID\n_Entity_poly_seq.Num\n'
            '_Entity_poly_seq.Comp_index_ID\n_Entity_poly_seq.Entity_ID\n_Entity_poly_seq.Entry_ID\n'
            '. ALA 1 . 1 1\n. GLY 2 7 1 1\n. SER 3 . 1 1\nstop_\nsave_\n')

        entry.normalize()
        self.assertEqual(entry['entity_1']['_Entity_comp_index'].get_tag('ID'), ['1', '2', '3'])
        self.assertEqual(entry['entity_1']['_Entity_poly_seq'].get_tag('Comp_index_ID'), ['.', '2', '.'])

    def test_normalize_keeps_an_id_its_label_cannot_supply(self):
        """A *_label names a saveframe and the *_ID beside it is set from that
        saveframe's ID -- but a saveframe with no ID says nothing about it, so
        the value already there is kept. The free-tag and loop cases alike."""

        entry = Entry.from_string(
            'data_1\nsave_entity_1\n_Entity.Sf_category entity\n_Entity.Sf_framecode entity_1\n'
            '_Entity.ID 1\n_Entity.Entry_ID 1\n_Entity.Type non-polymer\n'
            '_Entity.Nonpolymer_comp_ID ZN\n_Entity.Nonpolymer_comp_label $chem_comp_ZN\n'
            'loop_\n_Entity_comp_index.ID\n_Entity_comp_index.Comp_ID\n_Entity_comp_index.Comp_label\n'
            '_Entity_comp_index.Entity_ID\n_Entity_comp_index.Entry_ID\n1 ZN $chem_comp_ZN 1 1\nstop_\nsave_\n'
            'save_chem_comp_ZN\n_Chem_comp.Sf_category chem_comp\n_Chem_comp.Sf_framecode chem_comp_ZN\n'
            '_Chem_comp.ID .\n_Chem_comp.Entry_ID 1\nsave_\n')

        entry.normalize()
        self.assertEqual(entry['entity_1'].get_tag('Nonpolymer_comp_ID'), ['ZN'])
        self.assertEqual(entry['entity_1']['_Entity_comp_index'].get_tag('Comp_ID'), ['ZN'])

        # ... and an ID the target does carry still wins.
        entry['chem_comp_ZN'].add_tag('ID', 'ZN2', update=True)
        entry.normalize()
        self.assertEqual(entry['entity_1'].get_tag('Nonpolymer_comp_ID'), ['ZN2'])
        self.assertEqual(entry['entity_1']['_Entity_comp_index'].get_tag('Comp_ID'), ['ZN2'])

    def test_normalize_keeps_blank_references_to_a_saveframe_blank(self):
        """Numbering a saveframe which had no ID says nothing about the blank
        references to its category: they aren't references to that saveframe,
        whether or not there is a label beside them. The entry's own ID is the
        exception, as there is only one entry a blank Entry_ID could mean."""

        def build(null):
            entry = Entry.from_scratch('15000')
            for name, category in (('entry_information', 'Entry'), ('entity_1', 'Entity'), ('entity_2', 'Entity'),
                                   ('chem_comp_ZN', 'Chem_comp'), ('assembly', 'Assembly')):
                frame = Saveframe.from_scratch(name, category)
                frame.add_tags([['Sf_category', name if category == 'Entry' else category.lower()],
                                ['Sf_framecode', name], ['ID', null]])
                if category != 'Entry':
                    frame.add_tag('Entry_ID', null)
                entry.add_saveframe(frame)
            loop = Loop.from_scratch('_Entity_assembly')
            loop.add_tag(['ID', 'Entity_ID', 'Entity_label'])
            loop.add_data([['1', null, '$entity_1'], ['2', null, '$chem_comp_ZN'], ['3', null, null],
                           ['4', null, '$entity_2']])
            entry['assembly'].add_loop(loop)
            return entry

        for null in ('.', '?', None):
            with self.subTest(null=null):
                entry = build(null)
                entry.normalize()
                ids = entry['assembly']['_Entity_assembly'].get_tag('Entity_ID')
                self.assertEqual([str(_) for _ in ids], ['1', str(null), str(null), '2'])
                self.assertEqual(entry['entity_2'].get_tag('Entry_ID'), ['15000'])

    @staticmethod
    def _add_frame(entry, category, prefix, name, *tags, **loops):
        """Adds a saveframe with the given tags, and a loop for each category
        given as a list of the tags followed by the rows."""

        frame = Saveframe.from_scratch(name, prefix)
        frame.add_tags([['Sf_category', category], ['Sf_framecode', name], *tags])
        for loop_category, (names, *rows) in loops.items():
            loop = Loop.from_scratch(loop_category)
            loop.add_tag(names)
            loop.add_data(rows)
            frame.add_loop(loop)
        entry.add_saveframe(frame)
        return frame

    def test_normalize_gives_rows_the_number_of_their_own_saveframe(self):
        """The rows of a loop which give the number of the saveframe they are
        in get its new number, whatever that number used to mean and however
        many saveframes had it."""

        columns = ['ID', 'Comp_ID', 'Entity_ID']
        for ids in (('.', '2'), (None, 2), ('2', '.'), ('2', '1'), ('1', '1'), ('.', '.'), ('3', '3')):
            with self.subTest(ids=ids):
                entry = Entry.from_scratch('1')
                for position, number in enumerate(ids):
                    self._add_frame(entry, 'entity', 'Entity', f'entity_{position}', ['ID', number],
                                    Entity_comp_index=[columns, ['1', 'ALA', number], ['2', 'GLY', '.']])
                entry.normalize()
                self.assertEqual(sorted(str(_['ID'][0]) for _ in entry), ['1', '2'])
                for frame in entry:
                    self.assertEqual([str(_) for _ in frame['_Entity_comp_index'].get_tag('Entity_ID')],
                                     [str(frame['ID'][0])] * 2)

    def test_normalize_saveframe_with_no_id_to_give_its_rows(self):
        """A chem_comp's ID is a code rather than a number, so it can't be
        made up. Without one its rows keep the code they have."""

        for tags in ([], [['ID', '.']], [['ID', None]]):
            with self.subTest(tags=tags):
                entry = Entry.from_scratch('1')
                frame = self._add_frame(entry, 'chem_comp', 'Chem_comp', 'chem_comp_ZN', *tags,
                                        Chem_comp_atom=[['Atom_ID', 'Comp_ID'], ['ZN', 'ZN']])
                entry.normalize()
                self.assertEqual(frame['_Chem_comp_atom'].get_tag('Comp_ID'), ['ZN'])

    def test_normalize_saveframe_with_no_category(self):
        """A saveframe with no category isn't numbered, and nor are its rows."""

        for tags in ([], [['Name', 'x']], [['ID', '4']]):
            with self.subTest(tags=tags):
                entry = Entry.from_scratch('1')
                frame = Saveframe.from_scratch('entity', 'Entity')
                frame.add_tags(tags)
                loop = Loop.from_scratch('_Entity_comp_index')
                loop.add_tag(['ID', 'Entity_ID'])
                loop.add_data([['1', '.'], ['2', '4']])
                frame.add_loop(loop)
                entry.add_saveframe(frame)
                entry.normalize()
                self.assertEqual(loop.get_tag('Entity_ID'), ['.', '4'])

    def test_normalize_pairs_each_label_with_its_own_id(self):
        """A loop describing several atoms has a label and an ID for each, and
        each label supplies its own ID only."""

        entry = Entry.from_scratch('1')
        for number in ('1', '2', '3'):
            self._add_frame(entry, 'entity', 'Entity', f'entity_{number}', ['ID', number])
        labels = [f'Entity_label_{_}' for _ in (1, 2, 3)]
        ids = [f'Entity_ID_{_}' for _ in (1, 2, 3)]
        frame = self._add_frame(entry, 'assembly', 'Assembly', 'assembly', ['ID', '1'],
                                Angle=[['ID', *labels, *ids],
                                       ['1', '$entity_2', '$entity_3', '$entity_1', '.', '.', '.'],
                                       ['2', '$entity_3', '.', '.', '.', '2', '1']])
        entry.normalize()
        self.assertEqual(frame['_Angle'].get_tag(ids), [['2', '3', '1'], ['3', '2', '1']])

    def test_normalize_leaves_the_id_of_another_label_alone(self):
        """A label whose own ID tag isn't in the loop says nothing about the
        IDs which are, as they go with other labels."""

        for label, value, expected in (('Indirect_shift_ratio_cit_label', '$citation_2', '1'),
                                       ('Correction_val_cit_label', '$citation_2', '2')):
            with self.subTest(label=label):
                entry = Entry.from_scratch('1')
                for number in ('1', '2'):
                    self._add_frame(entry, 'citations', 'Citation', f'citation_{number}', ['ID', number])
                frame = self._add_frame(entry, 'chem_shift_reference', 'Chem_shift_reference', 'reference', ['ID', '1'],
                                        Chem_shift_ref=[['Atom_type', label, 'Correction_val_cit_ID'],
                                                        ['H', value, '1']])
                entry.normalize()
                self.assertEqual(frame['_Chem_shift_ref'].get_tag('Correction_val_cit_ID'), [expected])

    def test_normalize_rows_of_a_saveframe_with_no_id_which_have_one(self):
        """The rows of a saveframe with no ID are still its rows whatever number
        they have, and if they agree on one that nothing else has then references
        to that number are to the saveframe."""

        def normalized(*frames, shifts):
            """ frames: (name, ID, the Entity_ID of each row). Returns the Entity_ID of each row by saveframe. """

            entry = Entry.from_scratch('1')
            for name, number, rows in frames:
                self._add_frame(entry, 'entity', 'Entity', name, *([] if number == 'no tag' else [['ID', number]]),
                                Entity_comp_index=[['ID', 'Entity_ID'],
                                                   *([str(at), row] for at, row in enumerate(rows, 1))])
            self._add_frame(entry, 'assigned_chemical_shifts', 'Assigned_chem_shift_list', 'shifts', ['ID', '1'],
                            Atom_chem_shift=[['ID', 'Entity_ID'],
                                             *([str(at), row] for at, row in enumerate(shifts, 1))])
            entry.normalize()
            result = {name: entry[name]['_Entity_comp_index'].get_tag('Entity_ID') for name, _, _ in frames}
            result['shifts'] = entry['shifts']['_Atom_chem_shift'].get_tag('Entity_ID')
            return result

        # a is numbered after b, which has an ID
        for null in ('.', '?', None, 'no tag'):
            with self.subTest(null=null):
                self.assertEqual(normalized(('a', null, ['1', '1', '.']), ('b', '2', ['2']), shifts=['1', '2', '.']),
                                 {'a': ['2', '2', '2'], 'b': ['1'], 'shifts': ['2', '1', '.']})

        # The number is the ID of another saveframe, so that's what references to it are to
        self.assertEqual(normalized(('a', '.', ['2', '2']), ('b', '2', ['2']), shifts=['2']),
                         {'a': ['2', '2'], 'b': ['1'], 'shifts': ['1']})

        # The rows don't agree, or two saveframes have the same claim to a number: nothing says what 5 is
        self.assertEqual(normalized(('a', '.', ['5', '6']), ('b', '2', ['2']), shifts=['5']),
                         {'a': ['2', '2'], 'b': ['1'], 'shifts': ['5']})
        self.assertEqual(normalized(('a', '.', ['5']), ('b', '.', ['5']), shifts=['5']),
                         {'a': ['1'], 'b': ['2'], 'shifts': ['5']})

    def _entry_with_entities(self, *entities, references):
        """An entry with the given entities, as (name, ID), and a loop with the
        given references to them, as (Entity_ID, Entity_label)."""

        entry = Entry.from_scratch('1')
        for name, number in entities:
            self._add_frame(entry, 'entity', 'Entity', name, *([] if number == 'no tag' else [['ID', number]]),
                            Entity_comp_index=[['ID', 'Entity_ID'], ['1', '.' if number == 'no tag' else number]])
        self._add_frame(entry, 'assembly', 'Assembly', 'assembly', ['ID', '1'],
                        Entity_assembly=[['ID', 'Entity_ID', 'Entity_label'],
                                         *([str(at), *_] for at, _ in enumerate(references, 1))])
        return entry

    def test_normalize_does_not_give_a_saveframe_the_number_of_a_missing_one(self):
        """A reference to a saveframe which isn't there must not become one to
        another. The saveframes keep their numbers, and that is logged."""

        def normalized(*entities, references):
            entry = self._entry_with_entities(*entities, references=references)
            entry.normalize()
            once = str(entry)
            entry.normalize()
            self.assertEqual(str(entry), once)
            for name, _ in entities:
                if entry[name].get_tag('ID'):
                    self.assertEqual(entry[name]['_Entity_comp_index'].get_tag('Entity_ID'), entry[name].get_tag('ID'))
            return ([entry[name].get_tag('ID') for name, _ in entities],
                    entry['assembly']['_Entity_assembly'].get_tag('Entity_ID'))

        with self.assertLogs('pynmrstar', level='WARNING') as logs:
            self.assertEqual(normalized(('b', '2'), ('c', '3'), references=[('1', '.'), ('2', '.'), ('3', '.')]),
                             ([['2'], ['3']], ['1', '2', '3']))
        warnings = [_ for _ in logs.output if 'Not renumbering' in _]
        self.assertEqual(len(warnings), 2)
        self.assertIn('entity saveframes', warnings[0])
        self.assertIn('_Entity_assembly.Entity_ID 1', warnings[0])

        with self.assertLogs('pynmrstar', level='WARNING'):
            # One without a number gets one which nothing has or refers to
            self.assertEqual(normalized(('b', '2'), ('c', '.'), references=[('1', '.'), ('3', '.'), ('2', '.')]),
                             ([['2'], ['4']], ['1', '3', '2']))
            self.assertEqual(normalized(('c', 'no tag'), ('b', '2'), references=[('1', '.'), ('2', '.')]),
                             ([[], ['2']], ['1', '2']))

        # The label says which one it is, so nothing would become a reference to another
        self.assertEqual(normalized(('b', '2'), ('c', '3'), references=[('1', '$c'), ('2', '.')]),
                         ([['1'], ['2']], ['2', '1']))
        # Unless it is to a missing one too
        with self.assertLogs('pynmrstar', level='WARNING'):
            self.assertEqual(normalized(('b', '2'), ('c', '3'), references=[('1', '$a'), ('2', '.')]),
                             ([['2'], ['3']], ['1', '2']))
        # No saveframe would get the number
        self.assertEqual(normalized(('b', '2'), ('c', '3'), references=[('7', '.'), ('2', '.')]),
                         ([['1'], ['2']], ['7', '1']))
        # There isn't one with a number to change, so this is just an entry whose saveframes were never numbered
        self.assertEqual(normalized(('a', '.'), references=[('1', '.')]), ([['1']], ['1']))

    def test_normalize_numbers_a_saveframe_with_no_id_tag_last(self):
        """It can't be given a number, so another which can be must not be
        numbered after it, or it would be before it the next time."""

        entry = self._entry_with_entities(('a', 'no tag'), ('b', '.'), references=[('.', '$b')])
        entry.normalize()
        once = str(entry)
        self.assertEqual(entry['b'].get_tag('ID'), ['1'])
        self.assertEqual(entry['a']['_Entity_comp_index'].get_tag('Entity_ID'), ['2'])
        entry.normalize()
        self.assertEqual(str(entry), once)

    def test_normalize_with_a_tag_added_to_the_schema(self):
        """Schema.add_tag() doesn't set most of what the dictionary does."""

        schema = Schema()
        schema.add_tag('_Entity_assembly.Added', 'VARCHAR(100)', True, 'assembly', True)
        entry = self._entry_with_entities(('a', '1'), ('b', '2'), references=[('.', '$b')])
        entry.normalize(schema=schema)
        self.assertEqual(entry['assembly']['_Entity_assembly'].get_tag('Entity_ID'), ['2'])

    def test_normalize_still_follows_a_renumbered_saveframe(self):
        """A reference which isn't blank follows the saveframe it names, when
        that is given a new number."""

        entry = Entry.from_scratch('15000')
        for name, number in (('entity_1', '7'), ('entity_2', '.')):
            frame = Saveframe.from_scratch(name, 'Entity')
            frame.add_tags([['Sf_category', 'entity'], ['Sf_framecode', name], ['ID', number]])
            entry.add_saveframe(frame)
        assembly = Saveframe.from_scratch('assembly', 'Assembly')
        assembly.add_tags([['Sf_category', 'assembly'], ['Sf_framecode', 'assembly'], ['ID', '1']])
        loop = Loop.from_scratch('_Entity_assembly')
        loop.add_tag(['ID', 'Entity_ID'])
        loop.add_data([['1', '7'], ['2', '.']])
        assembly.add_loop(loop)
        entry.add_saveframe(assembly)

        entry.normalize()
        self.assertEqual(loop.get_tag('Entity_ID'), ['1', '.'])

    def test_repair_insert_mandatory_tags(self):
        """InsertMandatoryTags (105): a missing required free tag arrives as '?'."""

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        self.assertEqual(frame.get_tag('Title'), file_entry.get_tag('_Entry.Title'))
        frame.remove_tag('Title')

        repair.insert_mandatory_tags(entry, profile='internal')
        self.assertEqual(frame.get_tag('Title'), ['?'])

    def test_repair_insert_mandatory_tags_skips_optional_and_auto(self):
        """Two kinds of tag it must not add, for two different reasons.

        An optional tag is nobody's to add. An *auto-inserted* one is the
        depositing tool's -- and since every tag carrying a dictionary default
        value is in that set, this is also what makes the value written by this
        method always '?'. Judged on what the method *adds*, since an entry read
        from a file already carries plenty of both, and on the free tags alone,
        since a loop it has to create deliberately arrives whole."""

        entry = copy(self.file_entry)
        schema = utils.get_schema()
        frame = entry.get_saveframes_by_category('entry_information')[0]
        codes = schema.validation_profile('internal')['tags']

        def entry_tags(kind) -> set:
            return {_ for _ in schema.schema
                    if schema.schema[_].get('SFCategory') == 'entry_information'
                    and (schema.schema[_].get('Loopflag') or '').strip() != 'Y'
                    and (kind(codes.get(_), _ in schema.auto_inserted_tags))}

        optional = entry_tags(lambda code, auto: code == 'O' and not auto)
        auto = entry_tags(lambda code, auto: code in ('M', 'V') and auto)
        self.assertTrue(optional and auto)

        def present() -> set:
            return {f'{frame.tag_prefix}.{name}'.lower() for name, _ in frame.tags}

        before = present()
        repair.insert_mandatory_tags(entry, profile='internal')
        added = present() - before
        self.assertTrue(added)
        self.assertEqual(added.intersection(optional | auto), set())

    def test_repair_insert_mandatory_tags_creates_a_missing_loop(self):
        """A required tag whose whole loop is missing brings the loop with it --
        every column of the category, one row, the row index numbered 0."""

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame.remove_loop(frame['_Entry_author'])

        repair.insert_mandatory_tags(entry, profile='internal', entry_id='NEED_ACC_NUM')
        loop = frame['_Entry_author']

        self.assertEqual(len(loop.data), 1)
        self.assertEqual(loop.data[0][loop.tag_index('Ordinal')], '0')
        self.assertEqual(loop.data[0][loop.tag_index('Entry_ID')], 'NEED_ACC_NUM')
        self.assertEqual(loop.data[0][loop.tag_index('Family_name')], '?')
        # Optional columns come along too: the loop is a form to fill in.
        self.assertIn('middle_initials', [_.lower() for _ in loop.tags])
        # Sf_ID is bookkeeping, not a column for anyone to fill in.
        self.assertNotIn('sf_id', [_.lower() for _ in loop.tags])

    def test_repair_insert_mandatory_tags_fills_an_existing_loop(self):
        """A loop that exists gets the missing column, valued in every row."""

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        loop = frame['_Entry_author']
        self.assertGreater(len(loop.data), 1)
        position = loop.tag_index('Family_name')
        for row in loop.data:
            del row[position]
        del loop.tags[position]
        loop._lc_tags_cache = None

        repair.insert_mandatory_tags(entry, profile='internal')
        loop = frame['_Entry_author']
        self.assertEqual([_[loop.tag_index('Family_name')] for _ in loop.data],
                         ['?'] * len(loop.data))

    def test_repair_insert_mandatory_tags_honours_a_conditional_rule(self):
        """A conditional rule decides it, and it is scoped to the saveframe.

        _Entity.Nstd_monomer is value-mandatory, except in an entity whose Type
        is 'non-polymer', where the dictionary demotes it to optional. Two
        entities differing only in that tag must therefore come out
        differently."""

        entry = copy(self.file_entry)
        polymer, non_polymer = entry.get_saveframes_by_category('entity')[0], None
        non_polymer = copy(polymer)
        non_polymer.name = 'entity_non_polymer'
        for frame in (polymer, non_polymer):
            frame.remove_tag('Nstd_monomer')
        polymer.add_tag('Type', 'polymer', update=True)
        non_polymer.add_tag('Type', 'non-polymer', update=True)
        entry.add_saveframe(non_polymer)

        repair.insert_mandatory_tags(entry, profile='internal')
        self.assertEqual(polymer.get_tag('Nstd_monomer'), ['?'])
        self.assertEqual(non_polymer.get_tag('Nstd_monomer'), [])

    def test_validate_full_invalid_tags(self):
        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]

        def invalid():
            return [_ for _ in entry.validate_full(profile='internal')
                    if _.check in ('tag.unknown', 'tag.miscapitalized', 'tag.free_in_loop',
                                   'tag.duplicate', 'tag.invalid')]

        # An archived entry uses no tag it should not
        self.assertEqual(invalid(), [])

        # A tag the dictionary has never heard of
        frame.add_tag('_Entry.Bogus_invented_tag', 'fnord')
        found = invalid()
        self.assertEqual([_.check for _ in found], ['tag.unknown'])
        self.assertEqual(found[0].tag, '_Entry.Bogus_invented_tag')
        self.assertEqual(found[0].saveframe, frame.name)
        frame.remove_tag('Bogus_invented_tag')

        # A real tag spelled with the wrong capitalization. pynmrstar's own
        # lookups ignore case, but the dictionary does not, so this is reported
        # -- with the spelling it should have had.
        submission_date = frame.get_tag('_Entry.Submission_date', whole_tag=True)[0]
        submission_date[0] = 'SUBMISSION_date'
        found = invalid()
        self.assertEqual([_.check for _ in found], ['tag.miscapitalized'])
        self.assertIn("Should be '_Entry.Submission_date'", found[0].message)
        self.assertEqual(found[0].details, {'correct': '_Entry.Submission_date'})
        submission_date[0] = 'Submission_date'

        # A tag the profile forbids outright. _Entry.Sf_ID is bookkeeping the
        # internal view does not accept in the file.
        frame.add_tag('_Entry.Sf_ID', '1')
        self.assertEqual([_.check for _ in invalid()], ['tag.invalid'])
        frame.remove_tag('Sf_ID')

        # A loop whose columns are all tags the dictionary marks as free. That
        # is one category, so it parses, but every column is misplaced -- and
        # both columns are already free tags of this saveframe, so each is also
        # reported as a duplicate, once per occurrence.
        loop = Loop.from_scratch(category='_Entry')
        loop.add_tag(['_Entry.Experimental_method', '_Entry.Origination'])
        loop.add_data(['NMR', 'author'])
        frame.add_loop(loop)
        found = invalid()
        self.assertEqual(sorted(_.check for _ in found),
                         ['tag.duplicate'] * 4 + ['tag.free_in_loop'] * 2)
        self.assertEqual({_.tag for _ in found},
                         {'_Entry.Experimental_method', '_Entry.Origination'})

    def test_validate_full_tag_order(self):
        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]

        def order():
            return [_ for _ in entry.validate_full(profile='internal') if _.check == 'tag.order']

        # An archived entry is written in dictionary order
        self.assertEqual(order(), [])

        # Move the fourth of four consecutive tags to the front of them, so the
        # run reads 10, 40, 20, 30. Exactly one finding is right: order is
        # compared against the tag immediately before, so only the tag that
        # actually goes backwards is reported. Comparing against the highest
        # sequence seen so far would report the two after it as well.
        tags = frame.tags
        start = next(i for i in range(len(tags) - 3)
                     if not any('.' in tags[i + n][0] for n in range(4)))
        run = tags[start:start + 4]
        tags[start:start + 4] = [run[0], run[3], run[1], run[2]]

        found = order()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].tag, f'{frame.tag_prefix}.{run[1][0]}')
        self.assertEqual(found[0].saveframe, frame.name)
        self.assertIsNone(found[0].loop)
        self.assertEqual(found[0].details['previous_tag'], f'{frame.tag_prefix}.{run[3][0]}')

    def test_validate_full_row_indexes(self):
        entry = copy(self.file_entry)
        loop = entry.get_saveframes_by_category('entity')[0]['_Entity_comp_index']
        column = loop.tag_index('ID')

        def indexes():
            return [_ for _ in entry.validate_full(profile='internal')
                    if _.check.startswith('row.')]

        # An archived entry numbers its rows 1, 2, 3, ...
        self.assertEqual(indexes(), [])

        # A non-numeric index
        loop.data[2][column] = '.'
        found = indexes()
        self.assertEqual([_.check for _ in found], ['row.index_not_a_number'])
        self.assertEqual(found[0].row, 2)
        self.assertEqual(found[0].tag, '_Entity_comp_index.ID')
        self.assertEqual(found[0].loop, '_Entity_comp_index')
        loop.data[2][column] = '3'

        # A lone wrong index costs two findings: the row itself, and the row
        # after it, which goes back to counting from where it left off.
        loop.data[2][column] = '99'
        found = indexes()
        self.assertEqual([_.check for _ in found], ['row.index_wrong'] * 2)
        self.assertEqual([_.details for _ in found], [{'expected': 3}, {'expected': 100}])
        loop.data[2][column] = '3'

        # A whole loop numbered from zero is reported once, not once per row:
        # the count resyncs to the value actually found, and every row after
        # the first is consistent with it.
        for number, row in enumerate(loop.data):
            row[column] = str(number)
        found = indexes()
        self.assertEqual([_.check for _ in found], ['row.index_wrong'])
        self.assertEqual(found[0].details, {'expected': 1})
        for number, row in enumerate(loop.data):
            row[column] = str(number + 1)

        # A negative index is neither "not a number" nor compared -- it only
        # advances the count, which is what the original does.
        loop.data[2][column] = '-1'
        self.assertEqual(indexes(), [])

    def test_row_index_tag_prefers_the_dictionary_order(self):
        """`_Chem_comp_bond` is the one category with two row-index tags, and
        which of them numbers the loop must not depend on the order the loop
        happens to list its columns in."""

        from pynmrstar.validation import _row_index_tag

        loop = Loop.from_scratch('_Chem_comp_bond')
        loop.add_tag(['ID', 'Ordinal'])
        self.assertEqual(_row_index_tag(loop, utils.get_schema()), 'ID')

        swapped = Loop.from_scratch('_Chem_comp_bond')
        swapped.add_tag(['Ordinal', 'ID'])
        self.assertEqual(_row_index_tag(swapped, utils.get_schema()), 'ID')

    def test_validate_full_related_tags(self):
        entry = copy(self.file_entry)
        sample = entry.get_saveframes_by_category('sample')[0]
        components = sample['_Sample_component']

        def related():
            return [_ for _ in entry.validate_full(profile='internal')
                    if _.check == 'tag.parent_value_missing']

        # Every reference in an archived entry resolves
        self.assertEqual(related(), [])

        # A loop value pointing at a saveframe that is not there. The reference
        # is written '$name' and the saveframe is named plainly, so the two only
        # compare once the marker is stripped -- if they did not, this would be
        # reported even when correct.
        column = components.tag_index('Entity_label')
        components.data[0][column] = '$no_such_entity'
        found = related()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].tag, '_Sample_component.Entity_label')
        self.assertEqual(found[0].loop, '_Sample_component')
        self.assertEqual(found[0].row, 0)
        self.assertEqual(found[0].details, {'parent': '_Entity.Sf_framecode'})
        self.assertIn("'no_such_entity'", found[0].message)
        components.data[0][column] = '$F5-Phe-cVHP'
        self.assertEqual(related(), [])

        # ... and the same mistake in a saveframe's own tag
        shifts = entry.get_saveframes_by_category('assigned_chemical_shifts')[0]
        shifts['Sample_condition_list_label'] = '$no_such_conditions'
        found = related()
        self.assertEqual(len(found), 1)
        self.assertIsNone(found[0].loop)
        self.assertEqual(found[0].tag, '_Assigned_chem_shift_list.Sample_condition_list_label')

    def test_validate_full_local_ids(self):
        entry = copy(self.file_entry)
        sample = entry.get_saveframes_by_category('sample')[0]
        components = sample['_Sample_component']
        column = components.tag_index('Sample_ID')

        def local_ids():
            return [_ for _ in entry.validate_full(profile='internal')
                    if _.check.endswith('local_id') or _.check.endswith('local_id_tag')]

        self.assertEqual(local_ids(), [])

        # A row filed under a different saveframe of the same category
        components.data[0][column] = '2'
        found = local_ids()
        self.assertEqual([_.check for _ in found], ['row.invalid_local_id'])
        self.assertEqual(found[0].row, 0)
        self.assertEqual(found[0].tag, '_Sample_component.Sample_ID')
        self.assertEqual(found[0].details, {'local_id': '1'})

        # A null is not excused: a row that does not say which saveframe it
        # belongs to is as unusable as one naming the wrong saveframe.
        components.data[0][column] = '.'
        self.assertEqual([_.check for _ in local_ids()], ['row.invalid_local_id'])
        components.data[0][column] = '1'

        # A saveframe whose own ID is null cannot be compared against at all,
        # and its loops are not reported -- one finding, not one per row.
        sample['ID'] = '.'
        self.assertEqual([_.check for _ in local_ids()], ['saveframe.invalid_local_id'])

        # No ID tag at all is two findings: the missing tag and the missing
        # value. The entry information saveframe is exempt -- its ID is the
        # entry's accession number, which is not local to it.
        sample.remove_tag('ID')
        self.assertEqual([_.check for _ in local_ids()],
                         ['saveframe.no_local_id_tag', 'saveframe.invalid_local_id'])

    def test_validate_full_frame_codes(self):
        entry = copy(self.file_entry)

        def dangling():
            return [_ for _ in entry.validate_full(profile='internal')
                    if _.check == 'value.dangling_framecode']

        self.assertEqual(dangling(), [])

        # Renaming a saveframe without updating the references to it -- which
        # is what rename_saveframe() exists to avoid -- leaves them dangling
        entry.get_saveframe_by_name('sample_conditions').name = 'sample_conditions_1'
        found = dangling()
        self.assertTrue(found)
        self.assertTrue(all(_.value == '$sample_conditions' for _ in found))
        self.assertTrue(any(_.loop == '_Experiment' for _ in found))

    def test_validate_full_data_types(self):
        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]

        def typed(severities=None):
            return [_ for _ in entry.validate_full(profile='internal', severities=severities)
                    if _.check.startswith('value.') and _.check != 'value.miscapitalized']

        # An archived entry holds the types it declares
        self.assertEqual(typed(), [])

        # A saveframe pointer written without the '$' that makes it one, and
        # with a space in it, which is two findings rather than one
        sample = entry.get_saveframes_by_category('sample')[0]['_Sample_component']
        column = sample.tag_index('Entity_label')
        sample.data[0][column] = 'F5 Phe cVHP'
        self.assertEqual([_.check for _ in typed()],
                         ['value.not_a_framecode', 'value.framecode_whitespace'])
        sample.data[0][column] = '$F5-Phe-cVHP'

        # An integer, a float and a date that are none of those things
        datum = frame['_Datum']
        count = datum.tag_index('Count')
        datum.data[0][count] = 'six hundred'
        found = typed()
        self.assertEqual([_.check for _ in found], ['value.not_an_integer'])
        self.assertEqual((found[0].loop, found[0].row), ('_Datum', 0))
        datum.data[0][count] = '602'

        entity = entry.get_saveframes_by_category('entity')[0]
        entity['Formula_weight'] = '1.2.3'
        self.assertEqual([_.check for _ in typed()], ['value.not_a_float'])
        entity['Formula_weight'] = '3958.3'

        submission = frame.get_tag('_Entry.Submission_date', whole_tag=True)[0]
        submission[1] = '2010-13-01'
        self.assertEqual([_.check for _ in typed()], ['value.not_a_date'])

        # A date of the right shape naming a day that does not exist. The
        # original's test knows only that a month is 1-12 and a day 1-31, so
        # this is ours alone and is filed under STRICT -- reported by default,
        # and left out by asking for the other severities.
        submission[1] = '2010-02-31'
        self.assertEqual(typed(severities=['critical', 'error', 'warning', 'info']), [])
        strict = typed()
        self.assertEqual([_.check for _ in strict], ['value.impossible_date'])
        self.assertEqual(strict[0].tag, '_Entry.Submission_date')
        submission[1] = '2010-02-19'

        # A value longer than its column. The size comes from the dictionary's
        # SQL type; _Entry.Title is TEXT and so has none at all.
        version = frame.get_tag('_Entry.NMR_STAR_version', whole_tag=True)[0]
        version[1] = 'v' * 40
        found = typed()
        self.assertEqual([_.check for _ in found], ['value.too_long'])
        self.assertEqual(found[0].details, {'max_length': 31})
        version[1] = '3.1.1.61'

        frame.get_tag('_Entry.Title', whole_tag=True)[0][1] = 't' * 5000
        self.assertEqual(typed(), [])

    def test_validate_full_data_values(self):
        entry = copy(self.file_entry)
        chem_comp = entry.get_saveframes_by_category('chem_comp')[0]

        def enumerated():
            return [_ for _ in entry.validate_full(profile='internal')
                    if _.check in ('value.not_in_enumeration', 'value.miscapitalized')]

        # The sample entry writes two closed-enumeration values in the wrong
        # case. They are findings -- the original compares case-sensitively --
        # but they get the message that names the spelling to use.
        found = enumerated()
        self.assertEqual([_.check for _ in found], ['value.miscapitalized'] * 2)
        self.assertEqual([_.tag for _ in found],
                         ['_Chem_comp.Type', '_Chem_comp.Processing_site'])
        self.assertEqual(found[0].details, {'correct': 'NON-POLYMER'})

        # A value that is not in the list at any capitalization
        chem_comp.get_tag('_Chem_comp.Type', whole_tag=True)[0][1] = 'gaseous'
        found = [_ for _ in enumerated() if _.tag == '_Chem_comp.Type']
        self.assertEqual([_.check for _ in found], ['value.not_in_enumeration'])
        self.assertEqual(found[0].value, 'gaseous')
        self.assertEqual(found[0].details, {})

        # An open enumeration lists what has been seen, not what is allowed, so
        # a value outside it is not a finding
        self.assertFalse(utils.get_schema().enumerations['_software.name']['closed'])
        software = entry.get_saveframes_by_category('software')[0]
        software['Name'] = 'A program nobody has used before'
        self.assertFalse([_ for _ in enumerated() if _.tag == '_Software.Name'])

    def test_validate_full_reaches_the_data(self):
        """Per-value checks cover the experimental data as validate() does,
        unless metadata_only asks for the BMRB validator's narrower reach."""

        entry = copy(self.file_entry)
        shifts = entry['assigned_chem_shift_list_1']['_Atom_chem_shift']
        value = shifts.tag_index('Val')

        def found(check, **kwargs):
            return [_ for _ in entry.validate_full(**kwargs) if _.check == check]

        shifts.data[0][value] = 'abc'
        self.assertEqual([(_.tag, _.row) for _ in found('value.not_a_float')], [('_Atom_chem_shift.Val', 0)])
        self.assertEqual(found('value.not_a_float', metadata_only=True), [])
        shifts.data[0][value] = '1.5'

        # A null in a NOT NULL column
        shifts.data[3][value] = '.'
        self.assertEqual([(_.tag, _.row) for _ in found('value.null_not_allowed')],
                         [('_Atom_chem_shift.Val', 3)])
        shifts.data[3][value] = '1.5'

        # A value that passes the coarse type test but not the dictionary type's
        # own pattern: a space, in a code
        author = entry.get_loops_by_category('_Entry_author')[0]
        initials = author.tag_index('Middle_initials')
        author.data[0][initials] = 'A B'
        issues = found('value.type_mismatch')
        self.assertEqual([_.tag for _ in issues], ['_Entry_author.Middle_initials'])
        self.assertEqual(issues[0].details['type'], 'code')
        author.data[0][initials] = '.'

    def test_validation_reports_every_row(self):
        """ Columns are checked by their distinct values, but what is reported must be what checking every value in
        turn gives, in the same order. """

        class EachValue(Schema):
            """ Loop.validate() checks every value when given a subclass. """

        loop = max(self.file_entry.get_loops_by_category('_Atom_chem_shift'), key=lambda _: len(_.data))
        val, atom, seq = (loop.tag_index(_) for _ in ('Val', 'Atom_ID', 'Seq_ID'))
        for row in (3, 7, 200):
            loop.data[row][val] = 'not a number'
        loop.data[5][atom] = '$missing'
        loop.data[7][atom] = 'caf\u00e9'
        # Values which are equal but are not written the same way
        loop.data[8][seq], loop.data[9][seq], loop.data[10][seq] = 1, True, Decimal('1.0')
        loop.data[11][seq] = None

        errors = self.file_entry.validate()
        self.assertEqual(errors, self.file_entry.validate(schema=EachValue()))
        self.assertEqual(sum("'not a number'" in _ for _ in errors), 3)
        self.assertEqual(sum("'True'" in _ for _ in errors), 1)

        def found(check):
            return [(_.row, _.value) for _ in self.file_entry.validate_full()
                    if _.check == check and _.loop == '_Atom_chem_shift']

        self.assertEqual(found('value.not_a_float'), [(_, 'not a number') for _ in (3, 7, 200)])
        self.assertEqual(found('value.dangling_framecode'), [(5, '$missing')])
        self.assertEqual(found('value.non_ascii'), [(7, 'caf\u00e9')])
        self.assertEqual(found('value.not_an_integer'), [(9, True), (10, Decimal('1.0'))])

    def test_normalize_short_row(self):
        """ A row with too few values is an error, even if nothing refers to the tag it has no value for. """

        loop = max(self.file_entry.get_loops_by_category('_Atom_chem_shift'), key=lambda _: len(_.data))
        # Put a tag which nothing refers to, and which isn't an ID, last
        loop.remove_tag([_ for _ in loop.tags if _ in ('Entry_ID', 'Assigned_chem_shift_list_ID')])
        loop.data[4].pop()
        # It is raised before the references are gone through, which is what logs warnings
        with mock.patch.object(logging.getLogger('pynmrstar'), 'warning') as warning:
            self.assertRaises(IndexError, self.file_entry.normalize)
        warning.assert_not_called()

    def test_from_database_convert_data_types(self):
        """ The types are those which reading the same entry from a file gives. """

        def fetch(entry, **kwargs):
            response = zlib.compress(json.dumps(entry.get_json(serialize=False)).encode())
            with mock.patch('pynmrstar._internal._get_url_reliably', return_value=response):
                return Entry.from_database(15000, convert_data_types=True, **kwargs)

        converted = fetch(self.file_entry)
        expected = Entry.from_file(sample_file_location, convert_data_types=True)
        self.assertEqual(repr(converted.get_json(serialize=False)), repr(expected.get_json(serialize=False)))
        types = {type(_) for frame in converted for loop in frame for row in loop for _ in row}
        self.assertTrue({int, Decimal, str, type(None)} <= types)
        self.assertIs(type(converted.get_tag('_Entry.Submission_date')[0]), date)

        # A loop with a tag which isn't in the schema, and one with a row which is too short, are still converted
        loop = max(self.file_entry.get_loops_by_category('_Atom_chem_shift'), key=lambda _: len(_.data))
        loop.add_tag('Not_in_the_schema', update_data=True)
        loop.data[0][-1] = '1'
        other = self.file_entry.get_loops_by_category('_Entity_comp_index')[0]
        other.data[0].pop()
        converted = fetch(self.file_entry)
        new_loop = max(converted.get_loops_by_category('_Atom_chem_shift'), key=lambda _: len(_.data))
        self.assertEqual(new_loop.data[0][-1], '1')
        self.assertIs(type(new_loop['Val'][0]), Decimal)
        new_other = converted.get_loops_by_category('_Entity_comp_index')[0]
        self.assertEqual(len(new_other.data[0]), len(other.data[0]))
        self.assertIs(type(new_other.data[0][new_other.tag_index('ID')]), int)

    def test_validate_full_null_reported_once(self):
        """A null value-mandatory tag breaks the profile's rule and NOT NULL
        both; it is reported once, as the missing value."""

        entry = copy(self.file_entry)
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame['NMR_STAR_version'] = '.'
        checks = [_.check for _ in entry.validate_full() if _.tag == '_Entry.NMR_STAR_version']
        self.assertEqual(checks, ['tag.missing_value'])

    def test_validate_full_loop_widths(self):
        entry = copy(self.file_entry)
        loop = entry.get_saveframes_by_category('entity')[0]['_Entity_comp_index']
        loop.data[1].append('extra')
        issues = [_ for _ in entry.validate_full() if _.check == 'row.wrong_width']
        self.assertEqual([(_.loop, _.row) for _ in issues], [('_Entity_comp_index', 1)])
        self.assertEqual(issues[0].details, {'values': len(loop.tags) + 1, 'tags': len(loop.tags)})

    def test_validate_full_empty_rows_and_charset(self):
        entry = copy(self.file_entry)
        loop = entry.get_saveframes_by_category('entity')[0]['_Entity_comp_index']

        def found(check):
            return [_ for _ in entry.validate_full(profile='internal') if _.check == check]

        self.assertEqual(found('row.empty'), [])
        self.assertEqual(found('value.non_ascii'), [])

        # A row of nothing but nulls, in all the spellings of null
        loop.data.append(['.', '?', '', None] + ['.'] * (len(loop.tags) - 4))
        empty = found('row.empty')
        self.assertEqual(len(empty), 1)
        self.assertEqual(empty[0].row, len(loop.data) - 1)
        self.assertEqual(empty[0].loop, '_Entity_comp_index')

        # One non-null value is enough to make a row worth keeping, however
        # little it says
        loop.data[-1][0] = 'x'
        self.assertEqual(found('row.empty'), [])
        loop.data.pop()

        # NMR-STAR is ASCII. The message names the characters and their code
        # points, because they are usually invisible in the file.
        frame = entry.get_saveframes_by_category('entry_information')[0]
        frame['Title'] = 'Solution structure of a ubiquitin–like protein'
        non_ascii = found('value.non_ascii')
        self.assertEqual([_.tag for _ in non_ascii], ['_Entry.Title'])
        self.assertIn("'–' (U+2013)", non_ascii[0].message)

        # A finding is consumed one line at a time, so a multi-line value must
        # not put a newline in the message
        frame['Title'] = 'Two\nlines–long\n'
        non_ascii = found('value.non_ascii')
        self.assertEqual(len(non_ascii), 1)
        self.assertNotIn('\n', non_ascii[0].message)

    def test_validate_full_conditional(self):
        # _Citation.Journal_abbrev is required only of a journal citation, so
        # changing the citation's type changes whether its absence is reported.
        entry = copy(self.file_entry)
        citation = entry.get_saveframes_by_category('citations')[0]
        citation.get_tag('_Citation.Class', whole_tag=True)[0][1] = 'entry citation'

        def abbrev_reported():
            return any(_.tag == '_Citation.Journal_abbrev'
                       for _ in entry.validate_full(profile='internal'))

        citation.get_tag('_Citation.Type', whole_tag=True)[0][1] = 'journal'
        citation.remove_tag('Journal_abbrev')
        self.assertTrue(abbrev_reported())

        citation.get_tag('_Citation.Type', whole_tag=True)[0][1] = 'thesis'
        self.assertFalse(abbrev_reported())

    def test_validate(self):
        # The sample entry spells two enumeration values with different
        # capitalization than the dictionary does
        validation = ["Value 'non-polymer' of tag '_Chem_comp.Type' is improperly capitalized but otherwise "
                      "valid. Should be 'NON-POLYMER'.",
                      "Value 'PDBe' of tag '_Chem_comp.Processing_site' is improperly capitalized but otherwise "
                      "valid. Should be 'PDBE'."]
        self.assertEqual(self.file_entry.validate(), validation)
        self.file_entry[-1][-1][0][0] = 'a'
        validation.append(
            "Value does not match specification: '_Atom_chem_shift.ID':'a'.\n     "
            "Type specified: int\n     Regular expression for type: '^(?:-?[0-9]*)?$'")
        self.assertEqual(self.file_entry.validate(), validation)
        self.file_entry[-1][-1][0][0] = '1'

    def test_Entry___setitem__(self):
        """ Test the setting a tag functionality of an entry. """

        test_entry = Entry.from_scratch('test')
        test_saveframe = Saveframe.from_scratch('test', 'test')
        test_entry._frame_list = [test_saveframe, test_saveframe]
        with self.assertRaises(ValueError):
            test_entry['test'] = test_saveframe

    def test_category_list(self):
        """ Test the category list property. """

        tmp = copy(self.file_entry)
        self.assertEqual(tmp.category_list, ['entry_information', 'citations', 'assembly', 'entity', 'natural_source',
                                             'experimental_source', 'chem_comp', 'sample', 'sample_conditions',
                                             'software', 'NMR_spectrometer', 'NMR_spectrometer_list', 'experiment_list',
                                             'chem_shift_reference', 'assigned_chemical_shifts'])
        tmp.add_saveframe(Saveframe.from_scratch("test", None))
        self.assertEqual(tmp.category_list, ['entry_information', 'citations', 'assembly', 'entity', 'natural_source',
                                             'experimental_source', 'chem_comp', 'sample', 'sample_conditions',
                                             'software', 'NMR_spectrometer', 'NMR_spectrometer_list', 'experiment_list',
                                             'chem_shift_reference', 'assigned_chemical_shifts'])

    def test_rename_saveframe(self):
        tmp = copy(self.file_entry)
        tmp.rename_saveframe('F5-Phe-cVHP', 'jons_frame')
        tmp.rename_saveframe('jons_frame', 'F5-Phe-cVHP')
        self.assertEqual(tmp, self.file_entry)

    def test_normalize(self):

        db_tmp = copy(self.file_entry)
        denormalized = Entry.from_file(os.path.join(our_path, "sample_files", "bmr15000_3_denormalized.str"))
        denormalized.normalize()
        self.assertEqual(db_tmp.compare(denormalized), [])

        # Shuffle our local entry
        random.shuffle(db_tmp.frame_list)
        for frame in db_tmp:
            random.shuffle(frame.loops)
            random.shuffle(frame.tags)

        # Might as well test equality testing while shuffled:
        self.assertEqual(db_tmp.compare(self.file_entry), [])

        # Test that the frames are in a different order
        self.assertNotEqual(db_tmp.frame_list, self.file_entry.frame_list)
        db_tmp.normalize()

        self.assertEqual(db_tmp.frame_list, self.file_entry.frame_list)

        # Now test ordering of saveframes when tags may be missing
        b = Saveframe.from_scratch('not_real2')
        b.add_tag('_help.Sf_category', 'a')
        b.add_tag('_help.ID', 1)
        c = Saveframe.from_scratch('not_real')
        c.add_tag('_help.Sf_category', 'a')
        c.add_tag('_help.ID', 'a')
        d = Saveframe.from_scratch('not_real3')
        d.add_tag('_help.borg', 'a')

        db_tmp.add_saveframe(b)
        db_tmp.add_saveframe(c)
        db_tmp.add_saveframe(d)

        correct_order = db_tmp.frame_list[:]
        random.shuffle(db_tmp.frame_list)
        db_tmp.normalize()
        self.assertEqual(db_tmp.frame_list, correct_order)
