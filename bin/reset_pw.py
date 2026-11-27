#! @PYTHON@
#
# Copyright (C) 2004-2018 by the Free Software Foundation, Inc.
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

# Inspired by Florian Weimer.

"""Reset the passwords for members of a mailing list.

This script resets all the passwords of a mailing list's members.  It can also
be used to reset the lists of all members of all mailing lists, but it is your
responsibility to let the users know that their passwords have been changed.

This script is intended to be run as a bin/withlist script, i.e.

% bin/withlist -l -r reset_pw listname [options]

Options:
    -v / --verbose
        Print what the script is doing.
"""

from __future__ import print_function
from __future__ import annotations

import sys
import getopt
from typing import TYPE_CHECKING, NoReturn

import paths
from Mailman import Utils
from Mailman.i18n import C_

if TYPE_CHECKING:
    from Mailman.MailList import MailList




def usage(code: int, msg: str | getopt.GetoptError = '') -> NoReturn:
    if code:
        fd = sys.stderr
    else:
        fd = sys.stdout
    print(C_(__doc__.replace('%', '%%')), file=fd)
    if msg:
        print(msg, file=fd)
    sys.exit(code)



def reset_pw(mlist: MailList, *args: str) -> None:
    try:
        opts, args = getopt.getopt(args, 'v', ['verbose'])
    except getopt.error as msg:
        usage(1, msg)

    verbose = False
    for opt, args in opts:  # type: ignore[assignment]
        if opt in ('-v', '--verbose'):
            verbose = True

    listname = mlist.internal_name()
    if verbose:
        print(C_('Changing passwords for list: %(listname)s'))

    for member in mlist.getMembers():
        randompw = Utils.MakeRandomPassword()
        mlist.setMemberPassword(member, randompw)
        if verbose:
            print(C_('New password for member %(member)40s: %(randompw)s'))

    mlist.Save()



if __name__ == '__main__':
    usage(0)
