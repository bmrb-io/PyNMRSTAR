import collections
import decimal
import random
import unittest

from pynmrstar import definitions, Entry, Saveframe, Loop, utils


def quote(value):
    """A value as the formatters write it: converted as STR_CONVERSION_DICT asks, and written as a null
    value if it is then None. (utils.quote_value() is not used for this as it writes such a None as "None",
    and remembers what it returned for a value equal to this one, which may have been written differently:
    Decimal('1.5') and Decimal('1.50') are equal.)"""

    if value in definitions.STR_CONVERSION_DICT:
        value = definitions.STR_CONVERSION_DICT[value]
    return utils.pynmrstar_parser.quote_value("." if value is None else str(value))


def reference_loop(loop):
    """What a loop with tags and data is written as, worked out one value at a time."""

    quoted = [[quote(value) for value in row] for row in loop.data]
    # A multiline value is written on lines of its own, and has no part in its column's width.
    # The widths are in bytes of UTF-8.
    widths = [max([4] + [len(value.encode()) + 3 for value in column if '\n' not in value])
              for column in zip(*quoted)]
    result = "\n   loop_\n" + "".join(f"      {loop.category}.{tag}\n" for tag in loop.tags) + "\n"
    for row in quoted:
        result += "     "
        for value, width in zip(row, widths):
            if '\n' in value:
                result += f"\n;\n{value};\n"
            else:
                result += value + " " * (width - len(value.encode()))
        result += "\n"
    return result + "\n   stop_\n"


def reference_saveframe(saveframe):
    """What a saveframe is written as, without its comment."""

    # The widths are in bytes of UTF-8
    width = max([len(f"{saveframe.tag_prefix}.{name}".encode()) for name, _ in saveframe.tags] + [0])
    result = f"save_{saveframe.name}\n"
    for name, value in saveframe.tags:
        value = quote(value)
        tag = f"{saveframe.tag_prefix}.{name}"
        if '\n' in value:
            result += f"   {tag}\n;\n{value};\n"
        else:
            result += f"   {tag}{' ' * (width - len(tag.encode()) + 2)}{value}\n"
    return result + "".join(reference_loop(loop) for loop in saveframe.loops) + "\nsave_\n"


# Values which are written in each of the ways a value can be
VALUES = ['.', '?', '1', '12', '8.123', 'CA', 'H', 'ALA', 'GLY', 'SER', 'LEU', 'ASP', 'd', 's', 'l', 'g', 'data', 'stop',
          'save', 'loop', 'global', 'data_', 'DATA_x', 'save_', 'Loop_', 'stop_', 'global_', 'GLOBAL_y', 'datax', '_tag',
          '#hash', 'a#b', '$frame', 'a b', "it's", 'say "hi"', "a' b", 'a" b', "a' b\" c", "x'y\"z", "'", '"', ';semi',
          'a;b', 'multi\nline', 'ends with a newline\n', '\nstarts with one', 'a\n;b', '\n;\nx\n;\n', ' lead', 'trail ',
          'tab\there', 'a&b', 'a!b', '(a)', 'a\x7fb', 'a\x0bb', '\u00e9t\u00e9', 'a\u00a0b', '\u2028', '\U0001F600',
          'x' * 7, 'x' * 8, 'x' * 9, 'x' * 15, 'x' * 16, 'x' * 17, 'x' * 40, 'y' * 200, 'x' * 70 + '\nline two',
          'x' * 70 + '\n\u00e9', 'a' * 6 + ' ' + 'b' * 9, 'c' * 20 + "'"]

# Those which are read back as they were written: a value written on lines of its own is read with the
#  newline which ends it, and stop_ can not be read as a value at all
READ_AS_WRITTEN = [value for value in VALUES if '\n' not in quote(value) and value != 'stop_']


class WithStr:
    """A value which is written as the string it is given - once it has done something."""

    def __init__(self, text, action=None):
        self.text = text
        self.action = action

    def __str__(self):
        if self.action:
            action, self.action = self.action, None
            action()
        return self.text


class StrSubclass(str):
    pass


class TestFormatter(unittest.TestCase):

    def assertWrittenAsReference(self, loop):
        written = str(loop)
        self.assertEqual(written, reference_loop(loop))
        self.assertEqual(loop.format(), written)

    def make_loop(self, rows, columns=None):
        loop = Loop.from_scratch('_Test')
        for column in range(columns if columns is not None else len(rows[0])):
            loop.add_tag(f'tag_{column}')
        loop.data = rows
        return loop

    def test_values_are_written_as_quote_value_writes_them(self):
        """Every kind of value, in every position: alone, under a value like it, and under one unlike it."""

        for value in VALUES:
            with self.subTest(value=value):
                self.assertWrittenAsReference(self.make_loop([[value]]))
                self.assertWrittenAsReference(self.make_loop([[value, value], [value, value]]))
                for other in ('1', 'x' * 30, 'two words', 'multi\nline', '\u00e9'):
                    self.assertWrittenAsReference(self.make_loop([[value, other], [other, value], [value, other]]))

    def test_loops_of_many_shapes(self):
        """Loops in which values are the same string as the one above them, strings equal to it, shorter than
        it and longer than it - which the formatter treats differently - with enough columns to need more than
        one word of flags for a row."""

        rng = random.Random(0)
        for case in range(300):
            columns = rng.choice([1, 2, 3, 5, 8, 20, 63, 64, 65, 130])
            rows = rng.choice([1, 2, 3, 5, 30])
            pool = [VALUES, READ_AS_WRITTEN, VALUES[:16]][case % 3]
            current = [rng.choice(pool) for _ in range(columns)]
            data = []
            for _ in range(rows):
                for column in range(columns):
                    chance = rng.random()
                    if chance < 0.3:
                        current[column] = rng.choice(pool)
                    elif chance < 0.4:
                        # Equal to the value above, but not the same string
                        current[column] = ''.join(list(current[column]))
                data.append(list(current))
            with self.subTest(case=case):
                loop = self.make_loop(data)
                self.assertWrittenAsReference(loop)
                # What is written is read back as what it was written from
                if pool is not VALUES:
                    self.assertEqual(Loop.from_string(str(loop)).data, data)

    def test_parsed_entries_are_written_as_the_reference_writes_them(self):
        """Entries as the parser creates them, whose equal values are very often the same string."""

        rng = random.Random(1)
        for case in range(30):
            entry = Entry.from_scratch('test')
            for frame_number in range(rng.randrange(1, 4)):
                saveframe = Saveframe.from_scratch(f'frame_{frame_number}', '_Frame')
                saveframe.add_tag('Sf_category', f'category_{frame_number}')
                for tag_number in range(rng.randrange(0, 12)):
                    saveframe.add_tag(f'Tag_{tag_number}' + 'x' * rng.randrange(0, 20), rng.choice(READ_AS_WRITTEN))
                for loop_number in range(rng.randrange(0, 3)):
                    loop = Loop.from_scratch(f'_Loop_{loop_number}')
                    columns = rng.randrange(1, 9)
                    loop.add_tag([f'tag_{column}' for column in range(columns)])
                    pool = [rng.choice(READ_AS_WRITTEN) for _ in range(6)]
                    loop.data = [[rng.choice(pool) for _ in range(columns)] for _ in range(rng.randrange(1, 20))]
                    saveframe.add_loop(loop)
                entry.add_saveframe(saveframe)

            parsed = Entry.from_string(str(entry))
            with self.subTest(case=case):
                self.assertEqual(parsed, entry)
                for saveframe in parsed:
                    self.assertEqual(saveframe.format(show_comments=False), reference_saveframe(saveframe))
                self.assertEqual(str(parsed), str(entry))
                self.assertEqual(str(parsed), "data_test\n\n" +
                                 "\n".join(saveframe.format(show_comments=False) for saveframe in parsed))

    def test_values_which_are_not_strings(self):
        """Values are written as the strings they convert to, whether or not they are the same object as the
        one above, and whatever the rows are."""

        number = 1234567
        text = WithStr('same object')
        rows = [[1, 2.5, None, True, decimal.Decimal('1.50'), StrSubclass('sub class'), number, text, 'a'],
                [1, 2.5, None, False, decimal.Decimal('1.50'), StrSubclass('sub class'), number, text, 'a'],
                (10, 2.25, None, True, decimal.Decimal('1.5'), StrSubclass('subclass'), number, text, 'b'),
                [1, 2.5, 'None', 'True', '1.50', 'sub class', '1234567', 'same object', 'b']]
        for data in (rows, tuple(rows), [tuple(row) for row in rows], [collections.deque(row) for row in rows]):
            loop = self.make_loop(data, columns=9)
            written = str(loop)
            loop.data = [list(row) for row in rows]
            self.assertEqual(written, reference_loop(loop))

        # The conversions asked for are made, of strings too
        original = definitions.STR_CONVERSION_DICT
        try:
            for conversions in ({None: '.', True: 'yes', 'a': 'A', 2.5: 'two and a half'}, {}, {None: 'null', 'b': None}):
                definitions.STR_CONVERSION_DICT = conversions
                self.assertWrittenAsReference(self.make_loop([list(row) for row in rows]))
        finally:
            definitions.STR_CONVERSION_DICT = original

    def test_data_which_changes_as_it_is_written(self):
        """Converting a value to a string can run any code, which can change the loop being written."""

        # A row which loses a value can not be written
        data = [['a', 'b', 'c'], ['d', None, 'f']]
        data[1][1] = WithStr('e', data[1].pop)
        self.assertRaises(IndexError, str, self.make_loop(data, columns=3))

        # The values written are those the rows have when they are reached, and strings which are no longer
        #  in the loop - whose memory may be used for new ones - are not mistaken for those which replace them
        for replace_rows in (False, True):
            data = [[str(1000 + row), str(2000 + row // 2), str(3000)] for row in range(6)]

            def replace():
                for row in range(2, 6):
                    values = [str(5000 + row), str(6000 + row // 2), str(7000)]
                    if replace_rows:
                        data[row] = values
                    else:
                        data[row][:] = values

            expected = [list(row) for row in data[:2]] + [[str(5000 + row), str(6000 + row // 2), '7000']
                                                          for row in range(2, 6)]
            expected[1][1] = 'changed'
            data[1][1] = WithStr('changed', replace)
            self.assertEqual(str(self.make_loop(data)), reference_loop(self.make_loop(expected)))

        # Rows removed are not written, and rows added are not either
        data = [[str(row), 'x'] for row in range(5)]
        data[1][1] = WithStr('y', lambda: data.__delitem__(slice(3, None)))
        self.assertEqual(str(self.make_loop(data)), reference_loop(self.make_loop([['0', 'x'], ['1', 'y'], ['2', 'x']])))
        data = [[str(row), 'x'] for row in range(3)]
        data[1][1] = WithStr('y', lambda: data.append(['3', 'x']))
        self.assertEqual(str(self.make_loop(data)), reference_loop(self.make_loop([['0', 'x'], ['1', 'y'], ['2', 'x']])))

    def test_saveframe_tags(self):
        """Tags are written with their values in line, whatever the values are."""

        for case, values in enumerate([VALUES, VALUES[:10], [1, 2.5, None, True, StrSubclass('sub class')], []]):
            saveframe = Saveframe.from_scratch('frame', '_Frame')
            for number, value in enumerate(values):
                saveframe.add_tag(f'Tag_{number}' + 'x' * (number % 7), value)
            saveframe.add_loop(self.make_loop([[value] for value in VALUES[:20]]))
            with self.subTest(case=case):
                self.assertEqual(saveframe.format(show_comments=False), reference_saveframe(saveframe))

        # Names which are not ASCII are written too, and the values line up by the bytes of the names
        saveframe = Saveframe.from_scratch('fr\u00e9me', '_Fr\u00e9me')
        saveframe.add_tag('t\u00e9g', 'value')
        saveframe.add_tag('tag', 'valu\u00e9')
        self.assertEqual(saveframe.format(show_comments=False),
                         "save_fr\u00e9me\n   _Fr\u00e9me.t\u00e9g  value\n   _Fr\u00e9me.tag   valu\u00e9\n\nsave_\n")
