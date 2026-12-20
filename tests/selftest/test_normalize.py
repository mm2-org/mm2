# -*- coding: utf-8 -*-
import base64
import hashlib
import os
import shutil
import tempfile
import unittest

from mmtest.normalize import (
    decode_rfc2047, normalize_archive_html, normalize_html, normalize_message,
    normalize_text)

MSG_A = (b'From: a@example.com\r\n'
         b'Subject: hello\r\n'
         b' there\r\n'
         b'Date: Mon, 05 Jan 2015 10:11:12 +0100\r\n'
         b'Message-ID: <abc.12345@example.com>\r\n'
         b'Content-Type: multipart/mixed; boundary="AAAA"\r\n\r\n'
         b'--AAAA\r\nContent-Type: text/plain; charset=us-ascii\r\n\r\n'
         b'body\r\n--AAAA--\r\n')
MSG_B = (b'From: a@example.com\n'
         b'Subject:    hello\n\tthere\n'
         b'Date: Mon, 05 Jan 2015 10:11:12 +0100\n'
         b'Message-ID: <abc.12345@example.com>\n'
         b'Content-Type: multipart/mixed;\n boundary=ZZZZZZZ\n\n'
         b'--ZZZZZZZ\nContent-Type: text/plain; charset=us-ascii\n\n'
         b'body\n--ZZZZZZZ--\n')



class NormalizeTest(unittest.TestCase):
    def setUp(self):
        self._old = os.environ.get('MMTEST_PREFIX')
        os.environ['MMTEST_PREFIX'] = '/nonexistent/pfx'

    def tearDown(self):
        if self._old is None:
            os.environ.pop('MMTEST_PREFIX', None)
        else:
            os.environ['MMTEST_PREFIX'] = self._old

    def test_message_folding_is_cosmetic(self):
        self.assertEqual(normalize_message(MSG_A), normalize_message(MSG_B))
        self.assertIn(u'subject: hello there', normalize_message(MSG_A))

    def test_message_rfc2047_decoded(self):
        raw = b'Subject: =?utf-8?q?Gr=C3=BC=C3=9Fe?=\n\nx\n'
        self.assertIn(u'subject: Gr\xfc\xdfe', normalize_message(raw))

    def test_encoded_and_8bit_headers_differ(self):
        # The decoded value is shown, and next to it the value as it was
        # sent when that holds encoded words or 8-bit bytes (written as
        # \xNN), so a header Mailman sends unencoded, or in another
        # charset, is a difference.
        heads = [b'Subject: =?iso-8859-1?q?Gr=FC=DFe?=',
                 b'Subject: =?utf-8?q?Gr=C3=BC=C3=9Fe?=',
                 b'Subject: Gr\xc3\xbc\xc3\x9fe',
                 b'Subject: Gr\xfc\xdfe']
        outs = [normalize_message(h + b'\n\nx\n') for h in heads]
        self.assertEqual(len(set(outs)), len(outs), outs)
        self.assertIn(u'subject: Gr\xfc\xdfe\n'
                      u'subject (raw): =?iso-8859-1?q?Gr=FC=DFe?=\n',
                      outs[0])
        self.assertIn(u'subject: Gr\xfc\xdfe\n'
                      u'subject (raw): Gr\\xc3\\xbc\\xc3\\x9fe\n',
                      outs[2])
        self.assertIn(u'subject (raw): Gr\\xfc\\xdfe\n', outs[3])
        # A plain ASCII value has no raw line.
        self.assertNotIn(u'(raw)', normalize_message(MSG_A))

    def test_raw_header_line_is_unfolded_and_masked(self):
        raw = (b'Subject: =?utf-8?q?a?=\n =?utf-8?q?b?=\n'
               b'Content-Type: multipart/mixed;\n'
               b' boundary="=?x?q?y?="\n\n--=?x?q?y?=--\n')
        out = normalize_message(raw)
        self.assertIn(u'subject: ab\n'
                      u'subject (raw): =?utf-8?q?a?= =?utf-8?q?b?=\n', out)
        # The boundary is masked before the raw value is looked at.
        self.assertIn(u'content-type: multipart/mixed; boundary=<BOUNDARY>\n',
                      out)
        self.assertNotIn(u'content-type (raw)', out)

    def test_trailing_white_space_of_a_message_is_kept(self):
        # As \x20 and \x09 (git refuses trailing white space in a
        # golden), so a signature separator "-- " that lost its space,
        # or format=flowed text, is a difference.
        out = normalize_message(b'Subject: x\n\na \n-- \nsig\t\n')
        self.assertIn(u'a\\x20\n--\\x20\nsig\\x09\n', out + u'\n')
        self.assertNotEqual(out, normalize_message(
            b'Subject: x\n\na \n--\nsig\t\n'))
        # A literal \x20 at the end of a line stays apart.
        self.assertNotEqual(out, normalize_message(
            b'Subject: x\n\na\\x20\n-- \nsig\t\n'))
        # Other text still loses it.
        self.assertEqual(normalize_text(u'a \nb\t\n'), u'a\nb\n')

    def test_rfc2047_variants(self):
        self.assertEqual(
            decode_rfc2047(u'=?iso-8859-1?q?a?= =?utf-8?b?w7w=?= x'),
            u'a\xfc x')
        self.assertEqual(decode_rfc2047(u'Re: =?utf-8?q?=C3=BC?= end'),
                         u'Re: \xfc end')
        self.assertEqual(decode_rfc2047(u'=?nope-9?q?abc?='), u'abc')

    def test_message_id_and_date_masked(self):
        out = normalize_message(MSG_A)
        self.assertIn(u'message-id: <VOLATILE>', out)
        self.assertIn(u'date: <VOLATILE>', out)
        for digits in (u'2015', u'10:11', u'12345'):
            self.assertNotIn(digits, out)

    def test_text_masks_prefix_and_tokens(self):
        cookie = u'0123456789abcdef0123456789abcdef01234567'
        s = (u'/nonexistent/pfx/bin/x %s on Mon, 05 Jan 2015 10:11:12 +0100'
             u' and Mon Jan  5 10:11:12 2015 and 2015-01-05T10:11:12Z \n'
             u'http://h/confirm/list/%s\nSubject: confirm %s\r\n'
             u'<user@example.com> <mailman.1.1234567.99.x@host> '
             u'Bob <user100@example.com>'
             % (cookie, cookie, cookie))
        self.assertEqual(normalize_text(s), (
            u'<PREFIX>/bin/x <HEX40> on <DATE> and <DATE> and <DATE>\n'
            u'http://h/confirm/list/<CONFIRM>\nSubject: confirm <CONFIRM>\n'
            u'<user@example.com> <MSGID> Bob <user100@example.com>'))

    def test_prefix_skipped_when_unset(self):
        del os.environ['MMTEST_PREFIX']
        self.assertEqual(normalize_text(u'/x/y 2.1.39  '), u'/x/y 2.1.39')

    def test_version_masked(self):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, 'Mailman'))
            with open(os.path.join(d, 'Mailman', 'Version.py'), 'w') as fp:
                fp.write("VERSION = '2.1.39'\n")
            os.environ['MMTEST_PREFIX'] = d
            self.assertEqual(normalize_text(u'Mailman 2.1.39 in ' + d),
                             u'Mailman <VERSION> in <PREFIX>')
        finally:
            shutil.rmtree(d)

    def test_html_tokens(self):
        out = normalize_html(
            u'Set-Cookie: list+admin=abc123; Path=/\n\n\n\n'
            u'<input name="csrf_token" value="deadbeef">\n')
        self.assertEqual(out, (
            u'Set-Cookie: list+admin=<TOKEN>; Path=/\n\n'
            u'<input name="csrf_token" value="<TOKEN>">\n'))

    def test_archive_html_masks(self):
        out = normalize_archive_html(
            u'<b>Archived on:</b> <i>Tue Nov 24 02:26:38 UTC 2026</i>\n'
            u'<td><A href="x.txt">[ Text 899 bytes ]</a></td>\n'
            u'<td><A href="y.txt">[ Text 1 KB ]</a></td>\n'
            u'<td><A href="z.txt">[ Text 12 MB ]</a></td>\n'
            u'<I>Mon Jan  1 12:00:00 UTC 2024</I> [ Text here ]\n')
        self.assertEqual(out, (
            u'<b>Archived on:</b> <i><DATE></i>\n'
            u'<td><A href="x.txt">[ Text <SIZE> ]</a></td>\n'
            u'<td><A href="y.txt">[ Text <SIZE> ]</a></td>\n'
            u'<td><A href="z.txt">[ Text <SIZE> ]</a></td>\n'
            u'<I>Mon Jan  1 12:00:00 UTC 2024</I> [ Text here ]\n'))

    def test_embedded_message_headers_rendered(self):
        raw = (b'From: a@example.com\n'
               b'Content-Type: multipart/digest; boundary=XX\n\n'
               b'--XX\nContent-Type: message/rfc822\n\n'
               b'From: Bob <user100@example.com>\nSubject: INNER\n'
               b'Message-ID: <q@h>\nIn-Reply-To: <a@b>\n\ninner body\n'
               b'--XX--\n')
        out = normalize_message(raw)
        self.assertIn(u'--- embedded message\nfrom: Bob '
                      u'<user100@example.com>\nin-reply-to: <MSGID>\n'
                      u'message-id: <VOLATILE>\nsubject: INNER', out)
        self.assertIn(u'inner body', out)

    def test_header_order_is_not_compared(self):
        # Mailman adds some headers by walking a dict; their order is not
        # behaviour.  Headers of the same name keep their order.
        a = (b'List-Post: <mailto:l@h>\nReceived: one\nList-Help: <h>\n'
             b'Comment: first\nFrom: a@example.com\nComment: second\n\nx\n')
        b = (b'From: a@example.com\nComment: first\nList-Help: <h>\n'
             b'Received: two\nList-Post: <mailto:l@h>\nComment: second\n\nx\n')
        self.assertEqual(normalize_message(a), normalize_message(b))
        self.assertTrue(normalize_message(a).startswith(
            u'comment: first\ncomment: second\nfrom: a@example.com\n'
            u'list-help: <h>\nlist-post: <mailto:l@h>\nreceived: <VOLATILE>'))
        swapped = b.replace(b'first', b'third').replace(b'second', b'first')
        self.assertNotEqual(normalize_message(a), normalize_message(swapped))

    def test_x_topics_names_sorted(self):
        a = b'X-Topics: bugs\n\tads and spam\n\nx\n'
        b = b'X-Topics: ads and spam\n\tbugs\n\nx\n'
        self.assertEqual(normalize_message(a), normalize_message(b))
        self.assertIn(u'x-topics: ads and spam bugs\n', normalize_message(a))

    def test_html_attributes_sorted(self):
        self.assertEqual(
            normalize_html(
                u'<table CELLPADDING="2" CELLSPACING="0" BORDER="0">'),
            normalize_html(
                u'<table BORDER="0" CELLPADDING="2" CELLSPACING="0">'))
        self.assertEqual(
            normalize_html(u'<font size="+1"\ncolor="#ff0000">x</font>'),
            u'<font color="#ff0000"\nsize="+1">x</font>')
        # bare, unquoted and single-quoted attributes, and a closing slash
        self.assertEqual(
            normalize_html(
                u"<INPUT value='v' type=checkbox CHECKED name=\"n\" />"),
            u"<INPUT CHECKED name=\"n\" type=checkbox value='v' />")
        # the masks see Mailman's order: the csrf token is masked first
        self.assertEqual(
            normalize_html(u'<input type="hidden" name="csrf_token" '
                           u'value="2802abc">'),
            u'<input name="csrf_token" type="hidden" value="<TOKEN>">')
        self.assertEqual(
            normalize_html(u'<p b="1" a="2">', sort=False), u'<p b="1" a="2">')
        # a quoted value may hold a '>'
        self.assertEqual(normalize_html(u'<a href="x>y" b="c">'),
                         u'<a b="c" href="x>y">')
        # what the pattern cannot read is left alone
        for text in (u'<a href="x" b="c>', u'<p>', u'<a href="x">',
                     u'<a b="1" c="2" <d>'):
            self.assertEqual(normalize_html(text), text)

    def test_non_text_charset_never_raises(self):
        for cs in ('bz2', 'base64', 'hex', 'zlib', 'rot13', 'nope',
                   'string-escape'):
            raw = (b'Content-Type: text/plain; charset=' + cs.encode() +
                   b'\n\nabc \xc3\xa9\n')
            self.assertIn(u'abc', normalize_message(raw))
            self.assertEqual(decode_rfc2047(u'=?%s?q?abc?=' % cs), u'abc')

    def test_binary_part_rendered_as_digest(self):
        data = b'\x00\x01\x02\xff\x7f' * 3
        raw = (b'From: a@example.com\n'
               b'Content-Type: multipart/mixed; boundary=XX\n\n'
               b'--XX\nContent-Type: text/plain\n\nhello\n'
               b'--XX\nContent-Type: application/octet-stream\n'
               b'Content-Transfer-Encoding: base64\n\n' +
               base64.b64encode(data) + b'\n--XX--\n')
        out = normalize_message(raw)
        self.assertIn(u'--- part 2 application/octet-stream -\n'
                      u'<binary 15 bytes sha1=%s>' %
                      hashlib.sha1(data).hexdigest(), out)
        self.assertIn(u'hello', out)
        # a different payload gives a different line
        other = raw.replace(base64.b64encode(data),
                            base64.b64encode(data + b'x'))
        self.assertNotEqual(out, normalize_message(other))

    def test_control_characters_escaped(self):
        self.assertEqual(
            normalize_text(u'a\x00b\x07c\x1bd\x7fe\tf\ng'),
            u'a\\x00b\\x07c\\x1bd\\x7fe\tf\ng')
        raw = b'Subject: x\n\nbell\x07 here\n'
        self.assertIn(u'bell\\x07 here', normalize_message(raw))

    def test_escaping_is_injective(self):
        bs = u'\\'
        cases = [u'a\x01b', bs + u'x01', bs + u'\x01', bs + bs + u'x01',
                 bs + bs + u'\x01', bs, bs + bs]
        outs = [normalize_text(c) for c in cases]
        self.assertEqual(len(set(outs)), len(cases), outs)
        self.assertEqual(outs[0], u'a' + bs + u'x01b')
        self.assertEqual(outs[1], bs * 2 + u'x01')
        self.assertEqual(outs[2], bs * 3 + u'x01')

    def test_archive_html_gzip_size(self):
        self.assertEqual(
            normalize_archive_html(u"[ Gzip'd Text 2 KB ]"),
            u"[ Gzip'd Text <SIZE> ]")


if __name__ == '__main__':
    unittest.main()
