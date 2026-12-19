"""Mailman.Mailbox, the reader and writer of Unix mbox files.

Mailbox(fp) splits a binary file as Python 2's
mailbox.PortableUnixMailbox did: a message starts at every line that
starts with "From " (whatever follows), text before the first such line
is skipped, and a message runs up to the next such line or the end of
the file.  The expected ranges and envelope lines below are what Python
2.7's PortableUnixMailbox and the Mailman 2.1 Mailbox gave for the same
bytes, and the bytes AppendMessage() writes are those that Mailman 2.1
wrote, with the date of a generated envelope line masked.
"""
import codecs
import io
import os
import re
import sys
import tempfile
import types

from mmtest import env
from unit.base import UnitTestCase


F1 = b'From a@example.com Mon Jan  1 00:00:00 2001'
F2 = b'From b@example.com Tue Feb 13 12:34:56 2001'
H = b'Subject: s\nMessage-ID: <m@x>\n\nbody\n'

# name, mbox bytes, (start, end) of each message, envelope line of each
SPLIT_CASES = [
    ('empty', b'', [], []),
    ('no_from_line', b'just text\nand more\n', [], []),
    ('only_from', F1 + b'\n', [(0, 44)], [F1]),
    ('only_from_no_newline', F1, [(0, 43)], [F1]),
    ('bare_from', b'From \n', [(0, 6)], [b'From ']),
    ('one_message', F1 + b'\n' + H, [(0, 79)], [F1]),
    ('two_messages', F1 + b'\n' + H + b'\n' + F2 + b'\n' + H + b'\n',
     [(0, 80), (80, 160)], [F1, F2]),
    ('text_before_first',
     b'preamble\n\nFrom: not a separator\n' + F1 + b'\n' + H,
     [(32, 111)], [F1]),
    ('body_from_matching', F1 + b'\n' + H + b'\n' + F2 + b'\nmore\n',
     [(0, 80), (80, 129)], [F1, F2]),
    ('body_from_not_matching',
     F1 + b'\n' + H + b'\nFrom here on, it is a body line\nmore\n',
     [(0, 80), (80, 117)], [F1, b'From here on, it is a body line']),
    ('gt_from', F1 + b'\n' + H + b'>From here on\n>From ' + F2[5:] + b'\n',
     [(0, 138)], [F1]),
    ('no_blank_before', F1 + b'\n' + H + F2 + b'\n' + H,
     [(0, 79), (79, 158)], [F1, F2]),
    ('consecutive_from_lines', F1 + b'\n' + F2 + b'\n' + F1 + b'\n',
     [(0, 44), (44, 88), (88, 132)], [F1, F2, F1]),
    ('crlf', F1 + b'\r\n' + H.replace(b'\n', b'\r\n') + b'\r\n' + F2
     + b'\r\n' + H.replace(b'\n', b'\r\n'),
     [(0, 86), (86, 170)], [F1, F2]),
    ('cr_only', F1 + b'\r' + H.replace(b'\n', b'\r') + F2 + b'\r',
     [(0, 123)], [F1]),
    ('no_final_newline', F1 + b'\n' + H + b'\n' + F2 + b'\nlast line',
     [(0, 80), (80, 133)], [F1, F2]),
    ('eight_bit_from',
     b'From \xe9t\xe9@example.com Mon Jan  1 00:00:00 2001'
     b'\nSubject: \xe9\n\n\xe9t\xe9\n\nFrom \xff\xfe\n\xe9\n',
     [(0, 63), (63, 73)],
     [b'From \xe9t\xe9@example.com Mon Jan  1 00:00:00 2001',
      b'From \xff\xfe']),
    ('not_from', F1 + b'\n' + H + b'From:x\nfrom y\n From z\nFrom\tq\n'
     b'Fromage\nFROM a\n', [(0, 123)], [F1]),
    ('nul_bytes', F1 + b'\n' + H + b'\x00\nFrom \x00\n\x00',
     [(0, 81), (81, 89)], [F1, b'From \x00']),
    ('long_lines', F1 + b'\n' + H + b'x' * 100000 + b'\nFrom '
     + b'y' * 100000 + b'\n' + b'z' * 100000,
     [(0, 100080), (100080, 300086)], [F1, b'From ' + b'y' * 100000]),
]

WITH_UF = (b'From a@example.com Mon Jan  1 00:00:00 2001\n'
           b'From: a@example.com\nSubject: one\n\nhello\n')
NO_UF = b'From: b@example.com\nSubject: two\n\nno envelope\n'
BODY_FROM = (b'From c@example.com Tue Jan  2 00:00:00 2001\n'
             b'Subject: three\n\nFrom here on\n>From quoted\nFrom x\n')
NO_NL = (b'From d@example.com Wed Jan  3 00:00:00 2001\n'
         b'Subject: four\n\nno newline at the end')
EIGHT_BIT = (b'From \xe9@example.com Thu Jan  4 00:00:00 2001\n'
             b'Subject: \xe9t\xe9\nContent-Type: text/plain; '
             b'charset=iso-8859-1\n\n\xe9t\xe9 \xff\n')

# name, initial file bytes, messages appended, resulting file bytes (the
# date of a generated envelope line replaced by <DATE>)
APPEND_CASES = [
    ('empty_file', b'', [WITH_UF], WITH_UF + b'\n'),
    ('newline_file', b'x\n', [WITH_UF], b'x\n' + WITH_UF + b'\n'),
    ('no_newline_file', b'From z\nbody', [WITH_UF],
     b'From z\nbody\n' + WITH_UF + b'\n'),
    ('no_unixfrom', b'', [NO_UF], b'From nobody <DATE>\n' + NO_UF + b'\n'),
    ('body_from', b'', [BODY_FROM],
     b'From c@example.com Tue Jan  2 00:00:00 2001\nSubject: three\n\n'
     b'>From here on\n>From quoted\n>From x\n\n'),
    ('no_final_newline', b'', [NO_NL, WITH_UF],
     NO_NL + b'\n' + WITH_UF + b'\n'),
    ('eight_bit', b'', [EIGHT_BIT], EIGHT_BIT + b'\n'),
    ('sequence', b'', [WITH_UF, NO_UF, BODY_FROM, NO_NL, EIGHT_BIT],
     WITH_UF + b'\nFrom nobody <DATE>\n' + NO_UF + b'\n'
     b'From c@example.com Tue Jan  2 00:00:00 2001\nSubject: three\n\n'
     b'>From here on\n>From quoted\n>From x\n\n'
     + NO_NL + b'\n' + EIGHT_BIT + b'\n'),
]

# What time.ctime() gives, as in Python 2's "From nobody" line.
NOBODY_RE = re.compile(
    br'From nobody [A-Z][a-z]{2} [A-Z][a-z]{2} [ \d]\d \d\d:\d\d:\d\d '
    br'\d{4}\n')



class MailboxTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Mailbox
        from Mailman import Message
        from Mailman import mm_cfg
        self.Mailbox = Mailbox
        self.Message = Message
        self.mm_cfg = mm_cfg

    def raw_messages(self, data):
        # The bytes of each message and the file position after it.
        fp = io.BytesIO(data)
        mbox = self.Mailbox.Mailbox(fp)
        mbox.factory = lambda msgfp: (msgfp.read(), fp.tell())
        return list(mbox)



class SplitTest(MailboxTestCase):
    def test_split_as_python2(self):
        for name, data, ranges, unixfroms in SPLIT_CASES:
            with self.subTest(name):
                self.assertEqual(self.raw_messages(data),
                                 [(data[s:e], e) for s, e in ranges])

    def test_envelope_line_is_parsed(self):
        # The parser sees the From_ line, as in Python 2: it becomes the
        # message's envelope (Scrubber and pipermail read it), raw 8-bit
        # bytes kept as surrogate escapes.
        for name, data, ranges, unixfroms in SPLIT_CASES:
            with self.subTest(name):
                msgs = list(self.Mailbox.Mailbox(io.BytesIO(data)))
                for msg in msgs:
                    self.assertIsInstance(msg, self.Message.Message)
                self.assertEqual(
                    [msg.get_unixfrom().encode('ascii', 'surrogateescape')
                     for msg in msgs], unixfroms)

    def test_message_is_parsed_with_mailmans_policy(self):
        data = F1 + b'\nSubject: \xe9t\xe9\n\nbody \xff\n'
        msg = self.Mailbox.Mailbox(io.BytesIO(data)).next()
        self.assertEqual(msg['subject'], '\udce9t\udce9')
        self.assertEqual(msg.as_bytes(unixfrom=True), data)

    def test_next_returns_none_at_the_end(self):
        mbox = self.Mailbox.Mailbox(io.BytesIO(F1 + b'\n' + H))
        self.assertEqual(mbox.next()['subject'], 's')
        self.assertIsNone(mbox.next())
        self.assertIsNone(mbox.next())

    def test_builtin_next_and_iteration(self):
        data = F1 + b'\n' + H + F2 + b'\n' + H
        mbox = self.Mailbox.Mailbox(io.BytesIO(data))
        self.assertEqual(next(mbox).get_unixfrom(), F1.decode())
        self.assertEqual(next(mbox).get_unixfrom(), F2.decode())
        self.assertRaises(StopIteration, next, mbox)
        mbox = self.Mailbox.Mailbox(io.BytesIO(data))
        self.assertEqual([m.get_unixfrom() for m in mbox],
                         [F1.decode(), F2.decode()])

    def test_real_file(self):
        path = os.path.join(env.VAR, 'x.mbox')
        name, data, ranges, unixfroms = SPLIT_CASES[6]
        with open(path, 'wb') as fp:
            fp.write(data)
        with open(path, 'rb') as fp:
            self.assertEqual(
                [m.get_unixfrom() for m in self.Mailbox.Mailbox(fp)],
                [F1.decode(), F2.decode()])

    def test_unparseable_message_gives_empty_string(self):
        # A message the parser rejects is given as '', which does not end
        # the iteration.
        from email.errors import MessageParseError
        calls = []

        def parse(fp):
            calls.append(fp.read())
            if len(calls) == 1:
                raise MessageParseError('bad')
            return 'parsed'
        self.patch(self.Mailbox, 'message_from_binary_file', parse)
        data = F1 + b'\n' + H + F2 + b'\n' + H
        self.assertEqual(list(self.Mailbox.Mailbox(io.BytesIO(data))),
                         ['', 'parsed'])
        self.assertEqual(calls, [data[:79], data[79:]])

    def test_text_file_is_refused(self):
        self.assertRaises(TypeError, self.Mailbox.Mailbox, io.StringIO())
        path = os.path.join(env.VAR, 'x.mbox')
        with open(path, 'a+') as fp:
            with self.assertRaises(TypeError) as cm:
                self.Mailbox.Mailbox(fp)
            self.assertIn('binary', str(cm.exception))
            self.assertRaises(TypeError, self.Mailbox.ArchiverMailbox, fp,
                              None)

    def test_text_file_wrappers_are_refused(self):
        # Wrappers that are no io.TextIOBase but have an encoding.
        with tempfile.NamedTemporaryFile('w+', dir=env.VAR) as fp:
            with self.assertRaises(TypeError) as cm:
                self.Mailbox.Mailbox(fp)
            self.assertIn('binary', str(cm.exception))
        path = os.path.join(env.VAR, 'x.mbox')
        with codecs.open(path, 'w+', 'utf-8') as fp:
            self.assertRaises(TypeError, self.Mailbox.Mailbox, fp)

    def test_text_mode_is_refused(self):
        # An object with a mode without 'b' is taken for a text file.
        class FakeFile(io.BytesIO):
            mode = 'r'
        self.assertRaises(TypeError, self.Mailbox.Mailbox, FakeFile())

    def test_binary_files_are_accepted(self):
        path = os.path.join(env.VAR, 'x.mbox')
        with open(path, 'wb') as fp:
            fp.write(F1 + b'\n' + H)
        for mode in ('rb', 'rb+', 'ab+', 'a+b', 'r+b'):
            with open(path, mode) as fp:
                fp.seek(0)
                self.assertEqual(
                    [m['subject'] for m in self.Mailbox.Mailbox(fp)], ['s'],
                    mode)
        with open(path, 'wb', buffering=0) as fp:
            self.Mailbox.Mailbox(fp)
        with tempfile.NamedTemporaryFile('w+b', dir=env.VAR) as fp:
            self.Mailbox.Mailbox(fp)
        self.Mailbox.Mailbox(io.BytesIO())

    def test_line_ends_are_kept(self):
        # CRLF and lone CR reach the parser as they are in the file; the
        # flattened messages are Python 2's str(msg) for the same file.
        # Header lines are written with LF, as Python 2 wrote them.
        lone_cr = (b'From a@b Mon Jan  1 00:00:00 2001\r\nSubject: crlf'
                   b'\r\n\r\nline1\r\nx\rFrom y\r\n')
        cases = dict((name, data) for name, data, r, u in SPLIT_CASES)
        for name, data, expected in (
                ('crlf', cases['crlf'],
                 [F1 + b'\nSubject: s\nMessage-ID: <m@x>\n\nbody\r\n\r\n',
                  F2 + b'\nSubject: s\nMessage-ID: <m@x>\n\nbody\r\n']),
                ('cr_only', cases['cr_only'],
                 [F1 + b'\nSubject: s\nMessage-ID: <m@x>\n\nbody\r'
                  + F2 + b'\r']),
                ('lone_cr_body', lone_cr,
                 [b'From a@b Mon Jan  1 00:00:00 2001\nSubject: crlf\n\n'
                  b'line1\r\nx\rFrom y\r\n'])):
            with self.subTest(name):
                msgs = list(self.Mailbox.Mailbox(io.BytesIO(data)))
                self.assertEqual([m.as_bytes(unixfrom=True) for m in msgs],
                                 expected)
                self.assertEqual([bytes(m) for m in msgs], expected)
        # A body with CRLF and lone CR and LF headers comes back as it was.
        raw = F1 + b'\nSubject: s\n\nline1\r\nx\rFrom y\r\nz\n'
        msg = self.Mailbox.Mailbox(io.BytesIO(raw)).next()
        self.assertEqual(msg.as_bytes(unixfrom=True), raw)



class AppendMessageTest(MailboxTestCase):
    def append(self, fp, msgs):
        mbox = self.Mailbox.Mailbox(fp)
        for raw in msgs:
            mbox.AppendMessage(self.Message.message_from_bytes(raw))

    def mask(self, data):
        return NOBODY_RE.sub(b'From nobody <DATE>\n', data)

    def test_append_as_python2_to_a_file(self):
        path = os.path.join(env.VAR, 'x.mbox')
        for name, initial, msgs, expected in APPEND_CASES:
            with self.subTest(name):
                with open(path, 'wb') as fp:
                    fp.write(initial)
                with open(path, 'a+b') as fp:
                    self.append(fp, msgs)
                with open(path, 'rb') as fp:
                    self.assertEqual(self.mask(fp.read()), expected)

    def test_append_as_python2_to_bytesio(self):
        for name, initial, msgs, expected in APPEND_CASES:
            with self.subTest(name):
                fp = io.BytesIO(initial)
                self.append(fp, msgs)
                self.assertEqual(self.mask(fp.getvalue()), expected)

    def test_generated_envelope_line(self):
        fp = io.BytesIO()
        self.append(fp, [NO_UF])
        self.assertRegex(fp.getvalue().split(b'\n')[0] + b'\n',
                         b'^' + NOBODY_RE.pattern + b'$')

    def test_appended_messages_read_back(self):
        fp = io.BytesIO()
        self.append(fp, [WITH_UF, BODY_FROM, NO_NL, EIGHT_BIT])
        fp.seek(0)
        msgs = list(self.Mailbox.Mailbox(fp))
        self.assertEqual([m.get_unixfrom().encode('ascii', 'surrogateescape')
                          for m in msgs],
                         [raw.split(b'\n')[0]
                          for raw in (WITH_UF, BODY_FROM, NO_NL, EIGHT_BIT)])
        self.assertEqual(msgs[1].get_payload(),
                         '>From here on\n>From quoted\n>From x\n\n')

    def test_message_of_the_email_package(self):
        # Any email.message.Message is written through Mailman's Generator.
        import email
        fp = io.BytesIO()
        self.Mailbox.Mailbox(fp).AppendMessage(
            email.message_from_bytes(WITH_UF))
        self.assertEqual(fp.getvalue(), WITH_UF + b'\n')



class ArchiverMailboxTest(MailboxTestCase):
    def setUp(self):
        MailboxTestCase.setUp(self)
        self.scrubbed = []
        scrubber = types.ModuleType('mmtest_fake_scrubber')

        def process(mlist, msg):
            self.scrubbed.append((mlist, msg['subject']))
            msg['X-Scrubbed'] = 'yes'
            return msg
        scrubber.process = process
        sys.modules['mmtest_fake_scrubber'] = scrubber
        self.addCleanup(sys.modules.pop, 'mmtest_fake_scrubber', None)
        self.patch(self.mm_cfg, 'ARCHIVE_SCRUBBER', 'mmtest_fake_scrubber')

    def mbox(self, n=3):
        data = b''.join(F1 + b'\nSubject: %d\n\nbody\n' % i
                        for i in range(n))
        return self.Mailbox.ArchiverMailbox(io.BytesIO(data), 'MLIST')

    def test_messages_are_scrubbed(self):
        msgs = list(self.mbox())
        self.assertEqual([m['x-scrubbed'] for m in msgs], ['yes'] * 3)
        self.assertEqual(self.scrubbed,
                         [('MLIST', '0'), ('MLIST', '1'), ('MLIST', '2')])

    def test_no_scrubber(self):
        self.patch(self.mm_cfg, 'ARCHIVE_SCRUBBER', '')
        msgs = list(self.mbox())
        self.assertEqual([m['subject'] for m in msgs], ['0', '1', '2'])
        self.assertEqual([m['x-scrubbed'] for m in msgs], [None] * 3)

    def test_skipping(self):
        mbox = self.mbox()
        mbox.skipping(True)
        self.assertIsNone(mbox.next()['x-scrubbed'])
        mbox.skipping(False)
        self.assertEqual(mbox.next()['x-scrubbed'], 'yes')
        self.assertEqual(self.scrubbed, [('MLIST', '1')])

    def test_unparseable_message_is_not_scrubbed(self):
        from email.errors import MessageParseError

        def parse(fp):
            raise MessageParseError('bad')
        self.patch(self.Mailbox, 'message_from_binary_file', parse)
        self.assertEqual(list(self.mbox(2)), ['', ''])
        self.assertEqual(self.scrubbed, [])
