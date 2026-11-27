# -*- coding: utf-8 -*-
"""What the other tests of Handlers/Scrubber.py, ToDigest.py and Tagger.py
leave out: the scrubber's helpers (extension guessing, the attachment
directory when the Date: header is of no use, a public archive URL without
a trailing slash, a bogus charset in the first text part), the digest
volume frequencies, the digest's table of contents and plain text body in
unusual cases and the choice of digest recipients, and the tagger's scan
of the message body.

Times are fixed by replacing time.time; MessageTestCase runs in UTC.
"""
from __future__ import print_function

import mimetypes
import os
import time
import unittest

from unit.mailfix import (
    JOERG_LATIN1, JOERG_UTF8, MessageTestCase, mime_raw, multipart_raw)
from unit.test_scrubber_decorate import ScrubberTestCase, png_part, text_part

DAY = 24 * 3600



def at(stamp):
    """Noon UTC of the day that starts at the Unix time ``stamp``."""
    return stamp + DAY // 2


# Saturday, %W 50
DEC20_2025 = at(1766188800)
# Wednesday, %W 52
DEC31_2025 = at(1767139200)
# Thursday, %W 00
JAN01_2026 = at(1767225600)
# Saturday, %W 00
JAN03_2026 = at(1767398400)
# Monday, %W 01
JAN05_2026 = at(1767571200)
JAN15_2026 = at(1768435200)
FEB15_2026 = at(1771113600)
APR15_2026 = at(1776211200)
MAY15_2026 = at(1778803200)



class ScrubberHelpersTest(ScrubberTestCase):
    def test_guess_extension_trusts_a_known_extension(self):
        exts = mimetypes.guess_all_extensions('application/msword',
                                              strict=False)
        self.assertIn('.dot', exts)
        self.assertEqual('.dot', self.Scrubber.guess_extension(
            'application/msword', '.dot'))

    def test_guess_extension_takes_the_first_guess(self):
        # The special cases for application/octet-stream and text/plain
        # compare the method ctype.lower with a string and never apply:
        # the first of mimetypes' guesses is used, as Python 2.7's
        # mimetypes ordered them.  See KNOWN-BUGS: "Scrubber never prefers
        # .bin and .txt".
        for ctype, first in (('application/octet-stream', '.obj'),
                             ('text/plain', '.ksh')):
            self.assertEqual(first,
                             self.Scrubber.guess_extension(ctype, ''))

    @unittest.expectedFailure
    def test_guess_extension_prefers_bin_and_txt(self):
        # See KNOWN-BUGS: "Scrubber never prefers .bin and .txt".  The
        # guesses are fixed here: which extension mimetypes lists first
        # follows the string hashes, and with some seeds it is .bin and
        # .txt anyway.
        guesses = {'application/octet-stream': ['.obj', '.bin'],
                   'text/plain': ['.ksh', '.txt']}
        self.patch(self.Scrubber, 'guess_all_extensions',
                   lambda ctype, strict=True: guesses[ctype])
        self.assertEqual(('.bin', '.txt'), (
            self.Scrubber.guess_extension('application/octet-stream', ''),
            self.Scrubber.guess_extension('text/plain', '')))

    def test_guess_extension_of_an_unknown_type(self):
        # No guess at all gives the empty list (all and all[0]).
        self.assertEqual([], self.Scrubber.guess_extension(
            'application/x-mmtest-unknown', ''))

    def test_unknown_type_is_stored_as_bin(self):
        raw = multipart_raw([
            text_part(b'hi\n', b'us-ascii'),
            ([b'Content-Type: application/x-mmtest-unknown',
              b'Content-Disposition: attachment'], b'data\n')])
        self.scrub(raw)
        self.assertEqual(['attachment.bin'],
                         [os.path.basename(n) for n, c in self.stored()])

    def test_octet_stream_without_extension_gets_the_first_guess(self):
        raw = multipart_raw([
            text_part(b'hi\n', b'us-ascii'),
            ([b'Content-Type: application/octet-stream',
              b'Content-Disposition: attachment; filename="data"'],
             b'data\n')])
        self.scrub(raw)
        # Python 2.7's first guess.
        self.assertEqual(['attachment.obj'],
                         [os.path.basename(n) for n, c in self.stored()])

    def test_safe_strftime(self):
        self.assertEqual('20230115', self.Scrubber.safe_strftime(
            '%Y%m%d', time.gmtime(1673776800)))
        self.assertIsNone(self.Scrubber.safe_strftime('%Y%m%d', None))
        self.assertIsNone(self.Scrubber.safe_strftime('%Y%m%d', 'x'))

    def attachments_dir(self, raw, msgdata=None):
        msg = self.parse(raw)
        return self.Scrubber.calculate_attachments_dir(
            self.mlist, msg, msgdata or {}).split(os.sep)[1]

    def bad_date(self, unixfrom=b''):
        return unixfrom + multipart_raw([png_part()]).replace(
            b'Date: Sun, 15 Jan 2023 10:00:00 +0000', b'Date: garbage')

    def test_unparsable_date_falls_back_to_the_unix_from_line(self):
        raw = self.bad_date(b'From someone@example.com  Tue Nov 24 '
                            b'08:00:00 2026\n')
        self.assertEqual('20261124', self.attachments_dir(raw))

    def test_received_date_in_msgdata_is_no_use(self):
        # X-List-Received-Date is a header ArchRunner adds, not a msgdata
        # key; if it is in msgdata, strftime() refuses the string and the
        # Unix From line is used.
        raw = self.bad_date(b'From someone@example.com  Tue Nov 24 '
                            b'08:00:00 2026\n')
        self.assertEqual('20261124', self.attachments_dir(
            raw, {'X-List-Received-Date': 'Mon, 23 Nov 2026 08:00:00'}))

    def test_odd_unix_from_line_gives_zeros(self):
        raw = self.bad_date(b'From someone@example.com\n')
        self.assertEqual('00000000', self.attachments_dir(raw))

    def test_no_usable_date_and_no_unix_from_line(self):
        # Mail from the post script always has a Unix From line; without
        # one there is nothing left to try.
        with self.assertRaises(AttributeError):
            self.attachments_dir(self.bad_date())

    def test_date_before_1900(self):
        # Python 2's strftime() refuses years before 1900, so such a date
        # is no use either.
        raw = (b'From someone@example.com  Tue Nov 24 08:00:00 2026\n' +
               multipart_raw([png_part()]).replace(
                   b'Sun, 15 Jan 2023', b'Mon, 01 Jan 1800'))
        self.assertEqual('20261124', self.attachments_dir(raw))

    def test_public_archive_url_without_trailing_slash(self):
        self.patch(self.mm_cfg, 'PUBLIC_ARCHIVE_URL',
                   'http://%(hostname)s/arch/%(listname)s')
        self.mlist.archive_private = 0
        msg, res = self.scrub(multipart_raw([
            text_part(b'hi\n', b'us-ascii'), png_part()]))
        self.assertIn(b'URL: <http://localhost.localdomain/arch/u/'
                      b'attachments/20230115/',
                      msg.get_payload(decode=True))

    def test_bogus_charset_of_the_first_part(self):
        # The first text part's charset becomes the charset of the result;
        # when Python cannot encode into it, the other parts are encoded
        # into the list's charset with replacements, and the separator is
        # left as it is.
        msg, res = self.scrub(multipart_raw([
            text_part(b'abc\n', b'x-mmtest-bogus'),
            text_part(JOERG_LATIN1 + b'\n', b'iso-8859-1')]))
        self.assertEqual('x-mmtest-bogus', msg.get_content_charset())
        self.assertEqual(b'abc\n-------------- next part --------------\n'
                         b'J?rg\n', msg.get_payload(decode=True))

    def test_replace_payload_by_text_with_a_unicode_charset(self):
        msg = self.parse(mime_raw([], b'x\n'))
        self.Scrubber.replace_payload_by_text(msg, 'text\n', u'iso-8859-1')
        self.assertEqual('iso-8859-1', msg.get_content_charset())
        self.assertEqual(b'text\n', msg.get_payload(decode=True))



class DigestBase(MessageTestCase):
    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Handlers import ToDigest
        from Mailman.Queue.Switchboard import Switchboard
        self.ToDigest = ToDigest
        self.mlist = self.make_list()
        self.mlist.digestable = 1
        self.virgin = Switchboard(self.mm_cfg.VIRGINQUEUE_DIR)
        self.mbox = os.path.join(self.mlist.fullpath(), 'digest.mbox')

    def now(self, stamp):
        self.patch(time, 'time', lambda: stamp)

    def add(self, raw):
        """Append a message to the digest mbox, as ToDigest.process does
        (with the threshold out of reach)."""
        self.mlist.digest_size_threshhold = 0
        self.ToDigest.process(self.mlist, self.parse(raw), {})

    def send(self):
        """Send the digests of the mbox; return {'mime': (msg, data),
        'plain': (msg, data)} of what was queued."""
        with open(self.mbox, 'a+b') as fp:
            fp.seek(0)
            self.ToDigest.send_digests(self.mlist, fp)
        found = {}
        for filebase in self.virgin.files():
            msg, data = self.virgin.dequeue(filebase)
            kind = 'mime' if msg.is_multipart() else 'plain'
            found[kind] = (msg, data)
        return found



class DigestVolumeTest(DigestBase):
    def bumped(self, freq, last, now):
        """Whether send_digests() starts a new volume when the last digest
        went out at ``last`` and this one at ``now``."""
        self.mlist.digest_volume_frequency = freq
        self.mlist.digest_last_sent_at = last
        self.mlist.volume = 5
        self.mlist.next_digest_number = 7
        self.now(now)
        # An empty mbox: the volume logic runs, no digest is sent.
        self.assertEqual({}, self.send())
        self.assertEqual(now, self.mlist.digest_last_sent_at)
        bumped = (self.mlist.volume, self.mlist.next_digest_number)
        self.assertIn(bumped, [(5, 7), (6, 1)])
        return bumped == (6, 1)

    def test_first_digest_never_bumps(self):
        self.mlist.digest_last_sent_at = 0
        self.mlist.volume = 1
        self.now(JAN15_2026)
        self.send()
        self.assertEqual(1, self.mlist.volume)
        self.assertEqual(JAN15_2026, self.mlist.digest_last_sent_at)

    def test_yearly(self):
        self.assertTrue(self.bumped(0, DEC31_2025, JAN01_2026))
        self.assertFalse(self.bumped(0, JAN01_2026, MAY15_2026))

    def test_monthly(self):
        self.assertTrue(self.bumped(1, JAN15_2026, FEB15_2026))
        self.assertFalse(self.bumped(1, JAN01_2026, JAN15_2026))

    def test_quarterly(self):
        # The quarter is taken as month % 4.  See KNOWN-BUGS: "The
        # quarterly and weekly digest volumes start at the wrong time".
        self.assertTrue(self.bumped(2, JAN15_2026, FEB15_2026))
        self.assertTrue(self.bumped(2, APR15_2026, MAY15_2026))
        self.assertFalse(self.bumped(2, JAN15_2026, MAY15_2026))
        self.assertTrue(self.bumped(2, FEB15_2026, APR15_2026))

    @unittest.expectedFailure
    def test_quarterly_follows_the_quarters(self):
        # See KNOWN-BUGS: "The quarterly and weekly digest volumes start
        # at the wrong time".
        self.assertEqual([False, False, True], [
            self.bumped(2, JAN15_2026, FEB15_2026),
            self.bumped(2, APR15_2026, MAY15_2026),
            self.bumped(2, JAN15_2026, MAY15_2026)])

    def test_weekly(self):
        self.assertTrue(self.bumped(3, JAN01_2026, JAN05_2026))
        self.assertFalse(self.bumped(3, JAN03_2026, JAN03_2026 + 3600))
        # Across the new year the week number starts again, and the year
        # test is the wrong way round: two weeks apart, no new volume.
        self.assertFalse(self.bumped(3, DEC20_2025, JAN03_2026))
        self.assertFalse(self.bumped(3, DEC31_2025, JAN01_2026))

    @unittest.expectedFailure
    def test_weekly_across_the_new_year(self):
        # See KNOWN-BUGS: "The quarterly and weekly digest volumes start
        # at the wrong time".
        self.assertTrue(self.bumped(3, DEC20_2025, JAN03_2026))

    def test_daily(self):
        self.assertTrue(self.bumped(4, JAN01_2026, JAN03_2026))
        self.assertFalse(self.bumped(4, JAN03_2026, JAN03_2026 + 3600))



class DigestContentTest(DigestBase):
    def raw(self, subject=b'Hello', sender=b'Ann Author <ann@example.com>',
            body=b'Body\n', headers=()):
        lines = [b'From: ' + sender, b'To: u@localhost.localdomain',
                 b'Subject: ' + subject, b'Message-ID: <d@example.com>',
                 b'Date: Sun, 15 Jan 2023 10:00:00 +0000']
        lines.extend(headers)
        return b'\n'.join(lines) + b'\n\n' + body

    def plain(self):
        found = self.send()
        msg, data = found['plain']
        return msg.get_payload(decode=True)

    def toc(self, text):
        start = text.index(b"Today's Topics:")
        return text[start:text.index(b'-' * 70)]

    def test_long_subject_is_wrapped_in_the_topics(self):
        subject = b' '.join([b'word%02d' % i for i in range(20)])
        self.add(self.raw(subject=subject))
        toc = self.toc(self.plain())
        self.assertIn(b'\n   1. word00 word01', toc)
        # The continuation lines are indented by six.
        self.assertIn(b'\n      word', toc)
        self.assertIn(b'(Ann Author)', toc)

    def test_long_author_name_gets_a_line_of_its_own(self):
        subject = b'x' * 60
        self.add(self.raw(subject=subject,
                          sender=b'A Very Long Author Name <a@example.com>'))
        toc = self.toc(self.plain())
        self.assertIn(b'   1. ' + subject + b'\n      (A Very Long Author '
                      b'Name)\n', toc)

    def test_html_message_discarded_by_the_sanitizer(self):
        # With ARCHIVE_HTML_SANITIZER = 0 the scrubber discards an HTML
        # message; the plain digest says so instead of the body.
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER', 0)
        self.add(self.raw(body=b'<p>hi</p>\n', headers=[
            b'MIME-Version: 1.0', b'Content-Type: text/html']))
        self.assertIn(b'[Message discarded by content filter]\n',
                      self.plain())

    def test_empty_body(self):
        self.add(self.raw(body=b''))
        text = self.plain()
        self.assertIn(b'Message: 1\n', text)

    def test_unknown_charset_is_read_as_the_list_charset(self):
        self.add(self.raw(body=b'caf\xe9\n', headers=[
            b'MIME-Version: 1.0',
            b'Content-Type: text/plain; charset=x-mmtest-unknown']))
        self.assertIn(b'\ncaf?\n', self.plain())

    def test_other_charset_is_converted(self):
        self.add(self.raw(body=JOERG_LATIN1 + b'\n', headers=[
            b'MIME-Version: 1.0',
            b'Content-Type: text/plain; charset=iso-8859-1',
            b'Content-Transfer-Encoding: 8bit']))
        # The list speaks English (us-ascii): replaced.
        self.assertIn(b'\nJ?rg\n', self.plain())

    def test_body_without_final_newline(self):
        self.add(self.raw(body=b'no newline'))
        self.assertIn(b'\nno newline\n\n', self.plain())

    def test_recipients(self):
        # Digest members get the MIME digest unless they asked for plain
        # text; members with delivery disabled get nothing, and so does an
        # address left in one_last_digest that is no longer a member.
        from Mailman import MemberAdaptor
        mm_cfg = self.mm_cfg
        for addr in ('mime@example.com', 'plain@example.com',
                     'off@example.com'):
            self.mlist.addNewMember(addr, digest=1)
        self.mlist.setMemberOption('plain@example.com', mm_cfg.DisableMime,
                                   1)
        self.mlist.setDeliveryStatus('off@example.com',
                                     MemberAdaptor.BYUSER)
        self.mlist.one_last_digest['gone@example.com'] = 1
        self.add(self.raw())
        found = self.send()
        self.assertEqual(['mime@example.com'], found['mime'][1]['recips'])
        self.assertEqual(['plain@example.com'], found['plain'][1]['recips'])
        self.assertEqual({}, self.mlist.one_last_digest)
        self.assertEqual(2, self.mlist.next_digest_number)

    def test_failing_send_digests_is_logged(self):
        # When the size threshold is reached and send_digests() fails, the
        # error is logged and the mbox is kept for cron/senddigests.
        def fail(mlist, mboxfp):
            raise RuntimeError('boom')
        self.patch(self.ToDigest, 'send_digests', fail)
        self.mlist.digest_size_threshhold = 0.0001
        self.ToDigest.process(self.mlist, self.parse(self.raw()), {})
        log = self.error_log()
        self.assertIn('send_digests() failed: boom', log)
        self.assertIn('RuntimeError: boom', log)
        self.assertTrue(os.path.exists(self.mbox))



class TaggerBodyTest(MessageTestCase):
    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Handlers import Tagger
        self.Tagger = Tagger
        self.mlist = self.make_list()
        self.mlist.topics_enabled = 1
        self.mlist.topics = [('joerg', u'J\xf6rg', 'desc', False),
                             ('fruit', 'apple', 'desc', False)]
        self.mlist.topics_bodylines_limit = 5
        self.speak('de')

    def hits(self, raw):
        msgdata = {}
        self.Tagger.process(self.mlist, self.parse(raw), msgdata)
        return sorted(msgdata.get('topichits', []))

    def test_non_ascii_topic_names_are_written_in_the_list_charset(self):
        # As 2.1.39 wrote the names, byte strings in the list's charset.
        self.mlist.topics = [(u'Caf\xe9', 'apple', 'desc', False),
                             (u'J\xf6rg', 'apple', 'desc', False)]
        msg = self.parse(mime_raw([b'Keywords: apple'], b'body\n'))
        self.Tagger.process(self.mlist, msg, {})
        self.assertIn(u'\nX-Topics: Caf\xe9\n\tJ\xf6rg\n'.encode('utf-8'),
                      msg.as_bytes())

    def test_forgiving_parser_override_is_not_used(self):
        # _ForgivingParser._parseheaders() overrides a method that the
        # email package of Python 2.7 no longer calls: the stock header
        # parser reads the body lines, and stops at the first line that is
        # not a header just as the override would.
        def fail(*args):
            raise AssertionError('called')
        self.patch(self.Tagger._ForgivingParser, '_parseheaders', fail)
        raw = mime_raw([], b'Keywords: apple\nnot a header\n'
                           b'Subject: J\xc3\xb6rg\n')
        self.assertEqual(['fruit'], self.hits(raw))

    def test_encoded_keywords_match_in_the_header_not_in_the_body(self):
        # The Keywords: header is decoded into the list's charset before
        # matching; the same header in the body is matched as it is.
        self.mlist.preferred_language = 'en'
        self.patch(self.mm_cfg, 'LC_DESCRIPTIONS',
                   dict(self.mm_cfg.LC_DESCRIPTIONS))
        self.mm_cfg.LC_DESCRIPTIONS['en'] = ('English', 'utf-8', 'ltr')
        encoded = b'=?utf-8?q?J=C3=B6rg?='
        self.assertEqual(['joerg'], self.hits(mime_raw(
            [b'Keywords: ' + encoded], b'body\n')))
        self.assertEqual([], self.hits(mime_raw(
            [], b'Keywords: ' + encoded + b'\n')))
        self.assertEqual(['joerg'], self.hits(mime_raw(
            [], b'Keywords: ' + JOERG_UTF8 + b'\n')))



class ApproveTest(MessageTestCase):
    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Handlers import Approve
        from Mailman import Utils
        self.Approve = Approve
        self.mlist = self.make_list()
        self.mlist.mod_password = Utils.sha_new(b'secret').hexdigest()

    def test_body_without_the_approved_line_is_encoded_as_before(self):
        # The part loses its Approved: line and is encoded again, in
        # quoted-printable as Python 2.7 encoded it: whitespace at the
        # end of a line before a soft line break, not as =20.
        msg = self.parse(
            b'From: a@example.com\nSubject: s\nMIME-Version: 1.0\n'
            b'Content-Type: text/plain; charset=iso-8859-1; format=flowed\n'
            b'Content-Transfer-Encoding: 8bit\n\n'
            b'Approved: secret\nA line that ends in a space \n'
            b'Gr\xfc\xdfe\n' + b'x' * 80 + b' tail\n')
        msgdata = {}
        self.Approve.process(self.mlist, msg, msgdata)
        self.assertEqual(msgdata.get('approved'), 1)
        self.assertEqual(msg['content-transfer-encoding'],
                         'quoted-printable')
        self.assertEqual(msg['content-type'],
                         'text/plain; charset="iso-8859-1"; Format="flowed"')
        # What 2.1.39 gives on Python 2.7.
        self.assertEqual(msg.get_payload(),
                         'A line that ends in a space =\n\nGr=FC=DFe\n' +
                         'x' * 75 + '=\nxxxxx tail')



class FakeConnection:
    """Stands in for SMTPDirect.Connection: records what is sent and
    gives back the refused recipients it was told to."""

    def __init__(self, refused=None):
        self.sent = []
        self.refused = refused or {}

    def sendmail(self, envsender, recips, msgtext):
        self.sent.append((envsender, recips, msgtext))
        return self.refused



class SMTPDirectBulkTest(MessageTestCase):
    """What SMTPDirect.bulkdeliver() hands to smtplib, and what it makes
    of the responses."""

    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Handlers import SMTPDirect
        self.SMTPDirect = SMTPDirect

        class FakeList:
            include_sender_header = 1
            real_name = 'Test'
        self.mlist = FakeList()

    def deliver(self, raw, refused=None):
        msg = self.Message.message_from_bytes(raw)
        conn = FakeConnection(refused)
        failures = {}
        self.SMTPDirect.bulkdeliver(
            self.mlist, msg, {'recips': ['a@example.com']},
            'test-bounces@example.com', failures, conn)
        self.assertEqual(1, len(conn.sent))
        return conn.sent[0][2], failures

    def test_message_is_sent_as_bytes_with_crlf_line_ends(self):
        # Python 2's smtplib turned every line end of the text into CRLF;
        # Python 3's sends bytes as they are, so SMTPDirect does it.
        text, failures = self.deliver(
            b'From: a@example.com\nSubject: x\r\n\nline 1\nline 2\r'
            b'line 3\r\nJ\xf6rg\n')
        self.assertIsInstance(text, bytes)
        self.assertTrue(text.endswith(
            b'\r\n\r\nline 1\r\nline 2\r\nline 3\r\nJ\xf6rg\r\n'), text)
        self.assertNotIn(b'\n', text.replace(b'\r\n', b''))
        self.assertNotIn(b'\r', text.replace(b'\r\n', b''))
        self.assertIn(b'\r\nSender: "Test" <test-bounces@example.com>\r\n',
                      text)
        self.assertEqual({}, failures)

    def test_chunks_in_the_order_of_python_2(self):
        # The recipients are put in buckets by top-level domain, and the
        # buckets were taken in the order of their numbers.  (The result
        # was compared with 2.1.39 on Python 2.7.)
        self.assertEqual(
            [['c@x.de'], ['b@x.com'], ['a@x.org', 'e@x.net'], ['d@x.edu',
             'f@x.ca']],
            self.SMTPDirect.chunkify(['a@x.org', 'b@x.com', 'c@x.de',
                                      'd@x.edu', 'e@x.net', 'f@x.ca'], 2))

    def test_refused_responses_are_text(self):
        # smtplib gives the server's response as bytes; the failures (and
        # the logs made of them) have it as text, as on Python 2.
        text, failures = self.deliver(
            b'From: a@example.com\n\nbody\n',
            {'a@example.com': (550, b'5.1.1 No such user')})
        self.assertEqual({'a@example.com': (550, '5.1.1 No such user')},
                         failures)



class ModerationHelpersTest(MessageTestCase):
    """SpamDetect's decoded headers and AvoidDuplicates' Cc: addresses,
    as Python 2 made them."""

    def test_headers_are_decoded_as_python_2_did(self):
        # Python 2's decode_header() stripped the plain parts and joined
        # them to the encoded words without the whitespace between, and
        # SpamDetect decoded a part without a charset as ASCII with a
        # replacement character for each 8-bit byte.  (The values were
        # compared with 2.1.39 on Python 2.7.)
        from Mailman.Handlers.SpamDetect import getDecodedHeaders
        msg = self.Message.message_from_bytes(
            b'Subject: K\xe4\xe4se\n'
            b'X-Enc: =?iso-8859-1?q?K=E4se?= \xe4\n'
            b'X-Buy: Buy =?utf-8?q?V=C3=AFagra?= now\n'
            b'X-Re: Re: =?iso-8859-1?q?K=E4se?=\n'
            b'X-Two: =?utf-8?q?a?= =?utf-8?q?b?= c =?utf-8?q?d?=\n'
            b'\nbody\n')
        self.assertEqual(u'Subject: K\ufffd\ufffdse\n'
                         u'X-Enc: K\xe4se\ufffd\n'
                         u'X-Buy: BuyV\xefagranow\n'
                         u'X-Re: Re:K\xe4se\n'
                         u'X-Two: abcd\n',
                         getDecodedHeaders(msg))

    def test_cc_addresses_are_formatted_as_python_2_did(self):
        # Python 2's formataddr() escaped parentheses and brackets in a
        # quoted name and wrote a name that is not ASCII as it was.
        from Mailman.Handlers.AvoidDuplicates import formataddr
        self.assertEqual(u'"Doe \\(work\\)" <j@example.com>',
                         formataddr((u'Doe (work)', u'j@example.com')))
        self.assertEqual(u'J\udcf6rg <j@example.com>',
                         formataddr((u'J\udcf6rg', u'j@example.com')))
        self.assertEqual(u'j@example.com', formataddr((u'', u'j@example.com')))



class ReplybotTest(MessageTestCase):
    def test_x_mailer_is_the_catalog_bytes(self):
        # Python 2 put the translation of "The Mailman Replybot" into the
        # header as the bytes of the catalog, which the message was
        # written out with: those of its text in UTF-8 now.
        from Mailman.Handlers import Replybot
        self.mlist = self.make_list()
        self.speak('ja')
        self.mlist.autorespond_postings = 1
        self.mlist.autoresponse_postings_text = 'Thanks'
        self.mlist.autoresponse_graceperiod = 0
        sent = []
        self.patch(self.Message.UserNotification, 'send',
                   lambda msg, mlist, **kws: sent.append(msg))
        Replybot.process(self.mlist, self.parse(
            'From: a@example.com\nTo: u@example.com\n\nbody\n'), {})
        self.assertEqual(1, len(sent))
        mailer = u'Mailman 自動応答システム'
        self.assertIn(b'\nX-Mailer: ' + mailer.encode('utf-8') + b'\n',
                      sent[0].as_bytes())
