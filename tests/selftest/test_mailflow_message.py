# -*- coding: utf-8 -*-
"""make_message must produce the same bytes on Python 2 and 3."""
import unittest

from mmtest.mailflow import MailFlowMixin



def expected(charset, cte, subject, body):
    return (b'Content-Type: text/plain; charset="' + charset + b'"\n'
            b'MIME-Version: 1.0\n'
            b'Content-Transfer-Encoding: ' + cte + b'\n'
            b'From: member@example.com\n'
            b'To: test@localhost.localdomain\n'
            b'Subject: ' + subject + b'\n'
            b'Message-ID: <mmtest-0001@example.com>\n'
            b'Date: Mon, 01 Jan 2024 12:00:00 +0000\n'
            b'\n' + body)


# (charset, subject, body, the bytes make_message must return)
CASES = [
    ('us-ascii', u'Hello', u'Body\n',
     expected(b'us-ascii', b'7bit', b'Hello', b'Body\n')),
    ('utf-8', u'Gr\xfc\xdfe ☃', u'Zeile \xfcn\xef\n',
     expected(b'utf-8', b'base64', b'=?utf-8?b?R3LDvMOfZSDimIM=?=',
              b'WmVpbGUgw7xuw68K\n')),
    ('iso-8859-1', u'Gr\xfc\xdfe', u'K\xe4se\n',
     expected(b'iso-8859-1', b'quoted-printable',
              b'=?iso-8859-1?q?Gr=FC=DFe?=', b'K=E4se\n')),
    ('iso-2022-jp', u'日本語', u'こんにちは\n',
     expected(b'iso-2022-jp', b'7bit', b'=?iso-2022-jp?b?GyRCRnxLXDhsGyhC?=',
              b'\x1b$B$3$s$K$A$O\x1b(B\n')),
]



class MakeMessageTest(unittest.TestCase):
    def test_bytes_identical_on_py2_and_py3(self):
        maker = MailFlowMixin()
        for charset, subject, body, raw in CASES:
            self.assertEqual(maker.make_message(subject=subject, body=body,
                                                charset=charset),
                             raw, charset)




class EachDeliveredGoldenTest(MailFlowMixin, unittest.TestCase):
    def test_no_mail_fails_without_a_count(self):
        # With no count given, at least one message must have been sent:
        # a golden per message compares nothing when there is none.
        with self.assertRaises(AssertionError) as cm:
            self.assert_each_delivered_golden('_selftest/none', [])
        self.assertIn('no mail', cm.exception.args[0])

    def test_no_mail_passes_when_none_is_expected(self):
        self.assert_each_delivered_golden('_selftest/none', [], expect=0)


if __name__ == '__main__':
    unittest.main()
