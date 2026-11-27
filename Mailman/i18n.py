# Copyright (C) 2000-2018 by the Free Software Foundation, Inc.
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

from __future__ import annotations

import ast
import sys
import time
import struct
import locale
import gettext
from typing import TYPE_CHECKING, Any, overload

if TYPE_CHECKING:
    from gettext import _TranslationsReader

from Mailman import mm_cfg
from Mailman.SafeDict import SafeDict
from Mailman.Logging.Syslog import syslog

# Set by set_language() below, when the module is imported.
_translation: gettext.NullTranslations = None  # type: ignore[assignment]


# See "The Format of GNU MO Files" in the GNU gettext manual.
MO_MAGIC_LE = 0x950412de
MO_MAGIC_BE = 0xde120495
MO_MAJOR_VERSIONS = (0, 1)



class _Translations(gettext.NullTranslations):
    """A GNU message catalog whose texts are decoded without loss.

    gettext.GNUTranslations refuses catalogs with a non-UTF-8 header or
    with bytes invalid in their charset, as several of ours have; here
    everything is decoded in the catalog's charset with surrogateescape.
    No plural forms or contexts: Mailman uses neither.
    """

    def _parse(self, fp: _TranslationsReader) -> None:
        filename = getattr(fp, 'name', '')
        buf = fp.read()
        buflen = len(buf)
        magic = struct.unpack('<I', buf[:4])[0]
        if magic == MO_MAGIC_LE:
            order = '<'
        elif magic == MO_MAGIC_BE:
            order = '>'
        else:
            raise OSError(0, 'Bad magic number', filename)
        version, msgcount, masteridx, transidx = struct.unpack(
            order + '4I', buf[4:20])
        if version >> 16 not in MO_MAJOR_VERSIONS:
            raise OSError(0, 'Bad version number ' + str(version >> 16),
                          filename)
        entries = []
        for i in range(msgcount):
            mlen, moff = struct.unpack(order + 'II',
                                       buf[masteridx:masteridx+8])
            tlen, toff = struct.unpack(order + 'II',
                                       buf[transidx:transidx+8])
            if moff + mlen >= buflen or toff + tlen >= buflen:
                raise OSError(0, 'File is corrupt', filename)
            entries.append((buf[moff:moff+mlen], buf[toff:toff+tlen]))
            masteridx += 8
            transidx += 8
        self.mm_info: dict[str, str] = {}
        self.mm_charset: str | None = None
        for msg, tmsg in entries:
            if msg == b'':
                self.mm_read_header(tmsg)
        charset = self.mm_charset or 'ascii'

        def decode(b: bytes) -> str:
            return str(b, charset, 'surrogateescape')

        self.mm_catalog: dict[str, str]
        self.mm_catalog = catalog = {}
        for msg, tmsg in entries:
            catalog[decode(msg)] = decode(tmsg)

    def mm_read_header(self, tmsg: bytes) -> None:
        charset = 'ascii'
        for b_item in tmsg.split(b'\n'):
            bk, sep, bv = b_item.partition(b':')
            if bk.strip().lower() == b'content-type' and b'charset=' in bv:
                charset = bv.split(b'charset=')[1].strip().decode('ascii')
        lastk = None
        for item in str(tmsg, charset, 'surrogateescape').split('\n'):
            item = item.strip()
            if not item:
                continue
            if item.startswith('#-#-#-#-#') and item.endswith('#-#-#-#-#'):
                continue
            k = v = None
            if ':' in item:
                k, v = item.split(':', 1)
                k = k.strip().lower()
                v = v.strip()
                self.mm_info[k] = v
                lastk = k
            elif lastk:
                self.mm_info[lastk] += '\n' + item
            if k == 'content-type':
                assert v is not None
                self.mm_charset = v.split('charset=')[1]

    def gettext(self, message: str) -> str:
        try:
            return self.mm_catalog[message]
        except KeyError:
            return gettext.NullTranslations.gettext(self, message)

    def info(self) -> dict[str, str]:
        return self.mm_info

    def charset(self) -> str | None:
        # The charset the texts go out in (see Utils.GetCharSet()).
        from Mailman import Utils
        if self.mm_charset is None:
            return None
        return Utils.output_charset(self.mm_charset)


def _get_ctype_charset() -> str:
    old = locale.setlocale(locale.LC_CTYPE, '')
    charset = locale.nl_langinfo(locale.CODESET)
    locale.setlocale(locale.LC_CTYPE, old)
    return charset

_ctype_charset: str | None
if not mm_cfg.DISABLE_COMMAND_LOCALE_CSET:
    _ctype_charset = _get_ctype_charset()
else:
    _ctype_charset = None



def set_language(language: str | None = None) -> None:
    global _translation
    if language is not None:
        languages = [language]
    else:
        languages = None
    try:
        _translation = gettext.translation('mailman', mm_cfg.MESSAGES_DIR,
                                           languages, class_=_Translations)
    except IOError:
        # The selected language was not installed in messages, so fall back to
        # untranslated English.
        _translation = gettext.NullTranslations()
    # The language's charset, which need not be the catalog's, for _().
    # gettext.translation() returns a copy, so this is per language.
    description = mm_cfg.LC_DESCRIPTIONS.get(language)  # type: ignore[arg-type]
    if description:
        setattr(_translation, 'mm_language_charset', description[1])

def get_translation() -> gettext.NullTranslations:
    return _translation


_docstrings: dict[str, str] = {}



# Typed str: the modules that call it have a docstring.
def docstring(name: str) -> str:
    """Return the docstring of the module called name as its source has it.

    Translate a module docstring with _(docstring(__name__)), not
    _(__doc__): the msgid keeps the source's indentation, which Python
    3.13 strips from __doc__.
    """
    if name in _docstrings:
        return _docstrings[name]
    module = sys.modules[name]
    doc = module.__doc__
    if doc is None:
        return doc  # type: ignore[return-value]
    raw = None
    try:
        source = module.__loader__.get_source(name)  # type: ignore[union-attr]
    except (AttributeError, ImportError, OSError):
        source = None
    try:
        if source is None:
            with open(module.__file__, 'rb') as fp:  # type: ignore[arg-type]
                source = fp.read()
        raw = ast.get_docstring(ast.parse(source), clean=False)
    except (AttributeError, TypeError, OSError, SyntaxError, ValueError):
        pass
    if raw is None:
        syslog('error', 'No source for the docstring of %s, using __doc__',
               name)
        raw = doc
    _docstrings[name] = raw
    return raw

def set_translation(translation: gettext.NullTranslations) -> None:
    global _translation
    _translation = translation


# Set up the global translation based on environment variables.  Mostly used
# for command line scripts.
if _translation is None:
    set_language()



def _(s: str, frame: int = 1) -> str:
    if s == '':
        return s
    assert s
    # Do translation of the given string into the current language, and do
    # Ping-string interpolation into the resulting string.
    #
    # This lets you write something like:
    #
    #     now = time.ctime(time.time())
    #     print _('The current time is: %(now)s')
    #
    # and have it Just Work.  Note that the lookup order for keys in the
    # original string is 1) locals dictionary, 2) globals dictionary.
    #
    # First, get the frame of the caller
    f = sys._getframe(frame)
    # A `safe' dictionary is used so we won't get an exception if there's a
    # missing key in the dictionary.
    dict = SafeDict(f.f_globals.copy())
    dict.update(f.f_locals)
    # Byte string values are decoded in the language's charset, keeping
    # the bytes invalid there as surrogate escapes.
    tns = _translation.gettext(s)
    charset = getattr(_translation, 'mm_language_charset', None)
    if not charset:
        charset = getattr(_translation, 'mm_charset', None) or 'us-ascii'
    for k, v in dict.items():
        if isinstance(v, bytes):
            dict[k] = v.decode(charset, 'surrogateescape')
    try:
        return tns % dict
    except (ValueError, TypeError):
        # Bad interpolation format. Punt.
        return tns



@overload
def tolocale(s: str) -> str: ...
@overload
def tolocale(s: bytes) -> bytes: ...
def tolocale(s: str | bytes) -> str | bytes:
    global _ctype_charset
    if _ctype_charset is None:
        return s
    if isinstance(s, str):
        return s.encode(_ctype_charset, 'replace').decode(_ctype_charset)
    source = _translation.charset ()
    if not source:
        return s
    return str(s, source, 'replace').encode(_ctype_charset, 'replace')

if mm_cfg.DISABLE_COMMAND_LOCALE_CSET:
    C_ = _
else:
    def C_(s: str) -> str:  # type: ignore[misc]
        return tolocale(_(s, 2))

    

def ctime(date: str | float) -> str:
    # Don't make these module globals since we have to do runtime translation
    # of the strings anyway.
    daysofweek = [
        _('Mon'), _('Tue'), _('Wed'), _('Thu'),
        _('Fri'), _('Sat'), _('Sun')
        ]
    months = [
        '',
        _('Jan'), _('Feb'), _('Mar'), _('Apr'), _('May'), _('Jun'),
        _('Jul'), _('Aug'), _('Sep'), _('Oct'), _('Nov'), _('Dec')
        ]

    # The fields of a date given as text are parsed as str, then made int.
    year: Any
    mon: Any
    day: Any
    hh: Any
    mm: Any
    ss: Any
    wday: Any
    tzname = _('Server Local Time')
    if isinstance(date, str):
        try:
            year, mon, day, hh, mm, ss, wday, ydat, dst = time.strptime(date)
            if dst in (0,1):
                tzname = time.tzname[dst]
            else:
                # MAS: No exception but dst = -1 so try
                return ctime(time.mktime((year, mon, day, hh, mm, ss, wday,
                                          ydat, dst)))
        except (ValueError, AttributeError):
            try:
                wday, mon, day, hms, year = date.split()
                hh, mm, ss = hms.split(':')
                year = int(year)
                day = int(day)
                hh = int(hh)
                mm = int(mm)
                ss = int(ss)
            except ValueError:
                return date
            else:
                for i in range(0, 7):
                    wconst = (1999, 1, 1, 0, 0, 0, i, 1, 0)
                    if wday.lower() == time.strftime('%a', wconst).lower():
                        wday = i
                        break
                for i in range(1, 13):
                    mconst = (1999, i, 1, 0, 0, 0, 0, 1, 0)
                    if mon.lower() == time.strftime('%b', mconst).lower():
                        mon = i
                        break
    else:
        year, mon, day, hh, mm, ss, wday, yday, dst = time.localtime(date)
        if dst in (0,1):
            tzname = time.tzname[dst]

    wday = daysofweek[wday]
    mon = months[mon]
    return _('%(wday)s %(mon)s %(day)2i %(hh)02i:%(mm)02i:%(ss)02i '
             '%(tzname)s %(year)04i')
