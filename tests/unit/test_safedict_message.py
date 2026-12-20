# -*- coding: utf-8 -*-
"""Mailman.SafeDict and Mailman.Message.

SafeDict and MsgSafeDict interpolate templates; Message.get_sender() and
get_senders() pick the author of a message; UserNotification and
OwnerNotification build the mails Mailman sends on its own and put them
into the virgin queue.  Messages are built with Mailman's own message
class from raw bytes, as the queue runners get them, and the email
package is imported only after Mailman's path set-up.
"""
from __future__ import print_function

import base64
import io
import pickle
import unittest

from mmtest.compat import text_type
from unit.base import UnitTestCase

JOERG_UTF8 = b'J\xc3\xb6rg'
JOERG_LATIN1 = b'J\xf6rg'
JOERG_TEXT = u'J\xf6rg'
KONN_EUCJP = b'\xa4\xb3\xa4\xf3'

# Header fields and how Python 2's Mailman wrote them at the top level of a
# message (None: as they are).  In a sub-part they are written as they are.
_DKIM = (b'DKIM-Signature: v=1; a=rsa-sha256; c=relaxed/relaxed; '
         b'd=example.com; s=20161025;\n        '
         b'h=mime-version:from:date:message-id:subject:to;\n        '
         b'bh=47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=;\n        '
         b'b=dGhpcyBpcyBub3QgYSByZWFsIHNpZ25hdHVyZSBidXQgaXQgaXMgbG9uZyBlb'
         b'm91Z2ggdG8gZm9sZA\n         4Rz9Xk1mPq2Wn3Bv5Lc6Td7Ye8Uf9Ig0Hh1Jj2'
         b'Kk3Ll4Mm5Nn6Oo7Pp8Qq9Rr0Ss==')
_DKIM_FOLDED = (
    b'DKIM-Signature: v=1; a=rsa-sha256; c=relaxed/relaxed; d=example.com;'
    b' s=20161025;\n h=mime-version:from:date:message-id:subject:to;\n'
    b' bh=47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU=;\n'
    b' b=dGhpcyBpcyBub3QgYSByZWFsIHNpZ25hdHVyZSBidXQgaXQgaXMgbG9uZyBlbm91'
    b'Z2ggdG8gZm9sZA\n 4Rz9Xk1mPq2Wn3Bv5Lc6Td7Ye8Uf9Ig0Hh1Jj2Kk3Ll4Mm5Nn6Oo7'
    b'Pp8Qq9Rr0Ss==')
_RECEIVED = (b'from mail-wr1-f54.google.com (mail-wr1-f54.google.com '
             b'[209.85.221.54]) by mx.example.com (Postfix) with ESMTPS id '
             b'4B1C2D3E4F for <list@example.com>; Mon, 2 Mar 2020 10:11:12 '
             b'+0000 (UTC)')
HEADER_SHAPES = [
    (b'Subject: a \n b', None),
    (b'Content-Type: text/plain;\n charset=us-ascii ', None),
    (b'X-A: a\n \n b', None),
    (b'In-Reply-To: <CAOx8RZ1W2a+3Lq8qXbQ7XUeVv7t1tYgR4b8yWkF0XZ1nQ5mA'
     b'@mail.gmail.com>', None),
    (b'Message-ID: <' + b'x' * 70 + b'@example.com>', None),
    (b'List-Unsubscribe: <https://lists.example.com/mailman/options/'
     b'somelist/someone%40example.com?unsub=1>, <mailto:somelist-request@'
     b'lists.example.com?subject=unsubscribe>',
     b'List-Unsubscribe: <https://lists.example.com/mailman/options/'
     b'somelist/someone%40example.com?unsub=1>,\n <mailto:somelist-request@'
     b'lists.example.com?subject=unsubscribe>'),
    (b'To: ' + b', '.join([b'user%d@example.com' % i for i in range(8)]),
     b'To: user0@example.com, user1@example.com, user2@example.com, '
     b'user3@example.com,\n user4@example.com, user5@example.com, '
     b'user6@example.com, user7@example.com'),
    (b'Cc: "Doe, John" <john.doe@example.com>, "Roe, Richard" '
     b'<richard.roe@example.com>,\n "Poe, Edgar" <edgar.poe@example.com>, '
     b'someone.else.entirely@example.org',
     b'Cc: "Doe, John" <john.doe@example.com>, "Roe,\n Richard" '
     b'<richard.roe@example.com>, \n "Poe, Edgar" <edgar.poe@example.com>, '
     b'someone.else.entirely@example.org'),
    (b'Received: ' + _RECEIVED,
     b'Received: from mail-wr1-f54.google.com (mail-wr1-f54.google.com\n'
     b' [209.85.221.54]) by mx.example.com (Postfix) with ESMTPS id '
     b'4B1C2D3E4F for\n <list@example.com>; Mon, 2 Mar 2020 10:11:12 '
     b'+0000 (UTC)'),
    (b'Received: from mail-wr1-f54.google.com (mail-wr1-f54.google.com '
     b'[209.85.221.54])\n\tby mx.example.com (Postfix) with ESMTPS id '
     b'4B1C2D3E4F\n\tfor <list@example.com>; Mon, 2 Mar 2020 10:11:12 '
     b'+0000 (UTC)',
     b'Received: from mail-wr1-f54.google.com (mail-wr1-f54.google.com\n'
     b' [209.85.221.54])\n by mx.example.com (Postfix) with ESMTPS id '
     b'4B1C2D3E4F\n for <list@example.com>; Mon, 2 Mar 2020 10:11:12 '
     b'+0000 (UTC)'),
    (b'References: ' + b' '.join([b'<msg%d.abcdefghij@example.com>' % i
                                  for i in range(6)]),
     b'References: <msg0.abcdefghij@example.com> '
     b'<msg1.abcdefghij@example.com>\n <msg2.abcdefghij@example.com> '
     b'<msg3.abcdefghij@example.com>\n <msg4.abcdefghij@example.com> '
     b'<msg5.abcdefghij@example.com>'),
    (_DKIM, _DKIM_FOLDED),
    (b'Content-Type: text/plain; charset="us-ascii"; '
     b'name="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.txt"',
     b'Content-Type: text/plain; charset="us-ascii";\n '
     b'name="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.txt"'),
    (b'Subject: ' + b' '.join([b'word%d' % i for i in range(20)]),
     b'Subject: word0 word1 word2 word3 word4 word5 word6 word7 word8 '
     b'word9 word10\n word11 word12 word13 word14 word15 word16 word17 '
     b'word18 word19'),
    (b'Subject: =?utf-8?q?J=C3=B6rg_aaaaaaaaaaaaaaaaaaaa?= '
     b'=?utf-8?q?bbbbbbbbbbbbbbbbbbbbbbbbbbb?= '
     b'=?utf-8?q?ccccccccccccccccccccc?=',
     b'Subject: =?utf-8?q?J=C3=B6rg_aaaaaaaaaaaaaaaaaaaa?=\n '
     b'=?utf-8?q?bbbbbbbbbbbbbbbbbbbbbbbbbbb?= '
     b'=?utf-8?q?ccccccccccccccccccccc?='),
    (b'Subject: =?utf-8?b?' + b'eHh4' * 20 + b'?=', None),
    (b'X-Token: ' + b'y' * 1200, None),
    (b'X-Token: a b ' + b'y' * 1200 + b' c',
     b'X-Token: a b\n ' + b'y' * 1200 + b'\n c'),
    (b'Subject: short\n ' + b'x ' * 45,
     b'Subject: short\n' + b' x' * 39 + b'\n' + b' x' * 6 + b' '),
    (b'Subject: ' + b'J\xc3\xb6rg ' * 20, None),
    (b'Subject: one two\n\tthree four', None),
    (b'X-Nul: a\x00b', None),
    (b'X-Empty:', b'X-Empty: '),
    (b'Subject:x', b'Subject: x'),
]



class MessageTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        import email
        import email.header
        from Mailman import Message, SafeDict, mm_cfg
        self.email = email
        self.Message = Message
        self.SafeDict = SafeDict
        self.mm_cfg = mm_cfg

    def parse(self, raw):
        if isinstance(raw, bytes):
            return self.Message.message_from_bytes(raw)
        return self.Message.message_from_string(raw)

    def subject(self, msg):
        """The subject as it goes on the wire.

        UserNotification keeps the subject as a Header object.
        """
        self.assertIsInstance(msg['subject'], self.email.header.Header)
        return msg['subject'].encode()



class SafeDictTest(MessageTestCase):
    def setUp(self):
        MessageTestCase.setUp(self)
        self.d = self.SafeDict.SafeDict({'a': 'x', 'n': JOERG_TEXT,
                                         'b': JOERG_UTF8})

    def test_known_keys_are_interpolated(self):
        self.assertEqual(self.d.interpolate('%(a)s-%(a)s'), 'x-x')

    def test_unknown_keys_are_left_in_the_template(self):
        self.assertEqual(self.d.interpolate('%(a)s %(missing)s'),
                         'x %(missing)s')

    def test_unknown_key_that_is_not_a_string_is_marked(self):
        self.assertEqual(self.d[3], '<Missing key: 3>')

    def test_text_value_makes_the_result_text(self):
        res = self.d.interpolate('%(a)s %(n)s')
        self.assertEqual(res, u'x J\xf6rg')
        self.assertIsInstance(res, text_type)

    def test_bytes_value_shows_up_as_its_repr(self):
        # Templates and values are text; _() and Utils.findtext decode
        # byte string values before they interpolate.  A bytes value that
        # a caller forgot to decode shows up as b'...' in the result.
        res = self.d.interpolate('%(a)s %(b)s')
        self.assertEqual(res, u"x b'J\\xc3\\xb6rg'")
        self.assertIsInstance(res, text_type)

    def test_bytes_template_is_an_error(self):
        # The keys of a bytes template are bytes, which are never found,
        # and the text that marks a missing key cannot go into bytes.
        for template in (b'%(a)s', b'J\xc3\xb6 %(n)s', b'J\xf6 %(b)s'):
            self.assertRaises(TypeError, self.d.interpolate, template)

    def test_non_ascii_text_template(self):
        self.assertEqual(self.d.interpolate(u'%(a)s \xf6'), u'x \xf6')

    def test_bad_format_is_an_error(self):
        self.assertRaises(TypeError, self.d.interpolate, '%(a)d')

    def test_update_and_copy_behave_like_a_dictionary(self):
        self.d.update({'c': 'y'})
        self.assertEqual(self.d['c'], 'y')
        self.assertEqual(sorted(self.d.keys()), ['a', 'b', 'c', 'n'])



class MsgSafeDictTest(MessageTestCase):
    def make(self, raw, extra=None):
        return self.SafeDict.MsgSafeDict(self.parse(raw), extra)

    def test_msg_keys_read_headers(self):
        d = self.make('Subject: hi\nFrom: A@B.org\n\nbody',
                      {'x': '1'})
        self.assertEqual(d['msg_subject'], 'hi')
        self.assertEqual(d['msg_from'], 'A@B.org')
        # Header names are not case sensitive for the lookup.
        self.assertEqual(d['msg_SUBJECT'], 'hi')
        self.assertEqual(d['x'], '1')

    def test_missing_header_is_not_available(self):
        d = self.make('Subject: hi\n\nbody')
        self.assertEqual(d['msg_to'], 'n/a')
        self.assertEqual(d['allmsg_to'], 'n/a')

    def test_allmsg_keys_join_every_occurrence(self):
        d = self.make('Received: one\nReceived: two\n\nbody')
        self.assertEqual(d['allmsg_received'], 'one, two')

    def test_unknown_plain_key_is_kept(self):
        d = self.make('Subject: hi\n\nbody')
        self.assertEqual(d['other'], '%(other)s')

    def test_encoded_header_is_not_decoded(self):
        d = self.make('Subject: =?utf-8?b?w7Y=?=\n\nbody')
        self.assertEqual(d['msg_subject'], '=?utf-8?b?w7Y=?=')
        self.assertEqual(d.interpolate('%(msg_subject)s'), '=?utf-8?b?w7Y=?=')

    def test_raw_8bit_header_comes_back_as_the_bytes_it_was(self):
        # The raw bytes are kept as surrogate escapes.
        for raw in (JOERG_UTF8, JOERG_LATIN1):
            d = self.make(b'Subject: ' + raw + b'\n\nbody')
            text = raw.decode('ascii', 'surrogateescape')
            self.assertEqual(d['msg_subject'], text)
            self.assertIsInstance(d['msg_subject'], text_type)
            self.assertEqual(d.interpolate('[%(msg_subject)s]'),
                             u'[' + text + u']')

    def test_raw_8bit_header_in_a_text_template_keeps_the_bytes(self):
        d = self.make(b'Subject: ' + JOERG_UTF8 + b'\n\nb')
        res = d.interpolate(u'%(msg_subject)s \xf6')
        self.assertEqual(res, u'J\udcc3\udcb6rg \xf6')

    def test_ascii_header_in_a_text_template_gives_text(self):
        d = self.make('Subject: hi\n\nb')
        res = d.interpolate(u'%(msg_subject)s \xf6')
        self.assertEqual(res, u'hi \xf6')
        self.assertIsInstance(res, text_type)



class GetSenderTest(MessageTestCase):
    def test_from_header_is_lowercased(self):
        msg = self.parse('From: A@B.Example\n\nb')
        self.assertEqual(msg.get_sender(), 'a@b.example')
        self.assertEqual(msg.get_sender(preserve_case=1), 'A@B.Example')

    def test_display_name_is_dropped(self):
        for name in (b'"Doe, J\xf6rg"', b'J\xc3\xb6rg',
                     b'=?utf-8?b?SsO2cmc=?='):
            msg = self.parse(b'From: ' + name + b' <JD@Y.org>\n\nb')
            self.assertEqual(msg.get_sender(), 'jd@y.org', name)
            self.assertEqual(msg.get_sender(preserve_case=1), 'JD@Y.org')

    def test_result_is_a_native_string(self):
        msg = self.parse(b'From: J\xc3\xb6rg <a@b.c>\n\nb')
        self.assertIsInstance(msg.get_sender(), str)

    def test_non_ascii_address_is_returned_bytewise(self):
        # The raw bytes are kept as surrogate escapes; only ASCII letters
        # are lowercased.
        msg = self.parse(b'From: J\xc3\x96@Y.org\n\nb')
        self.assertEqual(msg.get_sender(), u'j\udcc3\udc96@y.org')

    def test_only_ascii_letters_are_lowercased(self):
        # As Python 2 lowercased the bytes: the Kelvin sign is not taken
        # for a K, nor U+0130 for an I.
        msg = self.parse('\nb')
        msg['From'] = u'A\u212aB\u0130@X.Org'
        msg['Sender'] = u'\u212aelvin@Example.ORG'
        self.assertEqual(msg.get_sender(), u'a\u212ab\u0130@x.org')
        self.assertEqual(msg.get_senders(), [u'a\u212ab\u0130@x.org',
                                             u'\u212aelvin@example.org'])
        self.assertEqual(msg.get_sender(preserve_case=1),
                         u'A\u212aB\u0130@X.Org')

    def test_raw_8bit_display_name_with_a_comma(self):
        msg = self.parse(b'From: "D\xc3\xb6e, J" <JD@Y.org>, b@c.d\n\nb')
        self.assertEqual(msg.get_sender(), 'jd@y.org')
        self.assertEqual(msg.get_senders(), ['jd@y.org', 'b@c.d'])

    def test_comments_and_empty_headers_are_tolerated(self):
        msg = self.parse(b'From: a@b.c (Doe, J)\nSender: s@x\n\nb')
        self.assertEqual(msg.get_sender(), 'a@b.c')
        self.assertEqual(msg.get_senders(), ['a@b.c', 's@x'])
        msg = self.parse(b'From: Joerg <a@b.c> (c, d)\n\nb')
        self.assertEqual(msg.get_sender(), 'a@b.c')
        self.assertEqual(msg.get_senders(), ['a@b.c'])
        msg = self.parse(b'From:\nSender: s@x\n\nb')
        self.assertEqual(msg.get_sender(), 's@x')
        self.assertEqual(msg.get_senders(), ['s@x'])

    def test_from_wins_over_sender_by_default(self):
        msg = self.parse('Sender: S@X.org\nFrom: f@y.org\n\nb')
        self.assertEqual(msg.get_sender(), 'f@y.org')

    def test_envelope_sender_option_prefers_sender(self):
        msg = self.parse('Sender: S@X.org\nFrom: f@y.org\n\nb')
        self.assertEqual(msg.get_sender(use_envelope=1), 's@x.org')
        self.patch(self.mm_cfg, 'USE_ENVELOPE_SENDER', 1)
        self.assertEqual(msg.get_sender(), 's@x.org')
        self.assertEqual(msg.get_sender(use_envelope=0), 'f@y.org')

    def test_empty_from_falls_back_to_sender(self):
        msg = self.parse('From:\nSender: s@x.org\n\nb')
        self.assertEqual(msg.get_sender(), 's@x.org')

    def test_only_the_first_address_of_a_header_counts(self):
        msg = self.parse('From: a@b.c,\n d@e.f\n\nb')
        self.assertEqual(msg.get_sender(), 'a@b.c')
        msg = self.parse('From: a@b.c\nFrom: z@z.z\n\nb')
        self.assertEqual(msg.get_sender(), 'a@b.c')

    def test_a_header_without_an_address_is_the_value(self):
        self.assertEqual(self.parse('From: nobody\n\nb').get_sender(),
                         'nobody')

    def test_unixfrom_is_the_last_resort(self):
        msg = self.parse('From:\nSender:\n\nb')
        msg.set_unixfrom('From Joe@x.org Mon Jan  1 00:00:00 2001')
        self.assertEqual(msg.get_sender(), 'joe@x.org')
        self.assertEqual(msg.get_sender(preserve_case=1), 'Joe@x.org')

    def test_nothing_at_all_is_an_empty_string(self):
        self.assertEqual(self.parse('\nb').get_sender(), '')



class GetSendersTest(MessageTestCase):
    def test_default_order(self):
        msg = self.parse('Sender: S@X.org\nReply-To: r@y.org\n'
                         'From: F@Z.org\n\nb')
        msg.set_unixfrom('From U@u.org Mon Jan  1 00:00:00 2001')
        self.assertEqual(msg.get_senders(),
                         ['f@z.org', 'u@u.org', 'r@y.org', 's@x.org'])
        self.assertEqual(msg.get_senders(preserve_case=1),
                         ['F@Z.org', 'U@u.org', 'r@y.org', 'S@X.org'])

    def test_header_order_can_be_given(self):
        msg = self.parse('Sender: s@x.org\nFrom: f@z.org\n\nb')
        self.assertEqual(msg.get_senders(headers=('sender', 'from')),
                         ['s@x.org', 'f@z.org'])

    def test_every_address_and_every_header_occurrence(self):
        msg = self.parse('From: a@b.c,\n d@e.f\nFrom: z@z.z\n\nb')
        self.assertEqual(msg.get_senders(), ['a@b.c', 'd@e.f', 'z@z.z'])

    def test_display_names_in_any_encoding_are_dropped(self):
        msg = self.parse(b'From: J\xc3\xb6rg <A@b.c>, "J\xf6rg" <D@e.f>, '
                         b'=?iso-8859-1?q?J=F6rg?= <G@h.i>\n\nb')
        self.assertEqual(msg.get_senders(), ['a@b.c', 'd@e.f', 'g@h.i'])

    def test_no_headers(self):
        self.assertEqual(self.parse('\nb').get_senders(), [])



class FilenameAndStringTest(MessageTestCase):
    def test_rfc2231_filename_is_text(self):
        msg = self.parse("Content-Disposition: attachment; "
                         "filename*=iso-8859-1''%F6.txt\n\nb")
        name = msg.get_filename()
        self.assertEqual(name, u'\xf6.txt')
        self.assertIsInstance(name, text_type)

    def test_unknown_charset_in_the_filename_gives_replacement_characters(self):
        msg = self.parse("Content-Disposition: attachment; "
                         "filename*=nosuchcs''%F6.txt\n\nb")
        self.assertEqual(msg.get_filename('dflt'), u'�.txt')

    def test_raw_8bit_filename_is_text_with_the_bytes(self):
        msg = self.parse(b'Content-Disposition: attachment; '
                         b'filename="J\xc3\xb6rg.txt"\n\nb')
        self.assertEqual(msg.get_filename(), u'J\udcc3\udcb6rg.txt')

    def test_raw_8bit_bytes_in_an_rfc2231_value(self):
        def filename(value):
            return self.parse(b'Content-Disposition: attachment; ' + value
                              + b'\n\nb').get_filename()
        self.assertEqual(filename(b"filename*=utf-8''J\xc3\xb6rg"),
                         u'J\xf6rg')
        self.assertEqual(filename(b"filename*=iso-8859-1''J\xf6rg%F6"),
                         u'J\xf6rg\xf6')
        self.assertEqual(filename(b"filename*=nosuch''J\xf6rg"),
                         u'J\ufffdrg')
        self.assertEqual(filename(b"filename*0*=utf-8''J\xc3; "
                                  b"filename*1*=\xb6%C3%B6"), u'J\xf6\xf6')
        msg = self.parse(b"Content-Type: text/plain; "
                         b"charset*=us-ascii''\xc3\xa4\n\nb")
        self.assertEqual(msg.get_content_charset('x'), 'x')
        msg = self.parse(b"Content-Type: multipart/mixed; "
                         b"boundary*=us-ascii''a\xc3\xa4b\n\nb")
        self.assertEqual(msg.get_boundary(), u'a\ufffd\ufffdb')

    def test_undecodable_rfc2231_filename_gives_replacement_characters(self):
        msg = self.parse("Content-Disposition: attachment; "
                         "filename*=utf-8''%FF.txt\n\nb")
        self.assertEqual(msg.get_filename(), u'\ufffd.txt')

    def test_content_charset(self):
        msg = self.parse(b'Content-Type: text/plain; charset="ISO-8859-1"'
                         b'\n\nb')
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        # A charset that is not ASCII is no charset.
        msg = self.parse(b'Content-Type: text/plain; charset="\xc3\xa4"'
                         b'\n\nb')
        self.assertIsNone(msg.get_content_charset())
        self.assertEqual(msg.get_content_charset('x'), 'x')
        msg = self.parse(b"Content-Type: text/plain; charset*=utf-8''%C3%A4"
                         b"\n\nb")
        self.assertEqual(msg.get_content_charset('x'), 'x')

    def test_plain_filename(self):
        msg = self.parse('Content-Disposition: attachment; '
                         'filename="a.txt"\n\nb')
        self.assertEqual(msg.get_filename(), 'a.txt')
        self.assertIsNone(self.parse('Subject: x\n\nb').get_filename())
        self.assertEqual(self.parse('Subject: x\n\nb').get_filename('d'), 'd')

    def test_as_string_mangles_from_lines_unless_told_not_to(self):
        msg = self.parse(b'Subject: x\nFrom: a@b.c\n\nFrom me\n.\n'
                         b'body \xc3\xb6\n')
        self.assertEqual(msg.as_string(),
                         u'Subject: x\nFrom: a@b.c\n\n>From me\n.\n'
                         u'body \udcc3\udcb6\n')
        self.assertEqual(msg.as_string(mangle_from_=False),
                         u'Subject: x\nFrom: a@b.c\n\nFrom me\n.\n'
                         u'body \udcc3\udcb6\n')
        self.assertIsInstance(msg.as_string(), text_type)
        self.assertEqual(msg.as_bytes(),
                         b'Subject: x\nFrom: a@b.c\n\nFrom me\n.\n'
                         b'body \xc3\xb6\n')
        self.assertEqual(msg.as_bytes(mangle_from_=True),
                         b'Subject: x\nFrom: a@b.c\n\n>From me\n.\n'
                         b'body \xc3\xb6\n')

    def test_as_string_with_the_unix_from_line(self):
        msg = self.parse('Subject: x\n\nb')
        self.assertTrue(msg.as_string(unixfrom=True).startswith(
            'From nobody '))

    def test_bytes_are_those_of_str(self):
        msg = self.parse(b'Subject: J\xc3\xb6rg\n\nFrom me\n')
        self.assertEqual(bytes(msg),
                         str(msg).encode('ascii', 'surrogateescape'))
        self.assertTrue(bytes(msg).startswith(b'From nobody '))
        self.assertTrue(bytes(msg).endswith(
            b'\nSubject: J\xc3\xb6rg\n\n>From me\n'))

    def test_repr_is_the_text_of_the_message_with_a_unix_from_line(self):
        msg = self.parse('Subject: x\n\nb')
        text = repr(msg)
        self.assertTrue(text.startswith('From nobody '))
        self.assertTrue(text.endswith('\nSubject: x\n\nb'))



class RoundTripTest(MessageTestCase):
    """A message parsed from bytes is flattened to the same bytes."""

    def check(self, raw, expected=None, plain=True):
        msg = self.parse(raw)
        if expected is None:
            expected = raw
        self.assertEqual(msg.as_bytes(), expected)
        text = msg.as_string(mangle_from_=False)
        self.assertIsInstance(text, text_type)
        self.assertEqual(text.encode('ascii', 'surrogateescape'), expected)
        if plain:
            # Parsed without Mailman's policy, which only changes how a
            # value that starts on a continuation line is stored.
            other = self.email.message_from_bytes(raw, self.Message.Message)
            self.assertIsInstance(other, self.Message.Message)
            self.assertEqual(other.as_bytes(), expected)
        return msg

    def test_value_starting_on_a_continuation_line(self):
        # Mailman's parsing functions keep the whitespace of the
        # continuation line, as Python 2 did; it shows where the value is
        # not refolded.
        signed = (b'Subject: x\nMIME-Version: 1.0\nContent-Type: '
                  b'multipart/signed; protocol="application/pgp-signature";'
                  b'\n micalg=pgp-sha256; boundary="BB"\n\n--BB\n%s\n\n'
                  b'signed body\n--BB\nContent-Type: '
                  b'application/pgp-signature\n\nSIG\n--BB--\n')
        attached = (b'Subject: x\nMIME-Version: 1.0\nContent-Type: '
                    b'multipart/mixed; boundary="BB"\n\n--BB\n'
                    b'Content-Type: message/rfc822\n\n%s\nSubject: inner'
                    b'\n\ninner body\n--BB--\n')
        for raw, top, sub in (
                (b'X-A:\n b', b'X-A: b', b'X-A:  b'),
                (b'References:\n <a>\n <b>', b'References: <a>\n <b>',
                 b'References:  <a>\n <b>')):
            self.check(raw + b'\nFrom: a@b.c\n\nbody\n',
                       top + b'\nFrom: a@b.c\n\nbody\n', plain=False)
            self.check(signed % raw, signed % sub, plain=False)
            self.check(attached % raw, attached % sub, plain=False)
            msg = self.Message.message_from_string(
                (signed % raw).decode('ascii'))
            self.assertEqual(msg.as_bytes(), signed % sub)
            msg = self.Message.message_from_binary_file(
                io.BytesIO(attached % raw))
            self.assertIsInstance(msg, self.Message.Message)
            self.assertEqual(msg.as_bytes(), attached % sub)

    def test_binary_file_keeps_line_ends(self):
        # message_from_binary_file() parses the bytes as
        # message_from_bytes() does: CRLF and lone CR in the body are
        # kept, and a lone CR does not start a line.  Header lines are
        # written with LF, as Python 2 wrote them.
        for raw, expected in (
                (b'From: a@b.c\nSubject: crlf\n\nline1\r\nline2\r\n', None),
                (b'From: a@b.c\nSubject: cr\n\nline1\rFrom y\nline2\n',
                 None),
                (b'From a@b Mon Jan  1 00:00:00 2001\r\nSubject: crlf\r\n'
                 b'\r\nline1\r\nx\rFrom y\r\n',
                 b'From a@b Mon Jan  1 00:00:00 2001\nSubject: crlf\n\n'
                 b'line1\r\nx\rFrom y\r\n')):
            if expected is None:
                expected = raw
            uf = raw.startswith(b'From ')
            msg = self.Message.message_from_binary_file(io.BytesIO(raw))
            self.assertIsInstance(msg, self.Message.Message)
            self.assertEqual(msg.as_bytes(unixfrom=uf), expected)
            self.assertEqual(
                self.Message.message_from_bytes(raw).as_bytes(unixfrom=uf),
                expected)
            self.assertEqual(self.Message.message_from_string(
                raw.decode('ascii')).as_bytes(unixfrom=uf), expected)

    def test_plain_ascii(self):
        self.check(b'From: a@b.c\nTo: d@e.f\nSubject: hi\n\nbody\n')

    def test_raw_8bit_header_and_body(self):
        self.check(b'From: J\xc3\xb6rg <a@b.c>\nSubject: J\xf6rg\n\n'
                   b'body \xc3\xb6\n\xff\n')

    def test_body_with_a_charset_and_8bit_is_not_recoded(self):
        for body in (b'J\xc3\xb6rg\n', b'J\xf6rg\n'):
            msg = self.check(b'Subject: x\nMIME-Version: 1.0\n'
                             b'Content-Type: text/plain; charset="utf-8"\n'
                             b'Content-Transfer-Encoding: 8bit\n\n' + body)
            # The body is the raw bytes, as surrogate escapes.
            self.assertEqual(msg.get_payload(),
                             body.decode('ascii', 'surrogateescape'))
            self.assertEqual(msg.get_payload(decode=True), body)

    def test_multipart_with_a_binary_base64_part(self):
        self.check(b'Subject: x\nMIME-Version: 1.0\n'
                   b'Content-Type: multipart/mixed; boundary="BB"\n\n'
                   b'pre\n--BB\nContent-Type: text/plain\n\nh\xc3\xb6\n'
                   b'--BB\nContent-Type: application/octet-stream\n'
                   b'Content-Transfer-Encoding: base64\n\n' +
                   base64.encodebytes(bytes(range(256))) + b'--BB--\nepi\n')

    def test_folded_headers_are_kept(self):
        self.check(b'Subject: one two\n\tthree four\nX-Long: a\n  b\n\n'
                   b'body\n')

    def test_from_line_in_the_body_is_kept(self):
        msg = self.check(b'Subject: x\n\nFrom me\nbody\n')
        self.assertEqual(msg.as_string(), 'Subject: x\n\n>From me\nbody\n')

    def test_stored_bytes_parse_back_to_the_same_message(self):
        # The envelope header is kept when there is one, and From_ lines
        # in the body are not mangled.
        for raw in (b'From a@b.c Mon Jan  1 00:00:00 2001\nSubject: x\n\n'
                    b'body\n',
                    b'Subject: x\n\nbody\n',
                    b'From a@b.c Mon Jan  1 00:00:00 2001\nSubject: x\n\n'
                    b'From me\n>From you\nbody\n',
                    b'Subject: x\n\nFrom me\nbody\n'):
            with self.subTest(raw=raw):
                msg = self.parse(raw)
                stored = msg.as_stored_bytes()
                self.assertEqual(stored, raw)
                copy = self.Message.message_from_bytes(stored)
                self.assertEqual(copy.as_stored_bytes(), stored)
                self.assertEqual(copy.get_unixfrom(), msg.get_unixfrom())
                self.assertEqual(copy.get_payload(), msg.get_payload())

    def test_line_ends_of_the_body_are_kept(self):
        # The line ends of the headers are the generator's.
        self.check(b'From: a@b.c\r\nSubject: hi\r\n there\r\n\r\n'
                   b'line1\r\nline2\r\n',
                   b'From: a@b.c\nSubject: hi\r\n there\n\n'
                   b'line1\r\nline2\r\n')
        self.check(b'Subject: a\n\nx\ry\n')
        self.check(b'Subject: x\nContent-Type: multipart/mixed; boundary="B"'
                   b'\n\npre\r\namble\n--B\nContent-Type: text/plain\n\n'
                   b'l1\r\nl2\rl3\n--B--\nepi\r\nlogue\r\n')

    def test_header_shapes_are_written_as_before(self):
        signed = (b'Subject: x\nMIME-Version: 1.0\nContent-Type: '
                  b'multipart/signed; protocol="application/pgp-signature";'
                  b'\n micalg=pgp-sha256; boundary="BB"\n\n--BB\n%s\n\n'
                  b'signed body\n--BB\nContent-Type: '
                  b'application/pgp-signature\n\nSIG\n--BB--\n')
        for raw, top in HEADER_SHAPES:
            with self.subTest(raw=raw[:40]):
                self.check(raw + b'\nFrom: a@b.c\n\nbody\n',
                           (top or raw) + b'\nFrom: a@b.c\n\nbody\n')
                if raw in (b'X-Empty:', b'Subject:x'):
                    sub = top
                else:
                    sub = raw
                self.check(signed % raw, signed % sub)

    def test_messages_that_end_early(self):
        self.check(b'Subject: x\nFrom: a@b.c\n',
                   b'Subject: x\nFrom: a@b.c\n\n')
        self.check(b'Subject: x', b'Subject: x\n\n')
        self.check(b'Subject: x\nContent-Type: multipart/mixed; boundary="B"'
                   b'\n\n--B\nContent-Type: text/plain\n\nhello\n',
                   b'Subject: x\nContent-Type: multipart/mixed; boundary="B"'
                   b'\n\n--B\nContent-Type: text/plain\n\nhello\n--B--\n')

    def test_only_long_top_level_headers_are_refolded(self):
        words = b' '.join([b'word%d' % i for i in range(20)])
        folded = (b'word0 word1 word2 word3 word4 word5 word6 word7 word8'
                  b' word9 word10\n word11 word12 word13 word14 word15'
                  b' word16 word17 word18 word19')
        self.check(b'Subject: ' + words + b'\n\nbody\n',
                   b'Subject: ' + folded + b'\n\nbody\n')
        self.check(b'Subject: x\nContent-Type: multipart/mixed; boundary="B"'
                   b'\n\n--B\nX-Child: ' + words + b'\n\nhello\n--B--\n')
        # A header with raw 8-bit bytes is never refolded.
        self.check(b'Subject: ' + b'J\xc3\xb6rg ' * 20 + b'\n\nb\n')

    def test_a_header_value_cannot_add_a_header(self):
        import email.errors
        for value in (u'a\nInjected: b', u'J\udcc3\udcb6rg\nInjected: b',
                      u'a\n', u'a\r\n', u'J\udcc3\udcb6rg\n'):
            msg = self.parse(b'Subject: x\n\nb')
            msg['X-Bad'] = value
            msg['Y'] = 'z'
            self.assertRaises(email.errors.MessageError, msg.as_string)
            self.assertRaises(email.errors.MessageError, msg.as_bytes)

    def test_header_values_are_text(self):
        msg = self.parse(b'Subject: J\xc3\xb6rg\nX-Enc: =?utf-8?b?SsO2cmc=?=\n'
                         b'X-Ascii: hi\n\nb')
        self.assertEqual(msg['subject'], u'J\udcc3\udcb6rg')
        self.assertEqual(msg.get_all('subject'), [u'J\udcc3\udcb6rg'])
        self.assertEqual(msg['x-enc'], '=?utf-8?b?SsO2cmc=?=')
        self.assertEqual(msg['x-ascii'], 'hi')
        for name in ('subject', 'x-enc', 'x-ascii'):
            self.assertIsInstance(msg[name], text_type)

    def test_pickled_message_is_the_same_message(self):
        raw = (b'From: J\xc3\xb6rg <a@b.c>\nSubject: J\xf6rg\n'
               b'Content-Type: multipart/mixed; boundary="B"\n\n'
               b'--B\nContent-Type: text/plain; charset=utf-8\n\n'
               b'\xc3\xb6\n--B--\n')
        msg = self.parse(raw)
        for proto in range(pickle.HIGHEST_PROTOCOL + 1):
            copy = pickle.loads(pickle.dumps(msg, proto))
            self.assertIs(type(copy), self.Message.Message)
            self.assertEqual(copy.as_bytes(), raw)
            self.assertEqual(copy['subject'], u'J\udcf6rg')
            self.assertEqual(copy.get_sender(), 'a@b.c')
        msg = self.Message.UserNotification('a@b.c', 's@h', JOERG_TEXT,
                                            JOERG_TEXT, 'de')
        copy = pickle.loads(pickle.dumps(msg, 2))
        self.assertEqual(copy.as_bytes(), msg.as_bytes())
        self.assertEqual(copy.recips, ['a@b.c'])



class Rfc2231BoundaryTest(MessageTestCase):
    """A boundary or file name given as an RFC 2231 value in a charset
    that cannot be used is decoded as ASCII, as in Python 2, where the
    email package raises an exception."""

    # what Python 2.7's Mailman wrote for the message parsed from it
    TEXT = (b'From: a@example.org\nSubject: b\nMIME-Version: 1.0\n'
            b"Content-Type: multipart/mixed; boundary*=\xff''XX\n\n--XX\n"
            b'Content-Type: text/plain\n\npart\n--XX--\n')

    def test_parsed_with_the_raw_boundary(self):
        msg = self.parse(self.TEXT)
        self.assertEqual(msg.get_boundary(), 'XX')
        self.assertTrue(msg.is_multipart())
        self.assertEqual(msg.get_payload(0).get_payload(), 'part')
        self.assertEqual(msg.as_stored_bytes(), self.TEXT)

    def test_raw_bytes_in_the_value(self):
        # Python 2 decoded them as ASCII with replacement characters: the
        # boundary is not found, and the body is kept as it is.
        text = (b"Content-Type: multipart/mixed; boundary*=\xff''A%FF\n\n"
                b'--A\xff\n\nx\n--A\xff--\n')
        msg = self.parse(text)
        self.assertEqual(msg.get_boundary(), 'A\ufffd')
        self.assertEqual(msg.as_stored_bytes(), text)

    def test_charsets_that_work_are_decoded(self):
        msg = self.parse(b"Content-Type: multipart/mixed; "
                         b"boundary*=us-ascii''%41B\n\n")
        self.assertEqual(msg.get_boundary(), 'AB')
        msg = self.parse(b"Content-Type: multipart/mixed; "
                         b"boundary*=x-unknown''A%42\n\n")
        self.assertEqual(msg.get_boundary(), 'AB')

    def test_filename_in_such_a_charset(self):
        # the same rule, for get_filename()
        for header, filename in (
                (b"Content-Disposition: attachment; filename*=\xff''f.txt",
                 'f.txt'),
                (b"Content-Disposition: attachment; "
                 b"filename*=\xff''f%FF.txt", 'f\ufffd.txt'),
                (b"Content-Type: text/plain; name*=\xff''n.txt", 'n.txt')):
            msg = self.parse(header + b'\n\nx')
            self.assertEqual(msg.get_filename(), filename)

    def test_set_boundary(self):
        msg = self.parse(self.TEXT)
        msg.set_boundary('YY')
        self.assertEqual(msg['content-type'],
                         'multipart/mixed; boundary="YY"')



class UserNotificationTest(MessageTestCase):
    def notify(self, subject, text, lang):
        return self.Message.UserNotification('a@b.c', 'u-bounces@h', subject,
                                             text, lang)

    def test_without_a_language_there_is_no_charset(self):
        msg = self.notify('Hello', 'plain', None)
        self.assertEqual(
            msg.as_string(),
            'Subject: Hello\nFrom: u-bounces@h\nTo: a@b.c\n\nplain')
        self.assertIsNone(msg.get_content_charset())
        self.assertEqual(msg.recips, ['a@b.c'])

    def test_defaults(self):
        msg = self.Message.UserNotification('a@b.c', 's@h')
        self.assertEqual(
            msg.as_string(),
            'Subject: (no subject)\nFrom: s@h\nTo: a@b.c\n\n')
        self.assertIsNone(msg.get_payload())

    def test_several_recipients(self):
        msg = self.Message.UserNotification(['a@b.c', 'd@e.f'], 's@h')
        self.assertEqual(msg['to'], 'a@b.c, d@e.f')
        self.assertEqual(msg.recips, ['a@b.c', 'd@e.f'])

    def test_english_text_is_us_ascii_7bit(self):
        msg = self.notify('Hello', 'plain', 'en')
        self.assertEqual(msg.get_content_charset(), 'us-ascii')
        self.assertEqual(msg['content-transfer-encoding'], '7bit')
        self.assertEqual(msg['mime-version'], '1.0')
        self.assertEqual(self.subject(msg), 'Hello')

    def test_english_8bit_bytes_are_declared_us_ascii_8bit(self):
        # Raw bytes in text are kept as surrogate escapes.
        for raw in (JOERG_UTF8, JOERG_LATIN1):
            text = raw.decode('ascii', 'surrogateescape')
            msg = self.notify(text, text, 'en')
            self.assertEqual(msg.get_content_charset(), 'us-ascii')
            self.assertEqual(msg['content-transfer-encoding'], '8bit')
            self.assertEqual(self.subject(msg), text)
            self.assertEqual(msg.get_payload(), text)
            self.assertIn(b'\nSubject: ' + raw + b'\n', msg.as_bytes())
            self.assertTrue(msg.as_bytes().endswith(b'\n\n' + raw))

    def test_english_text_that_is_not_ascii_is_replaced(self):
        msg = self.notify('x', JOERG_TEXT, 'en')
        self.assertEqual(msg.get_payload(), 'J?rg')
        self.assertEqual(msg['content-transfer-encoding'], '7bit')

    def test_german_text_is_latin1_quoted_printable(self):
        msg = self.notify('Hello', JOERG_TEXT, 'de')
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(msg['content-transfer-encoding'],
                         'quoted-printable')
        self.assertEqual(msg.get_payload(), 'J=F6rg')

    def test_german_text_goes_out_as_before(self):
        msg = self.notify(u'Gr\xfc\xdfe J\xf6rg',
                          u'Hallo J\xf6rg,\nsch\xf6ne Gr\xfc\xdfe.\n', 'de')
        self.assertEqual(
            msg.as_bytes(),
            b'MIME-Version: 1.0\n'
            b'Content-Type: text/plain; charset="iso-8859-1"\n'
            b'Content-Transfer-Encoding: quoted-printable\n'
            b'Subject: =?iso-8859-1?q?Gr=FC=DFe_J=F6rg?=\n'
            b'From: u-bounces@h\nTo: a@b.c\n\n'
            b'Hallo J=F6rg,\nsch=F6ne Gr=FC=DFe.\n')

    def test_russian_text_goes_out_as_before(self):
        privet = u'\u041f\u0440\u0438\u0432\u0435\u0442'
        msg = self.notify(privet, privet + u', \u043c\u0438\u0440!\n', 'ru')
        self.assertEqual(
            msg.as_bytes(),
            b'MIME-Version: 1.0\n'
            b'Content-Type: text/plain; charset="utf-8"\n'
            b'Content-Transfer-Encoding: base64\n'
            b'Subject: =?utf-8?b?0J/RgNC40LLQtdGC?=\n'
            b'From: u-bounces@h\nTo: a@b.c\n\n'
            b'0J/RgNC40LLQtdGCLCDQvNC40YAhCg==\n')

    def test_subject_characters_the_charset_cannot_hold_are_replaced(self):
        star = u'J\xf6rg \u2605'
        msg = self.notify(star, 'x', 'de')
        self.assertEqual(self.subject(msg), '=?iso-8859-1?q?J=F6rg_=3F?=')
        for lang in ('en', None):
            msg = self.notify(star, 'x', lang)
            self.assertEqual(self.subject(msg), 'J?rg ?')
        self.assertEqual(self.subject(self.notify(star, 'x', 'ru')),
                         '=?utf-8?b?SsO2cmcg4piF?=')

    def test_body_characters_the_charset_cannot_hold_are_replaced(self):
        # Raw bytes next to them go out as they are.
        text = u'J\xf6rg \u2605 ' + b'\xff'.decode('ascii', 'surrogateescape')
        msg = self.notify('x', text, 'de')
        self.assertEqual(msg.get_payload(), 'J=F6rg ? =FF')
        msg = self.notify('x', text, 'en')
        self.assertTrue(msg.as_bytes().endswith(b'\n\nJ?rg ? \xff'))

    def test_a_subject_with_a_line_break_is_refused(self):
        import email.errors
        for subject in ('a\nInjected: x', 'a\nb'):
            self.assertRaises(email.errors.HeaderParseError,
                              lambda: self.notify(subject, 'x',
                                                  'en').as_bytes())

    def test_raw_bytes_in_the_body_are_kept(self):
        text = (JOERG_UTF8 + b'\xff').decode('ascii', 'surrogateescape')
        msg = self.notify('x', text, None)
        self.assertEqual(msg.get_payload(), text)
        self.assertTrue(msg.as_bytes().endswith(b'\n\nJ\xc3\xb6rg\xff'))
        msg = self.notify('x', text, 'de')
        self.assertEqual(msg.get_payload(), 'J=C3=B6rg=FF')
        msg = self.notify('x', text, 'ru')
        self.assertTrue(msg.as_bytes().endswith(b'\n\nSsO2cmf/\n'))

    def test_raw_bytes_in_an_english_subject_are_kept(self):
        text = JOERG_UTF8.decode('ascii', 'surrogateescape')
        self.assertIn(b'\nSubject: J\xc3\xb6rg\n',
                      self.notify(text, 'x', 'en').as_bytes())

    def test_raw_bytes_in_the_subject_are_taken_to_be_in_the_charset(self):
        # Raw bytes in the subject are encoded as if they were in the
        # charset of the language.
        text = JOERG_UTF8.decode('ascii', 'surrogateescape')
        self.assertIn(b'\nSubject: =?iso-8859-1?q?J=C3=B6rg?=\n',
                      self.notify(text, 'x', 'de').as_bytes())
        self.assertIn(b'\nSubject: =?utf-8?b?SsO2cmc=?=\n',
                      self.notify(text, 'x', 'ru').as_bytes())

    def test_german_ascii_subject_is_still_encoded(self):
        msg = self.notify('Hello', 'plain', 'de')
        self.assertEqual(self.subject(msg), '=?iso-8859-1?q?Hello?=')

    def test_japanese_euc_jp_text_goes_out_as_iso_2022_jp(self):
        konn = KONN_EUCJP.decode('euc-jp')
        msg = self.notify(u'S' + konn, konn, 'ja')
        self.assertEqual(msg.get_content_charset(), 'iso-2022-jp')
        self.assertEqual(msg['content-transfer-encoding'], '7bit')
        self.assertEqual(msg.get_payload(), u'\x1b$B$3$s\x1b(B')
        self.assertEqual(self.subject(msg), '=?iso-2022-jp?b?UxskQiQzJHMbKEI=?=')
        self.assertIsInstance(msg.get_payload(), text_type)

    def test_japanese_text_iso_2022_jp_cannot_hold_is_replaced(self):
        konn = KONN_EUCJP.decode('euc-jp')
        msg = self.notify('x', JOERG_TEXT + konn, 'ja')
        self.assertEqual(msg.get_payload(), u'J?rg\x1b$B$3$s\x1b(B')
        self.assertEqual(msg['content-transfer-encoding'], '7bit')
        # So are raw bytes that are not EUC-JP, in a 7bit charset.
        text = (b'J\xff' + KONN_EUCJP).decode('ascii', 'surrogateescape')
        msg = self.notify('x', text, 'ja')
        self.assertEqual(msg.get_payload(), u'J?\x1b$B$3$s\x1b(B')

    def test_raw_bytes_in_a_japanese_body_are_taken_to_be_euc_jp(self):
        # UTF-8 bytes happen to be valid EUC-JP: they become other
        # characters.
        text = JOERG_UTF8.decode('ascii', 'surrogateescape')
        msg = self.notify('x', text, 'ja')
        self.assertEqual(msg.get_payload(), u'J\x1b$BC6\x1b(Brg')

    def test_long_japanese_subject_is_folded_as_before(self):
        # Python 2 split a chunk in euc-jp after decoding it as EUC-JP;
        # each encoded word ends in ASCII mode.
        msg = self.notify(u'日本語メーリングリスト まとめ読み, 12 巻, 345 号',
                          'x', 'ja')
        self.assertIn(
            b'Subject: =?iso-2022-jp?b?'
            b'GyRCRnxLXDhsJWEhPCVqJXMlMCVqJTklSBsoQiA=?=\n'
            b' =?iso-2022-jp?b?'
            b'GyRCJF4kSCRhRkkkXxsoQiwgMTIgGyRCNCwbKEIsIDM0NSA=?=\n'
            b' =?iso-2022-jp?b?GyRCOWYbKEI=?=\n', msg.as_bytes())

    def test_text_subject_is_encoded_in_the_language_charset(self):
        msg = self.notify(JOERG_TEXT, 'x', 'de')
        self.assertEqual(self.subject(msg), '=?iso-8859-1?q?J=F6rg?=')



class SendTest(MessageTestCase):
    """send() puts the message into the virgin queue."""

    def setUp(self):
        MessageTestCase.setUp(self)
        self.mlist = self.make_list()
        self.mlist.owner = ['o1@example.com', 'o2@example.com']
        self.mlist.moderator = ['m@example.com']
        self.mlist.preferred_language = 'ja'

    def queued(self):
        from Mailman.Queue.sbcache import get_switchboard
        sw = get_switchboard(self.mm_cfg.VIRGINQUEUE_DIR)
        res = []
        for filebase in sorted(sw.files()):
            msg, data = sw.dequeue(filebase)
            sw.finish(filebase)
            res.append((msg, data))
        return res

    def test_user_notification_gets_message_id_date_and_precedence(self):
        msg = self.Message.UserNotification('a@b.c', 'u-bounces@h', 'Hello',
                                            KONN_EUCJP.decode('euc-jp'),
                                            'ja')
        msg.send(self.mlist)
        (queued, data), = self.queued()
        self.assertTrue(queued['message-id'].startswith('<mailman.'))
        self.assertTrue(
            queued['message-id'].endswith('.u@localhost.localdomain>'))
        self.assertTrue(queued['date'])
        self.assertEqual(queued['precedence'], 'bulk')
        self.assertEqual(queued.get_payload(), u'\x1b$B$3$s\x1b(B')
        self.assertEqual(data['recips'], ['a@b.c'])
        self.assertEqual(data['listname'], 'u')
        self.assertEqual(data['nodecorate'], 1)
        self.assertEqual(data['reduced_list_headers'], 1)

    def test_existing_precedence_and_message_id_are_kept(self):
        msg = self.Message.UserNotification('a@b.c', 'u-bounces@h', 'Hello',
                                            'x', 'en')
        msg['Precedence'] = 'junk'
        msg['Message-ID'] = '<fixed@example.com>'
        msg.send(self.mlist)
        (queued, data), = self.queued()
        self.assertEqual(queued['precedence'], 'junk')
        self.assertEqual(queued['message-id'], '<fixed@example.com>')

    def test_noprecedence_leaves_the_header_out(self):
        msg = self.Message.UserNotification('a@b.c', 'u-bounces@h', 'Hello',
                                            'x', 'en')
        msg.send(self.mlist, noprecedence=True)
        (queued, data), = self.queued()
        self.assertIsNone(queued['precedence'])

    def test_a_notification_to_the_owner_address_is_precedence_list(self):
        msg = self.Message.UserNotification(self.mlist.GetOwnerEmail(),
                                            'u-bounces@h', 'Hello', 'x', 'en')
        msg.send(self.mlist)
        (queued, data), = self.queued()
        self.assertEqual(queued['precedence'], 'list')

    def test_extra_keywords_become_message_data(self):
        msg = self.Message.UserNotification('a@b.c', 'u-bounces@h', 'Hello',
                                            'x', 'en')
        msg.send(self.mlist, foo=1)
        (queued, data), = self.queued()
        self.assertEqual(data['foo'], 1)



class TextPartTest(MessageTestCase):
    def test_parts_are_those_of_mimetext(self):
        # What Python 2's MIMEText(text, _charset=charset) gave for the
        # text in charset.  For euc-jp the part is relabelled iso-2022-jp
        # when its payload is set, which moves Content-Type after
        # MIME-Version.
        part = self.Message.text_part(u'\u3053', 'euc-jp')
        self.assertEqual(part.items(), [
            ('MIME-Version', '1.0'),
            ('Content-Type', 'text/plain; charset="iso-2022-jp"'),
            ('Content-Transfer-Encoding', '7bit')])
        self.assertEqual(part.get_payload(), '\x1b$B$3\x1b(B')
        part = self.Message.text_part(JOERG_TEXT, 'iso-8859-1')
        self.assertEqual(part.items(), [
            ('Content-Type', 'text/plain; charset="iso-8859-1"'),
            ('MIME-Version', '1.0'),
            ('Content-Transfer-Encoding', 'quoted-printable')])
        self.assertEqual(part.get_payload(), 'J=F6rg')



class OwnerNotificationTest(SendTest):
    def test_goes_to_owners_and_moderators(self):
        konn = KONN_EUCJP.decode('euc-jp')
        msg = self.Message.OwnerNotification(self.mlist, u'S' + konn, konn)
        self.assertEqual(msg.recips,
                         ['o1@example.com', 'o2@example.com', 'm@example.com'])
        self.assertEqual(msg['to'], 'u-owner@localhost.localdomain')
        self.assertEqual(msg['from'], 'mailman-bounces@localhost.localdomain')
        self.assertEqual(msg['precedence'], 'list')
        self.assertEqual(msg.get_content_charset(), 'iso-2022-jp')
        self.assertEqual(self.subject(msg), '=?iso-2022-jp?b?UxskQiQzJHMbKEI=?=')
        self.assertEqual(msg.get_payload(), u'\x1b$B$3$s\x1b(B')

    def test_moderators_can_be_left_out(self):
        msg = self.Message.OwnerNotification(self.mlist, 'S', 't',
                                             tomoderators=0)
        self.assertEqual(msg.recips, ['o1@example.com', 'o2@example.com'])

    def test_the_list_language_decides_the_charset(self):
        self.mlist.preferred_language = 'de'
        msg = self.Message.OwnerNotification(self.mlist, JOERG_TEXT,
                                             JOERG_TEXT)
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(self.subject(msg), '=?iso-8859-1?q?J=F6rg?=')
        self.assertEqual(msg.get_payload(), 'J=F6rg')

    def test_send_uses_the_bounce_address_as_envelope_sender(self):
        msg = self.Message.OwnerNotification(self.mlist, 'S', 't')
        msg.send(self.mlist)
        (queued, data), = self.queued()
        self.assertEqual(data['envsender'],
                         'mailman-bounces@localhost.localdomain')
        self.assertEqual(data['recips'],
                         ['o1@example.com', 'o2@example.com', 'm@example.com'])
        self.assertEqual(queued['precedence'], 'list')
        self.assertTrue(queued['message-id'])


if __name__ == '__main__':
    unittest.main()
