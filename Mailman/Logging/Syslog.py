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

"""Central logging class for the Mailman system.

This might eventually be replaced by a syslog based logger, hence the name.
"""

from __future__ import annotations

import quopri
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from Mailman.Logging.StampedLogger import StampedLogger



# Global, shared logger instance.  All clients should use this object.
syslog: _Syslog



class _DecodedMapping:
    """Look keys up in a mapping and pass the values through decode()."""

    def __init__(self, mapping: Mapping[str, Any],
                 decode: Callable[[Any], Any]) -> None:
        self.__mapping = mapping
        self.__decode = decode

    def __getitem__(self, key: str) -> Any:
        return self.__decode(self.__mapping[key])



# Don't instantiate except below.
class _Syslog:
    def __init__(self) -> None:
        self._logfiles: dict[str, StampedLogger] = {}

    def __del__(self) -> None:
        self.close()

    def write(self, kind: str, msg: str | bytes, *args: Any,
              **kws: Any) -> None:
        self.write_ex(kind, msg, args, kws)

    # We need this because SMTPDirect tries to pass in a special dict-like
    # object, which is not a concrete dictionary.  This is not allowed by
    # Python's extended call syntax. :(
    def write_ex(self, kind: str, msg: str | bytes,
                 args: Sequence[Any] | None = None,
                 kws: Mapping[str, Any] | None = None) -> None:
        logf = self._logfiles.get(kind)
        if not logf:
            logf = self._logfiles[kind] = StampedLogger(kind)
        # Interpolate byte strings as their text, not their repr.
        origmsg = msg = logf._text(msg)
        try:
            if args:
                msg %= tuple([logf._text(arg) for arg in args])
            if kws:
                msg %= _DecodedMapping(kws, logf._text)
        # It's really bad if exceptions in the syslogger cause other crashes
        except Exception as e:
            msg = 'Bad format "%s": %s: %s' % (origmsg, repr(e), e)
        try:
            logf.write(msg + '\n')
        except UnicodeError:
            # The log file cannot be opened and sys.__stderr__, written to
            # instead, cannot take non-ASCII text: write the message as
            # quoted-printable Latin-1.
            msg = msg.encode('iso-8859-1', 'replace')
            logf.write(quopri.encodestring(msg) + b'\n')

    # For the ultimate in convenience
    __call__ = write

    def close(self) -> None:
        for kind, logger in self._logfiles.items():
            logger.close()
        self._logfiles.clear()


syslog = _Syslog()
