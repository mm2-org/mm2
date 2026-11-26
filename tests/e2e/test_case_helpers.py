# -*- coding: utf-8 -*-
from __future__ import print_function

import io
import os

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_text



class CaseHelpersTest(MailmanTestCase):
    def test_create_list_and_config(self):
        description = u'\xdcn\xefcode list'
        self.create_list('t1', description=description, max_message_size=10)
        cfg = self.list_config('t1')
        self.assertEqual(cfg['max_message_size'], 10)
        self.assertEqual(to_text(cfg['description'], 'utf-8'), description)
        self.assertEqual(self.smtp.messages, [])

    def test_subscribe_regular_and_digest(self):
        self.create_list('t1')
        self.subscribe('t1', 'b@example.com', 'a@example.com')
        self.subscribe('t1', 'D@example.com', 'c@example.com', digest=True,
                       realnames={'c@example.com': u'C Ce'})
        self.assertEqual(self.members('t1', 'regular'),
                         ['a@example.com', 'b@example.com'])
        self.assertEqual(self.members('t1', 'digest'),
                         ['c@example.com', 'd@example.com'])
        self.assertEqual(len(self.members('t1')), 4)

    def test_reset_var_isolation_a(self):
        self.create_list('iso')
        self.assertIn('iso', self.run_bin('list_lists', '-b').out.split())

    def test_reset_var_isolation_b(self):
        self.assertNotIn('iso', self.run_bin('list_lists', '-b').out.split())

    def test_error_log_fails_test(self):
        path = os.path.join(env.VAR, 'logs', 'error')
        with io.open(path, 'w', encoding='utf-8') as f:
            f.write(u'boom\n')
        with self.assertRaises(AssertionError) as cm:
            self.tearDown()
        self.assertIn('boom', str(cm.exception))
        # Leave a clean log so the real tearDown passes.
        open(path, 'w').close()

    def test_error_log_allowed(self):
        self.allow_errors = True
        path = os.path.join(env.VAR, 'logs', 'error')
        with io.open(path, 'w', encoding='utf-8') as f:
            f.write(u'boom\n')
        self.tearDown()

    def test_run_bin_failure_asserts(self):
        res = self.run_bin('list_members', 'nosuchlist')
        self.assertNotEqual(res.rc, 0)
        with self.assertRaises(AssertionError):
            self.assert_ok(res)
