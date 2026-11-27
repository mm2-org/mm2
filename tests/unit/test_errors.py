# -*- coding: utf-8 -*-
"""Mailman.Errors: the exceptions Mailman raises.

MailList raises the membership and confirmation errors that predate the
MailmanError hierarchy (MMNeedApproval, MMBadConfirmation, ...); they
must be exceptions that can be raised and caught like the others, and
the ones that carry a message show it as their string.
"""
import unittest

from unit.base import UnitTestCase



class OldStyleErrorsTest(UnitTestCase):
    NAMES = ('MMMustDigestError', 'MMCantDigestError', 'MMNeedApproval',
             'MMSubscribeNeedsConfirmation', 'MMBadConfirmation',
             'MMAlreadyDigested', 'MMAlreadyUndigested')

    def setUp(self):
        UnitTestCase.setUp(self)
        from Mailman import Errors
        self.Errors = Errors

    def test_can_be_raised_and_caught_as_exceptions(self):
        for name in self.NAMES:
            with self.subTest(name), self.assertRaises(Exception):
                raise getattr(self.Errors, name)()

    def test_raised_message_is_the_string(self):
        for name in ('MMNeedApproval', 'MMBadConfirmation'):
            cls = getattr(self.Errors, name)
            with self.subTest(name):
                with self.assertRaises(cls) as cm:
                    raise cls('Your request needs approval')
                self.assertEqual(cm.exception.message,
                                 'Your request needs approval')
                self.assertEqual(str(cm.exception),
                                 'Your request needs approval')
                self.assertEqual(str(cls()), '')


if __name__ == '__main__':
    unittest.main()
