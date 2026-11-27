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

"""The form data a CGI script was sent: a replacement for the part of
cgi.FieldStorage that Mailman uses.

The data is read and split as bytes, as Python 2's cgi module split it
(the query string at '&' only, a multipart body at its boundary lines,
a part's value its raw body whatever its encoding), and names and values
are decoded with the charset given by set_charset() and
errors='surrogateescape', so that a value written back gives the exact
bytes the browser sent, as with Python 2.  Browsers send a form
in the charset of its page, so a script calls set_charset() with the
charset of that page's language once it knows it; until then us-ascii
does for the fields read before (the language, buttons, tokens).  A part
without a name is ignored; a POST of another content type has no fields
and indexing it raises TypeError, as cgi.FieldStorage did.
"""

from __future__ import annotations

import io
import os
import re
import sys
import urllib.parse
from collections.abc import Callable, Iterator
from typing import IO, TypeVar, overload

from Mailman import Utils

_T = TypeVar('_T')

# A field as read: its name, its value and its file name or None.
_RawField = tuple[bytes, bytes, bytes | None]



def _getenv(name: str) -> bytes | None:
    # The value of an environment variable as the bytes it holds, or None.
    return os.environb.get(name.encode('ascii'))



def _parseparam(s: bytes) -> Iterator[bytes]:
    # The ;-separated parts of a header value (bytes), as Python 2's
    # cgi._parseparam() split them: a ; inside double quotes is kept.
    while s[:1] == b';':
        s = s[1:]
        end = s.find(b';')
        while end > 0 and (s.count(b'"', 0, end)
                           - s.count(b'\\"', 0, end)) % 2:
            end = s.find(b';', end + 1)
        if end < 0:
            end = len(s)
        yield s[:end].strip()
        s = s[end:]



def _parse_header(line: bytes) -> tuple[bytes, dict[bytes, bytes]]:
    # The value of a header and its parameters, as bytes, as Python 2's
    # cgi.parse_header() made them: the names lowercased, double quotes
    # and their backslash escapes removed, nothing decoded (an RFC 2231
    # name*= is just another parameter).
    parts = _parseparam(b';' + line)
    key = next(parts)
    pdict: dict[bytes, bytes] = {}
    for p in parts:
        i = p.find(b'=')
        if i >= 0:
            name = p[:i].strip().lower()
            value = p[i+1:].strip()
            if len(value) >= 2 and value[:1] == value[-1:] == b'"':
                value = value[1:-1]
                value = value.replace(b'\\\\', b'\\').replace(
                    b'\\"', b'"')
            pdict[name] = value
    return key, pdict



def _parse_qs(qs: bytes, keep_blank_values: bool | int) -> list[_RawField]:
    # The (name, value) pairs of a query string, as bytes, as Python 2's
    # urlparse.parse_qsl() gave them to cgi.FieldStorage (with the
    # separator '&' that its CVE-2021-23336 fix made the default).
    fields: list[_RawField] = []
    for name_value in qs.split(b'&'):
        if not name_value:
            continue
        nv = name_value.split(b'=', 1)
        if len(nv) != 2:
            # A control name without an equal sign.
            if not keep_blank_values:
                continue
            nv.append(b'')
        if nv[1] or keep_blank_values:
            fields.append(
                (urllib.parse.unquote_to_bytes(nv[0].replace(b'+', b' ')),
                 urllib.parse.unquote_to_bytes(nv[1].replace(b'+', b' ')),
                 None))
    return fields


# A boundary Python 2's cgi module accepted.
_valid_boundary = re.compile(rb'^[ -~]{0,200}[!-~]$')



def _read_to_boundary(lines: Iterator[bytes], nxt: bytes,
                      last: bytes) -> tuple[bytes, str]:
    # The data up to the next boundary line, without the line end before
    # it, as cgi.FieldStorage.read_lines_to_outerboundary() read it, and
    # what ended it: 'next', 'last' or 'eof'.
    out: list[bytes] = []
    delim = b''
    last_line_lfend = True
    for line in lines:
        if line[:2] == b'--' and last_line_lfend:
            stripped = line.strip()
            if stripped == nxt:
                return b''.join(out), 'next'
            if stripped == last:
                return b''.join(out), 'last'
        odelim = delim
        if line[-2:] == b'\r\n':
            delim = b'\r\n'
            line = line[:-2]
            last_line_lfend = True
        elif line[-1:] == b'\n':
            delim = b'\n'
            line = line[:-1]
            last_line_lfend = True
        elif line[-1:] == b'\r':
            delim = b'\r'
            line = line[:-1]
            last_line_lfend = False
        else:
            delim = b''
            last_line_lfend = False
        out.append(odelim + line)
    return b''.join(out), 'eof'



def _read_headers(lines: Iterator[bytes]) -> dict[bytes, bytes]:
    # The header lines of a part up to the blank line, as a dict of the
    # lowercased names and the values (bytes), continuation lines joined
    # as Python 2's rfc822 module joined them.
    headers: dict[bytes, bytes] = {}
    current: bytes | None = None
    for line in lines:
        if line in (b'\r\n', b'\n'):
            break
        if line[:1] in (b' ', b'\t') and current is not None:
            headers[current] += b'\n ' + line.strip()
            continue
        i = line.find(b':')
        if i > 0:
            current = line[:i].strip().lower()
            headers[current] = line[i+1:].strip()
    return headers



def _parse_multipart(body: bytes, boundary: bytes) -> list[_RawField]:
    # The (name, value, filename) of each part with a name, as bytes: the
    # raw body of the part, whatever its Content-Transfer-Encoding or
    # type says, as cgi.FieldStorage read it.  Every part is kept, blank
    # or not.
    if not _valid_boundary.match(boundary):
        raise ValueError('Invalid boundary in multipart form: %r'
                         % (boundary,))
    nxt = b'--' + boundary
    last = nxt + b'--'
    lines = iter(io.BytesIO(body))
    _, status = _read_to_boundary(lines, nxt, last)
    fields: list[_RawField] = []
    while status == 'next':
        headers = _read_headers(lines)
        data, status = _read_to_boundary(lines, nxt, last)
        cdisp = headers.get(b'content-disposition')
        if cdisp is None:
            continue
        _, pdict = _parse_header(cdisp)
        name = pdict.get(b'name')
        if name is None:
            continue
        fields.append((name, data, pdict.get(b'filename')))
    return fields



class Field:
    """One field of a form: its name and value as text, and for a file
    upload the file name the browser gave (text) or else None."""

    def __init__(self, storage: FieldStorage, name: bytes, value: bytes,
                 filename: bytes | None = None) -> None:
        self._storage = storage
        self._name = name
        self._value = value
        self._filename = filename

    @property
    def name(self) -> str:
        """The name of the field, as text."""
        return self._storage._decode(self._name)

    @property
    def value(self) -> str:
        """The value of the field, as text."""
        return self._storage._decode(self._value)

    @property
    def filename(self) -> str | None:
        """The file name of an upload, as text; None if there is none."""
        if self._filename is None:
            return None
        return self._storage._decode(self._filename)

    def __repr__(self) -> str:
        return 'Field(%r, %r)' % (self.name, self.value)



class FieldStorage:
    """The fields of the form sent to this CGI script (see the module
    docstring)."""

    def __init__(self, keep_blank_values: bool | int = False,
                 charset: str = 'us-ascii', fp: IO[bytes] | None = None,
                 getenv: Callable[[str], bytes | None] = _getenv) -> None:
        self.keep_blank_values = keep_blank_values
        self.charset = charset
        # The values and file names (bytes) of the fields by their names
        # (bytes), in the order received; None when the request has no
        # form data.
        self._fields: dict[bytes, list[tuple[bytes, bytes | None]]] | None \
            = None
        if fp is None:
            fp = sys.stdin.buffer
        method = (getenv('REQUEST_METHOD') or b'GET').upper()
        qs = getenv('QUERY_STRING')
        if method in (b'GET', b'HEAD'):
            fields = _parse_qs(qs or b'', keep_blank_values)
        else:
            ctype = getenv('CONTENT_TYPE')
            if ctype is None:
                ctype = b'application/x-www-form-urlencoded'
            length = -1
            clen = getenv('CONTENT_LENGTH')
            if clen is not None:
                try:
                    length = int(clen)
                except ValueError:
                    pass
            ctype, params = _parse_header(ctype)
            if ctype == b'application/x-www-form-urlencoded':
                body = fp.read(length)
                if qs:
                    body += b'&' + qs
                fields = _parse_qs(body, keep_blank_values)
            elif ctype[:10] == b'multipart/':
                fields = []
                if qs:
                    fields.extend(_parse_qs(qs, keep_blank_values))
                body = fp.read(length)
                fields.extend(_parse_multipart(
                    body, params.get(b'boundary', b'')))
            else:
                # No form data.
                return
        self._fields = {}
        for name, value, filename in fields:
            self._fields.setdefault(name, []).append((value, filename))

    def set_charset(self, charset: str) -> None:
        """Decode names and values with charset from now on."""
        self.charset = charset

    def bytes_of(self, text: str) -> bytes:
        """The bytes the browser sent for text, a value of this form."""
        return text.encode(self.charset, 'surrogateescape')

    def canonstr(self, text: str, lang: str | None) -> str:
        """Utils.canonstr() of text, a value of this form, as Python 2 made
        it of the bytes the browser sent; text that the charset cannot
        hold (which did not come from the form as it is) is canonicalized
        as it is."""
        data: str | bytes = text
        try:
            data = self.bytes_of(text)
        except UnicodeEncodeError:
            pass
        return Utils.canonstr(data, lang)

    def stored(self, text: str) -> str:
        """text, a value of this form, as the bytes the browser sent, those
        outside ASCII as surrogate escapes: the form in which typed
        passwords and addresses are stored (Utils.stored_password())."""
        return Utils.stored_password(text, self.charset)

    def _decode(self, value: bytes) -> str:
        return value.decode(self.charset, 'surrogateescape')

    def _check(self) -> None:
        if self._fields is None:
            raise TypeError('not indexable')

    def __contains__(self, key: str) -> bool:
        self._check()
        assert self._fields is not None
        try:
            bkey = self.bytes_of(key)
        except UnicodeEncodeError:
            return False
        return bkey in self._fields

    def keys(self) -> list[str]:
        """The names of the fields, each once, in the order received."""
        self._check()
        assert self._fields is not None
        return list(dict.fromkeys(self._decode(name)
                                  for name in self._fields))

    def __iter__(self) -> Iterator[str]:
        return iter(self.keys())

    def __len__(self) -> int:
        return len(self.keys())

    def __bool__(self) -> bool:
        return bool(self._fields)

    def _found(self, key: str) -> list[Field]:
        self._check()
        assert self._fields is not None
        try:
            bkey = self.bytes_of(key)
        except UnicodeEncodeError:
            return []
        return [Field(self, bkey, value, filename)
                for value, filename in self._fields.get(bkey, ())]

    def __getitem__(self, key: str) -> Field | list[Field]:
        found = self._found(key)
        if not found:
            raise KeyError(key)
        if len(found) == 1:
            return found[0]
        return found

    @overload
    def getvalue(self, key: str) -> str | list[str] | None: ...
    @overload
    def getvalue(self, key: str, default: _T) -> str | list[str] | _T: ...
    def getvalue(self, key: str, default: object = None) -> object:
        """The value of the field, a list of values if there are several,
        or default."""
        found = self._found(key)
        if not found:
            return default
        if len(found) == 1:
            return found[0].value
        return [f.value for f in found]

    @overload
    def getfirst(self, key: str) -> str | None: ...
    @overload
    def getfirst(self, key: str, default: _T) -> str | _T: ...
    def getfirst(self, key: str, default: object = None) -> object:
        """The value of the first field called key, or default."""
        found = self._found(key)
        if not found:
            return default
        return found[0].value

    def getlist(self, key: str) -> list[str]:
        """The values of the fields called key."""
        return [f.value for f in self._found(key)]
