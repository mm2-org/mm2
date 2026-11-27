# Copyright (C) 1998-2018 by the Free Software Foundation, Inc.
# Copyright (C) 2026 The mm2 developers.
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301,
# USA.


"""Handle passwords and sanitize approved messages."""

from __future__ import print_function
from __future__ import annotations

# There are current 5 roles defined in Mailman, as codified in Defaults.py:
# user, list-creator, list-moderator, list-admin, site-admin.
#
# Here's how we do cookie based authentication.
#
# Each role (see above) has an associated password, which is currently the
# only way to authenticate a role (in the future, we'll authenticate a
# user and assign users to roles).
#
# Each cookie has the following ingredients: the authorization context's
# secret (i.e. the password, and a timestamp.  We generate an SHA1 hex
# digest of these ingredients, which we call the `mac'.  We then marshal
# up a tuple of the timestamp and the mac, hexlify that and return that as
# a cookie keyed off the authcontext.  Note that authenticating the user
# also requires the user's email address to be included in the cookie.
#
# The verification process is done in CheckCookie() below.  It extracts
# the cookie, unhexlifies and unmarshals the tuple, extracting the
# timestamp.  Using this, and the shared secret, the mac is calculated,
# and it must match the mac passed in the cookie.  If so, they're golden,
# otherwise, access is denied.
#
# It is still possible for an adversary to attempt to brute force crack
# the password if they obtain the cookie, since they can extract the
# timestamp and create macs based on password guesses.  They never get a
# cleartext version of the password though, so security rests on the
# difficulty and expense of retrying the cgi dialog for each attempt.  It
# also relies on the security of SHA1.

import os
import re
import time
import ctypes
import ctypes.util
import http.cookies
import binascii
import marshal
import urllib.parse
from urllib.parse import urlparse
from collections.abc import Container, Iterable
from typing import TYPE_CHECKING, Any

from Mailman import mm_cfg
from Mailman import Utils
from Mailman import Errors
from Mailman import Storage
from Mailman.Logging.Syslog import syslog
from Mailman.Utils import md5_new, sha_new

if TYPE_CHECKING:
    # The mixin reaches MailList attributes; see MailList.py.
    _MailListMixin = Any
else:
    _MailListMixin = object



# crypt(3), for list passwords Mailman 2.0 stored crypt()ed (the crypt
# module is gone): False until first needed, None when there is none.
_libcrypt: Any = False



def _load_libcrypt() -> Any:
    # libcrypt, or else the C library itself (musl has crypt() there).
    name = ctypes.util.find_library('crypt')
    try:
        func = ctypes.CDLL(name).crypt
    except (OSError, AttributeError):
        return None
    func.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
    func.restype = ctypes.c_char_p
    return func



def _crypt(word: str, salt: str) -> str | None:
    """Return crypt(3) of word with salt, as Python 2's crypt.crypt()
    did, or None if there is no crypt(3) or it fails.
    """
    global _libcrypt
    if _libcrypt is False:
        _libcrypt = _load_libcrypt()
    if _libcrypt is None:
        return None
    try:
        word = word.encode(  # type: ignore[assignment]
            'utf-8', 'surrogateescape')
        salt = salt.encode(  # type: ignore[assignment]
            'utf-8', 'surrogateescape')
    except UnicodeEncodeError:
        return None
    if b'\0' in word or b'\0' in salt:  # type: ignore[operator]
        return None
    result = _libcrypt(word, salt)
    if result is None:
        return None
    return result.decode('ascii', 'surrogateescape')



def make_cookie_value(issued: int, mac: str) -> str:
    """Return the value of an authentication cookie or CSRF token, the
    hex of the marshal data of (issued, mac) exactly as Python 2 made it.
    """
    # Version 2 with the mac as bytes is what Python 2's marshal wrote.
    return binascii.hexlify(marshal.dumps(
        (issued, mac.encode('ascii', 'surrogateescape')), 2)).decode('ascii')



def read_cookie_value(value: str) -> tuple[float, str] | None:
    """Return (issued, mac) from a value make_cookie_value() or Python 2
    made, or None.  Unlike Python 2, trailing data is refused.
    """
    try:
        issued, mac = Storage.loads_marshal(binascii.unhexlify(value))
    except (Storage.CorruptDataError, ValueError, TypeError):
        return None
    if isinstance(mac, bytes):
        mac = mac.decode('ascii', 'surrogateescape')
    # Python 2 ordered every other type after the numbers: a time that
    # is not a number was in the future (or its arithmetic failed).
    if not isinstance(issued, (int, float)) or not isinstance(mac, str):
        return None
    return issued, mac



class _SimpleCookie(http.cookies.SimpleCookie):
    # Write the Set-Cookie header as Python 2's Cookie module did: an
    # empty value (the one ZapCookie() sets) without quotes, and the
    # secure flag in lower case.  Neither keys nor values that Mailman
    # sets can contain "; ", so only the flag can produce "; Secure".
    def value_encode(self, val: Any) -> tuple[str, str]:
        strval, codedval = http.cookies.SimpleCookie.value_encode(self, val)
        if strval == '':
            codedval = ''
        return strval, codedval

    def output(self, attrs: Container[str] | None = None,
               header: str = 'Set-Cookie:', sep: str = '\r\n') -> str:
        return http.cookies.SimpleCookie.output(
            self, attrs, header, sep).replace('; Secure', '; secure')

    __str__ = output



class SecurityManager(_MailListMixin):
    def InitVars(self) -> None:
        # We used to set self.password here, from a crypted_password argument,
        # but that's been removed when we generalized the mixin architecture.
        # self.password is really a SecurityManager attribute, but it's set in
        # MailList.InitVars().
        self.mod_password: str | None = None
        self.post_password: str | None = None
        # Non configurable
        self.passwords: dict[str, str] = {}

    def AuthContextInfo(
            self, authcontext: int, user: str | None = None
            ) -> tuple[str, str | None] | tuple[None, None]:
        # authcontext may be one of AuthUser, AuthListModerator,
        # AuthListAdmin, AuthSiteAdmin.  Not supported is the AuthCreator
        # context.
        #
        # user is ignored unless authcontext is AuthUser
        #
        # Return the authcontext's secret and cookie key.  If the authcontext
        # doesn't exist, return the tuple (None, None).  If authcontext is
        # AuthUser, but the user isn't a member of this mailing list, a
        # NotAMemberError will be raised.  If the user's secret is None, raise
        # a MMBadUserError.
        key = self.internal_name() + '+'
        if authcontext == mm_cfg.AuthUser:
            if user is None:
                # A bad system error
                raise TypeError('No user supplied for AuthUser context')
            user = Utils.UnobscureEmail(urllib.parse.unquote(
                user, errors='surrogateescape'))
            secret = self.getMemberPassword(user)
            userdata = Utils.quote(Utils.ObscureEmail(user), safe='',
                                   errors='surrogateescape')
            key += 'user+%s' % userdata
        elif authcontext == mm_cfg.AuthListPoster:
            secret = self.post_password
            key += 'poster'
        elif authcontext == mm_cfg.AuthListModerator:
            secret = self.mod_password
            key += 'moderator'
        elif authcontext == mm_cfg.AuthListAdmin:
            secret = self.password
            key += 'admin'
        # BAW: AuthCreator
        elif authcontext == mm_cfg.AuthSiteAdmin:
            sitepass = Utils.get_global_password()
            if mm_cfg.ALLOW_SITE_ADMIN_COOKIES and sitepass:
                secret = sitepass
                key = 'site'
            else:
                # BAW: this should probably hand out a site password based
                # cookie, but that makes me a bit nervous, so just treat site
                # admin as a list admin since there is currently no site
                # admin-only functionality.
                secret = self.password
                key += 'admin'
        else:
            return None, None
        return key, secret

    def _typed_forms(self, response: str, charset: str | None) -> list[str]:
        # The stored forms (see Utils.stored_password()) to compare: in
        # charset, or else in UTF-8 and then in the list's charset; last
        # in the charset of the pages on which Mailman 2.1 got the
        # passwords (see Utils.GetCharSet()), KOI8-R and ISO-8859-2 for
        # Russian and Romanian before 2.1.19.
        lang = self.preferred_language
        if charset is not None:
            charsets = [charset]
        else:
            charsets = ['utf-8', Utils.GetCharSet(lang)]
        charsets.append(Storage.py2_charset(lang, 0)
                        or Utils.language_charset(lang))
        forms: list[str] = []
        for cs in charsets:
            form = Utils.stored_password(response, cs)
            if form not in forms:
                forms.append(form)
        return forms

    def Authenticate(self, authcontexts: Iterable[int], response: str,
                     user: str | None = None,
                     charset: str | None = None) -> int:
        # Given a list of authentication contexts, check to see if the
        # response matches one of the passwords.  authcontexts must be a
        # sequence, and if it contains the context AuthUser, then the user
        # argument must not be None.
        #
        # charset is that of the page the response was typed on (for the
        # command-line tools, the locale's encoding); see _typed_forms().
        #
        # Return the authcontext from the argument sequence that matches the
        # response, or UnAuthorized.
        if not response:
            # Don't authenticate null passwords
            return mm_cfg.UnAuthorized
        forms = self._typed_forms(response, charset)
        for ac in authcontexts:
            if ac == mm_cfg.AuthCreator:
                for form in forms:
                    if Utils.check_global_password(form, siteadmin=0):
                        return mm_cfg.AuthCreator
            elif ac == mm_cfg.AuthSiteAdmin:
                for form in forms:
                    if Utils.check_global_password(form):
                        return mm_cfg.AuthSiteAdmin
            elif ac == mm_cfg.AuthListAdmin:
                def cryptmatchp(response: str, secret: str | bytes) -> bool:
                    # Python 2 passed the first two characters as the salt,
                    # so only traditional DES crypt() passwords ever
                    # matched; None from _crypt() matches nothing.
                    if not isinstance(secret, str):
                        return False
                    return _crypt(response, secret[:2]) == secret
                # The password for the list admin and list moderator are not
                # kept as plain text, but instead as an sha hexdigest.  The
                # response being passed in is plain text, so we need to
                # digestify it first.  Note however, that for backwards
                # compatibility reasons, we'll also check the admin response
                # against the crypted and md5'd passwords, and if they match,
                # we'll auto-migrate the passwords to sha.
                key, secret = self.AuthContextInfo(ac)
                if secret is None:
                    continue
                # An MD5 digest stored by Python 2 is a byte string, read
                # as text with surrogate escapes (or set as bytes).
                # SHA-1 and MD5 are tried over every form before crypt().
                upgrade = ok = False
                for form in forms:
                    sharesponse = sha_new(form).hexdigest()
                    digest = md5_new(form).digest()
                    if sharesponse == secret:
                        ok = True
                    elif secret in (digest, digest.decode('ascii',
                                                          'surrogateescape')):
                        ok = upgrade = True
                    if ok:
                        break
                else:
                    for form in forms:
                        if cryptmatchp(form, secret):
                            sharesponse = sha_new(form).hexdigest()
                            ok = upgrade = True
                            break
                if upgrade:
                    save_and_unlock = False
                    if not self.Locked():
                        self.Lock()
                        save_and_unlock = True
                    try:
                        self.password = sharesponse
                        if save_and_unlock:
                            self.Save()
                    finally:
                        if save_and_unlock:
                            self.Unlock()
                if ok:
                    return ac
            elif ac == mm_cfg.AuthListModerator:
                # The list moderator password must be sha'd
                key, secret = self.AuthContextInfo(ac)
                if secret and any(sha_new(form).hexdigest() == secret
                                  for form in forms):
                    return ac
            elif ac == mm_cfg.AuthListPoster:
                # The list poster password must be sha'd
                key, secret = self.AuthContextInfo(ac)
                if secret and any(sha_new(form).hexdigest() == secret
                                  for form in forms):
                    return ac
            elif ac == mm_cfg.AuthUser:
                if user is not None:
                    # A member password is stored as typed: compare the
                    # response as it is (for member adaptors that store
                    # text) and then in its stored forms.
                    try:
                        for form in [response] + [f for f in forms
                                                  if f != response]:
                            if self.authenticateMember(user, form):
                                return ac
                    except Errors.NotAMemberError:
                        pass
            else:
                # What is this context???
                syslog('error', 'Bad authcontext: %s', ac)
                raise ValueError('Bad authcontext: %s' % ac)
        return mm_cfg.UnAuthorized

    def WebAuthenticate(self, authcontexts: Iterable[int], response: str,
                        user: str | None = None,
                        charset: str | None = None) -> bool:
        # Given a list of authentication contexts, check to see if the cookie
        # contains a matching authorization, falling back to checking whether
        # the response matches one of the passwords.  authcontexts must be a
        # sequence, and if it contains the context AuthUser, then the user
        # argument should not be None.  charset is the charset of the page
        # the response was typed on, as for Authenticate().
        #
        # Returns a flag indicating whether authentication succeeded or not.
        for ac in authcontexts:
            ok = self.CheckCookie(ac, user)
            if ok:
                return True
        # Check passwords
        ac = self.Authenticate(authcontexts, response, user, charset)
        if ac:
            print(self.MakeCookie(ac, user))
            return True
        return False

    def MakeCookie(self, authcontext: int,
                   user: str | None = None) -> _SimpleCookie:
        key, secret = self.AuthContextInfo(authcontext, user)
        if key is None or secret is None or not isinstance(secret, str):
            raise ValueError
        # Timestamp
        issued = int(time.time())
        # Get a digest of the secret, plus other information.
        mac = sha_new(secret + repr(issued)).hexdigest()
        # Create the cookie object.
        c = _SimpleCookie()
        c[key] = make_cookie_value(issued, mac)
        # The path to all Mailman stuff, minus the scheme and host,
        # i.e. usually the string `/mailman'
        parsed = urlparse(self.web_page_url)
        path = parsed[2]
        c[key]['path'] = path
        # Make sure to set the 'secure' flag on the cookie if mailman is
        # accessed by an https url.
        if parsed[0] == 'https':
            c[key]['secure'] = True
        # We use session cookies, so don't set `expires' or `max-age' keys.
        # Set the RFC 2109 required header.
        c[key]['version'] = 1
        return c

    def ZapCookie(self, authcontext: int,
                  user: str | None = None) -> _SimpleCookie:
        # We can throw away the secret.
        key, secret = self.AuthContextInfo(authcontext, user)
        # Logout of the session by zapping the cookie.  For safety both set
        # max-age=0 (as per RFC2109) and set the cookie data to the empty
        # string.
        assert key is not None
        c = _SimpleCookie()
        c[key] = ''
        # The path to all Mailman stuff, minus the scheme and host,
        # i.e. usually the string `/mailman'
        path = urlparse(self.web_page_url)[2]
        c[key]['path'] = path
        c[key]['max-age'] = 0
        # Don't set expires=0 here otherwise it'll force a persistent cookie
        c[key]['version'] = 1
        return c

    def CheckCookie(self, authcontext: int, user: str | None = None) -> bool:
        # Two results can occur: we return 1 meaning the cookie authentication
        # succeeded for the authorization context, we return 0 meaning the
        # authentication failed.
        #
        # Dig out the cookie data, which better be passed on this cgi
        # environment variable.  If there's no cookie data, we reject the
        # authentication.
        cookiedata = os.environ.get('HTTP_COOKIE')
        if not cookiedata:
            return False
        # We can't use the Cookie module here because it isn't liberal in what
        # it accepts.  Feed it a MM2.0 cookie along with a MM2.1 cookie and
        # you get a CookieError. :(.  All we care about is accessing the
        # cookie data via getitem, so we'll use our own parser, which returns
        # a dictionary.
        c = parsecookie(cookiedata)
        # If the user was not supplied, but the authcontext is AuthUser, we
        # can try to glean the user address from the cookie key.  There may be
        # more than one matching key (if the user has multiple accounts
        # subscribed to this list), but any are okay.
        if authcontext == mm_cfg.AuthUser:
            if user:
                usernames = [user]
            else:
                usernames = []
                prefix = self.internal_name() + '+user+'
                for k in c.keys():
                    if k.startswith(prefix):
                        usernames.append(k[len(prefix):])
            # If any check out, we're golden.  Note: `@'s are no longer legal
            # values in cookie keys.
            for user in [Utils.UnobscureEmail(
                             urllib.parse.unquote(
                                 u, errors='surrogateescape'))
                         for u in usernames]:
                ok = self.__checkone(c, authcontext, user)
                if ok:
                    return True
            return False
        else:
            return self.__checkone(c, authcontext, user)

    def __checkone(self, c: dict[str, str], authcontext: int,
                   user: str | None) -> bool:
        # Do the guts of the cookie check, for one authcontext/user
        # combination.
        try:
            key, secret = self.AuthContextInfo(authcontext, user)
        except Errors.NotAMemberError:
            return False
        if key not in c or not isinstance(secret, str):
            return False
        # Undo the encoding we performed in MakeCookie() above.  BAW: I
        # believe this is safe from exploit because marshal can't be forced to
        # load recursive data structures, and it can't be forced to execute
        # any unexpected code.  The worst that can happen is that either the
        # client will have provided us bogus data, in which case we'll get one
        # of the caught exceptions, or marshal format will have changed, in
        # which case, the cookie decoding will fail.  In either case, we'll
        # simply request reauthorization, resulting in a new cookie being
        # returned to the client.
        data = read_cookie_value(c[key])
        if data is None:
            return False
        issued, received_mac = data
        # Make sure the issued timestamp makes sense
        now = time.time()
        if now < issued:
            return False
        if (mm_cfg.AUTHENTICATION_COOKIE_LIFETIME and
                issued + mm_cfg.AUTHENTICATION_COOKIE_LIFETIME < now):
            return False
        # Calculate what the mac ought to be based on the cookie's timestamp
        # and the shared secret.
        mac = sha_new(secret + repr(issued)).hexdigest()
        if mac != received_mac:
            return False
        # Authenticated!
        # Refresh the cookie
        print(self.MakeCookie(authcontext, user))
        return True



splitter = re.compile(r';\s*')

def parsecookie(s: str) -> dict[str, str]:
    c: dict[str, str] = {}
    for line in s.splitlines():
        for p in splitter.split(line):
            try:
                k, v = p.split('=', 1)
            except ValueError:
                pass
            else:
                c[k] = v
    return c
