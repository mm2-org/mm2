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
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA 02110-1301, USA.

from __future__ import annotations

import os
import time
from collections.abc import Iterable

from Mailman.Logging.Logger import Logger



class StampedLogger(Logger):
    """Record messages in log files, including date stamp and optional label.

    If manual_reprime is on (off by default), then timestamp prefix will
    included only on first .write() and on any write immediately following a
    call to the .reprime() method.  This is useful for when StampedLogger is
    substituting for sys.stderr, where you'd like to see the grouping of
    multiple writes under a single timestamp (and there is often is one group,
    for uncaught exceptions where a script is bombing).

    In any case, the identifying prefix will only follow writes that start on
    a new line.

    Nofail (by default) says to fallback to sys.stderr if write fails to
    category file.  A message is emitted, but the IOError is caught.
    Initialize with nofail=0 if you want to handle the error in your code,
    instead.

    """
    def __init__(self, category: str, label: str | None = None,
                 manual_reprime: int = 0, nofail: int = 1,
                 immediate: int = 1) -> None:
        """If specified, optional label is included after timestamp.
        Other options are passed to the Logger class initializer.
        """
        self.__label = label
        self.__manual_reprime = manual_reprime
        self.__primed = 1
        self.__bol = 1
        Logger.__init__(self, category, nofail, immediate)

    def reprime(self) -> None:
        """Reset so timestamp will be included with next write."""
        self.__primed = 1

    def write(self, msg: str | bytes) -> None:
        msg = self._text(msg)
        if not self.__bol:
            prefix = ""
        else:
            if not self.__manual_reprime or self.__primed:
                stamp = time.strftime("%b %d %H:%M:%S %Y ",
                                      time.localtime(time.time()))
                self.__primed = 0
            else:
                stamp = ""
            if self.__label is None:
                label = "(%d)" % os.getpid()
            else:
                label = "%s(%d):" % (self.__label, os.getpid())
            prefix = stamp + label
        Logger.write(self, self._join(prefix, msg))
        if msg and msg[-1] == '\n':
            self.__bol = 1
        else:
            self.__bol = 0

    def _join(self, prefix: str, msg: str) -> str:
        # prefix is "" for a write that continues a line
        return "%s %s" % (prefix, msg)

    def writelines(self, lines: Iterable[str | bytes]) -> None:
        first = 1
        for l in lines:
            l = self._text(l)
            if first:
                self.write(l)
                first = 0
            else:
                if l and l[0] not in [' ', '\t', '\n']:
                    Logger.write(self, ' ' + l)
                else:
                    Logger.write(self, l)



class StderrLogger(StampedLogger):
    """A StampedLogger to stand in for sys.stderr, or to take tracebacks.

    Python 3 writes a traceback several lines per write, with empty writes
    between, and some lines in several pieces.  This logger prefixes every
    line once, whatever writes it came in, and adds no space between pieces.
    """

    def _join(self, prefix: str, msg: str) -> str:
        if not prefix:
            return msg
        return StampedLogger._join(self, prefix, msg)

    def write(self, msg: str | bytes) -> None:
        lines = self._text(msg).split('\n')
        for line in lines[:-1]:
            StampedLogger.write(self, line + '\n')
        if lines[-1]:
            StampedLogger.write(self, lines[-1])
