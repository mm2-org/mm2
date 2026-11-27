# Copyright (C) 2001-2018 by the Free Software Foundation, Inc.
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

"""MailList mixin class managing the membership pseudo-options.
"""

from __future__ import annotations

from Mailman.i18n import _
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from Mailman.MailList import MailList



class Membership:
    def GetConfigCategory(self) -> tuple[str, str]:
        return 'members', _('Membership&nbsp;Management...')

    def GetConfigSubCategories(self, category: str
                               ) -> list[tuple[str, str]] | None:
        if category == 'members':
            return [('list',   _('Membership&nbsp;List')),
                    ('add',    _('Mass&nbsp;Subscription')),
                    ('remove', _('Mass&nbsp;Removal')),
                    ('change', _('Address&nbsp;Change')),
                    ('sync',   _('Sync&nbsp;Membership&nbsp;List')),
                    ]
        return None
