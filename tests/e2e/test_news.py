# -*- coding: utf-8 -*-
"""The news gateway: cron/gate_news (news to mail) and Queue/NewsRunner.py
(mail to news), against the fake NNTP server of mmtest.nntpsink.

The cases without a reachable server and gate_news's usage are in
test_cron.GateNewsTest."""
from __future__ import print_function

import email
import glob
import os
import re
import time
import unittest

from mmtest import env
from mmtest.case import MailmanTestCase
from mmtest.compat import to_bytes, to_text
from mmtest.golden import assert_golden
from mmtest.mailflow import HOST, MailFlowMixin
from mmtest.nntpsink import NNTPSink
from mmtest.normalize import normalize_message

GROUP = 'comp.test'
LIST = 'test@' + HOST
MEMBERS = ('a@example.com', 'b@example.com')



def article(num, subject=None, sender='poster@news.example.org',
            extra=u'', body=None):
    """A Usenet article as the server keeps it."""
    subject = subject or u'Article %d' % num
    body = body or u'Text of article %d.\n' % num
    return to_bytes(
        u'From: %s\n'
        u'Newsgroups: %s\n'
        u'Subject: %s\n'
        u'Message-ID: <art%d@news.example.org>\n'
        u'Date: Mon, 01 Jan 2024 12:00:00 +0000\n'
        u'Path: news.example.org!not-for-mail\n'
        u'%s'
        u'\n%s' % (sender, GROUP, subject, num, extra, body))



class NewsBase(MailFlowMixin, MailmanTestCase):
    def setUp(self):
        super(NewsBase, self).setUp()
        self.nntp = NNTPSink()
        self.nntp.start()
        self.addCleanup(self.nntp.stop)
        self.nntp_host = '127.0.0.1:%d' % self.nntp.port
        self.create_list('test')
        self.subscribe('test', *MEMBERS)

    def watermark(self, listname='test'):
        """usenet_watermark from config.pck; None when gate_news has not
        set it yet."""
        found = re.findall(r"^\s*'usenet_watermark': (\w+),?$",
                           self.dump(listname), re.M)
        if not found:
            return None
        return None if found[0] == 'None' else int(found[0])

    def locks(self):
        return sorted(os.listdir(os.path.join(env.VAR, 'locks')))

    def claim_lock(self, name, age):
        """Make var/locks/<name> look held by another process on another
        host, the way LockFile does it: a hard link to its claim file.  The
        lock expires ``age`` seconds from now (negative: it has expired)."""
        lockdir = os.path.join(env.VAR, 'locks')
        lockfile = os.path.join(lockdir, name)
        claim = '%s.otherhost.99999' % lockfile
        with open(claim, 'w') as fp:
            fp.write(claim)
        os.link(claim, lockfile)
        when = time.time() + age
        os.utime(claim, (when, when))
        return lockfile, claim



class GateNewsBase(NewsBase):
    def setUp(self):
        super(GateNewsBase, self).setUp()
        self.configure('test', gateway_to_mail=True,
                       nntp_host=self.nntp_host, linked_newsgroup=GROUP)

    def gate_news(self, *args):
        res = self.run_cron('gate_news', *args)
        self.assert_ok(res)
        return res

    def gated(self):
        """Run the queues; the list copies that went to the members."""
        msgs = self.sent()
        return [m for m in msgs if sorted(m.rcpttos) == sorted(MEMBERS)]

    def catch_up(self, last):
        """First run: the group holds articles 1..last, which are skipped."""
        for num in range(1, last + 1):
            self.nntp.add_article(GROUP, num, article(num))
        self.gate_news()
        self.assertEqual(self.watermark(), last)

    def golden(self, name, captured):
        self.assert_delivered_golden('news_' + name, captured)

    def subjects(self, msgs):
        return sorted(email.message_from_string(to_text(m.data))['subject']
                      for m in msgs)



class GateNewsTest(GateNewsBase):
    def test_first_run_catches_up(self):
        for num in (3, 4, 5):
            self.nntp.add_article(GROUP, num, article(num))
        self.assertEqual(self.watermark(), None)
        self.gate_news()
        self.assertEqual(self.watermark(), 5)
        self.assertEqual(self.queue('in'), [])
        log = self.log('fromusenet')
        self.assertIn(u'test: [3..5]', log)
        self.assertIn(u'test caught up to article 5', log)
        self.assertIn(u'test watermark: 5', log)
        # Only the group was asked for, no article was read.
        self.assertEqual(self.nntp.commands,
                         ['mode reader', 'GROUP ' + GROUP, 'QUIT'])
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.locks(), [])

    def test_first_run_on_empty_group(self):
        self.nntp.add_group(GROUP)
        self.gate_news()
        self.assertEqual(self.watermark(), 0)

    def test_new_articles_are_gated(self):
        self.catch_up(2)
        self.nntp.add_article(GROUP, 3, article(
            3, extra=u'To: someone@example.org\n'
                     u'X-Originally-To: old@example.org\n'))
        self.nntp.add_article(GROUP, 4, article(4))
        self.gate_news()
        self.assertEqual(self.watermark(), 4)
        log = self.log('fromusenet')
        self.assertIn(u'gating test articles [3..4]', log)
        self.assertIn(u'posted to list test:       3', log)
        self.assertIn(u'posted to list test:       4', log)
        self.assertIn(u'test watermark: 4', log)
        self.assertEqual(len(self.queue('in')), 2)
        msgs = sorted(self.gated(), key=lambda m: m.data)
        self.assertEqual(len(msgs), 2)
        # The article's To: is kept as X-Originally-To (replacing one that
        # was there), and To: is the list.
        self.golden('gated_with_to', msgs[0])
        self.golden('gated', msgs[1])
        # Nothing is new now.
        self.nntp.commands[:] = []
        self.gate_news()
        self.assertIn(u'nothing new for list test', self.log('fromusenet'))
        self.assertEqual(self.watermark(), 4)
        self.assertNotIn('HEAD 4', self.nntp.commands)
        self.assertEqual(self.gated(), [])

    def test_gated_article_is_not_sent_back_to_news(self):
        # Gated in both directions: an article from Usenet goes to the
        # members only.
        self.configure('test', gateway_to_news=True)
        self.catch_up(1)
        self.nntp.add_article(GROUP, 2, article(2))
        self.gate_news()
        self.assertEqual(len(self.gated()), 1)
        self.assertEqual(self.nntp.posted, [])

    def test_article_from_the_list_is_skipped(self):
        # X-BeenThere naming this list: the article came from the list.
        self.catch_up(1)
        self.nntp.add_article(GROUP, 2, article(
            2, extra=u'X-BeenThere: %s\n' % LIST))
        # Another list's mark, or another spelling, does not count.
        self.nntp.add_article(GROUP, 3, article(
            3, extra=u'X-BeenThere: other@%s\n' % HOST))
        # gate_news compares the header line exactly, so with another
        # spacing the article is queued; the list's own loop check
        # (Approve.py) then drops it silently.
        self.nntp.add_article(GROUP, 4, article(
            4, extra=u'X-BeenThere:  %s\n' % LIST))
        self.gate_news()
        self.assertEqual(self.watermark(), 4)
        self.assertNotIn('BODY 2', self.nntp.commands)
        self.assertIn('BODY 4', self.nntp.commands)
        log = self.log('fromusenet')
        self.assertNotIn(u'posted to list test:       2', log)
        self.assertIn(u'posted to list test:       3', log)
        self.assertIn(u'posted to list test:       4', log)
        self.assertEqual(self.subjects(self.gated()),
                         [u'[Test] Article 3'])

    def test_skipped_last_article_still_moves_the_watermark(self):
        self.catch_up(1)
        self.nntp.add_article(GROUP, 2, article(2))
        self.nntp.add_article(GROUP, 3, article(
            3, extra=u'X-BeenThere: %s\n' % LIST))
        self.gate_news()
        self.assertEqual(self.watermark(), 3)
        self.assertEqual(len(self.gated()), 1)

    def test_article_without_headers_is_skipped(self):
        self.catch_up(1)
        self.nntp.add_article(GROUP, 2, b'\nno headers\n')
        self.gate_news()
        self.assertEqual(self.watermark(), 2)
        self.assertNotIn('BODY 2', self.nntp.commands)
        self.assertEqual(self.gated(), [])

    def test_missing_article(self):
        # Articles 3 and 4 are gone (cancelled); the error is logged and
        # the others are gated.
        self.catch_up(2)
        self.nntp.add_article(GROUP, 5, article(5))
        self.gate_news()
        self.assertEqual(self.watermark(), 5)
        log = self.log('fromusenet')
        self.assertIn(u'NNTP error for list test:       3\n', log)
        self.assertIn(u'423 no such article number', log)
        self.assertIn(u'NNTP error for list test:       4\n', log)
        self.assertEqual(len(self.gated()), 1)
        self.assertEqual(self.log('error'), u'')

    def test_expired_articles_are_not_asked_for(self):
        # The watermark is 2 but the server has expired up to article 6.
        self.catch_up(2)
        self.nntp.add_group(GROUP)
        for num in (7, 8):
            self.nntp.add_article(GROUP, num, article(num))
        self.gate_news()
        self.assertIn(u'gating test articles [7..8]', self.log('fromusenet'))
        self.assertNotIn('HEAD 3', self.nntp.commands)
        self.assertEqual(self.watermark(), 8)
        self.assertEqual(len(self.gated()), 2)

    def test_group_disappears(self):
        self.catch_up(2)
        self.nntp.remove_group(GROUP)
        self.gate_news()
        log = self.log('fromusenet')
        self.assertIn(u"test: couldn't open newsgroup %s: skipping\n"
                      u"411 no such group" % GROUP, log)
        self.assertEqual(self.watermark(), 2)
        self.assertEqual(self.locks(), [])

    def test_server_refuses_reading(self):
        # A greeting with an error code: nntplib raises at connect time.
        self.nntp.welcome = (502, 'no permission')
        self.gate_news()
        log = self.log('fromusenet')
        self.assertIn(u'error opening connection to nntp_host: %s\n'
                      u'502 no permission' % self.nntp_host, log)
        self.assertIn(u"couldn't open newsgroup", log)
        self.assertEqual(self.watermark(), None)

    def test_lists_share_a_connection(self):
        self.create_list('other')
        self.configure('other', gateway_to_mail=True,
                       nntp_host=self.nntp_host, linked_newsgroup='other.ng')
        self.nntp.add_article(GROUP, 1, article(1))
        self.nntp.add_article('other.ng', 9, article(9))
        self.gate_news()
        self.assertEqual(self.watermark(), 1)
        self.assertEqual(self.watermark('other'), 9)
        # One connection: one mode reader, one QUIT.
        self.assertEqual(self.nntp.commands.count('mode reader'), 1)
        self.assertEqual(self.nntp.commands.count('QUIT'), 1)

    def test_list_not_gating_is_not_polled(self):
        self.create_list('other')
        self.nntp.add_article(GROUP, 1, article(1))
        self.gate_news()
        self.assertEqual(self.watermark('other'), None)
        self.assertNotIn(u'other', self.log('fromusenet'))

    def test_gate_news_lock_held(self):
        self.catch_up(1)
        self.nntp.add_article(GROUP, 2, article(2))
        self.claim_lock('gate_news.lock', 3600)
        self.gate_news()
        self.assertIn(u'Could not acquire gate_news lock',
                      self.log('fromusenet'))
        self.assertEqual(self.watermark(), 1)
        self.assertEqual(self.queue('in'), [])

    def test_stale_gate_news_lock_is_broken(self):
        self.catch_up(1)
        self.nntp.add_article(GROUP, 2, article(2))
        self.claim_lock('gate_news.lock', -3600)
        self.gate_news()
        self.assertEqual(self.watermark(), 2)
        self.assertEqual(self.locks(), [])
        self.assertIn(u'lifetime has expired, breaking', self.log('locks'))

    def test_list_lock_held(self):
        # The list stays locked for the whole LIST_LOCK_TIMEOUT (10 s):
        # the list is skipped and its watermark kept.
        self.catch_up(1)
        self.nntp.add_article(GROUP, 2, article(2))
        lockfile, claim = self.claim_lock('test.lock', 3600)
        self.gate_news()
        self.assertIn(u'Could not acquire list lock: test',
                      self.log('fromusenet'))
        os.unlink(lockfile)
        os.unlink(claim)
        self.assertEqual(self.watermark(), 1)
        self.assertEqual(self.queue('in'), [])



class GateNewsDropTest(GateNewsBase):
    """The server closes the connection in the middle of a run."""

    def drop_run(self):
        self.catch_up(1)
        for num in (2, 3, 4):
            self.nntp.add_article(GROUP, num, article(num))
        self.nntp.drop_at = 3
        self.allow_errors = True
        return self.run_cron('gate_news')

    def test_connection_lost(self):
        res = self.drop_run()
        # The EOFError is not caught: gate_news fails with a traceback,
        # which is also logged.
        self.assertEqual(res.rc, 1)
        self.assertIn(u'EOFError', res.err)
        self.assertIn(u'EOFError', self.log('error'))
        # Article 2 had been queued, but the watermark was not saved
        # (KNOWN-BUGS: "gate_news gates articles again after a lost
        # connection").
        self.assertEqual(len(self.queue('in')), 1)
        self.assertEqual(self.watermark(), 1)
        self.assertEqual(self.locks(), [])
        # So the next run gates article 2 a second time.
        self.nntp.drop_at = None
        self.gate_news()
        self.assertEqual(self.watermark(), 4)
        self.assertEqual(self.subjects(self.gated()), [
            u'[Test] Article 2', u'[Test] Article 2', u'[Test] Article 3',
            u'[Test] Article 4'])

    @unittest.expectedFailure
    def test_connection_lost_keeps_progress(self):
        # KNOWN-BUGS: "gate_news gates articles again after a lost
        # connection".  Correct: the watermark covers the articles that
        # were queued, and none is delivered twice.
        self.drop_run()
        self.assertEqual(self.watermark(), 2)
        self.nntp.drop_at = None
        self.gate_news()
        self.assertEqual(self.subjects(self.gated()), [
            u'[Test] Article 2', u'[Test] Article 3', u'[Test] Article 4'])



class NewsRunnerBase(NewsBase):
    def setUp(self):
        super(NewsRunnerBase, self).setUp()
        self.configure('test', gateway_to_news=True,
                       nntp_host=self.nntp_host, linked_newsgroup=GROUP)

    def golden(self, name, data):
        assert_golden(self, 'news/' + name, normalize_message(data))

    def posted(self):
        self.assertEqual(len(self.nntp.posted), 1, self.nntp.posted)
        return email.message_from_string(to_text(self.nntp.posted[0]))



class NewsRunnerTest(NewsRunnerBase):
    def test_post_is_gated_to_news(self):
        raw = self.raw(u'Hello Usenet.\n', sender=MEMBERS[0],
                       subject=u'To the group')
        msgs = self.flow('test', raw)
        self.assertEqual(len(msgs), 1)
        self.golden('posted', self.nntp.posted[0])
        msg = self.posted()
        self.assertEqual(msg['newsgroups'], GROUP)
        # The Message-ID is replaced by one of the list's, the original is
        # kept and referred to.
        self.assertTrue(msg['message-id'].startswith('<mailman.'))
        self.assertTrue(msg['message-id'].endswith('.test@%s>' % HOST))
        self.assertEqual(msg['x-mailman-original-message-id'],
                         '<mmtest-0001@example.com>')
        self.assertEqual(msg['references'], '<mmtest-0001@example.com>')
        self.assertEqual(self.queue('news'), [])

    def test_headers_rewritten(self):
        raw = self.make_message(sender=MEMBERS[0], subject=u'Rewrites',
                                body=u'one\ntwo\nthree\n', headers={
            'Newsgroups': 'alt.elsewhere,comp.other',
            'NNTP-Posting-Host': 'h.example.org',
            'X-Trace': 'trace',
            'Xref': 'news.example.org comp.test:1',
            'References': '<parent@example.com>',
            'In-Reply-To': '<ignored@example.com>',
            'Cc': 'c1@example.org',
        })
        # A second Cc and a second To.
        raw = raw.replace(b'\nCc: c1@example.org\n',
                          b'\nCc: c1@example.org\nCc: c2@example.org\n'
                          b'To: second@example.org\n')
        self.flow('test', raw)
        self.golden('rewritten', self.nntp.posted[0])
        msg = self.posted()
        self.assertEqual(msg.get_all('newsgroups'), [GROUP])
        for name in ('nntp-posting-host', 'x-trace', 'xref', 'received'):
            self.assertEqual(msg[name], None, name)
        self.assertEqual(msg.get_all('cc'), ['c1@example.org'])
        self.assertEqual(msg['x-original-cc'], 'c2@example.org')
        self.assertEqual(msg['x-original-to'], 'second@example.org')
        self.assertEqual(msg['x-mailman-original-references'],
                         '<parent@example.com>')
        self.assertEqual(msg['references'],
                         '<parent@example.com>\n <mmtest-0001@example.com>')
        self.assertEqual(msg['lines'], '3')

    def test_in_reply_to_becomes_references(self):
        raw = self.make_message(sender=MEMBERS[0], headers={
            'In-Reply-To': '<parent@example.com>'})
        self.flow('test', raw)
        msg = self.posted()
        self.assertEqual(msg['references'],
                         '<parent@example.com>\n <mmtest-0001@example.com>')
        self.assertEqual(msg['x-mailman-original-references'], None)

    def test_own_message_id_is_kept(self):
        own = '<mailman.12.1700000000.4242.test@%s>' % HOST
        raw = self.make_message(sender=MEMBERS[0],
                                headers={'Message-ID': own})
        self.flow('test', raw)
        msg = self.posted()
        self.assertEqual(msg['message-id'], own)
        self.assertEqual(msg['x-mailman-original-message-id'], None)
        self.assertEqual(msg['references'], None)

    def test_other_lists_message_id_is_replaced(self):
        theirs = '<mailman.12.1700000000.4242.other@%s>' % HOST
        raw = self.make_message(sender=MEMBERS[0],
                                headers={'Message-ID': theirs})
        self.flow('test', raw)
        msg = self.posted()
        self.assertNotEqual(msg['message-id'], theirs)
        self.assertEqual(msg['x-mailman-original-message-id'], theirs)

    def test_subject_prefix(self):
        self.configure('test', subject_prefix=u'[Test] ')
        self.flow('test', self.make_message(sender=MEMBERS[0],
                                            subject=u'Prefixed'))
        self.assertEqual(self.posted()['subject'], '[Test] Prefixed')
        self.nntp.posted[:] = []
        self.configure('test', news_prefix_subject_too=False)
        self.flow('test', self.make_message(sender=MEMBERS[0],
                                            subject=u'Re: [Test] Plain'))
        self.assertEqual(self.posted()['subject'], 'Re: Plain')

    def test_empty_subject(self):
        # With the prefix, the subject is not empty any more.
        raw = self.make_message(sender=MEMBERS[0], subject=u'')
        self.flow('test', raw)
        self.assertEqual(self.posted()['subject'], '[Test] (no subject)')
        self.nntp.posted[:] = []
        self.configure('test', news_prefix_subject_too=False)
        self.flow('test', raw)
        self.assertEqual(self.posted()['subject'], '(no subject)')

    def test_open_list_moderated_group(self):
        # news_moderation 1: the post goes out with Approved: the list.
        self.configure('test', news_moderation=1)
        raw = self.make_message(sender=MEMBERS[0])
        self.flow('test', raw)
        self.assertEqual(self.posted().get_all('approved'), [LIST])

    def test_moderated_group_holds_posts(self):
        # news_moderation 2: every post is held, an approved one goes to
        # the group with Approved: the list (the poster's own password
        # header is gone).
        self.configure('test', news_moderation=2)
        msgs = self.flow('test', self.make_message(sender=MEMBERS[0]))
        self.assertEqual(self.nntp.posted, [])
        held = glob.glob(os.path.join(env.VAR, 'data', 'heldmsg-test-*'))
        self.assertEqual(len(held), 1)
        self.assertTrue(any('Posting to a moderated newsgroup' in
                            to_text(m.data) for m in msgs))
        self.flow('test', self.make_message(
            sender=MEMBERS[0], headers={'Approved': 'adminpw'}))
        msg = self.posted()
        self.assertEqual(msg.get_all('approved'), [LIST])

    def test_no_moderation_drops_nothing(self):
        # news_moderation 0: no Approved: header is added.
        self.flow('test', self.make_message(sender=MEMBERS[0]))
        self.assertEqual(self.posted()['approved'], None)

    def test_misconfigured_gateway(self):
        self.configure('test', nntp_host='', linked_newsgroup='')
        self.allow_errors = True
        msgs = self.flow('test', self.make_message(sender=MEMBERS[0]))
        self.assertEqual(len(msgs), 1)
        self.assertIn(u'NNTP gateway improperly configured: '
                      u'no newsgroup, no NNTP host', self.log('error'))
        self.assertEqual(self.queue('news'), [])



class NewsRunnerFailureTest(NewsRunnerBase):
    def post_once(self):
        """Post, deliver to the members, and run the news runner once."""
        self.allow_errors = True
        self.flow('test', self.make_message(sender=MEMBERS[0]))

    def test_server_down(self):
        self.nntp.stop()
        self.post_once()
        self.assertIn(u'(NNTPDirect) socket error for list "test"',
                      self.log('error'))
        # The message is dropped.
        self.assertEqual(self.queue('news'), [])
        self.assertEqual(self.queue_all('shunt'), [])

    def test_posting_not_allowed(self):
        self.nntp.post_start = (440, 'posting not allowed')
        self.post_once()
        self.assertIn(u'(NNTPDirect) NNTP error for list "test": '
                      u'440 posting not allowed', self.log('error'))
        self.assertEqual(self.queue('news'), [])
        self.assertIn('QUIT', self.nntp.commands)

    def test_posting_failed(self):
        # A temporary failure after the article was sent: logged, and the
        # message is dropped (KNOWN-BUGS: "NewsRunner loses a post on a
        # temporary NNTP error").
        self.nntp.post_reply = (441, 'posting failed')
        self.post_once()
        self.assertIn(u'(NNTPDirect) NNTP error for list "test": '
                      u'441 posting failed', self.log('error'))
        self.assertEqual(self.queue('news'), [])

    @unittest.expectedFailure
    def test_temporary_failure_keeps_the_message(self):
        # KNOWN-BUGS: "NewsRunner loses a post on a temporary NNTP error".
        # Correct: the post is kept to be tried again.
        self.nntp.post_reply = (441, 'posting failed')
        self.post_once()
        self.assertEqual(len(self.queue('news')) + len(self.queue('retry')),
                         1)

    def test_permanent_failure_is_requeued(self):
        # A 5xx answer is not one of the errors _dispose() expects: the
        # message stays in the news queue, prepared, and is tried again by
        # every run of the runner.
        self.nntp.post_reply = (500, 'article rejected')
        self.allow_errors = True
        self.assert_ok(self.post('test', self.make_message(
            sender=MEMBERS[0])))
        self.assert_ok(self.run_bin('qrunner', '-r', 'All', '-o'))
        self.assert_ok(self.run_bin('qrunner', '-r', 'News', '-o'))
        self.assertEqual(len(self.queue('news')), 1)
        self.assertIn(u'NNTPPermanentError', self.log('error'))
        self.assertIn(u'500 article rejected', self.log('error'))
        # It goes out once the server accepts it, unchanged by the second
        # preparation (one Newsgroups:, one Lines:).
        self.nntp.post_reply = (240, 'article received')
        self.assert_ok(self.run_bin('qrunner', '-r', 'News', '-o'))
        self.assertEqual(self.queue('news'), [])
        msg = self.posted()
        self.assertEqual(msg.get_all('newsgroups'), [GROUP])
        self.assertEqual(len(msg.get_all('lines')), 1)
