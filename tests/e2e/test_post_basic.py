from __future__ import print_function

import io
import os

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.mailflow import MailFlowMixin



class PostBasicTest(MailFlowMixin, MailmanTestCase):
    def setUp(self):
        super(PostBasicTest, self).setUp()
        self.create_list('test')
        self.subscribe('test', 'a@example.com', 'b@example.com')

    def test_member_post_delivered(self):
        raw = self.make_message(sender='a@example.com')
        self.assert_ok(self.post('test', raw))
        self.drain()
        msgs = self.delivered()
        self.assertEqual(len(msgs), 1)
        self.assertEqual(sorted(msgs[0].rcpttos),
                         ['a@example.com', 'b@example.com'])
        self.assert_delivered_golden('post_basic_member', msgs[0])

    def test_archive_queue_written(self):
        raw = self.make_message(sender='a@example.com',
                                subject='Archive me please')
        self.assert_ok(self.post('test', raw))
        self.drain()
        path = os.path.join(env.VAR, 'archives', 'private', 'test.mbox',
                            'test.mbox')
        with io.open(path, encoding='utf-8', errors='replace') as f:
            self.assertIn(u'Subject: [Test] Archive me please', f.read())
