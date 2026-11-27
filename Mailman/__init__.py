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

import sys

# A site's mm_cfg.py begins with "from Defaults import *", which Python 2
# resolved inside the package.
try:
    import Mailman.Defaults
except ModuleNotFoundError as e:
    # configure imports Mailman.Version before Defaults.py is generated.
    if e.name != 'Mailman.Defaults':
        raise
else:
    sys.modules['Defaults'] = Mailman.Defaults
