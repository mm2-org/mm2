# -*- coding: utf-8 -*-
"""Archiving: Queue/ArchRunner, Archiver/{Archiver,HyperArch,pipermail,
HyperDatabase}, Handlers/Scrubber, bin/arch, bin/cleanarch and
cron/nightly_gzip.

Archive pages are files, not mail: they are read from
var/archives/{public,private}/<list>/ and compared with golden files under
tests/golden/archive/.

Determinism.  The archive period and the dates shown in the pages come from
the Date: header of each message when ARCHIVER_CLOBBER_DATE_POLICY is 0
(set through MMTEST_CLOBBER_DATE_POLICY; the default policy would replace
these old fixed dates with the arrival time), and pipermail formats them in
the local time zone, which is pinned with TZ=UTC.  The only "now" left in the
pages is the "Archived on:" line, and the byte size of the .txt file in the
top level index (the mbox copy of a message contains its arrival time);
``page_text`` masks both.  Everything else that is volatile is handled by
``normalize_html``.  The scrubbed attachment directory name is made of the
message date and a hash of the content, so it is stable.
"""
from __future__ import print_function

import gzip
import io
import os
import re
import tarfile
import time
import unittest

from email.header import Header

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_bytes, to_text
from mmtest.golden import assert_golden
from mmtest.mailflow import FIXED_MESSAGE_ID, HOST, MailFlowMixin
from mmtest.normalize import normalize_archive_html

A = 'a@example.com'
B = 'b@example.com'

# Bytes of the attachment of the fourth message.
ATTACHMENT = b'\x00\x01\x02\x03\x04\x05\x06\x07\x08\t'
ATTACHMENT_B64 = u'AAECAwQFBgcICQ=='



def page_text(data):
    """Normalised text of an archive page (bytes), see
    mmtest.normalize.normalize_archive_html and the module docstring."""
    return normalize_archive_html(to_text(data, 'utf-8', errors='replace'))



class ArchiveBase(MailFlowMixin, MailmanTestCase):
    def setUp(self):
        super(ArchiveBase, self).setUp()
        self.env['TZ'] = 'UTC'
        self.env['MMTEST_CLOBBER_DATE_POLICY'] = '0'

    # -- locations and files ----------------------------------------------

    def archive_dir(self, name='test', public=False):
        return os.path.join(env.VAR, 'archives',
                            'public' if public else 'private', name)

    def read(self, *parts, **kw):
        """Bytes of a file below the list's private archive directory."""
        path = os.path.join(self.archive_dir(kw.pop('name', 'test')), *parts)
        with io.open(path, 'rb') as f:
            return f.read()

    def page(self, *parts, **kw):
        return page_text(self.read(*parts, **kw))

    def tree(self, name='test', skip=()):
        """{relative path: bytes} of all files of the list's archive."""
        base = self.archive_dir(name)
        found = {}
        for dirpath, dirnames, filenames in os.walk(base):
            for fn in filenames:
                rel = os.path.relpath(os.path.join(dirpath, fn), base)
                if rel.split(os.sep)[0] in skip:
                    continue
                with io.open(os.path.join(dirpath, fn), 'rb') as f:
                    found[rel] = f.read()
        return found

    def periods(self, name='test'):
        """Names of the period directories of the archive, sorted."""
        base = self.archive_dir(name)
        return sorted(d for d in os.listdir(base)
                      if os.path.isdir(os.path.join(base, d)) and
                      d not in ('attachments', 'database'))

    # -- messages ---------------------------------------------------------

    def mail(self, n, subject, body=u'Body\n', sender=A, date=None,
             charset='us-ascii', reply_to=None, listname='test'):
        """A plain text message with Message-ID <mN@example.com> and the
        given Date (default: 5*n minutes after noon on 2024-01-01)."""
        headers = {'Message-ID': '<m%d@example.com>' % n}
        if date is None:
            date = 'Mon, 01 Jan 2024 12:%02d:00 +0000' % (n * 5)
        headers['Date'] = date
        if reply_to is not None:
            headers['In-Reply-To'] = '<m%d@example.com>' % reply_to
            headers['References'] = '<m%d@example.com>' % reply_to
        return self.make_message(sender=sender, to='%s@%s' % (listname, HOST),
                                 subject=subject, body=body, headers=headers,
                                 charset=charset)

    def attachment_mail(self, n, date=None, parts=None):
        """A multipart/mixed message with a text part and a binary
        attachment (or the given extra ``parts``)."""
        if parts is None:
            parts = [u'Content-Type: application/octet-stream; '
                     u'name="data.bin"\n'
                     u'Content-Disposition: attachment; '
                     u'filename="data.bin"\n'
                     u'Content-Transfer-Encoding: base64\n\n' +
                     ATTACHMENT_B64 + u'\n']
        ctype, body = self.multipart('mixed', [
            u'Content-Type: text/plain; charset=us-ascii\n\n'
            u'See the attachment.\n'] + parts)
        raw = self.raw(body, ctype=ctype, subject=u'With attachment',
                       sender=A)
        date = date or 'Mon, 01 Jan 2024 12:%02d:00 +0000' % (n * 5)
        raw = raw.replace(to_bytes(FIXED_MESSAGE_ID),
                          to_bytes('<m%d@example.com>' % n), 1)
        return raw.replace(b'Date: Mon, 01 Jan 2024 12:00:00 +0000',
                           b'Date: ' + to_bytes(date), 1)

    def make_list(self, name='test', **attrs):
        self.create_list(name, **attrs)
        self.subscribe(name, A, B)
        return name

    def post_all(self, raws, name='test'):
        """Post each message; every one must reach both members."""
        for raw in raws:
            msgs = self.flow(name, raw)
            got = sorted(r.lower() for m in msgs for r in m.rcpttos)
            self.assertEqual(got, [A, B])

    def corpus(self):
        jorg = Header(u'Jörg Müller', 'utf-8').encode() + ' <%s>' % B
        return [
            self.mail(1, u'First post', u'First body.\n'),
            self.mail(2, u'Re: First post', u'Second body.\n', sender=B,
                      reply_to=1),
            self.mail(3, u'Grüße aus München', u'Grüße aus München €\n',
                      sender=jorg, charset='utf-8'),
            self.attachment_mail(4),
        ]



class TestPublicArchive(ArchiveBase):
    def test_public_archive_pages(self):
        self.make_list(archive_private=0)
        self.post_all(self.corpus())
        base = self.archive_dir(public=True)
        # The public directory is a link to the private one.
        self.assertTrue(os.path.islink(base))
        self.assertEqual(os.path.realpath(base),
                         os.path.realpath(self.archive_dir()))
        self.assertEqual(self.periods(), ['2024-January'])
        for name, rel in [
                ('index', ('index.html',)),
                ('thread', ('2024-January', 'thread.html')),
                ('date', ('2024-January', 'date.html')),
                ('subject', ('2024-January', 'subject.html')),
                ('author', ('2024-January', 'author.html')),
                ('article_reply', ('2024-January', '000001.html')),
                ('article_non_ascii', ('2024-January', '000002.html')),
                ('article_attachment', ('2024-January', '000003.html'))]:
            with io.open(os.path.join(base, *rel), 'rb') as f:
                text = page_text(f.read())
            assert_golden(self, 'archive/public_' + name, text)
        # The period's index.html is the thread index.
        self.assertEqual(self.page('2024-January', 'index.html'),
                         self.page('2024-January', 'thread.html'))

    def test_article_numbers_follow_arrival_order(self):
        # Messages are numbered as they arrive, and date.html sorts them by
        # their Date: header, whatever the arrival order.
        self.make_list(archive_private=0)
        self.post_all([
            self.mail(1, u'Later', date='Mon, 01 Jan 2024 15:00:00 +0000'),
            self.mail(2, u'Earlier', date='Mon, 01 Jan 2024 09:00:00 +0000'),
        ])
        self.assertIn(u'Later', self.page('2024-January', '000000.html'))
        self.assertIn(u'Earlier', self.page('2024-January', '000001.html'))
        date = self.page('2024-January', 'date.html')
        self.assertLess(date.index(u'000001.html'), date.index(u'000000.html'))

    def test_archive_disabled(self):
        # With archive off nothing is archived (the mailing still works);
        # the positive control is the same list with archive on.
        self.make_list(archive=0)
        self.post_all([self.mail(1, u'Not kept')])
        # Only the empty index made with the list.
        self.assertEqual(os.listdir(self.archive_dir()), ['index.html'])
        self.assertFalse(os.path.exists(
            os.path.join(self.archive_dir() + '.mbox', 'test.mbox')))
        self.configure('test', archive=1)
        self.post_all([self.mail(2, u'Kept')])
        self.assertIn(u'Kept', self.page('2024-January', '000000.html'))

    def test_mbox_copy(self):
        self.make_list(archive_private=0)
        self.post_all(self.corpus())
        mbox = self.read('..', 'test.mbox', 'test.mbox')
        self.assertEqual(len(re.findall(br'^From ', mbox, re.M)), 4)
        self.assertEqual(sorted(re.findall(br'^Message-ID: (\S+)\s*$', mbox,
                                           re.M | re.I)),
                         [to_bytes('<m%d@example.com>' % n)
                          for n in (1, 2, 3, 4)])
        # The archiver adds the arrival time to every message.
        self.assertEqual(len(re.findall(br'^X-List-Received-Date: ', mbox,
                                        re.M)), 4)



class TestPrivateArchive(ArchiveBase):
    def test_private_archive_location(self):
        self.make_list(archive_private=1)
        self.post_all([self.mail(1, u'Secret')])
        self.assertIn(u'Secret', self.page('2024-January', '000000.html'))
        # Not linked into the public tree, which is where the web server
        # looks, and the directory above it is closed to others.
        self.assertFalse(os.path.lexists(self.archive_dir(public=True)))
        self.assertTrue(os.path.exists(self.archive_dir() + '.mbox'))
        # The list's own directory is group writable and world readable;
        # what keeps others out is the ``private`` directory above it.
        parent = os.path.dirname(self.archive_dir())
        self.assertEqual(os.stat(parent).st_mode & 0o007, 0o001)

    def test_switching_privacy_moves_the_link(self):
        # Positive control for the test above: the same list made public
        # gets its link, and private again loses it.
        self.make_list(archive_private=1)
        self.post_all([self.mail(1, u'Hello')])
        self.assertFalse(os.path.lexists(self.archive_dir(public=True)))
        self.configure('test', archive_private=0)
        self.post_all([self.mail(2, u'Again')])
        self.assertTrue(os.path.islink(self.archive_dir(public=True)))
        self.configure('test', archive_private=1)
        self.post_all([self.mail(3, u'Once more')])
        self.assertFalse(os.path.lexists(self.archive_dir(public=True)))



class TestVolumeFrequency(ArchiveBase):
    DATES = ['Mon, 01 Jan 2024 12:00:00 +0000',
             'Tue, 02 Jan 2024 12:00:00 +0000',
             'Thu, 01 Feb 2024 12:00:00 +0000',
             'Wed, 01 Jan 2025 12:00:00 +0000']

    def archive_with(self, frequency):
        self.make_list(archive_volume_frequency=frequency)
        self.post_all([self.mail(n + 1, u'Post %d' % (n + 1), date=d)
                       for n, d in enumerate(self.DATES)])

    def test_yearly(self):
        self.archive_with(0)
        self.assertEqual(self.periods(), ['2024', '2025'])
        self.assertEqual(self.read('2024', 'date.html').count(b'<LI><A HREF'),
                         3)
        self.assertEqual(self.read('2025', 'date.html').count(b'<LI><A HREF'),
                         1)

    def test_monthly(self):
        self.archive_with(1)
        self.assertEqual(self.periods(), [
            '2024-February', '2024-January', '2025-January'])
        self.assertEqual(
            self.read('2024-January', 'date.html').count(b'<LI><A HREF'), 2)

    def test_quarterly(self):
        self.archive_with(2)
        self.assertEqual(self.periods(), ['2024q1', '2025q1'])
        self.assertEqual(
            self.read('2024q1', 'date.html').count(b'<LI><A HREF'), 3)

    def test_weekly(self):
        self.archive_with(3)
        self.assertEqual(self.periods(), ['Week-of-Mon-20240101',
                                          'Week-of-Mon-20240129',
                                          'Week-of-Mon-20241230'])

    def test_daily(self):
        self.archive_with(4)
        self.assertEqual(self.periods(), [
            '20240101', '20240102', '20240201', '20250101'])
        assert_golden(self, 'archive/daily_index', self.page('index.html'))



class TestClobberDatePolicy(ArchiveBase):
    """ArchRunner replaces the Date: header with the arrival time as
    ARCHIVER_CLOBBER_DATE_POLICY says; the original is kept in
    X-Original-Date."""

    def arrival_periods(self, before, after):
        return sorted(set(time.strftime('%Y-%B', t)
                          for t in (before, after)))

    def post_with(self, policy, raw):
        self.env['MMTEST_CLOBBER_DATE_POLICY'] = str(policy)
        self.make_list()
        before = time.gmtime()
        self.post_all([raw])
        after = time.gmtime()
        return before, after

    def test_policy_0_keeps_the_date(self):
        self.post_with(0, self.mail(1, u'Old'))
        self.assertEqual(self.periods(), ['2024-January'])
        mbox = self.read('..', 'test.mbox', 'test.mbox')
        self.assertNotIn(b'X-Original-Date', mbox)

    def test_policy_1_always_uses_arrival_time(self):
        before, after = self.post_with(1, self.mail(1, u'Old'))
        self.assertIn(self.periods()[0],
                      self.arrival_periods(before, after))
        self.assertEqual(len(self.periods()), 1)
        mbox = self.read('..', 'test.mbox', 'test.mbox')
        self.assertIn(b'X-Original-Date: Mon, 01 Jan 2024 12:05:00 +0000',
                      mbox)

    def test_policy_2_replaces_a_date_far_from_now(self):
        before, after = self.post_with(2, self.mail(1, u'Old'))
        self.assertIn(self.periods()[0],
                      self.arrival_periods(before, after))
        mbox = self.read('..', 'test.mbox', 'test.mbox')
        self.assertIn(b'X-Original-Date: Mon, 01 Jan 2024', mbox)

    def test_policy_2_keeps_a_date_close_to_now(self):
        # Positive control for the test above: a date of two days ago is
        # kept.
        stamp = time.gmtime(time.time() - 2 * 86400)
        date = time.strftime('%a, %d %b %Y %H:%M:%S +0000', stamp)
        self.post_with(2, self.mail(1, u'Recent', date=date))
        self.assertIn(self.periods()[0], [time.strftime('%Y-%B', stamp)])
        self.assertNotIn(b'X-Original-Date',
                         self.read('..', 'test.mbox', 'test.mbox'))

    def test_missing_date_uses_arrival_time(self):
        raw = re.sub(br'^Date: .*\n', b'', self.mail(1, u'No date'),
                     flags=re.M)
        self.assertNotIn(b'Date:', raw)
        before, after = self.post_with(0, raw)
        self.assertIn(self.periods()[0],
                      self.arrival_periods(before, after))
        self.assertNotIn(b'X-Original-Date',
                         self.read('..', 'test.mbox', 'test.mbox'))



class TestScrubbedAttachments(ArchiveBase):
    HTML = b'<html><body><p>Hello <b>world</b></p></body></html>\n'

    def html_part(self):
        return (u'Content-Type: text/html; charset=us-ascii\n'
                u'Content-Disposition: attachment; filename="page.html"\n\n'
                + to_text(self.HTML))

    def attachments(self):
        """{relative path below attachments/: bytes}"""
        return dict((k[len('attachments' + os.sep):], v)
                    for k, v in self.tree().items()
                    if k.startswith('attachments' + os.sep))

    def test_scrubbed_attachment_files(self):
        self.make_list()
        self.post_all([self.attachment_mail(1)])
        files = self.attachments()
        # One directory per date and content hash, the original bytes in it.
        self.assertEqual(len(files), 1)
        (path, data), = files.items()
        self.assertTrue(re.match(r'^20240101/[0-9a-f]{8}/attachment\.bin$',
                                 path), path)
        self.assertEqual(data, ATTACHMENT)
        # The article says what was removed and links to the file.
        article = self.page('2024-January', '000000.html')
        self.assertIn(u'A non-text attachment was scrubbed...', article)
        self.assertIn(u'Name: data.bin', article)
        self.assertIn(u'Size: 10 bytes', article)
        self.assertIn(u'HREF="http://%s/pipermail/test/attachments/%s"' % (
            HOST, path), article)
        assert_golden(self, 'archive/attachment_article', article)

    def test_html_attachment_is_sanitized(self):
        self.make_list()
        self.post_all([self.attachment_mail(1, parts=[self.html_part()])])
        files = self.attachments()
        self.assertEqual(len(files), 1)
        (path, data), = files.items()
        self.assertTrue(re.match(r'^20240101/[0-9a-f]{8}/attachment\.html$',
                                 path), path)
        # ARCHIVE_HTML_SANITIZER=1 stores it as escaped text, not as HTML.
        self.assertEqual(
            data, b'<tt>\n&lt;html&gt;&lt;body&gt;&lt;p&gt;Hello&nbsp;'
                  b'&lt;b&gt;world&lt;/b&gt;&lt;/p&gt;&lt;/body&gt;'
                  b'&lt;/html&gt;<br>\n\n</tt>\n')
        article = self.page('2024-January', '000000.html')
        self.assertIn(u'An HTML attachment was scrubbed...', article)
        self.assertIn(u'attachments/' + path, article)
        assert_golden(self, 'archive/attachment_html_article', article)

    def test_same_attachment_twice_gets_two_directories(self):
        self.make_list()
        self.post_all([self.attachment_mail(1), self.attachment_mail(2)])
        files = self.attachments()
        self.assertEqual(len(files), 2)
        self.assertEqual(set(files.values()), set([ATTACHMENT]))
        self.assertEqual(len(set(p.split('/')[1] for p in files)), 2)



class TestObscureAddresses(ArchiveBase):
    """ARCHIVER_OBSCURES_EMAILADDRS (a site setting, see mm_cfg.py of the
    tests) hides ``@`` in the archive pages; the mbox keeps the mail as it
    arrived."""

    BODY = u'Write to a@example.com or to Other <other@example.org>.\n'

    def archived(self, obscure):
        self.env['MMTEST_ARCHIVER_OBSCURES_EMAILADDRS'] = str(obscure)
        self.make_list()
        self.post_all([self.mail(1, u'Addresses', self.BODY)])
        return (self.page('2024-January', '000000.html'),
                self.page('2024-January', 'author.html'))

    def test_obscured_by_default(self):
        article, author = self.archived(1)
        self.assertIn(u'<B>a at example.com</B>', article)
        self.assertIn(u'a at example.com', author)
        self.assertIn(u'other at example.org', article)
        for text in (article, author):
            self.assertNotIn(u'a@example.com', text)
        self.assertNotIn(u'other@example.org', article)
        assert_golden(self, 'archive/obscured_article', article)

    def test_not_obscured_when_switched_off(self):
        article, author = self.archived(0)
        self.assertIn(u'<B>a@example.com</B>', article)
        self.assertIn(u'a@example.com', author)
        self.assertIn(u'other@example.org', article)
        self.assertNotIn(u'a at example.com', article)
        assert_golden(self, 'archive/plain_article', article)

    def test_mbox_is_not_obscured(self):
        self.archived(1)
        mbox = self.read('..', 'test.mbox', 'test.mbox')
        self.assertIn(b'From: a@example.com', mbox)
        self.assertIn(b'other@example.org', mbox)



class TestRebuild(ArchiveBase):
    def snapshot(self, txt=False):
        """The archive without the pickled databases, whose bytes carry
        process specific details: html pages normalised, others as is.
        The period .txt files are left out unless ``txt`` (see
        test_bin_arch_rebuild)."""
        snap = {}
        for rel, data in self.tree(skip=('database',)).items():
            if rel == 'pipermail.pck' or (rel.endswith('.txt') and not txt):
                continue
            snap[rel] = page_text(data) if rel.endswith('.html') else data
        return snap

    def assert_only_blank_lines_differ(self, before, after,
                                       articles=(0, 1)):
        different = sorted(rel for rel in before if after[rel] != before[rel])
        self.assertEqual(different, ['2024-January/%06d.html' % n
                                     for n in articles])
        for rel in different:
            self.assertEqual(after[rel].replace(u'\n\n</PRE>', u'\n</PRE>'),
                             before[rel])

    def test_bin_arch_rebuild(self):
        self.make_list(archive_private=0)
        self.post_all(self.corpus())
        before = self.snapshot()
        txt_before = self.snapshot(txt=True)['2024-January.txt']
        self.assertIn('2024-January/000003.html', before)
        self.assertEqual(len([k for k in before if k.startswith(
            'attachments')]), 1)
        # Remove something and add something: the rebuild must put back
        # what was there and nothing else.
        os.remove(os.path.join(self.archive_dir(), '2024-January',
                               '000001.html'))
        with io.open(os.path.join(self.archive_dir(), 'stray.html'),
                     'wb') as f:
            f.write(b'stray')
        res = self.run_bin('arch', '--wipe', '-q', 'test')
        self.assert_ok(res)
        after = self.snapshot()
        self.assertEqual(sorted(after), sorted(before))
        # Pages and attachments are identical, but for the plain ASCII
        # articles, which come back with one more empty line after the body
        # (see KNOWN-BUGS, "bin/arch --wipe adds blank lines").
        self.assert_only_blank_lines_differ(before, after)
        # The text version has them too.
        txt_after = self.snapshot(txt=True)['2024-January.txt']
        self.assertEqual(txt_after.replace(b'\n\n\n', b'\n\n'), txt_before)
        self.assertNotEqual(txt_after, txt_before)
        # The public link survives.
        self.assertTrue(os.path.islink(self.archive_dir(public=True)))
        # The rebuilt archive still takes new mail in sequence.
        self.post_all([self.mail(5, u'After the rebuild')])
        self.assertIn(u'After the rebuild',
                      self.page('2024-January', '000004.html'))

    # See tests/KNOWN-BUGS, "bin/arch --wipe adds blank lines".
    @unittest.expectedFailure
    def test_rebuild_is_identical(self):
        self.make_list()
        self.post_all(self.corpus())
        before = self.snapshot(txt=True)
        self.assert_ok(self.run_bin('arch', '--wipe', '-q', 'test'))
        self.assertEqual(self.snapshot(txt=True), before)

    def test_bin_arch_wipe_with_scrubbed_attachments_in_list(self):
        # With scrub_nondigest the attachments directory is kept over the
        # wipe (it is not in the mbox).
        self.make_list(scrub_nondigest=1)
        self.post_all(self.corpus())
        before = self.snapshot()
        self.assert_ok(self.run_bin('arch', '--wipe', '-q', 'test'))
        after = self.snapshot()
        self.assertEqual(sorted(after), sorted(before))
        # The mbox of this list holds the scrubbed message, so the
        # attachment article gets the extra line too.
        self.assert_only_blank_lines_differ(before, after, [0, 1, 3])

    def test_bin_arch_without_wipe_numbers_the_messages_again(self):
        # Control for --wipe: without it the same messages are numbered
        # again on top of the old pages (the index still lists each once,
        # messages being keyed by Message-ID).
        self.make_list()
        self.post_all([self.mail(1, u'Once')])
        self.assertEqual(self.periods(), ['2024-January'])
        self.assert_ok(self.run_bin('arch', '-q', 'test'))
        self.assertEqual(
            self.read('2024-January', 'date.html').count(b'<LI><A HREF'), 1)
        self.assertTrue(os.path.exists(os.path.join(
            self.archive_dir(), '2024-January', '000001.html')))

    def test_bin_arch_rejects_unknown_list(self):
        res = self.run_bin('arch', 'nosuchlist')
        self.assertEqual(res.rc, 2)
        self.assertIn(u'No such list "nosuchlist"', res.err)

    def test_bin_arch_start_and_end_of_a_given_mbox(self):
        # --start and --end count the messages of the mbox from 0, and
        # --end is inclusive.  Without -q every archived message is
        # reported on stderr.
        self.make_list()
        self.post_all([self.mail(n, u'Message %d' % n)
                       for n in range(1, 6)])
        mbox = os.path.join(env.VAR, 'copy.mbox')
        with io.open(os.path.join(env.VAR, 'archives', 'private',
                                  'test.mbox', 'test.mbox'), 'rb') as f:
            data = f.read()
        with io.open(mbox, 'wb') as f:
            f.write(data)
        res = self.run_bin('arch', '--wipe', '--start=1', '-e', '2',
                           'test', mbox)
        self.assert_ok(res)
        self.assertEqual(re.findall(r'#\d+ \S+', res.err),
                         [u'#00001 <m2@example.com>',
                          u'#00002 <m3@example.com>'])
        page = self.page('2024-January', 'date.html')
        self.assertIn(u'Message 2', page)
        self.assertIn(u'Message 3', page)
        for n in (1, 4, 5):
            self.assertNotIn(u'Message %d' % n, page)

    def test_bin_arch_wipe_of_a_scrubbing_list_without_attachments(self):
        # scrub_nondigest, but no attachments directory to keep
        self.make_list(scrub_nondigest=1)
        self.post_all([self.mail(1, u'Plain')])
        self.assertFalse(os.path.exists(os.path.join(self.archive_dir(),
                                                     'attachments')))
        self.assert_ok(self.run_bin('arch', '--wipe', '-q', 'test'))
        self.assertEqual(self.periods(), ['2024-January'])

    def test_bin_arch_usage(self):
        res = self.run_bin('arch', '-h')
        self.assertEqual(res.rc, 0)
        self.assertIn(u'Rebuild a list\'s archive.', res.out)
        self.assertEqual(res.err, u'')
        self.create_list('test')
        for args, msg in [(['--bogus', 'test'], u'option --bogus not '
                           u'recognized'),
                          (['-s', 'x', 'test'], u'Usage:'),
                          (['--end=x', 'test'], u'Usage:'),
                          ([], u'listname is required'),
                          (['test', 'a', 'b'], u'Usage:')]:
            res = self.run_bin('arch', *args)
            self.assertEqual(res.rc, 1, args)
            self.assertIn(msg, res.err, args)
            self.assertEqual(res.out, u'', args)
        res = self.run_bin('arch', 'test', os.path.join(env.VAR, 'none'))
        self.assertEqual(res.rc, 3)
        self.assertIn(u'Cannot open mbox file %s: [Errno 2] No such file'
                      % os.path.join(env.VAR, 'none'), res.err)
        # the list and the archiver lock were released
        empty = os.path.join(env.VAR, 'empty.mbox')
        io.open(empty, 'wb').close()
        self.assert_ok(self.run_bin('arch', '-q', 'test', empty))



class TestCleanarch(MailmanTestCase):
    MBOX = (b'From a@example.com Mon Jan  1 12:00:00 2024\n'
            b'From: a@example.com\n'
            b'Subject: one\n'
            b'\n'
            b'Text.\n'
            b'From the desk of nobody in particular\n'
            b'From b@example.com Mon Jan  1 12:00:00 2024\n'
            b'not a header after a Unix-From line\n'
            b'\n'
            b'From b@example.com Tue Jan  2 12:00:00 2024\n'
            b'From: b@example.com\n'
            b'Subject: two\n'
            b'\n'
            b'Last.\n')

    EXPECTED = (b'From a@example.com Mon Jan  1 12:00:00 2024\n'
                b'From: a@example.com\n'
                b'Subject: one\n'
                b'\n'
                b'Text.\n'
                b'>From the desk of nobody in particular\n'
                b'>From b@example.com Mon Jan  1 12:00:00 2024\n'
                b'not a header after a Unix-From line\n'
                b'\n'
                b'From b@example.com Tue Jan  2 12:00:00 2024\n'
                b'From: b@example.com\n'
                b'Subject: two\n'
                b'\n'
                b'Last.\n')

    def test_cleanarch(self):
        res = self.run_bin('cleanarch', '-q', stdin=self.MBOX)
        self.assert_ok(res)
        self.assertEqual(res.out_bytes, self.EXPECTED)
        self.assertEqual(res.err, u'2 messages found\n')

    def test_cleanarch_reports_changed_lines(self):
        res = self.run_bin('cleanarch', stdin=self.MBOX)
        self.assert_ok(res)
        self.assertEqual(res.out_bytes, self.EXPECTED)
        self.assertEqual(res.err.splitlines(), [
            u'Unix-From line changed: 6',
            u'From the desk of nobody in particular',
            u'Unix-From line changed: 8',
            u'From b@example.com Mon Jan  1 12:00:00 2024',
            u'2 messages found'])

    def test_cleanarch_dry_run_prints_nothing(self):
        res = self.run_bin('cleanarch', '-n', '-q', stdin=self.MBOX)
        self.assert_ok(res)
        self.assertEqual(res.out_bytes, b'')

    def test_clean_mbox_is_unchanged(self):
        res = self.run_bin('cleanarch', '-q', stdin=self.EXPECTED)
        self.assert_ok(res)
        self.assertEqual(res.out_bytes, self.EXPECTED)



class TestArchfix(MailmanTestCase):
    """bin/rb-archfix and bin/b4b5-archfix rewrite article databases (here
    one that Mailman 2.1.3 wrote, whose articles carry html_body), keeping
    the original as .bak."""

    def database(self):
        path = os.path.join(env.SRC, 'tests', 'fixtures', 'upgrade',
                            '2.1.3.tar.gz')
        with tarfile.open(path, 'r:gz') as tar:
            data = tar.extractfile(
                'archives/private/priv/database/2004-March-article').read()
        dbdir = os.path.join(env.VAR, 'archives', 'private', 'priv',
                             'database')
        if not os.path.isdir(dbdir):
            os.makedirs(dbdir)
        db = os.path.join(dbdir, '2004-March-article')
        with io.open(db, 'wb') as f:
            f.write(data)
        return db, data

    def check(self, tool, html_body):
        # The articles name their list, which the tools open.
        self.create_list('priv')
        db, data = self.database()
        res = self.run_bin(tool, db)
        self.assert_ok(res)
        self.assertIn(u'processing: %s' % db, res.out)
        with io.open(db + '.bak', 'rb') as f:
            self.assertEqual(f.read(), data)
        with io.open(db, 'rb') as f:
            new = f.read()
        # Two articles, pickled again as Articles, each in a pickle of
        # its own, in the file the archiver writes.
        self.assertEqual(new[:2], b'\x80\x04')
        self.assertEqual(new.count(b'Mailman.Archiver.HyperArch'), 2)
        self.assertEqual(sorted(os.listdir(os.path.dirname(db))),
                         ['2004-March-article', '2004-March-article.bak'])
        self.assertEqual(data.count(b'html_body'), 2)
        self.assertEqual(new.count(b'html_body'), html_body)

    def test_rb_archfix_drops_html_body(self):
        self.check('rb-archfix', 0)

    def test_b4b5_archfix_keeps_the_articles(self):
        self.check('b4b5-archfix', 2)



class TestNightlyGzip(ArchiveBase):
    def txt(self):
        return os.path.join(self.archive_dir(), '2024-January.txt')

    def test_nightly_gzip(self):
        self.make_list()
        self.post_all(self.corpus())
        gz = self.txt() + '.gz'
        self.assertTrue(os.path.exists(self.txt()))
        self.assertFalse(os.path.exists(gz))
        self.assert_ok(self.run_cron('nightly_gzip'))
        self.assertTrue(os.path.exists(gz))
        f = gzip.open(gz, 'rb')
        try:
            unpacked = f.read()
        finally:
            f.close()
        with io.open(self.txt(), 'rb') as f:
            self.assertEqual(unpacked, f.read())
        self.assertEqual(unpacked.count(b'\nFrom ') +
                         unpacked.startswith(b'From '), 4)

    def test_only_newer_txt_files_are_compressed(self):
        self.make_list()
        self.post_all([self.mail(1, u'One')])
        gz = self.txt() + '.gz'
        self.assert_ok(self.run_cron('nightly_gzip'))
        now = time.time()
        # A .gz newer than its .txt is left alone ...
        with io.open(gz, 'wb') as f:
            f.write(b'marker')
        os.utime(self.txt(), (now - 100, now - 100))
        os.utime(gz, (now, now))
        self.assert_ok(self.run_cron('nightly_gzip'))
        with io.open(gz, 'rb') as f:
            self.assertEqual(f.read(), b'marker')
        # ... and one older than its .txt is replaced.
        os.utime(self.txt(), (now + 100, now + 100))
        self.assert_ok(self.run_cron('nightly_gzip'))
        f = gzip.open(gz, 'rb')
        try:
            unpacked = f.read()
        finally:
            f.close()
        with io.open(self.txt(), 'rb') as f:
            self.assertEqual(unpacked, f.read())

    def test_listnames_limit_the_work(self):
        self.make_list('one')
        self.make_list('two')
        self.post_all([self.mail(1, u'One', listname='one')], 'one')
        self.post_all([self.mail(2, u'Two', listname='two')], 'two')
        self.assert_ok(self.run_cron('nightly_gzip', 'one'))
        self.assertTrue(os.path.exists(os.path.join(
            self.archive_dir('one'), '2024-January.txt.gz')))
        self.assertFalse(os.path.exists(os.path.join(
            self.archive_dir('two'), '2024-January.txt.gz')))
