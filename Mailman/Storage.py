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

"""Read and write Mailman's data files.

The raw readers, dump() and dumps() are those of Mailman.SafePickle;
message_from_raw() is that of Mailman.StoredMessage.
"""

from Mailman.SafePickle import (
    MAX_DEPTH, MAX_INT_BITS, PROTOCOL, WHITELIST, CorruptDataError, Instance,
    dump, dumps, load_marshal, load_pickle, load_pickles, loads_marshal,
    loads_pickle)
from Mailman.StoredMessage import message_from_raw

__all__ = [
    'CorruptDataError', 'Instance', 'MAX_DEPTH', 'MAX_INT_BITS',
    'PROTOCOL', 'WHITELIST', 'dump', 'dumps', 'load_marshal',
    'load_pickle', 'load_pickles', 'loads_marshal', 'loads_pickle',
    'message_from_raw',
]
