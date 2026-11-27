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

import unittest

from mmtest.compat import text_type
from unit.base import UnitTestCase

JOERG_UTF8 = b'J\xc3\xb6rg'
JOERG_LATIN1 = b'J\xf6rg'
JOERG_TEXT = u'J\xf6rg'
KONN_EUCJP = b'\xa4\xb3\xa4\xf3'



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
        return self.email.message_from_string(raw, self.Message.Message)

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

    def test_bytes_value_stays_bytes(self):
        res = self.d.interpolate('%(a)s %(b)s')
        self.assertEqual(res, b'x J\xc3\xb6rg')
        self.assertIsInstance(res, bytes)

    def test_non_ascii_bytes_in_the_template_with_a_text_value_fail(self):
        # Callers (Utils.findtext) catch this and decode the template.
        self.assertRaises(UnicodeDecodeError, self.d.interpolate,
                          b'J\xc3\xb6 %(n)s')
        self.assertRaises(UnicodeDecodeError, self.d.interpolate,
                          b'J\xf6 %(n)s')

    def test_non_ascii_bytes_with_a_bytes_value(self):
        self.assertEqual(self.d.interpolate(b'J\xf6 %(b)s'),
                         b'J\xf6 J\xc3\xb6rg')

    def test_text_template_with_a_bytes_value_is_decoded_as_ascii(self):
        self.assertRaises(UnicodeDecodeError, self.d.interpolate,
                          u'%(b)s')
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
        for raw in (JOERG_UTF8, JOERG_LATIN1):
            d = self.make(b'Subject: ' + raw + b'\n\nbody')
            self.assertEqual(d['msg_subject'], raw)
            self.assertIsInstance(d['msg_subject'], bytes)
            self.assertEqual(d.interpolate('[%(msg_subject)s]'),
                             b'[' + raw + b']')

    def test_raw_8bit_header_in_a_text_template_fails(self):
        d = self.make(b'Subject: ' + JOERG_UTF8 + b'\n\nb')
        self.assertRaises(UnicodeDecodeError, d.interpolate,
                          u'%(msg_subject)s')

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
        msg = self.parse('From: J\xc3\xb6rg <a@b.c>\n\nb')
        self.assertIsInstance(msg.get_sender(), str)

    def test_non_ascii_address_is_returned_bytewise(self):
        msg = self.parse('From: J\xc3\x96@Y.org\n\nb')
        self.assertEqual(msg.get_sender(), b'j\xc3\x96@y.org')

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
        msg = self.parse('From: J\xc3\xb6rg <A@b.c>, "J\xf6rg" <D@e.f>, '
                         '=?iso-8859-1?q?J=F6rg?= <G@h.i>\n\nb')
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

    def test_plain_filename(self):
        msg = self.parse('Content-Disposition: attachment; '
                         'filename="a.txt"\n\nb')
        self.assertEqual(msg.get_filename(), 'a.txt')
        self.assertIsNone(self.parse('Subject: x\n\nb').get_filename())
        self.assertEqual(self.parse('Subject: x\n\nb').get_filename('d'), 'd')

    def test_as_string_mangles_from_lines_unless_told_not_to(self):
        msg = self.parse('Subject: x\nFrom: a@b.c\n\nFrom me\n.\nbody \xc3\xb6\n')
        self.assertEqual(msg.as_string(),
                         b'Subject: x\nFrom: a@b.c\n\n>From me\n.\n'
                         b'body \xc3\xb6\n')
        self.assertEqual(msg.as_string(mangle_from_=False),
                         b'Subject: x\nFrom: a@b.c\n\nFrom me\n.\n'
                         b'body \xc3\xb6\n')
        self.assertIsInstance(msg.as_string(), bytes)

    def test_as_string_with_the_unix_from_line(self):
        msg = self.parse('Subject: x\n\nb')
        self.assertTrue(msg.as_string(unixfrom=True).startswith(
            'From nobody '))

    def test_repr_is_the_text_of_the_message_with_a_unix_from_line(self):
        msg = self.parse('Subject: x\n\nb')
        text = repr(msg)
        self.assertTrue(text.startswith('From nobody '))
        self.assertTrue(text.endswith('\nSubject: x\n\nb'))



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
        for raw in (JOERG_UTF8, JOERG_LATIN1):
            msg = self.notify(raw, raw, 'en')
            self.assertEqual(msg.get_content_charset(), 'us-ascii')
            self.assertEqual(msg['content-transfer-encoding'], '8bit')
            self.assertEqual(self.subject(msg), raw)
            self.assertEqual(msg.get_payload(), raw)

    def test_english_text_that_is_not_ascii_cannot_be_set(self):
        self.assertRaises(UnicodeEncodeError, self.notify, 'x', JOERG_TEXT,
                          'en')

    def test_german_text_is_latin1_quoted_printable(self):
        msg = self.notify('Hello', JOERG_TEXT, 'de')
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(msg['content-transfer-encoding'],
                         'quoted-printable')
        self.assertEqual(msg.get_payload(), 'J=F6rg')

    def test_german_bytes_are_encoded_as_they_are(self):
        msg = self.notify(JOERG_LATIN1, JOERG_LATIN1, 'de')
        self.assertEqual(self.subject(msg), '=?iso-8859-1?q?J=F6rg?=')
        self.assertEqual(msg.get_payload(), 'J=F6rg')
        # UTF-8 bytes are not recoded: they are labelled ISO-8859-1.
        msg = self.notify(JOERG_UTF8, JOERG_UTF8, 'de')
        self.assertEqual(self.subject(msg), '=?iso-8859-1?q?J=C3=B6rg?=')
        self.assertEqual(msg.get_payload(), 'J=C3=B6rg')

    def test_german_ascii_subject_is_still_encoded(self):
        msg = self.notify('Hello', 'plain', 'de')
        self.assertEqual(self.subject(msg), '=?iso-8859-1?q?Hello?=')

    def test_japanese_euc_jp_text_goes_out_as_iso_2022_jp(self):
        msg = self.notify(b'S' + KONN_EUCJP, KONN_EUCJP, 'ja')
        self.assertEqual(msg.get_content_charset(), 'iso-2022-jp')
        self.assertEqual(msg['content-transfer-encoding'], '7bit')
        self.assertEqual(msg.get_payload(), b'\x1b$B$3$s\x1b(B')
        self.assertEqual(self.subject(msg), '=?iso-2022-jp?b?UxskQiQzJHMbKEI=?=')
        self.assertIsInstance(msg.get_payload(), bytes)

    def test_japanese_text_is_taken_to_be_euc_jp_bytes(self):
        # Text that is not EUC-JP cannot be converted.
        self.assertRaises(UnicodeDecodeError, self.notify, 'x',
                          JOERG_LATIN1, 'ja')
        self.assertRaises(UnicodeEncodeError, self.notify, 'x', JOERG_TEXT,
                          'ja')
        # UTF-8 bytes happen to be valid EUC-JP: they become other
        # characters, not an error.
        msg = self.notify('x', JOERG_UTF8, 'ja')
        self.assertEqual(msg.get_payload(), b'J\x1b$BC6\x1b(Brg')

    def test_text_subject_loses_non_ascii_characters(self):
        # A text subject is encoded as ASCII with replacement, whatever the
        # charset of the language.  See "UserNotification replaces
        # characters of a text subject" in tests/KNOWN-BUGS.
        msg = self.notify(JOERG_TEXT, 'x', 'de')
        self.assertEqual(self.subject(msg), 'J?rg')

    @unittest.expectedFailure
    def test_text_subject_is_encoded_in_the_language_charset(self):
        # See "UserNotification replaces characters of a text subject" in
        # tests/KNOWN-BUGS.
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
                                            KONN_EUCJP, 'ja')
        msg.send(self.mlist)
        (queued, data), = self.queued()
        self.assertTrue(queued['message-id'].startswith('<mailman.'))
        self.assertTrue(
            queued['message-id'].endswith('.u@localhost.localdomain>'))
        self.assertTrue(queued['date'])
        self.assertEqual(queued['precedence'], 'bulk')
        self.assertEqual(queued.get_payload(), b'\x1b$B$3$s\x1b(B')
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



class OwnerNotificationTest(SendTest):
    def test_goes_to_owners_and_moderators(self):
        msg = self.Message.OwnerNotification(
            self.mlist, b'S' + KONN_EUCJP, KONN_EUCJP)
        self.assertEqual(msg.recips,
                         ['o1@example.com', 'o2@example.com', 'm@example.com'])
        self.assertEqual(msg['to'], 'u-owner@localhost.localdomain')
        self.assertEqual(msg['from'], 'mailman-bounces@localhost.localdomain')
        self.assertEqual(msg['precedence'], 'list')
        self.assertEqual(msg.get_content_charset(), 'iso-2022-jp')
        self.assertEqual(self.subject(msg), '=?iso-2022-jp?b?UxskQiQzJHMbKEI=?=')
        self.assertEqual(msg.get_payload(), b'\x1b$B$3$s\x1b(B')

    def test_moderators_can_be_left_out(self):
        msg = self.Message.OwnerNotification(self.mlist, 'S', 't',
                                             tomoderators=0)
        self.assertEqual(msg.recips, ['o1@example.com', 'o2@example.com'])

    def test_the_list_language_decides_the_charset(self):
        self.mlist.preferred_language = 'de'
        msg = self.Message.OwnerNotification(self.mlist, JOERG_LATIN1,
                                             JOERG_LATIN1)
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
