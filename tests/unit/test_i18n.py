# -*- coding: utf-8 -*-
"""Mailman.i18n: the current translation, _(), C_(), tolocale(), ctime().

_() returns text, the translation decoded from the catalog in the
catalog's charset, and interpolates from the caller's local variables;
byte string values are decoded in that charset, and bytes that are not
valid there are kept as surrogates.  The tests set the language, define
locals of every kind (text, UTF-8 bytes) and look at the text that comes
out.
"""
from __future__ import print_function

import importlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile

from mmtest import env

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
        # The catalogs keep the charsets of Mailman 2.1; their texts go
        # out in UTF-8.
        for lang, charset in (('de', 'ISO-8859-1'), ('ja', 'EUC-JP')):
            self.i18n.set_language(lang)
            self.assertEqual(self.i18n.get_translation().mm_charset, charset)
            self.assertEqual(self.i18n.get_translation().charset(), 'utf-8')

    def test_catalogs_whose_header_is_not_utf_8_load(self):
        # A translator's name in the catalog's own charset.
        for lang, charset, msgid, raw in (
                ('es', 'iso-8859-1', 'Action:', b'Acci\xf3n:'),
                ('fi', 'iso-8859-1', None, None),
                ('hu', 'iso-8859-2', None, None),
                ('sl', 'iso-8859-2', None, None),
                ('sv', 'iso-8859-1', '(help)', b'(hj\xe4lp)')):
            self.i18n.set_language(lang)
            tr = self.i18n.get_translation()
            self.assertEqual(tr.mm_charset.lower(), charset)
            if msgid:
                self.assertEqual(tr.gettext(msgid), raw.decode(charset))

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
    def test_translates_into_text(self):
        from Mailman.i18n import _
        self.i18n.set_language('de')
        res = _('Server Local Time')
        self.assertEqual(res, 'Lokale Serverzeit')
        self.assertIsInstance(res, text_type)
        self.i18n.set_language('ja')
        res = _('Mon')
        self.assertEqual(res, u'月')
        self.assertIsInstance(res, text_type)

    def test_translation_is_decoded_in_the_charset_of_the_catalog(self):
        from Mailman.i18n import _
        # The Dutch catalog is UTF-8, the language ISO-8859-1; the catalog
        # has U+FFFD (EF BF BD) where the translator meant an e diaeresis.
        for lang, msgid, text in (
                ('de', 'Daily', u't\xe4glich'),
                ('ja', '(as owner)', u'(管理者)'),
                ('nl', 'Portuguese (Brazil)', u'Portugees (Brazili\ufffd)'),
                ('es', 'Arabic', u'\xc1rabe')):
            self.i18n.set_language(lang)
            res = _(msgid)
            self.assertEqual(res, text)
            self.assertIsInstance(res, text_type)

    def make_catalog(self, po):
        """Compile po (bytes) with bin/msgfmt.py as the catalog of the
        language xx in a messages directory of its own."""
        from Mailman import mm_cfg
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        msgdir = os.path.join(tmp, 'xx', 'LC_MESSAGES')
        os.makedirs(msgdir)
        with open(os.path.join(tmp, 'mailman.po'), 'wb') as f:
            f.write(po)
        subprocess.check_call([sys.executable, env.bin_path('msgfmt.py'),
                               '-o', os.path.join(msgdir, 'mailman.mo'),
                               os.path.join(tmp, 'mailman.po')])
        self.patch(mm_cfg, 'MESSAGES_DIR', tmp)

    def test_undecodable_translation_keeps_its_bytes(self):
        from Mailman.i18n import _
        # A Latin-1 byte in a UTF-8 catalog, in the header and a message.
        self.make_catalog(
            b'msgid ""\n'
            b'msgstr ""\n'
            b'"Last-Translator: J\xf6rg <j@example.com>\\n"\n'
            b'"Content-Type: text/plain; charset=utf-8\\n"\n'
            b'\n'
            b'msgid "Coffee for %(name)s"\n'
            b'msgstr "Caf\xe9 f\xc3\xbcr %(name)s"\n'
            b'\n'
            b'msgid "Tea"\n'
            b'msgstr "T\xc3\xa9"\n')
        self.i18n.set_language('xx')
        self.assertEqual(self.i18n.get_translation().charset(), 'utf-8')
        name = u'J\xf6rg'
        res = _('Coffee for %(name)s')
        self.assertEqual(res, u'Caf\udce9 f\xfcr J\xf6rg')
        self.assertEqual(res.encode('utf-8', 'surrogateescape'),
                         b'Caf\xe9 f\xc3\xbcr J\xc3\xb6rg')
        # The rest of the catalog is not affected.
        self.assertEqual(_('Tea'), u'T\xe9')

    def test_unreadable_catalog_leaves_the_text_untranslated(self):
        from Mailman.i18n import _
        self.make_catalog(b'msgid "Tea"\nmsgstr "Th\xc3\xa9"\n')
        from Mailman import mm_cfg
        mo = os.path.join(mm_cfg.MESSAGES_DIR, 'xx', 'LC_MESSAGES',
                          'mailman.mo')
        with open(mo, 'rb') as f:
            good = f.read()
        # A bad magic number, and a file cut off in its strings.
        for data in (b'\0\0\0\0' + good[4:], good[:-4]):
            with open(mo, 'wb') as f:
                f.write(data)
            self.i18n.set_language('xx')
            self.assertEqual(_('Tea'), 'Tea')
            self.assertIsNone(self.i18n.get_translation().charset())

    def test_ngettext_and_fallback(self):
        # bin/msgfmt.py writes no plural entries: ngettext() picks the
        # msgid or its plural by n, as for an untranslated message.
        self.i18n.set_language('de')
        de = self.i18n.get_translation()
        self.make_catalog(
            b'msgid ""\n'
            b'msgstr ""\n'
            b'"Last-Translator: J\xf6rg <j@example.com>\\n"\n'
            b'"Content-Type: text/plain; charset=iso-8859-1\\n"\n'
            b'\n'
            b'msgid "Tea"\n'
            b'msgstr "Tee"\n')
        self.i18n.set_language('xx')
        tr = self.i18n.get_translation()
        self.assertEqual(tr.ngettext('one file', '%d files', 1), 'one file')
        self.assertEqual(tr.ngettext('one file', '%d files', 2), '%d files')
        self.assertEqual(tr.info()['last-translator'],
                         u'J\xf6rg <j@example.com>')
        self.assertEqual(tr.gettext('Tea'), 'Tee')
        self.assertEqual(tr.gettext('Mon'), 'Mon')
        tr.add_fallback(de)
        self.assertEqual(tr.gettext('Tea'), 'Tee')
        self.assertEqual(tr.gettext('Mon'), 'Mo')

    def test_byte_values_are_in_the_charset_of_the_language(self):
        from Mailman.i18n import _
        # Dutch: UTF-8 catalog, ISO-8859-1 pages and mail.
        name = b'J\xf6rg'
        self.i18n.set_language('nl')
        self.assertEqual(self.i18n.get_translation().charset(), 'utf-8')
        res = _('Hello %(name)s')
        self.assertEqual(res, u'Hello J\xf6rg')

    def test_english_returns_the_original_string(self):
        from Mailman.i18n import _
        self.i18n.set_language('en')
        res = _('Server Local Time')
        self.assertEqual(res, 'Server Local Time')
        self.assertIsInstance(res, text_type)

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
        # Decoded in the charset of the language (us-ascii for English),
        # they encode back to the same bytes.
        for lang, charset in (('en', 'us-ascii'), ('de', 'iso-8859-1'),
                              ('ja', 'euc-jp')):
            self.i18n.set_language(lang)
            res = _('Hello %(name)s')
            self.assertIsInstance(res, text_type)
            self.assertEqual(res.encode(charset, 'surrogateescape'),
                             b'Hello J\xc3\xb6rg')
        self.i18n.set_language('en')
        self.assertEqual(_('Hello %(name)s'), u'Hello J\udcc3\udcb6rg')
        self.i18n.set_language('de')
        self.assertEqual(_('Hello %(name)s'), u'Hello J\xc3\xb6rg')

    def test_text_values_are_inserted_as_they_are(self):
        from Mailman.i18n import _
        name = u'J\xf6rg'
        self.i18n.set_language('de')
        res = _('Hello %(name)s')
        self.assertEqual(res, u'Hello J\xf6rg')
        self.assertIsInstance(res, text_type)
        # Encoded in the language's charset, they are what Python 2's _()
        # returned.
        self.assertEqual(res.encode('iso-8859-1'), b'Hello J\xf6rg')
        self.i18n.set_language('ja')
        res = _('Hello %(name)s')
        self.assertEqual(res, u'Hello J\xf6rg')
        self.assertEqual(res.encode('euc-jp'), b'Hello J\x8f\xab\xd3rg')

    def test_text_values_the_charset_cannot_hold_are_kept(self):
        from Mailman.i18n import _
        name = u'J\xf6rg'
        # English has no catalog and so no charset.
        self.i18n.set_language('en')
        self.assertEqual(_('Hello %(name)s'), u'Hello J\xf6rg')
        name = u'こん'
        self.i18n.set_language('de')
        self.assertEqual(_('Hello %(name)s'), u'Hello こん')
        self.i18n.set_language('ja')
        res = _('Hello %(name)s')
        self.assertEqual(res, u'Hello こん')
        self.assertEqual(res.encode('euc-jp'), b'Hello ' + KONN_EUCJP)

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
    def test_text_comes_back_as_far_as_the_locale_can_show_it(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('de')
        res = self.i18n.tolocale(u'M\xe4rz')
        self.assertEqual(res, u'M\xe4rz')
        self.assertIsInstance(res, text_type)
        self.patch(self.i18n, '_ctype_charset', 'us-ascii')
        res = self.i18n.tolocale(u'M\xe4rz')
        self.assertEqual(res, u'M?rz')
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
        self.patch(self.i18n, '_ctype_charset', 'iso-8859-1')
        self.i18n.set_language('de')
        res = self.i18n.tolocale(b'M\xc3\xa4rz')
        self.assertEqual(res, b'M\xe4rz')
        self.assertIsInstance(res, bytes)
        self.patch(self.i18n, '_ctype_charset', 'euc-jp')
        self.i18n.set_language('ja')
        self.assertEqual(self.i18n.tolocale(b'\xe3\x81\x93\xe3\x82\x93'),
                         KONN_EUCJP)

    def test_bytes_in_another_charset_are_misread_not_rejected(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('de')
        # ISO-8859-1 bytes read as UTF-8 come out replaced.
        self.assertEqual(self.i18n.tolocale(b'M\xe4rz'),
                         b'M\xef\xbf\xbdrz')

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
        self.assertEqual(res, u'月')
        self.assertIsInstance(res, text_type)

    def test_c_underscore_interpolates_from_the_caller(self):
        self.patch(self.i18n, '_ctype_charset', 'utf-8')
        self.i18n.set_language('de')
        name = u'J\xf6rg'
        self.assertEqual(self.i18n.C_('Hello %(name)s'), u'Hello J\xf6rg')

    def test_c_underscore_replaces_what_the_locale_cannot_show(self):
        self.patch(self.i18n, '_ctype_charset', 'us-ascii')
        self.i18n.set_language('de')
        name = u'J\xf6rg'
        res = self.i18n.C_('Hello %(name)s')
        self.assertEqual(res, u'Hello J?rg')
        self.assertIsInstance(res, text_type)
        self.i18n.set_language('ja')
        self.assertEqual(self.i18n.C_('Mon'), u'?')



class CtimeTest(I18nTestCase):
    # 2021-03-07 12:34:56 UTC, a Sunday.
    STAMP = 1615120496
    ASCTIME = 'Sun Mar  7 12:34:56 2021'

    def test_english(self):
        self.i18n.set_language('en')
        for arg in (self.STAMP, float(self.STAMP), self.ASCTIME):
            res = self.i18n.ctime(arg)
            self.assertEqual(res, 'Sun Mar  7 12:34:56 UTC 2021')
            self.assertIsInstance(res, text_type)

    def test_german_uses_the_iso_8859_1_names(self):
        self.i18n.set_language('de')
        for arg in (self.STAMP, self.ASCTIME):
            self.assertEqual(self.i18n.ctime(arg),
                             u'So M\xe4r  7 12:34:56 UTC 2021')

    def test_japanese_puts_the_year_first(self):
        self.i18n.set_language('ja')
        for arg in (self.STAMP, self.ASCTIME):
            res = self.i18n.ctime(arg)
            self.assertEqual(res, u'2021年 3月  7日 (日) 12:34:56 UTC')
            self.assertIsInstance(res, text_type)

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
                         u'So M\xe4r 32 12:34:56 Lokale Serverzeit 2021')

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



class DocstringTest(I18nTestCase):
    def module(self, source):
        """Import a module made of source; return its name."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        name = 'mm_docstring_' + os.path.basename(tmp).replace('-', '_')
        with open(os.path.join(tmp, name + '.py'), 'wb') as fp:
            fp.write(source)
        sys.path.insert(0, tmp)
        self.addCleanup(sys.path.remove, tmp)
        importlib.import_module(name)
        self.addCleanup(sys.modules.pop, name, None)
        return name

    def test_indentation_is_kept(self):
        name = self.module(b'"""\n    cmd <arg>\n        Text.\n\n'
                           b'        More.\n"""\n')
        self.assertEqual(self.i18n.docstring(name),
                         '\n    cmd <arg>\n        Text.\n\n'
                         '        More.\n')

    def test_source_encoding(self):
        name = self.module(b'# -*- coding: iso-8859-1 -*-\n'
                           b'"""Usage:\n    Gr\xfc\xdfe\n"""\n')
        self.assertEqual(self.i18n.docstring(name),
                         u'Usage:\n    Gr\xfc\xdfe\n')

    def test_without_source_or_docstring(self):
        name = self.module(b'x = 1\n')
        self.assertIsNone(self.i18n.docstring(name))
        name = self.module(b'"""\n    a\n        b\n"""\n')
        os.unlink(sys.modules[name].__file__)
        self.assertEqual(self.i18n.docstring(name),
                         sys.modules[name].__doc__)
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        with open(os.path.join(env.VAR, 'logs', 'error')) as fp:
            log = fp.read()
        self.assertEqual(log.count('No source for the docstring of %s'
                                   % name), 1)
        # Logged once.
        self.i18n.docstring(name)
        syslog.close()
        with open(os.path.join(env.VAR, 'logs', 'error')) as fp:
            self.assertEqual(fp.read(), log)

    def test_module_in_a_zip_file(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        name = 'mm_docstring_zip_' + os.path.basename(tmp).replace('-', '_')
        path = os.path.join(tmp, 'm.zip')
        with zipfile.ZipFile(path, 'w') as zf:
            zf.writestr(name + '.py', '"""\n    a\n        b\n"""\n')
        sys.path.insert(0, path)
        self.addCleanup(sys.path.remove, path)
        importlib.import_module(name)
        self.addCleanup(sys.modules.pop, name, None)
        self.assertEqual(self.i18n.docstring(name), '\n    a\n        b\n')

    def test_docstring_of_an_email_command(self):
        from Mailman.Commands import cmd_info
        self.assertEqual(self.i18n.docstring(cmd_info.__name__),
                         '\n    info\n'
                         '        Get information about this mailing list.\n')

    def test_email_command_help_is_translated(self):
        from Mailman.Commands import cmd_info
        self.i18n.set_language('de')
        self.assertNotIn(u'Get information', cmd_info.gethelp(None))
        self.assertTrue(cmd_info.gethelp(None).startswith(u'\n    info\n'))


if __name__ == '__main__':
    unittest.main()
