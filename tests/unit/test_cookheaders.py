# -*- coding: utf-8 -*-
"""Mailman.Handlers.CookHeaders: the subject prefix and the list headers.

Messages are parsed from raw bytes and passed through process(mlist, msg,
msgdata).  The subject is checked both as it goes on the wire (a header
value in RFC 2047 form, as a string) and decoded, for subjects encoded in
several charsets, for lists in English, German and Japanese, and for the
numbered prefix forms.  List-Id, Reply-To and the other headers the handler
adds are looked at for descriptions that need RFC 2047 encoding.
"""
from __future__ import print_function

import unittest

from mmtest.compat import text_type
from unit.mailfix import (
    JOERG_LATIN1, JOERG_TEXT, JOERG_UTF8, KONN_EUCJP, KONN_TEXT,
    MessageTestCase, mime_raw)

UE = u'ü'



class CookHeadersTestCase(MessageTestCase):
    def setUp(self):
        MessageTestCase.setUp(self)
        from Mailman.Handlers import CookHeaders
        self.CookHeaders = CookHeaders
        self.mlist = self.make_list()
        self.mlist.post_id = 7

    def cook(self, subject=b'test', msgdata=None, headers=None, lang=None):
        """Run the handler on a message with this raw Subject:."""
        if lang:
            self.speak(lang)
        raw = mime_raw(headers or [], b'body\n')
        raw = raw.replace(b'Subject: test', b'Subject: ' + subject)
        msg = self.parse(raw)
        msgdata = {} if msgdata is None else msgdata
        self.assertIsNone(self.CookHeaders.process(self.mlist, msg, msgdata))
        return msg, msgdata

    def wire(self, value):
        """The header value as it is written."""
        if isinstance(value, str):
            return value
        msg = self.Message.Message()
        msg['Subject'] = value
        return msg.as_string()[len('Subject: '):-2]

    def listtext(self, raw):
        """The text the list holds for raw, bytes in the list's charset:
        what does not decode is kept as surrogate escapes."""
        from Mailman import Utils
        return raw.decode(Utils.GetCharSet(self.mlist.preferred_language),
                          'surrogateescape')

    def decoded(self, value):
        """The text a header value stands for."""
        import email.header
        return text_type(email.header.make_header(
            email.header.decode_header(self.wire(value))))

    def prefixed(self, subject, **kw):
        msg, msgdata = self.cook(subject, **kw)
        return self.wire(msg['subject'])



class SubjectPrefixTest(CookHeadersTestCase):
    def test_ascii_subjects_with_old_style_prefixing(self):
        for subject, expected in (
                (b'hi', '[U] hi'),
                (b'Re: hi', 'Re: [U] hi'),
                (b'RE: AW: hi', 'Re: [U] hi'),
                (b'SV: VS: Re: hi', 'Re: [U] hi'),
                (b'Re[2]: hi', 'Re: [U] hi'),
                (b'[U] hi', '[U] hi'),
                (b'Re: [U] hi', 'Re: [U] hi'),
                (b'[U] Re: hi', 'Re: [U] hi'),
                (b'  spaced   out ', '[U] spaced   out'),
                (b'[U 3] hi', '[U] [U 3] hi')):
            self.assertEqual(self.prefixed(subject), expected, subject)

    def test_ascii_subjects_with_new_style_prefixing(self):
        self.patch(self.mm_cfg, 'OLD_STYLE_PREFIXING', 0)
        for subject, expected in (
                (b'hi', '[U] hi'),
                (b'Re: hi', '[U] Re: hi'),
                (b'RE: AW: hi', '[U] Re: hi'),
                (b'Re: [U] hi', '[U] Re: hi'),
                (b'[U] Re: hi', '[U] Re: hi')):
            self.assertEqual(self.prefixed(subject), expected, subject)

    def test_missing_and_empty_subjects_become_no_subject(self):
        for subject in (b'', b'[U]'):
            self.assertEqual(self.prefixed(subject), '[U] (no subject)')
        self.assertEqual(self.prefixed(b'Re:'), 'Re: [U] (no subject)')
        raw = mime_raw([], b'body\n').replace(b'Subject: test\n', b'')
        msg = self.parse(raw)
        self.CookHeaders.process(self.mlist, msg, {})
        self.assertEqual(self.wire(msg['subject']), '[U] (no subject)')

    def test_no_subject_is_in_the_language_of_the_list(self):
        self.assertEqual(self.prefixed(b'', lang='de'),
                         '[U] =?iso-8859-1?q?=28kein_Betreff=29?=')
        self.assertEqual(self.prefixed(b''),
                         '[U] =?iso-8859-1?q?=28kein_Betreff=29?=')
        msg, msgdata = self.cook(b'', lang='ja')
        self.assertEqual(self.wire(msg['subject']),
                         '[U] =?iso-2022-jp?b?KBskQkw1QmobKEIp?=')
        self.assertEqual(self.decoded(msg['subject']), u'[U] (無題)')

    def test_german_re_is_recognised(self):
        self.assertEqual(self.prefixed(b'AW: hi', lang='de'), 'Re: [U] hi')

    def test_subject_and_stripped_subject_are_saved_in_msgdata(self):
        msg, msgdata = self.cook(b'Re: [U] hi')
        self.assertEqual(msgdata['origsubj'], 'Re: [U] hi')
        self.assertEqual(self.wire(msgdata['stripped_subject']), 'Re: hi')
        msg, msgdata = self.cook(b'=?utf-8?b?SsO2cmc=?=')
        self.assertEqual(msgdata['origsubj'], '=?utf-8?b?SsO2cmc=?=')
        self.assertEqual(self.decoded(msgdata['stripped_subject']),
                         JOERG_TEXT)

    def test_empty_prefix_leaves_the_subject_alone(self):
        self.mlist.subject_prefix = ' '
        self.assertEqual(self.prefixed(b'Re: hi'), 'Re: hi')

    def test_digests_and_internal_messages_are_not_prefixed(self):
        for key in ('isdigest', '_fasttrack'):
            msg, msgdata = self.cook(b'hi', {key: 1})
            self.assertEqual(self.wire(msg['subject']), 'hi')
            self.assertNotIn('origsubj', msgdata)

    def test_prefix_in_the_middle_of_the_subject_is_removed(self):
        self.assertEqual(self.prefixed(b'about [U] things'),
                         '[U] about  things')



class EncodedSubjectTest(CookHeadersTestCase):
    """RFC 2047 subjects of several charsets."""

    def check(self, subject, wire, text, **kw):
        msg, msgdata = self.cook(subject, **kw)
        self.assertEqual(self.wire(msg['subject']), wire)
        self.assertEqual(self.decoded(msg['subject']), text)
        self.assertIsInstance(self.wire(msg['subject']), str)

    def test_utf8_base64_and_quoted_printable(self):
        self.check(b'=?utf-8?b?SsO2cmc=?=', '[U] =?utf-8?b?SsO2cmc=?=',
                   u'[U] J\xf6rg')
        self.check(b'Re: =?utf-8?q?J=C3=B6rg?= x',
                   'Re: [U] =?utf-8?q?J=C3=B6rg_x?=', u'Re: [U] J\xf6rg x')

    def test_iso8859_1_and_15(self):
        self.check(b'=?iso-8859-1?q?J=F6rg?=',
                   '[U] =?iso-8859-1?q?J=F6rg?=', u'[U] J\xf6rg')
        self.check(b'=?iso-8859-15?q?J=F6rg_=A4?=',
                   '[U] =?iso-8859-15?q?J=F6rg_=A4?=', u'[U] J\xf6rg €')

    def test_japanese_charsets_are_sent_as_iso2022jp(self):
        jis = '[U] =?iso-2022-jp?b?GyRCJDMkcxsoQg==?='
        self.check(b'=?euc-jp?b?pLOk8w==?=', jis, u'[U] ' + KONN_TEXT)
        self.check(b'=?iso-2022-jp?b?GyRCJDMkcxsoQg==?=', jis,
                   u'[U] ' + KONN_TEXT)
        self.check(b'=?shift_jis?b?grGC8Q==?=', jis, u'[U] ' + KONN_TEXT)

    def test_charsets_do_not_depend_on_the_language_of_the_list(self):
        for lang in ('de', 'ja'):
            self.check(b'=?utf-8?b?SsO2cmc=?=',
                       '[U] =?utf-8?b?SsO2cmc=?=', u'[U] J\xf6rg', lang=lang)
            self.check(b'=?iso-8859-1?q?AW:_=F6?=',
                       'Re: [U] =?iso-8859-1?q?=F6?=', u'Re: [U] \xf6',
                       lang=lang)

    def test_several_charsets_are_joined_in_the_first_one(self):
        self.check(b'=?utf-8?b?SsO2cmc=?= =?iso-8859-1?q?J=F6rg?=',
                   '[U] =?utf-8?b?SsO2cmdKw7ZyZw==?=', u'[U] J\xf6rgJ\xf6rg')

    def test_encoded_subject_with_an_old_number_in_a_numbered_prefix(self):
        self.mlist.subject_prefix = '[U %d] '
        self.check(b'Re: [U   3] =?utf-8?q?J=C3=B6rg?=',
                   '[U 7] Re: =?utf-8?b?SsO2cmc=?=', u'[U 7] Re: J\xf6rg')

    def test_unknown_charset_is_prefixed_and_kept(self):
        msg, msgdata = self.cook(b'=?bogus?q?x?=')
        self.assertEqual(self.wire(msg['subject']), '[U] =?bogus?q?x?=')

    def test_empty_encoded_word_is_no_subject(self):
        self.assertEqual(self.prefixed(b'=?utf-8?b?!!!?='),
                         '[U] (no subject)')

    def test_long_subject_is_folded_and_decodes_back(self):
        subject = (b'a' * 100 + b' =?utf-8?b?SsO2cmc=?= ' + b'b' * 80)
        msg, msgdata = self.cook(subject)
        lines = self.wire(msg['subject']).split('\n')
        self.assertTrue(len(lines) > 1)
        for line in lines:
            self.assertTrue(len(line) <= 78, line)
            self.assertTrue(line.startswith(('[U] ', ' ')), line)
        self.assertEqual(self.decoded(msg['subject']),
                         u'[U] ' + u'a' * 100 + u' J\xf6rg ' + u'b' * 80)

    def test_unencoded_8bit_subjects_are_left_alone(self):
        # The prefix is abandoned when the subject cannot be decoded.
        for subject in (JOERG_LATIN1, JOERG_UTF8, b'=?utf-8?q?\xff?='):
            msg, msgdata = self.cook(subject)
            subject = subject.decode('ascii', 'surrogateescape')
            self.assertEqual(self.wire(msg['subject']), subject)
            self.assertEqual(msgdata['origsubj'], subject)
            self.assertNotIn('stripped_subject', msgdata)

    def test_ascii_control_characters_take_the_charset_of_the_list(self):
        # ASCII text that is not printable (a raw ISO-2022-JP subject, a
        # NUL) is put in the charset of the list, or ISO-8859-1 for an
        # English list, as Python 2 put such a byte string.
        self.mlist.subject_prefix = '[En] '
        self.assertEqual(self.prefixed(b'nul\x00byte'),
                         '=?iso-8859-1?q?_=5BEn=5D_nul=00byte?=')
        self.speak('ja')
        self.mlist.subject_prefix = '[ja %d] '
        self.mlist.post_id = 1
        self.assertEqual(self.prefixed(b'\x1b$BF|K\\8l\x1b(B'),
                         '=?iso-2022-jp?b?W2phIDFdIBskQkZ8S1w4bBsoQg==?=')

    def test_other_headers_are_still_added_when_the_prefix_is_abandoned(self):
        msg, msgdata = self.cook(JOERG_LATIN1)
        self.assertEqual(msg['x-beenthere'], 'u@localhost.localdomain')
        self.assertEqual(msg['precedence'], 'list')



class NumberedPrefixTest(CookHeadersTestCase):
    def test_percent_d_is_the_post_number(self):
        self.mlist.subject_prefix = '[U %d] '
        self.assertEqual(self.prefixed(b'hi'), '[U 7] hi')
        self.assertEqual(self.prefixed(b'Re: hi'), '[U 7] Re: hi')

    def test_padded_number(self):
        self.mlist.subject_prefix = '[U %05d] '
        self.assertEqual(self.prefixed(b'hi'), '[U 00007] hi')

    def test_number_is_taken_from_a_float_post_id(self):
        self.mlist.post_id = 12.0
        self.mlist.subject_prefix = '[U %d] '
        self.assertEqual(self.prefixed(b'hi'), '[U 12] hi')

    def test_earlier_numbers_are_replaced(self):
        self.mlist.subject_prefix = '[U %d] '
        for subject in (b'[U 3] hi', b'[U   3] hi', b'[U 12345] hi',
                        b'Re: [U 3] hi'):
            wire = self.prefixed(subject)
            self.assertEqual(wire.replace('Re: ', ''), '[U 7] hi', subject)

    def test_numbered_prefix_forces_the_new_style(self):
        self.mlist.subject_prefix = '[U %d] '
        self.assertEqual(self.prefixed(b'Re: [U 3] hi'), '[U 7] Re: hi')

    def test_padded_number_matches_unpadded_older_numbers(self):
        self.mlist.subject_prefix = '[U %05d] '
        self.assertEqual(self.prefixed(b'[U 00003] hi'), '[U 00007] hi')
        self.assertEqual(self.prefixed(b'[U 3] hi'), '[U 00007] hi')

    def test_literal_percent_in_the_prefix(self):
        # "%]" is a bad format, which the handler treats as an unusable
        # subject.
        self.mlist.subject_prefix = '[100%] '
        self.assertEqual(self.prefixed(b'hi'), 'hi')
        # Without a number there is no interpolation, so "%%" stays.
        self.mlist.subject_prefix = '[100%%] '
        self.assertEqual(self.prefixed(b'hi'), '[100%%] hi')



class NonAsciiPrefixTest(CookHeadersTestCase):
    """A non-ASCII prefix, as a byte string in the charset of the list."""

    def setUp(self):
        CookHeadersTestCase.setUp(self)
        self.speak('de')
        self.mlist.subject_prefix = self.listtext(
            b'[L' + UE.encode('latin-1') + b'ftung] ')

    def test_prefix_is_added_with_old_style_prefixing(self):
        # The list holds the prefix as text, as it held a prefix set through
        # the web (a unicode object in Python 2), and it is added in UTF-8.
        for subject, wire in (
                (b'hi', '=?utf-8?b?W0zDvGZ0dW5nXSA=?= hi'),
                (b'=?iso-8859-1?q?J=F6rg?=',
                 '=?utf-8?b?W0zDvGZ0dW5nXSA=?= =?iso-8859-1?q?J=F6rg?=')):
            msg, msgdata = self.cook(subject)
            self.assertEqual(self.wire(msg['subject']), wire)
            self.assertEqual(msg['x-beenthere'], 'u@localhost.localdomain')

    def test_unicode_prefix_is_added_with_old_style_prefixing(self):
        # A prefix held as text is added.
        self.mlist.subject_prefix = u'[L\xfcftung] '
        # (with the doubled separator seen with the new style, too)
        msg, msgdata = self.cook(b'hi')
        self.assertEqual(self.decoded(msg['subject']), u'[L\xfcftung]  hi')

    def test_prefix_is_added_with_new_style_prefixing(self):
        self.patch(self.mm_cfg, 'OLD_STYLE_PREFIXING', 0)
        msg, msgdata = self.cook(b'=?iso-8859-1?q?J=F6rg?=')
        self.assertEqual(self.wire(msg['subject']),
                         '=?iso-8859-1?q?=5BL=FCftung=5D_?= '
                         '=?iso-8859-1?q?J=F6rg?=')
        self.assertEqual(self.decoded(msg['subject']), u'[L\xfcftung] J\xf6rg')

    def test_re_takes_the_charset_of_the_prefix_with_new_style(self):
        self.patch(self.mm_cfg, 'OLD_STYLE_PREFIXING', 0)
        self.assertEqual(self.prefixed(b'Re: hi'),
                         '=?iso-8859-1?q?=5BL=FCftung=5D_?= '
                         '=?iso-8859-1?q?Re=3A_?= hi')

    def test_ascii_subject_with_new_style_prefixing(self):
        # The separator is added twice: once by the prefix, once by the
        # handler.
        self.patch(self.mm_cfg, 'OLD_STYLE_PREFIXING', 0)
        msg, msgdata = self.cook(b'hi')
        self.assertEqual(self.decoded(msg['subject']), u'[L\xfcftung]  hi')

    def test_japanese_prefix_with_new_style_prefixing(self):
        self.speak('ja')
        self.patch(self.mm_cfg, 'OLD_STYLE_PREFIXING', 0)
        self.mlist.subject_prefix = self.listtext(b'[' + KONN_EUCJP + b'] ')
        msg, msgdata = self.cook(b'hi')
        self.assertEqual(self.decoded(msg['subject']),
                         u'[' + KONN_TEXT + u']  hi')



class ListHeadersTest(CookHeadersTestCase):
    def setUp(self):
        CookHeadersTestCase.setUp(self)
        self.mlist.subject_prefix = ''

    def test_standard_headers(self):
        msg, msgdata = self.cook()
        self.assertEqual(msg['x-beenthere'], 'u@localhost.localdomain')
        self.assertEqual(msg['precedence'], 'list')
        self.assertEqual(msg['x-mailman-version'], self.mm_cfg.VERSION)
        self.assertEqual(msg['list-id'], '<u.localhost.localdomain>')
        self.assertEqual(msg['list-post'], '<mailto:u@localhost.localdomain>')
        self.assertEqual(msg['list-help'],
                         '<mailto:u-request@localhost.localdomain'
                         '?subject=help>')
        self.assertEqual(msg['list-archive'],
                         '<http://localhost.localdomain/pipermail/u/>')
        self.assertEqual(msg['subject'], 'test')
        self.assertEqual(msgdata['original_sender'], 'author@example.com')

    def test_existing_beenthere_is_kept_and_extended(self):
        msg, msgdata = self.cook(headers=[b'X-BeenThere: other@example.com',
                                          b'Precedence: bulk'])
        self.assertEqual(msg.get_all('x-beenthere'),
                         ['other@example.com', 'u@localhost.localdomain'])
        self.assertEqual(msg.get_all('precedence'), ['bulk'])

    def test_existing_list_headers_are_replaced(self):
        msg, msgdata = self.cook(headers=[b'List-Id: <old.example.com>',
                                          b'List-Post: NO'])
        self.assertEqual(msg.get_all('list-id'), ['<u.localhost.localdomain>'])
        self.assertEqual(msg.get_all('list-post'),
                         ['<mailto:u@localhost.localdomain>'])

    def test_no_list_headers_when_disabled(self):
        self.mlist.include_rfc2369_headers = 0
        msg, msgdata = self.cook()
        self.assertIsNone(msg['list-id'])
        self.assertIsNone(msg['list-help'])
        self.assertEqual(msg['x-beenthere'], 'u@localhost.localdomain')
        msg, msgdata = self.cook(msgdata={'_nolist': 1})
        self.assertIsNone(msg['list-id'])

    def test_reduced_list_headers(self):
        msg, msgdata = self.cook(msgdata={'reduced_list_headers': 1})
        self.assertEqual(msg['x-list-administrivia'], 'yes')
        self.assertEqual(msg['list-id'], '<u.localhost.localdomain>')
        self.assertIsNone(msg['list-help'])

    def test_no_list_post_or_archive_when_off(self):
        self.mlist.include_list_post_header = 0
        self.mlist.archive = 0
        msg, msgdata = self.cook()
        self.assertIsNone(msg['list-post'])
        self.assertIsNone(msg['list-archive'])

    def test_noack_sets_x_ack(self):
        msg, msgdata = self.cook(msgdata={'noack': 1})
        self.assertEqual(msg['x-ack'], 'no')

    def test_list_id_with_a_description(self):
        self.mlist.description = 'plain list'
        msg, msgdata = self.cook()
        self.assertEqual(msg['list-id'],
                         'plain list <u.localhost.localdomain>')

    def test_list_id_with_a_german_description(self):
        self.speak('de')
        self.mlist.description = self.listtext(
            UE.upper().encode('latin-1') + b'ber uns')
        msg, msgdata = self.cook()
        self.assertEqual(msg['list-id'],
                         '=?iso-8859-1?q?=DCber_uns?= '
                         '<u.localhost.localdomain>')

    def test_list_id_with_a_japanese_description(self):
        self.speak('ja')
        self.mlist.description = self.listtext(KONN_EUCJP)
        msg, msgdata = self.cook()
        self.assertEqual(msg['list-id'],
                         '=?iso-2022-jp?b?GyRCJDMkcxsoQg==?= '
                         '<u.localhost.localdomain>')

    def test_non_ascii_description_of_an_english_list_uses_latin1(self):
        self.mlist.description = self.listtext(JOERG_LATIN1)
        msg, msgdata = self.cook()
        self.assertEqual(msg['list-id'],
                         '=?iso-8859-1?q?J=F6rg?= <u.localhost.localdomain>')



class ReplyToTest(CookHeadersTestCase):
    def setUp(self):
        CookHeadersTestCase.setUp(self)
        self.mlist.subject_prefix = ''
        self.mlist.description = ''

    def added(self, **kw):
        msg, msgdata = self.cook(**kw)
        return msg, msgdata.get('add_header', {})

    def test_reply_to_the_poster_adds_nothing(self):
        self.mlist.reply_goes_to_list = 0
        self.mlist.first_strip_reply_to = 1
        msg, added = self.added(headers=[b'Reply-To: x@example.com'])
        self.assertEqual(added, {})
        self.assertIsNone(msg['reply-to'])

    def test_reply_to_the_list_goes_through_add_header(self):
        self.mlist.reply_goes_to_list = 1
        msg, added = self.added()
        self.assertEqual(added, {'Reply-To': 'u@localhost.localdomain'})

    def test_reply_to_the_list_names_it_with_an_encoded_description(self):
        self.mlist.reply_goes_to_list = 1
        self.speak('de')
        self.mlist.description = self.listtext(
            UE.upper().encode('latin-1') + b'ber uns')
        msg, added = self.added()
        self.assertEqual(added['Reply-To'],
                         '=?iso-8859-1?q?=DCber_uns?= '
                         '<u@localhost.localdomain>')

    def test_japanese_description_in_reply_to(self):
        self.mlist.reply_goes_to_list = 1
        self.speak('ja')
        self.mlist.description = self.listtext(KONN_EUCJP)
        msg, added = self.added()
        self.assertEqual(added['Reply-To'],
                         '=?iso-2022-jp?b?GyRCJDMkcxsoQg==?= '
                         '<u@localhost.localdomain>')

    def test_explicit_reply_to_address(self):
        self.mlist.reply_goes_to_list = 2
        self.mlist.reply_to_address = 'discuss@example.com'
        msg, added = self.added()
        self.assertEqual(added, {'Reply-To': 'discuss@example.com'})

    def test_original_reply_to_is_kept_and_extended(self):
        self.mlist.reply_goes_to_list = 2
        self.mlist.reply_to_address = 'discuss@example.com'
        self.mlist.first_strip_reply_to = 0
        msg, added = self.added(headers=[b'Reply-To: x@example.com'])
        self.assertEqual(added['Reply-To'],
                         'discuss@example.com, x@example.com')

    def test_personalised_lists_get_the_list_in_cc(self):
        self.mlist.personalize = 2
        self.mlist.reply_goes_to_list = 0
        msg, added = self.added(headers=[b'Cc: other@example.com'])
        self.assertEqual(added['Cc'],
                         'other@example.com, u@localhost.localdomain')



class FromMungingTest(CookHeadersTestCase):
    """from_is_list: the author's name is shown "via" the list."""

    def setUp(self):
        CookHeadersTestCase.setUp(self)
        self.mlist.subject_prefix = ''
        self.mlist.from_is_list = 1

    def munged(self, sender, lang=None):
        raw = mime_raw([], b'body\n')
        if sender is None:
            raw = raw.replace(b'From: author@example.com\n', b'')
        else:
            raw = raw.replace(b'From: author@example.com',
                              b'From: ' + sender)
        if lang:
            self.speak(lang)
        msg = self.parse(raw)
        msgdata = {}
        self.CookHeaders.process(self.mlist, msg, msgdata)
        return msg, msgdata['add_header']

    def test_from_is_replaced_later_through_add_header(self):
        msg, added = self.munged(b'"Joe" <a@example.com>')
        self.assertEqual(msg['from'], '"Joe" <a@example.com>')
        self.assertEqual(added['From'], 'Joe via U <u@localhost.localdomain>')
        self.assertEqual(added['Reply-To'], 'Joe <a@example.com>')

    def test_encoded_name_in_the_charset_of_the_list(self):
        for lang, expected in (
                ('en', '=?utf-8?q?J=C3=B6rg_via_U?='),
                ('de', '=?iso-8859-1?q?J=F6rg_via_U?=')):
            msg, added = self.munged(b'=?utf-8?b?SsO2cmc=?= <a@example.com>',
                                     lang)
            self.assertEqual(added['From'],
                             expected + ' <u@localhost.localdomain>')
            self.assertEqual(added['Reply-To'],
                             '=?utf-8?b?SsO2cmc=?= <a@example.com>')

    def test_japanese_name_in_a_japanese_list(self):
        msg, added = self.munged(b'=?euc-jp?b?pLOk8w==?= <a@example.com>',
                                 'ja')
        self.assertEqual(
            added['From'],
            '=?iso-2022-jp?b?GyRCJDMkcxsoQiAoVSAbJEI3UE0zGyhCKQ==?= '
            '<u@localhost.localdomain>')
        self.assertEqual(self.decoded(added['From'].split(' <')[0]),
                         KONN_TEXT + u' (U 経由)')

    def test_name_in_another_charset_is_recoded_as_utf8(self):
        msg, added = self.munged(b'=?euc-jp?b?pLOk8w==?= <a@example.com>',
                                 'de')
        self.assertEqual(added['From'],
                         '=?utf-8?b?44GT44KTIHZpYSBV?= '
                         '<u@localhost.localdomain>')

    def test_address_only_gets_its_domain_masked(self):
        msg, added = self.munged(b'a@example.com')
        self.assertEqual(added['From'],
                         'a--- via U <u@localhost.localdomain>')

    def test_member_name_is_used_when_there_is_none(self):
        self.mlist.addNewMember('a@example.com', realname=JOERG_TEXT)
        msg, added = self.munged(b'a@example.com', 'de')
        self.assertEqual(added['From'],
                         '=?iso-8859-1?q?J=F6rg_via_U?= '
                         '<u@localhost.localdomain>')

    def test_raw_8bit_name_is_replaced(self):
        # The undecodable byte is lost: U+FFFD is encoded in the header.
        msg, added = self.munged(JOERG_LATIN1 + b' <a@example.com>')
        self.assertEqual(added['From'],
                         '=?utf-8?b?Su+/vXJnIHZpYSBV?= '
                         '<u@localhost.localdomain>')

    def test_several_or_no_from_addresses_use_the_envelope_sender(self):
        msg, added = self.munged(b'a@x.com, b@x.com')
        self.assertEqual(added['From'],
                         'a--- via U <u@localhost.localdomain>')
        self.assertEqual(added['Reply-To'], 'a@x.com')
        msg, added = self.munged(None)
        self.assertEqual(added['From'], 'via U <u@localhost.localdomain>')

    def test_internal_messages_keep_their_from(self):
        msg = self.parse(mime_raw([], b'body\n'))
        msgdata = {'_fasttrack': 1}
        self.CookHeaders.process(self.mlist, msg, msgdata)
        self.assertNotIn('From', msgdata.get('add_header', {}))


if __name__ == '__main__':
    unittest.main()
