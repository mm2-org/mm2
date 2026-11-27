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

import sys
import traceback
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    from Mailman.Logging.MultiLogger import MultiLogger
    from Mailman.Logging.StampedLogger import StderrLogger


def _logexc(logger: object = None, msg: object = '') -> None:
    assert sys.__stderr__ is not None
    sys.__stderr__.write('Logging error: %s\n' % logger)
    traceback.print_exc(file=sys.__stderr__)
    sys.__stderr__.write('Original log message:\n%s\n' % msg)


def LogStdErr(category: str, label: str, manual_reprime: int = 1,
              tee_to_real_stderr: int = 1
              ) -> StderrLogger | MultiLogger | None:
    """Establish a StampedLogger on sys.stderr if possible.

    The logger is a StderrLogger, which gives every line of a traceback
    its own prefix.

    If tee_to_real_stderr is true, then the real standard error also gets
    output, via a MultiLogger.

    Returns the MultiLogger if successful, None otherwise.
    """
    from Mailman.Logging.StampedLogger import StderrLogger
    from Mailman.Logging.MultiLogger import MultiLogger
    try:
        logger: StderrLogger | MultiLogger
        logger = StderrLogger(category,
                              label=label,
                              manual_reprime=manual_reprime,
                              nofail=0)
        if tee_to_real_stderr:
            stderr: TextIO | None
            if hasattr(sys, '__stderr__'):
                stderr = sys.__stderr__
            else:
                stderr = sys.stderr
            logger = MultiLogger(stderr, logger)
        sys.stderr = logger
        return sys.stderr
    except IOError:
        return None

