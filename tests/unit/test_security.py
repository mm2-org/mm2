# -*- coding: utf-8 -*-
"""Mailman.SecurityManager in process: the cookie format, the checks of a
cookie that comes back, and the parts of Authenticate() and
AuthContextInfo() that the web pages do not reach.

A cookie is the hex of marshal.dumps((issued, mac)), where mac is the
SHA-1 hex digest of the context's secret followed by repr(issued).  The
format is pinned with a cookie made by Python 2, so that a port keeps
accepting the cookies browsers hold, or decides not to on purpose.
CheckCookie() reads HTTP_COOKIE and prints the refreshed Set-Cookie
header on stdout, as the CGIs expect; the tests capture it.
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
        mac = self.sha(secret + repr(issued))
        return binascii.hexlify(marshal.dumps((issued, mac)))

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
            value = binascii.hexlify(marshal.dumps((issued, 'x')))
            self.assertFalse(self.check(value), issued)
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
        self.mlist.password = self.md5_new('oldpw').digest()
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

    def test_crypt_password_is_upgraded(self):
        import crypt
        self.mlist.password = crypt.crypt('oldpw', 'ab')
        admin = self.mm_cfg.AuthListAdmin
        self.assertEqual(self.mlist.Authenticate([admin], 'oldpw'), admin)
        self.assertEqual(self.mlist.password, self.sha('oldpw'))


if __name__ == '__main__':
    unittest.main()
