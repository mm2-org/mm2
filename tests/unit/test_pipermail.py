# -*- coding: utf-8 -*-
"""Mailman.Archiver.pipermail and Mailman.Archiver.HyperArch.

Articles are built from messages parsed from raw bytes; whole archives
are made by feeding an mbox that the test writes to HyperArchive's
processUnixMailbox() and reading back the generated pages.  Authors and
subjects come in UTF-8, ISO-8859-1, EUC-JP and ISO-2022-JP, in lists of
English, German and Japanese, so the pages are in us-ascii (with numeric
character references), ISO-8859-1 and EUC-JP.  The volatile values of a
page (the time it was written, the size of the downloadable text) are
masked with mmtest.normalize before whole pages are compared.
"""
from __future__ import print_function

import os
import re
import time
import unittest

from mmtest.compat import text_type
from mmtest.normalize import normalize_archive_html
from unit.mailfix import (
    JOERG_LATIN1, JOERG_TEXT, JOERG_UTF8, KONN_EUCJP, KONN_JIS, KONN_TEXT,
    PNG_B64, MessageTestCase, mime_raw, multipart_raw)

# =?utf-8?b?SsO2cmcgTcO8bGxlcg==?= is "Joerg Mueller" with umlauts.
JOERG_MUELLER_B64 = b'=?utf-8?b?SsO2cmcgTcO8bGxlcg==?='
GRUESSE_Q = b'=?iso-8859-1?q?Gr=FC=DFe?='
KONN_JIS_WORD = b'=?iso-2022-jp?b?GyRCJDMkcxsoQg==?='
ENTRY = re.compile(r'<LI><A HREF="([^"]*)">(.*?)\n</A><A NAME="\d+">&nbsp;'
                   r'</A>\n<I>(.*?)\n</I>', re.S)
# The same for the bytes of a page.
ENTRY_BYTES = re.compile(ENTRY.pattern.encode('ascii'), re.S)



def post(sender, subject, body=b'body\n', msgid=None, date=None,
         ctype=b'text/plain; charset=us-ascii', cte=b'7bit', extra=()):
    """Return one mbox message of byte strings."""
    headers = [b'From: ' + sender, b'Subject: ' + subject]
    if msgid:
        headers.append(b'Message-ID: ' + msgid)
    if date:
        headers.append(b'Date: ' + date)
    headers.extend(extra)
    headers.append(b'MIME-Version: 1.0')
    headers.append(b'Content-Type: ' + ctype)
    headers.append(b'Content-Transfer-Encoding: ' + cte)
    return (b'From sender@example.com Sun Jan 15 10:00:00 2023\n' +
            b'\n'.join(headers) + b'\n\n' + body + b'\n')



def day(n, hour=10):
    return b'Sun, %d Jan 2023 %02d:00:00 +0000' % (n, hour)



class ArchiveTestCase(MessageTestCase):
    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Archiver import HyperArch, pipermail
        self.HyperArch = HyperArch
        self.pipermail = pipermail
        # Unpickled articles open their list through a cache of the lists
        # still in use; one an earlier test left would be out of date.
        HyperArch.Article._listcache.clear()
        # A loaded instance, so that the archive finds its list's files.
        self.mlist = self.reopen_list(self.make_list())

    def archive(self, messages, lang='en', **attrs):
        """Archive the raw messages and return the HyperArchive."""
        from io import BytesIO as StringIO
        self.speak(lang)
        for name, value in attrs.items():
            setattr(self.mlist, name, value)
        archive = self.HyperArch.HyperArchive(self.mlist)
        archive.processUnixMailbox(StringIO(b''.join(messages)))
        archive.close()
        return archive

    def read(self, *path):
        with open(os.path.join(self.mlist.archive_dir(), *path), 'rb') as fp:
            return fp.read()

    def entries(self, page):
        """The (file, subject, author) of every index entry of a page."""
        if isinstance(page, bytes):
            return ENTRY_BYTES.findall(page)
        return ENTRY.findall(page)

    def article(self, raw, lang='en', **attrs):
        """A HyperArch.Article of a raw message (without the From_ line)."""
        self.speak(lang)
        for name, value in attrs.items():
            setattr(self.mlist, name, value)
        return self.HyperArch.Article(self.parse(raw), 3, lang=lang,
                                      mlist=self.mlist)



class ArticleDateTest(ArchiveTestCase):
    def date_of(self, date, extra=b''):
        raw = b'From: a@example.com\nSubject: s\n%s%s\nbody\n' % (
            b'Date: %s\n' % date if date else b'', extra)
        return self.article(raw)._last_article_time

    def test_a_date_without_a_zone_is_local_time(self):
        # As Python 2 read it: time.mktime(), a float, which the article
        # pickle keeps as _last_article_time.
        local = time.mktime((2023, 1, 15, 10, 0, 0, 0, 1, -1))
        for date in (b'Sun, 15 Jan 2023 10:00:00',
                     b'Sun, 15 Jan 2023 10:00:00 XYZ'):
            when = self.date_of(date)
            self.assertIs(type(when), float, date)
            self.assertEqual(when, local)

    def test_a_date_with_a_zone_is_an_int(self):
        for date in (b'Sun, 15 Jan 2023 10:00:00 +0000',
                     b'Sun, 15 Jan 2023 10:00:00 -0000',
                     b'Sun, 15 Jan 2023 11:00:00 +0100',
                     b'Sun, 15 Jan 2023 10:00:00 GMT'):
            when = self.date_of(date)
            self.assertIs(type(when), int, date)
            self.assertEqual(when, 1673776800)



class HelpersTest(ArchiveTestCase):
    def test_strip_separators(self):
        strip = self.pipermail.strip_separators
        self.assertEqual(strip('<a@b>'), 'a@b')
        self.assertEqual(strip('"a@b"'), 'a@b')
        self.assertEqual(strip('(a@b)'), 'a@b')
        self.assertEqual(strip('[a@b]'), 'a@b')
        self.assertEqual(strip('a@b'), 'a@b')
        self.assertEqual(strip(''), '')
        self.assertEqual(strip(None), '')

    def test_fix_author_is_last_comma_first(self):
        fix = self.pipermail.fixAuthor
        self.assertEqual(fix('Joe Smith'), 'Smith, Joe')
        self.assertEqual(fix('Smith, Joe'), 'Smith, Joe')
        self.assertEqual(fix('Joe'), 'Joe')
        # Small name parts follow the last word.
        self.assertEqual(fix('Ludwig van Beethoven'), 'Beethoven van, Ludwig')
        self.assertEqual(fix('LUDWIG VAN BEETHOVEN'), 'BEETHOVEN VAN, LUDWIG')
        self.assertEqual(fix('Joe  Q.  Smith'), 'Smith, Joe Q.')

    def test_fix_author_with_non_ascii_names(self):
        fix = self.pipermail.fixAuthor
        # A name of raw bytes, as surrogate escapes.
        raw = JOERG_UTF8.decode('ascii', 'surrogateescape')
        self.assertEqual(fix(raw + u' M\udcc3\udcbcller'),
                         u'M\udcc3\udcbcller, ' + raw)
        self.assertEqual(fix(JOERG_TEXT + u' M\xfcller'),
                         u'M\xfcller, ' + JOERG_TEXT)
        self.assertEqual(fix(KONN_TEXT + u' ' + KONN_TEXT),
                         KONN_TEXT + u', ' + KONN_TEXT)

    def test_html_quote_and_url_quote(self):
        self.assertEqual(self.HyperArch.url_quote('a b/c&d'), 'a%20b/c%26d')
        self.assertEqual(self.HyperArch.url_quote(b'Re: Gr\xfc\xdfe'),
                         'Re%3A%20Gr%FC%DFe')
        self.assertEqual(self.HyperArch.html_quote('<a href="x">&'),
                         '&lt;a href=&quot;x&quot;&gt;&amp;')

    def test_url_quote_of_undecodable_header_bytes(self):
        # The subject and Message-ID come from the raw headers; bytes
        # that are not ASCII are kept as surrogate escapes and quoted as
        # the bytes they stand for, as Python 2 quoted the raw bytes.
        quote = self.HyperArch.url_quote
        self.assertEqual(quote(u'Re: Gr\udcfc\udcdfe'), 'Re%3A%20Gr%FC%DFe')
        self.assertEqual(quote(u'<20261125.abc\udce9@x>'),
                         '%3C20261125.abc%E9%40x%3E')



class PipermailArticleTest(ArchiveTestCase):
    """The base class Article (before HyperArch adds its decoding)."""

    def make(self, raw):
        return self.pipermail.Article(self.parse(raw), 5)

    def test_headers_become_attributes(self):
        raw = mime_raw(
            [b'Reply-To: x@example.com', b'In-Reply-To: <a@x> (was)',
             b'References: <r1@x> <r2@x>'], b'line 1\nline 2\n')
        raw = raw.replace(b'From: author@example.com',
                          b'From: Joe Smith <author@example.com>')
        art = self.make(raw)
        self.assertEqual((art.author, art.email),
                         ('Joe Smith', 'author@example.com'))
        self.assertEqual(art.msgid, 'fixture@example.com')
        self.assertEqual(art.subject, 'test')
        self.assertEqual(art.in_reply_to, 'a@x')
        self.assertEqual(art.references, ['r1@x', 'r2@x'])
        self.assertEqual(art.sequence, 5)
        self.assertEqual(art.body, ['line 1\n', 'line 2\n'])
        self.assertEqual(art.date, '01673776800')
        self.assertEqual(art.datestr, 'Sun, 15 Jan 2023 10:00:00 +0000')

    def test_missing_headers(self):
        raw = (b'To: u@x\n\nbody\n')
        art = self.make(raw)
        self.assertEqual(art.msgid, '5')
        self.assertEqual(art.subject, 'No subject')
        self.assertEqual((art.author, art.email), ('', ''))
        self.assertEqual(art.in_reply_to, '')
        self.assertEqual(art.references, [])

    def test_author_falls_back_to_reply_to_and_to_the_address(self):
        raw = (b'Reply-To: Rep <rep@example.com>\nSubject: s\n\nbody\n')
        art = self.make(raw)
        self.assertEqual((art.author, art.email),
                         ('rep@example.com', 'rep@example.com'))
        art = self.make(b'From: bare@example.com\nSubject: s\n\nbody\n')
        self.assertEqual((art.author, art.email),
                         ('bare@example.com', 'bare@example.com'))

    def test_raw_headers_are_kept_undecoded(self):
        raw = mime_raw([], b'x\n').replace(
            b'Subject: test', b'Subject: ' + GRUESSE_Q).replace(
            b'From: author@example.com',
            b'From: ' + JOERG_MUELLER_B64 + b' <author@example.com>')
        art = self.make(raw)
        self.assertEqual(art.subject, GRUESSE_Q.decode('ascii'))
        self.assertEqual(art.author, JOERG_MUELLER_B64.decode('ascii'))

    def test_date_comes_from_the_first_usable_source(self):
        base = b'Subject: s\nMessage-ID: <d@x>\n'
        art = self.make(base + b'Date: Sun, 15 Jan 2023 10:00:00 +0000\n\nb\n')
        self.assertEqual(art.date, '01673776800')
        art = self.make(base + b'X-List-Received-Date: Mon, 16 Jan 2023 '
                        b'10:00:00 +0000\n\nb\n')
        self.assertEqual(art.date, '01673863200')
        art = self.make(base + b'Received: from x by y; Tue, 17 Jan 2023 '
                        b'10:00:00 +0000\n\nb\n')
        self.assertEqual(art.date, '01673949600')
        art = self.make(base + b'Date: nonsense\n\nb\n')
        self.assertEqual(int(art.date), int(art._last_article_time))
        self.assertEqual(art.datestr, 'nonsense')



class HyperArticleTest(ArchiveTestCase):
    def raw(self, sender=b'author@example.com', subject=b'test',
            body=b'body\n', ctype=b'text/plain; charset=us-ascii',
            cte=b'7bit', extra=()):
        return mime_raw([], body, ctype, cte, extra).replace(
            b'From: author@example.com', b'From: ' + sender).replace(
            b'Subject: test', b'Subject: ' + subject)

    def test_re_prefixes_are_removed_from_the_subject(self):
        for subject, expected in ((b'Re: hi', 'hi'), (b'RE: Re: hi', 'hi'),
                                  (b'Re[2]: hi', 'hi'),
                                  (b'Re:', 'No subject'),
                                  (b'hi Re: there', 'hi Re: there')):
            art = self.article(self.raw(subject=subject))
            self.assertEqual(art.subject, expected, subject)

    def test_utf8_header_words_are_decoded_to_text(self):
        art = self.article(self.raw(
            JOERG_MUELLER_B64 + b' <author@example.com>',
            b'=?utf-8?b?R3LDvMOfZQ==?='))
        self.assertEqual(art.decoded['author'], u'J\xf6rg M\xfcller')
        self.assertEqual(art.decoded['subject'], u'Gr\xfc\xdfe')
        self.assertIsInstance(art.decoded['subject'], text_type)
        # The raw values stay as they are.
        self.assertEqual(art.author, JOERG_MUELLER_B64.decode('ascii'))

    def test_iso8859_1_and_japanese_header_words(self):
        art = self.article(self.raw(
            KONN_JIS_WORD + b' <author@example.com>', GRUESSE_Q))
        self.assertEqual(art.decoded['author'], KONN_TEXT)
        self.assertEqual(art.decoded['subject'], u'Gr\xfc\xdfe')
        art = self.article(self.raw(
            b'=?euc-jp?b?pLOk8w==?= <author@example.com>',
            b'=?shift_jis?b?grGC8Q==?='))
        self.assertEqual(art.decoded['author'], KONN_TEXT)
        self.assertEqual(art.decoded['subject'], KONN_TEXT)

    def test_undeclared_8bit_headers_use_the_list_charset(self):
        art = self.article(self.raw(JOERG_LATIN1 + b' <author@example.com>',
                                    b'Gr\xfc\xdfe'))
        # An English list reads them as ISO-8859-1.
        self.assertEqual(art.decoded['author'], JOERG_TEXT)
        self.assertEqual(art.decoded['subject'], u'Gr\xfc\xdfe')

    def test_8bit_headers_in_a_japanese_list_are_read_as_utf8(self):
        konn = KONN_TEXT.encode('utf-8')
        art = self.article(self.raw(konn + b' <author@example.com>', konn),
                           lang='ja')
        self.assertEqual(art.decoded['author'], KONN_TEXT)
        self.assertEqual(art.decoded['subject'], KONN_TEXT)
        # EUC-JP, the charset of Japanese in Mailman 2.1, must be named.
        art = self.article(self.raw(KONN_EUCJP + b' <author@example.com>',
                                    KONN_EUCJP), lang='ja')
        self.assertNotEqual(art.decoded['subject'], KONN_TEXT)

    def test_unknown_charset_in_a_header_word_falls_back(self):
        art = self.article(self.raw(subject=b'=?bogus?q?x?='))
        self.assertEqual(art.decoded['subject'], u'=?bogus?q?x?=')

    def test_stripped_subject_ignores_prefix_re_and_spaces(self):
        art = self.article(self.raw(subject=b'[U] Re:  Big  News'))
        self.assertEqual(art.decoded['stripped'], 'BigNews')
        self.mlist.subject_prefix = '[U %d] '
        art = self.article(self.raw(subject=b'[U 12] Big News'))
        self.assertEqual(art.decoded['stripped'], 'BigNews')

    def test_addresses_are_obscured(self):
        art = self.article(self.raw(b'a@example.com',
                                    b'mail b@example.org now'))
        self.assertEqual((art.author, art.email),
                         ('a at example.com', 'a at example.com'))
        self.assertEqual(art.decoded['subject'], u'mail b at example.org now')

    def test_addresses_are_obscured_in_the_language_of_the_list(self):
        art = self.article(self.raw(b'a@example.com'), lang='de')
        self.assertEqual(art.author, 'a at example.com')
        art = self.article(self.raw(b'a@example.com'), lang='ja')
        self.assertEqual(art.author,
                         b'a \xa1\xf7 example.com'.decode('euc-jp'))

    def test_addresses_are_kept_when_obscuring_is_off(self):
        self.patch(self.mm_cfg, 'ARCHIVER_OBSCURES_EMAILADDRS', 0)
        art = self.article(self.raw(b'a@example.com'))
        self.assertEqual(art.author, 'a@example.com')
        self.assertEqual(art.email, 'a@example.com')

    def test_body_in_the_list_charset_stays_bytes(self):
        # The bytes, as text in the list's charset.
        art = self.article(self.raw(
            body=JOERG_LATIN1 + b'\n', ctype=b'text/plain; '
            b'charset=iso-8859-1', cte=b'8bit'), lang='de')
        self.assertEqual(art.body, [JOERG_LATIN1.decode('iso-8859-1') +
                                    u'\n'])

    def test_body_in_another_charset_becomes_text(self):
        art = self.article(self.raw(
            body=JOERG_UTF8 + b'\n', ctype=b'text/plain; charset=utf-8',
            cte=b'8bit'), lang='de')
        self.assertEqual(art.body, [JOERG_TEXT + u'\n'])
        art = self.article(self.raw(
            body=KONN_EUCJP + b'\n', ctype=b'text/plain; charset=euc-jp',
            cte=b'8bit'))
        self.assertEqual(art.body, [KONN_TEXT + u'\n'])

    def test_quoted_printable_and_base64_bodies_are_decoded(self):
        art = self.article(self.raw(
            body=b'J=C3=B6rg\n', ctype=b'text/plain; charset=utf-8',
            cte=b'quoted-printable'))
        self.assertEqual(art.body, [JOERG_TEXT + u'\n'])
        art = self.article(self.raw(
            body=b'SsO2cmcK\n', ctype=b'text/plain; charset=utf-8',
            cte=b'base64'))
        self.assertEqual(art.body, [JOERG_TEXT + u'\n'])

    def test_undecodable_body_is_left_as_it_is(self):
        art = self.article(self.raw(
            body=b'bad \xff\n', ctype=b'text/plain; charset=utf-8',
            cte=b'8bit'))
        self.assertEqual(art.body, [u'bad \udcff\n'])

    def test_unknown_body_charset_is_left_as_it_is(self):
        art = self.article(self.raw(
            body=b'raw \xe9\n', ctype=b'text/plain; charset=no-such',
            cte=b'8bit'))
        self.assertEqual(art.body, [u'raw \udce9\n'])

    def test_html_of_an_article_quotes_the_text(self):
        art = self.article(self.raw(
            JOERG_MUELLER_B64 + b' <author@example.com>',
            b'=?utf-8?b?R3LDvMOfZQ==?= <b>'))
        art.filename = '000003.html'
        art.threadKey = '0.0-'
        html = art.as_html()
        self.assertIn('<TITLE> Gr&#252;&#223;e &lt;b&gt;\n', html)
        self.assertIn('<H1>Gr&#252;&#223;e &lt;b&gt;</H1>', html)
        self.assertIn('<B>J&#246;rg M&#252;ller</B>', html)
        self.assertIn('charset=us-ascii', html)
        self.assertIsInstance(html, str)

    def test_text_form_of_an_article(self):
        art = self.article(self.raw(
            b'Joe <author@example.com>', b'hi',
            body=b'line\n'))
        art.filename = '000003.html'
        self.assertEqual(
            art.as_text(),
            'From author at example.com  Sun Jan 15 10:00:00 2023\n'
            'From: author at example.com (Joe)\n'
            'Date: Sun, 15 Jan 2023 10:00:00 +0000\n'
            'Subject: hi\n'
            'Message-ID: <fixture@example.com>\n\nline\n\n')

    def test_text_form_in_a_german_list_is_latin1(self):
        art = self.article(self.raw(
            b'Joe <author@example.com>', b'hi',
            body=JOERG_UTF8 + b' at b@example.com\n',
            ctype=b'text/plain; charset=utf-8', cte=b'8bit'), lang='de')
        self.assertTrue(art.as_text().encode('iso-8859-1').endswith(
            JOERG_LATIN1 + b' at b at example.com\n\n'))



class IndexTest(ArchiveTestCase):
    def test_english_list_uses_character_references(self):
        self.archive([
            post(JOERG_MUELLER_B64 + b' <a@example.com>', GRUESSE_Q,
                 msgid=b'<1@x>', date=day(15)),
            post(b'b@example.com', b'Re: ' + GRUESSE_Q, msgid=b'<2@x>',
                 date=day(15, 11), extra=[b'In-Reply-To: <1@x>'])])
        for kind in ('date', 'author', 'thread'):
            page = self.read('2023-January', kind + '.html')
            self.assertIn(b'charset=us-ascii', page)
            self.assertIn(b'>Gr&#252;&#223;e\n</A>', page)
            self.assertIn(b'<I>J&#246;rg M&#252;ller\n</I>', page)
            self.assertIn(b'<I>b at example.com\n</I>', page)

    def test_german_list_pages_are_utf8(self):
        self.archive([
            post(JOERG_MUELLER_B64 + b' <a@example.com>', GRUESSE_Q,
                 msgid=b'<1@x>', date=day(15))], lang='de')
        page = self.read('2023-January', 'date.html')
        self.assertIn(b'charset=utf-8', page)
        self.assertEqual(
            self.entries(page),
            [(b'000000.html', u'Gr\xfc\xdfe'.encode('utf-8'),
              u'J\xf6rg M\xfcller'.encode('utf-8'))])

    def test_japanese_list_pages_are_utf8(self):
        self.archive([
            post(KONN_JIS_WORD + b' <a@example.com>', KONN_JIS_WORD,
                 msgid=b'<1@x>', date=day(15))], lang='ja')
        page = self.read('2023-January', 'date.html')
        self.assertIn(b'charset=utf-8', page)
        self.assertEqual(self.entries(page),
                         [(b'000000.html', KONN_TEXT.encode('utf-8'),
                           KONN_TEXT.encode('utf-8'))])

    def test_entries_of_every_index_in_their_order(self):
        self.archive([
            post(b'Zed Zimmer <z@example.com>', b'banana', msgid=b'<1@x>',
                 date=day(15, 9)),
            post(b'Ann Adams <a@example.com>', b'Apple', msgid=b'<2@x>',
                 date=day(15, 10)),
            post(b'Bob Brown <b@example.com>', b'Re: banana', msgid=b'<3@x>',
                 date=day(15, 11), extra=[b'In-Reply-To: <1@x>'])])

        def listing(kind):
            return [(f, s, a) for f, s, a in
                    self.entries(self.read('2023-January', kind + '.html'))]
        banana = (b'000000.html', b'banana', b'Zed Zimmer')
        apple = (b'000001.html', b'Apple', b'Ann Adams')
        reply = (b'000002.html', b'banana', b'Bob Brown')
        self.assertEqual(listing('date'), [banana, apple, reply])
        self.assertEqual(listing('subject'), [apple, banana, reply])
        # Sorted as "Last, First": Adams, Brown, Zimmer.
        self.assertEqual(listing('author'), [apple, reply, banana])
        self.assertEqual(listing('thread'), [banana, reply, apple])

    def test_thread_index_nests_replies(self):
        self.archive([
            post(b'a@example.com', b'one', msgid=b'<1@x>', date=day(15, 9)),
            post(b'b@example.com', b'Re: one', msgid=b'<2@x>',
                 date=day(15, 10), extra=[b'In-Reply-To: <1@x>']),
            post(b'c@example.com', b'Re: Re: one', msgid=b'<3@x>',
                 date=day(15, 11), extra=[b'References: <1@x> <2@x>']),
            post(b'd@example.com', b'other', msgid=b'<4@x>',
                 date=day(15, 12))])
        page = self.read('2023-January', 'thread.html')
        depths = re.findall(br'<!--(\d+) [\d.]+-', page)
        self.assertEqual(depths, [b'0', b'1', b'2', b'0'])
        self.assertEqual(page.count(b'<UL>'), 2)
        self.assertEqual(page.count(b'</UL>'), 2)

    def test_replies_are_found_by_subject(self):
        self.archive([
            post(b'a@example.com', b'topic', msgid=b'<1@x>', date=day(15, 9)),
            post(b'b@example.com', b'Re: topic', msgid=b'<2@x>',
                 date=day(15, 10))])
        page = self.read('2023-January', 'thread.html')
        self.assertEqual(re.findall(br'<!--(\d+) [\d.]+-', page),
                         [b'0', b'1'])

    def test_subject_prefix_does_not_hide_the_thread(self):
        self.mlist.subject_prefix = '[U] '
        self.archive([
            post(b'a@example.com', b'[U] topic', msgid=b'<1@x>',
                 date=day(15, 9)),
            post(b'b@example.com', b'Re: [U] topic', msgid=b'<2@x>',
                 date=day(15, 10))])
        page = self.read('2023-January', 'thread.html')
        self.assertEqual(re.findall(br'<!--(\d+) [\d.]+-', page),
                         [b'0', b'1'])

    def test_subjects_and_authors_are_html_escaped(self):
        self.archive([post(b'"Tom & <Jerry>" <a@example.com>',
                           b'a < b & "c"', msgid=b'<1@x>', date=day(15))])
        page = self.read('2023-January', 'date.html')
        self.assertEqual(self.entries(page),
                         [(b'000000.html', b'a &lt; b &amp; &quot;c&quot;',
                           b'Tom &amp; &lt;Jerry&gt;')])

    def test_authors_are_not_obscured_when_that_is_off(self):
        self.patch(self.mm_cfg, 'ARCHIVER_OBSCURES_EMAILADDRS', 0)
        self.archive([post(b'a@example.com', b'hi', msgid=b'<1@x>',
                           date=day(15))])
        entries = self.entries(self.read('2023-January', 'date.html'))
        self.assertEqual(entries[0][2], b'a@example.com')

    def test_index_page_numbers_and_dates(self):
        self.archive([
            post(b'a@example.com', b'one', msgid=b'<1@x>', date=day(15, 9)),
            post(b'b@example.com', b'two', msgid=b'<2@x>',
                 date=day(20, 10))])
        page = normalize_archive_html(
            self.read('2023-January', 'date.html').decode('ascii'))
        self.assertIn(u'<b>Starting:</b> <i>Sun Jan 15 09:00:00 UTC 2023'
                      u'</i><br>', page)
        self.assertIn(u'<b>Ending:</b> <i>Fri Jan 20 10:00:00 UTC 2023'
                      u'</i><br>', page)
        self.assertIn(u'<b>Messages:</b> 2<p>', page)
        self.assertIn(u'<b>Archived on:</b> <i><DATE></i>', page)

    def test_table_of_contents(self):
        self.archive([post(b'a@example.com', b'one', msgid=b'<1@x>',
                           date=day(15))])
        page = normalize_archive_html(self.read('index.html').decode('ascii'))
        self.assertIn(u'<title>The U Archives</title>', page)
        self.assertIn(u'<td>January 2023:</td>', page)
        self.assertIn(u'<A href="2023-January/thread.html">[ Thread ]</a>',
                      page)
        self.assertIn(u'<A href="2023-January.txt">[ Text <SIZE> ]</a>', page)

    def test_japanese_table_of_contents_is_utf8(self):
        self.archive([post(b'a@example.com', b'one', msgid=b'<1@x>',
                           date=day(15))], lang='ja')
        page = self.read('index.html')
        self.assertIn(b'charset=utf-8', page)
        self.assertIn(b'2023', page)

    def test_volumes_by_year_and_day(self):
        for freq, volumes in ((0, ['2023']), (4, ['20230115', '20230116']),
                              (2, ['2023q1']), (3, ['Week-of-Mon-20230109'])):
            self.setUp()
            self.archive([
                post(b'a@example.com', b'one', msgid=b'<1@x>',
                     date=day(15)),
                post(b'b@example.com', b'two', msgid=b'<2@x>',
                     date=day(16) if freq == 4 else day(15, 11))],
                archive_volume_frequency=freq)
            found = sorted(n for n in os.listdir(self.mlist.archive_dir())
                           if os.path.isdir(os.path.join(
                               self.mlist.archive_dir(), n)) and
                           n not in ('database',))
            self.assertEqual(found, volumes)

    def test_volume_descriptions(self):
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.assertEqual(archive.volNameToDesc('2023-January'),
                         'January 2023')
        self.assertEqual(archive.volNameToDesc('2023'), '2023')
        archive.close()
        self.speak('de')
        archive = self.HyperArch.HyperArchive(self.mlist)
        self.assertEqual(archive.volNameToDesc('2023-January'),
                         'Januar 2023')
        archive.close()

    def test_plain_text_archive_holds_every_article(self):
        self.archive([
            post(JOERG_MUELLER_B64 + b' <a@example.com>', GRUESSE_Q,
                 body=JOERG_UTF8 + b' \xe2\x82\xac b@example.net\n',
                 ctype=b'text/plain; charset=utf-8', cte=b'8bit',
                 msgid=b'<1@x>', date=day(15)),
            post(b'b@example.com', b'two', msgid=b'<2@x>', date=day(16))])
        text = self.read('2023-January.txt')
        self.assertEqual(text.count(b'\nSubject: '), 2)
        self.assertTrue(text.startswith(b'From a at example.com  '))
        self.assertIn(b'Subject: ' + GRUESSE_Q + b'\n', text)
        # The body is in the charset of the (English) list: the euro sign
        # does not fit and is replaced.
        self.assertIn(b'J?rg ? b at example.net', text)
        self.assertIn(b'From b at example.com  ', text)



class ArticlePageTest(ArchiveTestCase):
    def page(self, n=0):
        return self.read('2023-January', '%06d.html' % n)

    def test_article_page_of_an_english_list(self):
        self.archive([post(
            JOERG_MUELLER_B64 + b' <a@example.com>', GRUESSE_Q,
            body=JOERG_UTF8 + b' <b>bold</b>\n> quoted\nsee '
            b'http://example.org/a?b=1&c=2 now\nmail c@example.org\n',
            ctype=b'text/plain; charset=utf-8', cte=b'8bit',
            msgid=b'<1@x>', date=day(15))])
        page = self.page()
        self.assertIn(b'<TITLE> Gr&#252;&#223;e\n', page)
        self.assertIn(b'<H1>Gr&#252;&#223;e</H1>', page)
        self.assertIn(b'<B>J&#246;rg M&#252;ller</B>', page)
        self.assertIn(b'TITLE="Gr&#252;&#223;e">a at example.com', page)
        self.assertIn(b'J&#246;rg &lt;b&gt;bold&lt;/b&gt;\n', page)
        self.assertIn(b'&gt;<i> quoted\n</I>', page)
        self.assertIn(b'<A HREF="http://example.org/a?b=1&amp;c=2">'
                      b'http://example.org/a?b=1&amp;c=2</A> now', page)
        # Addresses in the text are obscured and link to the list's page.
        self.assertIn(b'mail <A HREF="http://localhost.localdomain/mailman/'
                      b'listinfo/u">c at example.org</A>', page)
        self.assertIn(b'<I>Sun Jan 15 10:00:00 UTC 2023</I>', page)

    def test_reply_link_carries_the_raw_subject_and_message_id(self):
        self.archive([post(b'a@example.com', GRUESSE_Q, msgid=b'<1@x>',
                           date=day(15))])
        page = self.page()
        self.assertIn(
            b'mailto:u%40localhost.localdomain?Subject=Re%3A%20%3D%3F'
            b'iso-8859-1%3Fq%3FGr%3DFC%3DDFe%3F%3D&In-Reply-To=%3C1%40x%3E',
            page)

    def test_article_page_of_a_german_list_is_utf8(self):
        self.archive([post(
            JOERG_MUELLER_B64 + b' <a@example.com>', GRUESSE_Q,
            body=JOERG_LATIN1 + b' <b>\n', ctype=b'text/plain; '
            b'charset=iso-8859-1', cte=b'8bit', msgid=b'<1@x>',
            date=day(15))], lang='de')
        page = self.page()
        self.assertIn(b'charset=utf-8', page)
        self.assertIn(b'<TITLE> ' + u'Gr\xfc\xdfe'.encode('utf-8') + b'\n',
                      page)
        self.assertIn(b'<B>' + u'J\xf6rg M\xfcller'.encode('utf-8') + b'</B>',
                      page)
        self.assertIn(b'<PRE>' + JOERG_UTF8 + b' &lt;b&gt;\n', page)

    def test_utf8_body_in_a_german_list_is_kept(self):
        self.archive([post(
            b'a@example.com', b'hi', body=JOERG_UTF8 + b'\n',
            ctype=b'text/plain; charset=utf-8', cte=b'8bit',
            msgid=b'<1@x>', date=day(15))], lang='de')
        self.assertIn(b'<PRE>' + JOERG_UTF8 + b'\n', self.page())

    def test_japanese_article_page_is_utf8(self):
        self.archive([post(
            KONN_JIS_WORD + b' <a@example.com>', KONN_JIS_WORD,
            body=KONN_JIS + b'\n', ctype=b'text/plain; '
            b'charset=iso-2022-jp', cte=b'7bit', msgid=b'<1@x>',
            date=day(15))], lang='ja')
        page = self.page()
        self.assertIn(b'charset=utf-8', page)
        self.assertIn(b'<TITLE> ' + KONN_TEXT.encode('utf-8') + b'\n', page)
        self.assertIn(b'<PRE>' + KONN_TEXT.encode('utf-8') + b'\n', page)

    def test_eucjp_body_in_an_english_list_uses_references(self):
        self.archive([post(
            b'a@example.com', b'hi', body=KONN_EUCJP + b'\n',
            ctype=b'text/plain; charset=euc-jp', cte=b'8bit',
            msgid=b'<1@x>', date=day(15))])
        self.assertIn(b'<PRE>&#12371;&#12435;\n', self.page())

    def test_links_to_neighbours(self):
        self.archive([
            post(b'a@example.com', b'first', msgid=b'<1@x>', date=day(15, 9)),
            post(b'b@example.com', GRUESSE_Q, msgid=b'<2@x>',
                 date=day(15, 10), extra=[b'In-Reply-To: <1@x>']),
            post(b'c@example.com', b'third', msgid=b'<3@x>',
                 date=day(15, 11))])
        middle = self.page(1)
        self.assertIn(b'<LINK REL="Previous"  HREF="000000.html">', middle)
        self.assertIn(b'<LINK REL="Next"  HREF="000002.html">', middle)
        self.assertIn(b'HREF="000000.html">first\n</A>', middle)
        self.assertIn(b'HREF="000002.html">third\n</A>', middle)
        first = self.page(0)
        self.assertNotIn(b'Previous message', first)
        self.assertIn(b'HREF="000001.html">Gr&#252;&#223;e\n</A>', first)

    def test_line_with_bytes_that_do_not_decode(self):
        # As Python 2's uncanonstr() quoted a byte string that does not
        # decode in the page's charset: a reference for each 8-bit byte,
        # those of the valid characters too.
        self.archive([post(
            b'a@example.com', b'hi', body=b'\xd0\x94\xd0\xb0 \xff\xfe\n'
            b'\xd0\x94\xd0\xb0 ok\n', ctype=b'text/plain', cte=b'8bit',
            msgid=b'<1@x>', date=day(15))], lang='ru')
        page = self.page()
        self.assertIn(b'charset=utf-8', page)
        self.assertIn(b'<PRE>&#208;&#148;&#208;&#176; &#255;&#254;\n'
                      b'\xd0\x94\xd0\xb0 ok\n', page)

    def test_html_in_the_body_is_escaped(self):
        self.archive([post(b'a@example.com', b'hi',
                           body=b'<script>alert(1)</script>\n',
                           msgid=b'<1@x>', date=day(15))])
        page = self.page()
        self.assertIn(b'&lt;script&gt;alert(1)&lt;/script&gt;', page)
        self.assertNotIn(b'<script>alert', page)

    def test_attachments_become_links_to_stored_files(self):
        raw = multipart_raw([
            ([b'Content-Type: text/plain; charset=utf-8',
              b'Content-Transfer-Encoding: 8bit'], JOERG_UTF8 + b'\n'),
            ([b'Content-Type: image/png; name="p.png"',
              b'Content-Transfer-Encoding: base64',
              b'Content-Disposition: attachment; filename="p.png"'],
             PNG_B64)])
        raw = raw.replace(b'To: u@localhost.localdomain\n', b'')
        raw = (b'From sender@example.com Sun Jan 15 10:00:00 2023\n' + raw +
               b'\n')
        self.speak('en')
        from io import BytesIO as StringIO
        archive = self.HyperArch.HyperArchive(self.mlist)
        archive.processUnixMailbox(StringIO(raw))
        archive.close()
        page = self.page()
        self.assertIn(b'A non-text attachment was scrubbed...', page)
        self.assertRegex(
            page, br'URL: &lt;<A HREF="http://localhost\.localdomain/'
            br'pipermail/u/attachments/20230115/[0-9a-f]{8}/'
            br'attachment\.png">')
        stored = []
        for root, dirs, files in os.walk(os.path.join(
                self.mlist.archive_dir(), 'attachments')):
            stored.extend(f for f in files if f != 'attachments.lock')
        self.assertEqual(stored, ['attachment.png'])

    def test_message_without_message_id_is_numbered(self):
        self.archive([post(b'a@example.com', b'one', date=day(15)),
                      post(b'b@example.com', b'two', date=day(15, 11))])
        entries = self.entries(self.read('2023-January', 'date.html'))
        self.assertEqual([e[0] for e in entries],
                         [b'000000.html', b'000001.html'])

    def test_message_without_subject_or_from(self):
        self.archive([(b'From x@example.com Sun Jan 15 10:00:00 2023\n'
                       b'Date: ' + day(15) + b'\n\nbody\n\n')])
        entries = self.entries(self.read('2023-January', 'date.html'))
        self.assertEqual(entries, [(b'000000.html', b'No subject', b'')])
        from Mailman import Storage
        with open(os.path.join(self.mlist.archive_dir(), 'database',
                               '2023-January-author'), 'rb') as fp:
            index = Storage.load_archive_index(fp, 'us-ascii', 'author')
        self.assertEqual([k[0] for k in index], [', '])


if __name__ == '__main__':
    unittest.main()
