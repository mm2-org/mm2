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

"""Base class for tests that email things.
"""

import os

from Mailman import mm_cfg

from TestBase import TestBase
from mmtest.compat import PY2
from mmtest.smtpsink import SMTPSink



class EmailBase(TestBase):
    def setUp(self):
        TestBase.setUp(self)
        self._sink = SMTPSink()
        port = self._sink.start()
        self._saved_smtp = (mm_cfg.SMTPHOST, mm_cfg.SMTPPORT,
                            os.environ.get('MMTEST_SMTP_PORT'))
        mm_cfg.SMTPHOST = '127.0.0.1'
        mm_cfg.SMTPPORT = port
        # Child processes (qrunners) read the port from the environment.
        os.environ['MMTEST_SMTP_PORT'] = str(port)

    def tearDown(self):
        self._sink.stop()
        host, port, envport = self._saved_smtp
        mm_cfg.SMTPHOST = host
        mm_cfg.SMTPPORT = port
        if envport is None:
            os.environ.pop('MMTEST_SMTP_PORT', None)
        else:
            os.environ['MMTEST_SMTP_PORT'] = envport
        TestBase.tearDown(self)

    def _readmsg(self):
        # Save and unlock the list so that the qrunner process can open it and
        # lock it if necessary.  We'll re-lock the list in our finally clause
        # since that if an invariant of the test harness.
        self._mlist.Unlock()
        try:
            if not self._sink.wait_for_message(1, 30.0):
                return None
            data = self._sink.messages.pop(0).data
            if not PY2:
                data = data.decode('latin-1')
            return data
        finally:
            self._mlist.Lock()
