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

"""File-based logger, writes to named category files in mm_cfg.LOG_DIR."""

from __future__ import annotations

import io
import sys
import os
from typing import Any, TextIO, overload
from collections.abc import Iterable

from Mailman import mm_cfg
from Mailman.Logging.Utils import _logexc

# Set this to the encoding to be used for your log file output.  If set to
# None, then it uses your system's default encoding.  Otherwise, it must be an
# encoding name appropriate for open().  Byte strings written to a log are
# decoded with it; what cannot be decoded or encoded is written as a
# backslash escape, so that writing a log line never fails.
LOG_ENCODING = 'utf-8'



class Logger:
    def __init__(self, category: str, nofail: int = 1,
                 immediate: int = 0) -> None:
        """nofail says to fallback to sys.__stderr__ if write fails to
        category file - a complaint message is emitted, but no exception is
        raised.  Set nofail=0 if you want to handle the error in your code,
        instead.

        immediate=1 says to create the log file on instantiation.
        Otherwise, the file is created only when there are writes pending.
        """
        self.__filename = os.path.join(mm_cfg.LOG_DIR, category)
        self.__fp: TextIO | None = None
        self.__nofail = nofail
        self.__encoding = LOG_ENCODING or sys.getdefaultencoding()
        if immediate:
            self.__get_f()

    def __del__(self) -> None:
        self.close()

    def __repr__(self) -> str:
        return '<%s to %s>' % (self.__class__.__name__, repr(self.__filename))

    def __get_f(self) -> TextIO:
        f: TextIO | None
        if self.__fp:
            return self.__fp
        else:
            try:
                ou = os.umask(0o07)
                try:
                    # Unbuffered: every write goes to the file at once.
                    # bin/qrunner and bin/mailmanctl log from their signal
                    # handlers, and a buffered file raises RuntimeError
                    # ("reentrant call") when a handler writes to it in
                    # the middle of another write.
                    raw = open(self.__filename, 'ab', 0)
                    try:
                        f = io.TextIOWrapper(
                            raw, encoding=self.__encoding,
                            errors='backslashreplace', write_through=True)
                    except LookupError:
                        f = io.TextIOWrapper(
                            raw, encoding='ascii',
                            errors='backslashreplace', write_through=True)
                    self.__fp = f
                finally:
                    os.umask(ou)
            except IOError as e:
                if self.__nofail:
                    _logexc(self, e)
                    f = self.__fp = sys.__stderr__
                else:
                    raise
            assert f is not None
            return f

    def flush(self) -> None:
        f = self.__get_f()
        if hasattr(f, 'flush'):
            f.flush()

    @overload
    def _text(self, msg: str | bytes) -> str: ...
    @overload
    def _text(self, msg: Any) -> Any: ...
    def _text(self, msg: Any) -> Any:
        """Return msg as text, with undecodable bytes (also as surrogate
        escapes) as backslash escapes."""
        if isinstance(msg, bytes):
            return msg.decode(self.__encoding, 'backslashreplace')
        if isinstance(msg, str) and not msg.isascii():
            try:
                msg = msg.encode(self.__encoding, 'surrogateescape').decode(
                    self.__encoding, 'backslashreplace')
            except (UnicodeError, LookupError):
                # Left to the file's error handler.
                pass
        return msg

    def write(self, msg: str | bytes) -> None:
        msg = self._text(msg)
        f = self.__get_f()
        try:
            f.write(msg)
        except IOError as msg:
            _logexc(self, msg)

    def writelines(self, lines: Iterable[str | bytes]) -> None:
        for l in lines:
            self.write(l)

    def close(self) -> None:
        if not self.__fp:
            return
        self.__get_f().close()
        self.__fp = None
