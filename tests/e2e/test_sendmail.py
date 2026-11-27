# -*- coding: utf-8 -*-
"""Handlers/Sendmail.py, the delivery module that pipes each message to
the sendmail program (DELIVERY_MODULE = 'Sendmail').

The module refuses to run as shipped: its process() starts with
``assert 0`` and the site is told to comment that line out.  The tests run
it once as shipped and otherwise with PYTHONOPTIMIZE=1, which drops the
assert as commenting it out would.  SENDMAIL_CMD is mmtest/fakesendmail.py,
which logs its arguments and the message it reads; the command goes
through the shell, as the module's warnings say.
"""
from __future__ import print_function

import io
import json
import os
import shutil
import tempfile
import unittest

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_text
from mmtest.mailflow import HOST, MailFlowMixin

OWNER = 'owner@example.com'
A = 'a@example.com'
B = 'b@example.com'
BOUNCES = 'test-bounces@' + HOST



class SendmailBase(MailFlowMixin, MailmanTestCase):
    def setUp(self):
        super(SendmailBase, self).setUp()
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        self.sendmail_log = os.path.join(d, 'sendmail.log')
        fake = os.path.join(env.SRC, 'tests', 'mmtest', 'fakesendmail.py')
        self.env['MMTEST_SETTINGS'] = repr({
            'DELIVERY_MODULE': 'Sendmail',
            'SENDMAIL_CMD': '%s %s' % (env.PYTHON, fake)})
        self.env['MMTEST_SENDMAIL_LOG'] = self.sendmail_log
        self.env['PYTHONOPTIMIZE'] = '1'
        self.create_list('test', owner=OWNER)

    def calls(self):
        """The sendmail runs, as (argv, data) pairs."""
        if not os.path.exists(self.sendmail_log):
            return []
        with io.open(self.sendmail_log, encoding='utf-8') as fp:
            return [(r['argv'], r['data'])
                    for r in (json.loads(l) for l in fp)]

    def post_from(self, sender, body=u'Body\n'):
        self.assert_ok(self.post('test', self.make_message(
            sender=sender, body=body)))



class ShippedTest(SendmailBase):
    def test_refuses_to_run_as_shipped(self):
        del self.env['PYTHONOPTIMIZE']
        self.subscribe('test', A)
        self.allow_errors = True
        self.allow_shunt = True
        self.post_from(A)
        self.drain()
        self.assertEqual([], self.calls())
        self.assertEqual(1, len(self.queue('shunt')))
        self.assertIn('AssertionError: Use of the Sendmail.py delivery '
                      'module is highly discouraged', self.log('error'))



class SendmailTest(SendmailBase):
    def test_delivery(self):
        self.subscribe('test', A, B)
        self.post_from(A)
        self.drain()
        calls = self.calls()
        self.assertEqual(1, len(calls))
        argv, data = calls[0]
        # -f and the envelope sender, then the recipients; no -i or -oi,
        # so a real sendmail would end the message at a lone dot.
        self.assertEqual(['-f', BOUNCES], argv[:2])
        self.assertEqual([A, B], sorted(argv[2:]))
        self.assertEqual([], self.smtp.messages)
        self.assertIn('post to test from %s, size=%d, success' %
                      (A, len(data)), self.log('post'))
        # The message as str() gives it: with its Unix From_ line, and
        # without the list's header and footer, which SMTPDirect adds
        # (Decorate is not in the pipeline), and without the Errors-To:
        # and Sender: headers that SMTPDirect sets.
        self.assertTrue(data.startswith(u'From '), data[:80])
        head, body = data.split(u'\n\n', 1)
        self.assertIn(u'\nSubject: [Test] Hello\n', head)
        self.assertNotIn(u'\nErrors-To:', head)
        self.assertNotIn(u'\nSender:', head)
        self.assertEqual(u'Body\n', body)

    def test_lone_dot_is_passed_unchanged(self):
        self.subscribe('test', A)
        self.post_from(A, body=u'one\n.\ntwo\n..three\n')
        self.drain()
        argv, data = self.calls()[0]
        self.assertTrue(data.endswith(u'\n\none\n.\ntwo\n..three\n'), data)
        self.assertNotIn('-i', argv)
        self.assertNotIn('-oi', argv)

    def test_no_recipients(self):
        # A list without members: the module returns at once.
        self.configure('test', generic_nonmember_action=0)
        self.post_from('x@example.org')
        self.drain()
        self.assertEqual([], self.calls())

    def test_recipients_split_by_command_line_length(self):
        # A chunk is closed once its addresses (each counted with one
        # separator) exceed MAX_CMDLINE (3000) characters: the address
        # that crosses the limit is the last one of the chunk.  These
        # addresses take 45 + 1 characters, 66 of them make 3036.
        members = ['member%03d-with-a-rather-long-name@example.com' % i
                   for i in range(150)]
        self.subscribe('test', *members)
        self.post_from(members[0])
        self.drain()
        calls = self.calls()
        chunks = [argv[2:] for argv, data in calls]
        self.assertEqual([66, 66, 18], [len(c) for c in chunks])
        self.assertEqual(sorted(members),
                         sorted(sum(chunks, [])))
        for argv, data in calls:
            self.assertEqual(['-f', BOUNCES], argv[:2])
            self.assertEqual(calls[0][1], data)
        self.assertEqual(3, self.log('post').count(', success'))

    def test_failure_shunts_the_post(self):
        # A non-zero exit logs the failure, then the success line too,
        # and raises SomeRecipientsFailed without the arguments it takes:
        # the TypeError shunts the post.  See KNOWN-BUGS: "Sendmail.py
        # cannot report a failed delivery".
        self.env['MMTEST_SENDMAIL_RC'] = '75'
        self.subscribe('test', A, B)
        self.allow_errors = True
        self.allow_shunt = True
        self.post_from(A)
        self.drain()
        argv, data = self.calls()[0]
        post = self.log('post')
        self.assertIn('post to test from %s, size=%d, failure=75' %
                      (A, len(data)), post)
        self.assertIn('post to test from %s, size=%d, success' %
                      (A, len(data)), post)
        self.assertEqual(1, len(self.queue('shunt')))
        self.assertEqual([], self.queue_all('retry'))
        self.assertIn("TypeError: SomeRecipientsFailed.__init__() missing 2 "
                      "required positional arguments: 'tempfailures' and "
                      "'permfailures'", self.log('error'))

    @unittest.expectedFailure
    def test_failure_is_retried(self):
        # See KNOWN-BUGS: "Sendmail.py cannot report a failed delivery".
        self.env['MMTEST_SENDMAIL_RC'] = '75'
        self.subscribe('test', A, B)
        self.allow_errors = True
        self.allow_shunt = True
        self.post_from(A)
        self.drain(ignore=('retry',))
        self.assertEqual([], self.queue_all('shunt'))
        self.assertNotIn(', success', self.log('post'))
        self.assertEqual(1, len(self.queue('retry')))

    def test_shell_quote_in_address_breaks_the_command(self):
        # The recipients are put on a shell command line unquoted: an
        # address with a quote makes the shell fail, so sendmail never
        # runs and the failure path is taken (as above, the post is
        # shunted).
        self.add_raw_member('test', "o'brien@example.com")
        self.allow_errors = True
        self.allow_shunt = True
        self.configure('test', generic_nonmember_action=0)
        self.post_from('x@example.org')
        self.drain()
        self.assertEqual([], self.calls())
        self.assertIn(', failure=2', self.log('post'))
        self.assertEqual(1, len(self.queue('shunt')))

    def test_command_that_ends_before_reading_the_message(self):
        # The same with a message larger than a pipe holds: the shell has
        # ended before the message is written, the write fails, and the
        # exit status still decides.
        self.add_raw_member('test', "o'brien@example.com")
        self.allow_errors = True
        self.allow_shunt = True
        self.configure('test', generic_nonmember_action=0,
                       max_message_size=0)
        self.post_from('x@example.org', body=(u'x' * 75 + u'\n') * 20000)
        self.drain()
        self.assertEqual([], self.calls())
        self.assertIn(', failure=2', self.log('post'))
        self.assertEqual(1, len(self.queue('shunt')))
