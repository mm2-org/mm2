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


"""Miscellaneous essential routines.

This includes actual message transmission routines, address checking and
message and address munging, a handy-dandy routine to map a function on all
the mailing lists, and whatever else doesn't belong elsewhere.

"""

from __future__ import nested_scopes
from __future__ import annotations

import os
import sys
import re
import html
import time
import errno
import base64
import codecs
import random
import hashlib
import inspect
import urllib.error
import urllib.parse
import urllib.request
import html.entities
import email.charset
import email.header
import email.iterators
import email.utils
from collections.abc import Callable, Iterable, Mapping
from email.errors import HeaderParseError
from typing import TYPE_CHECKING, Any, Literal, TextIO, TypeGuard, overload
from string import whitespace, digits
try:
    # Python 2.2
    from string import ascii_letters
except ImportError:
    # Older Pythons
    _lower = 'abcdefghijklmnopqrstuvwxyz'
    ascii_letters = _lower + _lower.upper()  # type: ignore[misc]

from Mailman import mm_cfg
from Mailman import Errors
from Mailman import Site
from Mailman import i18n
from Mailman.SafeDict import SafeDict
from Mailman.Logging.Syslog import syslog

if TYPE_CHECKING:
    import email.message
    from Mailman.MailList import MailList



def _hashable(s: str | bytes) -> bytes:
    # Surrogate escapes hash as the bytes they stand for, as with Python 2.
    if isinstance(s, str):
        return s.encode('utf-8', 'surrogateescape')
    return s



def md5_new(s: str | bytes = b'') -> hashlib._Hash:
    """Return an MD5 hash object fed with s."""
    return hashlib.md5(_hashable(s))



def sha_new(s: str | bytes = b'') -> hashlib._Hash:
    """Return a SHA-1 hash object fed with s."""
    return hashlib.sha1(_hashable(s))


try:
    import dns.resolver
    from dns.exception import DNSException
    dns_resolver = True
except ImportError:
    dns_resolver = False

try:
    import ipaddress
    have_ipaddress = True
except ImportError:
    have_ipaddress = False

EMPTYSTRING = ''
CR = '\r'
NL = '\n'
DOT = '.'
IDENTCHARS = ascii_letters + digits + '_'

# Search for $(identifier)s strings, except that the trailing s is optional,
# since that's a common mistake.  Identifiers are ASCII: without re.ASCII,
# \w and the case-insensitive [_a-z] would also match non-ASCII letters.
cre = re.compile(r'%\(([_a-z]\w*?)\)s?', re.IGNORECASE | re.ASCII)
# Search for $$, $identifier, or ${identifier}
dre = re.compile(r'(\${2})|\$([_a-z]\w*)|\${([_a-z]\w*)}',
                 re.IGNORECASE | re.ASCII)



def safe_path_under(base_dir: str, user_path: str) -> str:
    """Return the path for *user_path* if it stays under *base_dir*.

    Raises ValueError if the path is empty or escapes *base_dir* (including
    absolute paths).
    """
    if not user_path:
        raise ValueError('empty path')
    parts = [p for p in user_path.split('/') if p and p not in ('.', '..')]
    rel = '/'.join(parts)
    # No realpath: sites may symlink a list's archive to another disk.
    base = os.path.normpath(base_dir)
    candidate = os.path.normpath(os.path.join(base, rel))
    if os.path.commonpath([base, candidate]) != base:
        raise ValueError('path escapes base directory')
    return candidate



def list_exists(listname: str) -> bool:
    """Return true iff list `listname' exists."""
    # The existance of any of the following file proves the list exists
    # <wink>: config.pck, config.pck.last, config.db, config.db.last
    #
    # The former two are for 2.1alpha3 and beyond, while the latter two are
    # for all earlier versions.
    #
    # But first ensure the list name doesn't contain a path traversal
    # attack.
    # re.ASCII: a site pattern using \w admits ASCII letters and digits
    # only, as it did for the byte strings of Python 2.
    if len(re.sub(mm_cfg.ACCEPTABLE_LISTNAME_CHARACTERS, '', listname,
                  flags=re.ASCII)) > 0:
        remote = os.environ.get('HTTP_FORWARDED_FOR',
                 os.environ.get('HTTP_X_FORWARDED_FOR',
                 os.environ.get('REMOTE_ADDR',
                                'unidentified origin')))
        syslog('mischief',
               'Hostile listname: listname=%s: remote=%s', listname, remote)
        return False
    basepath = Site.get_listpath(listname)
    for ext in ('.pck', '.pck.last', '.db', '.db.last'):
        dbfile = os.path.join(basepath, 'config' + ext)
        if os.path.exists(dbfile):
            return True
    return False


def list_names() -> list[str]:
    """Return the names of all lists in default list directory."""
    # We don't currently support separate listings of virtual domains
    return Site.get_listnames()



def _wrap_charset(charset: str | None = None) -> str | None:
    # Default to the current catalog's charset; None if unknown to Python
    if charset is None:
        translation = i18n.get_translation()
        charset = translation and translation.charset()  # type: ignore[assignment]
    if charset:
        try:
            codecs.lookup(charset)
        except LookupError:
            return None
    return charset



def _width(text: str, charset: str | None) -> int:
    if charset is None:
        return len(text)
    return len(encode_text(text, charset))



def _char_at(text: str, offset: int, charset: str | None) -> int:
    # The index of the character of text that holds byte offset (which
    # is less than the width of text)
    if charset is None:
        return offset
    pos = 0
    for i, c in enumerate(text):
        pos += _width(c, charset)
        if pos > offset:
            return i
    return len(text) - 1


# a much more naive implementation than say, Emacs's fill-paragraph!
def wrap(text: str, column: int = 70, honor_leading_ws: bool = True,
         charset: str | None = None) -> str:
    """Wrap and fill the text to the specified column.

    Wrapping is always in effect, although if it is not possible to wrap a
    line (because some word is longer than `column' characters) the line is
    broken at the next available whitespace boundary.  Paragraphs are also
    always filled, unless honor_leading_ws is true and the line begins with
    whitespace.  This is the algorithm that the Python FAQ wizard uses, and
    seems like a good compromise.

    The column counts bytes of the text encoded in charset, as Python 2
    wrapped byte strings.  charset defaults to that of the current
    translation's catalog; without one each character counts one.
    """
    charset = _wrap_charset(charset)
    wrapped = ''
    # first split the text into paragraphs, defined as a blank line
    paras = re.split('\n\n', text)
    for para in paras:
        # fill
        lines = []
        fillprev = False
        for line in para.split(NL):
            if not line:
                lines.append(line)
                continue
            if honor_leading_ws and line[0] in whitespace:
                fillthis = False
            else:
                fillthis = True
            if fillprev and fillthis:
                # if the previous line should be filled, then just append a
                # single space, and the rest of the current line (only ASCII
                # whitespace is stripped, as from Python 2's byte strings)
                lines[-1] = lines[-1].rstrip(whitespace) + ' ' + line
            else:
                # no fill, i.e. retain newline
                lines.append(line)
            fillprev = fillthis
        # wrap each line
        for text in lines:
            while text:
                if _width(text, charset) <= column:
                    line = text
                    text = ''
                else:
                    col = _char_at(text, column, charset)
                    bol = col
                    # find the last whitespace character
                    while bol > 0 and text[bol] not in whitespace:
                        bol -= 1
                    # now find the last non-whitespace character
                    eol = bol
                    while eol > 0 and text[eol] in whitespace:
                        eol -= 1
                    # watch out for text that's longer than the column width
                    # (Python 2's byte index eol was 0 only for a first
                    # character of one byte, or when no whitespace was found)
                    if eol == 0 and (bol == 0 or
                                     _width(text[0], charset) == 1):
                        # break on whitespace after column
                        eol = col
                        while eol < len(text) and text[eol] not in whitespace:
                            eol += 1
                        bol = eol
                        while bol < len(text) and text[bol] in whitespace:
                            bol += 1
                        bol -= 1
                    line = text[:eol+1] + '\n'
                    # find the next non-whitespace character
                    bol += 1
                    while bol < len(text) and text[bol] in whitespace:
                        bol += 1
                    text = text[bol:]
                wrapped += line
            wrapped += '\n'
            # end while text
        wrapped += '\n'
        # end for text in lines
    # the last two newlines are bogus
    return wrapped[:-2]



def QuotePeriods(text: str) -> str:
    JOINER = '\n .\n'
    SEP = '\n.\n'
    return JOINER.join(text.split(SEP))


_ascii_lower_table = str.maketrans(
    'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')



def lower_ascii(s: str) -> str:
    """Return s with only the ASCII letters lowercased.

    Use it for addresses and domains: member keys stored by Python 2 were
    lowercased as bytes, so non-ASCII characters must stay as they are.
    """
    return s.translate(_ascii_lower_table)


# This takes an email address, and returns a tuple containing (user,host)
def ParseEmail(email: str) -> tuple[str, list[str] | None]:
    user = None
    domain = None
    email = lower_ascii(email)
    at_sign = email.find('@')
    if at_sign < 1:
        return email, None
    user = email[:at_sign]
    rest = email[at_sign+1:]
    domain = rest.split('.')
    return user, domain


def LCDomain(addr: str) -> str:
    "returns the address with the domain part lowercased"
    atind = addr.find('@')
    if atind == -1: # no domain part
        return addr
    return addr[:atind] + '@' + lower_ascii(addr[atind+1:])



# email.utils.getaddresses() and parseaddr() are strict by default since
# Python 3.13 and 3.12.6 (CVE-2023-27043), and then give ('', '') for values
# Python 2 parsed, such as a display name with an unquoted comma or an
# address followed by a comment.  Older releases have no strict argument and
# are not strict.  This tests for the argument, not for a version.
def _lenient(func: Callable[..., Any]) -> dict[str, bool]:
    if 'strict' in inspect.signature(func).parameters:
        return {'strict': False}
    return {}

_getaddresses_lenient = _lenient(email.utils.getaddresses)
_parseaddr_lenient = _lenient(email.utils.parseaddr)



def getaddresses(fieldvalues: Iterable[str]) -> list[tuple[str, str]]:
    """email.utils.getaddresses(), parsing leniently as Python 2 did."""
    return email.utils.getaddresses(fieldvalues, **_getaddresses_lenient)



def parseaddr(addr: str) -> tuple[str, str]:
    """email.utils.parseaddr(), parsing leniently as Python 2 did."""
    return email.utils.parseaddr(addr, **_parseaddr_lenient)


_specialsre = re.compile(r'[][\\()<>@,:;".]')
_escapesre = re.compile(r'[][\\()"]')



def formataddr(pair: tuple[str | None, str]) -> str:
    """email.utils.formataddr() as Python 2 had it, for text Mailman shows.

    Python 3's encodes a non-ASCII name as an RFC 2047 word (or raises
    for surrogate escapes); this leaves it as it is.
    """
    name, address = pair
    if name:
        quotes = ''
        if _specialsre.search(name):
            quotes = '"'
        name = _escapesre.sub(r'\\\g<0>', name)
        return '%s%s%s <%s>' % (quotes, name, quotes, address)
    return address


# TBD: what other characters should be disallowed?  (Every non-ASCII one is,
# as each of its bytes was in \177-\377 when addresses were bytes.)
_badchars = re.compile(r'[][()<>|:;^,\\"\000-\037\177-\U0010ffff]')
# Strictly speaking, some of the above are allowed in quoted local parts, but
# this can open the door to certain web exploits so we don't allow them.
# Only characters allowed in domain parts.
_valid_domain = re.compile('[-a-z0-9]', re.IGNORECASE | re.ASCII)

def ValidateEmail(s: str | list[str] | tuple[str, ...]) -> None:
    """Verify that an email address isn't grossly evil."""
    # If a user submits a form or URL with post data or query fragments
    # with multiple occurrences of the same variable, we can get a list
    # here.  Be as careful as possible.
    if isinstance(s, list) or isinstance(s, tuple):
        if len(s) == 0:
            s = ''
        else:
            s = s[-1]
    # Pretty minimal, cheesy check.  We could do better...
    if not s or s.count(' ') > 0:
        raise Errors.MMBadEmailError
    if _badchars.search(s):
        raise Errors.MMHostileAddress(s)
    user, domain_parts = ParseEmail(s)
    # This means local, unqualified addresses, are not allowed
    if not domain_parts:
        raise Errors.MMBadEmailError(s)
    if len(domain_parts) < 2:
        raise Errors.MMBadEmailError(s)
    # domain parts may only contain ascii letters, digits and hyphen
    # and must not begin with hyphen.
    for p in domain_parts:
        if len(p) == 0 or p[0] == '-' or len(_valid_domain.sub('', p)) > 0:
            raise Errors.MMHostileAddress(s)



# Patterns which may be used to form malicious path to inject a new
# line in the mailman error log. (TK: advisory by Moritz Naumann)
CRNLpat = re.compile(r'[^\x21-\x7e]')

def GetPathPieces(envar: str = 'PATH_INFO') -> list[str] | None:
    path = os.environ.get(envar)
    if path:
        remote = os.environ.get('HTTP_FORWARDED_FOR',
                 os.environ.get('HTTP_X_FORWARDED_FOR',
                 os.environ.get('REMOTE_ADDR',
                                'unidentified origin')))
        if CRNLpat.search(path):
            path = CRNLpat.split(path)[0]
            syslog('error',
                'Warning: Possible malformed path attack domain=%s remote=%s',
                   get_domain(),
                   remote)
        # Check for listname injections that won't be websafed.
        pieces = [p for p in path.split('/') if p]
        # Get the longest listname or 20 if none or use MAX_LISTNAME_LENGTH if
        # provided > 0.
        if mm_cfg.MAX_LISTNAME_LENGTH > 0:
            longest = mm_cfg.MAX_LISTNAME_LENGTH
        else:
            lst_names = list_names()
            if lst_names:
                longest = max([len(x) for x in lst_names])
            else:
                longest = 20
        if pieces and len(pieces[0]) > longest:
            syslog('mischief',
               'Hostile listname: listname=%s: remote=%s', pieces[0], remote)
            pieces[0] = pieces[0][:longest] + '...'
        return pieces
    return None



def GetRequestMethod() -> str | None:
    return os.environ.get('REQUEST_METHOD')



# urllib.parse.quote() leaves `~' alone, where Python 2 quoted it as %7E;
# keep the URLs, field names and cookie keys browsers may still send back.
def quote(s: str | bytes, safe: str = '/', encoding: str | None = None,
          errors: str | None = None) -> str:
    """urllib.parse.quote(), with `~' as %7E.

    Text that may hold surrogate escapes needs errors='surrogateescape'.
    """
    # typeshed: no encoding and errors for bytes, which must then be None.
    return urllib.parse.quote(s, safe, encoding, errors).replace('~', '%7E')  # type: ignore[arg-type]



def quote_plus(s: str, safe: str = '', encoding: str | None = None,
               errors: str | None = None) -> str:
    """urllib.parse.quote_plus(), with `~' as %7E."""
    return urllib.parse.quote_plus(s, safe, encoding, errors).replace(
        '~', '%7E')



def ScriptURL(target: str, web_page_url: str | None = None,
              absolute: int = False) -> str:
    """target - scriptname only, nothing extra
    web_page_url - the list's configvar of the same name
    absolute - a flag which if set, generates an absolute url
    """
    if web_page_url is None:
        web_page_url = mm_cfg.DEFAULT_URL_PATTERN % get_domain()
        if web_page_url[-1] != '/':
            web_page_url = web_page_url + '/'
    fullpath = os.environ.get('REQUEST_URI')
    if fullpath is None:
        fullpath = os.environ.get('SCRIPT_NAME', '') + \
                   os.environ.get('PATH_INFO', '')
    baseurl = urllib.parse.urlparse(web_page_url)[2]
    if not absolute and fullpath.startswith(baseurl):
        # Use relative addressing
        fullpath = fullpath[len(baseurl):]
        i = fullpath.find('?')
        if i > 0:
            count = fullpath.count('/', 0, i)
        else:
            count = fullpath.count('/')
        path = ('../' * count) + target
    else:
        path = web_page_url + target
    return path + mm_cfg.CGIEXT



def GetPossibleMatchingAddrs(name: str) -> list[str]:
    """returns a sorted list of addresses that could possibly match
    a given name.

    For Example, given scott@pobox.com, return ['scott@pobox.com'],
    given scott@blackbox.pobox.com return ['scott@blackbox.pobox.com',
                                           'scott@pobox.com']"""

    name = lower_ascii(name)
    user, domain = ParseEmail(name)
    res = [name]
    if domain:
        domain = domain[1:]
        while len(domain) >= 2:
            res.append("%s@%s" % (user, DOT.join(domain)))
            domain = domain[1:]
    return res



def List2Dict(L: Iterable[str], foldcase: int = False) -> dict[str, bool]:
    """Return a dict keyed by the entries in the list passed to it."""
    d = {}
    if foldcase:
        for i in L:
            d[lower_ascii(i)] = True
    else:
        for i in L:
            d[i] = True
    return d



_vowels = ('a', 'e', 'i', 'o', 'u')
_consonants = ('b', 'c', 'd', 'f', 'g', 'h', 'k', 'm', 'n',
               'p', 'r', 's', 't', 'v', 'w', 'x', 'z')
_syllables = []

for v in _vowels:
    for c in _consonants:
        _syllables.append(c+v)
        _syllables.append(v+c)
del c, v

def UserFriendly_MakeRandomPassword(length: int) -> str:
    syls: list[str] = []
    while len(syls) * 2 < length:
        syls.append(random.choice(_syllables))
    return EMPTYSTRING.join(syls)[:length]


def Secure_MakeRandomPassword(length: int) -> str:
    bytesread = 0
    bytes = []
    fd = None
    try:
        while bytesread < length:
            try:
                # Python 2.4 has this on available systems.
                newbytes = os.urandom(length - bytesread)
            except (AttributeError, NotImplementedError):
                if fd is None:
                    try:
                        fd = os.open('/dev/urandom', os.O_RDONLY)
                    except OSError as e:
                        if e.errno != errno.ENOENT:
                            raise
                        # We have no available source of cryptographically
                        # secure random characters.  Log an error and fallback
                        # to the user friendly passwords.
                        syslog('error',
                               'urandom not available, passwords not secure')
                        return UserFriendly_MakeRandomPassword(length)
                newbytes = os.read(fd, length - bytesread)
            bytes.append(newbytes)
            bytesread += len(newbytes)
        s = base64.encodebytes(b''.join(bytes)).decode('ascii')
        # base64 will expand the string by 4/3rds
        return s.replace('\n', '')[:length]
    finally:
        if fd is not None:
            os.close(fd)


def MakeRandomPassword(length: int = mm_cfg.MEMBER_PASSWORD_LENGTH) -> str:
    if mm_cfg.USER_FRIENDLY_PASSWORDS:
        return UserFriendly_MakeRandomPassword(length)
    return Secure_MakeRandomPassword(length)


# Surrogate escapes: the bytes 0x80 to 0xff that did not decode.
_escaped_bytes = re.compile('([\udc80-\udcff]+)')



def stored_password(password: str, charset: str) -> str:
    """Return the stored form of a typed password: the bytes received,
    as ASCII text with every other byte as a surrogate escape.

    password was decoded with charset (the page's, or the locale's) and
    errors='surrogateescape'.  Python 2 stored and hashed the raw bytes,
    which browsers do not always send in the charset the page names
    (us-ascii and iso-8859-1 are treated as windows-1252), so decoding
    any other way locks such users out.  Characters charset cannot
    encode become character references, as a browser would send them.
    """
    parts = []
    for i, part in enumerate(_escaped_bytes.split(password)):
        if i % 2:
            parts.append(part.encode('ascii', 'surrogateescape'))
        else:
            parts.append(part.encode(charset, 'xmlcharrefreplace'))
    return b''.join(parts).decode('ascii', 'surrogateescape')


def GetRandomSeed() -> str:
    chr1 = int(random.random() * 52)
    chr2 = int(random.random() * 52)
    def mkletter(c: int) -> int:
        if 0 <= c < 26:
            c += 65
        if 26 <= c < 52:
            #c = c - 26 + 97
            c += 71
        return c
    return "%c%c" % tuple(map(mkletter, (chr1, chr2)))



def set_global_password(pw: str | bytes, siteadmin: int = True) -> None:
    if siteadmin:
        filename = mm_cfg.SITE_PW_FILE
    else:
        filename = mm_cfg.LISTCREATOR_PW_FILE
    # rw-r-----
    omask = os.umask(0o26)
    try:
        with open(filename, 'w', encoding='ascii') as fp:
            fp.write(sha_new(pw).hexdigest() + '\n')
    finally:
        os.umask(omask)


def get_global_password(siteadmin: int = True) -> str | None:
    if siteadmin:
        filename = mm_cfg.SITE_PW_FILE
    else:
        filename = mm_cfg.LISTCREATOR_PW_FILE
    try:
        # Other bytes than those of a hex digest are kept and do not match.
        # newline='': a CR stays part of the value, as with Python 2.
        with open(filename, encoding='ascii', errors='surrogateescape',
                  newline='') as fp:
            challenge = fp.read()[:-1]            # strip off trailing nl
    except IOError as e:
        if e.errno != errno.ENOENT: raise
        # It's okay not to have a site admin password, just return false
        return None
    return challenge


def check_global_password(response: str | bytes,
                          siteadmin: int = True) -> bool | None:
    challenge = get_global_password(siteadmin)
    if challenge is None:
        return None
    return challenge == sha_new(response).hexdigest()



def _escape(s: str) -> str:
    # cgi.escape(s, quote=True): not the single quote
    return html.escape(s, quote=False).replace('"', '&quot;')

_ampre = re.compile('&amp;((?:#[0-9]+|[a-z]+);)', re.IGNORECASE | re.ASCII)
def websafe(s: str | list[str] | tuple[str, ...],
            doubleescape: bool = False) -> str:
    """Escape &, <, > and the double quote of s for HTML.

    The single quote is not escaped: never put the result in an attribute
    value quoted with single quotes.
    """
    # If a user submits a form or URL with post data or query fragments
    # with multiple occurrences of the same variable, we can get a list
    # here.  Be as careful as possible.
    if isinstance(s, list) or isinstance(s, tuple):
        if len(s) == 0:
            s = ''
        else:
            s = s[-1]
    if mm_cfg.BROKEN_BROWSER_WORKAROUND:
        if isinstance(s, str):
            for k in mm_cfg.BROKEN_BROWSER_REPLACEMENTS:
                s = s.replace(k, mm_cfg.BROKEN_BROWSER_REPLACEMENTS[k])
    if doubleescape:
        return _escape(s)
    else:
        # Don't double escape html entities
        return _ampre.sub(r'&\1', _escape(s))


def nntpsplit(s: str) -> tuple[str, int]:
    parts = s.split(':', 1)
    # int() would also take non-ASCII digits and underscores.
    if len(parts) == 2 and parts[1].isascii() and '_' not in parts[1]:
        try:
            return parts[0], int(parts[1])
        except ValueError:
            pass
    # Use the defaults
    return s, 119



# Just changing these two functions should be enough to control the way
# that email address obscuring is handled.
def ObscureEmail(addr: str, for_text: int = False) -> str:
    """Make email address unrecognizable to web spiders, but invertable.

    When for_text option is set (not default), make a sentence fragment
    instead of a token."""
    if for_text:
        return addr.replace('@', ' at ')
    else:
        return addr.replace('@', '--at--')

def UnobscureEmail(addr: str) -> str:
    """Invert ObscureEmail() conversion."""
    # Contrived to act as an identity operation on already-unobscured
    # emails, so routines expecting obscured ones will accept both.
    return addr.replace('--at--', '@')



class OuterExit(Exception):
    pass

def findtext(templatefile: str, dict: Mapping[str, Any] | None = None,
             raw: int = False, lang: str | None = None,
             mlist: MailList | None = None) -> tuple[str, str]:
    # Make some text from a template file.  The order of searches depends on
    # whether mlist and lang are provided.  Once the templatefile is found,
    # string substitution is performed by interpolation in `dict'.  If `raw'
    # is false, the resulting text is wrapped/filled by calling wrap().
    #
    # When looking for a template in a specific language, there are 4 places
    # that are searched, in this order:
    #
    # 1. the list-specific language directory
    #    lists/<listname>/<language>
    #
    # 2. the domain-specific language directory
    #    templates/<list.host_name>/<language>
    #
    # 3. the site-wide language directory
    #    templates/site/<language>
    #
    # 4. the global default language directory
    #    templates/<language>
    #
    # The first match found stops the search.  In this way, you can specialize
    # templates at the desired level, or, if you use only the default
    # templates, you don't need to change anything.  You should never modify
    # files in the templates/<language> subdirectory, since Mailman will
    # overwrite these when you upgrade.  That's what the templates/site
    # language directories are for.
    #
    # A further complication is that the language to search for is determined
    # by both the `lang' and `mlist' arguments.  The search order there is
    # that if lang is given, then the 4 locations above are searched,
    # substituting lang for <language>.  If no match is found, and mlist is
    # given, then the 4 locations are searched using the list's preferred
    # language.  After that, the server default language is used for
    # <language>.  If that still doesn't yield a template, then the standard
    # distribution's English language template is used as an ultimate
    # fallback.  If that's missing you've got big problems. ;)
    #
    # A word on backwards compatibility: Mailman versions prior to 2.1 stored
    # templates in templates/*.{html,txt} and lists/<listname>/*.{html,txt}.
    # Those directories are no longer searched so if you've got customizations
    # in those files, you should move them to the appropriate directory based
    # on the above description.  Mailman's upgrade script cannot do this for
    # you.
    #
    # The function has been revised and renamed as it now returns both the
    # template text and the path from which it retrieved the template. The
    # original function is now a wrapper which just returns the template text
    # as before, by calling this renamed function and discarding the second
    # item returned.
    #
    # Calculate the languages to scan
    languages = []
    if lang is not None:
        languages.append(lang)
    if mlist is not None:
        languages.append(mlist.preferred_language)
    languages.append(mm_cfg.DEFAULT_SERVER_LANGUAGE)
    # Calculate the locations to scan
    searchdirs = []
    if mlist is not None:
        searchdirs.append(mlist.fullpath())
        searchdirs.append(os.path.join(mm_cfg.TEMPLATE_DIR, mlist.host_name))
    searchdirs.append(os.path.join(mm_cfg.TEMPLATE_DIR, 'site'))
    searchdirs.append(mm_cfg.TEMPLATE_DIR)
    # Start scanning.  Templates are decoded in the charset of the language
    # whose directory they came from: the distribution's in the one
    # LC_DESCRIPTIONS gives it, those that the site, a domain or a list
    # edited in the one its pages have (see GetCharSet()).
    fp = None
    dir = mm_cfg.TEMPLATE_DIR
    try:
        for lang in languages:
            for dir in searchdirs:
                filename = os.path.join(dir, lang, templatefile)
                try:
                    fp = open(filename, 'rb')
                    raise OuterExit
                except IOError as e:
                    if e.errno != errno.ENOENT: raise
                    # Okay, it doesn't exist, keep looping
                    fp = None
    except OuterExit:
        pass
    if fp is None:
        # Try one last time with the distro English template, which, unless
        # you've got a really broken installation, must be there.
        lang = 'en'
        dir = mm_cfg.TEMPLATE_DIR
        try:
            filename = os.path.join(mm_cfg.TEMPLATE_DIR, 'en', templatefile)
            fp = open(filename, 'rb')
        except IOError as e:
            if e.errno != errno.ENOENT: raise
            # We never found the template.  BAD!
            raise IOError(errno.ENOENT, 'No template file found', templatefile)
    template: bytes | str
    try:
        template = fp.read()
    finally:
        fp.close()
    assert lang is not None
    if IsLanguage(lang):
        charset = GetCharSet(lang)
        file_charset = (language_charset(lang)
                        if dir == mm_cfg.TEMPLATE_DIR else charset)
    else:
        charset = file_charset = 'us-ascii'
    try:
        template = template.decode(file_charset, 'surrogateescape')
    except LookupError:
        charset = file_charset = 'us-ascii'
        template = template.decode(charset, 'surrogateescape')  # type: ignore[union-attr]
    text = template
    if dict is not None:
        try:
            # Byte values are decoded like the template.
            sdict = SafeDict(dict)
            for k, v in list(sdict.data.items()):
                if isinstance(v, bytes):
                    sdict.data[k] = v.decode(file_charset, 'surrogateescape')
            text = sdict.interpolate(template)
        except (TypeError, ValueError) as e:
            # The template is really screwed up
            syslog('error', 'broken template: %s\n%s', filename, e)
            pass
    if raw:
        return text, filename
    return wrap(text, charset=charset), filename


def maketext(templatefile: str, dict: Mapping[str, Any] | None = None,
             raw: int = False, lang: str | None = None,
             mlist: MailList | None = None) -> str:
    return findtext(templatefile, dict, raw, lang, mlist)[0]



ADMINDATA = {
    # admin keyword: (minimum #args, maximum #args)
    'confirm':     (1, 1),
    'help':        (0, 0),
    'info':        (0, 0),
    'lists':       (0, 0),
    'options':     (0, 0),
    'password':    (2, 2),
    'remove':      (0, 0),
    'set':         (3, 3),
    'subscribe':   (0, 3),
    'unsubscribe': (0, 1),
    'who':         (0, 1),
    }

# Given a Message.Message object, test for administrivia (eg subscribe,
# unsubscribe, etc).  The test must be a good guess -- messages that return
# true get sent to the list admin instead of the entire list.
def is_administrivia(msg: email.message.Message) -> bool:
    linecnt = 0
    lines = []
    for line in email.iterators.body_line_iterator(msg):
        # Strip out any signatures
        if line == '-- ':
            break
        if line.strip():
            linecnt += 1
        if linecnt > mm_cfg.DEFAULT_MAIL_COMMANDS_MAX_LINES:
            return False
        lines.append(line)
    bodytext = NL.join(lines)
    # See if the body text has only one word, and that word is administrivia
    if bodytext.strip().lower() in ADMINDATA:
        return True
    # Look at the first N lines and see if there is any administrivia on the
    # line.  BAW: N is currently hardcoded to 5.  str-ify the Subject: header
    # because it may be an email.header.Header instance rather than a string.
    bodylines = lines[:5]
    subject = str(msg.get('subject', ''))
    bodylines.append(subject)
    for line in bodylines:
        if not line.strip():
            continue
        words = [word.lower() for word in line.split()]
        minargs, maxargs = ADMINDATA.get(words[0], (None, None))
        if minargs is None and maxargs is None:
            continue
        assert minargs is not None and maxargs is not None
        if minargs <= len(words[1:]) <= maxargs:
            # Special case the `set' keyword.  BAW: I don't know why this is
            # here.
            if words[0] == 'set' and words[2] not in ('on', 'off'):
                continue
            return True
    return False



@overload
def GetRequestURI(fallback: str, escape: bool = True) -> str: ...
@overload
def GetRequestURI(fallback: None = None,
                  escape: bool = True) -> str | None: ...
def GetRequestURI(fallback: str | None = None,
                  escape: bool = True) -> str | None:
    """Return the full virtual path this CGI script was invoked with.

    Newer web servers seems to supply this info in the REQUEST_URI
    environment variable -- which isn't part of the CGI/1.1 spec.
    Thus, if REQUEST_URI isn't available, we concatenate SCRIPT_NAME
    and PATH_INFO, both of which are part of CGI/1.1.

    Optional argument `fallback' (default `None') is returned if both of
    the above methods fail.

    The url will be cgi escaped to prevent cross-site scripting attacks,
    unless `escape' is set to 0.
    """
    url = fallback
    if 'REQUEST_URI' in os.environ:
        url = os.environ['REQUEST_URI']
    elif 'SCRIPT_NAME' in os.environ and 'PATH_INFO' in os.environ:
        url = os.environ['SCRIPT_NAME'] + os.environ['PATH_INFO']
    if escape:
        return websafe(url)  # type: ignore[arg-type]
    return url



# Wait on a dictionary of child pids
def reap(kids: dict[int, Any], func: Callable[[], object] | None = None,
         once: bool = False) -> None:
    while kids:
        if func:
            func()
        try:
            pid, status = os.waitpid(-1, os.WNOHANG)
        except OSError as e:
            # If the child procs had a bug we might have no children
            if e.errno != errno.ECHILD:
                raise
            kids.clear()
            break
        if pid != 0:
            try:
                del kids[pid]
            except KeyError:
                # Huh?  How can this happen?
                pass
        if once:
            break


def GetLanguageDescr(lang: str) -> str:
    return mm_cfg.LC_DESCRIPTIONS[lang][0]


def GetCharSet(lang: str) -> str:
    """Return the charset of the pages and mail in lang, and of the
    templates that the site, a domain or a list edited in it:
    output_charset() of language_charset()'s."""
    return output_charset(mm_cfg.LC_DESCRIPTIONS[lang][1])



def output_charset(charset: str) -> str:
    """Return the charset of the pages and mail of a language whose
    charset (in LC_DESCRIPTIONS) is charset: UTF-8, but US-ASCII for a
    language in it (English), whose mail would all be encoded otherwise."""
    return charset if charset.lower() == 'us-ascii' else 'utf-8'



def language_charset(lang: str) -> str:
    """Return the charset LC_DESCRIPTIONS gives lang: that of the
    distribution's templates and catalogs, of the byte strings that
    Mailman 2.1 stored, and of 8-bit mail that names no charset."""
    return mm_cfg.LC_DESCRIPTIONS[lang][1]

def GetDirection(lang: str) -> str:
    return mm_cfg.LC_DESCRIPTIONS[lang][2]

def IsLanguage(lang: str | None) -> TypeGuard[str]:
    return lang in mm_cfg.LC_DESCRIPTIONS



def get_domain() -> str:
    host = os.environ.get('HTTP_HOST', os.environ.get('SERVER_NAME'))
    port = os.environ.get('SERVER_PORT')
    # Strip off the port if there is one
    if port and host.endswith(':' + port):  # type: ignore[union-attr]
        host = host[:-len(port)-1]  # type: ignore[index]
    if mm_cfg.VIRTUAL_HOST_OVERVIEW and host:
        return websafe(lower_ascii(host))
    else:
        # See the note in Defaults.py concerning DEFAULT_URL
        # vs. DEFAULT_URL_HOST.
        hostname = ((mm_cfg.DEFAULT_URL
                     and urllib.parse.urlparse(mm_cfg.DEFAULT_URL)[1])
                     or mm_cfg.DEFAULT_URL_HOST)
        return lower_ascii(hostname)


def get_site_email(hostname: str | None = None,
                   extra: str | None = None) -> str:
    if hostname is None:
        hostname = mm_cfg.VIRTUAL_HOSTS.get(get_domain(), get_domain())
    if extra is None:
        return '%s@%s' % (mm_cfg.MAILMAN_SITE_LIST, hostname)
    return '%s-%s@%s' % (mm_cfg.MAILMAN_SITE_LIST, extra, hostname)



# This algorithm crafts a guaranteed unique message-id.  The theory here is
# that pid+listname+host will distinguish the message-id for every process on
# the system, except when process ids wrap around.  To further distinguish
# message-ids, we prepend the integral time in seconds since the epoch.  It's
# still possible that we'll vend out more than one such message-id per second,
# so we prepend a monotonically incrementing serial number.  It's highly
# unlikely that within a single second, there'll be a pid wraparound.
_serial = 0
def unique_message_id(mlist: MailList) -> str:
    global _serial
    msgid = '<mailman.%d.%d.%d.%s@%s>' % (
        _serial, time.time(), os.getpid(),
        mlist.internal_name(), mlist.host_name)
    _serial += 1
    return msgid


# Figure out epoch seconds of midnight at the start of today (or the given
# 3-tuple date of (year, month, day).
def midnight(date: tuple[int, int, int] | None = None) -> float:
    if date is None:
        date = time.localtime()[:3]
    # -1 for dst flag tells the library to figure it out
    return time.mktime(date + (0,)*5 + (-1,))



# Utilities to convert from simplified $identifier substitutions to/from
# standard Python $(identifier)s substititions.  The "Guido rules" for the
# former are:
#    $$ -> $
#    $identifier -> $(identifier)s
#    ${identifier} -> $(identifier)s

def to_dollar(s: str) -> str:
    """Convert from %-strings to $-strings."""
    s = s.replace('$', '$$').replace('%%', '%')
    parts = cre.split(s)
    for i in range(1, len(parts), 2):
        if parts[i+1] and parts[i+1][0] in IDENTCHARS:
            parts[i] = '${' + parts[i] + '}'
        else:
            parts[i] = '$' + parts[i]
    return EMPTYSTRING.join(parts)


def to_percent(s: str) -> str:
    """Convert from $-strings to %-strings."""
    s = s.replace('%', '%%').replace('$$', '$')
    parts = dre.split(s)
    for i in range(1, len(parts), 4):
        if parts[i] is not None:
            parts[i] = '$'
        elif parts[i+1] is not None:
            parts[i+1] = '%(' + parts[i+1] + ')s'
        else:
            parts[i+2] = '%(' + parts[i+2] + ')s'
    return EMPTYSTRING.join(filter(None, parts))


def dollar_identifiers(s: str) -> dict[str, bool]:
    """Return the set (dictionary) of identifiers found in a $-string."""
    d = {}
    for name in filter(None, [b or c or None for a, b, c in dre.findall(s)]):
        d[name] = True
    return d


def percent_identifiers(s: str) -> dict[str, bool]:
    """Return the set (dictionary) of identifiers found in a %-string."""
    d = {}
    for name in cre.findall(s):
        d[name] = True
    return d



# The named entities as htmlentitydefs.entitydefs had them: the character for
# those in Latin-1, a numeric reference for the others.
_entitydefs = dict((name, chr(cp) if cp <= 0xff else '&#%d;' % cp)
                   for name, cp in html.entities.name2codepoint.items())



def _charref(digits: str) -> int:
    # ASCII digits only, as int() of bytes took; no surrogates, which in
    # text stand for undecodable bytes.
    if not digits.isascii() or '_' in digits:
        raise ValueError(digits)
    i = int(digits)
    if not 0 <= i <= 0x10ffff or 0xd800 <= i <= 0xdfff:
        raise ValueError(digits)
    return i


# Lone surrogates (a narrow build of Python 2 could store others too)
_surrogate_escapes = re.compile('[\ud800-\udfff]')



def _replace_undecodable(s: str) -> str:
    # As Python 2's 'replace' decoding: the results are stored and go into
    # mail headers, where a surrogate cannot be encoded.
    return _surrogate_escapes.sub('\ufffd', s)


# Utilities to canonicalize a string, which means un-HTML-ifying the string to
# produce text.  Undecodable bytes become U+FFFD.
def canonstr(s: str | bytes, lang: str | None = None) -> str:
    if isinstance(s, bytes):
        # We want the default fallback to be iso-8859-1 even if the language
        # is English (us-ascii).  This seems like a practical compromise so
        # that non-ASCII characters in names can be used in English lists w/o
        # having to change the global charset for English from us-ascii (which
        # I superstitiously think may have unintended consequences).
        if lang is None:
            charset = 'iso-8859-1'
        else:
            charset = GetCharSet(lang)
            if charset == 'us-ascii':
                charset = 'iso-8859-1'
        s = s.decode(charset, 'replace')
    else:
        s = _replace_undecodable(s)
    newparts = []
    parts = re.split(r'&(?P<ref>[^;]+);', s)
    def appchr(i: int) -> None:
        newparts.append(chr(i))
    while True:
        newparts.append(parts.pop(0))
        if not parts:
            break
        ref = parts.pop(0)
        if ref.startswith('#'):
            try:
                appchr(_charref(ref[1:]))
            except ValueError:
                # Non-convertable, stick with what we got
                newparts.append('&'+ref+';')
        else:
            c = _entitydefs.get(ref, '?')
            if c.startswith('#') and c.endswith(';'):
                appchr(int(ref[1:-1]))
            else:
                newparts.append(c)
    return EMPTYSTRING.join(newparts)


# The opposite of canonstr() -- sorta.  I.e. it checks that s can be encoded in
# the charset of the given language, which is the character set that the page
# will be rendered in, and failing that, replaces all non-ASCII characters with
# their html references.  It returns text.
def uncanonstr(s: str | bytes | None, lang: str | None = None) -> str:
    if s is None:
        s = ''
    if lang is None:
        charset = 'us-ascii'
    else:
        charset = GetCharSet(lang)
    if isinstance(s, bytes):
        s = s.decode(charset, 'surrogateescape')
    # See if the string contains characters only in the desired character
    # set.  If so, return it unchanged.
    try:
        s.encode(charset)
        return s
    except UnicodeError:
        # Nope, it contains funny characters, so html-ref it
        return uquote(s)


def uquote(s: str | bytes) -> str:
    if isinstance(s, bytes):
        # One reference for each byte.
        s = s.decode('iso-8859-1')
    a = []
    for c in s:
        o = ord(c)
        if 0xdc80 <= o <= 0xdcff:
            # A surrogate escape stands for the byte it holds.
            o -= 0xdc00
        if o > 127:
            a.append('&#%3d;' % o)
        else:
            a.append(c)
    return EMPTYSTRING.join(a)


# Line breaks as splitlines() of a byte string saw them; str.splitlines() also
# breaks at \v, \f, \x1c-\x1e, \x85, \u2028 and \u2029.
_linebreaks = re.compile(r'\r\n?|\n')

def oneline(s: str | bytes, cset: str) -> str:
    # Decode header string in one line and convert into specified charset.
    # Decoded text holds only characters of cset, with '?' for those that
    # cset lacks; a header returned as it is may hold others.
    if isinstance(s, bytes):
        try:
            s = s.decode(cset, 'surrogateescape')
        except LookupError:
            s = s.decode('us-ascii', 'surrogateescape')  # type: ignore[union-attr]
    try:
        if not s.isascii():
            # Raw 8-bit text in a header: not decodable as us-ascii.
            raise UnicodeError
        h = email.header.make_header(email.header.decode_header(s))
        line = EMPTYSTRING.join(str(h).splitlines())
        return line.encode(cset, 'replace').decode(cset)
    except (LookupError, UnicodeError, ValueError, HeaderParseError):
        # possibly charset problem. return with undecoded string in one line.
        return _linebreaks.sub('', s)



# Outgoing text: one encoding rule, which never raises, for every edge.



def _is_surrogate_escape(c: str) -> bool:
    return '\udc80' <= c <= '\udcff'



def _encode_errors(exc: UnicodeError, html: bool) -> tuple[str | bytes, int]:
    if not isinstance(exc, UnicodeEncodeError):
        raise exc
    text = exc.object
    i = exc.start
    if _is_surrogate_escape(text[i]):
        # A run of surrogate escapes: the bytes they stand for.
        while i < exc.end and _is_surrogate_escape(text[i]):
            i += 1
        return bytes([ord(c) - 0xdc00 for c in text[exc.start:i]]), i
    # A run of characters the charset cannot hold.  The codec encodes the
    # replacement, so that a stateful codec (iso-2022-jp) shifts back to
    # ASCII first.
    chars = []
    while i < exc.end and not _is_surrogate_escape(text[i]):
        c = text[i]
        if html and not '\ud800' <= c <= '\udfff':
            chars.append('&#%d;' % ord(c))
        else:
            chars.append('?')
        i += 1
    return ''.join(chars), i

codecs.register_error('mailman-text', lambda exc: _encode_errors(exc, False))
codecs.register_error('mailman-html', lambda exc: _encode_errors(exc, True))



def encode_text(text: str, charset: str, html: bool = False) -> bytes:
    """Return text encoded in charset for output, never raising.

    A surrogate escape becomes the byte it stands for; a character charset
    cannot hold becomes '?', or with html true a character reference.  The
    rule is also registered as the error handlers 'mailman-text' and
    'mailman-html'.  For a mail body use set_text_payload(), for a header
    make_header_text(), for a terminal reconfigure_terminal().
    """
    if html:
        return text.encode(charset, 'mailman-html')
    return text.encode(charset, 'mailman-text')


_latin1_escapes = dict([(c, 0xdc00 + c) for c in range(0x80, 0x100)])



def form_charset(lang: str) -> str:
    """Return the charset of the list's text that the pages of lang
    post: GetCharSet()'s, ISO-8859-1 for US-ASCII (see page_text())."""
    charset = GetCharSet(lang)
    return 'iso-8859-1' if charset == 'us-ascii' else charset



def page_text(value: Any, lang: str) -> Any:
    """Return value, text of a list in the language lang (or lists and
    tuples of such text), as a page of the list carries it.

    The pages of a US-ASCII language carry the 8-bit characters of the
    list's text as their ISO-8859-1 bytes, which is what a browser posted
    from such a page and what 2.1.39 wrote back into it: they become
    surrogate escapes, which encode_text() writes as those bytes and not
    as character references.  Other text is returned as it is.
    """
    try:
        if mm_cfg.LC_DESCRIPTIONS[lang][1] != 'us-ascii':
            return value
    except (KeyError, IndexError, TypeError):
        return value
    return _escape_latin1(value)



def _escape_latin1(value: Any) -> Any:
    if isinstance(value, str):
        return value.translate(_latin1_escapes)
    if isinstance(value, (list, tuple)):
        return type(value)([_escape_latin1(v) for v in value])
    return value



def _charset_bytes(text: str, charset: email.charset.Charset) -> bytes:
    # text encoded in the output charset of an email.charset.Charset.  Where
    # the input charset differs (euc-jp, which goes out as iso-2022-jp),
    # raw bytes in text are taken to be in the input charset, as Python 2
    # converted byte strings from it; bytes that do not decode in it
    # become '?', since the output charset is 7bit.
    incodec = charset.input_codec or 'us-ascii'
    outcodec = charset.output_codec or 'us-ascii'
    if incodec != outcodec:
        text = encode_text(text, incodec).decode(incodec, 'replace')
    return encode_text(text, outcodec)


# Python 2.7's email.quoprimime.body_encode(): what must be quoted, and how
# a line is wrapped.  Python 3's encoder differs: it quotes whitespace at
# the end of a line (=20) where Python 2 wrote it followed by a soft line
# break, and wraps long lines at other places.
_qp_quoted = re.compile('[^ !-<>-~\t]')
_qp_eols = re.compile('\r\n|\r|\n')



def _qp_body_encode(data: bytes, maxlinelen: int = 76, eol: str = '\n') -> str:
    # data is bytes; the result is ASCII text.  Line ends of any kind
    # become eol (Python 2 first made them CRLF with fix_eols()).
    if not data:
        return ''
    body = _qp_eols.sub('\r\n', data.decode('latin-1'))
    encoded_body = []
    # str.splitlines() would also break at other characters.
    parts = body.split('\r\n')
    lines = [part + '\r\n' for part in parts[:-1]]
    if parts[-1]:
        lines.append(parts[-1])
    for lineno, rawline in enumerate(lines):
        line = rawline[:-2] if rawline.endswith('\r\n') else rawline
        encoded_line = ''
        prev = None
        linelen = len(line)
        for j, c in enumerate(line):
            prev = c
            if _qp_quoted.match(c):
                c = '=%02X' % ord(c)
            elif j + 1 == linelen:
                # Whitespace at the end of the line is written below.
                if c not in ' \t':
                    encoded_line += c
                continue
            if len(encoded_line) + len(c) >= maxlinelen:
                encoded_body.append(encoded_line + '=' + eol)
                encoded_line = ''
            encoded_line += c
        if prev and prev in ' \t':
            if lineno + 1 == len(lines):
                # Whitespace at the end of the body is quoted.
                prev = '=%02X' % ord(prev)
                if len(encoded_line) + len(prev) > maxlinelen:
                    encoded_body.append(encoded_line + '=' + eol + prev)
                else:
                    encoded_body.append(encoded_line + prev)
            else:
                encoded_body.append(encoded_line + prev + '=' + eol)
            encoded_line = ''
        if rawline.endswith('\r\n'):
            encoded_body.append(encoded_line + eol)
        else:
            encoded_body.append(encoded_line)
    return ''.join(encoded_body)



def set_bytes_payload(msg: email.message.Message, data: bytes,
                      charset: email.charset.Charset | str) -> None:
    """msg.set_payload(data, charset) as Python 2 did it for bytes data,
    already in the output charset of charset.
    """
    if not isinstance(charset, email.charset.Charset):
        charset = email.charset.Charset(charset)
    msg.set_payload(data, charset)
    if charset.body_encoding == email.charset.QP and data:
        msg.set_payload(_qp_body_encode(data))



def set_text_payload(msg: email.message.Message, text: str,
                     charset: email.charset.Charset | str) -> None:
    """msg.set_payload(text, charset), encoding by encode_text()'s rule
    instead of raising.
    """
    if not isinstance(charset, email.charset.Charset):
        charset = email.charset.Charset(charset)
    set_bytes_payload(msg, _charset_bytes(text, charset), charset)



def make_header_text(text: str, charset: email.charset.Charset | str,
                     header_name: str | None = None, maxlinelen: int = 76,
                     continuation_ws: str = ' ') -> email.header.Header:
    """email.header.Header(text, charset), which would raise on flattening
    for a character charset cannot hold; such characters become '?'.

    A surrogate escape is written as its byte in a us-ascii header, as
    Python 2 did, and becomes '?' in an encoded word.
    """
    if not isinstance(charset, email.charset.Charset):
        charset = email.charset.Charset(charset)
    outcodec = charset.output_codec or 'us-ascii'
    text = _charset_bytes(text, charset).decode(outcodec, 'surrogateescape')
    if charset.header_encoding is not None:
        text = _surrogate_escapes.sub('?', text)
    # errors='replace' keeps Header() from switching a us-ascii header with
    # raw bytes to utf-8; text holds nothing else that charset cannot hold.
    return email.header.Header(text, charset, maxlinelen=maxlinelen,
                               header_name=header_name,
                               continuation_ws=continuation_ws,
                               errors='replace')



def reconfigure_terminal(*streams: TextIO) -> None:
    """Make text streams (default stdout and stderr) write by
    encode_text()'s rule.  Call it once where a tool starts.
    """
    if not streams:
        streams = (sys.stdout, sys.stderr)
    for stream in streams:
        if hasattr(stream, 'reconfigure') and stream.encoding:
            stream.reconfigure(errors='mailman-text')


def strip_verbose_pattern(pattern: str) -> str:
    # Remove white space and comments from a verbose pattern and return a
    # non-verbose, equivalent pattern.  Replace CR and NL in the result
    # with '\\r' and '\\n' respectively to avoid multi-line results.
    if not isinstance(pattern, str):
        return pattern
    newpattern = ''
    i = 0
    inclass = False
    skiptoeol = False
    copynext = False
    while i < len(pattern):
        c = pattern[i]
        if copynext:
            if c == NL:
                newpattern += '\\n'
            elif c == CR:
                newpattern += '\\r'
            else:
                newpattern += c
            copynext = False
        elif skiptoeol:
            if c == NL:
                skiptoeol = False
        elif c == '#' and not inclass:
            skiptoeol = True
        elif c == '[' and not inclass:
            inclass = True
            newpattern += c
            copynext = True
        elif c == ']' and inclass:
            inclass = False
            newpattern += c
        elif re.search(r'\s', c, re.ASCII):
            if inclass:
                if c == NL:
                    newpattern += '\\n'
                elif c == CR:
                    newpattern += '\\r'
                else:
                    newpattern += c
        elif c == '\\' and not inclass:
            newpattern += c
            copynext = True
        else:
            if c == NL:
                newpattern += '\\n'
            elif c == CR:
                newpattern += '\\r'
            else:
                newpattern += c
        i += 1
    return newpattern


# Patterns and functions to flag possible XSS attacks in HTML.
# This list is compiled from information at http://ha.ckers.org/xss.html,
# http://www.quirksmode.org/js/events_compinfo.html,
# http://www.htmlref.com/reference/appa/events1.htm,
# http://lxr.mozilla.org/mozilla/source/content/events/src/nsDOMEvent.cpp#59,
# http://www.w3.org/TR/DOM-Level-2-Events/events.html and
# http://www.xulplanet.com/references/elemref/ref_EventHandlers.html
# Many thanks are due to Moritz Naumann for his assistance with this.
_badwords = [
    '<i?frame',
    # Kludge to allow the specific tag that's in the options.html template.
    '<link(?! rel="SHORTCUT ICON" href="<mm-favicon>">)',
    '<meta',
    '<object',
    '<script',
    '@keyframes',
    r'\bj(?:ava)?script\b',
    r'\bvbs(?:cript)?\b',
    r'\bdomactivate\b',
    r'\bdomattrmodified\b',
    r'\bdomcharacterdatamodified\b',
    r'\bdomfocus(?:in|out)\b',
    r'\bdommenuitem(?:in)?active\b',
    r'\bdommousescroll\b',
    r'\bdomnodeinserted(?:intodocument)?\b',
    r'\bdomnoderemoved(?:fromdocument)?\b',
    r'\bdomsubtreemodified\b',
    r'\bfscommand\b',
    r'\bonabort\b',
    r'\bon(?:de)?activate\b',
    r'\bon(?:after|before)print\b',
    r'\bon(?:after|before)update\b',
    r'\b(?:on)?animation(?:end|iteration|start)\b',
    r'\bonbefore(?:(?:de)?activate|copy|cut|editfocus|paste)\b',
    r'\bonbeforeunload\b',
    r'\bonbegin\b',
    r'\bonblur\b',
    r'\bonbounce\b',
    r'\bonbroadcast\b',
    r'\boncanplay(?:through)?\b',
    r'\bon(?:cell)?change\b',
    r'\boncheckboxstatechange\b',
    r'\bon(?:dbl)?click\b',
    r'\bonclose\b',
    r'\boncommand(?:update)?\b',
    r'\boncomposition(?:end|start)\b',
    r'\boncontextmenu\b',
    r'\boncontrolselect\b',
    r'\boncopy\b',
    r'\boncut\b',
    r'\bondataavailable\b',
    r'\bondataset(?:changed|complete)\b',
    r'\bondrag(?:drop|end|enter|exit|gesture|leave|over)?\b',
    r'\bondragstart\b',
    r'\bondrop\b',
    r'\bondurationchange\b',
    r'\bonemptied\b',
    r'\bonend(?:ed)?\b',
    r'\bonerror(?:update)?\b',
    r'\bonfilterchange\b',
    r'\bonfinish\b',
    r'\bonfocus(?:in|out)?\b',
    r'\bonhashchange\b',
    r'\bonhelp\b',
    r'\boninput\b',
    r'\bonkey(?:up|down|press)\b',
    r'\bonlayoutcomplete\b',
    r'\bon(?:un)?load\b',
    r'\bonloaded(?:meta)?data\b',
    r'\bonloadstart\b',
    r'\bonlosecapture\b',
    r'\bonmedia(?:complete|error)\b',
    r'\bonmessage\b',
    r'\bonmouse(?:down|enter|leave|move|out|over|up|wheel)\b',
    r'\bonmove(?:end|start)?\b',
    r'\bon(?:off|on)line\b',
    r'\bonopen\b',
    r'\bonoutofsync\b',
    r'\bonoverflow(?:changed)?\b',
    r'\bonpage(?:hide|show)\b',
    r'\bonpaint\b',
    r'\bonpaste\b',
    r'\bonpause\b',
    r'\bonplay(?:ing)?\b',
    r'\bonpopstate\b',
    r'\bonpopup(?:hidden|hiding|showing|shown)\b',
    r'\bonprogress\b',
    r'\bonpropertychange\b',
    r'\bonradiostatechange\b',
    r'\bonratechange\b',
    r'\bonreadystatechange\b',
    r'\bonrepeat\b',
    r'\bonreset\b',
    r'\bonresize(?:end|start)?\b',
    r'\bonresume\b',
    r'\bonreverse\b',
    r'\bonrow(?:delete|enter|exit|inserted)\b',
    r'\bonrows(?:delete|enter|inserted)\b',
    r'\bonscroll\b',
    r'\bonsearch\b',
    r'\bonseek(?:ed|ing)?\b',
    r'\bonselect(?:start)?\b',
    r'\bonselectionchange\b',
    r'\bonshow\b',
    r'\bonstart\b',
    r'\bonstalled\b',
    r'\bonstop\b',
    r'\bonstorage\b',
    r'\bonsubmit\b',
    r'\bonsuspend\b',
    r'\bonsync(?:from|to)preference\b',
    r'\bonsyncrestored\b',
    r'\bontext\b',
    r'\bontime(?:error|update)\b',
    r'\bontoggle\b',
    r'\bontouch(?:cancel|end|move|start)\b',
    r'\bontrackchange\b',
    r'\b(?:on)?transitionend\b',
    r'\bonunderflow\b',
    r'\bonurlflip\b',
    r'\bonvolumechange\b',
    r'\bonwaiting\b',
    r'\bonwheel\b',
    r'\bseeksegmenttime\b',
    r'\bsvgabort\b',
    r'\bsvgerror\b',
    r'\bsvgload\b',
    r'\bsvgresize\b',
    r'\bsvgscroll\b',
    r'\bsvgunload\b',
    r'\bsvgzoom\b',
    ]


# This is the actual re to look for the above patterns.  re.ASCII keeps \b
# and the case folding to ASCII, as for the byte strings this was written
# for: a non-ASCII letter before a word is a word boundary.
_badhtml = re.compile('|'.join(_badwords), re.IGNORECASE | re.ASCII)
# This is used to filter non-printable us-ascii characters, some of which
# can be used to break words to avoid recognition.  \udc80-\udc9f are the
# bytes \200-\237 that are not valid in the page's charset, kept as
# surrogate escapes, which Python 2 filtered as bytes.
_filterchars = re.compile(
    '[\000-\011\013\014\016-\037\177-\237\udc80-\udc9f]')
# This is used to recognize '&#' and '%xx' strings for _translate which
# translates them to characters
_encodedchars = re.compile('(&#[0-9]+;?)|(&#x[0-9a-f]+;?)|(%[0-9a-f]{2})',
                           re.IGNORECASE)


def _translate(mo: re.Match[str]) -> str:
    """Translate &#... and %xx encodings into the encoded character."""
    match = mo.group().lower().strip('&#;')
    try:
        if match.startswith('x') or match.startswith('%'):
            val = int(match[1:], 16)
        else:
            val = int(match, 10)
    except ValueError:
        return ''
    if val < 256:
        return chr(val)
    else:
        return ''


def suspiciousHTML(html: str) -> bool:
    """Check HTML string for various tags, script language names and
    'onxxx' actions that can be used in XSS attacks.
    Currently, this a very simple minded test.  It just looks for
    patterns without analyzing context.  Thus, it potentially flags lots
    of benign stuff.
    Returns True if anything suspicious found, False otherwise.
    """

    if _badhtml.search(_filterchars.sub(
                       '', _encodedchars.sub(_translate, html))):
        return True
    else:
        return False


# The next functions read data from
# https://publicsuffix.org/list/public_suffix_list.dat and implement the
# algorithm at https://publicsuffix.org/list/ to find the "Organizational
# Domain corresponding to a From: domain.

s_dict: dict[str, bool] = {}

def get_suffixes(url: str | None) -> None:
    """This loads and parses the data from the url argument into s_dict for
    use by get_org_dom."""
    global s_dict
    if s_dict:
        return
    if not url:
        return
    try:
        d = urllib.request.urlopen(url)
    except urllib.error.URLError as e:
        syslog('error',
               'Unable to retrieve data from %s: %s',
               url, e)
        return
    try:
        lines = d.readlines()
    finally:
        d.close()
    for line in lines:
        # The list is UTF-8.
        line = line.decode('utf-8', 'surrogateescape')
        if not line.strip() or line.startswith(' ') or line.startswith('//'):
            continue
        line = re.sub(' .*', '', line.strip())
        if not line:
            continue
        parts = lower_ascii(line).split('.')
        if parts[0].startswith('!'):
            exc = True
            parts = [parts[0][1:]] + parts[1:]
        else:
            exc = False
        parts.reverse()
        k = '.'.join(parts)
        s_dict[k] = exc

def _get_dom(d: list[str], l: int) -> str:
    """A helper to get a domain name consisting of the first l+1 labels
    in d."""
    dom = d[:min(l+1, len(d))]
    dom.reverse()
    return '.'.join(dom)

def get_org_dom(domain: str) -> str:
    """Given a domain name, this returns the corresponding Organizational
    Domain which may be the same as the input."""
    global s_dict
    if not s_dict:
        get_suffixes(mm_cfg.DMARC_ORGANIZATIONAL_DOMAIN_DATA_URL)
    hits = []
    d = lower_ascii(domain).split('.')
    d.reverse()
    for k in s_dict.keys():
        ks = k.split('.')
        if len(d) >= len(ks):
            for i in range(len(ks)-1):
                if d[i] != ks[i] and ks[i] != '*':
                    break
            else:
                if d[len(ks)-1] == ks[-1] or ks[-1] == '*':
                    hits.append(k)
    if not hits:
        return _get_dom(d, 1)
    l = 0
    for k in hits:
        if s_dict[k]:
            # It's an exception
            return _get_dom(d, len(k.split('.'))-1)
        if len(k.split('.')) > l:
            l = len(k.split('.'))
    return _get_dom(d, l)



def _resolver() -> dns.resolver.Resolver:
    # Behave as dnspython 1's query() with resolve(..., search=True):
    # ignore "options ndots" of resolv.conf, and its 30 second lifetime.
    resolver = dns.resolver.Resolver()
    resolver.ndots = 1
    resolver.lifetime = 30.0
    return resolver


# This takes an email address, and returns True if DMARC policy is p=reject
# or possibly quarantine.
def IsDMARCProhibited(mlist: MailList, email: str) -> bool:
    if not dns_resolver:
        # This is a problem; log it.
        syslog('error',
            'DNS lookup for dmarc_moderation_action for list %s not available',
            mlist.real_name)
        return False

    email = lower_ascii(email)
    # Scan from the right in case quoted local part has an '@'.
    at_sign = email.rfind('@')
    if at_sign < 1:
        return False
    f_dom = email[at_sign+1:]
    x = _DMARCProhibited(mlist, email, '_dmarc.' + f_dom)
    if x != 'continue':
        return x
    o_dom = get_org_dom(f_dom)
    if o_dom != f_dom:
        x = _DMARCProhibited(mlist, email, '_dmarc.' + o_dom, org=True)
        if x != 'continue':
            return x
    return False

def _DMARCProhibited(mlist: MailList, email: str, dmarc_domain: str,
                     org: bool = False) -> bool | Literal['continue']:

    try:
        resolver = _resolver()
        resolver.timeout = float(mm_cfg.DMARC_RESOLVER_TIMEOUT)
        resolver.lifetime = float(mm_cfg.DMARC_RESOLVER_LIFETIME)
        txt_recs = resolver.resolve(dmarc_domain, dns.rdatatype.TXT,
                                    search=True)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return 'continue'
    except (dns.resolver.NoNameservers):
        syslog('error',
               'DNSException: No Nameservers available for %s (%s)',
               email, dmarc_domain)
        # Typically this means a dnssec validation error.  Clients that don't
        # perform validation *may* successfully see a _dmarc RR whereas a
        # validating mailman server won't see the _dmarc RR.  We should
        # mitigate this email to be safe.
        return True
    except DNSException as e:
        syslog('error',
               'DNSException: Unable to query DMARC policy for %s (%s). %s',
               email, dmarc_domain, e.__doc__)
        # While we can't be sure what caused the error, there is potentially
        # a DMARC policy record that we missed and that a receiver of the mail
        # might see.  Thus, we should err on the side of caution and mitigate.
        return True
    else:
        # Be as robust as possible in parsing the result.
        results_by_name: dict[str, list[str]] = {}
        cnames: dict[str, str] = {}
        want_names = set([dmarc_domain + '.'])
        for txt_rec in txt_recs.response.answer:
            # Don't be fooled by an answer with uppercase in the name.
            name = lower_ascii(txt_rec.name.to_text())
            # Only the first record of each rrset is read.
            first = next(iter(txt_rec))
            if txt_rec.rdtype == dns.rdatatype.CNAME:
                cnames[name] = (
                    first.target.to_text())
            if txt_rec.rdtype != dns.rdatatype.TXT:
                continue
            # The strings of a TXT record are bytes.  Those that are not
            # UTF-8 are kept as surrogate escapes.
            results_by_name.setdefault(name, []).append(
                b''.join(first.strings).decode('utf-8', 'surrogateescape'))
        expands = list(want_names)
        seen = set(expands)
        while expands:
            item = expands.pop(0)
            if item in cnames:
                if cnames[item] in seen:
                    continue # cname loop
                expands.append(cnames[item])
                seen.add(cnames[item])
                want_names.add(cnames[item])
                want_names.discard(item)

        if len(want_names) != 1:
            syslog('error',
                   """multiple DMARC entries in results for %s,
                   processing each to be strict""",
                   dmarc_domain)
        for name in want_names:
            if name not in results_by_name:
                continue
            dmarcs = list(filter(lambda n: n.startswith('v=DMARC1;'),
                                 results_by_name[name]))
            if len(dmarcs) == 0:
                return 'continue'
            if len(dmarcs) > 1:
                syslog('error',
                       """RRset of TXT records for %s has %d v=DMARC1 entries;
                       ignoring them per RFC 7849""",
                        dmarc_domain, len(dmarcs))
                return False
            for entry in dmarcs:
                # re.ASCII: a tag value is ASCII, as \w was for bytes.
                mo = re.search(r'\bsp=(\w*)\b', entry,
                               re.IGNORECASE | re.ASCII)
                if org and mo:
                    policy = mo.group(1).lower()
                else:
                    mo = re.search(r'\bp=(\w*)\b', entry,
                                   re.IGNORECASE | re.ASCII)
                    if mo:
                        policy = mo.group(1).lower()
                    else:
                        continue
                if policy == 'reject':
                    syslog('vette',
                      '%s: DMARC lookup for %s (%s) found p=reject in %s = %s',
                      mlist.real_name,  email, dmarc_domain, name, entry)
                    return True

                if (mlist.dmarc_quarantine_moderation_action and
                    policy == 'quarantine'):
                    syslog('vette',
                  '%s: DMARC lookup for %s (%s) found p=quarantine in %s = %s',
                          mlist.real_name,  email, dmarc_domain, name, entry)
                    return True

                if (mlist.dmarc_none_moderation_action and
                    mlist.dmarc_quarantine_moderation_action and
                    mlist.dmarc_moderation_action in (1, 2) and
                    policy == 'none'):
                    syslog('vette',
                  '%s: DMARC lookup for %s (%s) found p=none in %s = %s',
                          mlist.real_name,  email, dmarc_domain, name, entry)
                    return True

    return False


# Check a known list in order to auto-moderate verbose members
# dictionary to remember recent posts.
recentMemberPostings: dict[str, list[float]] = {}
# counter of times through
clean_count = 0
def IsVerboseMember(mlist: MailList, email: str) -> bool:
    """For lists that request it, we keep track of recent posts by address.
A message from an address to a list, if the list requests it, is remembered
for a specified time whether or not the address is a list member, and if the
address is a member and the member is over the threshold for the list, that
fact is returned."""

    global clean_count

    if mlist.member_verbosity_threshold == 0:
        return False

    email = lower_ascii(email)

    now = time.time()
    recentMemberPostings.setdefault(email,[]).append(now +
                                       float(mlist.member_verbosity_interval)
                                   )
    x = list(range(len(recentMemberPostings[email])))
    x.reverse()
    for i in x:
        if recentMemberPostings[email][i] < now:
            del recentMemberPostings[email][i]

    clean_count += 1
    if clean_count >= mm_cfg.VERBOSE_CLEAN_LIMIT:
        clean_count = 0
        for addr in list(recentMemberPostings.keys()):
            x = list(range(len(recentMemberPostings[addr])))
            x.reverse()
            for i in x:
                if recentMemberPostings[addr][i] < now:
                    del recentMemberPostings[addr][i]
            if not recentMemberPostings[addr]:
                del recentMemberPostings[addr]
    if not mlist.isMember(email):
        return False
    return (len(recentMemberPostings.get(email, [])) >
                mlist.member_verbosity_threshold
           )


def check_eq_domains(email: str, domains_list: str) -> list[str]:
    """The arguments are an email address and a string representing a
    list of lists in a form like 'a,b,c;1,2' representing [['a', 'b',
    'c'],['1', '2']].  The inner lists are domains which are
    equivalent in some sense.  The return is an empty list or a list
    of email addresses equivalent to the first argument.
    For example, given

    email = 'user@me.com'
    domains_list = '''domain1, domain2; mac.com, me.com, icloud.com;
                   domaina, domainb
                   '''

    check_eq_domains(email, domains_list) will return
    ['user@mac.com', 'user@icloud.com']
    """
    if not domains_list:
        return []
    try:
        local, domain = email.rsplit('@', 1)
    except ValueError:
        return []
    domain = lower_ascii(domain)
    domains_list = lower_ascii(re.sub(r'\s', '', domains_list, flags=re.ASCII))
    domains = domains_list.split(';')
    eq_lists = []
    for d in domains:
        eq_lists.append(d.split(','))
    for domains in eq_lists:
        if domain in domains:
            return [local + '@' + x for x in domains if x != domain]
    return []


def _invert_xml(mo: re.Match[str]) -> str:
    # This is used with re.sub below to convert XML char refs and textual \u
    # escapes to characters.
    try:
        if mo.group(1)[:1] == '#':
            i = int(mo.group(1)[1:])
        elif mo.group(1)[:1].lower() == 'u':
            i = int(mo.group(1)[1:], 16)
        else:
            return '\ufffd'
        if not 0 <= i <= 0x10ffff or 0xd800 <= i <= 0xdfff:
            # Out of range, or a surrogate, which in text would stand for
            # an undecodable byte.
            return '\ufffd'
        return chr(i)
    except ValueError:
        # Value is out of range.  Return the unicode replace character.
        return '\ufffd'


def xml_to_unicode(s: str | bytes, cset: str) -> str:
    r"""This converts a string s, encoded in cset, to text with translation
    of XML character references and textual \uxxxx escapes.  It is more or less
    the inverse of str.encode(cset, errors='xmlcharrefreplace').  It is
    similar to canonstr above except for replacing invalid refs with the
    unicode replace character and recognizing \u escapes.  Undecodable
    bytes become U+FFFD.
    """
    if isinstance(s, bytes):
        s = s.decode(cset, 'replace')
    else:
        s = _replace_undecodable(s)
    us = re.sub('&(#[0-9]+);', _invert_xml, s)
    us = re.sub('(?i)\\\\(u[a-f0-9]{4})', _invert_xml, us)
    return us

def banned_ip(ip: str) -> bool:
    if not dns_resolver:
        return False
    if have_ipaddress:
        try:
            if isinstance(ip, bytes):
                ip = ip.decode('us-ascii', 'replace')
            ptr = ipaddress.ip_address(ip).reverse_pointer
        except ValueError:
            return False
        lookup = '{0}.zen.spamhaus.org'.format('.'.join(ptr.split('.')[:-2]))
    else:
        parts = ip.split('.')
        if len(parts) != 4:
            return False
        lookup = '{0}.{1}.{2}.{3}.zen.spamhaus.org'.format(parts[3],
                                                           parts[2],
                                                           parts[1],
                                                           parts[0])
    resolver = _resolver()
    try:
        ans = resolver.resolve(lookup, dns.rdatatype.A, search=True)
    except DNSException:
        return False
    if not ans:
        return False
    assert ans.rrset is not None
    text = ans.rrset.to_text()
    if re.search(r'127\.0\.0\.[2-7]$', text, re.MULTILINE):
        return True
    return False

def banned_domain(email: str) -> bool:
    if not dns_resolver:
        return False

    email = lower_ascii(email)
    user, domain = ParseEmail(email)

    lookup = '%s.dbl.spamhaus.org' % (domain)

    resolver = _resolver()
    try:
        ans = resolver.resolve(lookup, dns.rdatatype.A, search=True)
    except DNSException:
        return False
    if not ans:
        return False
    assert ans.rrset is not None
    text = ans.rrset.to_text()
    if re.search(r'127\.0\.1\.\d{1,3}$', text, re.MULTILINE):
        if not re.search(r'127\.0\.1\.255$', text, re.MULTILINE):
            return True
    return False


def captcha_display(mlist: MailList, lang: str,
                    captchas: dict[str, list[tuple[str, str]]]
                    ) -> tuple[str, str, str]:
    """Returns a CAPTCHA question, the HTML for the answer box, and
    the data to be put into the CSRF token"""
    if not lang in captchas:
        lang = 'en'
    entries = captchas[lang]
    idx = random.randrange(len(entries))
    question = entries[idx][0]
    box_html = mlist.FormatBox('captcha_answer', size=30)
    # Remember to encode the language in the index so that we can get it out
    # again!
    return (websafe(question), box_html, lang + "-" + str(idx))

def captcha_verify(idx: str, given_answer: str,
                   captchas: dict[str, list[tuple[str, str]]]
                   ) -> re.Match[str] | bool | None:
    try:
        (lang, num) = idx.split("-")
        i = int(num)
    except ValueError:
        return False
    if not lang in captchas:
        return False
    entries = captchas[lang]
    if not i in range(len(entries)):
        return False
    # Check the given answer.
    # We append a `$` to emulate `re.fullmatch`.
    correct_answer_pattern = entries[i][1] + "$"
    return re.match(correct_answer_pattern, given_answer)
