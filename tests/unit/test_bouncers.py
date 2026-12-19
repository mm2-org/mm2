# -*- coding: utf-8 -*-
"""The bounce detectors that tests/bounces has no sample for:
Compuserve, Caiwireless and Sina.

The samples here are synthetic: they are made from the patterns in each
detector, not taken from real bounces (none came with Mailman).  They
show what each module finds, and that BouncerAPI.ScanMessages() reaches
Compuserve and Caiwireless; Sina is not in BouncerAPI's list.
"""
from __future__ import print_function

import base64
import email
import sys
import unittest

from unit.base import UnitTestCase

COMPUSERVE = b"""\
From: CompuServe Postmaster <postmaster@compuserve.com>
To: test-bounces@example.com
Subject: Undeliverable Message

Receiver not found: johndoe

Your message could not be delivered as addressed.

--- Returned message ---
Invalid receiver address: johndoe@compuserve.com
Invalid receiver address: jane@compuserve.com

Your message could not be delivered as addressed.

Invalid receiver address: notseen@compuserve.com
"""

CAIWIRELESS = b"""\
From: postmaster@caiwireless.net
To: test-bounces@example.com
Subject: Returned mail
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="xx"

--xx
Content-Type: text/plain

The following recipients did not receive this message:

     <someone@caiwireless.net>

Please reply to postmaster@caiwireless.net if you feel this message to be
in error.

--xx--
"""

SINA = b"""\
From: MAILER-DAEMON@sina.com
To: test-bounces@example.com
Subject: Delivery failure
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="yy"

--yy
Content-Type: text/plain

<first@sina.com>
<second@sina.com>
<first@sina.com>
not an address line

--yy--
"""



class Capture(object):
    def __init__(self):
        self.parts = []

    def write(self, s):
        self.parts.append(s)



class BouncerTestCase(UnitTestCase):
    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Message
        self.Message = Message

    def msg(self, raw):
        return self.Message.message_from_bytes(raw)

    def detector(self, name):
        return __import__('Mailman.Bouncers.' + name, {}, {}, ['process'])



class CompuserveTest(BouncerTestCase):
    def test_addresses_between_the_two_notices(self):
        mod = self.detector('Compuserve')
        self.assertEqual(mod.process(self.msg(COMPUSERVE)),
                         ['johndoe@compuserve.com', 'jane@compuserve.com'])

    def test_no_intro_no_addresses(self):
        mod = self.detector('Compuserve')
        raw = COMPUSERVE.replace(b'could not be delivered', b'was fine')
        self.assertEqual(mod.process(self.msg(raw)), [])

    def test_found_by_scan_messages(self):
        from Mailman.Bouncers.BouncerAPI import ScanMessages
        self.assertEqual(sorted(ScanMessages(None, self.msg(COMPUSERVE))),
                         ['jane@compuserve.com', 'johndoe@compuserve.com'])



class CaiwirelessTest(BouncerTestCase):
    def test_the_address_after_the_tag_line(self):
        mod = self.detector('Caiwireless')
        self.assertEqual(mod.process(self.msg(CAIWIRELESS)),
                         ['someone@caiwireless.net'])

    def test_line_after_the_tag_without_an_address(self):
        mod = self.detector('Caiwireless')
        raw = CAIWIRELESS.replace(b'<someone@caiwireless.net>', b'someone')
        self.assertIsNone(mod.process(self.msg(raw)))

    def test_only_multipart_mixed(self):
        mod = self.detector('Caiwireless')
        raw = CAIWIRELESS.replace(b'multipart/mixed', b'multipart/report')
        self.assertIsNone(mod.process(self.msg(raw)))
        raw = CAIWIRELESS.replace(b'The following', b'Some')
        self.assertIsNone(mod.process(self.msg(raw)))

    def test_found_by_scan_messages(self):
        from Mailman.Bouncers.BouncerAPI import ScanMessages
        self.assertEqual(ScanMessages(None, self.msg(CAIWIRELESS)),
                         ['someone@caiwireless.net'])



class SinaTest(BouncerTestCase):
    """Sina prints debugging lines on stdout on its way out; it is not in
    BouncerAPI's pipeline, so nothing calls it in Mailman."""

    def setUp(self):
        BouncerTestCase.setUp(self)
        self.out = Capture()
        self.patch(sys, 'stdout', self.out)
        self.mod = self.detector('Sina')

    def test_addresses_of_the_first_part(self):
        self.assertEqual(sorted(self.mod.process(self.msg(SINA))),
                         ['first@sina.com', 'second@sina.com'])
        self.assertEqual(self.out.parts, [])

    def test_not_from_sina(self):
        raw = SINA.replace(b'MAILER-DAEMON@sina.com', b'other@sina.com')
        self.assertEqual(self.mod.process(self.msg(raw)), [])
        self.assertEqual(''.join(self.out.parts), 'out 1\n')

    def test_not_multipart(self):
        raw = (b'From: mailer-daemon@sina.com\n\n<first@sina.com>\n')
        self.assertEqual(self.mod.process(self.msg(raw)), [])
        self.assertEqual(''.join(self.out.parts), 'out 2\n')

    def test_multipart_without_parts(self):
        msg = self.msg(SINA)
        msg.set_payload([])
        self.assertEqual(self.mod.process(msg), [])
        self.assertEqual(''.join(self.out.parts), 'out 3\n')

    def test_not_in_the_pipeline(self):
        from Mailman.Bouncers import BouncerAPI
        self.assertNotIn('Sina', BouncerAPI.BOUNCE_PIPELINE)


if __name__ == '__main__':
    unittest.main()



class DecodedBodyTest(BouncerTestCase):
    """The detectors that read the decoded payload: Python 2 gave them its
    bytes, which they matched as text."""

    SIMPLE = (b'From: MAILER-DAEMON@example.org\n'
              b'To: test-bounces@example.com\n'
              b'Subject: Returned mail\n'
              b'MIME-Version: 1.0\n'
              b'Content-Type: text/plain; charset=iso-8859-1\n'
              b'Content-Transfer-Encoding: base64\n\n')

    def test_simple_match_reads_the_decoded_body(self):
        body = (b'Gr\xfc\xdfe.\n'
                b'   ----- The following addresses had permanent fatal '
                b'errors -----\n'
                b'<gone@example.net>\n'
                b'   ----- Transcript of session follows -----\n')
        raw = self.SIMPLE + base64.encodebytes(body)
        mod = self.detector('SimpleMatch')
        self.assertEqual(mod.process(self.msg(raw)), ['gone@example.net'])

    def test_simple_warning_reads_the_decoded_body(self):
        from Mailman.Bouncers.BouncerAPI import Stop
        body = (b'The address to which the message has not yet been '
                b'delivered is:\n'
                b'  late@example.net\n'
                b'No action is required on your part.\n')
        raw = self.SIMPLE + base64.encodebytes(body)
        mod = self.detector('SimpleWarning')
        self.assertIs(mod.process(self.msg(raw)), Stop)

    def test_aol_with_raw_bytes(self):
        raw = (b'From: Mail Delivery Subsystem <MAILER-DAEMON@aol.com>\n'
               b'Content-Type: text/plain\n\n'
               b'Gr\xfc\xdfe\n'
               b'Your mail to the following recipients could not be '
               b'delivered:\n\n'
               b'screenname\n')
        mod = self.detector('AOL')
        self.assertEqual(mod.process(self.msg(raw)), ['screenname@aol.com'])

    def test_body_lines(self):
        from Mailman.Bouncers.BouncerAPI import body_lines
        raw = (b'From: x@example.org\n'
               b'Content-Type: text/plain\n\n'
               b'one\r\ntwo\x0cthree \xe9\n')
        self.assertEqual(list(body_lines(self.msg(raw))),
                         ['one\r\n', 'two\x0cthree \udce9\n'])
