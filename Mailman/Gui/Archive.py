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

from __future__ import annotations

from Mailman import mm_cfg
from Mailman.i18n import _
from Mailman.Gui.GUIBase import GUIBase
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from Mailman.MailList import MailList



class Archive(GUIBase):
    def GetConfigCategory(self) -> tuple[str, str]:
        return 'archive', _('Archiving Options')

    def GetConfigInfo(self, mlist: MailList, category: str,
                      subcat: str | None = None) -> list[Any] | None:
        if category != 'archive':
            return None
        return [
            _("List traffic archival policies."),

            ('archive', mm_cfg.Toggle, (_('No'), _('Yes')), 0, 
             _('Archive messages?')),

            ('archive_private', mm_cfg.Radio, (_('public'), _('private')), 0,
             _('Is archive file source for public or private archival?')),

            ('archive_volume_frequency', mm_cfg.Radio, 
             (_('Yearly'), _('Monthly'), _('Quarterly'),
              _('Weekly'), _('Daily')),
             0,
             _('How often should a new archive volume be started?')),
            ]
