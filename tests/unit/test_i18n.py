# -*- coding: utf-8 -*-
"""Mailman.i18n: the current translation, _(), C_(), tolocale(), ctime().

_() returns an encoded byte string in the charset of the current language
and interpolates from the caller's local variables, turning text values
into bytes first; the tests set the language, define locals of every
kind (text, UTF-8 bytes) and look at the bytes that come out.
"""
from __future__ import print_function

import os
import time
import unittest

from mmtest.compat import text_type
from unit.base import UnitTestCase

KONN_EUCJP = b'\xa4\xb3\xa4\xf3'



class I18nTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import i18n
        self.i18n = i18n
        self.addCleanup(i18n.set_translation, i18n.get_translation())
        self.setenv('TZ', 'UTC')
        time.tzset()
        self.addCleanup(time.tzset)



class SetLanguageTest(I18nTestCase):
    def test_charsets_of_the_installed_languages(self):
        for lang, charset in (('de', 'ISO-8859-1'), ('ja', 'EUC-JP')):
            self.i18n.set_language(lang)
            self.assertEqual(self.i18n.get_translation().charset(), charset)

    def test_english_and_unknown_languages_are_not_translated(self):
        for lang in ('en', 'xx', None):
            self.i18n.set_language(lang)
            tr = self.i18n.get_translation()
            self.assertIsNone(tr.charset())
            self.assertEqual(tr.gettext('Mon'), 'Mon')

    def test_set_translation_replaces_the_translation(self):
        self.i18n.set_language('de')
        de = self.i18n.get_translation()
        self.i18n.set_language('en')
        self.assertIsNot(self.i18n.get_translation(), de)
        self.i18n.set_translation(de)
        self.assertIs(self.i18n.get_translation(), de)



class UnderscoreTest(I18nTestCase):
    def test_translates_into_bytes_of_the_language_charset(self):
        from Mailman.i18n import _
        self.i18n.set_language('de')
        res = _('Server Local Time')
        self.assertEqual(res, b'Lokale Serverzeit')
        self.assertIsInstance(res, bytes)
        self.i18n.set_language('ja')
        res = _('Mon')
        self.assertEqual(res, b'\xb7\xee')
        self.assertIsInstance(res, bytes)

    def test_english_returns_the_original_string(self):
        from Mailman.i18n import _
        self.i18n.set_language('en')
        res = _('Server Local Time')
        self.assertEqual(res, 'Server Local Time')
        self.assertIsInstance(res, bytes)

    def test_untranslated_string_is_returned_in_every_language(self):
        from Mailman.i18n import _
        for lang in ('en', 'de', 'ja'):
            self.i18n.set_language(lang)
            self.assertEqual(_('Not in any catalog'), 'Not in any catalog')

    def test_empty_string_is_returned_as_is(self):
        from Mailman.i18n import _
        self.i18n.set_language('de')
        self.assertEqual(_(''), '')

    def test_interpolates_from_the_locals_of_the_caller(self):
        from Mailman.i18n import _
        self.i18n.set_language('en')
        name = 'plain'
        self.assertEqual(_('Hello %(name)s'), 'Hello plain')

    def test_byte_values_are_inserted_unchanged(self):
        from Mailman.i18n import _
        name = b'J\xc3\xb6rg'
        for lang in ('en', 'de', 'ja'):
            self.i18n.set_language(lang)
            self.assertEqual(_('Hello %(name)s'), b'Hello J\xc3\xb6rg')

    def test_text_values_are_encoded_in_the_language_charset(self):
        from Mailman.i18n import _
        name = u'J\xf6rg'
        self.i18n.set_language('de')
        res = _('Hello %(name)s')
        self.assertEqual(res, b'Hello J\xf6rg')
        self.assertIsInstance(res, bytes)
        self.i18n.set_language('ja')
        self.assertEqual(_('Hello %(name)s'),
                         b'Hello J\x8f\xab\xd3rg')

    def test_text_values_the_charset_cannot_hold_become_question_marks(self):
        from Mailman.i18n import _
        name = u'J\xf6rg'
        # English has no catalog and so no charset: us-ascii is used.
        self.i18n.set_language('en')
        self.assertEqual(_('Hello %(name)s'), b'Hello J?rg')
        name = u'こん'
        self.i18n.set_language('de')
        self.assertEqual(_('Hello %(name)s'), b'Hello ??')
        self.i18n.set_language('ja')
        self.assertEqual(_('Hello %(name)s'), b'Hello ' + KONN_EUCJP)

    def test_missing_names_are_left_in_the_string(self):
        from Mailman.i18n import _
        self.i18n.set_language('en')
        self.assertEqual(_('Hello %(nobody)s'), 'Hello %(nobody)s')

    def test_bad_format_returns_the_translation_unchanged(self):
        from Mailman.i18n import _
        self.i18n.set_language('de')
        count = 'many'
        self.assertEqual(_('Bad %(count)d format'), 'Bad %(count)d format')

    def test_module_globals_are_visible_too(self):
        from Mailman.i18n import _
        self.i18n.set_language('en')
        self.assertEqual(_('Hello %(HELLO_GLOBAL)s'), 'Hello world')

    def test_frame_argument_selects_the_caller(self):
        from Mailman.i18n import _
        self.i18n.set_language('en')

        def inner():
            who = 'inner'
            return _('Hi %(who)s', 1), _('Hi %(who)s', 2)
        who = 'outer'
        self.assertEqual(inner(), ('Hi inner', 'Hi outer'))


HELLO_GLOBAL = 'world'



class ToLocaleTest(I18nTestCase):
    def test_text_is_returned_as_is(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('de')
        res = self.i18n.tolocale(u'M\xe4rz')
        self.assertEqual(res, u'M\xe4rz')
        self.assertIsInstance(res, text_type)

    def test_no_locale_charset_returns_the_bytes_unchanged(self):
        self.patch(self.i18n, '_ctype_charset', None)
        self.i18n.set_language('de')
        self.assertEqual(self.i18n.tolocale(b'M\xe4rz'), b'M\xe4rz')

    def test_language_without_charset_returns_the_bytes_unchanged(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('en')
        self.assertEqual(self.i18n.tolocale(b'M\xc3\xa4rz'), b'M\xc3\xa4rz')

    def test_converts_from_the_language_charset_to_the_locale_charset(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('de')
        res = self.i18n.tolocale(b'M\xe4rz')
        self.assertEqual(res, b'M\xc3\xa4rz')
        self.assertIsInstance(res, bytes)
        self.i18n.set_language('ja')
        self.assertEqual(self.i18n.tolocale(KONN_EUCJP),
                         b'\xe3\x81\x93\xe3\x82\x93')

    def test_bytes_in_another_charset_are_misread_not_rejected(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('de')
        # UTF-8 bytes read as ISO-8859-1 come out double encoded.
        self.assertEqual(self.i18n.tolocale(b'M\xc3\xa4rz'),
                         b'M\xc3\x83\xc2\xa4rz')

    def test_characters_missing_in_the_locale_charset_are_replaced(self):
        self.patch(self.i18n, '_ctype_charset', 'us-ascii')
        self.i18n.set_language('de')
        self.assertEqual(self.i18n.tolocale(b'M\xe4rz'), b'M?rz')

    def test_c_underscore_translates_and_converts(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('ja')
        res = self.i18n.C_('Mon')
        # C_ is only a function of its own when the locale charset
        # conversion is enabled (the default).
        self.assertEqual(res, u'月'.encode('utf-8'))
        self.assertIsInstance(res, bytes)

    def test_c_underscore_interpolates_from_the_caller(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('de')
        name = u'J\xf6rg'
        self.assertEqual(self.i18n.C_('Hello %(name)s'),
                         b'Hello J\xc3\xb6rg')



class CtimeTest(I18nTestCase):
    # 2021-03-07 12:34:56 UTC, a Sunday.
    STAMP = 1615120496
    ASCTIME = 'Sun Mar  7 12:34:56 2021'

    def test_english(self):
        self.i18n.set_language('en')
        for arg in (self.STAMP, float(self.STAMP), self.ASCTIME):
            res = self.i18n.ctime(arg)
            self.assertEqual(res, 'Sun Mar  7 12:34:56 UTC 2021')
            self.assertIsInstance(res, bytes)

    def test_german_uses_the_iso_8859_1_names(self):
        self.i18n.set_language('de')
        for arg in (self.STAMP, self.ASCTIME):
            self.assertEqual(self.i18n.ctime(arg),
                             b'So M\xe4r  7 12:34:56 UTC 2021')

    def test_japanese_puts_the_year_first(self):
        self.i18n.set_language('ja')
        for arg in (self.STAMP, self.ASCTIME):
            res = self.i18n.ctime(arg)
            self.assertEqual(
                res, u'2021年 3月  7日 (日) 12:34:56 UTC'
                .encode('euc-jp'))
            self.assertIsInstance(res, bytes)

    def test_epoch(self):
        self.i18n.set_language('en')
        self.assertEqual(self.i18n.ctime(0), 'Thu Jan  1 00:00:00 UTC 1970')

    def test_unparsable_string_is_returned_as_is(self):
        for lang in ('en', 'de', 'ja'):
            self.i18n.set_language(lang)
            self.assertEqual(self.i18n.ctime('garbage'), 'garbage')
            self.assertEqual(
                self.i18n.ctime('Fri, 12 Mar 2021 10:00:00 +0000'),
                'Fri, 12 Mar 2021 10:00:00 +0000')

    def test_out_of_range_values_are_shown_as_they_are(self):
        # time.strptime() refuses these; ctime() then splits the string
        # itself and takes the names from the C locale's %a and %b.  There
        # is no time zone for such a date.
        self.i18n.set_language('en')
        self.assertEqual(self.i18n.ctime('Sun Mar 32 12:34:56 2021'),
                         'Sun Mar 32 12:34:56 Server Local Time 2021')
        self.assertEqual(self.i18n.ctime('mon jan  1 24:61:00 1999'),
                         'Mon Jan  1 24:61:00 Server Local Time 1999')
        self.i18n.set_language('de')
        self.assertEqual(self.i18n.ctime('Sun Mar 32 12:34:56 2021'),
                         b'So M\xe4r 32 12:34:56 Lokale Serverzeit 2021')

    def test_five_fields_that_are_not_a_date(self):
        self.i18n.set_language('en')
        # not numbers: returned as they are
        for date in ('Sun Mar xx 12:34:56 2021', 'Sun Mar 7 12:34 2021',
                     'Sun Mar 7 aa:bb:cc 2021'):
            self.assertEqual(self.i18n.ctime(date), date)
        # names that are not English day and month names are not looked
        # up: the string index fails.  Nothing in Mailman passes such a
        # string (the archiver passes time.asctime() strings).
        self.assertRaises(TypeError, self.i18n.ctime,
                          'Son Mar 32 12:34:56 2021')
        self.assertRaises(TypeError, self.i18n.ctime,
                          'Sun Mrz 32 12:34:56 2021')

    def test_daylight_saving_time_zone_name(self):
        self.setenv('TZ', 'CET-1CEST,M3.5.0,M10.5.0/3')
        time.tzset()
        self.i18n.set_language('en')
        # 2021-07-01 12:00:00 UTC is 14:00 summer time
        self.assertEqual(self.i18n.ctime(1625140800),
                         'Thu Jul  1 14:00:00 CEST 2021')
        self.assertEqual(self.i18n.ctime(self.STAMP),
                         'Sun Mar  7 13:34:56 CET 2021')
        # strptime() never knows whether a string is summer time (dst is
        # -1): ctime() goes through mktime() and localtime()
        self.assertEqual(self.i18n.ctime('Thu Jul  1 14:00:00 2021'),
                         'Thu Jul  1 14:00:00 CEST 2021')



class CommandLocaleTest(I18nTestCase):
    """With DISABLE_COMMAND_LOCALE_CSET, decided when the module is
    imported, C_() is _() and tolocale() leaves the bytes alone."""

    def test_disabled_command_locale_charset(self):
        from Mailman import mm_cfg
        try:
            from importlib import reload as reload_module
        except ImportError:
            # Python 2: the builtin
            reload_module = reload
        self.patch(mm_cfg, 'DISABLE_COMMAND_LOCALE_CSET', 1)
        self.addCleanup(reload_module, self.i18n)
        reload_module(self.i18n)
        self.assertIsNone(self.i18n._ctype_charset)
        self.assertIs(self.i18n.C_, self.i18n._)
        self.i18n.set_language('de')
        self.assertEqual(self.i18n.tolocale(b'M\xe4rz'), b'M\xe4rz')


if __name__ == '__main__':
    unittest.main()
