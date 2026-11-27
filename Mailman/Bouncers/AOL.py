# Copyright (C) 2009-2018 by the Free Software Foundation, Inc.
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

"""Recognizes a class of messages from AOL that report only Screen Name."""

from __future__ import annotations

import email.message
from typing import cast
import re
from Mailman.Utils import parseaddr, lower_ascii

scre = re.compile('mail to the following recipients could not be delivered')

def process(msg: email.message.Message) -> list[str] | None:
    if msg.get_content_type() != 'text/plain':
        return None
    if not lower_ascii(parseaddr(msg.get('from', ''))[1]).endswith(
            '@aol.com'):
        return None
    addrs = []
    found = False
    # The lines of the decoded payload, bytes that are not ASCII kept as
    # surrogate escapes
    for bline in cast(bytes, msg.get_payload(decode=True)).splitlines():
        line = bline.decode('ascii', 'surrogateescape')
        if scre.search(line):
            found = True
            continue
        if found:
            local = line.strip()
            if local:
                if re.search(r'\s', local):
                    break
                if re.search('@', local):
                    addrs.append(local)
                else:
                    addrs.append('%s@aol.com' % local)
    return addrs
