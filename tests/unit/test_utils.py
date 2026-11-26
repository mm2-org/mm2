# -*- coding: utf-8 -*-
"""Mailman.Utils: addresses, HTML and text helpers, templates, DMARC.

Mailman runs under Python 2, where a string is either bytes (``str``) or
text (``unicode``).  The tests assert the type each function returns as
well as its value, with the same input given as UTF-8 bytes, ISO-8859-1
bytes and text, because the type and the handling of non-ASCII input are
what a port to Python 3 changes.
"""
from __future__ import print_function

import io
import json
import os
import unittest

from mmtest.compat import text_type
from unit.base import UnitTestCase
from unit.mailfix import (JOERG_LATIN1, JOERG_TEXT, JOERG_UTF8, KONN_EUCJP,
                          KONN_TEXT)



class UtilsTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Utils, Errors, mm_cfg
        self.Utils = Utils
        self.Errors = Errors
        self.mm_cfg = mm_cfg



class ValidateEmailTest(UtilsTestCase):
    def test_good_addresses(self):
        for addr in ('a@example.com', 'a+b@example.com', 'a.b-c_d@x.y.example',
                     'A@EXAMPLE.COM'):
            self.assertIsNone(self.Utils.ValidateEmail(addr), addr)

    def test_a_list_checks_the_last_item(self):
        # A form field given twice reaches the caller as a list.
        self.assertIsNone(
            self.Utils.ValidateEmail(['bad address', 'x@example.com']))
        self.assertRaises(self.Errors.MMBadEmailError,
                          self.Utils.ValidateEmail, ['x@example.com', 'b'])
        self.assertRaises(self.Errors.MMBadEmailError,
                          self.Utils.ValidateEmail, [])

    def test_missing_or_short_domain_is_bad(self):
        for addr in ('', 'a', 'a@', 'a@b', '@example.com', 'a b@example.com'):
            self.assertRaises(self.Errors.MMBadEmailError,
                              self.Utils.ValidateEmail, addr)

    def test_hostile_characters(self):
        for addr in ('a<b@example.com', 'a,b@example.com', 'a"b@example.com',
                     'a:b@example.com', 'a@example.com\n', 'a\\b@example.com',
                     'a@-x.com', 'a@x..com', 'a@x_y.com'):
            self.assertRaises(self.Errors.MMHostileAddress,
                              self.Utils.ValidateEmail, addr)

    def test_the_error_carries_the_address(self):
        try:
            self.Utils.ValidateEmail('a@b')
        except self.Errors.MMBadEmailError as e:
            self.assertEqual(e.args, ('a@b',))
        else:
            self.fail('no exception')

    def test_non_ascii_local_part_is_hostile(self):
        for addr in (u'j\xf6@example.com', b'j\xc3\xb6@example.com',
                     b'j\xf6@example.com'):
            self.assertRaises(self.Errors.MMHostileAddress,
                              self.Utils.ValidateEmail, addr)

    def test_non_ascii_domain_is_hostile(self):
        for addr in (u'a@ex\xe4mple.com', b'a@ex\xc3\xa4mple.com',
                     b'a@ex\xe4mple.com'):
            self.assertRaises(self.Errors.MMHostileAddress,
                              self.Utils.ValidateEmail, addr)



class ParseAndCaseTest(UtilsTestCase):
    def test_parse_email_lowercases_and_splits_the_domain(self):
        self.assertEqual(self.Utils.ParseEmail('A@B.Example.COM'),
                         ('a', ['b', 'example', 'com']))

    def test_parse_email_without_a_domain(self):
        self.assertEqual(self.Utils.ParseEmail('ABC'), ('abc', None))
        # An at sign in the first position is not a domain separator.
        self.assertEqual(self.Utils.ParseEmail('@X.com'), ('@x.com', None))

    def test_parse_email_non_ascii(self):
        user, domain = self.Utils.ParseEmail(u'J\xd6@X.COM')
        self.assertEqual((user, domain), (u'j\xf6', [u'x', u'com']))
        self.assertIsInstance(user, text_type)
        # Bytes are lowercased bytewise: the UTF-8 sequence of an
        # uppercase letter is left alone.
        user, domain = self.Utils.ParseEmail(b'J\xc3\x96@X.com')
        self.assertEqual((user, domain), (b'j\xc3\x96', [b'x', b'com']))
        self.assertIsInstance(user, bytes)

    def test_lcdomain_lowercases_only_the_domain(self):
        lc = self.Utils.LCDomain
        self.assertEqual(lc('Aa@B.Example.COM'), 'Aa@b.example.com')
        self.assertEqual(lc('NoDomain'), 'NoDomain')
        self.assertEqual(lc('@X.com'), '@x.com')

    def test_lcdomain_keeps_the_type_and_the_local_part(self):
        res = self.Utils.LCDomain(u'J\xd6@X.COM')
        self.assertEqual(res, u'J\xd6@x.com')
        self.assertIsInstance(res, text_type)
        res = self.Utils.LCDomain(b'J\xc3\x96@X.com')
        self.assertEqual(res, b'J\xc3\x96@x.com')
        self.assertIsInstance(res, bytes)

    def test_obscure_and_unobscure(self):
        u = self.Utils
        self.assertEqual(u.ObscureEmail('a@b.c'), 'a--at--b.c')
        self.assertEqual(u.ObscureEmail('a@b.c', for_text=True), 'a at b.c')
        self.assertEqual(u.UnobscureEmail('a--at--b.c'), 'a@b.c')
        self.assertEqual(u.UnobscureEmail('a@b.c'), 'a@b.c')
        self.assertEqual(u.ObscureEmail(u'j\xf6@b.c'), u'j\xf6--at--b.c')

    def test_check_eq_domains(self):
        check = self.Utils.check_eq_domains
        groups = 'domain1, domain2; mac.com, me.com, icloud.com;\n a, b'
        self.assertEqual(check('user@me.com', groups),
                         ['user@mac.com', 'user@icloud.com'])
        # The domain is compared in lower case, the local part is kept.
        self.assertEqual(check('User@ME.com', 'mac.com,me.com'),
                         ['User@mac.com'])
        self.assertEqual(check('user@x.com', groups), [])
        self.assertEqual(check('nodomain', groups), [])
        self.assertEqual(check('user@me.com', ''), [])

    def test_check_eq_domains_non_ascii_local_part(self):
        check = self.Utils.check_eq_domains
        res = check(u'J\xf6@me.com', u'mac.com,me.com')
        self.assertEqual(res, [u'J\xf6@mac.com'])
        self.assertIsInstance(res[0], text_type)
        res = check(b'J\xc3\xb6@me.com', 'mac.com,me.com')
        self.assertEqual(res, [b'J\xc3\xb6@mac.com'])
        self.assertIsInstance(res[0], bytes)



class WebsafeTest(UtilsTestCase):
    def test_escapes_markup_and_quotes(self):
        self.assertEqual(
            self.Utils.websafe('<a href="x">\'s\'</a>'),
            "&lt;a href=&quot;x&quot;&gt;'s'&lt;/a&gt;")

    def test_existing_entities_are_not_escaped_twice(self):
        s = '&amp; &#38; &eacute; &bogus'
        self.assertEqual(self.Utils.websafe(s),
                         '&amp; &#38; &eacute; &amp;bogus')
        self.assertEqual(self.Utils.websafe(s, doubleescape=True),
                         '&amp;amp; &amp;#38; &amp;eacute; &amp;bogus')

    def test_a_list_uses_the_last_item(self):
        self.assertEqual(self.Utils.websafe(['a', '<b>']), '&lt;b&gt;')
        self.assertEqual(self.Utils.websafe([]), '')

    def test_bytes_pass_through_unchanged(self):
        for raw in (JOERG_UTF8, JOERG_LATIN1):
            res = self.Utils.websafe(raw + b'<')
            self.assertEqual(res, raw + b'&lt;')
            self.assertIsInstance(res, bytes)

    def test_text_stays_text(self):
        res = self.Utils.websafe(JOERG_TEXT + u'<&')
        self.assertEqual(res, JOERG_TEXT + u'&lt;&amp;')
        self.assertIsInstance(res, text_type)

    def test_broken_browser_workaround_applies_to_bytes_only(self):
        self.patch(self.mm_cfg, 'BROKEN_BROWSER_WORKAROUND', 1)
        self.patch(self.mm_cfg, 'BROKEN_BROWSER_REPLACEMENTS',
                   {b'\xc2\xa0': b' '})
        self.assertEqual(self.Utils.websafe(b'a\xc2\xa0b'), b'a b')
        self.assertEqual(self.Utils.websafe(u'a\xa0b'), u'a\xa0b')



class SmallHelpersTest(UtilsTestCase):
    def test_nntpsplit(self):
        split = self.Utils.nntpsplit
        self.assertEqual(split('news.example.com:1119'),
                         ('news.example.com', 1119))
        self.assertEqual(split('news.example.com'), ('news.example.com', 119))
        self.assertEqual(split('news:abc'), ('news:abc', 119))
        self.assertEqual(split('news:1:2'), ('news:1:2', 119))
        self.assertEqual(split(''), ('', 119))

    def test_language_tables(self):
        u = self.Utils
        self.assertEqual(u.GetCharSet('en'), 'us-ascii')
        self.assertEqual(u.GetCharSet('de'), 'iso-8859-1')
        self.assertEqual(u.GetCharSet('fr'), 'iso-8859-1')
        self.assertEqual(u.GetCharSet('ja'), 'euc-jp')
        self.assertEqual(u.GetLanguageDescr('ja'), 'Japanese')
        self.assertEqual(u.GetDirection('de'), 'ltr')
        self.assertTrue(u.IsLanguage('ja'))
        self.assertFalse(u.IsLanguage('xx'))
        self.assertRaises(KeyError, u.GetCharSet, 'xx')

    def test_charset_names_are_native_strings(self):
        self.assertIsInstance(self.Utils.GetCharSet('ja'), str)

    def test_get_domain_defaults_to_the_site_url_host(self):
        for var in ('HTTP_HOST', 'SERVER_NAME', 'SERVER_PORT'):
            self.setenv(var, '')
            os.environ.pop(var)
        self.assertEqual(self.Utils.get_domain(), 'localhost.localdomain')

    def test_get_domain_virtual_host_overview(self):
        self.setenv('HTTP_HOST', 'Foo.Example.COM:8080')
        self.setenv('SERVER_PORT', '8080')
        self.assertEqual(self.Utils.get_domain(), 'foo.example.com')
        self.patch(self.mm_cfg, 'VIRTUAL_HOST_OVERVIEW', 0)
        self.assertEqual(self.Utils.get_domain(), 'localhost.localdomain')

    def test_get_domain_escapes_the_host(self):
        self.setenv('HTTP_HOST', 'a<b>.example.com')
        self.setenv('SERVER_PORT', '80')
        self.assertEqual(self.Utils.get_domain(), 'a&lt;b&gt;.example.com')



class WrapTest(UtilsTestCase):
    def test_fills_paragraphs_at_the_column(self):
        res = self.Utils.wrap('word ' * 30)
        lines = res.split('\n')
        self.assertEqual(len(lines), 3)
        self.assertEqual(lines[0], ' '.join(['word'] * 14))
        self.assertTrue(all(len(l) <= 70 for l in lines))

    def test_paragraphs_and_leading_whitespace(self):
        res = self.Utils.wrap('a\n\nb  c\n  indented line that stays\nx', 20)
        self.assertEqual(res, 'a\n\nb  c\n  indented line that\nstays\nx')

    def test_long_word_is_not_broken(self):
        self.assertEqual(self.Utils.wrap('x' * 30 + ' y', 10),
                         'x' * 30 + ' \ny')

    def test_bytes_count_bytes_and_text_counts_characters(self):
        # The wrap column is measured in the units of the argument, so the
        # same text wraps differently as UTF-8 bytes and as text.
        as_bytes = self.Utils.wrap(u'\xf6 '.encode('utf-8') * 20, 10)
        self.assertIsInstance(as_bytes, bytes)
        self.assertEqual(as_bytes.split(b'\n')[0],
                         u'\xf6 \xf6 \xf6'.encode('utf-8'))
        as_text = self.Utils.wrap(u'\xf6 ' * 20, 10)
        self.assertIsInstance(as_text, text_type)
        self.assertEqual(as_text.split(u'\n')[0], u'\xf6 \xf6 \xf6 \xf6 \xf6')



class CanonStrTest(UtilsTestCase):
    """canonstr() makes text, uncanonstr() a byte string for a page."""

    def test_uquote_replaces_each_byte_or_character(self):
        self.assertEqual(self.Utils.uquote(u'\xf6'), '&#246;')
        self.assertEqual(self.Utils.uquote(b'\xf6'), '&#246;')
        # Bytes are quoted one by one, not as characters.
        self.assertEqual(self.Utils.uquote(JOERG_UTF8), 'J&#195;&#182;rg')
        self.assertEqual(self.Utils.uquote('abc'), 'abc')

    def test_uquote_returns_a_native_string(self):
        self.assertIsInstance(self.Utils.uquote(u'\xf6'), str)

    def test_uncanonstr_ascii_is_returned_as_bytes(self):
        for lang in (None, 'en', 'de', 'ja'):
            for arg in ('abc', u'abc'):
                res = self.Utils.uncanonstr(arg, lang)
                self.assertEqual(res, 'abc')
                self.assertIsInstance(res, str)
        self.assertEqual(self.Utils.uncanonstr(None), '')

    def test_uncanonstr_encodes_text_in_the_charset_of_the_language(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(u'\xf6', 'de'), b'\xf6')
        self.assertEqual(un(u'\xf6', 'fr'), b'\xf6')
        self.assertEqual(un(KONN_TEXT, 'ja'), KONN_EUCJP)
        self.assertIsInstance(un(KONN_TEXT, 'ja'), bytes)

    def test_uncanonstr_uses_references_for_unencodable_text(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(u'\xf6'), '&#246;')
        self.assertEqual(un(u'\xf6', 'en'), '&#246;')
        self.assertEqual(un(KONN_TEXT, 'de'), '&#12371;&#12435;')

    def test_uncanonstr_bytes_valid_in_the_charset_are_unchanged(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(JOERG_LATIN1, 'de'), JOERG_LATIN1)
        # Latin-1 accepts any byte, so UTF-8 bytes are "valid" too.
        self.assertEqual(un(JOERG_UTF8, 'de'), JOERG_UTF8)
        self.assertEqual(un(KONN_EUCJP, 'ja'), KONN_EUCJP)

    def test_uncanonstr_bytes_invalid_in_the_charset_are_quoted(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(JOERG_LATIN1), 'J&#246;rg')
        self.assertEqual(un(JOERG_UTF8, 'en'), 'J&#195;&#182;rg')
        self.assertEqual(un(JOERG_LATIN1, 'ja'), 'J&#246;rg')
        self.assertEqual(un(u'\xe3\x81\x93'.encode('latin-1'), 'ja'),
                         '&#227;&#129;&#147;')

    def test_canonstr_returns_text(self):
        cs = self.Utils.canonstr
        for arg in ('abc', u'abc'):
            res = cs(arg, 'de')
            self.assertEqual(res, u'abc')
            self.assertIsInstance(res, text_type)

    def test_canonstr_decodes_bytes_as_latin1_by_default(self):
        cs = self.Utils.canonstr
        self.assertEqual(cs(JOERG_LATIN1), JOERG_TEXT)
        self.assertEqual(cs(JOERG_LATIN1, 'en'), JOERG_TEXT)
        self.assertEqual(cs(JOERG_LATIN1, 'de'), JOERG_TEXT)
        # UTF-8 bytes come out as mojibake, not an error.
        self.assertEqual(cs(JOERG_UTF8), u'J\xc3\xb6rg')
        self.assertEqual(cs(JOERG_UTF8, 'de'), u'J\xc3\xb6rg')

    def test_canonstr_decodes_bytes_in_the_charset_of_the_language(self):
        cs = self.Utils.canonstr
        self.assertEqual(cs(KONN_EUCJP, 'ja'), KONN_TEXT)
        # Bytes that are not valid there are replaced (the invalid lead
        # byte takes the following one with it).
        self.assertEqual(cs(JOERG_LATIN1, 'ja'), u'J\ufffdg')

    def test_canonstr_text_is_unchanged(self):
        for lang in (None, 'en', 'de', 'ja'):
            self.assertEqual(self.Utils.canonstr(JOERG_TEXT, lang),
                             JOERG_TEXT)

    def test_canonstr_resolves_html_references(self):
        res = self.Utils.canonstr('a&amp;b&#246;&eacute;&bogus;&#xyz;c', 'de')
        self.assertEqual(res, u'a&b\xf6\xe9?&#xyz;c')
        self.assertIsInstance(res, text_type)

    def test_round_trip_through_the_page_charset(self):
        for lang, text in (('de', JOERG_TEXT), ('ja', KONN_TEXT),
                           ('en', u'plain')):
            page = self.Utils.uncanonstr(text, lang)
            self.assertEqual(self.Utils.canonstr(page, lang), text)

    def test_round_trip_of_text_the_page_cannot_hold(self):
        page = self.Utils.uncanonstr(u'\xf6', 'en')
        self.assertEqual(page, '&#246;')
        self.assertEqual(self.Utils.canonstr(page, 'en'), u'\xf6')



class OnelineTest(UtilsTestCase):
    def test_decodes_rfc2047_into_the_charset(self):
        res = self.Utils.oneline('=?utf-8?b?w7Y=?= x', 'utf-8')
        self.assertEqual(res, b'\xc3\xb6 x')
        self.assertIsInstance(res, bytes)
        res = self.Utils.oneline('=?iso-8859-1?q?=F6?= x', 'iso-8859-1')
        self.assertEqual(res, b'\xf6 x')
        res = self.Utils.oneline('=?iso-8859-1?q?=F6?= x', 'utf-8')
        self.assertEqual(res, b'\xc3\xb6 x')

    def test_unrepresentable_characters_become_question_marks(self):
        self.assertEqual(
            self.Utils.oneline('=?utf-8?b?w7Y=?=', 'us-ascii'), b'?')

    def test_joins_lines(self):
        self.assertEqual(self.Utils.oneline('plain\r\nline', 'us-ascii'),
                         b'plainline')

    def test_undecodable_header_is_returned_in_one_line(self):
        self.assertEqual(self.Utils.oneline('=?bogus?q?x?=\nz', 'utf-8'),
                         '=?bogus?q?x?=z')

    def test_raw_8bit_bytes_pass_through(self):
        self.assertEqual(self.Utils.oneline(JOERG_UTF8, 'utf-8'), JOERG_UTF8)



class DollarPercentTest(UtilsTestCase):
    def test_to_dollar(self):
        td = self.Utils.to_dollar
        self.assertEqual(td('%(a)s and %%(b)s $5 %(c)sx'),
                         '$a and $b $$5 ${c}x')
        self.assertEqual(td('%(a)s'), '$a')
        self.assertEqual(td('100%% $$'), '100% $$$$')
        self.assertEqual(td(''), '')

    def test_to_percent(self):
        tp = self.Utils.to_percent
        self.assertEqual(tp('$a ${b}c $$ $'), '%(a)s %(b)sc $ $')
        self.assertEqual(tp('${a}b $c'), '%(a)sb %(c)s')
        self.assertEqual(tp('%x'), '%%x')
        self.assertEqual(tp('$5'), '$5')

    def test_conversions_keep_non_ascii_text_and_bytes(self):
        res = self.Utils.to_dollar(u'%(name)s \xf6')
        self.assertEqual(res, u'$name \xf6')
        self.assertIsInstance(res, text_type)
        res = self.Utils.to_percent(b'$name \xc3\xb6')
        self.assertEqual(res, b'%(name)s \xc3\xb6')
        self.assertIsInstance(res, bytes)

    def test_identifiers(self):
        u = self.Utils
        self.assertEqual(u.dollar_identifiers('$a ${b}c $$ $ $5'),
                         {'a': True, 'b': True})
        self.assertEqual(u.dollar_identifiers(u'$\xf6 $a'), {'a': True})
        self.assertEqual(u.percent_identifiers('%(a)s %(b)d %%(c)s'),
                         {'a': True, 'b': True, 'c': True})
        self.assertEqual(u.percent_identifiers('plain'), {})



class SuspiciousHTMLTest(UtilsTestCase):
    def test_flags_scripts_and_event_handlers(self):
        for html in ('<script>', '<a onclick="x">', 'javascript:foo',
                     '<img src=x onerror=1>', '<iframe>', u'<iframe>'):
            self.assertTrue(self.Utils.suspiciousHTML(html), html)

    def test_flags_encoded_and_obfuscated_tags(self):
        for html in ('&#60;script&#62;', '<scr\x00ipt>'):
            self.assertTrue(self.Utils.suspiciousHTML(html), html)

    def test_leaves_ordinary_markup_alone(self):
        for html in ('<b>hi</b>', '&lt;script', 'plain', ''):
            self.assertFalse(self.Utils.suspiciousHTML(html), html)

    def test_non_ascii_content_is_not_suspicious(self):
        for html in (JOERG_UTF8, JOERG_LATIN1, JOERG_TEXT,
                     b'<p>' + JOERG_UTF8 + b'</p>'):
            self.assertFalse(self.Utils.suspiciousHTML(html), repr(html))



class TemplateTest(UtilsTestCase):
    """findtext() and maketext() read templates/<lang>/<name>."""

    NAME = 'subauth.txt'

    def args(self, **kw):
        d = {'username': u'J\xf6rg', 'listname': 'u', 'hostname': 'h',
             'admindb_url': 'http://h/admindb'}
        d.update(kw)
        return d

    def test_english_template_is_found_with_its_path(self):
        text, path = self.Utils.findtext(self.NAME, self.args(), lang='en',
                                         raw=True)
        self.assertTrue(path.endswith(os.path.join('templates', 'en',
                                                   self.NAME)))
        self.assertIn(u'For:', text)
        self.assertIn(u'J\xf6rg', text)
        self.assertIsInstance(text, text_type)

    def test_german_template_with_text_argument(self):
        text = self.Utils.maketext(self.NAME, self.args(), lang='de',
                                   raw=True)
        self.assertIsInstance(text, text_type)
        self.assertIn(u'Genehmigung ist f\xfcr', text)
        self.assertIn(u'F\xfcr:    J\xf6rg', text)

    def test_german_template_with_utf8_bytes_argument(self):
        # The template is ISO-8859-1 bytes: bytes in the dictionary are
        # inserted unchanged, so the result mixes the two encodings.
        text = self.Utils.maketext(self.NAME, self.args(username=JOERG_UTF8),
                                   lang='de', raw=True)
        self.assertIsInstance(text, bytes)
        self.assertIn(b'F\xfcr:    J\xc3\xb6rg', text)

    def test_german_template_with_latin1_bytes_argument(self):
        text = self.Utils.maketext(
            self.NAME, self.args(username=JOERG_LATIN1), lang='de', raw=True)
        self.assertIsInstance(text, bytes)
        self.assertIn(b'F\xfcr:    J\xf6rg', text)

    def test_japanese_template_with_text_argument_is_decoded(self):
        text = self.Utils.maketext(self.NAME, self.args(), lang='ja',
                                   raw=True)
        self.assertIsInstance(text, text_type)
        self.assertIn(u'申請者:\tJ\xf6rg', text)

    def test_japanese_template_with_bytes_argument_stays_bytes(self):
        text = self.Utils.maketext(self.NAME, self.args(username=b'taro'),
                                   lang='ja', raw=True)
        self.assertIsInstance(text, bytes)
        self.assertIn(b'\xbf\xbd\xc0\xc1\xbc\xd4:\ttaro', text)
        self.assertIn(b'u@h', text)

    def test_japanese_template_with_ascii_unicode_dict(self):
        text = self.Utils.maketext(self.NAME, self.args(username=u'taro'),
                                   lang='ja', raw=True)
        # Even an ASCII-only text value makes the result text: the
        # EUC-JP template is decoded for the interpolation.
        self.assertIsInstance(text, text_type)
        self.assertIn(u'申請者:\ttaro', text)

    def test_missing_keys_are_kept_for_a_byte_template(self):
        text = self.Utils.maketext(self.NAME, {'username': 'x'}, lang='de',
                                   raw=True)
        self.assertIn(b'%(listname)s@%(hostname)s', text)

    def test_no_dictionary_returns_the_template_as_is(self):
        text = self.Utils.maketext(self.NAME, None, lang='de', raw=True)
        self.assertIsInstance(text, bytes)
        self.assertIn(b'F\xfcr:    %(username)s', text)

    def test_missing_keys_of_a_decoded_template_are_not_kept(self):
        # Once the template had to be decoded (a text value in the
        # dictionary), the names of missing keys are text, so SafeDict
        # shows a "Missing key" marker instead of leaving %(name)s alone.
        # See "SafeDict marks missing keys of a decoded template" in
        # tests/KNOWN-BUGS.
        text = self.Utils.maketext(self.NAME, {'username': u'x'},
                                   lang='de', raw=True)
        self.assertIn(u"<Missing key: u'listname'>@<Missing key: u'hostname'>",
                      text)

    @unittest.expectedFailure
    def test_missing_keys_of_a_decoded_template_are_kept(self):
        # See "SafeDict marks missing keys of a decoded template" in
        # tests/KNOWN-BUGS.
        text = self.Utils.maketext(self.NAME, {'username': u'x'},
                                   lang='de', raw=True)
        self.assertIn(u'%(listname)s@%(hostname)s', text)

    def test_unknown_language_falls_back_to_the_server_language(self):
        text = self.Utils.maketext(self.NAME, {'username': 'x'}, lang='xx',
                                   raw=True)
        self.assertTrue(text.startswith(b'Your authorization is required'))

    def test_missing_template_is_an_ioerror(self):
        self.assertRaises(IOError, self.Utils.maketext, 'nonexist.txt', {},
                          lang='de')

    def test_the_list_language_is_used_without_a_lang(self):
        mlist = self.make_list()
        en = self.Utils.maketext(self.NAME, {}, mlist=mlist, raw=True)
        self.assertTrue(en.startswith(b'Your authorization'))
        mlist.preferred_language = 'de'
        de = self.Utils.maketext(self.NAME, {}, mlist=mlist, raw=True)
        self.assertTrue(de.startswith(b'Ihre Genehmigung'))

    def test_the_list_directory_overrides_the_site_template(self):
        mlist = self.make_list()
        mlist.preferred_language = 'de'
        os.mkdir(os.path.join(mlist.fullpath(), 'de'))
        path = os.path.join(mlist.fullpath(), 'de', self.NAME)
        with io.open(path, 'wb') as fp:
            fp.write(b'Eigene Vorlage f\xfcr %(listname)s\n')
        text, found = self.Utils.findtext(self.NAME, {'listname': u'u'},
                                          mlist=mlist, raw=True)
        self.assertEqual(found, path)
        self.assertEqual(text, u'Eigene Vorlage f\xfcr u\n')

    def test_wrap_is_applied_unless_raw(self):
        d = self.args(username=u'x ' * 60)
        raw = self.Utils.maketext(self.NAME, d, lang='de', raw=True)
        wrapped = self.Utils.maketext(self.NAME, d, lang='de')
        self.assertNotEqual(raw, wrapped)
        self.assertIsInstance(wrapped, text_type)
        self.assertEqual(wrapped.split(), raw.split())



class DMARCTest(UtilsTestCase):
    RECORDS = {
        '_dmarc.reject.example': ['v=DMARC1; p=reject'],
        '_dmarc.quarantine.example': ['v=DMARC1; p=quarantine'],
        '_dmarc.none.example': ['v=DMARC1; p=none'],
        '_dmarc.org.example': ['v=DMARC1; p=reject; sp=none'],
        '_dmarc.two.example': ['v=DMARC1; p=reject', 'v=DMARC1; p=none'],
        '_dmarc.junk.example': ['hello'],
    }

    def setUp(self):
        UtilsTestCase.setUp(self)
        path = os.path.join(os.environ['MMTEST_PREFIX'], 'dmarc-records.txt')
        with io.open(path, 'w', encoding='utf-8') as fp:
            fp.write(text_type(json.dumps(self.RECORDS)))
        self.addCleanup(os.remove, path)
        self.setenv('MMTEST_DNS_FILE', path)
        self.mlist = self.make_list()

    def prohibited(self, addr):
        return self.Utils.IsDMARCProhibited(self.mlist, addr)

    def test_reject_policy(self):
        self.assertIs(self.prohibited('a@reject.example'), True)

    def test_address_case_does_not_matter(self):
        self.assertIs(self.prohibited('A@REJECT.Example'), True)

    def test_non_ascii_local_part(self):
        self.assertIs(self.prohibited(u'\xf6@reject.example'), True)
        self.assertIs(self.prohibited(b'\xc3\xb6@reject.example'), True)
        self.assertIs(self.prohibited(b'\xf6@reject.example'), True)
        self.assertIs(self.prohibited(u'\xf6@none.example'), False)

    def test_no_record_or_no_domain(self):
        self.assertIs(self.prohibited('a@nodns.example'), False)
        self.assertIs(self.prohibited('nodomain'), False)
        self.assertIs(self.prohibited('@reject.example'), False)

    def test_record_that_is_not_dmarc_is_ignored(self):
        self.assertIs(self.prohibited('a@junk.example'), False)

    def test_only_the_first_record_of_an_answer_is_read(self):
        # The code only looks at the first record of each answer, so the
        # second record, which would make the result inconclusive, is not
        # seen and the first one (p=reject) decides.  See "DMARC check
        # reads one record per answer" in tests/KNOWN-BUGS.
        self.assertIs(self.prohibited('a@two.example'), True)

    @unittest.expectedFailure
    def test_two_dmarc_records_are_ignored(self):
        # The code comments say that more than one v=DMARC1 record is
        # ignored (RFC 7849).  See "DMARC check reads one record per
        # answer" in tests/KNOWN-BUGS.
        self.assertIs(self.prohibited('a@two.example'), False)

    def test_quarantine_follows_the_list_option(self):
        self.assertEqual(self.mlist.dmarc_quarantine_moderation_action, 1)
        self.assertIs(self.prohibited('a@quarantine.example'), True)
        self.mlist.dmarc_quarantine_moderation_action = 0
        self.assertIs(self.prohibited('a@quarantine.example'), False)

    def test_none_policy_needs_the_list_options(self):
        self.assertIs(self.prohibited('a@none.example'), False)
        self.mlist.dmarc_none_moderation_action = 1
        self.mlist.dmarc_quarantine_moderation_action = 1
        self.mlist.dmarc_moderation_action = 1
        self.assertIs(self.prohibited('a@none.example'), True)

    def test_organizational_domain_policy(self):
        # Without a public suffix list every domain is its own
        # organizational domain, so the sp= tag is not consulted.
        self.assertIs(self.prohibited('a@org.example'), True)
        self.assertIs(self.prohibited('a@sub.org.example'), False)


if __name__ == '__main__':
    unittest.main()
