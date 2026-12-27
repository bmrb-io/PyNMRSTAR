import copy
import os
import random
import unittest
import unittest.mock
from io import StringIO

from pynmrstar import definitions, utils, Entry, Saveframe, Schema, Loop
from pynmrstar.exceptions import InvalidStateError, ParsingError

our_path = os.path.dirname(os.path.realpath(__file__))


def state(entry):
    """Everything about an entry's saveframes and loops which adding tags affects."""

    return [(sf.name, sf.category, sf.tag_prefix, [list(t) for t in sf.tags], dict(sf._lc_tags),
             [(lp.category, list(lp.tags), lp.data, dict(lp._lc_tags)) for lp in sf]) for sf in entry]


def rebuild(entry):
    """Build a copy of an entry through the public API, adding every tag with add_tag()."""

    new_entry = Entry.from_scratch(entry.entry_id)
    for sf in entry:
        new_sf = Saveframe.from_scratch(sf.name)
        new_sf.add_tags([(f"{sf.tag_prefix}.{name}", value) for name, value in sf.tags])
        for lp in sf:
            new_loop = Loop.from_scratch()
            new_loop.add_tag([f"{lp.category}.{tag}" for tag in lp.tags])
            if lp.data:
                new_loop.add_data(copy.deepcopy(lp.data))
            new_sf.add_loop(new_loop)
        new_entry.add_saveframe(new_sf)
    return new_entry


class TestParserFastPath(unittest.TestCase):
    """The parser adds tags which Loop.add_tag() and Saveframe.add_tag() would accept unchanged
    without calling them. These check that the result is exactly what those methods produce,
    and that everything else is still handled (and rejected) by them."""

    def assert_same_as_api(self, star):
        entry = Entry.from_string(star)
        self.assertEqual(state(entry), state(rebuild(entry)))
        return entry

    def test_sample_files(self):
        for name in ['bmr15000_3.str', 'bmr15000_3_denormalized.str', 'dos.str', 'nonewlines.str',
                     'edge_cases.str']:
            with open(os.path.join(our_path, 'sample_files', name), encoding='utf-8') as star_file:
                self.assert_same_as_api(star_file.read())

    def test_tags_split_by_loops(self):
        entry = self.assert_same_as_api("data_1 save_a _A.Sf_category cat _A.Sf_framecode a "
                                        "loop_ _L.x _L.Y 1 2 stop_ _A.after 3 loop_ _M.z 4 stop_ _A.last 5 save_")
        self.assertEqual(entry['a'].category, 'cat')
        self.assertEqual(entry['a']['_A.After'], ['3'])
        self.assertEqual(entry['a']['_L'].tag_index('y'), 1)

    def test_unusual_tags(self):
        # Each of these needs Python's handling of tags, for at least one tag
        self.assert_same_as_api("data_1 save_a _A.Sf_category cat _A.é 1 _A.b 2 loop_ _L.é _L.x 1 2 stop_ save_")
        # Loop.add_tag() strips this from the tag name, as Python considers it whitespace
        self.assert_same_as_api("data_1 save_a _A.Sf_category cat _A.b 1 loop_ _L.x\x1c 1 stop_ save_")
        self.assert_same_as_api("data_1 save_a _A.Sf_category cat _A.b 2 loop_ _L.x _l.Y 1 2 stop_ save_")
        self.assert_same_as_api("data_1 save_a _A.Sf_category cat _A.b 2 loop_ _L.x _L.y 1 2 stop_ "
                                "loop_ _M.x _M.Y 1 2 stop_ save_")

    def test_rejected_tags(self):
        for star in ["data_1 save_a _A.b 1 _A.B 2 save_",
                     "data_1 save_a _A.b 1 loop_ _L.x 1 stop_ _A.B 2 save_",
                     "data_1 save_a _A.b 1 _a.c 2 save_",
                     "data_1 save_a _A.b 1 _A.? 2 save_",
                     "data_1 save_a _A.b 1 _A. 2 save_",
                     "data_1 save_a _A.b 1 _A.c.d 2 save_",
                     # Not whitespace to the tokenizer, but it is to Python's str.split()
                     "data_1 save_a _A.b\x1c 1 save_",
                     "data_1 save_a _A.b 1 loop_ _L.x _L.X 1 2 stop_ save_",
                     "data_1 save_a _A.b 1 loop_ _L.x _M.y 1 2 stop_ save_",
                     "data_1 save_a _A.b 1 loop_ _L.x _L.? 1 2 stop_ save_"]:
            with self.subTest(star=star):
                self.assertRaises(ParsingError, Entry.from_string, star)

    def test_sf_framecode(self):
        self.assert_same_as_api("data_1 save_a _A.Sf_framecode a _A.b 1 save_")
        with self.assertRaises(ParsingError):
            Entry.from_string("data_1 save_a _A.Sf_framecode b _A.c 1 save_", raise_parse_warnings=True)

    def test_null_values_respected(self):
        star = "data_1 save_a _A.b 1 _A.N/A 2 loop_ _L.x 1 stop_ save_"
        Entry.from_string(star)
        definitions.NULL_VALUES.append('N/A')
        try:
            self.assertRaises(ParsingError, Entry.from_string, star)
            self.assertRaises(ParsingError, Entry.from_string, "data_1 save_a _A.b 1 loop_ _L.N/A 1 stop_ save_")
        finally:
            definitions.NULL_VALUES.remove('N/A')

    def test_duplicate_saveframe_names(self):
        with self.assertRaises(ParsingError):
            Entry.from_string("data_1 save_a _A.b 1 save_ save_b _B.b 1 save_ save_a _C.b 1 save_")

    def test_duplicate_loop_categories(self):
        with self.assertRaises(ParsingError):
            Entry.from_string("data_1 save_a _A.b 1 loop_ _L.x 1 stop_ loop_ _l.y 2 stop_ save_")

    def test_many_tags(self):
        # Enough tags that duplicates are looked for differently than among a few
        for count in (5, 127, 128, 129, 400):
            sf_tags = " ".join(f"_A.tag_{i} {i}" for i in range(count))
            loop_tags = " ".join(f"_L.tag_{i}" for i in range(count))
            values = " ".join(str(i) for i in range(count * 2))
            entry = self.assert_same_as_api(f"data_1 save_a {sf_tags} loop_ {loop_tags} {values} stop_ save_")
            self.assertEqual(len(entry['a'].tags), count)
            self.assertEqual(entry['a']['_L'].data, [[str(i) for i in range(count)],
                                                     [str(i) for i in range(count, count * 2)]])
            # The last tag is a duplicate of an earlier one, but for its case
            for duplicate in (0, count // 2, count - 1):
                with self.subTest(count=count, duplicate=duplicate):
                    self.assertRaises(ParsingError, Entry.from_string,
                                      f"data_1 save_a {sf_tags} _A.TAG_{duplicate} x save_")
                    self.assertRaises(ParsingError, Entry.from_string,
                                      f"data_1 save_a _A.b 1 loop_ {loop_tags} _L.TAG_{duplicate} {values} stop_ save_")

    def test_objects_are_those_from_scratch_creates(self):
        # The parser creates its saveframes and loops without calling __init__()
        self.assertEqual(vars(Saveframe._for_parser('name', 'the source')),
                         vars(Saveframe.from_scratch('name', source='the source')))
        self.assertEqual(vars(Loop._for_parser('the source')), vars(Loop.from_scratch(source='the source')))
        entry = Entry.from_string("data_1 save_a _A.b 1 loop_ _L.x 1 stop_ save_")
        self.assertEqual(list(vars(entry['a'])), list(vars(Saveframe.from_scratch('a'))))
        self.assertEqual(list(vars(entry['a']['_L'])), list(vars(Loop.from_scratch())))
        self.assertEqual(entry['a'].source, 'from_string()')
        self.assertEqual(entry['a']['_L'].source, 'from_string()')

    def test_values_of_every_length_at_every_position(self):
        # Ordinary values are found many bytes at a time, so move values of each kind and length
        #  across the boundaries they might be cut at, with every kind of whitespace between them
        values = [('x' * length, 'x' * length) for length in (1, 2, 7, 8, 9, 15, 16, 17, 31, 63, 64, 65, 130)]
        values += [(value, value) for value in ['.', '?', '$frame', '$', 'stop', 'stop_x', 'save', 'loop_x', 'data_x',
                                                'global', 's_', 'D', "a'b", 'a"b', 'a#b', 'a;b', 'é', 'aé',
                                                'né' * 20]]
        # What is written, and the value it is read as (None for a comment)
        values += [("'quoted value'", 'quoted value'), ('"double quoted"', 'double quoted'), ("'it's'", "it's"),
                   ("'#'", '#'), ("'_x'", '_x'), ("'loop_'", 'loop_'), ('"é é"', 'é é'),
                   ('\n;\nmultiline\nvalue\n;\n', 'multiline\nvalue\n'), ('\n;\n;\n', ''),
                   ('# comment\n', None),
                   ('\n;text on the first line\nand the next\n;\n', 'text on the first line\nand the next\n')]
        expected = [value for _, value in values if value is not None]

        separators = [' ', '\n', '\t', '\x0b', '  ', ' \n ', '\n\n\n']
        for padding in range(0, 70):
            for separator in separators[padding % 3::3]:
                text = (f"data_1 save_a _A.b 1 loop_ _L.v {' ' * padding}"
                        + (separator + ' ').join(written for written, _ in values) + f"{separator} stop_ save_")
                with self.subTest(padding=padding, separator=separator):
                    loop = Entry.from_string(text)['a']['_L']
                    self.assertEqual([row[0] for row in loop.data], expected)
                    # The line a token is on is still known when it is the one in error
                    lines = text[:text.index('stop_ save_')].count('\n') + 1
                    with self.assertRaises(ParsingError) as error:
                        Entry.from_string(text.replace('stop_ save_', 'loop_ stop_ save_'))
                    self.assertEqual(error.exception.line_number, lines)

    def test_values_under_embedded_star(self):
        """A value which is embedded STAR is not read as it is in the file, so its text is kept somewhere else.
        The value below it is compared with it, whatever kind of value that is."""

        embedded = "\n;\n\n   some text\n   ;\n   embedded value\n   ;\n;\n"
        text = "\nsome text\n;\nembedded value\n;"
        # Enough rows that the end of the data, which is read differently, is not near
        more = [[f"value_{number}", str(number)] for number in range(40)]
        after = "".join(f"{' '.join(row)}\n" for row in more)
        for below, value in [("x", "x"), ("fifteen_letters", "fifteen_letters"), ("sixteen__letters", "sixteen__letters"),
                             ("a_much_longer_plain_value", "a_much_longer_plain_value"),
                             ("'a quoted value of some length'", "a quoted value of some length"), (embedded, text)]:
            with self.subTest(below=below):
                loop = Loop.from_string(f"loop_ _L.a _L.b {embedded} 1\n{below} 2\n{below} 3\n{after} stop_")
                self.assertEqual(loop.data, [[text, '1'], [value, '2'], [value, '3']] + more)

        # As such a value is written when it is in a loop
        loop = Loop.from_scratch('_L')
        loop.add_tag(['a', 'b'])
        loop.add_data([["first\n;\nembedded\n;\n", '1'], ["a_much_longer_plain_value", '2']] + more)
        self.assertEqual(Loop.from_string(str(loop)).data[1:], loop.data[1:])


def loop_data(rows, tags):
    """The data parsed from a loop with the given lines, and its number of tags."""

    names = " ".join(f"_L.t{i}" for i in range(tags))
    return Entry.from_string(f"data_1\nsave_a\n_A.b 1\nloop_\n{names}\n" + "\n".join(rows) + "\nstop_\nsave_\n")[0][0].data


class TestAlignedLines(unittest.TestCase):
    """Lines of a loop which are as long as the one above are read by comparing the two. These check that
    this gives what reading each value does, which happens if the lines all differ in length."""

    def check(self, rows, tags):
        data = loop_data(rows, tags)
        self.assertEqual(data, loop_data([row + " " * (i + 1) for i, row in enumerate(rows)], tags))
        return data

    def test_values_change(self):
        self.assertEqual(self.check(["  1 HA   1.25 .", "  2 HA   1.25 .", "  3 HB2  1.5  ?", "  4 H    11.5 ?"], 4),
                         [["1", "HA", "1.25", "."], ["2", "HA", "1.25", "."], ["3", "HB2", "1.5", "?"],
                          ["4", "H", "11.5", "?"]])

    def test_quoted_values_change(self):
        self.assertEqual(self.check(["1 'a b' x", "2 'a b' x", "3 \"a'b\" x", "4 'a'b' x", "5 abcde x", "6 'a'   x"], 3),
                         [["1", "a b", "x"], ["2", "a b", "x"], ["3", "a'b", "x"], ["4", "a'b", "x"],
                          ["5", "abcde", "x"], ["6", "a", "x"]])

    def test_columns_move(self):
        # The number of values in a line, or where they start, can change without its length changing
        self.assertEqual(self.check(["aaa bbb ccc", "aaa bbb ccc", "aaa bbbbccc", "x", "aaabbbb ccc", "y"], 3)[2:],
                         [["aaa", "bbbbccc", "x"], ["aaabbbb", "ccc", "y"]])
        self.assertEqual(self.check(["aaa bbb", "aaa bbb", "aaabbbb", "c", " aa  bb", "aaa   b"], 2)[2:],
                         [["aaabbbb", "c"], ["aa", "bb"], ["aaa", "b"]])

    def test_right_aligned_values(self):
        # A value which is longer than the one above it can start before it does, or end after it
        rows = ["   9 H    1   4.681 .", "  10 H    1   4.681 .", "  11 C   13 174.633 .", " 100 CA  13  52.708 .",
                "1000 N   15 122.939 x", "   1 N   15 122.939 x", "   1 'N' 15 122.939 x", "  1 \"N N\" 5 122.939 x"]
        self.assertEqual(self.check(rows, 5), [row.split() for row in rows[:-2]] +
                         [["1", "N", "15", "122.939", "x"], ["1", "N N", "5", "122.939", "x"]])
        # A value can take the place of the spaces before it, after it, or both, and the reverse
        rows = ["  a   b  ", "  a   b  ", "aaa   b  ", "  aaa b  ", "  a bbb  ", "  a   bbb", "a       b", "aaa   bbb",
                "aaaa bbbb", " aa   bb "]
        self.assertEqual(self.check(rows, 2), [row.split() for row in rows])

    def test_random_layouts(self):
        """ Whatever changes from one line to the next - and when most values do, the lines are no longer
        compared, for a while. """

        rng = random.Random(0)
        values = ['1', '22', '333', '.', "'a b'", '"c"', 'x_', 'H', '4.681', '122.939', "a'b", '$a']
        for case in range(200):
            columns = rng.randint(1, 6)
            widths = [rng.randint(7, 9) for _ in range(columns)]
            right = [rng.random() < 0.5 for _ in range(columns)]
            change = rng.choice([0.05, 0.3, 1.0])
            row = [rng.choice(values) for _ in range(columns)]
            rows, expected = [], []
            for _ in range(rng.choice([2, 5, 80, 700])):
                if rng.random() < 0.01:
                    change = rng.choice([0.05, 0.3, 1.0])
                row = [rng.choice(values) if rng.random() < change else value for value in row]
                rows.append(" ".join(value.rjust(width) if is_right else value.ljust(width)
                                     for value, width, is_right in zip(row, widths, right)))
                expected.append([value[1:-1] if value[0] == value[-1] and value[0] in "'\"" else value for value in row])
            with self.subTest(case=case):
                self.assertEqual(self.check(rows, columns), expected)

    def test_value_changes_after_growing(self):
        # A value which ends later than the one above it did, and then changes where there used to be spaces
        #  after it - in a line which is a value short, so that the row continues on the next line
        self.assertEqual(self.check(["a   x y", "aaa x y", "aab   y", "z"], 3),
                         [["a", "x", "y"], ["aaa", "x", "y"], ["aab", "y", "z"]])
        self.assertEqual(self.check(["'a'   x y", "'a a' x y", "'a b'   y", "z"], 3),
                         [["a", "x", "y"], ["a a", "x", "y"], ["a b", "y", "z"]])
        # And one which ends earlier, where the next value then starts earlier
        self.assertEqual(self.check(["aaa x y", "a   x y", "a x   y", "a xx  y"], 3),
                         [["aaa", "x", "y"], ["a", "x", "y"], ["a", "x", "y"], ["a", "xx", "y"]])

    def test_several_values_move(self):
        # Two values which both start later than the ones above them, by more than the space between those,
        #  and then a line with another value where they were
        self.assertEqual(self.check(["a b c    ", "a b c    ", "a     b c", "a   x b c", "d e      "], 3),
                         [["a", "b", "c"], ["a", "b", "c"], ["a", "b", "c"], ["a", "x", "b"], ["c", "d", "e"]])
        # And two which both start earlier, and then a line with a value which ends where they were
        self.assertEqual(self.check(["a     b c", "a     b c", "a b c    ", "a b c   x", "d e      "], 3),
                         [["a", "b", "c"], ["a", "b", "c"], ["a", "b", "c"], ["a", "b", "c"], ["x", "d", "e"]])
        # Values which move apart from each other, and back
        rows = ["a  b  c  d", "a  b  c  d", "a b    c d", "ab      cd", "a  b  c  d", "a b      c", "d a      b"]
        self.assertEqual(self.check(rows, 4), [["a", "b", "c", "d"]] * 3 + [["ab", "cd", "a", "b"], ["c", "d", "a", "b"],
                                                                         ["c", "d", "a", "b"]])

    def test_values_appear_and_disappear(self):
        # Several rows on a line, more values than the line above, and a line with nothing on it
        self.assertEqual(self.check(["a    ", "b    ", "c  d ", "e    ", "     ", "f    "], 1),
                         [["a"], ["b"], ["c"], ["d"], ["e"], ["f"]])
        self.assertEqual(self.check(["1 2 3 4", "1 2 3 5", "6 2 3 5"], 2),
                         [["1", "2"], ["3", "4"], ["1", "2"], ["3", "5"], ["6", "2"], ["3", "5"]])

    def test_unusual_values_change(self):
        long_value = "x" * 20
        self.assertEqual(self.check([f"1 {long_value} a", f"2 {long_value} a", f"3 {long_value[:-1]}y a",
                                     f"4 {'z' * 15}      a", f"5 {'z' * 16}     a"], 3),
                         [["1", long_value, "a"], ["2", long_value, "a"], ["3", long_value[:-1] + "y", "a"],
                          ["4", "z" * 15, "a"], ["5", "z" * 16, "a"]])
        self.assertEqual(self.check(["a 1", "b 1", "\u00e9 1", "$x 1", "\x1c 1"], 2)[2:],
                         [["\u00e9", "1"], ["$x", "1"], ["\x1c", "1"]])
        for value in ["stop_", "'stop_'", "loop_", "data_", "_abcd", "_a.bc"]:
            with self.subTest(value=value):
                self.assertRaises(ParsingError, loop_data, [f"{'a' * len(value)} 1", f"{'b' * len(value)} 1", f"{value} 1"], 2)

    def test_comment(self):
        self.assertEqual(self.check(["aa 1", "ab 1", "ac#1", "2", "a #1", "3"], 2),
                         [["aa", "1"], ["ab", "1"], ["ac#1", "2"], ["a", "3"]])

    def test_error_lines(self):
        for rows, line in [(["a 1", "b 1", "_ 1"], 8), (["a 1", "b 1", "", "'c 1"], 9)]:
            with self.subTest(rows=rows):
                with self.assertRaises(ParsingError) as error:
                    loop_data(rows, 2)
                self.assertEqual(error.exception.line_number, line)
        # The end of the file is reported on the line of the last value
        with self.assertRaises(ParsingError) as error:
            Entry.from_string("data_1\nsave_a\n_A.b 1\nloop_\n_L.a\n1\n2\n3\n\n\n")
        self.assertEqual(error.exception.line_number, 8)


class TestFormatAtOnce(unittest.TestCase):
    """Entries and saveframes are formatted all at once, unless they have a saveframe or loop of a subclass."""

    def check(self, entry):
        class PlainLoop(Loop):
            pass

        class PlainSaveframe(Saveframe):
            pass

        individually = copy.deepcopy(entry)
        for saveframe in individually:
            saveframe.__class__ = PlainSaveframe
            for loop in saveframe:
                loop.__class__ = PlainLoop
        for skip_empty_loops in (True, False):
            for skip_empty_tags in (True, False):
                for show_comments in (True, False):
                    options = {'skip_empty_loops': skip_empty_loops, 'skip_empty_tags': skip_empty_tags,
                               'show_comments': show_comments}
                    with self.subTest(**options):
                        self.assertEqual(entry.format(**options), individually.format(**options))
                        for one, other in zip(entry, individually):
                            self.assertEqual(one.format(**options), other.format(**options))

    def test_sample_files(self):
        for name in ['bmr15000_3.str', 'bmr15000_3_denormalized.str', 'dos.str', 'edge_cases.str']:
            # edge_cases.str has values which can't be converted
            for convert_data_types in (False, name != 'edge_cases.str'):
                self.check(Entry.from_file(os.path.join(our_path, 'sample_files', name),
                                           convert_data_types=convert_data_types))

    def test_values(self):
        entry = Entry.from_string("data_1 save_a _A.b 1 loop_ _L.a _L.b _L.c 1 . x 2 . x stop_ loop_ _M.a 1 stop_ save_")
        self.check(entry)
        entry[0][0].data = [[1, None, "a b"], (1, None, "\u00e9"), [2.5, None, "multi\nline"], [True, None, "x"]]
        self.check(entry)
        entry[0][1].data = []
        self.check(entry)

    def test_loop_with_only_null_values(self):
        entry = Entry.from_string("data_1 save_a _A.b 1 loop_ _L.a _L.b . ? . . stop_ loop_ _M.a _M.b . 1 stop_ save_")
        entry[0][0].data.append([None, ''])
        without = copy.deepcopy(entry)
        del without[0]['_L']
        self.check(without)
        for options in ({}, {'skip_empty_loops': False}, {'skip_empty_loops': True}):
            with self.subTest(**options):
                self.assertEqual(entry[0][0].format(skip_empty_tags=True, **options), "")
                self.assertEqual(entry[0].format(skip_empty_tags=True, **options),
                                 without[0].format(skip_empty_tags=True, **options))
                self.assertEqual(entry.format(skip_empty_tags=True, **options),
                                 without.format(skip_empty_tags=True, **options))
        self.assertEqual(len(Entry.from_string(entry.format(skip_empty_tags=True), raise_parse_warnings=True)[0]), 1)
        # The null values are only skipped if asked for
        entry[0][0].data.pop()
        self.assertIn('_L.b', str(entry))
        # The loop is still an error if it isn't valid
        entry[0][0].data.append(['.'])
        for formatted in (entry, entry[0], entry[0][0]):
            self.assertRaises(IndexError, formatted.format, skip_empty_tags=True)
        entry[0][0].data.pop()
        entry[0][0]._category = None
        for formatted in (entry, entry[0], entry[0][0]):
            self.assertRaises(InvalidStateError, formatted.format, skip_empty_tags=True)

    def test_subclass_is_used(self):
        class MyLoop(Loop):
            def format(self, **_):
                return "my loop\n"

        entry = Entry.from_string("data_1 save_a _A.b 1 loop_ _L.a 1 stop_ save_")
        entry[0][0].__class__ = MyLoop
        self.assertIn("my loop", str(entry))
        self.assertIn("my loop", str(entry[0]))

    def test_replaced_methods_are_used(self):
        """ An entry is written by whatever format() and __str__() its saveframes and loops have. """

        text = "data_1 save_a _A.b 1 loop_ _L.a 1 stop_ save_"
        for cls, index in ((Loop, lambda entry: entry[0][0]), (Saveframe, lambda entry: entry[0])):
            for method in ('format', '__str__'):
                with self.subTest(cls=cls.__name__, method=method):
                    entry = Entry.from_string(text)
                    expected = str(entry)
                    # Replaced in the class
                    with unittest.mock.patch.object(cls, method, lambda *args, **kwargs: "replaced\n"):
                        self.assertIn("replaced", str(entry))
                        self.assertIn("replaced", entry.format(skip_empty_tags=True))
                        if cls is Loop:
                            self.assertIn("replaced", str(entry[0]))
                    self.assertEqual(str(entry), expected)
                    # Replaced in one object
                    setattr(index(entry), method, lambda *args, **kwargs: "replaced\n")
                    self.assertIn("replaced", str(entry))
                    if cls is Loop:
                        self.assertIn("replaced", str(entry[0]))
                    delattr(index(entry), method)
                    self.assertEqual(str(entry), expected)

    def test_values_are_converted_once(self):
        """ Each value is converted to a string once, and in the order of the file, however it is written. """

        class Counted:
            count = 0

            def __str__(self):
                Counted.count += 1
                return f"value_{Counted.count}"

        def build():
            entry = Entry.from_string("data_1 save_a _A.Sf_category a _A.b 1 loop_ _L.a _L.b 1 2 3 4 stop_ "
                                      "loop_ _M.a _M.b 1 . 2 . stop_ save_ save_b _B.Sf_category b _B.b 1 "
                                      "loop_ _N.a 1 2 stop_ save_")
            entry[0].tags[1][1] = Counted()
            entry[0][0].data[1][0] = Counted()
            entry[0][1].data[0][0] = Counted()
            entry[1].tags[1][1] = Counted()
            entry[1][0].data = [(Counted(),), (Counted(),)]
            return entry

        for options in ({}, {'skip_empty_tags': True}, {'skip_empty_loops': True, 'show_comments': False}):
            with self.subTest(**options):
                Counted.count = 0
                entry = build()
                at_once = entry.format(**options)
                self.assertEqual(Counted.count, 6)
                # Written a saveframe at a time, which is what happens when one is of a subclass
                Counted.count = 0
                entry = build()

                class MySaveframe(Saveframe):
                    pass
                entry[1].__class__ = MySaveframe
                self.assertEqual(entry.format(**options), at_once)
                self.assertEqual(Counted.count, 6)

    def test_errors(self):
        for data, message in [([["1", ""]], "empty strings"), ([["1"]], "must match the width")]:
            entry = Entry.from_string("data_1 save_a _A.b 1 loop_ _L.a _L.b 1 2 stop_ save_")
            entry[0][0].data = data
            for formatted in (entry, entry[0], entry[0][0]):
                with self.assertRaisesRegex(InvalidStateError, message):
                    str(formatted)


class TestConvertDataTypes(unittest.TestCase):
    """Each distinct value in a column is only converted once, unless that could be noticed."""

    def test_same_as_converting_each(self):
        class MySchema(Schema):
            pass

        with open(os.path.join(our_path, 'sample_files', 'bmr15000_3.str'), encoding='utf-8') as star_file:
            entry = Entry.from_string(star_file.read())
        for saveframe in entry:
            for loop in saveframe:
                results = []
                for schema in (utils.get_schema(), our_schema(MySchema)):
                    new_loop = Loop.from_scratch(loop.category)
                    new_loop.add_tag(list(loop.tags))
                    new_loop.add_data(copy.deepcopy(loop.data), convert_data_types=True, schema=schema)
                    results.append([[(type(value), value) for value in row] for row in new_loop.data])
                self.assertEqual(*results)

    def test_provided_schema_is_used(self):
        # In this schema these tags are integers, but they are strings in the default one
        schema = copy.copy(utils.get_schema())
        schema.schema = copy.deepcopy(schema.schema)
        for tag in ('_entry.title', '_entry_author.family_name'):
            schema.schema[tag]['Data Type'] = 'INTEGER'
        loop = "loop_ _Entry_author.Family_name 12 12 stop_"
        saveframe = f"save_a _Entry.Title 34 {loop} save_"
        entry = f"data_1 {saveframe}"

        def values(parsed):
            if isinstance(parsed, Loop):
                return parsed.data
            parsed = parsed[0] if isinstance(parsed, Entry) else parsed
            return parsed.get_tag('_Entry.Title') + parsed[0].data

        for cls, star, default, converted in [(Entry, entry, ['34', ['12'], ['12']], [34, [12], [12]]),
                                              (Saveframe, saveframe, ['34', ['12'], ['12']], [34, [12], [12]]),
                                              (Loop, loop, [['12'], ['12']], [[12], [12]])]:
            for source in ('string', 'file'):
                with self.subTest(cls=cls.__name__, source=source):
                    def parse(**kwargs):
                        if source == 'string':
                            return values(cls.from_string(star, **kwargs))
                        return values(cls.from_file(StringIO(star), **kwargs))

                    self.assertEqual(parse(convert_data_types=True, schema=schema), converted)
                    self.assertEqual(parse(convert_data_types=True), default)
                    # The schema is only used to convert data types
                    self.assertEqual(parse(schema=schema), default)

    def test_unknown_tag_warns_for_each_value(self):
        with self.assertLogs('pynmrstar', 'WARNING') as logs:
            loop = Loop.from_scratch('_Nothing')
            loop.add_tag('a')
            loop.add_data([['1'], ['2'], ['3']], convert_data_types=True)
        self.assertEqual(len(logs.output), 3)
        self.assertEqual(loop.data, [['1'], ['2'], ['3']])


def our_schema(schema_class):
    """The default schema, as an instance of a subclass of Schema."""

    schema = copy.copy(utils.get_schema())
    schema.__class__ = schema_class
    return schema


if __name__ == '__main__':
    unittest.main()
