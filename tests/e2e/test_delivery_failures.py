# -*- coding: utf-8 -*-
"""Delivery failures and queue handling: Queue/{OutgoingRunner,RetryRunner,
VirginRunner,Switchboard,Runner}, Handlers/SMTPDirect, bin/{unshunt,
show_qfiles,discard} and cron/cull_bad_shunt.

The SMTP sink answers per recipient (``refuse(rcpt, code)``) or per
connection (``refuse_connection(code)``).  Mailman treats a recipient
refusal below 500 (and 552) as temporary: the message, reduced to those
recipients, goes to the retry queue; 5xx is permanent and scores a bounce.

Retry timing is not waited for.  By default a retry entry is due in an hour
(``DELIVERY_RETRY_WAIT``), so it stays in ``retry``; ``drain(ignore=
('retry',))`` runs the queues without counting it as unfinished.  Tests that
need the retry to happen set ``MMTEST_DELIVERY_RETRY_WAIT=0`` (and
``MMTEST_DELIVERY_RETRY_PERIOD``), which tests/mmtest/cfg/mm_cfg.py turns
into the Mailman settings, and run the runners one at a time (``step``)
because with refusals still in force a plain ``drain`` would retry for ever.

Queue entries are inspected with bin/dumpdb (message and metadata) and
bin/show_qfiles (message only).
"""
from __future__ import print_function

import ast
import io
import os
import re
import shutil
import socket
import time

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.mailflow import HOST, MailFlowMixin

OWNER = 'owner@example.com'
# notices to the list owner
NOTICES = 'test-owner@' + HOST
A = 'a@example.com'
B = 'b@example.com'
C = 'c@example.com'
OUT, IN, RETRY, VIRGIN = ('OutgoingRunner', 'IncomingRunner',
                          'RetryRunner', 'VirginRunner')



class DeliveryBase(MailFlowMixin, MailmanTestCase):
    members = (A, B)

    def setUp(self):
        super(DeliveryBase, self).setUp()
        self.create_list('test', owner=OWNER)
        self.subscribe('test', *self.members)

    def post_member(self, sender=A, listname='test'):
        self.smtp.clear()
        self.assert_ok(self.post(listname, self.make_message(
            sender=sender, to='%s@%s' % (listname, HOST))))

    def step(self, *runners):
        """Run each runner once, in this order (``drain`` runs all of them
        in a fixed order, as often as needed).  Note that ``qrunner -o``
        stops after one queue entry, so name a runner twice for two."""
        for name in runners:
            self.assert_ok(self.run_bin('qrunner', '-r', name, '-o'))

    def qpath(self, queue, name):
        return os.path.join(env.VAR, 'qfiles', queue, name)

    def only_entry(self, queue):
        entries = self.queue(queue)
        self.assertEqual(len(entries), 1, 'entries in %s: %r' %
                         (queue, self.queue_all(queue)))
        return entries[0]

    def metadata(self, queue, key, name=None):
        """Text of metadata ``key`` of the one entry of ``queue``, as bin/
        dumpdb prints it."""
        res = self.run_bin('dumpdb', self.qpath(
            queue, name or self.only_entry(queue)))
        self.assert_ok(res)
        found = re.findall(r"^\s+'%s': (.*?),?$" % re.escape(key), res.out,
                           re.M)
        self.assertEqual(len(found), 1, '%s in:\n%s' % (key, res.out))
        return found[0]

    def recips(self, queue):
        """Sorted recipients of the one entry of ``queue``."""
        return sorted(ast.literal_eval(self.metadata(queue, 'recips')))

    def show(self, queue, name=None):
        res = self.run_bin('show_qfiles', '-q', self.qpath(
            queue, name or self.only_entry(queue)))
        self.assert_ok(res)
        return res.out

    def envelopes(self, msgs=None):
        """Sorted recipient lists of what the sink got."""
        if msgs is None:
            msgs = self.delivered()
        return sorted(sorted(m.rcpttos) for m in msgs)

    def assert_queues_empty(self, *names):
        for name in names:
            self.assertEqual(self.queue_all(name), [], name)



class TemporaryFailureTest(DeliveryBase):
    def test_temporary_failure_goes_to_retry(self):
        self.smtp.refuse(B, 451, 'try later')
        self.post_member()
        self.drain(ignore=('retry',))
        # a got the message; b is waiting in the retry queue, alone.
        msgs = self.delivered()
        self.assertEqual([[A]], self.envelopes())
        self.assert_delivered_golden('delivery_temporary_failure_a', msgs[0])
        self.assertEqual([B], self.recips('retry'))
        self.assert_queues_empty('out', 'bounces')
        self.assertEqual({}, self.bounce_info())
        # The entry keeps the (decorated) message and is due in an hour.
        self.assertIn('Subject: [Test] Hello', self.show('retry'))
        self.assertEqual('True', self.metadata('retry', 'decorated'))
        self.assertEqual('1', self.metadata('retry', 'last_recip_count'))
        wait = (float(self.metadata('retry', 'deliver_after')) -
                float(self.metadata('retry', 'received_time')))
        self.assertTrue(3590 < wait < 3700, wait)
        self.assertIn('delivery to %s failed with code 451: try later' % B,
                      self.log('smtp-failure'))

    def test_retry_that_is_not_due_stays_in_retry(self):
        self.smtp.refuse(B, 451)
        self.post_member()
        self.drain(ignore=('retry',))
        self.assertEqual([B], self.recips('retry'))
        # The recipient would accept now, but the entry is not due.
        self.smtp.reset_rules()
        self.smtp.clear()
        self.drain(ignore=('retry',))
        self.assertEqual([], self.delivered())
        self.assertEqual([B], self.recips('retry'))
        # Without ignore the queue counts as busy.
        with self.assertRaises(AssertionError) as cm:
            self.drain(max_rounds=2)
        self.assertIn('queues not empty after 2 rounds: retry',
                      str(cm.exception))

    def test_retry_is_delivered_when_due(self):
        self.env['MMTEST_DELIVERY_RETRY_WAIT'] = '0'
        self.smtp.refuse(B, 451)
        self.post_member()
        self.step(IN, OUT)
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([B], self.recips('retry'))
        self.assert_queues_empty('out', 'in')
        self.smtp.reset_rules()
        self.smtp.clear()
        self.drain()
        msgs = self.delivered()
        self.assertEqual([[B]], self.envelopes())
        self.assert_delivered_golden('delivery_retry_delivered', msgs[0])
        self.assert_queues_empty('retry', 'out', 'bounces')
        self.assertEqual({}, self.bounce_info())

    def test_552_is_a_temporary_failure(self):
        # RFC 2821 mixed up "too many recipients" and 552; Mailman retries.
        self.smtp.refuse(B, 552, 'too many recipients')
        self.post_member()
        self.drain(ignore=('retry',))
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([B], self.recips('retry'))
        self.assertEqual({}, self.bounce_info())

    def test_persistent_failure_is_dropped_without_progress(self):
        # When a retry makes no progress and DELIVERY_RETRY_PERIOD is over,
        # the entry is dropped: no bounce, nothing left.
        self.env['MMTEST_DELIVERY_RETRY_WAIT'] = '0'
        self.env['MMTEST_DELIVERY_RETRY_PERIOD'] = '0'
        self.smtp.refuse(B, 451)
        self.post_member()
        self.step(IN, OUT)
        self.assertEqual([B], self.recips('retry'))
        self.drain()
        self.assertEqual([[A]], self.envelopes())
        self.assert_queues_empty('retry', 'out', 'bounces', 'shunt')
        self.assertEqual({}, self.bounce_info())
        # Two attempts were made.
        self.assertEqual(2, self.log('smtp-failure').count(
            'delivery to %s failed with code 451' % B))

    def test_retry_with_progress_keeps_trying(self):
        # One of two recipients is delivered on the retry: that is
        # progress, so the entry survives a zero retry period and the
        # recipient that is left is tried again.
        self.env['MMTEST_DELIVERY_RETRY_WAIT'] = '0'
        self.env['MMTEST_DELIVERY_RETRY_PERIOD'] = '0'
        self.create_list('test2', owner=OWNER)
        self.subscribe('test2', A, B, C)
        self.smtp.refuse(B, 451)
        self.smtp.refuse(C, 451)
        self.post_member(listname='test2')
        self.step(IN, OUT)
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([B, C], self.recips('retry'))
        self.smtp.reset_rules()
        self.smtp.refuse(C, 451)
        self.step(RETRY, OUT)
        self.assertEqual([[A], [B]], self.envelopes())
        self.assertEqual([C], self.recips('retry'))
        self.assertEqual('1', self.metadata('retry', 'last_recip_count'))



class PermanentFailureTest(DeliveryBase):
    members = (A, B, C)

    def test_permanent_failure_registers_bounce(self):
        self.smtp.refuse(B, 550, 'no such user')
        self.post_member()
        self.drain()
        self.assertEqual([[A, C]], self.envelopes())
        self.assert_delivered_golden('delivery_permanent_failure',
                                     self.delivered()[0])
        # Nothing to retry; the recipient scored a bounce.
        self.assert_queues_empty('retry', 'out', 'bounces')
        self.assertEqual({B: (1.0, 3, False)}, self.bounce_info())
        self.assertIn('delivery to %s failed with code 550: no such user' % B,
                      self.log('smtp-failure'))
        self.assertIn('test: %s bounce score: 1.0' % B, self.log('bounce'))

    def test_mixed_failures_split_between_bounce_and_retry(self):
        self.smtp.refuse(B, 550, 'no such user')
        self.smtp.refuse(C, 450, 'mailbox busy')
        self.post_member()
        self.drain(ignore=('retry',))
        self.assertEqual([[A]], self.envelopes())
        self.assertEqual([C], self.recips('retry'))
        self.assertEqual({B: (1.0, 3, False)}, self.bounce_info())

    def test_permanent_failure_of_everyone(self):
        for rcpt in (A, B, C):
            self.smtp.refuse(rcpt, 550)
        self.post_member()
        self.drain()
        self.assertEqual([], self.delivered())
        self.assert_queues_empty('retry', 'out', 'bounces')
        self.assertEqual(sorted([A, B, C]), sorted(self.bounce_info()))
        self.assertIn('All recipients refused', self.log('smtp-failure'))



class ConnectionFailureTest(DeliveryBase):
    def test_connection_refused_whole_message(self):
        # 421 at MAIL FROM: nobody got the message, all recipients retry.
        self.smtp.refuse_connection(421)
        self.post_member()
        self.drain(ignore=('retry',))
        self.assertEqual([], self.delivered())
        self.assertEqual([A, B], self.recips('retry'))
        self.assert_queues_empty('out', 'bounces')
        self.assertEqual({}, self.bounce_info())
        self.assertIn('SMTP session failure: 421', self.log('smtp-failure'))

    def test_connection_recovers_on_retry(self):
        self.env['MMTEST_DELIVERY_RETRY_WAIT'] = '0'
        self.smtp.refuse_connection(421)
        self.post_member()
        self.step(IN, OUT)
        self.assertEqual([A, B], self.recips('retry'))
        self.smtp.reset_rules()
        self.drain()
        self.assertEqual([[A, B]], self.envelopes())
        self.assert_queues_empty('retry', 'out')

    def test_permanent_connection_refusal_drops_message(self):
        # A 5xx for the whole session (other than 552) is logged but the
        # recipients are not marked as failed: no retry and no bounce, the
        # message is gone.
        self.smtp.refuse_connection(554)
        self.post_member()
        self.drain()
        self.assertEqual([], self.delivered())
        self.assert_queues_empty('retry', 'out', 'bounces', 'shunt')
        self.assertEqual({}, self.bounce_info())
        self.assertIn('SMTP session failure: 554', self.log('smtp-failure'))

    def test_sink_down(self):
        # Nothing listens on the SMTP port: a socket error, handled like a
        # temporary failure of every recipient.  The port stays bound (but
        # not listening) for the whole test, so that no other test can take
        # it; a connection to it is refused.
        probe = socket.socket()
        self.addCleanup(probe.close)
        probe.bind(('127.0.0.1', 0))
        self.env['MMTEST_SMTP_PORT'] = str(probe.getsockname()[1])
        self.post_member()
        self.drain(ignore=('retry',))
        self.assertEqual([], self.delivered())
        self.assertEqual([A, B], self.recips('retry'))
        self.assert_queues_empty('out', 'bounces')
        failure = self.log('smtp-failure')
        self.assertIn('Low level smtp error:', failure)
        self.assertIn('Connection refused', failure)
        self.assertEqual({}, self.bounce_info())



class ShuntTest(DeliveryBase):
    def setUp(self):
        super(ShuntTest, self).setUp()
        self.allow_shunt = True
        self.allow_errors = True

    def shunt_message(self):
        """Post to the list and remove the list before the incoming runner
        sees the entry: it is shunted."""
        self.post_member()
        self.assert_ok(self.run_bin('rmlist', 'test'))
        self.drain()
        self.assertEqual([], self.delivered())

    def recreate_list(self):
        self.create_list('test', owner=OWNER)
        self.subscribe('test', *self.members)

    def test_shunt_and_unshunt(self):
        self.shunt_message()
        name = self.only_entry('shunt')
        self.assert_queues_empty('in', 'out', 'virgin')
        self.assertIn('Dequeuing message destined for missing list: test',
                      self.log('error'))
        shown = self.show('shunt')
        self.assertIn('Subject: Hello', shown)
        self.assertIn('Message-ID: <mmtest-0001@example.com>', shown)
        # The entry is shown by show_qfiles with a delimiter line, too.
        res = self.run_bin('show_qfiles', self.qpath('shunt', name))
        self.assert_ok(res)
        self.assertTrue(res.out.startswith(
            '====================> ' + self.qpath('shunt', name) + '\n'),
            res.out)
        # With the list back, unshunt puts it into the incoming queue and
        # it is delivered.
        self.recreate_list()
        res = self.run_bin('unshunt')
        self.assert_ok(res)
        self.assertEqual('', res.out + res.err)
        self.assert_queues_empty('shunt')
        self.assertEqual(1, len(self.queue('in')))
        self.drain()
        msgs = self.delivered()
        self.assertEqual([[A, B]], self.envelopes())
        self.assert_delivered_golden('delivery_unshunted', msgs[0])

    def test_unshunt_of_an_entry_of_python2(self):
        # An entry that Mailman 2.1 left in the shunt queue under Python
        # 2 (tests/fixtures/py2/qfile.pck: the message object and the
        # metadata, pickled by cPickle) is delivered after the upgrade.
        # Decorate encodes the ISO-8859-1 body it adds the footer to as
        # quoted-printable, as it did in 2.1.39.
        self.allow_shunt = self.allow_errors = False
        name = '1764072000.5+%s.pck' % ('6' * 40)
        if not os.path.isdir(self.qpath('shunt', '')):
            os.makedirs(self.qpath('shunt', ''))
        shutil.copy(os.path.join(env.SRC, 'tests', 'fixtures', 'py2',
                                 'qfile.pck'), self.qpath('shunt', name))
        res = self.run_bin('unshunt')
        self.assert_ok(res)
        self.assertEqual('', res.out + res.err)
        self.assert_queues_empty('shunt')
        self.assertEqual(1, len(self.queue('in')))
        self.drain()
        self.assertEqual([[A, B]], self.envelopes())
        data = self.delivered()[0].data
        self.assertIn(b'Message-ID: <py2-qfile@example.com>', data)
        self.assertIn(b'Gr\xfc\xdfe aus der Warteschlange', data)
        self.assertIn(b'the queue of Python 2.', data)
        self.assertIn(b'8-bit: =E9=E8', data)

    def test_unshunt_from_another_directory(self):
        self.shunt_message()
        keep = self.only_entry('shunt')
        self.recreate_list()
        # Nothing in qfiles/bad: nothing happens, the shunt is untouched.
        self.assert_ok(self.run_bin('unshunt', self.qpath('bad', '')))
        self.assertEqual([keep], self.queue('shunt'))
        self.assertEqual([], self.queue('in'))

    def test_unshunt_skips_an_unreadable_entry(self):
        self.shunt_message()
        good = self.only_entry('shunt')
        bad = '1000000000.5+%s.pck' % ('0' * 40)
        with io.open(self.qpath('shunt', bad), 'wb') as f:
            f.write(b'not a pickle\n')
        self.recreate_list()
        res = self.run_bin('unshunt')
        self.assert_ok(res)
        self.assertIn('Cannot unshunt message', res.err)
        self.assertEqual(1, len(self.queue('in')))
        self.assertNotIn(good, self.queue('shunt'))
        # The unreadable one is not lost silently; it stays for inspection.
        self.assertEqual(
            [bad.replace('.pck', '.bak')],
            [f for f in self.queue_all('shunt')])

    def test_unshunt_usage(self):
        res = self.run_bin('unshunt', '-h')
        self.assert_ok(res)
        self.assertIn('Move a message from the shunt queue', res.out)
        res = self.run_bin('unshunt', 'x', 'y')
        self.assertEqual(1, res.rc)
        self.assertIn('Usage:', res.err)



class BadQueueTest(DeliveryBase):
    def test_unparseable_entry_is_preserved_and_runner_goes_on(self):
        self.allow_errors = True
        name = '1000000000.5+%s.pck' % ('1' * 40)
        self.post_member()
        with io.open(self.qpath('in', name), 'wb') as f:
            f.write(b'garbage, not a pickle\n')
        self.drain()
        # The good message was delivered; the bad entry moved to qfiles/bad.
        self.assertEqual([[A, B]], self.envelopes())
        self.assertEqual([], self.queue_all('in'))
        self.assertEqual([name.replace('.pck', '.psv')],
                         os.listdir(self.qpath('bad', '')))
        self.assertIn('Skipping and preserving unparseable message: ' +
                      name[:-4], self.log('error'))

    def test_backup_file_is_recovered(self):
        # An entry left as .bak by a crashed runner is picked up again.
        self.post_member()
        name = self.only_entry('in')
        os.rename(self.qpath('in', name),
                  self.qpath('in', name.replace('.pck', '.bak')))
        self.assertEqual([], self.queue('in'))
        self.drain()
        self.assertEqual([[A, B]], self.envelopes())
        self.assert_queues_empty('in')



class CullBadShuntTest(DeliveryBase):
    DAY = 86400

    def setUp(self):
        super(CullBadShuntTest, self).setUp()
        self.allow_shunt = True

    def make_file(self, queue, name, age_days):
        path = self.qpath(queue, name)
        if not os.path.isdir(os.path.dirname(path)):
            os.makedirs(os.path.dirname(path))
        with io.open(path, 'wb') as f:
            f.write(b'entry\n')
        then = time.time() - age_days * self.DAY
        os.utime(path, (then, then))

    def make_files(self):
        # The stale limit is seven days.
        self.make_file('shunt', 'old.pck', 8)
        self.make_file('shunt', 'new.pck', 6)
        self.make_file('bad', 'old.psv', 8)
        self.make_file('bad', 'new.psv', 6)
        # Only regular files are looked at.
        os.makedirs(self.qpath('shunt', 'olddir'))
        old = time.time() - 9 * self.DAY
        os.utime(self.qpath('shunt', 'olddir'), (old, old))

    def test_old_files_are_removed(self):
        self.make_files()
        res = self.run_cron('cull_bad_shunt')
        self.assert_ok(res)
        self.assertEqual('', res.out + res.err)
        self.assertEqual(['new.pck', 'olddir'],
                         sorted(os.listdir(self.qpath('shunt', ''))))
        self.assertEqual(['new.psv'], os.listdir(self.qpath('bad', '')))

    def test_old_files_are_archived_when_a_directory_is_set(self):
        archive = os.path.join(env.VAR, 'cull-archive')
        os.makedirs(archive)
        self.env['MMTEST_BAD_SHUNT_ARCHIVE_DIRECTORY'] = archive
        self.make_files()
        self.assert_ok(self.run_cron('cull_bad_shunt'))
        self.assertEqual(['old.pck', 'old.psv'], sorted(os.listdir(archive)))
        self.assertEqual(['new.pck', 'olddir'],
                         sorted(os.listdir(self.qpath('shunt', ''))))
        self.assertEqual(['new.psv'], os.listdir(self.qpath('bad', '')))

    def test_unusable_archive_directory_deletes(self):
        self.env['MMTEST_BAD_SHUNT_ARCHIVE_DIRECTORY'] = os.path.join(
            env.VAR, 'no-such-directory')
        self.make_files()
        res = self.run_cron('cull_bad_shunt')
        self.assert_ok(res)
        self.assertIn('no-such-directory not usable.', res.err)
        self.assertEqual(['new.psv'], os.listdir(self.qpath('bad', '')))
        self.assertEqual(['new.pck', 'olddir'],
                         sorted(os.listdir(self.qpath('shunt', ''))))

    def test_usage(self):
        res = self.run_cron('cull_bad_shunt', '-h')
        self.assert_ok(res)
        self.assertIn('Cull bad and shunt queues', res.out)
        res = self.run_cron('cull_bad_shunt', 'extra')
        self.assertEqual(1, res.rc)
        self.assertIn('Usage:', res.err)



class DiscardTest(DeliveryBase):
    def held(self):
        data = os.path.join(env.VAR, 'data')
        return sorted(f for f in os.listdir(data)
                      if f.startswith('heldmsg-test-') and
                      f.endswith('.pck'))

    def hold_post(self, sender='stranger@example.org'):
        # A non-member post is held; the sender and the owner are told.
        self.smtp.clear()
        self.assert_ok(self.post('test', self.make_message(sender=sender)))
        self.drain()
        return list(self.smtp.messages)

    def test_discard_held(self):
        notices = self.hold_post()
        # The notices are the ones of VirginQueueTest.
        self.assertEqual([['stranger@example.org'], [NOTICES]],
                         self.envelopes(notices))
        self.assert_delivered_golden(
            'delivery_virgin_owner', self.only(notices, NOTICES))
        self.assert_delivered_golden(
            'delivery_virgin_sender',
            self.only(notices, 'stranger@example.org'))
        held = self.held()
        self.assertEqual(1, len(held))
        self.smtp.clear()
        res = self.run_bin('discard', os.path.join(env.VAR, 'data', held[0]))
        self.assert_ok(res)
        self.assertEqual('Discarded held msg #1 for list test\n', res.out)
        self.assertEqual([], self.held())
        # Discarding sends nothing, and the post is not delivered.
        self.drain()
        self.assertEqual([], self.delivered())
        self.assertEqual([], [f for f in os.listdir(
            os.path.join(env.VAR, 'data')) if f.startswith('heldmsg-')])

    def test_discard_several_quietly(self):
        self.hold_post()
        self.hold_post()
        held = self.held()
        self.assertEqual(2, len(held))
        res = self.run_bin('discard', '-q', *[
            os.path.join(env.VAR, 'data', h) for h in held])
        self.assert_ok(res)
        self.assertEqual('', res.out + res.err)
        self.assertEqual([], self.held())

    def test_discard_ignores_what_is_not_a_held_message(self):
        self.hold_post()
        res = self.run_bin('discard', 'nonsense.txt')
        self.assert_ok(res)
        self.assertIn('Ignoring non-held message: nonsense.txt', res.err)
        self.assertEqual(1, len(self.held()))
        res = self.run_bin('discard')
        self.assertEqual('Nothing to do.\n', res.out)
        res = self.run_bin('discard', '-h')
        self.assert_ok(res)
        self.assertIn('Discard held messages.', res.out)



class VirginQueueTest(DeliveryBase):
    def test_virgin_queue_messages(self):
        # The owner's and the sender's notices of a held post are born in
        # the virgin queue, and CookHeaders and the outgoing queue are all
        # they go through: no list footer, no subject prefix.
        self.smtp.clear()
        self.assert_ok(self.post('test', self.make_message(
            sender='stranger@example.org')))
        self.step(IN)
        entries = self.queue('virgin')
        self.assertEqual(2, len(entries))
        self.assert_queues_empty('out')
        queued = dict(
            (re.search(r'^To: (.*)$', self.show('virgin', e), re.M).group(1),
             self.show('virgin', e)) for e in entries)
        self.assertEqual(['stranger@example.org', NOTICES], sorted(queued))
        # qrunner -o stops after one queue entry.
        self.step(VIRGIN, VIRGIN)
        self.assert_queues_empty('virgin')
        self.assertEqual(2, len(self.queue('out')))
        self.step(OUT, OUT)
        msgs = self.delivered()
        self.assertEqual([['stranger@example.org'], [NOTICES]],
                         self.envelopes(msgs))
        owner = self.only(msgs, NOTICES)
        sender = self.only(msgs, 'stranger@example.org')
        self.assert_delivered_golden('delivery_virgin_owner', owner)
        self.assert_delivered_golden('delivery_virgin_sender', sender)
        # What the creator put into the message survived the runner.
        for to, text in queued.items():
            data = (owner if to == NOTICES else sender).data
            for header in ('Subject', 'From', 'To'):
                found = re.findall(r'^%s: .*$' % header,
                                   text.split('\n\n')[0], re.M)
                self.assertEqual(1, len(found), text)
                self.assertIn(found[0].encode('utf-8'), data, found[0])
            self.assertNotIn(b'Test mailing list', data)
