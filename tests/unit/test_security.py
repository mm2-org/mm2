# -*- coding: utf-8 -*-
"""Mailman.SecurityManager in process: the cookie format, the checks of a
cookie that comes back, and the parts of Authenticate() and
AuthContextInfo() that the web pages do not reach.

A cookie is the hex of the marshal data (version 2) of (issued, mac),
where mac is the SHA-1 hex digest of the context's secret followed by
repr(issued), an int and a byte string as Python 2 wrote them.  The
format is pinned with cookies made by Python 2, so that the cookies
browsers hold keep working in both directions.  CheckCookie() reads
HTTP_COOKIE and prints the refreshed Set-Cookie header on stdout, as the
CGIs expect; the tests capture it.  CSRF tokens are made the same way
from (issued, key + ':' + mac).

The literals below were made by Python 2.7 with the SecurityManager and
CSRFcheck modules of Mailman 2.1.39, time.time() returning ISSUED, for
the list u at http://www.example.com/mailman/: MakeCookie() for the
admin password 'secret' and for the member ann@example.com with the
password 'caf\xe9' (Latin-1 bytes); csrf_token() for the admin and for
the member joe@example.com with the password 'joepw'.
"""
from __future__ import print_function

import binascii
import marshal
import os
import sys
import unittest

from unit.base import UnitTestCase

# 2021-03-07 12:34:56 UTC
ISSUED = 1615120496
# hexlify(marshal.dumps((ISSUED, sha1('secret' + repr(ISSUED)).hexdigest())))
# as Python 2.7 writes it: a tuple of an int and a (non-interned) str.
PY2_COOKIE = ('28020000006970c84460732800000037353364346464633438613430346439'
              '623365386433616535353230636131313466316562356638')
PY2_ANN_COOKIE = ('28020000006970c8446073280000006133356365633063633336373638'
                  '3130636237343833623864366634393936616335373361363835')
PY2_ADMIN_TOKEN = ('28020000006970c844607330000000752b61646d696e3a3735336434'
                   '646463343861343034643962336538643361653535323063613131'
                   '3466316562356638')
PY2_JOE_TOKEN = ('28020000006970c844607344000000752b757365722b6a6f652d2d6174'
                 '2d2d6578616d706c652e636f6d3a6236633834386639393838633735'
                 '3731393966353063646130643535333436303431616132343832')
# Known crypt(3) results: traditional DES and MD5-crypt of 'oldpw'.
DES_OLDPW = 'aby5jL/kxH6jI'
MD5_CRYPT_OLDPW = '$1$saltsalt$j86G7R4tbr7yDRazqTuNM0'



def tamper(value):
    # Change one hex digit of the mac at the end of a cookie or token.
    return value[:-1] + ('0' if value[-1] != '0' else '1')



class Capture(object):
    def __init__(self):
        self.parts = []

    def write(self, s):
        self.parts.append(s)

    def flush(self):
        pass

    def text(self):
        return ''.join(self.parts)



class SecurityTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Errors, MailList, Utils, mm_cfg
        from Mailman.Logging.Syslog import syslog
        from Mailman.Utils import md5_new, sha_new
        self.Errors = Errors
        self.MailList = MailList
        self.Utils = Utils
        self.mm_cfg = mm_cfg
        self.md5_new = md5_new
        self.sha_new = sha_new
        syslog.close()
        self.addCleanup(syslog.close)
        self.mlist = self.make_list('u', password='adminpw')
        self.patch(self.mlist, 'web_page_url',
                   'http://www.example.com/mailman/')
        self.out = Capture()
        self.patch(sys, 'stdout', self.out)

    def sha(self, s):
        return self.sha_new(s).hexdigest()

    def cookie_value(self, secret, issued):
        # What Python 2 makes: the mac is a byte string, in marshal
        # version 2.
        mac = self.sha(secret + repr(issued)).encode('ascii')
        return binascii.hexlify(
            marshal.dumps((issued, mac), 2)).decode('ascii')

    def send_cookie(self, *pairs):
        self.setenv('HTTP_COOKIE', '; '.join('%s=%s' % p for p in pairs))

    def freeze(self, when):
        from Mailman import SecurityManager
        self.patch(SecurityManager.time, 'time', lambda: when)



class CookieFormatTest(SecurityTestCase):
    def test_make_cookie_matches_the_python2_format(self):
        self.mlist.password = 'secret'
        self.freeze(ISSUED)
        c = self.mlist.MakeCookie(self.mm_cfg.AuthListAdmin)
        self.assertEqual(
            str(c), 'Set-Cookie: u+admin=%s; Path=/mailman/; Version=1'
            % PY2_COOKIE)

    def test_python2_cookie_is_accepted(self):
        self.mlist.password = 'secret'
        self.freeze(ISSUED + 10)
        self.send_cookie(('u+admin', PY2_COOKIE))
        self.assertTrue(self.mlist.CheckCookie(self.mm_cfg.AuthListAdmin))
        # and refreshed: a new cookie with the current time is printed
        self.assertEqual(
            self.out.text(),
            'Set-Cookie: u+admin=%s; Path=/mailman/; Version=1\n'
            % self.cookie_value('secret', ISSUED + 10))

    def test_https_url_makes_a_secure_cookie(self):
        self.mlist.web_page_url = 'https://www.example.com/lists/'
        self.mlist.password = 'secret'
        self.freeze(ISSUED)
        c = self.mlist.MakeCookie(self.mm_cfg.AuthListAdmin)
        self.assertEqual(
            str(c), 'Set-Cookie: u+admin=%s; Path=/lists/; secure; Version=1'
            % PY2_COOKIE)

    def test_zap_cookie(self):
        c = self.mlist.ZapCookie(self.mm_cfg.AuthListAdmin)
        self.assertEqual(
            str(c), 'Set-Cookie: u+admin=; Max-Age=0; Path=/mailman/; '
            'Version=1')

    def test_cookie_keys_of_the_contexts(self):
        self.mlist.mod_password = self.sha('modpw')
        self.mlist.post_password = self.sha('postpw')
        self.mlist.addNewMember('Joe@Example.com', password='joepw')
        info = self.mlist.AuthContextInfo
        self.assertEqual(info(self.mm_cfg.AuthListModerator)[0],
                         'u+moderator')
        self.assertEqual(info(self.mm_cfg.AuthListPoster)[0], 'u+poster')
        # the member's address is obscured (@ becomes --at--) and quoted
        self.assertEqual(info(self.mm_cfg.AuthUser, 'Joe@Example.com'),
                         ('u+user+Joe--at--Example.com', 'joepw'))

    def test_no_cookie_without_a_secret(self):
        # no moderator password: no cookie can be made
        self.assertIsNone(self.mlist.mod_password)
        self.assertRaises(ValueError, self.mlist.MakeCookie,
                          self.mm_cfg.AuthListModerator)
        # an unknown context has neither key nor secret
        self.assertEqual(self.mlist.AuthContextInfo(99), (None, None))
        self.assertRaises(ValueError, self.mlist.MakeCookie, 99)



class _FakeList(object):
    """Just enough of a list for the cookie methods of SecurityManager."""
    web_page_url = 'http://www.example.com/mailman/'
    password = 'secret'

    def internal_name(self):
        return 'u'

    def getMemberPassword(self, user):
        return 'pw'



class CookieTextTest(UnitTestCase):
    """The cookie keys and Set-Cookie headers, without a real list."""

    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import SecurityManager, mm_cfg
        self.SecurityManager = SecurityManager
        self.mm_cfg = mm_cfg
        self.fake = type('FakeList',
                         (_FakeList, SecurityManager.SecurityManager), {})()

    def test_user_cookie_key_is_quoted_as_by_python2(self):
        # urllib.quote(ObscureEmail('a~b+c@example.com'), safe='') of
        # Python 2: the `~' too is quoted.
        info = self.SecurityManager.SecurityManager.AuthContextInfo
        self.assertEqual(
            info(self.fake, self.mm_cfg.AuthUser, 'a~b+c@example.com'),
            ('u+user+a%7Eb%2Bc--at--example.com', 'pw'))

    # The headers below are what Python 2's Cookie.SimpleCookie wrote for
    # the same cookies.
    def test_zap_cookie_text(self):
        zap = self.fake.ZapCookie
        self.assertEqual(
            str(zap(self.mm_cfg.AuthListAdmin)),
            'Set-Cookie: u+admin=; Max-Age=0; Path=/mailman/; Version=1')
        self.assertEqual(
            str(zap(self.mm_cfg.AuthUser, 'a~b+c@example.com')),
            'Set-Cookie: u+user+a%7Eb%2Bc--at--example.com=; Max-Age=0; '
            'Path=/mailman/; Version=1')

    def test_cookie_text(self):
        c = self.SecurityManager._SimpleCookie()
        c['u+user+a%7Eb%2Bc--at--example.com'] = 'abcdef0123456789'
        c['u+user+a%7Eb%2Bc--at--example.com']['path'] = '/mailman/'
        c['u+user+a%7Eb%2Bc--at--example.com']['version'] = 1
        self.assertEqual(
            str(c), 'Set-Cookie: u+user+a%7Eb%2Bc--at--example.com='
            'abcdef0123456789; Path=/mailman/; Version=1')

    def test_secure_cookie_text(self):
        c = self.SecurityManager._SimpleCookie()
        c['u+admin'] = PY2_COOKIE
        c['u+admin']['path'] = '/lists/'
        c['u+admin']['secure'] = True
        c['u+admin']['version'] = 1
        self.assertEqual(
            str(c), 'Set-Cookie: u+admin=%s; Path=/lists/; secure; Version=1'
            % PY2_COOKIE)



class SiteAdminCookieTest(SecurityTestCase):
    def setUp(self):
        SecurityTestCase.setUp(self)
        self.Utils.set_global_password('sitepw')

    def test_site_admin_is_the_list_admin_by_default(self):
        self.assertFalse(self.mm_cfg.ALLOW_SITE_ADMIN_COOKIES)
        self.assertEqual(
            self.mlist.AuthContextInfo(self.mm_cfg.AuthSiteAdmin),
            ('u+admin', self.mlist.password))

    def test_site_cookie_with_allow_site_admin_cookies(self):
        self.patch(self.mm_cfg, 'ALLOW_SITE_ADMIN_COOKIES', 1)
        key, secret = self.mlist.AuthContextInfo(self.mm_cfg.AuthSiteAdmin)
        self.assertEqual(key, 'site')
        self.assertEqual(secret, self.sha('sitepw'))
        self.freeze(ISSUED)
        c = self.mlist.MakeCookie(self.mm_cfg.AuthSiteAdmin)
        self.assertEqual(
            str(c), 'Set-Cookie: site=%s; Path=/mailman/; Version=1'
            % self.cookie_value(self.sha('sitepw'), ISSUED))
        # The site cookie works for every list.  (A list Create() made
        # holds a lock that a second Create() waits for: unlock first.)
        self.mlist.Unlock()
        other = self.make_list('other', password='otherpw')
        self.patch(other, 'web_page_url', 'http://www.example.com/mailman/')
        self.send_cookie(('site', self.cookie_value(self.sha('sitepw'),
                                                    ISSUED)))
        self.assertTrue(other.CheckCookie(self.mm_cfg.AuthSiteAdmin))
        self.assertFalse(other.CheckCookie(self.mm_cfg.AuthListAdmin))

    def test_no_site_cookie_without_a_site_password(self):
        self.patch(self.mm_cfg, 'ALLOW_SITE_ADMIN_COOKIES', 1)
        from Mailman import mm_cfg
        os.unlink(mm_cfg.SITE_PW_FILE)
        self.assertEqual(
            self.mlist.AuthContextInfo(self.mm_cfg.AuthSiteAdmin),
            ('u+admin', self.mlist.password))



class CheckCookieTest(SecurityTestCase):
    def setUp(self):
        SecurityTestCase.setUp(self)
        self.mlist.password = 'secret'
        self.freeze(ISSUED + 100)
        self.admin = self.mm_cfg.AuthListAdmin

    def check(self, value, key='u+admin'):
        self.send_cookie((key, value))
        return self.mlist.CheckCookie(self.admin)

    def test_no_cookie_header(self):
        self.setenv('HTTP_COOKIE', '')
        self.assertFalse(self.mlist.CheckCookie(self.admin))

    def test_cookie_of_another_key(self):
        self.assertFalse(self.check(PY2_COOKIE, key='other+admin'))
        self.assertFalse(self.check(PY2_COOKIE, key='u+moderator'))

    def test_garbage_is_refused(self):
        for value in (
                # odd length: TypeError
                'abc',
                # not hex: TypeError
                'zz',
                # nothing: EOFError
                '',
                # truncated: EOFError
                PY2_COOKIE[:40],
                # unknown marshal type code
                '41424344',
                binascii.hexlify(marshal.dumps(5)),
                binascii.hexlify(marshal.dumps((1, 2, 3))),
                binascii.hexlify(marshal.dumps({}))):
            self.assertFalse(self.check(value), value)
        self.assertEqual(self.out.text(), '')

    def test_wrong_types_inside_are_refused(self):
        # Python 2 orders numbers before every other type, so a time that
        # is not a number is "in the future".
        for issued in ('abc', [1], None):
            value = binascii.hexlify(marshal.dumps((issued, b'x'), 2))
            self.assertFalse(self.check(value.decode('ascii')), issued)
        # a float timestamp works when the mac was made with its repr
        self.assertTrue(self.check(
            self.cookie_value('secret', float(ISSUED))))

    def test_issued_in_the_future(self):
        self.assertFalse(self.check(self.cookie_value('secret',
                                                      ISSUED + 101)))
        self.assertTrue(self.check(self.cookie_value('secret', ISSUED + 100)))

    def test_lifetime(self):
        self.patch(self.mm_cfg, 'AUTHENTICATION_COOKIE_LIFETIME', 50)
        self.assertFalse(self.check(self.cookie_value('secret', ISSUED + 49)))
        self.assertTrue(self.check(self.cookie_value('secret', ISSUED + 50)))
        # no lifetime (the default, 0): a cookie never expires
        self.patch(self.mm_cfg, 'AUTHENTICATION_COOKIE_LIFETIME', 0)
        self.assertTrue(self.check(self.cookie_value('secret', 0)))

    def test_wrong_mac(self):
        self.assertFalse(self.check(self.cookie_value('other', ISSUED)))
        # a password change logs every cookie out
        value = self.cookie_value('secret', ISSUED)
        self.assertTrue(self.check(value))
        self.mlist.password = 'changed'
        self.assertFalse(self.check(value))

    def test_cookie_header_is_parsed_liberally(self):
        # parsecookie: pairs split on ';' and on lines, parts without '='
        # are skipped, the last of two equal keys wins, and values may
        # contain '='.
        value = self.cookie_value('secret', ISSUED)
        self.setenv('HTTP_COOKIE', 'junk; u+admin=bad\nflag;u+admin=%s; '
                    'x=a=b' % value)
        self.assertTrue(self.mlist.CheckCookie(self.admin))
        from Mailman.SecurityManager import parsecookie
        self.assertEqual(parsecookie('a=1; b; c=x=y\r\nd=2'),
                         {'a': '1', 'c': 'x=y', 'd': '2'})

    def test_user_cookie_found_by_its_key(self):
        self.mlist.addNewMember('joe@example.com', password='joepw')
        self.mlist.addNewMember('ann@example.com', password='annpw')
        user = self.mm_cfg.AuthUser
        self.send_cookie(('u+user+nobody--at--example.com', 'x'),
                         ('u+user+ann--at--example.com',
                          self.cookie_value('wrong', ISSUED)),
                         ('u+user+joe--at--example.com',
                          self.cookie_value('joepw', ISSUED)))
        # without a user: any matching member cookie will do; a cookie for
        # a non-member is skipped
        self.assertTrue(self.mlist.CheckCookie(user))
        self.assertIn('u+user+joe--at--example.com=', self.out.text())
        # with a user: only that member's cookie counts
        self.assertTrue(self.mlist.CheckCookie(user, 'joe@example.com'))
        self.assertFalse(self.mlist.CheckCookie(user, 'ann@example.com'))
        self.assertFalse(self.mlist.CheckCookie(user, 'nobody@example.com'))

    def test_web_authenticate_prefers_the_cookie(self):
        self.send_cookie(('u+admin', self.cookie_value('secret', ISSUED)))
        self.assertTrue(self.mlist.WebAuthenticate([self.admin], ''))
        self.setenv('HTTP_COOKIE', '')
        self.assertFalse(self.mlist.WebAuthenticate([self.admin], 'nope'))
        self.assertEqual(self.out.text().count('Set-Cookie'), 1)



class AuthenticateTest(SecurityTestCase):
    def test_poster_password(self):
        self.mlist.post_password = self.sha('postpw')
        poster = self.mm_cfg.AuthListPoster
        self.assertEqual(self.mlist.Authenticate([poster], 'postpw'), poster)
        self.assertEqual(self.mlist.Authenticate([poster], 'adminpw'),
                         self.mm_cfg.UnAuthorized)
        self.mlist.post_password = None
        self.assertEqual(self.mlist.Authenticate([poster], 'postpw'),
                         self.mm_cfg.UnAuthorized)

    def test_list_without_admin_password(self):
        self.mlist.password = None
        admin = self.mm_cfg.AuthListAdmin
        self.assertEqual(self.mlist.Authenticate([admin], 'adminpw'),
                         self.mm_cfg.UnAuthorized)

    def test_null_byte_in_the_response(self):
        # crypt() refuses a string with a null byte (TypeError); the
        # response is simply not accepted.
        admin = self.mm_cfg.AuthListAdmin
        self.assertEqual(self.mlist.Authenticate([admin], 'admin\0pw'),
                         self.mm_cfg.UnAuthorized)

    def test_md5_password_of_an_unlocked_list_is_upgraded_and_saved(self):
        # Python 2 stored the MD5 digest as a byte string: it is read as
        # text with surrogate escapes.
        self.mlist.password = self.md5_new('oldpw').digest().decode(
            'ascii', 'surrogateescape')
        self.mlist.Save()
        self.mlist.Unlock()
        mlist = self.MailList.MailList('u', lock=0)
        admin = self.mm_cfg.AuthListAdmin
        self.assertEqual(mlist.Authenticate([admin], 'oldpw'), admin)
        self.assertFalse(mlist.Locked())
        # the SHA-1 hex digest replaced the MD5 one, on disk too
        again = self.MailList.MailList('u', lock=0)
        self.assertEqual(again.password, self.sha('oldpw'))
        self.assertEqual(again.Authenticate([admin], 'oldpw'), admin)

    def test_md5_password_typed_in_latin1_is_upgraded(self):
        # The MD5 digest of the Latin-1 bytes becomes the SHA-1 digest
        # of the same bytes.
        self.mlist.password = self.md5_new(b'caf\xe9').digest().decode(
            'ascii', 'surrogateescape')
        admin = self.mm_cfg.AuthListAdmin
        self.assertEqual(self.mlist.Authenticate([admin], 'caf\xe9',
                                                 charset='iso-8859-1'),
                         admin)
        self.assertEqual(self.mlist.password, self.sha(b'caf\xe9'))

    def test_crypt_password_is_upgraded(self):
        if not des_crypt_available():
            self.skipTest('no crypt(3) with DES on this system')
        self.mlist.password = DES_OLDPW
        admin = self.mm_cfg.AuthListAdmin
        self.assertEqual(self.mlist.Authenticate([admin], 'wrong'),
                         self.mm_cfg.UnAuthorized)
        self.assertEqual(self.mlist.password, DES_OLDPW)
        self.assertEqual(self.mlist.Authenticate([admin], 'oldpw'), admin)
        self.assertEqual(self.mlist.password, self.sha('oldpw'))

    def test_crypt_password_without_crypt(self):
        # Without crypt(3) an old crypt() password does not match, as
        # when Python had no crypt module.
        from Mailman import SecurityManager
        self.patch(SecurityManager, '_libcrypt', None)
        self.assertIsNone(SecurityManager._crypt('oldpw', 'ab'))
        self.mlist.password = DES_OLDPW
        admin = self.mm_cfg.AuthListAdmin
        self.assertEqual(self.mlist.Authenticate([admin], 'oldpw'),
                         self.mm_cfg.UnAuthorized)
        self.assertEqual(self.mlist.password, DES_OLDPW)



def des_crypt_available():
    """Whether the system has a crypt(3) that does traditional DES."""
    from Mailman import SecurityManager
    result = SecurityManager._crypt('x', 'ab')
    return result is not None and not result.startswith('*')



class CryptTest(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        if not des_crypt_available():
            self.skipTest('no crypt(3) with DES on this system')
        from Mailman import SecurityManager
        self.crypt = SecurityManager._crypt

    def test_des(self):
        self.assertEqual(self.crypt('oldpw', 'ab'), DES_OLDPW)
        self.assertEqual(self.crypt('oldpw', DES_OLDPW), DES_OLDPW)

    def test_md5_crypt(self):
        self.assertEqual(self.crypt('oldpw', '$1$saltsalt$'),
                         MD5_CRYPT_OLDPW)
        self.assertEqual(self.crypt('oldpw', MD5_CRYPT_OLDPW),
                         MD5_CRYPT_OLDPW)

    def test_null_byte(self):
        # Python 2's crypt module refused a null byte (TypeError).
        self.assertIsNone(self.crypt('old\0pw', 'ab'))
        self.assertIsNone(self.crypt('oldpw', 'a\0'))



class TypedPasswordTest(SecurityTestCase):
    """Authenticate() compares a typed password over the bytes Python 2
    had: those in the charset of the page it was typed on; without a
    charset, the UTF-8 bytes first and those of the charset of the
    list's language next; and those of the charset that Mailman 2.1 gave
    the list's language."""

    def setUp(self):
        SecurityTestCase.setUp(self)
        self.admin = self.mm_cfg.AuthListAdmin
        self.moderator = self.mm_cfg.AuthListModerator
        self.member = self.mm_cfg.AuthUser
        self.no = self.mm_cfg.UnAuthorized
        self.mlist.addNewMember('ann@example.com', password='annpw')

    def auth(self, contexts, response, user=None, **kws):
        return self.mlist.Authenticate(contexts, response, user, **kws)

    def test_ascii(self):
        self.mlist.password = self.sha('adminpw')
        self.mlist.mod_password = self.sha('modpw')
        self.assertEqual(self.auth([self.admin], 'adminpw'), self.admin)
        self.assertEqual(self.auth([self.moderator], 'modpw'),
                         self.moderator)
        self.assertEqual(self.auth([self.moderator], 'adminpw'), self.no)
        self.assertEqual(self.auth([self.member], 'annpw',
                                   'ann@example.com'), self.member)
        self.assertEqual(self.auth([self.member], 'annpw',
                                   'joe@example.com'), self.no)

    def test_latin1_page(self):
        # Python 2 hashed and stored the bytes of a Latin-1 page.
        self.mlist.password = self.sha(b'caf\xe9')
        self.mlist.mod_password = self.sha(b'm\xf6d')
        self.mlist.setMemberPassword('ann@example.com', 'caf\udce9')
        latin1 = 'iso-8859-1'
        self.assertEqual(self.auth([self.admin], 'caf\xe9', charset=latin1),
                         self.admin)
        self.assertEqual(self.auth([self.moderator], 'm\xf6d',
                                   charset=latin1), self.moderator)
        self.assertEqual(self.auth([self.member], 'caf\xe9',
                                   'ann@example.com', charset=latin1),
                         self.member)
        # The same text from a UTF-8 page is other bytes.
        for ac in (self.admin, self.moderator):
            self.assertEqual(self.auth([ac], 'caf\xe9', charset='utf-8'),
                             self.no)
        self.assertEqual(self.auth([self.member], 'caf\xe9',
                                   'ann@example.com', charset='utf-8'),
                         self.no)

    def test_charset_of_the_list_by_default(self):
        self.mlist.password = self.sha(b'caf\xe9')
        # English: us-ascii.  A browser sends b'caf\xe9' from such a
        # page (as windows-1252); decoded as us-ascii with
        # surrogateescape that is 'caf\udce9', which matches.
        self.assertEqual(self.auth([self.admin], 'caf\udce9'), self.admin)
        # A real e-acute cannot be us-ascii: it can only come from
        # elsewhere, and is compared as a character reference.
        self.assertEqual(self.auth([self.admin], 'caf\xe9'), self.no)
        self.mlist.password = self.sha(b'caf&#233;')
        self.assertEqual(self.auth([self.admin], 'caf\xe9'), self.admin)
        self.mlist.password = self.sha(b'caf\xe9')
        self.patch(self.mlist, 'preferred_language', 'fr')
        self.assertEqual(self.auth([self.admin], 'caf\xe9'), self.admin)

    def test_utf8_page(self):
        self.mlist.password = self.sha('caf\xe9'.encode('utf-8'))
        self.mlist.setMemberPassword('ann@example.com',
                                     'caf\udcc3\udca9')
        for charset in (None, 'utf-8'):
            self.assertEqual(self.auth([self.admin], 'caf\xe9',
                                       charset=charset), self.admin)
            self.assertEqual(self.auth([self.member], 'caf\xe9',
                                       'ann@example.com', charset=charset),
                             self.member)
        # Typed on a Latin-1 page, the same text was other bytes, which
        # Python 2 refused.
        self.assertEqual(self.auth([self.admin], 'caf\xe9',
                                   charset='iso-8859-1'), self.no)
        self.assertEqual(self.auth([self.member], 'caf\xe9',
                                   'ann@example.com', charset='iso-8859-1'),
                         self.no)

    def test_password_typed_on_a_page_of_mailman_2_1(self):
        # Mailman 2.1 sent the pages of a French list in ISO-8859-1 and
        # stored the bytes typed there; mm2 sends them in UTF-8, and the
        # same text still matches.
        self.patch(self.mlist, 'preferred_language', 'fr')
        self.mlist.password = self.sha(b'caf\xe9')
        self.mlist.mod_password = self.sha('caf\xe9 \u20ac'.encode(
            'iso-8859-1', 'xmlcharrefreplace'))
        self.mlist.setMemberPassword('ann@example.com', 'caf\udce9')
        self.assertEqual(self.auth([self.admin], 'caf\xe9', charset='utf-8'),
                         self.admin)
        self.assertEqual(self.auth([self.moderator], 'caf\xe9 \u20ac',
                                   charset='utf-8'), self.moderator)
        self.assertEqual(self.auth([self.member], 'caf\xe9',
                                   'ann@example.com', charset='utf-8'),
                         self.member)
        self.assertEqual(self.auth([self.admin], 'cafe', charset='utf-8'),
                         self.no)
        # Russian was KOI8-R before 2.1.19, which made it UTF-8.
        self.patch(self.mlist, 'preferred_language', 'ru')
        typed = u'\u043f\u0430\u0440\u043e\u043b\u044c'
        self.mlist.password = self.sha(typed.encode('koi8-r'))
        self.assertEqual(self.auth([self.admin], typed, charset='utf-8'),
                         self.admin)
        self.mlist.password = self.sha(typed.encode('utf-8'))
        self.assertEqual(self.auth([self.admin], typed, charset='utf-8'),
                         self.admin)

    def test_existing_8bit_member_password(self):
        # A KOI8-R password stored by Python 2 is read back as surrogate
        # escapes and matches what is typed on a KOI8-R page.
        typed = '\u043f\u0430\u0440\u043e\u043b\u044c'
        stored = typed.encode('koi8-r').decode('ascii', 'surrogateescape')
        self.mlist.setMemberPassword('ann@example.com', stored)
        self.mlist.Save()
        mlist = self.reopen_list(self.mlist)
        self.assertEqual(mlist.getMemberPassword('ann@example.com'), stored)
        self.assertEqual(mlist.Authenticate([self.member], typed,
                                            'ann@example.com',
                                            charset='koi8-r'),
                         self.member)
        self.assertEqual(mlist.Authenticate([self.member], typed,
                                            'ann@example.com',
                                            charset='utf-8'),
                         self.no)

    def test_site_password(self):
        self.Utils.set_global_password(b'caf\xe9')
        site = self.mm_cfg.AuthSiteAdmin
        self.assertEqual(self.auth([site], 'caf\xe9', charset='iso-8859-1'),
                         site)
        self.assertEqual(self.auth([site], 'caf\xe9', charset='utf-8'),
                         self.no)

    def test_web_authenticate_passes_the_charset(self):
        self.mlist.password = self.sha(b'caf\xe9')
        self.setenv('HTTP_COOKIE', '')
        self.assertFalse(self.mlist.WebAuthenticate([self.admin], 'caf\xe9'))
        self.assertTrue(self.mlist.WebAuthenticate([self.admin], 'caf\xe9',
                                                   charset='iso-8859-1'))



class StoredPasswordTest(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman.Utils import stored_password
        self.stored = stored_password

    def test_stored_form(self):
        self.assertEqual(self.stored('pw', 'us-ascii'), 'pw')
        self.assertEqual(self.stored('caf\xe9', 'iso-8859-1'), 'caf\udce9')
        self.assertEqual(self.stored('caf\xe9', 'utf-8'),
                         'caf\udcc3\udca9')
        # Text decoded with the codec and surrogateescape gives back
        # exactly the bytes received: browsers send windows-1252 for
        # us-ascii and iso-8859-1 pages, so b'caf\xe9' arrives from an
        # English page and b'\x80' (the euro sign) from a Latin-1 one.
        for data, charset in ((b'caf\xe9', 'us-ascii'),
                              (b'\x80', 'iso-8859-1'),
                              (b'caf\xc3\xa9 \xff', 'utf-8'),
                              (b'a\xe9\xe9', 'iso-8859-1')):
            text = data.decode(charset, 'surrogateescape')
            self.assertEqual(self.stored(text, charset),
                             data.decode('ascii', 'surrogateescape'))
        self.assertEqual(self.stored('caf\udce9', 'us-ascii'), 'caf\udce9')
        self.assertEqual(self.stored('\x80', 'iso-8859-1'), '\udc80')
        # Characters the codec cannot encode only come from elsewhere:
        # they become character references.
        self.assertEqual(self.stored('caf\xe9\u20ac', 'iso-8859-1'),
                         'caf\udce9&#8364;')
        self.assertEqual(self.stored('caf\xe9', 'us-ascii'), 'caf&#233;')
        # Surrogate escapes stand for the bytes they hold
        self.assertEqual(self.stored('a\udce9\xe9', 'iso-8859-1'),
                         'a\udce9\udce9')

    def test_stored_form_is_ascii_rule_text(self):
        from Mailman.Utils import sha_new
        s = self.stored('caf\xe9', 'iso-8859-1')
        self.assertEqual(s.encode('ascii', 'surrogateescape'), b'caf\xe9')
        self.assertEqual(sha_new(s).hexdigest(),
                         sha_new(b'caf\xe9').hexdigest())



class Python2ValuesTest(SecurityTestCase):
    """Cookies and CSRF tokens are the bytes Python 2 makes, and those
    Python 2 made are accepted."""

    def setUp(self):
        SecurityTestCase.setUp(self)
        from Mailman import CSRFcheck
        self.CSRFcheck = CSRFcheck
        self.mlist.password = 'secret'
        self.mlist.addNewMember('joe@example.com', password='joepw')
        self.mlist.addNewMember('ann@example.com', password='caf\udce9')

    def freeze_csrf(self, when):
        self.patch(self.CSRFcheck.time, 'time', lambda: when)

    def test_member_cookie_with_8bit_password(self):
        self.freeze(ISSUED)
        c = self.mlist.MakeCookie(self.mm_cfg.AuthUser, 'ann@example.com')
        self.assertEqual(c['u+user+ann--at--example.com'].value,
                         PY2_ANN_COOKIE)
        self.freeze(ISSUED + 10)
        self.send_cookie(('u+user+ann--at--example.com', PY2_ANN_COOKIE))
        self.assertTrue(self.mlist.CheckCookie(self.mm_cfg.AuthUser,
                                               'ann@example.com'))

    def test_tampered_cookie_is_refused(self):
        self.freeze(ISSUED + 10)
        admin = self.mm_cfg.AuthListAdmin
        for value in (tamper(PY2_COOKIE), PY2_COOKIE + '00',
                      PY2_COOKIE[:-2]):
            self.send_cookie(('u+admin', value))
            self.assertFalse(self.mlist.CheckCookie(admin), value)
        self.assertEqual(self.out.text(), '')

    def test_csrf_tokens_are_python2s(self):
        self.freeze_csrf(ISSUED)
        token = self.CSRFcheck.csrf_token
        self.assertEqual(token(self.mlist, [self.mm_cfg.AuthListAdmin]),
                         PY2_ADMIN_TOKEN)
        self.assertEqual(token(self.mlist, [self.mm_cfg.AuthUser],
                               'joe@example.com'), PY2_JOE_TOKEN)
        self.assertEqual(token(self.mlist, [self.mm_cfg.AuthUser],
                               'joe--at--example.com'), PY2_JOE_TOKEN)

    def test_python2_csrf_tokens_are_accepted(self):
        self.freeze_csrf(ISSUED + 10)
        check = self.CSRFcheck.csrf_check
        self.assertTrue(check(self.mlist, PY2_ADMIN_TOKEN))
        self.assertTrue(check(self.mlist, PY2_ADMIN_TOKEN, 'admin'))
        self.assertTrue(check(self.mlist, PY2_JOE_TOKEN))
        self.assertTrue(check(self.mlist, PY2_JOE_TOKEN, 'Joe@Example.COM'))
        # a member token is not good for the admin pages, nor for
        # another member
        self.assertFalse(check(self.mlist, PY2_JOE_TOKEN, 'admin'))
        self.assertFalse(check(self.mlist, PY2_JOE_TOKEN, 'ann@example.com'))
        # too old
        self.freeze_csrf(ISSUED + self.mm_cfg.FORM_LIFETIME + 1)
        self.assertFalse(check(self.mlist, PY2_ADMIN_TOKEN))

    def test_tampered_csrf_token_is_refused(self):
        self.freeze_csrf(ISSUED + 10)
        check = self.CSRFcheck.csrf_check
        for token in (tamper(PY2_ADMIN_TOKEN), PY2_ADMIN_TOKEN + '00',
                      PY2_ADMIN_TOKEN[:-2], 'zz', '', None,
                      PY2_COOKIE):
            self.assertFalse(check(self.mlist, token), token)

    def test_csrf_user_is_lowercased_as_ascii(self):
        # The Kelvin sign is not the letter k: str.lower() would make it
        # one.
        self.mlist.addNewMember('kim@example.com', password='kimpw')
        self.freeze_csrf(ISSUED)
        token = self.CSRFcheck.csrf_token(
            self.mlist, [self.mm_cfg.AuthUser], 'kim@example.com')
        self.freeze_csrf(ISSUED + 10)
        check = self.CSRFcheck.csrf_check
        self.assertTrue(check(self.mlist, token, 'KIM@example.com'))
        self.assertFalse(check(self.mlist, token, '\u212aim@example.com'))

if __name__ == '__main__':
    unittest.main()
