# -*- coding: utf-8 -*-
"""``ModerationBase``: the test case of the posting tests, with helpers to
find held messages, address the owners and look at what was sent."""
from __future__ import print_function

import email
import glob
import os

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_text
from mmtest.mailflow import HOST, MailFlowMixin



class ModerationBase(MailFlowMixin, MailmanTestCase):
    """Helpers shared by the posting tests."""

    def held(self, listname):
        pat = os.path.join(env.VAR, 'data', 'heldmsg-%s-*.pck' % listname)
        return sorted(glob.glob(pat))

    def owner(self, listname='test'):
        # Notices to the owners are sent to <list>-owner; the MTA expands it.
        return '%s-owner@%s' % (listname, HOST)

    def subject_of(self, captured):
        msg = email.message_from_string(to_text(captured.data, 'latin-1'))
        return msg['subject']

    def raw_str(self, captured):
        """The message as it was sent, then the text of its text parts
        (which UTF-8 sends in base64)."""
        msg = email.message_from_bytes(captured.data)
        texts = [to_text(captured.data, 'utf-8', errors='replace')]
        for part in msg.walk():
            if part.get_content_maintype() == 'text':
                texts.append(to_text(part.get_payload(decode=True),
                                     part.get_content_charset() or 'utf-8',
                                     errors='replace'))
        return '\n'.join(texts)

    def assert_posted(self, msgs, members=('a@example.com',
                                           'b@example.com')):
        """Exactly one list copy went to exactly these members."""
        copies = [m for m in msgs
                  if sorted(m.rcpttos) == sorted(members)]
        self.assertEqual(len(copies), 1, 'envelopes: %r' %
                         [m.rcpttos for m in msgs])
        return copies[0]
