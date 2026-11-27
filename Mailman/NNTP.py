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

"""The NNTP client of the news gateway.

Python 3.13 no longer has nntplib, and earlier Python 3 releases answer
differently from Python 2's.  This is the part of Python 2.7's nntplib
that Mailman uses, with the same commands, exceptions and return values.
Responses are text (other bytes kept as surrogate escapes); article
lines are bytes.
"""

from __future__ import annotations

import netrc
import re
import socket
from typing import IO, Any

NNTP_PORT = 119

# Python 2's nntplib refused lines longer than this, with the line end
_MAXLINE = 2048

# Responses that are followed by lines ending with a single dot
LONGRESP = ('100', '215', '220', '221', '222', '224', '230', '231', '282')

CRLF = b'\r\n'

# What Python 2 took for whitespace in a byte string
_whitespace_re = re.compile('[ \t\n\r\x0b\x0c]+')



class NNTPError(Exception):
    """Base class for all the errors of this module."""
    def __init__(self, *args: Any) -> None:
        Exception.__init__(self, *args)
        try:
            self.response = args[0]
        except IndexError:
            self.response = 'No response given'



class NNTPReplyError(NNTPError):
    """Unexpected [123]xx reply"""



class NNTPTemporaryError(NNTPError):
    """4xx errors"""



class NNTPPermanentError(NNTPError):
    """5xx errors"""



class NNTPProtocolError(NNTPError):
    """Response does not begin with [1-5]"""



class NNTPDataError(NNTPError):
    """Error in response data"""

error_temp = NNTPTemporaryError



def _text(data: bytes) -> str:
    return data.decode('ascii', 'surrogateescape')



def _wire(text: str) -> bytes:
    # Values Mailman stores keep their bytes as surrogate escapes; any
    # other character that is not ASCII goes out in UTF-8.
    return text.encode('utf-8', 'surrogateescape')



def _split(text: str) -> list[str]:
    # Python 2's str.split() of a byte string
    text = text.strip(' \t\n\r\x0b\x0c')
    if not text:
        return []
    return _whitespace_re.split(text)



class NNTP:
    """A connection to an NNTP server."""

    def __init__(self, host: str, port: int = NNTP_PORT,
                 user: str | None = None, password: str | None = None,
                 readermode: int | None = None,
                 usenetrc: bool = True) -> None:
        self.host = host
        self.port = port
        self.sock = socket.create_connection((host, port))
        self.file = self.sock.makefile('rb')
        self.welcome = self.getresp()
        # Some servers want `mode reader' before authentication, some
        # after it: when it is refused with 480, it is sent again after.
        readermode_afterauth = False
        if readermode:
            try:
                self.welcome = self.shortcmd('mode reader')
            except NNTPPermanentError:
                # 500, probably not implemented
                pass
            except NNTPTemporaryError as e:
                if user and e.response[:3] == '480':
                    readermode_afterauth = True
                else:
                    raise
        # Without a user, take the user and password from ~/.netrc
        try:
            if usenetrc and not user:
                credentials = netrc.netrc()
                auth = credentials.authenticators(host)
                if auth:
                    user = auth[0]
                    password = auth[2]
        except OSError:
            pass
        if user:
            resp = self.shortcmd('authinfo user ' + user)
            if resp[:3] == '381':
                if not password:
                    raise NNTPReplyError(resp)
                resp = self.shortcmd('authinfo pass ' + password)
                if resp[:3] != '281':
                    raise NNTPPermanentError(resp)
            if readermode_afterauth:
                try:
                    self.welcome = self.shortcmd('mode reader')
                except NNTPPermanentError:
                    pass

    def getwelcome(self) -> str:
        """Return the welcome message the server sent."""
        return self.welcome

    def putline(self, line: bytes) -> None:
        """Send one line (bytes) to the server, with CRLF."""
        self.sock.sendall(line + CRLF)

    def putcmd(self, line: str) -> None:
        """Send one command (text) to the server."""
        self.putline(_wire(line))

    def getline(self) -> bytes:
        """Return one line (bytes) from the server, without its line end.
        Raise EOFError if the connection is closed."""
        line = self.file.readline(_MAXLINE + 1)
        if len(line) > _MAXLINE:
            raise NNTPDataError('line too long')
        if not line:
            raise EOFError
        if line[-2:] == CRLF:
            line = line[:-2]
        elif line[-1:] in (b'\r', b'\n'):
            line = line[:-1]
        return line

    def getresp(self) -> str:
        """Return a response (text), raising for the error codes."""
        resp = _text(self.getline())
        c = resp[:1]
        if c == '4':
            raise NNTPTemporaryError(resp)
        if c == '5':
            raise NNTPPermanentError(resp)
        # An empty response passes, as it did in Python 2 ('' in '123')
        if c not in '123':
            raise NNTPProtocolError(resp)
        return resp

    def getlongresp(self) -> tuple[str, list[bytes]]:
        """Return a response and the lines (bytes) that follow it."""
        resp = self.getresp()
        if resp[:3] not in LONGRESP:
            raise NNTPReplyError(resp)
        lines = []
        while True:
            line = self.getline()
            if line == b'.':
                break
            if line[:2] == b'..':
                line = line[1:]
            lines.append(line)
        return resp, lines

    def shortcmd(self, line: str) -> str:
        """Send a command and return its one-line response."""
        self.putcmd(line)
        return self.getresp()

    def longcmd(self, line: str) -> tuple[str, list[bytes]]:
        """Send a command and return its response and the lines after it."""
        self.putcmd(line)
        return self.getlongresp()

    # The numbers are text, as the server sent them; 0 where it did not.
    def group(self, name: str
              ) -> tuple[str, str | int, str | int, str | int, str]:
        """Select a group: (response, count, first, last, name), text."""
        resp = self.shortcmd('GROUP ' + name)
        if resp[:3] != '211':
            raise NNTPReplyError(resp)
        words = _split(resp)
        count: str | int
        first: str | int
        last: str | int
        count = first = last = 0
        n = len(words)
        if n > 1:
            count = words[1]
            if n > 2:
                first = words[2]
                if n > 3:
                    last = words[3]
                    if n > 4:
                        name = words[4].lower()
        return resp, count, first, last, name

    def statparse(self, resp: str) -> tuple[str, str | int, str]:
        """Parse a 22x response: (response, number, id)."""
        if resp[:2] != '22':
            raise NNTPReplyError(resp)
        words = _split(resp)
        nr: str | int = 0
        id = ''
        n = len(words)
        if n > 1:
            nr = words[1]
            if n > 2:
                id = words[2]
        return resp, nr, id

    def artcmd(self, line: str) -> tuple[str, str | int, str, list[bytes]]:
        """Send an article command: (response, number, id, lines)."""
        resp, lines = self.longcmd(line)
        resp, nr, id = self.statparse(resp)
        return resp, nr, id, lines

    def head(self, id: str) -> tuple[str, str | int, str, list[bytes]]:
        """The header lines of an article: (response, number, id, lines)."""
        return self.artcmd('HEAD ' + id)

    def body(self, id: str) -> tuple[str, str | int, str, list[bytes]]:
        """The body lines of an article: (response, number, id, lines)."""
        return self.artcmd('BODY ' + id)

    def post(self, fp: IO[bytes]) -> str:
        """Post the article read from the binary file fp."""
        resp = self.shortcmd('POST')
        if resp[0] != '3':
            raise NNTPReplyError(resp)
        while True:
            line = fp.readline()
            if not line:
                break
            if line[-1:] == b'\n':
                line = line[:-1]
            if line[:1] == b'.':
                line = b'.' + line
            self.putline(line)
        self.putline(b'.')
        return self.getresp()

    def quit(self) -> str:
        """Send QUIT, close the connection and return the response."""
        resp = self.shortcmd('QUIT')
        self.file.close()
        self.sock.close()
        del self.file, self.sock
        return resp
