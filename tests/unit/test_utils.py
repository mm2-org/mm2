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
import shutil
import sys
import tempfile
import time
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
        # Bytes reach Mailman as the text they decode to, with surrogate
        # escapes for those that are not UTF-8.
        for addr in (u'j\xf6@example.com', b'j\xc3\xb6@example.com',
                     b'j\xf6@example.com'):
            if isinstance(addr, bytes):
                addr = addr.decode('utf-8', 'surrogateescape')
            self.assertRaises(self.Errors.MMHostileAddress,
                              self.Utils.ValidateEmail, addr)

    def test_non_ascii_domain_is_hostile(self):
        for addr in (u'a@ex\xe4mple.com', b'a@ex\xc3\xa4mple.com',
                     b'a@ex\xe4mple.com'):
            if isinstance(addr, bytes):
                addr = addr.decode('utf-8', 'surrogateescape')
            self.assertRaises(self.Errors.MMHostileAddress,
                              self.Utils.ValidateEmail, addr)

    def test_characters_outside_latin1_are_hostile(self):
        # Python 2 rejected these as UTF-8 bytes (each byte is in
        # \177-\377); the Kelvin sign must not pass for a k either.
        for addr in (u'j\u0101@example.com', u'a@\u212a.com',
                     u'\u212a@example.com', u'j\udcf6@example.com'):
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
        # Only ASCII letters are lowercased, as in byte strings.
        user, domain = self.Utils.ParseEmail(u'J\xd6@X.COM')
        self.assertEqual((user, domain), (u'j\xd6', [u'x', u'com']))
        self.assertIsInstance(user, text_type)
        # Bytes that are not UTF-8, kept as surrogate escapes, are left
        # alone, as Python 2 left the byte.
        user, domain = self.Utils.ParseEmail(
            b'J\xd6@X.com'.decode('utf-8', 'surrogateescape'))
        self.assertEqual((user, domain), (u'j\udcd6', [u'x', u'com']))

    def test_lowercasing_is_ascii_only(self):
        # Python 2 lowercased the bytes: the Kelvin sign (U+212A) and
        # U+0130 stay as they are.
        u = self.Utils
        self.assertEqual(u.lower_ascii(u'AZaz\u212a\u0130\xc9'),
                         u'azaz\u212a\u0130\xc9')
        self.assertEqual(u.LCDomain(u'a@\u212a.com'), u'a@\u212a.com')
        self.assertRaises(self.Errors.MMHostileAddress,
                          u.ValidateEmail, u.LCDomain(u'a@\u212a.com'))
        self.assertEqual(u.ParseEmail(u'\u212a@x.com'),
                         (u'\u212a', [u'x', u'com']))
        self.assertEqual(u.ParseEmail(u'a@\u0130X.com'),
                         (u'a', [u'\u0130x', u'com']))
        self.assertEqual(u.check_eq_domains(u'a@\u212a.com', 'k.com,y.com'),
                         [])
        self.assertEqual(u.GetPossibleMatchingAddrs(u'A@B.\u212a.com'),
                         [u'a@b.\u212a.com', u'a@\u212a.com'])
        self.assertEqual(u.List2Dict([u'\u212a@X', u'k@x'], foldcase=True),
                         {u'\u212a@x': True, u'k@x': True})

    def test_lcdomain_lowercases_only_the_domain(self):
        lc = self.Utils.LCDomain
        self.assertEqual(lc('Aa@B.Example.COM'), 'Aa@b.example.com')
        self.assertEqual(lc('NoDomain'), 'NoDomain')
        self.assertEqual(lc('@X.com'), '@x.com')

    def test_lcdomain_keeps_the_type_and_the_local_part(self):
        res = self.Utils.LCDomain(u'J\xd6@X.COM')
        self.assertEqual(res, u'J\xd6@x.com')
        self.assertIsInstance(res, text_type)
        res = self.Utils.LCDomain(
            b'J\xc3\x96@X.com'.decode('utf-8', 'surrogateescape'))
        self.assertEqual(res, u'J\xd6@x.com')
        res = self.Utils.LCDomain(
            b'J\xd6@X.com'.decode('utf-8', 'surrogateescape'))
        self.assertEqual(res, u'J\udcd6@x.com')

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
        res = check(b'J\xc3\xb6@me.com'.decode('utf-8', 'surrogateescape'),
                    'mac.com,me.com')
        self.assertEqual(res, [u'J\xf6@mac.com'])

    def test_check_eq_domains_removes_only_ascii_white_space(self):
        # As in Python 2: a no-break space stays part of the domain.
        self.assertEqual(
            self.Utils.check_eq_domains(u'u@me.com', u'mac.com,\xa0me.com'),
            [])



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

    def test_undecodable_bytes_pass_through_unchanged(self):
        # UTF-8 bytes decode to text; Latin-1 ones leave a surrogate
        # escape, which is kept.
        for raw in (JOERG_UTF8, JOERG_LATIN1):
            text = raw.decode('utf-8', 'surrogateescape')
            res = self.Utils.websafe(text + u'<')
            self.assertEqual(res, text + u'&lt;')
            self.assertIsInstance(res, text_type)

    def test_text_stays_text(self):
        res = self.Utils.websafe(JOERG_TEXT + u'<&')
        self.assertEqual(res, JOERG_TEXT + u'&lt;&amp;')
        self.assertIsInstance(res, text_type)

    def test_broken_browser_replacements_are_characters(self):
        self.patch(self.mm_cfg, 'BROKEN_BROWSER_WORKAROUND', 1)
        self.patch(self.mm_cfg, 'BROKEN_BROWSER_REPLACEMENTS',
                   {u'\xa0': u' '})
        self.assertEqual(self.Utils.websafe(u'a\xa0b<'), u'a b&lt;')

    def test_only_ascii_entity_names_are_kept(self):
        # As in Python 2: a dotless i, the Kelvin sign or a long s is not
        # a letter of an entity name.
        for s in (u'&\u0131t;', u'&\u212a;', u'&\u017ft;'):
            self.assertEqual(self.Utils.websafe(s), u'&amp;' + s[1:])
        self.assertEqual(self.Utils.websafe('&LT; &Eacute;'), '&LT; &Eacute;')



class ListExistsTest(UtilsTestCase):
    def setUp(self):
        UtilsTestCase.setUp(self)
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.patch(self.mm_cfg, 'LIST_DATA_DIR', self.dir)
        self.logged = []
        self.patch(self.Utils, 'syslog',
                   lambda kind, msg, *args: self.logged.append(kind))

    def make(self, name):
        os.mkdir(os.path.join(self.dir, name))
        with open(os.path.join(self.dir, name, 'config.pck'), 'wb'):
            pass

    def test_name_characters_are_ascii_with_a_word_pattern(self):
        # A site pattern with \w admits the ASCII letters, digits and
        # underscore, as for the byte strings of Python 2.
        self.patch(self.mm_cfg, 'ACCEPTABLE_LISTNAME_CHARACTERS',
                   r'[-+.=\w]')
        self.make('a_list')
        self.make(u'j\xf6rg')
        self.assertIs(self.Utils.list_exists('a_list'), True)
        self.assertEqual(self.logged, [])
        self.assertIs(self.Utils.list_exists(u'j\xf6rg'), False)
        self.assertEqual(self.logged, ['mischief'])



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
        self.assertEqual(u.GetCharSet('fr'), 'utf-8')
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

    def test_nntpsplit_takes_only_ascii_digits(self):
        # Python 2's int() of the bytes refused these.
        split = self.Utils.nntpsplit
        self.assertEqual(split(u'news:\u0661\u0661\u0669'),
                         (u'news:\u0661\u0661\u0669', 119))
        self.assertEqual(split('news:1_19'), ('news:1_19', 119))
        self.assertEqual(split('news: 119 '), ('news', 119))

    def test_get_site_email(self):
        u = self.Utils
        self.assertEqual(u.get_site_email(), 'mailman@localhost.localdomain')
        self.assertEqual(u.get_site_email('h.example', 'owner'),
                         'mailman-owner@h.example')
        self.patch(self.mm_cfg, 'VIRTUAL_HOSTS',
                   {'www.example.com': 'example.com'})
        self.setenv('HTTP_HOST', 'WWW.Example.com')
        self.assertEqual(u.get_site_email(), 'mailman@example.com')

    def test_midnight(self):
        t = self.Utils.midnight((2020, 3, 1))
        self.assertEqual(time.localtime(t)[:6], (2020, 3, 1, 0, 0, 0))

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

    def test_non_ascii_text_wraps_by_characters(self):
        # The column counts characters.  (Python 2 counted the bytes of
        # UTF-8 text: its first line was u'\xf6 \xf6 \xf6'.)
        as_text = self.Utils.wrap(u'\xf6 ' * 20, 10)
        self.assertIsInstance(as_text, text_type)
        self.assertEqual(as_text.split(u'\n')[0], u'\xf6 \xf6 \xf6 \xf6 \xf6')

    # Python 2.7 with 2.1.39's wrap() on the bytes of the text in the
    # catalog's charset gave these results.
    PY2_CASES = [
        ('ru', u'Результаты выполнения ваших команд приведены ниже. '
         u'Прилагается ваше исходное сообщение.\n',
         u'Результаты выполнения ваших команд\n'
         u'приведены ниже. Прилагается ваше\n'
         u'исходное сообщение.\n'),
        ('ru', u'x ' + u'Ж' * 40 + u' y\n', u'x ' + u'Ж' * 40 + u' \ny\n'),
        ('de', u'Die Ergebnisse Ihrer E-Mail-Kommandos sind unten '
         u'aufgeführt. Ihre ursprüngliche Nachricht ist angehängt, '
         u'grüße.\n',
         u'Die Ergebnisse Ihrer E-Mail-Kommandos sind unten aufgeführt. '
         u'Ihre\nursprüngliche Nachricht ist angehängt, grüße.\n'),
        ('en', u'The results of your email command are provided below.\n'
         u'Attached is your original message.\n',
         u'The results of your email command are provided below. Attached '
         u'is your\noriginal message.\n'),
    ]

    def test_column_counts_the_bytes_of_the_catalog_charset(self):
        from Mailman import i18n
        saved = i18n.get_translation()
        self.addCleanup(i18n.set_translation, saved)
        for language, text, expected in self.PY2_CASES:
            i18n.set_language(language)
            self.assertEqual(self.Utils.wrap(text), expected, language)


    def test_long_word_after_a_multibyte_character(self):
        # Python 2 broke after the first character when it was followed by
        # a space, since the index of its last byte was not 0.
        from Mailman import i18n
        saved = i18n.get_translation()
        self.addCleanup(i18n.set_translation, saved)
        i18n.set_language('ru')
        self.assertEqual(
            self.Utils.wrap(u'с ' + u'о' * 40 + u' x ' + u'y' * 10, 20),
            u'с\n' + u'о' * 40 + u' \nx ' + u'y' * 10)
        i18n.set_language('ja')
        self.assertEqual(
            self.Utils.wrap(u'は (' + u'あ' * 20 + u') い', 20),
            u'は\n(' + u'あ' * 20 + u') \nい')

    def test_only_ascii_whitespace_is_stripped_when_filling(self):
        # A no-break space (and a NEL) at the end of a filled line stays,
        # as Python 2 kept the byte 0xa0 (0x85) of a Latin-1 text.
        from Mailman import i18n
        saved = i18n.get_translation()
        self.addCleanup(i18n.set_translation, saved)
        i18n.set_language('de')
        self.assertEqual(self.Utils.wrap(u'a\xa0 \nb\x85\t\nc'),
                         u'a\xa0 b\x85 c')

    # The masthead of a digest, filled and wrapped by maketext() with
    # these values: what Python 2.7 gave with 2.1.39's wrap() on the
    # template's bytes (UTF-8).
    MASTHEAD_DICT = {
        'real_name': 'Test', 'got_list_email': 'test@example.com',
        'got_listinfo_url': 'http://example.com/mailman/listinfo/test',
        'got_request_email': 'test-request@example.com',
        'got_owner_email': 'test-owner@example.com'}
    MASTHEAD_RU = (
        'Сообщения, предназначенные для списка\n'
        'рассылки Test, отправляйте по адресу\n'
        '\ttest@example.com\n'
        '\n'
        'Для изменения параметров подписки или\n'
        'отписки используйте веб-страницу\n'
        '\thttp://example.com/mailman/listinfo/test\n'
        'или отправьте письмо, в теле или теме\n'
        "которого будет слово 'help', по адресу\n"
        '\ttest-request@example.com\n'
        '\n'
        'Адрес администратора этого списка\n'
        'рассылки:\n'
        '\ttest-owner@example.com\n'
        '\n'
        'При ответе, пожалуйста, измените тему\n'
        'письма на более содержательную чем "Re:\n'
        'Содержание дайджеста списка рассылки\n'
        'Test..."\n'
        ''
    )

    def test_templates_wrap_by_the_bytes_of_their_charset(self):
        # Whatever the current translation is.
        from Mailman import i18n
        saved = i18n.get_translation()
        self.addCleanup(i18n.set_translation, saved)
        i18n.set_language('en')
        for lang, expected in (('ru', self.MASTHEAD_RU),):
            text = self.Utils.maketext('masthead.txt', self.MASTHEAD_DICT,
                                       lang=lang)
            self.assertEqual(text, u''.join(expected), lang)



class CanonStrTest(UtilsTestCase):
    """canonstr() makes text, uncanonstr() text that a page can hold."""

    def test_uquote_replaces_each_byte_or_character(self):
        self.assertEqual(self.Utils.uquote(u'\xf6'), '&#246;')
        self.assertEqual(self.Utils.uquote(b'\xf6'), '&#246;')
        # Bytes are quoted one by one, not as characters.
        self.assertEqual(self.Utils.uquote(JOERG_UTF8), 'J&#195;&#182;rg')
        self.assertEqual(self.Utils.uquote('abc'), 'abc')

    def test_uquote_returns_a_native_string(self):
        self.assertIsInstance(self.Utils.uquote(u'\xf6'), str)

    def test_uquote_surrogate_escape_is_the_byte(self):
        # The byte that did not decode, as Python 2 quoted b'J\xf6rg'.
        self.assertEqual(self.Utils.uquote(u'J\udcf6rg'), 'J&#246;rg')
        self.assertEqual(self.Utils.uquote(u'\u20ac'), '&#8364;')

    def test_uncanonstr_ascii_is_returned_as_text(self):
        for lang in (None, 'en', 'de', 'ja'):
            for arg in ('abc', u'abc'):
                res = self.Utils.uncanonstr(arg, lang)
                self.assertEqual(res, 'abc')
                self.assertIsInstance(res, str)
        self.assertEqual(self.Utils.uncanonstr(None), '')

    def test_uncanonstr_keeps_text_the_charset_of_the_language_holds(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(u'\xf6', 'de'), u'\xf6')
        self.assertEqual(un(u'\xf6', 'fr'), u'\xf6')
        self.assertEqual(un(KONN_TEXT, 'ja'), KONN_TEXT)
        self.assertIsInstance(un(KONN_TEXT, 'ja'), text_type)

    def test_uncanonstr_text_partly_outside_the_charset_is_all_quoted(self):
        self.assertEqual(self.Utils.uncanonstr(u'\xf6' + KONN_TEXT, 'en'),
                         '&#246;&#12371;&#12435;')

    def test_uncanonstr_uses_references_for_unencodable_text(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(u'\xf6'), '&#246;')
        self.assertEqual(un(u'\xf6', 'en'), '&#246;')

    def test_uncanonstr_bytes_valid_in_the_charset_are_decoded(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(JOERG_UTF8, 'de'), JOERG_TEXT)
        self.assertEqual(un(KONN_TEXT.encode('utf-8'), 'ja'), KONN_TEXT)

    def test_uncanonstr_bytes_invalid_in_the_charset_are_quoted(self):
        un = self.Utils.uncanonstr
        self.assertEqual(un(JOERG_LATIN1), 'J&#246;rg')
        self.assertEqual(un(JOERG_UTF8, 'en'), 'J&#195;&#182;rg')
        self.assertEqual(un(JOERG_LATIN1, 'ja'), 'J&#246;rg')

    def test_uncanonstr_bytes_partly_invalid_keep_their_characters(self):
        # The bytes are decoded first, so the characters that decode are
        # quoted as characters, and only the bytes that do not as bytes.
        # (Python 2 quoted every byte: '&#164;&#179;&#246;' and
        # 'J&#195;&#182;rg&#255;'.)
        un = self.Utils.uncanonstr
        self.assertEqual(un(JOERG_UTF8 + b'\xff', 'ru'), 'J&#246;rg&#255;')

    def test_uncanonstr_surrogate_escapes_are_quoted_as_bytes(self):
        self.assertEqual(self.Utils.uncanonstr(u'J\udcf6rg', 'de'),
                         'J&#246;rg')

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
        # UTF-8 bytes come out as mojibake, not an error.
        self.assertEqual(cs(JOERG_UTF8), u'J\xc3\xb6rg')

    def test_canonstr_decodes_bytes_in_the_charset_of_the_language(self):
        cs = self.Utils.canonstr
        self.assertEqual(cs(KONN_TEXT.encode('utf-8'), 'ja'), KONN_TEXT)
        self.assertEqual(cs(JOERG_UTF8, 'de'), JOERG_TEXT)
        # Bytes that are not valid there are replaced.
        self.assertEqual(cs(JOERG_LATIN1, 'ja'), u'J\ufffdrg')
        self.assertEqual(cs(JOERG_LATIN1, 'ru'), u'J\ufffdrg')

    def test_canonstr_undecodable_input_becomes_replacement_chars(self):
        # As on Python 2, so that the stored result can go into a header.
        from email.header import Header
        from email.utils import formataddr
        for arg in (b'J\xf6rg', u'J\udcf6rg'):
            res = self.Utils.canonstr(arg, 'uk')
            self.assertEqual(res, u'J\ufffdrg')
            Header(res, 'utf-8').encode()
            formataddr((res, 'a@x.com'))
        # Any lone surrogate, not only a surrogate escape.
        self.assertEqual(self.Utils.canonstr(u'\ud800x\udbff', 'de'),
                         u'\ufffdx\ufffd')

    def test_canonstr_text_is_unchanged(self):
        for lang in (None, 'en', 'de', 'ja'):
            self.assertEqual(self.Utils.canonstr(JOERG_TEXT, lang),
                             JOERG_TEXT)

    def test_canonstr_resolves_html_references(self):
        res = self.Utils.canonstr('a&amp;b&#246;&eacute;&bogus;&#xyz;c', 'de')
        self.assertEqual(res, u'a&b\xf6\xe9?&#xyz;c')
        self.assertIsInstance(res, text_type)

    def test_canonstr_named_entity_is_the_same_in_every_language(self):
        # Python 2 decoded the Latin-1 byte of the entity in the charset of
        # the language, which gave U+FFFD for ja and ru.
        for lang in (None, 'en', 'de', 'cs', 'ja', 'ru'):
            self.assertEqual(self.Utils.canonstr('&eacute;', lang), u'\xe9')

    def test_canonstr_reference_digits_are_ascii(self):
        cs = self.Utils.canonstr
        self.assertEqual(cs('&#2_4;x', 'de'), u'&#2_4;x')
        self.assertEqual(cs(u'&#\u0661\u0662;', 'ru'), u'&#\u0661\u0662;')
        self.assertEqual(cs('&#65;&# 66;', 'de'), u'AB')

    def test_canonstr_surrogate_reference_is_kept(self):
        # In text a lone surrogate stands for an undecodable byte.
        self.assertEqual(self.Utils.canonstr('&#56566;x', 'de'), u'&#56566;x')

    def test_canonstr_huge_reference_is_kept(self):
        self.assertEqual(self.Utils.canonstr('&#99999999999999999999;', 'de'),
                         u'&#99999999999999999999;')
        self.assertEqual(self.Utils.canonstr('&#1114112;', 'de'),
                         u'&#1114112;')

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
        self.assertEqual(res, u'\xf6 x')
        self.assertIsInstance(res, text_type)
        res = self.Utils.oneline('=?iso-8859-1?q?=F6?= x', 'iso-8859-1')
        self.assertEqual(res, u'\xf6 x')
        res = self.Utils.oneline('=?iso-8859-1?q?=F6?= x', 'utf-8')
        self.assertEqual(res, u'\xf6 x')

    def test_unrepresentable_characters_become_question_marks(self):
        self.assertEqual(
            self.Utils.oneline('=?utf-8?b?w7Y=?=', 'us-ascii'), u'?')

    def test_joins_lines(self):
        self.assertEqual(self.Utils.oneline('plain\r\nline', 'us-ascii'),
                         u'plainline')

    def test_the_results_of_python_2(self):
        # Each value is the text that Python 2's byte string result
        # decodes to in the charset.
        cases = [
            (u'Hello world', 'iso-8859-1', u'Hello world'),
            (u'=?iso-8859-1?q?J=F6rg?= x', 'iso-8859-1', u'J\xf6rg x'),
            (u'=?utf-8?b?w7Y=?= x', 'iso-8859-1', u'\xf6 x'),
            (u'=?utf-8?b?44GT?= x', 'iso-8859-1', u'? x'),
            (u'=?iso-8859-1?q?J=F6?= =?iso-8859-1?q?rg?=', 'iso-8859-1',
             u'J\xf6rg'),
            (u'=?iso-8859-1?q?J=F6?= =?utf-8?q?rg?=', 'utf-8', u'J\xf6rg'),
            (u'Re: =?utf-8?q?J=C3=B6rg?= said', 'utf-8', u'Re: J\xf6rg said'),
            # unknown charset, broken base64, a byte that is not UTF-8:
            # the header as it is
            (u'=?x-bogus?q?abc?= def', 'utf-8', u'=?x-bogus?q?abc?= def'),
            (u'=?utf-8?b?w?= x', 'utf-8', u'=?utf-8?b?w?= x'),
            (u'=?utf-8?b?w7Y?= x', 'utf-8', u'\xf6 x'),
            (u'=?utf-8?b?/w==?= x', 'utf-8', u'=?utf-8?b?/w==?= x'),
            (u'=?utf-8?b?w7Y=?=', 'x-unknown', u'=?utf-8?b?w7Y=?='),
            # raw 8-bit bytes, here as surrogate escapes, pass through
            (u'J\udcc3\udcb6rg', 'utf-8', u'J\udcc3\udcb6rg'),
            (u'J\udcf6rg', 'utf-8', u'J\udcf6rg'),
            (u'J\udcc3\udcb6rg =?utf-8?q?x?=', 'utf-8',
             u'J\udcc3\udcb6rg =?utf-8?q?x?='),
            (u'', 'utf-8', u''),
            (u'plain\r\n line', 'us-ascii', u'plain line'),
            (u'=?utf-8?q?a?=\r\n =?utf-8?q?b?=', 'utf-8', u'ab'),
            (u'=?utf-8?q?a=E2=80=A8b?=', 'utf-8', u'ab'),
        ]
        for header, cset, expected in cases:
            self.assertEqual(self.Utils.oneline(header, cset), expected,
                             (header, cset))

    def test_form_feed_between_parts(self):
        # Python 3's email package splits the header at a form feed too:
        # Python 2 gave u'ab x' and u'a?==?utf-8?q?b'.
        self.assertEqual(self.Utils.oneline(u'a\x0cb =?utf-8?q?x?=', 'utf-8'),
                         u'a b x')
        self.assertEqual(
            self.Utils.oneline(u'=?utf-8?q?a?=\x0c=?utf-8?q?b?=', 'utf-8'),
            u'ab')

    def test_raw_text_keeps_other_line_separators(self):
        # A header that is returned as it is loses only CR and LF, as
        # with the bytes of Python 2.
        self.assertEqual(self.Utils.oneline(u'J\udcf6\x0crg\u2028\r\n x',
                                            'utf-8'),
                         u'J\udcf6\x0crg\u2028 x')

    def test_undecodable_header_is_returned_in_one_line(self):
        self.assertEqual(self.Utils.oneline('=?bogus?q?x?=\nz', 'utf-8'),
                         '=?bogus?q?x?=z')

    def test_raw_8bit_bytes_pass_through(self):
        self.assertEqual(self.Utils.oneline(JOERG_UTF8, 'utf-8'), JOERG_TEXT)



class OutgoingTextTest(UtilsTestCase):
    """encode_text() and the helpers for mail, pages and terminals.

    Characters the charset cannot hold become '?' (a character reference
    in HTML), surrogate escapes the bytes they stand for, and nothing
    raises.
    """

    # A name outside Latin-1, from a Latin-1 list.
    NAME = u'Zo\xeb Łukasz'
    # Catalog text that decoded with U+FFFD for a byte (Dutch, Basque).
    CATALOG = u'Bevestig uw abonnement �'
    # A Latin-1 value stored by Python 2 that did not decode as UTF-8.
    RAW = JOERG_LATIN1.decode('utf-8', 'surrogateescape')

    def setUp(self):
        UtilsTestCase.setUp(self)
        from Mailman import Message
        self.Message = Message

    def test_characters_the_charset_cannot_hold(self):
        enc = self.Utils.encode_text
        self.assertEqual(enc(self.NAME, 'iso-8859-1'), b'Zo\xeb ?ukasz')
        self.assertEqual(enc(self.NAME, 'iso-8859-1', html=True),
                         b'Zo\xeb &#321;ukasz')
        self.assertEqual(enc(self.NAME, 'us-ascii'), b'Zo? ?ukasz')
        self.assertEqual(enc(self.NAME, 'us-ascii', html=True),
                         b'Zo&#235; &#321;ukasz')
        self.assertEqual(enc(self.NAME, 'utf-8'),
                         self.NAME.encode('utf-8'))
        self.assertEqual(enc(u'\U0001f600', 'iso-8859-1', html=True),
                         b'&#128512;')

    def test_replacement_character_of_a_catalog(self):
        for charset in ('iso-8859-1', 'iso-8859-15'):
            self.assertEqual(self.Utils.encode_text(self.CATALOG, charset),
                             b'Bevestig uw abonnement ?')
        self.assertEqual(self.Utils.encode_text(self.CATALOG, 'utf-8'),
                         b'Bevestig uw abonnement \xef\xbf\xbd')

    def test_surrogate_escapes_are_their_bytes(self):
        for charset in ('us-ascii', 'iso-8859-1', 'iso-8859-15', 'utf-8',
                        'euc-jp'):
            for html in (False, True):
                self.assertEqual(
                    self.Utils.encode_text(self.RAW, charset, html),
                    JOERG_LATIN1)
        # also next to characters that are replaced
        self.assertEqual(
            self.Utils.encode_text(u'Ł' + self.RAW + u'Ł',
                                   'iso-8859-1'),
            b'?J\xf6rg?')

    def test_lone_surrogates_that_are_no_escapes(self):
        for html in (False, True):
            self.assertEqual(
                self.Utils.encode_text(u'a\ud800b\udc7f', 'utf-8', html),
                b'a?b?')

    def test_japanese(self):
        enc = self.Utils.encode_text
        self.assertEqual(enc(KONN_TEXT, 'euc-jp'), KONN_EUCJP)
        self.assertEqual(enc(KONN_TEXT + u'Ł', 'iso-2022-jp'),
                         b'\x1b$B$3$s\x1b(B?')
        self.assertEqual(enc(u'Ł' + KONN_TEXT, 'iso-2022-jp',
                             html=True),
                         b'&#321;\x1b$B$3$s\x1b(B')

    def test_registered_error_handlers(self):
        self.assertEqual(self.NAME.encode('iso-8859-1', 'mailman-text'),
                         b'Zo\xeb ?ukasz')
        self.assertEqual(self.NAME.encode('us-ascii', 'mailman-html'),
                         b'Zo&#235; &#321;ukasz')
        self.assertEqual(self.RAW.encode('us-ascii', 'mailman-text'),
                         JOERG_LATIN1)

    def test_unknown_charset(self):
        self.assertRaises(LookupError, self.Utils.encode_text, u'x',
                          'x-unknown')

    def body(self, text, charset):
        msg = self.Message.Message()
        self.Utils.set_text_payload(msg, text, charset)
        return msg

    def test_body_of_a_latin1_list(self):
        msg = self.body(self.NAME + u'\n' + self.CATALOG + self.RAW,
                        'iso-8859-1')
        self.assertEqual(msg.get_content_charset(), 'iso-8859-1')
        self.assertEqual(msg['content-transfer-encoding'],
                         'quoted-printable')
        self.assertEqual(msg.get_payload(decode=True),
                         b'Zo\xeb ?ukasz\nBevestig uw abonnement ?J\xf6rg')

    def test_quoted_printable_as_python_2_wrote_it(self):
        # The values are Python 2.7's email.quoprimime.body_encode():
        # whitespace at the end of a line is followed by a soft line
        # break, and quoted only at the end of the body.
        for text, encoded in (
                (u'-- \nfoot\t\nend ', '-- =\n\nfoot\t=\n\nend=20'),
                (u'x' * 80 + u'\n', 'x' * 75 + '=\nxxxxx\n'),
                (u'a=b \xe4\n', 'a=3Db =E4\n')):
            msg = self.body(text, 'iso-8859-1')
            self.assertEqual(msg['content-transfer-encoding'],
                             'quoted-printable')
            self.assertEqual(msg.get_payload(), encoded)
            self.assertEqual(msg.get_payload(decode=True),
                             text.encode('iso-8859-1'))

    def test_body_of_a_utf8_list(self):
        msg = self.body(self.NAME + self.CATALOG + self.RAW, 'utf-8')
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertEqual(msg['content-transfer-encoding'], 'base64')
        self.assertEqual(
            msg.get_payload(decode=True),
            (self.NAME + self.CATALOG).encode('utf-8') + JOERG_LATIN1)

    def test_body_of_an_english_list(self):
        msg = self.body(self.NAME + self.RAW, 'us-ascii')
        self.assertEqual(msg.get_content_charset(), 'us-ascii')
        self.assertEqual(msg['content-transfer-encoding'], '8bit')
        self.assertTrue(msg.as_bytes().endswith(b'\n\nZo? ?ukaszJ\xf6rg'))

    def test_body_of_a_japanese_list(self):
        # euc-jp goes out as iso-2022-jp, raw bytes are taken to be EUC-JP
        from email.charset import Charset
        raw = KONN_EUCJP.decode('ascii', 'surrogateescape')
        for charset in ('euc-jp', Charset('euc-jp')):
            msg = self.body(KONN_TEXT + raw + self.NAME, charset)
            self.assertEqual(msg.get_content_charset(), 'iso-2022-jp')
            self.assertEqual(msg['content-transfer-encoding'], '7bit')
            self.assertEqual(msg.get_payload(),
                             u'\x1b$B$3$s$3$s\x1b(BZo? ?ukasz')

    def header(self, text, charset, **kws):
        return self.Utils.make_header_text(text, charset, **kws).encode()

    def test_header_of_a_latin1_list(self):
        self.assertEqual(self.header(self.NAME, 'iso-8859-1'),
                         '=?iso-8859-1?q?Zo=EB_=3Fukasz?=')
        self.assertEqual(self.header(self.CATALOG, 'iso-8859-15'),
                         '=?iso-8859-15?q?Bevestig_uw_abonnement_=3F?=')
        self.assertEqual(self.header(self.RAW, 'iso-8859-1'),
                         '=?iso-8859-1?q?J=F6rg?=')

    def test_header_of_a_utf8_list(self):
        self.assertEqual(self.header(self.NAME, 'utf-8'),
                         '=?utf-8?b?Wm/DqyDFgXVrYXN6?=')
        # a raw byte that is not UTF-8 cannot go into an encoded word
        self.assertEqual(self.header(self.RAW, 'utf-8'),
                         '=?utf-8?q?J=3Frg?=')
        self.assertEqual(
            self.header(JOERG_UTF8.decode('ascii', 'surrogateescape'),
                        'utf-8'),
            '=?utf-8?b?SsO2cmc=?=')

    def test_header_of_an_english_list(self):
        # Raw bytes are written as they are, as Python 2 did.
        h = self.Utils.make_header_text(self.NAME + self.RAW, 'us-ascii',
                                        header_name='Subject')
        msg = self.Message.Message()
        msg['Subject'] = h
        self.assertEqual(msg.as_bytes(),
                         b'Subject: Zo? ?ukaszJ\xf6rg\n\n')

    def test_header_of_a_japanese_list(self):
        raw = KONN_EUCJP.decode('ascii', 'surrogateescape')
        self.assertEqual(self.header(u'S' + raw + u'Ł', 'euc-jp'),
                         '=?iso-2022-jp?b?UxskQiQzJHMbKEI/?=')

    def test_header_line_length_and_name(self):
        h = self.Utils.make_header_text(u'\xf6' * 40, 'iso-8859-1',
                                        header_name='Subject')
        # as Python 2 folded it: 76 columns, the first line after "Subject: "
        self.assertEqual(h.encode(), '=?iso-8859-1?q?' + '=F6' * 16 +
                         '?=\n =?iso-8859-1?q?' + '=F6' * 19 +
                         '?=\n =?iso-8859-1?q?' + '=F6' * 5 + '?=')

    def test_terminal(self):
        out = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
        self.Utils.reconfigure_terminal(out)
        out.write(self.NAME + self.RAW)
        out.flush()
        self.assertEqual(out.buffer.getvalue(), b'Zo? ?ukaszJ\xf6rg')
        # a stream without an encoding is left alone
        self.Utils.reconfigure_terminal(io.StringIO())

    def test_terminal_defaults_to_stdout_and_stderr(self):
        saved = sys.stdout, sys.stderr
        try:
            sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding='latin-1')
            sys.stderr = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
            self.Utils.reconfigure_terminal()
            self.assertEqual(sys.stdout.errors, 'mailman-text')
            self.assertEqual(sys.stderr.errors, 'mailman-text')
        finally:
            sys.stdout, sys.stderr = saved



class AddressParsingTest(UtilsTestCase):
    """getaddresses() and parseaddr() parse as Python 2.7 did.

    The email package's functions are strict by default since Python
    3.13 and 3.12.6 and then give ('', '') for these values.  Each result
    is the one Python 2.7's email.utils gave.
    """

    GETADDRESSES = [
        # a comma in an unquoted display name
        (u'Doe, John <john@example.com>',
         [(u'', u'Doe'), (u'John', u'john@example.com')]),
        (u'john@example.com (Doe, John)',
         [(u'Doe, John', u'john@example.com')]),
        # unbalanced quotes, brackets and parentheses
        (u'"unbalanced <a@example.com>',
         [(u'', u'unbalanced <a@example.com>')]),
        (u'a@example.com"', [(u'', u'a@example.com'), (u'', u'')]),
        (u'alice@example.com>', [(u'', u'alice@example.com'), (u'', u'')]),
        (u'a@b.c (unbalanced', [(u'unbalanced', u'a@b.c')]),
        # trailing text after an address
        (u'Alice <alice@example.com> trailing',
         [(u'Alice', u'alice@example.com'), (u'', u'trailing')]),
        (u'"Alice" <alice@example.com> <bob@example.com>',
         [(u'Alice', u'alice@example.com'), (u'', u'bob@example.com')]),
        # a missing or doubled @ part
        (u'alice@', [(u'', u'')]),
        (u'@example.com', [(u'', u'@example.com')]),
        (u'alice@example.com@evil.example',
         [(u'', u''), (u'', u'@evil.example')]),
        (u'alice@example.com bob@example.com',
         [(u'', u''), (u'', u'@example.com')]),
        (u'alice@[127.0.0.1]', [(u'', u'alice@[127.0.0.1]')]),
        # several addresses, groups, nothing
        (u'alice@example.com, bob@example.com',
         [(u'', u'alice@example.com'), (u'', u'bob@example.com')]),
        (u'a@b.c, , d@e.f', [(u'', u'a@b.c'), (u'', u''), (u'', u'd@e.f')]),
        (u'group: a@b.c, d@e.f;', [(u'', u'a@b.c'), (u'', u'd@e.f')]),
        (u'', []),
        (u'J\xf6rg <joerg@example.com>', [(u'J\xf6rg', u'joerg@example.com')]),
    ]

    def test_getaddresses_as_python_2(self):
        for value, expected in self.GETADDRESSES:
            self.assertEqual(self.Utils.getaddresses([value]), expected,
                             value)

    def test_getaddresses_joins_the_values(self):
        self.assertEqual(
            self.Utils.getaddresses([u'Doe, John <j@example.com>',
                                     u'k@example.com (K, L)']),
            [(u'', u'Doe'), (u'John', u'j@example.com'),
             (u'K, L', u'k@example.com')])
        self.assertEqual(self.Utils.getaddresses([]), [])

    def test_parseaddr_as_python_2(self):
        for value, expected in (
                (u'Doe, John <john@example.com>', (u'', u'Doe')),
                (u'john@example.com (Doe, John)',
                 (u'Doe, John', u'john@example.com')),
                (u'a@example.com"', (u'', u'a@example.com')),
                (u'Alice <alice@example.com> trailing',
                 (u'Alice', u'alice@example.com')),
                (u'alice@example.com, bob@example.com',
                 (u'', u'alice@example.com')),
                (u'a@b.c (unbalanced', (u'unbalanced', u'a@b.c')),
                (u'alice@[127.0.0.1]', (u'', u'alice@[127.0.0.1]')),
                (u'alice@', (u'', u'')),
                (u'', (u'', u''))):
            self.assertEqual(self.Utils.parseaddr(value), expected, value)

    def test_formataddr_as_python_2(self):
        # Python 2.7's email.utils.formataddr(): brackets, parentheses,
        # quotes and backslashes escaped, a name outside ASCII (here a
        # byte kept as a surrogate escape) written as it is.
        for pair, expected in (
                ((u'Doe (work) [x]', u'j@example.com'),
                 u'"Doe \\(work\\) \\[x\\]" <j@example.com>'),
                ((u'Doe, John', u'j@example.com'),
                 u'"Doe, John" <j@example.com>'),
                ((u'a "q" b\\c', u'j@example.com'),
                 u'"a \\"q\\" b\\\\c" <j@example.com>'),
                ((u'Plain Name', u'j@example.com'),
                 u'Plain Name <j@example.com>'),
                ((u'J\udcf6rg', u'j@example.com'),
                 u'J\udcf6rg <j@example.com>'),
                ((u'=?iso-8859-1?q?J=F6rg?=', u'j@example.com'),
                 u'=?iso-8859-1?q?J=F6rg?= <j@example.com>'),
                ((u'', u'j@example.com'), u'j@example.com')):
            self.assertEqual(self.Utils.formataddr(pair), expected, pair)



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
        res = self.Utils.to_percent(
            b'$name \xc3\xb6'.decode('utf-8', 'surrogateescape'))
        self.assertEqual(res, u'%(name)s \xf6')
        self.assertIsInstance(res, text_type)

    def test_identifiers_are_ascii(self):
        # As in Python 2, a non-ASCII letter ends an identifier.
        u = self.Utils
        self.assertEqual(u.dollar_identifiers(u'$a\xf6 ${b}'),
                         {'a': True, 'b': True})
        self.assertEqual(u.to_percent(u'$a\xf6 ${b}'), u'%(a)s\xf6 %(b)s')
        self.assertEqual(u.percent_identifiers(u'%(a\xf6)s %(b)s'),
                         {'b': True})
        self.assertEqual(u.to_dollar(u'%(a\xf6)s %(b)s'), u'%(a\xf6)s $b')
        self.assertEqual(u.dollar_identifiers(u'$\u212a'), {})
        self.assertEqual(u.percent_identifiers(u'%(\u212a)s'), {})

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
            if isinstance(html, bytes):
                html = html.decode('utf-8', 'surrogateescape')
            self.assertFalse(self.Utils.suspiciousHTML(html), repr(html))

    def test_words_and_case_are_ascii(self):
        # As in Python 2: a letter outside ASCII before a word does not
        # hide it, and the long s does not stand for an s.
        self.assertIs(self.Utils.suspiciousHTML(u'\xe9javascript:x'), True)
        self.assertIs(self.Utils.suspiciousHTML(u'<\u017fcript>'), False)

    def test_c1_bytes_do_not_break_words(self):
        # Python 2 dropped the bytes \200-\237 before it looked for the
        # words; where they are not valid in the page's charset they come
        # as surrogate escapes.
        for raw in (b'<a on\x90click=x>', b'java\x85script:'):
            for codec in ('utf-8', 'latin-1'):
                html = raw.decode(codec, 'surrogateescape')
                self.assertIs(self.Utils.suspiciousHTML(html), True,
                              (raw, codec))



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
        # The template is UTF-8: bytes in the dictionary are decoded
        # like it.
        text = self.Utils.maketext(self.NAME, self.args(username=JOERG_UTF8),
                                   lang='de', raw=True)
        self.assertIsInstance(text, text_type)
        self.assertIn(u'F\xfcr:    J\xf6rg', text)

    def test_german_template_with_latin1_bytes_argument(self):
        text = self.Utils.maketext(
            self.NAME, self.args(username=JOERG_LATIN1), lang='de', raw=True)
        self.assertIsInstance(text, text_type)
        # Not UTF-8: the byte is kept, as a surrogate escape.
        self.assertIn(u'F\xfcr:    J\udcf6rg', text)

    def test_japanese_template_with_text_argument_is_decoded(self):
        text = self.Utils.maketext(self.NAME, self.args(), lang='ja',
                                   raw=True)
        self.assertIsInstance(text, text_type)
        self.assertIn(u'申請者:\tJ\xf6rg', text)

    def test_japanese_template_with_bytes_argument_is_decoded(self):
        text = self.Utils.maketext(self.NAME, self.args(username=b'taro'),
                                   lang='ja', raw=True)
        self.assertIsInstance(text, text_type)
        self.assertIn(u'申請者:\ttaro', text)
        self.assertIn(u'u@h', text)

    def test_japanese_template_with_ascii_unicode_dict(self):
        text = self.Utils.maketext(self.NAME, self.args(username=u'taro'),
                                   lang='ja', raw=True)
        # Even an ASCII-only text value makes the result text: the
        # EUC-JP template is decoded for the interpolation.
        self.assertIsInstance(text, text_type)
        self.assertIn(u'申請者:\ttaro', text)

    def test_missing_keys_are_kept_with_a_byte_value(self):
        text = self.Utils.maketext(self.NAME, {'username': b'x'}, lang='de',
                                   raw=True)
        self.assertIn(u'F\xfcr:    x', text)
        self.assertIn(u'%(listname)s@%(hostname)s', text)

    def test_no_dictionary_returns_the_template_as_is(self):
        text = self.Utils.maketext(self.NAME, None, lang='de', raw=True)
        self.assertIsInstance(text, text_type)
        self.assertIn(u'F\xfcr:    %(username)s', text)

    def test_missing_keys_of_a_decoded_template_are_kept(self):
        text = self.Utils.maketext(self.NAME, {'username': u'x'},
                                   lang='de', raw=True)
        self.assertIn(u'%(listname)s@%(hostname)s', text)

    def test_template_in_a_charset_python_does_not_know(self):
        # Decoded as us-ascii, keeping other bytes; Python 2 returned the
        # bytes.
        descr = dict(self.mm_cfg.LC_DESCRIPTIONS)
        descr['xx'] = ('Unknown', 'x-no-such-charset', 'ltr')
        self.patch(self.mm_cfg, 'LC_DESCRIPTIONS', descr)
        site_dir = os.path.join(self.mm_cfg.TEMPLATE_DIR, 'site', 'xx')
        if not os.path.isdir(site_dir):
            os.makedirs(site_dir)
        path = os.path.join(site_dir, 'e3.txt')
        with io.open(path, 'wb') as fp:
            fp.write(b'ascii %(x)s\n')
        self.addCleanup(os.remove, path)
        text, found = self.Utils.findtext('e3.txt', {'x': b'b'}, lang='xx',
                                          raw=True)
        self.assertEqual(found, path)
        self.assertEqual(text, u'ascii b\n')

    def test_undecodable_template_bytes_are_kept(self):
        # A template with bytes that are not valid in the charset of its
        # language: they are kept as surrogate escapes, and the
        # interpolation does not fail.
        site_dir = os.path.join(self.mm_cfg.TEMPLATE_DIR, 'site', 'ru')
        if not os.path.isdir(site_dir):
            os.makedirs(site_dir)
        path = os.path.join(site_dir, 'odd.txt')
        with io.open(path, 'wb') as fp:
            fp.write(b'\xff %(name)s \xd0\xb6\n')
        self.addCleanup(os.remove, path)
        text, found = self.Utils.findtext('odd.txt', {'name': b'\xfe'},
                                          lang='ru', raw=True)
        self.assertEqual(found, path)
        self.assertEqual(text, u'\udcff \udcfe \u0436\n')

    def test_unknown_language_falls_back_to_the_server_language(self):
        text = self.Utils.maketext(self.NAME, {'username': 'x'}, lang='xx',
                                   raw=True)
        self.assertTrue(text.startswith(u'Your authorization is required'))

    def test_missing_template_is_an_ioerror(self):
        self.assertRaises(IOError, self.Utils.maketext, 'nonexist.txt', {},
                          lang='de')

    def test_the_list_language_is_used_without_a_lang(self):
        mlist = self.make_list()
        en = self.Utils.maketext(self.NAME, {}, mlist=mlist, raw=True)
        self.assertTrue(en.startswith(u'Your authorization'))
        mlist.preferred_language = 'de'
        de = self.Utils.maketext(self.NAME, {}, mlist=mlist, raw=True)
        self.assertTrue(de.startswith(u'Ihre Genehmigung'))

    def test_the_list_directory_overrides_the_site_template(self):
        mlist = self.make_list()
        mlist.preferred_language = 'de'
        os.mkdir(os.path.join(mlist.fullpath(), 'de'))
        path = os.path.join(mlist.fullpath(), 'de', self.NAME)
        with io.open(path, 'wb') as fp:
            fp.write(u'Eigene Vorlage f\xfcr %(listname)s\n'.encode('utf-8'))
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

    def test_charset_of_the_site_and_list_templates(self):
        # The site's and the list's templates are in the charset of the
        # pages, and byte values are decoded like the template.
        mlist = self.make_list()
        mlist.preferred_language = 'de'
        os.mkdir(os.path.join(mlist.fullpath(), 'de'))
        path = os.path.join(mlist.fullpath(), 'de', self.NAME)
        with io.open(path, 'wb') as fp:
            fp.write(u'Vorlage f\xfcr %(listname)s \u20ac\n'.encode('utf-8'))
        text, found = self.Utils.findtext(self.NAME,
                                          {'listname': b'K\xc3\xb6ln'},
                                          mlist=mlist, raw=True)
        self.assertEqual(found, path)
        self.assertEqual(text, u'Vorlage f\xfcr K\xf6ln \u20ac\n')
        # The distribution's German templates keep ISO-8859-1.
        text = self.Utils.maketext(self.NAME, {}, lang='de', raw=True)
        self.assertIn(u'F\xfcr:', text)
        site_dir = os.path.join(self.mm_cfg.TEMPLATE_DIR, 'site', 'de')
        if not os.path.isdir(site_dir):
            os.makedirs(site_dir)
        site = os.path.join(site_dir, 'utf8-site.txt')
        with io.open(site, 'wb') as fp:
            fp.write(u'Gr\xfc\xdfe\n'.encode('utf-8'))
        self.addCleanup(os.remove, site)
        self.assertEqual(
            self.Utils.maketext('utf8-site.txt', lang='de', raw=True),
            u'Gr\xfc\xdfe\n')



class CharsetTest(UtilsTestCase):
    """GetCharSet(): every language but English is UTF-8."""

    def test_every_language_but_english_is_utf8(self):
        self.assertEqual(self.Utils.GetCharSet('de'), 'utf-8')
        self.assertEqual(self.Utils.GetCharSet('ja'), 'utf-8')
        self.assertEqual(self.Utils.GetCharSet('ru'), 'utf-8')
        self.assertEqual(self.Utils.GetCharSet('en'), 'us-ascii')
        # What Mailman 2.1 stored is read in the charsets it gave the
        # languages, which only the upgrade knows.
        from Mailman import Storage, mm_cfg
        self.assertEqual(Storage.py2_charset('de', None), 'iso-8859-1')
        self.assertEqual(Storage.py2_charset('ja', None), 'euc-jp')
        self.assertEqual(Storage.py2_charset('en', None), 'us-ascii')
        self.assertEqual(Storage.py2_charset('ru', None), 'utf-8')
        self.assertEqual(Storage.config_charset('de'), 'iso-8859-1')
        # An unknown language is still an error.
        self.assertRaises(KeyError, self.Utils.GetCharSet, 'xx')

    def test_add_language_of_an_old_mm_cfg_names_the_charset_of_its_lists(self):
        # add_language() in the mm_cfg.py of a site of Mailman 2.1 gave
        # a language its charset.  The language is UTF-8 now whatever it
        # says; what it says is the charset in which the lists of that
        # site stored the language.
        from Mailman import Storage, mm_cfg
        languages = dict(mm_cfg.LC_DESCRIPTIONS)
        old = dict(mm_cfg.MAILMAN21_CHARSETS)

        def restore():
            mm_cfg.LC_DESCRIPTIONS.clear()
            mm_cfg.LC_DESCRIPTIONS.update(languages)
            mm_cfg.MAILMAN21_CHARSETS.clear()
            mm_cfg.MAILMAN21_CHARSETS.update(old)
        self.addCleanup(restore)
        self.assertEqual(Storage.py2_charset('ja', None), 'euc-jp')
        # A Japanese site that kept its lists in UTF-8.
        mm_cfg.add_language('ja', 'Nihongo', 'utf-8')
        self.assertEqual(Storage.py2_charset('ja', None), 'utf-8')
        self.assertEqual(Storage.config_charset('ja'), 'utf-8')
        self.assertEqual(mm_cfg.LC_DESCRIPTIONS['ja'],
                         ('Nihongo', 'utf-8', 'ltr'))
        # Another charset than UTF-8.
        mm_cfg.add_language('de', 'German', 'iso-8859-15')
        self.assertEqual(Storage.py2_charset('de', None), 'iso-8859-15')
        self.assertEqual(self.Utils.GetCharSet('de'), 'utf-8')
        # English stays US-ASCII.
        mm_cfg.add_language('en', 'English', 'iso-8859-1')
        self.assertEqual(self.Utils.GetCharSet('en'), 'us-ascii')
        self.assertEqual(Storage.config_charset('en'), 'iso-8859-1')
        # A language of the site's own, right to left.
        mm_cfg.add_language('xx', 'Xish', 'koi8-r', 'rtl')
        self.assertTrue(self.Utils.IsLanguage('xx'))
        self.assertEqual(self.Utils.GetCharSet('xx'), 'utf-8')
        self.assertEqual(self.Utils.GetDirection('xx'), 'rtl')
        self.assertEqual(Storage.py2_charset('xx', None), 'koi8-r')

    def test_form_charset(self):
        # Forms post the text of an English list as ISO-8859-1.
        self.assertEqual(self.Utils.form_charset('en'), 'iso-8859-1')
        self.assertEqual(self.Utils.form_charset('de'), 'utf-8')

    def test_what_is_installed_for_each_language_is_utf8(self):
        # LC_DESCRIPTIONS, the templates and the catalogs.
        from Mailman import i18n, mm_cfg
        saved = i18n.get_translation()
        self.addCleanup(i18n.set_translation, saved)
        for lang, (name, charset, direction) in sorted(
                mm_cfg.LC_DESCRIPTIONS.items()):
            with self.subTest(lang=lang):
                self.assertEqual(charset,
                                 'us-ascii' if lang == 'en' else 'utf-8')
                dirname = os.path.join(mm_cfg.TEMPLATE_DIR, lang)
                self.assertTrue(os.listdir(dirname))
                for template in os.listdir(dirname):
                    with open(os.path.join(dirname, template), 'rb') as fp:
                        fp.read().decode(charset)
                i18n.set_language(lang)
                self.assertEqual(i18n.get_translation().charset(),
                                 None if lang == 'en' else 'utf-8')
        # The charsets of Mailman 2.1 are kept for its data only.
        self.assertEqual(len(mm_cfg.MAILMAN21_CHARSETS), 25)
        self.assertLess(set(mm_cfg.MAILMAN21_CHARSETS),
                        set(mm_cfg.LC_DESCRIPTIONS))

    def test_catalogs(self):
        from Mailman import i18n
        saved = i18n.get_translation()
        self.addCleanup(i18n.set_translation, saved)
        i18n.set_language('de')
        self.assertEqual(i18n.get_translation().charset(), 'utf-8')
        i18n.set_language('en')
        self.assertIsNone(i18n.get_translation().charset())
        i18n.set_language('de')
        # Byte values of _() are in the charset of the language.
        x = b'K\xc3\xb6ln'
        self.assertEqual(i18n._('%(x)s'), u'K\xf6ln')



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
        # Bytes reach Mailman as the text they decode to, with surrogate
        # escapes for those that are not UTF-8.
        self.assertIs(self.prohibited(u'\xf6@reject.example'), True)
        for addr in (b'\xc3\xb6@reject.example', b'\xf6@reject.example'):
            addr = addr.decode('utf-8', 'surrogateescape')
            self.assertIs(self.prohibited(addr), True)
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
