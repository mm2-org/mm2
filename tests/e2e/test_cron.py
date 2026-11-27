# -*- coding: utf-8 -*-
"""cron/checkdbs, cron/mailpasswds and cron/gate_news.

The other cron scripts are covered where their subject is: senddigests and
bumpdigests in test_digest, disabled in test_bounces, nightly_gzip in
test_archive and cull_bad_shunt in test_delivery_failures.

gate_news needs an NNTP server.  The tests here point the list at port 9
of the loopback interface, where nothing listens, so that no network is
used and the connection is refused at once; test_news runs it against a
fake NNTP server."""
from __future__ import print_function

import email
import os
import shutil

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_text
from mmtest.mailflow import HOST, MailFlowMixin

OWNER = 'test-owner@' + HOST
# Mailman prints the time of a pending request with time.ctime(); the
# normaliser masks that as <DATE> already.



class CheckdbsTest(MailFlowMixin, MailmanTestCase):
    def setUp(self):
        super(CheckdbsTest, self).setUp()
        self.create_list('test')
        self.subscribe('test', 'a@example.com')

    def command(self, listname, body, sender):
        raw = self.raw(body, sender=sender,
                       to='%s-request@%s' % (listname, HOST))
        return self.flow(listname, raw, script='request')

    def checkdbs(self, *args):
        self.smtp.clear()
        self.assert_ok(self.run_cron('checkdbs', *args))
        self.drain()
        return list(self.smtp.messages)

    def held(self, listname='test'):
        found = os.listdir(os.path.join(env.VAR, 'data'))
        return sorted(f for f in found
                      if f.startswith('heldmsg-%s-' % listname))

    def hold_post(self, listname='test', subject='Let me in',
                  sender='stranger@example.org', **kw):
        raw = self.make_message(sender=sender, subject=subject,
                                to='%s@%s' % (listname, HOST), **kw)
        self.flow(listname, raw)

    def test_pending_requests(self):
        # One of each kind of request: a held post, a subscription waiting
        # for approval and an unsubscription waiting for approval.
        self.configure('test', subscribe_policy=2, unsubscribe_policy=1)
        self.hold_post()
        self.command('test', u'subscribe', 'new@example.com')
        self.command('test', u'unsubscribe', 'a@example.com')
        msgs = self.checkdbs()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        text = to_text(msgs[0].data, 'utf-8', errors='replace')
        self.assertIn(u'Subject: 3 Test moderator request(s) waiting', text)
        self.assertIn(u'Pending subscriptions:\n    new@example.com ', text)
        self.assertIn(u'Pending unsubscriptions:\n    a@example.com\n', text)
        self.assertIn(u'From: stranger@example.org on ', text)
        self.assertIn(u'Subject: Let me in\n', text)
        self.assert_delivered_golden('cron_checkdbs_pending_requests',
                                     msgs[0])
        # Nothing is decided by the check.
        self.assertEqual(len(self.held()), 1)

    def test_no_pending_requests(self):
        # Positive control: with a request pending, mail is sent.
        self.assertEqual(self.checkdbs(), [])
        self.hold_post()
        self.assertEqual(len(self.checkdbs()), 1)

    def test_only_lists_with_requests_are_reported(self):
        self.create_list('quiet')
        self.hold_post()
        msgs = self.checkdbs()
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])

    def test_old_requests_expire(self):
        # max_days_to_hold: the old post is discarded, the new one stays
        # and the owner is told about both.
        self.configure('test', max_days_to_hold=1)
        self.hold_post(subject='Old post')
        self.age_requests('test', 2)
        self.hold_post(subject='New post')
        self.assertEqual(len(self.held()), 2)
        msgs = self.checkdbs()
        self.assertEqual(len(self.held()), 1)
        text = to_text(msgs[0].data, 'utf-8', errors='replace')
        self.assertIn(u'Subject: 1 Test moderator request(s) waiting', text)
        self.assertIn(u'Notice: 1 old request(s) automatically expired.',
                      text)
        self.assertIn(u'Subject: New post', text)
        self.assertNotIn(u'Subject: Old post', text)
        self.assert_delivered_golden('cron_checkdbs_expired_and_pending',
                                     msgs[0])

    def test_all_requests_expired(self):
        self.configure('test', max_days_to_hold=1)
        self.hold_post()
        self.age_requests('test', 2)
        msgs = self.checkdbs()
        self.assertEqual(self.held(), [])
        self.assertEqual([m.rcpttos for m in msgs], [[OWNER]])
        text = to_text(msgs[0].data, 'utf-8', errors='replace')
        self.assertIn(u'Subject: Test moderator request check result', text)
        self.assertNotIn(u'moderator request(s) waiting', text)
        self.assert_delivered_golden('cron_checkdbs_all_expired', msgs[0])

    def test_old_requests_are_kept_without_expiry(self):
        self.configure('test', max_days_to_hold=0)
        self.hold_post()
        self.age_requests('test', 400)
        msgs = self.checkdbs()
        self.assertEqual(len(self.held()), 1)
        self.assertEqual(len(msgs), 1)
        self.assertNotIn(b'automatically expired', msgs[0].data)

    def test_german_list_with_non_ascii_post(self):
        self.create_list('de', language='de', description=u'Liste')
        self.hold_post('de', subject=u'Grüße aus München',
                       charset='iso-8859-1')
        msgs = self.checkdbs()
        self.assertEqual([m.rcpttos for m in msgs],
                         [['de-owner@' + HOST]])
        # the list's charset
        msg = email.message_from_bytes(msgs[0].data)
        self.assertEqual(msg.get_content_charset(), 'utf-8')
        self.assertIn(u'Betreff: Grüße aus München'.encode('utf-8'),
                      msg.get_payload(decode=True))
        self.assert_delivered_golden('cron_checkdbs_german', msgs[0])

    def test_usage(self):
        res = self.run_cron('checkdbs', '-h')
        self.assert_ok(res)
        self.assertIn('Check for pending admin requests', res.out)
        res = self.run_cron('checkdbs', 'extra')
        self.assertEqual(res.rc, 1)
        self.assertIn('Check for pending admin requests', res.err)
        res = self.run_cron('checkdbs', '--bogus')
        self.assertEqual(res.rc, 1)
        self.assertIn('--bogus', res.err)
        self.assertEqual(self.smtp.messages, [])


# member of two lists
SHARED = 'shared@example.com'
# member of one list
SOLO = 'solo@example.com'
# member who switched reminders off
QUIET = 'quiet@example.com'



class MailpasswdsTest(MailFlowMixin, MailmanTestCase):
    """Every password is set explicitly: add_members makes random ones,
    which must never end up in a golden file."""

    def make_list(self, name, members, language='en', **attrs):
        self.create_list(name, language=language, **attrs)
        self.subscribe(name, *members)
        for member in members:
            self.set_member_password(name, member,
                                     '%s-%s' % (name, member.split('@')[0]))
        return name

    def reminders(self, *args):
        self.smtp.clear()
        self.assert_ok(self.run_cron('mailpasswds', *args))
        self.drain()
        return list(self.smtp.messages)

    def rcpts(self, msgs):
        return sorted(m.rcpttos[0] for m in msgs)

    def test_reminders_for_all_lists(self):
        # Order of the lists in the reminder follows the order of the
        # -l options, so that is what the golden file uses.
        self.make_list('one', [SHARED, SOLO])
        self.make_list('two', [SHARED])
        msgs = self.reminders('-l', 'one', '-l', 'two')
        self.assertEqual(self.rcpts(msgs), [SHARED, SOLO])
        text = to_text(self.only(msgs, SHARED).data, 'utf-8')
        self.assertLess(text.index('one-shared'), text.index('two-shared'))
        self.assert_each_delivered_golden('cron_mailpasswds', msgs, 2)

    def test_all_lists_without_option(self):
        self.make_list('one', [SOLO])
        self.make_list('two', [SHARED])
        msgs = self.reminders()
        self.assertEqual(self.rcpts(msgs), [SHARED, SOLO])
        # the site list has no members and sends nothing

    def test_listname_option_selects_lists(self):
        self.make_list('one', [SOLO])
        self.make_list('two', [SHARED])
        for option in ('-l', '--listname'):
            msgs = self.reminders(option, 'two')
            self.assertEqual(self.rcpts(msgs), [SHARED])
        text = to_text(msgs[0].data, 'utf-8')
        self.assertIn(u'two-shared', text)
        self.assertNotIn(u'one-solo', text)

    def test_send_reminders_off_skips_the_list(self):
        self.make_list('one', [SOLO], send_reminders=0)
        self.make_list('two', [SHARED])
        msgs = self.reminders()
        self.assertEqual(self.rcpts(msgs), [SHARED])

    def test_member_can_suppress_the_reminder(self):
        self.make_list('one', [SOLO, QUIET])
        self.set_member_option('one', QUIET, 'SuppressPasswordReminder')
        msgs = self.reminders()
        self.assertEqual(self.rcpts(msgs), [SOLO])

    def test_digest_members_are_reminded(self):
        self.make_list('one', [SOLO])
        self.subscribe('one', QUIET, digest=True)
        self.set_member_password('one', QUIET, 'digestpw')
        msgs = self.reminders()
        self.assertEqual(self.rcpts(msgs), [QUIET, SOLO])

    def test_separate_reminders_per_virtual_host(self):
        # With VIRTUAL_HOST_OVERVIEW (the default) lists are grouped by
        # their host_name: one reminder per host, each from that host.
        self.make_list('one', [SHARED], host_name='lists.example.net')
        self.make_list('two', [SHARED])
        msgs = self.reminders()
        self.assertEqual(self.rcpts(msgs), [SHARED, SHARED])
        for m in msgs:
            text = to_text(m.data, 'utf-8')
            self.assertEqual(text.count(u'-shared'), 1)
        self.assert_each_delivered_golden('cron_mailpasswds_hosts', msgs, 2)

    def test_german_list(self):
        self.make_list('de', [SOLO], language='de')
        msgs = self.reminders()
        self.assertEqual(self.rcpts(msgs), [SOLO])
        self.assertIn(b'charset="utf-8"', msgs[0].data)
        self.assert_delivered_golden('cron_mailpasswds_german', msgs[0])

    def test_language_tie_is_broken_deterministically(self):
        # A member of lists in as many languages of each gets the reminder
        # in the server's default language if it is one of them, else in
        # the first in sorted order, whatever the order of the lists.
        self.make_list('one', [SHARED], language='fr')
        self.make_list('two', [SHARED], language='de')
        self.make_list('three', [SOLO], language='de')
        self.make_list('four', [SOLO])
        for order in (('one', 'two', 'three', 'four'),
                      ('four', 'three', 'two', 'one')):
            args = []
            for name in order:
                args += ['-l', name]
            msgs = self.reminders(*args)
            self.assertEqual(self.subject(self.only(msgs, SHARED)),
                             u'%s Mitgliedschafts-Erinnerung' % HOST, order)
            self.assertEqual(self.subject(self.only(msgs, SOLO)),
                             u'%s mailing list memberships reminder' % HOST,
                             order)

    def subject(self, msg):
        import email
        from email.header import decode_header, make_header
        header = email.message_from_bytes(msg.data)['subject']
        return str(make_header(decode_header(header)))

    def test_long_list_address_is_wrapped(self):
        name = 'a-list-with-a-very-long-name'
        self.make_list(name, [SOLO])
        msgs = self.reminders()
        text = to_text(msgs[0].data, 'utf-8')
        self.assertIn(u'%s@%s\n' % (name, HOST), text)
        self.assertIn(u'           %-10s\n' % ('%s-solo' % name), text)
        self.assert_delivered_golden('cron_mailpasswds_long_address',
                                     msgs[0])

    def test_member_without_password_is_logged_and_skipped(self):
        self.make_list('one', [SOLO, QUIET])
        self.remove_member_password('one', QUIET)
        self.allow_errors = True
        msgs = self.reminders()
        self.assertEqual(self.rcpts(msgs), [SOLO])
        self.assertIn(u'password-less member %s for list one' % QUIET,
                      self.log('error'))

    def test_missing_site_list(self):
        self.make_list('one', [SOLO])
        self.allow_errors = True
        shutil.rmtree(os.path.join(env.VAR, 'lists', 'mailman'))
        self.smtp.clear()
        res = self.run_cron('mailpasswds')
        self.assertEqual(res.rc, 1)
        self.assertIn('Site list is missing: mailman', res.err)
        self.assertIn('Site list is missing: mailman', self.log('error'))
        self.assertEqual(self.smtp.messages, [])

    def test_usage(self):
        res = self.run_cron('mailpasswds', '-h')
        self.assert_ok(res)
        self.assertIn('Send password reminders', res.out)
        for args in (['extra'], ['--bogus']):
            res = self.run_cron('mailpasswds', *args)
            self.assertEqual(res.rc, 1)
            self.assertIn('Send password reminders', res.err)



class GateNewsTest(MailFlowMixin, MailmanTestCase):
    """There is no NNTP server.  The list's nntp_host is the loopback
    address, port 9 (discard), where nothing listens and the connection is
    refused immediately."""
    NNTP_HOST = '127.0.0.1:9'

    def setUp(self):
        super(GateNewsTest, self).setUp()
        self.create_list('test')

    def gate_news(self, *args):
        self.smtp.clear()
        return self.run_cron('gate_news', *args)

    def test_gate_news_disabled(self):
        # news gateway off (the default): the list is not looked at
        self.configure('test', gateway_to_mail=False,
                       nntp_host=self.NNTP_HOST, linked_newsgroup='x.y')
        self.assert_ok(self.gate_news())
        self.assertEqual(self.log('fromusenet'), u'')

    def test_gate_news_without_server(self):
        self.configure('test', gateway_to_mail=True,
                       nntp_host=self.NNTP_HOST, linked_newsgroup='x.y')
        res = self.gate_news()
        self.assert_ok(res)
        log = self.log('fromusenet')
        self.assertIn(u'error opening connection to nntp_host: '
                      u'127.0.0.1:9\n', log)
        self.assertIn(u"test: couldn't open newsgroup x.y: skipping", log)
        self.assertEqual(self.log('error'), u'')
        self.assertEqual(self.smtp.messages, [])
        self.assertEqual(self.queue('in'), [])
        # the lock is released
        self.assertEqual([n for n in os.listdir(
            os.path.join(env.VAR, 'locks')) if n.startswith('gate_news')],
            [])

    def test_usage(self):
        # gate_news tees stderr to var/logs/error before it looks at its
        # arguments: the usage errors are printed and logged.
        res = self.gate_news('-h')
        self.assert_ok(res)
        self.assertIn(u'Poll the NNTP servers', res.out)
        self.assertEqual(self.log('error'), u'')
        self.allow_errors = True
        res = self.gate_news('extra')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'No args are expected', res.err)
        self.assertIn(u'No args are expected', self.log('error'))
        res = self.gate_news('--bogus')
        self.assertEqual(res.rc, 1)
        self.assertIn(u'option --bogus not recognized', res.err)
        self.assertIn(u'option --bogus not recognized', self.log('error'))
