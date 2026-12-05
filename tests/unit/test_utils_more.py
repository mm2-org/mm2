# -*- coding: utf-8 -*-
"""Mailman.Utils, continued: CGI paths and URLs, passwords, administrivia,
child reaping, verbose patterns, the public suffix list and the DNS checks
(DMARC, Spamhaus), member verbosity and CAPTCHAs.

As in test_utils, the type of a result is asserted along with its value
where bytes and text could differ.  The DNS lookups go to a resolver
replaced for the test: the harness stub only answers TXT queries from a
file, and these tests need CNAMEs, A records and resolver errors.
"""
from __future__ import print_function

import errno
import io
import os
import re
import time
import unittest

from mmtest import env
from mmtest.compat import text_type
from unit.base import UnitTestCase

try:
    import ipaddress                                   # noqa: F401
    HAVE_IPADDRESS = True
except ImportError:
    HAVE_IPADDRESS = False



class UtilsCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Utils, Errors, mm_cfg
        self.Utils = Utils
        self.Errors = Errors
        self.mm_cfg = mm_cfg
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        self.addCleanup(syslog.close)
        for key in ('REQUEST_URI', 'SCRIPT_NAME', 'PATH_INFO', 'HTTP_HOST',
                    'SERVER_NAME', 'SERVER_PORT', 'REMOTE_ADDR',
                    'HTTP_FORWARDED_FOR', 'HTTP_X_FORWARDED_FOR'):
            if key in os.environ:
                self.setenv(key, os.environ[key])
                del os.environ[key]

    def log(self, name):
        # The log files stay open across tests; close them so that the
        # next message opens them again in this test's var/.
        from Mailman.Logging.Syslog import syslog
        syslog.close()
        path = os.path.join(env.VAR, 'logs', name)
        if not os.path.exists(path):
            return u''
        with io.open(path, encoding='utf-8', errors='replace') as fp:
            return fp.read()



class SmallHelpersTest(UtilsCase):
    def test_quote_periods(self):
        # A line holding only a period would end an SMTP DATA section.
        self.assertEqual(self.Utils.QuotePeriods('a\n.\nb\n.\nc'),
                         'a\n .\nb\n .\nc')
        self.assertEqual(self.Utils.QuotePeriods('.\na.\n'), '.\na.\n')

    def test_possible_matching_addresses(self):
        self.assertEqual(
            self.Utils.GetPossibleMatchingAddrs('Scott@BlackBox.Pobox.COM'),
            ['scott@blackbox.pobox.com', 'scott@pobox.com'])
        self.assertEqual(
            self.Utils.GetPossibleMatchingAddrs('a@x.y.z.example'),
            ['a@x.y.z.example', 'a@y.z.example', 'a@z.example'])
        self.assertEqual(self.Utils.GetPossibleMatchingAddrs('scott'),
                         ['scott'])

    def test_list2dict(self):
        self.assertEqual(self.Utils.List2Dict(['A', 'b']),
                         {'A': True, 'b': True})
        self.assertEqual(self.Utils.List2Dict(['A', 'a', 'b'], foldcase=True),
                         {'a': True, 'b': True})

    def test_get_domain_from_default_url(self):
        # DEFAULT_URL, which old mm_cfg.py files set, wins over
        # DEFAULT_URL_HOST.
        self.patch(self.mm_cfg, 'DEFAULT_URL', 'http://Old.Example/mailman/')
        self.assertEqual(self.Utils.get_domain(), 'old.example')

    def test_get_domain_strips_the_port(self):
        self.patch(self.mm_cfg, 'VIRTUAL_HOST_OVERVIEW', 1)
        self.setenv('HTTP_HOST', 'Lists.Example:8080')
        self.setenv('SERVER_PORT', '8080')
        self.assertEqual(self.Utils.get_domain(), 'lists.example')

    def test_to_percent_of_doubled_dollars(self):
        # '$$' is unescaped to '$' before the pattern is applied, so only
        # '$$$$' still reaches the '$$' branch of the pattern.
        self.assertEqual(self.Utils.to_percent('$$$$ $$a'), '$ %(a)s')



class QuoteTest(UtilsCase):
    # The values of Python 2's urllib.quote and quote_plus for the same
    # bytes: `~' is quoted as %7E.
    TEXT = u'a~b c/d+e@f\xe9'

    def test_quote(self):
        quote = self.Utils.quote
        self.assertEqual(quote(self.TEXT), 'a%7Eb%20c/d%2Be%40f%C3%A9')
        self.assertEqual(quote(self.TEXT, safe=''),
                         'a%7Eb%20c%2Fd%2Be%40f%C3%A9')
        self.assertEqual(quote(self.TEXT, encoding='iso-8859-1'),
                         'a%7Eb%20c/d%2Be%40f%E9')

    def test_quote_plus(self):
        quote_plus = self.Utils.quote_plus
        self.assertEqual(quote_plus(self.TEXT), 'a%7Eb+c%2Fd%2Be%40f%C3%A9')
        self.assertEqual(quote_plus(self.TEXT, encoding='iso-8859-1'),
                         'a%7Eb+c%2Fd%2Be%40f%E9')

    def test_urlencode_with_quote_plus(self):
        from urllib.parse import urlencode
        self.assertEqual(
            urlencode([('response', 'x~y z'), ('remoteip', '1.2.3.4')],
                      quote_via=self.Utils.quote_plus),
            'response=x%7Ey+z&remoteip=1.2.3.4')



class RequestTest(UtilsCase):
    def test_request_uri_from_request_uri(self):
        self.setenv('REQUEST_URI', '/mailman/admin/test/<x>')
        self.assertEqual(self.Utils.GetRequestURI('fb'),
                         '/mailman/admin/test/&lt;x&gt;')
        self.assertEqual(self.Utils.GetRequestURI('fb', escape=False),
                         '/mailman/admin/test/<x>')

    def test_request_uri_from_script_name_and_path_info(self):
        self.setenv('SCRIPT_NAME', '/mailman/admin')
        self.setenv('PATH_INFO', '/test/"x"')
        self.assertEqual(self.Utils.GetRequestURI('fb'),
                         '/mailman/admin/test/&quot;x&quot;')
        self.assertEqual(self.Utils.GetRequestURI('fb', escape=False),
                         '/mailman/admin/test/"x"')

    def test_request_uri_fallback(self):
        # SCRIPT_NAME alone is not enough.
        self.setenv('SCRIPT_NAME', '/mailman/admin')
        self.assertEqual(self.Utils.GetRequestURI('fb<'), 'fb&lt;')
        self.assertEqual(self.Utils.GetRequestURI('fb<', escape=False),
                         'fb<')

    def test_undecodable_bytes_in_the_request(self):
        # They are kept as os.environ decoded them, and never raise.
        self.setenv('REQUEST_URI', os.fsdecode(b'/mailman/admin/t\xe9st/<x>'))
        self.assertEqual(self.Utils.GetRequestURI(),
                         os.fsdecode(b'/mailman/admin/t\xe9st/&lt;x&gt;'))
        self.assertEqual(self.Utils.ScriptURL('listinfo'), '../../listinfo')
        self.setenv('HTTP_HOST', os.fsdecode(b'H\xe9.Example'))
        self.assertEqual(self.Utils.get_domain(),
                         os.fsdecode(b'h\xe9.example'))

    def test_get_domain_lowercases_ascii_only(self):
        # Python 2 lowercased the bytes of the host name.
        self.setenv('HTTP_HOST', u'\u212a.Example')
        self.assertEqual(self.Utils.get_domain(), u'\u212a.example')
        self.setenv('HTTP_HOST', os.fsdecode(b'H\xc3\x89.Example'))
        self.assertEqual(self.Utils.get_domain(),
                         os.fsdecode(b'h\xc3\x89.example'))

    def test_request_method(self):
        self.assertIsNone(self.Utils.GetRequestMethod())
        self.setenv('REQUEST_METHOD', 'POST')
        self.assertEqual(self.Utils.GetRequestMethod(), 'POST')

    def test_script_url_relative_to_the_request(self):
        self.setenv('SCRIPT_NAME', '/mailman/admin')
        self.setenv('PATH_INFO', '/test/members')
        # web_page_url from DEFAULT_URL_PATTERN and the domain
        self.assertEqual(self.Utils.ScriptURL('listinfo'), '../../listinfo')
        self.assertEqual(self.Utils.ScriptURL('listinfo', absolute=True),
                         'http://localhost.localdomain/mailman/listinfo')

    def test_script_url_counts_slashes_before_the_query_only(self):
        self.setenv('REQUEST_URI', '/mailman/admin/test/a?x=/y/z')
        self.assertEqual(
            self.Utils.ScriptURL('listinfo', 'http://h/mailman/'),
            '../../listinfo')
        self.setenv('REQUEST_URI', '/mailman/admin/test/a/x/y')
        self.assertEqual(
            self.Utils.ScriptURL('listinfo', 'http://h/mailman/'),
            '../../../../listinfo')

    def test_script_url_outside_the_base_is_absolute(self):
        self.setenv('REQUEST_URI', '/mailman/admin/test')
        self.assertEqual(
            self.Utils.ScriptURL('listinfo', 'http://h/other/'),
            'http://h/other/listinfo')

    def test_script_url_adds_the_slash_to_the_url_pattern(self):
        self.patch(self.mm_cfg, 'DEFAULT_URL_PATTERN', 'https://%s/mm')
        self.setenv('REQUEST_URI', '/x/y')
        self.assertEqual(self.Utils.ScriptURL('admin'),
                         'https://localhost.localdomain/mm/admin')

    def test_script_url_cgiext(self):
        self.patch(self.mm_cfg, 'CGIEXT', '.cgi')
        self.setenv('REQUEST_URI', '/mailman/admin/test')
        self.assertEqual(self.Utils.ScriptURL('listinfo'),
                         '../listinfo.cgi')



class PathPiecesTest(UtilsCase):
    def test_no_path(self):
        self.assertIsNone(self.Utils.GetPathPieces())
        self.setenv('PATH_INFO', '')
        self.assertIsNone(self.Utils.GetPathPieces())

    def test_pieces(self):
        self.setenv('PATH_INFO', '//test//info/')
        self.assertEqual(self.Utils.GetPathPieces(), ['test', 'info'])
        self.setenv('OTHER', '/a/b')
        self.assertEqual(self.Utils.GetPathPieces('OTHER'), ['a', 'b'])

    def test_control_characters_cut_the_path(self):
        # Anything outside printable ASCII, the space included, ends the
        # path and is logged as an attack.
        self.setenv('REMOTE_ADDR', '192.0.2.1')
        for path, pieces in (('/test\r\nX: y/more', ['test']),
                             ('/test list/info', ['test']),
                             (os.fsdecode(b'/t\xc3\xa9st/info'), ['t'])):
            self.setenv('PATH_INFO', path)
            self.assertEqual(self.Utils.GetPathPieces(), pieces)
        self.assertEqual(
            self.log('error').count(
                u'Warning: Possible malformed path attack '
                u'domain=localhost.localdomain remote=192.0.2.1'), 3)

    def test_undecodable_bytes_cut_the_path(self):
        # os.environ holds bytes that are not UTF-8 as surrogate escapes;
        # like any character outside printable ASCII they end the path.
        logged = []
        self.patch(self.Utils, 'syslog', lambda *args: logged.append(args))
        self.setenv('PATH_INFO', os.fsdecode(b'/t\xe9st/info'))
        self.assertEqual(self.Utils.GetPathPieces(), ['t'])
        self.setenv('PATH_INFO', os.fsdecode(b'/test/\xe9'))
        self.assertEqual(self.Utils.GetPathPieces(), ['test'])
        self.assertEqual([args[0] for args in logged], ['error', 'error'])

    def test_remote_address_preference(self):
        self.setenv('PATH_INFO', '/a b')
        self.Utils.GetPathPieces()
        self.setenv('REMOTE_ADDR', '192.0.2.1')
        self.Utils.GetPathPieces()
        self.setenv('HTTP_X_FORWARDED_FOR', '192.0.2.2')
        self.Utils.GetPathPieces()
        self.setenv('HTTP_FORWARDED_FOR', '192.0.2.3')
        self.Utils.GetPathPieces()
        remotes = re.findall(u'remote=(.*)', self.log('error'))
        self.assertEqual(remotes, [u'unidentified origin', u'192.0.2.1',
                                   u'192.0.2.2', u'192.0.2.3'])

    def test_long_list_name_without_lists(self):
        # With no list the limit is 20 characters.  (The site list
        # always exists in the test install.)
        self.patch(self.Utils, 'list_names', lambda: [])
        self.setenv('REMOTE_ADDR', '192.0.2.1')
        self.setenv('PATH_INFO', '/' + 'x' * 20 + '/info')
        self.assertEqual(self.Utils.GetPathPieces(), ['x' * 20, 'info'])
        self.assertEqual(self.log('mischief'), u'')
        self.setenv('PATH_INFO', '/' + 'x' * 21 + '/info')
        self.assertEqual(self.Utils.GetPathPieces(),
                         ['x' * 20 + '...', 'info'])
        self.assertIn(u'Hostile listname: listname=%s: remote=192.0.2.1'
                      % (u'x' * 21), self.log('mischief'))

    def test_long_list_name_limit_is_the_longest_list(self):
        # A list that Create() made holds the lock of the site, not its
        # own; unlock each before making the next.
        self.make_list('abc').Unlock()
        self.make_list('abcdefghij').Unlock()
        self.assertEqual(sorted(self.Utils.list_names()),
                         ['abc', 'abcdefghij', 'mailman'])
        self.setenv('PATH_INFO', '/abcdefghijk/info')
        self.assertEqual(self.Utils.GetPathPieces(),
                         ['abcdefghij...', 'info'])
        self.setenv('PATH_INFO', '/abcdefghij')
        self.assertEqual(self.Utils.GetPathPieces(), ['abcdefghij'])

    def test_max_listname_length(self):
        self.patch(self.mm_cfg, 'MAX_LISTNAME_LENGTH', 3)
        self.make_list('abcdef')
        self.setenv('PATH_INFO', '/abcd/x')
        self.assertEqual(self.Utils.GetPathPieces(), ['abc...', 'x'])



class PasswordTest(UtilsCase):
    SYLLABLE = re.compile(r'^(?:[bcdfghkmnprstvwxz][aeiou]|'
                          r'[aeiou][bcdfghkmnprstvwxz])*[a-z]?$')

    def test_user_friendly_password(self):
        for length in (1, 2, 7, 8):
            pw = self.Utils.UserFriendly_MakeRandomPassword(length)
            self.assertIsInstance(pw, str)
            self.assertEqual(len(pw), length)
            self.assertTrue(self.SYLLABLE.match(pw), pw)

    def test_secure_password(self):
        for length in (1, 5, 10, 40):
            pw = self.Utils.Secure_MakeRandomPassword(length)
            self.assertIsInstance(pw, str)
            self.assertEqual(len(pw), length)
            self.assertTrue(re.match(r'^[A-Za-z0-9+/]+$', pw), pw)

    # sha1 and md5 of u'p\xe4ssw\xf6rd' in UTF-8, as Python 2's hashlib
    # computes them from the bytes a UTF-8 terminal or form gives.
    NON_ASCII_PW = u'p\xe4ssw\xf6rd'
    NON_ASCII_SHA = 'f517ddf1d32a112ff1ad55c66d1b12cb38e7e8f7'
    NON_ASCII_MD5 = '12841e4ba5e37d2fbfc78458c6714ade'

    def test_hash_of_a_non_ascii_password(self):
        Utils = self.Utils
        for pw in (self.NON_ASCII_PW, self.NON_ASCII_PW.encode('utf-8')):
            self.assertEqual(Utils.sha_new(pw).hexdigest(),
                             self.NON_ASCII_SHA)
            self.assertEqual(Utils.md5_new(pw).hexdigest(),
                             self.NON_ASCII_MD5)
        # ASCII is hashed as the bytes it is
        self.assertEqual(Utils.sha_new('secret').hexdigest(),
                         'e5e9fa1ba31ecd1ae84f75caaa474f3a663f05f4')

    def test_global_password_of_a_non_ascii_password(self):
        Utils = self.Utils
        Utils.set_global_password(self.NON_ASCII_PW)
        self.assertEqual(Utils.get_global_password(), self.NON_ASCII_SHA)
        self.assertTrue(Utils.check_global_password(self.NON_ASCII_PW))
        self.assertFalse(Utils.check_global_password(u'passwort'))

    # sha1 of u'p\xe4ssw\xf6rd' as Latin-1 bytes, which Python 2 stored
    # for a password set through a page in ISO-8859-1.
    LATIN1_SHA = '798c481d8ec06c08915eb09639f9c210131fa4bf'

    def test_password_set_from_a_latin1_page_under_python_2(self):
        # Text is hashed as UTF-8, so the old hash no longer matches the
        # password as text; it matches the same bytes, given as bytes or
        # as the surrogate escapes of a UTF-8 decoding.
        Utils = self.Utils
        with open(self.mm_cfg.SITE_PW_FILE, 'w') as fp:
            fp.write(self.LATIN1_SHA + '\n')
        self.assertFalse(Utils.check_global_password(self.NON_ASCII_PW))
        self.assertTrue(Utils.check_global_password(
            self.NON_ASCII_PW.encode('latin-1')))
        self.assertTrue(Utils.check_global_password(u'p\udce4ssw\udcf6rd'))
        # Setting the password again stores the UTF-8 hash.
        Utils.set_global_password(self.NON_ASCII_PW)
        self.assertTrue(Utils.check_global_password(self.NON_ASCII_PW))

    def test_password_file_with_crlf_does_not_match(self):
        # As with Python 2, only the last character is stripped, so a
        # file ending in CR LF keeps the CR and does not match.
        Utils = self.Utils
        with open(self.mm_cfg.SITE_PW_FILE, 'wb') as fp:
            fp.write(self.NON_ASCII_SHA.encode('ascii') + b'\r\n')
        self.assertEqual(Utils.get_global_password(),
                         self.NON_ASCII_SHA + '\r')
        self.assertFalse(Utils.check_global_password(self.NON_ASCII_PW))

    def test_password_file_holds_ascii_text(self):
        Utils = self.Utils
        Utils.set_global_password(u'x', siteadmin=False)
        with open(self.mm_cfg.LISTCREATOR_PW_FILE, 'rb') as fp:
            self.assertEqual(
                fp.read(), b'11f6ad8ec52a2984abaafd7c3b516503785c2072\n')
        with open(self.mm_cfg.LISTCREATOR_PW_FILE, 'wb') as fp:
            fp.write(b'\xff\xfe\n')
        self.assertFalse(Utils.check_global_password(u'x', siteadmin=False))

    def test_secure_password_is_the_base64_of_urandom(self):
        self.patch(self.Utils.os, 'urandom', lambda n: b'\xff' * n)
        self.assertEqual(self.Utils.Secure_MakeRandomPassword(6), '//////')

    def test_secure_password_reads_until_it_has_enough(self):
        calls = []

        def urandom(n):
            calls.append(n)
            return b'\x00'
        self.patch(self.Utils.os, 'urandom', urandom)
        self.assertEqual(self.Utils.Secure_MakeRandomPassword(3), 'AAAA'[:3])
        self.assertEqual(calls, [3, 2, 1])

    def test_secure_password_falls_back_to_dev_urandom(self):
        def urandom(n):
            raise NotImplementedError
        self.patch(self.Utils.os, 'urandom', urandom)
        pw = self.Utils.Secure_MakeRandomPassword(12)
        self.assertEqual(len(pw), 12)
        self.assertTrue(re.match(r'^[A-Za-z0-9+/]+$', pw), pw)

    def test_secure_password_without_any_source(self):
        def urandom(n):
            raise NotImplementedError

        def osopen(path, flags):
            raise OSError(errno.ENOENT, 'No such file', path)
        self.patch(self.Utils.os, 'urandom', urandom)
        self.patch(self.Utils.os, 'open', osopen)
        pw = self.Utils.Secure_MakeRandomPassword(8)
        self.assertTrue(self.SYLLABLE.match(pw), pw)
        self.assertEqual(len(pw), 8)
        self.assertIn(u'urandom not available, passwords not secure',
                      self.log('error'))

    def test_secure_password_other_open_error_is_raised(self):
        def urandom(n):
            raise AttributeError

        def osopen(path, flags):
            raise OSError(errno.EACCES, 'Permission denied', path)
        self.patch(self.Utils.os, 'urandom', urandom)
        self.patch(self.Utils.os, 'open', osopen)
        self.assertRaises(OSError, self.Utils.Secure_MakeRandomPassword, 8)

    def test_make_random_password_follows_the_setting(self):
        self.patch(self.Utils.os, 'urandom', lambda n: b'\xff' * n)
        self.patch(self.mm_cfg, 'USER_FRIENDLY_PASSWORDS', 0)
        self.assertEqual(self.Utils.MakeRandomPassword(4), '////')
        self.patch(self.mm_cfg, 'USER_FRIENDLY_PASSWORDS', 1)
        self.assertTrue(self.SYLLABLE.match(self.Utils.MakeRandomPassword(4)))
        # The default length was bound when Utils was imported.
        self.assertEqual(len(self.Utils.MakeRandomPassword()),
                         self.mm_cfg.MEMBER_PASSWORD_LENGTH)

    def test_random_seed(self):
        values = []
        self.patch(self.Utils.random, 'random', lambda: values.pop(0))
        for first, second, seed in ((0, 25, 'AZ'), (26, 51, 'az'),
                                    (1, 27, 'Bb')):
            values[:] = [(first + .5) / 52, (second + .5) / 52]
            got = self.Utils.GetRandomSeed()
            self.assertIsInstance(got, str)
            self.assertEqual(got, seed)



class WebsafeEscapingTest(UtilsCase):
    # The values are those of Python 2's cgi.escape(s, quote=True), the
    # only form websafe() used: the double quote is escaped, the single
    # quote is not.
    def test_markup_characters_and_quotes(self):
        self.assertEqual(self.Utils.websafe('& < > " \''),
                         '&amp; &lt; &gt; &quot; \'')
        self.assertEqual(self.Utils.websafe('& < > " \'', doubleescape=True),
                         '&amp; &lt; &gt; &quot; \'')

    def test_references_with_and_without_double_escaping(self):
        s = '&amp; &#39; "x" <\'y\'>'
        self.assertEqual(self.Utils.websafe(s),
                         '&amp; &#39; &quot;x&quot; &lt;\'y\'&gt;')
        self.assertEqual(self.Utils.websafe(s, doubleescape=True),
                         '&amp;amp; &amp;#39; &quot;x&quot; &lt;\'y\'&gt;')



class PageTextTest(UtilsCase):
    """page_text(): the text of a list as its pages carry it."""

    def test_us_ascii_language_carries_8bit_bytes(self):
        text = self.Utils.page_text
        # An English page is us-ascii; the 8-bit text of the list goes
        # out as its ISO-8859-1 bytes, not as references.
        self.assertEqual(text('Caf\xe9 \x97 \u20ac \udcff', 'en'),
                         'Caf\udce9 \udc97 \u20ac \udcff')
        self.assertEqual(
            self.Utils.encode_text(text('Caf\xe9 \u20ac', 'en'), 'us-ascii',
                                   html=True), b'Caf\xe9 &#8364;')
        self.assertEqual(text(['\xe9', ('\xe9', 1, None)], 'en'),
                         ['\udce9', ('\udce9', 1, None)])
        self.assertIsNone(text(None, 'en'))

    def test_other_languages_are_unchanged(self):
        for lang in ('de', 'ja', 'ru', 'xx'):
            value = ['Caf\xe9 \x97', ('\xe9',)]
            self.assertEqual(self.Utils.page_text(value, lang),
                             ['Caf\xe9 \x97', ('\xe9',)])



class CanonStrMoreTest(UtilsCase):
    def test_named_latin1_entity(self):
        self.assertEqual(self.Utils.canonstr('&eacute;t&eacute;'),
                         u'\xe9t\xe9')

    def test_unknown_entity_becomes_a_question_mark(self):
        self.assertEqual(self.Utils.canonstr('a&nosuch;b'), u'a?b')

    def test_hex_and_broken_references_are_kept(self):
        self.assertEqual(self.Utils.canonstr('&#x41;&#abc;&#65;'),
                         u'&#x41;&#abc;A')

    def test_named_entity_outside_latin1_is_left_as_a_reference(self):
        # htmlentitydefs maps it to a numeric reference, which canonstr
        # returns as text.  See "canonstr does not decode named entities
        # outside Latin-1" in tests/KNOWN-BUGS.
        got = self.Utils.canonstr('5&euro;')
        self.assertIsInstance(got, text_type)
        self.assertEqual(got, u'5&#8364;')

    @unittest.expectedFailure
    def test_named_entity_outside_latin1_is_decoded(self):
        # See "canonstr does not decode named entities outside Latin-1"
        # in tests/KNOWN-BUGS.
        self.assertEqual(self.Utils.canonstr('5&euro;'), u'5€')



class AdministriviaTest(UtilsCase):
    def admin(self, body, subject=''):
        import email
        msg = email.message_from_string('Subject: %s\n\n%s' % (subject, body))
        return self.Utils.is_administrivia(msg)

    def test_one_word_body(self):
        for word in ('subscribe', 'HELP', ' who \n', 'lists'):
            self.assertIs(self.admin(word + '\n'), True, word)
        self.assertIs(self.admin('hello\n'), False)

    def test_command_with_arguments_in_the_first_lines(self):
        self.assertIs(self.admin('\n\nwho\n', 'hi'), True)
        self.assertIs(self.admin('hi\nsubscribe a b c\n'), True)
        self.assertIs(self.admin('hi\nsubscribe a b c d\n'), False)
        self.assertIs(self.admin('password a b c\n'), False)
        self.assertIs(self.admin('confirm\n x\n'), False)
        # Only the first five lines and the subject are looked at.
        self.assertIs(self.admin('1\n2\n3\n4\n5\nhelp\n'), False)

    def test_subject(self):
        self.assertIs(self.admin('hello\n', 'unsubscribe'), True)
        self.assertIs(self.admin('hello\n', 'unsubscribe me now'), False)

    def test_set_needs_on_or_off(self):
        self.assertIs(self.admin('set digest on pw\n'), True)
        self.assertIs(self.admin('set digest xyz pw\n'), False)
        # 'set' takes three arguments, the password included.
        self.assertIs(self.admin('set digest on\n'), False)

    def test_signature_is_not_recognised(self):
        # The body lines keep their newline, so the check for the '-- '
        # line that starts a signature never matches, and a command in
        # the signature counts.  See "is_administrivia does not skip the
        # signature" in tests/KNOWN-BUGS.
        self.assertIs(self.admin('-- \nsubscribe\n', 'x'), True)
        self.assertIs(self.admin('hello\n-- \nsubscribe\n', 'x'), True)

    @unittest.expectedFailure
    def test_signature_is_ignored(self):
        # See "is_administrivia does not skip the signature" in
        # tests/KNOWN-BUGS.
        self.assertIs(self.admin('hello\n-- \nsubscribe\n', 'x'), False)

    def test_long_body_is_not_administrivia(self):
        limit = self.mm_cfg.DEFAULT_MAIL_COMMANDS_MAX_LINES
        body = 'subscribe\n' + 'x\n' * limit
        self.assertIs(self.admin(body), False)
        self.assertIs(self.admin('subscribe\n' + 'x\n' * (limit - 1)), True)



class ReapTest(UtilsCase):
    def spawn(self, rc=0):
        pid = os.fork()
        if pid == 0:
            os._exit(rc)
        return pid

    def test_reaps_all_children(self):
        kids = {self.spawn(): 1, self.spawn(1): 2}
        calls = []
        self.Utils.reap(kids, func=lambda: calls.append(1))
        self.assertEqual(kids, {})
        self.assertTrue(calls)

    def test_once_returns_after_one_wait(self):
        kids = {self.spawn(): 1}
        self.Utils.reap(kids, once=True)
        # The child may not have exited yet; wait for it for real.
        deadline = time.time() + 10
        while kids and time.time() < deadline:
            self.Utils.reap(kids, once=True)
        self.assertEqual(kids, {})

    def test_unknown_pid_and_no_children(self):
        # A pid that is not one of ours is ignored; once there is no
        # child left, the dictionary is cleared.
        pid = self.spawn()
        kids = {pid + 1000000: 'stale'}
        self.Utils.reap(kids)
        self.assertEqual(kids, {})



class BrokenTemplateTest(UtilsCase):
    def test_broken_template_is_logged_and_returned(self):
        mlist = self.make_list('t')
        path = os.path.join(mlist.fullpath(), 'en')
        os.mkdir(path)
        with open(os.path.join(path, 'broken.txt'), 'w') as fp:
            fp.write('Hello %(name)s, 100%(x)\n')
        text, filename = self.Utils.findtext(
            'broken.txt', {'name': 'Bob'}, raw=True, mlist=mlist)
        self.assertEqual(text, 'Hello %(name)s, 100%(x)\n')
        self.assertEqual(filename, os.path.join(path, 'broken.txt'))
        self.assertIn(u'broken template: %s' % filename, self.log('error'))



class VerbosePatternTest(UtilsCase):
    PATTERN = ('\n'
               '  ^ subject: \\  spam   # a comment [x]\n'
               '  [ x#\\n\n'
               ']   c\\\n'
               'd')

    def test_strips_space_and_comments(self):
        got = self.Utils.strip_verbose_pattern(self.PATTERN)
        self.assertIsInstance(got, str)
        self.assertEqual(got, '^subject:\\ spam[ x#\\n\\n]c\\\\nd')

    def test_result_matches_like_the_verbose_pattern(self):
        pattern = self.PATTERN.replace('c\\\n', 'c\n')
        verbose = re.compile(pattern, re.VERBOSE)
        plain = re.compile(self.Utils.strip_verbose_pattern(pattern))
        for s in ('subject: spamxcd', 'subject: spam#cd',
                  'subject: spam\ncd', 'subject:spamxcd', 'subject: spamcd'):
            self.assertEqual(bool(verbose.match(s)), bool(plain.match(s)), s)

    def test_escaped_newline_becomes_backslash_n(self):
        # An escaped newline outside a class is turned into '\\' 'n',
        # which matches a backslash and an n.  See "strip_verbose_pattern
        # breaks an escaped newline" in tests/KNOWN-BUGS.
        got = self.Utils.strip_verbose_pattern('a\\\nb')
        self.assertEqual(got, 'a\\\\nb')
        self.assertTrue(re.match(got, 'a\\nb'))
        self.assertFalse(re.match(got, 'a\nb'))

    @unittest.expectedFailure
    def test_escaped_newline_matches_a_newline(self):
        # See "strip_verbose_pattern breaks an escaped newline" in
        # tests/KNOWN-BUGS.
        got = self.Utils.strip_verbose_pattern('a\\\nb')
        self.assertTrue(re.match(got, 'a\nb'))

    def test_cr_and_nl(self):
        self.assertEqual(self.Utils.strip_verbose_pattern('a\\\rb[\r]'),
                         'a\\\\rb[\\r]')
        self.assertEqual(self.Utils.strip_verbose_pattern('[x\r\n ]'),
                         '[x\\r\\n ]')

    def test_text_is_stripped(self):
        self.assertEqual(self.Utils.strip_verbose_pattern(u' a  b # c'),
                         u'ab')

    def test_non_ascii_space_is_kept(self):
        # re.VERBOSE ignores only ASCII white space.
        self.assertEqual(self.Utils.strip_verbose_pattern(u'a\xa0b'),
                         u'a\xa0b')



class SuspiciousHTMLMoreTest(UtilsCase):
    def test_encoded_characters(self):
        for html in ('&#x3c;script&#x3e;', '&#X3C;SCRIPT', '%3Cscript%3E',
                     '&#60;script', '&#60script'):
            self.assertIs(self.Utils.suspiciousHTML(html), True, html)

    def test_references_outside_latin1_and_bad_hex_are_dropped(self):
        # &#99999; and &#x1ffff; translate to nothing, so the word
        # around them closes up and is seen.
        self.assertIs(self.Utils.suspiciousHTML('<scr&#99999;ipt>'), True)
        self.assertIs(self.Utils.suspiciousHTML('<scr&#x1ffff;ipt>'), True)
        self.assertIs(self.Utils.suspiciousHTML('&#99999;'), False)

    def test_only_the_viewport_meta_of_the_templates_is_allowed(self):
        tag = '<meta name="viewport" content="width=device-width, ' \
              'initial-scale=1">'
        self.assertIs(self.Utils.suspiciousHTML(tag), False)
        self.assertIs(self.Utils.suspiciousHTML(
            '<meta http-equiv="refresh" content="0;url=//x">'), True)
        self.assertIs(self.Utils.suspiciousHTML(
            tag.replace('initial-scale=1', 'initial-scale=1" x="')), True)

    def test_control_characters_are_removed(self):
        self.assertIs(self.Utils.suspiciousHTML('<scr\x00ipt>'), True)
        self.assertIs(self.Utils.suspiciousHTML('<scr&#9;ipt>'), True)



class XmlToUnicodeTest(UtilsCase):
    def test_references_and_escapes(self):
        got = self.Utils.xml_to_unicode(
            b'a&#233;\\u00e9\\U00E9&#8364;', 'us-ascii')
        self.assertIsInstance(got, text_type)
        self.assertEqual(got, u'a\xe9\xe9\xe9€')

    def test_out_of_range_reference(self):
        self.assertEqual(self.Utils.xml_to_unicode(b'&#1114112;x', 'utf-8'),
                         u'�x')

    def test_bytes_are_decoded_in_the_charset(self):
        self.assertEqual(self.Utils.xml_to_unicode(b'J\xf6rg', 'iso-8859-1'),
                         u'J\xf6rg')
        self.assertEqual(self.Utils.xml_to_unicode(b'J\xc3\xb6rg', 'utf-8'),
                         u'J\xf6rg')
        self.assertEqual(self.Utils.xml_to_unicode(b'J\xf6rg', 'us-ascii'),
                         u'J\ufffdrg')
        # (Python 2's EUC-JP codec took the following byte with the
        # invalid one: u'J\ufffdg'.)
        self.assertEqual(self.Utils.xml_to_unicode(b'J\xf6rg', 'euc-jp'),
                         u'J\ufffdrg')

    def test_undecodable_input_becomes_the_replacement_character(self):
        # As on Python 2, so that the stored result can go into a header.
        from email.header import Header
        from email.utils import formataddr
        for arg in (b'J\xf6rg', u'J\udcf6rg'):
            res = self.Utils.xml_to_unicode(arg, 'utf-8')
            self.assertEqual(res, u'J\ufffdrg')
            Header(res, 'utf-8').encode()
            formataddr((res, 'a@x.com'))
        # Any lone surrogate, not only a surrogate escape.
        self.assertEqual(self.Utils.xml_to_unicode(u'\ud800x', 'utf-8'),
                         u'\ufffdx')

    def test_huge_reference(self):
        self.assertEqual(
            self.Utils.xml_to_unicode(u'&#99999999999999999999;x', 'utf-8'),
            u'\ufffdx')

    def test_hex_references_are_not_converted(self):
        self.assertEqual(self.Utils.xml_to_unicode(b'&#xe9;', 'utf-8'),
                         u'&#xe9;')

    def test_text_is_converted(self):
        self.assertEqual(self.Utils.xml_to_unicode(u'x&#233;\\u00e9', 'utf-8'),
                         u'x\xe9\xe9')
        self.assertEqual(self.Utils.xml_to_unicode(u'&#8364;', 'iso-8859-1'),
                         u'\u20ac')

    def test_surrogate_references_are_replaced(self):
        # In text a lone surrogate stands for an undecodable byte.
        self.assertEqual(
            self.Utils.xml_to_unicode(u'&#56566;\\udcf6x', 'utf-8'),
            u'\ufffd\ufffdx')


PSL = u"""\
// A public suffix list in the format of publicsuffix.org.
// ===BEGIN ICANN DOMAINS===

uk
co.uk
 indented lines are ignored
ck
*.ck
!www.ck
JP
kyoto.jp  trailing text is ignored
"""



class OrgDomainTest(UtilsCase):
    def setUp(self):
        UtilsCase.setUp(self)
        self.patch(self.Utils, 's_dict', {})
        self.psl = os.path.join(env.VAR, 'psl.dat')
        with io.open(self.psl, 'w', encoding='utf-8') as fp:
            fp.write(PSL)
        self.patch(self.mm_cfg, 'DMARC_ORGANIZATIONAL_DOMAIN_DATA_URL',
                   'file://' + self.psl)

    def test_suffixes_are_parsed(self):
        self.Utils.get_suffixes('file://' + self.psl)
        self.assertEqual(self.Utils.s_dict, {
            'uk': False, 'uk.co': False, 'ck': False, 'ck.*': False,
            'ck.www': True, 'jp': False, 'jp.kyoto': False})

    def test_suffixes_are_loaded_once(self):
        self.Utils.get_suffixes('file://' + self.psl)
        os.remove(self.psl)
        self.Utils.get_suffixes('file://' + self.psl)
        self.assertIn('uk.co', self.Utils.s_dict)
        self.assertEqual(self.log('error'), u'')

    def test_no_url(self):
        self.Utils.get_suffixes(None)
        self.Utils.get_suffixes('')
        self.assertEqual(self.Utils.s_dict, {})

    def test_unreadable_url_is_logged(self):
        self.Utils.get_suffixes('file:///nonexistent/psl.dat')
        self.assertEqual(self.Utils.s_dict, {})
        self.assertIn(u'Unable to retrieve data from '
                      u'file:///nonexistent/psl.dat', self.log('error'))

    def test_org_domain(self):
        org = self.Utils.get_org_dom
        self.assertEqual(org('a.b.Example.CO.UK'), 'example.co.uk')
        self.assertEqual(org('example.co.uk'), 'example.co.uk')
        self.assertEqual(org('x.example.uk'), 'example.uk')
        # wildcard and exception rules
        self.assertEqual(org('a.b.foo.ck'), 'b.foo.ck')
        self.assertEqual(org('a.www.ck'), 'www.ck')
        self.assertEqual(org('x.kyoto.jp'), 'x.kyoto.jp')
        # not in the list: the last two labels
        self.assertEqual(org('a.b.example.com'), 'example.com')
        self.assertEqual(org('com'), 'com')

    def test_org_domain_lowercases_ascii_only(self):
        # Python 2 lowercased the bytes: the Kelvin sign stays.
        org = self.Utils.get_org_dom
        self.assertEqual(org(u'a.\u212aom'), u'a.\u212aom')
        self.assertEqual(org(u'X.A.\u212aom'), u'a.\u212aom')


# -- a resolver for the DNS tests -----------------------------------------



class _Name(object):
    def __init__(self, text):
        self.text = text

    def to_text(self):
        return self.text



class _Item(object):
    # As in dnspython 2, the strings of a TXT record are bytes.
    def __init__(self, strings=None, target=None):
        self.strings = strings and tuple(
            t if isinstance(t, bytes) else t.encode('utf-8') for t in strings)
        self.target = target and _Name(target)



class _RRset(object):
    # As in dnspython 2, the records are the keys of a dict, read by
    # iterating over the rrset.
    def __init__(self, name, rdtype, items, text=''):
        self.name = _Name(name)
        self.rdtype = rdtype
        self.items = dict.fromkeys(items)
        self.text = text

    def __iter__(self):
        return iter(self.items)

    def to_text(self):
        return self.text



class _Answer(object):
    def __init__(self, rrsets):
        self.response = self
        self.answer = rrsets
        self.rrset = rrsets[0] if rrsets else None

    def __len__(self):
        return len(self.answer)



class DNSCase(UtilsCase):
    """self.answers maps a query name to an _Answer or to an exception
    (class or instance) to raise; other names are NXDOMAIN."""

    def setUp(self):
        UtilsCase.setUp(self)
        import dns.resolver
        import dns.rdatatype
        import dns.exception
        self.dns = dns
        self.answers = {}
        self.queries = []
        self.searches = []
        self.ndots = []
        case = self

        class Resolver(object):
            def __init__(self, *args, **kw):
                self.timeout = self.lifetime = None

            def resolve(self, name, rdtype=None, search=None):
                case.queries.append((name, rdtype, self.timeout,
                                     self.lifetime))
                case.searches.append(search)
                case.ndots.append(getattr(self, 'ndots', None))
                found = case.answers.get(name)
                if found is None:
                    raise dns.resolver.NXDOMAIN()
                if isinstance(found, _Answer):
                    return found
                raise found
        self.patch(dns.resolver, 'Resolver', Resolver)

    def txt(self, name, *texts):
        return _RRset(name, self.dns.rdatatype.TXT,
                      [_Item(strings=[t]) for t in texts])

    def txt_strings(self, name, *strings):
        # One record made of several strings.
        return _RRset(name, self.dns.rdatatype.TXT, [_Item(strings=strings)])

    def cname(self, name, target):
        return _RRset(name, self.dns.rdatatype.CNAME, [_Item(target=target)])

    def a(self, name, *addresses):
        return _RRset(name, self.dns.rdatatype.A, [],
                      '\n'.join('%s 300 IN A %s' % (name, a)
                                for a in addresses))



class DMARCMoreTest(DNSCase):
    def setUp(self):
        DNSCase.setUp(self)
        self.mlist = self.make_list('t')
        self.patch(self.Utils, 's_dict', {})

    def prohibited(self, addr):
        return self.Utils.IsDMARCProhibited(self.mlist, addr)

    def test_without_dnspython(self):
        self.patch(self.Utils, 'dns_resolver', False)
        self.assertIs(self.prohibited('a@reject.example'), False)
        self.assertIn(u'DNS lookup for dmarc_moderation_action for list T '
                      u'not available', self.log('error'))

    def test_resolver_settings(self):
        self.patch(self.mm_cfg, 'DMARC_RESOLVER_TIMEOUT', 2)
        self.patch(self.mm_cfg, 'DMARC_RESOLVER_LIFETIME', 3)
        self.prohibited('a@x.example')
        self.assertEqual(self.queries[0],
                         ('_dmarc.x.example', self.dns.rdatatype.TXT,
                          2.0, 3.0))

    def test_no_nameservers_is_prohibited(self):
        self.answers['_dmarc.x.example'] = self.dns.resolver.NoNameservers
        self.assertIs(self.prohibited('a@x.example'), True)
        self.assertIn(u'DNSException: No Nameservers available for '
                      u'a@x.example (_dmarc.x.example)', self.log('error'))

    def test_other_dns_error_is_prohibited(self):
        self.answers['_dmarc.x.example'] = self.dns.exception.Timeout
        self.assertIs(self.prohibited('a@x.example'), True)
        self.assertIn(u'DNSException: Unable to query DMARC policy for '
                      u'a@x.example (_dmarc.x.example).', self.log('error'))

    def test_no_answer_continues(self):
        self.answers['_dmarc.x.example'] = self.dns.resolver.NoAnswer
        self.assertIs(self.prohibited('a@x.example'), False)

    def test_name_case_in_the_answer(self):
        self.answers['_dmarc.x.example'] = _Answer(
            [self.txt('_DMARC.X.Example.', 'v=DMARC1; P=Reject')])
        self.assertIs(self.prohibited('a@x.example'), True)
        self.assertIn(u'T: DMARC lookup for a@x.example (_dmarc.x.example) '
                      u'found p=reject in _dmarc.x.example. = '
                      u'v=DMARC1; P=Reject', self.log('vette'))

    def test_answer_for_another_name_is_ignored(self):
        self.answers['_dmarc.x.example'] = _Answer(
            [self.txt('other.example.', 'v=DMARC1; p=reject')])
        self.assertIs(self.prohibited('a@x.example'), False)

    def test_cname_is_followed(self):
        self.answers['_dmarc.x.example'] = _Answer([
            self.cname('_dmarc.x.example.', 'dmarc.provider.example.'),
            self.txt('dmarc.provider.example.', 'v=DMARC1; p=reject')])
        self.assertIs(self.prohibited('a@x.example'), True)
        self.assertEqual(self.log('error'), u'')

    def test_cname_loop(self):
        self.answers['_dmarc.x.example'] = _Answer([
            self.cname('_dmarc.x.example.', 'b.example.'),
            self.cname('b.example.', '_dmarc.x.example.'),
            self.txt('b.example.', 'v=DMARC1; p=reject')])
        self.assertIs(self.prohibited('a@x.example'), True)

    def test_record_without_policy_is_skipped(self):
        self.answers['_dmarc.x.example'] = _Answer(
            [self.txt('_dmarc.x.example.', 'v=DMARC1; rua=mailto:x@y')])
        self.assertIs(self.prohibited('a@x.example'), False)

    def test_two_dmarc_records_in_one_rrset_are_ignored(self):
        # Each record of the answer is a separate rrset here, unlike the
        # harness stub; the code joins the first string of each.
        self.answers['_dmarc.x.example'] = _Answer([
            self.txt('_dmarc.x.example.', 'v=DMARC1; p=reject'),
            self.txt('_dmarc.x.example.', 'v=DMARC1; p=none')])
        self.assertIs(self.prohibited('a@x.example'), False)
        self.assertIn(u'has 2 v=DMARC1 entries', self.log('error'))

    def test_organizational_domain_uses_sp(self):
        self.patch(self.Utils, 's_dict', {'example': False})
        self.answers['_dmarc.org.example'] = _Answer(
            [self.txt('_dmarc.org.example.', 'v=DMARC1; p=none; sp=reject')])
        self.assertIs(self.prohibited('a@sub.org.example'), True)
        self.assertEqual([q[0] for q in self.queries],
                         ['_dmarc.sub.org.example', '_dmarc.org.example'])
        # The domain's own record uses p=.
        self.assertIs(self.prohibited('a@org.example'), False)

    def test_organizational_domain_without_sp_uses_p(self):
        self.patch(self.Utils, 's_dict', {'example': False})
        self.answers['_dmarc.org.example'] = _Answer(
            [self.txt('_dmarc.org.example.', 'v=DMARC1; p=reject')])
        self.assertIs(self.prohibited('a@sub.org.example'), True)

    def test_organizational_domain_error(self):
        self.patch(self.Utils, 's_dict', {'example': False})
        self.answers['_dmarc.org.example'] = self.dns.exception.Timeout
        self.assertIs(self.prohibited('a@sub.org.example'), True)

    def test_quarantine_and_none_are_logged(self):
        self.answers['_dmarc.q.example'] = _Answer(
            [self.txt('_dmarc.q.example.', 'v=DMARC1; p=quarantine')])
        self.answers['_dmarc.n.example'] = _Answer(
            [self.txt('_dmarc.n.example.', 'v=DMARC1; p=none')])
        self.mlist.dmarc_none_moderation_action = 1
        self.mlist.dmarc_quarantine_moderation_action = 1
        self.mlist.dmarc_moderation_action = 2
        self.assertIs(self.prohibited('a@q.example'), True)
        self.assertIs(self.prohibited('a@n.example'), True)
        log = self.log('vette')
        self.assertIn(u'found p=quarantine in _dmarc.q.example.', log)
        self.assertIn(u'found p=none in _dmarc.n.example.', log)
        # p=none needs the action to be reject or wrap
        self.mlist.dmarc_moderation_action = 3
        self.assertIs(self.prohibited('a@n.example'), False)



class _List(object):
    real_name = 'T'
    dmarc_quarantine_moderation_action = 1
    dmarc_none_moderation_action = 0
    dmarc_moderation_action = 1



class DMARCRecordTest(DNSCase):
    """The parsing of the TXT record, with a list object that needs no
    list on disk.  The expected values are those of the Python 2 code
    for the same records as byte strings."""

    NAME = '_dmarc.x.example'

    def setUp(self):
        DNSCase.setUp(self)
        self.logged = []
        self.patch(self.Utils, 'syslog',
                   lambda *args: self.logged.append(args))

    def check(self, strings, org=False):
        self.answers[self.NAME] = _Answer(
            [self.txt_strings(self.NAME + '.', *strings)])
        return self.Utils._DMARCProhibited(_List(), 'a@x.example',
                                           self.NAME, org=org)

    def test_the_query(self):
        self.check([b'v=DMARC1; p=reject'])
        self.assertEqual(self.queries[0][:2],
                         (self.NAME, self.dns.rdatatype.TXT))
        # resolve() searches like query() of dnspython 1 did, trying a
        # name of more than one label as given first whatever the ndots
        # option of resolv.conf says.
        self.assertEqual(self.searches, [True])
        self.assertEqual(self.ndots, [1])

    def test_cname_is_followed(self):
        self.answers[self.NAME] = _Answer([
            self.cname(self.NAME + '.', 'dmarc.provider.example.'),
            self.txt_strings('dmarc.provider.example.', b'v=DMARC1; ',
                             b'p=reject')])
        self.assertIs(self.Utils._DMARCProhibited(_List(), 'a@x.example',
                                                  self.NAME), True)

    def test_no_nameservers(self):
        self.answers[self.NAME] = self.dns.resolver.NoNameservers
        self.assertIs(self.Utils._DMARCProhibited(_List(), 'a@x.example',
                                                  self.NAME), True)
        self.assertEqual(self.logged[-1][0], 'error')

    def test_record_split_over_several_strings(self):
        self.assertIs(self.check([b'v=DMARC1; ', b'p=reject']), True)
        self.assertIs(self.check([b'v=DMARC1;', b' p=reject']), True)
        self.assertIs(self.check([b'v=DMARC1; p=none', b'; p=reject']),
                      False)

    def test_case_of_the_tags(self):
        # The version must be written exactly; p= and its value are
        # compared in any case.
        self.assertEqual(self.check([b'V=DMARC1; p=reject']), 'continue')
        self.assertEqual(self.check([b'v=dmarc1; p=reject']), 'continue')
        self.assertIs(self.check([b'v=DMARC1; P=REJECT']), True)
        self.assertIs(self.check([b'v=DMARC1; p=Quarantine']), True)
        self.assertIs(self.check([b'v=DMARC1; p=none; SP=Reject'], org=True),
                      True)

    def test_long_s_is_not_an_s(self):
        # U+017F matches s case-insensitively in a text pattern, and is a
        # word character; with re.ASCII neither, as with the bytes of
        # Python 2: no sp= tag here, and a word boundary before p=.
        self.assertIs(self.check([u'v=DMARC1; p=none; \u017fp=reject'],
                                 org=True), False)
        self.assertIs(self.check([u'v=DMARC1; \u017fp=reject; p=none']),
                      True)

    def test_non_ascii_and_non_utf8_bytes(self):
        # A policy word ends at the first byte that is not ASCII.
        self.assertIs(self.check([b'v=DMARC1; p=reject\xc3\xb6']), True)
        self.assertIs(self.check([b'v=DMARC1; p=reject\xff']), True)
        self.assertIs(self.check([b'v=DMARC1; p=\xc3\xa9reject']), False)
        self.assertIs(self.check([b'v=DMARC1; p=r\xc3\xa9ject']), False)
        self.assertIs(self.check([b'v=DMARC1; \xff p=reject']), True)
        # The record is logged as text, the byte as a surrogate escape.
        self.assertEqual(self.logged[-1][-1], u'v=DMARC1; \udcff p=reject')



class SpamhausTest(DNSCase):
    def test_banned_ip(self):
        name = '4.3.2.1.zen.spamhaus.org'
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), False)
        self.answers[name] = _Answer([self.a(name, '127.0.0.2')])
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), True)
        self.answers[name] = _Answer([self.a(name, '127.0.0.10',
                                             '127.0.0.4')])
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), True)
        # 127.0.0.8 and up are not listings
        self.answers[name] = _Answer([self.a(name, '127.0.0.8')])
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), False)
        self.answers[name] = _Answer([])
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), False)
        self.answers[name] = self.dns.exception.Timeout
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), False)
        self.assertEqual(set(q[1] for q in self.queries),
                         set([self.dns.rdatatype.A]))

    def test_resolver_settings(self):
        # The lifetime of dnspython 1 (30 s), and the order of the names
        # tried that it had.
        self.Utils.banned_ip('1.2.3.4')
        self.Utils.banned_domain('a@spam.example')
        self.assertEqual([q[3] for q in self.queries], [30.0, 30.0])
        self.assertEqual(self.searches, [True, True])
        self.assertEqual(self.ndots, [1, 1])

    def test_banned_ip_without_ipaddress(self):
        self.patch(self.Utils, 'have_ipaddress', False)
        name = '4.3.2.1.zen.spamhaus.org'
        self.answers[name] = _Answer([self.a(name, '127.0.0.3')])
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), True)
        # Only IPv4 addresses are looked up.
        self.assertIs(self.Utils.banned_ip('2001:db8::1'), False)
        self.assertIs(self.Utils.banned_ip('unknown'), False)
        self.assertEqual([q[0] for q in self.queries], [name])

    @unittest.skipUnless(HAVE_IPADDRESS, 'no ipaddress module')
    def test_banned_ip_with_ipaddress(self):
        self.patch(self.Utils, 'have_ipaddress', True)
        name = ('1.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.0.'
                '8.b.d.0.1.0.0.2.zen.spamhaus.org')
        self.answers[name] = _Answer([self.a(name, '127.0.0.3')])
        self.assertIs(self.Utils.banned_ip('2001:db8::1'), True)
        self.assertIs(self.Utils.banned_ip('unknown'), False)

    def test_banned_domain_looks_up_a_list(self):
        # ParseEmail() returns the domain as a list of labels, and the
        # query name is made from its repr.  See "banned_domain looks up
        # the wrong name" in tests/KNOWN-BUGS.
        name = "['spam', 'example'].dbl.spamhaus.org"
        self.assertIs(self.Utils.banned_domain('A@Spam.Example'), False)
        self.assertEqual([q[0] for q in self.queries], [name])
        self.answers[name] = _Answer([self.a(name, '127.0.1.2')])
        self.assertIs(self.Utils.banned_domain('a@spam.example'), True)
        self.answers['spam.example.dbl.spamhaus.org'] = self.answers.pop(name)
        self.assertIs(self.Utils.banned_domain('a@spam.example'), False)

    @unittest.expectedFailure
    def test_banned_domain(self):
        # See "banned_domain looks up the wrong name" in tests/KNOWN-BUGS.
        name = 'spam.example.dbl.spamhaus.org'
        self.answers[name] = _Answer([self.a(name, '127.0.1.2')])
        self.assertIs(self.Utils.banned_domain('A@Spam.Example'), True)

    def test_banned_domain_answers(self):
        # Which answers count, with the name the code queries.
        name = "['spam', 'example'].dbl.spamhaus.org"
        # 127.0.1.255 is an error answer, not a listing
        self.answers[name] = _Answer([self.a(name, '127.0.1.255')])
        self.assertIs(self.Utils.banned_domain('a@spam.example'), False)
        self.answers[name] = _Answer([self.a(name, '127.0.0.2')])
        self.assertIs(self.Utils.banned_domain('a@spam.example'), False)
        self.answers[name] = _Answer([])
        self.assertIs(self.Utils.banned_domain('a@spam.example'), False)
        self.answers[name] = self.dns.exception.Timeout
        self.assertIs(self.Utils.banned_domain('a@spam.example'), False)

    def test_without_dnspython(self):
        self.patch(self.Utils, 'dns_resolver', False)
        self.answers['4.3.2.1.zen.spamhaus.org'] = _Answer(
            [self.a('x', '127.0.0.2')])
        self.assertIs(self.Utils.banned_ip('1.2.3.4'), False)
        self.assertIs(self.Utils.banned_domain('a@spam.example'), False)
        self.assertEqual(self.queries, [])



class VerboseMemberTest(UtilsCase):
    def setUp(self):
        UtilsCase.setUp(self)
        self.now = [1000.0]
        utils = self.Utils

        class FakeTime(object):
            @staticmethod
            def time():
                return self.now[0]
        self.patch(utils, 'time', FakeTime)
        self.patch(utils, 'recentMemberPostings', {})
        self.patch(utils, 'clean_count', 0)
        self.mlist = self.make_list('t')
        self.mlist.addNewMember('member@example.com')
        self.mlist.member_verbosity_threshold = 2
        self.mlist.member_verbosity_interval = 10

    def verbose(self, addr='Member@Example.com'):
        return self.Utils.IsVerboseMember(self.mlist, addr)

    def test_off(self):
        self.mlist.member_verbosity_threshold = 0
        self.assertIs(self.verbose(), False)
        self.assertEqual(self.Utils.recentMemberPostings, {})

    def test_over_the_threshold_within_the_interval(self):
        self.assertIs(self.verbose(), False)
        self.assertIs(self.verbose(), False)
        self.assertIs(self.verbose(), True)
        self.assertEqual(self.Utils.recentMemberPostings,
                         {'member@example.com': [1010.0] * 3})
        # Posts older than the interval are forgotten.
        self.now[0] = 1011.0
        self.assertIs(self.verbose(), False)
        self.assertEqual(self.Utils.recentMemberPostings,
                         {'member@example.com': [1021.0]})

    def test_non_members_are_counted_but_not_verbose(self):
        for i in range(4):
            self.assertIs(self.verbose('other@example.com'), False)
        self.assertEqual(
            len(self.Utils.recentMemberPostings['other@example.com']), 4)

    def test_periodic_clean_up(self):
        self.patch(self.mm_cfg, 'VERBOSE_CLEAN_LIMIT', 3)
        self.verbose('a@example.com')
        self.verbose('b@example.com')
        self.now[0] = 2000.0
        self.verbose()
        self.assertEqual(self.Utils.recentMemberPostings,
                         {'member@example.com': [2010.0]})
        self.assertEqual(self.Utils.clean_count, 0)



class CaptchaTest(UtilsCase):
    CAPTCHAS = {
        'en': [('What is 2+2?', '4|four'), ('Colour of <snow>?', 'white')],
        'de': [('Was ist 2+2?', 'vier|4')],
    }

    def setUp(self):
        UtilsCase.setUp(self)
        self.mlist = self.make_list('t')

    def test_display(self):
        self.patch(self.Utils.random, 'randrange', lambda n: n - 1)
        question, box, idx = self.Utils.captcha_display(
            self.mlist, 'en', self.CAPTCHAS)
        self.assertEqual(question, 'Colour of &lt;snow&gt;?')
        self.assertEqual(idx, 'en-1')
        self.assertIn('name="captcha_answer"', box)
        self.assertIn('size="30"', box)

    def test_display_falls_back_to_english(self):
        self.patch(self.Utils.random, 'randrange', lambda n: 0)
        question, box, idx = self.Utils.captcha_display(
            self.mlist, 'fr', self.CAPTCHAS)
        self.assertEqual((question, idx), ('What is 2+2?', 'en-0'))
        question, box, idx = self.Utils.captcha_display(
            self.mlist, 'de', self.CAPTCHAS)
        self.assertEqual((question, idx), ('Was ist 2+2?', 'de-0'))

    def test_verify(self):
        verify = self.Utils.captcha_verify
        self.assertTrue(verify('en-0', '4', self.CAPTCHAS))
        self.assertTrue(verify('en-0', 'four', self.CAPTCHAS))
        self.assertTrue(verify('de-0', 'vier', self.CAPTCHAS))
        self.assertTrue(verify('en-1', 'white', self.CAPTCHAS))
        self.assertFalse(verify('en-1', 'whitesnow', self.CAPTCHAS))
        self.assertFalse(verify('en-0', '5', self.CAPTCHAS))
        # The answer has to match from its start.
        self.assertFalse(verify('en-0', ' 4', self.CAPTCHAS))

    def test_verify_bad_index(self):
        verify = self.Utils.captcha_verify
        for idx in ('', 'en', 'en-x', 'en-0-1', 'fr-0', 'en-2', 'en--1'):
            self.assertIs(verify(idx, '4', self.CAPTCHAS), False, idx)


if __name__ == '__main__':
    unittest.main()
