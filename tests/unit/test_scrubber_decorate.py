# -*- coding: utf-8 -*-
"""Mailman.Handlers.Scrubber and Mailman.Handlers.Decorate.

Both handlers are called through process(mlist, msg, msgdata) with
messages parsed from raw bytes, as the pipeline gets them.  Bodies come in
UTF-8, ISO-8859-1 and EUC-JP / ISO-2022-JP, and lists in English, German
and Japanese, so the charset the handler picks for the result, its
transfer encoding and the bytes of the payload are all asserted.  The
scrubber stores attachments below the list's archive directory; the
files, their names and their contents are checked there.
"""
from __future__ import print_function

import hashlib
import os
import subprocess
import sys
import unittest

from unit.mailfix import (
    JOERG_LATIN1, JOERG_TEXT, JOERG_UTF8, KONN_EUCJP, KONN_JIS, KONN_TEXT,
    PNG, PNG_B64, MessageTestCase, mime_raw, multipart_raw)

SEP = b'-------------- next part --------------\n'
PNG_HEADERS = [b'Content-Type: image/png; name="pic.png"',
               b'Content-Transfer-Encoding: base64',
               b'Content-Disposition: attachment; filename="pic.png"']
URL_BASE = b'http://localhost.localdomain/pipermail/'



def text_part(body, charset, cte=b'8bit'):
    return ([b'Content-Type: text/plain; charset=' + charset,
             b'Content-Transfer-Encoding: ' + cte], body)



def png_part(headers=None):
    return (headers or PNG_HEADERS, PNG_B64)



class ScrubberTestCase(MessageTestCase):
    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Handlers import Scrubber
        self.Scrubber = Scrubber
        self.mlist = self.make_list()
        self.attachments = os.path.join(self.mlist.archive_dir(),
                                        'attachments')

    def scrub(self, raw, msgdata=None, mlist=None):
        msg = self.parse(raw)
        res = self.Scrubber.process(mlist or self.mlist, msg,
                                    {} if msgdata is None else msgdata)
        return msg, res

    def stored(self):
        """Sorted (path relative to the attachments dir, content)."""
        found = []
        for root, dirs, files in os.walk(self.attachments):
            for name in files:
                if name == 'attachments.lock':
                    continue
                path = os.path.join(root, name)
                with open(path, 'rb') as fp:
                    found.append((os.path.relpath(path, self.attachments),
                                  fp.read()))
        return sorted(found)

    def first_guess(self, name, ctype):
        """name with its extension replaced by the one Scrubber picks for
        ctype when the part has no file name: the first that Python 2.7's
        mimetypes knew for the type."""
        return os.path.splitext(name)[0] + {'text/html': '.htm',
                                            'message/rfc822': '.eml'}[ctype]

    def body(self, msg):
        """The decoded payload of the (single part) message."""
        self.assertFalse(msg.is_multipart())
        return msg.get_payload(decode=True)



class ScrubberSelectionTest(ScrubberTestCase):
    def mixed(self):
        return multipart_raw([text_part(JOERG_UTF8 + b'\n', b'utf-8'),
                              png_part()])

    def test_scrub_nondigest_off_leaves_pipeline_messages_alone(self):
        self.mlist.scrub_nondigest = 0
        msg, res = self.scrub(self.mixed(), {'listname': 'u'})
        self.assertIsNone(res)
        self.assertTrue(msg.is_multipart())
        self.assertEqual(self.stored(), [])

    def test_scrub_nondigest_on_scrubs_pipeline_messages(self):
        self.mlist.scrub_nondigest = 1
        msg, res = self.scrub(self.mixed(), {'listname': 'u'})
        self.assertIs(res, msg)
        self.assertFalse(msg.is_multipart())
        self.assertEqual([n for n, c in self.stored()],
                         [os.path.join('20230115', self.hashdir(msg),
                                       'attachment.png')])

    def test_empty_msgdata_scrubs_whatever_scrub_nondigest_says(self):
        # The archiver and the digest runner call the handler without
        # msgdata: the option only governs regular delivery.
        self.mlist.scrub_nondigest = 0
        msg, res = self.scrub(self.mixed(), {})
        self.assertFalse(msg.is_multipart())
        self.assertEqual(len(self.stored()), 1)

    def test_default_msgdata_scrubs(self):
        msg = self.parse(self.mixed())
        self.Scrubber.process(self.mlist, msg)
        self.assertFalse(msg.is_multipart())

    def test_plain_text_message_is_left_alone(self):
        raw = mime_raw([], JOERG_UTF8 + b'\n', b'text/plain; charset=utf-8',
                       b'8bit')
        msg, res = self.scrub(raw)
        self.assertEqual(msg.as_bytes(), raw)
        self.assertEqual(self.stored(), [])

    def hashdir(self, msg):
        digest = hashlib.sha1(b'<fixture@example.com>').hexdigest()
        return digest[:4] + digest[-4:]



class ScrubberCharsetTest(ScrubberTestCase):
    def test_utf8_text_and_attachment(self):
        raw = multipart_raw([text_part(JOERG_UTF8 + b'\n', b'utf-8'),
                             png_part()])
        msg, res = self.scrub(raw)
        self.assertEqual(self.parts(msg), [('text/plain', 'utf-8')])
        self.assertEqual(msg['content-transfer-encoding'], 'base64')
        payload = self.body(msg)
        self.assertIsInstance(payload, bytes)
        url = URL_BASE + b'u/attachments/20230115/'
        self.assertTrue(payload.startswith(
            JOERG_UTF8 + b'\n' + SEP +
            b'A non-text attachment was scrubbed...\n'
            b'Name: pic.png\nType: image/png\nSize: 10 bytes\n'
            b'Desc: not available\nURL: <' + url), payload)
        self.assertTrue(payload.endswith(b'/attachment.png>\n'), payload)
        self.assertEqual([c for n, c in self.stored()], [PNG])

    def test_latin1_text_in_a_german_list(self):
        mlist = self.speak('de')
        raw = multipart_raw([text_part(JOERG_LATIN1 + b'\n', b'iso-8859-1'),
                             png_part()])
        msg, res = self.scrub(raw, mlist=mlist)
        self.assertEqual(self.parts(msg), [('text/plain', 'iso-8859-1')])
        payload = self.body(msg)
        self.assertTrue(payload.startswith(JOERG_LATIN1 + b'\n'), payload)
        # The notice is in German, in the charset of the message.
        self.assertEqual(
            payload,
            JOERG_LATIN1 + b'\n-------------- n\xe4chster Teil '
            b'--------------\nEin Dateianhang mit Bin\xe4rdaten wurde '
            b'abgetrennt...\nDateiname   : pic.png\nDateityp    : '
            b'image/png\nDateigr\xf6\xdfe  : 10 bytes\nBeschreibung: '
            b'nicht verf\xfcgbar\nURL         : <' + URL_BASE +
            b'u/attachments/20230115/4317e232/attachment.png>\n')

    def test_eucjp_text_in_a_japanese_list_becomes_iso2022jp(self):
        mlist = self.speak('ja')
        raw = multipart_raw([text_part(KONN_EUCJP + b'\n', b'euc-jp'),
                             png_part()])
        msg, res = self.scrub(raw, mlist=mlist)
        self.assertEqual(self.parts(msg), [('text/plain', 'iso-2022-jp')])
        payload = self.body(msg)
        self.assertTrue(payload.startswith(KONN_JIS + b'\n'), payload)
        self.assertIn(KONN_TEXT, payload.decode('iso-2022-jp'))

    def test_second_part_is_converted_to_the_charset_of_the_first(self):
        raw = multipart_raw([text_part(JOERG_UTF8 + b'\n', b'utf-8'),
                             text_part(JOERG_LATIN1 + b'\n', b'iso-8859-1',
                                       b'8bit')])
        msg, res = self.scrub(raw)
        payload = self.body(msg)
        self.assertEqual(payload,
                         JOERG_UTF8 + b'\n' + SEP + JOERG_UTF8 + b'\n')

    def test_no_text_part_uses_the_charset_of_the_list(self):
        for lang, charset in (('en', 'us-ascii'), ('de', 'iso-8859-1'),
                              ('ja', 'iso-2022-jp')):
            mlist = self.speak(lang)
            msg, res = self.scrub(multipart_raw([png_part()]), mlist=mlist)
            self.assertEqual(self.parts(msg), [('text/plain', charset)])

    def test_bogus_charset_is_replaced_not_fatal(self):
        raw = multipart_raw([text_part(JOERG_UTF8 + b'\n', b'utf-8'),
                             text_part(b'abc \xff\n', b'no-such-charset')])
        msg, res = self.scrub(raw)
        payload = self.body(msg)
        # Undecodable bytes become U+FFFD in the message charset.
        self.assertEqual(payload, JOERG_UTF8 + b'\n' + SEP +
                         b'abc \xef\xbf\xbd\n')

    def test_undecodable_bytes_are_replaced(self):
        raw = multipart_raw([text_part(JOERG_UTF8 + b'\n', b'utf-8'),
                             text_part(b'ab \xff\n', b'us-ascii')])
        msg, res = self.scrub(raw)
        payload = self.body(msg)
        self.assertEqual(payload.decode('utf-8'),
                         JOERG_TEXT + u'\n' + SEP.decode('ascii') +
                         u'ab \ufffd\n')

    def test_format_flowed_parameters_are_kept(self):
        raw = multipart_raw([
            ([b'Content-Type: text/plain; charset=utf-8; format=flowed; '
              b'delsp=yes', b'Content-Transfer-Encoding: 8bit'],
             JOERG_UTF8 + b' \nrest\n'),
            png_part()])
        msg, res = self.scrub(raw)
        self.assertEqual(msg.get_param('format'), 'flowed')
        self.assertEqual(msg.get_param('delsp'), 'yes')
        self.assertEqual(msg.get_content_charset(), 'utf-8')



class ScrubberAttachmentTest(ScrubberTestCase):
    def test_single_non_text_part_is_replaced_in_place(self):
        raw = mime_raw([b'Content-Disposition: attachment; filename="p.png"'],
                       PNG_B64, b'image/png', b'base64')
        msg, res = self.scrub(raw)
        self.assertEqual(self.parts(msg), [('text/plain', 'us-ascii')])
        payload = self.body(msg)
        self.assertTrue(payload.startswith(
            b'A non-text attachment was scrubbed...\nName: p.png\n'
            b'Type: image/png\nSize: 10 bytes\n'), payload)
        self.assertEqual([c for n, c in self.stored()], [PNG])

    def test_attachment_directory_comes_from_date_and_message_id(self):
        raw = multipart_raw([png_part()])
        msg, res = self.scrub(raw)
        digest = hashlib.sha1(b'<fixture@example.com>').hexdigest()
        self.assertEqual([n for n, c in self.stored()],
                         [os.path.join('20230115',
                                       digest[:4] + digest[-4:],
                                       'attachment.png')])

    def test_missing_date_uses_the_arrival_time(self):
        raw = multipart_raw([png_part()]).replace(
            b'Date: Sun, 15 Jan 2023 10:00:00 +0000\n', b'')
        self.mlist.scrub_nondigest = 1
        self.scrub(raw, {'received_time': 1700000000})
        self.assertEqual([n.split(os.sep)[0] for n, c in self.stored()],
                         ['20231114'])

    def test_missing_message_id_gets_one(self):
        raw = multipart_raw([png_part()]).replace(
            b'Message-ID: <fixture@example.com>\n', b'')
        msg, res = self.scrub(raw)
        self.assertTrue(msg['message-id'].startswith('<mailman.'))
        self.assertEqual(len(self.stored()), 1)

    def test_filename_is_not_used_by_default(self):
        msg, res = self.scrub(multipart_raw([png_part()]))
        self.assertEqual([os.path.basename(n) for n, c in self.stored()],
                         ['attachment.png'])

    def test_filename_is_sanitised_when_used(self):
        self.patch(self.mm_cfg, 'SCRUBBER_DONT_USE_ATTACHMENT_FILENAME', False)
        names = [b'../../etc/pass wd.png', b'.hidden.png', b'a:b\\c.png',
                 b'ok-name_1.png']
        for name in names:
            hdrs = [b'Content-Type: image/png',
                    b'Content-Transfer-Encoding: base64',
                    b'Content-Disposition: attachment; filename="' + name +
                    b'"']
            self.scrub(multipart_raw([png_part(hdrs)]))
        self.assertEqual(sorted(os.path.basename(n)
                                for n, c in self.stored()),
                         ['c.png', 'hidden.png', 'ok-name_1.png',
                          'passwd.png'])

    def test_clashing_names_get_a_counter(self):
        raw = multipart_raw([png_part(), png_part(), png_part()])
        self.scrub(raw)
        self.assertEqual(sorted(os.path.basename(n)
                                for n, c in self.stored()),
                         ['attachment-0001.png', 'attachment-0002.png',
                          'attachment.png'])

    def test_non_ascii_filename_in_rfc2231_and_rfc2047_forms(self):
        self.patch(self.mm_cfg, 'SCRUBBER_DONT_USE_ATTACHMENT_FILENAME', False)
        rfc2231 = [b'Content-Type: image/png',
                   b'Content-Transfer-Encoding: base64',
                   b"Content-Disposition: attachment; "
                   b"filename*=utf-8''J%C3%B6rg.png"]
        rfc2047 = [b'Content-Type: image/png',
                   b'Content-Transfer-Encoding: base64',
                   b'Content-Disposition: attachment; '
                   b'filename="=?iso-8859-1?q?J=F6rg2.png?="']
        msg, res = self.scrub(multipart_raw([png_part(rfc2231),
                                             png_part(rfc2047)]))
        # The notice shows the decoded names (the list charset is us-ascii,
        # so the umlauts become '?') and the file names keep only word
        # characters.
        self.assertEqual(sorted(os.path.basename(n)
                                for n, c in self.stored()),
                         ['Jrg.png', 'Jrg2.png'])
        self.assertIn(b'Name: J?rg.png\n', self.body(msg))

    def test_extension_without_a_file_name_is_python_2s_first(self):
        for ctype, ext in (('text/html', '.htm'), ('image/jpeg', '.jpe'),
                           ('application/msword', '.dot'),
                           ('image/tiff', '.tif'),
                           ('application/vnd.ms-excel', '.xlb'),
                           ('image/png', '.png')):
            self.assertEqual(self.Scrubber.guess_extension(ctype, ''), ext)
        # An extension of the type is still trusted.
        self.assertEqual(self.Scrubber.guess_extension('text/html', '.html'),
                         '.html')

    def test_filename_extension_is_kept_when_configured(self):
        self.patch(self.mm_cfg, 'SCRUBBER_USE_ATTACHMENT_FILENAME_EXTENSION',
                   True)
        hdrs = [b'Content-Type: application/octet-stream',
                b'Content-Transfer-Encoding: base64',
                b'Content-Disposition: attachment; filename="x.weird"']
        self.scrub(multipart_raw([png_part(hdrs)]))
        self.assertEqual([os.path.basename(n) for n, c in self.stored()],
                         ['attachment.weird'])

    def test_description_is_decoded_into_the_charset_of_the_list(self):
        hdrs = PNG_HEADERS + [b'Content-Description: =?utf-8?q?J=C3=B6rg?=']
        raw = multipart_raw([text_part(b'hi\n', b'utf-8'), png_part(hdrs)])
        # The English list cannot show the umlaut.
        msg, res = self.scrub(raw)
        self.assertIn(b'Desc: J?rg\n', self.body(msg))

    def test_description_in_a_german_list(self):
        mlist = self.speak('de')
        hdrs = PNG_HEADERS + [b'Content-Description: =?utf-8?q?J=C3=B6rg?=']
        raw = multipart_raw([text_part(b'hi\n', b'iso-8859-1'),
                             png_part(hdrs)])
        msg, res = self.scrub(raw, mlist=mlist)
        self.assertIn(b'Beschreibung: J\xf6rg\n', self.body(msg))

    def test_attached_text_without_a_charset_is_stored(self):
        raw = multipart_raw([
            text_part(b'body\n', b'us-ascii'),
            ([b'Content-Type: text/plain',
              b'Content-Disposition: attachment'],
             b'plain data\n')])
        msg, res = self.scrub(raw)
        self.assertIn(b'An embedded and charset-unspecified text was '
                      b'scrubbed...\nName: not available\nURL: <',
                      self.body(msg))
        self.assertEqual([c for n, c in self.stored()], [b'plain data\n'])

    def test_attached_text_with_disposition_parameters_is_not_stored(self):
        # Only a bare "attachment" disposition is recognised.
        raw = multipart_raw([
            text_part(b'body\n', b'us-ascii'),
            ([b'Content-Type: text/plain',
              b'Content-Disposition: attachment; filename="n.txt"'],
             b'plain data\n')])
        msg, res = self.scrub(raw)
        self.assertEqual(self.body(msg), b'body\n' + SEP + b'plain data\n')
        self.assertEqual(self.stored(), [])

    def test_attached_text_with_a_charset_stays_in_the_body(self):
        raw = multipart_raw([
            text_part(b'body\n', b'us-ascii'),
            ([b'Content-Type: text/plain; charset=us-ascii',
              b'Content-Disposition: attachment; filename="n.txt"'],
             b'kept\n')])
        msg, res = self.scrub(raw)
        self.assertEqual(self.body(msg), b'body\n' + SEP + b'kept\n')
        self.assertEqual(self.stored(), [])

    def test_embedded_message_is_stored_and_described(self):
        inner = (b'From: in@example.com\nSubject: Inner J\xc3\xb6rg\n'
                 b'Date: Mon, 16 Jan 2023 10:00:00 +0000\n\ninner body\n')
        raw = multipart_raw([text_part(b'body\n', b'us-ascii'),
                             ([b'Content-Type: message/rfc822'], inner)])
        msg, res = self.scrub(raw)
        payload = self.body(msg)
        self.assertIn(b'An embedded message was scrubbed...\n'
                      b'From: in@example.com\n', payload)
        self.assertIn(b'Date: Mon, 16 Jan 2023 10:00:00 +0000\n', payload)
        [(name, content)] = self.stored()
        self.assertEqual(name, self.first_guess(name, 'message/rfc822'))
        self.assertIn(b'inner body', content)

    def test_empty_part_is_skipped(self):
        raw = multipart_raw([text_part(b'body\n', b'us-ascii'),
                             ([b'Content-Type: image/png'], b'')])
        msg, res = self.scrub(raw)
        self.assertEqual(self.body(msg), b'body\n')
        self.assertEqual(self.stored(), [])

    def test_nested_multipart_is_flattened(self):
        inner = multipart_raw([text_part(b'inner\n', b'us-ascii'),
                               png_part()],
                              ctype=b'multipart/alternative')
        inner_body = inner.split(b'\n\n', 1)[1]
        inner_ct = b'multipart/alternative; boundary="BOUNDARY"'
        raw = (b'Subject: s\nMessage-ID: <n@x>\nDate: Sun, 15 Jan 2023 '
               b'10:00:00 +0000\nMIME-Version: 1.0\nContent-Type: '
               b'multipart/mixed; boundary="OUTER"\n\n--OUTER\n'
               b'Content-Type: text/plain; charset=us-ascii\n\nouter\n'
               b'--OUTER\nContent-Type: ' + inner_ct + b'\n\n' +
               inner_body + b'--OUTER--\n')
        msg, res = self.scrub(raw)
        payload = self.body(msg)
        self.assertEqual(payload.count(SEP), 2)
        self.assertIn(b'inner\n', payload)
        self.assertEqual(len(self.stored()), 1)



class ScrubberHtmlTest(ScrubberTestCase):
    HTML = b'<b>Hi</b>\t<i>J\xc3\xb6rg</i>\n'

    def html_message(self, charset=b'utf-8'):
        return multipart_raw([
            text_part(b'plain\n', b'us-ascii'),
            ([b'Content-Type: text/html; charset=' + charset,
              b'Content-Transfer-Encoding: 8bit'], self.HTML)])

    def test_default_sanitizer_escapes_and_stores_the_html(self):
        msg, res = self.scrub(self.html_message())
        self.assertIn(b'An HTML attachment was scrubbed...\nURL: <',
                      self.body(msg))
        [(name, content)] = self.stored()
        self.assertEqual(name, self.first_guess(name, 'text/html'))
        self.assertEqual(
            content,
            b'<tt>\n&lt;b&gt;Hi&lt;/b&gt;&nbsp;&nbsp;&nbsp;'
            b'&lt;i&gt;J\xc3\xb6rg&lt;/i&gt;<br>\n\n</tt>\n')

    def test_sanitizer_zero_removes_inner_html(self):
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER', 0)
        msg, res = self.scrub(self.html_message())
        self.assertIn(b'HTML attachment scrubbed and removed',
                      self.body(msg))
        self.assertEqual(self.stored(), [])

    def test_sanitizer_zero_discards_a_message_that_is_html(self):
        from Mailman.Errors import DiscardMessage
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER', 0)
        raw = mime_raw([], self.HTML, b'text/html; charset=utf-8', b'8bit')
        self.assertRaises(DiscardMessage, self.scrub, raw)

    def test_sanitizer_two_keeps_html_in_the_body(self):
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER', 2)
        msg, res = self.scrub(self.html_message())
        # The HTML is converted to the charset of the first text part.
        self.assertEqual(self.body(msg), b'plain\n' + SEP +
                         self.HTML.replace(b'\xc3\xb6', b'?'))
        self.assertEqual(self.stored(), [])

    def test_sanitizer_three_stores_the_html_unescaped(self):
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER', 3)
        msg, res = self.scrub(self.html_message())
        [(name, content)] = self.stored()
        self.assertEqual(name, self.first_guess(name, 'text/html'))
        self.assertEqual(content, self.HTML)
        self.assertIn(b'An HTML attachment was scrubbed...', self.body(msg))

    def test_sanitizer_command_filters_the_html(self):
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER',
                   'tr a-z A-Z < %(filename)s')
        msg, res = self.scrub(self.html_message())
        [(name, content)] = self.stored()
        self.assertTrue(name.endswith('attachment.txt'), name)
        self.assertEqual(content, b'<B>HI</B>\t<I>J\xc3\xb6RG</I>\n')
        # No temporary file is left behind.
        self.assertEqual(len(self.stored()), 1)

    def test_failing_sanitizer_command_is_logged(self):
        self.patch(self.mm_cfg, 'ARCHIVE_HTML_SANITIZER',
                   'false %(filename)s')
        msg, res = self.scrub(self.html_message())
        [(name, content)] = self.stored()
        self.assertEqual(content, b'')
        self.assertIn('HTML sanitizer exited with non-zero status',
                      self.error_log())



class ScrubberExtensionOrderTest(ScrubberTestCase):
    """Which extension a nameless attachment gets, asked of Scrubber in
    processes with different string hashes."""

    SEEDS = range(10)
    TYPES = ('text/html', 'message/rfc822')

    def guesses(self):
        code = ('from Mailman.Handlers import Scrubber\n'
                'print(" ".join(Scrubber.guess_extension(t, "") '
                'for t in %r))' % (self.TYPES,))
        found = set()
        for seed in self.SEEDS:
            env = dict(os.environ, PYTHONHASHSEED=str(seed),
                       PYTHONPATH=os.pathsep.join(sys.path))
            out = subprocess.check_output([sys.executable, '-c', code],
                                          env=env)
            found.add(out.decode('ascii').strip())
        return found

    def test_extension_is_the_same_whatever_the_hashes(self):
        # On Python 2 mimetypes kept its tables in dicts, so the first
        # extension for a type followed the hash seed.
        self.assertEqual(len(self.guesses()), 1)



class DecorateTestCase(MessageTestCase):
    HEADER = u'--- head ---\n'
    FOOTER = u'--- foot ---\n'

    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Handlers import Decorate
        self.Decorate = Decorate
        self.mlist = self.make_list()

    def decorate(self, raw, header=b'', footer=b'', msgdata=None, lang=None):
        mlist = self.mlist
        if lang:
            self.speak(lang)
        # The list holds its attributes as text: bytes in its charset,
        # with what does not decode kept as surrogate escapes.
        from Mailman import Utils
        charset = Utils.GetCharSet(mlist.preferred_language)
        mlist.msg_header = header.decode(charset, 'surrogateescape')
        mlist.msg_footer = footer.decode(charset, 'surrogateescape')
        msg = self.parse(raw)
        res = self.Decorate.process(mlist, msg, msgdata or {})
        self.assertIsNone(res)
        return msg

    def plain(self, body, charset, cte=b'8bit'):
        return mime_raw([], body, b'text/plain; charset=' + charset, cte)



class DecorateSelectionTest(DecorateTestCase):
    def test_digest_and_nodecorate_messages_are_not_decorated(self):
        raw = self.plain(b'body\n', b'us-ascii')
        for key in ('isdigest', 'nodecorate'):
            msg = self.decorate(raw, b'head\n', b'foot\n', {key: 1})
            self.assertEqual(msg.as_bytes(), raw)

    def test_decorated_control(self):
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'), b'head\n',
                            b'foot\n', {'other': 1})
        self.assertEqual(msg.get_payload(decode=True),
                         b'head\nbody\nfoot\n')

    def test_empty_and_blank_templates_leave_the_message_alone(self):
        raw = self.plain(b'body\n', b'us-ascii')
        msg = self.decorate(raw, b'', b' \n\t\n')
        self.assertEqual(msg.as_bytes(), raw)

    def test_header_only_and_footer_only(self):
        raw = self.plain(b'body\n', b'us-ascii')
        self.assertEqual(self.decorate(raw, b'head\n').get_payload(),
                         'head\nbody\n')
        self.assertEqual(self.decorate(raw, b'', b'foot\n').get_payload(),
                         'body\nfoot\n')

    def test_missing_final_newline_gets_one_before_the_footer(self):
        msg = self.decorate(self.plain(b'body', b'us-ascii'), b'head\n',
                            b'foot\n')
        self.assertEqual(msg.get_payload(), 'head\nbody\nfoot\n')

    def test_template_without_final_newline_gets_one(self):
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'), b'head',
                            b'foot')
        self.assertEqual(msg.get_payload(), 'head\nbody\nfoot\n')

    def test_variables_are_interpolated(self):
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'),
                            b'%(real_name)s %(list_name)s %(host_name)s\n',
                            b'%(unknown)s|%(description)s|\n')
        self.assertEqual(
            msg.get_payload(),
            'U u localhost.localdomain\nbody\n%(unknown)s||\n')

    def test_trailing_spaces_are_stripped_but_not_of_a_signature_mark(self):
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'), b'head  \n',
                            b'-- \nfoot   \n')
        self.assertEqual(msg.get_payload(), 'head\nbody\n-- \nfoot\n')

    def test_bad_template_is_logged_and_used_as_is(self):
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'), b'', b'100%\n')
        self.assertEqual(msg.get_payload(), 'body\n100%\n')
        self.assertIn('Exception while calculating non-digest footer',
                      self.error_log())

    def test_dollar_strings(self):
        self.mlist.use_dollar_strings = 1
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'),
                            b'$real_name / ${list_name}\n')
        self.assertEqual(msg.get_payload(), 'U / u\nbody\n')

    def test_personalisation_data_for_a_member(self):
        self.mlist.addNewMember('member@example.com', realname='Joe')
        msg = self.decorate(
            self.plain(b'body\n', b'us-ascii'), b'',
            b'%(user_address)s|%(user_delivered_to)s|%(user_name)s|'
            b'%(user_language)s\n',
            {'personalize': 1, 'recips': ['Member@Example.COM']})
        self.assertEqual(
            msg.get_payload(),
            'body\nmember@example.com|member@example.com|Joe|en\n')

    def test_personalisation_name_is_in_the_language_charset(self):
        self.speak('de')
        self.mlist.addNewMember('member@example.com', realname=JOERG_TEXT,
                                language='de')
        msg = self.decorate(
            self.plain(b'body\n', b'us-ascii'), b'', b'%(user_name)s\n',
            {'personalize': 1, 'recips': ['member@example.com']})
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(msg.get_payload(decode=True),
                         b'body\n' + JOERG_LATIN1 + b'\n')

    def test_personalisation_for_a_non_member_adds_no_data(self):
        msg = self.decorate(
            self.plain(b'body\n', b'us-ascii'), b'',
            b'%(user_address)s|%(user_name)s\n',
            {'personalize': 1, 'recips': ['gone@example.com']})
        self.assertEqual(msg.get_payload(),
                         'body\ngone@example.com|%(user_name)s\n')

    def test_decoration_data_is_interpolated(self):
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'), b'',
                            b'%(extra)s\n',
                            {'decoration-data': {'extra': 'E'}})
        self.assertEqual(msg.get_payload(), 'body\nE\n')



class DecoratePlainCharsetTest(DecorateTestCase):
    """Header and footer charsets that differ from the body's."""

    def test_ascii_templates_keep_the_body_charset_alone(self):
        msg = self.decorate(self.plain(JOERG_UTF8 + b'\n', b'utf-8'),
                            b'head\n', b'foot\n')
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertEqual(msg['content-transfer-encoding'], 'base64')
        self.assertEqual(msg.get_payload(decode=True),
                         b'head\n' + JOERG_UTF8 + b'\nfoot\n')

    def test_non_ascii_footer_of_an_english_list_loses_its_characters(self):
        # The footer is read as us-ascii, ignoring what does not fit.
        msg = self.decorate(self.plain(JOERG_UTF8 + b'\n', b'utf-8'),
                            b'', JOERG_UTF8 + b'\n')
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertEqual(msg.get_payload(decode=True),
                         JOERG_UTF8 + b'\nJrg\n')

    def test_utf8_body_in_an_english_list_stays_utf8(self):
        msg = self.decorate(self.plain(JOERG_UTF8 + b'\n', b'utf-8'),
                            b'', b'foot\n')
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertEqual(msg.get_payload(decode=True),
                         JOERG_UTF8 + b'\nfoot\n')

    def test_latin1_footer_in_a_german_list_turns_utf8_body_into_latin1(self):
        msg = self.decorate(self.plain(JOERG_UTF8 + b'\n', b'utf-8'),
                            b'', JOERG_LATIN1 + b'\n', lang='de')
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(msg.get_payload(decode=True),
                         JOERG_LATIN1 + b'\n' + JOERG_LATIN1 + b'\n')

    def test_latin1_body_and_footer_in_a_german_list(self):
        msg = self.decorate(self.plain(JOERG_LATIN1 + b'\n', b'iso-8859-1'),
                            b'', JOERG_LATIN1 + b'\n', lang='de')
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(msg['content-transfer-encoding'], 'quoted-printable')
        self.assertEqual(msg.get_payload(decode=True),
                         JOERG_LATIN1 + b'\n' + JOERG_LATIN1 + b'\n')

    def test_text_the_list_charset_cannot_hold_keeps_the_body_charset(self):
        body = u'ж\n'.encode('utf-8')
        msg = self.decorate(self.plain(body, b'utf-8'), b'',
                            JOERG_LATIN1 + b'\n', lang='de')
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertEqual(msg.get_payload(decode=True),
                         body + JOERG_UTF8 + b'\n')

    def test_iso2022jp_body_and_eucjp_footer_in_a_japanese_list(self):
        msg = self.decorate(self.plain(KONN_JIS + b'\n', b'iso-2022-jp',
                                       b'7bit'),
                            b'', KONN_EUCJP + b'\n', lang='ja')
        self.assertEqual(msg.get_content_charset(), 'iso-2022-jp')
        self.assertEqual(msg.get_payload(decode=True),
                         KONN_JIS + b'\n' + KONN_JIS + b'\n')

    def test_eucjp_body_in_a_japanese_list(self):
        msg = self.decorate(self.plain(KONN_EUCJP + b'\n', b'euc-jp'),
                            b'', b'ascii footer\n', lang='ja')
        self.assertEqual(msg.get_content_charset(), 'iso-2022-jp')
        self.assertEqual(msg.get_payload(decode=True),
                         KONN_JIS + b'\nascii footer\n')

    def test_quoted_printable_and_base64_bodies_are_decoded(self):
        body = b'J=C3=B6rg\n'
        msg = self.decorate(self.plain(body, b'utf-8', b'quoted-printable'),
                            b'', b'foot\n')
        self.assertEqual(msg.get_payload(decode=True),
                         JOERG_UTF8 + b'\nfoot\n')
        msg = self.decorate(self.plain(b'SsO2cmcK\n', b'utf-8', b'base64'),
                            b'', b'foot\n')
        self.assertEqual(msg.get_payload(decode=True),
                         JOERG_UTF8 + b'\nfoot\n')

    def test_format_flowed_parameters_survive(self):
        raw = mime_raw([], b'a \nb\n',
                       b'text/plain; charset=us-ascii; format=flowed; '
                       b'delsp=yes', b'7bit')
        msg = self.decorate(raw, b'', b'foot\n')
        self.assertEqual(msg.get_param('format'), 'flowed')
        self.assertEqual(msg.get_param('delsp'), 'yes')

    def test_unicode_in_a_template_variable(self):
        # A text value (e.g. a decoded name) makes the whole footer text.
        msg = self.decorate(self.plain(b'body\n', b'us-ascii'), b'',
                            b'%(name)s\n',
                            {'decoration-data': {'name': JOERG_TEXT}},
                            lang='de')
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(msg.get_payload(decode=True),
                         b'body\n' + JOERG_LATIN1 + b'\n')

    def test_unknown_body_charset_wraps_the_message(self):
        msg = self.decorate(self.plain(b'body\n', b'no-such-charset'),
                            b'head\n', b'foot\n')
        self.assertEqual(msg.get_content_type(), 'multipart/mixed')
        self.assertEqual(self.parts(msg),
                         [('multipart/mixed', None),
                          ('text/plain', 'us-ascii'),
                          ('text/plain', 'no-such-charset'),
                          ('text/plain', 'us-ascii')])

    def test_undecodable_body_wraps_the_message(self):
        msg = self.decorate(self.plain(b'bad \xff\n', b'utf-8'), b'head\n',
                            b'foot\n')
        self.assertEqual(msg.get_content_type(), 'multipart/mixed')
        self.assertEqual(len(msg.get_payload()), 3)



class DecorateMimeTest(DecorateTestCase):
    def test_multipart_mixed_gets_header_and_footer_parts(self):
        raw = multipart_raw([text_part(JOERG_UTF8 + b'\n', b'utf-8')])
        msg = self.decorate(raw, b'head\n', b'foot\n')
        self.assertEqual(self.parts(msg),
                         [('multipart/mixed', None),
                          ('text/plain', 'us-ascii'),
                          ('text/plain', 'utf-8'),
                          ('text/plain', 'us-ascii')])
        head, body, foot = msg.get_payload()
        self.assertEqual(head.get_payload(), 'head\n')
        self.assertEqual(foot.get_payload(), 'foot\n')
        self.assertEqual(head['content-disposition'], 'inline')
        self.assertEqual(foot['content-disposition'], 'inline')

    def test_multipart_parts_use_the_list_charset(self):
        raw = multipart_raw([text_part(JOERG_UTF8 + b'\n', b'utf-8')])
        msg = self.decorate(raw, JOERG_LATIN1 + b'\n', JOERG_LATIN1 + b'\n',
                            lang='de')
        head, body, foot = msg.get_payload()
        for part in (head, foot):
            self.assertEqual(part.get_content_charset(), 'iso-8859-1')
            self.assertEqual(part.get_payload(decode=True),
                             JOERG_LATIN1 + b'\n')
        self.assertEqual(body.get_content_charset(), 'utf-8')

    def test_japanese_header_in_a_multipart(self):
        raw = multipart_raw([text_part(KONN_EUCJP + b'\n', b'euc-jp')])
        msg = self.decorate(raw, KONN_EUCJP + b'\n', b'', lang='ja')
        head = msg.get_payload()[0]
        self.assertEqual(head.get_content_charset(), 'iso-2022-jp')
        self.assertEqual(head.get_payload(decode=True), KONN_JIS + b'\n')

    def test_other_content_is_wrapped_in_a_multipart(self):
        raw = mime_raw([], b'<p>J\xc3\xb6rg</p>\n',
                       b'text/html; charset=utf-8', b'8bit')
        msg = self.decorate(raw, b'head\n', b'foot\n')
        self.assertEqual(msg.get_content_type(), 'multipart/mixed')
        self.assertEqual(msg['mime-version'], '1.0')
        head, inner, foot = msg.get_payload()
        self.assertEqual(inner.get_content_type(), 'text/html')
        self.assertEqual(inner.get_content_charset(), 'utf-8')
        self.assertEqual(inner.get_payload(decode=True),
                         b'<p>J\xc3\xb6rg</p>\n')
        self.assertEqual(head.get_payload(), 'head\n')
        self.assertEqual(foot.get_payload(), 'foot\n')

    def test_multipart_alternative_is_wrapped_whole(self):
        raw = multipart_raw([text_part(b'a\n', b'us-ascii')],
                            ctype=b'multipart/alternative')
        msg = self.decorate(raw, b'', b'foot\n')
        self.assertEqual(msg.get_content_type(), 'multipart/mixed')
        inner, foot = msg.get_payload()
        self.assertEqual(inner.get_content_type(), 'multipart/alternative')
        self.assertEqual(foot.get_payload(), 'foot\n')

    def test_message_without_mime_headers_is_wrapped_as_text(self):
        raw = mime_raw([], b'<p>x</p>\n', b'application/x-thing')
        msg = self.decorate(raw, b'', b'foot\n')
        inner = msg.get_payload()[0]
        self.assertEqual(inner.get_content_type(), 'application/x-thing')


if __name__ == '__main__':
    unittest.main()
