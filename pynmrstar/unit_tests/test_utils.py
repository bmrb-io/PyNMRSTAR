#!/usr/bin/env python3
import decimal
import fractions
import os
import subprocess
import sys
import unittest

from pynmrstar import utils, definitions, Entry, Saveframe, Loop
from pynmrstar._internal import _interpret_file
from pynmrstar.exceptions import InvalidStateError

our_path = os.path.dirname(os.path.realpath(__file__))
database_entry = Entry.from_database(15000)
sample_file_location = os.path.join(our_path, "sample_files", "bmr15000_3.str")


class TestUtils(unittest.TestCase):

    def test_clean_val(self):
        # Check tag cleaning
        self.assertEqual(utils.quote_value("single quote test"), "'single quote test'")
        self.assertEqual(utils.quote_value("double quote' test"), '"double quote\' test"')
        self.assertEqual(utils.quote_value("loop_"), "'loop_'")
        self.assertEqual(utils.quote_value("#comment"), "'#comment'")
        self.assertEqual(utils.quote_value("_tag"), "'_tag'")
        self.assertEqual(utils.quote_value("simple"), "simple")
        self.assertEqual(utils.quote_value("  "), "'  '")
        self.assertEqual(utils.quote_value("\nnewline\n"), "\nnewline\n")
        self.assertEqual(utils.quote_value(None), ".")
        self.assertRaises(ValueError, utils.quote_value, "")

        # A change to STR_CONVERSION_DICT takes effect right away, as quote_value() has no cache
        definitions.STR_CONVERSION_DICT = {"loop_": "noloop_"}
        self.assertEqual(utils.quote_value("loop_"), "noloop_")
        definitions.STR_CONVERSION_DICT = {None: "."}
        self.assertEqual(utils.quote_value("loop_"), "'loop_'")

    def test_quote_value_cache_clear_is_deprecated(self):
        """quote_value() had a cache to clear until 3.6.4. Code which clears it still runs, and is told to stop."""

        with self.assertWarns(DeprecationWarning) as warned:
            self.assertIsNone(utils.quote_value.cache_clear())
        # The warning names the line which made the call
        self.assertEqual(warned.filename, __file__)

    def test_quote_value_of_equal_values(self):
        """Values which are equal, but not written the same way, are each written their own way."""

        for values in ((decimal.Decimal('1.5'), decimal.Decimal('1.50')), (decimal.Decimal('1.50'), decimal.Decimal('1.5')),
                       (0.0, -0.0), (1, 1.0, True, decimal.Decimal(1), decimal.Decimal('1.00')),
                       (fractions.Fraction(1, 2), 0.5, decimal.Decimal('0.50'))):
            for value in values:
                self.assertEqual(utils.quote_value(value), str(value))

        # A loop writes them as quote_value() does
        test_loop = Loop.from_scratch('_Test')
        test_loop.add_tag(['a', 'b'])
        test_loop.add_data([[decimal.Decimal('1.5'), -0.0], [decimal.Decimal('1.50'), 0.0]])
        self.assertEqual(str(test_loop), "\n   loop_\n      _Test.a\n      _Test.b\n\n"
                                         "     1.5    -0.0   \n     1.50   0.0    \n\n   stop_\n")

    def test_quote_value_follows_the_conversion_dictionary(self):
        """A change to STR_CONVERSION_DICT takes effect at once. quote_value() returns what the dictionary has for
        a value, as a string - "None" if that is None - where a value which is None, or converted to None, is
        written as a null value in a loop or saveframe."""

        original = definitions.STR_CONVERSION_DICT
        test_loop = Loop.from_scratch('_Test')
        test_loop.add_tag(['a', 'b', 'c'])
        test_loop.add_data([[None, 'b', True]])
        try:
            self.assertEqual(utils.quote_value(True), "True")
            self.assertEqual(utils.quote_value('b'), "b")
            for conversions, quoted, expected in (
                    ({None: '.', True: 'yes'}, ['.', 'b', 'yes'], ['.', 'b', 'yes']),
                    ({}, ['None', 'b', 'True'], ['.', 'b', 'True']),
                    ({'b': None}, ['None', 'None', 'True'], ['.', '.', 'True']),
                    ({None: '?', 'b': None}, ['?', 'None', 'True'], ['?', '.', 'True']),
                    ({None: None}, ['None', 'b', 'True'], ['.', 'b', 'True']),
                    ({None: 'null value'}, ["'null value'", 'b', 'True'], ["'null value'", 'b', 'True'])):
                definitions.STR_CONVERSION_DICT = conversions
                self.assertEqual([utils.quote_value(value) for value in test_loop.data[0]], quoted)
                # Loops and saveframes write values the same way as each other
                self.assertEqual(str(test_loop).split('\n')[6].split(), ' '.join(expected).split())
                test_saveframe = Saveframe.from_scratch('test', '_Test')
                for tag, value in zip(test_loop.tags, test_loop.data[0]):
                    test_saveframe.add_tag(tag, value)
                self.assertEqual([line.split(None, 1)[1] for line in str(test_saveframe).split('\n')[1:4]], expected)
        finally:
            definitions.STR_CONVERSION_DICT = original

    def test_empty_string_error_suggests_a_null_value(self):
        """Writing an empty string raises an error which says how to have it written as a null value, and
        doing what it says has it treated as one everywhere."""

        test_saveframe = Saveframe.from_scratch('test', '_Entry')
        test_saveframe.add_tag('Sf_category', 'entry_information')
        test_saveframe.add_tag('NMR_STAR_version', '')
        test_loop = Loop.from_scratch('_Test')
        test_loop.add_tag(['a', 'b'])
        test_loop.data = [['1', ''], ['', None]]
        suggested = "pynmrstar.definitions.STR_CONVERSION_DICT[''] = '.'"
        for written in (test_saveframe, test_loop):
            with self.assertRaises(InvalidStateError) as raised:
                str(written)
            self.assertIn(suggested, str(raised.exception))
        test_saveframe.add_loop(test_loop)

        original = definitions.STR_CONVERSION_DICT
        try:
            definitions.STR_CONVERSION_DICT = {None: '.', '': '.'}
            self.assertEqual(test_saveframe.format(show_comments=False).split('\n')[2].split(),
                             ['_Entry.NMR_STAR_version', '.'])
            self.assertEqual([line.split() for line in str(test_loop).split('\n')[5:7]], [['1', '.'], ['.', '.']])
            self.assertEqual(utils.quote_value(''), '.')
            # It is a null value when compared, and not the text "None"
            other = Saveframe.from_scratch('test', '_Entry')
            other.add_tag('Sf_category', 'entry_information')
            other.add_tag('NMR_STAR_version', 'None')
            self.assertNotEqual(test_saveframe.compare(other), [])
            other['NMR_STAR_version'] = None
            other.add_loop(test_loop)
            self.assertEqual(test_saveframe.compare(other), [])
        finally:
            definitions.STR_CONVERSION_DICT = original

    def test__format_category(self):
        self.assertEqual(utils.format_category("test"), "_test")
        self.assertEqual(utils.format_category("_test"), "_test")
        self.assertEqual(utils.format_category("test.test"), "_test")

    def test__format_tag(self):
        self.assertEqual(utils.format_tag("test"), "test")
        self.assertEqual(utils.format_tag("_test.test"), "test")
        self.assertEqual(utils.format_tag("test.test"), "test")

    def test__InterpretFile(self):
        with open(sample_file_location, "r") as local_file:
            local_version = local_file.read()

        # Test reading file from local locations
        self.assertEqual(_interpret_file(sample_file_location).read(), local_version)
        with open(sample_file_location, "rb") as tmp:
            self.assertEqual(_interpret_file(tmp).read(), local_version)
        with open(os.path.join(our_path, "sample_files", "bmr15000_3.str.gz"), "rb") as tmp:
            self.assertEqual(_interpret_file(tmp).read(), local_version)

        # Test reading from http (ftp doesn't work on TravisCI)
        entry_url = 'https://bmrb.io/ftp/pub/bmrb/entry_directories/bmr15000/bmr15000_3.str'
        self.assertEqual(Entry.from_string(_interpret_file(entry_url).read()), database_entry)

        # Test reading from https locations
        raw_api_url = "https://api.bmrb.io/v2/entry/15000?format=rawnmrstar"
        self.assertEqual(Entry.from_string(_interpret_file(raw_api_url).read()), database_entry)

    def test_requests_imported_lazily(self):
        """Importing pynmrstar mustn't import requests, which takes longer than the rest of pynmrstar put
        together. Only fetching something from the network should."""

        child = (
            "import sys\n"
            "import pynmrstar\n"
            "pynmrstar.Entry.from_string('data_1 save_a _A.b 1 save_')\n"
            "print('requests' in sys.modules)\n"
        )
        package_parent = os.path.dirname(os.path.dirname(os.path.abspath(utils.__file__)))
        result = subprocess.run([sys.executable, '-c', child], cwd=package_parent,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), 'False')
